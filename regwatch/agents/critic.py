"""Critic: independent verification (F6).

The critic never trusts the producing agents. It re-reads the source and:
  * checks relevance with its own, different method (second look),
  * checks every citation exists and the quote appears verbatim,
  * checks deadlines against the effective date,
  * scores overall confidence and decides the review lane.
"""

from __future__ import annotations

from typing import Any

from ..config import EXCLUSIONS, GENERAL, REGIMES, has_obligation_language, kw_count, kw_in
from ..governance import check_tool, is_urgent, route_lane
from ..schemas import Analysis, Classification, Conflict, Document, Finding, Mapping, Verification
from .base import Context, agent_step


def independent_relevance(doc: Document, ctx: Context) -> tuple[bool, float, str | None]:
    """Second-look relevance check (used on every document, including those the
    classifier rejected, to catch false negatives)."""
    text = (doc.title + " " + doc.full_text()).lower()
    excl = [e for e in EXCLUSIONS if kw_in(text, e)]
    if excl:
        return False, 0.9, f"exclusion signal in source: {excl}"
    if doc.country not in ctx.settings.firm.countries:
        return False, 0.9, f"exclusion: country {doc.country} out of scope"
    distinct = {r for r, kws in REGIMES.items() if any(kw_in(text, k) for k in kws)}
    n_hits = sum(kw_count(text, k) for kws in REGIMES.values() for k in kws)
    # v4 deny-list: an in-scope publication with obligation language is relevant
    # even when its topic is outside the taxonomy.
    n_obl = has_obligation_language(text, doc.language)
    relevant = (n_hits >= 2 and bool(distinct)) or n_obl >= 1
    conf = round(min(0.95, 0.6 + 0.1 * min(n_hits + n_obl, 3)), 3) if relevant else 0.6
    return relevant, conf, None


@agent_step("relevance_check")
def relevance_check(state: dict[str, Any], ctx: Context) -> dict[str, Any]:
    """Second-look relevance check on every document; the Arbiter resolves any disagreement."""
    doc = Document.model_validate(state["doc"])
    check_tool("critic", "read_document")
    cls = Classification.model_validate(state["classification"])
    c_rel, c_conf, evidence = independent_relevance(doc, ctx)
    conflicts = list(state.get("conflicts", []))
    final = cls.relevant
    if c_rel != cls.relevant:
        final, conflict = ctx.arbiter.resolve_relevance(cls, c_rel, c_conf, evidence)
        conflicts.append(conflict.model_dump())
        ctx.telemetry.metrics.inc("conflicts", label=f"relevance/{conflict.resolution}")
        ctx.audit.append("arbiter", "conflict_resolved", doc.doc_id, conflict.model_dump())
    ctx.audit.append("agent:critic", "relevance_checked", doc.doc_id,
                     {"classifier": cls.relevant, "critic": c_rel, "final": final})
    return {"relevant": final, "conflicts": conflicts}


@agent_step("critic")
def critic(state: dict[str, Any], ctx: Context) -> dict[str, Any]:
    """Independent verification: every quote must be verbatim in the source; sets confidence, lane and urgency."""
    doc = Document.model_validate(state["doc"])
    check_tool("critic", "read_document")
    cls = Classification.model_validate(state["classification"])
    analysis = Analysis.model_validate(state["analysis"])
    mapping = Mapping.model_validate(state["mapping"])
    articles = {a.ref: a.text for a in doc.articles}
    findings: list[Finding] = []
    ok = failed = 0
    for o in analysis.obligations:
        src = articles.get(o.citation.article)
        if src is None:
            failed += 1
            findings.append(Finding(severity="error", check="citation_exists", obl_id=o.obl_id,
                                    detail=f"{o.citation.article} not found in source"))
        elif o.citation.quote_src not in src:
            failed += 1
            findings.append(Finding(severity="error", check="quote_verbatim", obl_id=o.obl_id,
                                    detail="quoted text does not appear verbatim in the source"))
        else:
            ok += 1
        if o.deadline != doc.effective_date:
            findings.append(Finding(severity="warning", check="deadline", obl_id=o.obl_id,
                                    detail="deadline differs from the effective date"))
    for g in mapping.gaps:
        findings.append(Finding(severity="warning", check="policy_gap", obl_id=g,
                                detail="no internal policy, control or feature matched"))
    if not analysis.obligations:
        findings.append(Finding(severity="warning", check="no_obligations",
                                detail="relevant document but no obligations extracted"))

    conflicts = [Conflict.model_validate(c) for c in state.get("conflicts", [])]
    rework = state.get("rework_count", 0)
    if failed:
        conflict = ctx.arbiter.citation_conflict(failed, rework)
        conflicts.append(conflict)
        ctx.telemetry.metrics.inc("conflicts", label=f"citation/{conflict.resolution}")
        ctx.audit.append("arbiter", "conflict_resolved", doc.doc_id, conflict.model_dump())
        if conflict.resolution == "rework":
            return {"rework_count": rework + 1, "needs_rework": True,
                    "conflicts": [c.model_dump() for c in conflicts]}
        # Escalated: drop the unverifiable obligations so they can never become tasks.
        bad = {f.obl_id for f in findings if f.check in ("citation_exists", "quote_verbatim")}
        analysis = Analysis(obligations=[o for o in analysis.obligations if o.obl_id not in bad],
                            reasoning=analysis.reasoning + f" Removed unverifiable: {sorted(bad)}.",
                            prompt_version=analysis.prompt_version)
        failed = 0

    total = ok + failed
    cite_ratio = ok / total if total else 0.5
    conf = round(0.5 * cite_ratio + 0.2 * cls.confidence + 0.3 * mapping.confidence, 3)
    lane, why = route_lane(conf, cls.confidence, conflicts, ctx.settings, ctx.rng)
    if state.get("degraded"):
        lane, why = "low", "degraded run (agent error or budget)"
    elif cls.regimes == [GENERAL]:
        lane, why = "low", "topic outside the known taxonomy (General lane): human classifies"
    urgent = is_urgent(doc, ctx.today, ctx.settings)
    v = Verification(confidence=conf, citations_ok=ok, citations_failed=failed,
                     relevance_agrees=not any(c.kind == "relevance" for c in conflicts),
                     findings=findings, lane=lane, urgent=urgent,
                     prompt_version=ctx.settings.prompt_versions["critic"])
    m = ctx.telemetry.metrics
    m.inc("assessments")
    m.inc(f"lane_{lane}")
    m.inc("citations_checked", total)
    m.inc("citations_failed_final", failed)
    if urgent:
        m.inc("urgent")
        ctx.telemetry.alerts.raise_alert(
            "info", "URGENT_CHANGE",
            f"{doc.source}: '{doc.title}' effective {doc.effective_date} (<= "
            f"{ctx.settings.thresholds.urgent_days} days)", subject=doc.doc_id)
    ctx.audit.append("agent:critic", "verified", doc.doc_id,
                     {"confidence": conf, "lane": lane, "reason": why, "ok": ok,
                      "findings": len(findings)})
    return {"verification": v.model_dump(), "lane_reason": why, "needs_rework": False,
            "analysis": analysis.model_dump(mode="json"),
            "conflicts": [c.model_dump() for c in conflicts]}
