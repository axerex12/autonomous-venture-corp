"""Automated marketing, launch kit, SEO guide, and buyer-radar helpers."""

from avc.marketing.buyer_radar import BuyerMatch, extract_commercial_signals, find_buyer_matches
from avc.marketing.channel_strategy import (
    ChannelStrategyEntry,
    attribution_url,
    build_channel_strategy,
    channel_performance,
    marketing_status_for,
    record_channel_publication,
    strategy_from_metadata,
    strategy_to_metadata,
)
from avc.marketing.launch_kits import build_launch_kit
from avc.marketing.seo_content import (
    build_technical_tutorial_markdown,
    deploy_seo_guides,
    ping_indexnow,
)

__all__ = [
    "BuyerMatch",
    "ChannelStrategyEntry",
    "attribution_url",
    "build_channel_strategy",
    "build_launch_kit",
    "build_technical_tutorial_markdown",
    "channel_performance",
    "deploy_seo_guides",
    "extract_commercial_signals",
    "find_buyer_matches",
    "marketing_status_for",
    "ping_indexnow",
    "record_channel_publication",
    "strategy_from_metadata",
    "strategy_to_metadata",
]
