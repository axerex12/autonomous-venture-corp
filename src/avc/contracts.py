"""AVC vNext Batch 0 data contracts: demand evidence, funnel events, predictions/outcomes.

Canonical, backward-compatible records. Raw evidence stays distinct from model
interpretation; missing values are None (unknown), never zero. Muse evidence
enters through the adapter here and is held to the same gate as AVC evidence;
its research-priority ranking is a prioritisation signal, never a calibrated
probability of profit.
"""
from __future__ import annotations

import hashlib
import re
from datetime import datetime
from enum import Enum
from typing import Any, Dict, List, Optional
from urllib.parse import urlsplit, urlunsplit

from pydantic import BaseModel, Field

from avc.models import utc_now


class EvidenceLevel(str, Enum):
    """Commercial strength of one evidence record. Levels are not equivalent:
    a complaint is discovery evidence, not willingness to pay."""
    NONE = "none"
    PROBLEM = "problem"
    WORKAROUND = "workaround"
    ACTIVE_SEARCH = "active_search"
    EXISTING_SPEND = "existing_spend"
    PURCHASE_COMMITMENT = "purchase_commitment"


LEVEL_ORDER = {level: i for i, level in enumerate(EvidenceLevel)}

_SPEND_RE = re.compile(
    r"\b(?:i pay|we pay|paying|paid for|currently pay|subscription (?:costs|is)|"
    r"spend(?:ing)? \$?\d+|costs? (?:me|us) \$?\d+|\$\d+\s*(?:/|per )?(?:mo|month|yr|year))\b", re.I)
_COMMIT_RE = re.compile(
    r"\b(?:would pay|willing to pay|happy to pay|budget (?:for|approved)|paid pilot|"
    r"take my money|sign me up|pre-?order|deposit)\b", re.I)
_SEARCH_RE = re.compile(
    r"\b(?:looking for|alternative to|recommend|anyone know|what do you use|"
    r"is there (?:a|an) (?:tool|app|service|way)|switching from|replacement for)\b", re.I)
_WORKAROUND_RE = re.compile(
    r"\b(?:workaround|manually|by hand|spreadsheet|script(?:ed)? (?:it|my own)|"
    r"takes (?:me )?(?:hours|\d+ (?:hours|minutes))|every (?:day|week) i)\b", re.I)


def classify_evidence_level(text: str) -> EvidenceLevel:
    """Deterministic commercial level of a quote/context. Never infers purchase
    intent from popularity; only explicit words count."""
    t = text or ""
    if _COMMIT_RE.search(t):
        return EvidenceLevel.PURCHASE_COMMITMENT
    if _SPEND_RE.search(t):
        return EvidenceLevel.EXISTING_SPEND
    if _SEARCH_RE.search(t):
        return EvidenceLevel.ACTIVE_SEARCH
    if _WORKAROUND_RE.search(t):
        return EvidenceLevel.WORKAROUND
    return EvidenceLevel.PROBLEM if t.strip() else EvidenceLevel.NONE


def _norm(text: Any) -> str:
    return re.sub(r"\s+", " ", str(text or "").strip().lower())


def canonical_url(url: str) -> str:
    raw = (url or "").strip()
    if not raw:
        return ""
    p = urlsplit(raw)
    return urlunsplit((p.scheme.lower(), p.netloc.lower(), p.path.rstrip("/"), p.query, ""))


def stable_evidence_id(*, author: str, url: str, quote: str) -> str:
    """Idempotent identity: same author + canonical URL + quote = same evidence,
    however many times it is re-imported or re-cited."""
    digest = hashlib.sha256(
        f"{_norm(author)}\n{canonical_url(url)}\n{_norm(quote)}".encode()).hexdigest()
    return f"ev-{digest[:16]}"


class DemandEvidenceRecord(BaseModel):
    evidence_id: str = ""
    quote: str
    context: str = ""
    url: str = ""
    platform: str = ""
    author: Optional[str] = None
    created_at: Optional[datetime] = None      # original publication; None = unknown, never fetched_at
    retrieved_at: Optional[datetime] = None
    origin: str = "avc_researcher"              # muse | avc_researcher | external | other explicit source
    problem_hint: str = ""                      # researcher's interpretation, kept separate from the quote
    opportunity_id: Optional[str] = None
    buyer_segment: Optional[str] = None
    existing_solution: Optional[str] = None
    level: EvidenceLevel = EvidenceLevel.PROBLEM
    verification_state: str = "received"        # received | source_verified | problem_established | corroborated
    classification: str = ""                    # supplier's original classification/reasoning, preserved
    research_priority: Optional[float] = None   # prioritisation signal only; NOT calibrated profit probability
    confidence: Optional[float] = None
    confidence_reasons: List[str] = Field(default_factory=list)

    def model_post_init(self, __context: Any) -> None:
        if not self.evidence_id:
            self.evidence_id = stable_evidence_id(
                author=self.author or "", url=self.url, quote=self.quote)


def _parse_dt(value: Any) -> Optional[datetime]:
    if isinstance(value, datetime):
        return value
    if isinstance(value, str) and value.strip():
        try:
            return datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
    return None


