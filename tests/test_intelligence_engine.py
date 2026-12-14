"""Tests for VentureIntelligenceEngine, ProbabilityCalibrator, and disjoint holdout evaluation."""

from __future__ import annotations

from pathlib import Path

from avc.intelligence.calibration import ProbabilityCalibrator, evaluate_calibration
from avc.intelligence.evaluation import evaluate_predictions_holdout
from avc.intelligence.learning import VentureIntelligenceEngine
from avc.intelligence.outcomes import OutcomeStore, VentureOutcomeRecord


def test_simulated_revenue_never_trains_or_evaluates_engine(tmp_path: Path) -> None:
    store = OutcomeStore(tmp_path / "state")
    for idx in range(6):
        store.upsert(
            VentureOutcomeRecord(
                venture_id=f"ven_sim_{idx}",
                title=f"Fake Winner {idx}",
                venture_type="digital_product",
                problem_category="devtools",
                is_simulated=True,
                published_live=False,
                predicted_viability_score=0.95,
                revenue_cents=999999,
            )
        )

    engine = VentureIntelligenceEngine(tmp_path / "state")
    trained_n = engine.train_from_real_outcomes()
    assert trained_n == 0
    assert engine.simulated_excluded_count == 6
    assert engine.category_stats == {}

    rec = engine.recommend_for_opportunity(
        problem_category="devtools",
        raw_viability_prob=0.92,
        proposed_price_cents=1900,
    )
    assert rec.confidence == "insufficient_data"
    assert rec.real_sample_size == 0
    assert rec.calibrated_viability_prob <= 0.5

    holdout = engine.evaluate_holdout()
    assert holdout.real_outcomes_count == 0
    assert holdout.simulated_excluded_count == 6
    assert holdout.sufficient_holdout_data is False


def test_disjoint_holdout_evaluation_and_calibration(tmp_path: Path) -> None:
    store = OutcomeStore(tmp_path / "state")
    # 10 real ventures: 6 viable, 4 non-viable, with cost/time/revenue predictions
    for idx in range(10):
        viable = idx < 6
        store.upsert(
            VentureOutcomeRecord(
                venture_id=f"ven_real_{idx}",
                title=f"Real Product {idx}",
                venture_type="digital_product",
                problem_category="automation",
                is_simulated=False,
                published_live=True,
                price_cents=2900 if viable else 900,
                predicted_viability_score=0.82 if viable else 0.30,
                predicted_demand_score=0.80 if viable else 0.25,
                estimated_build_cost_cents=1000,
                build_cost_cents=1200,
                estimated_build_minutes=30.0,
                build_duration_minutes=45.0,
                visits=100 if viable else 5,
                sales_count=5 if viable else 0,
                predicted_conversion_rate=0.04,
                predicted_revenue_cents=12000 if viable else 1000,
                revenue_cents=14500 if viable else 0,
                expenses_cents=1200,
            )
        )

    engine = VentureIntelligenceEngine(tmp_path / "state")
    assert engine.train_from_real_outcomes() == 10
    assert engine.calibrator.fitted is True

    report = evaluate_predictions_holdout(store.load_all(), holdout_fraction=0.3, split_seed=7)
    assert report.sufficient_holdout_data is True
    assert report.real_outcomes_count == 10
    assert report.holdout_size == 3
    assert report.train_size == 7
    assert report.viability_accuracy is not None and report.viability_accuracy >= 0.66
    assert report.build_cost_mae_cents == 200.0
    assert report.build_time_mae_minutes == 15.0
    assert report.brier_score is not None

    cal_summary = evaluate_calibration([0.9, 0.8, 0.2, 0.1], [True, True, False, False], num_bins=5)
    assert cal_summary.sample_size == 4
    assert cal_summary.brier_score is not None and cal_summary.brier_score < 0.05

    cal = ProbabilityCalibrator(min_samples=4).fit([0.9, 0.85, 0.8, 0.2, 0.15], [False, False, True, False, False])
    assert cal.fitted is True
    # Overconfident 0.85 bin gets pulled down toward observed rate.
    assert cal.calibrate(0.85) < 0.85
