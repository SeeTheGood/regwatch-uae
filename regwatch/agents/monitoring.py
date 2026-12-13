"""Monitoring lead and watcher agents (F1, F2).

Each watcher handles one source. The lead runs watchers in parallel, retries
failed fetches with backoff, opens a circuit breaker for sources that keep
failing, and stores documents in the regulatory store, which de-duplicates
by content hash and keeps versions."""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
import urllib.request
from datetime import date
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..config import SOURCES_DIR
from ..governance import check_tool
from ..schemas import Document
from .base import Context


@dataclass
class SourceConfig:
    """One monitored source: a local feed file or a live Tavily search on a regulator's domain."""
    source_id: str
    name: str
    country: str
    level: str
    kind: str          # file (local JSON feed) | tavily (live web search + extract)
    path: str = ""
    simulate_latency_s: float = 0.0
    simulate_failure: bool = False
    # Live mode (kind="tavily") only:
    domain: str = ""           # e.g. "rulebook.centralbank.ae"
    language: str = "en"
    query: str = ""            # what to look for on that site
    time_range: str = "week"   # day | week | month


class SourceUnavailable(Exception):
    """Raised by a watcher when its source cannot be reached."""
    pass


class Watcher:
    """Fetches one source; one watcher per source, run in parallel by the Monitoring lead."""
    def __init__(self, cfg: SourceConfig, base_dir: Path = SOURCES_DIR):
        self.cfg = cfg
        self.base = base_dir

    def fetch(self) -> list[dict[str, Any]]:
        check_tool("monitoring", "fetch_source")
        if self.cfg.simulate_latency_s:
            time.sleep(self.cfg.simulate_latency_s)       # network I/O stand-in
        if self.cfg.simulate_failure:
            raise SourceUnavailable(f"{self.cfg.name}: HTTP 503")
        if self.cfg.kind == "tavily":
            return TavilyClient().fetch(self.cfg)
        p = self.base / self.cfg.path
        if not p.exists():
            raise SourceUnavailable(f"{self.cfg.name}: feed not found")
        data = json.loads(p.read_text(encoding="utf-8"))
        return data["items"]


class MonitoringLead:
    """Team lead for the watchers: parallel fetch, retries, circuit breaker, validation, de-duplication."""
    def __init__(self, ctx: Context, sources: list[SourceConfig]):
        self.ctx = ctx
        self.sources = sources

    def _fetch_with_retry(self, w: Watcher) -> tuple[str, list[dict[str, Any]] | None, str]:
        rel = self.ctx.settings.reliability
        t = self.ctx.telemetry
        sid = w.cfg.source_id
        if not self.ctx.breaker.allows(sid):
            t.metrics.inc("source_skipped_open_circuit", label=sid)
            return sid, None, "circuit_open"
        last = ""
        for attempt in range(1, rel.fetch_retries + 1):
            try:
                with t.metrics.timer("fetch"):
                    items = w.fetch()
                self.ctx.breaker.record(sid, True)
                t.metrics.inc("source_ok", label=sid)
                return sid, items, "ok"
            except Exception as exc:  # noqa: BLE001
                last = str(exc)
                t.log.warning("monitoring", "fetch_retry", source=sid, attempt=attempt, error=last)
                time.sleep(rel.fetch_backoff_s * (2 ** (attempt - 1)))
        self.ctx.breaker.record(sid, False)
        t.metrics.inc("source_failed", label=sid)
        t.alerts.raise_alert("warning", "SOURCE_DOWN",
                             f"{w.cfg.name} failed after {rel.fetch_retries} attempts: {last}",
                             subject=sid)
        if not self.ctx.breaker.allows(sid):
            t.alerts.raise_alert("error", "CIRCUIT_OPEN",
                                 f"{w.cfg.name} circuit breaker opened; source paused",
                                 subject=f"open:{sid}")
        return sid, None, "failed"

    def run(self) -> dict[str, Any]:
        """Polls all sources once. Returns new/amended documents and a source report."""
        t = self.ctx.telemetry
        watchers = [Watcher(s) for s in self.sources]
        workers = self.ctx.settings.reliability.watcher_workers
        with ThreadPoolExecutor(max_workers=workers) as pool:
            results = list(pool.map(self._fetch_with_retry, watchers))

        events: list[Document] = []
        report: dict[str, str] = {}
        dups = 0
        for sid, items, status in results:
            report[sid] = status
            for raw in items or []:
                try:
                    doc = Document.model_validate({k: v for k, v in raw.items() if k != "label"})
                except Exception as exc:  # malformed item: log and skip, never crash
                    t.metrics.inc("malformed_items", label=sid)
                    t.log.error("monitoring", "malformed_item", source=sid, error=str(exc)[:200])
                    t.alerts.raise_alert("warning", "MALFORMED_ITEM",
                                         f"Malformed item from {sid} skipped",
                                         subject=f"{sid}:{raw.get('doc_id', '?')}")
                    continue
                check_tool("monitoring", "store_document")
                state, stored = self.ctx.store.upsert(doc)
                t.metrics.inc(f"docs_{state}")
                if state == "duplicate":
                    dups += 1
                    t.log.info("monitoring", "duplicate_skipped", doc_id=doc.doc_id, source=sid)
                    continue
                self.ctx.audit.append("agent:monitoring", f"document_{state}", stored.doc_id,
                                      {"source": sid, "version": stored.version,
                                       "hash": stored.content_hash[:16]})
                if state == "amended":
                    old, new = self.ctx.store.diff_effective_date(stored.doc_id) or (None, None)
                    if old != new:
                        t.log.info("monitoring", "effective_date_changed", doc_id=stored.doc_id,
                                   old=str(old), new=str(new))
                events.append(stored)
        return {"documents": events, "sources": report, "duplicates": dups}


