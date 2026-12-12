"""Stage 7F: two verified sentences count only if an independent check says they state ONE specific problem."""

from __future__ import annotations

from pathlib import Path

import pytest

from avc.agents import ResearchBrief, judge_shared_problem
from avc.boardroom import BoardroomOrchestrator, verify_demand_evidence
from avc.config import Settings
from avc.llm import MockLLMClient, SprintDeadlineExceeded
from avc.models import CompetitorClaim, ProblemMatchJudgement
from avc.research import CompetitorEvidence, LiveMarketDigest, MarketSignalItem
from avc.state import StateStore
from avc.telegram_bot import TelegramController
from avc.treasury import TreasuryManager
from _fit import FIT, SAME, qualified  # noqa: E402

POSTS = {
    "hn-201": "I spend hours every week matching invoices to bank lines by hand.",
    "hn-202": "We keep matching bank transactions to invoices manually and it is so slow.",
    "hn-203": "I can't find a good way to keep my dog's vaccination records together.",
    "hn-204": "We built a tool that matches invoices to bank lines. Check it out.",
}
BONSAI = CompetitorClaim(name="Bonsai", url="https://www.hellobonsai.com/pricing", claimed_price="$21/mo")
SHARED = "matching invoices to bank transactions by hand takes hours"


def _digest() -> LiveMarketDigest:
    return LiveMarketDigest(
        source_status={"pain_search": "ok"},
        items=[
            MarketSignalItem(source="pain_search", title=f"Ask HN: post {sid}",
                             url=f"https://news.ycombinator.com/item?id={sid[3:]}", summary=text,
                             author=f"user-{sid}")
            for sid, text in POSTS.items()
        ],
    )


def _brief(*sids: str) -> ResearchBrief:
    return ResearchBrief(
        summary="s", top_opportunity="Invoice matcher", recommended_venture_type="digital_product",
        target_audience="a", competitors=[BONSAI],
        pain_quotes=[{"source_id": s, "sentence_id": f"{s}#s1", "why_unmet_need": f"RESEARCHER-REASON-{s}",
                      "demand_type": "unresolved_problem"} for s in sids],
    )


def _verified(claims):
    return [CompetitorEvidence(name=c.name, url=c.url, status="verified", price_evidence=["$21"]) for c in claims]


def _judge(verdicts: dict[str, str], shared: str = SHARED, calls: list | None = None):
    def judge(quotes):
        if calls is not None:
            calls.append(quotes)
        text = {q["sentence_id"]: q["quote"] for q in quotes}
        # `verdicts`: sentence id as the judge writes it -> "same_problem" if listed with the shared need
        return ProblemMatchJudgement(
            shared_problem=shared, **SAME,
            authors=[{"sentence_id": sid, "task": text.get(sid.strip(" []"), ""), "obstacle": "o",
                      "desired_outcome": text.get(sid.strip(" []"), ""),
                      "evidence": text.get(sid.strip(" []"), "")} for sid in verdicts],
            authors_with_shared_need=[sid for sid, v in verdicts.items() if v.strip().lower() == "same_problem"],
        )
    return judge


def _gate(*sids: str, judge, **kw):
    return verify_demand_evidence(_brief(*sids), _digest(), _verified, judge_problem=judge, **{**FIT, **kw})


def _reasons(record) -> list[str]:
    return [q["reason"] for q in record["unverified"]["pain_quotes"]]


def test_two_sources_stating_the_same_problem_pass_with_exact_provenance() -> None:
    record, gap = _gate("hn-201", "hn-202", judge=_judge({"hn-201#s1": "same_problem", "hn-202#s1": "same_problem"}))
    assert gap == ""
    quotes = record["verified"]["pain_quotes"]
    assert [q["quote"] for q in quotes] == [POSTS["hn-201"], POSTS["hn-202"]]
    assert all(POSTS[q["source_id"]][q["start"]:q["end"]] == q["quote"] for q in quotes)
    assert [j["shared_problem"] for j in record["problem_match"]["judgements_unverified"]] == [SHARED, SHARED]


