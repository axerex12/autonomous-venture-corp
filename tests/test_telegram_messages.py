"""Telegram messages read like a person wrote them, show what the owner must judge, and never log the bot token."""

import json
import logging
from pathlib import Path

import httpx

from avc.boardroom import SAME_PROBLEM_REQUEST
from avc.models import HumanRequest, HumanRequestCategory, SelfImprovementRecord, SprintMeeting
from avc.state import StateStore
from avc.telegram_bot import TelegramController, plain_outcome
from avc.treasury import TreasuryManager

POSTPONED = ("Postponed launch of 'AgentTrace-CLI': needs 2+ pain quotes found verbatim in distinct fetched source "
             "records by distinct authors, has 1 of 1 claimed. Queued as opp_a967fd21 (postponement 1/5). | "
             "Roster: Fired specialist DebateDuel_Builder; Hired specialist AgentTrace_Builder [build]")


def _controller(tmp_path: Path, monkeypatch, sent: list) -> TelegramController:
    def reply(self, request, *args, **kwargs):
        sent.append(json.loads(request.content)["text"] if request.method == "POST" else "")
        return httpx.Response(200, request=request, json={"ok": True, "result": []})
    monkeypatch.setattr(httpx.Client, "send", reply)
    store = StateStore(tmp_path / "state", tmp_path / "docs")
    return TelegramController(bot_token="123:secret", chat_id="42", state_store=store,
                              treasury=TreasuryManager(store, []), label="PR · ",
                              site_url="https://owner.github.io/repo/")


def test_outcomes_are_said_in_plain_words_and_unknown_ones_pass_through() -> None:
    assert plain_outcome(POSTPONED) == [
        "Idea: AgentTrace-CLI",
        "Not launched yet: I confirmed 1 of 1 complaints word for word in the original posts; I need at least 2, "
        "from different people.",
        "I'll look at it again later (try 1 of 5).",
        "Team: hired AgentTrace_Builder and let DebateDuel_Builder go.",
    ]
    assert plain_outcome("Killed venture ven_7ab6dc37 (DebateDuel).") == ["Stopped working on DebateDuel."]
    assert plain_outcome("Postponed launch of 'X': the same-problem match awaits the owner's approval (a model's "
                         "agreement never approves it)")[1].endswith("waiting for your OK on the match (see the "
                                                                     "request I sent you).")
    assert plain_outcome("Something new happened.") == ["Something new happened."]


def test_each_gate_count_is_named_for_what_it_counts() -> None:
    def why(reason: str) -> str:
        return plain_outcome(f"Postponed launch of 'X': {reason}")[1]
    same = "needs 2+ distinct sources by distinct authors stating the same specific problem, has {}"
    assert why(same.format(0)).endswith("nobody described the same specific problem; I need at least 2 different "
                                        "people who do.")
    assert "2 people, but not clearly" in why(same.format(2))  # never "only 2 ... need at least 2"
    assert "0 of 3 complaints word for word" in why("needs 2+ pain quotes found verbatim in distinct fetched source "
                                                     "records by distinct authors, has 0 of 3 claimed")
    assert "3 post(s) passed" in why("needs 2+ sources by distinct authors that each state their own open problem, "
                                     "has 3")


def test_roster_notes_that_are_not_hires_or_fires_are_kept() -> None:
    assert plain_outcome("Roster: Fired specialist A; Safety block: cannot retire protected core role QA_CRITIC; "
                         "Hired specialist B [build]") == [
        "Team: hired B and let A go.; Safety block: cannot retire protected core role QA_CRITIC"]
    assert plain_outcome("Roster: Cannot hire X: active specialists at cap (5/5)") == [
        "Team: Cannot hire X: active specialists at cap (5/5)"]
    assert plain_outcome("") == []


def test_the_sprint_update_has_the_label_the_outcome_and_the_site_link(tmp_path: Path, monkeypatch) -> None:
    sent: list = []
    tg = _controller(tmp_path, monkeypatch, sent)
    assert tg.send_sprint_digest(SprintMeeting(sprint_id="s1", status="completed", outcome_summary=POSTPONED),
                                 dry_run=True)
    text = sent[0]
    assert text.startswith("PR · Sprint done.\n\nIdea: AgentTrace-CLI\n")
    assert "Balance: $0.00." in text and text.endswith("Watch it: https://owner.github.io/repo/")
    assert "s1" not in text and "LLM calls" not in text  # internal ids and counters stay on the dashboard


