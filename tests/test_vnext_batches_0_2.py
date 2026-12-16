"""AVC vNext Batches 0-2 acceptance tests (prompt §5.9, §15 scenarios 1,4,5,6,7,16-21)."""
from __future__ import annotations

import threading
from datetime import datetime, timedelta, timezone

import httpx

from avc.contracts import (
    EvidenceLevel, FunnelEvent, FunnelStage, PredictionOutcome,
    classify_evidence_level, commercial_assessment, dedupe_evidence,
    evidence_from_external_entry,
)
from avc.intelligence.source_quality import evaluate_research_digest
from avc.models import CompetitorClaim
from avc.probe_lifecycle import evaluate_probe, probe_metrics, record_probe_event
from avc.research import CompetitorVerifier, LiveMarketDigest, MarketSignalItem, external_evidence_items
from avc.state import StateStore

ENTRY = {"quote": "I still struggle with and have to fight the movement logic every day.",
         "url": "https://forum.example/t/1", "author": "jjspace",
         "source": "claude-weekly-research", "fetched_at": "2026-12-16T12:00:00Z",
         "problem_hint": "smart lists", "opportunity_id": "opp_1", "research_priority": 0.9}


def test_reimport_dedupes_and_preserves_provenance():
    items, skipped = external_evidence_items([ENTRY, dict(ENTRY), dict(ENTRY)])
    assert len(items) == 1 and len(skipped) == 2
    item = items[0]
    assert item.origin == "muse" and item.evidence_id.startswith("ev-")
    assert item.created_at is None  # fetched_at never masquerades as publication time
    assert item.retrieved_at is not None
    rec = evidence_from_external_entry(ENTRY)
    assert rec.origin == "muse" and rec.verification_state == "received"
    assert rec.research_priority == 0.9  # prioritisation signal, not profit probability
    assert len(dedupe_evidence([rec, evidence_from_external_entry(ENTRY)])) == 1


def test_same_author_not_independent_and_corroboration_is_not_wtp():
    a = commercial_assessment([{"author": "sam", "quote": "this is broken and painful"}])
    assert a["distinct_authors"] == 1 and not a["corroboration_established"]
    two = commercial_assessment([
        {"author": "sam", "quote": "this is broken"},
        {"author": "lee", "quote": "same here, tedious"}])
    assert two["corroboration_established"] and not two["willingness_to_pay_established"]
    assert two["highest_level"] == "problem"


def test_commercial_levels_distinguished():
    assert classify_evidence_level("frustrated, it is broken") == EvidenceLevel.PROBLEM
    assert classify_evidence_level("I do it manually in a spreadsheet, takes hours") == EvidenceLevel.WORKAROUND
    assert classify_evidence_level("looking for an alternative to X") == EvidenceLevel.ACTIVE_SEARCH
    assert classify_evidence_level("I pay $20/month for the current tool") == EvidenceLevel.EXISTING_SPEND
    assert classify_evidence_level("I would pay for a fix, budget approved") == EvidenceLevel.PURCHASE_COMMITMENT


def test_recency_uses_creation_not_retrieval():
    old = MarketSignalItem(source="pain_search", title="t", url="https://x.example/1",
                           summary="struggling with a broken export that takes hours",
                           author="a", created_at=datetime.now(timezone.utc) - timedelta(days=180))
    digest = LiveMarketDigest(items=[old], fetched_at=datetime.now(timezone.utc))
    report = evaluate_research_digest(digest)
    assert report.assessments[0].recency_weight < 0.2


def test_competitor_price_unrelated_to_job_not_verified():
    def handler(request):
        return httpx.Response(200, text="Acme pricing: Basic $9/month for photo filters. Pro $19/month.")
    verifier = CompetitorVerifier(transport=httpx.MockTransport(handler))
    claim = CompetitorClaim(name="Acme", url="https://acme.example/pricing",
                            job_terms=["invoice reconciliation"])
    [result] = verifier.verify([claim])
    assert result.status == "price_unrelated"
    claim2 = CompetitorClaim(name="Acme", url="https://acme.example/pricing", job_terms=["photo filters"])
    [result2] = verifier.verify([claim2])
    assert result2.status == "verified" and result2.same_job_evidence


def _probe_evidence(**over):
    ev = {"probe": {"eligible": True},
          "probe_page": {"status": "live", "path": "docs/probes/x/index.html",
                         "created_at": datetime.now(timezone.utc).isoformat()}}
    ev.update(over)
    return ev


def test_undeployed_probe_cannot_validate():
    ev = {"probe": {"eligible": True}}
    result = evaluate_probe(ev)
    assert result["state"] == "probe_eligible" and not result["validated"]


