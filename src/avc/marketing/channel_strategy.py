"""Per-venture channel strategy with honest publication/attribution state.

Batch 6 §12.4: for each venture record where its buyer already searches,
why the channel is relevant, the intended message and CTA, and actual
attribution/conversion. Generated marketing (launch kit, SEO guide, promo
draft) is NOT a published campaign, and a published campaign is not proof
a channel works — only measured qualified traffic, leads, checkout starts,
purchases and revenue (Batch 0 funnel events) verify performance. A Muse
channel assessment is a research signal, never proof.
"""

from __future__ import annotations

import re
from typing import Any, Iterable, Optional
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from pydantic import BaseModel, Field

from avc.contracts import FunnelEvent, FunnelStage
from avc.models import utc_now


def _slug(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (value or "").lower()).strip("-")[:48].rstrip("-") or "channel"


def attribution_url(landing_url: str, *, channel: str, venture_id: str = "") -> str:
    """Landing URL tagged so funnel events can be attributed to the channel."""
    if not landing_url:
        return ""
    parts = urlsplit(landing_url)
    query = dict(parse_qsl(parts.query, keep_blank_values=True))
    query.setdefault("utm_source", _slug(channel))
    query.setdefault("utm_medium", "avc_channel_strategy")
    if venture_id:
        query["utm_campaign"] = venture_id
    return urlunsplit(parts._replace(query=urlencode(query)))


class ChannelStrategyEntry(BaseModel):
    channel: str
    where_buyer_searches: str = ""
    why_relevant: str = ""
    intended_message: str = ""
    intended_cta: str = ""
    landing_url: str = ""
    attribution_key: str = ""  # utm_source value funnel events carry as channel
    # avc_spec | avc_generated | muse_research_signal | owner
    origin: str = "avc_spec"
    evidence_refs: list[str] = Field(default_factory=list)
    # planned -> generated -> published -> (performance verified separately).
    # generated/published never imply the channel works.
    status: str = "planned"  # planned|generated|published
    generated_assets: list[str] = Field(default_factory=list)
    published_url: str = ""
    published_at: Optional[str] = None
    # Actual measured attribution; None = unknown (no capture), never zero-filled proof.
    qualified_visits: Optional[int] = None
    leads: Optional[int] = None
    checkout_starts: Optional[int] = None
    purchases: Optional[int] = None
    refunds: Optional[int] = None
    refunded_cents: Optional[int] = None
    revenue_cents: Optional[int] = None  # NET of refunds
    performance_status: str = "unverified"  # unverified|measured_no_conversion|verified_converting
    notes: str = ""

    def model_post_init(self, __context: Any) -> None:
        if not self.attribution_key:
            self.attribution_key = _slug(self.channel)


def _entry(venture_id: str = "", **kwargs: Any) -> ChannelStrategyEntry:
    entry = ChannelStrategyEntry(**kwargs)
    if entry.landing_url:
        entry.landing_url = attribution_url(
            entry.landing_url, channel=entry.channel, venture_id=venture_id)
    return entry


_STATUS_RANK = {"planned": 0, "generated": 1, "published": 2}


def marketing_status_for(entries: list[ChannelStrategyEntry]) -> str:
    """Published-aware marketing status: generated material alone is never
    a published campaign; a published entry is still unverified conversion."""
    if any(e.status == "published" and e.published_url for e in entries):
        return "published_unverified_conversion"
    return "generated_not_published"


