"""Holdout-only prediction accuracy evaluation for AVC venture forecasts."""

from __future__ import annotations

import random
from typing import List, Optional, Sequence

from pydantic import BaseModel, Field

from avc.intelligence.calibration import ProbabilityCalibrator, evaluate_calibration
from avc.intelligence.outcomes import VentureOutcomeRecord


class PredictionAccuracyReport(BaseModel):
    real_outcomes_count: int
    simulated_excluded_count: int
    train_size: int
    holdout_size: int
    sufficient_holdout_data: bool
    demand_accuracy: Optional[float] = None
    viability_accuracy: Optional[float] = None
    brier_score: Optional[float] = None
    build_cost_mae_cents: Optional[float] = None
    build_time_mae_minutes: Optional[float] = None
    conversion_mae: Optional[float] = None
    revenue_mae_cents: Optional[float] = None
    false_positive_rate: Optional[float] = None
    false_negative_rate: Optional[float] = None
    holdout_venture_ids: List[str] = Field(default_factory=list)


def evaluate_predictions_holdout(
    outcomes: Sequence[VentureOutcomeRecord],
    *,
    holdout_fraction: float = 0.3,
    split_seed: int = 42,
    min_holdout_samples: int = 3,
) -> PredictionAccuracyReport:
    """Evaluate prediction accuracy strictly on an unseen holdout split of real outcomes."""
    real = [r for r in outcomes if not r.is_simulated]
    sim_excluded = len(outcomes) - len(real)

    if len(real) < max(2, min_holdout_samples):
        return PredictionAccuracyReport(
            real_outcomes_count=len(real),
            simulated_excluded_count=sim_excluded,
            train_size=0,
            holdout_size=0,
            sufficient_holdout_data=False,
        )

    shuffled = list(real)
    random.Random(split_seed).shuffle(shuffled)
    frac = max(0.1, min(0.5, float(holdout_fraction)))
    holdout_n = max(min_holdout_samples, int(round(len(shuffled) * frac)))
    if holdout_n >= len(shuffled):
        holdout_n = max(1, len(shuffled) - 1)

    holdout = shuffled[:holdout_n]
    train = shuffled[holdout_n:]

    if len(holdout) < min_holdout_samples or not train:
        return PredictionAccuracyReport(
            real_outcomes_count=len(real),
            simulated_excluded_count=sim_excluded,
            train_size=len(train),
            holdout_size=len(holdout),
            sufficient_holdout_data=False,
            holdout_venture_ids=[r.venture_id for r in holdout],
        )

    # Fit probability calibrator strictly on train split, never on holdout.
    train_preds = [
        float(r.predicted_viability_score) for r in train if r.predicted_viability_score is not None
    ]
    train_actuals = [
        r.is_commercially_viable for r in train if r.predicted_viability_score is not None
    ]
    calibrator = ProbabilityCalibrator(min_samples=3).fit(train_preds, train_actuals)

    viab_preds: List[float] = []
    viab_actuals: List[bool] = []
    demand_hits: List[bool] = []
    cost_errs: List[float] = []
    time_errs: List[float] = []
    conv_errs: List[float] = []
    rev_errs: List[float] = []

    fp = tn = fn = tp = 0
    for r in holdout:
        actual_viable = r.is_commercially_viable
        if r.predicted_viability_score is not None:
            cal_p = calibrator.calibrate(r.predicted_viability_score)
            viab_preds.append(cal_p)
            viab_actuals.append(actual_viable)
            pred_pos = cal_p >= 0.5
            if pred_pos and actual_viable:
                tp += 1
            elif pred_pos and not actual_viable:
                fp += 1
            elif not pred_pos and actual_viable:
                fn += 1
            else:
                tn += 1

        if r.predicted_demand_score is not None and r.visits is not None:
            pred_demand = r.predicted_demand_score >= 0.5
            actual_demand = (r.visits >= 20) or (r.sales_count > 0)
            demand_hits.append(pred_demand == actual_demand)

        if r.estimated_build_cost_cents is not None:
            cost_errs.append(abs(float(r.estimated_build_cost_cents) - float(r.build_cost_cents)))
        if r.estimated_build_minutes is not None and r.build_duration_minutes is not None:
            time_errs.append(abs(float(r.estimated_build_minutes) - float(r.build_duration_minutes)))
        if r.predicted_conversion_rate is not None and r.conversion_rate is not None:
            conv_errs.append(abs(float(r.predicted_conversion_rate) - float(r.conversion_rate)))
        if r.predicted_revenue_cents is not None:
            rev_errs.append(abs(float(r.predicted_revenue_cents) - float(r.revenue_cents)))

    cal_summary = evaluate_calibration(viab_preds, viab_actuals) if viab_preds else None
    viability_acc = round((tp + tn) / len(viab_preds), 4) if viab_preds else None
    fpr = round(fp / (fp + tn), 4) if (fp + tn) > 0 else None
    fnr = round(fn / (fn + tp), 4) if (fn + tp) > 0 else None

    return PredictionAccuracyReport(
        real_outcomes_count=len(real),
        simulated_excluded_count=sim_excluded,
        train_size=len(train),
        holdout_size=len(holdout),
        sufficient_holdout_data=True,
        demand_accuracy=round(sum(1 for h in demand_hits if h) / len(demand_hits), 4) if demand_hits else None,
        viability_accuracy=viability_acc,
        brier_score=cal_summary.brier_score if cal_summary else None,
        build_cost_mae_cents=round(sum(cost_errs) / len(cost_errs), 2) if cost_errs else None,
        build_time_mae_minutes=round(sum(time_errs) / len(time_errs), 2) if time_errs else None,
        conversion_mae=round(sum(conv_errs) / len(conv_errs), 6) if conv_errs else None,
        revenue_mae_cents=round(sum(rev_errs) / len(rev_errs), 2) if rev_errs else None,
        false_positive_rate=fpr,
        false_negative_rate=fnr,
        holdout_venture_ids=[r.venture_id for r in holdout],
    )
