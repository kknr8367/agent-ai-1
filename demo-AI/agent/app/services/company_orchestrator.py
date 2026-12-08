"""Claude Code workflows for delivery, onboarding, go-to-market and research."""

from __future__ import annotations

import logging
import re
from pathlib import Path
from threading import Lock
from typing import Any

from sqlalchemy.orm import Session

from ..config import get_settings
from ..policies import get_policy_engine
from ..models import (
    Approval,
    ApprovalKind,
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
from .orchestrator import Orchestrator, _run_async
from .company_org import load_org, next_role, role_prompt
from .company_workflows import (
    AUDIT_MAX_ROUNDS, AUDIT_WORKFLOW, BRIDGE_ONLY_ROLES, MAX_FAILURES, MODES, QUALITY_CHECKS, ROLE_BRIEFS,
    SECURITY_CHECKS, WORKFLOWS, WRITER_ROLES, following_role,
)
from .product_autopilot import WORKFLOW as AUTOPILOT_WORKFLOW, schedule as schedule_autopilot
from .repository_names import display_remote
from .worker_status import worker_ready

log = logging.getLogger("company")

_tick_lock = Lock()

# A role that needs a human decision stops and emits this line; the loop turns it
# into a Mission Control approval and parks the goal until someone decides.
APPROVAL_REQUEST = re.compile(
    r"^APPROVAL_REQUIRED:\s*(secrets|iam|deploy_prod|dangerous_command|general)\s*:\s*(\S.{6,238}\S)\s*$",
    re.MULTILINE,
)
APPROVAL_PROTOCOL = (
    "\n## Human approval\n"
    "If you cannot continue without a human decision (a credential you do not have, an IAM or "
    "permission change, a production action, a destructive or irreversible operation, or a spend "
    "or scope decision), stop without making that change and output exactly one line:\n"
    "APPROVAL_REQUIRED: <secrets|iam|deploy_prod|dangerous_command|general>: <one-sentence request>\n"
    "Then explain what you need and why. Never invent, guess or search for credentials. A human "
    "decides in Mission Control and this step runs again with that decision.\n"
)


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
        self.policy = get_policy_engine()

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
                    "git_url": display_remote(p.git_url),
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
        if git_url != display_remote(git_url):
            raise ValueError("Supply a Git remote without credentials, query parameters or fragments.")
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
        actions.extend(self._reconcile_approvals())
        paused = self._spend_pause_reason()
        if paused:
            return {"acted": bool(actions), "reason": paused, "actions": actions[:20], "goals": 0}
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

    def _reconcile_approvals(self) -> list[dict[str, Any]]:
        """Resume or block goals parked on a human decision made in Mission Control."""
        waiting = self.db.query(CompanyGoal).filter(CompanyGoal.status == "awaiting_approval").all()
        if not waiting:
            return []
        orch = Orchestrator(self.db)
        auto_low_risk = self.settings.auto_approve_low_risk or (
            self.settings.unattended_mode and self.settings.auto_approve
        )
        actions: list[dict[str, Any]] = []
        for goal in waiting:
            meta = dict(goal.meta or {})
            approval = self.db.get(Approval, meta.get("approval_id")) if meta.get("approval_id") else None
            if approval is None:
                goal.status = "blocked"
                goal.meta = {**meta, "blocker": "The approval this goal was waiting on no longer exists."}
                continue
            kind = approval.kind.value if hasattr(approval.kind, "value") else str(approval.kind)
            if approval.status == "pending" and auto_low_risk and orch.policy.auto_approvable(kind):
                orch.approve(approval.id, True, "autopilot-low-risk", "auto-approved (low-risk)")
            if approval.status == "pending":
                continue
            meta.pop("approval_id", None)
            if approval.status == "approved":
                goal.status = "active"
                meta.pop("blocker", None)
                meta["human_decision"] = (
                    f"Approved by {approval.decided_by}: {approval.title}\n{(approval.details or '')[-1500:]}"
                )
            else:
                goal.status = "blocked"
                meta["blocker"] = f"Rejected by {approval.decided_by}: {approval.title}"
            goal.meta = meta
            goal.updated_at = utcnow()
            actions.append({"acted": True, "goal_id": goal.id, "approval_id": approval.id,
                            "decision": approval.status})
        self.db.commit()
        return actions

    def _spend_pause_reason(self) -> str:
        """Pause new company work over the daily cap until a human approves today's override."""
        from datetime import datetime, timezone

        orch = Orchestrator(self.db)
        violation = orch.policy.check_spend(orch.daily_spend())
        if not violation or not violation.requires_approval:
            return ""
        today = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
        latest = (
            self.db.query(Approval)
            .filter(Approval.kind == ApprovalKind.spend_override, Approval.created_at >= today)
            .order_by(Approval.id.desc())
            .first()
        )
        if latest and latest.status == "approved":
            return ""
        if latest is None:
            self.db.add(Approval(
                kind=ApprovalKind.spend_override,
                title="Daily spend cap reached: approve to continue today",
                details=f"{violation.message} New company work is paused until a release manager approves "
                        "an override for today. In-flight results are still recorded.",
            ))
            self.db.commit()
            return f"Paused: {violation.message} Approve the spend override in Approvals to continue."
        if latest.status == "rejected":
            return f"Paused for today: {violation.message} The spend override was rejected."
        return f"Paused: {violation.message} Approve the spend override in Approvals to continue."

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
        prompt += APPROVAL_PROTOCOL
        meta = dict(goal.meta or {})
        decision = meta.pop("human_decision", None)
        if decision:
            prompt += f"\n## Human decision\n{decision}\nContinue the step using this decision.\n"
            goal.meta = meta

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
        if mode == "report" and role == "gap_planner":
            from .audit_graph import langgraph_enabled, run_gap_planner

            if langgraph_enabled():
                task = self._enqueue_openrouter(
                    item, product, runner=lambda prompt: run_gap_planner(prompt, self._openrouter_complete(product)),
                )
                item.task_id = task.id
                item.status = "running"
                self.db.commit()
                return {"acted": True, "reason": "LangGraph gap planning", "task_id": task.id}
        if mode == "report" and role not in BRIDGE_ONLY_ROLES and openrouter_configured():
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

    def _openrouter_complete(self, product: Product):  # type: ignore[no-untyped-def]
        def complete(prompt: str) -> ExecutionResult:
            return _run_async(OpenRouterExecutor().run(prompt, cwd=product.root_path, task_id=0,
                                                       meta={"title": "gap_planner"}))
        return complete

    def _enqueue_openrouter(self, item: CompanyWorkItem, product: Product, runner=None) -> Task:  # type: ignore[no-untyped-def]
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
        result: ExecutionResult = runner(item.prompt) if runner else _run_async(OpenRouterExecutor().run(
            item.prompt,
            cwd=product.root_path,
            task_id=task.id,
            meta={"title": item.title},
        ))
        if runner:
            task.executor = result.executor_name or "openrouter"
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
                note=f"{task.executor or 'openrouter'}:{item.role}",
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
                .filter(CompanyWorkItem.role.in_(WRITER_ROLES))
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
            request = (
                APPROVAL_REQUEST.search(stdout)
                if result.get("success") and not artifacts.get("dry_run") and not artifacts.get("claude_missing")
                else None
            )
            if request and item and goal:
                kind, reason = request.groups()
                approval = Approval(
                    kind=ApprovalKind(kind),
                    title=f"{goal.title[:120]}: {reason}"[:256],
                    details=f"Requested by the {item.role} role for goal #{goal.id}.\n\n{stdout[:3000]}",
                )
                self.db.add(approval)
                self.db.flush()
                packet.status = "applied"
                task.status = TaskStatus.completed
                task.finished_at = utcnow()
                task.result = {"stdout": stdout[:12000], "error": "", "approval_id": approval.id}
                item.result = {"success": True, "stdout": stdout[:12000], "error": "",
                               "artifacts": artifacts, "approval_id": approval.id}
                item.status = "done"
                goal.status = "awaiting_approval"
                goal.meta = {**(goal.meta or {}), "approval_id": approval.id}
                goal.updated_at = utcnow()
                self.db.commit()
                count += 1
                continue
            if artifacts.get("dry_run") or artifacts.get("claude_missing"):
                error = "Claude Code did not run (dry-run or unavailable)."
            elif not result.get("success"):
                error = error or "Claude Code returned an unsuccessful result."
            elif not stdout:
                error = "Claude Code returned no evidence."
            elif mode == "checks":
                checks = artifacts.get("checks")
                ids = ({check.get("id") for check in checks if isinstance(check, dict)}
                       if isinstance(checks, list) else set())
                if (
                    not isinstance(checks, list)
                    or not all(isinstance(check, dict) and isinstance(check.get("id"), str)
                               and type(check.get("exit_code")) is int and check["exit_code"] == 0 for check in checks)
                    or len(checks) != len(ids)
                    or (ids - SECURITY_CHECKS) not in (QUALITY_CHECKS, {"target_qa"})
                    or not (packet.payload or {}).get("revision")
                    or artifacts.get("revision") != packet.payload["revision"]
                ):
                    error = "Automated verification requires all measured checks to pass on the pinned revision."
                elif not self.settings.required_checks <= ids:
                    missing = ", ".join(sorted(self.settings.required_checks - ids))
                    error = f"Required security checks did not run on this revision: {missing}."
            elif item and item.role == "qa" and stdout.splitlines()[0].strip() != "VERDICT: PASS":
                error = "QA did not report a passing verdict. See the report for the test results."
            elif workflow in {AUTOPILOT_WORKFLOW, AUDIT_WORKFLOW} and item and item.role in {"qc", "devops"} and (
                not (packet.payload or {}).get("revision") or artifacts.get("revision") != packet.payload["revision"]
            ):
                error = "Review was not tied to the verified Git revision."
            elif mode == "write":
                publish = artifacts.get("git_publish") or {}
                if not (publish.get("published") or publish.get("clean")):
                    error = "The change was not published. Check Windows bridge logs and Git configuration."
                elif workflow in {AUTOPILOT_WORKFLOW, AUDIT_WORKFLOW} and not re.fullmatch(
                        r"[a-f0-9]{40}", str(artifacts.get("revision") or "")):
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
                    if goal.status == "done":
                        self._queue_audit_round(goal)
                        self._maybe_auto_deploy_staging(goal)
                        self._maybe_prepare_direct_prod_request(goal)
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
                    elif item.role == "qa_automation" and meta.get("workflow") in {AUTOPILOT_WORKFLOW, AUDIT_WORKFLOW}:
                        checks = artifacts.get("checks")
                        repairable = checks if isinstance(checks, list) else []
                        pinned = (packet.payload or {}).get("revision")
                        if pinned and artifacts.get("revision") == pinned and any(
                                isinstance(check, dict) and check.get("id") in (
                                    {"backend", "console_build", "product_build", "ui_smoke", "target_qa"} | SECURITY_CHECKS)
                                and type(check.get("exit_code")) is int and check["exit_code"] != 0
                                for check in repairable):
                            goal.current_role = ("continuous_dev" if meta.get("workflow") == AUTOPILOT_WORKFLOW
                                                 else "senior_dev")
                        else:
                            goal.status = "blocked"
                    goal.updated_at = utcnow()
            self.db.commit()
            count += 1
        return count

    def _queue_audit_round(self, goal: CompanyGoal) -> None:
        """Start the next audit round while the planner still reports open gaps (bounded)."""
        meta = goal.meta or {}
        if meta.get("workflow") != AUDIT_WORKFLOW or not meta.get("continuous"):
            return
        current = int(meta.get("round", 1))
        if current >= AUDIT_MAX_ROUNDS:
            return
        planner = (
            self.db.query(CompanyWorkItem)
            .filter_by(goal_id=goal.id, role="gap_planner", status="done")
            .order_by(CompanyWorkItem.id.desc()).first()
        )
        found = re.findall(r"^\W*REMAINING_GAPS:\s*(\d+)\W*$", ((planner.result or {}).get("stdout") or "")
                           if planner else "", re.MULTILINE)
        if not found or int(found[-1]) == 0:
            return
        base = re.sub(r" \(round \d+\)$", "", goal.title)
        self.db.add(CompanyGoal(
            product_id=goal.product_id, title=f"{base} (round {current + 1})"[:256],
            description=goal.description, status="active", priority=goal.priority,
            current_role=WORKFLOWS[AUDIT_WORKFLOW][0], acceptance=goal.acceptance,
            meta={"workflow": AUDIT_WORKFLOW, "continuous": True, "round": current + 1,
                  "previous_goal_id": goal.id},
        ))

    def _goal_writer_artifacts(self, goal_id: int) -> dict[str, Any]:
        writer = (
            self.db.query(CompanyWorkItem)
            .filter_by(goal_id=goal_id, status="done")
            .filter(CompanyWorkItem.role.in_(WRITER_ROLES))
            .order_by(CompanyWorkItem.id.desc()).first()
        )
        return ((writer.result or {}).get("artifacts") or {}) if writer else {}

    def _maybe_auto_deploy_staging(self, goal: CompanyGoal) -> None:
        """Queue a staging release automatically for a successfully completed,
        fully-verified company goal. Two independent opt-ins are required: the
        VM's AUTO_DEPLOY_STAGING setting and the policy file's
        deploy.staging_allowed_without_approval. Production is never touched here
        — only a separately-configured release policy (see operations.py) can
        queue a production request, and that request still waits for a human
        release manager's approval."""
        meta = goal.meta or {}
        if meta.get("workflow") not in {AUTOPILOT_WORKFLOW, AUDIT_WORKFLOW}:
            return
        if not (self.settings.auto_deploy_staging and self.policy.staging_auto_deploy_allowed()):
            return
        if not self.settings.ops_release_runner_token:
            return
        artifacts = self._goal_writer_artifacts(goal.id)
        revision = artifacts.get("revision")
        if not revision or not re.fullmatch(r"[a-f0-9]{40}", str(revision)):
            return
        from sqlalchemy.exc import IntegrityError

        from .operations import new_run

        try:
            new_run(
                self.db, "release", {"environment": "staging", "mode": "promote", "revision": revision},
                evidence={"requested_by": "autopilot", "goal_id": goal.id,
                         "changed_paths": artifacts.get("changed_paths") or []},
            )
        except IntegrityError:
            self.db.rollback()  # a release is already queued or running; try again next cycle

    def _maybe_prepare_direct_prod_request(self, goal: CompanyGoal) -> None:
        """For operators who have explicitly declared (release policy
        require_staging_success=False) that no staging environment exists. Uses
        the same verified-commit signal as staging auto-deploy, but queues a
        production request directly instead of waiting on a staging deploy that
        will never happen. Still requires one release-manager click; this never
        approves anything itself (see services.operations.prepare_production_request)."""
        meta = goal.meta or {}
        if meta.get("workflow") not in {AUTOPILOT_WORKFLOW, AUDIT_WORKFLOW}:
            return
        from .operations import get_or_init_release_policy, prepare_production_request

        policy = get_or_init_release_policy(self.db)
        if policy.require_staging_success or not policy.auto_promote_enabled:
            return
        artifacts = self._goal_writer_artifacts(goal.id)
        revision = artifacts.get("revision")
        if not revision or not re.fullmatch(r"[a-f0-9]{40}", str(revision)):
            return
        prepare_production_request(
            self.db, revision=revision, changed_paths=artifacts.get("changed_paths") or [],
            source=f"goal #{goal.id} (no staging configured)",
        )
