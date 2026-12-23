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
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, List, Mapping, Optional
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

# THE single commercial-intent classifier implementation. source_quality's
# classify_commercial_intent delegates here (tier mapping only); do not add a
# second pattern set elsewhere. Every pattern is negation-guarded: a match
# preceded in its clause by a negator ("not paying", "no budget", "never
# willing to pay") does not count, so refusal can never read as spend/commitment.
_SPEND_RE = re.compile(
    r"\b(?:i pay|we pay|currently pay|paying for|paying \$\d+|"
    r"(?:i(?:'m| am)|we(?:'re| are)|currently|now) paying|paid for|"
    r"paid (?:tool|app|solution|software|plan|subscription)|"
    r"subscription (?:costs|is)|spend(?:ing)? \$?\d+|costs? (?:me|us) \$?\d+)\b", re.I)
_COMMIT_RE = re.compile(
    r"\b(?:would (?:happily |gladly )?pay|willing to pay|happy to pay|gladly pay|"
    r"budget (?:for|approved|of)|approved budget|paid pilot|pay up to \$\d+|"
    r"take my money|sign me up|pre-?order|deposit)\b", re.I)
_SEARCH_RE = re.compile(
    r"\b(?:looking for|alternative to|recommend|anyone know|what do you use|"
    r"is there (?:a|an) (?:tool|app|service|way)|switching from|replacement for)\b", re.I)
_WORKAROUND_RE = re.compile(
    r"\b(?:workaround|manually|by hand|spreadsheet|script(?:ed)? (?:it|my own)|"
    r"takes (?:me )?(?:hours|\d+ (?:hours|minutes))|every (?:day|week) i)\b", re.I)
_PROBLEM_RE = re.compile(
    r"\b(?:struggl\w*|frustrat\w*|broken|crash\w*|painful|tedious|wasting time|problem|issue|"
    r"hate|annoy\w*|doesn't work|not working|unable|can't|cannot|fails?|missing)\b", re.I)

# Commercial-tier negators. "nobody/noone/no one/unlikely" matter: "nobody
# would pay for this" is refusal, not a purchase commitment. ("no one" is
# also caught by "no"; the bigram is checked explicitly so the intent is
# clear and survives any future narrowing of bare "no".)
_NEGATORS = frozenset({
    "not", "no", "never", "without", "unwilling", "refuse", "refuses", "refusing",
    "zero", "none", "cannot", "nope", "hardly", "nobody", "noone", "unlikely",
    "doubt", "doubtful",
})
_NEGATOR_BIGRAMS = (("no", "one"), ("no", "body"))


def has_unnegated_match(pattern: "re.Pattern[str]", text: str, *, window: int = 6,
                        separators: str = ".!?;\n") -> bool:
    """True when `pattern` matches somewhere not negated in its clause.

    Negation = a negator word (or "no one" bigram) within `window` words
    before the match in the same clause (clauses split on `separators`), or
    "nothing"/"zero" immediately after it ("would pay nothing"). Existential
    "no alternative to X" is not intent negation and still counts as search.

    Commercial tiers use the default wide window. The problem tier passes a
    narrow window + comma clause breaks: a distant "no" ("no way to export,
    it is broken") states the problem, it does not negate it; only an
    adjacent negator ("no problem", "isn't broken", "never had an issue")
    suppresses a problem match."""
    t = text or ""
    for match in pattern.finditer(t):
        clause_start = max(t.rfind(c, 0, match.start()) for c in separators) + 1
        words = [w.removesuffix("'s") for w in
                 re.findall(r"[a-z']+", t[clause_start:match.start()].lower())][-window:]
        negated = any(w in _NEGATORS or w.endswith("n't") for w in words)
        if not negated:
            negated = any(tuple(words[i:i + 2]) == bigram
                          for bigram in _NEGATOR_BIGRAMS
                          for i in range(len(words) - 1))
        if negated and words and words[-1] == "no" and match.group(0).lower().startswith("alternative"):
            negated = False
        if negated:
            continue
        if re.match(r"\s+(?:nothing|zero)\b", t[match.end():match.end() + 20].lower()):
            continue
        return True
    return False


