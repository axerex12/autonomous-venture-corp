"""Owner's decision, 2026-12-23: one product at a time that the agents pick themselves, without demand evidence. It is
free or at most $19, must pass QA, and goes online only after the owner tried it and said yes."""
from __future__ import annotations

import base64
import functools
import json
import shutil
import tempfile
from datetime import timedelta
from pathlib import Path

import httpx
import pytest

from avc.agents import ProductSpec
from avc.artifact_vault import lock
from avc.boardroom import BoardroomOrchestrator
from avc.checkout_integrity import is_free_choice
from avc.config import Settings
from avc.funnel import single_file_page
from avc.llm import MOCK_PRODUCT_CAPABILITIES, MockLLMClient
from avc.models import (
    BoardroomDecision, HumanRequestStatus, SprintMeeting, VenturePhase, VentureRecord, VentureStatus, VentureType,
    utc_now,
)
from avc.orchestration.demand_gate import (
    FREE_CHOICE_REQUEST, FREE_CHOICE_WISH, demand_approval_gap, demand_approval_record, free_choice_evidence,
)
from avc.portfolio import evaluate_allocation
from avc.research import MockMarketResearchScraper
from avc.state import StateStore
from avc.telegram_bot import TelegramController
from avc.treasury import TreasuryManager

PICK = dict(title="Moss Kingdom", thesis="Grow a tiny kingdom on a stone.", target_audience="people on a coffee break",
            product_capabilities=list(MOCK_PRODUCT_CAPABILITIES), price_cents=0)
WISH = dict(action="request_human_help", title="Tide Radio", thesis="A phone app that plays the sea near you.",
            help_title="a Google Play account", help_why="It has to run while the phone is locked.",
            help_instructions="1. Open the account (price unknown).")


class _LLM(MockLLMClient):
    """The CEO's free picks come from `picks`, in order; the last one repeats."""

    def __init__(self, *picks: dict, **kwargs) -> None:
        super().__init__(**kwargs)
        self.picks, self.prompts = list(picks) or [PICK], []

    def generate_structured(self, *, response_model, prompt, **kwargs):
        if response_model is BoardroomDecision and "CEO of the studio" in prompt:
            self.prompts.append(prompt)
            pick = self.picks.pop(0) if len(self.picks) > 1 else self.picks[0]
            if isinstance(pick, Exception):
                raise pick
            return BoardroomDecision(**{"action": "launch_venture", **pick})
        return super().generate_structured(response_model=response_model, prompt=prompt, **kwargs)


def _company(tmp_path: Path, llm: MockLLMClient, **env) -> tuple[StateStore, BoardroomOrchestrator]:
    settings = Settings(_env_file=None, AVC_STATE_DIR=tmp_path / "state", AVC_DOCS_DIR=tmp_path / "docs",
                        **{"AVC_DRY_RUN": True, "AVC_FREE_CHOICE_ENABLED": True, "AVC_ENABLE_PLAYWRIGHT_CHECK": False,
                           **env})
    store = StateStore(tmp_path / "state", tmp_path / "docs")
    treasury = TreasuryManager(store, settings.allowed_vendors)
    return store, BoardroomOrchestrator(
        settings=settings, state_store=store, llm=llm, scraper=MockMarketResearchScraper(), treasury=treasury,
        telegram=TelegramController(bot_token="", chat_id="", state_store=store, treasury=treasury, dry_run=True))


def _questions(store: StateStore) -> list:
    return [r for r in store.load_human_requests() if r.dedupe_key.startswith(FREE_CHOICE_REQUEST)]


def _answer(store: StateStore, status: HumanRequestStatus, reply: str = "") -> None:
    [req] = [r for r in _questions(store) if r.status == HumanRequestStatus.OPEN]
    req.status, req.resolved_at, req.human_reply = status, utc_now(), reply
    store.upsert_human_request(req)


