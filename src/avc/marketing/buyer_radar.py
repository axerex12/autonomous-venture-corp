"""Buyer-intent radar matching fresh market signals to launched products."""

from __future__ import annotations

import re
from pydantic import BaseModel, Field

from avc.research import MarketSignalItem, _clean_text

_STOPWORDS = frozenset(
    {
        "this",
        "that",
        "with",
        "from",
        "your",
        "have",
        "will",
        "what",
        "when",
        "where",
        "which",
        "about",
        "into",
        "they",
        "their",
        "there",
        "here",
        "more",
        "than",
        "then",
        "some",
        "just",
        "like",
        "only",
        "also",
        "make",
        "tool",
        "tools",
        "kit",
        "pack",
        "free",
        "demo",
        "full",
        "product",
        "workflow",
        "using",
        "used",
        "seeking",
        "looking",
        "anyone",
        "please",
        "should",
        "would",
        "could",
        "project",
        "people",
        "company",
        "startup",
        "build",
        "building",
        "create",
        "simple",
        "better",
        "without",
        "monthly",
        "online",
        "pain",
        "point",
        "points",
        "problem",
        "problems",
        "need",
        "needs",
        "want",
        "wants",
        "help",
        "helps",
        "issue",
        "issues",
        "solution",
        "solutions",
        "feature",
        "features",
        "user",
        "users",
        "work",
        "working",
        "time",
        "manual",
        "manually",
        "price",
        "pricing",
        "cheap",
        "expensive",
        "paid",
        "easy",
        "fast",
        "clean",
        "best",
        "good",
        "great",
        "daily",
        "small",
        "large",
    }
)

_PAIN_PHRASES = (
    "looking for",
    "anyone know",
    "recommend",
    "alternative to",
    "struggling with",
    "need a",
    "how do you",
    "best way to",
    "tired of",
    "wish there was",
)


class BuyerMatch(BaseModel):
    source: str
    title: str
    url: str = ""
    author: str = ""
    score: int = 0
    matched_keywords: list[str] = Field(default_factory=list)
    suggested_reply: str = ""


def _tokenize(text: str) -> set[str]:
    words = re.findall(r"[a-z0-9]{4,}", (text or "").lower())
    return {w for w in words if w not in _STOPWORDS}


def find_buyer_matches(
    *,
    signals: list[MarketSignalItem],
    title: str,
    thesis: str,
    landing_url: str,
    keywords: list[str] | None = None,
    max_matches: int = 5,
) -> list[BuyerMatch]:
    """Find up to ``max_matches`` market signals showing buyer pain relevant to the product."""
    product_tokens = _tokenize(title) | _tokenize(thesis)
    for kw in keywords or []:
        product_tokens |= _tokenize(kw)
    if not product_tokens or not signals:
        return []

    matches: list[BuyerMatch] = []
    seen_urls: set[str] = set()
    for sig in signals:
        url = (sig.url or "").strip()
        if url and url in seen_urls:
            continue
        haystack = f"{sig.title} {sig.summary}".strip()
        sig_tokens = _tokenize(haystack)
        overlap = sorted(product_tokens & sig_tokens)
        lowered = haystack.lower()
        has_pain_phrase = any(phrase in lowered for phrase in _PAIN_PHRASES)
        score = len(overlap) + (2 if has_pain_phrase else 0)
        if len(overlap) < 2 or score < 3:
            continue
        if url:
            seen_urls.add(url)
        clean_title = _clean_text(sig.title, max_len=140)
        demo_hint = f"{landing_url.rstrip('/')}/demo/" if landing_url else landing_url
        suggested = (
            f"If you're still looking for a lightweight way to handle {', '.join(overlap[:2])}, "
            f"we put together {title} with a free no-signup browser demo here: {demo_hint or landing_url}"
        )
        matches.append(
            BuyerMatch(
                source=sig.source,
                title=clean_title,
                url=url,
                author=sig.author or "",
                score=score,
                matched_keywords=overlap[:6],
                suggested_reply=suggested,
            )
        )

    matches.sort(key=lambda m: m.score, reverse=True)
    return matches[:max_matches]
