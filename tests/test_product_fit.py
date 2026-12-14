"""Stage 7H.1: product fit is checked per author, apart from the same-problem check, against listed capabilities only.

Every test runs AVC's real demand gate (verify_demand_evidence) with controlled offline judge replies."""
from __future__ import annotations

import json
import re
from pathlib import Path

import httpx
import pytest
from pydantic import ValidationError

from _fit import CAPABILITIES, FIT, SAME, anchored, fit_all, fit_record, judgement, owner_approves, qualify_all, verdict
from avc.agents import PRODUCT_FIT_INSTRUCTION, DebateTurn, ResearchBrief, judge_product_fit, judge_shared_problem
from avc.boardroom import (
    BoardroomOrchestrator,
    concrete_capabilities,
    demand_approval_gap,
    demand_approval_record,
    product_fit_gap,
    verify_demand_evidence,
)
from avc.config import Settings
from avc.llm import (
    LOCAL_VERIFY_SAMPLING,
    BudgetExceededError,
    LocalLLMInvalidOutput,
    LocalLLMUnavailable,
    LocalOllamaProvider,
    MockLLMClient,
    OpenAICompatibleProvider,
    SprintDeadlineExceeded,
)
from avc.models import (
    BoardroomDecision,
    CompetitorClaim,
    ProblemMatchJudgement,
    ProductFitVerdict,
    VentureRecord,
    VentureType,
)
from avc.research import CompetitorEvidence, LiveMarketDigest, MarketSignalItem
from avc.state import StateStore
from avc.telegram_bot import TelegramController
from avc.treasury import TreasuryManager

TEXTS = {
    "ann": "I spend hours every week matching invoices to bank lines by hand. Our accountant waits on me.",
    "ben": "Reconciling invoices against the bank export takes me a full day every month and I hate it.",
    "cat": "I wish there was a tool that matched my bank lines to invoices.",
}
IDS = {"ann": "hn-1", "ben": "hn-2", "cat": "hn-3"}
SENTENCE = {IDS[n]: t.split(". ")[0].rstrip(".") + "." for n, t in TEXTS.items()}  # each record's s1
PARAPHRASE = "OTHER-JUDGE PARAPHRASE of the problem"
DESCRIPTION = "A desktop tool for freelancers' month-end bookkeeping."


def _digest(synthetic: bool = False, authors=("ann", "ben", "cat")) -> LiveMarketDigest:
    return LiveMarketDigest(source_status={"pain_search": "ok"}, items=[
        MarketSignalItem(source="pain_search", title=f"Ask HN: invoices ({name})", summary=TEXTS[name], author=name,
                         url=f"https://news.ycombinator.com/item?id={IDS[name][3:]}", synthetic=synthetic)
        for name in authors
    ])


def _brief(*names: str) -> ResearchBrief:
    return ResearchBrief(
        summary="s", top_opportunity="Invoice matcher", recommended_venture_type="digital_product", target_audience="a",
        competitors=[CompetitorClaim(name="Bonsai", url="https://www.hellobonsai.com/pricing")],
        pain_quotes=[{"source_id": IDS[n], "sentence_id": f"{IDS[n]}#s1", "why_unmet_need": "x",
                      "demand_type": "unresolved_problem"} for n in names],
    )


def _verified(claims):
    return [CompetitorEvidence(name=c.name, url=c.url, status="verified") for c in claims]


def _same(quotes) -> ProblemMatchJudgement:
    return judgement(quotes, shared="Matching bank lines to invoices by hand takes hours",
                     authors=[{**verdict(q), "obstacle": f"{PARAPHRASE} ({q['author']})"} for q in quotes])


def _verdicts(*pairs):
    """judge_fit returning the given (source_id, verdict, cited capability numbers) triples, whatever it is asked."""
    calls = []

    def judge(authors, capabilities):
        calls.append((authors, capabilities))
        out = []
        for sid, verdict, numbers in pairs:
            said = SENTENCE.get(sid, "invoices by hand here")
            cites = [{"number": n, "how_it_solves": (f"{capabilities[n - 1]}, for: {said}" if 1 <= n <= len(capabilities)
                                                     else f"invoices, for: {said}")} for n in numbers]
            out.append(ProductFitVerdict(source_id=sid, sentence_evidence=said, author_problem="matching invoices",
                                         verdict=verdict, citations=cites, explanation="x"))
        return out

    judge.calls = calls
    return judge


def _gate(*names, judge_fit=fit_all, capabilities=CAPABILITIES, judge_problem=_same, digest=None, **kw):
    return verify_demand_evidence(_brief(*names), digest or _digest(), _verified, judge_problem=judge_problem,
                                  judge_fit=judge_fit, product_capabilities=capabilities,
                                  **{"qualify_source": qualify_all, "owner_match_review": owner_approves, **kw})


