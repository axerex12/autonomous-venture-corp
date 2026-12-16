"""Persistent venture lifecycle outcome tracking with strict real-vs-simulated isolation."""

from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from pydantic import BaseModel, Field

from avc.models import LedgerEntry, LedgerEntryType, VentureRecord, VentureStatus, utc_now


class VentureOutcomeRecord(BaseModel):
    """End-to-end commercial & operational record for a single venture lifecycle."""

    venture_id: str
    title: str
    venture_type: str
    problem_category: str = "general"
    target_customer: str = ""
    # Fail-closed default: every observation is simulated unless explicitly verified live.
    is_simulated: bool = True

    # Research & predictions
    research_sources: List[str] = Field(default_factory=list)
    evidence_quality_score: float = Field(default=0.0, ge=0.0, le=1.0)
    demand_signals_count: int = Field(default=0, ge=0)
    competitors_verified_count: int = Field(default=0, ge=0)
    predicted_demand_score: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    predicted_viability_score: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    predicted_conversion_rate: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    predicted_revenue_cents: Optional[int] = Field(default=None, ge=0)
    estimated_build_cost_cents: Optional[int] = Field(default=None, ge=0)
    estimated_build_minutes: Optional[float] = Field(default=None, ge=0.0)

    # Product & build
    price_cents: int = Field(default=0, ge=0)
    spec_summary: str = ""
    build_duration_minutes: Optional[float] = Field(default=None, ge=0.0)
    build_cost_cents: int = Field(default=0, ge=0)
    qa_passes: int = Field(default=0, ge=0)
    qa_failures: int = Field(default=0, ge=0)
    qa_score: Optional[int] = Field(default=None, ge=0, le=100)
    published_live: bool = False

    # Marketing & commercial outcomes
    marketing_channels: List[str] = Field(default_factory=list)
    impressions: Optional[int] = Field(default=None, ge=0)
    visits: Optional[int] = Field(default=None, ge=0)
    unique_visitors: Optional[int] = Field(default=None, ge=0)
    checkout_starts: Optional[int] = Field(default=None, ge=0)
    sales_count: int = Field(default=0, ge=0)
    refunds_count: int = Field(default=0, ge=0)
    repeat_purchases_count: int = Field(default=0, ge=0)
    revenue_cents: int = Field(default=0, ge=0)
    expenses_cents: int = Field(default=0, ge=0)

    recorded_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)

    @property
    def profit_cents(self) -> int:
        return self.revenue_cents - self.expenses_cents

    @property
    def conversion_rate(self) -> Optional[float]:
        if self.visits is None or self.visits <= 0:
            return None
        return round(self.sales_count / self.visits, 6)

    @property
    def refund_rate(self) -> Optional[float]:
        if self.sales_count <= 0:
            return None
        return round(self.refunds_count / self.sales_count, 6)

    @property
    def roi(self) -> Optional[float]:
        if self.expenses_cents <= 0:
            return None
        return round(self.profit_cents / self.expenses_cents, 6)

    @property
    def is_commercially_viable(self) -> bool:
        return (
            not self.is_simulated
            and self.published_live
            and self.revenue_cents > 0
            and self.profit_cents >= 0
        )


