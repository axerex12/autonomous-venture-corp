"""Offline tests for pile-on market research discovery, thread grouping/ranking, and context budgets."""

from __future__ import annotations

import sys
from pathlib import Path
from urllib.parse import parse_qs

import httpx

from avc.boardroom import CEO_PROMPT_HEADROOM_TOKENS, fit_ceo_context, researcher_prompt_budgets
from avc.config import Settings
from avc.llm import MockLLMClient
from avc.models import SprintMeeting
from avc.research import (
    DISCOURSE_PILEON_ENDPOINTS,
    GITHUB_MAX_COMMENT_FETCHES,
    HN_PILEON_THREAD_FETCHES,
    LiveMarketDigest,
    MarketResearchScraper,
    MarketSignalItem,
    PROMPT_MAX_RECORDS,
    thread_id_of,
    thread_summary_stats,
)

sys.path.insert(0, str(Path(__file__).parent))
from test_cross_source_problem import _brief, _orch  # noqa: E402


def test_discourse_pileon_extracts_authors_strips_quotes_and_titles_only_opener() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        host = request.url.host
        path = request.url.path
        if host == "forum.obsidian.md" and path.endswith("/top.json"):
            return httpx.Response(
                200,
                json={
                    "topic_list": {
                        "topics": [
                            {"id": 100, "title": "Need PDF table export plugin", "posts_count": 6, "like_count": 20},
                            {"id": 101, "title": "Closed request", "posts_count": 20, "closed": True},
                            {"id": 102, "title": "Pinned info", "posts_count": 20, "pinned": True},
                            {"id": 103, "title": "Too quiet", "posts_count": 2},
                        ]
                    }
                },
            )
        if host == "forum.obsidian.md" and path == "/t/100.json":
            return httpx.Response(
                200,
                json={
                    "title": "Need PDF table export plugin",
                    "post_stream": {
                        "posts": [
                            {
                                "id": 1,
                                "topic_id": 100,
                                "post_number": 1,
                                "username": "alice",
                                "raw": "I need a tool to export tables from notes cleanly.",
                            },
                            {
                                "id": 2,
                                "topic_id": 100,
                                "post_number": 2,
                                "username": "bob",
                                "raw": '[quote="alice, post:1, topic:100"]I need a tool to export tables.[/quote]\n'
                                "I struggle with exporting tables every week too.",
                            },
                            {
                                "id": 3,
                                "topic_id": 100,
                                "post_number": 3,
                                "username": "carol",
                                "raw": "",
                                "cooked": '<aside class="quote"><blockquote><p>Quoted text</p></blockquote></aside>'
                                "<p>We also need batch PDF table export for our team.</p>",
                            },
                            {
                                "id": 4,
                                "topic_id": 100,
                                "post_number": 4,
                                "username": "hidden_user",
                                "hidden": True,
                                "raw": "Hidden post",
                            },
                            {
                                "id": 5,
                                "topic_id": 100,
                                "post_number": 5,
                                "username": "",
                                "raw": "No author",
                            },
                        ]
                    },
                },
            )
        return httpx.Response(200, json={"topic_list": {"topics": []}})

    scraper = MarketResearchScraper(transport=httpx.MockTransport(handler))
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        items = scraper.fetch_discourse_threads(client)

    assert [(i.author, bool(i.title)) for i in items] == [
        ("alice", True),
        ("bob", False),
        ("carol", False),
    ]
    assert items[0].title == "Need PDF table export plugin"
    assert items[1].summary == "I struggle with exporting tables every week too."
    assert items[2].summary == "We also need batch PDF table export for our team."
    assert all(thread_id_of(i) == "thread:discourse:forum.obsidian.md:100" for i in items)


def test_discourse_429_backoff_and_forum_isolation() -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        host = request.url.host
        calls.append(host)
        if host == "forum.cursor.com":
            return httpx.Response(429, text="Too Many Requests")
        if host == "community.openai.com":
            raise httpx.ConnectTimeout("timeout", request=request)
        if host == "forum.obsidian.md" and request.url.path.endswith("/top.json"):
            return httpx.Response(
                200,
                json={"topic_list": {"topics": [
                    {"id": 1, "title": "Topic 1", "posts_count": 5},
                    {"id": 2, "title": "Topic 2", "posts_count": 5},
                ]}},
            )
        if host == "forum.obsidian.md" and request.url.path == "/t/1.json":
            return httpx.Response(429, text="Slow down")
        if host == "forum.obsidian.md" and request.url.path == "/t/2.json":
            return httpx.Response(200, json={"post_stream": {"posts": []}})
        return httpx.Response(200, json={"topic_list": {"topics": []}})

    scraper = MarketResearchScraper(transport=httpx.MockTransport(handler))
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        scraper.fetch_discourse_threads(client)

    assert calls.count("forum.cursor.com") == 1
    assert calls.count("forum.obsidian.md") == 2  # /top.json + /t/1.json (429), then /t/2.json skipped
    assert len(DISCOURSE_PILEON_ENDPOINTS) == 5
    assert any("429" in e for e in scraper.partial_errors["pain_discourse"])