def test_a_product_that_directly_solves_both_authors_problem_passes() -> None:
    judge = _verdicts(("hn-1", "directly_solves", [1]), ("hn-2", "directly_solves", [1, 2]))
    record, gap = _gate("ann", "ben", judge_fit=judge)
    assert gap == ""
    [(authors, caps)] = judge.calls
    assert caps == CAPABILITIES and [a["source_id"] for a in authors] == ["hn-1", "hn-2"]
    # each author arrives with its own post text, exact sentence and the problem attributed to it
    assert authors[0]["quote"] == "I spend hours every week matching invoices to bank lines by hand."
    assert "Our accountant waits on me." in authors[0]["context"]
    # the same-problem judge's reading is never handed to the fit judge, but stays in the audit record
    assert all(set(a) == {"source_id", "title", "quote", "context"} for a in authors)
    assert PARAPHRASE in record["problem_match"]["judgements_unverified"][0]["authors"][0]["obstacle"]
    assert [v["verdict"] for v in record["product_fit"]["verdicts"]] == ["directly_solves"] * 2
    assert record["product_fit"]["capabilities_status"] == "proposed, not verified in the built product"


@pytest.mark.parametrize("second, why", [
    ("partially_addresses", "partial solution"),
    ("does_not_solve", "related product, or one that only helps complain about the problem"),
    ("uncertain", "the judge could not tell"),
])
def test_every_author_must_be_directly_solved(second: str, why: str) -> None:
    judge = _verdicts(("hn-1", "directly_solves", [1]), ("hn-2", second, []))
    record, gap = _gate("ann", "ben", judge_fit=judge)
    assert gap == f"the product does not directly solve hn-2's problem (product fit: {second})", why


def test_a_product_that_solves_only_one_of_three_authors_is_postponed() -> None:
    judge = _verdicts(("hn-1", "directly_solves", [1]), ("hn-2", "does_not_solve", []), ("hn-3", "does_not_solve", []))
    assert _gate("ann", "ben", "cat", judge_fit=judge)[1].startswith("the product does not directly solve hn-2")


@pytest.mark.parametrize("pairs, gap", [
    ([("hn-1", "directly_solves", [1])], "product-fit verdict for hn-2 is missing"),
    ([("hn-1", "directly_solves", [1]), ("hn-1", "directly_solves", [1]), ("hn-2", "directly_solves", [1])],
     "product-fit verdict for hn-1 is duplicated"),
    ([("hn-1", "directly_solves", [1]), ("hn-2", "directly_solves", [1]), ("hn-9", "directly_solves", [1])],
     "product-fit verdict for a source that is not counted (hn-9)"),
    ([], "product-fit verdict for hn-1 is missing"),
    ([("hn-1", "directly_solves", []), ("hn-2", "directly_solves", [1])], "product-fit verdict for hn-1 cites no listed capability"),
    ([("hn-1", "directly_solves", [3]), ("hn-2", "directly_solves", [1])],
     "product-fit verdict for hn-1 cites a capability that is not listed"),
    ([("hn-1", "directly_solves", [0]), ("hn-2", "directly_solves", [1])],
     "product-fit verdict for hn-1 cites a capability that is not listed"),
    ([("hn-1", "directly_solves", [1, 1]), ("hn-2", "directly_solves", [1])], "product-fit verdict for hn-1 cites a capability twice"),
])
def test_missing_duplicate_unknown_or_uncited_verdicts_postpone(pairs, gap) -> None:
    assert _gate("ann", "ben", judge_fit=_verdicts(*pairs))[1] == gap


@pytest.mark.parametrize("capabilities", [
    [],
    ["Helps users solve their problems faster with AI"],
    ["A powerful AI platform", "matches bank statement lines to open invoices automatically"],  # one vague entry
    ["Makes it easier"] * 3,
    [f"matches bank statement lines to invoice batch {n}" for n in range(9)],  # over the 8-capability limit
])
def test_an_unspecified_or_vague_product_is_postponed_without_asking_the_judge(capabilities) -> None:
    judge = _verdicts(("hn-1", "directly_solves", [1]), ("hn-2", "directly_solves", [1]))
    record, gap = _gate("ann", "ben", judge_fit=judge, capabilities=capabilities)
    assert gap.startswith("product is not specified concretely") and judge.calls == []


def test_concrete_capabilities_keep_only_named_functions() -> None:
    assert concrete_capabilities(["finds the escalation email of a named manager at a company",
                                  "helps users with support issues", 7, "  sends   follow-up emails to that manager  "]) == [
        "finds the escalation email of a named manager at a company", "sends follow-up emails to that manager"]
    assert concrete_capabilities("not a list") == []


GOOD = {"source_id": "hn-1", "sentence_evidence": "I spend hours every week matching invoices", "author_problem": "p",
        "verdict": "directly_solves",
        "citations": [{"number": 1, "how_it_solves": "matches bank lines to invoices, ending the hours of matching"}],
        "explanation": "x"}


