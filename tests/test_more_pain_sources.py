"""GitHub issues, Stack Exchange and Lobsters feed the demand gate as pain records, each tied to its own author
(owner's choice, 2026-12-12). Responses below have the shapes the live APIs returned on 2026-12-12."""

from __future__ import annotations

import httpx

from avc.research import LiveMarketDigest, MarketResearchScraper

ISSUE = {"title": "Is there a tool to diff PDFs?", "html_url": "https://github.com/o/r/issues/7",
         "body": "I need to compare two PDFs every week. Is there a tool that does it offline?",
         "user": {"login": "alice", "type": "User"}, "reactions": {"total_count": 4}}
BOT = {**ISSUE, "html_url": "https://github.com/o/r/issues/8", "title": "Bot report", "user": {"login": "x[bot]", "type": "Bot"}}
PR = {**ISSUE, "html_url": "https://github.com/o/r/pull/9", "title": "A PR", "pull_request": {}}
QUESTION = {"title": "Offline tool to merge calendars?", "link": "https://softwarerecs.stackexchange.com/questions/1/x",
            "body": "<p>I want to merge two calendars <b>offline</b>. Is there any tool for that?</p>",
            "owner": {"display_name": "Bob", "user_id": 5}, "score": 3}
STORY = {"title": "Ask: how do you back up dotfiles?", "short_id_url": "https://lobste.rs/s/abc123",
         "description_plain": "I keep losing my dotfiles. Is there a tool that syncs them?",
         "submitter_user": "carol", "score": 9}


def _scraper(routes: dict) -> MarketResearchScraper:
    def handle(request: httpx.Request) -> httpx.Response:
        for host, reply in routes.items():
            if request.url.host == host:
                return reply(request) if callable(reply) else httpx.Response(200, json=reply)
        return httpx.Response(404, json={})
    return MarketResearchScraper(transport=httpx.MockTransport(handle))


def _ok() -> dict:
    return {"api.github.com": {"items": [ISSUE, BOT, PR]},
            "api.stackexchange.com": {"items": [QUESTION]},
            "lobste.rs": [STORY, {**STORY, "short_id_url": "javascript:alert(1)", "title": "bad"}]}


def test_each_source_gives_pain_records_with_their_own_author_and_url() -> None:
    digest = _scraper(_ok()).gather_digest()
    records = {r.url: r for r in digest.evidence_sources().values()}
    assert set(records) >= {ISSUE["html_url"], QUESTION["link"], STORY["short_id_url"]}
    assert (records[ISSUE["html_url"]].author, records[QUESTION["link"]].author,
            records[STORY["short_id_url"]].author) == ("alice", "Bob", "carol")
    # bots, pull requests and non-https links never become evidence
    assert not {BOT["html_url"], PR["html_url"]} & set(records)
    assert not any("javascript" in u for u in records)
    # HTML is stripped from the stored text the gate quotes from
    assert records[QUESTION["link"]].summary == "I want to merge two calendars offline . Is there any tool for that?"
    for name in ("pain_github", "pain_stackexchange", "pain_lobsters"):
        assert digest.source_status[name] == "ok"


def test_the_older_lobsters_user_object_is_read_too() -> None:
    routes = {**_ok(), "lobste.rs": [{**STORY, "submitter_user": {"username": "dave"}}]}
    records = _scraper(routes).gather_digest().evidence_sources().values()
    assert "dave" in {r.author for r in records}


def test_a_down_source_is_unavailable_and_the_others_still_count() -> None:
    routes = {**_ok(), "lobste.rs": lambda r: (_ for _ in ()).throw(httpx.ConnectTimeout("timed out")),
              "hn.algolia.com": lambda r: httpx.Response(503)}
    digest = _scraper(routes).gather_digest()
    assert digest.source_status["pain_lobsters"] == "unavailable"
    assert digest.source_status["pain_search"] == "unavailable"  # Hacker News down
    assert digest.demand_research_available  # GitHub and Stack Exchange still answered


def test_one_failed_github_query_makes_the_source_partial() -> None:
    calls = []

    def github(request: httpx.Request) -> httpx.Response:
        if request.url.path != "/search/issues":
            return httpx.Response(200, json={"items": []})  # the github_trending source
        calls.append(request)
        return httpx.Response(403, json={}) if len(calls) == 1 else httpx.Response(200, json={"items": [ISSUE]})
    digest = _scraper({**_ok(), "api.github.com": github}).gather_digest()
    # 3 issue searches (+1 trending call): under GitHub's 10 unauthenticated searches a minute
    assert digest.source_status["pain_github"] == "partial" and len(calls) == 3


