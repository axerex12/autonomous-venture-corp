"""Tests for calibrated 10-factor opportunity scoring and anti-hallucination evidence caps."""

from __future__ import annotations

from avc.intelligence.calibration import ProbabilityCalibrator
from avc.intelligence.scoring import FactorEvidence, OpportunityScoringInput, score_opportunity


def _make_input(*, with_evidence: bool, strong: bool = True) -> OpportunityScoringInput:
    ev = ["https://news.ycombinator.com/item?id=123"] if with_evidence else []
    pos = 0.85 if strong else 0.25
    cost = 0.20 if strong else 0.85  # inverted factors: lower is better
    return OpportunityScoringInput(
        title="Invoice Reconciler",
        problem_severity=FactorEvidence(score=pos, evidence=ev),
        market_size=FactorEvidence(score=pos, evidence=ev),
        competition_intensity=FactorEvidence(score=cost, evidence=ev),
        willingness_to_pay=FactorEvidence(score=pos, evidence=ev),
        distribution_difficulty=FactorEvidence(score=cost, evidence=ev),
        development_cost=FactorEvidence(score=cost, evidence=ev),
        maintenance_cost=FactorEvidence(score=cost, evidence=ev),
        time_to_market=FactorEvidence(score=cost, evidence=ev),
        competitive_differentiation=FactorEvidence(score=pos, evidence=ev),
        expected_profitability=FactorEvidence(score=pos, evidence=ev),
    )


def test_unverified_high_scores_are_capped_and_never_approved() -> None:
    inp = _make_input(with_evidence=False, strong=True)
    res = score_opportunity(inp)
    assert res.evidence_coverage == 0.0
    assert len(res.unverified_factors) == 10
    assert res.raw_composite_score <= 0.35
    assert res.recommendation != "APPROVE"
    assert res.confidence_band == "low"


def test_well_evidenced_strong_and_weak_opportunities_with_calibrator() -> None:
    strong_res = score_opportunity(_make_input(with_evidence=True, strong=True))
    assert strong_res.evidence_coverage == 1.0
    assert strong_res.recommendation == "APPROVE"
    assert strong_res.confidence_band == "high"

    weak_res = score_opportunity(_make_input(with_evidence=True, strong=False))
    assert weak_res.recommendation == "REJECT"

    cal = ProbabilityCalibrator(min_samples=4).fit([0.85, 0.82, 0.80, 0.78], [False, False, False, True])
    cal_res = score_opportunity(_make_input(with_evidence=True, strong=True), calibrator=cal)
    assert cal_res.calibrated_score < cal_res.raw_composite_score
