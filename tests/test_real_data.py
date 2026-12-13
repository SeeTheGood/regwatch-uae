"""Tests on the real-data sample and the live (Tavily) watcher."""

import io
import json

import pytest

from regwatch.agents import SourceConfig, load_sources
from regwatch.agents.monitoring import SourceUnavailable, TavilyClient, _parse_date
from regwatch.config import DATA_DIR, kw_in
from regwatch.orchestrator import Pipeline, evaluate, load_labels
from regwatch.reviewers import SimulatedReviewer

REAL = DATA_DIR / "real"


@pytest.fixture
def real_cycle(ctx):
    labels = load_labels(REAL / "sources")
    pipe = Pipeline(ctx, sources=load_sources(REAL / "sources.json"))
    return pipe.run_cycle(SimulatedReviewer(labels)), labels


def test_real_sample_meets_recall_and_extraction(ctx, real_cycle):
    cycle, labels = real_cycle
    ev = evaluate(cycle, ctx, labels)
    assert ev["SC1_relevance_recall"] >= 0.95
    assert ev["SC2_citation_accuracy_of_tasks"] >= 0.99
    assert ev["obligation_extraction_recall"] >= 0.85
    assert ev["audit_chain_intact"]


def test_no_approved_relevant_item_without_a_task(real_cycle):
    cycle, labels = real_cycle
    for r in cycle["results"]:
        if r.get("outcome") == "tasks_created":
            assert r["tasks"], r["doc"]["doc_id"]


def test_approved_item_with_no_obligations_gets_manual_task(ctx, reviewer, docs):
    doc = docs["cbuae"].model_copy(update={
        "doc_id": "NO-OBL", "title": docs["cbuae"].title + " (summary)",
        "articles": [a.model_copy(update={"text": "Licensed financial institutions publish Key Facts Statements for retail products."})
                     for a in docs["cbuae"].articles]})
    pipe = Pipeline(ctx, sources=[])
    _, stored = ctx.store.upsert(doc)
    r = pipe.process_document(stored, SimulatedReviewer({"NO-OBL": {"relevant": True}}))
    assert [t["obl_id"] for t in r["tasks"]] == ["manual"]


def test_keywords_match_word_starts_only():
    assert kw_in("AML/CFT controls", "aml")
    assert not kw_in("Gamla Stan", "aml")               # no match inside a word
    assert kw_in("sustainability-linked loans", "sustainab")
    assert kw_in("يجب على البنوك الاحتفاظ بسجل التعهيد", "التعهيد")   # Arabic keyword


class _FakeResp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_tavily_client_maps_results_to_documents():
    payload = {"results": [{"url": "https://rulebook.centralbank.ae/x", "title": "CBUAE standards",
                            "published_date": "Tue, 17 Dec 2024 00:00:00 GMT",
                            "raw_content": "Licensed financial institutions should do A properly.\n\n"
                                           "Licensed financial institutions must keep records of B."}]}
    seen = {}

    def opener(req, timeout):
        seen["auth"] = req.headers.get("Authorization")
        seen["body"] = json.loads(req.data)
        return _FakeResp(json.dumps(payload).encode())

    cfg = SourceConfig("cbuae-live", "CBUAE", "AE", "home", "tavily",
                       domain="rulebook.centralbank.ae", query="CBUAE consumer protection")
    items = TavilyClient(api_key="test-key", opener=opener).fetch(cfg)
    assert seen["body"]["include_domains"] == ["rulebook.centralbank.ae"]
    assert seen["auth"] == "Bearer test-key"
    assert items[0]["published"] == "2024-12-17"
    assert len(items[0]["articles"]) == 2 and items[0]["doc_id"].startswith("TAV-")


def test_tavily_without_key_is_a_handled_source_failure(monkeypatch):
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    cfg = SourceConfig("x", "X", "AE", "home", "tavily", domain="example.org")
    with pytest.raises(SourceUnavailable):
        TavilyClient().fetch(cfg)


def test_parse_date_formats():
    assert _parse_date("Mon, 08 Dec 2025 14:34:12 GMT") == "2025-12-08"
    assert _parse_date("2026-01-15") == "2026-01-15"
    assert _parse_date(None) is None
