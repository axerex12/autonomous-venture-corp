"""Demand-gate loosening (2026-12-16): probe tier, advisory competitor, infra failures, banked evidence."""

from __future__ import annotations

from avc.agents import ResearchBrief, judge_shared_problem
from avc.boardroom import verify_demand_evidence
from avc.config import Settings
from avc.llm import MockLLMClient
from avc.models import CompetitorClaim, OpportunityRecord, VentureType
from avc.orchestration.demand_gate import (
    banked_qualified_quotes,
    demand_postponement_count,
    is_infra_postponement,
    probe_evaluation,
)
from avc.research import PAIN_QUERIES, CompetitorEvidence, LiveMarketDigest, MarketSignalItem

from _fit import FIT, qualified  # noqa: E402

BONSAI = CompetitorClaim(name="Bonsai", url="https://www.hellobonsai.com/pricing", claimed_price="$21/mo")
NEED = "I spend hours every week matching invoices to bank lines by hand. Is there a tool for this?"
NEED2 = "Our team keeps losing track of who owns which alert. It is a real pain every single week."


def _rec(n: int, text: str) -> MarketSignalItem:
    return MarketSignalItem(
        source="pain_search", title=f"Ask HN: post {n}", url=f"https://news.ycombinator.com/item?id={n}",
        summary=text, tags=["ask_hn", f"query:{PAIN_QUERIES[0]}"], author=f"user-{n}",
    )


def _digest(*items: MarketSignalItem) -> LiveMarketDigest:
    return LiveMarketDigest(source_status={"pain_search": "ok"}, items=list(items))


def _claim(n: int) -> dict:
    return {"source_id": f"hn-{n}", "sentence_id": f"hn-{n}#s1", "why_unmet_need": "states a pain",
            "demand_type": "unresolved_problem"}


def _brief(*claims, competitors=()) -> ResearchBrief:
    return ResearchBrief(summary="s", top_opportunity="t", recommended_venture_type="digital_product",
                         target_audience="a", pain_quotes=list(claims), competitors=list(competitors))


def _same(quotes):
    return judge_shared_problem(MockLLMClient(), quotes)


def _verified(claims):
    return [CompetitorEvidence(name=c.name, url=c.url, status="verified", price_evidence=["$21"]) for c in claims]


def _unverified(claims):
    return [CompetitorEvidence(name=c.name, url=c.url, status="unreachable") for c in claims]


def _qualify(author):
    from avc.models import SourceQualification
    return SourceQualification.model_validate(qualified(author["source_id"], author["quote"]))


# --- probe tier ---------------------------------------------------------------------------------------------

def test_probe_passes_with_one_qualified_source_while_build_gate_postpones() -> None:
    record, gap = verify_demand_evidence(
        _brief(_claim(1)), _digest(_rec(1, NEED)), _verified,
        judge_problem=_same, qualify_source=_qualify, qualify_below_build_minimum=True)
    assert gap == "needs 2+ sources by distinct authors that each state their own open problem, has 1"
    probe = probe_evaluation(record)
    assert probe["eligible"] is True
    assert probe["stage"] == "validation_landing_page"
    assert probe["qualified_sources"] == 1
    assert probe["competitor_required"] is False


def test_probe_needs_some_evidence() -> None:
    record, gap = verify_demand_evidence(
        _brief(), _digest(_rec(1, NEED)), _verified,
        judge_problem=_same, qualify_source=_qualify, qualify_below_build_minimum=True)
    assert "has 0 of 0 claimed" in gap
    assert probe_evaluation(record)["eligible"] is False


def test_probe_same_problem_disagreement_is_recorded_not_fatal() -> None:
    record = {
        "verified": {"pain_quotes": [{
            "source_id": "hn-1", "sentence_id": "hn-1#s1", "quote": NEED.split(".")[0] + ".",
            "author": "user-1", "synthetic": False,
            "qualification": qualified("hn-1", NEED.split(".")[0] + "."),
        }], "competitors": []},
        "unverified": {"pain_quotes": [], "competitors": []},
        "problem_match": {"judgements_unverified": [{"relation": "different_problem"},
                                                    {"relation": "same_specific_need"}]},
    }
    probe = probe_evaluation(record)
    assert probe["eligible"] is True
    assert probe["same_problem"] == "disagreed_recorded_not_fatal"


# --- competitor advisory ------------------------------------------------------------------------------------

def test_competitor_advisory_lets_launch_through_without_competitor() -> None:
    digest = _digest(_rec(1, NEED), _rec(2, NEED2))
    # default (required) still postpones, preserving pre-loosening behaviour for direct callers
    _, gap = verify_demand_evidence(_brief(_claim(1), _claim(2)), digest, _verified,
                                    judge_problem=_same, **FIT)
    assert gap == "no competitor named with its own pricing page"
    # advisory: no competitor named, and an unverifiable one, both pass and are recorded
    record, gap = verify_demand_evidence(_brief(_claim(1), _claim(2)), digest, _verified,
                                         judge_problem=_same, competitor_required=False, **FIT)
    assert gap == "" and record["competitor_check"]["required"] is False
    assert "advisory only" in record["competitor_check"]["note"]
    record, gap = verify_demand_evidence(
        _brief(_claim(1), _claim(2), competitors=[BONSAI]), digest, _unverified,
        judge_problem=_same, competitor_required=False, **FIT)
    assert gap == "" and record["unverified"]["competitors"][0]["name"] == "Bonsai"
    assert record["competitor_check"]["verified"] is False


