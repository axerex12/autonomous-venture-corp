"""Tests for controlled pricing experiments, Wilson CIs, and sample-size guards."""

from __future__ import annotations

from pathlib import Path

from avc.intelligence.experiments import (
    PricingExperiment,
    PricingExperimentStore,
    PricingVariant,
    evaluate_pricing_experiment,
    wilson_interval,
)


def test_pricing_experiment_refuses_small_sample_and_simulated() -> None:
    small_exp = PricingExperiment(
        experiment_id="exp_small",
        venture_id="v1",
        is_simulated=False,
        funnel_capture_verified=True,
        min_sample_per_variant=30,
        variants=[
            PricingVariant(variant_id="ctrl", price_cents=1900, is_control=True, visitors=10, purchases=1, revenue_cents=1900, checkout_url="https://buy.example/ctrl", checkout_price_cents=1900, checkout_price_verified=True),
            PricingVariant(variant_id="var_a", price_cents=2900, visitors=10, purchases=5, revenue_cents=14500, checkout_url="https://buy.example/var_a", checkout_price_cents=2900, checkout_price_verified=True),
        ],
    )
    res_small = evaluate_pricing_experiment(small_exp)
    assert res_small.decision == "insufficient_sample"
    assert res_small.winner_variant_id is None

    sim_exp = PricingExperiment(
        experiment_id="exp_sim",
        venture_id="v1",
        is_simulated=True,
        min_sample_per_variant=30,
        variants=[
            PricingVariant(variant_id="ctrl", price_cents=1900, is_control=True, visitors=200, purchases=5, revenue_cents=9500, checkout_url="https://buy.example/ctrl", checkout_price_cents=1900, checkout_price_verified=True),
            PricingVariant(variant_id="var_a", price_cents=2900, visitors=200, purchases=40, revenue_cents=116000, checkout_url="https://buy.example/var_a", checkout_price_cents=2900, checkout_price_verified=True),
        ],
    )
    res_sim = evaluate_pricing_experiment(sim_exp)
    assert res_sim.decision == "simulated_only"
    assert res_sim.winner_variant_id is None


def test_pricing_experiment_winner_and_inconclusive_with_persistence(tmp_path: Path) -> None:
    win_exp = PricingExperiment(
        experiment_id="exp_win",
        venture_id="v1",
        is_simulated=False,
        funnel_capture_verified=True,
        min_sample_per_variant=30,
        variants=[
            PricingVariant(variant_id="ctrl", price_cents=1900, is_control=True, visitors=200, purchases=6, revenue_cents=11400, checkout_url="https://buy.example/ctrl", checkout_price_cents=1900, checkout_price_verified=True),
            PricingVariant(variant_id="var_pro", price_cents=2900, visitors=200, purchases=24, revenue_cents=69600, checkout_url="https://buy.example/var_pro", checkout_price_cents=2900, checkout_price_verified=True),
        ],
    )
    res_win = evaluate_pricing_experiment(win_exp)
    assert res_win.decision == "winner_found"
    assert res_win.winner_variant_id == "var_pro"
    assert res_win.statistically_significant is True
    assert res_win.p_value is not None and res_win.p_value < 0.05

    tie_exp = PricingExperiment(
        experiment_id="exp_tie",
        venture_id="v1",
        is_simulated=False,
        funnel_capture_verified=True,
        min_sample_per_variant=30,
        variants=[
            PricingVariant(variant_id="ctrl", price_cents=1900, is_control=True, visitors=100, purchases=5, revenue_cents=9500, checkout_url="https://buy.example/ctrl", checkout_price_cents=1900, checkout_price_verified=True),
            PricingVariant(variant_id="var_b", price_cents=2400, visitors=100, purchases=6, revenue_cents=14400, checkout_url="https://buy.example/var_b", checkout_price_cents=2400, checkout_price_verified=True),
        ],
    )
    res_tie = evaluate_pricing_experiment(tie_exp)
    assert res_tie.decision == "inconclusive"
    assert res_tie.winner_variant_id is None

    low, high = wilson_interval(24, 200)
    assert low is not None and high is not None and 0.0 < low < 0.12 < high < 1.0

    store = PricingExperimentStore(tmp_path / "state")
    store.save_all([win_exp, tie_exp])
    loaded = store.load_all()
    assert [e.experiment_id for e in loaded] == ["exp_win", "exp_tie"]
