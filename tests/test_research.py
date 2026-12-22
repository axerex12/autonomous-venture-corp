from __future__ import annotations

import json
from datetime import datetime, timezone

import httpx
import pytest

from avc import research
from avc.research import LiveMarketDigest, MarketResearchScraper, MarketSignalItem


def _make_happy_transport(captured_headers: list[httpx.Headers] | None = None) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        if captured_headers is not None:
            captured_headers.append(request.headers)

        url = str(request.url)
        if "hn.algolia.com" in url and "query=" in url:
            return httpx.Response(
                200,
                json={
                    "hits": [
                        {
                            "title": "Ask HN: Is there a tool that tracks unpaid invoices?",
                            "objectID": "201",
                            "points": 12,
                            "story_text": "I would pay for this today.",
                        }
                    ]
                },
            )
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
        if "api.github.com/search/issues" in url:
            return httpx.Response(200, json={"items": []})
        if "api.stackexchange.com" in url:
            return httpx.Response(200, json={"items": []})
        if "lobste.rs" in url:
            return httpx.Response(200, json=[])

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
        "pain_search",
        "pain_github",
        "pain_stackexchange",
        "pain_lobsters",
        "hacker_news",
        "github_trending",
        "product_hunt",
        "google_trends",
    ]
    assert digest.sources_failed == {}
    assert all(h.get("user-agent") == "test-avc-agent/1.0" for h in headers_seen)

    titles = [item.title for item in digest.items]
    # Duplicate "Show HN: Offline-first invoice generator" from r/SideProject should be removed
    assert titles.count("Show HN: Offline-first invoice generator") == 1
    assert len(digest.items) == 6  # pain 1 + HN 2 + GitHub, Product Hunt, Trends; Reddit no longer a default source

    pain = digest.items[0]
    assert pain.source == "pain_search"
    assert pain.url == "https://news.ycombinator.com/item?id=201"
    assert pain.summary == "I would pay for this today."

    hn_ask = next(i for i in digest.items if i.source == "hacker_news" and i.title.startswith("Ask HN:"))
    assert hn_ask.url == "https://news.ycombinator.com/item?id=102"
    assert hn_ask.score == 42

    hn_show = next(i for i in digest.items if i.title.startswith("Show HN:"))
    assert "Python" in hn_show.summary
    assert "<p>" not in hn_show.summary
    assert "show_hn" in hn_show.tags
    assert "author_dev" not in hn_show.tags

    assert not any(i.source == "reddit" for i in digest.items)  # 403 Blocked unauthenticated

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

    assert set(digest.sources_failed.keys()) == {"pain_search", "pain_stackexchange", "pain_lobsters", "hacker_news"}
    assert digest.sources_succeeded == ["pain_github", "github_trending", "product_hunt", "google_trends"]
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

    # pain_search answered with zero hits: "empty", which is not the same as unavailable
    assert digest.sources_succeeded == ["pain_search", "pain_github", "hacker_news", "github_trending"]
    assert digest.source_status["pain_search"] == "empty"
    assert set(digest.sources_failed.keys()) == {"pain_stackexchange", "pain_lobsters", "product_hunt", "google_trends"}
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


def test_fetch_reddit_still_parses_when_called_directly() -> None:
    scraper = MarketResearchScraper(transport=_make_happy_transport())
    with httpx.Client(transport=_make_happy_transport()) as client:
        items = scraper.fetch_reddit(client)
    reddit_freelance = next(i for i in items if "Proposal follow-up" in i.title)
    assert reddit_freelance.url == "https://www.reddit.com/r/freelance/comments/xyz/proposal/"
    assert reddit_freelance.tags == ["r/freelance"]