def test_github_pileon_respects_budget_caps_and_429_backoff() -> None:
    search_queries: list[str] = []
    comment_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if request.url.path == "/search/issues":
            q = parse_qs(request.url.query.decode("utf-8"))["q"][0]
            search_queries.append(q)
            items = [
                {
                    "title": f"Need tool for {repo} #{n}",
                    "html_url": f"https://github.com/org/{repo}/issues/{n}",
                    "comments_url": f"https://api.github.com/repos/org/{repo}/issues/{n}/comments",
                    "body": "I need an offline tool for this workflow.",
                    "comments": 10 + n,
                    "reactions": {"total_count": 5 + n},
                    "user": {"login": f"op_{repo}_{n}", "type": "User"},
                }
                for repo in ("r1", "r2", "r3", "r4", "r5", "r6")
                for n in (1, 2, 3)  # 3 per repo -> capped at 2 per repo, 10 total
            ]
            return httpx.Response(200, json={"items": items})
        if request.url.path.endswith("/comments"):
            comment_urls.append(url)
            if len(comment_urls) == 2:
                return httpx.Response(429, text="rate limited")
            parts = request.url.path.strip("/").split("/")  # repos/org/repo/issues/n/comments
            repo, num = parts[2], parts[4]
            return httpx.Response(
                200,
                json=[
                    {
                        "html_url": f"https://github.com/org/{repo}/issues/{num}#issuecomment-1",
                        "body": "> I need an offline tool.\nI also need an offline tool for this.",
                        "user": {"login": "commenter_1", "type": "User"},
                    },
                    {
                        "html_url": f"https://github.com/org/{repo}/issues/{num}#issuecomment-2",
                        "body": "Bot bump",
                        "user": {"login": "helper[bot]", "type": "Bot"},
                    },
                ],
            )
        return httpx.Response(404)

    scraper = MarketResearchScraper(transport=httpx.MockTransport(handler))
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        items = scraper.fetch_github_issues(client)

    assert len(search_queries) == 3
    assert all("is:issue is:open comments:>4 created:>" in q for q in search_queries)
    assert len(comment_urls) == 2  # stopped immediately on 429
    comments = [i for i in items if "github_comment" in i.tags]
    assert len(comments) == 1
    assert comments[0].title == ""
    assert comments[0].author == "commenter_1"
    assert comments[0].summary == "I also need an offline tool for this."
    assert thread_id_of(comments[0]) == "thread:github:org/r1#3"


def test_github_pileon_caps_comment_fetches_under_twelve() -> None:
    comment_calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/search/issues":
            items = [
                {
                    "title": f"Need tool {idx}",
                    "html_url": f"https://github.com/org/repo{idx}/issues/1",
                    "comments_url": f"https://api.github.com/repos/org/repo{idx}/issues/1/comments",
                    "body": "I need a tool.",
                    "comments": 20,
                    "reactions": {"total_count": 10},
                    "user": {"login": f"u{idx}", "type": "User"},
                }
                for idx in range(20)
            ]
            return httpx.Response(200, json={"items": items})
        if request.url.path.endswith("/comments"):
            comment_calls.append(str(request.url))
            return httpx.Response(200, json=[])
        return httpx.Response(404)

    scraper = MarketResearchScraper(transport=httpx.MockTransport(handler))
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        scraper.fetch_github_issues(client)

    assert len(comment_calls) == GITHUB_MAX_COMMENT_FETCHES < 12


