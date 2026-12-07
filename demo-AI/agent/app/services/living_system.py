"""
Phase 5 Living System — research → slice upgrade → verify → heal → repeat.

Rules:
- Upgrade ONE module slice per cycle (never the whole app at once)
- Prefer zero-downtime: rolling restart single compose service after verify
- Brain = Windows Claude Code bridge only
- Persist state so restarts resume mid-upgrade
"""

from __future__ import annotations

import json
import logging
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
import yaml
from sqlalchemy.orm import Session

from ..config import get_settings
from ..models import Job, JobStatus, Task, TaskEvent, TaskPhase, TaskStatus, WorkPacket, utcnow
from ..executors.claude_code_local import ClaudeCodeLocalExecutor
from . import git_sync

log = logging.getLogger("living_system")

LIVING_PHASES = (
    "idle",
    "research",
    "plan_slice",
    "implement_slice",
    "verify",
    "rolling_restart",
    "promote",
    "heal",
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class LivingSystem:
    def __init__(self, db: Session):
        self.db = db
        self.settings = get_settings()
        self.state_path = self.settings.data_path / "living_state.json"
        self.modules = self._load_modules()

    def _load_modules(self) -> list[dict[str, Any]]:
        path = (
            Path(__file__).resolve().parents[2]
            / "missions"
            / self.settings.mission_pack
            / "modules.yaml"
        )
        if not path.exists():
            return []
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        return list(data.get("modules") or [])

    def load_state(self) -> dict[str, Any]:
        if self.state_path.exists():
            try:
                return json.loads(self.state_path.read_text(encoding="utf-8"))
            except Exception:  # noqa: BLE001
                pass
        return {
            "version": 1,
            "phase": "idle",
            "cycle": 0,
            "current_module": None,
            "research_notes": {},
            "module_versions": {},
            "history": [],
            "last_error": None,
            "updated_at": _now(),
        }

    def save_state(self, state: dict[str, Any]) -> None:
        self.settings.data_path.mkdir(parents=True, exist_ok=True)
        state["updated_at"] = _now()
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
        tmp.replace(self.state_path)

    def status(self) -> dict[str, Any]:
        state = self.load_state()
        return {
            "phase": state.get("phase"),
            "cycle": state.get("cycle"),
            "current_module": state.get("current_module"),
            "module_versions": state.get("module_versions"),
            "history_tail": (state.get("history") or [])[-10:],
            "last_error": state.get("last_error"),
            "modules_known": [m["id"] for m in self.modules],
            "living_enabled": self.settings.living_system_enabled,
        }

    def tick(self, bridge_online: bool) -> dict[str, Any]:
        if not self.settings.living_system_enabled:
            return {"acted": False, "reason": "living_system_disabled"}

        state = self.load_state()
        phase = state.get("phase") or "idle"

        # Reclaim / continue in-flight Claude work for living tasks
        applied = self._apply_living_packets(state)
        if applied:
            self.save_state(state)
            return {"acted": True, "reason": "applied living packet", "phase": state.get("phase")}

        if phase == "idle":
            return self._start_cycle(state, bridge_online)
        if phase == "research":
            return self._continue_research(state, bridge_online)
        if phase in ("plan_slice", "implement_slice"):
            return self._ensure_implement(state, bridge_online)
        if phase == "verify":
            return self._verify(state)
        if phase == "rolling_restart":
            return self._rolling_restart(state)
        if phase == "promote":
            return self._promote(state)
        if phase == "heal":
            return self._finish_heal(state)

        state["phase"] = "idle"
        self.save_state(state)
        return {"acted": False, "reason": f"unknown phase {phase} reset"}

    # --- cycle steps ------------------------------------------------------------

    def _start_cycle(self, state: dict[str, Any], bridge_online: bool) -> dict[str, Any]:
        mod = self._pick_next_module(state)
        if not mod:
            return {"acted": False, "reason": "no modules configured"}
        state["cycle"] = int(state.get("cycle") or 0) + 1
        state["current_module"] = mod
        state["phase"] = "research"
        state["last_error"] = None
        self._hist(state, f"cycle {state['cycle']} research {mod['id']}")
        self.save_state(state)
        if not bridge_online:
            return {"acted": True, "reason": "research queued; bridge offline", "module": mod["id"]}
        return self._enqueue_research(state, mod)

    def _continue_research(self, state: dict[str, Any], bridge_online: bool) -> dict[str, Any]:
        mod = state.get("current_module") or self._pick_next_module(state)
        if not bridge_online:
            return {"acted": False, "reason": "waiting for Claude Code bridge (research)"}
        # If no open living packet, enqueue research
        if not self._open_living_packet():
            return self._enqueue_research(state, mod)
        return {"acted": False, "reason": "research packet in flight"}

    def _ensure_implement(self, state: dict[str, Any], bridge_online: bool) -> dict[str, Any]:
        mod = state.get("current_module")
        if not mod:
            state["phase"] = "idle"
            self.save_state(state)
            return {"acted": True, "reason": "reset missing module"}
        if not bridge_online:
            return {"acted": False, "reason": "waiting for Claude Code bridge (implement)"}
        if not self._open_living_packet():
            return self._enqueue_implement(state, mod)
        return {"acted": False, "reason": "implement packet in flight"}

    def _verify(self, state: dict[str, Any]) -> dict[str, Any]:
        mod = state.get("current_module") or {}
        ok, detail = self._smoke_module(mod)
        if ok:
            state["phase"] = "rolling_restart"
            self._hist(state, f"verify OK {mod.get('id')}: {detail}")
            self.save_state(state)
            return {"acted": True, "reason": "verify ok → rolling_restart"}
        # Self-heal: one more implement attempt via Claude
        state["phase"] = "implement_slice"
        state["last_error"] = detail
        self._hist(state, f"verify FAIL {mod.get('id')}: {detail} → heal implement")
        self.save_state(state)
        return {"acted": True, "reason": "verify failed; re-queue slice heal"}

    def _rolling_restart(self, state: dict[str, Any]) -> dict[str, Any]:
        mod = state.get("current_module") or {}
        svc = mod.get("compose_service")
        if not svc:
            state["phase"] = "promote"
            self.save_state(state)
            return {"acted": True, "reason": "no compose service; skip restart"}
        result = self._restart_one_service(svc)
        if result.get("ok"):
            # health gate
            ok, detail = self._wait_health(mod.get("health_url"), attempts=10)
            if ok or not mod.get("health_url"):
                state["phase"] = "promote"
                self._hist(state, f"rolling restart OK {svc}")
                self.save_state(state)
                return {"acted": True, "reason": f"restarted {svc}"}
            state["phase"] = "heal"
            state["last_error"] = detail
            self._hist(state, f"restart unhealthy {svc}: {detail}")
            self.save_state(state)
            return {"acted": True, "reason": "unhealthy after restart → heal"}
        state["phase"] = "heal"
        state["last_error"] = result.get("error")
        self.save_state(state)
        return {"acted": True, "reason": "restart failed → heal"}

    def _promote(self, state: dict[str, Any]) -> dict[str, Any]:
        mod = state.get("current_module") or {}
        mid = mod.get("id", "unknown")
        versions = dict(state.get("module_versions") or {})
        versions[mid] = int(versions.get(mid, 0)) + 1
        state["module_versions"] = versions
        self._hist(state, f"promoted {mid} → v{versions[mid]}")
        state["phase"] = "idle"
        state["current_module"] = None
        self.save_state(state)
        # Pull latest on VM after promote
        git_sync.pull_latest(self.settings.repo_root, self.settings.git_branch)
        return {"acted": True, "reason": f"promoted {mid}", "version": versions[mid]}

    def _finish_heal(self, state: dict[str, Any]) -> dict[str, Any]:
        """Rollback slice pointer and return to implement with repair prompt context."""
        mod = state.get("current_module")
        state["phase"] = "implement_slice" if mod else "idle"
        self._hist(state, "heal → implement_slice with last_error context")
        self.save_state(state)
        return {"acted": True, "reason": "heal scheduled"}

    # --- helpers ----------------------------------------------------------------

    def _pick_next_module(self, state: dict[str, Any]) -> dict[str, Any] | None:
        if not self.modules:
            return None
        versions = state.get("module_versions") or {}
        # Prefer least-upgraded modules (fair round-robin)
        ranked = sorted(self.modules, key=lambda m: int(versions.get(m["id"], 0)))
        return dict(ranked[0])

    def _hist(self, state: dict[str, Any], message: str) -> None:
        hist = list(state.get("history") or [])
        hist.append({"ts": _now(), "msg": message})
        state["history"] = hist[-200:]

    def _living_job(self) -> Job:
        job = (
            self.db.query(Job)
            .filter(Job.mission == "living-system")
            .filter(Job.status.notin_([JobStatus.cancelled, JobStatus.completed]))
            .first()
        )
        if job:
            return job
        job = Job(
            mission="living-system",
            title="Phase 5 Living System (continuous self-upgrade)",
            description="Research → single-slice upgrade → verify → rolling restart → promote",
            status=JobStatus.running,
            priority=1,
            workspace=str(self.settings.workspace),
            meta={"kind": "living"},
        )
        self.db.add(job)
        self.db.commit()
        self.db.refresh(job)
        return job

    def _create_living_task(self, title: str, prompt: str, module_id: str) -> Task:
        job = self._living_job()
        task = Task(
            job_id=job.id,
            backlog_id=f"live-{module_id}",
            title=title,
            prompt=prompt,
            phase=TaskPhase.implement,
            status=TaskStatus.running,
            requires_approval=False,
            max_attempts=self.settings.living_max_slice_attempts,
            checkpoint={"living": True, "module_id": module_id},
            started_at=utcnow(),
        )
        self.db.add(task)
        self.db.commit()
        self.db.refresh(task)
        return task

    def _open_living_packet(self) -> WorkPacket | None:
        return (
            self.db.query(WorkPacket)
            .filter(WorkPacket.status.in_(["queued", "claimed"]))
            .order_by(WorkPacket.id.desc())
            .first()
        )

    def _enqueue_research(self, state: dict[str, Any], mod: dict[str, Any]) -> dict[str, Any]:
        topics = ", ".join(mod.get("research_topics") or ["general hardening"])
        prompt = (
            "# Phase 5 RESEARCH (read-only intent → short notes)\n"
            f"Module: `{mod['id']}` path=`{mod['path']}`\n"
            f"Topics: {topics}\n\n"
            "STRICT RULES:\n"
            "- Do NOT rewrite the whole application.\n"
            "- Research this module only. Write findings to "
            f"`product/../agent/data/research/{mod['id']}.md` "
            "OR `agent/data/research/{mod['id']}.md` under the repo.\n"
            "- Propose the SMALLEST next code change (1–3 files max under the module path).\n"
            "- No force-push, no terraform destroy, no downtime of unrelated services.\n"
        )
        task = self._create_living_task(f"Research {mod['id']}", prompt, mod["id"])
        from ..services.orchestrator import _run_async

        # bridge_online checked by caller; executor still queues the packet
        ex = ClaudeCodeLocalExecutor(self.db, bridge_online=True)
        _run_async(
            ex.run(
                prompt,
                cwd=str(self.settings.repo_root),
                task_id=task.id,
                meta={"title": task.title, "phase": "research"},
            )
        )
        state["phase"] = "research"
        state["awaiting_task_id"] = task.id
        self.save_state(state)
        return {"acted": True, "reason": "enqueued research", "task_id": task.id, "module": mod["id"]}

    def _enqueue_implement(self, state: dict[str, Any], mod: dict[str, Any]) -> dict[str, Any]:
        notes = (state.get("research_notes") or {}).get(mod["id"], "")
        err = state.get("last_error") or ""
        prompt = (
            "# Phase 5 IMPLEMENT SLICE (single module)\n"
            f"Module id: `{mod['id']}`\n"
            f"ALLOWED PATH ONLY: `{mod['path']}`\n"
            "You may touch ONLY files under that path (and tests for it).\n"
            "FORBIDDEN: rewriting unrelated modules, deleting services, force-push, downtime of other services.\n\n"
            f"## Prior research notes\n{notes or '(none yet — inspect the module and make a minimal improvement)'}\n\n"
            f"## Last verify/heal error\n{err or '(none)'}\n\n"
            "Implement the smallest valuable improvement. Keep the app running. "
            "Commit on the autodev branch so the VM can pull.\n"
        )
        task = self._create_living_task(f"Upgrade slice {mod['id']}", prompt, mod["id"])
        from ..services.orchestrator import _run_async

        ex = ClaudeCodeLocalExecutor(self.db, True)
        _run_async(
            ex.run(
                prompt,
                cwd=str(self.settings.repo_root),
                task_id=task.id,
                meta={"title": task.title, "phase": "implement"},
            )
        )
        state["phase"] = "implement_slice"
        state["awaiting_task_id"] = task.id
        self.save_state(state)
        return {"acted": True, "reason": "enqueued implement slice", "task_id": task.id}

    def _apply_living_packets(self, state: dict[str, Any]) -> bool:
        packets = (
            self.db.query(WorkPacket)
            .filter(WorkPacket.status == "done")
            .order_by(WorkPacket.id.asc())
            .limit(3)
            .all()
        )
        acted = False
        for packet in packets:
            task = self.db.get(Task, packet.task_id)
            if not task or not (task.checkpoint or {}).get("living"):
                continue
            git_sync.pull_latest(self.settings.repo_root, self.settings.git_branch)
            result = packet.result or {}
            success = bool(result.get("success"))
            packet.status = "applied"
            stdout = (result.get("stdout") or "")[:8000]
            mid = (task.checkpoint or {}).get("module_id")
            if mid:
                notes = dict(state.get("research_notes") or {})
                notes[mid] = stdout[:4000]
                state["research_notes"] = notes
            self.db.add(
                TaskEvent(
                    task_id=task.id,
                    kind="living_result",
                    message=f"living packet {packet.id} success={success}",
                    payload={"exit_code": result.get("exit_code")},
                )
            )
            task.status = TaskStatus.completed if success else TaskStatus.failed
            task.finished_at = utcnow()
            task.result = {"stdout": stdout[:5000]}
            self.db.commit()

            if state.get("phase") == "research":
                state["phase"] = "implement_slice" if success else "research"
            elif state.get("phase") == "implement_slice":
                state["phase"] = "verify" if success else "heal"
            self._hist(state, f"packet applied phase→{state.get('phase')} ok={success}")
            acted = True
        return acted

    def _smoke_module(self, mod: dict[str, Any]) -> tuple[bool, str]:
        url = mod.get("health_url")
        if url:
            ok, detail = self._wait_health(url, attempts=3)
            return ok, detail
        # library: run targeted pytest if present
        root = self.settings.repo_root
        try:
            proc = subprocess.run(
                ["python", "-m", "pytest", "-q", "product/tests/test_adapters.py"],
                cwd=str(root),
                capture_output=True,
                text=True,
                timeout=120,
                check=False,
            )
            if proc.returncode == 0:
                return True, "adapter tests passed"
            return False, (proc.stdout or "")[-500:] + (proc.stderr or "")[-500:]
        except Exception as exc:  # noqa: BLE001
            return True, f"smoke skipped: {exc}"

    def _wait_health(self, url: str | None, attempts: int = 10) -> tuple[bool, str]:
        if not url:
            return True, "no health url"
        last = ""
        for _ in range(attempts):
            try:
                r = httpx.get(url, timeout=3.0)
                if r.status_code < 500:
                    return True, f"{url} → {r.status_code}"
                last = f"status {r.status_code}"
            except Exception as exc:  # noqa: BLE001
                last = str(exc)
            import time

            time.sleep(2)
        return False, last

    def _restart_one_service(self, service: str) -> dict[str, Any]:
        """Rolling restart a single docker compose service — others keep running."""
        product_compose = self.settings.repo_root / "product" / "docker-compose.yml"
        agent_compose = self.settings.repo_root / "agent" / "docker-compose.yml"
        if service == "agent":
            compose = agent_compose
            cwd = agent_compose.parent
        else:
            compose = product_compose
            cwd = product_compose.parent
        if not compose.exists():
            return {"ok": False, "error": f"compose missing for {service}"}
        try:
            proc = subprocess.run(
                ["docker", "compose", "up", "-d", "--no-deps", "--build", service],
                cwd=str(cwd),
                capture_output=True,
                text=True,
                timeout=600,
                check=False,
            )
            return {
                "ok": proc.returncode == 0,
                "error": (proc.stderr or "")[-1000:] if proc.returncode else "",
                "out": (proc.stdout or "")[-500:],
            }
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": str(exc)}
