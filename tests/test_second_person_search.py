"""Second-person search (2026-12-14): 9 watch sprints fetched up to ~300 pain posts each yet never found 2 people with
one problem. AVC now searches for the problems seen once and lets the researcher look again; the gate is unchanged."""

from __future__ import annotations

import json
import sys
from datetime import timedelta
from pathlib import Path

import httpx

from avc.llm import MockLLMClient
from avc.models import SprintMeeting, WatchEntry, utc_now
from avc.research import LiveMarketDigest, MarketResearchScraper, MarketSignalItem, clean_watch_query

sys.path.insert(0, str(Path(__file__).parent))
from test_cross_source_problem import _brief, _digest, _orch  # noqa: E402


class _Scraper:
    def __init__(self, records):
        self.records, self.calls = records, []

    def corroborate(self, queries, hn_ids=()):
        self.calls.append((list(queries), list(hn_ids)))
        return self.records, []


def _one_person_research():
    research = _digest()
    second = next(i for i in research.items if i.source_id == "hn-202")
    research.items = [i for i in research.items if i.source_id != "hn-202"]
    return research, second


def test_a_second_person_found_by_search_makes_the_better_brief(tmp_path: Path) -> None:
    store, orch = _orch(tmp_path, MockLLMClient())
    research, second = _one_person_research()
    orch.scraper = _Scraper([second])
    first = _brief("hn-201").model_copy(update={"watch_queries": ["Invoice MATCHING, by hand!"]})
    sprint = SprintMeeting(sprint_id="s1")
    reruns: list[str] = []

    notes, brief = orch._second_person_search(
        sprint, research, "notes cite hn-201", first,
        lambda signals: reruns.append(signals) or ("notes2", _brief("hn-201", "hn-202")))

    assert orch.scraper.calls == [(["invoice matching by hand"], [])]  # this sprint's post is already fetched
    assert "hn-202" in reruns[0] and "hn-201" in reruns[0]  # the new record and the one person's own post
    assert [c.source_id for c in brief.pain_quotes] == ["hn-201", "hn-202"] and notes.endswith("notes2")
    assert sprint.research_sources["second_person_search"] == "ok"
    [entry] = store.load_watchlist()
    assert entry.queries == ["invoice matching by hand"] and entry.hn_ids == ["201"]


def test_no_better_brief_keeps_the_first_and_two_people_skip_the_search(tmp_path: Path) -> None:
    store, orch = _orch(tmp_path, MockLLMClient())
    research, second = _one_person_research()
    orch.scraper = _Scraper([second])
    first = _brief("hn-201").model_copy(update={"watch_queries": ["invoice matching"]})
    notes, brief = orch._second_person_search(SprintMeeting(sprint_id="s1"), research, "n", first,
                                              lambda signals: ("notes2", _brief("hn-201")))
    assert (notes, brief) == ("n", first)

    two = _brief("hn-201", "hn-202")
    assert orch._second_person_search(SprintMeeting(sprint_id="s2"), _digest(), "n", two, None) == ("n", two)
    assert len(orch.scraper.calls) == 1  # 2 people already: no search


def test_a_later_sprint_searches_the_problems_seen_before(tmp_path: Path) -> None:
    store, orch = _orch(tmp_path, MockLLMClient())
    store.save_watchlist([WatchEntry(queries=["old problem"], hn_ids=["999"], seen_at=utc_now() - timedelta(days=9)),
                          WatchEntry(queries=["invoice matching"], hn_ids=["201"])])
    research, _ = _one_person_research()
    research.items = [i for i in research.items if i.source_id != "hn-201"]  # the post is not in this sprint
    orch.scraper = _Scraper([])
    orch._second_person_search(SprintMeeting(sprint_id="s1"), research, "n", _brief(), None)
    assert orch.scraper.calls == [(["invoice matching"], ["201"])]  # older than a week: dropped


