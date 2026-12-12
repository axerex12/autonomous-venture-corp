"""Stages 7H.3-7H.4: per-sentence source qualification and structured same-problem verification in the real gate.

CALIBRATION DATA ONLY. The posts below are exact excerpts of real Hacker News records from Stage 7H and 7H.2
(collected 2026-12-10/11). They were used to redesign the gate, so results on them are never independent
validation; a new, unseen and independently labelled set is needed for that. Sentence ids are computed by AVC from
these excerpts. The qualifier and judge answers are what a careful reader would answer: these tests check the
gate's deterministic decisions on such answers, not any model."""

from __future__ import annotations

import json

import pytest

from avc.agents import ResearchBrief, judge_source_qualification
from avc.boardroom import demand_approval_gap, demand_approval_record, verify_demand_evidence
from avc.llm import LOCAL_VERIFY_SCHEMAS, MockLLMClient
from avc.models import CompetitorClaim, ProblemMatchJudgement, SourceQualification, VentureRecord, VentureType
from avc.research import CompetitorEvidence, LiveMarketDigest, MarketSignalItem, states_need
from _fit import FIT, SAME, owner_approves, qualified  # noqa: E402

# source id -> (author, title, exact excerpt). "" title = a comment.
POSTS = {
    "hn-50773852": ("helaoban", "Ask HN: How do I reach a human being at Microsoft to fix a problem?",
                    "I have been locked out of my Microsoft 365 tenant admin account for more than 72 hours now. "
                    "I misconfigured an MFA setting and locked myself out. It is impossible to talk to a human at "
                    "Microsoft."),
    "hn-50699863": ("kwakubiney", "Ask HN: GitHub won't let me sign in and it's frustrating me",
                    "Firstly, I opened it on my browser and realized I can't login. I mostly use SMS codes to login "
                    "when I get logged out, and this time GitHub tells me \"We tried sending an SMS to your configured "
                    "number, but we are not authorized to send SMS messages to this recipient. Please resend or check "
                    "our documentation for additional 2FA guidance.\"."),
    "hn-50092215": ("elebant", "Ask HN: Any secrets for reaching a human at large companies?",
                    "Trying to buy a new warranty has been a nightmare. For the past 3 weeks, I've been stuck in the "
                    "tar pit of bouncing between departments, contact pages with no contact info, being ghosted on "
                    "chats, being ghosted in email, managers saying they'll call and then not calling."),
    "hn-50200555": ("ChrisMitSchmiss", "UPDATE: Anthropic's non-existant customer support",
                    "I thought this would be an easy fix but somehow the support agent can see every usage stat and "
                    "reset time I have but that one. It refuses to escalate the issue to someone who can help and I "
                    "started looking here and on reddit and it appears this is a common issue."),
    "hn-50754465": ("u-50754465", "",
                    "What drives me crazy about Apple on this front is that the one permission I care about most is "
                    "apps starting themselves up on startup without my explicit permission."),
    "hn-50760417": ("u-50760417", "",
                    "The core problem is that Apple does not actually provide granular APIs to access and control "
                    "the computer."),
    "hn-50182883": ("shakshukan", "Open-source, cross-harness memory for AI agents",
                    "We became increasingly frustrated with having to re-explain our tasks, workflows, common mistake "
                    "patterns, etc. anytime we switched agents. We found no good free alternatives out there, so we "
                    "built our own and fully open-sourced it!"),
    "hn-50198389": ("rearview", "Ask HN: Should AI be making decisions, or just make sure you see what matters?",
                    "In addition, LLMs mean starting from zero every time � explaining the background context, "
                    "teaching skills and configuring MCP before you can start doing something. We are working on "
                    "something better."),
    "hn-50685044": ("ajross", "",
                    "> I would totally pay for Google One if they added this as part of the package. I won't pay for "
                    "Workspace, And I can only repeat: if your only complaint is one of product fit, well..."),
    "hn-50684940": ("jsnell", "",
                    "I did not say that Google should provide this for free. I would totally pay for Google One if "
                    "they added this as part of the package. I won't pay for Workspace, because it doesn't solve the "
                    "same problems."),
    "hn-50149426": ("Twirled", "Ask HN: How do you cap what your coding agents can spend?",
                    "What do you use to limit it (provider hard caps, a particular card, something you built)? What "
                    "does it miss?"),
    "hn-50465329": ("ArchEagle", "Costcrew a app to manage AI spending",
                    "I made a app in rust that tells me how much i spent on ai over the days and it answers one "
                    "important question i fail to answer how much do i spend on ai"),
    "hn-50377668": ("maxk85", "Ask HN: How do small teams pragmatically manage Dependabot fatigue?",
                    "From my personal experience, this takes an awful lot of time and attention: 1. I need to review "
                    "all the CVEs (reported from the Dependabot for example) 2."),
    "hn-50186510": ("BehanPrW", "Ask HN: How do you handle AI security for automated vulnerability management?",
                    "My trust in the platform immediately degraded. It shows in my thinking that AI security platforms "
                    "for repositories are unreliable, unless you cross check every critical/high vulnerability as a "
                    "human with another AI tool as well."),
}
CITED = {  # the sentence each case cites, copied from the record
    "hn-50773852": "I misconfigured an MFA setting and locked myself out.",
    "hn-50699863": "I mostly use SMS codes to login when I get logged out, and this time GitHub tells me \"We tried "
                   "sending an SMS to your configured number, but we are not authorized to send SMS messages to this "
                   "recipient.",
    "hn-50092215": "For the past 3 weeks, I've been stuck in the tar pit of bouncing between departments, contact pages "
                   "with no contact info, being ghosted on chats, being ghosted in email, managers saying they'll call "
                   "and then not calling.",
    "hn-50200555": "It refuses to escalate the issue to someone who can help and I started looking here and on reddit "
                   "and it appears this is a common issue.",
    "hn-50754465": POSTS["hn-50754465"][2],
    "hn-50760417": POSTS["hn-50760417"][2],
    "hn-50182883": "We became increasingly frustrated with having to re-explain our tasks, workflows, common mistake "
                   "patterns, etc. anytime we switched agents.",
    "hn-50198389": "In addition, LLMs mean starting from zero every time � explaining the background context, "
                   "teaching skills and configuring MCP before you can start doing something.",
    "hn-50685044": "> I would totally pay for Google One if they added this as part of the package.",
    "hn-50684940": "I would totally pay for Google One if they added this as part of the package.",
    "hn-50149426": "What do you use to limit it (provider hard caps, a particular card, something you built)?",
    "hn-50465329": POSTS["hn-50465329"][2],
    "hn-50377668": "I need to review all the CVEs (reported from the Dependabot for example) 2.",
    "hn-50186510": "It shows in my thinking that AI security platforms for repositories are unreliable, unless you "
                   "cross check every critical/high vulnerability as a human with another AI tool as well.",
}
LOCKOUT = "locked out of an own account because the second login factor fails"


