"""Research signal quality evaluation, commercial-intent classification, and cross-domain deduplication."""

from __future__ import annotations

import hashlib
import re
from datetime import datetime, timezone
from enum import Enum
from typing import Dict, List, Optional, Sequence, Tuple
from urllib.parse import urlsplit, urlunsplit

from pydantic import BaseModel, Field

from avc.contracts import EvidenceLevel, classify_evidence_level, has_unnegated_match
from avc.models import utc_now
from avc.research import LiveMarketDigest, MarketSignalItem


class CommercialIntentTier(str, Enum):
    NONE = "none"
    PROBLEM_DISCUSSION = "problem_discussion"
    FEATURE_REQUEST = "feature_request"
    ACTIVE_SOLUTION_SEARCH = "active_solution_search"
    WILLINGNESS_TO_PAY = "willingness_to_pay"


# Cap on remembered evidence identities per profile: enough to stop the
# corpus/external set (re-added every sprint) recounting, bounded so the
# persisted JSON cannot grow without limit. Oldest identities fall off first;
# an identity that old recounting once is harmless.
# >= research corpus cap (2000) + external inbox, or evicted identities recount.
MAX_SEEN_EVIDENCE_IDS = 5000


class SourceReliabilityProfile(BaseModel):
    source: str
    domain: str = ""
    signals_seen: int = Field(default=0, ge=0)
    verified_quotes: int = Field(default=0, ge=0)
    rejected_quotes: int = Field(default=0, ge=0)
    commercial_hits: int = Field(default=0, ge=0)
    reliability_score: float = Field(default=0.5, ge=0.0, le=1.0)
    # Round-2: identities already folded into the counters above. The digest
    # re-includes corpus + external items every sprint and boardroom seeds
    # the persisted profiles, so without this the same items recounted
    # (signals/verified/commercial) each sprint and reliability self-inflated
    # toward the cap with no new evidence. Default empty = old persisted
    # JSON loads unchanged (its counters stand; items recount at most once
    # more, then are remembered).
    seen_evidence_ids: List[str] = Field(default_factory=list)
    # Gate outcomes are the stronger signal (verbatim + qualification judge,
    # or qualification rejection) and move reliability with extra weight;
    # deduped separately so a quote counted for provenance can still count
    # once for its gate outcome. See apply_gate_outcome.
    gate_passes: int = Field(default=0, ge=0)
    gate_rejections: int = Field(default=0, ge=0)
    seen_gate_evidence_ids: List[str] = Field(default_factory=list)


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
    evidence_id: str = ""  # stable provenance identity, preserved end-to-end
    origin: str = ""  # muse | avc_researcher | external | synthetic
    retrieved_at: Optional[datetime] = None
    # True when this identity was already in the seeded reliability profile
    # (corpus/external re-inclusion): assessed for ranking, but NOT recounted
    # into signals/verified/commercial.
    already_seen: bool = False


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
    # Reliability profiles after this digest's signals were folded in
    # (update_source_reliability); persist via StateStore to carry across sprints.
    source_reliability: Dict[str, SourceReliabilityProfile] = Field(default_factory=dict)


# Feature-request is a sub-classification of problem-level text only; all
# spend/commitment/search/workaround/problem detection lives in the single
# negation-guarded classifier in avc.contracts.
_FEATURE_RE = re.compile(
    r"\b(?:feature\s+request|wish\s+there\s+was|please\s+add|would\s+be\s+nice\s+if|upvote\s+this\s+request)\b",
    re.IGNORECASE,
)

_TOKEN_RE = re.compile(r"[a-z0-9]{3,}")
_STOP_WORDS = frozenset({"the", "and", "for", "with", "that", "this", "from", "are", "was", "have", "you", "your"})


def classify_commercial_intent(title: str, summary: str) -> Tuple[CommercialIntentTier, bool]:
    """Classify signal text into explicit intent tiers.

    Delegates to the single negation-guarded classifier in avc.contracts
    (classify_evidence_level); this only maps its level to a tier, refining
    problem-level text into feature requests. Returns
    (tier, social_engagement_only). Never infers purchase intent from
    upvotes/comments, and refusal ("not paying", "no budget") is never WTP.
    """
    text = f"{title or ''} {summary or ''}".strip()
    if not text:
        return CommercialIntentTier.NONE, True
    level = classify_evidence_level(text)
    if level in (EvidenceLevel.PURCHASE_COMMITMENT, EvidenceLevel.EXISTING_SPEND):
        return CommercialIntentTier.WILLINGNESS_TO_PAY, False
    if level == EvidenceLevel.ACTIVE_SEARCH:
        return CommercialIntentTier.ACTIVE_SOLUTION_SEARCH, False
    if has_unnegated_match(_FEATURE_RE, text):
        return CommercialIntentTier.FEATURE_REQUEST, False
    if level in (EvidenceLevel.WORKAROUND, EvidenceLevel.PROBLEM):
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
    # Keep the query: HN/GitHub item identity lives there (item?id=1 != id=2);
    # dropping it deduped every HN post into one signal.
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path.rstrip("/"), parts.query, ""))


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