def test_corroborate_searches_hn_comments_github_and_stack_exchange(tmp_path: Path) -> None:
    seen: list[httpx.URL] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url)
        host = request.url.host
        if host == "hn.algolia.com" and request.url.path.endswith("/items/201"):
            return httpx.Response(200, json={"id": 201, "type": "story", "title": "Ask HN: invoices",
                                             "text": "I match invoices by hand.", "author": "alice", "children": []})
        if host == "hn.algolia.com":
            return httpx.Response(200, json={"hits": [{"objectID": "7", "_tags": ["comment"], "author": "bob",
                                                       "comment_text": "Same here, I match invoices by hand too.",
                                                       "story_title": "someone else's words"}]})
        if host == "api.github.com":
            return httpx.Response(403, text="rate limited")
        return httpx.Response(200, json={"items": [{"title": "Invoice matcher?", "link": "https://softwarerecs.stackexchange.com/q/1",
                                                     "body": "<p>I need to match invoices.</p>", "owner": {"display_name": "carol"}}]})

    scraper = MarketResearchScraper(transport=httpx.MockTransport(handler))
    records, errors = scraper.corroborate(["Invoice matching!", "   "], ["201", "../x"])

    by_author = {r.author: r for r in records}
    assert by_author["alice"].title == "Ask HN: invoices" and "query:watch hn-201" in by_author["alice"].tags
    assert by_author["bob"].title == "" and by_author["bob"].url.endswith("id=7")  # a comment never gets a title
    assert "query:second person invoice matching" in by_author["carol"].tags
    assert all(r.source == "pain_search" for r in records)
    assert len(errors) == 1 and errors[0].startswith("github 'invoice matching'")
    assert not any("x" == u.path.rsplit("/", 1)[-1] for u in seen)  # a non-numeric id never reaches a URL
    assert clean_watch_query("Wish: <script>alert(1)</script> & more words here please") == \
        "wish script alert 1 script more"
    assert json.dumps([r.model_dump(mode="json") for r in records])  # storable as sprint evidence


def test_forum_posts_and_issue_comments_are_their_own_authors_records() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "search/issues" in url:
            return httpx.Response(200, json={"items": [{
                "title": "Invoice matching", "html_url": "https://github.com/o/r/issues/1", "body": "I need it.",
                "user": {"login": "dan", "type": "User"}, "comments": 2,
                "comments_url": "https://api.github.com/repos/o/r/issues/1/comments"}]})
        if url.startswith("https://api.github.com/repos/o/r/issues/1/comments"):
            return httpx.Response(200, json=[
                {"html_url": "https://github.com/o/r/issues/1#c1", "body": "> I need it.\nSame, I match invoices by hand.",
                 "user": {"login": "erin", "type": "User"}},
                {"html_url": "https://github.com/o/r/issues/1#c2", "body": "Bump", "user": {"login": "bot", "type": "Bot"}}])
        if request.url.host == "forum.cursor.com" and request.url.path == "/search.json":
            return httpx.Response(200, json={"topics": [{"id": 5, "title": "Diff explainer?"}],
                                             "posts": [{"id": 50}, {"id": 51}]})
        if request.url.host == "forum.cursor.com" and request.url.path == "/posts/50.json":
            return httpx.Response(200, json={"username": "fay", "topic_id": 5, "post_number": 1,
                                             "raw": "I can't follow big AI diffs."})
        if request.url.host == "forum.cursor.com" and request.url.path == "/posts/51.json":
            return httpx.Response(200, json={"username": "gil", "topic_id": 5, "post_number": 3,
                                             "raw": '[quote="fay, post:1, topic:5"]I can\'t follow big AI diffs.[/quote]\nMe neither.'})
        return httpx.Response(200, json={"hits": [], "items": []})

    records, errors = MarketResearchScraper(transport=httpx.MockTransport(handler)).corroborate(["invoice"])
    by_author = {r.author: r for r in records}
    assert errors == [] and "bot" not in by_author
    assert by_author["erin"].title == "" and by_author["erin"].summary == "Same, I match invoices by hand."
    assert by_author["fay"].title == "Diff explainer?" and by_author["fay"].url == "https://forum.cursor.com/t/5/1"
    assert by_author["gil"].title == "" and by_author["gil"].summary == "Me neither."  # quoted post removed


