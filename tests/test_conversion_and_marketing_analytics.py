"""Tests for conversion funnel analytics, privacy anonymization, and channel effectiveness."""

from __future__ import annotations

import pytest

from avc.intelligence.analytics import (
    ChannelCampaignRecord,
    FunnelEvent,
    FunnelStage,
    aggregate_funnel_metrics,
    anonymize_visitor_id,
    evaluate_marketing_channels,
)


def test_funnel_analytics_distinguishes_all_stages_and_never_fabricates() -> None:
    v1 = anonymize_visitor_id("alice@example.com")
    v2 = anonymize_visitor_id("bob@example.com")
    assert "@" not in v1 and v1 != v2

    with pytest.raises(ValueError, match="raw email or IP"):
        FunnelEvent(venture_id="v1", stage=FunnelStage.VISIT, visitor_hash="user@example.com", is_simulated=False)
    with pytest.raises(ValueError, match="raw email or IP"):
        FunnelEvent(venture_id="v1", stage=FunnelStage.VISIT, visitor_hash="192.168.1.5", is_simulated=False)

    events = [
        FunnelEvent(venture_id="v1", stage=FunnelStage.VISIT, visitor_hash=v1, is_simulated=False),
        FunnelEvent(venture_id="v1", stage=FunnelStage.VISIT, visitor_hash=v1, is_simulated=False),
        FunnelEvent(venture_id="v1", stage=FunnelStage.VISIT, visitor_hash=v2, is_simulated=False),
        FunnelEvent(venture_id="v1", stage=FunnelStage.PAGE_ENGAGEMENT, visitor_hash=v1, is_simulated=False),
        FunnelEvent(venture_id="v1", stage=FunnelStage.CHECKOUT_INITIATED, visitor_hash=v1, is_simulated=False),
        FunnelEvent(venture_id="v1", stage=FunnelStage.PURCHASE_COMPLETED, visitor_hash=v1, amount_cents=1900, is_simulated=False),
        FunnelEvent(venture_id="v1", stage=FunnelStage.REPEAT_PURCHASE, visitor_hash=v1, amount_cents=1900, is_simulated=False),
        # Simulated event must be excluded by default
        FunnelEvent(venture_id="v1", stage=FunnelStage.PURCHASE_COMPLETED, visitor_hash=v2, amount_cents=9900, is_simulated=True),
    ]

    m = aggregate_funnel_metrics("v1", events)
    assert m.impressions is None  # not fabricated!
    assert m.visit_rate is None
    assert m.visits == 3
    assert m.unique_visitors == 2
    assert m.product_page_engagements == 1
    assert m.checkout_initiations == 1
    assert m.completed_purchases == 1
    assert m.repeat_purchases == 1
    assert m.refunds is None
    assert m.is_simulated_excluded == 1
    assert m.purchase_conversion_rate == round(1 / 3, 6)
    assert m.repeat_purchase_rate == 1.0


def test_marketing_channels_reward_conversions_not_content_volume() -> None:
    campaigns = [
        ChannelCampaignRecord(
            campaign_id="spam",
            venture_id="v1",
            channel="ai_blog_spam",
            content_pieces_count=50,
            content_cost_cents=500,
            impressions=1000,
            clicks=5,
            qualified_visits=2,
            conversions=0,
            revenue_cents=0,
            is_simulated=False,
        ),
        ChannelCampaignRecord(
            campaign_id="targeted",
            venture_id="v1",
            channel="hn_launch",
            content_pieces_count=2,
            content_cost_cents=1000,
            impressions=800,
            clicks=80,
            qualified_visits=60,
            conversions=3,
            revenue_cents=8700,
            is_simulated=False,
        ),
        ChannelCampaignRecord(
            campaign_id="sim_only",
            venture_id="v1",
            channel="dry_run_channel",
            content_pieces_count=1,
            conversions=99,
            revenue_cents=999999,
            is_simulated=True,
        ),
    ]

    ranked = evaluate_marketing_channels(campaigns)
    assert [c.channel for c in ranked] == ["hn_launch", "ai_blog_spam"]
    assert ranked[0].roas == 8.7
    assert ranked[0].cac_cents == round(1000 / 3, 2)
    assert ranked[0].volume_without_results_warning is False
    assert ranked[1].volume_without_results_warning is True
