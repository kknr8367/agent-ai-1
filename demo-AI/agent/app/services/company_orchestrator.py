"""Claude Code workflows for delivery, onboarding, go-to-market and research."""

from __future__ import annotations

import logging
import re
from pathlib import Path
from threading import Lock
from typing import Any

from sqlalchemy.orm import Session

from ..config import get_settings
from ..models import (
    CompanyGoal,
    CompanyWorkItem,
    Job,
    JobStatus,
    Product,
    Task,
    TaskPhase,
    TaskStatus,
    WorkPacket,
    utcnow,
)
from ..executors.claude_code_local import ClaudeCodeLocalExecutor
from ..executors.openrouter import OpenRouterExecutor, openrouter_configured
from ..executors.base import ExecutionResult
from .orchestrator import _run_async
from .company_org import load_org, next_role, role_prompt
from .company_workflows import MAX_FAILURES, MODES, QUALITY_CHECKS, ROLE_BRIEFS, WORKFLOWS, following_role
from .product_autopilot import WORKFLOW as AUTOPILOT_WORKFLOW, schedule as schedule_autopilot
from .worker_status import worker_ready

log = logging.getLogger("company")

_tick_lock = Lock()


def product_subdir(path: Path, workspace: Path) -> str:
    """Map the VM's product path to the same folder under the Windows bridge workspace."""
    roots = [workspace]
    if workspace == Path("/workspace/repo/product"):
        roots.append(Path("/workspace/product"))  # existing VM database entries
    for root in roots:
        if path.is_relative_to(root):
            return path.relative_to(root).as_posix()
    raise ValueError("The product path must be inside the configured CloudOps workspace")