def _digest() -> LiveMarketDigest:
    return LiveMarketDigest(source_status={"pain_search": "ok"}, items=[
        MarketSignalItem(source="pain_search", title=title, summary=text, author=author,
                         url=f"https://news.ycombinator.com/item?id={sid[3:]}")
        for sid, (author, title, text) in POSTS.items()])


def _sentence_id(digest: LiveMarketDigest, sid: str) -> str:
    [found] = [k for k, s in digest.evidence_sources()[sid].sentences().items() if s["text"] == CITED[sid]]
    return found


def _gate(*sids, answers=None, judge=None, calls=None, **gate):
    """The real gate on the cited sentences. answers: source id -> changes to a passing source qualification."""
    digest = _digest()

    def qualify(author):
        if calls is not None:
            calls.append(author["source_id"])
        return {**qualified(author["source_id"], author["quote"]), **(answers or {}).get(author["source_id"], {})}

    brief = ResearchBrief(
        summary="s", top_opportunity="t", recommended_venture_type="digital_product", target_audience="a",
        competitors=[CompetitorClaim(name="Bonsai", url="https://www.hellobonsai.com/pricing")],
        pain_quotes=[{"source_id": s, "sentence_id": _sentence_id(digest, s), "why_unmet_need": "x",
                      "demand_type": "unresolved_problem"} for s in sids])
    verified = lambda claims: [CompetitorEvidence(name=c.name, url=c.url, status="verified") for c in claims]  # noqa: E731
    return verify_demand_evidence(brief, digest, verified, judge_problem=judge or _judge(LOCKOUT),
                                  **{**FIT, "qualify_source": qualify, **gate})