def classify_evidence_level(text: str) -> EvidenceLevel:
    """Deterministic commercial level of a quote/context. Never infers purchase
    intent from popularity; only explicit, unnegated words count. Text with no
    commercial/problem signal is NONE (hype is not a problem statement)."""
    t = text or ""
    if has_unnegated_match(_COMMIT_RE, t):
        return EvidenceLevel.PURCHASE_COMMITMENT
    if has_unnegated_match(_SPEND_RE, t):
        return EvidenceLevel.EXISTING_SPEND
    if has_unnegated_match(_SEARCH_RE, t):
        return EvidenceLevel.ACTIVE_SEARCH
    if has_unnegated_match(_WORKAROUND_RE, t):
        return EvidenceLevel.WORKAROUND
    # Problem tier: narrow negation window + comma clauses (see
    # has_unnegated_match). "no way to export, it is broken" and "no export
    # button and it crashes" are problem statements, not negated ones.
    if has_unnegated_match(_PROBLEM_RE, t, window=3, separators=".!?;\n,"):
        return EvidenceLevel.PROBLEM
    return EvidenceLevel.NONE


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
            parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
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
    """Predictions recorded before building; actuals later. Missing = None.

    Batch 7: the production record is intelligence.predictions.PredictionRecord
    + ActualOutcomeRecord (immutable append-only store); this contract remains
    the compact interchange shape and now carries segment/channel/basis."""
    venture_id: Optional[str] = None
    opportunity_id: Optional[str] = None
    prediction_id: Optional[str] = None
    expected_segment: Optional[str] = None
    expected_channel: Optional[str] = None
    evidence_level: Optional[str] = None
    evidence_basis: List[str] = Field(default_factory=list)
    uncertainty: Optional[str] = None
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
    refunds_count: Optional[int] = None
    operating_costs_cents: Optional[int] = None
    support_tickets: Optional[int] = None
    failure_stage: Optional[str] = None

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
    for level_name in per_author.values():
        counts[level_name] = counts.get(level_name, 0) + 1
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


# Commercial evidence dimensions the internal Researcher must fill (§5.5/§7.3).
# Muse supplies broad discovery/corroboration weekly; AVC's Researcher fills
# these gaps and verifies, instead of re-finding Muse's quotes.
COMMERCIAL_GAP_DIMENSIONS = (
    "active_search", "existing_spend", "willingness_to_pay", "buyer_segment",
    "competitor_pricing",
)


def commercial_evidence_gaps(
    *,
    external_items: Any = (),
    opportunity_records: Any = (),
) -> Dict[str, Any]:
    """Deterministic commercial-evidence gap summary for the Researcher context.

    ``external_items`` are digest records (duck-typed: origin/evidence_id/
    source_id/author/tags/summary); Muse-origin items are marked so the
    Researcher reuses/verifies them instead of searching for the same quotes.
    ``opportunity_records`` are queued opportunities (duck-typed title/evidence)
    whose gate ``commercial`` assessment and competitor check are read.
    """
    muse_items: List[Dict[str, Any]] = []
    levels: List[EvidenceLevel] = []
    buyer_known = False
    for item in external_items or ():
        origin = str(getattr(item, "origin", "") or "")
        tags = list(getattr(item, "tags", []) or [])
        if origin == "muse" or "origin:muse" in tags:
            level = classify_evidence_level(str(getattr(item, "summary", "") or ""))
            levels.append(level)
            muse_items.append({
                "evidence_id": str(getattr(item, "evidence_id", "") or ""),
                "source_id": str(getattr(item, "source_id", "") or ""),
                "author": str(getattr(item, "author", "") or ""),
                "level": level.value,
                "origin": "muse",
            })
        if any(str(t).startswith("buyer_segment:") and str(t).split(":", 1)[1].strip()
               for t in tags):
            buyer_known = True
    opportunities: List[Dict[str, Any]] = []
    competitor_verified = False
    for opp in opportunity_records or ():
        evidence = getattr(opp, "evidence", None)
        evidence = evidence if isinstance(evidence, dict) else {}
        commercial_raw = evidence.get("commercial")
        commercial = commercial_raw if isinstance(commercial_raw, dict) else {}
        opp_highest = str(commercial.get("highest_level") or "none")
        try:
            opp_level = EvidenceLevel(opp_highest)
        except ValueError:
            opp_level = EvidenceLevel.NONE
            opp_highest = "none"
        if commercial:
            levels.append(opp_level)
        check = evidence.get("competitor_check")
        verified = evidence.get("verified")
        opp_competitor = bool(
            (isinstance(check, dict) and check.get("verified"))
            or (isinstance(verified, dict) and verified.get("competitors")))
        competitor_verified = competitor_verified or opp_competitor
        # Explicit buyer_segment only: a model-claimed target audience in
        # assumptions is not an identified buyer segment.
        opp_buyer = bool(str(
            getattr(opp, "buyer_segment", "") or evidence.get("buyer_segment")
            or "").strip())
        buyer_known = buyer_known or opp_buyer
        # Per-opportunity breakdown: THIS opp's own evidence only. The pooled
        # top-level established/gaps below mix Muse items and every queued
        # opp, so one opp's spend must never read as another opp's gap filled.
        opp_established = {
            "active_search": bool(commercial.get("active_search_established"))
                or LEVEL_ORDER[opp_level] >= LEVEL_ORDER[EvidenceLevel.ACTIVE_SEARCH],
            "existing_spend": bool(commercial.get("existing_spend_established"))
                or LEVEL_ORDER[opp_level] >= LEVEL_ORDER[EvidenceLevel.EXISTING_SPEND],
            "willingness_to_pay": bool(commercial.get("willingness_to_pay_established"))
                or opp_level == EvidenceLevel.PURCHASE_COMMITMENT,
            "buyer_segment": opp_buyer,
            "competitor_pricing": opp_competitor,
        }
        opportunities.append({
            "title": str(getattr(opp, "title", "") or ""),
            "opportunity_id": str(getattr(opp, "opportunity_id", "") or ""),
            "highest_level": opp_highest,
            "active_search_established": opp_established["active_search"],
            "existing_spend_established": opp_established["existing_spend"],
            "willingness_to_pay_established": opp_established["willingness_to_pay"],
            "has_commercial_evidence": bool(commercial),
            "established": opp_established,
            "gaps": [d for d in COMMERCIAL_GAP_DIMENSIONS if not opp_established[d]],
        })
    highest = max(levels, key=lambda lv: LEVEL_ORDER[lv], default=EvidenceLevel.NONE)
    established = {
        "active_search": LEVEL_ORDER[highest] >= LEVEL_ORDER[EvidenceLevel.ACTIVE_SEARCH],
        "existing_spend": LEVEL_ORDER[highest] >= LEVEL_ORDER[EvidenceLevel.EXISTING_SPEND],
        "willingness_to_pay": highest == EvidenceLevel.PURCHASE_COMMITMENT,
        "buyer_segment": buyer_known,
        "competitor_pricing": competitor_verified,
    }
    return {
        "muse_evidence": muse_items,
        "muse_evidence_count": len(muse_items),
        "opportunities": opportunities,
        # Alias naming the per-opp view explicitly; same list as opportunities.
        "per_opportunity": opportunities,
        "highest_level": highest.value,
        "established": established,
        "gaps": [d for d in COMMERCIAL_GAP_DIMENSIONS if not established[d]],
        "gaps_scope": "pooled across Muse evidence and all queued opportunities; "
                      "see per_opportunity[].gaps for each opportunity's own gaps",
    }