def test_a_match_request_shows_each_persons_own_words_and_link(tmp_path: Path, monkeypatch) -> None:
    sent: list = []
    tg = _controller(tmp_path, monkeypatch, sent)
    req = HumanRequest(request_id="req_1", category=HumanRequestCategory.APPROVAL, title="Confirm the match",
                       dedupe_key=f"{SAME_PROBLEM_REQUEST}:abc",
                       why_needed="Both say they cannot focus.", instructions="Read both posts.",
                       metadata={"sentences": [{"quote": "I can't focus " * 40, "url": "https://news.ycombinator.com/item?id=1"},
                                               {"quote": "Same here", "url": "https://news.ycombinator.com/item?id=2"}]})
    tg.send_human_request_alert(req)
    text = sent[0]
    assert "What they wrote:" in text and '"Same here"\n  https://news.ycombinator.com/item?id=2' in text
    assert text.count("I can't focus") < 40  # one long quote is cut, the message stays readable
    assert text.endswith("Yes: /resolve req_1\nNo: /decline req_1\n(add a note after the id if you like)")
    sent.clear()
    tg.send_human_request_alert(req.model_copy(update={"dedupe_key": "ceo_help:anything"}))
    assert "What they wrote" not in sent[0]  # a model-written request cannot show quotes or links as evidence
    sent.clear()
    tg.send_human_request_alert(req.model_copy(update={"dedupe_key": "ceo_help:x", "why_needed": "w" * 6000}))
    assert len(sent[0]) <= 4096 and sent[0].endswith("/decline req_1\n(add a note after the id if you like)")


def test_the_self_improve_alert_says_practice_only_for_a_dry_run(tmp_path: Path, monkeypatch) -> None:
    sent: list = []
    tg = _controller(tmp_path, monkeypatch, sent)
    base = dict(improvement_id="imp_1", goal="g", title="t", branch_name="b", files_changed=["a.py"])
    tg.send_self_improve_pr_alert(SelfImprovementRecord(status="pr_opened", pr_url="", **base))
    tg.send_self_improve_pr_alert(SelfImprovementRecord(status="dry_run_passed", **base))
    assert "Practice run" not in sent[0] and "pull request was opened" in sent[0]
    assert "Practice run: the tests passed" in sent[1]


def test_the_bot_token_never_reaches_the_logs(caplog) -> None:
    caplog.set_level(logging.INFO, logger="httpx")
    logging.getLogger("httpx").info('HTTP Request: %s %s "%s"', "POST",
                                    "https://api.telegram.org/bot123456:AAH-secret/sendMessage", "HTTP/1.1 200 OK")
    logging.getLogger("httpx").info("HTTP Request: GET https://api.github.com/repos/o/bottle/x")
    assert "AAH-secret" not in caplog.text and "api.telegram.org/bot<hidden>/sendMessage" in caplog.text
    assert "/repos/o/bottle/x" in caplog.text  # other URLs are left alone


def test_key_requests_point_at_env_on_this_pc_and_at_github_in_the_cloud(tmp_path: Path) -> None:
    from avc.boardroom import BoardroomOrchestrator
    from avc.config import Settings
    from avc.llm import MockLLMClient

    def where(backend: str) -> str:
        settings = Settings(AVC_LLM_BACKEND=backend, AVC_DRY_RUN=True, AVC_ROOT_DIR=tmp_path,
                            AVC_STATE_DIR=tmp_path / "state", AVC_DOCS_DIR=tmp_path / "docs", GITHUB_REPO_SLUG="o/r")
        store = StateStore(tmp_path / "state", tmp_path / "docs")
        treasury = TreasuryManager(store, [])
        tg = TelegramController(bot_token="", chat_id="", state_store=store, treasury=treasury)
        return BoardroomOrchestrator(settings=settings, state_store=store, llm=MockLLMClient(), treasury=treasury,
                                     telegram=tg)._secrets_url()
    assert where("local").startswith("the .env file") and "github.com" not in where("local")
    assert where("cloud") == "https://github.com/o/r/settings/secrets/actions"


def test_every_sprint_update_lists_the_open_questions(tmp_path: Path, monkeypatch) -> None:
    sent: list = []
    tg = _controller(tmp_path, monkeypatch, sent)
    for n in range(7):
        tg.state_store.create_or_get_open_request(dedupe_key=f"q{n}", category=HumanRequestCategory.APPROVAL,
                                                  title=f"Question {n}?", why_needed="w", instructions="i")
    first = tg.state_store.load_human_requests()[0].request_id
    tg.send_sprint_digest(SprintMeeting(sprint_id="s1", status="completed", outcome_summary=POSTPONED), dry_run=True)
    assert "Waiting for your answer (7):" in sent[0] and sent[0].count("/resolve") == 5
    assert f"Question 0?\n  Yes: /resolve {first}  No: /decline {first}" in sent[0]
