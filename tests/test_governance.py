"""Governance: guardrails, arbitration, circuit breaker, audit integrity."""

import json
import random

import pytest

from regwatch.governance import (BudgetGuard, CircuitBreaker, GuardrailViolation, check_tool,
                                 forbid_agent_close, redact_pii, require_approval,
                                 require_verified_citations, route_lane)
from regwatch.schemas import Classification, Decision, Verification


def test_g1_no_task_without_human_approval():
    with pytest.raises(GuardrailViolation):
        require_approval(None)
    with pytest.raises(GuardrailViolation):
        require_approval(Decision(action="reject", reviewer="anna"))
    with pytest.raises(GuardrailViolation):
        require_approval(Decision(action="approve", reviewer="agent:critic"))
    require_approval(Decision(action="approve", reviewer="anna"))


def test_g2_unverified_citations_blocked():
    v = Verification(confidence=0.9, citations_ok=1, citations_failed=1, relevance_agrees=True,
                     lane="high", urgent=False, prompt_version="x")
    with pytest.raises(GuardrailViolation):
        require_verified_citations(v)


def test_g3_agents_cannot_close():
    with pytest.raises(GuardrailViolation):
        forbid_agent_close("agent", "done")
    forbid_agent_close("human", "done")


def test_g6_tool_allowlist():
    check_tool("task_agent", "create_task")
    with pytest.raises(GuardrailViolation):
        check_tool("analyst", "create_task")
    with pytest.raises(GuardrailViolation):
        check_tool("classifier", "approve")


def test_g4_pii_redaction():
    out = redact_pii("Contact jan.devries@example.com or NL91 ABNA 0417 1643 00, tel +31 20 123 4567")
    assert "@" not in out and "ABNA" not in out and "4567" not in out


def test_g5_budget_guard(settings):
    b = BudgetGuard(settings)
    assert b.charge("d1", 10_000)
    assert not b.charge("d1", settings.budget.max_tokens_per_doc)


def test_arbiter_near_tie_escalates_and_keeps_relevant(ctx):
    cls = Classification(relevant=True, confidence=0.56, reasoning="", prompt_version="x")
    final, c = ctx.arbiter.resolve_relevance(cls, critic_relevant=False, critic_conf=0.6, evidence=None)
    assert final is True and c.resolution == "escalated"


def test_arbiter_evidence_wins(ctx):
    cls = Classification(relevant=True, confidence=0.9, reasoning="", prompt_version="x")
    final, c = ctx.arbiter.resolve_relevance(cls, False, 0.9, "exclusion signal in source: ['mortgage']")
    assert final is False and c.resolution == "evidence"


def test_arbiter_weighted_vote_recovers_false_negative(ctx):
    cls = Classification(relevant=False, confidence=0.55, reasoning="", prompt_version="x")
    final, c = ctx.arbiter.resolve_relevance(cls, True, 0.9, None)
    assert final is True and c.resolution == "weighted_vote"


def test_route_lane_escalated_conflict_goes_low(ctx):
    from regwatch.schemas import Conflict
    c = Conflict(kind="relevance", between=("a", "b"), positions={}, resolution="escalated", outcome="")
    lane, why = route_lane(0.99, 0.99, [c], ctx.settings, random.Random(1))
    assert lane == "low" and "conflict" in why


def test_spot_check_routes_some_high_confidence_items_to_humans(ctx):
    ctx.settings.thresholds.spot_check_rate = 0.10
    rng = random.Random(42)
    lanes = [route_lane(0.99, 0.99, [], ctx.settings, rng)[0] for _ in range(1000)]
    assert 60 <= lanes.count("low") <= 140


def test_circuit_breaker():
    cb = CircuitBreaker(threshold=3)
    for _ in range(3):
        cb.record("cbe", False)
    assert not cb.allows("cbe")
    cb.record("cbe", True)
    assert cb.allows("cbe")


def test_audit_chain_detects_tampering(ctx):
    for i in range(5):
        ctx.audit.append("agent:x", "step", f"d{i}", {"i": i})
    ok, n = ctx.audit.verify()
    assert ok and n == 5
    lines = ctx.audit.path.read_text().splitlines()
    rec = json.loads(lines[2])
    rec["payload"]["i"] = 99
    lines[2] = json.dumps(rec)
    ctx.audit.path.write_text("\n".join(lines) + "\n")
    ok, _ = ctx.audit.verify()
    assert not ok