def test_pain_search_adds_replies_from_busiest_threads_as_own_records() -> None:
    # replies are where a second person says "same here": each becomes its own record, by its own author
    import avc.research as research

    gets: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        gets.append(url)
        if "/items/301" in url:
            return httpx.Response(200, json={"id": 301, "type": "story", "children": [
                {"id": 311, "type": "comment", "author": "bob", "text": "<p>Same here, my invoices go unpaid.</p>",
                 "children": [{"id": 312, "type": "comment", "author": "cy", "text": "Me too.", "children": [
                     {"id": 313, "type": "comment", "author": "dee", "text": "Too deep to keep."}]}]},
                {"id": 314, "type": "comment", "author": "eve", "text": ""},
            ]})
        if "/items/" in url:
            return httpx.Response(500)
        if "query=" in url:
            return httpx.Response(200, json={"hits": [
                {"title": "Ask HN: Is there a tool that chases unpaid invoices?", "objectID": "301",
                 "author": "al", "story_text": "I lose hours chasing invoices.", "num_comments": 40},
                {"title": "Ask HN: Quiet thread", "objectID": "302", "author": "zed", "num_comments": 2},
                {"title": "Ask HN: Is there a tool for broken builds?", "objectID": "303", "author": "yo",
                 "num_comments": 9},
                {"title": "Ask HN: What is your setup?", "objectID": "304", "author": "xi", "num_comments": 700,
                 "story_text": "Curious how people work these days."},  # a survey: busiest, but never followed
            ]})
        return httpx.Response(404)

    scraper = MarketResearchScraper(transport=httpx.MockTransport(handler))
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        items = scraper.fetch_pain_signals(client)
    replies = [i for i in items if "comment" in i.tags]
    assert [(r.source_id, r.author, r.title) for r in replies] == [("hn-311", "bob", ""), ("hn-312", "cy", "")]
    assert replies[0].summary == "Same here, my invoices go unpaid."
    assert all("query:thread hn-301" in r.tags for r in replies)
    thread_gets = [u for u in gets if "/items/" in u]
    assert len(thread_gets) == 2  # 302: too few comments; 303 failed; 304 survey
    assert any("thread 303" in e for e in scraper.partial_errors["pain_search"])

    digest = LiveMarketDigest(source_status={"pain_search": "ok"}, items=items)
    assert {"hn-311", "hn-312"} <= set(digest.evidence_sources())
    assert "(a reply under thread hn-301, by its own author) [hn-311#s1] Same here" in digest.to_prompt_text()


def test_gather_digest_keeps_title_less_replies() -> None:
    reply = MarketSignalItem(source="pain_search", title="", summary="Same problem here.",
                             url="https://news.ycombinator.com/item?id=9", author="bob")
    scraper = MarketResearchScraper(transport=httpx.MockTransport(lambda r: httpx.Response(404)))
    scraper.fetch_pain_signals = lambda client: [reply, reply.model_copy()]  # type: ignore[method-assign]
    digest = scraper.gather_digest()
    assert [i.source_id for i in digest.items] == ["hn-9"]


def test_reply_fetch_caps_threads_and_replies_and_drops_a_malformed_thread_only() -> None:
    import avc.research as research

    gets: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        gets.append(url)
        if "/items/500" in url:  # busiest: 100 replies, only THREAD_KEPT_REPLIES kept
            return httpx.Response(200, json={"id": 500, "children": [
                {"id": 1000 + n, "type": "comment", "author": f"u{n}", "text": f"I need this too, case {n}."}
                for n in range(100)]})
        if "/items/501" in url:  # malformed: children is not a list
            return httpx.Response(200, json={"id": 501, "children": [
                {"id": 2000, "type": "comment", "author": "a", "text": "ok", "children": 7}]})
        if "/items/" in url:
            return httpx.Response(200, json={"id": 1, "children": []})
        return httpx.Response(200, json={"hits": [
            {"title": f"Ask HN: Is there a tool for thing {n}?", "objectID": str(500 + n), "author": f"op{n}",
             "num_comments": 100 - n} for n in range(4)] + [
            {"title": "Ask HN: Is there a tool for odd ids?", "objectID": "../x", "author": "odd", "num_comments": 999}]})

    scraper = MarketResearchScraper(transport=httpx.MockTransport(handler))
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        items = scraper.fetch_pain_signals(client)
    thread_gets = sorted({u.rsplit("/", 1)[1] for u in gets if "/items/" in u})
    assert thread_gets == ["500", "501", "502"] and research.THREAD_FETCHES == 3  # 503 is 4th; "../x" never fetched
    replies = [i for i in items if "comment" in i.tags]
    assert len(replies) == research.THREAD_KEPT_REPLIES == 40
    assert any("thread 501" in e for e in scraper.partial_errors["pain_search"])
    assert sum("ask_hn" in i.tags for i in items) == 5 * 5  # every post kept despite the malformed thread


