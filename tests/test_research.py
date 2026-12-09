from __future__ import annotations

import json
from datetime import datetime, timezone

import httpx

from avc.research import LiveMarketDigest, MarketResearchScraper, MarketSignalItem


def _make_happy_transport(captured_headers: list[httpx.Headers] | None = None) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        if captured_headers is not None:
            captured_headers.append(request.headers)

        url = str(request.url)
        if "hn.algolia.com" in url:
            return httpx.Response(
                200,
                json={
                    "hits": [
                        {
                            "title": "Show HN: Offline-first invoice generator",
                            "url": "https://example.com/invoice",
                            "objectID": "101",
                            "points": 87,
                            "story_text": "<p>Built in <b>Python</b> for freelancers.</p>",
                            "_tags": ["story", "show_hn", "author_dev"],
                        },
                        {
                            "title": "Ask HN: Best micro-SaaS niches in 2026?",
                            "url": "",
                            "objectID": "102",
                            "points": 42,
                            "story_text": None,
                            "_tags": ["ask_hn"],
                        },
                    ]
                },
            )

        if "reddit.com/r/SaaS/" in url:
            return httpx.Response(
                200,
                json={
                    "data": {
                        "children": [
                            {
                                "data": {
                                    "title": "How we got 50 paying users for our B2B tool",
                                    "url": "https://www.reddit.com/r/SaaS/comments/abc/how_we_got/",
                                    "selftext": "Cold outreach + niche templates.",
                                    "score": 120,
                                    "link_flair_text": "Growth",
                                }
                            }
                        ]
                    }
                },
            )

        if "reddit.com/r/freelance/" in url:
            return httpx.Response(
                200,
                json={
                    "data": {
                        "children": [
                            {
                                "data": {
                                    "title": "Proposal follow-up cadence that works",
                                    "url": "",
                                    "permalink": "/r/freelance/comments/xyz/proposal/",
                                    "selftext": "Send a concise 2-line nudge after 3 days.",
                                    "score": 35,
                                    "link_flair_text": None,
                                }
                            }
                        ]
                    }
                },
            )

        if "reddit.com/r/SideProject/" in url:
            return httpx.Response(
                200,
                json={
                    "data": {
                        "children": [
                            {
                                "data": {
                                    "title": "Show HN: Offline-first invoice generator",
                                    "url": "https://reddit.com/r/SideProject/dup",
                                    "selftext": "Duplicate title across sources.",
                                    "score": 15,
                                }
                            }
                        ]
                    }
                },
            )

        if "api.github.com/search/repositories" in url:
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "full_name": "acme/micro-crm",
                            "html_url": "https://github.com/acme/micro-crm",
                            "description": "Lightweight CRM for solo consultants",
                            "stargazers_count": 310,
                            "language": "Python",
                            "topics": ["crm", "saas", "cli"],
                        }
                    ]
                },
            )

        if "producthunt.com/feed" in url:
            atom_xml = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <title>Product Hunt</title>
  <entry>
    <title>PitchDeck AI</title>
    <link rel="alternate" href="https://www.producthunt.com/posts/pitchdeck-ai" />
    <content type="html">&lt;p&gt;Generate investor decks in 60 seconds.&lt;/p&gt;</content>
    <category term="Productivity" />
  </entry>
</feed>"""
            return httpx.Response(200, text=atom_xml)

        if "trends.google.com/trending/rss" in url:
            rss_xml = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:ht="https://trends.google.com/trending/rss">
  <channel>
    <title>Daily Search Trends</title>
    <item>
      <title>AI bookkeeping software</title>
      <link>https://trends.google.com/trending/rss?geo=US</link>
      <ht:approx_traffic>50,000+</ht:approx_traffic>
      <ht:news_item>
        <ht:news_item_title>Small businesses adopt automated bookkeeping</ht:news_item_title>
      </ht:news_item>
    </item>
  </channel>
</rss>"""
            return httpx.Response(200, text=rss_xml)

        return httpx.Response(404, text="not found")

    return httpx.MockTransport(handler)


def test_gather_digest_all_five_sources_and_dedup() -> None:
    headers_seen: list[httpx.Headers] = []
    scraper = MarketResearchScraper(
        transport=_make_happy_transport(headers_seen),
        user_agent="test-avc-agent/1.0",
    )

    digest = scraper.gather_digest()

    assert digest.sources_succeeded == [
        "hacker_news",
        "reddit",
        "github_trending",
        "product_hunt",
        "google_trends",
    ]
    assert digest.sources_failed == {}
    assert all(h.get("user-agent") == "test-avc-agent/1.0" for h in headers_seen)

    titles = [item.title for item in digest.items]
    # Duplicate "Show HN: Offline-first invoice generator" from r/SideProject should be removed
    assert titles.count("Show HN: Offline-first invoice generator") == 1
    assert len(digest.items) == 7

    hn_ask = next(i for i in digest.items if i.title.startswith("Ask HN:"))
    assert hn_ask.url == "https://news.ycombinator.com/item?id=102"
    assert hn_ask.score == 42

    hn_show = next(i for i in digest.items if i.title.startswith("Show HN:"))
    assert "Python" in hn_show.summary
    assert "<p>" not in hn_show.summary
    assert "show_hn" in hn_show.tags
    assert "author_dev" not in hn_show.tags

    reddit_freelance = next(i for i in digest.items if "Proposal follow-up" in i.title)
    assert reddit_freelance.url == "https://www.reddit.com/r/freelance/comments/xyz/proposal/"
    assert reddit_freelance.tags == ["r/freelance"]

    gh = next(i for i in digest.items if i.source == "github_trending")
    assert gh.title == "acme/micro-crm"
    assert gh.score == 310
    assert gh.tags == ["Python", "crm", "saas", "cli"]

    ph = next(i for i in digest.items if i.source == "product_hunt")
    assert ph.title == "PitchDeck AI"
    assert ph.url == "https://www.producthunt.com/posts/pitchdeck-ai"
    assert ph.tags == ["Productivity"]
    assert "60 seconds" in ph.summary

    gt = next(i for i in digest.items if i.source == "google_trends")
    assert gt.title == "AI bookkeeping software"
    assert gt.score == 50000
    assert "automated bookkeeping" in gt.summary


