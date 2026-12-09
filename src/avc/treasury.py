"""Self-funded Treasury Ledger: $0 starting budget, spend only verified earned profit."""

from __future__ import annotations

import uuid
from typing import Iterable, Optional

from avc.models import (
    LedgerEntry,
    LedgerEntryType,
    SpendDecision,
    SpendRequest,
)
from avc.state import StateStore


class TreasuryManager:
    """Enforces strict earned-profit spending and vendor allowlisting."""

    def __init__(self, state_store: StateStore, allowed_vendors: Iterable[str]) -> None:
        self.state_store = state_store
        self.allowed_vendors = {v.strip().lower() for v in allowed_vendors if v.strip()}

    def total_revenue_cents(self) -> int:
        return sum(
            e.amount_cents
            for e in self.state_store.load_ledger()
            if e.entry_type == LedgerEntryType.REVENUE
        )

    def total_expense_cents(self) -> int:
        return sum(
            e.amount_cents
            for e in self.state_store.load_ledger()
            if e.entry_type == LedgerEntryType.EXPENSE
        )

    def balance_cents(self) -> int:
        return self.total_revenue_cents() - self.total_expense_cents()

    def summary(self) -> dict[str, int]:
        rev = self.total_revenue_cents()
        exp = self.total_expense_cents()
        return {
            "total_revenue_cents": rev,
            "total_expense_cents": exp,
            "available_balance_cents": rev - exp,
        }

    def record_revenue(
        self,
        *,
        amount_cents: int,
        vendor: str,
        venture_id: Optional[str],
        description: str,
        external_ref: Optional[str] = None,
    ) -> Optional[LedgerEntry]:
        """Record revenue idempotently using external_ref to prevent double-counting."""
        if amount_cents <= 0:
            raise ValueError("Revenue amount_cents must be positive.")

        entries = self.state_store.load_ledger()
        if external_ref:
            for existing in entries:
                if existing.external_ref == external_ref and existing.entry_type == LedgerEntryType.REVENUE:
                    return None

        entry = LedgerEntry(
            entry_id=f"rev_{uuid.uuid4().hex[:10]}",
            entry_type=LedgerEntryType.REVENUE,
            amount_cents=amount_cents,
            vendor=vendor.strip().lower(),
            venture_id=venture_id,
            description=description,
            external_ref=external_ref,
        )
        entries.append(entry)
        self.state_store.save_ledger(entries)
        return entry

    def authorize_spend(self, request: SpendRequest) -> SpendDecision:
        """Authorize a spend request strictly from earned profit and allowlisted vendors."""
        available = self.balance_cents()
        vendor = request.vendor.strip().lower()

        if vendor not in self.allowed_vendors:
            return SpendDecision(
                approved=False,
                reason=f"Vendor '{vendor}' is not in the approved API-vendor allowlist.",
                available_before_cents=available,
                available_after_cents=available,
            )

        if request.amount_cents > available:
            return SpendDecision(
                approved=False,
                reason=(
                    f"Insufficient earned profit: requested ${request.amount_cents / 100:.2f}, "
                    f"available ${available / 100:.2f} (strict $0 floor enforced)."
                ),
                available_before_cents=available,
                available_after_cents=available,
            )

        entries = self.state_store.load_ledger()
        entry = LedgerEntry(
            entry_id=f"exp_{uuid.uuid4().hex[:10]}",
            entry_type=LedgerEntryType.EXPENSE,
            amount_cents=request.amount_cents,
            vendor=vendor,
            venture_id=request.venture_id,
            description=request.purpose,
        )
        entries.append(entry)
        self.state_store.save_ledger(entries)
        after = available - request.amount_cents
        return SpendDecision(
            approved=True,
            reason=f"Approved ${request.amount_cents / 100:.2f} spend to '{vendor}'.",
            available_before_cents=available,
            available_after_cents=after,
            ledger_entry_id=entry.entry_id,
        )