def test_slow_main_sources_leave_the_forum_search_its_time(monkeypatch) -> None:
    # 7 of 12 cloud sprints on 2026-12-19/21 read no forum: slow Hacker News answers had used up the forum time
    from avc import research

    clock = [0.0]
    hosts: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        hosts.append(request.url.host)
        if request.url.host == "hn.algolia.com":
            clock[0] += research.PILEON_TIME_BUDGET_SECONDS
        return httpx.Response(200, json={"hits": [], "items": [], "topic_list": {"topics": []}})

    monkeypatch.setattr(research.time, "monotonic", lambda: clock[0])
    digest = MarketResearchScraper(transport=httpx.MockTransport(handler)).gather_digest()
    assert {host for host, _, _ in research.DISCOURSE_PILEON_ENDPOINTS} <= set(hosts)
    assert digest.source_status["pain_discourse"] == "empty"
    assert digest.source_status["pain_hn_pileon"] == "partial"  # the extra searches still stop at their own limit


def _thread_entry(oid: int, story: int, *, read_days_ago: float, times_seen: int = 1, title: str = "") -> dict:
    from datetime import timedelta

    from avc.models import utc_now

    item = MarketSignalItem(source="pain_search", title=title, summary=f"I still can't export invoice {oid}.",
                            url=f"https://news.ycombinator.com/item?id={oid}", author=f"u{oid}",
                            tags=["comment", f"thread:hn:{story}"],
                            retrieved_at=utc_now() - timedelta(days=read_days_ago))
    return {"item": item.model_dump(mode="json"), "first_seen_at": "", "last_seen_at": utc_now().isoformat(),
            "times_seen": times_seen}


def test_a_thread_read_this_week_is_not_fetched_again() -> None:
    from avc import research

    corpus = [_thread_entry(11, 500, read_days_ago=1), _thread_entry(12, 501, read_days_ago=9),
              _thread_entry(13, 502, read_days_ago=0, title="Ask HN: only the opening post was seen")]
    read = research.recently_read_threads(corpus)
    assert read == {"thread:hn:500"}
    gets: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        gets.append(str(request.url))
        if "/items/" in str(request.url):
            return httpx.Response(200, json={"id": 1, "children": []})
        return httpx.Response(200, json={"hits": [
            {"title": f"Ask HN: Is there a tool for thing {n}?", "objectID": str(n), "author": f"op{n}",
             "num_comments": 50} for n in (500, 501)]})

    scraper = MarketResearchScraper()
    scraper.read_threads = read
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        scraper.fetch_pain_signals(client)
        scraper.fetch_hn_pileon_threads(client)
    assert {u.rsplit("/", 1)[1] for u in gets if "/items/" in u} == {"501"}


def test_records_shown_for_days_give_their_place_to_newer_ones() -> None:
    from avc import research

    corpus = [_thread_entry(n, 500, read_days_ago=3, times_seen=research.STALE_AFTER_SPRINTS) for n in range(20, 24)]
    corpus += [_thread_entry(n, 600, read_days_ago=0) for n in range(30, 34)]
    digest = LiveMarketDigest(source_status={"pain_search": "ok"}, items=research.corpus_items(corpus))
    digest.stale_ids = research.stale_record_ids(corpus)
    assert digest.stale_ids == {f"hn-{n}" for n in range(20, 24)}
    picked = [r.source_id for r in digest.select_pain_records(8)]
    assert set(picked[:4]) == {f"hn-{n}" for n in range(30, 34)}
    assert set(picked) >= digest.stale_ids  # still there when nothing newer fills the space


def test_each_plugin_search_the_researcher_chose_gets_its_share() -> None:
    searches: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.wordpress.org":
            search = request.url.params["request[search]"]
            searches.append(search)
            if search == "broken":
                return httpx.Response(500)
            return httpx.Response(200, json={"plugins": [
                {"name": f"{search} {n}", "slug": f"{search}-{n}", "active_installs": 60000, "ratings": {"1": 90 - n}}
                for n in range(9)]})
        reads.append(request.url.path.split("/")[3])
        return httpx.Response(200, text="<rss><channel/></rss>")

    reads: list[str] = []
    scraper = MarketResearchScraper(buyer_communities_enabled=True)
    scraper.plugin_searches = ["choir", "broken", "stable"]
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(RuntimeError, match="search 'broken'"):  # nothing read is never "no complaints"
            scraper.fetch_plugin_reviews(client)
        assert searches == ["choir", "broken", "stable"]
        assert list(dict.fromkeys(reads)) == ["choir-0", "choir-1", "stable-0", "stable-1"]
        searches.clear()
        scraper.plugin_searches = ()
        scraper.fetch_plugin_reviews(client, now=datetime(2026, 12, 22, 2, 1, tzinfo=timezone.utc))
        scraper.fetch_plugin_reviews(client, now=datetime(2026, 12, 22, 6, 1, tzinfo=timezone.utc))
    assert len(set(searches)) == 2 and set(searches) <= set(research.STARTER_PLUGIN_SEARCHES)


