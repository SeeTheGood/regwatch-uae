"""System-level tests: agents collaborating through the orchestrator graph."""

import json

from regwatch.orchestrator import Pipeline, evaluate


def test_full_cycle_meets_success_criteria(ctx, reviewer, labels):
    pipe = Pipeline(ctx)
    cycle = pipe.run_cycle(reviewer)
    ev = evaluate(cycle, ctx, labels)
    assert ev["SC1_relevance_recall"] >= 0.95
    assert ev["SC2_citation_accuracy_of_tasks"] >= 0.99
    assert ev["audit_chain_intact"] is True
    done, total = map(int, ev["SC5_audit_complete"].split("/"))
    assert done == total
    assert ev["bias"]["max_gap"] <= 0.10          # no language performs much worse


def test_tasks_only_after_approval_and_never_for_rejected(ctx, reviewer):
    cycle = Pipeline(ctx).run_cycle(reviewer)
    for r in cycle["results"]:
        if r.get("outcome") in ("archived", "rejected"):
            assert not r.get("tasks")
        if r.get("tasks"):
            assert r["decision"]["action"] in ("approve", "edit")
            assert "human_gate" in r["path"] and r["path"].index("human_gate") < r["path"].index("task_agent")


def test_duplicate_feed_item_processed_once(ctx, reviewer):
    cycle = Pipeline(ctx).run_cycle(reviewer)
    ids = [r["doc"]["doc_id"] for r in cycle["results"]]
    assert "SYN-UAELEG-MIRROR-0917" not in ids
    assert cycle["monitoring"]["duplicates"] == 1


def test_amended_document_creates_new_version(ctx, reviewer):
    cycle = Pipeline(ctx).run_cycle(reviewer)
    dfsa = [r for r in cycle["results"] if r["doc"]["doc_id"] == "SYN-DFSA-NOTICE-2026-03"]
    assert [r["doc"]["version"] for r in dfsa] == [1, 2]
    assert ctx.store.diff_effective_date("SYN-DFSA-NOTICE-2026-03")[1].isoformat() == "2027-07-01"


def test_second_cycle_is_idempotent(ctx, reviewer):
    pipe = Pipeline(ctx)
    pipe.run_cycle(reviewer)
    n_tasks = len(json.loads(ctx.jira_path.read_text()))
    c2 = pipe.run_cycle(reviewer)
    assert c2["results"] == []
    assert len(json.loads(ctx.jira_path.read_text())) == n_tasks


def test_urgent_items_get_p1_priority_and_alert(ctx, reviewer):
    cycle = Pipeline(ctx).run_cycle(reviewer)
    sama = next(r for r in cycle["results"] if r["doc"]["doc_id"] == "SYN-SAMA-CIRC-2026-05")
    assert all(t["priority"] == "P1" for t in sama["tasks"])
    assert any(a["rule"] == "URGENT_CHANGE" for a in ctx.telemetry.alerts.items)


def test_human_feedback_changes_later_classification(ctx, reviewer):
    """Episodic memory: after a reviewer rejects the SCA item, a similar
    publication is classified as not relevant next time (CM8)."""
    pipe = Pipeline(ctx)
    pipe.run_cycle(reviewer)
    sca = ctx.store.latest("SYN-SCA-DEC-2026-14")
    similar = sca.model_copy(update={"doc_id": "SYN-SCA-DEC-2027-02",
                                     "title": sca.title + " (تحديث)"})
    from regwatch.agents import classifier
    out = classifier({"doc": similar.model_dump(mode="json")}, ctx)["classification"]
    assert out["relevant"] is False
    assert "feedback -1" in out["reasoning"]


def test_structured_logs_have_trace_ids(ctx, reviewer):
    Pipeline(ctx).run_cycle(reviewer)
    recs = [json.loads(x) for x in (ctx.settings.out_dir / "logs.jsonl").read_text().splitlines()]
    steps = [r for r in recs if r["event"] == "step_done"]
    assert steps and all(r["trace_id"] != "-" for r in steps)


def test_sent_for_approval_logged_once_per_review(ctx, reviewer):
    """Resuming an interrupted run must not log the approval request twice."""
    from collections import Counter
    cycle = Pipeline(ctx).run_cycle(reviewer)
    reviews = Counter(r["doc"]["doc_id"] for r in cycle["results"] if "human_gate" in r["path"])
    for doc_id, n in reviews.items():
        assert ctx.audit.trail(doc_id).count("sent_for_approval") == n
