"""Batch 7 (§13.1-13.3): immutable pre-build predictions, actual outcomes, calibration.

Predictions are recorded BEFORE building and never rewritten: the store is
append-only, each record carries a content hash verified on load, a second
(different) prediction for the same venture/opportunity is rejected, and a
``created_at`` backdated against the store-stamped ``recorded_at`` is rejected.
Actual outcomes are append-only observations; unknown values stay ``None``
(never zero) and simulated records never train calibration. Calibration pairs
exist only where a stored prediction predates a real actual outcome — an
outcome without a stored prediction can never become a training pair (§15/13).
"""
from __future__ import annotations

import hashlib
import json
import os
import statistics
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional, Sequence

from pydantic import BaseModel, Field

from avc.contracts import FunnelEvent, FunnelStage
from avc.models import LedgerEntry, LedgerEntryType, VentureRecord, VentureStatus, utc_now

# A prediction claimed to be created long before it reaches the store is a
# backdate (reconstructed after outcomes were known), not a prediction.
MAX_CREATED_TO_RECORDED = timedelta(hours=1)
CLOCK_SKEW = timedelta(minutes=5)


class PredictionImmutabilityError(ValueError):
    """Raised on any attempt to mutate, backdate or replace a prediction."""


def _aware(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


class PredictionRecord(BaseModel):
    """What AVC expected before building. Ranges, not false precision."""

    prediction_id: str = ""
    venture_id: Optional[str] = None
    opportunity_id: Optional[str] = None
    title: str = ""
    venture_type: str = ""
    allocation_bucket: str = ""  # exploit | explore | wildcard (portfolio.py)
    expected_segment: Optional[str] = None
    expected_channel: Optional[str] = None
    evidence_level: str = "none"
    evidence_basis: List[str] = Field(default_factory=list)  # evidence ids / gate facts
    uncertainty: Literal["low", "medium", "high"] = "high"
    uncertainty_notes: str = ""
    predicted_viability: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    expected_traffic_30d_low: Optional[int] = Field(default=None, ge=0)
    expected_traffic_30d_high: Optional[int] = Field(default=None, ge=0)
    expected_qualified_leads_30d_low: Optional[int] = Field(default=None, ge=0)
    expected_qualified_leads_30d_high: Optional[int] = Field(default=None, ge=0)
    expected_conversion_rate_low: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    expected_conversion_rate_high: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    expected_price_cents: Optional[int] = Field(default=None, ge=0)
    expected_revenue_cents_30d_low: Optional[int] = Field(default=None, ge=0)
    expected_revenue_cents_30d_high: Optional[int] = Field(default=None, ge=0)
    expected_cost_cents: Optional[int] = Field(default=None, ge=0)
    expected_build_hours: Optional[float] = Field(default=None, ge=0.0)
    expected_time_to_revenue_days_low: Optional[int] = Field(default=None, ge=0)
    expected_time_to_revenue_days_high: Optional[int] = Field(default=None, ge=0)
    source: str = "boardroom_gate"  # boardroom_gate | explicit_api
    is_simulated: bool = False  # dry-run ventures: recorded, never trained on
    created_at: datetime = Field(default_factory=utc_now)
    recorded_at: Optional[datetime] = None  # stamped by the store, never caller-set in prod
    content_hash: str = ""

    def content_payload(self) -> Dict[str, Any]:
        data = self.model_dump(mode="json")
        data.pop("content_hash", None)
        # recorded_at stays in the hash: tampering with the store stamp
        # (e.g. backdating it to fake a pre-outcome prediction) breaks it.
        data.pop("prediction_id", None)
        return data

    def compute_hash(self) -> str:
        canonical = json.dumps(self.content_payload(), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode()).hexdigest()

    @property
    def expected_traffic_30d(self) -> Optional[float]:
        return _mid(self.expected_traffic_30d_low, self.expected_traffic_30d_high)

    @property
    def expected_qualified_leads_30d(self) -> Optional[float]:
        return _mid(self.expected_qualified_leads_30d_low,
                    self.expected_qualified_leads_30d_high)

    @property
    def expected_conversion_rate(self) -> Optional[float]:
        return _mid(self.expected_conversion_rate_low, self.expected_conversion_rate_high)

    @property
    def expected_revenue_cents_30d(self) -> Optional[float]:
        return _mid(self.expected_revenue_cents_30d_low, self.expected_revenue_cents_30d_high)


def _mid(low: Optional[float], high: Optional[float]) -> Optional[float]:
    if low is None and high is None:
        return None
    if low is None:
        return float(high)  # type: ignore[arg-type]
    if high is None:
        return float(low)
    return (float(low) + float(high)) / 2.0


class ActualOutcomeRecord(BaseModel):
    """One observation of what actually happened. Unknown = None, never 0."""

    outcome_id: str = ""
    venture_id: str
    opportunity_id: Optional[str] = None
    prediction_id: Optional[str] = None
    venture_type: str = ""
    channel: Optional[str] = None
    evidence_level: Optional[str] = None
    traffic: Optional[int] = Field(default=None, ge=0)
    qualified_visits: Optional[int] = Field(default=None, ge=0)
    qualified_leads: Optional[int] = Field(default=None, ge=0)
    checkout_starts: Optional[int] = Field(default=None, ge=0)
    purchases: Optional[int] = Field(default=None, ge=0)
    refunds_count: Optional[int] = Field(default=None, ge=0)
    refunds_cents: Optional[int] = Field(default=None, ge=0)
    revenue_cents: Optional[int] = Field(default=None, ge=0)  # gross
    costs_cents: Optional[int] = Field(default=None, ge=0)
    build_hours: Optional[float] = Field(default=None, ge=0.0)
    time_to_revenue_days: Optional[float] = Field(default=None, ge=0.0)
    support_tickets: Optional[int] = Field(default=None, ge=0)
    support_hours: Optional[float] = Field(default=None, ge=0.0)
    qa_score: Optional[float] = None
    deployment_state: Optional[str] = None
    failure_stage: Optional[str] = None  # demand|spec|qa|publish|distribution|conversion|none
    price_cents: Optional[int] = Field(default=None, ge=0)
    is_simulated: bool = True  # fail-closed: real only when explicitly verified live
    source: str = "explicit_api"  # explicit_api | funnel_ledger_derived
    observed_at: datetime = Field(default_factory=utc_now)
    recorded_at: Optional[datetime] = None
    content_hash: str = ""

    @property
    def net_revenue_cents(self) -> Optional[int]:
        if self.revenue_cents is None:
            return None
        if self.refunds_cents is None:
            return None  # gross known, net unknown — never assume no refunds
        return self.revenue_cents - self.refunds_cents

    @property
    def conversion_rate(self) -> Optional[float]:
        if not self.traffic or self.purchases is None:
            return None
        return round(self.purchases / self.traffic, 6)


def _atomic_write_json(path: Path, payload: List[Dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=".tmp_", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(payload, indent=2) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise


class PredictionStore:
    """Append-only predictions under state_dir/predictions.json."""

    FILENAME = "predictions.json"

    def __init__(self, state_dir: Path) -> None:
        self.state_dir = Path(state_dir)
        self.path = self.state_dir / self.FILENAME

    def _load_raw(self) -> List[PredictionRecord]:
        if not self.path.exists():
            return []
        raw = self.path.read_text(encoding="utf-8").strip()
        if not raw:
            return []
        return [PredictionRecord.model_validate(i) for i in json.loads(raw)]

    def load_all(self) -> List[PredictionRecord]:
        """Verified predictions only; tampered records raise (fail closed)."""
        records, errors = self.load_all_with_errors()
        if errors:
            raise PredictionImmutabilityError(
                f"prediction store integrity failure: {'; '.join(errors)}")
        return records

    def load_all_with_errors(self) -> tuple[List[PredictionRecord], List[str]]:
        records, errors = [], []
        for rec in self._load_raw():
            if not rec.content_hash or rec.content_hash != rec.compute_hash():
                errors.append(f"{rec.prediction_id or '?'}: content hash mismatch (mutated?)")
                continue
            if rec.recorded_at is None:
                errors.append(f"{rec.prediction_id}: missing recorded_at")
                continue
            records.append(rec)
        return records, errors

    def for_venture(self, venture_id: str) -> Optional[PredictionRecord]:
        return next((r for r in self.load_all() if r.venture_id == venture_id), None)

    def for_opportunity(self, opportunity_id: str) -> Optional[PredictionRecord]:
        return next((r for r in self.load_all()
                     if r.opportunity_id == opportunity_id), None)

    def append(self, record: PredictionRecord, *,
               now: Optional[datetime] = None) -> PredictionRecord:
        """Record a prediction immutably. Idempotent for an identical record;
        any different prediction for the same venture/opportunity, a mutated
        hash, or a backdated created_at is rejected."""
        recorded_at = _aware(now) or utc_now()
        created_at = _aware(record.created_at) or recorded_at
        if created_at > recorded_at + CLOCK_SKEW:
            raise PredictionImmutabilityError(
                "prediction created_at is in the future vs recorded_at")
        if recorded_at - created_at > MAX_CREATED_TO_RECORDED:
            raise PredictionImmutabilityError(
                f"prediction created_at {created_at.isoformat()} is backdated "
                f"vs recorded_at {recorded_at.isoformat()}; predictions must be "
                "recorded when made, never reconstructed after outcomes")
        existing = self.load_all()
        candidate = record.model_copy(update={
            "created_at": created_at, "recorded_at": recorded_at})
        digest = candidate.compute_hash()
        # Idempotency compares content sans recorded_at: re-recording the
        # identical prediction later (new stamp) returns the original.
        def _sans_stamp(rec: PredictionRecord) -> Dict[str, Any]:
            payload = rec.content_payload()
            payload.pop("recorded_at", None)
            return payload
        for prior in existing:
            same_subject = (
                (candidate.venture_id and prior.venture_id == candidate.venture_id)
                or (candidate.opportunity_id
                    and prior.opportunity_id == candidate.opportunity_id))
            if same_subject and _sans_stamp(prior) == _sans_stamp(candidate):
                return prior
        if candidate.content_hash and candidate.content_hash != digest:
            raise PredictionImmutabilityError("prediction content hash does not match content")
        for prior in existing:
            same_subject = (
                (candidate.venture_id and prior.venture_id == candidate.venture_id)
                or (candidate.opportunity_id
                    and prior.opportunity_id == candidate.opportunity_id))
            if same_subject:
                raise PredictionImmutabilityError(
                    "a different prediction already exists for this venture/opportunity; "
                    "predictions are immutable and cannot be rewritten after outcomes")
            if candidate.prediction_id and prior.prediction_id == candidate.prediction_id:
                raise PredictionImmutabilityError(
                    f"prediction_id {candidate.prediction_id} already exists with different content")
        stored = candidate.model_copy(update={
            "prediction_id": candidate.prediction_id or f"pred-{digest[:16]}",
            "recorded_at": recorded_at,
            "content_hash": digest,
        })
        _atomic_write_json(self.path,
                           [r.model_dump(mode="json") for r in existing + [stored]])
        return stored


class ActualOutcomeStore:
    """Append-only actual-outcome observations under state_dir/actual_outcomes.json.
    History is preserved; the latest observation per venture is current."""

    FILENAME = "actual_outcomes.json"

    def __init__(self, state_dir: Path) -> None:
        self.state_dir = Path(state_dir)
        self.path = self.state_dir / self.FILENAME

    def load_all(self) -> List[ActualOutcomeRecord]:
        if not self.path.exists():
            return []
        raw = self.path.read_text(encoding="utf-8").strip()
        if not raw:
            return []
        return [ActualOutcomeRecord.model_validate(i) for i in json.loads(raw)]

    def latest_by_venture(self) -> Dict[str, ActualOutcomeRecord]:
        latest: Dict[str, ActualOutcomeRecord] = {}
        for rec in self.load_all():
            prior = latest.get(rec.venture_id)
            if prior is None or (_aware(rec.observed_at) or utc_now()) >= (
                    _aware(prior.observed_at) or utc_now()):
                latest[rec.venture_id] = rec
        return latest

    def append(self, record: ActualOutcomeRecord, *,
               now: Optional[datetime] = None,
               dedupe_identical: bool = True) -> ActualOutcomeRecord:
        """Append an observation. An identical snapshot (same measured fields)
        is not re-appended, so per-sprint derivation does not spam history."""
        recorded_at = _aware(now) or utc_now()
        payload = record.model_dump(mode="json")
        for key in ("outcome_id", "observed_at", "recorded_at", "content_hash"):
            payload.pop(key, None)
        digest = hashlib.sha256(json.dumps(
            payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        existing = self.load_all()
        if dedupe_identical:
            latest = self.latest_by_venture().get(record.venture_id)
            if latest is not None and latest.content_hash == digest:
                return latest
        stored = record.model_copy(update={
            "outcome_id": record.outcome_id or f"out-{digest[:12]}-{len(existing)}",
            "recorded_at": recorded_at,
            "content_hash": digest,
        })
        _atomic_write_json(self.path,
                           [r.model_dump(mode="json") for r in existing + [stored]])
        return stored

    def record_actual_outcome(self, venture_id: str, **fields: Any) -> ActualOutcomeRecord:
        """Explicit recording API (owner/operator-measured actuals)."""
        return self.append(ActualOutcomeRecord(venture_id=venture_id, **fields))


def _is_count(value: Any) -> bool:
    """A measured non-negative count (bool is not a count: True != 1 visit)."""
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _is_measure(value: Any) -> bool:
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and value >= 0)


def derive_actual_outcome(
    venture: VentureRecord,
    *,
    funnel_events: Sequence[FunnelEvent] = (),
    ledger: Sequence[LedgerEntry] = (),
    prediction: Optional[PredictionRecord] = None,
    dry_run: bool = True,
    now: Optional[datetime] = None,
) -> ActualOutcomeRecord:
    """Derive actuals from funnel events + revenue ledger where possible.

    Unknown stays None: no funnel capture for a venture means traffic/leads/
    checkout are unknown (not 0); a stage count is only known when capture
    for that stage demonstrably exists or the revenue ledger records it.
    Traction analytics fill traffic/checkout whenever those are still
    unknown, whatever other funnel stages were captured. Simulated
    events/entries never count.
    """
    meta = venture.metadata if isinstance(venture.metadata, dict) else {}
    has_dry_url = "dry-run" in (venture.published_url or "").lower()
    is_sim = bool(dry_run or venture.dry_run or has_dry_url)
    events = [e for e in funnel_events
              if e.venture_id == venture.venture_id and not e.is_simulated]
    counts: Dict[str, Optional[int]] = {
        "traffic": None, "qualified_visits": None, "qualified_leads": None,
        "checkout_starts": None, "purchases": None, "refunds_count": None,
    }
    refunds_cents: Optional[int] = None
    funnel_revenue: Optional[int] = None
    channel: Optional[str] = None
    if events:
        # Per-stage capture: a stage count (incl. measured 0) is known only
        # when capture for that stage demonstrably exists. A revenue-sync
        # purchase event alone does NOT prove traffic was 0.
        by_stage: Dict[FunnelStage, List[FunnelEvent]] = {}
        for e in events:
            by_stage.setdefault(e.stage, []).append(e)
        # PAGE_VIEW and QUALIFIED_VISIT are independent captures: one being
        # recorded never proves the other was 0.
        if FunnelStage.PAGE_VIEW in by_stage:
            counts["traffic"] = len(by_stage[FunnelStage.PAGE_VIEW])
        if FunnelStage.QUALIFIED_VISIT in by_stage:
            counts["qualified_visits"] = len(by_stage[FunnelStage.QUALIFIED_VISIT])
        if FunnelStage.SIGNUP_OR_LEAD in by_stage:
            counts["qualified_leads"] = len(by_stage[FunnelStage.SIGNUP_OR_LEAD])
        if FunnelStage.CHECKOUT_STARTED in by_stage:
            counts["checkout_starts"] = len(by_stage[FunnelStage.CHECKOUT_STARTED])
        if FunnelStage.PURCHASE in by_stage:
            counts["purchases"] = len(by_stage[FunnelStage.PURCHASE])
        if FunnelStage.REFUND in by_stage:
            counts["refunds_count"] = len(by_stage[FunnelStage.REFUND])
        refund_amounts = [e.amount_cents for e in by_stage.get(FunnelStage.REFUND, [])]
        refunds_cents = (sum(a for a in refund_amounts if a is not None)
                         if refund_amounts
                         and all(a is not None for a in refund_amounts) else None)
        purchase_amounts = [e.amount_cents for e in by_stage.get(FunnelStage.PURCHASE, [])]
        if purchase_amounts and all(a is not None for a in purchase_amounts):
            funnel_revenue = sum(a for a in purchase_amounts if a is not None)
        channels = [e.channel for e in events if e.channel]
        if channels:
            channel = max(set(channels), key=channels.count)
    # Traction analytics (Batch 6 metadata) are measured visits/clicks: they
    # fill traffic/checkout whenever funnel capture left them unknown, even
    # when other stages (e.g. a revenue-sync PURCHASE) were captured.
    traction_raw = meta.get("traction")
    traction: Dict[Any, Any] = traction_raw if isinstance(traction_raw, dict) else {}
    if counts["traffic"] is None and _is_count(traction.get("visits_30d")):
        counts["traffic"] = traction["visits_30d"]
    if counts["checkout_starts"] is None and _is_count(
            traction.get("checkout_clicks_30d")):
        counts["checkout_starts"] = traction["checkout_clicks_30d"]
    # Qualified visits are a subset of traffic: traffic can never read below
    # them (qualified-only capture proves at least that many visits, not 0).
    qualified = counts["qualified_visits"]
    if qualified is not None and (counts["traffic"] is None
                                  or counts["traffic"] < qualified):
        counts["traffic"] = qualified

    entries = [e for e in ledger if e.venture_id == venture.venture_id and not e.simulated]
    revenue_cents: Optional[int] = funnel_revenue
    costs_cents: Optional[int] = None
    if entries:
        costs_cents = sum(e.amount_cents for e in entries
                          if e.entry_type == LedgerEntryType.EXPENSE)
        revenue_entries = [e for e in entries
                           if e.entry_type == LedgerEntryType.REVENUE]
        # An expense-only ledger proves costs, nothing about sales: it must
        # not wipe funnel revenue to 0 or fabricate purchases=0.
        if revenue_entries:
            revenue_cents = sum(e.amount_cents for e in revenue_entries)
            if counts["purchases"] is None:
                counts["purchases"] = len(revenue_entries)
    if is_sim:
        # Simulated ventures keep their simulated numbers out of calibration by
        # the is_simulated flag; values themselves are still recorded honestly.
        pass
    failure_stage: Optional[str] = None
    if venture.status == VentureStatus.QA_REJECTED:
        failure_stage = "qa"
    elif venture.status == VentureStatus.KILLED:
        failure_stage = "killed"
    elif meta.get("spec_blocked_paused"):
        failure_stage = "spec"
    elif venture.status == VentureStatus.PUBLISHED:
        traction_raw = meta.get("traction")
        traction = traction_raw if isinstance(traction_raw, dict) else {}
        label = traction.get("class")
        failure_stage = {
            "revenue": "none",
            "insufficient_distribution": "distribution",
            "poor_conversion": "conversion",
            "no_demonstrated_demand": "demand",
        }.get(str(label)) if label else None
    support_raw = meta.get("support")
    support: Dict[Any, Any] = support_raw if isinstance(support_raw, dict) else {}
    return ActualOutcomeRecord(
        venture_id=venture.venture_id,
        prediction_id=prediction.prediction_id if prediction else None,
        venture_type=venture.venture_type.value,
        channel=channel or (prediction.expected_channel if prediction else None),
        evidence_level=prediction.evidence_level if prediction else None,
        traffic=counts["traffic"],
        qualified_visits=counts["qualified_visits"],
        qualified_leads=counts["qualified_leads"],
        checkout_starts=counts["checkout_starts"],
        purchases=counts["purchases"],
        refunds_count=counts["refunds_count"],
        refunds_cents=refunds_cents,
        revenue_cents=revenue_cents,
        costs_cents=costs_cents,
        build_hours=(float(meta["build_hours"])
                     if _is_measure(meta.get("build_hours")) else None),
        support_tickets=(int(support["tickets"])
                         if _is_count(support.get("tickets")) else None),
        support_hours=(float(support["hours"])
                       if _is_measure(support.get("hours")) else None),
        qa_score=float(venture.qa_score) if venture.qa_score is not None else None,
        deployment_state=venture.status.value,
        failure_stage=failure_stage,
        price_cents=int(venture.price_cents) if venture.price_cents else None,
        is_simulated=is_sim,
        source="funnel_ledger_derived",
        observed_at=_aware(now) or utc_now(),
    )


# --- deterministic pre-build prediction from gate evidence -------------------
_EVIDENCE_BASE: Dict[str, Dict[str, Any]] = {
    # level -> (traffic range, conversion range, viability, uncertainty)
    "purchase_commitment": {"traffic": (50, 500), "conv": (0.01, 0.05),
                            "viability": 0.35, "uncertainty": "medium"},
    "existing_spend": {"traffic": (50, 400), "conv": (0.005, 0.04),
                       "viability": 0.3, "uncertainty": "medium"},
    "active_search": {"traffic": (30, 300), "conv": (0.002, 0.03),
                      "viability": 0.22, "uncertainty": "high"},
    "workaround": {"traffic": (20, 200), "conv": (0.001, 0.02),
                   "viability": 0.15, "uncertainty": "high"},
    "problem": {"traffic": (10, 150), "conv": (0.0, 0.015),
                "viability": 0.1, "uncertainty": "high"},
    "none": {"traffic": (0, 100), "conv": (0.0, 0.01),
             "viability": 0.05, "uncertainty": "high"},
}
_BUILD_HOURS = {"digital_product": 6.0, "ecosystem_pack": 8.0, "micro_saas": 16.0,
                "short_video": 4.0, "wildcard_experiment": 6.0}


def prediction_from_gate(
    *,
    venture_id: str,
    title: str,
    venture_type: str,
    price_cents: int,
    evidence: Dict[str, Any],
    segment: Optional[str] = None,
    channel: Optional[str] = None,
    allocation_bucket: str = "",
    opportunity_id: Optional[str] = None,
    is_simulated: bool = False,
    now: Optional[datetime] = None,
) -> PredictionRecord:
    """Conservative heuristic ranges from the gate record. These are priors to
    be calibrated against actuals, never a profit promise; basis + uncertainty
    are recorded with them."""
    commercial = evidence.get("commercial") if isinstance(evidence, dict) else {}
    level = str((commercial or {}).get("highest_level") or "none")
    base = _EVIDENCE_BASE.get(level, _EVIDENCE_BASE["none"])
    verified = (evidence.get("verified") or {}) if isinstance(evidence, dict) else {}
    quotes = verified.get("pain_quotes") if isinstance(verified, dict) else []
    basis = [f"evidence_level:{level}"]
    sources = sorted({str(q.get("source")) for q in quotes or []
                      if isinstance(q, dict) and q.get("source")})
    basis += [f"quote_source:{s}" for s in sources]
    authors = {str(q.get("author")) for q in quotes or []
               if isinstance(q, dict) and q.get("author")}
    if authors:
        basis.append(f"distinct_authors:{len(authors)}")
    if not channel and sources:
        channel = sources[0]
    t_low, t_high = base["traffic"]
    c_low, c_high = base["conv"]
    price = int(price_cents or 0)
    return PredictionRecord(
        venture_id=venture_id,
        opportunity_id=opportunity_id,
        title=title,
        venture_type=venture_type,
        allocation_bucket=allocation_bucket,
        expected_segment=segment or None,
        expected_channel=channel or None,
        evidence_level=level,
        evidence_basis=basis,
        uncertainty=base["uncertainty"],
        uncertainty_notes=("heuristic prior from evidence level only; no calibrated "
                           "history for this venture yet"),
        predicted_viability=base["viability"],
        expected_traffic_30d_low=t_low,
        expected_traffic_30d_high=t_high,
        expected_qualified_leads_30d_low=int(t_low * 0.02),
        expected_qualified_leads_30d_high=int(t_high * 0.1),
        expected_conversion_rate_low=c_low,
        expected_conversion_rate_high=c_high,
        expected_price_cents=price or None,
        expected_revenue_cents_30d_low=int(t_low * c_low * price),
        expected_revenue_cents_30d_high=int(t_high * c_high * price),
        expected_cost_cents=0,  # $0 cash budget; LLM/owner time is not monetised
        expected_build_hours=_BUILD_HOURS.get(venture_type, 8.0),
        expected_time_to_revenue_days_low=7,
        expected_time_to_revenue_days_high=45,
        source="boardroom_gate",
        is_simulated=is_simulated,
        created_at=_aware(now) or utc_now(),
    )


# --- calibration -------------------------------------------------------------
_METRICS = (
    ("traffic", lambda p: p.expected_traffic_30d, lambda o: o.traffic),
    ("qualified_leads", lambda p: p.expected_qualified_leads_30d,
     lambda o: o.qualified_leads),
    ("conversion_rate", lambda p: p.expected_conversion_rate,
     lambda o: o.conversion_rate),
    ("revenue_cents", lambda p: p.expected_revenue_cents_30d, lambda o: o.revenue_cents),
    ("costs_cents", lambda p: p.expected_cost_cents, lambda o: o.costs_cents),
    ("build_hours", lambda p: p.expected_build_hours, lambda o: o.build_hours),
)


def _metric_summary(pairs: List[tuple[float, float]], min_samples: int) -> Dict[str, Any]:
    n = len(pairs)
    if n == 0:
        return {"n": 0, "status": "insufficient_data"}
    pred = [p for p, _ in pairs]
    actual = [a for _, a in pairs]
    out: Dict[str, Any] = {
        "n": n,
        "predicted_range": [round(min(pred), 4), round(max(pred), 4)],
        "actual_range": [round(min(actual), 4), round(max(actual), 4)],
        # direction only on small samples: no mean pretending to be precise
        "actual_above_predicted_mid": sum(1 for p, a in pairs if a > p),
        "actual_below_predicted_mid": sum(1 for p, a in pairs if a < p),
    }
    if n < min_samples:
        out["status"] = "insufficient_data"
        out["note"] = f"small sample (n={n} < {min_samples}); ranges only, no calibrated mean"
        return out
    out["status"] = "ok"
    out["mean_predicted"] = round(statistics.fmean(pred), 4)
    out["mean_actual"] = round(statistics.fmean(actual), 4)
    out["median_actual"] = round(statistics.median(actual), 4)
    if out["mean_predicted"]:
        out["actual_to_predicted_ratio"] = round(
            out["mean_actual"] / out["mean_predicted"], 3)
    return out


def calibration_report(
    predictions: Sequence[PredictionRecord],
    outcomes: Sequence[ActualOutcomeRecord],
    *,
    min_samples: int = 5,
) -> Dict[str, Any]:
    """Predicted vs actual, grouped by venture type / channel / evidence level.

    A pair requires: stored prediction, real (non-simulated) prediction AND
    outcome, prediction recorded before the outcome was observed, and both
    values present for the metric. Everything else is counted as excluded
    with a reason — never silently trained on (§15 scenario 13)."""
    latest: Dict[str, ActualOutcomeRecord] = {}
    for o in outcomes:
        prior = latest.get(o.venture_id)
        if prior is None or (_aware(o.observed_at) or utc_now()) >= (
                _aware(prior.observed_at) or utc_now()):
            latest[o.venture_id] = o
    by_venture = {p.venture_id: p for p in predictions if p.venture_id}
    excluded: Dict[str, int] = {}
    pairs: List[tuple[PredictionRecord, ActualOutcomeRecord]] = []
    for venture_id, outcome in latest.items():
        pred = by_venture.get(venture_id)
        if pred is None:
            excluded["no_stored_prediction"] = excluded.get("no_stored_prediction", 0) + 1
            continue
        if pred.is_simulated or outcome.is_simulated:
            excluded["simulated"] = excluded.get("simulated", 0) + 1
            continue
        recorded = _aware(pred.recorded_at) or _aware(pred.created_at)
        observed = _aware(outcome.observed_at)
        if recorded and observed and recorded > observed:
            excluded["prediction_after_outcome"] = (
                excluded.get("prediction_after_outcome", 0) + 1)
            continue
        pairs.append((pred, outcome))

    def group(key_fn) -> Dict[str, Any]:
        groups: Dict[str, List[tuple[PredictionRecord, ActualOutcomeRecord]]] = {}
        for pred, outcome in pairs:
            groups.setdefault(key_fn(pred, outcome) or "unknown", []).append((pred, outcome))
        result: Dict[str, Any] = {}
        for name, items in sorted(groups.items()):
            metrics: Dict[str, Any] = {}
            for metric, pred_fn, actual_fn in _METRICS:
                metric_pairs = [
                    (float(pred_fn(p)), float(actual_fn(o)))
                    for p, o in items
                    if pred_fn(p) is not None and actual_fn(o) is not None
                ]
                metrics[metric] = _metric_summary(metric_pairs, min_samples)
            viable = [(p.predicted_viability, (o.purchases or 0) > 0)
                      for p, o in items
                      if p.predicted_viability is not None and o.purchases is not None]
            metrics["viability"] = {
                "n": len(viable),
                "status": "ok" if len(viable) >= min_samples else "insufficient_data",
                "predicted_range": ([round(min(v for v, _ in viable), 3),
                                     round(max(v for v, _ in viable), 3)]
                                    if viable else None),
                "actual_purchase_rate": (round(
                    sum(1 for _, hit in viable if hit) / len(viable), 3)
                    if len(viable) >= min_samples else None),
                "purchases_observed": sum(1 for _, hit in viable if hit),
            }
            result[name] = {"ventures": len(items), "metrics": metrics}
        return result

    return {
        "pairs": len(pairs),
        "min_samples": min_samples,
        "excluded": excluded,
        "overall": group(lambda p, o: "all").get("all", {"ventures": 0, "metrics": {}}),
        "by_venture_type": group(lambda p, o: p.venture_type),
        "by_channel": group(lambda p, o: p.expected_channel),
        "by_evidence_level": group(lambda p, o: p.evidence_level),
        "note": ("calibration is a signal from stored predictions vs real outcomes, "
                 "not a guarantee; small samples are labelled insufficient_data"),
    }


def calibration_context_text(report: Dict[str, Any]) -> str:
    """Deterministic Boardroom/research context: counts + status, no hype."""
    lines = [
        "Outcome calibration (stored pre-build predictions vs real actuals; "
        "a signal for ranking, never a profit guarantee):",
        f"- training pairs: {report.get('pairs', 0)} "
        f"(min sample for a calibrated mean: {report.get('min_samples', 5)})",
    ]
    excluded = report.get("excluded") or {}
    if excluded:
        lines.append("- excluded from calibration: " + ", ".join(
            f"{k}={v}" for k, v in sorted(excluded.items())))
    overall = (report.get("overall") or {}).get("metrics") or {}
    for metric in ("conversion_rate", "revenue_cents", "traffic"):
        summary = overall.get(metric) or {}
        if summary.get("n"):
            lines.append(
                f"- {metric}: n={summary['n']} status={summary.get('status')} "
                f"predicted_range={summary.get('predicted_range')} "
                f"actual_range={summary.get('actual_range')}")
    for dimension in ("by_venture_type", "by_channel", "by_evidence_level"):
        groups = report.get(dimension) or {}
        if groups:
            lines.append(f"- {dimension}: " + ", ".join(
                f"{name} (ventures={g.get('ventures', 0)})"
                for name, g in sorted(groups.items())))
    if not report.get("pairs"):
        lines.append("- no calibration pairs yet: rank on demand evidence + "
                     "competition gap + distribution channel, not on invented rates")
    return "\n".join(lines)
