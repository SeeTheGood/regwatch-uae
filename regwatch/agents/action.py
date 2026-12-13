"""Human gate support and the Task agent (F7, F8)."""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any

from ..governance import (check_tool, forbid_agent_close, require_approval,
                          require_verified_citations)
from ..schemas import Analysis, Decision, Document, Mapping, Task, Verification
from .base import Context, agent_step


def shorten(text: str, limit: int = 90) -> str:
    """Cuts at a word boundary and marks the cut, so titles never end mid-word."""
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    return text[:limit].rsplit(" ", 1)[0].rstrip(",;:") + "…"


def review_packet(state: dict[str, Any]) -> dict[str, Any]:
    """What the compliance officer sees in the review UI."""
    v = state.get("verification") or {}
    doc = state["doc"]
    return {
        "doc_id": doc["doc_id"],
        "title": doc["title"],
        "source": doc["source"],
        "published": doc.get("published"),
        "effective_date": doc.get("effective_date"),
        "lane": v.get("lane", "low"),
        "lane_reason": state.get("lane_reason", "degraded"),
        "confidence": v.get("confidence"),
        "urgent": v.get("urgent"),
        "obligations": (state.get("analysis") or {}).get("obligations", []),
        "mapping": state.get("mapping"),
        "findings": v.get("findings", []),
        "conflicts": state.get("conflicts", []),
        "errors": state.get("errors", []),
    }


def apply_decision(state: dict[str, Any], decision: Decision, ctx: Context) -> dict[str, Any]:
    """Validate and record the human decision; update episodic memory and the relationship map."""
    doc = Document.model_validate(state["doc"])
    t = ctx.telemetry
    t.metrics.inc("human_decisions")
    t.metrics.inc("human_decisions", label=decision.action)
    if decision.action != "approve":
        t.metrics.inc("human_override")
    regimes = (state.get("classification") or {}).get("regimes", [])
    ctx.episodic.record(doc, regimes, decision.action, decision.reviewer, decision.comment,
                        relevant_final=decision.action != "reject")
    if decision.action in ("approve", "edit") and state.get("mapping"):
        for h in Mapping.model_validate(state["mapping"]).hits:
            ctx.relmap.add(doc.doc_id, h.obl_id, h.policy_id, h.owner, decision.reviewer)
    ctx.audit.append(f"human:{decision.reviewer}", f"decision_{decision.action}", doc.doc_id,
                     decision.model_dump(mode="json"))
    update: dict[str, Any] = {"decision": decision.model_dump(mode="json")}
    if decision.edited_obligations is not None:
        a = Analysis.model_validate(state["analysis"])
        update["analysis"] = Analysis(obligations=decision.edited_obligations,
                                      reasoning=a.reasoning + " Edited by reviewer.",
                                      prompt_version=a.prompt_version).model_dump(mode="json")
    return update


@agent_step("task_agent")
def task_agent(state: dict[str, Any], ctx: Context) -> dict[str, Any]:
    """Create tasks only after an approve or edit decision (G1): owner, due date, priority, source link."""
    doc = Document.model_validate(state["doc"])
    decision = Decision.model_validate(state["decision"]) if state.get("decision") else None
    require_approval(decision)                                        # G1
    v = Verification.model_validate(state["verification"]) if state.get("verification") else None
    if not state.get("degraded"):
        require_verified_citations(v)                                 # G2
    check_tool("task_agent", "create_task")
    mapping = Mapping.model_validate(state["mapping"]) if state.get("mapping") else None
    urgent = bool(v and v.urgent)
    tasks: list[Task] = []
    if state.get("degraded") or not state.get("analysis"):
        # Degraded run: the agents could not produce a verified assessment, so the
        # approved item becomes one manual-assessment task (graceful degradation).
        # Unverified obligations never become tasks (G2).
        tasks.append(Task(task_id=f"REG-001-{doc.doc_id}-MANUAL", doc_id=doc.doc_id,
                          obl_id="manual", title=f"[{doc.source}] Manual assessment: {shorten(doc.title, 70)}",
                          owner="compliance-triage", due=decision.due,
                          priority=decision.priority or "P2", source_url=doc.url))
        state = {**state, "analysis": {"obligations": [], "reasoning": "", "prompt_version": "-"},
                 "mapping": None}
        mapping = None
    analysis = Analysis.model_validate(state["analysis"])
    for o in analysis.obligations:
        min_score = ctx.settings.thresholds.task_owner_min_score
        owners = sorted({h.owner for h in (mapping.hits if mapping else [])
                         if h.obl_id == o.obl_id and h.score >= min_score})
        owners = owners or ["compliance-triage"]           # gaps go to a triage owner
        for owner in owners:
            due = decision.due or ((o.deadline - timedelta(days=14)) if o.deadline else None)
            task = Task(task_id=f"REG-{len(tasks) + 1:03d}-{o.obl_id}", doc_id=doc.doc_id,
                        obl_id=o.obl_id, title=f"[{doc.source}] {shorten(o.summary_en)}",
                        owner=owner, due=due,
                        priority=decision.priority or ("P1" if urgent else "P2"),
                        source_url=o.citation.url)
            forbid_agent_close("agent", task.status)                   # G3
            tasks.append(task)
    if not tasks:
        # Approved as relevant but no obligation was extracted: never let it
        # disappear silently; a person assesses it manually.
        tasks.append(Task(task_id=f"REG-001-{doc.doc_id}-MANUAL", doc_id=doc.doc_id,
                          obl_id="manual", title=f"[{doc.source}] Manual assessment: {shorten(doc.title, 70)}",
                          owner="compliance-triage", due=decision.due,
                          priority=decision.priority or ("P1" if urgent else "P2"),
                          source_url=doc.url))
        ctx.telemetry.metrics.inc("manual_tasks_no_obligations")
    if ctx.jira_path:
        existing = json.loads(ctx.jira_path.read_text()) if ctx.jira_path.exists() else []
        known = {x["task_id"] for x in existing}
        existing += [t.model_dump(mode="json") for t in tasks if t.task_id not in known]
        ctx.jira_path.write_text(json.dumps(existing, indent=2, ensure_ascii=False))
    ctx.telemetry.metrics.inc("tasks_created", len(tasks))
    ctx.audit.append("agent:task_agent", "tasks_created", doc.doc_id,
                     {"tasks": [t.task_id for t in tasks]})
    return {"tasks": [t.model_dump(mode="json") for t in tasks]}
