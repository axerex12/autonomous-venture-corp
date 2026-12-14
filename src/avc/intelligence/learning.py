"""Venture Intelligence Engine: learns from real-world outcomes only."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field

from avc.intelligence.calibration import ProbabilityCalibrator
from avc.intelligence.evaluation import PredictionAccuracyReport, evaluate_predictions_holdout
from avc.intelligence.outcomes import OutcomeStore, VentureOutcomeRecord


class CategoryPerformance(BaseModel):
    category: str
    ventures_count: int
    viable_count: int
    win_rate: float
    avg_revenue_cents: float
    avg_profit_cents: float
    median_viable_price_cents: Optional[int] = None


class IntelligenceRecommendation(BaseModel):
    category: str
    real_sample_size: int
    calibrated_viability_prob: float
    suggested_price_cents: Optional[int] = None
    rationale: str
    confidence: Literal["high", "medium", "low", "insufficient_data"]
    warnings: List[str] = Field(default_factory=list)


class VentureIntelligenceEngine:
    """Closed-loop learning engine backed strictly by non-simulated VentureOutcomeRecord data."""

    def __init__(self, state_dir: Path) -> None:
        self.store = OutcomeStore(state_dir)
        self.calibrator = ProbabilityCalibrator(min_samples=3)
        self.category_stats: Dict[str, CategoryPerformance] = {}
        self.real_outcomes_count: int = 0
        self.simulated_excluded_count: int = 0

    def train_from_real_outcomes(self) -> int:
        """Fit calibrator and category statistics strictly on real-world outcomes."""
        all_records = self.store.load_all()
        real = [r for r in all_records if not r.is_simulated]
        self.real_outcomes_count = len(real)
        self.simulated_excluded_count = len(all_records) - len(real)

        preds = [float(r.predicted_viability_score) for r in real if r.predicted_viability_score is not None]
        actuals = [r.is_commercially_viable for r in real if r.predicted_viability_score is not None]
        self.calibrator.fit(preds, actuals)

        by_cat: Dict[str, List[VentureOutcomeRecord]] = {}
        for rec in real:
            by_cat.setdefault(rec.problem_category or "general", []).append(rec)

        stats: Dict[str, CategoryPerformance] = {}
        for cat, items in by_cat.items():
            viable = [r for r in items if r.is_commercially_viable]
            viable_prices = sorted(r.price_cents for r in viable if r.price_cents > 0)
            median_price = viable_prices[len(viable_prices) // 2] if viable_prices else None
            stats[cat] = CategoryPerformance(
                category=cat,
                ventures_count=len(items),
                viable_count=len(viable),
                win_rate=round(len(viable) / len(items), 4) if items else 0.0,
                avg_revenue_cents=round(sum(r.revenue_cents for r in items) / len(items), 2),
                avg_profit_cents=round(sum(r.profit_cents for r in items) / len(items), 2),
                median_viable_price_cents=median_price,
            )
        self.category_stats = stats
        return len(real)

    def recommend_for_opportunity(
        self,
        *,
        problem_category: str,
        raw_viability_prob: float,
        proposed_price_cents: int,
    ) -> IntelligenceRecommendation:
        cat_key = problem_category or "general"
        cat_stat = self.category_stats.get(cat_key)
        warnings: List[str] = []

        if self.real_outcomes_count == 0:
            warnings.append("No verified real-world commercial outcomes available yet; using conservative prior.")
            return IntelligenceRecommendation(
                category=cat_key,
                real_sample_size=0,
                calibrated_viability_prob=round(min(0.5, max(0.0, raw_viability_prob)), 4),
                suggested_price_cents=proposed_price_cents if proposed_price_cents > 0 else None,
                rationale="Insufficient real-world commercial data to adjust opportunity priors.",
                confidence="insufficient_data",
                warnings=warnings,
            )

        calibrated = self.calibrator.calibrate(raw_viability_prob)
        sample_n = cat_stat.ventures_count if cat_stat else 0
        suggested_price = cat_stat.median_viable_price_cents if (cat_stat and cat_stat.median_viable_price_cents) else proposed_price_cents

        if sample_n >= 10:
            conf: Literal["high", "medium", "low", "insufficient_data"] = "high"
        elif sample_n >= 4:
            conf = "medium"
        else:
            conf = "low"
            warnings.append(f"Small real sample size ({sample_n}) in category '{cat_key}'.")

        rationale = (
            f"Calibrated from {self.real_outcomes_count} real ventures "
            f"({sample_n} in '{cat_key}', win_rate={cat_stat.win_rate if cat_stat else 0.0:.0%})."
        )
        return IntelligenceRecommendation(
            category=cat_key,
            real_sample_size=sample_n,
            calibrated_viability_prob=calibrated,
            suggested_price_cents=suggested_price if suggested_price > 0 else None,
            rationale=rationale,
            confidence=conf,
            warnings=warnings,
        )

    def evaluate_holdout(
        self,
        *,
        holdout_fraction: float = 0.3,
        split_seed: int = 42,
        min_holdout_samples: int = 3,
    ) -> PredictionAccuracyReport:
        return evaluate_predictions_holdout(
            self.store.load_all(),
            holdout_fraction=holdout_fraction,
            split_seed=split_seed,
            min_holdout_samples=min_holdout_samples,
        )

    def summary(self) -> Dict[str, Any]:
        self.train_from_real_outcomes()
        holdout = self.evaluate_holdout()
        return {
            "real_outcomes_count": self.real_outcomes_count,
            "simulated_excluded_count": self.simulated_excluded_count,
            "calibrator_fitted": self.calibrator.fitted,
            "categories": {k: v.model_dump(mode="json") for k, v in self.category_stats.items()},
            "holdout_evaluation": holdout.model_dump(mode="json"),
        }
