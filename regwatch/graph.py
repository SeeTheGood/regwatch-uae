r"""Orchestrator graph (LangGraph).

One graph run per document version. The orchestrator owns the order of
steps, the rework loop, degradation routing and the human gate. Agents never
call each other: they read and write the shared state only (C3, C7).

    START -> classifier -> relevance_check --(not relevant)--> archive -> END
                                        \--(relevant)--> analyst -> mapper -> critic
    critic --(citation failed, rework allowed)--> analyst
    critic -> human_gate (interrupt) --(approve/edit)--> task_agent -> END
                                     \--(reject)--> END
    any degraded step -> human_gate
"""

from __future__ import annotations

import operator
from functools import partial
from typing import Annotated, Any, Optional, TypedDict

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from .agents import (analyst, apply_decision, classifier, critic, mapper, relevance_check,
                     review_packet, task_agent)
from .agents.base import Context
from .schemas import Decision


class RunState(TypedDict, total=False):
    """Shared, typed state of one graph run (working memory M1); agents only read and write this."""
    doc: dict[str, Any]
    classification: dict[str, Any]
    relevant: bool
    analysis: dict[str, Any]
    mapping: dict[str, Any]
    verification: dict[str, Any]
    lane_reason: str
    conflicts: list[dict[str, Any]]
    rework_count: int
    needs_rework: bool
    decision: dict[str, Any]
    tasks: list[dict[str, Any]]
    errors: list[str]
    degraded: bool
    outcome: str
    path: Annotated[list[str], operator.add]     # visited nodes, for tracing


def _track(name: str, fn):
    def node(state: RunState) -> dict[str, Any]:
        out = fn(state) or {}
        return {**out, "path": [name]}
    return node


def build_graph(ctx: Context, checkpointer: Optional[InMemorySaver] = None):
    """Build the orchestrator: the LangGraph state graph with routing, rework loop and human gate."""
    def request_review(state: RunState) -> dict[str, Any]:
        # Kept apart from human_gate: LangGraph re-runs an interrupted node from
        # its start on resume, which would log "sent for approval" twice.
        ctx.telemetry.metrics.inc("pending_approvals")
        ctx.audit.append("orchestrator", "sent_for_approval", state["doc"]["doc_id"],
                         {"lane": (state.get("verification") or {}).get("lane", "low")})
        return {}

    def human_gate(state: RunState) -> dict[str, Any]:
        raw = interrupt(review_packet(state))           # pauses the run until a human answers
        decision = Decision.model_validate(raw)
        return apply_decision(state, decision, ctx)

    def archive(state: RunState) -> dict[str, Any]:
        ctx.telemetry.metrics.inc("archived_not_relevant")
        ctx.audit.append("orchestrator", "archived_not_relevant", state["doc"]["doc_id"],
                         {"reasoning": (state.get("classification") or {}).get("reasoning")})
        return {"outcome": "archived"}

    def finish(state: RunState) -> dict[str, Any]:
        d = (state.get("decision") or {}).get("action")
        return {"outcome": {"approve": "tasks_created", "edit": "tasks_created",
                            "reject": "rejected"}.get(d, "unknown")}

    g = StateGraph(RunState)
    g.add_node("classifier", _track("classifier", partial(classifier, ctx=ctx)))
    g.add_node("relevance_check", _track("relevance_check", partial(relevance_check, ctx=ctx)))
    g.add_node("analyst", _track("analyst", partial(analyst, ctx=ctx)))
    g.add_node("mapper", _track("mapper", partial(mapper, ctx=ctx)))
    g.add_node("critic", _track("critic", partial(critic, ctx=ctx)))
    g.add_node("request_review", _track("request_review", request_review))
    g.add_node("human_gate", _track("human_gate", human_gate))
    g.add_node("task_agent", _track("task_agent", partial(task_agent, ctx=ctx)))
    g.add_node("archive", _track("archive", archive))
    g.add_node("finish", _track("finish", finish))

    g.add_edge(START, "classifier")
    g.add_conditional_edges("classifier",
                            lambda s: "request_review" if s.get("degraded") else "relevance_check")
    g.add_conditional_edges("relevance_check",
                            lambda s: "request_review" if s.get("degraded")
                            else ("analyst" if s.get("relevant") else "archive"))
    g.add_conditional_edges("analyst", lambda s: "request_review" if s.get("degraded") else "mapper")
    g.add_conditional_edges("mapper", lambda s: "request_review" if s.get("degraded") else "critic")
    g.add_conditional_edges("critic",
                            lambda s: "analyst" if s.get("needs_rework") and not s.get("degraded")
                            else "request_review")
    g.add_edge("request_review", "human_gate")
    g.add_conditional_edges("human_gate",
                            lambda s: "task_agent" if s["decision"]["action"] in ("approve", "edit")
                            else "finish")
    g.add_edge("task_agent", "finish")
    g.add_edge("archive", END)
    g.add_edge("finish", END)
    return g.compile(checkpointer=checkpointer or InMemorySaver())
