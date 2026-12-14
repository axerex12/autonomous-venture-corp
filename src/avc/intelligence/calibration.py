"""Probability calibration and calibration-error evaluation utilities."""

from __future__ import annotations

from typing import Dict, List, Optional, Sequence

from pydantic import BaseModel, Field


class CalibrationBin(BaseModel):
    bin_low: float
    bin_high: float
    count: int
    mean_predicted: float
    empirical_rate: float


class CalibrationSummary(BaseModel):
    sample_size: int
    brier_score: Optional[float] = None
    expected_calibration_error: Optional[float] = None
    bins: List[CalibrationBin] = Field(default_factory=list)


def evaluate_calibration(
    predictions: Sequence[float],
    actuals: Sequence[bool],
    *,
    num_bins: int = 5,
) -> CalibrationSummary:
    """Compute Brier score and Expected Calibration Error (ECE) over equal-width bins."""
    n = min(len(predictions), len(actuals))
    if n == 0:
        return CalibrationSummary(sample_size=0)

    brier = sum((max(0.0, min(1.0, p)) - (1.0 if a else 0.0)) ** 2 for p, a in zip(predictions[:n], actuals[:n])) / n
    bins_out: List[CalibrationBin] = []
    ece = 0.0
    nb = max(1, int(num_bins))
    for i in range(nb):
        low = i / nb
        high = (i + 1) / nb
        in_bin = [
            (max(0.0, min(1.0, p)), 1.0 if a else 0.0)
            for p, a in zip(predictions[:n], actuals[:n])
            if (low <= max(0.0, min(1.0, p)) < high) or (i == nb - 1 and max(0.0, min(1.0, p)) == 1.0)
        ]
        if not in_bin:
            continue
        cnt = len(in_bin)
        mean_p = sum(x[0] for x in in_bin) / cnt
        emp_r = sum(x[1] for x in in_bin) / cnt
        ece += (cnt / n) * abs(mean_p - emp_r)
        bins_out.append(
            CalibrationBin(
                bin_low=round(low, 4),
                bin_high=round(high, 4),
                count=cnt,
                mean_predicted=round(mean_p, 4),
                empirical_rate=round(emp_r, 4),
            )
        )

    return CalibrationSummary(
        sample_size=n,
        brier_score=round(brier, 6),
        expected_calibration_error=round(ece, 6),
        bins=bins_out,
    )


class ProbabilityCalibrator:
    """Laplace-regularized bin calibrator fitted strictly on historical training outcomes."""

    def __init__(self, *, num_bins: int = 5, prior_strength: float = 2.0, min_samples: int = 5) -> None:
        self.num_bins = max(2, int(num_bins))
        self.prior_strength = max(0.5, float(prior_strength))
        self.min_samples = max(1, int(min_samples))
        self.fitted: bool = False
        self.sample_size: int = 0
        self._base_rate: float = 0.5
        self._bin_rates: Dict[int, float] = {}

    def _bin_index(self, prob: float) -> int:
        clamped = max(0.0, min(1.0, float(prob)))
        idx = int(clamped * self.num_bins)
        return min(self.num_bins - 1, max(0, idx))

    def fit(self, predictions: Sequence[float], actuals: Sequence[bool]) -> "ProbabilityCalibrator":
        n = min(len(predictions), len(actuals))
        self.sample_size = n
        self._bin_rates = {}
        if n < self.min_samples:
            self.fitted = False
            return self

        positives = sum(1 for a in actuals[:n] if a)
        self._base_rate = positives / n

        buckets: Dict[int, List[bool]] = {}
        for p, a in zip(predictions[:n], actuals[:n]):
            buckets.setdefault(self._bin_index(p), []).append(bool(a))

        for idx, outcomes in buckets.items():
            pos = sum(1 for o in outcomes if o)
            rate = (pos + self.prior_strength * self._base_rate) / (len(outcomes) + self.prior_strength)
            self._bin_rates[idx] = round(max(0.0, min(1.0, rate)), 4)

        self.fitted = True
        return self

    def calibrate(self, raw_prob: float) -> float:
        clamped = max(0.0, min(1.0, float(raw_prob)))
        if not self.fitted:
            return round(clamped, 4)
        idx = self._bin_index(clamped)
        if idx in self._bin_rates:
            return self._bin_rates[idx]
        # Shrink unpopulated bin toward observed base rate.
        blended = 0.5 * clamped + 0.5 * self._base_rate
        return round(max(0.0, min(1.0, blended)), 4)