def test_hn_pileon_ranks_by_distinct_need_repliers() -> None:
    fetched_threads: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "/api/v1/search" in url:
            return httpx.Response(
                200,
                json={
                    "hits": [
                        {
                            "objectID": str(600 + n),
                            "title": f"Ask HN: Is there a tool for task {n}?",
                            "story_text": f"I struggle with task {n} every week.",
                            "author": f"op{n}",
                            "num_comments": 20 + n,
                            "points": 10 + n,
                        }
                        for n in range(10)
                    ]
                },
            )
        if "/api/v1/items/" in url:
            sid = url.rsplit("/", 1)[1]
            fetched_threads.append(sid)
            if sid == "609":
                return httpx.Response(
                    200,
                    json={
                        "id": 609,
                        "children": [
                            {"id": 7001, "type": "comment", "author": "b1", "text": "I need this tool too."},
                            {"id": 7002, "type": "comment", "author": "b2", "text": "We struggle with this daily."},
                            {"id": 7003, "type": "comment", "author": "b3", "text": "I would pay for this."},
                        ],
                    },
                )
            return httpx.Response(
                200,
                json={
                    "id": int(sid),
                    "children": [
                        {"id": 8000 + int(sid), "type": "comment", "author": "x1", "text": "Interesting post."},
                    ],
                },
            )
        return httpx.Response(404)

    scraper = MarketResearchScraper(transport=httpx.MockTransport(handler))
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        items = scraper.fetch_hn_pileon_threads(client, seen_threads={"600"})

    assert "600" not in fetched_threads
    assert len(fetched_threads) == HN_PILEON_THREAD_FETCHES
    assert thread_id_of(items[0]) == "thread:hn:609"


def test_threads_grouped_ranked_and_single_author_never_counts_as_two() -> None:
    # Thread A: 5 posts, all by the same author (with case/whitespace variants) -> must NEVER count as 2 people.
    same_author_thread = [
        MarketSignalItem(
            source="pain_search",
            title="Need X",
            url=f"https://forum.obsidian.md/t/1/{n}",
            summary="I need X every day.",
            author=author,
            tags=["forum", "thread:discourse:forum.obsidian.md:1"],
        )
        for n, author in enumerate(["Alice", " alice ", "ALICE", "a l i c e", "alice"], 1)
    ]
    assert thread_summary_stats(same_author_thread)["distinct_authors"] == 1
    assert thread_summary_stats(same_author_thread)["need_authors"] == 1

    # Thread B: 2 need authors, vendor-internal complaint (usage limits).
    vendor_thread = [
        MarketSignalItem(
            source="pain_search",
            title="Increase monthly subscription usage limits",
            url="https://community.openai.com/t/2/1",
            summary="I need higher usage limits on my plan.",
            author="v1",
            tags=["forum", "thread:discourse:community.openai.com:2"],
        ),
        MarketSignalItem(
            source="pain_search",
            title="",
            url="https://community.openai.com/t/2/2",
            summary="I struggle with the rate limits too.",
            author="v2",
            tags=["forum", "thread:discourse:community.openai.com:2"],
        ),
    ]

    # Thread C: 3 need authors, standalone tool/plugin request -> should rank #1.
    tool_thread = [
        MarketSignalItem(
            source="pain_search",
            title="Plugin to export markdown tables to CSV",
            url="https://forum.obsidian.md/t/3/1",
            summary="I need a tool to export markdown tables cleanly.",
            author="t1",
            tags=["forum", "thread:discourse:forum.obsidian.md:3"],
        ),
        MarketSignalItem(
            source="pain_search",
            title="",
            url="https://forum.obsidian.md/t/3/2",
            summary="I waste hours doing this manually.",
            author="t2",
            tags=["forum", "thread:discourse:forum.obsidian.md:3"],
        ),
        MarketSignalItem(
            source="pain_search",
            title="",
            url="https://forum.obsidian.md/t/3/3",
            summary="We need a workflow for exporting tables too.",
            author="t3",
            tags=["forum", "thread:discourse:forum.obsidian.md:3"],
        ),
    ]

    singleton = MarketSignalItem(
        source="pain_search",
        title="Ask HN: single post",
        url="https://news.ycombinator.com/item?id=999",
        summary="I need a standalone invoice checker.",
        author="solo",
        tags=["ask_hn", "query:is there a tool"],
    )

    digest = LiveMarketDigest(
        source_status={"pain_search": "ok"},
        items=same_author_thread + vendor_thread + tool_thread + [singleton],
    )
    prompt = digest.to_prompt_text(max_items=PROMPT_MAX_RECORDS)

    # Thread C and Thread B are grouped; Thread A (single author) is NOT grouped as multi-person.
    assert "Thread: Plugin to export markdown tables to CSV, 3 people (3 stating a need):" in prompt
    assert "Thread: Increase monthly subscription usage limits, 2 people (2 stating a need):" in prompt
    assert "Thread: Need X," not in prompt
    assert prompt.index("Plugin to export markdown tables") < prompt.index("Increase monthly subscription")
    assert prompt.index("Increase monthly subscription") < prompt.index("Single posts:")

    # evidence_prompt_text pulls siblings from a cited thread.
    cited_id = tool_thread[0].source_id
    ev = digest.evidence_prompt_text(cited_in=f"See [{cited_id}#s1]", max_items=10)
    assert tool_thread[1].source_id in ev
    assert tool_thread[2].source_id in ev