def test_competitor_verifier_crash_is_advisory_only_when_not_required() -> None:
    def boom(claims):
        raise RuntimeError("network down")

    digest = _digest(_rec(1, NEED), _rec(2, NEED2))
    _, gap = verify_demand_evidence(_brief(_claim(1), _claim(2), competitors=[BONSAI]), digest, boom,
                                    judge_problem=_same, **FIT)
    assert gap == "competitor verification unavailable (RuntimeError)"
    record, gap = verify_demand_evidence(_brief(_claim(1), _claim(2), competitors=[BONSAI]), digest, boom,
                                         judge_problem=_same, competitor_required=False, **FIT)
    assert gap == "" and "unavailable" in record["competitor_check"]["note"]


# --- infra failures -----------------------------------------------------------------------------------------

def test_infra_postponement_classification() -> None:
    for reason in [
        "same-problem check unavailable (ReadTimeout)",
        "same-problem check unavailable (ProviderResponseError)",
        "demand research unavailable this sprint",
        "source qualification unavailable (no judge)",
        "product-fit check returned invalid output (schema)",
        "competitor verification unavailable (RuntimeError)",
    ]:
        assert is_infra_postponement(reason), reason
    for reason in [
        "needs 2+ sources by distinct authors that each state their own open problem, has 1",
        "no competitor named with its own pricing page",
        "the owner declined this same-problem match",
    ]:
        assert not is_infra_postponement(reason), reason


def test_infra_postponements_do_not_count_toward_expiry() -> None:
    rows = [{"reason": "needs 2+ sources, has 1"},
            {"reason": "same-problem check unavailable (ReadTimeout)"},
            {"reason": "demand research unavailable this sprint"},
            {"reason": "needs 2+ sources, has 0"}]
    assert demand_postponement_count(rows) == 2
    assert demand_postponement_count(rows, count_infra=True) == 4


# --- banked evidence ----------------------------------------------------------------------------------------

def test_banked_quote_counts_toward_build_gate_in_a_later_sprint() -> None:
    # sprint 1: one qualified source, build gate postpones, probe passes
    record1, gap1 = verify_demand_evidence(
        _brief(_claim(1)), _digest(_rec(1, NEED)), _verified,
        judge_problem=_same, qualify_source=_qualify, qualify_below_build_minimum=True)
    assert gap1 and probe_evaluation(record1)["eligible"]
    banked = banked_qualified_quotes(record1)
    assert [q["sentence_id"] for q in banked] == ["hn-1#s1"]

    # sprint 2: research only re-finds the second source; the banked first still counts
    record2, gap2 = verify_demand_evidence(
        _brief(_claim(2), competitors=[BONSAI]), _digest(_rec(2, NEED2)), _verified,
        judge_problem=_same, banked_quotes=banked, **FIT)
    assert gap2 == ""
    quotes = record2["verified"]["pain_quotes"]
    assert {q["sentence_id"] for q in quotes} == {"hn-1#s1", "hn-2#s1"}
    assert [q for q in quotes if q["sentence_id"] == "hn-1#s1"][0]["banked"] is True


def test_banked_quotes_dedupe_and_drop_unqualified() -> None:
    good = {"source_id": "hn-1", "sentence_id": "hn-1#s1", "quote": NEED.split(".")[0] + ".",
            "author": "user-1", "synthetic": False,
            "qualification": qualified("hn-1", NEED.split(".")[0] + ".")}
    bad = {**good, "source_id": "hn-9", "sentence_id": "hn-9#s1", "author": "user-9",
           "qualification": qualified("hn-9", good["quote"], kind="promotion")}
    evidence = {"banked_pain_quotes": [good, dict(good), bad, "junk", {"sentence_id": "x"}],
                "verified": {"pain_quotes": [dict(good)]}, "unverified": {"pain_quotes": []}}
    assert [q["sentence_id"] for q in banked_qualified_quotes(evidence)] == ["hn-1#s1"]


# --- settings / model ---------------------------------------------------------------------------------------

def test_loosening_settings_defaults() -> None:
    settings = Settings(_env_file=None)
    assert settings.probe_gate_enabled is True
    assert settings.probe_min_qualified_sources == 1
    assert settings.probe_waitlist_target == 5
    assert settings.gate_bank_evidence is True
    assert settings.gate_infra_failures_count is False
    assert settings.gate_competitor_required is True  # opt-in advisory; see config comment
    assert settings.gate_max_demand_postponements == 5


def test_probing_status_round_trips() -> None:
    opp = OpportunityRecord(opportunity_id="opp_x", title="T", venture_type=VentureType.DIGITAL_PRODUCT,
                            status="probing")
    assert OpportunityRecord.model_validate_json(opp.model_dump_json()).status == "probing"
