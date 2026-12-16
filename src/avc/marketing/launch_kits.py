"""Deterministic multi-channel launch-kit generator for ready-to-paste distribution.

Batch 6: a generated launch kit is marketing material, not a published
campaign and not proof of distribution. The payload says so explicitly and
carries the per-channel strategy + attribution URLs.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from avc.agents import GrowthKit, ProductSpec
from avc.marketing.channel_strategy import build_channel_strategy, strategy_to_metadata


def _slugify(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", (value or "").lower()).strip("-")
    return slug or "product"


def _clip(text: str, limit: int) -> str:
    cleaned = " ".join((text or "").split())
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: max(1, limit - 1)].rstrip(" ,;:-") + "…"


def build_launch_kit(
    output_dir: Path,
    *,
    title: str,
    thesis: str,
    checkout_url: str,
    landing_url: str,
    growth_kit: GrowthKit | None = None,
    spec: ProductSpec | None = None,
    demo_limits: list[str] | None = None,
    venture_id: str = "",
) -> Path:
    """Build and write ``launch_kit.json`` for Product Hunt, Show HN, Reddit, and outreach."""
    output_dir.mkdir(parents=True, exist_ok=True)
    slug = _slugify(title)
    tagline_src = growth_kit.seo_title if growth_kit and growth_kit.seo_title else title
    headline_src = growth_kit.seo_title if growth_kit and growth_kit.seo_title else thesis
    keywords = list(growth_kit.keywords[:4]) if growth_kit and growth_kit.keywords else ["developer-tools", "productivity"]
    capabilities = list(spec.promised_capabilities[:5]) if spec and spec.promised_capabilities else []
    limits = list(demo_limits or (spec.demo_limits if spec else []) or [])
    demo_url = f"{landing_url.rstrip('/')}/demo/" if landing_url else ""

    cap_bullets = "\n".join(f"- {c}" for c in capabilities) if capabilities else f"- {thesis}"
    limit_note = "; ".join(limits[:3]) if limits else "Sample dataset and capped exports in the free browser demo."

    strategy = build_channel_strategy(
        venture_id=venture_id, title=title, thesis=thesis,
        landing_url=landing_url, checkout_url=checkout_url,
        buyer=(spec.buyer or spec.target_audience) if spec else "",
        distribution_channel=spec.distribution_channel if spec else "",
        keywords=keywords,
    )
    payload: dict[str, Any] = {
        "status": "generated_not_published",
        "distribution_claim": "none: generated material only; no campaign "
                              "has been published and no channel is verified",
        "channel_strategy": strategy_to_metadata(strategy),
        "title": title,
        "slug": slug,
        "landing_url": landing_url,
        "demo_url": demo_url,
        "checkout_url": checkout_url,
        "product_hunt": {
            "tagline": _clip(tagline_src, 60),
            "description": _clip(f"{headline_src} Try the interactive browser demo free, or unlock the full offline bundle.", 260),
            "first_comment": (
                f"Hey Product Hunt! We built {title} to solve a specific workflow bottleneck:\n\n"
                f"{thesis}\n\n"
                f"What's included:\n{cap_bullets}\n\n"
                f"Try it free in your browser ({demo_url or landing_url}) — {limit_note}\n"
                f"Full offline bundle & templates: {checkout_url or landing_url}"
            ),
            "topics": [k.replace(" ", "-").lower() for k in keywords[:4]],
        },
        "hacker_news": {
            "title": _clip(f"Show HN: {title} – {headline_src}", 80),
            "text": (
                f"{title}: {thesis}\n\n"
                f"Live browser demo (no signup required): {demo_url or landing_url}\n"
                f"Landing & full specs: {landing_url}\n\n"
                f"Demo scope: {limit_note}\n"
                f"Happy to share architecture details and take feedback in the comments."
            ),
        },
        "reddit_posts": [
            {
                "subreddit_hint": "r/SideProject or niche practitioner subreddit",
                "title": _clip(f"Built a free browser tool for {title} ({tagline_src})", 120),
                "body": (
                    f"Sharing something I put together to handle: {thesis}\n\n"
                    f"Key features:\n{cap_bullets}\n\n"
                    f"You can test it directly in the browser here (no account needed): {demo_url or landing_url}\n"
                    f"Would appreciate feedback on what's still missing."
                ),
            },
            {
                "subreddit_hint": "r/productivity or r/webdev",
                "title": _clip(f"How I automated {keywords[0] if keywords else title} without heavy SaaS subscriptions", 120),
                "body": (
                    f"Problem: {thesis}\n\n"
                    f"Instead of a monthly subscription, I packaged an offline-first workflow + interactive demo:\n"
                    f"{landing_url}\n\n"
                    f"Curious how others here handle this today."
                ),
            },
        ],
        "cold_outreach_dm": (
            f"Saw you were dealing with {keywords[0] if keywords else 'this workflow'}. "
            f"We just shipped {title} with a free no-signup browser demo ({demo_url or landing_url}). "
            f"Happy to send over any feedback or edge cases you run into!"
        ),
        "email_subject_lines": [
            _clip(f"Free browser demo: {title}", 60),
            _clip(f"Stop wrestling with {keywords[0] if keywords else title}", 60),
            _clip(f"{title}: interactive workflow + full offline kit", 60),
        ],
    }

    target = output_dir / "launch_kit.json"
    target.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return target