_REVIEW = """<item><title>[Bookly] {title} (1 star)</title><link>{link}</link><pubDate>{date}</pubDate>
<dc:creator>{author}</dc:creator><description><![CDATA[<p>Replies: 2</p><p>Rating: 1 star</p><p>{text}</p>]]></description></item>"""


def _review_handler(gets: list[str], extra: list[dict] = []):
    topic = "https://wordpress.org/support/topic/"
    rows = [
        dict(title="Paid but broken", link=topic + "a/", date="Mon, 14 Dec 2026 08:00:00 +0000", author="ann",
             text="I paid 99 euros and my clients still can't cancel a booking.</p><p>This topic was modified 9 days ago."),
        dict(title="Old bug", link=topic + "b/", date="Mon, 14 Dec 2020 08:00:00 +0000", author="bob",
             text="This was broken six years ago and may be fixed."),
        dict(title="No author", link=topic + "c/", date="Mon, 14 Dec 2026 08:00:00 +0000", author="",
             text="Nobody signed this review, so it proves nothing."),
        dict(title="Elsewhere", link="https://evil.example/x", date="Mon, 14 Dec 2026 08:00:00 +0000", author="eve",
             text="This link leaves wordpress.org and is dropped."),
    ]
    feed = ('<rss xmlns:dc="http://purl.org/dc/elements/1.1/"><channel>'
            + "".join(_REVIEW.format(**r) for r in rows) + "</channel></rss>")

    def handler(request: httpx.Request) -> httpx.Response:
        gets.append(str(request.url))
        if request.url.host == "api.wordpress.org":
            plugin = {"name": "Bookly", "active_installs": 60000, "ratings": {"1": 90, "2": 10}}
            return httpx.Response(200, json={"plugins": [
                {**plugin, "slug": "bookly"}, {**plugin, "slug": "../admin"},
                {**plugin, "slug": "tiny", "active_installs": 10},
                {**plugin, "slug": "giant", "active_installs": 5_000_000},
                {**plugin, "slug": "loved", "ratings": {"1": 0, "2": 1}}] + extra})
        return httpx.Response(200, text=feed if request.url.params["filter"] == "1" else "<rss><channel/></rss>")
    return handler


def test_recent_signed_low_star_reviews_become_evidence_about_a_named_product() -> None:
    from avc import research

    gets: list[str] = []
    now = datetime(2026, 12, 21, 6, 1, tzinfo=timezone.utc)
    with httpx.Client(transport=httpx.MockTransport(_review_handler(gets))) as client:
        assert MarketResearchScraper().fetch_plugin_reviews(client, now=now) == [] and gets == []  # off by default
        [item] = MarketResearchScraper(buyer_communities_enabled=True).fetch_plugin_reviews(client, now=now)
    assert (item.author, item.existing_solution) == ("ann", "Bookly")
    assert item.summary == "Paid but broken. I paid 99 euros and my clients still can't cancel a booking."
    assert all("/plugin/bookly/" in u for u in gets if "/reviews/" in u)

    digest = LiveMarketDigest(source_status={"pain_reviews": "ok"}, items=[item])
    assert digest.demand_research_available and digest.funnel_metrics()["plugin_review"]["fetched"] == 1
    complaints = research.complaints_about_cited_products(digest, [{"source_id": item.source_id}])
    assert complaints == [{"product": "Bookly", "complaint": item.summary, "url": item.url}]
    assert research.complaints_about_cited_products(digest, [{"source_id": "hn-1"}]) == []
    assert research.complaints_about_cited_products(None, [{"source_id": item.source_id}]) == []