@pytest.mark.parametrize("change", [
    {"verdict": "yes"}, {"verdict": "Directly_Solves"},
    {"citations": [{"number": "1", "how_it_solves": "h"}]}, {"citations": [{"number": True, "how_it_solves": "h"}]},
    {"citations": [{"number": 1.0, "how_it_solves": "h"}]}, {"citations": [{"number": 1}]},
    {"citations": [{"number": 1, "how_it_solves": "h", "verified": True}]}, {"citations": [1]},
    {"capability_numbers": [1]}, {"approved": True}, {"source_id": 1}, {"author_problem": None},
])
def test_the_verdict_schema_is_strict(change) -> None:
    ProductFitVerdict.model_validate(GOOD)
    with pytest.raises(ValidationError):
        ProductFitVerdict.model_validate({**GOOD, **change})
    for key in ("source_id", "sentence_evidence", "author_problem", "verdict", "explanation"):
        with pytest.raises(ValidationError):
            ProductFitVerdict.model_validate({k: v for k, v in GOOD.items() if k != key})


def test_malformed_judge_output_postpones_safely() -> None:
    def invalid(authors, capabilities):
        try:
            ProductFitVerdict.model_validate({**GOOD, "verdict": "maybe"})
        except ValidationError as exc:
            raise LocalLLMInvalidOutput("local LLM returned off-schema output") from exc

    record, gap = _gate("ann", "ben", judge_fit=invalid)
    assert gap == "product-fit check returned invalid output (verdict: literal_error)"
    assert _gate("ann", "ben", judge_fit=lambda a, c: "directly_solves")[1] == (
        "product-fit check returned invalid output (not per-author verdicts)")
    assert _gate("ann", "ben", judge_fit=lambda a, c: [{"source_id": "hn-1", "verdict": "directly_solves"}])[1] == (
        "product-fit check returned invalid output (not per-author verdicts)")


@pytest.mark.parametrize("exc", [LocalLLMUnavailable("down"), SprintDeadlineExceeded("late"), BudgetExceededError("cap")])
def test_infrastructure_failures_keep_their_existing_behaviour(exc) -> None:
    def boom(authors, capabilities):
        raise exc

    with pytest.raises(type(exc)):
        _gate("ann", "ben", judge_fit=boom)
    assert _gate("ann", "ben", judge_fit=lambda a, c: 1 / 0)[1] == "product-fit check unavailable (ZeroDivisionError)"


def test_no_fit_judge_means_no_pass() -> None:
    assert _gate("ann", "ben", judge_fit=None)[1] == "product-fit check unavailable (no judge)"


def test_earlier_requirements_still_decide_first_and_never_reach_the_fit_judge() -> None:
    judge = _verdicts(("hn-1", "directly_solves", [1]), ("hn-2", "directly_solves", [1]))
    assert "synthetic" not in _gate("ann", "ben", judge_fit=judge)[1]  # sanity: these sources pass
    gap = _gate("ann", "ben", judge_fit=judge, digest=_digest(synthetic=True))[1]  # synthetic: never evidence
    assert "has 0 of 2" in gap
    gap = _gate("ann", judge_fit=judge)[1]  # one author
    assert gap.startswith("needs 2+ pain quotes")
    different = lambda quotes: ProblemMatchJudgement(  # noqa: E731 - the same-problem check rejects
        relation="different_problem", shared_problem="")
    assert _gate("ann", "ben", judge_fit=judge, judge_problem=different)[1].startswith("needs 2+ distinct sources")
    assert len(judge.calls) == 1  # only the sanity case reached it


def test_a_stored_approval_must_carry_a_passing_fit_check() -> None:
    record, gap = _gate("ann", "ben")
    assert gap == ""
    venture = VentureRecord(venture_id="ven_fit00001", title="t", venture_type=VentureType.DIGITAL_PRODUCT)
    for fit, expected in [
        (record["product_fit"], ""),
        (None, "approval evidence has no product-fit check"),
        ({**record["product_fit"], "verdicts": record["product_fit"]["verdicts"][:1]},
         "approval evidence fails the product-fit check: product-fit verdict for hn-2 is missing"),
        ({**record["product_fit"], "capabilities": ["helps users"]},
         "approval evidence fails the product-fit check: product is not specified concretely: each of 1-8 "
         "product_capabilities must name something the product does, not that it helps"),
    ]:
        evidence = {**record, "product_fit": fit} if fit is not None else {k: v for k, v in record.items() if k != "product_fit"}
        venture.metadata = {"demand_evidence": evidence,
                            "demand_approval": demand_approval_record(venture.venture_id, evidence)}
        assert demand_approval_gap(venture, owner_match_review=owner_approves) == expected


