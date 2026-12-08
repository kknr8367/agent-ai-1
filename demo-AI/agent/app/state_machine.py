"""Task phase state machine with checkpoint-aware transitions."""

from __future__ import annotations

from dataclasses import dataclass

from .models import TaskPhase


PHASE_ORDER: list[TaskPhase] = [
    TaskPhase.spec,
    TaskPhase.plan,
    TaskPhase.implement,
    TaskPhase.test,
    TaskPhase.review,
    TaskPhase.pr,
    TaskPhase.deploy_staging,
    TaskPhase.await_human_prod,
    TaskPhase.done,
]

HUMAN_GATED_PHASES: set[TaskPhase] = {TaskPhase.await_human_prod}

AUTO_ADVANCE = set(PHASE_ORDER) - {TaskPhase.done}


@dataclass(frozen=True)
class Transition:
    from_phase: TaskPhase
    to_phase: TaskPhase
    requires_approval: bool
    reason: str


def next_phase(current: TaskPhase) -> TaskPhase | None:
    try:
        idx = PHASE_ORDER.index(current)
    except ValueError:
        return None
    if idx + 1 >= len(PHASE_ORDER):
        return None
    return PHASE_ORDER[idx + 1]


def can_auto_advance(phase: TaskPhase) -> bool:
    return phase in AUTO_ADVANCE


def plan_transition(
    current: TaskPhase,
    success: bool,
    *,
    unattended: bool = True,
) -> Transition | None:
    """Return the next transition after a phase attempt."""
    if not success:
        return None
    nxt = next_phase(current)
    if nxt is None:
        return None
    # Production promotion is always independently authorized. Unattended mode
    # applies to routine engineering phases, not to the release boundary.
    gated = nxt in HUMAN_GATED_PHASES
    return Transition(
        from_phase=current,
        to_phase=nxt,
        requires_approval=gated,
        reason="phase_complete" if not gated else "human_gate_required",
    )


def phase_prompt_suffix(phase: TaskPhase, *, unattended: bool = True) -> str:
    guides = {
        TaskPhase.spec: (
            "Clarify acceptance criteria. Prefer shipping over perfection. Output SPEC notes if useful."
        ),
        TaskPhase.plan: (
            "Produce a file-level implementation plan. Smallest viable diff. Windows Server + GCP VM topology."
        ),
        TaskPhase.implement: (
            "Implement changes in product/. Keep focused. Claude Code on Windows Server is the brain — "
            "commit and push branch so the GCP VM can pull."
        ),
        TaskPhase.test: (
            "Run make smoke / product tests. If fail: diagnose, patch, retest. Unattended self-heal."
        ),
        TaskPhase.review: (
            "Self-review for forbidden destructive ops (force-push, terraform destroy, delete prod). "
            "Summarize risks; do not stop the pipeline."
        ),
        TaskPhase.pr: (
            "Commit on autodev/cloudops and push. Never force-push. Prefer PR branch; unattended may merge staging."
        ),
        TaskPhase.deploy_staging: (
            "Run/prepare deploy/cloudrun/deploy.sh for staging. Unattended mode executes staging deploy."
        ),
        TaskPhase.await_human_prod: (
            "Wait for an independent release authority before production promotion. "
            "Do not deploy, alter IAM, or request production secrets from this phase."
        ),
        TaskPhase.done: "Task complete. No further action.",
    }
    return guides.get(phase, "")
