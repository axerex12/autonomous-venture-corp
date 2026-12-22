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
from avc.research import STARTER_SUBREDDITS, MarketResearchScraper, MockMarketResearchScraper
from avc.state import StateStore
from avc.telegram_bot import TelegramController
from avc.treasury import TreasuryManager
from tests.test_free_tool import C11A, CAPABILITIES, TITLE, _brief, _digest, _orch, _requests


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


def test_an_invented_subreddit_falls_back_to_the_starter_mix() -> None:
    def reddit(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/access_token":
            return httpx.Response(200, json={"access_token": "t"})
        if request.url.path == "/r/nosuchplace/search":  # what Reddit does with an unknown name
            return httpx.Response(302, headers={"Location": "https://oauth.reddit.com/subreddits/search"})
        found = {"author": "ann", "subreddit": "excel", "title": "Is there a tool for this?", "permalink": "/r/excel/1/"}
        return httpx.Response(200, json={"data": {"children": [
            {"data": found if request.url.path == f"/r/{'+'.join(STARTER_SUBREDDITS)}/search" else {"title": "a subreddit"}}]}})

    scraper = MarketResearchScraper(reddit_client_id="id", reddit_client_secret="secret", buyer_communities_enabled=True)
    scraper.subreddits = ["nosuchplace"]
    with httpx.Client(transport=httpx.MockTransport(reddit), follow_redirects=True) as client:
        assert [i.author for i in scraper.fetch_reddit_oauth(client)] == ["ann"]
    assert "r/nosuchplace: HTTP 404" in scraper.partial_errors["pain_reddit"][0]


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
