"""Edge cases and failure modes: graceful degradation instead of crashes."""

import json
from datetime import datetime, timedelta, timezone

from regwatch.agents import SourceConfig
from regwatch.llm import LLMReasoner, MockReasoner
from regwatch.orchestrator import Pipeline
from regwatch.reviewers import SimulatedReviewer


def _rules(ctx):
    return [a["rule"] for a in ctx.telemetry.alerts.items]


def test_agent_crash_degrades_to_manual_task(ctx, reviewer):
    ctx.faults["SYN-CBUAE-CPN-2026-14"] = "crash_analyst"
    cycle = Pipeline(ctx).run_cycle(reviewer)
    r = next(x for x in cycle["results"] if x["doc"]["doc_id"] == "SYN-CBUAE-CPN-2026-14")
    assert r["degraded"] and "human_gate" in r["path"] and "mapper" not in r["path"]
    assert [t["obl_id"] for t in r["tasks"]] == ["manual"]           # no unverified obligations
    assert "AGENT_FAILURE" in _rules(ctx)
    others = [x for x in cycle["results"] if x["doc"]["doc_id"] != "SYN-CBUAE-CPN-2026-14"]
    assert all(not x.get("degraded") for x in others)                 # fault isolation


def test_persistent_hallucination_is_escalated_and_removed(ctx, reviewer):
    ctx.faults["SYN-CBUAE-CIR-2026-09"] = "corrupt_citation_always"
    cycle = Pipeline(ctx).run_cycle(reviewer)
    r = next(x for x in cycle["results"] if x["doc"]["doc_id"] == "SYN-CBUAE-CIR-2026-09")
    kinds = [(c["kind"], c["resolution"]) for c in r["conflicts"]]
    assert ("citation", "rework") in kinds and ("citation", "escalated") in kinds
    assert r["verification"]["lane"] == "low"
    quotes = [o["citation"]["quote_src"] for o in r["analysis"]["obligations"]]
    assert all("unless otherwise agreed" not in q for q in quotes)
    assert all(not t["obl_id"].endswith("-O1") for t in r["tasks"])


def test_source_outage_opens_circuit_after_three_cycles(ctx, reviewer):
    pipe = Pipeline(ctx)
    for _ in range(3):
        pipe.run_cycle(reviewer)
    assert not ctx.breaker.allows("cbe")
    assert "CIRCUIT_OPEN" in _rules(ctx)
    c4 = pipe.run_cycle(reviewer)
    assert c4["monitoring"]["sources"]["cbe"] == "circuit_open"
    assert c4["monitoring"]["sources"]["cbuae"] == "ok"                # others unaffected


def test_malformed_item_is_skipped_with_alert(ctx, reviewer):
    cycle = Pipeline(ctx).run_cycle(reviewer)
    assert "SYN-SCA-BROKEN" not in [r["doc"]["doc_id"] for r in cycle["results"]]
    assert "MALFORMED_ITEM" in _rules(ctx)


def test_budget_exceeded_routes_to_human(ctx, reviewer):
    ctx.budget.max_tokens = 10
    cycle = Pipeline(ctx).run_cycle(reviewer)
    assert all(r["degraded"] for r in cycle["results"])
    assert "BUDGET_EXCEEDED" in _rules(ctx)


def test_approval_sla_breach_alert(ctx):
    pipe = Pipeline(ctx, sources=[])
    pipe.pending["X-v1"] = datetime.now(timezone.utc) - timedelta(hours=30)
    assert pipe.check_approval_sla() == 1
    assert "APPROVAL_SLA_BREACH" in _rules(ctx)


def test_high_override_rate_raises_alert(ctx, labels):
    strict = SimulatedReviewer({k: {"relevant": False} for k in labels})   # rejects everything
    Pipeline(ctx).run_cycle(strict)
    assert "HUMAN_OVERRIDE_RATIO" in _rules(ctx)
    # Every item was rejected, so no task may exist in Jira.
    assert not ctx.jira_path.exists() or json.loads(ctx.jira_path.read_text()) == []


def test_no_sources_no_crash(ctx, reviewer):
    c = Pipeline(ctx, sources=[]).run_cycle(reviewer)
    assert c["results"] == []


def test_missing_feed_file_is_handled(ctx, reviewer):
    src = [SourceConfig("ghost", "Ghost regulator", "OM", "host", "rss", "does-not-exist.json")]
    c = Pipeline(ctx, sources=src).run_cycle(reviewer)
    assert c["monitoring"]["sources"]["ghost"] == "failed"
    assert "SOURCE_DOWN" in _rules(ctx)


def test_llm_failure_falls_back_to_mock(docs, ctx):
    class BrokenLLM(LLMReasoner):
        def __init__(self):                      # no network client
            self.fallbacks = 0

        def _ask(self, system, user):
            raise TimeoutError("model unavailable")

    llm = BrokenLLM()
    out = llm.classify(docs["cbuae"], ctx.settings.firm, [])
    assert out == MockReasoner().classify(docs["cbuae"], ctx.settings.firm, [])
    assert llm.fallbacks == 1
