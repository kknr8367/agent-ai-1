"""Policy-gated shell sandbox for tests / docker-compose."""

from __future__ import annotations

import asyncio
import shlex
from typing import Any

from ..policies import get_policy_engine
from .base import ExecutionResult, Executor


class ShellExecutor(Executor):
    name = "shell"

    async def run(
        self,
        prompt: str,
        *,
        cwd: str,
        task_id: int,
        meta: dict[str, Any] | None = None,
    ) -> ExecutionResult:
        """`prompt` is treated as a shell command when meta.command is absent."""
        meta = meta or {}
        command = meta.get("command") or prompt
        policy = get_policy_engine()
        violation = policy.check_shell(command)
        if violation and violation.requires_approval:
            return ExecutionResult(
                success=False,
                error=violation.message,
                exit_code=126,
                executor_name=self.name,
                artifacts={"policy_violation": violation.code},
            )

        try:
            proc = await asyncio.create_subprocess_shell(
                command,
                cwd=cwd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=meta.get("timeout", 600))
            stdout = stdout_b.decode("utf-8", errors="replace")
            stderr = stderr_b.decode("utf-8", errors="replace")
            code = proc.returncode or 0
            return ExecutionResult(
                success=code == 0,
                output=stdout,
                error=stderr,
                exit_code=code,
                executor_name=self.name,
            )
        except asyncio.TimeoutError:
            return ExecutionResult(
                success=False,
                error="Shell command timed out",
                exit_code=124,
                executor_name=self.name,
            )
        except Exception as exc:  # noqa: BLE001
            return ExecutionResult(
                success=False,
                error=str(exc),
                exit_code=1,
                executor_name=self.name,
            )

    @staticmethod
    def safe_quote(parts: list[str]) -> str:
        return " ".join(shlex.quote(p) for p in parts)
