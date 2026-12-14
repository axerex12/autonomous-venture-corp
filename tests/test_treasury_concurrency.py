"""Concurrency, idempotency, spending-limit, and reconciliation tests for TreasuryManager."""

from __future__ import annotations

import multiprocessing
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from avc.models import LedgerEntry, LedgerEntryType, SpendRequest
from avc.state import StateStore
from avc.treasury import TreasuryManager


def _worker_spend(state_dir_str: str, docs_dir_str: str) -> bool:
    store = StateStore(Path(state_dir_str), Path(docs_dir_str))
    treasury = TreasuryManager(store, allowed_vendors=["gemini_api"])
    decision = treasury.authorize_spend(
        SpendRequest(vendor="gemini_api", amount_cents=600, purpose="Concurrent process spend")
    )
    return decision.approved


def test_concurrent_threads_cannot_double_spend_balance(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "state", tmp_path / "docs")
    treasury = TreasuryManager(store, allowed_vendors=["gemini_api"])
    treasury.record_revenue(
        amount_cents=1000,
        vendor="digital_product",
        venture_id="ven_1",
        description="Initial sale",
        external_ref="order_race_1",
    )

    def attempt(_idx: int) -> bool:
        return treasury.authorize_spend(
            SpendRequest(vendor="gemini_api", amount_cents=600, purpose="Thread spend")
        ).approved

    with ThreadPoolExecutor(max_workers=10) as pool:
        results = list(pool.map(attempt, range(10)))

    assert results.count(True) == 1
    assert results.count(False) == 9
    assert treasury.balance_cents() == 400
    assert treasury.reconcile()["ok"] is True


def test_concurrent_processes_cannot_double_spend_balance(tmp_path: Path) -> None:
    state_dir = tmp_path / "state"
    docs_dir = tmp_path / "docs"
    store = StateStore(state_dir, docs_dir)
    treasury = TreasuryManager(store, allowed_vendors=["gemini_api"])
    treasury.record_revenue(
        amount_cents=1000,
        vendor="digital_product",
        venture_id="ven_1",
        description="Initial sale",
        external_ref="order_proc_1",
    )

    ctx = multiprocessing.get_context("spawn")
    with ctx.Pool(processes=4) as pool:
        results = pool.starmap(_worker_spend, [(str(state_dir), str(docs_dir)) for _ in range(4)])

    assert results.count(True) == 1
    assert results.count(False) == 3
    assert treasury.balance_cents() == 400
    assert treasury.reconcile()["ok"] is True


def test_idempotency_key_prevents_duplicate_spend_and_returns_same_ids(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "state", tmp_path / "docs")
    treasury = TreasuryManager(store, allowed_vendors=["gemini_api"])
    treasury.record_revenue(
        amount_cents=2000,
        vendor="digital_product",
        venture_id="ven_1",
        description="Sale",
        external_ref="ord_idemp",
    )

    req = SpendRequest(
        vendor="gemini_api",
        amount_cents=750,
        purpose="Top up",
        idempotency_key="spend_key_1",
    )
    first = treasury.authorize_spend(req)
    second = treasury.authorize_spend(req)

    assert first.approved is True and first.duplicate is False
    assert second.approved is True and second.duplicate is True
    assert first.ledger_entry_id == second.ledger_entry_id
    assert first.transaction_id == second.transaction_id
    assert treasury.balance_cents() == 1250


def test_vendor_and_per_sprint_limits_and_simulated_revenue_isolation(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "state", tmp_path / "docs")
    treasury = TreasuryManager(
        store,
        allowed_vendors=["gemini_api", "colab_compute"],
        vendor_limits_cents={"gemini_api": 800},
        per_sprint_limit_cents=1000,
    )

    # Simulated revenue must not fund real spends
    treasury.record_revenue(
        amount_cents=5000,
        vendor="digital_product",
        venture_id="ven_sim",
        description="Simulated sale",
        external_ref="sim_1",
        simulated=True,
    )
    assert treasury.balance_cents() == 0

    # Real revenue
    treasury.record_revenue(
        amount_cents=5000,
        vendor="digital_product",
        venture_id="ven_real",
        description="Real sale",
        external_ref="real_1",
    )
    assert treasury.balance_cents() == 5000

    # Within vendor limit (800) and sprint limit (1000)
    ok1 = treasury.authorize_spend(
        SpendRequest(vendor="gemini_api", amount_cents=600, purpose="A", sprint_id="sp_1")
    )
    assert ok1.approved is True

    # Exceeds vendor limit (600 + 300 > 800)
    denied_vendor = treasury.authorize_spend(
        SpendRequest(vendor="gemini_api", amount_cents=300, purpose="B", sprint_id="sp_1")
    )
    assert denied_vendor.approved is False
    assert "Vendor spending limit" in denied_vendor.reason

    # Different vendor within sprint limit (600 + 400 <= 1000)
    ok2 = treasury.authorize_spend(
        SpendRequest(vendor="colab_compute", amount_cents=400, purpose="C", sprint_id="sp_1")
    )
    assert ok2.approved is True

    # Exceeds per-sprint limit (1000 + 100 > 1000)
    denied_sprint = treasury.authorize_spend(
        SpendRequest(vendor="colab_compute", amount_cents=100, purpose="D", sprint_id="sp_1")
    )
    assert denied_sprint.approved is False
    assert "Per-sprint spending limit" in denied_sprint.reason
    assert treasury.reconcile()["ok"] is True


def test_reconcile_detects_corrupt_duplicate_and_negative_balance(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "state", tmp_path / "docs")
    store.save_ledger(
        [
            LedgerEntry(
                entry_id="exp_bad",
                transaction_id="tx_1",
                entry_type=LedgerEntryType.EXPENSE,
                amount_cents=500,
                vendor="gemini_api",
                description="Overspend",
            ),
            LedgerEntry(
                entry_id="exp_bad",
                transaction_id="tx_1",
                entry_type=LedgerEntryType.EXPENSE,
                amount_cents=500,
                vendor="gemini_api",
                description="Duplicate",
            ),
        ]
    )
    treasury = TreasuryManager(store, allowed_vendors=["gemini_api"])
    report = treasury.reconcile()
    assert report["ok"] is False
    assert any("Duplicate entry_id" in i for i in report["issues"])
    assert any("Negative running balance" in i for i in report["issues"])