@pytest.mark.parametrize("other", ["different_problem", "unclear", "", "same problem", "maybe"])
def test_unrelated_or_ambiguous_second_source_postpones(other: str) -> None:
    record, gap = _gate("hn-201", "hn-203", judge=_judge({"hn-201#s1": "same_problem", "hn-203#s1": other}))
    assert gap == "needs 2+ distinct sources by distinct authors stating the same specific problem, has 1"
    assert [q["source_id"] for q in record["verified"]["pain_quotes"]] == ["hn-201"]
    [dropped] = record["unverified"]["pain_quotes"]
    assert dropped["source_id"] == "hn-203" and dropped["quote"] == POSTS["hn-203"]  # provenance kept for the audit
    assert dropped["reason"].startswith("cross-source problem check: ")


def test_no_named_shared_problem_counts_nothing() -> None:
    verdicts = {"hn-201#s1": "same_problem", "hn-202#s1": "same_problem"}
    record, gap = _gate("hn-201", "hn-202", judge=_judge(verdicts, shared="  "))
    assert gap.endswith("has 0")
    assert _reasons(record) == ["cross-source problem check: no shared problem named"] * 2


@pytest.mark.parametrize("bad_id", ["hn-999#s1", "hn-202#s2"])  # not a verified sentence / wrong sentence
def test_a_judge_naming_any_sentence_outside_the_evidence_counts_nothing(bad_id) -> None:
    def judge(quotes):
        text = {q["sentence_id"]: q["quote"] for q in quotes}
        authors = [{"sentence_id": s, "task": text[s], "obstacle": "o", "desired_outcome": text[s], "evidence": text[s]}
                   for s in text]
        return ProblemMatchJudgement(shared_problem=SHARED, **SAME, authors=authors,
                                     authors_with_shared_need=[*text, bad_id])
    record, gap = _gate("hn-201", "hn-202", judge=judge)
    assert gap.endswith("has 0")
    assert _reasons(record) == [f"cross-source problem check: the judge named sentence ids that are not in the "
                                f"evidence ({bad_id})"] * 2


def test_a_listed_author_without_a_problem_description_never_counts() -> None:
    def judge(quotes):
        return ProblemMatchJudgement(
            shared_problem=SHARED, **SAME,
            authors=[{"sentence_id": "hn-201#s1", "task": POSTS["hn-201"], "obstacle": "o",
                      "desired_outcome": POSTS["hn-201"], "evidence": POSTS["hn-201"]}],
            authors_with_shared_need=["hn-201#s1", "hn-202#s1"])
    record, gap = _gate("hn-201", "hn-202", judge=judge)
    assert gap.endswith("has 1")
    assert _reasons(record) == ["cross-source problem check: no problem description for this author"]


def test_bracketed_ids_and_case_are_normalised() -> None:
    _, gap = _gate("hn-201", "hn-202", judge=_judge({"[hn-201#s1]": "Same_Problem", " hn-202#s1": "same_problem "}))
    assert gap == ""


def test_announcements_and_single_sources_never_reach_the_judge() -> None:
    # 7H.3: no word list decides this any more; source qualification classifies hn-204 as the author's own product
    def qualify(author):
        if author["source_id"] == "hn-204":
            return qualified("hn-204", author["quote"], kind="announcement_or_pitch",
                             built_or_offers_evidence="We built a tool that matches invoices to bank lines.")
        return qualified(author["source_id"], author["quote"])

    calls: list = []
    record, gap = _gate("hn-201", "hn-204", judge=_judge({}, calls=calls), qualify_source=qualify)
    assert calls == [] and gap == "needs 2+ sources by distinct authors that each state their own open problem, has 1"
    assert _reasons(record) == ["source qualification: is not its author's own open problem (announcement_or_pitch)"]


