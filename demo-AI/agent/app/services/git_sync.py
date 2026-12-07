"""Git sync between GCP VM workspace and laptop Claude Code clone."""

from __future__ import annotations

import logging
import subprocess
from pathlib import Path
from typing import Any

log = logging.getLogger("git_sync")


def _run(cmd: list[str], cwd: str | Path, timeout: int = 120) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        cwd=str(cwd),
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def ensure_repo(root: Path) -> bool:
    return (root / ".git").exists()


def pull_latest(root: Path, branch: str, remote: str = "origin") -> dict[str, Any]:
    """VM side: fetch + fast-forward after laptop push."""
    if not ensure_repo(root):
        return {"ok": False, "error": f"not a git repo: {root}"}
    steps = []
    for cmd in (
        ["git", "fetch", remote, branch],
        ["git", "checkout", branch],
        ["git", "pull", "--ff-only", remote, branch],
    ):
        proc = _run(cmd, root)
        steps.append({"cmd": cmd, "code": proc.returncode, "out": (proc.stdout or "")[-500:]})
        if proc.returncode != 0 and cmd[1] == "checkout":
            # create local tracking branch
            proc2 = _run(["git", "checkout", "-B", branch, f"{remote}/{branch}"], root)
            steps.append({"cmd": proc2.args if hasattr(proc2, "args") else ["checkout", "-B"], "code": proc2.returncode})
            if proc2.returncode != 0:
                # branch may not exist remotely yet
                proc3 = _run(["git", "checkout", "-B", branch], root)
                steps.append({"cmd": ["checkout", "-B", branch], "code": proc3.returncode})
    return {"ok": True, "steps": steps}


def status_summary(root: Path) -> dict[str, Any]:
    if not ensure_repo(root):
        return {"git": False}
    st = _run(["git", "status", "--porcelain", "-b"], root)
    return {"git": True, "status": (st.stdout or "")[:2000]}
