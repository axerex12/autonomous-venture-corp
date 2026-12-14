"""Tests for persistent venture lifecycle outcome tracking and real/simulated isolation."""

from __future__ import annotations

from pathlib import Path

from avc.intelligence.outcomes import OutcomeStore, VentureOutcomeRecord
from avc.models import LedgerEntry, LedgerEntryType, VentureRecord, VentureStatus, VentureType


def test_outcome_store_roundtrip_and_strict_real_isolation(tmp_path: Path) -> None:
    store = OutcomeStore(tmp_path / "state")
    sim = VentureOutcomeRecord(
        venture_id="ven_sim1",
        title="Simulated Tool",
        venture_type="digital_product",
        is_simulated=True,
        published_live=False,
        revenue_cents=50000,
        expenses_cents=0,
    )
    real = VentureOutcomeRecord(
        venture_id="ven_real1",
        title="Real Tool",
        venture_type="digital_product",
        is_simulated=False,
        published_live=True,
        visits=100,
        sales_count=4,
        refunds_count=1,
        revenue_cents=7600,
        expenses_cents=2000,
    )
    store.upsert(sim)
    store.upsert(real)

    assert len(store.load_all()) == 2
    real_only = store.load_real_outcomes()
    assert [r.venture_id for r in real_only] == ["ven_real1"]
    sim_only = store.load_simulated_outcomes()
    assert [r.venture_id for r in sim_only] == ["ven_sim1"]

    assert sim.is_commercially_viable is False
    assert real.is_commercially_viable is True
    assert real.profit_cents == 5600
    assert real.conversion_rate == 0.04
    assert real.refund_rate == 0.25
    assert real.roi == 2.8


def test_computed_rates_never_fabricate_when_denominators_missing() -> None:
    rec = VentureOutcomeRecord(
        venture_id="ven_sparse",
        title="Sparse",
        venture_type="digital_product",
        is_simulated=False,
        visits=None,
        sales_count=0,
        expenses_cents=0,
    )
    assert rec.conversion_rate is None
    assert rec.refund_rate is None
    assert rec.roi is None


def test_record_from_venture_forces_simulated_for_dry_run(tmp_path: Path) -> None:
    v_dry = VentureRecord(
        venture_id="ven_dry",
        venture_type=VentureType.DIGITAL_PRODUCT,
        title="Dry Venture",
        thesis="Dry-run thesis",
        status=VentureStatus.PUBLISHED,
        published_url="https://polar.sh/dry-run/ven_dry",
        dry_run=True,
        revenue_cents=1900,
    )
    ledger = [
        LedgerEntry(
            entry_id="led_1",
            entry_type=LedgerEntryType.REVENUE,
            amount_cents=1900,
            vendor="polar",
            description="Sim sale",
            venture_id="ven_dry",
            simulated=True,
        )
    ]
    rec = OutcomeStore.record_from_venture(v_dry, ledger=ledger, dry_run=False)
    assert rec.is_simulated is True
    assert rec.published_live is False
    assert rec.is_commercially_viable is False
