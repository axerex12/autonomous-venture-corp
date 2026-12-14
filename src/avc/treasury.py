"""Self-funded Treasury Ledger: $0 starting budget, transactional & cross-process safe."""

from __future__ import annotations

import os
import random
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from avc.models import (
    LedgerEntry,
    LedgerEntryType,
    SpendDecision,
    SpendRequest,
)
from avc.state import StateStore

_THREAD_LOCKS_GUARD = threading.Lock()
_THREAD_LOCKS: Dict[str, threading.RLock] = {}


def _get_thread_lock(lock_path: Path) -> threading.RLock:
    key = str(lock_path.resolve())
    with _THREAD_LOCKS_GUARD:
        lock = _THREAD_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _THREAD_LOCKS[key] = lock
        return lock


class _CrossProcessLedgerLock:
    """Thread + OS file lock guarding ledger read-modify-write transactions."""

    def __init__(self, lock_path: Path, timeout_seconds: float = 15.0) -> None:
        self.lock_path = lock_path
        self.timeout_seconds = timeout_seconds
        self._thread_lock = _get_thread_lock(lock_path)
        self._fd: Optional[int] = None

    def __enter__(self) -> "_CrossProcessLedgerLock":
        self._thread_lock.acquire()
        try:
            self.lock_path.parent.mkdir(parents=True, exist_ok=True)
            self._fd = os.open(str(self.lock_path), os.O_CREAT | os.O_RDWR, 0o600)
            if sys.platform == "win32":
                if os.fstat(self._fd).st_size == 0:
                    os.write(self._fd, b"0")
                    os.lseek(self._fd, 0, os.SEEK_SET)
            deadline = time.monotonic() + self.timeout_seconds
            while True:
                try:
                    if sys.platform == "win32":
                        import msvcrt

                        os.lseek(self._fd, 0, os.SEEK_SET)
                        msvcrt.locking(self._fd, msvcrt.LK_NBLCK, 1)
                    else:
                        import fcntl

                        fcntl.flock(self._fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    return self
                except OSError:
                    if time.monotonic() >= deadline:
                        raise TimeoutError(f"Timed out waiting for treasury ledger lock: {self.lock_path}")
                    time.sleep(0.005 + random.uniform(0.0, 0.01))
        except Exception:
            if self._fd is not None:
                try:
                    os.close(self._fd)
                except OSError:
                    pass
                self._fd = None
            self._thread_lock.release()
            raise

    def __exit__(self, *_args: object) -> None:
        try:
            if self._fd is not None:
                try:
                    if sys.platform == "win32":
                        import msvcrt

                        os.lseek(self._fd, 0, os.SEEK_SET)
                        msvcrt.locking(self._fd, msvcrt.LK_UNLCK, 1)
                    else:
                        import fcntl

                        fcntl.flock(self._fd, fcntl.LOCK_UN)
                finally:
                    os.close(self._fd)
                    self._fd = None
        finally:
            self._thread_lock.release()


class TreasuryManager:
    """Enforces strict earned-profit spending, idempotency, limits, and vendor allowlisting."""

    def __init__(
        self,
        state_store: StateStore,
        allowed_vendors: Iterable[str],
        *,
        vendor_limits_cents: Optional[Dict[str, int]] = None,
        per_sprint_limit_cents: Optional[int] = None,
        lock_timeout_seconds: float = 15.0,
    ) -> None:
        self.state_store = state_store
        self.allowed_vendors = {v.strip().lower() for v in allowed_vendors if v.strip()}
        self.vendor_limits_cents = {
            k.strip().lower(): int(v)
            for k, v in (vendor_limits_cents or {}).items()
            if k.strip() and int(v) >= 0
        }
        self.per_sprint_limit_cents = per_sprint_limit_cents
        self.lock_timeout_seconds = lock_timeout_seconds

    def _lock(self) -> _CrossProcessLedgerLock:
        return _CrossProcessLedgerLock(
            self.state_store.state_dir / ".ledger.lock",
            timeout_seconds=self.lock_timeout_seconds,
        )

    @staticmethod
    def _compute_totals(entries: List[LedgerEntry]) -> Tuple[int, int, int]:
        rev = sum(e.amount_cents for e in entries if e.entry_type == LedgerEntryType.REVENUE and not e.simulated)
        exp = sum(e.amount_cents for e in entries if e.entry_type == LedgerEntryType.EXPENSE and not e.simulated)
        return rev, exp, rev - exp

    def total_revenue_cents(self) -> int:
        with self._lock():
            rev, _, _ = self._compute_totals(self.state_store.load_ledger())
            return rev

    def total_expense_cents(self) -> int:
        with self._lock():
            _, exp, _ = self._compute_totals(self.state_store.load_ledger())
            return exp

    def balance_cents(self) -> int:
        with self._lock():
            _, _, bal = self._compute_totals(self.state_store.load_ledger())
            return bal

    def summary(self) -> dict[str, int]:
        with self._lock():
            rev, exp, bal = self._compute_totals(self.state_store.load_ledger())
        return {
            "total_revenue_cents": rev,
            "total_expense_cents": exp,
            "available_balance_cents": bal,
        }

    def record_revenue(
        self,
        *,
        amount_cents: int,
        vendor: str,
        venture_id: Optional[str],
        description: str,
        external_ref: Optional[str] = None,
        idempotency_key: Optional[str] = None,
        sprint_id: Optional[str] = None,
        currency: str = "usd",
        simulated: bool = False,
    ) -> Optional[LedgerEntry]:
        """Record revenue idempotently using external_ref or idempotency_key under lock."""
        if amount_cents <= 0:
            raise ValueError("Revenue amount_cents must be positive.")

        with self._lock():
            entries = self.state_store.load_ledger()
            for existing in entries:
                if existing.entry_type != LedgerEntryType.REVENUE:
                    continue
                if external_ref and existing.external_ref == external_ref:
                    return None
                if idempotency_key and existing.idempotency_key == idempotency_key:
                    return None

            entry = LedgerEntry(
                entry_id=f"rev_{uuid.uuid4().hex[:10]}",
                transaction_id=f"tx_{uuid.uuid4().hex[:12]}",
                entry_type=LedgerEntryType.REVENUE,
                amount_cents=amount_cents,
                vendor=vendor.strip().lower(),
                venture_id=venture_id,
                description=description,
                external_ref=external_ref,
                idempotency_key=idempotency_key,
                sprint_id=sprint_id,
                currency=(currency or "usd").strip().lower(),
                simulated=simulated,
            )
            entries.append(entry)
            self.state_store.save_ledger(entries)
            return entry

    def authorize_spend(self, request: SpendRequest) -> SpendDecision:
        """Atomically authorize a spend request from earned profit within limits."""
        vendor = request.vendor.strip().lower()
        with self._lock():
            entries = self.state_store.load_ledger()
            _, _, available = self._compute_totals(entries)

            if request.idempotency_key:
                for existing in entries:
                    if (
                        existing.entry_type == LedgerEntryType.EXPENSE
                        and existing.idempotency_key == request.idempotency_key
                    ):
                        return SpendDecision(
                            approved=True,
                            duplicate=True,
                            reason=f"Idempotent replay of existing spend '{existing.entry_id}'.",
                            available_before_cents=available,
                            available_after_cents=available,
                            ledger_entry_id=existing.entry_id,
                            transaction_id=existing.transaction_id or None,
                        )

            if vendor not in self.allowed_vendors:
                return SpendDecision(
                    approved=False,
                    reason=f"Vendor '{vendor}' is not in the approved API-vendor allowlist.",
                    available_before_cents=available,
                    available_after_cents=available,
                )

            if vendor in self.vendor_limits_cents:
                cap = self.vendor_limits_cents[vendor]
                spent_vendor = sum(
                    e.amount_cents
                    for e in entries
                    if e.entry_type == LedgerEntryType.EXPENSE and not e.simulated and e.vendor == vendor
                )
                if spent_vendor + request.amount_cents > cap:
                    return SpendDecision(
                        approved=False,
                        reason=(
                            f"Vendor spending limit exceeded for '{vendor}': "
                            f"spent ${spent_vendor / 100:.2f} + ${request.amount_cents / 100:.2f} > "
                            f"limit ${cap / 100:.2f}."
                        ),
                        available_before_cents=available,
                        available_after_cents=available,
                    )

            if request.sprint_id and self.per_sprint_limit_cents is not None:
                spent_sprint = sum(
                    e.amount_cents
                    for e in entries
                    if e.entry_type == LedgerEntryType.EXPENSE
                    and not e.simulated
                    and e.sprint_id == request.sprint_id
                )
                if spent_sprint + request.amount_cents > self.per_sprint_limit_cents:
                    return SpendDecision(
                        approved=False,
                        reason=(
                            f"Per-sprint spending limit exceeded for '{request.sprint_id}': "
                            f"spent ${spent_sprint / 100:.2f} + ${request.amount_cents / 100:.2f} > "
                            f"limit ${self.per_sprint_limit_cents / 100:.2f}."
                        ),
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

            tx_id = f"tx_{uuid.uuid4().hex[:12]}"
            entry = LedgerEntry(
                entry_id=f"exp_{uuid.uuid4().hex[:10]}",
                transaction_id=tx_id,
                entry_type=LedgerEntryType.EXPENSE,
                amount_cents=request.amount_cents,
                vendor=vendor,
                venture_id=request.venture_id,
                description=request.purpose,
                idempotency_key=request.idempotency_key,
                sprint_id=request.sprint_id,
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
                transaction_id=tx_id,
            )

    def reconcile(self) -> Dict[str, Any]:
        """Verify ledger integrity: unique IDs/refs, non-negative running balance, consistent totals."""
        with self._lock():
            entries = self.state_store.load_ledger()
            issues: List[str] = []
            seen_entries: set[str] = set()
            seen_txs: set[str] = set()
            seen_ext_refs: set[str] = set()
            seen_idemp_exp: set[str] = set()

            running = 0
            for e in entries:
                if e.entry_id in seen_entries:
                    issues.append(f"Duplicate entry_id: {e.entry_id}")
                seen_entries.add(e.entry_id)

                if e.transaction_id:
                    if e.transaction_id in seen_txs:
                        issues.append(f"Duplicate transaction_id: {e.transaction_id}")
                    seen_txs.add(e.transaction_id)

                if e.entry_type == LedgerEntryType.REVENUE and e.external_ref:
                    if e.external_ref in seen_ext_refs:
                        issues.append(f"Duplicate revenue external_ref: {e.external_ref}")
                    seen_ext_refs.add(e.external_ref)

                if e.entry_type == LedgerEntryType.EXPENSE and e.idempotency_key:
                    if e.idempotency_key in seen_idemp_exp:
                        issues.append(f"Duplicate expense idempotency_key: {e.idempotency_key}")
                    seen_idemp_exp.add(e.idempotency_key)

                if not e.simulated:
                    running += e.amount_cents if e.entry_type == LedgerEntryType.REVENUE else -e.amount_cents
                    if running < 0:
                        issues.append(f"Negative running balance ({running} cents) at entry {e.entry_id}")

            rev, exp, bal = self._compute_totals(entries)
            if bal < 0:
                issues.append(f"Negative available balance: {bal} cents")
            return {
                "ok": len(issues) == 0,
                "issues": issues,
                "entry_count": len(entries),
                "total_revenue_cents": rev,
                "total_expense_cents": exp,
                "available_balance_cents": bal,
            }