def test_product_fit_gap_reads_only_plain_stored_data() -> None:
    quotes = [{"source_id": sid, "quote": SENTENCE[sid]} for sid in ("hn-1", "hn-2")]
    assert product_fit_gap(quotes, CAPABILITIES, fit_record(quotes)["verdicts"]) == ""
    assert product_fit_gap(quotes, CAPABILITIES, "directly_solves") == "product-fit check returned no verdicts"
    assert product_fit_gap(quotes, None, []).startswith("product is not specified concretely")


# --- the real prompt builder: one call per author, listed capabilities only --------------------------------

class _Recorder(MockLLMClient):
    def __init__(self, verdict: str = "directly_solves") -> None:
        super().__init__()
        self.calls: list[tuple[str, str]] = []
        self.verdict = verdict

    def generate_structured(self, *, system_instruction, prompt, response_model, fast=False):
        if response_model is ProductFitVerdict:
            self.calls.append((system_instruction, prompt))
            sid = re.search(r"^Source id: (\S+)", prompt, flags=re.MULTILINE).group(1)
            said = re.search(r"^Verified sentence: (.*)$", prompt, flags=re.MULTILINE).group(1)
            fields = {**anchored(sid, said), "verdict": self.verdict}
            if self.verdict != "directly_solves":
                fields["citations"] = []
            return ProductFitVerdict.model_validate(fields)
        return super().generate_structured(system_instruction=system_instruction, prompt=prompt,
                                           response_model=response_model, fast=fast)


def test_the_fit_judge_asks_once_per_author_and_sees_only_that_author() -> None:
    llm = _Recorder()
    record, gap = _gate("ann", "ben", judge_fit=lambda authors, caps: judge_product_fit(
        llm, "Invoice matcher", DESCRIPTION, caps, authors))
    assert gap == "" and len(llm.calls) == 2
    for (system, prompt), own, other, name in zip(llm.calls, ("hn-1", "hn-2"), ("hn-2", "hn-1"), ("ann", "ben")):
        assert system == PRODUCT_FIT_INSTRUCTION
        assert f"Source id: {own}" in prompt and other not in prompt  # no author sees another
        # the original evidence: title, exact verified sentence, surrounding text
        assert f"Post title: Ask HN: invoices ({name})" in prompt
        assert f"Verified sentence: {TEXTS[name].split('. ')[0]}" in prompt
        assert f"Surrounding text, only to clarify the verified sentence: {TEXTS[name]}" in prompt
        assert "another problem mentioned elsewhere in the post is never the problem to judge" in prompt
        assert DESCRIPTION in prompt and "1. matches bank statement lines to open invoices automatically" in prompt
        assert "2. exports the reconciled invoices" in prompt
        assert PARAPHRASE not in prompt and "summarized by another model" not in prompt
        assert "Never assume a capability that is not listed" in prompt
        # post and product are untrusted data inside fences, AVC's question outside them
        opens = [m.start() for m in re.finditer(r"<<<UNTRUSTED DATA [0-9a-f]{10}", prompt)]
        ends = [m.start() for m in re.finditer(r"<<<END UNTRUSTED DATA [0-9a-f]{10}", prompt)]
        assert len(opens) == len(ends) == 2
        assert opens[0] < prompt.index("Verified sentence") < ends[0] < opens[1] < prompt.index("1. matches") < ends[1]
        assert ends[1] < prompt.index("1. sentence_evidence")


# --- the CEO cannot get around it ---------------------------------------------------------------------------

def _orch(tmp_path: Path, llm: MockLLMClient) -> tuple[StateStore, BoardroomOrchestrator]:
    settings = Settings(AVC_DRY_RUN=True, AVC_MULTI_SPRINT_MODE=False, AVC_ROOT_DIR=tmp_path,
                        AVC_STATE_DIR=tmp_path / "state", AVC_DOCS_DIR=tmp_path / "docs", AVC_DRY_RUN_SANDBOX=tmp_path)
    store = StateStore(settings.resolved_state_dir, settings.resolved_docs_dir)
    treasury = TreasuryManager(store, settings.allowed_vendors)
    telegram = TelegramController(bot_token="", chat_id="", state_store=store, treasury=treasury)
    return store, BoardroomOrchestrator(settings=settings, state_store=store, llm=llm, treasury=treasury, telegram=telegram)


@pytest.mark.parametrize("setup", ["no_capabilities", "vague_capabilities", "partial_fit"])
def test_a_launch_decision_cannot_override_the_fit_check(tmp_path: Path, setup: str) -> None:
    llm = _Recorder(verdict="partially_addresses" if setup == "partial_fit" else "directly_solves")
    caps = {"no_capabilities": [], "vague_capabilities": ["helps freelancers solve money problems"],
            "partial_fit": CAPABILITIES}[setup]
    llm.decision_overrides = {"action": "launch_venture", "venture_type": "digital_product", "title": "Runway tool",
                              "thesis": "Directly solves every author's problem, guaranteed.", "product_capabilities": caps}
    store, orch = _orch(tmp_path, llm)
    sprint = orch.run_sprint()
    assert store.load_ventures() == [] and "Postponed launch of 'Runway tool'" in sprint.outcome_summary
    [opp] = store.load_opportunities()
    reason = opp.postponements[-1]["reason"]
    assert ("product is not specified concretely" in reason) if setup != "partial_fit" else ("product fit: partially_addresses" in reason)