def test_prompt_budgets_fit_local_llm_context() -> None:
    items = [
        MarketSignalItem(
            source="pain_search",
            title=f"Tool request {t}" if p == 1 else "",
            url=f"https://forum.obsidian.md/t/{t}/{p}",
            summary="I struggle with automating this repetitive workflow every single day. " * 6,
            author=f"user_{t}_{p}",
            tags=["forum", f"thread:discourse:forum.obsidian.md:{t}"],
        )
        for t in range(1, 15)
        for p in range(1, 5)
    ]
    digest = LiveMarketDigest(source_status={"pain_search": "ok"}, items=items)

    s98 = Settings(llm_backend="local", local_llm_context_tokens=98304, local_llm_max_output_tokens=8192)
    sig_budget_98, ev_budget_98 = researcher_prompt_budgets(s98)
    signals_98 = digest.to_prompt_text(max_items=PROMPT_MAX_RECORDS, max_chars=sig_budget_98)
    ev_98 = digest.evidence_prompt_text(max_items=24, max_chars=ev_budget_98)
    assert len(signals_98) <= sig_budget_98
    assert len(ev_98) <= ev_budget_98

    ceo_budget_98 = s98.local_llm_context_tokens - s98.local_llm_max_output_tokens - CEO_PROMPT_HEADROOM_TOKENS
    ceo_prompt = fit_ceo_context(f"Summary\n\n{signals_98}", signals_98, s98)
    assert len(ceo_prompt.encode("utf-8")) <= ceo_budget_98

    s32 = Settings(llm_backend="local", local_llm_context_tokens=32768, local_llm_max_output_tokens=8192)
    sig_budget_32, ev_budget_32 = researcher_prompt_budgets(s32)
    signals_32 = digest.to_prompt_text(max_items=PROMPT_MAX_RECORDS, max_chars=sig_budget_32)
    assert len(signals_32) <= sig_budget_32
    assert ev_budget_32 < ev_budget_98


def test_second_person_search_remains_fallback_when_threads_lack_pair(tmp_path: Path) -> None:
    class _SpyScraper:
        def __init__(self) -> None:
            self.calls = 0

        def corroborate(self, queries, hn_ids=()):
            self.calls += 1
            return [], []

    _, orch = _orch(tmp_path, MockLLMClient())
    spy = _SpyScraper()
    orch.scraper = spy

    solo_digest = LiveMarketDigest(
        source_status={"pain_search": "ok"},
        items=[
            MarketSignalItem(
                source="pain_search",
                title="Need invoice matcher",
                url="https://news.ycombinator.com/item?id=201",
                summary="I spend hours matching invoices by hand.",
                author="alice",
                tags=["ask_hn", "thread:hn:201"],
            )
        ],
    )
    one_person_brief = _brief("hn-201").model_copy(update={"watch_queries": ["invoice matching"]})
    orch._second_person_search(SprintMeeting(sprint_id="s1"), solo_digest, "notes", one_person_brief, None)
    assert spy.calls == 1

    # When 2 distinct people are already verified, second-person search is skipped.
    pair_digest = LiveMarketDigest(
        source_status={"pain_search": "ok"},
        items=[
            solo_digest.items[0],
            MarketSignalItem(
                source="pain_search",
                title="",
                url="https://news.ycombinator.com/item?id=202",
                summary="I spend hours matching invoices by hand too.",
                author="bob",
                tags=["comment", "thread:hn:201"],
            ),
        ],
    )
    two_person_brief = _brief("hn-201", "hn-202")
    orch._second_person_search(SprintMeeting(sprint_id="s2"), pair_digest, "notes", two_person_brief, None)
    assert spy.calls == 1
