"""Optional LangGraph planner for the audit_and_complete ``gap_planner`` role.

The graph runs on the control plane through OpenRouter and only produces a
report. Repository edits stay on the sandboxed bridge, and the surrounding
company workflow keeps owning durable state, leases, retries and approvals.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TypedDict

from ..config import get_settings
from ..executors.base import ExecutionResult
from ..executors.openrouter import openrouter_configured

Complete = Callable[[str], ExecutionResult]

ANALYZE = (
    "You are the gap analyst. From the audit evidence below, list every implemented, partial and missing "
    "capability as a gap register. For each gap give: title, user impact, security impact, evidence "
    "(file or page), and effort (S/M/L). Do not invent evidence; mark anything unverified.\n\n"
)
PLAN = (
    "You are the delivery planner. Using the gap register below, rank gaps by user and security risk, then "
    "select the single highest-value slice that one engineer can implement and test in one step. Give a "
    "file-level plan, the tests to add, and acceptance checks. Finish with exactly one line "
    "`REMAINING_GAPS: <n>` counting gaps that remain after this slice.\n\n"
)


class PlanState(TypedDict, total=False):
    brief: str
    register: str
    plan: str
    error: str
    cost_usd: float


def langgraph_enabled() -> bool:
    if not (get_settings().langgraph_enabled and openrouter_configured()):
        return False
    try:
        import langgraph  # noqa: F401
    except ImportError:
        return False
    return True


def run_gap_planner(brief: str, complete: Complete) -> ExecutionResult:
    """Two-step plan: build a gap register, then choose one slice from it."""
    from langgraph.graph import END, START, StateGraph

    def step(prompt: str, state: PlanState, key: str) -> PlanState:
        result = complete(prompt)
        cost = state.get("cost_usd", 0.0) + max(0.0, result.cost_usd)
        if not result.success or not result.output.strip():
            return {"error": result.error or f"The {key} step returned no output.", "cost_usd": cost}
        return {key: result.output.strip(), "cost_usd": cost}

    def analyze(state: PlanState) -> PlanState:
        return step(ANALYZE + state["brief"], state, "register")

    def plan(state: PlanState) -> PlanState:
        return step(PLAN + state["register"], state, "plan")

    graph = StateGraph(PlanState)
    graph.add_node("analyze", analyze)
    graph.add_node("plan", plan)
    graph.add_edge(START, "analyze")
    graph.add_conditional_edges("analyze", lambda state: END if state.get("error") else "plan")
    graph.add_edge("plan", END)
    final: PlanState = graph.compile().invoke({"brief": brief, "cost_usd": 0.0})

    cost = final.get("cost_usd", 0.0)
    if final.get("error"):
        return ExecutionResult(success=False, error=final["error"], cost_usd=cost, executor_name="langgraph")
    output = f"## Gap register\n{final['register']}\n\n## Selected slice\n{final['plan']}"
    return ExecutionResult(success=True, output=output, cost_usd=cost, executor_name="langgraph",
                           artifacts={"engine": "langgraph"})
