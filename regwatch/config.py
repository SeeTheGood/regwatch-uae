"""Central configuration. Everything a compliance lead may tune lives here,
so new countries, sources or regimes are added by configuration (NF9).

This configuration adapts RegWatch to a UAE banking group (Emirates NBD as the
illustrative design target)."""

from __future__ import annotations

import os
import re as _re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
SOURCES_DIR = DATA_DIR / "sources"


@dataclass
class Thresholds:
    """Decision thresholds a compliance lead may tune (confidence, mapping, urgency, spot checks)."""
    # Classifier confidence below this goes to the low-confidence lane.
    classify_low_confidence: float = 0.70
    # Overall assessment confidence below this goes to the low-confidence lane.
    assessment_low_confidence: float = 0.80
    # Minimum retrieval score for a policy to count as "affected".
    mapping_min_score: float = 0.12
    # Below this score a match is "weak": its owner does not get the task; the
    # obligation is treated as a gap and goes to compliance triage.
    task_owner_min_score: float = 0.30
    # v4 deny-list relevance: obligation language from an in-scope regulator counts
    # as evidence of relevance even when no known regime matches (open topics).
    obligation_signal_weight: float = 2.0
    # A change effective within this many days is urgent (F9).
    urgent_days: int = 90
    # Share of high-confidence items still sent for full human review
    # (protects against automation bias).
    spot_check_rate: float = 0.10
    # Max retries the critic may request from a producing agent.
    max_rework: int = 1


@dataclass
class Reliability:
    """Retry, back-off, circuit-breaker and parallelism settings for the watchers (NF10)."""
    fetch_retries: int = 3
    fetch_backoff_s: float = 0.05
    # Consecutive failed runs before a source's circuit breaker opens.
    circuit_breaker_threshold: int = 3
    watcher_workers: int = 8


@dataclass
class Budget:
    """Token budget per document and model price, enforced by BudgetGuard (G5, NF11)."""
    # Cost guardrail per document (in "tokens" estimated from text length).
    max_tokens_per_doc: int = 60_000
    cost_per_1k_tokens_eur: float = 0.003


@dataclass
class AlertRules:
    """Ratios and SLAs that raise monitoring alerts."""
    low_confidence_ratio: float = 0.30
    human_override_ratio: float = 0.20
    approval_sla_hours: int = 24


@dataclass
class FirmProfile:
    """What the bank is, so the classifier can judge relevance.

    Illustrative profile of a large UAE banking group, modelled on Emirates NBD's
    public footprint. Not provided by, or affiliated with, Emirates NBD."""

    name: str = "Emirates NBD Group (illustrative profile, not affiliated)"
    home_country: str = "AE"
    # AE = onshore UAE (CBUAE, SCA/CMA), DIFC = DIFC branch (DFSA), DXB = Dubai virtual
    # assets (VARA), INTL = international standard setters (FATF, BCBS); then the
    # group's overseas markets.
    countries: tuple = ("AE", "DIFC", "DXB", "INTL", "SA", "EG", "TR", "IN", "SG", "UK")
    business_lines: tuple = ("retail", "corporate", "islamic", "wealth", "digital", "treasury")
    licences: tuple = ("bank", "islamic_window", "securities_broker", "dfsa_branch")


@dataclass
class Settings:
    """All settings for one run; the output folder comes from REGWATCH_OUT."""
    thresholds: Thresholds = field(default_factory=Thresholds)
    reliability: Reliability = field(default_factory=Reliability)
    budget: Budget = field(default_factory=Budget)
    alerts: AlertRules = field(default_factory=AlertRules)
    firm: FirmProfile = field(default_factory=FirmProfile)
    out_dir: Path = field(default_factory=lambda: Path(os.environ.get("REGWATCH_OUT", ROOT / "out")))
    prompt_versions: dict = field(default_factory=lambda: {
        "classifier": "classifier-v1.2",
        "analyst": "analyst-v1.3",
        "mapper": "mapper-v1.1",
        "critic": "critic-v1.4",
    })
    model_version: str = os.environ.get("REGWATCH_MODEL", "mock-reasoner-1.0")


# Regulatory taxonomy: keywords per regime in English and Arabic.
# The taxonomy is used for ROUTING (owners, business lines, policy search),
# not for FILTERING. A publication that matches none of these regimes is still
# relevant when it contains obligation language; it goes to the "General" lane
# and always to human review. Relevance is a deny-list (EXCLUSIONS), not an
# allow-list of known topics.
GENERAL = "General"          # catch-all lane for requirements outside known regimes

