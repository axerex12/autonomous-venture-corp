"""Research signal quality evaluation, commercial-intent classification, and cross-domain deduplication."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from enum import Enum
from typing import Dict, List, Optional, Sequence, Tuple
from urllib.parse import urlsplit, urlunsplit

from pydantic import BaseModel, Field

from avc.models import utc_now
from avc.research import LiveMarketDigest, MarketSignalItem


class CommercialIntentTier(str, Enum):
    NONE = "none"
    PROBLEM_DISCUSSION = "problem_discussion"
    FEATURE_REQUEST = "feature_request"
    ACTIVE_SOLUTION_SEARCH = "active_solution_search"
    WILLINGNESS_TO_PAY = "willingness_to_pay"


class SourceReliabilityProfile(BaseModel):
    source: str
    domain: str = ""
    signals_seen: int = Field(default=0, ge=0)
    verified_quotes: int = Field(default=0, ge=0)
    rejected_quotes: int = Field(default=0, ge=0)
    commercial_hits: int = Field(default=0, ge=0)
    reliability_score: float = Field(default=0.5, ge=0.0, le=1.0)


class SignalQualityAssessment(BaseModel):
    source_id: str
    source: str
    domain: str
    url: str
    author: str
    has_author: bool
    has_provenance: bool
    intent_tier: CommercialIntentTier
    social_engagement_only: bool
    recency_weight: float = Field(ge=0.0, le=1.0)
    source_reliability: float = Field(ge=0.0, le=1.0)
    problem_strength_score: float = Field(ge=0.0, le=1.0)
    duplicate_of: Optional[str] = None
    overall_quality_score: float = Field(ge=0.0, le=1.0)


class ResearchQualityReport(BaseModel):
    total_signals: int
    unique_signals: int
    duplicate_count: int
    independent_sources_count: int
    provenance_coverage: float = Field(ge=0.0, le=1.0)
    intent_breakdown: Dict[str, int] = Field(default_factory=dict)
    willingness_to_pay_count: int = 0
    active_search_count: int = 0
    research_confidence: float = Field(ge=0.0, le=1.0)
    assessments: List[SignalQualityAssessment] = Field(default_factory=list)


_WTP_RE = re.compile(
    r"\b(?:would\s+pay|willing\s+to\s+pay|happy\s+to\s+pay|budget\s+for|pay\s+\$?\d+|"
    r"paid\s+(?:tool|app|solution|software)|subscription\s+for|shut\s+up\s+and\s+take\s+my\s+money)\b",
    re.IGNORECASE,
)
_SEARCH_RE = re.compile(
    r"\b(?:looking\s+for\s+(?:a|an)\s+\w+|is\s+there\s+(?:a|an)\s+(?:tool|app|service|way)|"
    r"alternative\s+to|recommend\s+(?:a|an)\s+\w+|anyone\s+know\s+(?:a|an)\s+\w+|what\s+do\s+you\s+use\s+for)\b",
    re.IGNORECASE,
)
_FEATURE_RE = re.compile(
    r"\b(?:feature\s+request|wish\s+there\s+was|please\s+add|would\s+be\s+nice\s+if|upvote\s+this\s+request)\b",
    re.IGNORECASE,
)
_PROBLEM_RE = re.compile(
    r"\b(?:struggling\s+with|frustrated\s+(?:with|by)|manual\s+workaround|takes\s+hours|"
    r"broken|cannot\s+export|can't\s+export|painful|tedious|wasting\s+time)\b",
    re.IGNORECASE,
)

_TOKEN_RE = re.compile(r"[a-z0-9]{3,}")
_STOP_WORDS = frozenset({"the", "and", "for", "with", "that", "this", "from", "are", "was", "have", "you", "your"})


def classify_commercial_intent(title: str, summary: str) -> Tuple[CommercialIntentTier, bool]:
    """Classify signal text into explicit intent tiers.

    Returns (tier, social_engagement_only). Never infers purchase intent from upvotes/comments.
    """
    text = f"{title or ''} {summary or ''}".strip()
    if not text:
        return CommercialIntentTier.NONE, True
    if _WTP_RE.search(text):
        return CommercialIntentTier.WILLINGNESS_TO_PAY, False
    if _SEARCH_RE.search(text):
        return CommercialIntentTier.ACTIVE_SOLUTION_SEARCH, False
    if _FEATURE_RE.search(text):
        return CommercialIntentTier.FEATURE_REQUEST, False
    if _PROBLEM_RE.search(text):
        return CommercialIntentTier.PROBLEM_DISCUSSION, False
    return CommercialIntentTier.NONE, True


def recency_weight(
    published_at: Optional[datetime],
    *,
    now: Optional[datetime] = None,
    half_life_days: float = 30.0,
) -> float:
    """Exponential recency weight in [0.05, 1.0]; missing timestamps return conservative 0.5."""
    if published_at is None:
        return 0.5
    ref = now or utc_now()
    pub = published_at if published_at.tzinfo is not None else published_at.replace(tzinfo=timezone.utc)
    ref_utc = ref if ref.tzinfo is not None else ref.replace(tzinfo=timezone.utc)
    age_days = max(0.0, (ref_utc - pub).total_seconds() / 86400.0)
    weight = 0.5 ** (age_days / max(1.0, half_life_days))
    return round(max(0.05, min(1.0, weight)), 4)


def _canonical_url(url: str) -> str:
    raw = (url or "").strip()
    if not raw:
        return ""
    parts = urlsplit(raw)
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path.rstrip("/"), "", ""))


def _norm_tokens(text: str) -> set[str]:
    return {w for w in _TOKEN_RE.findall((text or "").lower()) if w not in _STOP_WORDS}


def deduplicate_signals_across_domains(
    signals: Sequence[MarketSignalItem],
) -> Tuple[List[MarketSignalItem], Dict[str, str]]:
    """Detect duplicate signals by canonical URL or high cross-domain lexical overlap."""
    unique: List[MarketSignalItem] = []
    duplicate_map: Dict[str, str] = {}
    seen_urls: Dict[str, str] = {}
    seen_titles: Dict[str, str] = {}
    seen_tokens: List[Tuple[str, set[str], str]] = []

    for idx, sig in enumerate(signals):
        sid = sig.source_id or f"sig_{idx}"
        canon_url = _canonical_url(sig.url)
        norm_title = " ".join(_TOKEN_RE.findall((sig.title or "").lower()))
        tokens = _norm_tokens(f"{sig.title} {sig.summary}")
        domain = urlsplit(sig.url).hostname or sig.source

        dup_of: Optional[str] = None
        if canon_url and canon_url in seen_urls:
            dup_of = seen_urls[canon_url]
        elif norm_title and norm_title in seen_titles:
            dup_of = seen_titles[norm_title]
        elif tokens:
            for prev_sid, prev_tokens, _ in seen_tokens:
                union = tokens | prev_tokens
                if union and (len(tokens & prev_tokens) / len(union)) >= 0.72:
                    dup_of = prev_sid
                    break

        if dup_of is not None:
            duplicate_map[sid] = dup_of
            continue

        unique.append(sig)
        if canon_url:
            seen_urls[canon_url] = sid
        if norm_title:
            seen_titles[norm_title] = sid
        seen_tokens.append((sid, tokens, domain))

    return unique, duplicate_map


def update_source_reliability(
    profiles: Dict[str, SourceReliabilityProfile],
    *,
    source: str,
    domain: str = "",
    verified: bool,
    commercial_hit: bool = False,
) -> SourceReliabilityProfile:
    """Update Laplace-smoothed reliability score for a source/domain pair."""
    key = f"{source}:{domain}".lower()
    prof = profiles.get(key)
    if prof is None:
        prof = SourceReliabilityProfile(source=source, domain=domain)
    prof.signals_seen += 1
    if verified:
        prof.verified_quotes += 1
    else:
        prof.rejected_quotes += 1
    if commercial_hit:
        prof.commercial_hits += 1
    # Laplace smoothing: starts at 0.5, rises toward 1.0 with verified quotes & commercial hits.
    denom = prof.verified_quotes + prof.rejected_quotes + 2
    base = (prof.verified_quotes + 1) / denom
    # commercial hits add a capped bonus: repeated similar content cannot max reliability alone
    bonus = min(0.1, 0.02 * prof.commercial_hits) if prof.verified_quotes > prof.rejected_quotes else 0.0
    prof.reliability_score = round(min(0.95, base + bonus), 4)
    profiles[key] = prof
    return prof


def _problem_strength(sig: MarketSignalItem, intent: CommercialIntentTier) -> float:
    base = {
        CommercialIntentTier.WILLINGNESS_TO_PAY: 0.90,
        CommercialIntentTier.ACTIVE_SOLUTION_SEARCH: 0.75,
        CommercialIntentTier.FEATURE_REQUEST: 0.50,
        CommercialIntentTier.PROBLEM_DISCUSSION: 0.45,
        CommercialIntentTier.NONE: 0.10,
    }[intent]
    has_detail = len((sig.summary or "").strip()) >= 40
    has_author = bool((sig.author or "").strip())
    bonus = (0.05 if has_detail else 0.0) + (0.05 if has_author else 0.0)
    return round(min(1.0, base + bonus), 4)


def evaluate_research_digest(
    digest: LiveMarketDigest,
    *,
    reliability_profiles: Optional[Dict[str, SourceReliabilityProfile]] = None,
    now: Optional[datetime] = None,
) -> ResearchQualityReport:
    """Assess signal provenance, deduplication, commercial intent, and overall confidence."""
    profiles = reliability_profiles or {}
    _, dup_map = deduplicate_signals_across_domains(digest.items)
    assessments: List[SignalQualityAssessment] = []
    intent_counts: Dict[str, int] = {t.value: 0 for t in CommercialIntentTier}
    distinct_sources: set[str] = set()

    for idx, sig in enumerate(digest.items):
        sid = sig.source_id or f"sig_{idx}"
        domain = urlsplit(sig.url).hostname or ""
        author = (sig.author or "").strip()
        has_author = bool(author)
        has_provenance = bool((sig.url or "").strip() and has_author and not sig.synthetic)
        intent, social_only = classify_commercial_intent(sig.title, sig.summary)
        prof_key = f"{sig.source}:{domain}".lower()
        rel = profiles[prof_key].reliability_score if prof_key in profiles else 0.5
        rec = recency_weight(sig.created_at, now=now)  # original creation, never retrieval time
        strength = _problem_strength(sig, intent)
        dup_of = dup_map.get(sid)

        if dup_of is not None:
            overall = round(0.1 * strength, 4)
        else:
            intent_counts[intent.value] = intent_counts.get(intent.value, 0) + 1
            distinct_sources.add(domain or sig.source)
            overall = round(
                min(1.0, (0.45 * strength) + (0.25 * rel) + (0.15 * rec) + (0.15 if has_provenance else 0.0)),
                4,
            )

        assessments.append(
            SignalQualityAssessment(
                source_id=sid,
                source=sig.source,
                domain=domain,
                url=sig.url,
                author=author,
                has_author=has_author,
                has_provenance=has_provenance,
                intent_tier=intent,
                social_engagement_only=social_only,
                recency_weight=rec,
                source_reliability=rel,
                problem_strength_score=strength,
                duplicate_of=dup_of,
                overall_quality_score=overall,
            )
        )

    total = len(digest.items)
    unique_count = total - len(dup_map)
    provenance_cov = round(sum(1 for a in assessments if a.has_provenance) / total, 4) if total else 0.0
    wtp_count = intent_counts.get(CommercialIntentTier.WILLINGNESS_TO_PAY.value, 0)
    search_count = intent_counts.get(CommercialIntentTier.ACTIVE_SOLUTION_SEARCH.value, 0)

    if unique_count == 0:
        confidence = 0.0
    else:
        non_dup = [a for a in assessments if a.duplicate_of is None]
        mean_q = sum(a.overall_quality_score for a in non_dup) / len(non_dup)
        diversity_factor = min(1.0, len(distinct_sources) / 3.0)
        confidence = round(min(1.0, 0.7 * mean_q + 0.3 * diversity_factor), 4)

    return ResearchQualityReport(
        total_signals=total,
        unique_signals=unique_count,
        duplicate_count=len(dup_map),
        independent_sources_count=len(distinct_sources),
        provenance_coverage=provenance_cov,
        intent_breakdown=intent_counts,
        willingness_to_pay_count=wtp_count,
        active_search_count=search_count,
        research_confidence=confidence,
        assessments=assessments,
    )