READS = {  # 7H.7: each author's task and wanted result, read from that author's own record (default: the sentence)
    "hn-50773852": ("sign in to my Microsoft 365 tenant admin account", "get back into the locked tenant admin account"),
    "hn-50699863": ("login to GitHub with SMS codes", "get back into GitHub after being logged out"),
}


def _judge(shared, evidence=None, **changes):
    """A structured same-problem answer; evidence: source id -> problem words (default: the cited sentence)."""
    def judge(quotes):
        return ProblemMatchJudgement.model_validate({
            "authors": [{"sentence_id": q["sentence_id"], "actor": "account owner",
                         "task": READS.get(q["source_id"], (q["quote"],))[0],
                         "manifestation": f"case of {q['source_id']}", "obstacle": "second factor fails",
                         "desired_outcome": READS.get(q["source_id"], (q["quote"], q["quote"]))[1],
                         "evidence": (evidence or {}).get(q["source_id"], q["quote"])} for q in quotes],
            "manifestation_differences": "different second-factor failures",
            "differences_explanation": "both still cannot get into their own account",
            **SAME, "shared_problem": shared, "authors_with_shared_need": [q["sentence_id"] for q in quotes],
            **changes})
    return judge


def _reasons(record) -> dict:
    return {q["source_id"]: q["reason"] for q in record["unverified"]["pain_quotes"]}


# --- genuine problems the old English word list rejected now pass ------------------------------------------------

@pytest.mark.parametrize("sid", ["hn-50773852", "hn-50699863"])
def test_the_old_word_list_rejected_these_genuine_problems(sid) -> None:
    # account lock-out and a concrete technical failure, worded without "need", "can't", "problem"...
    assert not states_need(CITED[sid])


def test_a_genuine_account_access_pair_passes() -> None:
    record, gap = _gate("hn-50773852", "hn-50699863")
    assert gap == ""
    assert [q["quote"] for q in record["verified"]["pain_quotes"]] == [CITED["hn-50773852"], CITED["hn-50699863"]]
    assert all(q["qualification"]["kind"] == "own_unresolved_problem" for q in record["verified"]["pain_quotes"])


def test_a_genuine_support_escalation_pair_passes() -> None:
    _, gap = _gate("hn-50092215", "hn-50200555", judge=_judge("support never escalates the case to a person who can fix it"))
    assert gap == ""


# --- sources that must not qualify ------------------------------------------------------------------------------

def test_quoted_text_never_reaches_a_model() -> None:
    calls: list = []
    record, gap = _gate("hn-50685044", "hn-50684940", calls=calls)
    assert calls == [] and "has 1 of 2" in gap
    assert _reasons(record) == {"hn-50685044": "cited sentence is quoted from someone else (starts with '>')"}


def test_the_original_author_of_a_quoted_sentence_still_counts() -> None:
    # 7H.4: hn-50685044 only quotes jsnell's sentence ('> ...'); in 7H.3 that copy made jsnell's own sentence fail too
    record, gap = _gate("hn-50684940", "hn-50773852", judge=_judge("a shared problem the judge names here"))
    assert gap == "" and record["verified"]["pain_quotes"][0]["source_id"] == "hn-50684940"


@pytest.mark.parametrize("answer, reason", [
    ({"kind": "announcement_or_pitch", "built_or_offers_evidence": "so we built our own and fully open-sourced it!"},
     "is not its author's own open problem (announcement_or_pitch)"),
    # 7H.3's failure: the sentence sounds unresolved; the post-level fact the model copied decides
    ({"built_or_offers_evidence": "so we built our own and fully open-sourced it!"},
     "comes from a post whose author built or offers a fix"),
])
def test_an_already_built_solution_is_rejected(answer, reason) -> None:
    record, gap = _gate("hn-50182883", "hn-50773852", answers={"hn-50182883": answer})
    assert gap.endswith("has 0")
    assert _reasons(record)["hn-50182883"] == f"source qualification: {reason}"


@pytest.mark.parametrize("resolved, passes", [
    ("", True), ("none", True), ("N/A", True),
    ("so we built our own and fully open-sourced it!", False), ("Support restored my access yesterday", False),
])
def test_unresolved_versus_resolved(resolved, passes) -> None:
    # a classifier that calls the sentence unresolved but quotes "solved" words from the post: the words win
    record, gap = _gate("hn-50773852", "hn-50699863", answers={"hn-50773852": {"solved_evidence": resolved}})
    assert (gap == "") is passes
    if not passes:
        assert _reasons(record)["hn-50773852"] == "source qualification: comes from a post that says the problem is solved"


