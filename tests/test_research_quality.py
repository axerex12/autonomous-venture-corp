"""Tests for research quality scoring, commercial intent tiering, and cross-domain dedup."""

from __future__ import annotations

from datetime import timedelta

from avc.intelligence.source_quality import (
    CommercialIntentTier,
    SourceReliabilityProfile,
    classify_commercial_intent,
    deduplicate_signals_across_domains,
    evaluate_research_digest,
    recency_weight,
    update_source_reliability,
)
from avc.models import utc_now
from avc.research import LiveMarketDigest, MarketSignalItem


def test_commercial_intent_separates_tiers_and_ignores_social_hype() -> None:
    t_wtp, s1 = classify_commercial_intent(
        "Would pay $29/mo for an automated Stripe invoice reconciler",
        "My accountant wastes hours every Friday.",
    )
    t_search, s2 = classify_commercial_intent(
        "Looking for a tool to export Obsidian notes to clean PDFs",
        "Anyone know a good CLI alternative to Pandoc?",
    )
    t_feat, s3 = classify_commercial_intent(
        "Feature request: please add CSV export to settings",
        "Would be nice if this existed.",
    )
    t_prob, s4 = classify_commercial_intent(
        "Struggling with manual workaround for weekly VAT reports",
        "It takes hours and breaks often.",
    )
    t_hype, s5 = classify_commercial_intent(
        "Show HN: Check out my weekend AI dashboard!",
        "Got 500 upvotes and 200 comments on Hacker News.",
    )

    assert t_wtp == CommercialIntentTier.WILLINGNESS_TO_PAY and s1 is False
    assert t_search == CommercialIntentTier.ACTIVE_SOLUTION_SEARCH and s2 is False
    assert t_feat == CommercialIntentTier.FEATURE_REQUEST and s3 is False
    assert t_prob == CommercialIntentTier.PROBLEM_DISCUSSION and s4 is False
    assert t_hype == CommercialIntentTier.NONE and s5 is True


def test_cross_domain_deduplication_and_recency_decay() -> None:
    now = utc_now()
    assert recency_weight(now, now=now) > recency_weight(now - timedelta(days=120), now=now)
    assert recency_weight(None, now=now) == 0.5

    s1 = MarketSignalItem(
        source="pain_search",
        source_id="hn-1",
        title="Looking for a freelance invoice reminder tool",
        summary="Anyone know a simple overdue invoice reminder tool for solo freelancers?",
        url="https://news.ycombinator.com/item?id=1",
        author="alice",
        score=500,
    )
    s2 = MarketSignalItem(
        source="reddit",
        source_id="red-1",
        title="Looking for a freelance invoice reminder tool",
        summary="Anyone know a simple overdue invoice reminder tool for solo freelancers?",
        url="https://reddit.com/r/freelance/comments/abc",
        author="bob",
        score=10,
    )
    s3 = MarketSignalItem(
        source="github",
        source_id="gh-1",
        title="Would pay for a Kubernetes YAML drift checker",
        summary="We are willing to pay for a lightweight CLI drift checker.",
        url="https://github.com/org/repo/issues/12",
        author="carol",
    )

    unique, dup_map = deduplicate_signals_across_domains([s1, s2, s3])
    assert [u.source_id for u in unique] == ["hn-1", "gh-1"]
    assert dup_map == {"red-1": "hn-1"}

    digest = LiveMarketDigest(items=[s1, s2, s3])
    report = evaluate_research_digest(digest, now=now)
    assert report.total_signals == 3
    assert report.unique_signals == 2
    assert report.duplicate_count == 1
    assert report.willingness_to_pay_count == 1
    assert report.active_search_count == 1


def test_source_reliability_updates_with_verified_and_rejected_quotes() -> None:
    profiles: dict[str, SourceReliabilityProfile] = {}
    p1 = update_source_reliability(profiles, source="pain_search", domain="news.ycombinator.com", verified=True, commercial_hit=True)
    assert p1.reliability_score > 0.5
    p2 = update_source_reliability(profiles, source="pain_search", domain="news.ycombinator.com", verified=False)
    assert p2.reliability_score == 0.5
    assert p2.signals_seen == 2