def commercial_gap_context(summary: Mapping[str, Any]) -> str:
    """Researcher prompt context: existing (Muse) evidence + gaps to fill.

    AVC's own deterministic text (ids/levels only, no quote text), so it sits
    outside the untrusted-data fences in the prompt.
    """
    muse = summary.get("muse_evidence") or []
    lines = [
        "Commercial evidence gaps (AVC's deterministic assessment; Muse does broad "
        "weekly discovery, you fill gaps and verify — do not duplicate Muse):",
        f"- Highest commercial level already established (pooled): {summary.get('highest_level', 'none')}",
        "- Gaps to fill this sprint: "
        + (", ".join(summary.get("gaps") or []) or "none")
        + " (pooled across Muse evidence and all queued opportunities; "
        "per-opportunity gaps are listed below — one opportunity's evidence "
        "does not fill another's gap)",
        "- For each opportunity, actively look for: people actively searching for a "
        "solution/alternative, existing spend on a workaround or competitor, credible "
        "willingness to pay (budget/paid pilot/commitment), the identifiable buyer "
        "segment/role, and a same-job competitor with its paid plan price. A complaint "
        "alone is problem evidence, not willingness to pay; corroboration is not WTP.",
    ]
    if muse:
        lines.append(
            f"- Muse already supplied {len(muse)} evidence item(s) below (origin=muse). "
            "Reuse and verify these; do NOT search for the same quotes again or count "
            "them as your own finds. They pass the same gate as any other evidence:")
        for item in muse[:12]:
            lines.append(
                f"  - origin=muse evidence_id={item.get('evidence_id') or '?'} "
                f"source_id={item.get('source_id') or '?'} author={item.get('author') or '?'} "
                f"level={item.get('level') or 'problem'}")
    opps = summary.get("opportunities") or []
    # Titles are model-written and this text sits outside the untrusted-data
    # fences: only opportunities with commercial evidence get a title line
    # (the pre-existing surface, sanitised below). Opportunities without any
    # commercial evidence are summarised by count + gaps, no title, so a
    # queued title can never enter the prompt unfenced through here.
    no_evidence = [o for o in opps if not o.get("has_commercial_evidence", True)]
    if no_evidence:
        union_gaps = [d for d in COMMERCIAL_GAP_DIMENSIONS
                      if any(d in (o.get("gaps") or []) for o in no_evidence)]
        lines.append(
            f"- {len(no_evidence)} queued opportunity(ies) have no commercial "
            "evidence yet; gaps among them: "
            + (", ".join(union_gaps) or "none"))
    for opp in [o for o in opps if o.get("has_commercial_evidence", True)][:6]:
        # Title is model-written: sanitise to plain words before it enters the
        # prompt outside the untrusted-data fences (no brackets/newlines/ids).
        title = re.sub(r"[^A-Za-z0-9 ,.&'()/-]", " ", str(opp.get("title") or ""))
        title = re.sub(r"\s+", " ", title).strip()[:80]
        opp_gaps = ", ".join(opp.get("gaps") or []) or "none"
        lines.append(
            f"- Queued opportunity{(' ' + repr(title)) if title else ''} commercial level: "
            f"{opp.get('highest_level')} "
            f"(active_search={opp.get('active_search_established')}, "
            f"spend={opp.get('existing_spend_established')}, "
            f"wtp={opp.get('willingness_to_pay_established')}); "
            f"gaps for this opportunity: {opp_gaps}")
    return "\n".join(lines)