def test_no_pain_source_answering_means_research_is_unavailable() -> None:
    digest = LiveMarketDigest(source_status={s: "unavailable" for s in
                                             ("pain_search", "pain_github", "pain_stackexchange", "pain_lobsters")})
    assert not digest.demand_research_available


# --- review fixes (2026-12-12) ---------------------------------------------------------------------------------
def _records(routes: dict) -> dict:
    return {r.url: r for r in _scraper({**_ok(), **routes}).gather_digest().evidence_sources().values()}


def test_quoted_text_is_never_the_posters_own_words() -> None:
    issue = {**ISSUE, "body": "It fails when n < 3.\nbob wrote:\n> I would pay for a tool that diffs PDFs.\n<!-- hint -->Done."}
    question = {**QUESTION, "body": "<p>Someone said:</p><blockquote><p>I would pay for a calendar merger.</p>"
                                    "</blockquote><p>I want one too.</p>"}
    story = {**STORY, "description_plain": "> I would pay for dotfile sync.\nMe too, honestly."}
    records = _records({"api.github.com": {"items": [issue]}, "api.stackexchange.com": {"items": [question]},
                        "lobste.rs": [story]})
    texts = [records[u].summary for u in (ISSUE["html_url"], QUESTION["link"], STORY["short_id_url"])]
    assert not any("would pay" in t for t in texts)
    assert texts[0] == "It fails when n < 3.\nbob wrote:\nDone."  # a bare '<' is text, not a tag; lines kept
    assert texts[1] == "Someone said: I want one too."


def test_stack_exchange_names_are_unescaped_and_backoff_stops_the_next_site() -> None:
    calls = []

    def se(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json={"items": [{**QUESTION, "owner": {"display_name": "Jos&#233;"}}], "backoff": 10})
    digest = _scraper({**_ok(), "api.stackexchange.com": se}).gather_digest()
    assert len(calls) == 1 and digest.source_status["pain_stackexchange"] == "partial"
    assert "José" in {r.author for r in digest.evidence_sources().values()}


def test_two_peoples_issues_with_the_same_template_title_are_both_kept() -> None:
    twin = {**ISSUE, "html_url": "https://github.com/p/q/issues/1", "user": {"login": "erin", "type": "User"}}
    records = _records({"api.github.com": {"items": [ISSUE, twin]}})
    assert {records[ISSUE["html_url"]].author, records[twin["html_url"]].author} == {"alice", "erin"}


def test_an_empty_extra_source_alone_is_not_research() -> None:
    assert not LiveMarketDigest(source_status={"pain_search": "unavailable", "pain_lobsters": "empty"}
                                ).demand_research_available
    assert LiveMarketDigest(source_status={"pain_search": "empty"}).demand_research_available


def test_other_sites_reach_the_evidence_prompt_even_when_hacker_news_has_many_queries() -> None:
    from avc.research import MarketSignalItem
    hn = [MarketSignalItem(source="pain_search", title=f"Ask HN: q{n}", summary="I need a tool for this.",
                           url=f"https://news.ycombinator.com/item?id={n}", author=f"u{n}",
                           tags=["ask_hn", f"query:q{n}"]) for n in range(1, 10)]
    gh = MarketSignalItem(source="pain_search", title="Is there a tool?", summary="I need a tool for this.",
                          url=ISSUE["html_url"], author="alice", tags=["github_issue", "query:github x"])
    digest = LiveMarketDigest(source_status={"pain_search": "ok"}, items=hn + [gh])
    assert gh.source_id in digest.evidence_prompt_text()  # 8 slots, 9 HN queries: the GitHub record still gets one


def test_the_saved_sprint_keeps_full_text_only_for_cited_records() -> None:
    from avc.boardroom import STORED_RECORD_CHARS, _stored_records
    from avc.research import MarketSignalItem
    long = [MarketSignalItem(source="pain_search", title=f"t{n}", summary="I need this. " * 200,
                             url=f"https://github.com/o/r/issues/{n}", author=f"a{n}", tags=["github_issue"])
            for n in (1, 2)]
    stored = _stored_records(LiveMarketDigest(items=long), cited_in=f"see [{long[0].source_id}#s1]")
    assert len(stored[0]["summary"]) == len(long[0].summary)
    assert len(stored[1]["summary"]) == STORED_RECORD_CHARS + 1