def load_sources(path: Path | None = None, feeds_dir: Path | None = None) -> list[SourceConfig]:
    """Loads a source registry. File feeds are resolved against `feeds_dir`
    (default: the `sources/` folder next to the registry file)."""
    p = path or (SOURCES_DIR.parent / "sources.json")
    base = feeds_dir or (p.parent / "sources")
    out = []
    for s in json.loads(p.read_text(encoding="utf-8")):
        cfg = SourceConfig(**s)
        if cfg.kind != "tavily" and cfg.path:
            cfg.path = str((base / cfg.path).resolve())
        out.append(cfg)
    return out


class TavilyClient:
    """Live watcher back-end: asks Tavily for recent pages on one regulator's
    site and turns each result into a Document (one article per paragraph).

    Needs TAVILY_API_KEY in the environment. The key never goes into code or
    logs. Uses only the standard library."""

    URL = "https://api.tavily.com/search"

    def __init__(self, api_key: str | None = None, opener=None):
        self.key = api_key or os.environ.get("TAVILY_API_KEY", "")
        self.opener = opener or urllib.request.urlopen

    def fetch(self, cfg: SourceConfig) -> list[dict[str, Any]]:
        if not self.key:
            raise SourceUnavailable(f"{cfg.name}: TAVILY_API_KEY not set")
        body = json.dumps({"query": cfg.query or cfg.name, "include_domains": [cfg.domain],
                           "time_range": cfg.time_range, "max_results": 10,
                           "include_raw_content": True}).encode()
        req = urllib.request.Request(self.URL, data=body, method="POST", headers={
            "Content-Type": "application/json", "Authorization": f"Bearer {self.key}"})
        try:
            with self.opener(req, timeout=30) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except Exception as exc:  # noqa: BLE001
            raise SourceUnavailable(f"{cfg.name}: Tavily request failed ({type(exc).__name__})") from exc
        return [self._to_item(r, cfg) for r in data.get("results", []) if r.get("url")]

    @staticmethod
    def _to_item(r: dict[str, Any], cfg: SourceConfig) -> dict[str, Any]:
        text = r.get("raw_content") or r.get("content") or ""
        paras = [re.sub(r"\s+", " ", x).strip() for x in re.split(r"\n\s*\n", text)]
        paras = [x for x in paras if len(x) > 40][:40]
        published = _parse_date(r.get("published_date")) or date.today().isoformat()
        return {
            "doc_id": "TAV-" + hashlib.sha1(r["url"].encode()).hexdigest()[:12],
            "source": cfg.name, "country": cfg.country, "level": cfg.level,
            "language": cfg.language, "title": (r.get("title") or r["url"])[:300],
            "published": published, "effective_date": None, "url": r["url"],
            "articles": [{"ref": f"Para. {i}", "text": t} for i, t in enumerate(paras, 1)]
                        or [{"ref": "Summary", "text": r.get("content", "")}],
        }


def _parse_date(value: str | None) -> str | None:
    """Tavily returns RFC 2822 dates ("Tue, 17 Dec 2024 00:00:00 GMT") or ISO dates."""
    if not value:
        return None
    from email.utils import parsedate_to_datetime
    try:
        return parsedate_to_datetime(value).date().isoformat()
    except (TypeError, ValueError):
        return value[:10] if re.match(r"\d{4}-\d{2}-\d{2}", value) else None