@pytest.mark.parametrize("answer, reason", [
    ({"kind": "announcement_or_pitch"}, "is not its author's own open problem (announcement_or_pitch)"),
    ({"kind": "general_opinion"}, "is not its author's own open problem (general_opinion)"),
    ({"built_or_offers_evidence": "We are working on something better."},
     "comes from a post whose author built or offers a fix"),
])
def test_a_promotional_pitch_is_rejected(answer, reason) -> None:
    record, gap = _gate("hn-50198389", "hn-50773852", answers={"hn-50198389": answer})
    assert gap.endswith("has 0")
    assert _reasons(record)["hn-50198389"] == f"source qualification: {reason}"


def test_a_survey_question_and_an_announcement_are_rejected() -> None:
    answers = {"hn-50149426": {"kind": "question_or_survey"},
               "hn-50465329": {"kind": "own_unresolved_problem", "built_or_offers_evidence": "I made a app in rust"}}
    record, gap = _gate("hn-50149426", "hn-50465329", "hn-50773852", answers=answers)
    assert gap.endswith("has 0")
    assert _reasons(record)["hn-50149426"] == "source qualification: is not its author's own open problem (question_or_survey)"
    assert _reasons(record)["hn-50465329"] == "source qualification: comes from a post whose author built or offers a fix"


@pytest.mark.parametrize("kind", ["ambiguous", "quoted_from_someone_else", "already_solved", "promotion"])
def test_every_other_kind_fails_closed(kind) -> None:
    record, _ = _gate("hn-50773852", "hn-50699863", answers={"hn-50773852": {"kind": kind}})
    assert _reasons(record)["hn-50773852"] == f"source qualification: is not its author's own open problem ({kind})"


@pytest.mark.parametrize("change, reason", [
    ({"experience_evidence": "locked out of my Microsoft 365 tenant admin account"},  # context, not the sentence
     "has no words copied from the sentence showing its author has the problem"),
    ({"source_id": "hn-50699863"}, "was qualified under another source id"),
    ({"desired_outcome": " "}, "has an incomplete problem description"),
])
def test_a_classifier_cannot_invent_or_move_the_problem(change, reason) -> None:
    record, _ = _gate("hn-50773852", "hn-50699863", answers={"hn-50773852": change})
    assert _reasons(record)["hn-50773852"] == f"source qualification: {reason}"


def test_the_problem_may_be_worded_in_any_words() -> None:
    # 7H.4: no word-overlap rule; 7H.3 rejected an obstacle that shared no word with its sentence
    answers = {sid: {"obstacle": "cannot get back into the account"} for sid in ("hn-50773852", "hn-50699863")}
    _, gap = _gate("hn-50773852", "hn-50699863", answers=answers)
    assert gap == ""


def test_an_off_schema_classification_counts_nothing() -> None:
    with pytest.raises(ValueError):
        SourceQualification.model_validate(qualified("hn-1", "x y z", speaker="the author"))
    record, gap = _gate("hn-50773852", "hn-50699863", answers={"hn-50773852": {"statement": "maybe"}})
    assert gap.endswith("has 0") and _reasons(record)["hn-50773852"] == "source qualification: has no valid source qualification"


# --- same-problem comparison ------------------------------------------------------------------------------------

def test_similar_topic_but_different_problems_is_rejected() -> None:
    judge = _judge("Apple controls on macOS", relation="related_but_distinct", same_obstacle="no")
    record, gap = _gate("hn-50754465", "hn-50760417", judge=judge)
    assert gap.endswith("has 0")
    assert set(_reasons(record).values()) == {"cross-source problem check: relation is related_but_distinct"}


def test_different_desired_outcomes_are_rejected_even_if_the_relation_says_same() -> None:
    judge = _judge("reviewing Dependabot vulnerability reports by hand", same_desired_outcome="no")
    record, gap = _gate("hn-50377668", "hn-50186510", judge=judge)
    assert set(_reasons(record).values()) == {"cross-source problem check: same_desired_outcome: no"}


