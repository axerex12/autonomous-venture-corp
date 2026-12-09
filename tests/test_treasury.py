from pathlib import Path

from avc.models import SpendRequest
from avc.state import StateStore
from avc.treasury import TreasuryManager


def test_treasury_zero_floor_and_allowlist(tmp_path: Path) -> None:
    store = StateStore(state_dir=tmp_path / "state", docs_dir=tmp_path / "docs")
    treasury = TreasuryManager(store, allowed_vendors=["gemini_api", "colab_compute"])

    assert treasury.balance_cents() == 0

    # Reject spend when balance is $0
    denied_zero = treasury.authorize_spend(
        SpendRequest(vendor="gemini_api", amount_cents=500, purpose="API top-up")
    )
    assert not denied_zero.approved
    assert treasury.balance_cents() == 0

    # Record revenue idempotently
    rev1 = treasury.record_revenue(
        amount_cents=2500,
        vendor="digital_product",
        venture_id="ven_1",
        description="First sale",
        external_ref="order_100",
    )
    rev_dup = treasury.record_revenue(
        amount_cents=2500,
        vendor="digital_product",
        venture_id="ven_1",
        description="Duplicate webhook",
        external_ref="order_100",
    )
    assert rev1 is not None
    assert rev_dup is None
    assert treasury.balance_cents() == 2500

    # Reject unapproved vendor
    denied_vendor = treasury.authorize_spend(
        SpendRequest(vendor="random_casino", amount_cents=500, purpose="Bad spend")
    )
    assert not denied_vendor.approved
    assert treasury.balance_cents() == 2500

    # Reject overspend
    denied_over = treasury.authorize_spend(
        SpendRequest(vendor="gemini_api", amount_cents=3000, purpose="Too expensive")
    )
    assert not denied_over.approved
    assert treasury.balance_cents() == 2500

    # Approve valid spend within earned profit
    ok = treasury.authorize_spend(
        SpendRequest(vendor="gemini_api", amount_cents=1000, purpose="Upgrade quota")
    )
    assert ok.approved
    assert ok.available_after_cents == 1500
    assert treasury.balance_cents() == 1500