def test_reviews_of_products_with_a_paid_version_come_first() -> None:
    gets: list[str] = []
    paid = {"name": "PayPlug", "slug": "payplug", "active_installs": 60000, "ratings": {"1": 5, "2": 5},
            "description": "<p>Book rooms.</p><h3>Pro version</h3>"}
    with httpx.Client(transport=httpx.MockTransport(_review_handler(gets, [paid]))) as client:
        items = MarketResearchScraper(buyer_communities_enabled=True).fetch_plugin_reviews(
            client, now=datetime(2026, 12, 21, 6, 1, tzinfo=timezone.utc))
    assert [i.existing_solution for i in items] == ["PayPlug", "Bookly"]  # Bookly has ten times the complaints
    assert ["paid_version" in i.tags for i in items] == [True, False]

    def review(n: int, slug: str, *extra: str) -> MarketSignalItem:
        return MarketSignalItem(source="pain_search", title="", author=f"p{n}", summary=f"I still can't export list {n}.",
                                url=f"https://wordpress.org/support/topic/{n}/", existing_solution=slug,
                                tags=["plugin_review", f"thread:wpreview:{slug}", *extra])
    text = LiveMarketDigest(source_status={"pain_search": "ok"}, items=[review(n, "freebie") for n in range(6)] + [
        review(10 + n, "payplug", "paid_version") for n in range(2)]).to_prompt_text()
    assert "reviews of the product payplug (it sells a paid version)" in text
    assert text.index("payplug") < text.index("freebie")


def test_the_free_tool_search_finds_plugins_and_survives_a_dead_directory() -> None:
    gets: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        gets.append(str(request.url))
        if request.url.host == "raw.githubusercontent.com":
            return httpx.Response(200, json=[
                {"name": "Smart List Tweaks", "description": "Turn single list behaviors on or off", "repo": "a/tweaks"},
                {"name": "Pretty Calendar", "description": "A calendar", "repo": "b/cal"}])
        if "disable" in request.url.params["q"]:  # GitHub wants every word: ask again with fewer
            return httpx.Response(200, json={"items": []})
        return httpx.Response(200, json={"items": [{"full_name": "c/lists", "description": "lists", "stargazers_count": 40,
                                                    "html_url": "https://github.com/c/lists"}]})
    scraper = MarketResearchScraper(transport=httpx.MockTransport(handler))
    tools = scraper.find_free_tools("Obsidian smart lists disable")
    assert [(t["name"], t["users"]) for t in tools] == [("Smart List Tweaks", "Obsidian plugin"),
                                                        ("c/lists", "40 GitHub stars")]
    down = MarketResearchScraper(transport=httpx.MockTransport(
        lambda r: httpx.Response(500) if r.url.host.startswith("raw") else handler(r)))
    assert [t["name"] for t in down.find_free_tools("obsidian smart lists disable")] == ["c/lists"]
    gets.clear()
    assert scraper.find_free_tools("lists") == [] and gets == []  # one word finds everything and nothing


def test_plugin_reviews_stop_when_the_site_says_slow_down() -> None:
    import pytest

    gets: list[str] = []
    answer = _review_handler(gets)

    def busy(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429) if gets.append("") or request.url.host == "wordpress.org" else answer(request)

    with httpx.Client(transport=httpx.MockTransport(busy)) as client:
        with pytest.raises(RuntimeError, match="429"):
            MarketResearchScraper(buyer_communities_enabled=True).fetch_plugin_reviews(
                client, now=datetime(2026, 12, 21, 6, 1, tzinfo=timezone.utc))
    assert len(gets) == 3  # the plugin search (counted twice) and one refused feed, then nothing more


def test_todays_product_reviews_reach_the_researcher_before_long_threads() -> None:
    def post(n: int, tag: str, *extra: str) -> MarketSignalItem:
        return MarketSignalItem(source="pain_search", title="", author=f"p{n}", summary=f"I still can't export list {n}.",
                                url=f"https://wordpress.org/support/topic/{n}/", tags=[*extra, tag])

    long_threads = [post(100 * t + n, f"thread:hn:{t}", "comment") for t in range(1, 7) for n in range(20)]
    reviews = [post(n, "thread:wpreview:bookly", "plugin_review") for n in range(3)]
    older = [post(50 + n, "thread:wpreview:old", "plugin_review", "corpus") for n in range(3)]
    digest = LiveMarketDigest(source_status={"pain_search": "ok"}, items=long_threads + older + reviews)
    picked = digest.select_pain_records(24)
    assert {r.source_id for r in picked[:3]} == {r.source_id for r in reviews}
    assert not {r.source_id for r in older} & {r.source_id for r in picked}  # yesterday's reviews get no such place