@pytest.mark.parametrize("changes, reason", [
    ({"same_task": "unclear"}, "same_task: unclear"),
    ({"same_task": "no"}, "same_task: no"),  # similar wording, different underlying tasks
    ({"same_desired_outcome": "unclear"}, "same_desired_outcome: unclear"),
    ({"relation": "different_problem"}, "relation is different_problem"),  # same broad category, unrelated
    ({"relation": "insufficient_evidence"}, "relation is insufficient_evidence"),  # ambiguous evidence
    ({"authors_with_shared_need": []}, "not among the authors with the shared need"),
    ({"shared_problem": "software development productivity"},
     "the shared problem is only a broad category (software development productivity)"),
])
def test_any_doubt_in_the_comparison_postpones(changes, reason) -> None:
    record, gap = _gate("hn-50773852", "hn-50699863", judge=_judge(changes.pop("shared_problem", LOCKOUT), **changes))
    assert gap.endswith("has 0")
    assert set(_reasons(record).values()) == {f"cross-source problem check: {reason}"}


def test_comparison_evidence_must_come_from_each_authors_own_sentence() -> None:
    # "locked out" is in hn-50773852's context but the judge credits it to the GitHub author
    judge = _judge(LOCKOUT, evidence={"hn-50699863": "I misconfigured an MFA setting"})
    record, gap = _gate("hn-50773852", "hn-50699863", judge=judge)
    assert gap.endswith("has 1")
    assert _reasons(record) == {"hn-50699863": "cross-source problem check: problem evidence not copied from this sentence"}


# --- stored approvals and the real prompt ------------------------------------------------------------------------

def test_a_stored_approval_rechecks_the_qualification_and_the_comparison() -> None:
    record, gap = _gate("hn-50773852", "hn-50699863")
    assert gap == ""
    venture = VentureRecord(venture_id="ven_q", title="t", venture_type=VentureType.DIGITAL_PRODUCT)
    venture.metadata.update(demand_evidence=record, demand_approval=demand_approval_record("ven_q", record))
    assert demand_approval_gap(venture, owner_match_review=owner_approves) == ""
    # someone who can write state/ edits the audit and recomputes the digest: today's rules still reject it
    record["verified"]["pain_quotes"][0]["qualification"]["kind"] = "quoted_from_someone_else"
    venture.metadata["demand_approval"] = demand_approval_record("ven_q", record)
    assert demand_approval_gap(venture, owner_match_review=owner_approves) == (
        f"approval evidence: {record['verified']['pain_quotes'][0]['sentence_id']} is not its author's own "
        "open problem (quoted_from_someone_else)")
    record["verified"]["pain_quotes"][0]["qualification"]["kind"] = "own_unresolved_problem"
    for stored in record["problem_match"]["judgements_unverified"]:  # both orders, so they still agree
        stored["same_task"] = "unclear"
    venture.metadata["demand_approval"] = demand_approval_record("ven_q", record)
    assert demand_approval_gap(venture, owner_match_review=owner_approves) == (
        "approval evidence fails the same-problem check: same_task: unclear")


class _Recorder(MockLLMClient):
    def __init__(self) -> None:
        super().__init__()
        self.prompts: list[str] = []

    def generate_structured(self, *, system_instruction, prompt, response_model, fast=False):
        if response_model is SourceQualification:
            self.prompts.append(prompt)
        return super().generate_structured(system_instruction=system_instruction, prompt=prompt,
                                           response_model=response_model, fast=fast)


def test_the_real_qualification_prompt_sees_one_author_and_the_exact_text_only() -> None:
    llm = _Recorder()
    record, gap = verify_demand_evidence(
        ResearchBrief(summary="s", top_opportunity="t", recommended_venture_type="digital_product", target_audience="a",
                      competitors=[CompetitorClaim(name="Bonsai", url="https://www.hellobonsai.com/pricing")],
                      pain_quotes=[{"source_id": s, "sentence_id": _sentence_id(_digest(), s),
                                    "why_unmet_need": "RESEARCHER-REASON", "demand_type": "unresolved_problem"}
                                   for s in ("hn-50773852", "hn-50699863")]),
        _digest(), lambda claims: [CompetitorEvidence(name=c.name, url=c.url, status="verified") for c in claims],
        judge_problem=_judge(LOCKOUT), qualify_source=lambda author: judge_source_qualification(llm, author),
        judge_fit=FIT["judge_fit"], product_capabilities=FIT["product_capabilities"],
        owner_match_review=owner_approves)
    assert gap == ""
    first, second = llm.prompts
    assert f"Cited sentence: {CITED['hn-50773852']}" in first and POSTS["hn-50773852"][2] in first
    assert CITED["hn-50699863"] not in first  # never another author
    assert "RESEARCHER-REASON" not in first and "own_unresolved_problem only if" in first
    # post-level facts are asked before the category (7H.3 asked them last and Qwen never reported any)
    assert first.index("built_or_offers_evidence") < first.index("solved_evidence") < first.index("3. affected")
    assert first.index("3. affected") < first.index("4. specificity") < first.index("5. kind")  # facts first
    assert "SourceQualification" in LOCAL_VERIFY_SCHEMAS  # temperature 0 and seed 42 on a local model


