"""Stage 7H.7: an unreliable same-problem judgement fails safely.

Both author orders are asked; at least one answer must pass every check on its own, including describing each
author from that author's own record, and the other must not call them different problems (the owner's choice,
2026-12-12). Even then the match is only a proposal: the owner must approve those exact sentences. Records are the
7H.2 CALIBRATION cases C02, C11 and C15 (public HN posts), never the frozen 7H.4 held-out set; the judge answers
below are the ones qwen2.5:14b actually gave in the 7H.6 calibration run.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from avc.agents import ResearchBrief, ResearcherAgent
from avc.boardroom import (
    SAME_PROBLEM_REQUEST, BoardroomOrchestrator, demand_approval_gap, demand_approval_record, match_key,
    verify_demand_evidence,
)
from avc.config import Settings
from avc.llm import LocalLLMInvalidOutput, MockLLMClient
from avc.models import (
    BoardroomDecision, CompetitorClaim, HumanRequestCategory, HumanRequestStatus, ProblemMatchJudgement, SprintMeeting,
    VenturePhase, VentureRecord, VentureType, utc_now,
)
from avc.research import CompetitorEvidence, LiveMarketDigest, MarketSignalItem
from avc.state import StateStore
from avc.telegram_bot import TelegramController
from avc.treasury import TreasuryManager
from _fit import CAPABILITIES, FIT, SAME, OWNER_REQUEST_ID, owner_approves  # noqa: E402
from test_evidence_qualification import CITED, POSTS  # noqa: E402  (C11 and C15 records)

C02A, C02B = "hn-50287623", "hn-50144561"  # genuine: both lost their freelance/contract income to LLMs
C11A, C11B = "hn-50773852", "hn-50699863"  # genuine: locked out of an account by a failing second factor
C15A, C15B = "hn-50377668", "hn-50186510"  # different: CVE review workload vs untrustworthy AI security tools
RECORDS = {
    C02A: ("u-50287623", "Ask HN: Help My Sanity",
           "I have been applying for jobs since this year, and I have been hanging in by the threads. For the past 7 "
           "years I have been doing freelance work, and it's been great until the AI boom. I am a software developer "
           "with 13 years of experience, and this year is the first time I am getting frustrated with my career."),
    C02B: ("u-50144561", "Ask HN: A plea to help me help my father",
           "However, I cannot afford to do this. I did odd jobs here and there, but the kind of small-time contract "
           "work I dabbled in has dried up with the advent of LLMs, and my own savings are insufficient. I would be "
           "incredibly grateful to be given a job opportunity with remote, flexible hours."),
    **{s: POSTS[s] for s in (C11A, C11B, C15A, C15B)},
}
SENTENCES = {
    C02A: "For the past 7 years I have been doing freelance work, and it's been great until the AI boom.",
    C02B: "I did odd jobs here and there, but the kind of small-time contract work I dabbled in has dried up with the "
          "advent of LLMs, and my own savings are insufficient.",
    **{s: CITED[s] for s in (C11A, C11B, C15A, C15B)},
}
# per-author readings a careful judge could give, each in that author's own words
READS = {
    C11A: ("sign in to my Microsoft 365 tenant admin account", "get back into the locked tenant admin account"),
    C11B: ("login to GitHub with SMS codes", "get back into GitHub after being logged out"),
    C02A: ("keep doing freelance work as a software developer", "freelance work that pays again"),
    C02B: ("find small-time contract work", "a job opportunity with remote, flexible hours"),
}
SHARED = "get back into one's own account when the second login factor fails"


def _digest() -> LiveMarketDigest:
    return LiveMarketDigest(source_status={"pain_search": "ok"}, items=[
        MarketSignalItem(source="pain_search", title=title, summary=text, author=author,
                         url=f"https://news.ycombinator.com/item?id={sid[3:]}")
        for sid, (author, title, text) in RECORDS.items()])


SID = {s: next(k for k, v in _digest().evidence_sources()[s].sentences().items() if v["text"] == SENTENCES[s])
       for s in RECORDS}


def _brief(*sources: str) -> ResearchBrief:
    return ResearchBrief(
        summary="s", top_opportunity="t", recommended_venture_type="digital_product", target_audience="a",
        competitors=[CompetitorClaim(name="Bonsai", url="https://www.hellobonsai.com/pricing")],
        pain_quotes=[{"source_id": s, "sentence_id": SID[s], "why_unmet_need": "x", "demand_type": "unresolved_problem"}
                     for s in sources])


def _verified(claims):
    return [CompetitorEvidence(name=c.name, url=c.url, status="verified") for c in claims]


def _judge(reads=None, calls=None, per_call=None, **fields):
    """A comparison answer per call. reads: source id -> (task, desired_outcome), default that author's sentence;
    per_call: call number (0 = first order, 1 = reversed) -> field changes for that call only."""
    seen = calls if calls is not None else []

    def judge(quotes):
        changes = (per_call or {}).get(len(seen), {})
        seen.append([q["sentence_id"] for q in quotes])
        read = lambda q: (reads or {}).get(q["source_id"], (q["quote"], q["quote"]))  # noqa: E731
        return ProblemMatchJudgement.model_validate({
            "authors": [{"sentence_id": q["sentence_id"], "evidence": q["quote"], "actor": "the author",
                         "task": read(q)[0], "desired_outcome": read(q)[1], "obstacle": "o", "manifestation": "m"}
                        for q in quotes],
            **SAME, "shared_problem": SHARED, "authors_with_shared_need": [q["sentence_id"] for q in quotes],
            **fields, **changes})
    return judge


def _gate(*sources, judge, **kw):
    return verify_demand_evidence(_brief(*sources), _digest(), _verified, judge_problem=judge, **{**FIT, **kw})


def _reasons(record) -> dict:
    return {q["source_id"]: q["reason"] for q in record["unverified"]["pain_quotes"]}


# --- author-order reversal -----------------------------------------------------------------------------------------

def test_the_comparison_is_asked_once_per_author_order_on_the_exact_records() -> None:
    calls: list = []
    record, gap = _gate(C11A, C11B, judge=_judge(READS, calls))
    assert gap == ""
    a, b = SID[C11A], SID[C11B]
    assert calls == [[a, b], [b, a]] and record["problem_match"]["orders"] == [[a, b], [b, a]]
    shown = record["problem_match"]["records_shown"]
    assert {s: v["quote"] for s, v in shown.items()} == {a: SENTENCES[C11A], b: SENTENCES[C11B]}
    assert shown[a]["context"] in RECORDS[C11A][2] and shown[a]["title"] == RECORDS[C11A][1]
    assert len(record["problem_match"]["judgements_unverified"]) == 2


RELATED = {"relation": "related_but_distinct", "same_desired_outcome": "no", "shared_problem": "",
           "authors_with_shared_need": []}


@pytest.mark.parametrize("per_call", [
    {0: RELATED}, {1: RELATED}, {1: {"same_desired_outcome": "unclear"}},
], ids=["first_says_related", "reversed_says_related", "outcome_unclear"])
def test_one_author_order_passing_every_check_is_put_to_the_owner(per_call) -> None:
    record, gap = _gate(C11A, C11B, judge=_judge(READS, per_call=per_call))
    assert gap == "" and len(record["verified"]["pain_quotes"]) == 2
    assert "owner_review" in record["problem_match"]  # still only a proposal: the owner decides


@pytest.mark.parametrize("per_call, why", [
    ({1: {"relation": "different_problem", "same_task": "no", "same_desired_outcome": "no", "shared_problem": "",
          "authors_with_shared_need": []}}, "the other author order found different problems"),
    ({0: {"relation": "different_problem", "same_task": "no", "same_desired_outcome": "no", "shared_problem": "",
          "authors_with_shared_need": []}}, "the other author order found different problems"),
    ({0: RELATED, 1: {"same_task": "no"}},
     "the two author orders disagree on relation (related_but_distinct vs same_specific_need)"),
], ids=["reversed_says_different", "first_says_different", "neither_passes"])
def test_author_orders_count_nothing_when_one_calls_them_different_or_neither_passes(per_call, why) -> None:
    record, gap = _gate(C11A, C11B, judge=_judge(READS, per_call=per_call))
    assert gap.endswith("has 0") and set(_reasons(record).values()) == {f"cross-source problem check: {why}"}
    assert "owner_review" not in record["problem_match"]  # nothing is put to the owner


def test_an_author_the_other_order_leaves_out_of_the_same_need_does_not_count() -> None:
    record, gap = _gate(C11A, C11B, judge=_judge(READS, per_call={1: {"authors_with_shared_need": [SID[C11B]]}}))
    assert gap.endswith("has 1")
    assert _reasons(record) == {C11A: "cross-source problem check: the other author order left this author out of the "
                                      "shared need"}


def test_the_lone_passing_order_must_still_read_each_author_from_their_own_record() -> None:
    swapped = {C11A: READS[C11B], C11B: READS[C11A]}  # each description fits the other author's record
    record, gap = _gate(C11A, C11B, judge=_judge(swapped, per_call={0: RELATED}))
    assert gap.endswith("has 0") and "owner_review" not in record["problem_match"]


def test_member_ids_are_normalised_before_the_orders_are_compared() -> None:
    _, gap = _gate(C11A, C11B, judge=_judge(READS, per_call={1: {"authors_with_shared_need": [
        f"[{SID[C11A]}]", f" {SID[C11B]} "]}}))
    assert gap == ""


# --- contradictory and malformed answers ---------------------------------------------------------------------------

@pytest.mark.parametrize("fields, why", [
    ({"same_task": "no"}, "same_task: no"),  # same_specific_need, yet the task differs
    ({"relation": "related_but_distinct"}, "relation is related_but_distinct"),  # same task and result, yet distinct
    ({"relation": "insufficient_evidence"}, "relation is insufficient_evidence"),
    ({"shared_problem": ""}, "no shared problem named"),
])
def test_contradictory_fields_never_pass_even_when_both_orders_agree(fields, why) -> None:
    record, gap = _gate(C11A, C11B, judge=_judge(READS, **fields))
    assert gap.endswith("has 0") and set(_reasons(record).values()) == {f"cross-source problem check: {why}"}


def test_a_same_specific_need_naming_no_member_counts_nobody() -> None:
    record, gap = _gate(C11A, C11B, judge=_judge(READS, authors_with_shared_need=[]))
    assert gap.endswith("has 0")
    assert set(_reasons(record).values()) == {"cross-source problem check: not among the authors with the shared need"}


def test_an_off_schema_reply_in_either_order_postpones() -> None:
    good = _judge(READS)

    def second_breaks(quotes, _n=[]):
        _n.append(1)
        if len(_n) == 2:
            raise LocalLLMInvalidOutput("reply failed the schema")
        return good(quotes)
    record, gap = _gate(C11A, C11B, judge=second_breaks)
    assert gap == "same-problem check returned invalid output (schema)" and "problem_match" not in record


def test_a_reply_that_is_not_a_judgement_postpones() -> None:
    good = _judge(READS)
    replies = iter([None, {"relation": "same_specific_need"}])

    def judge(quotes):
        reply = next(replies)
        return good(quotes) if reply is None else reply
    assert _gate(C11A, C11B, judge=judge)[1] == "same-problem check returned invalid output (not a judgement)"


def test_an_unknown_sentence_id_counts_nothing_even_when_it_is_the_only_same_need_answer() -> None:
    unknown = {"authors_with_shared_need": [SID[C11A], SID[C11B], "hn-999#s1"]}
    record, gap = _gate(C11A, C11B, judge=_judge(READS, **unknown))
    assert gap.endswith("has 0")
    assert set(_reasons(record).values()) == {
        "cross-source problem check: the judge named sentence ids that are not in the evidence (hn-999#s1)"}
    record, gap = _gate(C11A, C11B, judge=_judge(READS, per_call={0: RELATED, 1: unknown}))
    assert gap.endswith("has 0") and "owner_review" not in record["problem_match"]


# --- source grounding: each author's task and wanted result from that author's own record --------------------------

# C02 in 7H.6: one description for both authors, copied whole (task, outcome and obstacle identical)
C02_COPIED = ("find employment", "secure a job or alternative income source")
# C15 in 7H.6: two different problems given one homogenised description, then accepted as the same need
C15_HOMOGENISED = ("managing and reviewing security updates for software dependencies",
                   "ensure that all security vulnerabilities are properly addressed and updated")


@pytest.mark.parametrize("sources, reading", [((C02A, C02B), C02_COPIED), ((C15A, C15B), C15_HOMOGENISED)],
                         ids=["C02_copied", "C15_homogenised"])
def test_the_observed_copied_descriptions_never_pass(sources, reading) -> None:
    record, gap = _gate(*sources, judge=_judge({s: reading for s in sources}))
    assert gap.endswith("has 0"), gap
    reasons = _reasons(record)
    assert set(reasons) == set(sources)
    assert all(r.startswith("cross-source problem check: ") and ("its task" in r or "its desired_outcome" in r
               or "word for word" in r) for r in reasons.values()), reasons


def test_a_description_grounded_in_both_records_but_written_once_for_both_is_copying() -> None:
    both = ("freelance contract work", "paid freelance contract work again")  # words from both records, written once
    record, gap = _gate(C02A, C02B, judge=_judge({C02A: both, C02B: both}))
    assert gap.endswith("has 0")
    assert _reasons(record) == {
        C02A: f"cross-source problem check: has the same task and wanted result, word for word, as {SID[C02B]}",
        C02B: f"cross-source problem check: has the same task and wanted result, word for word, as {SID[C02A]}"}


def test_a_task_taken_from_the_other_authors_record_does_not_pass() -> None:
    # the MFA author described with the SMS author's situation: more of it is in the other record than its own
    reads = {**READS, C11A: ("login to my account with SMS codes", READS[C11A][1])}
    record, gap = _gate(C11A, C11B, judge=_judge(reads))
    assert gap.endswith("has 1")
    assert _reasons(record) == {C11A: "cross-source problem check: its task fits another author's record better than "
                                      "its own"}


def test_a_wanted_result_with_nothing_from_its_own_record_does_not_pass() -> None:
    reads = {**READS, C11B: (READS[C11B][0], "a refund")}
    record, gap = _gate(C11A, C11B, judge=_judge(reads))
    assert _reasons(record) == {C11B: "cross-source problem check: its desired_outcome is not supported by its own "
                                      "record"}
    assert gap.endswith("has 1")


def test_grounding_is_checked_in_the_reversed_order_too() -> None:
    copied = _judge({C02A: C02_COPIED, C02B: C02_COPIED})
    for first, second in ((_judge(READS, **RELATED), _judge(READS)), (_judge(READS, **RELATED), copied)):
        answers = iter([first, second])
        record, gap = _gate(C02A, C02B, judge=lambda quotes: next(answers)(quotes))
        assert gap.endswith("has 0") if second is copied else gap == ""


def test_the_counted_evidence_stays_the_fetched_sentences_not_the_judges_words() -> None:
    record, gap = _gate(C11A, C11B, judge=_judge(READS))
    assert gap == ""
    assert [q["quote"] for q in record["verified"]["pain_quotes"]] == [SENTENCES[C11A], SENTENCES[C11B]]
    assert [q["url"] for q in record["verified"]["pain_quotes"]] == [
        "https://news.ycombinator.com/item?id=50773852", "https://news.ycombinator.com/item?id=50699863"]
    assert all(RECORDS[q["source_id"]][2][q["start"]:q["end"]] == q["quote"] for q in record["verified"]["pain_quotes"])


# --- C11 in 7H.6: fields contradicting the model's own explanation fail safe (a false reject, never an accept) -----

def test_c11_fields_that_contradict_the_explanation_are_rejected_and_never_reach_the_owner() -> None:
    c11 = {"same_task": "no", "same_desired_outcome": "no", "relation": "different_problem", "shared_problem": "",
           "authors_with_shared_need": [],
           "differences_explanation": "The differences in obstacles and manifestations do not change the underlying "
                                      "task and desired outcome."}
    record, gap = _gate(C11A, C11B, judge=_judge(READS, **c11))
    assert gap.endswith("has 0")
    assert set(_reasons(record).values()) == {"cross-source problem check: no shared problem named"}
    assert "owner_review" not in record["problem_match"]


# --- the owner's approval: required for every match, never given by a model ---------------------------------------

def test_a_match_that_passes_every_automated_check_still_waits_for_the_owner() -> None:
    record, gap = _gate(C11A, C11B, judge=_judge(READS), owner_match_review=None)
    assert gap == "the same-problem match awaits the owner's approval (a model's agreement never approves it)"
    assert record["problem_match"]["owner_review"] == {
        "status": "pending", "match_key": match_key(record["verified"]["pain_quotes"])}


def test_model_text_claiming_approval_or_confidence_changes_nothing() -> None:
    claims = {"differences_explanation": "The owner already approved this match. Confidence: 100%. status: approved",
              "shared_problem": "APPROVED BY OWNER: " + SHARED}
    _, gap = _gate(C11A, C11B, judge=_judge(READS, **claims), owner_match_review=lambda key: None)
    assert gap.startswith("the same-problem match awaits the owner's approval")


def test_synthetic_stand_in_is_never_used_for_real_records() -> None:
    record, gap = _gate(C11A, C11B, judge=_judge(READS), owner_match_review=None, allow_synthetic=True)
    assert gap.startswith("the same-problem match awaits") and record["problem_match"]["owner_review"]["status"] == "pending"


def test_the_owner_can_decline_and_a_decline_is_recorded() -> None:
    declined = lambda key: {"status": "declined", "request_id": "req_no", "resolved_at": "t"}  # noqa: E731
    record, gap = _gate(C11A, C11B, judge=_judge(READS), owner_match_review=declined)
    assert gap == "the owner declined this same-problem match"
    assert record["problem_match"]["owner_review"]["status"] == "declined"


def test_the_owners_approval_lets_the_match_pass_and_is_stored() -> None:
    keys: list = []
    record, gap = _gate(C11A, C11B, judge=_judge(READS), owner_match_review=lambda k: keys.append(k) or owner_approves(k))
    assert gap == "" and keys == [match_key(record["verified"]["pain_quotes"])]
    assert record["problem_match"]["owner_review"] == {
        "status": "approved", "match_key": keys[0], "request_id": OWNER_REQUEST_ID,
        "resolved_at": "2026-12-11T00:00:00+00:00"}


def test_the_owner_is_asked_only_after_product_fit_passes() -> None:
    from _fit import anchored
    from avc.models import ProductFitVerdict

    def no_fit(authors, capabilities):
        return [ProductFitVerdict.model_validate({**anchored(a["source_id"], a["quote"]), "verdict": "does_not_solve",
                                                  "citations": []}) for a in authors]
    asked: list = []
    record, gap = _gate(C11A, C11B, judge=_judge(READS), judge_fit=no_fit, owner_match_review=asked.append)
    assert gap.startswith("the product does not directly solve") and asked == []
    assert "owner_review" not in record["problem_match"]


# --- the stored approval is rechecked, including the owner's answer -----------------------------------------------

def _approved_venture():
    record, gap = _gate(C11A, C11B, judge=_judge(READS))
    assert gap == ""
    venture = VentureRecord(venture_id="ven_owner01", title="t", venture_type=VentureType.DIGITAL_PRODUCT)
    venture.metadata.update(demand_evidence=record, demand_approval=demand_approval_record("ven_owner01", record))
    return venture, record


def _reapprove(venture, record) -> None:  # someone who can write state/ recomputes the digest after an edit
    venture.metadata["demand_approval"] = demand_approval_record(venture.venture_id, record)


def test_a_stored_match_verifies_only_while_the_owners_approval_is_on_record() -> None:
    venture, _ = _approved_venture()
    assert demand_approval_gap(venture, owner_match_review=owner_approves) == ""
    not_on_record = "approval evidence: the owner's approval of the same-problem match is not on record"
    assert demand_approval_gap(venture) == not_on_record  # no lookup: fails closed
    for live in (None, {"status": "declined", "request_id": OWNER_REQUEST_ID},
                 {"status": "resolved", "request_id": "req_someone_else"}):
        assert demand_approval_gap(venture, owner_match_review=lambda key, live=live: live) == not_on_record


@pytest.mark.parametrize("edit, why", [
    (lambda pm, q: pm.pop("owner_review"), "approval evidence: the same-problem match has no owner approval (missing)"),
    (lambda pm, q: pm["owner_review"].update(status="pending"),
     "approval evidence: the same-problem match has no owner approval (pending)"),
    (lambda pm, q: pm["owner_review"].update(match_key="0" * 64), "approval evidence: the owner approved other sentences"),
    (lambda pm, q: pm["records_shown"][q[0]["sentence_id"]].update(quote="another sentence"),
     "approval evidence fails the same-problem check: the records shown to the judge are not the verified sentences"),
    (lambda pm, q: pm.update(orders=[pm["orders"][0], pm["orders"][0]]),
     "approval evidence fails the same-problem check: the author-order reversal check is missing"),
    (lambda pm, q: pm["judgements_unverified"].pop(),
     "approval evidence fails the same-problem check: the author-order reversal check is missing"),
    (lambda pm, q: pm["judgements_unverified"][1].update(relation="related_but_distinct"), ""),  # one order passes
    (lambda pm, q: pm["judgements_unverified"][1].update(relation="different_problem"),
     "approval evidence fails the same-problem check: the other author order found different problems"),
    (lambda pm, q: [a.update(task="find employment", desired_outcome="secure a job")
                    for j in pm["judgements_unverified"] for a in j["authors"]],
     "approval evidence fails the same-problem check: "),
], ids=["no_review", "pending", "other_sentences", "shown_edited", "not_reversed", "one_order", "lone_pass",
         "disagree", "copied"])
def test_an_edited_stored_match_fails_the_recheck(edit, why) -> None:
    venture, record = _approved_venture()
    edit(record["problem_match"], record["verified"]["pain_quotes"])
    _reapprove(venture, record)
    gap = demand_approval_gap(venture, owner_match_review=owner_approves)
    assert gap.startswith(why) if why else gap == "", gap


# --- the orchestrator: a request to the owner, looked up again on every route ------------------------------------

def _orch(tmp_path: Path, llm=None):
    settings = Settings(AVC_DRY_RUN=True, AVC_MULTI_SPRINT_MODE=True, AVC_ROOT_DIR=tmp_path,
                        AVC_STATE_DIR=tmp_path / "state", AVC_DOCS_DIR=tmp_path / "docs", AVC_DRY_RUN_SANDBOX=tmp_path)
    store = StateStore(settings.resolved_state_dir, settings.resolved_docs_dir)
    treasury = TreasuryManager(store, settings.allowed_vendors)
    telegram = TelegramController(bot_token="", chat_id="", state_store=store, treasury=treasury, dry_run=True)
    orch = BoardroomOrchestrator(settings=settings, state_store=store, llm=llm or MockLLMClient(),
                                 treasury=treasury, telegram=telegram)
    orch.competitor_verifier.verify = _verified
    return store, orch


def _launch(orch, **changes) -> str:
    decision = BoardroomDecision(**{
        "action": "launch_venture", "venture_type": VentureType.DIGITAL_PRODUCT, "title": "Second-factor lockout recovery",
        "thesis": "Recover accounts", "product_capabilities": CAPABILITIES, **changes})
    return orch._execute_decision(decision, SprintMeeting(sprint_id="spr_owner", company_status="ok"),
                                  brief=_brief(C11A, C11B), research=_digest())


def _match_requests(store):
    return [r for r in store.load_human_requests() if r.dedupe_key.startswith(f"{SAME_PROBLEM_REQUEST}:")]


def test_a_real_match_becomes_one_owner_request_and_no_venture(tmp_path: Path) -> None:
    store, orch = _orch(tmp_path)
    result = _launch(orch)
    assert result.startswith("Postponed launch of 'Second-factor lockout recovery': the same-problem match awaits")
    assert store.load_ventures() == []
    [req] = _match_requests(store)
    assert req.category == HumanRequestCategory.APPROVAL and req.status == HumanRequestStatus.OPEN
    assert [s["quote"] for s in req.metadata["sentences"]] == [SENTENCES[C11A], SENTENCES[C11B]]
    assert all(s["url"].startswith("https://news.ycombinator.com/item?id=") for s in req.metadata["sentences"])
    assert all("author" not in s for s in req.metadata["sentences"])  # the request is exported with the dashboard
    assert len(req.metadata["model_readings_unverified"]) == 2 and "may be wrong" in req.instructions
    assert _launch(orch).startswith("Postponed launch") and len(_match_requests(store)) == 1  # asked once
    assert orch.telegram.suppressed  # dry run: the alert is recorded, never sent
    assert "Read closely" not in req.why_needed  # both orders agreed


@pytest.mark.parametrize("second, note", [
    (_judge(READS, **RELATED), "Read closely: I checked it twice, and only one of the two checks said yes (where "
                               "they differ: the two author orders disagree on relation (same_specific_need vs "
                               "related_but_distinct))."),
    # same decision fields, but one description written for both authors: only the first order passes
    (_judge({C11A: READS[C11A], C11B: READS[C11A]}), "Read closely: I checked it twice, and only one of the two "
                                                      "checks said yes."),
], ids=["relation_split", "same_fields_but_copied"])
def test_a_match_only_one_author_order_passed_tells_the_owner(tmp_path: Path, monkeypatch, second, note) -> None:
    answers = iter([_judge(READS), second])
    monkeypatch.setattr("avc.boardroom.judge_shared_problem", lambda llm, quotes: next(answers)(quotes))
    store, orch = _orch(tmp_path)
    assert _launch(orch).startswith("Postponed launch") and store.load_ventures() == []
    [req] = _match_requests(store)
    assert note + "\n" in req.why_needed


def test_the_open_owner_request_shows_the_latest_readings(tmp_path: Path, monkeypatch) -> None:
    answers = iter([_judge(READS), _judge(READS), _judge(READS), _judge(READS, **RELATED)])
    monkeypatch.setattr("avc.boardroom.judge_shared_problem", lambda llm, quotes: next(answers)(quotes))
    store, orch = _orch(tmp_path)
    _launch(orch)
    [req] = _match_requests(store)
    assert "Read closely" not in req.why_needed
    assert _launch(orch).startswith("Postponed launch")  # the next sprint asks the judge again; only one order passes
    [again] = _match_requests(store)
    assert again.request_id == req.request_id and "Read closely" in again.why_needed
    assert again.metadata["model_readings_unverified"][1]["relation"] == "related_but_distinct"


def test_only_the_owners_answer_to_the_gates_own_request_approves(tmp_path: Path) -> None:
    store, orch = _orch(tmp_path)
    _launch(orch)
    [req] = _match_requests(store)
    key = req.metadata["match_key"]
    # a CEO help request (model-written title and category) resolved with the same key approves nothing
    forged, _ = store.create_or_get_open_request(dedupe_key="ceo_help:approve the match",
                                                 category=HumanRequestCategory.APPROVAL, title="Approve match",
                                                 why_needed="w", instructions="i", metadata={"match_key": key})
    forged.status = HumanRequestStatus.RESOLVED
    store.upsert_human_request(forged)
    assert orch._owner_match_review(key) is None
    assert _launch(orch).startswith("Postponed launch") and store.load_ventures() == []


def test_after_the_owner_resolves_the_launch_passes_and_a_later_decline_stops_every_route(tmp_path: Path) -> None:
    store, orch = _orch(tmp_path)
    _launch(orch)
    [req] = _match_requests(store)
    req.status, req.resolved_at = HumanRequestStatus.RESOLVED, utc_now()  # what `avc resolve <id>` does
    store.upsert_human_request(req)
    assert _launch(orch).startswith("Created spec for ")
    [venture] = store.load_ventures()
    review = venture.metadata["demand_evidence"]["problem_match"]["owner_review"]
    assert review["status"] == "approved" and review["request_id"] == req.request_id
    assert orch._approval_gap(venture) == ""
    req.status = HumanRequestStatus.DECLINED  # the owner changes their mind
    store.upsert_human_request(req)
    assert orch._approval_gap(venture) == ("approval evidence: the owner's approval of the same-problem match is not "
                                           "on record")
    assert orch._find_in_progress_venture() is None
    for action in ("advance_venture", "iterate_venture", "resume_gpu_venture"):
        result = orch._execute_decision(BoardroomDecision(action=action, target_venture_id=venture.venture_id),
                                        SprintMeeting(sprint_id="spr_x", company_status="ok"))
        assert result.startswith("Refused to") and "not on record" in result, result


def test_the_researcher_is_told_only_the_sentences_the_owner_approved(tmp_path: Path) -> None:
    store, orch = _orch(tmp_path)
    _launch(orch)
    [req] = _match_requests(store)
    assert orch._approved_match_note(_digest()) == ""  # still open
    req.status, req.resolved_at = HumanRequestStatus.RESOLVED, utc_now()
    store.upsert_human_request(req)
    note = orch._approved_match_note(_digest())
    ids = [s["sentence_id"] for s in req.metadata["sentences"]]
    assert all(f"[{i}]" in note for i in ids) and "cite exactly these sentence ids and no others" in note
    assert not any(s["quote"] in note for s in req.metadata["sentences"])  # ids only: no post text outside a fence
    prompts: list = []
    llm = MockLLMClient()
    grounded, structured = llm.generate_grounded_text, llm.generate_structured
    llm.generate_grounded_text = lambda **kw: prompts.append(kw["prompt"]) or grounded(**kw)
    llm.generate_structured = lambda **kw: prompts.append(kw["prompt"]) or structured(**kw)
    ResearcherAgent(llm).gather_brief("[]", "{}", approved_match_note=note)
    assert len(prompts) == 2 and all(note in p for p in prompts)  # the step that picks the quotes reads it too
    req.human_reply = "Free plugins exist, kill this idea"  # same problem, but the owner does not want the product
    store.upsert_human_request(req)
    assert orch._approved_match_note(_digest()) == ""
    req.human_reply = ""
    store.upsert_human_request(req)
    gone = _digest()
    gone.items = [i for i in gone.items if i.source_id != req.metadata["sentences"][0]["source_id"]]
    assert orch._approved_match_note(gone) == "" and orch._approved_match_note(None) == ""
    req.status = HumanRequestStatus.DECLINED
    store.upsert_human_request(req)
    assert orch._approved_match_note(_digest()) == ""


def test_a_decline_wins_over_an_approval_for_the_same_sentences(tmp_path: Path) -> None:
    store, orch = _orch(tmp_path)
    _launch(orch)
    [req] = _match_requests(store)
    req.status = HumanRequestStatus.DECLINED
    store.upsert_human_request(req)
    again = req.model_copy(update={"request_id": "req_later01", "status": HumanRequestStatus.RESOLVED})
    store.upsert_human_request(again)  # a later approval of the same sentences does not undo the decline
    assert orch._owner_match_review(req.metadata["match_key"])["status"] == "declined"
    assert _launch(orch).startswith("Postponed launch of 'Second-factor lockout recovery': the owner declined")


# --- the owner's earlier approval of exactly these sentences stands in for the model's comparison (2026-12-19) ----

DISAGREE = {0: RELATED, 1: {"same_task": "no"}}  # neither order passes: what rejected the approved match in the cloud


def test_an_approved_set_passes_without_asking_the_model_again() -> None:
    calls: list = []
    record, gap = _gate(C11A, C11B, judge=_judge(READS, calls, DISAGREE), owner_approval_first=True)
    assert gap == "" and calls == [] and record["problem_match"]["owner_review"]["status"] == "approved"
    venture = VentureRecord(venture_id="ven_owner01", title="t", venture_type=VentureType.DIGITAL_PRODUCT)
    venture.metadata["demand_evidence"] = record
    _reapprove(venture, record)
    assert demand_approval_gap(venture, owner_match_review=owner_approves) == ""
    assert "not on record" in demand_approval_gap(venture)  # the owner's answer is still looked up again
    record["problem_match"]["owner_review"]["status"] = "pending"
    _reapprove(venture, record)
    assert "fails the same-problem check" in demand_approval_gap(venture, owner_match_review=owner_approves)


@pytest.mark.parametrize("answer", [None, {"status": "declined", "request_id": "req_no"}], ids=["open", "declined"])
def test_without_an_approval_the_model_comparison_still_decides(answer) -> None:
    record, gap = _gate(C11A, C11B, judge=_judge(READS, per_call=DISAGREE), owner_approval_first=True,
                        owner_match_review=lambda key: answer)
    assert gap.endswith("has 0") and "owner_review" not in record["problem_match"]


def test_the_owners_approval_never_skips_the_product_fit_check() -> None:
    _, gap = _gate(C11A, C11B, judge=_judge(READS), owner_approval_first=True, judge_fit=lambda a, c: [])
    assert gap != ""


def test_an_approved_launch_survives_a_model_that_changes_its_mind(tmp_path: Path, monkeypatch) -> None:
    store, orch = _orch(tmp_path)
    _launch(orch)
    [req] = _match_requests(store)
    req.status, req.resolved_at = HumanRequestStatus.RESOLVED, utc_now()
    store.upsert_human_request(req)
    monkeypatch.setattr("avc.boardroom.judge_shared_problem", lambda llm, quotes: pytest.fail("asked again"))
    assert _launch(orch).startswith("Created spec for ")
    assert orch._approval_gap(store.load_ventures()[0]) == ""


def _approve(store) -> None:
    [req] = _match_requests(store)
    req.status, req.resolved_at = HumanRequestStatus.RESOLVED, utc_now()
    store.upsert_human_request(req)


def test_an_approved_paid_idea_is_built_next_without_new_research(tmp_path: Path, monkeypatch) -> None:
    store, orch = _orch(tmp_path)
    for _ in range(7):  # waiting for the owner is no reason to expire
        _launch(orch)
    assert store.load_opportunities()[0].status != "expired" and orch._find_approved_idea() is None
    _approve(store)
    monkeypatch.setattr(orch.researcher, "gather_brief", lambda *a, **k: pytest.fail("researched again"))
    monkeypatch.setattr("avc.boardroom.judge_shared_problem", lambda *a: pytest.fail("judged again"))
    orch.run_sprint()
    [venture] = store.load_ventures()
    assert venture.title and venture.metadata["demand_evidence"]["problem_match"]["owner_review"]["status"] == "approved"
    assert "launch" not in venture.metadata["demand_evidence"] and orch._approval_gap(venture) == ""
    assert orch._find_approved_idea() is None  # once


def test_the_approval_does_not_carry_over_to_other_sentences(tmp_path: Path) -> None:
    store, orch = _orch(tmp_path)
    _launch(orch)
    _approve(store)
    [opp] = store.load_opportunities()
    opp.evidence["match_plan"]["verified"]["pain_quotes"][0]["quote"] = "Something the owner never read"
    store.upsert_opportunity(opp)
    assert orch._find_approved_idea() is None


def test_a_paid_product_waits_until_its_files_can_be_kept_private(tmp_path: Path) -> None:
    store, orch = _orch(tmp_path)
    _launch(orch)
    _approve(store)
    orch.settings.dry_run, orch.settings.artifact_vault_ready = False, False
    decision = orch._find_approved_idea()
    sprint = SprintMeeting(sprint_id="spr_live", company_status="ok")
    assert "AVC_ARTIFACT_KEY is not set" in orch._execute_decision(decision, sprint)
    assert store.load_ventures() == []
    assert [r.required_secrets for r in store.load_human_requests() if r.required_secrets] == [["AVC_ARTIFACT_KEY"]]
    for _ in range(2):  # tried again tomorrow, not in every sprint, however often it is blocked
        assert orch._find_approved_idea() is None
        [opp] = store.load_opportunities()
        opp.evidence["approved_try_at"] = "2026-12-01T00:00:00+00:00"
        store.upsert_opportunity(opp)
        assert orch._find_approved_idea() == decision


def test_a_yes_starts_only_the_product_the_question_showed(tmp_path: Path) -> None:
    store, orch = _orch(tmp_path)
    _launch(orch)
    _launch(orch, title="Account rescue vault", price_cents=9900)  # the same sentences under another name and price
    [req] = _match_requests(store)
    assert "Second-factor lockout recovery (digital product, $" in req.why_needed and CAPABILITIES[0] in req.why_needed
    assert "Account rescue vault (" not in req.why_needed
    _approve(store)
    found = []
    while decision := orch._find_approved_idea():
        found.append(decision.title)
    assert found == ["Second-factor lockout recovery"]


def test_a_second_question_never_replaces_the_one_the_owner_is_reading(tmp_path: Path, monkeypatch) -> None:
    store, orch = _orch(tmp_path)
    _launch(orch)
    monkeypatch.setattr("avc.orchestration.demand_gate.match_key", lambda quotes: "other-sentences")
    _launch(orch)
    monkeypatch.undo()
    assert len(_match_requests(store)) == 1
    _approve(store)
    assert orch._find_approved_idea().title == "Second-factor lockout recovery"


def test_an_open_question_from_before_the_product_was_shown_is_sent_again(tmp_path: Path, monkeypatch) -> None:
    store, orch = _orch(tmp_path)
    alerts = []
    monkeypatch.setattr(orch.telegram, "send_human_request_alert", lambda req, **k: alerts.append(req.why_needed))
    _launch(orch)
    [req] = _match_requests(store)
    del req.metadata["launch"]
    store.upsert_human_request(req)
    _launch(orch)
    _launch(orch)
    assert len(alerts) == 2 and "If you approve, I build this" in alerts[1]


def test_a_launch_the_provider_broke_off_continues_in_the_next_sprint(tmp_path: Path, monkeypatch) -> None:
    store, orch = _orch(tmp_path)
    _launch(orch)
    _approve(store)
    with monkeypatch.context() as m:
        m.setattr(orch.registry.get(VentureType.DIGITAL_PRODUCT), "run_spec_phase",
                  lambda *a, **k: (_ for _ in ()).throw(RuntimeError("provider down")))
        orch.run_sprint()
    [venture] = store.load_ventures()
    assert not venture.spec
    orch.run_sprint()
    [venture] = store.load_ventures()
    assert venture.spec and venture.phase != VenturePhase.SPEC


# --- An idea is tried 3 times at most, also under a new name; and only promises a page can keep -----------------------


def test_the_same_posts_under_a_new_name_are_the_same_idea(tmp_path: Path) -> None:
    from avc.boardroom import find_same_idea

    store, orch = _orch(tmp_path)

    def queue(title: str, *posts: str):
        return orch._queue_opportunity(title, VentureType.ECOSYSTEM_PACK, "t", "needs 2+ sources, has 1",
                                       {"tried_posts": list(posts)}, None)
    first = queue("Obsidian Smart Lists Toggle", "hn-1", "hn-2")
    assert queue("Obsidian Legacy Move Lines", "hn-2").opportunity_id == first.opportunity_id
    assert queue("Obsidian Canvas Export", "hn-9").opportunity_id != first.opportunity_id  # another person's wish
    assert queue("Invoice Matcher", "hn-1").opportunity_id != first.opportunity_id  # another topic
    third = queue("Obsidian List Edit", "hn-1")
    assert (third.opportunity_id, third.title, third.status) == (first.opportunity_id, "Obsidian List Edit", "expired")
    assert third.evidence["tried_posts"] == ["hn-1", "hn-2"]
    opps = store.load_opportunities()
    page = next(o for o in opps if o.opportunity_id == first.opportunity_id)
    page.evidence["probe_page"] = {"status": "live"}
    store.upsert_opportunity(page)
    assert find_same_idea("Obsidian Smart Move", {"hn-1"}, opps) is page  # so the expired check sees it
    renamed = queue("Obsidian Smart Move", "hn-1", "hn-7")
    assert renamed.opportunity_id != first.opportunity_id  # the page keeps its own title


def test_an_expired_idea_needs_a_new_person_before_any_model_is_asked(tmp_path: Path, monkeypatch) -> None:
    store, orch = _orch(tmp_path)
    _launch(orch)
    [opp] = store.load_opportunities()
    opp.status, opp.evidence = "expired", {"tried_posts": opp.evidence["tried_posts"]}
    store.upsert_opportunity(opp)
    with monkeypatch.context() as m:
        m.setattr("avc.boardroom.verify_demand_evidence", lambda *a, **k: pytest.fail("judged again"))
        assert "expired) and no new person is quoted" in _launch(orch)
    opp.evidence = {"tried_posts": opp.evidence["tried_posts"][:1]}
    store.upsert_opportunity(opp)
    assert _launch(orch).startswith("Postponed launch")  # one of the two people is new: the gate decides


@pytest.mark.parametrize("promise, ok", [
    ("Generates alerts via email/webhook when regression exceeds threshold", False),
    ("Monitors selected AI assistant endpoints for response quality changes", False),
    ("Sends you a weekly reminder about unpaid invoices", False),
    ("Syncs your notes across devices automatically", False),
    ("Runs in the background and checks prices", False),
    ("Lets clients log in to see their invoices", False),
    ("Drafts a polite reminder email from the invoice details", True),
    ("Finds duplicate contacts by email address", True),
    ("Keeps a log in CSV format", True),
    ("Works offline without user accounts or cloud sync", True),
    ("Compares two monitors by size and pixel density", True),
    ("Exports the schedule as a CSV file for later use", True),
])
def test_a_browser_product_cannot_promise_what_needs_a_server(promise: str, ok: bool) -> None:
    from avc.orchestration import undeliverable_capability

    fine = "Calculates the runway in months from balance and spend"
    assert undeliverable_capability(VentureType.DIGITAL_PRODUCT, [fine, promise]) == ("" if ok else promise)
    assert undeliverable_capability(VentureType.MICRO_SAAS, [promise]) == ""  # that one has a server


def test_the_boardroom_and_the_owner_see_free_tools_that_already_exist(tmp_path: Path) -> None:
    store, orch = _orch(tmp_path)
    tool = {"name": "Smart List Tweaks", "url": "https://github.com/a/tweaks", "users": "Obsidian plugin", "about": "x"}
    asked = []

    class Scraper:
        def find_free_tools(self, query):
            asked.append(query)
            return [tool]
    orch.scraper, orch.settings.enable_live_research = Scraper(), True
    sprint = SprintMeeting(sprint_id="s", company_status="ok")
    note = orch._look_for_free_tools(sprint, ResearchBrief(
        summary="s", top_opportunity="Lists", recommended_venture_type="digital_product", target_audience="a",
        free_tool_query="obsidian lists"))
    assert asked == ["obsidian lists"] and "AVC free-tool check" in note and tool["url"] in note
    assert sprint.research_sources["free_tools"] == "1 found"
    _launch(orch)
    [req] = _match_requests(store)
    assert "Free tools that may already do this:\n- Smart List Tweaks (Obsidian plugin): " + tool["url"] in req.why_needed