def evidence_from_external_entry(entry: Dict[str, Any]) -> DemandEvidenceRecord:
    """Adapter for state/external_evidence.json entries (Muse weekly researcher).
    Preserves quote/url/author/timestamps/classification; created_at only from an
    explicit publication field, never copied from fetched_at."""
    source = str(entry.get("source") or "").strip()
    origin = "muse" if source.lower().startswith(("claude", "muse")) else "external"
    quote = str(entry.get("quote") or "").strip()
    return DemandEvidenceRecord(
        quote=quote,
        context=str(entry.get("context") or ""),
        url=str(entry.get("url") or "").strip(),
        platform=str(entry.get("platform") or source),
        author=str(entry.get("author") or "").strip() or None,
        created_at=_parse_dt(entry.get("published_at") or entry.get("created_at")),
        retrieved_at=_parse_dt(entry.get("fetched_at") or entry.get("retrieved_at")),
        origin=origin,
        problem_hint=str(entry.get("problem_hint") or ""),
        opportunity_id=str(entry.get("opportunity_id") or "").strip() or None,
        buyer_segment=str(entry.get("buyer_segment") or "").strip() or None,
        existing_solution=str(entry.get("existing_solution") or "").strip() or None,
        level=classify_evidence_level(quote),
        verification_state="received",
        classification=str(entry.get("classification") or entry.get("reasoning") or ""),
        research_priority=entry.get("research_priority") if isinstance(
            entry.get("research_priority"), (int, float)) else None,
    )


def dedupe_evidence(records: List[DemandEvidenceRecord]) -> List[DemandEvidenceRecord]:
    """First occurrence wins; re-imports/reposts of the same evidence collapse."""
    seen: set[str] = set()
    out: List[DemandEvidenceRecord] = []
    for rec in records:
        if rec.evidence_id in seen:
            continue
        seen.add(rec.evidence_id)
        out.append(rec)
    return out


class FunnelStage(str, Enum):
    PAGE_VIEW = "page_view"
    QUALIFIED_VISIT = "qualified_visit"
    CTA_CLICK = "cta_click"
    SIGNUP_OR_LEAD = "signup_or_lead"
    CHECKOUT_STARTED = "checkout_started"
    PURCHASE = "purchase"
    REFUND = "refund"


class FunnelEvent(BaseModel):
    """One measured funnel event. Simulated events are tagged and excluded from
    verdicts; visitor identity is an anonymised hash only, never raw email."""
    event_id: str = ""
    venture_id: Optional[str] = None
    opportunity_id: Optional[str] = None
    experiment_id: Optional[str] = None
    variant: Optional[str] = None
    stage: FunnelStage
    at: datetime = Field(default_factory=utc_now)
    channel: Optional[str] = None
    visitor_hash: Optional[str] = None
    qualified: Optional[bool] = None       # None = unknown, not unqualified
    commitment: bool = False               # purchase commitment, separate from casual signup
    amount_cents: Optional[int] = None
    is_simulated: bool = False
    source: str = ""

    def model_post_init(self, __context: Any) -> None:
        if not self.event_id:
            digest = hashlib.sha256(
                f"{self.opportunity_id or self.venture_id}|{self.stage.value}|"
                f"{self.visitor_hash}|{self.at.isoformat()}|{self.source}".encode()).hexdigest()
            self.event_id = f"fe-{digest[:16]}"


class PredictionOutcome(BaseModel):
    """Predictions recorded before building; actuals later. Missing = None."""
    venture_id: Optional[str] = None
    opportunity_id: Optional[str] = None
    predicted_viability: Optional[float] = None
    predicted_demand: Optional[float] = None
    predicted_conversion: Optional[float] = None
    predicted_revenue_cents: Optional[int] = None
    estimated_build_hours: Optional[float] = None
    predicted_qa_risk: Optional[float] = None
    actual_build_hours: Optional[float] = None
    actual_qa_score: Optional[float] = None
    deployment_state: Optional[str] = None
    visitors: Optional[int] = None
    qualified_visits: Optional[int] = None
    leads: Optional[int] = None
    checkout_starts: Optional[int] = None
    purchases: Optional[int] = None
    gross_revenue_cents: Optional[int] = None
    refunds_cents: Optional[int] = None
    operating_costs_cents: Optional[int] = None

    def calibration_pair(self, predicted: str, actual: str) -> Optional[tuple]:
        """(predicted, actual) only when BOTH exist; otherwise not trainable."""
        p, a = getattr(self, predicted, None), getattr(self, actual, None)
        return (p, a) if p is not None and a is not None else None


def commercial_assessment(quotes: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Explainable commercial summary of gate quotes. Corroboration (2+ authors)
    never by itself establishes willingness to pay."""
    per_author: Dict[str, str] = {}
    for q in quotes:
        author = _norm(q.get("author"))
        if not author:
            continue
        level = classify_evidence_level(f"{q.get('quote') or ''} {q.get('context') or ''}")
        if author not in per_author or LEVEL_ORDER[level] > LEVEL_ORDER[EvidenceLevel(per_author[author])]:
            per_author[author] = level.value
    counts: Dict[str, int] = {}
    for level in per_author.values():
        counts[level] = counts.get(level, 0) + 1
    highest = max(per_author.values(), key=lambda v: LEVEL_ORDER[EvidenceLevel(v)], default="none")
    return {
        "per_author_level": per_author,
        "level_counts": counts,
        "highest_level": highest,
        "distinct_authors": len(per_author),
        "corroboration_established": len(per_author) >= 2,
        "active_search_established": any(
            LEVEL_ORDER[EvidenceLevel(v)] >= LEVEL_ORDER[EvidenceLevel.ACTIVE_SEARCH]
            for v in per_author.values()),
        "existing_spend_established": any(
            LEVEL_ORDER[EvidenceLevel(v)] >= LEVEL_ORDER[EvidenceLevel.EXISTING_SPEND]
            for v in per_author.values()),
        "willingness_to_pay_established": any(
            v == EvidenceLevel.PURCHASE_COMMITMENT.value for v in per_author.values()),
        "note": "corroboration is not willingness to pay; levels from explicit quote words only",
    }
