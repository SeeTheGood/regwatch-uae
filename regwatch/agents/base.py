"""Shared runtime context and the step wrapper every agent uses."""

from __future__ import annotations

import functools
import random
import time
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any, Callable

from ..config import Settings
from ..governance import Arbiter, BudgetGuard, CircuitBreaker
from ..llm import Reasoner
from ..memory import AuditLog, EpisodicMemory, PolicyIndex, RegulatoryStore, RelationshipMap
from ..observability import Telemetry


@dataclass
class Context:
    """Everything an agent may use: settings, memory layers, telemetry, governance, reasoner."""
    settings: Settings
    telemetry: Telemetry
    reasoner: Reasoner
    store: RegulatoryStore
    policies: PolicyIndex
    relmap: RelationshipMap
    episodic: EpisodicMemory
    audit: AuditLog
    budget: BudgetGuard
    arbiter: Arbiter
    breaker: CircuitBreaker
    today: date
    rng: random.Random
    # Fault injection for demos and tests: {doc_id: "corrupt_citation_once" | ...}
    faults: dict[str, str] = field(default_factory=dict)
    jira_path: Path | None = None


def agent_step(name: str) -> Callable:
    """Wraps a LangGraph node: timing, structured logging, error capture.

    An exception inside an agent never crashes the run. The error is logged,
    counted and written to state["errors"]; the graph then routes the item to
    the human lane (graceful degradation, NF10)."""

    def deco(fn: Callable) -> Callable:
        @functools.wraps(fn)
        def wrapper(state: dict[str, Any], ctx: Context) -> dict[str, Any]:
            t = ctx.telemetry
            t0 = time.perf_counter()
            try:
                update = fn(state, ctx) or {}
                dt = time.perf_counter() - t0
                t.metrics.observe(f"node.{name}", dt)
                t.log.info(name, "step_done", doc_id=state["doc"]["doc_id"],
                           ms=round(dt * 1000, 2))
                return update
            except Exception as exc:  # noqa: BLE001 - deliberate catch-all at the boundary
                dt = time.perf_counter() - t0
                t.metrics.inc("agent_errors", label=name)
                t.log.error(name, "step_failed", doc_id=state["doc"]["doc_id"],
                            error=f"{type(exc).__name__}: {exc}")
                t.alerts.raise_alert("error", "AGENT_FAILURE", f"{name} failed: {exc}",
                                     subject=f"{name}:{state['doc']['doc_id']}")
                ctx.audit.append(f"agent:{name}", "agent_error", state["doc"]["doc_id"],
                                 {"error": str(exc)})
                return {"errors": state.get("errors", []) + [f"{name}: {exc}"],
                        "degraded": True}
        return wrapper
    return deco