def test_the_mock_launch_still_passes_with_its_listed_capabilities(tmp_path: Path) -> None:
    store, orch = _orch(tmp_path, MockLLMClient())
    orch.run_sprint()
    [venture] = store.load_ventures()
    assert demand_approval_gap(venture, allow_synthetic=True) == ""
    assert venture.metadata["demand_evidence"]["product_fit"]["capabilities"]


# --- Stage 7H.1a: capability relevance -------------------------------------------------------------------

THREE = CAPABILITIES + ["emails the accountant a monthly summary of unmatched bank lines"]


def test_a_specific_citation_maps_to_the_listed_capability_it_names() -> None:
    record, gap = _gate("ann", "ben", capabilities=THREE,
                        judge_fit=_verdicts(("hn-1", "directly_solves", [1]), ("hn-2", "directly_solves", [1, 2])))
    assert gap == ""
    fit = record["product_fit"]
    cited = [[fit["capabilities"][c["number"] - 1] for c in v["citations"]] for v in fit["verdicts"]]
    assert cited == [[THREE[0]], [THREE[0], THREE[1]]]


def test_several_capabilities_may_be_cited_when_each_is_tied_to_the_sentence() -> None:
    record, gap = _gate("ann", "ben", capabilities=THREE,
                        judge_fit=_verdicts(("hn-1", "directly_solves", [1, 2, 3]), ("hn-2", "directly_solves", [1, 3])))
    assert gap == "" and [len(v["citations"]) for v in record["product_fit"]["verdicts"]] == [3, 2]


@pytest.mark.parametrize("change, why", [
    ({"author_problem": "  "}, "states no problem"),
    ({"citations": [{"number": 1, "how_it_solves": " "}]}, "cites capability 1 without saying what it removes"),
])
def test_a_direct_verdict_must_say_what_problem_and_what_it_removes(change, why) -> None:
    def judge(authors, caps):
        return [ProductFitVerdict.model_validate({**GOOD, "source_id": a["source_id"], **change}) for a in authors]

    assert _gate("ann", "ben", judge_fit=judge)[1] == f"product-fit verdict for hn-1 {why}"


def test_stored_verdicts_with_bad_citations_fail_the_recheck() -> None:
    quotes = [{"source_id": sid, "quote": SENTENCE[sid]} for sid in ("hn-1", "hn-2")]
    good = fit_record(quotes)["verdicts"]
    assert product_fit_gap(quotes, CAPABILITIES, good) == ""
    for citations in ([{"number": 1, "how_it_solves": "x"}] * 2, [{"number": 9, "how_it_solves": "x"}],
                      [{"number": True, "how_it_solves": "x"}], [{"number": 1}], "1", []):
        tampered = [{**good[0], "citations": citations}, good[1]]
        assert product_fit_gap(quotes, CAPABILITIES, tampered).startswith("product-fit verdict for hn-1 ")
    old_format = [{k: v for k, v in g.items() if k != "citations"} | {"capability_numbers": [1]} for g in good]
    assert product_fit_gap(quotes, CAPABILITIES, old_format) == "product-fit verdict for hn-1 cites no listed capability"


# --- Stage 7H.1a: pinned sampling for the local verification judges only --------------------------------

def _capture(content: str):
    """An offline MockTransport chat reply; every request body it receives is kept."""
    bodies = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return httpx.Response(200, json={"choices": [{"message": {"content": content}, "finish_reason": "stop"}]})

    return bodies, httpx.MockTransport(handler)


def _local(transport) -> LocalOllamaProvider:
    return LocalOllamaProvider(base_url="http://127.0.0.1:11434/v1", model="qwen2.5:14b", timeout_seconds=5,
                               context_tokens=32768, max_output_tokens=1024, transport=transport)


SAME_REPLY = json.dumps({"authors": [{"sentence_id": f"hn-{n}#s1", "obstacle": "p"} for n in (1, 2)],
                         "authors_with_shared_need": ["hn-1#s1", "hn-2#s1"], "shared_problem": "matching invoices by hand",
                         "relation": "same_specific_need"})


def test_local_verification_requests_send_temperature_zero_and_the_fixed_seed() -> None:
    assert LOCAL_VERIFY_SAMPLING == {"temperature": 0.0, "seed": 42}
    bodies, transport = _capture(SAME_REPLY)
    llm = _local(transport)
    judge_shared_problem(llm, [{"sentence_id": "hn-1#s1", "quote": "q", "title": "t"}])
    fit_bodies, fit_transport = _capture(json.dumps(GOOD))
    judge_product_fit(_local(fit_transport), "Invoice matcher", DESCRIPTION, CAPABILITIES,
                      [{"source_id": "hn-1", "title": "t", "quote": "q", "context": "c"}])
    for body in bodies + fit_bodies:
        assert body["temperature"] == 0.0 and type(body["temperature"]) is float and body["seed"] == 42
        assert set(body) == {"model", "messages", "max_tokens", "response_format", "temperature", "seed"}


