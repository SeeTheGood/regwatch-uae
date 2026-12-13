"""Analysis team: Classifier, Analyst and Policy mapper."""

from __future__ import annotations

from typing import Any

from ..config import REGIMES, kw_in
from ..governance import check_tool, redact_pii
from ..llm import estimate_tokens
from ..memory import obligation_query
from ..schemas import (Analysis, Citation, Classification, Document, Mapping, Obligation,
                       PolicyHit)
from .base import Context, agent_step


def _doc(state: dict[str, Any]) -> Document:
    return Document.model_validate(state["doc"])


def _charge(ctx: Context, doc: Document, text: str) -> bool:
    ok = ctx.budget.charge(doc.doc_id, estimate_tokens(text))
    if not ok:
        ctx.telemetry.alerts.raise_alert("warning", "BUDGET_EXCEEDED",
                                         f"{doc.doc_id} over token budget; sent to human only",
                                         subject=doc.doc_id)
    return ok


@agent_step("classifier")
def classifier(state: dict[str, Any], ctx: Context) -> dict[str, Any]:
    """Classifier agent: relevance, regimes and business lines with confidence and reasoning (F3)."""
    doc = _doc(state)
    check_tool("classifier", "read_document")
    check_tool("classifier", "read_episodic")
    if not _charge(ctx, doc, doc.title + doc.full_text()):
        return {"degraded": True, "errors": state.get("errors", []) + ["budget exceeded"]}
    examples = ctx.episodic.similar(doc.title)
    raw = ctx.reasoner.classify(doc, ctx.settings.firm, examples)
    cls = Classification(**raw, prompt_version=ctx.settings.prompt_versions["classifier"])
    ctx.telemetry.metrics.inc("classified")
    ctx.audit.append("agent:classifier", "classified", doc.doc_id, cls.model_dump())
    return {"classification": cls.model_dump()}


@agent_step("analyst")
def analyst(state: dict[str, Any], ctx: Context) -> dict[str, Any]:
    """Analyst agent: obligations with exact source-language quotes and English summaries (F4)."""
    doc = _doc(state)
    check_tool("analyst", "read_document")
    rework = state.get("rework_count", 0)
    raw = ctx.reasoner.extract(doc)
    # Fault injection: simulate a model inventing a quote (hallucination).
    fault = ctx.faults.get(doc.doc_id)
    if raw and (fault == "corrupt_citation_always" or (fault == "corrupt_citation_once" and rework == 0)):
        raw[0] = {**raw[0], "quote_src": raw[0]["quote_src"] + " (unless otherwise agreed)"}
    if fault == "crash_analyst":
        raise RuntimeError("model endpoint timeout")

    regimes = state["classification"]["regimes"]
    obligations = []
    for i, o in enumerate(raw, 1):
        affected = sorted({r for r in regimes
                           if any(kw_in(o["quote_src"] + " " + o["summary_en"], k) for k in REGIMES.get(r, []))}
                          or set(regimes))
        obligations.append(Obligation(
            obl_id=f"{doc.doc_id}-O{i}",
            summary_en=redact_pii(o["summary_en"]),
            citation=Citation(doc_id=doc.doc_id, article=o["article"], quote_src=o["quote_src"],
                              url=doc.url),
            deadline=doc.effective_date,
            affected=affected))
    analysis = Analysis(obligations=obligations,
                        reasoning=f"{len(obligations)} obligation sentences found in "
                                  f"{len(doc.articles)} articles ({doc.language}).",
                        prompt_version=ctx.settings.prompt_versions["analyst"])
    ctx.telemetry.metrics.inc("obligations_extracted", len(obligations))
    ctx.audit.append("agent:analyst", "obligations_extracted", doc.doc_id,
                     {"count": len(obligations), "rework": rework})
    return {"analysis": analysis.model_dump(mode="json")}


@agent_step("mapper")
def mapper(state: dict[str, Any], ctx: Context) -> dict[str, Any]:
    """Policy mapper agent: affected policies, controls and product features, plus gaps (F5)."""
    doc = _doc(state)
    check_tool("mapper", "read_policy_index")
    analysis = Analysis.model_validate(state["analysis"])
    regimes = state["classification"]["regimes"]
    # Group-level policies always apply; host-country rules also hit local ones (F5).
    scope = ["group"] if doc.level.value in ("intl", "home") else ["group", doc.country]
    th = ctx.settings.thresholds.mapping_min_score
    hits: list[PolicyHit] = []
    gaps: list[str] = []
    top_scores = []
    for o in analysis.obligations:
        results = ctx.policies.search(obligation_query(o) + " " + " ".join(regimes), k=3,
                                      regimes=regimes, scope=scope)
        good = [(p, s) for p, s in results if s >= th]
        if not good:
            gaps.append(o.obl_id)
            continue
        top_scores.append(good[0][1])
        for p, s in good[:2]:
            hits.append(PolicyHit(policy_id=p["policy_id"], title=p["title"], kind=p["kind"],
                                  owner=p["owner"], scope=p["scope"], score=s, obl_id=o.obl_id))
    covered = 1 - (len(gaps) / len(analysis.obligations)) if analysis.obligations else 0
    avg = sum(top_scores) / len(top_scores) if top_scores else 0
    conf = round(min(0.97, 0.45 + 0.35 * covered + 0.6 * avg), 3)
    mapping = Mapping(hits=hits, gaps=gaps, confidence=conf,
                      reasoning=f"{len(hits)} policy hits; {len(gaps)} gaps; scope={scope}.",
                      prompt_version=ctx.settings.prompt_versions["mapper"])
    ctx.telemetry.metrics.inc("policy_gaps", len(gaps))
    ctx.audit.append("agent:mapper", "impact_mapped", doc.doc_id,
                     {"hits": [h.policy_id for h in hits], "gaps": gaps, "confidence": conf})
    return {"mapping": mapping.model_dump()}
