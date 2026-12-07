"""Mission tick orchestrator: pick tasks, execute, checkpoint, self-heal, gate."""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import func
from sqlalchemy.orm import Session

from ..config import get_settings
from ..executors import ClaudeCodeLocalExecutor, ShellExecutor
from ..executors.base import ExecutionResult
from ..models import (
    Approval,
    ApprovalKind,
    Job,
    JobStatus,
    SpendLedger,
    Task,
    TaskEvent,
    TaskPhase,
    TaskStatus,
    WorkPacket,
    utcnow,
)
from ..policies import get_policy_engine
from ..state_machine import can_auto_advance, next_phase, phase_prompt_suffix, plan_transition
from .checkpoint import save_checkpoint
from . import git_sync
from .worker_status import worker_ready

logger = logging.getLogger(__name__)


class Orchestrator:
    def __init__(self, db: Session):
        self.db = db
        self.settings = get_settings()
        self.policy = get_policy_engine()

    # --- bridge / spend helpers -------------------------------------------------

    def bridge_online(self) -> bool:
        return worker_ready(self.db, self.settings.bridge_heartbeat_ttl_seconds)

    def daily_spend(self) -> float:
        day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        total = (
            self.db.query(func.coalesce(func.sum(SpendLedger.amount_usd), 0.0))
            .filter(SpendLedger.day == day)
            .scalar()
        )
        return float(total or 0.0)

    def record_spend(self, amount: float, task_id: int | None, note: str) -> None:
        if amount <= 0:
            return
        day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        self.db.add(SpendLedger(day=day, amount_usd=amount, note=note, task_id=task_id))
        self.db.commit()

    def add_event(self, task_id: int, kind: str, message: str, payload: dict | None = None) -> None:
        self.db.add(
            TaskEvent(task_id=task_id, kind=kind, message=message, payload=payload or {})
        )
        self.db.commit()

    # --- executor selection -----------------------------------------------------

    def choose_executor(self, task: Task) -> tuple[str, Any]:
        """Production brain is ALWAYS laptop Claude Code. Anthropic API is disabled."""
        _ = task
        online = self.bridge_online()
        if not self.settings.disable_anthropic_api:
            logger.warning(
                "disable_anthropic_api=false is ignored in this build — Claude Code bridge only"
            )
        return "claude_code_local", ClaudeCodeLocalExecutor(self.db, online)

    # --- main tick --------------------------------------------------------------

    def tick(self) -> dict[str, Any]:
        """One scheduler / manual continue-mission cycle."""
        if not self.settings.legacy_mission_enabled:
            return {"acted": False, "reason": "legacy mission disabled; use company workflows"}
        summary: dict[str, Any] = {"acted": False, "reason": "", "task_id": None}

        # Auto-clear only LOW-RISK approval gates (never secrets/IAM/prod/spend).
        # Enabled by low-risk autopilot, or by full unattended auto-approve.
        if self.settings.auto_approve_low_risk or (self.settings.unattended_mode and self.settings.auto_approve):
            cleared = self._auto_approve_pending()
            if cleared:
                summary["acted"] = True
                summary["reason"] = f"auto-approved {cleared} low-risk gate(s)"
                return summary

        spend = self.daily_spend()
        viol = self.policy.check_spend(spend)
        if viol and viol.requires_approval:
            summary["reason"] = viol.message
            self._ensure_spend_approval(viol.message)
            return summary

        # Apply completed bridge packets first (pull git + advance phases)
        applied = self._apply_bridge_results()
        if applied:
            summary["acted"] = True
            summary["reason"] = f"applied {applied} Claude Code bridge result(s)"
            return summary

        task = self._pick_next_task()
        if task is None:
            # Also resume waiting_approval tasks in unattended mode
            if self.settings.unattended_mode:
                stuck = (
                    self.db.query(Task)
                    .filter(Task.status == TaskStatus.waiting_approval)
                    .order_by(Task.id.asc())
                    .first()
                )
                if stuck:
                    stuck.requires_approval = False
                    stuck.status = TaskStatus.pending
                    self.db.commit()
                    task = stuck
            if task is None:
                summary["reason"] = "idle — waiting for Windows Claude Code bridge or backlog"
                return summary

        # Human gates disabled in unattended Phase 3
        if not self.settings.unattended_mode:
            if task.requires_approval or task.phase == TaskPhase.await_human_prod:
                self._ensure_task_approval(task)
                task.status = TaskStatus.waiting_approval
                self.db.commit()
                summary["reason"] = "waiting for human approval"
                summary["task_id"] = task.id
                return summary
        else:
            task.requires_approval = False
            if task.phase == TaskPhase.await_human_prod and self.settings.auto_deploy_production:
                # Execute production deploy on VM, then mark done
                deploy = self._run_cloudrun_deploy(task, env="prod")
                if deploy.success:
                    task.phase = TaskPhase.done
                    task.status = TaskStatus.completed
                    task.finished_at = utcnow()
                    save_checkpoint(self.db, task, phase=TaskPhase.done, message="Unattended prod deploy OK")
                    self._refresh_job_status(task.job_id)
                    return {"acted": True, "reason": "unattended prod deploy", "task_id": task.id}
                # fall through to Claude Code for fix/retry

        if task.phase == TaskPhase.deploy_staging and self.settings.auto_deploy_staging:
            deploy = self._run_cloudrun_deploy(task, env="staging")
            if deploy.success:
                transition = plan_transition(
                    task.phase, success=True, unattended=self.settings.unattended_mode
                )
                if transition:
                    task.phase = transition.to_phase
                    task.status = TaskStatus.pending
                    task.attempt = 0
                    save_checkpoint(
                        self.db,
                        task,
                        phase=transition.to_phase,
                        message="Unattended staging deploy OK",
                    )
                    return {"acted": True, "reason": "unattended staging deploy", "task_id": task.id}

        online = self.bridge_online()
        name, executor = self.choose_executor(task)
        if not online and self.settings.pause_when_bridge_offline:
            task.status = TaskStatus.paused
            save_checkpoint(
                self.db,
                task,
                state={"paused_reason": "bridge_offline", "brain": "claude_code_local"},
                message="Paused — start Windows Server Claude Code bridge → GCP VM",
            )
            summary["reason"] = "Windows Claude Code bridge offline; paused (no API)"
            summary["task_id"] = task.id
            return summary

        return self._execute_task(task, name, executor)

    def _pick_next_task(self) -> Task | None:
        # Prefer pending, then paused (if bridge back)
        q = (
            self.db.query(Task)
            .filter(Task.status.in_([TaskStatus.pending, TaskStatus.paused]))
            .filter(Task.phase != TaskPhase.done)
            .order_by(Task.id.asc())
        )
        for task in q.all():
            job = self.db.get(Job, task.job_id)
            if job and job.status in (JobStatus.cancelled, JobStatus.failed):
                continue
            # Unpause if bridge returned
            if task.status == TaskStatus.paused and self.bridge_online():
                task.status = TaskStatus.pending
                self.db.commit()
            if task.status == TaskStatus.pending:
                return task
        return None

    def _execute_task(self, task: Task, executor_name: str, executor: Any) -> dict[str, Any]:
        task.status = TaskStatus.running
        task.executor = executor_name
        task.attempt += 1
        task.started_at = task.started_at or utcnow()
        task.updated_at = utcnow()
        self.db.commit()

        prompt = self._compose_prompt(task)
        save_checkpoint(
            self.db,
            task,
            state={"attempt": task.attempt, "executor": executor_name, "prompt_preview": prompt[:500]},
            message=f"Starting phase={task.phase.value} via {executor_name}",
        )

        cwd = str(self.settings.workspace)
        result: ExecutionResult = _run_async(
            executor.run(
                prompt,
                cwd=cwd,
                task_id=task.id,
                meta={"phase": task.phase.value, "title": task.title},
            )
        )

        if result.cost_usd:
            self.record_spend(result.cost_usd, task.id, f"{executor_name}:{task.phase.value}")

        self.add_event(
            task.id,
            "execution",
            f"{executor_name} finished success={result.success} deferred={result.deferred}",
            {
                "exit_code": result.exit_code,
                "error": result.error[:1000] if result.error else "",
                "artifacts": result.artifacts,
            },
        )

        if result.deferred:
            # Waiting on bridge — keep running/paused with checkpoint
            if result.artifacts.get("reason") == "bridge_offline":
                task.status = TaskStatus.paused
            else:
                task.status = TaskStatus.running
                save_checkpoint(
                    self.db,
                    task,
                    state={"awaiting_packet": result.artifacts.get("packet_id")},
                    message="Awaiting Claude Code bridge result",
                )
            self.db.commit()
            return {"acted": True, "reason": "deferred to bridge", "task_id": task.id}

        return self._finalize_result(task, result)

    def _finalize_result(self, task: Task, result: ExecutionResult) -> dict[str, Any]:
        task.result = {
            "output": (result.output or "")[:20000],
            "error": result.error,
            "artifacts": result.artifacts,
            "executor": result.executor_name,
        }

        if not result.success:
            return self._handle_failure(task, result)

        # Self-heal test phase: optionally run smoke via shell
        if task.phase == TaskPhase.test:
            smoke = self._run_smoke_if_configured(task)
            if smoke and not smoke.success:
                return self._handle_failure(task, smoke)

        transition = plan_transition(
            task.phase, success=True, unattended=self.settings.unattended_mode
        )
        if transition is None:
            task.phase = TaskPhase.done
            task.status = TaskStatus.completed
            task.finished_at = utcnow()
            save_checkpoint(self.db, task, phase=TaskPhase.done, message="Task completed")
            self._refresh_job_status(task.job_id)
            return {"acted": True, "reason": "task completed", "task_id": task.id}

        if transition.requires_approval and not self.settings.unattended_mode:
            task.phase = transition.to_phase
            task.status = TaskStatus.waiting_approval
            task.requires_approval = True
            self._ensure_task_approval(task, kind=ApprovalKind.deploy_prod)
            save_checkpoint(
                self.db,
                task,
                phase=transition.to_phase,
                message="Human gate — production deploy / secrets / IAM",
            )
            return {"acted": True, "reason": "awaiting human approval", "task_id": task.id}

        if can_auto_advance(task.phase) or self.settings.unattended_mode:
            task.phase = transition.to_phase
            task.status = TaskStatus.pending
            task.attempt = 0
            task.requires_approval = False
            save_checkpoint(
                self.db,
                task,
                phase=transition.to_phase,
                message=f"Advanced {transition.from_phase.value} → {transition.to_phase.value}",
            )
            return {
                "acted": True,
                "reason": f"advanced to {transition.to_phase.value}",
                "task_id": task.id,
            }

        task.status = TaskStatus.completed
        task.finished_at = utcnow()
        self.db.commit()
        return {"acted": True, "reason": "phase done", "task_id": task.id}

    def _handle_failure(self, task: Task, result: ExecutionResult) -> dict[str, Any]:
        task.last_error = (result.error or result.output or "unknown error")[:4000]
        save_checkpoint(
            self.db,
            task,
            state={"last_error": task.last_error, "attempt": task.attempt},
            message="Execution failed — self-heal path",
        )

        if task.attempt < task.max_attempts and task.phase in (
            TaskPhase.implement,
            TaskPhase.test,
            TaskPhase.review,
        ):
            # Self-heal: stay on phase, append diagnose prompt, retry
            task.status = TaskStatus.pending
            task.prompt = (
                task.prompt
                + "\n\n## Self-heal context\nPrevious attempt failed:\n"
                + task.last_error
                + "\nDiagnose, patch, and retest. Do not expand scope."
            )
            self.add_event(task.id, "self_heal", f"Retry {task.attempt}/{task.max_attempts}")
            self.db.commit()
            return {"acted": True, "reason": "scheduled self-heal retry", "task_id": task.id}

        task.status = TaskStatus.failed
        task.finished_at = utcnow()
        self.db.commit()
        self._refresh_job_status(task.job_id)
        return {"acted": True, "reason": "task failed", "task_id": task.id}

    def _run_smoke_if_configured(self, task: Task) -> ExecutionResult | None:
        meta = (task.checkpoint or {}).get("smoke_command")
        if not meta:
            # Default product smoke if makefile exists
            workspace = self.settings.workspace
            makefile = workspace.parent / "Makefile" if workspace.name == "product" else workspace / "Makefile"
            # Prefer repo root Makefile
            from pathlib import Path

            root = Path(__file__).resolve().parents[3]
            if (root / "Makefile").exists():
                shell = ShellExecutor()
                return _run_async(
                    shell.run(
                        "make smoke-product",
                        cwd=str(root),
                        task_id=task.id,
                        meta={"command": "make smoke-product", "timeout": 120},
                    )
                )
            _ = makefile
            return None
        shell = ShellExecutor()
        return _run_async(
            shell.run(meta, cwd=str(self.settings.workspace), task_id=task.id, meta={"command": meta})
        )

    def _compose_prompt(self, task: Task) -> str:
        suffix = phase_prompt_suffix(task.phase, unattended=self.settings.unattended_mode)
        ckpt = task.checkpoint or {}
        return (
            f"# Task #{task.id}: {task.title}\n"
            f"Phase: {task.phase.value}\n"
            f"Attempt: {task.attempt}/{task.max_attempts}\n"
            f"Mode: {'UNATTENDED Phase3' if self.settings.unattended_mode else 'gated'}\n"
            f"Brain: Windows Server Claude Code → GCP Linux VM (no Anthropic API)\n\n"
            f"{task.prompt}\n\n"
            f"## Phase guide\n{suffix}\n\n"
            f"## Checkpoint\n{ckpt}\n"
        )

    def _auto_approve_pending(self) -> int:
        pending = self.db.query(Approval).filter(Approval.status == "pending").all()
        count = 0
        for approval in pending:
            # High-stakes gates (secrets/IAM/prod/spend) always wait for a human.
            if not self.policy.auto_approvable(approval.kind.value):
                continue
            self.approve(approval.id, approved=True, decided_by="autopilot-low-risk", note="auto-approved (low-risk)")
            count += 1
        return count

    def _run_cloudrun_deploy(self, task: Task, env: str = "staging") -> ExecutionResult:
        script = Path(self.settings.cloudrun_deploy_script)
        if not script.is_absolute():
            script = (self.settings.repo_root / script).resolve()
            if not script.exists():
                script = (Path(__file__).resolve().parents[3] / "deploy/cloudrun/deploy.sh").resolve()
        shell = ShellExecutor()
        project = self.settings.gcp_project_id or ""
        cmd = shell.safe_quote([
            "bash", str(script), "--env", env, "--project", project,
            "--region", self.settings.gcp_region, "--promote",
        ])
        self.add_event(task.id, "deploy", f"Unattended Cloud Run deploy env={env}", {"cmd": cmd})
        return _run_async(
            shell.run(
                cmd,
                cwd=str(self.settings.repo_root),
                task_id=task.id,
                meta={"command": cmd, "timeout": 1800},
            )
        )

    def _apply_bridge_results(self) -> int:
        packets = (
            self.db.query(WorkPacket)
            .filter(WorkPacket.status == "done")
            .order_by(WorkPacket.id.asc())
            .limit(5)
            .all()
        )
        count = 0
        for packet in packets:
            task = self.db.get(Task, packet.task_id)
            if not task:
                packet.status = "failed"
                continue
            # Living / company packets owned by their orchestrators — skip here
            ck = task.checkpoint or {}
            if ck.get("living") or ck.get("company"):
                continue
            result_data = packet.result or {}
            # Pull laptop commits onto the VM workspace before advancing the phase
            pull_info = git_sync.pull_latest(
                self.settings.repo_root,
                self.settings.git_branch,
            )
            self.add_event(
                packet.task_id,
                "git_sync",
                f"VM pull after Claude Code packet {packet.id}",
                pull_info,
            )
            success = bool(result_data.get("success", False))
            exec_result = ExecutionResult(
                success=success,
                output=result_data.get("stdout", ""),
                error=result_data.get("stderr", ""),
                exit_code=int(result_data.get("exit_code", 0)),
                executor_name="claude_code_local",
                artifacts={
                    **(result_data.get("artifacts") or {}),
                    "git_pull": pull_info,
                },
            )
            packet.status = "applied"
            self.db.commit()
            self._finalize_result(task, exec_result)
            count += 1
        return count

    def _ensure_task_approval(self, task: Task, kind: ApprovalKind = ApprovalKind.general) -> Approval:
        existing = (
            self.db.query(Approval)
            .filter(Approval.task_id == task.id, Approval.status == "pending")
            .first()
        )
        if existing:
            return existing
        approval = Approval(
            task_id=task.id,
            kind=kind,
            title=f"Approval required: {task.title}",
            details=f"Phase={task.phase.value}. Human gate for secrets/IAM/prod deploy.",
        )
        self.db.add(approval)
        task.status = TaskStatus.waiting_approval
        self.db.commit()
        return approval

    def _ensure_spend_approval(self, message: str) -> None:
        existing = (
            self.db.query(Approval)
            .filter(Approval.kind == ApprovalKind.spend_override, Approval.status == "pending")
            .first()
        )
        if existing:
            return
        self.db.add(
            Approval(
                kind=ApprovalKind.spend_override,
                title="Daily spend cap reached",
                details=message,
            )
        )
        self.db.commit()

    def _refresh_job_status(self, job_id: int) -> None:
        job = self.db.get(Job, job_id)
        if not job:
            return
        tasks = self.db.query(Task).filter(Task.job_id == job_id).all()
        if not tasks:
            return
        if all(t.status == TaskStatus.completed for t in tasks):
            job.status = JobStatus.completed
        elif any(t.status == TaskStatus.failed for t in tasks):
            job.status = JobStatus.failed
        elif any(t.status == TaskStatus.waiting_approval for t in tasks):
            job.status = JobStatus.waiting_approval
        else:
            job.status = JobStatus.running
        self.db.commit()

    def approve(
        self,
        approval_id: int,
        approved: bool,
        decided_by: str,
        note: str = "",
        secret_name: str | None = None,
        secret_value: str | None = None,
    ) -> Approval | None:
        approval = self.db.get(Approval, approval_id)
        if not approval:
            return None
        # An operator-supplied secret is stored out-of-band; the approval keeps
        # only a redacted reference. The raw value never touches details/logs.
        if approved and secret_name and secret_value:
            from .secrets_store import store_secret

            ref = store_secret(secret_name, secret_value)
            approval.details = (approval.details or "") + (
                f"\nSecret '{ref['name']}' provided by {decided_by} "
                f"(sha256:{ref['fingerprint']}, {ref['length']} chars)"
            )
        approval.status = "approved" if approved else "rejected"
        approval.decided_by = decided_by
        approval.decided_at = utcnow()
        if note:
            approval.details = (approval.details or "") + f"\nDecision note: {note}"
        if approval.task_id:
            task = self.db.get(Task, approval.task_id)
            if task:
                if approved:
                    if task.phase == TaskPhase.await_human_prod:
                        task.phase = TaskPhase.done
                        task.status = TaskStatus.completed
                        task.finished_at = utcnow()
                        task.requires_approval = False
                    else:
                        nxt = next_phase(task.phase)
                        if nxt:
                            task.phase = nxt
                        task.status = TaskStatus.pending
                        task.requires_approval = False
                    save_checkpoint(self.db, task, message=f"Approved by {decided_by}")
                else:
                    task.status = TaskStatus.failed
                    task.last_error = f"Rejected by {decided_by}: {note}"
                    self.db.commit()
        self.db.commit()
        return approval


def _run_async(coro):  # type: ignore[no-untyped-def]
    """Run coroutine from sync orchestrator (scheduler thread)."""
    import asyncio

    try:
        loop = asyncio.get_event_loop()
        if loop.is_running():
            import concurrent.futures

            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                return pool.submit(asyncio.run, coro).result()
        return loop.run_until_complete(coro)
    except RuntimeError:
        return asyncio.run(coro)
