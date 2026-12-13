"""Fixed JSON schemas for every handoff between agents (CM3).

Agents never pass free text to each other: each output is validated
against one of these models, which keeps every step verifiable and
auditable (NF3, NF4)."""

from __future__ import annotations

from datetime import date
from enum import Enum
from typing import Literal, Optional

from pydantic import BaseModel, Field


class Level(str, Enum):
    """Supervisory level of a publication: international standard setter (FATF, BCBS),
    home (UAE federal: CBUAE, SCA/CMA) or host (DIFC/DFSA, Dubai/VARA, overseas markets)."""
    INTL = "intl"
    HOME = "home"
    HOST = "host"


class Article(BaseModel):
    """One structural unit of a publication (article, paragraph, point), the unit of citation (CM2)."""
    ref: str                      # e.g. "Art. 3(1)" or "Tz. 12"
    text: str                     # original-language text
    en: Optional[str] = None      # reference English rendering (mock translation only)


class Document(BaseModel):
    """A versioned regulatory publication as stored in the regulatory store (M2)."""
    doc_id: str
    source: str
    country: str
    level: Level
    language: str
    title: str
    published: date
    effective_date: Optional[date] = None
    url: str
    articles: list[Article]
    version: int = 1
    content_hash: str = ""

    def full_text(self) -> str:
        """All article texts joined, for keyword checks and token estimates."""
        return " ".join(a.text for a in self.articles)


class Classification(BaseModel):
    """Classifier output: relevance, regimes, business lines, confidence and reasoning (F3, NF3)."""
    relevant: bool
    regimes: list[str] = Field(default_factory=list)
    business_lines: list[str] = Field(default_factory=list)
    confidence: float
    reasoning: str
    prompt_version: str


class Citation(BaseModel):
    """Exact source-language quote and its location; verified by the Critic (NF1)."""
    doc_id: str
    article: str
    quote_src: str                # exact quote in the source language
    url: str


class Obligation(BaseModel):
    """One duty extracted by the Analyst: English summary, citation, deadline, affected regimes (F4)."""
    obl_id: str
    summary_en: str
    citation: Citation
    deadline: Optional[date] = None
    affected: list[str] = Field(default_factory=list)


class Analysis(BaseModel):
    """Analyst output: all obligations found in one document version."""
    obligations: list[Obligation]
    reasoning: str
    prompt_version: str


class PolicyHit(BaseModel):
    """One internal policy, control or product feature matched to an obligation, with its fit score."""
    policy_id: str
    title: str
    kind: Literal["policy", "control", "product_feature"]
    owner: str
    scope: str                    # "group" or a country code
    score: float
    obl_id: str


class Mapping(BaseModel):
    """Policy mapper output: hits, gaps (obligations with no match) and confidence (F5)."""
    hits: list[PolicyHit]
    gaps: list[str] = Field(default_factory=list)   # obligations with no matching policy
    confidence: float
    reasoning: str
    prompt_version: str


class Finding(BaseModel):
    """One problem found by the Critic, such as a quote that is not verbatim in the source."""
    severity: Literal["info", "warning", "error"]
    check: str
    detail: str
    obl_id: Optional[str] = None


class Verification(BaseModel):
    """Critic output: citation checks, confidence, review lane and urgency (F6)."""
    confidence: float
    citations_ok: int
    citations_failed: int
    relevance_agrees: bool
    findings: list[Finding] = Field(default_factory=list)
    lane: Literal["high", "low"]
    urgent: bool
    prompt_version: str


class Conflict(BaseModel):
    """A disagreement between agents and how the Arbiter resolved it."""
    kind: Literal["relevance", "citation", "mapping"]
    between: tuple[str, str]
    positions: dict[str, str]
    resolution: Literal["evidence", "rework", "weighted_vote", "escalated"]
    outcome: str


class Decision(BaseModel):
    """A named human's decision on a review packet: approve, edit or reject, with optional planning."""
    action: Literal["approve", "edit", "reject"]
    reviewer: str
    comment: str = ""
    edited_obligations: Optional[list[Obligation]] = None
    # Planning confirmed by the reviewer; when set, the Task agent uses them
    # instead of its own defaults (a person, not an agent, owns the deadline).
    due: Optional[date] = None
    priority: Optional[Literal["P1", "P2", "P3"]] = None


class Task(BaseModel):
    """A task in the workflow tool: owner, due date, priority and source link (F8)."""
    task_id: str
    doc_id: str
    obl_id: str
    title: str
    owner: str
    due: Optional[date]
    priority: Literal["P1", "P2", "P3"]
    source_url: str
    status: Literal["open", "in_progress", "done"] = "open"
