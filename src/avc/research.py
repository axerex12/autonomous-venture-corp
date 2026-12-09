"""Live market research scrapers using free public endpoints."""

from __future__ import annotations

import html
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from typing import Callable, Dict, List, Tuple
from xml.etree.ElementTree import Element

import httpx
from pydantic import BaseModel, Field

from avc.models import utc_now

_HTML_TAG_RE = re.compile(r"<[^>]+>")
_WHITESPACE_RE = re.compile(r"\s+")
_ATOM_NS = "{http://www.w3.org/2005/Atom}"
_TRENDS_NS = "{https://trends.google.com/trending/rss}"


def _clean_text(raw: str | None, max_len: int = 240) -> str:
    """Strip HTML tags, unescape entities, normalize whitespace, and truncate."""
    if not raw:
        return ""
    text = html.unescape(raw)
    text = _HTML_TAG_RE.sub(" ", text)
    text = _WHITESPACE_RE.sub(" ", text).strip()
    if len(text) > max_len:
        return text[: max_len - 3].rstrip() + "..."
    return text


def _parse_int_score(raw: str | int | None) -> int:
    """Extract an integer score from strings like '50,000+' or ints."""
    if raw is None:
        return 0
    if isinstance(raw, int):
        return raw
    digits = re.sub(r"[^\d]", "", str(raw))
    return int(digits) if digits else 0


def _local_name(tag: str) -> str:
    """Return XML tag name without namespace prefix."""
    if "}" in tag:
        return tag.split("}", 1)[1]
    return tag


def _find_child_text(elem: Element, names: Tuple[str, ...]) -> str:
    """Find first direct child matching any local tag name and return its text."""
    for child in elem:
        if _local_name(child.tag) in names and child.text:
            return child.text.strip()
    return ""


class MarketSignalItem(BaseModel):
    """A single normalized market signal from a public source."""

    source: str
    title: str
    url: str = ""
    summary: str = ""
    score: int = 0
    tags: List[str] = Field(default_factory=list)


class LiveMarketDigest(BaseModel):
    """Aggregated market signals from all configured public sources."""

    fetched_at: datetime = Field(default_factory=utc_now)
    sources_succeeded: List[str] = Field(default_factory=list)
    sources_failed: Dict[str, str] = Field(default_factory=dict)
    items: List[MarketSignalItem] = Field(default_factory=list)

    def to_prompt_text(self, max_items: int = 20) -> str:
        """Render a clean, compact bulleted brief grouped by source."""
        if max_items <= 0 or not self.items:
            return "No live market signals available."

        selected = self.items[:max_items]
        grouped: Dict[str, List[MarketSignalItem]] = {}
        for item in selected:
            grouped.setdefault(item.source, []).append(item)

        lines: List[str] = [
            f"Live Market Signals (fetched {self.fetched_at.isoformat()}):"
        ]
        for source, source_items in grouped.items():
            lines.append(f"\n[{source}]")
            for item in source_items:
                parts: List[str] = [f"- {item.title}"]
                if item.score > 0:
                    parts.append(f"(score: {item.score})")
                if item.tags:
                    parts.append(f"[{', '.join(item.tags[:4])}]")
                if item.summary:
                    parts.append(f"— {_clean_text(item.summary, max_len=160)}")
                if item.url:
                    parts.append(f"({item.url})")
                lines.append(" ".join(parts))

        if self.sources_failed:
            failed_list = ", ".join(sorted(self.sources_failed.keys()))
            lines.append(f"\nUnavailable sources: {failed_list}")

        return "\n".join(lines)


