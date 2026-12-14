"""Stage 7D: fair pain-record selection across queries, and conservative demand qualification in the gate."""

from __future__ import annotations

from avc.agents import MAX_PAIN_CLAIMS, ResearchBrief, judge_shared_problem
from avc.boardroom import verify_demand_evidence
from avc.llm import MockLLMClient
from avc.models import CompetitorClaim
from avc.research import (
    PAIN_QUERIES,
    CompetitorEvidence,
    LiveMarketDigest,
    MarketSignalItem,
    demand_signal,
    record_disqualifier,
    states_need,
)
import pytest

from _fit import FIT, qualified  # noqa: E402

BONSAI = CompetitorClaim(name="Bonsai", url="https://www.hellobonsai.com/pricing", claimed_price="$21/mo")
NEED = "I spend hours every week matching invoices to bank lines by hand. Is there a tool for this?"
QUESTION = "What do you all think about the new pricing of cloud providers? Curious to hear opinions."
ANNOUNCEMENT = (
    "We needed an MCP server that misbehaves on our command to test our gateway, but could only find "
    "well-behaved ones. That's why we built a misbehaving MCP server ourselves and now share it on here."
)


def _rec(n: int, text: str, queries=(PAIN_QUERIES[0],), title: str = "") -> MarketSignalItem:
    return MarketSignalItem(
        source="pain_search", title=title or f"Ask HN: post {n}", url=f"https://news.ycombinator.com/item?id={n}",
        summary=text, tags=["ask_hn"] + [f"query:{q}" for q in queries], author=f"user-{n}",
    )


def _digest(*items: MarketSignalItem) -> LiveMarketDigest:
    return LiveMarketDigest(source_status={"pain_search": "ok"}, items=list(items))


def _claim(n: int, sentence: str = "s1", demand_type: str = "unresolved_problem") -> dict:
    return {"source_id": f"hn-{n}", "sentence_id": f"hn-{n}#{sentence}", "why_unmet_need": "states a pain",
            "demand_type": demand_type}


def _verified(claims):
    return [CompetitorEvidence(name=c.name, url=c.url, status="verified", price_evidence=["$21"]) for c in claims]

def _same(quotes):
    """The offline judge: every verified sentence states the one shared problem."""
    return judge_shared_problem(MockLLMClient(), quotes)



def _gate(digest: LiveMarketDigest, *claims, answers: dict | None = None):
    """answers: source id -> what a careful source qualification would say about it (the rest qualify)."""
    def qualify(author):
        return qualified(author["source_id"], author["quote"], **(answers or {}).get(author["source_id"], {}))

    brief = ResearchBrief(summary="s", top_opportunity="t", recommended_venture_type="digital_product",
                          target_audience="a", pain_quotes=list(claims), competitors=[BONSAI])
    return verify_demand_evidence(brief, digest, _verified, judge_problem=_same, **{**FIT, "qualify_source": qualify})


def _reasons(record) -> list[str]:
    return [q["reason"] for q in record["unverified"]["pain_quotes"]]


# --- selection --------------------------------------------------------------------------------------------------

def _five_queries_of_ten() -> list[MarketSignalItem]:
    """50 records in fetch order: query 1's ten first, query 5's ten last (the order that starved later queries)."""
    return [_rec(q * 100 + n, QUESTION, (query,)) for q, query in enumerate(PAIN_QUERIES) for n in range(10)]


def test_every_query_gets_a_fair_share_of_the_prompt() -> None:
    picked = _digest(*_five_queries_of_ten()).select_pain_records(20)
    per_query = {q: sum(f"query:{q}" in r.tags for r in picked) for q in PAIN_QUERIES}
    assert per_query == {q: 4 for q in PAIN_QUERIES}
    # the old first-20 selection gave all slots to the first two queries
    old = _digest(*_five_queries_of_ten()).items[:20]
    assert {q for q in PAIN_QUERIES if any(f"query:{q}" in r.tags for r in old)} == set(PAIN_QUERIES[:2])


def test_a_record_found_by_several_queries_takes_one_slot() -> None:
    shared = _rec(1, NEED, PAIN_QUERIES)  # every query found it
    others = [_rec(10 + n, QUESTION, (PAIN_QUERIES[n % 5],)) for n in range(10)]
    picked = _digest(shared, *others).select_pain_records(6)
    ids = [r.source_id for r in picked]
    assert len(ids) == len(set(ids)) == 6
    assert ids.count("hn-1") == 1


