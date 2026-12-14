"""Stages 7F.1/7F.2: the demand gate counts independent PEOPLE (authors AVC fetched), and the cross-source judge's
answer must name a real problem and give a real boolean. Runs the real gate; only the judge is faked."""

from __future__ import annotations

import json

import httpx
import pytest
from pydantic import ValidationError

from avc.agents import ResearchBrief, judge_shared_problem
from avc.boardroom import verify_demand_evidence
from avc.llm import LocalLLMInvalidOutput, LocalLLMUnavailable, LocalOllamaProvider, OpenAICompatibleProvider
from avc.llm import SprintDeadlineExceeded
from avc.models import CompetitorClaim, ProblemMatchJudgement
from avc.research import CompetitorEvidence, LiveMarketDigest, MarketResearchScraper, MarketSignalItem
from _fit import FIT, SAME  # noqa: E402

TEXT = {
    "hn-301": "I spend hours every week matching invoices to bank lines by hand.",
    "hn-302": "We keep matching bank transactions to invoices manually and it is so slow.",
    "hn-303": "I spend every Friday reconciling invoices against bank statements by hand.",
}
SHARED = "matching invoices to bank transactions by hand takes hours"
BONSAI = CompetitorClaim(name="Bonsai", url="https://www.hellobonsai.com/pricing", claimed_price="$21/mo")


def _digest(authors: dict[str, str | None], texts: dict[str, str] = TEXT, synthetic: bool = False) -> LiveMarketDigest:
    return LiveMarketDigest(
        source_status={"pain_search": "ok"},
        items=[
            MarketSignalItem(source="pain_search", title=f"Ask HN: post {sid}", summary=texts[sid],
                             url=f"https://news.ycombinator.com/item?id={sid[3:]}", author=author, synthetic=synthetic)
            for sid, author in authors.items()
        ],
    )


def _brief(*sids: str, **extra) -> ResearchBrief:
    return ResearchBrief(
        summary="s", top_opportunity="Invoice matcher", recommended_venture_type="digital_product",
        target_audience="a", competitors=[BONSAI],
        pain_quotes=[{"source_id": s, "sentence_id": f"{s}#s1", "why_unmet_need": "states a pain",
                      "demand_type": "unresolved_problem", **extra} for s in sids],
    )


def _verified(claims):
    return [CompetitorEvidence(name=c.name, url=c.url, status="verified", price_evidence=["$21"]) for c in claims]


def _agree(quotes, shared: str = SHARED) -> ProblemMatchJudgement:
    return ProblemMatchJudgement(
        shared_problem=shared, **SAME,
        authors=[_verdict(q["sentence_id"], q["quote"]) for q in quotes],
        authors_with_shared_need=[q["sentence_id"] for q in quotes],
    )


def _verdict(sentence_id: str, quote: str) -> dict:
    return {"sentence_id": sentence_id, "evidence": quote, "task": quote, "obstacle": "o", "desired_outcome": quote}


def _gate(digest, *sids, judge=_agree, allow_synthetic=False, **extra):
    return verify_demand_evidence(_brief(*sids, **extra), digest, _verified, judge_problem=judge,
                                  allow_synthetic=allow_synthetic, **FIT)


def _reasons(record) -> dict[str, str]:
    return {q["source_id"]: q["reason"] for q in record["unverified"]["pain_quotes"]}


# --- A. authorship comes from the fetched record --------------------------------------------------------

def test_fetch_stores_the_algolia_author_and_keeps_a_missing_one_missing() -> None:
    hits = [
        {"objectID": "1", "title": "Ask HN: a", "story_text": "x", "author": "pg"},
        {"objectID": "2", "title": "Ask HN: b", "story_text": "x"},
        {"objectID": "3", "title": "Ask HN: c", "story_text": "x", "author": "   "},
        {"objectID": "4", "title": "Ask HN: d", "story_text": "x", "author": 123},
    ]
    transport = httpx.MockTransport(lambda r: httpx.Response(200, json={"hits": hits}))
    with httpx.Client(transport=transport) as client:
        items = MarketResearchScraper().fetch_pain_signals(client)
    authors = {i.source_id: i.author for i in items}
    assert authors == {"hn-1": "pg", "hn-2": None, "hn-3": None, "hn-4": None}


# --- B. independent authors -----------------------------------------------------------------------------

def test_two_posts_by_two_authors_qualify_and_the_audit_names_each_author() -> None:
    record, gap = _gate(_digest({"hn-301": "alice", "hn-302": "bob"}), "hn-301", "hn-302")
    assert gap == ""
    assert [(q["source_id"], q["author"]) for q in record["verified"]["pain_quotes"]] == [
        ("hn-301", "alice"), ("hn-302", "bob")]


