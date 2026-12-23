"""The agents choose whom to build for: no fixed customer groups (owner's decision, 2026-12-22)."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from avc.agents import BuilderAgent, ResearchPlan
from avc.boardroom import BoardroomOrchestrator
from avc.config import Settings
from avc.llm import LocalLLMInvalidOutput, MockLLMClient, SprintDeadlineExceeded
from avc.models import BoardroomDecision, HumanRequestStatus, SprintMeeting, VentureType, utc_now
from avc.research import (
    _TITLE_ASKS_RE, STARTER_SUBREDDITS, LiveMarketDigest, MarketResearchScraper, MarketSignalItem,
    MockMarketResearchScraper, external_evidence_items)
from avc.state import StateStore
from avc.telegram_bot import TelegramController
from avc.treasury import TreasuryManager
from test_free_tool import C11A, CAPABILITIES, TITLE, _brief, _digest, _orch, _requests


class _Scraper(MockMarketResearchScraper):
    """Remembers where it was told to look when the reading started."""

    def gather_digest(self):
        self.looked_at = (list(self.subreddits), list(self.plugin_searches))
        return super().gather_digest()


class _LLM(MockLLMClient):
    plan: object = {"audiences": ["choir directors"], "why": "They pay for sheet music tools.",
                    "subreddits": ["r/choir"], "plugin_searches": ["Event Calendar!"]}
    asked: list[str] = []

    def generate_structured(self, *, response_model, prompt, **kwargs):
        if response_model is ResearchPlan:
            self.asked.append(prompt)
            if isinstance(self.plan, Exception):
                raise self.plan
            return ResearchPlan.model_validate(self.plan)
        return super().generate_structured(response_model=response_model, prompt=prompt, **kwargs)


def _company(tmp_path: Path, llm: _LLM) -> BoardroomOrchestrator:
    settings = Settings(_env_file=None, AVC_STATE_DIR=tmp_path / "state", AVC_DOCS_DIR=tmp_path / "docs",
                        AVC_DRY_RUN=True, AVC_RESEARCH_BUYER_COMMUNITIES_ENABLED=True)
    store = StateStore(tmp_path / "state", tmp_path / "docs")
    treasury = TreasuryManager(store, settings.allowed_vendors)
    return BoardroomOrchestrator(
        settings=settings, state_store=store, llm=llm, scraper=_Scraper(), treasury=treasury,
        telegram=TelegramController(bot_token="", chat_id="", state_store=store, treasury=treasury))


def _sprint(tmp_path: Path, llm: _LLM) -> tuple[_Scraper, SprintMeeting]:
    orch = _company(tmp_path, llm)
    return orch.scraper, orch.run_sprint()


def test_the_researcher_chooses_whom_to_listen_to_before_anything_is_read(tmp_path: Path) -> None:
    llm = _LLM()
    llm.asked = []
    scraper, sprint = _sprint(tmp_path, llm)
    assert scraper.looked_at == (["choir"], ["event calendar"])
    chosen = sprint.research_sources["audience"]
    assert chosen == "choir directors (r/choir) (plugin reviews: event calendar)"
    assert "Nothing yet." in llm.asked[0] and "customer_group" not in sprint.research_sources


def test_the_next_choice_sees_what_came_of_the_last_one(tmp_path: Path) -> None:
    llm = _LLM()
    llm.asked = []
    orch = _company(tmp_path, llm)
    orch.state_store.save_sprint(SprintMeeting(
        sprint_id="sprint_1", research_sources={"audience": "beekeepers (r/Beekeeping)"},
        outcome_summary="Postponed launch: only one person."))
    orch._choose_audience(SprintMeeting(sprint_id="sprint_2"), "[]", "")
    assert "beekeepers (r/Beekeeping) -> no decision: Postponed launch: only one person." in llm.asked[0]


def test_a_failed_choice_reads_a_mix_and_never_stops_the_sprint(tmp_path: Path) -> None:
    llm = _LLM()
    llm.plan = RuntimeError("provider down")
    scraper, sprint = _sprint(tmp_path, llm)
    assert scraper.looked_at == ([], []) and sprint.status == "completed"  # empty = the scraper's starter mix
    assert sprint.research_sources["audience"].startswith("a mix of everyone")
    llm.plan = LocalLLMInvalidOutput("the local model's answer did not fit the form")
    assert _sprint(tmp_path / "local", llm)[1].status == "completed"
    llm.plan = SprintDeadlineExceeded("out of time")
    assert _sprint(tmp_path / "late", llm)[1].status == "deadline"


def _reddit_scraper(handler, *subreddits: str) -> MarketResearchScraper:
    scraper = MarketResearchScraper(reddit_client_id="id", reddit_client_secret="secret", buyer_communities_enabled=True,
                                    transport=httpx.MockTransport(handler))
    scraper.subreddits = list(subreddits)
    return scraper


def test_each_chosen_subreddit_is_searched_and_its_posts_reach_the_researcher() -> None:
    asked: list[tuple[str, str]] = []

    def web(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/access_token":
            return httpx.Response(200, json={"access_token": "t"})
        if request.url.host != "oauth.reddit.com":
            return httpx.Response(503)
        sub = request.url.path.split("/")[2]
        asked.append((sub, request.url.params["t"]))
        if sub == "private":
            return httpx.Response(403)
        return httpx.Response(200, json={"data": {"children": [{"data": {
            "author": f"{sub}{n}", "subreddit": sub.upper(), "title": f"What do you use to plan rehearsals? {sub} {n}",
            "selftext": "I would pay for a tool. " * (sub == "choir") + "It takes me a whole evening every week. " * 14,
            "permalink": f"/r/{sub}/comments/{n}/"}} for n in range(20)]}})

    scraper = _reddit_scraper(web, "choir", "private", "Conducting")
    digest = scraper.gather_digest()
    assert asked == [("choir", "year"), ("private", "year"), ("Conducting", "year")]
    assert len(digest.audience_ids) == 40 and digest.source_status["pain_reddit"] == "partial"

    # a thread of many people and old posts used to leave them about 10 places, at the end where the text is cut
    digest.add_items([MarketSignalItem(
        source="pain_search", title="" if n else "AI tool forgets", summary="I need a tool that remembers.", author=f"dev{n}",
        url=f"https://news.ycombinator.com/item?id={n + 1}", tags=["hn", f"thread:hn:{n // 8}"]) for n in range(80)])
    picked = digest.select_pain_records(48)
    assert len({r.source_id for r in picked}) == 48 and all(r.source_id in digest.audience_ids for r in picked[:16])
    assert [("r/CHOIR" in r.tags) for r in picked[:16]] == [True, False] * 8  # in turn, whoever scores higher
    for limit in (1, 2, 8):
        assert len(digest.select_pain_records(limit)) == limit

    digest.add_items([MarketSignalItem(source="pain_search", title="Would pay for a tool",
                                       summary="I would pay for a tool and " * 300,
                                       author="endless", url="https://www.reddit.com/r/opera/comments/99/", tags=["r/opera"])])
    [endless] = [i.source_id for i in digest.items if i.author == "endless"]
    digest.audience_ids.add(endless)
    assert endless in [r.source_id for r in digest.select_pain_records(48)[:3]]
    alone = digest.to_prompt_text(48, max_chars=9216).split("Thread: ")[0].count("(https://www.reddit.com/")
    digest.add_items(external_evidence_items([{
        "quote": f"I lose {n} hours a week on seating plans. " * 8, "url": f"https://forum.example.org/t/x/5/{n}",
        "author": f"found{n}", "source": "muse", "fetched_at": utc_now().isoformat()} for n in range(1, 4)])[0])
    text = digest.to_prompt_text(48, max_chars=9216)  # what Muse found does not cost the chosen people their room
    assert text.count("(https://forum.example.org/") == 3
    assert text.split("Thread: ")[0].count("(https://www.reddit.com/") >= alone > 0
    digest.items = [i for i in digest.items if not i.author.startswith("found")]
    for room in (9216, 36_000):  # the local model's and the cloud's
        text = digest.to_prompt_text(48, max_chars=room)
        own, threads = text.index("Posts by the people you chose"), text.index("Thread: ")
        assert own < threads < room // 3 + 200  # nobody else loses their place to them
        assert text.count("reply, by its own author") >= 5
        assert "What do you use" in text[own:threads]
    assert len(digest.evidence_prompt_text(max_items=48, max_chars=7000)) > 6000  # the endless one is left out, not the rest

    digest.stale_ids = set(digest.audience_ids)  # shown for days already: no places of their own any more
    assert digest.select_pain_records(48)[0].source_id not in digest.audience_ids
    assert "Posts by the people you chose" not in digest.to_prompt_text(48)


@pytest.mark.parametrize("title, asks", [
    ("Is there an open source alternative to Calendly?", True), ("How do I invoice repeat clients?", True),
    ("What software do you use to track building maintenance?", True), ("What app do you use for a shared calendar?", True),
    ("Does anyone use a scheduling system?", True), ("Recommendations for a booking system", True),
    ("I created a free inventory spreadsheet for Etsy sellers", False), ("Launched: the easiest CRM", False),
    ("We\u2019ve just released a dashboard for shops", False), ("My cousin and I built a tool for choirs", False),
    ("News recap, week of 2 November", False), ("How much did your wedding cost?", False)])
def test_a_title_that_asks_is_told_from_an_advert(title: str, asks: bool) -> None:
    assert bool(_TITLE_ASKS_RE.search(title)) is asks


def test_posts_whose_title_asks_for_a_tool_come_before_news_and_adverts() -> None:
    def post(number: int, sub: str, title: str, text: str) -> MarketSignalItem:
        return MarketSignalItem(source="pain_search", title=title, summary=text, author=f"person{number}",
                                url=f"https://www.reddit.com/r/{sub}/comments/{number}/", tags=["reddit_oauth", f"r/{sub}"])

    asks = [post(1, "choir", "What do you use to keep attendance?", "Paper so far."),
            post(2, "choir", "Alternatives to spreadsheets for the seating plan?", "It is slow."),
            post(3, "bands", "I spend whole evenings sorting sheet music", "There must be a better way.")]
    # high scores: they say "would pay for" and "every week" somewhere
    others = [post(4, "choir", "Choir news recap, week of 2 November", "I would pay for this. We need it every week. " * 9),
              post(5, "opera", "Someone is suing my neighbour", "I would pay for a lawyer. I need help every day.")]
    adverts = [post(6, "opera", "I built an alternative to every choir app", "I would pay for it myself, we need it every week."),
               post(7, "opera", "The best tool for choirs", "Use code CHOIR for a discount. We need it every week.")]
    digest = LiveMarketDigest(items=adverts + others + asks)
    digest.audience_ids = {i.source_id for i in digest.items}
    digest.add_items([MarketSignalItem(  # popular posts by people nobody chose
        source="pain_search", title="I would pay for a sync tool", summary="We need it every week.", author=f"dev{n}",
        url=f"https://news.ycombinator.com/item?id={n}", score=50, tags=["hn"]) for n in range(1, 31)])

    def picked(places: int) -> list[str]:
        return [i.author for i in digest.select_pain_records(places * 3)[:places]]

    assert set(picked(3)) == {"person1", "person2", "person3"}
    # the rest still fills empty places, but not what record_disqualifier calls an advert
    assert set(picked(6)) == {f"person{n}" for n in range(1, 7)} and "person7" not in picked(7)
    assert len(digest.select_pain_records(48)) == 37  # nothing is lost: the adverts are among the ordinary posts


@pytest.mark.parametrize("trouble", [429, 503, httpx.ConnectTimeout("too slow")])
def test_a_reddit_that_is_down_or_says_slow_down_is_asked_once(trouble) -> None:
    searches: list[str] = []

    def reddit(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/access_token":
            return httpx.Response(200, json={"access_token": "t"})
        searches.append(request.url.path)
        if isinstance(trouble, Exception):
            raise trouble
        return httpx.Response(trouble)

    scraper = _reddit_scraper(reddit, "choir", "Conducting", "ChurchMusic")
    with httpx.Client(transport=httpx.MockTransport(reddit)) as client, pytest.raises(RuntimeError):
        scraper.fetch_reddit_oauth(client)
    assert searches == ["/r/choir/search"]


def test_slow_hacker_news_threads_do_not_cost_the_business_forums_their_turn(monkeypatch) -> None:
    scraper = _reddit_scraper(lambda request: httpx.Response(503))
    order: list[str] = []
    for name in ("fetch_plugin_reviews", "fetch_buyer_communities", "fetch_discourse_threads", "fetch_hn_pileon_threads"):
        monkeypatch.setattr(scraper, name, lambda *a, _name=name, **k: order.append(_name) or [])
    scraper.gather_digest()
    assert order[-1] == "fetch_hn_pileon_threads" and "fetch_buyer_communities" in order


def test_the_researcher_is_told_whom_it_chose(tmp_path: Path) -> None:
    llm = _LLM()
    prompts: list[str] = []
    real = llm.generate_grounded_text
    llm.generate_grounded_text = lambda **kw: prompts.append(kw["prompt"]) or real(**kw)
    _sprint(tmp_path, llm)
    assert "Whom you chose to listen to this sprint:" in prompts[0] and "choir directors (r/choir)" in prompts[0]


def test_an_invented_subreddit_falls_back_to_the_starter_mix() -> None:
    def reddit(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/access_token":
            return httpx.Response(200, json={"access_token": "t"})
        if request.url.path == "/r/nosuchplace/search":  # what Reddit does with an unknown name
            return httpx.Response(302, headers={"Location": "https://oauth.reddit.com/subreddits/search"})
        found = {"author": "ann", "subreddit": "excel", "title": "Is there a tool for this?", "permalink": "/r/excel/1/"}
        return httpx.Response(200, json={"data": {"children": [
            {"data": found if request.url.path == f"/r/{'+'.join(STARTER_SUBREDDITS)}/search" else {"title": "a subreddit"}}]}})

    scraper = _reddit_scraper(reddit, "nosuchplace")
    with httpx.Client(transport=httpx.MockTransport(reddit), follow_redirects=True) as client:
        assert [i.author for i in scraper.fetch_reddit_oauth(client)] == ["ann"]
    assert scraper.partial_errors["pain_reddit"] == [
        "'nosuchplace': no such subreddit", "read the starter subreddits instead"]


def test_a_plan_keeps_only_names_that_are_safe_in_an_address() -> None:
    plan = ResearchPlan(audiences=["a", "b", "c", "d"], plugin_searches=["Online Course", "???", "a", "b", "c"], subreddits=[
        "r/Teachers", "/r/choir/", "Teachers", "../admin", "a?x=1", "two words", "x", "é" * 5])
    assert (plan.audiences, plan.subreddits) == (["a", "b", "c"], ["Teachers", "choir"])
    assert plan.plugin_searches == ["online course", "a", "b"]
    with pytest.raises(ValueError):
        ResearchPlan(audiences=[])


def test_the_chosen_audience_reaches_the_owner_and_the_builder(tmp_path: Path) -> None:
    store, orch = _orch(tmp_path)
    decision = BoardroomDecision(
        action="launch_venture", venture_type=VentureType.DIGITAL_PRODUCT, title=TITLE, price_cents=0,
        thesis="Match bank lines to invoices.", product_capabilities=list(CAPABILITIES), target_audience="solo bookkeepers")
    orch._execute_decision(decision, SprintMeeting(sprint_id="spr"), research=_digest(),
                           brief=_brief(C11A).model_copy(update={"top_opportunity": TITLE}))
    [req] = _requests(store)
    assert "\nFor: solo bookkeepers\n" in req.why_needed
    req.status, req.resolved_at = HumanRequestStatus.RESOLVED, utc_now()
    store.upsert_human_request(req)

    seen: list[str] = []
    real = BuilderAgent.create_product_spec
    orch_builder = orch.registry.get(VentureType.DIGITAL_PRODUCT).builder
    orch_builder.create_product_spec = lambda **kw: seen.append(kw["target_audience"]) or real(orch_builder, **kw)
    orch.run_sprint()
    [venture] = store.load_ventures()
    assert venture.metadata["target_audience"] == "solo bookkeepers" == seen[0]
    assert orch._approval_gap(venture) == ""
