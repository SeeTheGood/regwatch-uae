"""Performance benchmarks and scalability analysis.

1. Pipeline throughput for 50 / 200 / 1,000 documents (mock reasoner, so the
   numbers measure orchestration, governance and memory overhead, not model
   latency).
2. Watcher parallelism: 48 sources with 50 ms simulated network latency,
   1 / 4 / 8 / 16 workers.
3. Retrieval latency in the policy index for 10 / 100 / 1,000 policies.

    python benchmarks/benchmark.py
"""

from __future__ import annotations

import json
import random
import statistics
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from regwatch.agents import MonitoringLead, SourceConfig  # noqa: E402
from regwatch.config import SOURCES_DIR, Settings  # noqa: E402
from regwatch.memory import PolicyIndex  # noqa: E402
from regwatch.orchestrator import Pipeline, build_context, load_labels  # noqa: E402
from regwatch.reviewers import SimulatedReviewer  # noqa: E402
from regwatch.schemas import Document  # noqa: E402


def _templates() -> list[Document]:
    out = []
    for f in ["cbuae.json", "cbuae_ar.json", "dfsa.json", "sama.json", "vara.json", "bcbs.json"]:
        raw = json.loads((SOURCES_DIR / f).read_text(encoding="utf-8"))["items"][0]
        out.append(Document.model_validate({k: v for k, v in raw.items() if k != "label"}))
    return out


def bench_throughput(n: int) -> dict:
    s = Settings()
    s.out_dir = Path(tempfile.mkdtemp()) / "out"
    ctx = build_context(s, echo=False)
    pipe = Pipeline(ctx, sources=[])
    reviewer = SimulatedReviewer(load_labels())
    tpl = _templates()
    docs = []
    for i in range(n):
        d = tpl[i % len(tpl)]
        docs.append(d.model_copy(update={"doc_id": f"{d.doc_id}-B{i}", "title": f"{d.title} #{i}"}))
    t0 = time.perf_counter()
    for d in docs:
        _, stored = ctx.store.upsert(d)
        pipe.process_document(stored, reviewer)
    dt = time.perf_counter() - t0
    lat = ctx.telemetry.metrics.summary()["latency"]
    return {"docs": n, "seconds": round(dt, 2), "docs_per_s": round(n / dt, 1),
            "p50_ms_per_doc": lat["run.end_to_end"]["p50_ms"],
            "p95_ms_per_doc": lat["run.end_to_end"]["p95_ms"],
            "audit_records": len(ctx.audit.records())}


def bench_watchers(workers: int, n_sources: int = 48, latency: float = 0.05) -> dict:
    s = Settings()
    s.out_dir = Path(tempfile.mkdtemp()) / "out"
    s.reliability.watcher_workers = workers
    ctx = build_context(s, echo=False)
    sources = [SourceConfig(f"src{i}", f"Source {i}", "AE", "home", "rss", "cbe.json",
                            simulate_latency_s=latency) for i in range(n_sources)]
    t0 = time.perf_counter()
    MonitoringLead(ctx, sources).run()
    return {"workers": workers, "sources": n_sources, "seconds": round(time.perf_counter() - t0, 3)}


def bench_retrieval(n_policies: int, queries: int = 200) -> dict:
    rng = random.Random(1)
    vocab = ("crypto disclosure risk register ict third-party exit strategy marketing cfd leverage "
             "travel rule transfer retention records order screen product governance aml "
             "outsourcing warning retail client report supervisor annual").split()
    pols = [{"policy_id": f"P{i}", "kind": "policy", "scope": "group", "owner": "x",
             "title": " ".join(rng.sample(vocab, 3)), "text": " ".join(rng.sample(vocab, 12)),
             "tags": rng.sample(vocab, 3), "regimes": []} for i in range(n_policies)]
    idx = PolicyIndex(pols)
    times = []
    for _ in range(queries):
        q = " ".join(rng.sample(vocab, 8))
        t0 = time.perf_counter()
        idx.search(q, k=3)
        times.append(time.perf_counter() - t0)
    return {"policies": n_policies, "p50_ms": round(statistics.median(times) * 1000, 3)}


def main() -> None:
    results = {
        "throughput": [bench_throughput(n) for n in (50, 200, 1000)],
        "watchers": [bench_watchers(w) for w in (1, 4, 8, 16)],
        "retrieval": [bench_retrieval(n) for n in (10, 100, 1000)],
    }
    out = Path(__file__).resolve().parent.parent / "docs" / "benchmarks.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps(results, indent=2))
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