@functools.cache  # about 14 seconds: QA tries every promise in a real browser
def _built(price: int) -> tuple[tempfile.TemporaryDirectory, list[str]]:
    folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
    store, orch = _company(Path(folder.name), _LLM({**PICK, "price_cents": price}))
    for _ in range(5):
        orch.run_sprint()
        if _questions(store):
            return folder, list(orch.telegram.suppressed)
    pytest.fail(store.load_ventures()[0].qa_feedback)


def _finished(tmp_path: Path, price: int = 0) -> tuple[StateStore, BoardroomOrchestrator]:
    """A company whose free choice passed QA and waits for the owner."""
    folder = _built(price)[0].name
    shutil.copytree(folder, tmp_path, dirs_exist_ok=True)
    ventures = tmp_path / "state" / "ventures.json"
    old, new = (json.dumps(str(p))[1:-1] for p in (folder, tmp_path))
    ventures.write_text(ventures.read_text(encoding="utf-8").replace(old, new), encoding="utf-8")
    return _company(tmp_path, _LLM({**PICK, "price_cents": price}))


def test_the_team_pitches_and_starts_its_own_idea_without_any_evidence(tmp_path: Path) -> None:
    llm = _LLM()
    store, orch = _company(tmp_path, llm)
    sprint = orch.run_sprint()
    [venture] = store.load_ventures()
    assert is_free_choice(venture.metadata) and venture.metadata["allocation_bucket"] == "wildcard"
    assert venture.status == VentureStatus.BUILDING and venture.phase == VenturePhase.BUILD_CORE
    assert len(sprint.messages) == len(orch.debaters) and sprint.messages[0].summary in llm.prompts[0]
    assert not sprint.research_brief  # its own idea, so no research was needed


def test_it_is_off_unless_the_owner_turned_it_on(tmp_path: Path) -> None:
    store, orch = _company(tmp_path, _LLM(), AVC_FREE_CHOICE_ENABLED=False)
    orch.run_sprint()
    assert not any(is_free_choice(v.metadata) for v in store.load_ventures())


@pytest.mark.parametrize("price", [0, 500])
def test_nothing_goes_online_before_the_owner_tried_it_and_said_yes(tmp_path: Path, price: int) -> None:
    store, orch = _finished(tmp_path, price)
    [venture] = store.load_ventures()
    assert venture.status == VentureStatus.AWAITING_HUMAN and not venture.published_url
    assert any("Try it:" in m for m in _built(price)[1])
    venture.created_at -= timedelta(days=2)
    store.upsert_venture(venture)
    assert orch.run_sprint().research_brief  # the owner is asked once, the slot stays taken, ordinary sprints go on
    assert len(_questions(store)) == 1 and not (store.docs_dir / "products" / venture.slug).exists()
    _answer(store, HumanRequestStatus.RESOLVED)
    orch.run_sprint()
    venture = next(v for v in store.load_ventures() if v.venture_id == venture.venture_id)
    assert (venture.status, venture.price_cents) == (VentureStatus.PUBLISHED, price), venture.qa_feedback


def test_a_yes_that_says_kill_is_a_no(tmp_path: Path) -> None:
    store, orch = _finished(tmp_path)
    [venture] = store.load_ventures()
    _answer(store, HumanRequestStatus.RESOLVED, "kill it")
    assert orch._ask_to_try(venture)  # answered while the sprint runs
    orch.run_sprint()
    venture = store.load_ventures()[0]
    assert venture.status == VentureStatus.KILLED and not venture.published_url


def test_the_page_the_owner_approved_is_not_rewritten_later(tmp_path: Path) -> None:
    store, orch = _finished(tmp_path, 500)
    _answer(store, HumanRequestStatus.RESOLVED, "love it")
    orch.run_sprint()
    [venture] = store.load_ventures()
    decision = BoardroomDecision(action="run_growth_experiment", target_venture_id=venture.venture_id)
    assert "CRO refused" in orch._execute_decision(decision, SprintMeeting(sprint_id="s"))


