"""v4: relevance is a deny-list. Requirements are flagged whatever their topic,
not only the core consumer-protection / outsourcing / AML regimes."""
from datetime import date

import pytest

from regwatch.agents import classifier
from regwatch.agents.critic import independent_relevance
from regwatch.config import GENERAL
from regwatch.orchestrator import Pipeline
from regwatch.reviewers import SimulatedReviewer
from regwatch.schemas import Document

from .conftest import base_state


def make_doc(doc_id, text, *, title, source="CBUAE", country="AE", level="home",
             language="en", effective=date(2027, 9, 1)) -> Document:
    return Document.model_validate({
        "doc_id": doc_id, "source": source, "country": country, "level": level,
        "language": language, "title": title, "published": "2026-12-01",
        "effective_date": effective.isoformat(),
        "url": f"https://example.org/test/{doc_id}",
        "articles": [{"ref": "Point 1", "text": text}],
    })


# Topics outside the original 4-regime taxonomy, each from an in-scope regulator.
NEW_TOPICS = [
    ("ISLAMIC", "Islamic banking", "CBUAE", "AE", "home", "ar",
     "تعميم بشأن الرقابة الشرعية الداخلية",
     "يجب على البنوك الإسلامية تعيين لجنة رقابة شرعية داخلية تتبع معايير الهيئة العليا الشرعية."),
    ("CAPITAL", "Capital & liquidity", "CBUAE", "AE", "home", "en",
     "Amendments to the liquidity coverage ratio standards",
     "Banks must report the liquidity coverage ratio to the Central Bank every month."),
    ("TAX", "Tax reporting", "SCA", "AE", "home", "en",
     "Common Reporting Standard notice for brokers",
     "Reporting financial institutions shall file Common Reporting Standard returns annually."),
    ("SANC", "Sanctions", "CBUAE", "AE", "home", "en",
     "Targeted financial sanctions: implementation without delay",
     "Licensed financial institutions must apply an asset freeze within 24 hours of a listing."),
    ("ESG", "ESG & climate", "DFSA", "DIFC", "host", "en",
     "Climate-related financial risk management",
     "Authorised Firms should integrate climate-related financial risks into their risk management."),
]


@pytest.mark.parametrize("key,regime,source,country,level,lang,title,text", NEW_TOPICS)
def test_new_regulatory_topics_are_flagged(ctx, key, regime, source, country, level, lang,
                                           title, text):
    doc = make_doc(f"T-{key}", text, title=title, source=source, country=country,
                   level=level, language=lang)
    cls = classifier(base_state(doc), ctx)["classification"]
    assert cls["relevant"] is True, cls["reasoning"]
    assert regime in cls["regimes"]
    assert independent_relevance(doc, ctx)[0] is True       # critic agrees


def test_unknown_topic_goes_to_general_lane_and_human_review(ctx):
    """A requirement matching no known regime is still flagged, labelled
    'General', routed to the low-confidence lane and gets a triage task."""
    doc = make_doc("T-GENERAL",
                   "Banks must notify the Central Bank of any change of their registered "
                   "office within ten working days.",
                   title="Notification of changes to registration details")
    reviewer = SimulatedReviewer({})                            # approves
    out = Pipeline(ctx, sources=[]).process_document(doc, reviewer)
    assert out["classification"]["relevant"] is True
    assert out["classification"]["regimes"] == [GENERAL]
    assert out["verification"]["lane"] == "low"
    assert "General lane" in out["lane_reason"]
    assert len(reviewer.seen) == 1                              # a human saw it
    assert out["tasks"], "approved requirement must become a task"
    assert out["tasks"][0]["owner"] == "compliance-triage"


@pytest.mark.parametrize("title,text,country", [
    # deny-list: other sector only
    ("Guidance for insurance companies",
     "Insurance companies must review their claims handling annually.", "AE"),
    # out-of-scope country (firm has no licence there)
    ("SEC customer protection rule update",
     "Broker-dealers must reconcile customer reserve accounts daily.", "US"),
    # no obligation and no regime: news, not a requirement
    ("CBUAE publishes its 2026 annual report",
     "The Central Bank today published its annual report describing its activities in 2026.", "AE"),
])
def test_deny_list_still_drops_out_of_scope_items(ctx, title, text, country):
    doc = make_doc("T-OUT", text, title=title, country=country)
    cls = classifier(base_state(doc), ctx)["classification"]
    assert cls["relevant"] is False, cls["reasoning"]
