"""Privacy-preserving conversion funnel analytics and outcome-driven marketing evaluation."""

from __future__ import annotations

import hashlib
import re
from datetime import datetime
from enum import Enum
from typing import Dict, List, Optional, Sequence

from pydantic import BaseModel, Field, field_validator

from avc.models import utc_now

_EMAIL_RE = re.compile(r"[^\s@]+@[^\s@]+\.[^\s@]+")
_IPV4_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")


def anonymize_visitor_id(raw_id: str, *, salt: str = "avc-privacy-v1") -> str:
    """One-way SHA-256 hash of visitor identifiers; never stores raw PII."""
    digest = hashlib.sha256(f"{salt}:{raw_id}".encode("utf-8")).hexdigest()
    return digest[:24]


class FunnelStage(str, Enum):
    IMPRESSION = "impression"
    VISIT = "visit"
    PAGE_ENGAGEMENT = "page_engagement"
    CHECKOUT_INITIATED = "checkout_initiated"
    PURCHASE_COMPLETED = "purchase_completed"
    REFUND = "refund"
    REPEAT_PURCHASE = "repeat_purchase"


class FunnelEvent(BaseModel):
    venture_id: str
    stage: FunnelStage
    visitor_hash: str = ""
    channel: str = "organic"
    amount_cents: int = Field(default=0, ge=0)
    is_simulated: bool = True
    occurred_at: datetime = Field(default_factory=utc_now)

    @field_validator("visitor_hash")
    @classmethod
    def _reject_raw_pii(cls, v: str) -> str:
        text = (v or "").strip()
        if not text:
            return ""
        if _EMAIL_RE.search(text) or _IPV4_RE.search(text):
            raise ValueError("visitor_hash must be anonymized; raw email or IP address rejected.")
        return text


class FunnelMetrics(BaseModel):
    venture_id: str
    impressions: Optional[int] = None
    visits: Optional[int] = None
    unique_visitors: Optional[int] = None
    product_page_engagements: Optional[int] = None
    checkout_initiations: Optional[int] = None
    completed_purchases: Optional[int] = None
    refunds: Optional[int] = None
    repeat_purchases: Optional[int] = None

    visit_rate: Optional[float] = None
    engagement_rate: Optional[float] = None
    checkout_rate: Optional[float] = None
    purchase_conversion_rate: Optional[float] = None
    refund_rate: Optional[float] = None
    repeat_purchase_rate: Optional[float] = None
    is_simulated_excluded: int = 0


def _ratio(num: Optional[int], den: Optional[int]) -> Optional[float]:
    if num is None or den is None or den <= 0:
        return None
    return round(num / den, 6)


def aggregate_funnel_metrics(
    venture_id: str,
    events: Sequence[FunnelEvent],
    *,
    include_simulated: bool = False,
) -> FunnelMetrics:
    """Aggregate real funnel stages without ever fabricating missing upstream counts."""
    matching = [e for e in events if e.venture_id == venture_id]
    excluded = 0
    if not include_simulated:
        filtered = [e for e in matching if not e.is_simulated]
        excluded = len(matching) - len(filtered)
        matching = filtered

    counts: Dict[FunnelStage, int] = {}
    unique_visit_hashes: set[str] = set()
    for ev in matching:
        counts[ev.stage] = counts.get(ev.stage, 0) + 1
        if ev.stage == FunnelStage.VISIT and ev.visitor_hash:
            unique_visit_hashes.add(ev.visitor_hash)

    impressions = counts.get(FunnelStage.IMPRESSION)
    visits = counts.get(FunnelStage.VISIT)
    unique_visitors = len(unique_visit_hashes) if unique_visit_hashes else None
    engagements = counts.get(FunnelStage.PAGE_ENGAGEMENT)
    checkouts = counts.get(FunnelStage.CHECKOUT_INITIATED)
    purchases = counts.get(FunnelStage.PURCHASE_COMPLETED)
    refunds = counts.get(FunnelStage.REFUND)
    repeats = counts.get(FunnelStage.REPEAT_PURCHASE)

    return FunnelMetrics(
        venture_id=venture_id,
        impressions=impressions,
        visits=visits,
        unique_visitors=unique_visitors,
        product_page_engagements=engagements,
        checkout_initiations=checkouts,
        completed_purchases=purchases,
        refunds=refunds,
        repeat_purchases=repeats,
        visit_rate=_ratio(visits, impressions),
        engagement_rate=_ratio(engagements, visits),
        checkout_rate=_ratio(checkouts, visits),
        purchase_conversion_rate=_ratio(purchases, visits),
        refund_rate=_ratio(refunds, purchases),
        repeat_purchase_rate=_ratio(repeats, purchases),
        is_simulated_excluded=excluded,
    )