class CompanyOrchestrator:
    def __init__(self, db: Session):
        self.db = db
        self.settings = get_settings()

    def overview(self) -> dict[str, Any]:
        org = load_org()
        products = self.db.query(Product).order_by(Product.id.desc()).limit(50).all()
        goals = self.db.query(CompanyGoal).order_by(CompanyGoal.priority.asc()).limit(50).all()
        work = (
            self.db.query(CompanyWorkItem)
            .order_by(CompanyWorkItem.id.desc())
            .limit(40)
            .all()
        )
        return {
            "company": org.get("company_name"),
            "tagline": org.get("tagline"),
            "roles": org.get("roles") or [],
            "pipeline_order": org.get("pipeline_order") or [],
            "products": [
                {
                    "id": p.id,
                    "name": p.name,
                    "slug": p.slug,
                    "root_path": p.root_path,
                    "status": p.status,
                    "git_url": p.git_url,
                    "code": {
                        "languages": (p.meta or {}).get("languages", {}),
                        "manifests": (p.meta or {}).get("manifests", []),
                        "repo_count": (p.meta or {}).get("repo_count"),
                        "codegraph": bool(((p.meta or {}).get("codegraph") or {}).get("indexed")),
                    },
                }
                for p in products
            ],
            "goals": [
                {
                    "id": g.id,
                    "product_id": g.product_id,
                    "title": g.title,
                    "status": g.status,
                    "current_role": g.current_role,
                    "priority": g.priority,
                    "workflow": (g.meta or {}).get("workflow", "legacy"),
                    "blocker": (g.meta or {}).get("blocker"),
                }
                for g in goals
            ],
            "work_items": [
                {
                    "id": w.id,
                    "product_id": w.product_id,
                    "goal_id": w.goal_id,
                    "role": w.role,
                    "title": w.title,
                    "status": w.status,
                }
                for w in work
            ],
        }

    def ingest_product(
        self,
        *,
        name: str,
        root_path: str | None = None,
        git_url: str = "",
        description: str = "",
        vision: str = "",
    ) -> Product:
        """Hand the company a product once — it indexes and starts managing it."""
        settings = self.settings
        slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "product"
        path = Path(root_path) if root_path else settings.workspace
        if not path.is_absolute():
            path = settings.repo_root / path
        path = path.resolve()
        relative = product_subdir(path, settings.workspace)
        path = (settings.workspace / relative).resolve()
        product_subdir(path, settings.workspace)
        if not path.is_dir():
            if not settings.legacy_mission_enabled:
                raise ValueError("The registered product path must already exist on the agent VM.")
            path.mkdir(parents=True, exist_ok=True)

        meta = self._index_codebase(path)
        product = (
            self.db.query(Product).filter(Product.slug == slug).one_or_none()
            or Product(slug=slug, name=name)
        )
        product.name = name
        product.root_path = str(path)
        product.git_url = git_url
        product.description = description or meta.get("readme_excerpt", "")[:2000]
        product.status = "active"
        product.meta = {**(product.meta or {}), **meta, "ingested_at": utcnow().isoformat()}
        self.db.add(product)
        self.db.flush()

        # Seed company goals (multi-cloud platform gets a full goal pack)
        existing = self.db.query(CompanyGoal.id).filter_by(product_id=product.id).first()
        if not existing:
            for g in self._seed_goals(
                product_id=product.id, name=name, path=path, meta=meta, vision=vision
            ):
                self.db.add(g)
        self.db.commit()
        return product

    def _seed_goals(
        self,
        *,
        product_id: int,
        name: str,
        path: Path,
        meta: dict[str, Any],
        vision: str,
    ) -> list[CompanyGoal]:
        """Seed goals based on product maturity — multi-cloud platform gets the full pack."""
        dirs = {d.lower() for d in (meta.get("top_dirs") or [])}
        is_cloudops = (
            "product" in dirs
            or "accounts-service" in str(path)
            or "cloudops" in name.lower()
            or "multi-cloud" in (vision or "").lower()
            or (path / "product" / "ARCHITECTURE.md").exists()
            or (path / "ARCHITECTURE.md").exists()
        )
        langs = meta.get("languages") or {}
        lang_summary = ", ".join(f"{k} ({v})" for k, v in list(langs.items())[:6])
        cg = (meta.get("codegraph") or {}).get("indexed")
        base_desc = (
            f"Product root: {path}\n"
            f"Modules: {', '.join(meta.get('top_dirs', [])[:12])}\n"
            + (f"Languages: {lang_summary}\n" if lang_summary else "")
            + (f"Manifests: {', '.join(meta.get('manifests', [])[:10])}\n" if meta.get("manifests") else "")
            + (f"Repos detected: {meta.get('repo_count')}\n" if meta.get("repo_count") else "")
            + ("CodeGraph index available — use `codegraph explore` for code reading.\n" if cg else "")
            + "Detect maturity (scratch / mid / production) and close gaps only — no full rewrite."
        )
        if not is_cloudops:
            return [
                CompanyGoal(
                    product_id=product_id,
                    title=vision or f"Own and continuously improve {name} to production excellence",
                    description=base_desc,
                    status="active",
                    priority=10,
                    current_role=WORKFLOWS["delivery"][0],
                    meta={"workflow": "delivery"},
                    acceptance=[
                        "Health endpoints green",
                        "Tests/smoke pass",
                        "Incremental improvements shipped via Claude Code",
                    ],
                )
            ]

        pack = [
            (
                "delivery",
                5,
                vision
                or "Ship production multi-cloud platform: Account Hub → scanners → dashboards → overview",
                [
                    "Account Hub supports AWS/Azure/GCP with short-lived auth methods",
                    "Prowler, FinOps, K8s, Inventory, Compliance adapters green",
                    "Independent dashboards + unified overview live",
                ],
            ),
            (
                "onboarding",
                15,
                "Client onboarding: tenant isolation, IAM/WIF guides, first three cloud accounts",
                [
                    "Onboarding checklist documented in Account Hub",
                    "Audit events on account create",
                    "Demo tenant can connect without duplicating credentials per app",
                ],
            ),
            (
                "go_to_market",
                25,
                "GTM: sales narrative + LinkedIn research brief for connect-once multi-cloud value",
                [
                    "Positioning brief in company console / docs",
                    "Research notes cite competitor tools with SPDX where OSS is proposed",
                ],
            ),
            (
                "platform_research",
                35,
                "Self-upgrade: adopt pluggable AI agents when Claude Code is saturated",
                [
                    "agents_registry.yaml lists adoptable backends",
                    "agent_adopter role can recommend without replacing Claude Code primary",
                ],
            ),
        ]
        return [
            CompanyGoal(
                product_id=product_id,
                title=title,
                description=base_desc,
                status="active",
                priority=priority,
                current_role=WORKFLOWS[workflow][0],
                meta={"workflow": workflow},
                acceptance=acceptance,
            )
            for workflow, priority, title, acceptance in pack
        ]

    def _index_codebase(self, root: Path) -> dict[str, Any]:
        # Delegates to the code-intelligence service: a real inventory of the
        # checkout (languages, manifests, module map, repo count) plus CodeGraph
        # availability, in place of a 30-directory-name scan. The returned dict
        # is a superset of the legacy shape (top_dirs/readme_excerpt/file_count_est).
        from .code_intelligence import index_codebase

        return index_codebase(root)

    def tick(self, bridge_online: bool) -> dict[str, Any]:
        return self.tick_power(bridge_online, parallel=self.settings.power_mode)

    def tick_power(self, bridge_online: bool, *, parallel: bool = True) -> dict[str, Any]:
        # A manual burst, Company tick and the scheduler share one VM process.
        if not _tick_lock.acquire(blocking=False):
            return {"acted": False, "reason": "company tick already running"}
        try:
            return self._advance_goals(bridge_online, parallel)
        finally:
            _tick_lock.release()

    def _advance_goals(self, bridge_online: bool, parallel: bool) -> dict[str, Any]:
        applied = self._apply_coding_results()
        actions: list[dict[str, Any]] = []
        if applied:
            actions.append({"applied_packets": applied})
        if bridge_online:
            scheduled = schedule_autopilot(
                self.db, worker_ready=worker_ready(self.db, self.settings.bridge_heartbeat_ttl_seconds, qa=True),
            )
            if scheduled:
                actions.append({"acted": True, "autopilot_goal_ids": scheduled})

        goals = (
            self.db.query(CompanyGoal)
            .join(Product, Product.id == CompanyGoal.product_id)
            .filter(CompanyGoal.status == "active", Product.status == "active")
            .order_by(CompanyGoal.priority.asc(), CompanyGoal.id.asc())
            .limit(max(1, self.settings.power_parallel_goals) if parallel else 1)
            .all()
        )
        if not goals and not actions:
            return {"acted": False, "reason": "no active company goals — ingest a product"}

        for goal in goals:
            product = self.db.get(Product, goal.product_id)
            if not product or product.status != "active":
                continue
            inflight = (
                self.db.query(CompanyWorkItem)
                .filter(
                    CompanyWorkItem.goal_id == goal.id,
                    CompanyWorkItem.status.in_(["pending", "running", "queued"]),
                )
                .order_by(CompanyWorkItem.id.asc())
                .first()
            )
            if inflight:
                actions.append(self._drive_work_item(inflight, product, bridge_online))
            elif bridge_online or openrouter_configured():
                actions.append(self._start_role_step(
                    product, goal, goal.current_role or "ceo", bridge_online=bridge_online,
                ))
            else:
                actions.append({"acted": False, "reason": "waiting for Windows Claude Code bridge"})

        return {
            "acted": any(a.get("acted") for a in actions if isinstance(a, dict)) or bool(applied),
            "reason": "company workflows advanced" if any(a.get("acted") for a in actions) else "Windows bridge offline",
            "actions": actions[:20],
            "goals": len(goals),
        }

    def _start_role_step(
        self, product: Product, goal: CompanyGoal, role: str, *, bridge_online: bool
    ) -> dict[str, Any]:
        previous = (
            self.db.query(CompanyWorkItem)
            .filter(CompanyWorkItem.goal_id == goal.id, CompanyWorkItem.status.in_(["done", "failed"]))
            .order_by(CompanyWorkItem.id.desc())
            .limit(3)
            .all()
        )
        context = "\n\n".join(
            f"{item.role} ({item.status}):\n{(item.result or {}).get('stdout', '')[:4200]}\n"
            f"{(item.result or {}).get('error', '')}"
            for item in reversed(previous)
        )

        prompt = role_prompt(
            role,
            product_name=product.name,
            goal=f"{goal.title}\n{goal.description}",
            context=context,
        )
        prompt += (
            f"\n## Deliverable\n{ROLE_BRIEFS.get(role, 'Return a concise evidence-based handoff.')}\n"
            "\n## Goal acceptance criteria\n"
            + "\n".join(f"- {criterion}" for criterion in goal.acceptance or [])
            + "\nReport evidence, limitations and the next action. Do not claim production state you cannot verify."
        )

        item = CompanyWorkItem(
            product_id=product.id,
            goal_id=goal.id,
            role=role,
            title=f"{role}: {goal.title[:80]}",
            prompt=prompt,
            status="pending",
        )
        self.db.add(item)
        self.db.flush()
        return self._drive_work_item(item, product, bridge_online)

    def _drive_work_item(
        self,
        item: CompanyWorkItem,
        product: Product,
        bridge_online: bool,
    ) -> dict[str, Any]:
        role = item.role
        mode = MODES.get(role, "report")
        if item.task_id:
            return {"acted": False, "reason": f"{role} packet in flight", "work_item_id": item.id}
        if mode == "report" and openrouter_configured():
            task = self._enqueue_openrouter(item, product)
            item.task_id = task.id
            item.status = "running"
            self.db.commit()
            return {"acted": True, "reason": f"OpenRouter reasoning for {role}", "task_id": task.id}
        if not bridge_online:
            return {"acted": False, "reason": "waiting for Windows Claude Code bridge"}
        try:
            subdir = product_subdir(Path(product.root_path).resolve(), self.settings.workspace)
        except ValueError as exc:
            item.status = "failed"
            item.result = {"error": str(exc)}
            goal = self.db.get(CompanyGoal, item.goal_id)
            if goal:
                goal.status = "blocked"
                goal.meta = {**(goal.meta or {}), "blocker": str(exc)}
            self.db.commit()
            return {"acted": True, "reason": str(exc), "work_item_id": item.id}
        task = self._enqueue_claude(item, product, subdir)
        item.task_id = task.id
        item.status = "running"
        self.db.commit()
        return {"acted": True, "reason": f"enqueued Claude Code for {role}", "task_id": task.id}

    def _enqueue_openrouter(self, item: CompanyWorkItem, product: Product) -> Task:
        """Run a report role now and persist a normal completed packet for the workflow."""
        job = self._company_job()
        task = Task(
            job_id=job.id,
            backlog_id=f"co-{item.id}",
            title=item.title,
            prompt=item.prompt,
            phase=TaskPhase.plan,
            status=TaskStatus.running,
            requires_approval=False,
            max_attempts=5,
            checkpoint={"company": True, "work_item_id": item.id, "role": item.role, "mode": "report"},
            started_at=utcnow(),
            executor="openrouter",
        )
        self.db.add(task)
        self.db.flush()
        result: ExecutionResult = _run_async(OpenRouterExecutor().run(
            item.prompt,
            cwd=product.root_path,
            task_id=task.id,
            meta={"title": item.title},
        ))
        packet = WorkPacket(
            task_id=task.id,
            status="done",
            payload={"mode": "report", "protocol": 2, "phase": item.role, "title": item.title},
            result={
                "success": result.success,
                "stdout": result.output,
                "stderr": result.error,
                "exit_code": result.exit_code,
                "artifacts": result.artifacts,
            },
        )
        self.db.add(packet)
        if result.cost_usd > 0:
            from ..models import SpendLedger
            from datetime import datetime, timezone

            self.db.add(SpendLedger(
                day=datetime.now(timezone.utc).strftime("%Y-%m-%d"),
                amount_usd=result.cost_usd,
                note=f"openrouter:{item.role}",
                task_id=task.id,
            ))
        return task

    def _company_job(self) -> Job:
        job = (
            self.db.query(Job)
            .filter(Job.mission == "ai-company")
            .filter(Job.status.notin_([JobStatus.cancelled, JobStatus.completed]))
            .first()
        )
        if job:
            return job
        job = Job(
            mission="ai-company",
            title="AI Company continuous product delivery",
            description="Multi-role autonomous company loop",
            status=JobStatus.running,
            priority=1,
            workspace=str(self.settings.workspace),
            meta={"kind": "company"},
        )
        self.db.add(job)
        self.db.flush()
        return job

    def _enqueue_claude(self, item: CompanyWorkItem, product: Product, subdir: str) -> Task:
        job = self._company_job()
        mode = MODES.get(item.role, "report")
        goal = self.db.get(CompanyGoal, item.goal_id)
        revision = (goal.meta or {}).get("revision") if goal else None
        if not revision and item.role in {"qa", "qa_automation", "qc", "devops"}:
            build = (
                self.db.query(CompanyWorkItem)
                .filter_by(goal_id=item.goal_id, status="done")
                .filter(CompanyWorkItem.role.in_(["senior_dev", "defensive_fix", "continuous_dev"]))
                .order_by(CompanyWorkItem.id.desc()).first()
            )
            if build:
                revision = ((build.result or {}).get("artifacts") or {}).get("revision")
        task = Task(
            job_id=job.id,
            backlog_id=f"co-{item.id}",
            title=item.title,
            prompt=item.prompt,
            phase=TaskPhase.implement if mode == "write" else TaskPhase.test,
            status=TaskStatus.running,
            requires_approval=False,
            max_attempts=5,
            checkpoint={"company": True, "work_item_id": item.id, "role": item.role, "mode": mode},
            started_at=utcnow(),
        )
        self.db.add(task)
        self.db.flush()
        ClaudeCodeLocalExecutor(self.db, True).enqueue(
            item.prompt,
            cwd=product.root_path,
            task_id=task.id,
            meta={
                "title": item.title, "phase": item.role, "mode": mode,
                "revision": revision, "workspace_subdir": subdir,
                # Per-product brain override; None → control-plane default_brain.
                "brain": (product.meta or {}).get("brain"),
            },
        )
        return task

    def _apply_coding_results(self) -> int:
        packets = (
            self.db.query(WorkPacket)
            .join(Task, WorkPacket.task_id == Task.id)
            .filter(WorkPacket.status == "done", Task.backlog_id.like("co-%"))
            .order_by(WorkPacket.id.asc())
            .limit(5)
            .all()
        )
        count = 0
        for packet in packets:
            task = self.db.get(Task, packet.task_id)
            if not task or not (task.checkpoint or {}).get("company"):
                continue
            wid = (task.checkpoint or {}).get("work_item_id")
            item = self.db.get(CompanyWorkItem, wid) if wid else None
            result = packet.result or {}
            stdout = (result.get("stdout") or "").strip()
            artifacts = result.get("artifacts") or {}
            mode = (task.checkpoint or {}).get("mode")
            goal = self.db.get(CompanyGoal, item.goal_id) if item and item.goal_id else None
            workflow = (goal.meta or {}).get("workflow") if goal else None
            error = (result.get("stderr") or "")[-1000:] if not result.get("success") else ""
            if artifacts.get("dry_run") or artifacts.get("claude_missing"):
                error = "Claude Code did not run (dry-run or unavailable)."
            elif not result.get("success"):
                error = error or "Claude Code returned an unsuccessful result."
            elif not stdout:
                error = "Claude Code returned no evidence."
            elif mode == "checks":
                checks = artifacts.get("checks")
                if (
                    not isinstance(checks, list)
                    or not all(isinstance(check, dict) and isinstance(check.get("id"), str)
                               and type(check.get("exit_code")) is int and check["exit_code"] == 0 for check in checks)
                    or len(checks) != len({check["id"] for check in checks})
                    or {check["id"] for check in checks} not in (QUALITY_CHECKS, {"target_qa"})
                    or not (packet.payload or {}).get("revision")
                    or artifacts.get("revision") != packet.payload["revision"]
                ):
                    error = "Automated verification requires all measured checks to pass on the pinned revision."
            elif item and item.role == "qa" and stdout.splitlines()[0].strip() != "VERDICT: PASS":
                error = "QA did not report a passing verdict. See the report for the test results."
            elif workflow == AUTOPILOT_WORKFLOW and item and item.role in {"qc", "devops"} and (
                not (packet.payload or {}).get("revision") or artifacts.get("revision") != packet.payload["revision"]
            ):
                error = "Review was not tied to the verified Git revision."
            elif mode == "write":
                publish = artifacts.get("git_publish") or {}
                if not (publish.get("published") or publish.get("clean")):
                    error = "The change was not published. Check Windows bridge logs and Git configuration."
                elif workflow == AUTOPILOT_WORKFLOW and not re.fullmatch(r"[a-f0-9]{40}", str(artifacts.get("revision") or "")):
                    error = "The candidate did not return a valid Git revision."
            success = not error
            packet.status = "applied"
            task.status = TaskStatus.completed if success else TaskStatus.failed
            task.finished_at = utcnow()
            task.result = {"stdout": stdout[:12000], "error": error}
            if item:
                item.result = {
                    "success": success,
                    "stdout": stdout[:12000],
                    "error": error,
                    "artifacts": artifacts,
                }
                item.status = "done" if success else "failed"
                if goal and success:
                    meta = dict(goal.meta or {})
                    nxt = following_role(meta.get("workflow"), item.role, next_role(item.role))
                    if nxt:
                        goal.current_role = nxt
                    else:
                        goal.status = "done"
                        meta.pop("failures", None)
                    meta.pop("blocker", None)
                    goal.meta = meta
                    goal.updated_at = utcnow()
                elif goal and not success:
                    meta = dict(goal.meta or {})
                    failures = int(meta.get("failures", 0)) + 1
                    goal.meta = {**meta, "failures": failures, "blocker": error}
                    if (failures >= MAX_FAILURES or artifacts.get("dry_run") or artifacts.get("claude_missing")
                            or artifacts.get("recovery_exhausted")):
                        goal.status = "blocked"
                    elif item.role == "qa":
                        goal.current_role = "senior_dev"
                    elif item.role == "qa_automation" and meta.get("workflow") == "defensive_repair":
                        goal.current_role = "defensive_fix"
                    elif item.role == "qa_automation" and meta.get("workflow") == AUTOPILOT_WORKFLOW:
                        checks = artifacts.get("checks")
                        repairable = checks if isinstance(checks, list) else []
                        pinned = (packet.payload or {}).get("revision")
                        if pinned and artifacts.get("revision") == pinned and any(
                                isinstance(check, dict) and check.get("id") in {"backend", "console_build", "product_build", "ui_smoke", "target_qa"}
                                and type(check.get("exit_code")) is int and check["exit_code"] != 0
                                for check in repairable):
                            goal.current_role = "continuous_dev"
                        else:
                            goal.status = "blocked"
                    goal.updated_at = utcnow()
            self.db.commit()
            count += 1
        return count