class _ComparisonRecorder(MockLLMClient):
    def __init__(self) -> None:
        super().__init__()
        self.prompts: list[str] = []

    def generate_structured(self, *, system_instruction, prompt, response_model, fast=False):
        if response_model is ProblemMatchJudgement:
            self.prompts.append(prompt)
        return super().generate_structured(system_instruction=system_instruction, prompt=prompt,
                                           response_model=response_model, fast=fast)


def test_the_real_comparison_reads_the_original_records_not_the_qualification_readings() -> None:
    from avc.agents import judge_shared_problem
    llm = _ComparisonRecorder()
    answers = {sid: {"task": "READING-TASK", "obstacle": "READING-OBSTACLE", "desired_outcome": "READING-WANT"}
               for sid in ("hn-50773852", "hn-50699863")}
    record, gap = _gate("hn-50773852", "hn-50699863", answers=answers,
                        judge=lambda quotes: judge_shared_problem(llm, quotes))
    assert gap == ""
    prompt, reversed_prompt = llm.prompts  # 7H.7: both author orders, the same records
    assert reversed_prompt.index(json.dumps(CITED["hn-50699863"], ensure_ascii=False)) < reversed_prompt.index(
        json.dumps(CITED["hn-50773852"], ensure_ascii=False))
    assert "never reuse another author's description" in prompt
    # 7H.6: the readings steered 7H.5's comparison; they stay in the audit, never in the comparison prompt
    assert "READING-" not in prompt
    assert record["verified"]["pain_quotes"][0]["qualification"]["task"] == "READING-TASK"
    fenced = prompt[prompt.index("<<<UNTRUSTED DATA"):prompt.index("<<<END UNTRUSTED DATA")]
    assert all(json.dumps(CITED[s], ensure_ascii=False) in fenced for s in ("hn-50773852", "hn-50699863"))
    assert "Microsoft 365 tenant admin" in fenced  # surrounding text from the original record, inside the fence
    assert "Account recovery" not in prompt and "Proposed product" not in prompt  # product fit is separate
    # describe and compare first, decide last (Qwen that decided per author first answered unclear throughout)
    order = ["1. authors", "desired_outcome", "obstacle", "manifestation", "3. differences_explanation",
             "4. same_task", "5. relation", "7. authors_with_shared_need"]
    assert [prompt.index(step) for step in order] == sorted(prompt.index(step) for step in order)
    from avc.agents import PROBLEM_JUDGE_INSTRUCTION
    assert "doubt" not in PROBLEM_JUDGE_INSTRUCTION and "by meaning, not by wording" in prompt
    assert list(ProblemMatchJudgement.model_fields)[0] == "authors"
    assert list(ProblemMatchJudgement.model_fields)[-2:] == ["shared_problem", "authors_with_shared_need"]
    assert "opportunity_solves_it" not in ProblemMatchJudgement.model_fields


# --- 7H.6 regressions (CALIBRATION material only) ----------------------------------------------------------------

def test_different_mechanisms_with_the_same_task_and_wanted_result_pass() -> None:
    # the obstacle is supporting evidence: an MFA mistake and an undelivered SMS block the same result
    record, gap = _gate("hn-50773852", "hn-50699863", judge=_judge(LOCKOUT, same_obstacle="no"))
    assert gap == "" and record["problem_match"]["judgements_unverified"][0]["same_obstacle"] == "no"


@pytest.mark.parametrize("changes, reason", [
    ({"same_desired_outcome": "no", "relation": "related_but_distinct"}, "relation is related_but_distinct"),
    ({"same_desired_outcome": "no"}, "same_desired_outcome: no"),  # same topic, different wanted results
    ({"same_task": "no"}, "same_task: no"),  # similar wording, different underlying tasks
])
def test_task_and_wanted_result_decide_even_when_the_obstacle_matches(changes, reason) -> None:
    record, gap = _gate("hn-50773852", "hn-50699863", judge=_judge(LOCKOUT, same_obstacle="yes", **changes))
    assert gap.endswith("has 0")
    assert set(_reasons(record).values()) == {f"cross-source problem check: {reason}"}


