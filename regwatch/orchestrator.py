"""Top-level pipeline: one monitoring cycle followed by a graph run per document."""

from __future__ import annotations

import json
import random
import shutil
import time
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from langgraph.types import Command

from .agents import Context, MonitoringLead, SourceConfig, load_sources
from .config import DATA_DIR, SOURCES_DIR, Settings
from .governance import Arbiter, BudgetGuard, CircuitBreaker, bias_report, evaluate_batch_alerts
from .graph import build_graph
from .llm import Reasoner, get_reasoner
from .memory import AuditLog, EpisodicMemory, PolicyIndex, RegulatoryStore, RelationshipMap
from .observability import Telemetry, trace
from .reviewers import Reviewer

REQUIRED_TRAIL = {"document_new", "classified", "relevance_checked"}


def load_labels(sources_dir: Path = SOURCES_DIR) -> dict[str, dict[str, Any]]:
    """Ground-truth labels from a dataset's feeds, for evaluation only."""
    labels = {}
    for p in sources_dir.glob("*.json"):
        for it in json.loads(p.read_text(encoding="utf-8"))["items"]:
            if "label" in it and "doc_id" in it:
                labels[it["doc_id"]] = it["label"]
    return labels


def build_context(settings: Settings | None = None, *, today: date = date(2026, 12, 13),
                  reasoner: Reasoner | None = None, fresh: bool = True, seed: int = 7,
                  echo: bool = True, faults: dict[str, str] | None = None) -> Context:
    """Wire settings, memory layers, telemetry, governance and the reasoner into one Context."""
    s = settings or Settings()
    if fresh and s.out_dir.exists():
        shutil.rmtree(s.out_dir)
    t = Telemetry(s.out_dir, echo=echo)
    policies = json.loads((DATA_DIR / "policies.json").read_text(encoding="utf-8"))
    return Context(settings=s, telemetry=t, reasoner=reasoner or get_reasoner(),
                   store=RegulatoryStore(), policies=PolicyIndex(policies),
                   relmap=RelationshipMap(), episodic=EpisodicMemory(),
                   audit=AuditLog(s.out_dir / "audit.jsonl"), budget=BudgetGuard(s),
                   arbiter=Arbiter(s, t),
                   breaker=CircuitBreaker(s.reliability.circuit_breaker_threshold),
                   today=today, rng=random.Random(seed), faults=faults or {},
                   jira_path=s.out_dir / "jira_tasks.json")


class Pipeline:
    """Runs a monitoring cycle: watchers, then one graph run per new document version."""
    def __init__(self, ctx: Context, sources: list[SourceConfig] | None = None):
        self.ctx = ctx
        self.sources = sources if sources is not None else load_sources()
        self.graph = build_graph(ctx)
        self.pending: dict[str, datetime] = {}

    def process_document(self, doc, reviewer: Reviewer) -> dict[str, Any]:
        """Run one document version through the graph, pausing at the human gate for the reviewer."""
        tid = f"{doc.doc_id}-v{doc.version}"
        cfg = {"configurable": {"thread_id": tid}}
        t0 = time.perf_counter()
        with trace(tid):
            result = self.graph.invoke({"doc": doc.model_dump(mode="json"), "path": []}, cfg)
            agent_s = time.perf_counter() - t0
            if "__interrupt__" in result:
                packet = result["__interrupt__"][0].value
                self.pending[tid] = datetime.now(timezone.utc)
                decision = reviewer.review(packet)
                self.pending.pop(tid, None)
                result = self.graph.invoke(Command(resume=decision), cfg)
            self.ctx.telemetry.metrics.observe("run.end_to_end", time.perf_counter() - t0)
            self.ctx.telemetry.metrics.observe("run.agents_only", agent_s)
        return {**result, "thread_id": tid}

    def check_approval_sla(self, now: datetime | None = None) -> int:
        """Raise APPROVAL_SLA_BREACH for items waiting longer than the SLA; returns how many."""
        now = now or datetime.now(timezone.utc)
        sla = timedelta(hours=self.ctx.settings.alerts.approval_sla_hours)
        late = [t for t, ts in self.pending.items() if now - ts > sla]
        for t in late:
            self.ctx.telemetry.alerts.raise_alert("warning", "APPROVAL_SLA_BREACH",
                                                  f"{t} waiting for approval > {sla}", subject=t)
        return len(late)

    def run_cycle(self, reviewer: Reviewer) -> dict[str, Any]:
        """One full cycle over all sources; returns results, alerts and the evaluation report."""
        t0 = time.perf_counter()
        mon = MonitoringLead(self.ctx, self.sources).run()
        results = [self.process_document(d, reviewer) for d in mon["documents"]]
        evaluate_batch_alerts(self.ctx.telemetry, self.ctx.settings)
        self.check_approval_sla()
        self.ctx.telemetry.metrics.observe("cycle", time.perf_counter() - t0)
        self.ctx.telemetry.dump()
        return {"monitoring": mon, "results": results}


def evaluate(cycle: dict[str, Any], ctx: Context, labels: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Scores a cycle against the success criteria (SC1-SC5)."""
    tp = fp = fn = tn = 0
    per_lang: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for r in cycle["results"]:
        doc = r["doc"]
        truth = labels.get(doc["doc_id"], {}).get("relevant")
        if truth is None:
            continue
        predicted = r.get("outcome") != "archived"
        if truth and predicted:
            tp += 1
            per_lang[doc["language"]]["tp"] += 1
        elif truth and not predicted:
            fn += 1
            per_lang[doc["language"]]["fn"] += 1
        elif not truth and predicted:
            fp += 1
        else:
            tn += 1
    exp = got = 0
    for r in cycle["results"]:
        want = labels.get(r["doc"]["doc_id"], {}).get("obligations")
        if want is not None:
            exp += want
            got += min(want, len((r.get("analysis") or {}).get("obligations", [])))
    m = ctx.telemetry.metrics.counters
    checked = m.get("citations_checked", 0)
    failed_final = m.get("citations_failed_final", 0)
    ok_chain, n_records = ctx.audit.verify()
    complete = 0
    for r in cycle["results"]:
        trail = set(ctx.audit.trail(r["doc"]["doc_id"]))
        needed = set(REQUIRED_TRAIL)
        if r.get("outcome") in ("tasks_created", "rejected"):
            needed |= {"verified", "sent_for_approval"}
        if r.get("degraded"):
            needed = {"document_new", "sent_for_approval"}
        trail_ok = needed <= trail or (needed - {"document_new"}) <= trail  # amended versions
        complete += int(trail_ok)
    lat = ctx.telemetry.metrics.summary()["latency"]
    return {
        "SC1_relevance_recall": round(tp / (tp + fn), 3) if tp + fn else None,
        "relevance_precision": round(tp / (tp + fp), 3) if tp + fp else None,
        "SC2_citation_accuracy_of_tasks": round((checked - failed_final) / checked, 3) if checked else None,
        "SC3_agent_time_p95_ms": lat.get("run.agents_only", {}).get("p95_ms"),
        "SC5_audit_complete": f"{complete}/{len(cycle['results'])}",
        "obligation_extraction_recall": round(got / exp, 3) if exp else None,
        "low_lane_share": round(m.get("lane_low", 0) / m["assessments"], 3) if m.get("assessments") else None,
        "audit_chain_intact": ok_chain,
        "audit_records": n_records,
        "confusion": {"tp": tp, "fp": fp, "fn": fn, "tn": tn},
        "bias": bias_report(per_lang),
    }