def build_channel_strategy(
    *,
    venture_id: str,
    title: str,
    thesis: str,
    landing_url: str,
    checkout_url: str = "",
    buyer: str = "",
    distribution_channel: str = "",
    keywords: Optional[list[str]] = None,
    launch_kit_channels: Optional[Iterable[str]] = None,
    promo_summary: Optional[dict[str, Any]] = None,
    seo_guide_paths: Optional[list[str]] = None,
    muse_channel_signals: Optional[list[dict[str, Any]]] = None,
) -> list[ChannelStrategyEntry]:
    """Deterministic strategy from what AVC actually knows at publish time.

    Unknown buyer search behaviour stays explicitly unknown; nothing here
    claims distribution succeeded.
    """
    entries: list[ChannelStrategyEntry] = []

    def add(entry: ChannelStrategyEntry) -> None:
        # Duplicate channel keys merge (planned -> generated -> published):
        # status only ever advances, published URL/time are preserved, and
        # assets/evidence union — a later planned/generated duplicate can
        # never erase a published campaign, nor vice versa.
        key = entry.attribution_key
        existing = next((e for e in entries if e.attribution_key == key), None)
        if existing is None:
            entries.append(entry)
            return
        if _STATUS_RANK.get(entry.status, 0) > _STATUS_RANK.get(existing.status, 0):
            existing.status = entry.status
            existing.notes = entry.notes or existing.notes
        if entry.published_url and not existing.published_url:
            existing.published_url = entry.published_url
            existing.published_at = entry.published_at
            existing.status = "published"
        for asset in entry.generated_assets:
            if asset not in existing.generated_assets:
                existing.generated_assets.append(asset)
        for ref in entry.evidence_refs:
            if ref not in existing.evidence_refs:
                existing.evidence_refs.append(ref)
        for field in ("where_buyer_searches", "why_relevant",
                      "intended_message", "intended_cta", "landing_url"):
            if not getattr(existing, field) and getattr(entry, field):
                setattr(existing, field, getattr(entry, field))

    buyer_text = (buyer or "").strip()
    channel_text = (distribution_channel or "").strip()
    if channel_text:
        add(_entry(venture_id=venture_id,
            channel=channel_text,
            where_buyer_searches=channel_text,
            why_relevant=(f"Spec-identified channel for {buyer_text or 'the target buyer'}; "
                          "unverified until measured traffic/conversion exists."),
            intended_message=thesis,
            intended_cta=f"Try the demo, then buy: {checkout_url or landing_url}",
            landing_url=landing_url, origin="avc_spec",
            status="planned",
            notes="Planned from ProductSpec distribution_channel; not yet published.",
        ))
    else:
        add(_entry(venture_id=venture_id,
            channel="unknown",
            where_buyer_searches="",
            why_relevant="",
            intended_message=thesis,
            intended_cta=f"Try the demo, then buy: {checkout_url or landing_url}",
            landing_url=landing_url, origin="avc_spec", status="planned",
            notes="Buyer search channel unknown in spec; do not claim distribution. "
                  "Identify where the buyer searches before publishing.",
        ))

    for name in launch_kit_channels or ("product_hunt", "hacker_news", "reddit"):
        add(_entry(venture_id=venture_id,
            channel=name,
            where_buyer_searches=f"{name.replace('_', ' ')} launch/community feeds",
            why_relevant="Launch-kit asset generated for this channel; relevance "
                         "to the buyer is unproven until measured.",
            intended_message=f"{title}: {thesis}",
            intended_cta=f"Try the free demo: {landing_url}",
            landing_url=landing_url, origin="avc_generated", status="generated",
            generated_assets=["launch_kit.json"],
            notes="Generated marketing material only — not a published campaign.",
        ))

    for path in seo_guide_paths or []:
        add(_entry(venture_id=venture_id,
            channel="seo_guides",
            where_buyer_searches="Search engines (guide pages)",
            why_relevant="SEO guide generated/deployed with the landing page; "
                         "indexing and traffic are unmeasured.",
            intended_message=f"{title} guide: {thesis}",
            intended_cta=f"Read the guide, try the demo: {landing_url}",
            landing_url=landing_url, origin="avc_generated", status="generated",
            generated_assets=[str(p) for p in (seo_guide_paths or [])],
            notes="Generated/deployed asset — not proof of search distribution.",
        ))
        break

    # Promo posts: published only on a real published status + URL.
    for platform, info in (promo_summary or {}).items():
        if not isinstance(info, dict) or platform in ("errors", "promo_short"):
            continue
        status = str(info.get("status") or "")
        if not status:
            continue
        url = str(info.get("url") or info.get("uri") or "")
        published = status == "published" and url.startswith("http") \
            and "dry-run" not in url and not info.get("dry_run")
        add(_entry(venture_id=venture_id,
            channel=str(platform),
            where_buyer_searches=f"{platform} readers",
            why_relevant="Promo post for this venture; performance unmeasured.",
            intended_message=f"{title}: {thesis}",
            intended_cta=f"Try the demo: {landing_url}",
            landing_url=landing_url, origin="avc_generated",
            status="published" if published else "generated",
            generated_assets=[] if published else [f"promo:{platform}:{status or 'unknown'}"],
            published_url=url if published else "",
            published_at=utc_now().isoformat() if published else None,
            notes=("Published campaign; conversion still unverified."
                   if published else
                   "Promo material generated/dry-run only — not published."),
        ))

    # Muse research signals: promising channels to test, never proof.
    for signal in muse_channel_signals or []:
        if not isinstance(signal, dict):
            continue
        channel = str(signal.get("channel") or "").strip()
        if not channel:
            continue
        add(_entry(venture_id=venture_id,
            channel=channel,
            where_buyer_searches=str(signal.get("where_buyer_searches") or channel),
            why_relevant=str(signal.get("why_relevant") or
                             "Muse research signal; AVC must verify via traffic/conversion."),
            intended_message=str(signal.get("intended_message") or thesis),
            intended_cta=str(signal.get("intended_cta") or
                             f"Try the demo: {landing_url}"),
            landing_url=landing_url, origin="muse_research_signal",
            evidence_refs=[str(r) for r in (signal.get("evidence_refs") or [])],
            status="planned",
            notes="Muse channel signal is research, not proof the channel works.",
        ))
    return entries