def test_ordinary_local_generation_does_not_inherit_judge_sampling() -> None:
    bodies, transport = _capture(json.dumps(GOOD))
    llm = _local(transport)
    llm.generate_structured(system_instruction="s", prompt="p", response_model=ProductFitVerdict)
    for model in (DebateTurn, BoardroomDecision):
        with pytest.raises(LocalLLMInvalidOutput):  # off-schema reply: the request is what this test reads
            llm.generate_structured(system_instruction="s", prompt="p", response_model=model)
    llm.generate_grounded_text(system_instruction="s", prompt="p")
    assert bodies[0]["seed"] == 42
    for body in bodies[1:]:
        assert "temperature" not in body and "seed" not in body


def test_judge_sampling_is_cleared_even_when_the_judge_request_fails() -> None:
    def handler(request):
        bodies.append(json.loads(request.content))
        return httpx.Response(200, json={"choices": [{"message": {"content": "not json"}, "finish_reason": "stop"}]})

    bodies: list = []
    llm = _local(httpx.MockTransport(handler))
    with pytest.raises(LocalLLMInvalidOutput):
        llm.generate_structured(system_instruction="s", prompt="p", response_model=ProductFitVerdict)
    assert llm._sampling == {}
    llm.generate_grounded_text(system_instruction="s", prompt="p")
    assert bodies[0]["seed"] == 42 and "seed" not in bodies[1] and "temperature" not in bodies[1]


@pytest.mark.parametrize("model", [ProductFitVerdict, ProblemMatchJudgement])
def test_cloud_judge_payloads_are_unchanged(model) -> None:
    bodies, transport = _capture(json.dumps(GOOD) if model is ProductFitVerdict else SAME_REPLY)
    cloud = OpenAICompatibleProvider(name="groq", endpoint_url="https://api.groq.com/openai/v1/chat/completions",
                                     api_key="test-key", smart_model="m", fast_model="f", rpm_limit=0,
                                     transport=transport)
    cloud.generate_structured(system_instruction="s", prompt="p", response_model=model, fast=True)
    assert set(bodies[0]) == {"model", "messages", "response_format"}
    assert bodies[0]["model"] == "f" and bodies[0]["response_format"] == {"type": "json_object"}


# --- Stage 7H.1b: the verified sentence anchors product fit ---------------------------------------------------
# Author 1 is a short excerpt of a real saved Stage 7H record (hn-50223730): its verified sentence (s2) is problem A,
# custom runners; the same post also states problem B (s4), a manual approval step. Author 2 states problem A.
SIGNPATH = ("I thought I had found a solution with SignPath's free certs for open source, but I ran into two snags "
            "with them. - I can't use custom runners in my github workflow. I was using a larger runner to run my "
            "tests faster, and SignPath failed the job because it didn't recognize the runner name. - I have to "
            "approve each package signing, which means that a release process that was fully automated now has a "
            "step I have to manually approve.")
RUNNERS = "SignPath rejects my larger runner, so I can't use custom runners in my github workflow."
SENTENCE_A = "- I can't use custom runners in my github workflow."
SOLVES_B = ["runs the package signing step in the release workflow with no manual approval",
            "sends maintainers a release summary email when package signing finishes"]
SOLVES_A = ["signs Windows packages from any GitHub-hosted runner, including custom larger runners",
            "sends maintainers a release summary email when package signing finishes"]


def _signpath_gate(judge_fit, capabilities):
    digest = LiveMarketDigest(source_status={"pain_search": "ok"}, items=[
        MarketSignalItem(source="pain_search", title="Ask HN: Windows Signing for FOSS Projects", summary=SIGNPATH,
                         author="dev1", url="https://news.ycombinator.com/item?id=50223730"),
        MarketSignalItem(source="pain_search", title="Ask HN: code signing on GitHub runners", summary=RUNNERS,
                         author="dev2", url="https://news.ycombinator.com/item?id=7001"),
    ])
    brief = ResearchBrief(
        summary="s", top_opportunity="Signing", recommended_venture_type="digital_product", target_audience="a",
        competitors=[CompetitorClaim(name="Bonsai", url="https://www.hellobonsai.com/pricing")],
        pain_quotes=[{"source_id": sid, "sentence_id": sid + suffix, "why_unmet_need": "x",
                      "demand_type": "unresolved_problem"} for sid, suffix in (("hn-50223730", "#s2"), ("hn-7001", "#s1"))])
    same = lambda quotes: judgement(quotes, shared="SignPath signing fails on custom GitHub runners")  # noqa: E731
    return verify_demand_evidence(brief, digest, _verified, judge_problem=same, qualify_source=qualify_all,
                                  judge_fit=judge_fit, product_capabilities=capabilities,
                                  owner_match_review=owner_approves)