def test_a_launch_that_was_cut_off_goes_on_in_the_next_sprint(tmp_path: Path, monkeypatch) -> None:
    store, orch = _finished(tmp_path)
    [venture] = store.load_ventures()
    store.save_human_requests([])
    venture.status, venture.phase = VentureStatus.QA_REVIEW, VenturePhase.LAUNCH_PAGE
    store.upsert_venture(venture)
    orch.run_sprint()
    assert store.load_ventures()[0].status == VentureStatus.AWAITING_HUMAN and len(_questions(store)) == 1


def test_a_yes_covers_only_the_product_the_owner_tried(tmp_path: Path) -> None:
    store, orch = _finished(tmp_path)
    [venture] = store.load_ventures()
    _answer(store, HumanRequestStatus.RESOLVED)
    assert orch._ask_to_try(venture) == ""
    page = Path(venture.artifact_dir) / "index.html"
    page.write_text(page.read_text(encoding="utf-8") + "<p>new</p>", encoding="utf-8")
    assert "to try" in orch._ask_to_try(venture) and len(_questions(store)) == 2


def test_a_no_drops_it_and_the_next_pitch_hears_why(tmp_path: Path) -> None:
    store, orch = _finished(tmp_path)
    _answer(store, HumanRequestStatus.DECLINED, "The moss is too slow")
    orch.run_sprint()
    [venture, *others] = store.load_ventures()
    assert venture.status == VentureStatus.KILLED and not any(is_free_choice(v.metadata) for v in others)  # 1 a day
    venture.created_at -= timedelta(days=2)
    store.upsert_venture(venture)
    orch.llm.picks = [{**PICK, "title": "Echo Auction"}]
    assert orch._free_choice_idea(SprintMeeting(sprint_id="s")).title == "Echo Auction"
    assert "The moss is too slow" in orch.llm.prompts[-1]


@pytest.mark.parametrize("bad", [
    {"title": ""}, {"product_capabilities": ["sends you reminders by email every single day"] * 2},
    {"product_capabilities": []}])
def test_an_impossible_pick_gets_one_more_try(tmp_path: Path, bad: dict) -> None:
    llm = _LLM({**PICK, **bad}, PICK)
    _, orch = _company(tmp_path, llm)
    assert orch._free_choice_idea(SprintMeeting(sprint_id="s")).title == PICK["title"]
    assert "is not possible" in llm.prompts[1]


def _wishes(store: StateStore) -> list:
    return [r for r in store.load_human_requests() if r.dedupe_key.startswith(f"{FREE_CHOICE_WISH}:")]


def test_an_idea_that_needs_the_owner_becomes_a_question_and_nothing_else(tmp_path: Path) -> None:
    store, orch = _company(tmp_path, _LLM({**WISH, "help_instructions": "x" * 9000, "help_why": "y" * 9000,
                                           "spend_vendor": "gemini_api", "spend_amount_cents": 500,
                                           "hire_specialist_name": "Sea Expert"}))
    sprint = orch.run_sprint()
    [wish] = _wishes(store)
    assert wish.title == "Tide Radio: a Google Play account" and store.load_ventures() == []
    assert (sprint.decision.spend_amount_cents, sprint.decision.hire_specialist_name) == (0, "")
    [alert] = [m for m in orch.telegram.suppressed if "I need you: Tide Radio" in m]
    assert "Never put a password or key in your note" in alert and f"/decline {wish.request_id}" in alert


def test_the_team_builds_something_itself_while_it_waits_for_an_answer(tmp_path: Path) -> None:
    store, orch = _company(tmp_path, _LLM(WISH, {**WISH, "title": "Moss Vinyl"}, PICK))
    orch.run_sprint()
    assert orch.run_sprint().decision.title == PICK["title"]
    [venture] = store.load_ventures()
    assert is_free_choice(venture.metadata) and len(_wishes(store)) == 1
    assert "Tide Radio: a Google Play account: no answer yet" in orch.llm.prompts[1]
    assert "choose what you can make by yourselves" in orch.llm.prompts[2]


