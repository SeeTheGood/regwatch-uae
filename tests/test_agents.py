"""Unit tests: each agent on its own."""

from regwatch.agents import analyst, classifier, critic, independent_relevance, mapper

from .conftest import base_state


def run_until_mapping(doc, ctx):
    s = base_state(doc)
    s |= classifier(s, ctx)
    s |= analyst(s, ctx)
    s |= mapper(s, ctx)
    return s


def test_classifier_relevant_consumer_protection_notice(docs, ctx):
    out = classifier(base_state(docs["cbuae"]), ctx)["classification"]
    assert out["relevant"] is True
    assert "Consumer protection" in out["regimes"]
    assert out["confidence"] >= 0.7
    assert out["reasoning"]                        # explainability (NF3)


def test_classifier_rejects_insurance_only_rule(docs, ctx):
    out = classifier(base_state(docs["takaful"]), ctx)["classification"]
    assert out["relevant"] is False


def test_classifier_multilingual(docs, ctx):
    for key, regime in [("cbuae_ar", "Outsourcing & third parties"),
                        ("dfsa", "Investment & securities conduct"),
                        ("sama", "Consumer protection"), ("vara", "AML/CFT")]:
        out = classifier(base_state(docs[key]), ctx)["classification"]
        assert out["relevant"], key
        assert regime in out["regimes"], key


def test_analyst_extracts_cited_obligations_in_arabic(docs, ctx):
    s = base_state(docs["cbuae_ar"])
    s |= classifier(s, ctx)
    obls = analyst(s, ctx)["analysis"]["obligations"]
    assert len(obls) == 3
    for o in obls:
        assert o["citation"]["article"] in {"المادة 4", "المادة 9"}
        assert o["citation"]["quote_src"] in docs["cbuae_ar"].full_text()   # original language
        assert "يجب" in o["citation"]["quote_src"]                          # Arabic quote kept
        assert "يجب" not in o["summary_en"] and o["summary_en"].startswith(("Banks", "The"))  # English
        assert o["deadline"] == "2027-06-30"


def test_mapper_uses_host_country_scope(docs, ctx):
    s = run_until_mapping(docs["sama"], ctx)
    ids = {h["policy_id"] for h in s["mapping"]["hits"]}
    assert "KSA-CONSUMER-ADD" in ids                # Saudi branch local feature
    assert "DIFC-PROMO-ADD" not in ids              # other host jurisdiction excluded
    assert not s["mapping"]["gaps"]


def test_mapper_home_rule_maps_to_group_controls(docs, ctx):
    s = run_until_mapping(docs["cbuae_ar"], ctx)
    ids = {h["policy_id"] for h in s["mapping"]["hits"]}
    assert {"CTRL-OUTSOURCE-REG", "POL-OUTSOURCING"} <= ids
    assert all(h["scope"] == "group" for h in s["mapping"]["hits"])


def test_critic_passes_clean_assessment(docs, ctx):
    s = run_until_mapping(docs["cbuae"], ctx)
    v = critic(s, ctx)["verification"]
    assert v["citations_failed"] == 0 and v["citations_ok"] == 3
    assert v["urgent"] is True                      # effective within 90 days
    assert v["lane"] == "high"


def test_critic_catches_invented_quote(docs, ctx):
    ctx.faults[docs["cbuae"].doc_id] = "corrupt_citation_once"
    s = run_until_mapping(docs["cbuae"], ctx)
    out = critic(s, ctx)
    assert out["needs_rework"] is True
    assert out["conflicts"][-1]["kind"] == "citation"


def test_independent_relevance_finds_exclusion(docs, ctx):
    rel, conf, evidence = independent_relevance(docs["bcbs"], ctx)
    assert rel is False and "exclusion" in evidence
