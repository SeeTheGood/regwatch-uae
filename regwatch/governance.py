"""Governance layer: safety constraints, arbitration, circuit breakers,
budget control and alert rules.

Agents propose; this module decides whether a proposal may proceed.
"""

from __future__ import annotations

import random
import re
import threading
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from .config import Settings
from .observability import Telemetry
from .schemas import Classification, Conflict, Decision, Document, Verification


class GuardrailViolation(Exception):
    """Raised when an action would break a hard safety constraint."""


# ---------------------------------------------------------------------------
# Safety constraints (hard rules, cannot be overridden by any agent)
# ---------------------------------------------------------------------------

# G6: tool allowlist per agent (least privilege)
TOOL_ALLOWLIST: dict[str, set[str]] = {
    "monitoring": {"fetch_source", "store_document"},
    "classifier": {"read_document", "read_firm_profile", "read_episodic"},
    "analyst": {"read_document"},
    "mapper": {"read_policy_index", "read_relationship_map", "read_episodic"},
    "critic": {"read_document", "read_policy_index"},
    "task_agent": {"create_task", "read_relationship_map"},
    "human": {"approve", "edit", "reject", "write_relationship_map", "write_episodic"},
}

_PII = [
    (re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+"), "[EMAIL]"),
    (re.compile(r"\b[A-Z]{2}\d{2}(?:\s?[A-Z0-9]{4}){3,7}\b"), "[IBAN]"),
    (re.compile(r"\+?\d[\d\s()-]{8,}\d"), "[PHONE]"),
]


def check_tool(agent: str, tool: str) -> None:
    """Least privilege (G6): raise GuardrailViolation if an agent uses a tool outside its allowlist."""
    if tool not in TOOL_ALLOWLIST.get(agent, set()):
        raise GuardrailViolation(f"G6: agent '{agent}' may not use tool '{tool}'")


def redact_pii(text: str) -> str:
    """G4: strip personal data before any text reaches a model prompt."""
    for pat, repl in _PII:
        text = pat.sub(repl, text)
    return text


def require_approval(decision: Decision | None) -> None:
    """G1: no task may be created without an explicit human approval (F7, NF5)."""
    if decision is None or decision.action not in ("approve", "edit"):
        raise GuardrailViolation("G1: task creation requires a human approve/edit decision")
    if not decision.reviewer or decision.reviewer.startswith("agent:"):
        raise GuardrailViolation("G1: decision must come from a named human reviewer")


def require_verified_citations(verification: Verification | None) -> None:
    """G2: every obligation that reaches a task must have a verified citation."""
    if verification is None or verification.citations_failed > 0:
        raise GuardrailViolation("G2: unverified citations cannot become tasks")


def forbid_agent_close(actor: str, new_status: str) -> None:
    """G3: agents can never close or delete an obligation."""
    if actor != "human" and new_status in ("done", "deleted"):
        raise GuardrailViolation("G3: only humans can close obligations")


class BudgetGuard:
    """G5: per-document token budget. Over budget -> skip model calls and
    send the document straight to a human (graceful degradation)."""

    def __init__(self, settings: Settings):
        self.max_tokens = settings.budget.max_tokens_per_doc
        self.rate = settings.budget.cost_per_1k_tokens_eur
        self.used: dict[str, int] = {}
        self._lock = threading.Lock()

    def charge(self, doc_id: str, tokens: int) -> bool:
        with self._lock:
            self.used[doc_id] = self.used.get(doc_id, 0) + tokens
            return self.used[doc_id] <= self.max_tokens

    def cost_eur(self, doc_id: str) -> float:
        return round(self.used.get(doc_id, 0) / 1000 * self.rate, 5)


# ---------------------------------------------------------------------------
# Circuit breaker for sources
# ---------------------------------------------------------------------------

@dataclass
class CircuitBreaker:
    """Pauses a source after N failed cycles in a row and raises CIRCUIT_OPEN (NF10)."""
    threshold: int
    failures: dict[str, int] = field(default_factory=dict)
    open: set[str] = field(default_factory=set)

    def record(self, source: str, ok: bool) -> None:
        if ok:
            self.failures[source] = 0
            self.open.discard(source)
        else:
            self.failures[source] = self.failures.get(source, 0) + 1
            if self.failures[source] >= self.threshold:
                self.open.add(source)

    def allows(self, source: str) -> bool:
        return source not in self.open


# ---------------------------------------------------------------------------
# Conflict resolution protocol
# ---------------------------------------------------------------------------

class Arbiter:
    """Resolves disagreements between agents in four ordered steps:

    1. Evidence:      if the source text settles the question, the source wins.
    2. Rework:        the producing agent gets one retry with the critic's findings.
    3. Weighted vote: confidence-weighted vote between the agents' positions.
    4. Escalate:      anything still unresolved goes to the human low-confidence
                      lane with both positions shown side by side.

    Fail-safe default: a relevance disagreement never silently drops a
    document; it is kept as "relevant" and escalated (recall over precision).
    """

    def __init__(self, settings: Settings, telemetry: Telemetry):
        self.s = settings
        self.t = telemetry

    def resolve_relevance(self, cls: Classification, critic_relevant: bool,
                          critic_conf: float, evidence: str | None) -> tuple[bool, Conflict]:
        """Arbiter for relevance conflicts: evidence, weighted vote, then escalate (fail-safe: relevant)."""
        positions = {"classifier": f"relevant={cls.relevant} ({cls.confidence})",
                     "critic": f"relevant={critic_relevant} ({critic_conf})"}
        if evidence:
            outcome = critic_relevant if "exclusion" in evidence else cls.relevant
            c = Conflict(kind="relevance", between=("classifier", "critic"), positions=positions,
                         resolution="evidence", outcome=f"{evidence}; relevant={outcome}")
            return outcome, c
        # Weighted vote, with ties and near-ties escalated.
        w_rel = (cls.confidence if cls.relevant else 0) + (critic_conf if critic_relevant else 0)
        w_not = (cls.confidence if not cls.relevant else 0) + (critic_conf if not critic_relevant else 0)
        if abs(w_rel - w_not) < 0.15:
            c = Conflict(kind="relevance", between=("classifier", "critic"), positions=positions,
                         resolution="escalated",
                         outcome="near-tie: kept as relevant and sent to human review (fail-safe)")
            return True, c
        outcome = w_rel > w_not
        c = Conflict(kind="relevance", between=("classifier", "critic"), positions=positions,
                     resolution="weighted_vote", outcome=f"relevant={outcome}")
        return outcome, c

    def citation_conflict(self, failed: int, rework_count: int) -> Conflict:
        """Arbiter for failed citations: one rework, then escalate and drop the obligation."""
        if rework_count < self.s.thresholds.max_rework:
            return Conflict(kind="citation", between=("analyst", "critic"),
                            positions={"analyst": "citations valid", "critic": f"{failed} failed"},
                            resolution="rework", outcome="sent back to analyst with findings")
        return Conflict(kind="citation", between=("analyst", "critic"),
                        positions={"analyst": "citations valid", "critic": f"{failed} failed"},
                        resolution="escalated",
                        outcome="still failing after rework; failed obligations removed and "
                                "item escalated to human")


# ---------------------------------------------------------------------------
# Routing and alert rules
# ---------------------------------------------------------------------------

def route_lane(verification_conf: float, cls_conf: float, conflicts: list[Conflict],
               settings: Settings, rng: random.Random) -> tuple[str, str]:
    """Choose the review lane: low confidence, conflicts and a random spot check go to the low lane."""
    th = settings.thresholds
    if any(c.resolution == "escalated" for c in conflicts):
        return "low", "unresolved agent conflict"
    if cls_conf < th.classify_low_confidence:
        return "low", "low classifier confidence"
    if verification_conf < th.assessment_low_confidence:
        return "low", "low assessment confidence"
    if rng.random() < th.spot_check_rate:
        return "low", "random spot check (automation-bias control)"
    return "high", "all checks passed"


def is_urgent(doc: Document, today: date, settings: Settings) -> bool:
    """True if the change takes effect within the urgent window (default 90 days, F9)."""
    if not doc.effective_date:
        return False
    return (doc.effective_date - today).days <= settings.thresholds.urgent_days


def evaluate_batch_alerts(t: Telemetry, s: Settings) -> None:
    """After a cycle, raise ratio alerts (low-confidence lane, human overrides)."""
    m = t.metrics
    low = m.ratio("lane_low", "assessments")
    if m.counters.get("assessments", 0) >= 3 and low > s.alerts.low_confidence_ratio:
        t.alerts.raise_alert("warning", "LOW_CONFIDENCE_RATIO",
                             f"{low:.0%} of assessments went to the low-confidence lane",
                             subject="batch")
    ov = m.ratio("human_override", "human_decisions")
    if m.counters.get("human_decisions", 0) >= 3 and ov > s.alerts.human_override_ratio:
        t.alerts.raise_alert("warning", "HUMAN_OVERRIDE_RATIO",
                             f"Reviewers changed {ov:.0%} of agent outputs; check prompts/models",
                             subject="batch")


def bias_report(per_language: dict[str, dict[str, int]]) -> dict[str, Any]:
    """Recall per source language, to detect language bias (ethics section)."""
    out = {}
    for lang, c in per_language.items():
        tp, fn = c.get("tp", 0), c.get("fn", 0)
        out[lang] = round(tp / (tp + fn), 3) if (tp + fn) else None
    vals = [v for v in out.values() if v is not None]
    gap = round(max(vals) - min(vals), 3) if vals else 0.0
    return {"recall_by_language": out, "max_gap": gap}