class MarketResearchScraper:
    """Fetches live market signals from free public APIs and RSS/Atom feeds."""

    def __init__(
        self,
        *,
        timeout: float = 10.0,
        transport: httpx.BaseTransport | None = None,
        user_agent: str = "autonomous-venture-corp/0.2 (+https://github.com/autonomous-venture-corp)",
    ) -> None:
        self.timeout = timeout
        self.transport = transport
        self.user_agent = user_agent

    def fetch_hacker_news(self, client: httpx.Client) -> List[MarketSignalItem]:
        """Fetch high-traction Ask HN and Show HN posts via the HN Algolia API."""
        since_ts = int((datetime.now(timezone.utc) - timedelta(days=14)).timestamp())
        url = (
            "https://hn.algolia.com/api/v1/search"
            f"?tags=(ask_hn,show_hn)&numericFilters=points>15,created_at_i>{since_ts}&hitsPerPage=10"
        )
        resp = client.get(url)
        resp.raise_for_status()
        payload = resp.json()
        if not isinstance(payload, dict):
            raise ValueError("HN Algolia response must be a JSON object")

        items: List[MarketSignalItem] = []
        for hit in payload.get("hits") or []:
            if not isinstance(hit, dict):
                continue
            title = _clean_text(hit.get("title"), max_len=200)
            if not title:
                continue
            item_url = (hit.get("url") or "").strip()
            if not item_url and hit.get("objectID"):
                item_url = f"https://news.ycombinator.com/item?id={hit['objectID']}"
            raw_tags = hit.get("_tags") or []
            tags = [
                str(t)
                for t in raw_tags
                if isinstance(t, str) and not t.startswith(("author_", "story_"))
            ]
            items.append(
                MarketSignalItem(
                    source="hacker_news",
                    title=title,
                    url=item_url,
                    summary=_clean_text(hit.get("story_text")),
                    score=_parse_int_score(hit.get("points")),
                    tags=tags,
                )
            )
        return items

    def fetch_reddit(
        self,
        client: httpx.Client,
        subreddits: Tuple[str, ...] = ("SaaS", "freelance", "SideProject"),
    ) -> List[MarketSignalItem]:
        """Fetch hot posts from target subreddits via Reddit's public JSON API."""
        items: List[MarketSignalItem] = []
        for sub in subreddits:
            url = f"https://www.reddit.com/r/{sub}/hot.json?limit=5"
            resp = client.get(url)
            resp.raise_for_status()
            payload = resp.json()
            if not isinstance(payload, dict):
                raise ValueError(f"Reddit r/{sub} response must be a JSON object")

            children = (payload.get("data") or {}).get("children") or []
            for child in children:
                if not isinstance(child, dict):
                    continue
                post = child.get("data") or {}
                if not isinstance(post, dict):
                    continue
                title = _clean_text(post.get("title"), max_len=200)
                if not title:
                    continue
                post_url = (post.get("url") or "").strip()
                if not post_url and post.get("permalink"):
                    post_url = f"https://www.reddit.com{post['permalink']}"
                tags = [f"r/{sub}"]
                flair = (post.get("link_flair_text") or "").strip()
                if flair:
                    tags.append(flair)
                items.append(
                    MarketSignalItem(
                        source="reddit",
                        title=title,
                        url=post_url,
                        summary=_clean_text(post.get("selftext")),
                        score=_parse_int_score(post.get("score")),
                        tags=tags,
                    )
                )
        return items

    def fetch_github_trending(self, client: httpx.Client) -> List[MarketSignalItem]:
        """Fetch recently created high-star repositories from GitHub Search API."""
        since_date = (datetime.now(timezone.utc) - timedelta(days=14)).strftime(
            "%Y-%m-%d"
        )
        url = (
            "https://api.github.com/search/repositories"
            f"?q=created:>{since_date}+stars:>20&sort=stars&order=desc&per_page=8"
        )
        resp = client.get(url)
        resp.raise_for_status()
        payload = resp.json()
        if not isinstance(payload, dict):
            raise ValueError("GitHub search response must be a JSON object")

        items: List[MarketSignalItem] = []
        for repo in payload.get("items") or []:
            if not isinstance(repo, dict):
                continue
            title = _clean_text(
                repo.get("full_name") or repo.get("name"), max_len=200
            )
            if not title:
                continue
            tags: List[str] = []
            language = repo.get("language")
            if isinstance(language, str) and language.strip():
                tags.append(language.strip())
            for topic in (repo.get("topics") or [])[:4]:
                if isinstance(topic, str) and topic.strip():
                    tags.append(topic.strip())
            items.append(
                MarketSignalItem(
                    source="github_trending",
                    title=title,
                    url=(repo.get("html_url") or "").strip(),
                    summary=_clean_text(repo.get("description")),
                    score=_parse_int_score(repo.get("stargazers_count")),
                    tags=tags,
                )
            )
        return items

    def fetch_product_hunt_rss(self, client: httpx.Client) -> List[MarketSignalItem]:
        """Fetch recent launches from the Product Hunt Atom/RSS feed."""
        resp = client.get("https://www.producthunt.com/feed")
        resp.raise_for_status()
        root = ET.fromstring(resp.text)

        items: List[MarketSignalItem] = []
        entries = root.findall(f".//{_ATOM_NS}entry")
        if not entries:
            entries = root.findall(".//entry")

        if entries:
            for entry in entries:
                title = _clean_text(
                    _find_child_text(entry, ("title",)), max_len=200
                )
                if not title:
                    continue
                link_url = ""
                tags: List[str] = []
                for child in entry:
                    lname = _local_name(child.tag)
                    if lname == "link":
                        href = (child.attrib.get("href") or "").strip()
                        rel = child.attrib.get("rel", "alternate")
                        if href and (not link_url or rel == "alternate"):
                            link_url = href
                    elif lname == "category":
                        term = (child.attrib.get("term") or child.text or "").strip()
                        if term:
                            tags.append(term)
                summary = _clean_text(
                    _find_child_text(entry, ("content", "summary"))
                )
                items.append(
                    MarketSignalItem(
                        source="product_hunt",
                        title=title,
                        url=link_url,
                        summary=summary,
                        tags=tags,
                    )
                )
            return items

        # Fallback for RSS 2.0 <channel><item> format
        for rss_item in root.findall(".//item"):
            title = _clean_text(
                _find_child_text(rss_item, ("title",)), max_len=200
            )
            if not title:
                continue
            tags = [
                child.text.strip()
                for child in rss_item
                if _local_name(child.tag) == "category"
                and child.text
                and child.text.strip()
            ]
            items.append(
                MarketSignalItem(
                    source="product_hunt",
                    title=title,
                    url=_find_child_text(rss_item, ("link",)),
                    summary=_clean_text(
                        _find_child_text(rss_item, ("description",))
                    ),
                    tags=tags,
                )
            )
        return items

    def fetch_google_trends_rss(self, client: httpx.Client) -> List[MarketSignalItem]:
        """Fetch trending US search topics from Google Trends RSS."""
        resp = client.get("https://trends.google.com/trending/rss?geo=US")
        resp.raise_for_status()
        root = ET.fromstring(resp.text)

        items: List[MarketSignalItem] = []
        for rss_item in root.findall(".//item"):
            title = _clean_text(
                _find_child_text(rss_item, ("title",)), max_len=200
            )
            if not title:
                continue
            traffic_raw = _find_child_text(rss_item, ("approx_traffic",))
            summary = _clean_text(_find_child_text(rss_item, ("description",)))
            if not summary:
                news_item = rss_item.find(f"{_TRENDS_NS}news_item")
                if news_item is not None:
                    summary = _clean_text(
                        _find_child_text(news_item, ("news_item_title",))
                    )
            items.append(
                MarketSignalItem(
                    source="google_trends",
                    title=title,
                    url=_find_child_text(rss_item, ("link",)),
                    summary=summary,
                    score=_parse_int_score(traffic_raw),
                    tags=["US", "trending"],
                )
            )
        return items

    def gather_digest(self) -> LiveMarketDigest:
        """Run all 5 scrapers in one HTTP client, isolating per-source failures."""
        sources: List[Tuple[str, Callable[[httpx.Client], List[MarketSignalItem]]]] = [
            ("hacker_news", self.fetch_hacker_news),
            ("reddit", self.fetch_reddit),
            ("github_trending", self.fetch_github_trending),
            ("product_hunt", self.fetch_product_hunt_rss),
            ("google_trends", self.fetch_google_trends_rss),
        ]

        sources_succeeded: List[str] = []
        sources_failed: Dict[str, str] = {}
        raw_items: List[MarketSignalItem] = []

        with httpx.Client(
            timeout=self.timeout,
            transport=self.transport,
            headers={"User-Agent": self.user_agent},
            follow_redirects=True,
        ) as client:
            for source_name, fetcher in sources:
                try:
                    fetched = fetcher(client)
                    raw_items.extend(fetched)
                    sources_succeeded.append(source_name)
                except Exception as exc:  # noqa: BLE001
                    sources_failed[source_name] = str(exc)

        deduped: List[MarketSignalItem] = []
        seen_titles: set[str] = set()
        for item in raw_items:
            key = item.title.strip().casefold()
            if not key or key in seen_titles:
                continue
            seen_titles.add(key)
            deduped.append(item)

        return LiveMarketDigest(
            fetched_at=utc_now(),
            sources_succeeded=sources_succeeded,
            sources_failed=sources_failed,
            items=deduped,
        )