def signal_identity(sig: MarketSignalItem) -> str:
    """Stable identity for reliability dedupe: evidence_id first (preserved
    for muse/external/corpus items), then source_id (stable per fetched
    post), then a url+author+title hash for records carrying neither."""
    identity = (sig.evidence_id or "").strip() or (sig.source_id or "").strip()
    if identity:
        return identity
    digest = hashlib.sha256(
        f"{_canonical_url(sig.url)}\n{(sig.author or '').strip().lower()}\n"
        f"{(sig.title or '').strip().lower()}".encode()).hexdigest()
    return f"sig-{digest[:16]}"


def _remember(seen: List[str], identity: str) -> bool:
    """Append identity to a capped seen list; False when already present."""
    if identity in seen:
        return False
    seen.append(identity)
    if len(seen) > MAX_SEEN_EVIDENCE_IDS:
        del seen[: len(seen) - MAX_SEEN_EVIDENCE_IDS]
    return True


# A gate outcome (verbatim quote + qualification judge) is stronger evidence
# about a source than provenance alone, so it weighs double in the score.
_GATE_OUTCOME_WEIGHT = 2


def _recompute_reliability(prof: SourceReliabilityProfile) -> None:
    verified = prof.verified_quotes + _GATE_OUTCOME_WEIGHT * prof.gate_passes
    rejected = prof.rejected_quotes + _GATE_OUTCOME_WEIGHT * prof.gate_rejections
    # Laplace smoothing: starts at 0.5, rises toward 1.0 with verified quotes & commercial hits.
    base = (verified + 1) / (verified + rejected + 2)
    # commercial hits add a capped bonus: repeated similar content cannot max reliability alone
    bonus = min(0.1, 0.02 * prof.commercial_hits) if verified > rejected else 0.0
    prof.reliability_score = round(min(0.95, base + bonus), 4)


def _profile_for(profiles: Dict[str, SourceReliabilityProfile], source: str,
                 domain: str) -> SourceReliabilityProfile:
    key = f"{source}:{domain}".lower()
    prof = profiles.get(key)
    if prof is None:
        prof = SourceReliabilityProfile(source=source, domain=domain)
        profiles[key] = prof
    return prof


def update_source_reliability(
    profiles: Dict[str, SourceReliabilityProfile],
    *,
    source: str,
    domain: str = "",
    verified: bool,
    commercial_hit: bool = False,
    evidence_id: str = "",
) -> SourceReliabilityProfile:
    """Update Laplace-smoothed reliability score for a source/domain pair.

    Idempotent per evidence identity: when `evidence_id` is already in the
    profile's seen list (corpus/external items re-included next sprint) the
    profile is returned unchanged — no recount of signals/verified/
    commercial. Callers without an identity (legacy) always count, so pass
    signal_identity(sig) wherever one exists."""
    prof = _profile_for(profiles, source, domain)
    if evidence_id and not _remember(prof.seen_evidence_ids, evidence_id):
        return prof
    prof.signals_seen += 1
    if verified:
        prof.verified_quotes += 1
    else:
        prof.rejected_quotes += 1
    if commercial_hit:
        prof.commercial_hits += 1
    _recompute_reliability(prof)
    return prof


def apply_gate_outcome(
    profiles: Dict[str, SourceReliabilityProfile],
    *,
    source: str,
    domain: str = "",
    evidence_id: str = "",
    passed: bool,
) -> SourceReliabilityProfile:
    """Fold one demand-gate outcome into a source's reliability.

    `passed` = the quote verified verbatim AND passed source qualification;
    not passed = qualification rejected it. This is the path reliability
    should mainly move on: provenance alone (update_source_reliability)
    only says a record is well-formed, the gate says it stated a real
    problem. Deduped per evidence identity (separately from provenance
    counting), so re-running the gate on banked/corpus quotes each sprint
    cannot inflate or deflate a source. Without an identity it counts
    every call — gate callers always have one (quote evidence_id)."""
    prof = _profile_for(profiles, source, domain)
    if evidence_id and not _remember(prof.seen_gate_evidence_ids, evidence_id):
        return prof
    if passed:
        prof.gate_passes += 1
    else:
        prof.gate_rejections += 1
    _recompute_reliability(prof)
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
    """Assess signal provenance, deduplication, commercial intent, and overall confidence.

    Each unique signal is folded into the reliability profiles via
    update_source_reliability (verified = full provenance, commercial_hit =
    active-search/WTP intent), deduped by signal_identity: corpus/external
    items re-included every sprint are assessed (already_seen=True) but
    never recounted, so persisted reliability cannot self-inflate. Scoring
    uses the profile as it stood before this signal, and the updated
    profiles ride on the report so the caller can persist them across
    sprints. Input profiles are copied, never mutated."""
    profiles = {k: v.model_copy(deep=True) for k, v in (reliability_profiles or {}).items()}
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
        identity = signal_identity(sig)
        already_seen = bool(
            prof_key in profiles and identity in profiles[prof_key].seen_evidence_ids)

        if dup_of is not None:
            overall = round(0.1 * strength, 4)
        else:
            update_source_reliability(
                profiles, source=sig.source, domain=domain, verified=has_provenance,
                commercial_hit=intent in (CommercialIntentTier.WILLINGNESS_TO_PAY,
                                          CommercialIntentTier.ACTIVE_SOLUTION_SEARCH),
                evidence_id=identity)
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
                evidence_id=sig.evidence_id,
                origin=sig.origin,
                retrieved_at=sig.retrieved_at,
                already_seen=already_seen,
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
        source_reliability=profiles,
    )