@pytest.mark.parametrize("second", ["alice", "Alice", " ALICE ", "al ice", "alice\t", "ａｌｉｃｅ"])
def test_two_posts_by_one_author_count_once(second: str) -> None:
    record, gap = _gate(_digest({"hn-301": "alice", "hn-302": second}), "hn-301", "hn-302")
    assert gap.startswith("needs 2+ pain quotes found verbatim in distinct fetched source records by distinct authors")
    assert [q["source_id"] for q in record["verified"]["pain_quotes"]] == ["hn-301"]
    assert _reasons(record) == {"hn-302": "duplicate: this author is already counted"}
    assert record["unverified"]["pain_quotes"][0]["author"] == second  # audit keeps the fetched spelling


@pytest.mark.parametrize("missing", [None, "", "   "])
def test_a_record_without_an_author_never_counts(missing) -> None:
    record, gap = _gate(_digest({"hn-301": "alice", "hn-302": missing, "hn-303": "carol"}), "hn-301", "hn-302")
    assert gap.startswith("needs 2+ pain quotes")
    assert _reasons(record) == {"hn-302": "source record has no author: cannot show an independent person"}
    # a third independent author still qualifies alongside the first
    _, gap = _gate(_digest({"hn-301": "alice", "hn-302": missing, "hn-303": "carol"}), "hn-301", "hn-302", "hn-303")
    assert gap == ""


def test_a_model_supplied_author_is_ignored() -> None:
    digest = _digest({"hn-301": "alice", "hn-302": "alice"})
    record, gap = _gate(digest, "hn-301", "hn-302", author="someone-else", username="x")
    assert gap.startswith("needs 2+ pain quotes")
    [kept] = record["verified"]["pain_quotes"]
    [dropped] = record["unverified"]["pain_quotes"]
    assert kept["author"] == "alice" and dropped["author"] == "alice"
    assert dropped["reason"] == "duplicate: this author is already counted"


def test_the_final_gate_rechecks_authors_after_the_judge() -> None:
    """Defence in depth: the judge gets copies, so editing its input changes no stored evidence; and two kept
    quotes with one author never pass the problem match."""
    from avc.boardroom import _apply_problem_match

    def judge(quotes):
        for q in quotes:
            q["author"] = "same"
        return _agree(quotes)
    record, gap = _gate(_digest({"hn-301": "alice", "hn-302": "bob"}), "hn-301", "hn-302", judge=judge)
    assert gap == "" and [q["author"] for q in record["verified"]["pain_quotes"]] == ["alice", "bob"]
    for q in record["verified"]["pain_quotes"]:
        q["author"] = "same"
    quotes = record["verified"]["pain_quotes"]
    match = record["problem_match"]
    assert _apply_problem_match(record, [_agree(quotes), _agree(quotes[::-1])], match["records_shown"],
                                match["orders"]) == (
        "needs 2+ distinct sources by distinct authors stating the same specific problem, has 1")


def test_duplicate_source_and_sentence_checks_still_hold() -> None:
    record, gap = _gate(_digest({"hn-301": "alice"}), "hn-301", "hn-301")
    assert gap.startswith("needs 2+") and _reasons(record) == {"hn-301": "duplicate: this source is already counted"}

    same_text = {"hn-301": TEXT["hn-301"], "hn-302": TEXT["hn-301"]}
    record, gap = _gate(_digest({"hn-301": "alice", "hn-302": "bob"}, texts=same_text), "hn-301", "hn-302")
    assert gap.startswith("needs 2+")
    # 7H.3: the same sentence in two records means one copied the other, so neither counts (was: the first did)
    assert _reasons(record) == {sid: "cited sentence also appears in another fetched record: its author is unclear"
                                for sid in ("hn-301", "hn-302")}


def test_synthetic_records_stay_excluded_even_with_distinct_authors() -> None:
    record, gap = _gate(_digest({"hn-301": "alice", "hn-302": "bob"}, synthetic=True), "hn-301", "hn-302")
    assert gap.startswith("needs 2+")
    assert set(_reasons(record).values()) == {"synthetic test record, not market evidence"}


# --- C. strict judge output -----------------------------------------------------------------------------

@pytest.mark.parametrize("placeholder", [
    "", "  ", "none", "None.", "N/A", "n/a", "NA", "null", "-", "—", "nothing", "unknown", "not applicable",
    "No shared problem", "none identified", "There is no shared problem.", "no common problem found",
    # Stage 7F.2 review examples, and punctuation only
    "N/A - none", "not sure", "same problem", "the shared problem", "different problems",
    "They do not share a problem", "There's no shared problem", "...", "?!", "_",
])
def test_placeholder_shared_problem_counts_nothing(placeholder: str) -> None:
    record, gap = _gate(_digest({"hn-301": "alice", "hn-302": "bob"}), "hn-301", "hn-302",
                        judge=lambda q: _agree(q, shared=placeholder))
    assert gap.startswith("needs 2+ distinct sources by distinct authors")
    assert record["verified"]["pain_quotes"] == []
    assert set(_reasons(record).values()) == {"cross-source problem check: no shared problem named"}
    assert [j["shared_problem"].strip() for j in record["problem_match"]["judgements_unverified"]] == [placeholder.strip()] * 2