def test_unqualified_signups_and_manual_count_never_meet_target():
    ev = _probe_evidence()
    ev["probe_page"]["waitlist_signups"] = 9  # legacy manual count = unqualified
    for i in range(5):
        ev = record_probe_event(ev, FunnelEvent(
            opportunity_id="opp_1", stage=FunnelStage.SIGNUP_OR_LEAD,
            visitor_hash=f"h{i}", qualified=False, source="form"))
    result = evaluate_probe(ev, waitlist_target=5)
    assert not result["target_met"] and result["metrics"]["qualified_signups"] == 0
    assert result["metrics"]["unqualified_signups"] >= 5


def test_completion_requires_real_data_and_decision():
    ev = _probe_evidence(probe_decision={"verdict": "build", "by": "axel"})
    assert evaluate_probe(ev)["state"] == "probing"  # no real events: refused
    for i in range(5):
        ev = record_probe_event(ev, FunnelEvent(
            opportunity_id="opp_1", stage=FunnelStage.SIGNUP_OR_LEAD,
            visitor_hash=f"q{i}", qualified=True, source="form"))
    assert not evaluate_probe(ev, waitlist_target=5)["validated"]  # visits unknown
    ev["probe_page"]["visits"] = 80
    result = evaluate_probe(ev, waitlist_target=5)
    assert result["state"] == "build_eligible" and result["validated"]
    # commitments are separate from signups
    ev2 = record_probe_event(_probe_evidence(), FunnelEvent(
        opportunity_id="opp_1", stage=FunnelStage.SIGNUP_OR_LEAD, visitor_hash="c1",
        qualified=True, commitment=True, source="deposit"))
    metrics = probe_metrics(ev2)
    assert metrics["purchase_commitments"] == 1 and metrics["qualified_signups"] == 0


def test_simulated_events_excluded_and_no_visit_window_inconclusive():
    ev = _probe_evidence()
    ev["probe_page"]["created_at"] = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
    ev = record_probe_event(ev, FunnelEvent(
        opportunity_id="opp_1", stage=FunnelStage.SIGNUP_OR_LEAD, visitor_hash="s1",
        qualified=True, is_simulated=True, source="test"))
    result = evaluate_probe(ev, window_days=14)
    assert result["state"] == "probe_inconclusive" and result["metrics"]["visits"] is None


def test_merge_external_evidence_idempotent_and_concurrent(tmp_path):
    store = StateStore(tmp_path / "state", tmp_path / "docs")
    store.ensure_dirs()
    assert store.merge_external_evidence([ENTRY])["added"] == 1
    assert store.merge_external_evidence([ENTRY]) == {"added": 0, "duplicates": 1, "total": 1}
    entries = [{**ENTRY, "author": f"a{i}", "url": f"https://forum.example/t/{i}"} for i in range(8)]
    threads = [threading.Thread(target=store.merge_external_evidence, args=([e],)) for e in entries]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(store.load_external_evidence()) == 9  # no concurrent update lost


def test_prediction_outcome_missing_is_null_not_zero():
    rec = PredictionOutcome(opportunity_id="opp_1", predicted_revenue_cents=1000)
    assert rec.gross_revenue_cents is None
    assert rec.calibration_pair("predicted_revenue_cents", "gross_revenue_cents") is None


def test_spec_gate_blocks_missing_capability_and_acceptance():
    from avc.agents import ProductSpec, spec_blocking_gaps
    spec = ProductSpec(product_name="X", tagline="t", target_audience="",
                       features=["dashboard"], acceptance_criteria=[])
    gaps = spec_blocking_gaps(spec, ["export invoices to CSV"])
    assert any("buyer" in g for g in gaps)
    assert any("acceptance" in g for g in gaps)
    assert any("export invoices" in g for g in gaps)
    # Batch 3 completion: a passing spec also needs buyer, defensible reason,
    # measurable outcome, and a capability->acceptance-test mapping.
    ok = ProductSpec(
        product_name="X", tagline="t", target_audience="bookkeepers",
        features=["export invoices to CSV"], acceptance_criteria=["CSV downloads"],
        buyer="Solo bookkeepers who bill clients monthly",
        defensible_reason_to_buy="Maps this firm's invoice schema to accountant-ready CSV that generic AI exports get wrong",
        measurable_outcome="Exports 500 invoices in under 2 minutes",
        capability_acceptance_tests=[{
            "capability": "export invoices to CSV",
            "acceptance_test": "Load 3 invoices and click Export CSV",
            "expected_result": "CSV downloads with 3 invoice rows",
            "verification_method": "Automated browser journey inspecting the downloaded file",
        }],
    )
    assert spec_blocking_gaps(ok, ["export invoices to CSV"]) == []