def test_a_site_that_answers_429_is_not_asked_again() -> None:
    asked: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.host)
        if request.url.host == "forum.cursor.com":
            return httpx.Response(429, text="slow down")
        return httpx.Response(200, json={"hits": [], "items": []})

    _, errors = MarketResearchScraper(transport=httpx.MockTransport(handler)).corroborate(["one", "two", "three"])
    assert asked.count("forum.cursor.com") == 1  # 3 queries, asked once
    assert [e for e in errors if "forum.cursor.com" in e] == [
        "forum.cursor.com 'one': 429 Too Many Requests; skipped forum.cursor.com for the rest of this search"]


def test_the_second_person_is_looked_for_on_all_of_reddit() -> None:
    """Both cloud sprints of 2026-12-23 looked for a second cafe or newsletter owner on programmer sites only."""
    asked: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        asked.append(request)
        if request.url.path == "/api/v1/access_token":
            return httpx.Response(200, json={"access_token": "tok"})
        if request.url.host == "oauth.reddit.com":
            return httpx.Response(200, json={"data": {"children": [
                {"data": {"author": "hana", "title": "Drowning in opening checklists", "subreddit": "cafe",
                          "selftext": "I cannot keep my cafe SOPs in one place.", "permalink": "/r/cafe/comments/1/x/"}},
                {"data": {"author": "[deleted]", "title": "gone", "permalink": "/r/cafe/comments/2/x/"}}]}})
        return httpx.Response(200, json={"hits": [], "items": []})

    def search(**keys: str):
        asked.clear()
        return MarketResearchScraper(transport=httpx.MockTransport(handler), **keys).corroborate(["cafe sop template"])

    [record], errors = search(reddit_client_id="id", reddit_client_secret="secret")
    assert errors == [] and record.source == "pain_search" and record.author == "hana"
    assert "query:second person cafe sop template" in record.tags
    [sent] = [r for r in asked if r.url.host == "oauth.reddit.com"]
    assert sent.url.path == "/search" and sent.url.params["q"] == "cafe sop template"
    assert sent.headers["authorization"] == "Bearer tok"
    assert not any("authorization" in r.headers for r in asked if not r.url.host.endswith("reddit.com"))

    assert search() == ([], []) and not any(r.url.host.endswith("reddit.com") for r in asked)  # no keys: not asked


def test_a_reddit_that_refuses_the_key_leaves_the_other_sites() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "www.reddit.com":
            return httpx.Response(401)
        if request.url.host == "hn.algolia.com":
            return httpx.Response(200, json={"hits": [{"objectID": "7", "_tags": ["comment"], "author": "bob",
                                                       "comment_text": "I match invoices by hand too."}]})
        return httpx.Response(200, json={"hits": [], "items": []})

    records, errors = MarketResearchScraper(transport=httpx.MockTransport(handler), reddit_client_id="id",
                                            reddit_client_secret="secret").corroborate(["invoice"])
    assert [r.author for r in records] == ["bob"]
    assert len(errors) == 1 and errors[0].startswith("reddit: ") and "secret" not in errors[0]


def test_a_review_always_says_which_product_it_is_about() -> None:
    """2026-12-22 22:01: a review of a Pinterest plugin was cited as a problem with event tickets."""
    review = MarketSignalItem(
        source="pain_search", title="", url="https://wordpress.org/support/topic/x/", author="ann",
        summary="After synchronization, the feed fetching constantly drops into a remote sync error.",
        tags=["plugin_review", "thread:wpreview:pin"], existing_solution="Pinterest for WooCommerce")
    digest = LiveMarketDigest(items=[review])
    label = "(review of the product Pinterest for WooCommerce)"
    assert label in digest.to_prompt_text()  # alone in its thread, so without the group's heading
    assert label in digest.evidence_prompt_text(cited_in=review.source_id)  # the step that writes the brief
    assert not any("Pinterest" in s["text"] for s in review.sentences().values())  # never part of a quote
