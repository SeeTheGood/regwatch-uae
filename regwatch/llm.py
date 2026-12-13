"""Reasoning back-ends.

`MockReasoner` is deterministic and runs offline. It keeps the demo and the
test suite reproducible and free. Its "translation" uses the reference English
rendering stored with each synthetic article, standing in for an LLM.

`LLMReasoner` calls a hosted model (Anthropic Messages API) when
ANTHROPIC_API_KEY is set. If a call fails or returns invalid JSON, it falls
back to the mock and the run is flagged, so the pipeline degrades gracefully
instead of stopping (NF10).
"""

from __future__ import annotations

import json
import os
import re
from typing import Any, Protocol

from .config import (DEFAULT_BUSINESS_LINE, EXCLUSIONS, GENERAL, OBLIGATION_MARKERS,
                     REGIME_BUSINESS_LINE, REGIMES,
                     FirmProfile, Thresholds, has_obligation_language, kw_count, kw_in)
from .schemas import Article, Document


def estimate_tokens(text: str) -> int:
    """Rough token estimate (4 characters per token) used by the budget guard."""
    return max(1, len(text) // 4)


class Reasoner(Protocol):
    """Interface every reasoner implements: classify a document and extract obligations."""
    name: str

    def classify(self, doc: Document, firm: FirmProfile,
                 examples: list[dict[str, Any]]) -> dict[str, Any]: ...

    def extract(self, doc: Document) -> list[dict[str, Any]]: ...


class MockReasoner:
    """Deterministic offline reasoner: keyword taxonomy, obligation markers and few-shot feedback."""
    name = "mock-reasoner-1.0"

    # --- classification -------------------------------------------------
    def classify(self, doc: Document, firm: FirmProfile,
                 examples: list[dict[str, Any]]) -> dict[str, Any]:
        text = (doc.title + " " + doc.full_text()).lower()
        hits = {r: sum(kw_count(text, k) for k in kws) for r, kws in REGIMES.items() if kws}
        regimes = [r for r, n in hits.items() if n > 0] or [GENERAL]
        excl = [e for e in EXCLUSIONS if kw_in(text, e)]
        # v4 deny-list: obligation language is evidence on its own, so a rule on a
        # topic outside the taxonomy (e.g. PRIIPs, tax, sanctions) is not dropped.
        n_obl = has_obligation_language(text, doc.language)
        # Few-shot feedback from past human decisions (CM8).
        feedback = 0.0
        for ex in examples:
            feedback += 1.0 if ex["relevant_final"] else -1.0
        # The obligation signal is a fail-safe for UNKNOWN topics. When reviewers
        # already rejected similar publications, that is a learned exclusion and
        # the generic signal no longer applies.
        obl_signal = Thresholds().obligation_signal_weight if n_obl and feedback >= 0 else 0.0
        score = sum(hits.values()) + obl_signal - 2.5 * len(excl)
        if doc.country not in firm.countries:
            score -= 5
        score += 0.8 * feedback
        relevant = score > 0.5
        margin = abs(score - 0.5)
        confidence = round(min(0.98, 0.5 + 0.12 * margin), 3)
        if regimes == [GENERAL]:
            confidence = min(confidence, 0.6)       # unknown topic: always a human look
        reasoning = (f"Regime keyword hits { {r: n for r, n in hits.items() if n} or 'none'}; "
                     f"obligation markers {n_obl}; exclusion signals {excl or 'none'}; "
                     f"few-shot feedback {feedback:+.0f}; score {score:.1f}.")
        return {"relevant": relevant, "regimes": regimes,
                "business_lines": sorted({REGIME_BUSINESS_LINE.get(r, DEFAULT_BUSINESS_LINE) for r in regimes}),
                "confidence": confidence, "reasoning": reasoning}

    # --- obligation extraction -----------------------------------------
    def extract(self, doc: Document) -> list[dict[str, Any]]:
        markers = OBLIGATION_MARKERS.get(doc.language, OBLIGATION_MARKERS["en"])
        out = []
        for art in doc.articles:
            for sent in _sentences(art.text):
                low = sent.lower()
                if any(re.search(rf"\b{re.escape(m)}\b", low) for m in markers):
                    out.append({"article": art.ref, "quote_src": sent.strip(),
                                "summary_en": self.translate(art, sent)})
        return out

    def translate(self, art: Article, sent: str) -> str:
        if art.en:
            # Pick the English sentence at the same position as `sent`.
            src = _sentences(art.text)
            en = _sentences(art.en)
            try:
                return en[src.index(sent)].strip()
            except (ValueError, IndexError):
                return art.en.strip()
        return sent.strip()


class LLMReasoner(MockReasoner):
    """Optional real-model back-end. Same interface, JSON-only prompts."""

    name = "anthropic-messages"

    def __init__(self, model: str | None = None):
        import anthropic  # imported lazily so the mock path has no dependency

        self.client = anthropic.Anthropic()
        self.model = model or os.environ.get("REGWATCH_MODEL", "claude-sonnet-5-5")
        self.fallbacks = 0

    def _ask(self, system: str, user: str) -> Any:
        msg = self.client.messages.create(model=self.model, max_tokens=1500, system=system,
                                          messages=[{"role": "user", "content": user}])
        text = msg.content[0].text
        return json.loads(text[text.find("{") if "{" in text else 0:].strip().rstrip("`"))

    def classify(self, doc, firm, examples):
        try:
            return self._ask(
                "You classify regulatory publications for a large UAE banking group (retail, "
                "corporate, Islamic, wealth and brokerage, digital banking; onshore UAE under "
                "the CBUAE and SCA/CMA, a DIFC branch under the DFSA, Dubai virtual-asset "
                "activity under VARA, and overseas branches). Relevance is a deny-list: any "
                "publication from an in-scope regulator that creates or changes an obligation "
                "for banks or licensed financial institutions is relevant, WHATEVER the topic "
                "(conduct, prudential, AML/CFT, sanctions, data, ESG, AI, consumer protection...). "
                "Mark it not relevant only if it clearly targets other sectors only (insurers, "
                "exchange houses, pension funds, global systemically important banks). "
                "Texts may be in Arabic or English. In doubt: relevant. "
                f"Name regimes from {sorted(r for r in REGIMES if r != GENERAL)} where they fit, "
                "add any other regime by its common name, and use 'General' if none applies. "
                "Reply with JSON only: {relevant, regimes, business_lines, confidence, reasoning}.",
                json.dumps({"firm": firm.__dict__, "past_decisions": examples,
                            "title": doc.title, "country": doc.country,
                            "text": doc.full_text()[:6000]}, default=str))
        except Exception:
            self.fallbacks += 1
            return super().classify(doc, firm, examples)

    def extract(self, doc):
        try:
            data = self._ask(
                "Extract obligations from this regulation (English or Arabic). For each, quote "
                "the exact source sentence in its original language and summarise it in English. Reply JSON only: {obligations:[{article, quote_src, summary_en}]}.",
                json.dumps({"articles": [a.model_dump() for a in doc.articles]}, default=str))
            return data["obligations"]
        except Exception:
            self.fallbacks += 1
            return super().extract(doc)


def _sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[.;])\s+", text.strip())
    return [p for p in parts if p]


def get_reasoner() -> Reasoner:
    """Hosted-model reasoner if REGWATCH_USE_LLM=1 and ANTHROPIC_API_KEY are set, else the offline one."""
    if os.environ.get("ANTHROPIC_API_KEY") and os.environ.get("REGWATCH_USE_LLM") == "1":
        try:
            return LLMReasoner()
        except Exception:
            pass
    return MockReasoner()
