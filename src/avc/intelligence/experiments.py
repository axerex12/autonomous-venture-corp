"""Controlled pricing experiments with Wilson confidence intervals and sample-size guards."""

from __future__ import annotations

import json
import math
import os
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional, Sequence, Tuple

from pydantic import BaseModel, Field

from avc.models import utc_now


class PricingVariant(BaseModel):
    variant_id: str
    price_cents: int = Field(ge=0)
    is_control: bool = False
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
    status: Literal["running", "concluded", "stopped"] = "running"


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
    decision: Literal["winner_found", "insufficient_sample", "inconclusive", "simulated_only"]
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
            reason=f"All variants need at least {exp.min_sample_per_variant} visitors before evaluation.",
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
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = [e.model_dump(mode="json") for e in experiments]
        text = json.dumps(payload, indent=2) + "\n"
        fd, tmp_name = tempfile.mkstemp(dir=str(self.path.parent), prefix=".tmp_", suffix=".json")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(text)
            os.replace(tmp_name, self.path)
        except Exception:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)
            raise