def test_a_promising_late_query_record_is_not_cut_and_ranks_first() -> None:
    items = _five_queries_of_ten()
    items[-1] = _rec(999, NEED, (PAIN_QUERIES[-1],))  # the very last record fetched states a real need
    digest = _digest(*items)
    picked = digest.select_pain_records(20)
    assert picked[0].source_id == "hn-999"
    assert "[hn-999#s1]" in digest.to_prompt_text(max_items=20)


def test_announcements_rank_below_stated_needs_within_a_query() -> None:
    announcement, need = _rec(1, ANNOUNCEMENT), _rec(2, NEED)
    assert demand_signal(need) > demand_signal(announcement)
    assert [r.source_id for r in _digest(announcement, need).select_pain_records(1)] == ["hn-2"]


# --- qualification ----------------------------------------------------------------------------------------------

def test_unresolved_problems_from_two_sources_qualify_with_exact_text() -> None:
    a, b = _rec(1, NEED), _rec(2, "Our team keeps losing track of who owns which alert. It is a real pain.")
    record, gap = _gate(_digest(a, b), _claim(1, "s1"), _claim(2, "s1", "recurring_workaround"))
    assert gap == ""
    first = record["verified"]["pain_quotes"][0]
    assert first["quote"] == a.summary[first["start"]:first["end"]] == "I spend hours every week matching invoices to bank lines by hand."
    assert first["demand_type_unverified"] == "unresolved_problem"


# 7H.3: these posts were rejected by English word lists (record_disqualifier, states_need). Those lists now only
# rank records; the gate decides from a per-sentence source qualification checked against the stored text.

def test_an_already_built_announcement_is_rejected_even_if_its_sentence_states_a_need() -> None:
    answers = {"hn-1": {"kind": "announcement_or_pitch",
                        "built_or_offers_evidence": "That's why we built a misbehaving MCP server ourselves"}}
    record, gap = _gate(_digest(_rec(1, ANNOUNCEMENT), _rec(2, NEED)), _claim(1, "s1"), _claim(2, "s1"),
                        answers=answers)
    assert _reasons(record) == ["source qualification: is not its author's own open problem (announcement_or_pitch)",
                                "source qualification: not reached"]
    assert gap == "needs 2+ sources by distinct authors that each state their own open problem, has 0"


@pytest.mark.parametrize("text, answer, reason", [
    # the classifier calls the sentence unresolved, but it also copied the post's "solved" words: that rejects
    ("I need a way to sync my notes across laptops. EDIT: solved, Syncthing does it.",
     {"solved_evidence": "EDIT: solved, Syncthing does it."}, "comes from a post that says the problem is solved"),
    ("I hate writing invoices by hand. So check it out, early access is open now.",
     {"kind": "promotion"}, "is not its author's own open problem (promotion)"),
    ("I want to know how you use AI. I came up with a list of questions. 1) Which model? 2) Which tier?",
     {"kind": "question_or_survey"}, "is not its author's own open problem (question_or_survey)"),
])
def test_solved_problems_promotions_and_surveys_do_not_qualify(text, answer, reason) -> None:
    record, gap = _gate(_digest(_rec(1, text), _rec(2, NEED)), _claim(1), _claim(2), answers={"hn-1": answer})
    assert _reasons(record) == [f"source qualification: {reason}", "source qualification: not reached"]
    assert gap.endswith("has 0")


def test_opinion_questions_do_not_qualify_by_themselves() -> None:
    record, gap = _gate(_digest(_rec(1, QUESTION), _rec(2, NEED)), _claim(1, "s1"), _claim(2, "s1"),
                        answers={"hn-1": {"kind": "question_or_survey"}})
    assert _reasons(record)[0] == "source qualification: is not its author's own open problem (question_or_survey)"
    assert gap.endswith("has 0")
    assert not states_need("What do you all think about the new pricing of cloud providers?")  # ranking only now
    assert states_need("Is there a tool that does this?") and states_need("I’ve been looking for a tool that sketches.")


def test_ambiguous_or_unlabelled_claims_are_rejected() -> None:
    digest = _digest(_rec(1, NEED), _rec(2, NEED.replace("invoices", "receipts")), _rec(3, NEED.replace("week", "day")))
    record, gap = _gate(digest, _claim(1, demand_type="weak_wish"), _claim(2, demand_type=""), _claim(3, demand_type="maybe"))
    assert _reasons(record) == [
        "not an unresolved problem: model classified the post as 'weak_wish'",
        "not an unresolved problem: model classified the post as 'nothing'",
        "not an unresolved problem: model classified the post as 'maybe'",
    ]
    assert "has 0 of 3" in gap