@pytest.mark.parametrize("shared", [
    SHARED, "no way to export invoices to CSV", "Invoice reconciliation",
    "none of the existing tools support this workflow", "unknown charges on my invoices",
])
def test_real_shared_problems_still_pass(shared: str) -> None:
    _, gap = _gate(_digest({"hn-301": "alice", "hn-302": "bob"}), "hn-301", "hn-302",
                   judge=lambda q: _agree(q, shared=shared))
    assert gap == ""


@pytest.mark.parametrize("shared", ["Invoicing", "finance", "software development productivity", "AI tools at work"])
def test_a_broad_category_is_never_a_shared_problem(shared: str) -> None:
    # 7H.3: "Invoicing" passed before this stage; a field name alone is a topic, not a problem
    record, gap = _gate(_digest({"hn-301": "alice", "hn-302": "bob"}), "hn-301", "hn-302",
                        judge=lambda q: _agree(q, shared=shared))
    assert gap.startswith("needs 2+ distinct sources by distinct authors") and gap.endswith("has 0")
    assert {q["reason"] for q in record["unverified"]["pain_quotes"]} == {
        f"cross-source problem check: the shared problem is only a broad category ({shared})"}


class _RawJSONLLM:
    """Returns a fixed JSON answer and parses it the way the Ollama/OpenAI-compatible provider does."""

    def __init__(self, relation) -> None:
        self.relation = relation

    def generate_structured(self, *, system_instruction, prompt, response_model, fast=False):
        ids = [line[1:line.index("]")] for line in prompt.splitlines() if line.startswith("[")]
        payload = {"shared_problem": SHARED, **SAME,
                   "authors": [_verdict(i, TEXT[i.split("#")[0]]) for i in ids], "authors_with_shared_need": ids}
        payload.pop("relation")
        if self.relation is not _MISSING:
            payload["relation"] = self.relation
        return response_model.model_validate_json(json.dumps(payload))


_MISSING = object()


def _judge_via_llm(relation):
    llm = _RawJSONLLM(relation)
    return lambda quotes: judge_shared_problem(llm, quotes)


@pytest.mark.parametrize("relation", ["same", "yes", "Same_Specific_Need", 1, True, None, [], {}, _MISSING])
def test_an_off_schema_or_missing_relation_postpones(relation) -> None:
    record, gap = _gate(_digest({"hn-301": "alice", "hn-302": "bob"}), "hn-301", "hn-302",
                        judge=_judge_via_llm(relation))
    assert gap == "same-problem check unavailable (ValidationError)"
    assert len(record["verified"]["pain_quotes"]) == 2 and "problem_match" not in record


@pytest.mark.parametrize("relation", ["yes", 1, None, "same_problem"])
def test_python_side_coercion_is_refused_too(relation) -> None:
    with pytest.raises(ValidationError):
        ProblemMatchJudgement(shared_problem=SHARED, relation=relation)
    with pytest.raises(ValidationError):
        ProblemMatchJudgement(shared_problem=SHARED)


def test_only_same_specific_need_counts() -> None:
    digest = _digest({"hn-301": "alice", "hn-302": "bob"})
    _, gap = _gate(digest, "hn-301", "hn-302", judge=_judge_via_llm("same_specific_need"))
    assert gap == ""
    _, gap = _gate(digest, "hn-301", "hn-302", judge=_judge_via_llm("related_but_distinct"))
    assert gap == "needs 2+ distinct sources by distinct authors stating the same specific problem, has 0"


# --- Stage 7F.2: an off-schema local judge reply postpones; local infrastructure failures still stop the run ---
# The real LocalOllamaProvider over an offline httpx.MockTransport: no socket, no model.

PAIR = {"hn-301": "alice", "hn-302": "bob"}


def _local(handler, context_tokens: int = 32768) -> LocalOllamaProvider:
    return LocalOllamaProvider(base_url="http://127.0.0.1:11434/v1", model="qwen2.5:14b", timeout_seconds=5,
                               context_tokens=context_tokens, max_output_tokens=1024,
                               transport=httpx.MockTransport(handler))


def _chat(content: str, finish: str = "stop"):
    body = {"choices": [{"message": {"content": content}, "finish_reason": finish}]}
    return lambda request: httpx.Response(200, json=body)


