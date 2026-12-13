"""Logging, metrics, tracing and alerting.

* Structured JSON logs with a trace id per document (one trace = one run).
* In-process metrics (counters + latency samples) exported to metrics.json.
* Alert rules evaluated after every run and at the end of a batch.
"""

from __future__ import annotations

import contextvars
import json
import math
import statistics
import threading
import time
from collections import defaultdict
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

trace_id_var: contextvars.ContextVar[str] = contextvars.ContextVar("trace_id", default="-")


def now_iso() -> str:
    """Current UTC time as ISO 8601 with milliseconds."""
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


class JsonLogger:
    """Writes one JSON object per line. Thread-safe."""

    def __init__(self, path: Path, echo: bool = False):
        self.path = path
        self.echo = echo
        self._lock = threading.Lock()
        path.parent.mkdir(parents=True, exist_ok=True)

    def log(self, level: str, agent: str, event: str, **fields: Any) -> None:
        rec = {"ts": now_iso(), "level": level, "trace_id": trace_id_var.get(),
               "agent": agent, "event": event, **fields}
        line = json.dumps(rec, default=str, ensure_ascii=False)
        with self._lock:
            with self.path.open("a", encoding="utf-8") as f:
                f.write(line + "\n")
        if self.echo and level in ("WARNING", "ERROR"):
            print(f"[{level}] {agent}: {event} {fields}")

    def info(self, agent: str, event: str, **f: Any) -> None:
        self.log("INFO", agent, event, **f)

    def warning(self, agent: str, event: str, **f: Any) -> None:
        self.log("WARNING", agent, event, **f)

    def error(self, agent: str, event: str, **f: Any) -> None:
        self.log("ERROR", agent, event, **f)


class Metrics:
    """Counters and latency histograms (p50, p95, max), exported to metrics.json."""
    def __init__(self) -> None:
        self.counters: dict[str, float] = defaultdict(float)
        self.latency: dict[str, list[float]] = defaultdict(list)
        self.by_label: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
        self._lock = threading.Lock()

    def inc(self, name: str, value: float = 1.0, label: str | None = None) -> None:
        with self._lock:
            self.counters[name] += value
            if label is not None:
                self.by_label[name][label] += value

    def observe(self, name: str, seconds: float) -> None:
        with self._lock:
            self.latency[name].append(seconds)

    @contextmanager
    def timer(self, name: str):
        t0 = time.perf_counter()
        try:
            yield
        finally:
            self.observe(name, time.perf_counter() - t0)

    def summary(self) -> dict[str, Any]:
        lat = {}
        for k, v in self.latency.items():
            if not v:
                continue
            s = sorted(v)
            lat[k] = {
                "count": len(s),
                "p50_ms": round(statistics.median(s) * 1000, 3),
                # nearest-rank percentile
                "p95_ms": round(s[max(0, math.ceil(len(s) * 0.95) - 1)] * 1000, 3),
                "max_ms": round(s[-1] * 1000, 3),
            }
        return {"counters": dict(self.counters),
                "by_label": {k: dict(v) for k, v in self.by_label.items()},
                "latency": lat}

    def ratio(self, num: str, den: str) -> float:
        d = self.counters.get(den, 0)
        return (self.counters.get(num, 0) / d) if d else 0.0


class Alerts:
    """Collects alerts and writes them to alerts.jsonl. In production this
    would post to Teams/Slack/PagerDuty; here it is a file plus console."""

    def __init__(self, path: Path, echo: bool = True):
        self.path = path
        self.echo = echo
        self.items: list[dict[str, Any]] = []
        self._seen: set[tuple[str, str]] = set()
        self._lock = threading.Lock()
        path.parent.mkdir(parents=True, exist_ok=True)

    def raise_alert(self, severity: str, rule: str, message: str, **fields: Any) -> None:
        key = (rule, fields.get("subject", message))
        with self._lock:
            if key in self._seen:          # de-duplicate repeated alerts
                return
            self._seen.add(key)
            rec = {"ts": now_iso(), "severity": severity, "rule": rule,
                   "message": message, "trace_id": trace_id_var.get(), **fields}
            self.items.append(rec)
            with self.path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(rec, default=str, ensure_ascii=False) + "\n")
        if self.echo:
            print(f"  ALERT [{severity}] {rule}: {message}")


class Telemetry:
    """Bundle passed to every component."""

    def __init__(self, out_dir: Path, echo: bool = True):
        out_dir.mkdir(parents=True, exist_ok=True)
        self.out_dir = out_dir
        self.log = JsonLogger(out_dir / "logs.jsonl", echo=False)
        self.metrics = Metrics()
        self.alerts = Alerts(out_dir / "alerts.jsonl", echo=echo)

    def dump(self) -> Path:
        p = self.out_dir / "metrics.json"
        p.write_text(json.dumps(self.metrics.summary(), indent=2))
        return p


@contextmanager
def trace(trace_id: str):
    """Context manager that sets the trace id for every log line in its block."""
    token = trace_id_var.set(trace_id)
    try:
        yield
    finally:
        trace_id_var.reset(token)