@pytest.mark.parametrize("status, reply, heard", [
    (HumanRequestStatus.RESOLVED, "account is ready", "yes. account is ready"),
    (HumanRequestStatus.RESOLVED, "kill it", "no. kill it"), (HumanRequestStatus.DECLINED, "too expensive", "no. too expensive")])
def test_the_team_hears_the_answer_and_never_asks_again(tmp_path: Path, status, reply: str, heard: str) -> None:
    store, orch = _company(tmp_path, _LLM(WISH))
    orch.run_sprint()
    [wish] = _wishes(store)
    wish.status, wish.human_reply, wish.created_at = status, reply, utc_now() - timedelta(days=2)
    store.upsert_human_request(wish)
    assert orch._free_choice_idea(SprintMeeting(sprint_id="s")) is None
    assert heard in orch.llm.prompts[1]
    orch.llm.picks = [{**WISH, "title": "Moss Vinyl"}]
    assert orch._free_choice_idea(SprintMeeting(sprint_id="s")).help_title == "Moss Vinyl: a Google Play account"


def test_a_question_that_does_not_say_what_is_needed_is_not_sent(tmp_path: Path) -> None:
    _, orch = _company(tmp_path, _LLM({**WISH, "help_instructions": ""}, PICK))
    assert orch._free_choice_idea(SprintMeeting(sprint_id="s")).title == PICK["title"]


def test_a_failed_pick_costs_nothing_but_an_ordinary_sprint(tmp_path: Path) -> None:
    store, orch = _company(tmp_path, _LLM(RuntimeError("provider down")))
    assert orch.run_sprint().research_brief
    assert not any(is_free_choice(v.metadata) for v in store.load_ventures())


def test_only_the_idea_is_taken_from_the_pick_and_the_price_is_capped(tmp_path: Path) -> None:
    _, orch = _company(tmp_path, _LLM({**PICK, "price_cents": 9900, "hire_specialist_name": "Moss Expert",
                                       "spend_vendor": "gemini_api", "spend_amount_cents": 500}))
    pick = orch._free_choice_idea(SprintMeeting(sprint_id="s"))
    assert (pick.price_cents, pick.hire_specialist_name, pick.spend_amount_cents) == (1900, "", 0)


def test_the_ceo_cannot_use_the_free_slot_for_an_ordinary_idea(tmp_path: Path) -> None:
    store, orch = _company(tmp_path, _LLM())
    decision = BoardroomDecision(action="launch_venture", **{**PICK, "price_cents": 900},
                                 rationale="free_choice: the team's own free choice")
    outcome = orch._execute_decision(decision, SprintMeeting(sprint_id="s"))
    assert outcome.startswith("Postponed launch") and store.load_ventures() == []


def test_the_ceo_cannot_kill_what_the_owner_is_trying(tmp_path: Path) -> None:
    store, orch = _finished(tmp_path)
    [venture] = store.load_ventures()
    decision = BoardroomDecision(action="kill_venture", target_venture_id=venture.venture_id)
    assert orch._execute_decision(decision, SprintMeeting(sprint_id="s")).startswith("Refused to kill")


@pytest.mark.parametrize("edit", [
    lambda v: setattr(v, "price_cents", 900), lambda v: setattr(v, "venture_type", VentureType.MICRO_SAAS),
    lambda v: v.metadata["demand_evidence"]["free_choice"].update(price_cents=2900)])
def test_the_approval_covers_only_the_product_that_was_picked(tmp_path: Path, edit) -> None:
    store, orch = _company(tmp_path, _LLM({**PICK, "price_cents": 500}))
    orch.run_sprint()
    [venture] = store.load_ventures()
    assert demand_approval_gap(venture) == ""
    edit(venture)
    assert demand_approval_gap(venture)


