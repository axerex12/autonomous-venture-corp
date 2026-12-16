"""Controlled pricing experiments with Wilson confidence intervals and sample-size guards.

Batch 6: an experiment may only run live when every variant's displayed
price is proven to equal its actual checkout price (verified checkout
product + URL recorded per variant), visitors are allocated
deterministically, variant-specific funnel events (Batch 0 ``FunnelEvent``
contract) are aggregated without cross-variant contamination, and the
minimum-sample / statistical rules below decide. Insufficient traffic is
inconclusive, never a winner. The live default changes only when an
experiment concludes with a winner; stopping rolls back to control.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional, Sequence, Tuple

from pydantic import BaseModel, Field

from avc.contracts import FunnelEvent, FunnelStage
from avc.models import utc_now


class PricingVariant(BaseModel):
    variant_id: str
    price_cents: int = Field(ge=0)  # displayed price for this variant
    is_control: bool = False
    # Batch 6 checkout binding: the actual checkout this variant's visitors
    # are sent to. checkout_price_cents is what that checkout charges;
    # verified only when confirmed against a provider response / owner
    # verification record. Displayed != checkout (or unverified) blocks live.
    checkout_url: str = ""
    checkout_product_id: str = ""
    checkout_provider: str = ""
    checkout_price_cents: Optional[int] = Field(default=None, ge=0)
    checkout_price_verified: bool = False
    headline: str = ""
    allocation_weight: float = Field(default=1.0, gt=0)
    visitors: int = Field(default=0, ge=0)
    checkouts: int = Field(default=0, ge=0)
    purchases: int = Field(default=0, ge=0)
    refunds: int = Field(default=0, ge=0)
    revenue_cents: int = Field(default=0, ge=0)
    refunded_cents: int = Field(default=0, ge=0)
    feedback_notes: List[str] = Field(default_factory=list)

    @property
    def conversion_rate(self) -> Optional[float]:
        if self.visitors <= 0:
            return None
        return round(self.purchases / self.visitors, 6)

    @property
    def refund_rate(self) -> Optional[float]:
        if self.purchases <= 0:
            return None
        return round(self.refunds / self.purchases, 6)

    @property
    def net_revenue_cents(self) -> int:
        return self.revenue_cents - self.refunded_cents

    @property
    def revenue_per_visitor_cents(self) -> Optional[float]:
        if self.visitors <= 0:
            return None
        return round(self.net_revenue_cents / self.visitors, 2)


class PricingExperiment(BaseModel):
    experiment_id: str
    venture_id: str
    is_simulated: bool = True
    min_sample_per_variant: int = Field(default=30, ge=1)
    alpha: float = Field(default=0.05, gt=0.0, lt=0.5)
    variants: List[PricingVariant] = Field(default_factory=list)
    created_at: datetime = Field(default_factory=utc_now)
    # draft: defined, not live. blocked: checkout integrity / capture not
    # proven, live pricing experiment disabled (fail closed). running: live
    # with allocation + variant funnel events. concluded: winner applied.
    # stopped: rolled back to control, no winner may be declared.
    status: Literal["draft", "blocked", "running", "concluded", "stopped"] = "running"
    hypothesis: str = ""
    rationale: str = ""
    blocked_reasons: List[str] = Field(default_factory=list)
    funnel_capture_verified: bool = False
    winner_variant_id: Optional[str] = None
    conclusion: str = ""
    last_evaluation: Dict[str, Any] = Field(default_factory=dict)
    stopped_reason: str = ""
    updated_at: datetime = Field(default_factory=utc_now)


class VariantStats(BaseModel):
    variant_id: str
    price_cents: int
    visitors: int
    purchases: int
    conversion_rate: Optional[float] = None
    ci_low: Optional[float] = None
    ci_high: Optional[float] = None
    refund_rate: Optional[float] = None
    revenue_per_visitor_cents: Optional[float] = None


class ExperimentEvaluation(BaseModel):
    experiment_id: str
    decision: Literal[
        "winner_found", "insufficient_sample", "inconclusive", "simulated_only",
        "blocked_checkout_integrity", "stopped", "concluded",
    ]
    winner_variant_id: Optional[str] = None
    p_value: Optional[float] = None
    statistically_significant: bool = False
    min_sample_required: int
    variant_stats: List[VariantStats] = Field(default_factory=list)
    reason: str


def wilson_interval(
    successes: int,
    trials: int,
    z: float = 1.959963984540054,
) -> Tuple[Optional[float], Optional[float]]:
    """95% Wilson score confidence interval for binomial proportions."""
    if trials <= 0 or successes < 0 or successes > trials:
        return None, None
    p = successes / trials
    z2 = z * z
    denom = 1.0 + z2 / trials
    center = (p + z2 / (2.0 * trials)) / denom
    margin = (z * math.sqrt((p * (1.0 - p) + z2 / (4.0 * trials)) / trials)) / denom
    return round(max(0.0, center - margin), 6), round(min(1.0, center + margin), 6)


def two_proportion_p_value(s1: int, n1: int, s2: int, n2: int) -> Optional[float]:
    """Two-sided z-test p-value comparing two conversion proportions."""
    if n1 <= 0 or n2 <= 0:
        return None
    pooled = (s1 + s2) / (n1 + n2)
    if pooled <= 0.0 or pooled >= 1.0:
        return 1.0
    se = math.sqrt(pooled * (1.0 - pooled) * (1.0 / n1 + 1.0 / n2))
    if se <= 0.0:
        return 1.0
    z = abs((s1 / n1) - (s2 / n2)) / se
    p_val = math.erfc(z / math.sqrt(2.0))
    return round(max(0.0, min(1.0, p_val)), 6)


def experiment_checkout_gaps(exp: PricingExperiment) -> List[str]:
    """Why this experiment cannot go live ([] = checkout integrity proven).

    Every variant needs exactly one control, a real checkout URL/product,
    and a verified checkout price equal to its displayed price. Two
    variants may not share one checkout at different displayed prices.
    """
    gaps: List[str] = []
    if len(exp.variants) < 2:
        gaps.append("at least 2 variants (control + variant) are required")
    ids = [v.variant_id for v in exp.variants]
    if len(set(ids)) != len(ids):
        gaps.append("variant ids must be unique")
    controls = [v for v in exp.variants if v.is_control]
    if len(controls) != 1:
        gaps.append(f"exactly one control variant is required, found {len(controls)}")
    by_checkout: Dict[str, PricingVariant] = {}
    for v in exp.variants:
        if not (v.checkout_url or "").strip():
            gaps.append(f"variant {v.variant_id}: no checkout URL provisioned")
        elif not v.checkout_url.strip().startswith("https://") \
                or len(v.checkout_url.strip()) <= len("https://") \
                or "/" == v.checkout_url.strip()[len("https://"):][:1] \
                or "dry-run" in v.checkout_url:
            gaps.append(f"variant {v.variant_id}: checkout URL must be a "
                        "real https URL (not dry-run)")
        if v.checkout_price_cents is None:
            gaps.append(f"variant {v.variant_id}: checkout price unknown/unrecorded")
        elif v.checkout_price_cents != v.price_cents:
            gaps.append(
                f"variant {v.variant_id}: displayed price {v.price_cents}c != "
                f"checkout price {v.checkout_price_cents}c")
        if not v.checkout_price_verified:
            gaps.append(f"variant {v.variant_id}: checkout price not verified "
                        "against the actual checkout product")
        key = (v.checkout_url or "").strip()
        if key:
            other = by_checkout.get(key)
            if other is not None and other.price_cents != v.price_cents:
                gaps.append(
                    f"variants {other.variant_id} and {v.variant_id} share one "
                    "checkout at different displayed prices")
            by_checkout.setdefault(key, v)
    if not exp.funnel_capture_verified and not exp.is_simulated:
        gaps.append("variant-specific funnel event capture not verified")
    return gaps


def allocate_variant(exp: PricingExperiment, visitor_hash: str) -> Optional[PricingVariant]:
    """Deterministic visitor allocation for a running, integrity-proven
    experiment. Same visitor always lands in the same variant (no
    contamination); blocked/draft/stopped experiments allocate nobody."""
    if exp.status != "running" or not (visitor_hash or "").strip():
        return None
    if experiment_checkout_gaps(exp):
        return None
    total = sum(v.allocation_weight for v in exp.variants)
    digest = hashlib.sha256(
        f"{exp.experiment_id}:{visitor_hash}".encode()).hexdigest()
    bucket = (int(digest[:12], 16) / float(0xFFFFFFFFFFFF)) * total
    cumulative = 0.0
    for variant in exp.variants:
        cumulative += variant.allocation_weight
        if bucket < cumulative:
            return variant
    return exp.variants[-1]


def aggregate_variant_funnel_events(
    exp: PricingExperiment, events: Sequence[FunnelEvent],
) -> Dict[str, Any]:
    """Fold funnel events into per-variant counts, in place (two-pass).

    Pass 1 determines eligibility and cross-variant contamination before
    any money is accumulated, so a contaminated visitor's purchases,
    refunds, revenue and price mismatches are excluded from every
    variant (not just distinct-visitor counts). Anonymous events cannot
    be allocation/contamination checked and are excluded from all
    metrics. amount_cents=0 is a real $0 transaction (mismatch vs a
    priced checkout); amount_cents=None is unknown — the purchaser/refund
    occurrence counts, no money is fabricated, and the event is reported.
    Terminal (stopped/concluded) experiments are immutable.
    """
    if exp.status in ("stopped", "concluded"):
        raise ValueError(f"experiment {exp.experiment_id} is {exp.status} and immutable")
    variant_ids = {v.variant_id for v in exp.variants}
    variants_by_id = {v.variant_id: v for v in exp.variants}
    per_variant: Dict[str, Dict[str, Any]] = {
        v.variant_id: {"visitors": set(), "checkouts": set(), "purchases": set(),
                       "refunds": 0, "revenue_cents": 0, "refunded_cents": 0}
        for v in exp.variants
    }
    eligible: List[FunnelEvent] = []
    unattributed = simulated_excluded = 0
    seen_event_ids: set = set()
    for event in events:
        if event.event_id in seen_event_ids:
            continue
        seen_event_ids.add(event.event_id)
        if event.experiment_id != exp.experiment_id or event.variant not in variant_ids:
            unattributed += 1
            continue
        if bool(event.is_simulated) != bool(exp.is_simulated):
            simulated_excluded += 1
            continue
        eligible.append(event)
    visitor_variants: Dict[str, set] = {}
    for event in eligible:
        visitor = (event.visitor_hash or "").strip()
        if visitor:
            visitor_variants.setdefault(visitor, set()).add(event.variant)
    contaminated = {vis for vis, vs in visitor_variants.items() if len(vs) > 1}
    anonymous_excluded = 0
    missing_amount_events: List[str] = []
    price_mismatches: List[Dict[str, Any]] = []
    for event in eligible:
        visitor = (event.visitor_hash or "").strip()
        if not visitor:
            anonymous_excluded += 1
            continue
        if visitor in contaminated:
            continue
        variant_id = event.variant
        if variant_id is None:  # eligible events always carry a known variant
            continue
        bucket = per_variant[variant_id]
        if event.stage in (FunnelStage.PAGE_VIEW, FunnelStage.QUALIFIED_VISIT):
            bucket["visitors"].add(visitor)
        elif event.stage == FunnelStage.CHECKOUT_STARTED:
            bucket["checkouts"].add(visitor)
        elif event.stage == FunnelStage.PURCHASE:
            bucket["purchases"].add(visitor)
            if event.amount_cents is not None:
                amount = int(event.amount_cents)
                bucket["revenue_cents"] += amount
                variant = variants_by_id[variant_id]
                if variant.checkout_price_cents is not None \
                        and amount != variant.checkout_price_cents:
                    price_mismatches.append({
                        "event_id": event.event_id, "variant": event.variant,
                        "transaction_cents": amount,
                        "checkout_price_cents": variant.checkout_price_cents,
                    })
            else:
                missing_amount_events.append(event.event_id)
        elif event.stage == FunnelStage.REFUND:
            bucket["refunds"] += 1
            if event.amount_cents is not None:
                bucket["refunded_cents"] += int(event.amount_cents)
            else:
                missing_amount_events.append(event.event_id)
    for variant in exp.variants:
        bucket = per_variant[variant.variant_id]
        variant.visitors = len(bucket["visitors"])
        variant.checkouts = len(bucket["checkouts"])
        variant.purchases = len(bucket["purchases"])
        variant.refunds = bucket["refunds"]
        variant.revenue_cents = bucket["revenue_cents"]
        variant.refunded_cents = bucket["refunded_cents"]
    exp.updated_at = utc_now()
    return {
        "contaminated_visitors": len(contaminated),
        "anonymous_excluded": anonymous_excluded,
        "missing_amount_events": missing_amount_events,
        "unattributed_events": unattributed,
        "simulated_excluded": simulated_excluded,
        "transaction_price_mismatches": price_mismatches,
    }

def stop_experiment(exp: PricingExperiment, reason: str) -> PricingVariant:
    """Safely stop/roll back: status stopped, winner cleared, control is
    the live default again. A stopped experiment can never declare a
    winner, however the numbers later look. Concluded is immutable;
    stopping an already-stopped experiment is a no-op."""
    if exp.status == "concluded":
        raise ValueError(f"experiment {exp.experiment_id} is concluded and immutable")
    if exp.status == "stopped":
        return next((v for v in exp.variants if v.is_control), exp.variants[0])
    exp.status = "stopped"
    exp.winner_variant_id = None
    exp.stopped_reason = reason
    exp.conclusion = f"Stopped/rolled back to control: {reason}"
    exp.updated_at = utc_now()
    return next((v for v in exp.variants if v.is_control), exp.variants[0])


def conclude_experiment(
    exp: PricingExperiment, evaluation: ExperimentEvaluation,
) -> Optional[PricingVariant]:
    """Conclude only on a statistically supported winner. Insufficient or
    inconclusive evaluations leave the experiment running/blocked and the
    live default untouched. Only a running experiment can conclude."""
    if exp.status != "running":
        return None
    exp.last_evaluation = evaluation.model_dump(mode="json")
    exp.updated_at = utc_now()
    if evaluation.decision != "winner_found" or not evaluation.winner_variant_id:
        return None
    winner = next((v for v in exp.variants
                   if v.variant_id == evaluation.winner_variant_id), None)
    if winner is None or experiment_checkout_gaps(exp):
        return None
    exp.status = "concluded"
    exp.winner_variant_id = winner.variant_id
    exp.conclusion = evaluation.reason
    return winner


def evaluate_pricing_experiment(exp: PricingExperiment) -> ExperimentEvaluation:
    """Evaluate a pricing experiment without ever declaring winners on simulated or small samples."""
    stats_list: List[VariantStats] = []
    for v in exp.variants:
        ci_low, ci_high = wilson_interval(v.purchases, v.visitors)
        stats_list.append(
            VariantStats(
                variant_id=v.variant_id,
                price_cents=v.price_cents,
                visitors=v.visitors,
                purchases=v.purchases,
                conversion_rate=v.conversion_rate,
                ci_low=ci_low,
                ci_high=ci_high,
                refund_rate=v.refund_rate,
                revenue_per_visitor_cents=v.revenue_per_visitor_cents,
            )
        )

    if exp.status == "concluded":
        return ExperimentEvaluation(
            experiment_id=exp.experiment_id, decision="concluded",
            winner_variant_id=exp.winner_variant_id, p_value=None,
            statistically_significant=False,
            min_sample_required=exp.min_sample_per_variant,
            variant_stats=stats_list,
            reason=f"Experiment already concluded: {exp.conclusion}")
    if exp.status == "stopped":
        return ExperimentEvaluation(
            experiment_id=exp.experiment_id, decision="stopped",
            winner_variant_id=None, p_value=None,
            statistically_significant=False,
            min_sample_required=exp.min_sample_per_variant,
            variant_stats=stats_list,
            reason=f"Experiment stopped/rolled back ({exp.stopped_reason}); "
                   "no winner may be declared.")
    if exp.is_simulated:
        return ExperimentEvaluation(
            experiment_id=exp.experiment_id,
            decision="simulated_only",
            winner_variant_id=None,
            p_value=None,
            statistically_significant=False,
            min_sample_required=exp.min_sample_per_variant,
            variant_stats=stats_list,
            reason="Simulated experiments cannot declare commercial pricing winners.",
        )

    checkout_gaps = experiment_checkout_gaps(exp)
    if exp.status in ("draft", "blocked") or checkout_gaps:
        return ExperimentEvaluation(
            experiment_id=exp.experiment_id,
            decision="blocked_checkout_integrity",
            winner_variant_id=None,
            p_value=None,
            statistically_significant=False,
            min_sample_required=exp.min_sample_per_variant,
            variant_stats=stats_list,
            reason="Live pricing experiment disabled until checkout integrity "
                   "is proven: " + "; ".join(checkout_gaps or exp.blocked_reasons
                                             or [f"status is {exp.status}"]),
        )

    if len(exp.variants) < 2:
        return ExperimentEvaluation(
            experiment_id=exp.experiment_id,
            decision="insufficient_sample",
            winner_variant_id=None,
            p_value=None,
            statistically_significant=False,
            min_sample_required=exp.min_sample_per_variant,
            variant_stats=stats_list,
            reason="At least 2 variants are required.",
        )

    if any(v.visitors < exp.min_sample_per_variant for v in exp.variants):
        return ExperimentEvaluation(
            experiment_id=exp.experiment_id,
            decision="insufficient_sample",
            winner_variant_id=None,
            p_value=None,
            statistically_significant=False,
            min_sample_required=exp.min_sample_per_variant,
            variant_stats=stats_list,
            reason=(f"Inconclusive: insufficient traffic — all variants need at least "
                    f"{exp.min_sample_per_variant} visitors before evaluation; "
                    "no winner, live default unchanged."),
        )

    control = next((v for v in exp.variants if v.is_control), exp.variants[0])
    others = [v for v in exp.variants if v.variant_id != control.variant_id]
    best = max(others, key=lambda v: v.revenue_per_visitor_cents or 0.0)

    p_val = two_proportion_p_value(best.purchases, best.visitors, control.purchases, control.visitors)
    ctrl_rpv = control.revenue_per_visitor_cents or 0.0
    best_rpv = best.revenue_per_visitor_cents or 0.0
    best_refund = best.refund_rate or 0.0
    ctrl_refund = control.refund_rate or 0.0

    # Winner requires statistical significance AND higher net RPV without spiking refunds.
    if p_val is not None and p_val < exp.alpha:
        if best_rpv > ctrl_rpv and best_refund <= max(0.15, ctrl_refund + 0.05):
            return ExperimentEvaluation(
                experiment_id=exp.experiment_id,
                decision="winner_found",
                winner_variant_id=best.variant_id,
                p_value=p_val,
                statistically_significant=True,
                min_sample_required=exp.min_sample_per_variant,
                variant_stats=stats_list,
                reason=(
                    f"{best.variant_id} (${best.price_cents / 100:.2f}) beat control "
                    f"(${control.price_cents / 100:.2f}) on net RPV ({best_rpv:.2f}c vs {ctrl_rpv:.2f}c, p={p_val})."
                ),
            )
        if ctrl_rpv > best_rpv:
            return ExperimentEvaluation(
                experiment_id=exp.experiment_id,
                decision="winner_found",
                winner_variant_id=control.variant_id,
                p_value=p_val,
                statistically_significant=True,
                min_sample_required=exp.min_sample_per_variant,
                variant_stats=stats_list,
                reason=f"Control {control.variant_id} retained higher net RPV ({ctrl_rpv:.2f}c vs {best_rpv:.2f}c, p={p_val}).",
            )

    return ExperimentEvaluation(
        experiment_id=exp.experiment_id,
        decision="inconclusive",
        winner_variant_id=None,
        p_value=p_val,
        statistically_significant=False,
        min_sample_required=exp.min_sample_per_variant,
        variant_stats=stats_list,
        reason=f"Difference not statistically significant at alpha={exp.alpha} (p={p_val}).",
    )


class PricingExperimentStore:
    """Atomic persistence for PricingExperiment records under state_dir/pricing_experiments.json."""

    FILENAME = "pricing_experiments.json"

    def __init__(self, state_dir: Path) -> None:
        self.state_dir = Path(state_dir)
        self.path = self.state_dir / self.FILENAME

    def load_all(self) -> List[PricingExperiment]:
        if not self.path.exists():
            return []
        raw = self.path.read_text(encoding="utf-8").strip()
        if not raw:
            return []
        items = json.loads(raw)
        return [PricingExperiment.model_validate(item) for item in items]

    def save_all(self, experiments: Sequence[PricingExperiment]) -> None:
        _atomic_write_json(self.path, [e.model_dump(mode="json") for e in experiments])

    def upsert(self, experiment: PricingExperiment) -> PricingExperiment:
        all_experiments = self.load_all()
        existing = next((e for e in all_experiments
                         if e.experiment_id == experiment.experiment_id), None)
        if existing is not None and existing.status in ("stopped", "concluded") \
                and existing.model_dump(mode="json") != experiment.model_dump(mode="json"):
            raise ValueError(
                f"experiment {experiment.experiment_id} is {existing.status} and immutable")
        if existing is None and experiment.status == "running" and any(
                e.venture_id == experiment.venture_id and e.status == "running"
                for e in all_experiments):
            raise ValueError(
                f"venture {experiment.venture_id} already has a running experiment")
        experiments = [e for e in all_experiments
                       if e.experiment_id != experiment.experiment_id]
        experiments.append(experiment)
        self.save_all(experiments)
        return experiment

    def for_venture(self, venture_id: str) -> List[PricingExperiment]:
        return [e for e in self.load_all() if e.venture_id == venture_id]


def _atomic_write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, indent=2) + "\n"
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=".tmp_", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise


class FunnelEventStore:
    """Append-only Batch 0 funnel events under state_dir/funnel_events.json.

    Idempotent by event_id: re-ingesting the same event (revenue re-sync,
    read-back retry) never double-counts a purchase or visit.
    """

    FILENAME = "funnel_events.json"

    def __init__(self, state_dir: Path) -> None:
        self.state_dir = Path(state_dir)
        self.path = self.state_dir / self.FILENAME

    def load_all(self) -> List[FunnelEvent]:
        if not self.path.exists():
            return []
        raw = self.path.read_text(encoding="utf-8").strip()
        if not raw:
            return []
        return [FunnelEvent.model_validate(item) for item in json.loads(raw)]

    def append(self, events: Sequence[FunnelEvent]) -> int:
        existing = self.load_all()
        seen = {e.event_id for e in existing}
        added = [e for e in events if e.event_id not in seen]
        if added:
            _atomic_write_json(
                self.path,
                [e.model_dump(mode="json") for e in existing + added])
        return len(added)