@pytest.mark.parametrize("specificity", ["feeling_or_mood_only", "general_criticism", "unclear"])
def test_a_feeling_or_broad_criticism_without_a_concrete_blocked_task_does_not_qualify(specificity) -> None:
    # 7H.5's comparison accepted C13 ("struggling to enjoy work" / "AI took something away from the work")
    record, gap = _gate("hn-50773852", "hn-50699863", answers={"hn-50773852": {"specificity": specificity}})
    assert gap.endswith("has 0")
    assert _reasons(record)["hn-50773852"] == (
        f"source qualification: names no concrete thing its author cannot get done ({specificity})")


# --- Stage 7H.5 regressions (CALIBRATION material only) -----------------------------------------------------------

def test_a_general_opinion_about_a_company_is_not_its_authors_problem() -> None:
    # 7H.4 qualified hn-50760417 ("The core problem is that Apple does not actually provide granular APIs ...")
    answers = {"hn-50760417": {"affected": "a_company_product_or_industry"}}
    record, gap = _gate("hn-50760417", "hn-50754465", answers=answers)
    assert gap.endswith("has 0")  # two sources can no longer qualify, so the second is not sent
    assert _reasons(record)["hn-50760417"] == (
        "source qualification: does not say its author has the problem (a_company_product_or_industry)")


@pytest.mark.parametrize("affected", ["people_or_users_in_general", "nobody_specific", "unclear"])
def test_anyone_but_the_author_being_affected_fails_closed(affected) -> None:
    record, _ = _gate("hn-50773852", "hn-50699863", answers={"hn-50773852": {"affected": affected}})
    assert _reasons(record)["hn-50773852"] == f"source qualification: does not say its author has the problem ({affected})"


def test_different_authentication_failures_with_the_same_account_access_need_pass() -> None:
    # MFA misconfiguration vs SMS codes not delivered: different manifestations, one need (get back into the account)
    record, gap = _gate("hn-50773852", "hn-50699863")
    assert gap == ""
    stored = record["problem_match"]["judgements_unverified"][0]
    assert stored["relation"] == "same_specific_need" and stored["manifestation_differences"]
    assert {a["manifestation"] for a in stored["authors"]} == {"case of hn-50773852", "case of hn-50699863"}


def test_a_product_that_only_fixes_one_authors_manifestation_is_postponed() -> None:
    from _fit import anchored
    from avc.models import ProductFitVerdict

    def fit_sms_only(authors, capabilities):  # e.g. an SMS-delivery checker: nothing for a misconfigured MFA policy
        return [ProductFitVerdict.model_validate(
            anchored(a["source_id"], a["quote"]) if a["source_id"] == "hn-50699863" else
            {**anchored(a["source_id"], a["quote"]), "verdict": "does_not_solve", "citations": []})
            for a in authors]
    record, gap = _gate("hn-50773852", "hn-50699863", judge_fit=fit_sms_only)
    assert record["problem_match"]["judgements_unverified"][0]["relation"] == "same_specific_need"  # same need ...
    assert gap == "the product does not directly solve hn-50773852's problem (product fit: does_not_solve)"


def test_copied_evidence_may_skip_words_with_an_ellipsis_but_never_reorder_or_invent() -> None:
    # 7H.8: Qwen shortened a long quote with "...", and a genuine author was rejected for it
    from avc.boardroom import _anchored
    text = "I feel like things are getting too complex, which causes every bug-fixing session to feel like whack-a-mole."
    assert _anchored("things are getting too complex... causes every bug", text)
    assert _anchored("things are getting too complex… causes every bug", text)
    assert not _anchored("causes every bug ... things are getting", text)  # out of order
    assert not _anchored("things ... complex ... causes", text)  # one-word pieces prove nothing
    assert not _anchored("too complex without bugs", text)
    assert not _anchored("plex which causes", text)  # whole words only
    assert not _anchored("i feel ... things are ... too complex ... every bug", text)  # at most 3 pieces
    assert not _anchored("i feel ... are getting", text)  # stitched pairs: no piece of 3+ words