def test_two_qualifying_claims_from_one_source_do_not_meet_the_two_source_minimum() -> None:
    record, gap = _gate(_digest(_rec(1, NEED)), _claim(1, "s1"), _claim(1, "s2"))
    assert _reasons(record) == ["duplicate: this source is already counted"]
    assert gap.startswith("needs 2+") and "has 1 of 2" in gap


def test_a_rejected_claim_does_not_block_a_qualifying_one_from_the_same_source() -> None:
    record, _ = _gate(_digest(_rec(1, NEED)), _claim(1, "s1", "weak_wish"), _claim(1, "s2"))
    assert [q["sentence_id"] for q in record["verified"]["pain_quotes"]] == ["hn-1#s2"]


def test_record_disqualifier_ignores_ordinary_first_person_making() -> None:
    # "I have created few AI images" is not a product announcement
    item = _rec(1, "I have created few AI images using Claude. I want to remove that watermark. "
                   "(i don't want to sign up and create an account to access this tool)")
    assert record_disqualifier(item) == ""
    assert record_disqualifier(_rec(2, "Our tool is live. Sign up today and get 20% off.")).startswith("promotion")


# --- source diversity (Stage 7D.1) ------------------------------------------------------------------------

FOUR_NEEDS = [
    "I spend hours every week matching invoices to bank lines by hand.",
    "Our team keeps losing track of who owns which alert.",
    "I need a way to see every subscription my company pays for.",
    "I struggle to keep my freelance contracts and renewals in one place.",
]


def test_four_claims_from_four_sources_all_count() -> None:
    digest = _digest(*[_rec(n, text) for n, text in enumerate(FOUR_NEEDS, 1)])
    record, gap = _gate(digest, *[_claim(n) for n in range(1, 5)])
    assert gap == ""
    assert [q["source_id"] for q in record["verified"]["pain_quotes"]] == ["hn-1", "hn-2", "hn-3", "hn-4"]


def test_claims_past_the_limit_are_kept_for_audit_but_never_counted() -> None:
    # each record its own sentence: since 7H.3 one sentence found in two records counts in neither
    digest = _digest(*[_rec(n, f"Case {n}: " + FOUR_NEEDS[(n - 1) % 4]) for n in range(1, 7)])
    record, _ = _gate(digest, *[_claim(n) for n in range(1, 7)])
    assert len(record["verified"]["pain_quotes"]) == MAX_PAIN_CLAIMS
    assert _reasons(record) == [f"over the {MAX_PAIN_CLAIMS}-claim limit"] * 2
    assert [q["source_id"] for q in record["unverified"]["pain_quotes"]] == ["hn-5", "hn-6"]


def test_one_strong_source_plus_one_weak_source_is_postponed() -> None:
    weak = _rec(2, "It would be kind of neat if dashboards were prettier someday.")
    record, gap = _gate(_digest(_rec(1, NEED), weak), _claim(1), _claim(2, demand_type="weak_wish"))
    assert len(record["verified"]["pain_quotes"]) == 1
    assert _reasons(record) == ["not an unresolved problem: model classified the post as 'weak_wish'"]
    assert gap.startswith("needs 2+") and "has 1 of 2" in gap
    # a weak post the researcher mislabels still fails source qualification (7H.3: was an English word list)
    record, gap = _gate(_digest(_rec(1, NEED), weak), _claim(1), _claim(2), answers={"hn-2": {"kind": "general_opinion"}})
    assert _reasons(record) == ["source qualification: is not its author's own open problem (general_opinion)"]
    assert gap == "needs 2+ sources by distinct authors that each state their own open problem, has 1"


def test_the_brief_step_sees_uncited_sources_with_an_equal_text_budget() -> None:
    long_post = " ".join(f"I need feature number {n} for my workflow." for n in range(80))
    items = [_rec(1, long_post)] + [_rec(n, text) for n, text in enumerate(FOUR_NEEDS, 2)]
    text = _digest(*items).evidence_prompt_text(cited_in="the notes only cite [hn-1#s1]")
    lines = text.splitlines()
    assert [line.split("#")[0] for line in lines][0] == "[hn-1"
    assert len(lines) == 5  # the four uncited records are still offered
    assert len(lines[0]) < 900  # the long post is cut at whole sentences, like every other record