def _atomic_write_json(path: Path, payload: List[Dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, indent=2) + "\n"
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=".tmp_", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(tmp_name, path)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise


class OutcomeStore:
    """Atomic persistence for VentureOutcomeRecord items with strict real/simulated separation."""

    FILENAME = "venture_outcomes.json"

    def __init__(self, state_dir: Path) -> None:
        self.state_dir = Path(state_dir)
        self.path = self.state_dir / self.FILENAME

    def load_all(self) -> List[VentureOutcomeRecord]:
        if not self.path.exists():
            return []
        raw = self.path.read_text(encoding="utf-8").strip()
        if not raw:
            return []
        items = json.loads(raw)
        return [VentureOutcomeRecord.model_validate(item) for item in items]

    def load_real_outcomes(self) -> List[VentureOutcomeRecord]:
        """Return ONLY verified real-world commercial outcomes (never simulated/dry-run)."""
        return [r for r in self.load_all() if not r.is_simulated]

    def load_simulated_outcomes(self) -> List[VentureOutcomeRecord]:
        """Return ONLY simulated/dry-run outcomes."""
        return [r for r in self.load_all() if r.is_simulated]

    def save_all(self, records: Sequence[VentureOutcomeRecord]) -> None:
        payload = [r.model_dump(mode="json") for r in records]
        _atomic_write_json(self.path, payload)

    def upsert(self, record: VentureOutcomeRecord) -> None:
        records = self.load_all()
        updated = False
        now = utc_now()
        record_copy = record.model_copy(update={"updated_at": now})
        for idx, existing in enumerate(records):
            if existing.venture_id == record.venture_id:
                record_copy = record_copy.model_copy(update={"recorded_at": existing.recorded_at})
                records[idx] = record_copy
                updated = True
                break
        if not updated:
            records.append(record_copy)
        self.save_all(records)

    @staticmethod
    def record_from_venture(
        venture: VentureRecord,
        *,
        ledger: Sequence[LedgerEntry] = (),
        dry_run: bool = True,
        prediction: Any = None,
        actual: Any = None,
    ) -> VentureOutcomeRecord:
        """Build a VentureOutcomeRecord snapshot from a VentureRecord and matching ledger entries."""
        meta = venture.metadata if isinstance(venture.metadata, dict) else {}
        has_dry_url = "dry-run" in (venture.published_url or "").lower() or "dry-run" in (
            venture.demo_url or ""
        ).lower()
        is_sim = bool(dry_run or venture.dry_run or has_dry_url)

        evidence = meta.get("demand_evidence")
        verified = evidence.get("verified") if isinstance(evidence, dict) else {}
        pain_quotes = verified.get("pain_quotes") if isinstance(verified, dict) else []
        competitors = verified.get("competitors") if isinstance(verified, dict) else []

        sources: List[str] = []
        if isinstance(pain_quotes, list):
            sources = sorted({str(q.get("source") or "") for q in pain_quotes if isinstance(q, dict) and q.get("source")})

        # Only include non-simulated ledger revenue/expenses for live ventures; simulated ventures read venture fields.
        matching_entries = [e for e in ledger if e.venture_id == venture.venture_id]
        if is_sim:
            rev_cents = int(venture.revenue_cents or 0)
            exp_cents = sum(
                e.amount_cents for e in matching_entries if e.entry_type == LedgerEntryType.EXPENSE
            )
        else:
            ledger_rev = sum(
                e.amount_cents for e in matching_entries if e.entry_type == LedgerEntryType.REVENUE and not e.simulated
            )
            ledger_exp = sum(
                e.amount_cents for e in matching_entries if e.entry_type == LedgerEntryType.EXPENSE and not e.simulated
            )
            rev_cents = max(int(venture.revenue_cents or 0), ledger_rev)
            exp_cents = ledger_exp

        qa_passes = 1 if (venture.qa_score is not None and venture.qa_score >= 70 and venture.status != VentureStatus.QA_REJECTED) else 0
        qa_failures = 1 if venture.status == VentureStatus.QA_REJECTED else 0
        published_live = (not is_sim) and (venture.status == VentureStatus.PUBLISHED)

        # Batch 7 metadata-mismatch fix: traction writes visits_30d (Batch 6),
        # not the never-written meta["visits"]; derived actuals win when known.
        traction_raw = meta.get("traction")
        traction = traction_raw if isinstance(traction_raw, dict) else {}
        raw_visits = traction.get("visits_30d", meta.get("visits"))
        visits = int(raw_visits) if isinstance(raw_visits, int) and raw_visits >= 0 else None
        raw_sales = meta.get("sales_count")
        sales_count = int(raw_sales) if isinstance(raw_sales, int) and raw_sales >= 0 else 0
        if actual is not None:
            if actual.traffic is not None:
                visits = int(actual.traffic)
            if actual.purchases is not None:
                sales_count = int(actual.purchases)

        return VentureOutcomeRecord(
            venture_id=venture.venture_id,
            title=venture.title,
            venture_type=venture.venture_type.value,
            problem_category=str(meta.get("problem_category") or "general"),
            target_customer=str(meta.get("target_customer") or ""),
            is_simulated=is_sim,
            research_sources=sources,
            demand_signals_count=len(pain_quotes) if isinstance(pain_quotes, list) else 0,
            competitors_verified_count=len(competitors) if isinstance(competitors, list) else 0,
            # Batch 7: predicted_* copied ONLY from the stored pre-build
            # prediction (never reconstructed from results); absent = None,
            # so the record can never become a calibration training pair.
            predicted_demand_score=None,
            predicted_viability_score=(
                prediction.predicted_viability if prediction is not None else None),
            predicted_conversion_rate=(
                prediction.expected_conversion_rate if prediction is not None else None),
            predicted_revenue_cents=(
                int(prediction.expected_revenue_cents_30d)
                if prediction is not None
                and prediction.expected_revenue_cents_30d is not None else None),
            estimated_build_cost_cents=(
                prediction.expected_cost_cents if prediction is not None else None),
            estimated_build_minutes=(
                prediction.expected_build_hours * 60.0
                if prediction is not None
                and prediction.expected_build_hours is not None else None),
            price_cents=int(venture.price_cents or 0),
            spec_summary=venture.thesis[:300],
            qa_passes=qa_passes,
            qa_failures=qa_failures,
            qa_score=venture.qa_score,
            published_live=published_live,
            visits=visits,
            checkout_starts=(int(actual.checkout_starts)
                             if actual is not None
                             and actual.checkout_starts is not None else None),
            sales_count=sales_count,
            refunds_count=(int(actual.refunds_count)
                           if actual is not None
                           and actual.refunds_count is not None else 0),
            revenue_cents=rev_cents,
            expenses_cents=exp_cents,
        )