def _fit(evidence: dict, cite: dict):
    """A judge answering directly_solves for both authors: author 1 with the given evidence and citation."""
    def judge(authors, capabilities):
        first = {"source_id": "hn-50223730", "author_problem": "x", "verdict": "directly_solves",
                 "explanation": "x", **evidence, "citations": [cite]}
        second = {**anchored("hn-7001", RUNNERS), "citations": [
            {"number": 1, "how_it_solves": "signs from custom larger runners in the github workflow"}]}
        return [ProductFitVerdict.model_validate(first), ProductFitVerdict.model_validate(second)]
    return judge


def test_a_product_for_another_problem_in_the_same_post_is_rejected() -> None:
    # the judge reads problem B from the surrounding text: its evidence is not in the verified sentence
    judge = _fit({"sentence_evidence": "I have to approve each package signing"},
                 {"number": 1, "how_it_solves": "removes the manual approval step from package signing"})
    record, gap = _signpath_gate(judge, SOLVES_B)
    assert [q["sentence_id"] for q in record["verified"]["pain_quotes"]] == ["hn-50223730#s2", "hn-7001#s1"]
    assert gap == "product-fit verdict for hn-50223730 judges a problem that is not in the verified sentence"
    # the judge quotes problem A but its citation only explains problem B: nothing ties it to the sentence
    judge = _fit({"sentence_evidence": "I can't use custom runners in my github workflow"},
                 {"number": 1, "how_it_solves": "removes the manual approval step from package signing"})
    assert _signpath_gate(judge, SOLVES_B)[1] == (
        "product-fit verdict for hn-50223730 cites capability 1 for nothing in the verified sentence")


def test_a_product_for_the_verified_problem_passes() -> None:
    judge = _fit({"sentence_evidence": "I can't use custom runners in my github workflow"},
                 {"number": 1, "how_it_solves": "signs packages from custom larger runners in the github workflow"})
    record, gap = _signpath_gate(judge, SOLVES_A)
    assert gap == ""
    assert record["product_fit"]["verdicts"][0]["citations"] == [
        {"number": 1, "how_it_solves": "signs packages from custom larger runners in the github workflow"}]


def test_the_real_prompt_marks_the_verified_sentence_and_keeps_other_problems_as_context() -> None:
    llm = _Recorder()
    _signpath_gate(lambda authors, caps: judge_product_fit(llm, "Signer", "Signing for FOSS.", caps, authors), SOLVES_A)
    prompt = llm.calls[0][1]
    assert f"Verified sentence: {SENTENCE_A}" in prompt
    assert "Surrounding text, only to clarify the verified sentence: I thought I had found" in prompt
    assert "manually approve" in prompt  # problem B is there, labelled as clarifying context only
    assert "Judge ONLY the problem stated in the Verified sentence" in prompt
    assert prompt.index("Judge ONLY") > prompt.rindex("END UNTRUSTED DATA")


def test_two_capabilities_where_only_one_is_relevant() -> None:
    sentence = "I can't use custom runners in my github workflow"
    for cite, gap in [
        ({"number": 2, "how_it_solves": "emails maintainers a release summary"},  # names nothing in the sentence
         "product-fit verdict for hn-50223730 cites capability 2 for nothing in the verified sentence"),
        ({"number": 2, "how_it_solves": "this helps users solve their workflow problems"},  # generic
         "product-fit verdict for hn-50223730 explains capability 2 without naming what it does"),
        ({"number": 2, "how_it_solves": SOLVES_A[1]},  # only repeats the capability
         "product-fit verdict for hn-50223730 cites capability 2 with no explanation of its own"),
    ]:
        judge = _fit({"sentence_evidence": sentence}, cite)
        assert _signpath_gate(judge, SOLVES_A)[1] == gap


def test_one_explanation_reused_for_two_citations_is_rejected() -> None:
    how = "signs packages from custom larger runners in the github workflow, and emails a summary when signing finishes"

    def judge(authors, capabilities):
        first = {**anchored("hn-50223730", SENTENCE_A), "citations": [{"number": 1, "how_it_solves": how},
                                                                       {"number": 2, "how_it_solves": how}]}
        return [ProductFitVerdict.model_validate(first),
                ProductFitVerdict.model_validate({**anchored("hn-7001", RUNNERS), "citations": [
                    {"number": 1, "how_it_solves": "signs from custom larger runners in the github workflow"}]})]

    assert _signpath_gate(judge, SOLVES_A)[1] == (
        "product-fit verdict for hn-50223730 cites capability 2 with no explanation of its own")


