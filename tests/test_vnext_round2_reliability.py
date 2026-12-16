"""Round-2 worker A: reliability dedupe/gate outcomes, quality wiring,
negation, competitor term matching, per-opportunity commercial gaps.

All HTTP is httpx.MockTransport: no live calls.
"""
from __future__ import annotations

import httpx
import pytest

from avc.agents import ResearchBrief, judge_shared_problem
from avc.contracts import (
    EvidenceLevel,
    classify_evidence_level,
    commercial_evidence_gaps,
    commercial_gap_context,
)
from avc.intelligence.source_quality import (
    MAX_SEEN_EVIDENCE_IDS,
    SourceReliabilityProfile,
    apply_gate_outcome,
    evaluate_research_digest,
    update_source_reliability,
)
from avc.llm import MockLLMClient
from avc.models import CompetitorClaim, SourceQualification
from avc.orchestration.demand_gate import verify_demand_evidence
from avc.research import (
    CompetitorVerifier,
    LiveMarketDigest,
    MarketSignalItem,
    derive_job_terms,
)

from _fit import FIT, qualified


def _item(n=1, summary="I spend hours matching invoices by hand.", author="sam", **kw):
    return MarketSignalItem(
        source="pain_search", title=f"Ask HN: invoice topic {n}",
        url=f"https://news.ycombinator.com/item?id={n}", summary=summary,
        author=author, **kw)


# --- 3. Negation --------------------------------------------------------------

@pytest.mark.parametrize("text", [
    "nobody would pay for this",
    "no one would pay for this",
    "noone is willing to pay for this",
    "nobody is willing to pay",
    "unlikely anyone would pay for that",
    "I doubt anyone would pay for this",
    "I am not paying for this",
    "we have no budget for this",
    "nobody is looking for this tool",
])
def test_negated_commercial_language_is_not_commitment(text):
    assert classify_evidence_level(text) not in (
        EvidenceLevel.PURCHASE_COMMITMENT, EvidenceLevel.EXISTING_SPEND,
        EvidenceLevel.ACTIVE_SEARCH)


@pytest.mark.parametrize("text", [
    "no way to export, it is broken",
    "no export button and it crashes",
    "no way to export and it is broken",
    "there is no export and the sync fails",
])
def test_distant_no_does_not_suppress_problem(text):
    assert classify_evidence_level(text) == EvidenceLevel.PROBLEM


@pytest.mark.parametrize("text", [
    "no problem at all",
    "never had an issue with it",
    "it isn't broken anymore",
    "not a problem for us",
])
def test_adjacent_negator_still_suppresses_problem(text):
    assert classify_evidence_level(text) == EvidenceLevel.NONE


def test_positive_controls_unchanged():
    assert classify_evidence_level("I would pay for a fix") == EvidenceLevel.PURCHASE_COMMITMENT
    assert classify_evidence_level("there is no alternative to this spreadsheet workaround") \
        == EvidenceLevel.ACTIVE_SEARCH
    assert classify_evidence_level("export is broken and painful") == EvidenceLevel.PROBLEM


# --- 1. Reliability dedupe ----------------------------------------------------

def _digest():
    # Lexically distinct records (the cross-domain deduper must not collapse
    # them into one signal).
    return LiveMarketDigest(items=[
        MarketSignalItem(
            source="pain_search", title="Ask HN: invoice reconciliation pain",
            url="https://news.ycombinator.com/item?id=1",
            summary="I would pay for invoice matching software because month-end "
                    "reconciliation against bank statements eats my Fridays.",
            author="sam"),
        MarketSignalItem(
            source="pain_search", title="Ask HN: receipt scanning workflow",
            url="https://news.ycombinator.com/item?id=2",
            summary="Photographing paper receipts then typing totals into a "
                    "spreadsheet is tedious; the OCR in our current app crashes.",
            author="lee"),
    ])


def test_same_digest_recounted_sprints_do_not_inflate_reliability():
    """Boardroom seeds persisted profiles and the digest re-includes corpus +
    external items each sprint: counters must be stable after sprint 1."""
    profiles = None
    snapshots = []
    for _ in range(4):
        report = evaluate_research_digest(_digest(), reliability_profiles=profiles)
        # Round-trip through persisted JSON, as StateStore does.
        profiles = {k: SourceReliabilityProfile.model_validate(v.model_dump(mode="json"))
                    for k, v in report.source_reliability.items()}
        prof = next(iter(profiles.values()))
        snapshots.append((prof.signals_seen, prof.verified_quotes,
                          prof.commercial_hits, prof.reliability_score))
    assert snapshots[0][0] == 2
    assert len(set(snapshots)) == 1  # no self-inflation across sprints
    report = evaluate_research_digest(_digest(), reliability_profiles=profiles)
    assert all(a.already_seen for a in report.assessments)