def record_channel_publication(
    entries: list[ChannelStrategyEntry], *, channel: str, published_url: str,
    published_at: Optional[str] = None,
) -> ChannelStrategyEntry:
    """Generated/planned -> published. Requires a real URL; dry-run URLs
    and generated assets can never be recorded as published."""
    url = (published_url or "").strip()
    if not url.startswith("http") or "dry-run" in url:
        raise ValueError("A published campaign needs a real published URL; "
                         "generated/dry-run material is not publication.")
    key = _slug(channel)
    for entry in entries:
        if entry.attribution_key == key or _slug(entry.channel) == key:
            entry.status = "published"
            entry.published_url = url
            entry.published_at = published_at or utc_now().isoformat()
            entry.notes = "Published campaign; conversion still unverified."
            return entry
    raise ValueError(f"No channel strategy entry for {channel!r}")


def channel_performance(
    entries: list[ChannelStrategyEntry],
    events: Iterable[FunnelEvent],
    *,
    venture_id: str = "",
) -> list[ChannelStrategyEntry]:
    """Connect published message -> qualified traffic -> leads -> checkout
    starts -> purchases -> revenue, per channel, from funnel events.

    Events carry the channel in ``channel`` (utm_source). Simulated events
    never verify a channel. No events = attribution unknown (None), not
    zero proof of failure; measured events without purchases is
    measured_no_conversion; purchases+revenue is verified_converting.
    """
    by_channel: dict[str, list[FunnelEvent]] = {}
    for event in events:
        if event.is_simulated:
            continue
        if venture_id and event.venture_id not in (None, venture_id):
            continue
        if event.channel:
            by_channel.setdefault(_slug(event.channel), []).append(event)
    for entry in entries:
        channel_events = by_channel.get(entry.attribution_key, [])
        if not channel_events:
            entry.qualified_visits = entry.leads = None
            entry.checkout_starts = entry.purchases = entry.revenue_cents = None
            entry.refunds = entry.refunded_cents = None
            entry.performance_status = "unverified"
            continue

        def visitors(stage: FunnelStage) -> int:
            hashes = {e.visitor_hash for e in channel_events
                      if e.stage == stage and e.visitor_hash}
            return len(hashes) if hashes else sum(
                1 for e in channel_events if e.stage == stage)

        entry.qualified_visits = visitors(FunnelStage.QUALIFIED_VISIT)
        entry.leads = visitors(FunnelStage.SIGNUP_OR_LEAD)
        entry.checkout_starts = visitors(FunnelStage.CHECKOUT_STARTED)
        entry.purchases = visitors(FunnelStage.PURCHASE)
        entry.refunds = sum(1 for e in channel_events
                            if e.stage == FunnelStage.REFUND)
        _money = [e for e in channel_events
                  if e.stage in (FunnelStage.PURCHASE, FunnelStage.REFUND)]
        if any(e.amount_cents is None for e in _money):
            entry.refunded_cents = None
            entry.revenue_cents = None  # unknown amount: net revenue unknown
        else:
            entry.refunded_cents = sum(
                int(e.amount_cents) for e in channel_events
                if e.stage == FunnelStage.REFUND and e.amount_cents is not None)
            entry.revenue_cents = sum(
                int(e.amount_cents) for e in channel_events
                if e.stage == FunnelStage.PURCHASE
                and e.amount_cents is not None) - entry.refunded_cents
        # Fully refunded (net <= 0) is not verified converting.
        entry.performance_status = (
            "verified_converting"
            if entry.purchases and entry.revenue_cents is not None
            and entry.revenue_cents > 0
            else "measured_no_conversion")
    return entries


def strategy_to_metadata(entries: list[ChannelStrategyEntry]) -> list[dict[str, Any]]:
    return [e.model_dump(mode="json") for e in entries]


def strategy_from_metadata(raw: Any) -> list[ChannelStrategyEntry]:
    if not isinstance(raw, list):
        return []
    out: list[ChannelStrategyEntry] = []
    for item in raw:
        if isinstance(item, dict):
            try:
                out.append(ChannelStrategyEntry.model_validate(item))
            except Exception:
                continue
    return out
