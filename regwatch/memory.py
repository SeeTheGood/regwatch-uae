"""Memory layers (see the memory design chapter).

M1 Working memory   -> LangGraph state + checkpointer (graph.py)
M2 Regulatory store -> RegulatoryStore  (versioned, de-duplicated by hash)
M3 Firm knowledge   -> PolicyIndex      (retrieval over policies/controls/features)
M4 Relationship map -> RelationshipMap  (obligation -> policy -> owner links, human-approved only)
M5 Episodic memory  -> EpisodicMemory   (human decisions, used as few-shot feedback)
M6 Audit log        -> AuditLog         (append-only, hash-chained, tamper-evident)
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import threading
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Iterable

from .observability import now_iso, trace_id_var
from .schemas import Document, Obligation

# Latin and Arabic letters (UAE regulators publish in English and Arabic).
_TOKEN = re.compile(r"[a-zA-ZÀ-ÿß0-9\-\u0621-\u064A\u0660-\u0669]+")
_STOP = {"the", "and", "of", "to", "a", "in", "for", "on", "with", "by", "is", "are",
         "be", "must", "shall", "that", "or", "an", "as", "at", "from", "their", "its",
         "this", "all", "any", "within", "per", "into",
         # Arabic function words
         "بشأن", "في", "على", "من", "إلى", "الى", "عن", "مع", "أو", "او", "التي", "الذي",
         "هذا", "هذه", "كل", "جميع", "يجب", "تعميم", "قرار"}


def tokenize(text: str) -> list[str]:
    """Lower-case word tokens without stop words; used by the policy index."""
    return [t for t in (w.lower() for w in _TOKEN.findall(text)) if t not in _STOP and len(t) > 2]


def content_hash(doc: Document) -> str:
    """SHA-256 of title, effective date and articles; detects duplicates and amendments (F2)."""
    payload = json.dumps(
        {"title": doc.title, "eff": str(doc.effective_date),
         "articles": [(a.ref, a.text) for a in doc.articles]},
        ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(payload.encode()).hexdigest()


class RegulatoryStore:
    """M2. Keeps every version of every publication.

    De-duplication is by content hash, so the same text arriving from two
    feeds (e.g. CBUAE rulebook and UAE Legislation mirror) is processed once (F2)."""

    def __init__(self) -> None:
        self.versions: dict[str, list[Document]] = defaultdict(list)
        self.by_hash: dict[str, str] = {}
        self._lock = threading.Lock()

    def upsert(self, doc: Document) -> tuple[str, Document]:
        """Returns (status, stored_doc) where status is new | amended | duplicate."""
        h = content_hash(doc)
        with self._lock:
            if h in self.by_hash:
                return "duplicate", self.latest(self.by_hash[h])
            history = self.versions[doc.doc_id]
            stored = doc.model_copy(update={"content_hash": h, "version": len(history) + 1})
            history.append(stored)
            self.by_hash[h] = doc.doc_id
            return ("amended" if len(history) > 1 else "new"), stored

    def latest(self, doc_id: str) -> Document:
        return self.versions[doc_id][-1]

    def history(self, doc_id: str) -> list[Document]:
        return list(self.versions[doc_id])

    def diff_effective_date(self, doc_id: str) -> tuple[Any, Any] | None:
        h = self.versions[doc_id]
        if len(h) < 2:
            return None
        return h[-2].effective_date, h[-1].effective_date


class PolicyIndex:
    """M3. Lightweight TF-IDF retrieval over internal policies, controls and
    product features. A vector database replaces this in production; the
    interface (search with filters) stays the same."""

    def __init__(self, policies: list[dict[str, Any]]):
        self.policies = policies
        self.docs_tokens = [tokenize(p["title"] + " " + p["text"] + " " + " ".join(p.get("tags", [])))
                            for p in policies]
        df: Counter = Counter()
        for toks in self.docs_tokens:
            df.update(set(toks))
        n = len(policies)
        self.idf = {t: math.log((n + 1) / (c + 1)) + 1 for t, c in df.items()}
        self.vecs = [self._vec(t) for t in self.docs_tokens]

    def _vec(self, toks: Iterable[str]) -> dict[str, float]:
        tf = Counter(toks)
        v = {t: c * self.idf.get(t, 1.0) for t, c in tf.items()}
        norm = math.sqrt(sum(x * x for x in v.values())) or 1.0
        return {t: x / norm for t, x in v.items()}

    def search(self, query: str, k: int = 3, regimes: list[str] | None = None,
               scope: list[str] | None = None) -> list[tuple[dict[str, Any], float]]:
        """Top-k policies for a query, pre-filtered by scope (CM4), with a small regime prior."""
        q = self._vec(tokenize(query))
        out = []
        for p, v in zip(self.policies, self.vecs, strict=True):
            if scope and p["scope"] not in scope:          # filtered retrieval (CM4)
                continue
            score = sum(q.get(t, 0.0) * w for t, w in v.items())
            if regimes and set(regimes) & set(p.get("regimes", [])):
                score += 0.05                                # small regime prior
            out.append((p, round(score, 4)))
        out.sort(key=lambda x: x[1], reverse=True)
        return out[:k]


class RelationshipMap:
    """M4. Only human-approved links are written here."""

    def __init__(self) -> None:
        self.edges: list[dict[str, str]] = []

    def add(self, doc_id: str, obl_id: str, policy_id: str, owner: str, approved_by: str) -> None:
        self.edges.append({"doc_id": doc_id, "obl_id": obl_id, "policy_id": policy_id,
                           "owner": owner, "approved_by": approved_by})

    def policies_for(self, doc_id: str) -> list[str]:
        return sorted({e["policy_id"] for e in self.edges if e["doc_id"] == doc_id})


class EpisodicMemory:
    """M5. Past human decisions. The classifier reads the most similar ones
    as few-shot examples (CM8), so reviewer feedback improves later runs."""

    def __init__(self) -> None:
        self.items: list[dict[str, Any]] = []

    def record(self, doc: Document, regimes: list[str], action: str, reviewer: str,
               comment: str, relevant_final: bool) -> None:
        self.items.append({"doc_id": doc.doc_id, "source": doc.source, "title": doc.title,
                           "regimes": regimes, "action": action, "reviewer": reviewer,
                           "comment": comment, "relevant_final": relevant_final,
                           "tokens": tokenize(doc.title)})

    def similar(self, title: str, k: int = 3) -> list[dict[str, Any]]:
        q = set(tokenize(title))
        scored = [(len(q & set(i["tokens"])), i) for i in self.items]
        scored = [s for s in scored if s[0] > 0]
        scored.sort(key=lambda x: x[0], reverse=True)
        return [i for _, i in scored[:k]]


class AuditLog:
    """M6. Append-only, hash-chained log. Each record contains the hash of
    the previous record, so any later edit or deletion breaks the chain and
    `verify()` detects it (NF4, SC5)."""

    GENESIS = "0" * 64

    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._last = self.GENESIS
        if path.exists():
            for line in path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    self._last = json.loads(line)["hash"]

    def append(self, actor: str, action: str, doc_id: str, payload: dict[str, Any]) -> str:
        """Append one hash-chained record; returns its hash."""
        with self._lock:
            rec = {"ts": now_iso(), "trace_id": trace_id_var.get(), "actor": actor,
                   "action": action, "doc_id": doc_id, "payload": payload, "prev": self._last}
            body = json.dumps(rec, sort_keys=True, default=str, ensure_ascii=False)
            rec["hash"] = hashlib.sha256(body.encode()).hexdigest()
            with self.path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(rec, default=str, ensure_ascii=False) + "\n")
            self._last = rec["hash"]
            return rec["hash"]

    def records(self) -> list[dict[str, Any]]:
        """All audit records, oldest first."""
        if not self.path.exists():
            return []
        return [json.loads(x) for x in self.path.read_text(encoding="utf-8").splitlines() if x.strip()]

    def verify(self) -> tuple[bool, int]:
        """Returns (chain_ok, number_of_records)."""
        prev = self.GENESIS
        recs = self.records()
        for rec in recs:
            h = rec.pop("hash")
            if rec["prev"] != prev:
                return False, len(recs)
            body = json.dumps(rec, sort_keys=True, default=str, ensure_ascii=False)
            if hashlib.sha256(body.encode()).hexdigest() != h:
                return False, len(recs)
            prev = h
        return True, len(recs)

    def trail(self, doc_id: str) -> list[str]:
        """Actions recorded for one document, in order."""
        return [r["action"] for r in self.records() if r["doc_id"] == doc_id]


def obligation_query(o: Obligation) -> str:
    """Search text for the policy index: the obligation summary plus affected regimes."""
    return o.summary_en + " " + " ".join(o.affected)