class ChannelCampaignRecord(BaseModel):
    campaign_id: str
    venture_id: str
    channel: str
    content_pieces_count: int = Field(default=1, ge=0)
    content_cost_cents: int = Field(default=0, ge=0)
    impressions: Optional[int] = Field(default=None, ge=0)
    clicks: Optional[int] = Field(default=None, ge=0)
    qualified_visits: Optional[int] = Field(default=None, ge=0)
    conversions: int = Field(default=0, ge=0)
    revenue_cents: int = Field(default=0, ge=0)
    is_simulated: bool = True


class ChannelPerformance(BaseModel):
    channel: str
    campaigns_count: int
    content_pieces_count: int
    total_cost_cents: int
    impressions: Optional[int] = None
    clicks: Optional[int] = None
    qualified_visits: Optional[int] = None
    conversions: int
    revenue_cents: int
    ctr: Optional[float] = None
    cac_cents: Optional[float] = None
    roas: Optional[float] = None
    net_profit_cents: int
    effectiveness_score: float
    volume_without_results_warning: bool = False


def evaluate_marketing_channels(
    campaigns: Sequence[ChannelCampaignRecord],
    *,
    include_simulated: bool = False,
) -> List[ChannelPerformance]:
    """Rank marketing channels by commercial results (conversions, net profit, ROAS), not content volume."""
    scoped = list(campaigns) if include_simulated else [c for c in campaigns if not c.is_simulated]
    by_channel: Dict[str, List[ChannelCampaignRecord]] = {}
    for camp in scoped:
        by_channel.setdefault(camp.channel or "unknown", []).append(camp)

    out: List[ChannelPerformance] = []
    for ch, items in by_channel.items():
        pieces = sum(c.content_pieces_count for c in items)
        cost = sum(c.content_cost_cents for c in items)
        convs = sum(c.conversions for c in items)
        rev = sum(c.revenue_cents for c in items)
        net_profit = rev - cost

        imp_vals = [c.impressions for c in items if c.impressions is not None]
        clk_vals = [c.clicks for c in items if c.clicks is not None]
        qvis_vals = [c.qualified_visits for c in items if c.qualified_visits is not None]

        impr = sum(imp_vals) if imp_vals else None
        clks = sum(clk_vals) if clk_vals else None
        qvis = sum(qvis_vals) if qvis_vals else None

        ctr = _ratio(clks, impr)
        cac = round(cost / convs, 2) if convs > 0 else None
        roas = round(rev / cost, 4) if cost > 0 else None

        # Score rewards verified conversions, net revenue, and qualified traffic — never content volume.
        eff_score = round(
            (convs * 10.0) + (net_profit / 100.0) + ((qvis or 0) * 0.1),
            4,
        )
        vol_warn = pieces >= 3 and convs == 0

        out.append(
            ChannelPerformance(
                channel=ch,
                campaigns_count=len(items),
                content_pieces_count=pieces,
                total_cost_cents=cost,
                impressions=impr,
                clicks=clks,
                qualified_visits=qvis,
                conversions=convs,
                revenue_cents=rev,
                ctr=ctr,
                cac_cents=cac,
                roas=roas,
                net_profit_cents=net_profit,
                effectiveness_score=eff_score,
                volume_without_results_warning=vol_warn,
            )
        )

    out.sort(key=lambda c: c.effectiveness_score, reverse=True)
    return out