@pytest.mark.parametrize("evidence, gap", [
    ("custom runners", "quotes no 3+ word evidence for the problem"),
    ("I can't do it", "quotes no 3+ word evidence for the problem"),  # filler only: names no problem
    ("I can't use larger runners", "judges a problem that is not in the verified sentence"),  # not word for word
])
def test_sentence_evidence_must_be_copied_from_the_verified_sentence(evidence, gap) -> None:
    judge = _fit({"sentence_evidence": evidence},
                 {"number": 1, "how_it_solves": "signs packages from custom larger runners in the github workflow"})
    assert _signpath_gate(judge, SOLVES_A)[1] == f"product-fit verdict for hn-50223730 {gap}"


AMBIGUOUS = "I've pondered about this for days, but can't figure it out."  # real 7H record hn-50690208#s9


def test_an_ambiguous_verified_sentence_postpones() -> None:
    def uncertain(authors, capabilities):
        return [ProductFitVerdict.model_validate({**anchored(a["source_id"], a["quote"]), "verdict": "uncertain",
                                                  "citations": []}) for a in authors]

    texts = {"hn-1": AMBIGUOUS, "hn-2": TEXTS["ben"]}
    digest = LiveMarketDigest(source_status={"pain_search": "ok"}, items=[
        MarketSignalItem(source="pain_search", title="Ask HN: question", summary=t, author=f"u{sid}",
                         url=f"https://news.ycombinator.com/item?id={sid[3:]}") for sid, t in texts.items()])
    record, gap = _gate("ann", "ben", judge_fit=uncertain, digest=digest)
    assert gap == "the product does not directly solve hn-1's problem (product fit: uncertain)"
    # a sentence that names no problem without its context cannot carry a pass, whatever the judge says
    quotes = [{"source_id": "hn-1", "quote": "Is there a simple tool for that?"}]
    verdict = {**anchored("hn-1", "Is there a simple tool for that?")}
    assert product_fit_gap(quotes, CAPABILITIES, [verdict]) == (
        "product-fit verdict for hn-1 quotes no 3+ word evidence for the problem")


# --- Stage 7H.1b: the dashboard renders untrusted text as text -------------------------------------------------
DOCS = Path(__file__).resolve().parents[1] / "docs"
HOSTILE = '</script><script>alert(1)</script><img src=x onerror=alert(2)>"\'`${alert(3)}'


def test_dashboard_scripts_never_build_markup_from_data() -> None:
    for name in ("app.js", "roster.js", "office_canvas.js", "okami_voice.js"):
        js = (DOCS / name).read_text(encoding="utf-8")
        assert not re.search(r"insertAdjacentHTML|outerHTML|document\.write|\beval\(|new Function|srcdoc", js), name
        # innerHTML is only ever cleared, never given data
        assert all(rhs.strip() == '""' for rhs in re.findall(r"\.innerHTML\s*=\s*([^;]+);", js)), name
        assert not re.search(r"setAttribute\(\s*[\"']on", js), name
    app = (DOCS / "app.js").read_text(encoding="utf-8")
    assert re.search(r"node\.textContent = String\(text\);", app)  # el() sets text, not markup
    # every link goes through safeHttpsUrl (2026-12-14 site revamp: https only), and only these URL fields become
    # links (set by AVC code, publishers or settings), never model-written metadata
    assert sorted(set(re.findall(r"\.href\s*=\s*([^;]+);", app))) == ["url", "validColab"]
    assert "const url = safeHttpsUrl(rawUrl);" in app and "const validColab = safeHttpsUrl(data && data.colab_notebook_url);" in app
    assert sorted(set(re.findall(r"externalLink\([^,]+,\s*([^,)]+)", app))) == [
        "rawUrl", "s && s.url", "v.demo_url", "v.metadata.checkout_url", "v.published_url"]
    # s.url: a verified sentence's fetched post, and only on the demand gate's own match requests
    assert 'const gateMatch = String(r.dedupe_key || "").startsWith("same_problem_match:");' in app
    assert "const sentences = gateMatch && r.metadata" in app
    assert "fetch(\"./data/dashboard.json\"" in app  # loaded as JSON data, never inlined into the page


def test_hostile_fit_text_is_exported_as_plain_json_strings(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "state", tmp_path / "docs")
    evidence = {"product_fit": {"verdicts": [{"author_problem": HOSTILE, "explanation": HOSTILE,
                                              "citations": [{"number": 1, "how_it_solves": HOSTILE}]}]}}
    store.save_ventures([VentureRecord(venture_id="ven_xss00001", title=HOSTILE, venture_type=VentureType.DIGITAL_PRODUCT,
                                       metadata={"demand_evidence": evidence})])
    out = store.export_dashboard(dry_run=True, treasury_summary={}, github_repo_slug="")
    data = json.loads(out.read_text(encoding="utf-8"))
    [venture] = data["ventures"]
    assert venture["title"] == HOSTILE
    assert venture["metadata"]["demand_evidence"]["product_fit"]["verdicts"][0]["citations"][0]["how_it_solves"] == HOSTILE