def test_new_item_still_counts_once():
    profiles = evaluate_research_digest(_digest()).source_reliability
    bigger = _digest()
    bigger.items.append(MarketSignalItem(
        source="pain_search", title="Ask HN: contractor timesheet approvals",
        url="https://news.ycombinator.com/item?id=3",
        summary="Chasing subcontractors for signed timesheets before payroll "
                "runs is a weekly headache for our operations manager.",
        author="kim"))
    report = evaluate_research_digest(bigger, reliability_profiles=profiles)
    prof = next(iter(report.source_reliability.values()))
    assert prof.signals_seen == 3
    assert [a.already_seen for a in report.assessments] == [True, True, False]


def test_digest_seed_and_readd_corpus_items_do_not_recount():
    """Production shape: gather -> seed persisted -> add corpus/external."""
    first = _digest()
    first.refresh_quality()
    persisted = first.source_reliability
    second = LiveMarketDigest(items=[])
    second.seed_source_reliability(persisted)
    second.add_items(_digest().items)  # corpus re-inclusion
    assert second.source_reliability == persisted


def test_old_persisted_profile_json_loads_and_then_dedupes():
    old = {"source": "pain_search", "domain": "news.ycombinator.com",
           "signals_seen": 5, "verified_quotes": 5, "rejected_quotes": 0,
           "commercial_hits": 2, "reliability_score": 0.8}
    prof = SourceReliabilityProfile.model_validate(old)
    assert prof.seen_evidence_ids == [] and prof.gate_passes == 0
    profiles = {"pain_search:news.ycombinator.com": prof}
    for _ in range(3):  # recounts at most once, then remembered
        evaluate = evaluate_research_digest(_digest(), reliability_profiles=profiles)
        profiles = evaluate.source_reliability
    prof = next(iter(profiles.values()))
    assert prof.signals_seen == 7  # 5 old + 2 items once, not 5 + 2*3


def test_update_source_reliability_dedupes_by_identity_only():
    profiles = {}
    update_source_reliability(profiles, source="s", domain="d", verified=True,
                              commercial_hit=True, evidence_id="ev-1")
    again = update_source_reliability(profiles, source="s", domain="d", verified=True,
                                      commercial_hit=True, evidence_id="ev-1")
    assert (again.signals_seen, again.verified_quotes, again.commercial_hits) == (1, 1, 1)
    legacy = update_source_reliability(profiles, source="s", domain="d", verified=False)
    assert legacy.signals_seen == 2  # no identity: cannot dedupe, counts


def test_seen_list_is_capped():
    prof = SourceReliabilityProfile(
        source="s", domain="d",
        seen_evidence_ids=[f"ev-{i}" for i in range(MAX_SEEN_EVIDENCE_IDS)])
    profiles = {"s:d": prof}
    update_source_reliability(profiles, source="s", domain="d", verified=True,
                              evidence_id="ev-new")
    assert len(prof.seen_evidence_ids) == MAX_SEEN_EVIDENCE_IDS
    assert prof.seen_evidence_ids[-1] == "ev-new"
    assert "ev-0" not in prof.seen_evidence_ids


def test_gate_outcome_moves_reliability_and_dedupes():
    profiles = {}
    passed = apply_gate_outcome(profiles, source="s", domain="d",
                                evidence_id="ev-1", passed=True)
    assert passed.gate_passes == 1 and passed.reliability_score > 0.5
    score = passed.reliability_score
    again = apply_gate_outcome(profiles, source="s", domain="d",
                               evidence_id="ev-1", passed=True)
    assert again.gate_passes == 1 and again.reliability_score == score
    rejected = apply_gate_outcome(profiles, source="s", domain="d",
                                  evidence_id="ev-2", passed=False)
    assert rejected.gate_rejections == 1
    assert rejected.reliability_score < score


# --- 2. Quality wiring: prompt ranking + gate record --------------------------