@pytest.mark.parametrize("price", [2900, 0])  # too expensive; free without the mark that keeps it free
def test_a_price_outside_the_owners_limits_is_refused_even_with_a_valid_record(tmp_path: Path, price: int) -> None:
    store, orch = _company(tmp_path, _LLM())
    orch.run_sprint()
    [venture] = store.load_ventures()
    venture.price_cents = price
    evidence = free_choice_evidence("Moss", "Moss.", price, PICK["product_capabilities"])
    evidence.pop("free_tool", None)
    venture.metadata.update(demand_evidence=evidence,
                            demand_approval=demand_approval_record(venture.venture_id, evidence))
    assert "at most $19" in demand_approval_gap(venture)


def test_a_plan_with_gaps_takes_what_the_pick_already_says(tmp_path: Path) -> None:
    class Forgetful(_LLM):
        def generate_structured(self, *, response_model, **kwargs):
            answer = super().generate_structured(response_model=response_model, **kwargs)
            if response_model is ProductSpec:
                answer.buyer, answer.features, answer.acceptance_criteria = "", [], []
            return answer

    store, orch = _company(tmp_path, Forgetful())
    orch.run_sprint()
    [venture] = store.load_ventures()
    assert venture.metadata["spec_blocking_gaps"] == [] and venture.spec["buyer"] == PICK["target_audience"]


def test_a_refused_plan_is_made_again_and_built_in_the_same_sprint(tmp_path: Path) -> None:
    class Forgetful(_LLM):  # Fairground Echoes, 2026-12-23: the first plan left these two empty
        plans: list = []

        def generate_structured(self, *, response_model, prompt, **kwargs):
            answer = super().generate_structured(response_model=response_model, prompt=prompt, **kwargs)
            if response_model is ProductSpec:
                self.plans = [*self.plans, prompt]
                if len(self.plans) == 1:
                    answer.defensible_reason_to_buy = answer.measurable_outcome = ""
            return answer

    llm = Forgetful()
    store, orch = _company(tmp_path, llm, AVC_PHASES_PER_SPRINT=2)
    orch.run_sprint()
    assert len(store.load_ventures()[0].metadata["spec_blocking_gaps"]) == 2
    orch.run_sprint()
    [venture] = store.load_ventures()
    assert len(llm.plans) == 2 and "measurable outcome missing" in llm.plans[1]
    assert (venture.phase, venture.status) == (VenturePhase.BUILD_POLISH, VentureStatus.BUILDING)
    assert not venture.metadata.get("spec_blocked") and store.load_human_requests() == []


def test_a_plan_that_keeps_failing_is_dropped_without_asking_the_owner(tmp_path: Path) -> None:
    store, orch = _company(tmp_path, _LLM())
    orch.run_sprint()
    for tries in (1, 2, 3):
        [venture] = store.load_ventures()
        venture.phase = VenturePhase.BUILD_CORE
        orch._mark_spec_blocked(venture, ["buyer unresolved"], immediate=True)
        assert venture.phase == (VenturePhase.SPEC if tries < 3 else VenturePhase.BUILD_CORE)
        store.upsert_venture(venture)
    assert venture.status == VentureStatus.KILLED and store.load_human_requests() == []


def test_free_choices_never_use_up_the_room_of_ideas_with_evidence(tmp_path: Path) -> None:
    store, orch = _company(tmp_path, _LLM())
    orch.run_sprint()
    [venture] = store.load_ventures()
    for status in (VentureStatus.PUBLISHED, VentureStatus.AWAITING_HUMAN, VentureStatus.BUILDING):
        mine = [venture.model_copy(update={"venture_id": f"ven_{n}", "status": status}) for n in range(8)]
        decision = evaluate_allocation(venture_type="digital_product", evidence_level="active_search", ventures=mine)
        assert decision.allowed and decision.window_size == 0, decision.reasons


def test_a_full_portfolio_does_not_close_the_free_choice_slot(tmp_path: Path) -> None:
    store, orch = _company(tmp_path, _LLM())
    for n in range(5):
        store.upsert_venture(VentureRecord(venture_id=f"ven_{n}", title=f"Invoice tool {n}", thesis="t", dry_run=True,
                                           venture_type=VentureType.DIGITAL_PRODUCT, status=VentureStatus.PUBLISHED))
    orch.run_sprint()
    assert is_free_choice(store.load_ventures()[-1].metadata)