def test_judge_failure_postpones_but_a_deadline_still_stops_the_sprint() -> None:
    def broken(quotes):
        raise ValueError("bad json")

    assert _gate("hn-201", "hn-202", judge=broken)[1] == "same-problem check unavailable (ValueError)"

    def late(quotes):
        raise SprintDeadlineExceeded("time")

    with pytest.raises(SprintDeadlineExceeded):
        _gate("hn-201", "hn-202", judge=late)


class _RecordingLLM(MockLLMClient):
    def __init__(self, verdict: str = "same_problem") -> None:
        super().__init__(preferred_venture_type="digital_product")
        self.verdict = verdict
        self.judge_prompts: list[str] = []

    def generate_structured(self, *, system_instruction, prompt, response_model, fast=False):
        result = super().generate_structured(system_instruction=system_instruction, prompt=prompt,
                                             response_model=response_model, fast=fast)
        if response_model is ProblemMatchJudgement:
            self.judge_prompts.append(prompt)
            if self.verdict != "same_problem":
                result.authors_with_shared_need = []
        return result


def test_judge_sees_exact_record_text_but_not_the_researchers_reasons() -> None:
    llm = _RecordingLLM()
    calls: list = []

    def judge(quotes):
        calls.append(quotes)
        return judge_shared_problem(llm, quotes)

    _, gap = _gate("hn-201", "hn-202", judge=judge)
    assert gap == ""
    prompt, reversed_prompt = llm.judge_prompts  # 7H.7: one call per author order
    assert prompt.index(POSTS["hn-201"]) < prompt.index(POSTS["hn-202"])
    assert reversed_prompt.index(POSTS["hn-202"]) < reversed_prompt.index(POSTS["hn-201"])
    assert prompt.count("Surrounding text, only to clarify the cited sentence: ") == 2
    assert "RESEARCHER-REASON" not in prompt and "unresolved_problem" not in prompt
    # 7H.6: never the qualification judge's readings, never the product (product fit decides that separately)
    assert "fixture task" not in prompt and "fixture obstacle" not in prompt and "Invoice matcher" not in prompt


def _orch(tmp_path: Path, llm: MockLLMClient) -> tuple[StateStore, BoardroomOrchestrator]:
    settings = Settings(
        AVC_DRY_RUN=True, AVC_MULTI_SPRINT_MODE=False, AVC_ROOT_DIR=tmp_path,
        AVC_STATE_DIR=tmp_path / "state", AVC_DOCS_DIR=tmp_path / "docs",
    )
    store = StateStore(settings.resolved_state_dir, settings.resolved_docs_dir)
    treasury = TreasuryManager(store, settings.allowed_vendors)
    telegram = TelegramController(bot_token="", chat_id="", state_store=store, treasury=treasury)
    return store, BoardroomOrchestrator(settings=settings, state_store=store, llm=llm, treasury=treasury, telegram=telegram)


def test_sprint_postpones_when_the_judge_finds_different_problems(tmp_path: Path) -> None:
    llm = _RecordingLLM(verdict="different_problem")
    store, orch = _orch(tmp_path, llm)
    sprint = orch.run_sprint()
    assert sprint.outcome_summary.startswith("Postponed launch"), sprint.outcome_summary
    assert "same specific problem, has 0" in sprint.outcome_summary
    assert store.load_ventures() == []
    assert len(llm.judge_prompts) == 2 and all("Proposed product" not in p for p in llm.judge_prompts)


def test_sprint_launch_keeps_the_problem_match_audit(tmp_path: Path) -> None:
    store, orch = _orch(tmp_path, _RecordingLLM())
    orch.run_sprint()
    [venture] = store.load_ventures()
    match = venture.metadata["demand_evidence"]["problem_match"]
    assert [j["relation"] for j in match["judgements_unverified"]] == ["same_specific_need"] * 2
    assert match["owner_review"]["status"] == "synthetic_stand_in"  # mock run on synthetic records only
    assert len(venture.metadata["demand_evidence"]["verified"]["pain_quotes"]) == 2