def test_quality_score_breaks_ranking_ties_in_selection():
    low = _item(1, "Invoice matching by hand takes hours.", "sam")
    high = _item(2, "Bank reconciliation by hand takes hours.", "lee")
    digest = LiveMarketDigest(items=[low, high])
    digest.quality_report = {"assessments": [
        {"source_id": low.source_id, "overall_quality_score": 0.05},
        {"source_id": high.source_id, "overall_quality_score": 0.95},
    ]}
    assert digest.select_pain_records(1) == [high]


def test_hand_built_digest_refreshes_quality_for_ranking():
    digest = _digest()
    assert digest.quality_report == {}
    digest.select_pain_records(2)
    assert digest.quality_report["assessments"]  # ranking path populated it
    assert digest.quality_by_source_id()


def _gate_digest_and_brief():
    texts = [
        "I spend hours every week matching invoices to bank lines by hand.",
        "Matching invoices to bank lines by hand takes me hours every week.",
    ]
    items = [_item(n, text, author=f"user-{n}") for n, text in enumerate(texts, 1)]
    digest = LiveMarketDigest(source_status={"pain_search": "ok"}, items=items)
    digest.refresh_quality()  # production assembly
    brief = ResearchBrief(
        summary="s", top_opportunity="invoice matching",
        recommended_venture_type="digital_product", target_audience="freelancers",
        competitors=[CompetitorClaim(name="Acme", url="https://acme.example/pricing",
                                     job_terms=["invoice reconciliation"])],
        pain_quotes=[{"source_id": f"hn-{n}", "sentence_id": f"hn-{n}#s1",
                      "why_unmet_need": "states a pain",
                      "demand_type": "unresolved_problem"} for n in (1, 2)])
    verifier = CompetitorVerifier(transport=httpx.MockTransport(
        lambda r: httpx.Response(
            200, text="Acme for freelancers. Invoice reconciliation $9/month. © 2026")))
    return digest, brief, verifier


def test_gate_record_carries_source_quality_and_outcomes():
    digest, brief, verifier = _gate_digest_and_brief()
    record, gap = verify_demand_evidence(
        brief, digest, verifier.verify,
        judge_problem=lambda q: judge_shared_problem(MockLLMClient(), q), **FIT)
    assert gap == ""
    quality = record["source_quality"]
    assert quality["gate_passed"] is True
    assert quality["assessed_quotes"] == 2
    assert quality["mean_overall_quality_score"] is not None
    assert all(q["overall_quality_score"] is not None for q in quality["per_quote"])
    assert [u["outcome"] for u in quality["reliability_updates"]] == ["gate_passed"] * 2
    assert record["commercial"]["source_quality"]["assessed_quotes"] == 2
    # Outcomes folded into the digest's in-memory profiles...
    prof = next(iter(digest.source_reliability.values()))
    assert prof["gate_passes"] == 2
    # ...and re-running the gate on the same quotes does not recount them.
    record2, gap2 = verify_demand_evidence(
        brief, digest, verifier.verify,
        judge_problem=lambda q: judge_shared_problem(MockLLMClient(), q), **FIT)
    assert gap2 == ""
    prof2 = next(iter(digest.source_reliability.values()))
    assert prof2["gate_passes"] == 2


def test_gate_qualification_rejection_records_gate_rejected_outcome():
    digest, brief, verifier = _gate_digest_and_brief()

    def qualify(author):
        if author["source_id"] == "hn-2":
            return SourceQualification.model_validate(
                qualified("hn-2", author["quote"], kind="announcement_or_pitch"))
        return FIT["qualify_source"](author)

    record, gap = verify_demand_evidence(
        brief, digest, verifier.verify,
        judge_problem=lambda q: judge_shared_problem(MockLLMClient(), q),
        **{**FIT, "qualify_source": qualify})
    assert gap  # only one qualified author left
    outcomes = {u["evidence_id"]: u["outcome"]
                for u in record["source_quality"]["reliability_updates"]}
    assert sorted(outcomes.values()) == ["gate_passed", "gate_rejected"]
    prof = next(iter(digest.source_reliability.values()))
    assert prof["gate_passes"] == 1 and prof["gate_rejections"] == 1