REGIMES: dict[str, list[str]] = {
    "AML/CFT": ["anti-money laundering", "money laundering", "aml", "cft", "terrorist financing",
                "terrorism financing", "know your customer", "kyc", "customer due diligence",
                "beneficial owner", "politically exposed", "travel rule", "goaml",
                "suspicious transaction", "originator information", "beneficiary information",
                "payment transparency", "wire transfer",
                "غسل الأموال", "تمويل الإرهاب", "العناية الواجبة", "اعرف عميلك"],
    "Sanctions": ["sanction", "targeted financial sanctions", "asset freeze", "eocn",
                  "local terrorist list", "العقوبات", "تجميد"],
    "Consumer protection": ["consumer protection", "customer protection", "key facts statement",
                            "complaint", "sanadak", "fair treatment", "mis-selling", "fees",
                            "terms and conditions", "disclosure", "sme customer",
                            "حماية المستهلك", "حماية العملاء", "بيان الحقائق الأساسية", "الشكاوى",
                            "الرسوم", "الإفصاح"],
    "Virtual assets": ["virtual asset", "vasp", "crypto", "payment token", "stablecoin",
                       "va wallet", "الأصول الافتراضية"],
    "Outsourcing & third parties": ["outsourcing", "third-party", "third party",
                                    "service provider", "exit strategy", "master system of record",
                                    "التعهيد", "مزود الخدمة", "مزودي الخدمات"],
    "Operational resilience & cyber": ["operational resilience", "business continuity",
                                       "cyber", "information security", "penetration testing",
                                       "technology risk", "incident reporting",
                                       "الأمن السيبراني", "استمرارية الأعمال"],
    "Data protection": ["pdpl", "personal data", "data protection", "confidential data",
                        "data residency", "البيانات الشخصية", "البيانات السرية"],
    "Capital & liquidity": ["basel", "capital adequacy", "capital requirement",
                            "liquidity coverage", "lcr", "nsfr", "leverage ratio", "icaap",
                            "كفاية رأس المال", "السيولة"],
    "Credit risk": ["ifrs 9", "expected credit loss", "credit risk", "large exposure",
                    "provisioning", "debt burden ratio", "مخاطر الائتمان"],
    "Islamic banking": ["sharia", "shari'a", "shari’ah", "shariah", "islamic", "higher sharia",
                        "sukuk", "murabaha", "الشريعة", "الإسلامية"],
    "Investment & securities conduct": ["suitability", "appropriateness", "complex product",
                                        "cfd", "derivative", "margin trading", "financial promotion",
                                        "investment advice", "best execution", "brokerage",
                                        "الوساطة", "التداول بالهامش"],
    "Payments & open finance": ["payment services", "card scheme", "open finance",
                                "stored value", "instant payment", "cross-border payment",
                                "التمويل المفتوح", "خدمات الدفع"],
    "Tax reporting": ["fatca", "common reporting standard", "crs", "corporate tax", "vat",
                      "economic substance", "الضريبة"],
    "Governance": ["corporate governance", "board of directors", "remuneration",
                   "fit and proper", "whistleblow", "internal audit", "compliance function",
                   "senior management", "الحوكمة", "مجلس الإدارة"],
    "AI & enabling technologies": ["artificial intelligence", "machine learning", "ai model",
                                   "enabling technologies", "model risk", "الذكاء الاصطناعي"],
    "ESG & climate": ["sustainab", "climate", "esg", "sustainable finance", "الاستدامة", "المناخ"],
    GENERAL: [],             # no keywords: filled when nothing else matches
}

# Business line each regime mainly touches (routing only; default "group").
REGIME_BUSINESS_LINE: dict[str, str] = {
    "Virtual assets": "digital", "Investment & securities conduct": "wealth",
    "Islamic banking": "islamic", "Consumer protection": "retail",
    "Payments & open finance": "retail", "Credit risk": "corporate",
    "Capital & liquidity": "treasury",
}
DEFAULT_BUSINESS_LINE = "group"


# Signals that a publication is out of scope for this bank.
EXCLUSIONS: list[str] = [
    "insurance compan", "takaful insurance compan", "insurance undertaking", "reinsurer",
    "exchange houses only", "exchange business", "hawala", "pension fund",
    "global systemically important banks only", "g-sibs only",
    "شركات التأمين", "شركات التأمين التكافلي",
]

# Words that mark a sentence as an obligation, per language.
# Guidance notes use "should"; Arabic rulebooks use يجب (must), يتعين (is required),
# يلتزم/تلتزم (is bound to), يحظر and لا يجوز (prohibited / may not).
OBLIGATION_MARKERS: dict[str, list[str]] = {
    "en": ["must", "shall", "are required to", "should", "may not", "prohibited",
           "must not"],
    "ar": ["يجب", "ويجب", "يتعين", "ويتعين", "يلتزم", "تلتزم", "يحظر", "لا يجوز"],
}



@lru_cache(maxsize=None)
def _kw_pattern(kw: str) -> "_re.Pattern[str]":
    # Prefix match at a word start: "aml" matches "AML/CFT" but not "Gamla"
    # (word-start matching avoids false positives inside longer words).
    return _re.compile(r"(?<![\w])" + _re.escape(kw), _re.IGNORECASE)


def kw_count(text: str, kw: str) -> int:
    """Count word-start matches of a keyword (case-insensitive); 'ikt' does not match 'beschikt'."""
    return len(_kw_pattern(kw).findall(text))


def has_obligation_language(text: str, language: str = "en") -> int:
    """Number of obligation markers (shall/must/يجب...) in the text. Checks the
    document's language plus English, because UAE rulebooks are bilingual."""
    langs = {language, "en"}
    return sum(kw_count(text, m) for lang in langs for m in OBLIGATION_MARKERS.get(lang, []))


def kw_in(text: str, kw: str) -> bool:
    """True if the keyword occurs at a word start in the text."""
    return _kw_pattern(kw).search(text) is not None


settings = Settings()