def test_product_hunt_rss2_fallback() -> None:
    rss2 = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
  <channel>
    <item>
      <title>SoloStack</title>
      <link>https://www.producthunt.com/posts/solostack</link>
      <description>All-in-one toolkit for solo founders</description>
      <category>Developer Tools</category>
    </item>
  </channel>
</rss>"""
    transport = httpx.MockTransport(lambda req: httpx.Response(200, text=rss2))
    scraper = MarketResearchScraper(transport=transport)
    with httpx.Client(transport=transport) as client:
        items = scraper.fetch_product_hunt_rss(client)

    assert len(items) == 1
    assert items[0].source == "product_hunt"
    assert items[0].title == "SoloStack"
    assert items[0].tags == ["Developer Tools"]


def test_partial_source_failure_resilience() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "hn.algolia.com" in url:
            return httpx.Response(503, text="Service Unavailable")
        if "reddit.com" in url:
            raise httpx.ConnectError("DNS lookup failed", request=request)
        if "api.github.com" in url:
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "full_name": "ok/repo",
                            "html_url": "https://github.com/ok/repo",
                            "description": "Still works",
                            "stargazers_count": 50,
                        }
                    ]
                },
            )
        if "producthunt.com" in url:
            return httpx.Response(200, text="<feed xmlns='http://www.w3.org/2005/Atom'/>")
        if "trends.google.com" in url:
            return httpx.Response(200, text="<rss><channel/></rss>")
        return httpx.Response(404)

    scraper = MarketResearchScraper(transport=httpx.MockTransport(handler))
    digest = scraper.gather_digest()

    assert set(digest.sources_failed.keys()) == {"hacker_news", "reddit"}
    assert digest.sources_succeeded == ["github_trending", "product_hunt", "google_trends"]
    assert len(digest.items) == 1
    assert digest.items[0].title == "ok/repo"


def test_empty_and_malformed_xml_json_handling() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "hn.algolia.com" in url:
            # Valid empty JSON
            return httpx.Response(200, json={"hits": []})
        if "reddit.com" in url:
            # Malformed JSON
            return httpx.Response(200, text="{not valid json")
        if "api.github.com" in url:
            # Valid empty JSON
            return httpx.Response(200, json={"items": []})
        if "producthunt.com" in url:
            # Malformed XML
            return httpx.Response(200, text="<feed><entry><unclosed></feed>")
        if "trends.google.com" in url:
            # Empty body (malformed XML)
            return httpx.Response(200, text="")
        return httpx.Response(404)

    scraper = MarketResearchScraper(transport=httpx.MockTransport(handler))
    digest = scraper.gather_digest()

    assert digest.sources_succeeded == ["hacker_news", "github_trending"]
    assert set(digest.sources_failed.keys()) == {"reddit", "product_hunt", "google_trends"}
    assert digest.items == []


def test_to_prompt_text_formatting_and_limits() -> None:
    empty_digest = LiveMarketDigest(
        fetched_at=datetime(2026, 12, 9, 15, 0, tzinfo=timezone.utc)
    )
    assert empty_digest.to_prompt_text() == "No live market signals available."

    digest = LiveMarketDigest(
        fetched_at=datetime(2026, 12, 9, 15, 0, tzinfo=timezone.utc),
        sources_succeeded=["hacker_news", "github_trending"],
        sources_failed={"reddit": "429 Too Many Requests"},
        items=[
            MarketSignalItem(
                source="hacker_news",
                title="HN Signal 1",
                url="https://news.ycombinator.com/item?id=1",
                summary="First HN summary",
                score=99,
                tags=["show_hn"],
            ),
            MarketSignalItem(
                source="github_trending",
                title="GH Repo 1",
                url="https://github.com/a/b",
                summary="Cool repo",
                score=250,
                tags=["Python"],
            ),
            MarketSignalItem(
                source="github_trending",
                title="GH Repo 2",
                score=100,
            ),
        ],
    )

    text = digest.to_prompt_text(max_items=2)
    assert "[hacker_news]" in text
    assert "[github_trending]" in text
    assert "- HN Signal 1 (score: 99) [show_hn]" in text
    assert "- GH Repo 1 (score: 250) [Python]" in text
    assert "GH Repo 2" not in text
    assert "Unavailable sources: reddit" in text
    assert digest.to_prompt_text(max_items=0) == "No live market signals available."