def test_gate_accepts_explicit_source_quality_mapping():
    digest, brief, verifier = _gate_digest_and_brief()
    digest.quality_report = {}  # caller mapping is the only source
    record, gap = verify_demand_evidence(
        brief, digest, verifier.verify,
        judge_problem=lambda q: judge_shared_problem(MockLLMClient(), q),
        source_quality={"hn-1": 0.9, "hn-2": {"overall_quality_score": 0.7,
                                              "source_reliability": 0.6}},
        **FIT)
    assert gap == ""
    assert record["source_quality"]["mean_overall_quality_score"] == 0.8
    assert record["source_quality"]["min_source_reliability"] == 0.6


# --- 4. Competitor terms: generic bigrams, boundaries, buyer stemming ---------

def test_derive_job_terms_drops_generic_bigrams_keeps_unigram():
    terms = derive_job_terms(
        "automated invoice reconciliation for small accounting firms with clients")
    assert "reconciliation small" not in terms and "small accounting" not in terms
    assert terms[0] == "invoice reconciliation"
    assert "reconciliation" in terms  # unigram fallback
    terms2 = derive_job_terms("tool for tracking client invoices and payments every week")
    assert not any("every" in t or "week" in t for t in terms2)


def _verifier(page):
    return CompetitorVerifier(
        transport=httpx.MockTransport(lambda r: httpx.Response(200, text=page)))


def test_job_term_substring_inside_other_word_does_not_verify():
    page = "Acme pricing. Start your trial today, $9/month for artists. © 2026 Acme"
    [result] = _verifier(page).verify([CompetitorClaim(
        name="Acme", url="https://acme.example/pricing", job_terms=["art"])])
    assert result.status == "price_unrelated"


def test_job_term_word_boundary_and_plural_still_verify():
    page = "Acme pricing. Client invoices reconciled for $9/month. © 2026 Acme"
    [result] = _verifier(page).verify([CompetitorClaim(
        name="Acme", url="https://acme.example/pricing",
        job_terms=["client invoice"])])
    assert result.status == "verified"


def test_buyer_stemming_matches_singular_plural():
    page = "Acme pricing for buyers. Invoice reconciliation $9/month. © 2026 Acme"
    [result] = _verifier(page).verify([CompetitorClaim(
        name="Acme", url="https://acme.example/pricing",
        job_terms=["invoice reconciliation"], buyer_segment="buyer")])
    assert result.status == "verified"
    page2 = "Acme pricing for agency owners. Invoice reconciliation $9/month. © 2026"
    [result2] = _verifier(page2).verify([CompetitorClaim(
        name="Acme", url="https://acme.example/pricing",
        job_terms=["invoice reconciliation"], buyer_segment="agencies")])
    assert result2.status == "verified"


def test_buyer_mismatch_still_blocks_real_mismatch():
    page = "Acme pricing for buyers. Invoice reconciliation $9/month. © 2026 Acme"
    [result] = _verifier(page).verify([CompetitorClaim(
        name="Acme", url="https://acme.example/pricing",
        job_terms=["invoice reconciliation"],
        buyer_segment="enterprise finance teams")])
    assert result.status == "buyer_mismatch"


# --- 5. Per-opportunity commercial gaps ---------------------------------------

class _Opp:
    def __init__(self, title, evidence):
        self.title = title
        self.evidence = evidence


def test_per_opportunity_gaps_not_pooled():
    rich = _Opp("Invoice matcher", {
        "commercial": {"highest_level": "existing_spend",
                       "active_search_established": True,
                       "existing_spend_established": True,
                       "willingness_to_pay_established": False},
        "competitor_check": {"verified": True},
        "buyer_segment": "freelancers",
    })
    poor = _Opp("Receipt scanner", {})
    summary = commercial_evidence_gaps(opportunity_records=[rich, poor])
    # Pooled view unchanged for back-compat telemetry.
    assert "existing_spend" not in summary["gaps"]
    assert "competitor_pricing" not in summary["gaps"]
    per = {o["title"]: o for o in summary["per_opportunity"]}
    assert per["Invoice matcher"]["gaps"] == ["willingness_to_pay"]
    assert set(per["Receipt scanner"]["gaps"]) == {
        "active_search", "existing_spend", "willingness_to_pay",
        "buyer_segment", "competitor_pricing"}
    context = commercial_gap_context(summary)
    assert "Invoice matcher" in context  # title labelled where evidence exists
    assert "gaps for this opportunity: willingness_to_pay" in context
    # No-commercial-evidence titles are model text and stay out of this
    # unfenced context; counted with their gaps instead.
    assert "Receipt scanner" not in context
    assert "1 queued opportunity(ies) have no commercial evidence yet" in context
    assert "pooled" in context