def test_an_unapproved_free_choice_is_never_stored_in_the_open(tmp_path: Path) -> None:
    store, _ = _finished(tmp_path)
    [venture] = store.load_ventures()
    assert lock(store, "") == [venture.venture_id] and not list(store.artifacts_dir.glob("*.zip"))
    assert lock(store, "k" * 32) == [] and (store.artifacts_dir / f"{venture.venture_id}.zip.enc").is_file()


def test_without_a_private_place_for_the_files_nothing_starts(tmp_path: Path) -> None:
    _, orch = _company(tmp_path, _LLM(), AVC_ARTIFACT_VAULT_READY=False)
    orch.settings.dry_run = False
    assert not orch._free_choice_slot_open()


def test_the_try_out_file_holds_the_whole_product_and_nothing_else(tmp_path: Path) -> None:
    (tmp_path / "secret.txt").write_text("private", encoding="utf-8")
    root = tmp_path / "product"
    (root / "js").mkdir(parents=True)
    (root / "js" / "app.js").write_text("run('</script>')", encoding="utf-8")
    (root / "styles.css").write_text("b{}", encoding="utf-8")
    (root / "index.html").write_text(
        '<link rel="stylesheet" href="styles.css"><script defer src="js/app.js?v=2"></script><img src="../secret.txt">'
        '<img src="missing.png"><a href="styles.css">x</a><script src="https://example.com/x.js"></script>',
        encoding="utf-8")
    page = single_file_page(root)
    code = base64.b64encode(b"run('</script>')").decode()
    assert f'<script defer src="data:text/javascript;base64,{code}">' in page
    assert f'href="data:text/css;base64,{base64.b64encode(b"b{}").decode()}"' in page
    assert all(kept in page for kept in ('src="../secret.txt"', 'src="missing.png"', '<a href="styles.css">',
                                         'src="https://example.com/x.js"'))


@pytest.mark.parametrize("status, asked", [(200, 1), (500, 0)])
def test_the_question_follows_only_after_the_file_arrived(tmp_path: Path, monkeypatch, status: int, asked: int) -> None:
    store, orch = _finished(tmp_path)
    [venture] = store.load_ventures()
    store.save_human_requests([])
    sent = []

    def request(self, method, url, **kwargs):
        sent.append((url.rsplit("/", 1)[-1], kwargs))
        return httpx.Response(status, json={"ok": True}, request=httpx.Request(method, url))

    monkeypatch.setattr(httpx.Client, "request", request)
    orch.settings.dry_run = orch.telegram.dry_run = False
    orch.telegram.bot_token, orch.telegram.chat_id = "1:test", "7"
    orch._ask_to_try(venture)
    assert sent[0][0] == "sendDocument" and sent[0][1]["data"]["chat_id"] == "7"
    assert len(_questions(store)) == asked == len(sent) - 1
    venture.created_at -= timedelta(days=2)
    store.upsert_venture(venture)
    assert orch._find_ready_human_venture() is None and not orch._free_choice_slot_open()  # other sprints go on
    if not asked:
        venture.metadata["tryout_unsent_at"] = (utc_now() - timedelta(days=1)).isoformat()
        store.upsert_venture(venture)
        assert orch._find_ready_human_venture().venture_id == venture.venture_id


def test_a_live_question_is_never_asked_without_the_file(tmp_path: Path) -> None:
    store, orch = _finished(tmp_path)  # Telegram is not set up here
    [venture] = store.load_ventures()
    store.save_human_requests([])
    orch.settings.dry_run = False
    assert "could not send" in orch._ask_to_try(venture) and _questions(store) == []


def test_an_approved_free_product_needs_no_payment_key(tmp_path: Path) -> None:
    store, orch = _finished(tmp_path)
    _answer(store, HumanRequestStatus.RESOLVED)
    orch.settings.dry_run = False
    assert orch._missing_publish_secrets(VentureType.DIGITAL_PRODUCT) and orch._find_ready_human_venture()