def _judgement_json(**fields) -> str:
    payload = {"shared_problem": SHARED, **SAME,
               "authors": [_verdict(f"{s}#s1", TEXT[s]) for s in PAIR],
               "authors_with_shared_need": [f"{s}#s1" for s in PAIR]}
    payload.update(fields)
    return json.dumps({k: v for k, v in payload.items() if v is not _MISSING})


def _local_gate(llm):
    return _gate(_digest(PAIR), *PAIR, judge=lambda quotes: judge_shared_problem(llm, quotes))


def test_a_valid_local_judgement_still_passes() -> None:
    _, gap = _local_gate(_local(_chat(_judgement_json())))
    assert gap == ""


@pytest.mark.parametrize("content, where", [
    (_judgement_json(relation="same"), "relation: literal_error"),
    (_judgement_json(relation=None), "relation: literal_error"),
    (_judgement_json(relation=_MISSING), "relation: missing"),
    (_judgement_json(same_task="true"), "same_task: literal_error"),
    (_judgement_json(same_desired_outcome=True), "same_desired_outcome: literal_error"),
    (_judgement_json(authors="all same"), "authors: list_type"),
    ("I think they share a problem.", "reply: json_invalid"),
    ('{"shared_problem": "x", "relation": "same_spec', "reply: json_invalid"),
])
def test_an_off_schema_local_judge_reply_postpones_the_opportunity(content: str, where: str) -> None:
    provider = _local(_chat(content))
    record, gap = _local_gate(provider)
    assert gap == f"same-problem check returned invalid output ({where})"  # field and type only, no model text
    assert "problem_match" not in record  # the reply is never read as a verdict
    [failure] = provider.provider_failures
    assert failure["error_type"] == "ValidationError" and failure["taken_out_of_rotation"] is False


def _raise(exc):
    def handler(request):
        raise exc
    return handler


@pytest.mark.parametrize("handler", [
    _raise(httpx.ConnectError("connection refused")),
    _raise(httpx.ReadTimeout("timed out")),
    lambda r: httpx.Response(500, json={"error": "boom"}),
    lambda r: httpx.Response(404, json={"error": "model 'qwen2.5:14b' not found"}),
    lambda r: httpx.Response(200, text="<html>not json</html>"),
    _chat(""),  # empty reply
    _chat('{"shared_problem": "x", "relation": "same_spec', finish="length"),  # cut off at max_tokens
], ids=["connect", "timeout", "http500", "model-missing", "non-json-body", "empty", "truncated"])
def test_local_infrastructure_failures_still_stop_the_run(handler) -> None:
    provider = _local(handler)
    with pytest.raises(LocalLLMUnavailable, match="run stopped") as info:
        _local_gate(provider)
    assert type(info.value) is LocalLLMUnavailable
    assert provider.provider_failures[-1]["taken_out_of_rotation"] is True


def test_a_prompt_over_the_local_context_still_stops_the_run() -> None:
    sent = []
    provider = _local(lambda r: sent.append(r) or _chat(_judgement_json())(r), context_tokens=1024)
    with pytest.raises(LocalLLMUnavailable, match="usable of 1024") as info:
        _local_gate(provider)
    assert type(info.value) is LocalLLMUnavailable and sent == []


@pytest.mark.parametrize("stop", [
    LocalLLMUnavailable("Ollama runs 'qwen2.5:14b' with context_length=16384, but AVC_LOCAL_LLM_CONTEXT_TOKENS=32768"),
    SprintDeadlineExceeded("sprint time limit"),
])
def test_context_and_deadline_stops_pass_through_the_gate(stop) -> None:
    def judge(quotes):
        raise stop
    with pytest.raises(type(stop)):
        _gate(_digest(PAIR), *PAIR, judge=judge)


def test_invalid_output_still_stops_every_other_local_step() -> None:
    # only the demand gate catches the subclass; every other except clause sees a LocalLLMUnavailable
    assert issubclass(LocalLLMInvalidOutput, LocalLLMUnavailable)
    with pytest.raises(LocalLLMInvalidOutput, match="run stopped"):
        _local(_chat("{}")).generate_structured(system_instruction="s", prompt="p", response_model=ProblemMatchJudgement)


def test_cloud_judge_validation_errors_keep_their_existing_postponement() -> None:
    cloud = OpenAICompatibleProvider(name="cloud", endpoint_url="http://127.0.0.1:9/v1/chat/completions", api_key="k",
                                     smart_model="m", fast_model="m", rpm_limit=0,
                                     transport=httpx.MockTransport(_chat(_judgement_json(relation="true"))))
    _, gap = _local_gate(cloud)
    assert gap == "same-problem check unavailable (ValidationError)"
