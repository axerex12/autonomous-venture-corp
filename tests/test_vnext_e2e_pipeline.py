"""§15 end-to-end + scenario strengthening (Batch 8).

Chains production components with isolated mocks only:
Muse evidence -> idempotent ingestion -> commercial gate -> probe lifecycle
-> spec gate -> build -> executed QA acceptance -> mock (dry-run) publish
-> checkout integrity -> funnel events -> outcome -> calibration/playbook.
No live deployment, payment, outreach or sprint triggering.
"""
from __future__ import annotations

import copy
import hashlib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from avc.agents import BuilderAgent, GrowthAgent, ResearchBrief, spec_blocking_gaps
from avc.boardroom import BoardroomOrchestrator, verify_demand_evidence
from avc.checkout_integrity import checkout_offer_gaps, recorded_checkout_price
from avc.config import Settings
from avc.contracts import FunnelEvent, FunnelStage
from avc.intelligence.experiments import FunnelEventStore
from avc.intelligence.predictions import (
    ActualOutcomeStore, PredictionStore, calibration_report, derive_actual_outcome,
    prediction_from_gate,
)
from avc.llm import MockLLMClient
from avc.models import CompetitorClaim, VentureRecord, VentureStatus, VentureType
from avc.playbook import PlaybookManager
from avc.probe_lifecycle import evaluate_probe, probe_summary, record_probe_event
from avc.qa_acceptance import run_acceptance_tests
from avc.research import LiveMarketDigest, external_evidence_items
from avc.state import StateStore
from avc.telegram_bot import TelegramController
from avc.treasury import TreasuryManager
from avc.ventures.digital_product import DigitalProductPlugin
from avc.ventures.polar import PolarPublisher

from _fit import FIT, judgement
from test_vnext_batch7_outcomes import NOW, _outcome, _pred
from test_vnext_gemini_research import _verifier

ENTRIES = [
    {"quote": "I spend hours every week matching invoices to bank lines by hand "
              "and I am looking for a tool to replace this spreadsheet.",
     "url": "https://forum.example/t/1", "author": "sam", "source": "muse",
     "fetched_at": "2026-12-16T09:00:00+00:00", "research_priority": 0.9},
    {"quote": "Matching invoices to bank lines by hand takes me hours every week; "
              "we already pay for a tool that still makes me do this manually.",
     "url": "https://forum.example/t/2", "author": "jo", "source": "muse",
     "fetched_at": "2026-12-16T09:05:00+00:00", "research_priority": 0.8},
]


def _gate(items, **kw):
    brief = ResearchBrief(
        summary="s", top_opportunity="invoice matching",
        recommended_venture_type="digital_product", target_audience="freelancers",
        competitors=[CompetitorClaim(name="Acme", url="https://acme.example/pricing",
                                     job_terms=["invoice reconciliation"])],
        pain_quotes=[{"source_id": it.source_id, "sentence_id": f"{it.source_id}#s1",
                      "why_unmet_need": "states a pain",
                      "demand_type": "recurring_workaround"} for it in items])
    return verify_demand_evidence(
        brief, LiveMarketDigest(source_status={"pain_search": "ok"}, items=items),
        lambda claims: _verifier().verify(claims),
        judge_problem=lambda q: judgement(q), **{**FIT, **kw})


def test_e2e_muse_evidence_to_outcome_and_learning(tmp_path):
    store = StateStore(tmp_path / "state", tmp_path / "docs")
    store.ensure_dirs()

    # 1. Ingestion: idempotent, provenance preserved (§15.16/17)
    assert store.merge_external_evidence(ENTRIES)["added"] == 2
    assert store.merge_external_evidence(ENTRIES) == {
        "added": 0, "duplicates": 2, "total": 2}
    items, skipped = external_evidence_items(store.load_external_evidence())
    assert skipped == [] and len(items) == 2
    assert {it.origin for it in items} == {"muse"}
    assert {it.author for it in items} == {"sam", "jo"}

    # 2. Commercial gate: traceable decision, corroboration + active search
    record, gap = _gate(items, commercial_required=True)
    assert gap == "", gap
    quotes = record["verified"]["pain_quotes"]
    assert {q["author"] for q in quotes} == {"sam", "jo"}
    assert record["commercial"]["willingness_to_pay_established"] in (True, False)

    # 3. Probe: deployed page + qualified signups + recorded build decision
    evidence = {
        "commercial": record["commercial"],
        "probe": {"eligible": True, "waitlist_target": 5},
        "probe_page": {"status": "live", "path": "docs/probes/x/index.html",
                       "slug": "x", "url": "https://owner.github.io/r/probes/x/",
                       "created_at": (NOW - timedelta(days=7)).isoformat(),
                       "waitlist_target": 5, "visits": 60},
        "probe_decision": {"verdict": "build", "by": "owner"},
    }
    for i in range(60):
        evidence = record_probe_event(evidence, FunnelEvent(
            stage=FunnelStage.PAGE_VIEW, visitor_hash=f"v{i}", at=NOW))
    for i in range(5):
        evidence = record_probe_event(evidence, FunnelEvent(
            stage=FunnelStage.SIGNUP_OR_LEAD, visitor_hash=f"s{i}",
            qualified=True, at=NOW))
    lifecycle = evaluate_probe(evidence, now=NOW)
    assert lifecycle["state"] == "build_eligible", lifecycle

    # 4. Prediction recorded before building (immutable store)
    venture = VentureRecord(
        venture_id="ven_e2e", title="Invoice Matcher",
        venture_type=VentureType.DIGITAL_PRODUCT,
        thesis="Match invoices to bank lines", price_cents=1900)
    prediction = prediction_from_gate(
        venture_id=venture.venture_id, title=venture.title,
        venture_type=venture.venture_type.value, price_cents=1900,
        evidence=record, now=NOW, is_simulated=False)
    PredictionStore(store.state_dir).append(prediction, now=NOW)

    # 5. Build via production plugin (mock LLM) + spec gate + executed QA
    llm = MockLLMClient()
    plugin = DigitalProductPlugin(
        state_store=store, builder=BuilderAgent(llm), growth=GrowthAgent(llm),
        publisher=PolarPublisher(access_token="", dry_run=True),
        github_repo_slug="acme/avc")
    built = plugin.build(venture)
    from avc.ventures.base import load_persisted_spec
    spec_obj = load_persisted_spec(built, Path(built.artifact_dir))
    assert spec_obj is not None, "gated spec must reach the builder and persist"
    assert spec_blocking_gaps(spec_obj) == []
    acceptance = run_acceptance_tests(
        Path(built.artifact_dir), spec_obj, venture_type="digital_product")
    assert acceptance["passed"], acceptance["errors"]

    # 6. Mock publish: checkout stamp agrees with displayed price (§15.11)
    published = plugin.publish(built)
    assert published.status == VentureStatus.PUBLISHED
    assert recorded_checkout_price(published.metadata) == published.price_cents
    # dry-run audit is honestly not live verification: that is the only gap
    assert checkout_offer_gaps(
        published.metadata, displayed_price_cents=published.price_cents) == [
        "checkout price verified only against a dry-run audit payload"]
    landing_meta = json.loads(
        (tmp_path / "docs" / "products" / published.slug / "meta.json").read_text())
    assert landing_meta["price_cents"] == published.price_cents

    # 7. Funnel attribution + outcome (unknowns honest, purchase at checkout price)
    events = [
        FunnelEvent(venture_id=venture.venture_id, stage=FunnelStage.PAGE_VIEW,
                    visitor_hash=f"v{i}", channel="hacker_news", at=NOW)
        for i in range(100)
    ] + [
        FunnelEvent(venture_id=venture.venture_id, stage=FunnelStage.SIGNUP_OR_LEAD,
                    visitor_hash=f"s{i}", qualified=True, channel="hacker_news", at=NOW)
        for i in range(5)
    ] + [
        FunnelEvent(venture_id=venture.venture_id, stage=FunnelStage.CHECKOUT_STARTED,
                    visitor_hash=f"s{i}", channel="hacker_news", at=NOW)
        for i in range(4)
    ] + [
        FunnelEvent(venture_id=venture.venture_id, stage=FunnelStage.PURCHASE,
                    visitor_hash=f"s{i}", channel="hacker_news",
                    amount_cents=1900, at=NOW)
        for i in range(2)
    ]
    funnel_store = FunnelEventStore(store.state_dir)
    assert funnel_store.append(events) == len(events)
    assert funnel_store.append(events) == 0  # idempotent re-ingest
    outcome = derive_actual_outcome(
        published, funnel_events=funnel_store.load_all(), ledger=[],
        prediction=prediction, dry_run=False, now=NOW + timedelta(days=30))
    assert outcome.traffic == 100 and outcome.purchases == 2
    assert outcome.revenue_cents == 3800
    ActualOutcomeStore(store.state_dir).append(outcome)

    # 8. Calibration + playbook consume the record; principle preserved
    predictions = PredictionStore(store.state_dir).load_all()
    outcomes = ActualOutcomeStore(store.state_dir).load_all()
    report = calibration_report(predictions, outcomes, min_samples=5)
    # Honest boundary: dry-run publication marks the outcome simulated, so
    # it must NOT train calibration/playbook (seeded real pairs below do).
    assert outcome.is_simulated is True
    assert report["pairs"] == 0
    assert report["excluded"].get("simulated") == 1
    playbook = PlaybookManager(store)
    assert playbook.derive_lessons_from_outcomes(predictions, outcomes, report) == []

    # 9. Watcher reads never mutate state files or approvals (§15.20)
    before = {p: hashlib.sha256(p.read_bytes()).hexdigest()
              for p in tmp_path.rglob("*") if p.is_file()}
    summary = probe_summary(evidence, opportunity_id="opp_e2e", title="T", now=NOW)
    assert summary["state"] == "build_eligible"
    after = {p: hashlib.sha256(p.read_bytes()).hexdigest()
             for p in tmp_path.rglob("*") if p.is_file()}
    assert before == after


def test_scenario15_dry_run_sprint_no_live_ops(tmp_path):
    """§15.15: a dry-run sprint runs THROUGH publish (multi_sprint off so
    one sprint builds+QAs+publishes) with no live publishing/payment/
    outreach: venture dry_run, checkout verified only against the dry-run
    audit, zero spend in the ledger, no live checkout/published URLs."""
    settings = Settings(root_dir=tmp_path, dry_run=True,
                        github_repo_slug="owner/repo", multi_sprint_mode=False)
    store = StateStore(tmp_path / "state", tmp_path / "docs")
    store.ensure_dirs()
    treasury = TreasuryManager(store, settings.allowed_vendors)
    tg = TelegramController(bot_token="", chat_id="", state_store=store,
                            treasury=treasury, dry_run=True)
    orch = BoardroomOrchestrator(settings=settings, state_store=store,
                                 llm=MockLLMClient(), treasury=treasury, telegram=tg)
    sprint = orch.run_sprint()
    assert sprint is not None
    ventures = store.load_ventures()
    published = [v for v in ventures if v.status == VentureStatus.PUBLISHED]
    assert published, "scenario must actually reach publish, not stop at spec"
    for venture in ventures:
        meta = venture.metadata or {}
        assert venture.dry_run is True
        if venture.status == VentureStatus.PUBLISHED:
            assert meta.get("checkout_price_source") == "dry_run_audit"
        for url in (str(meta.get("checkout_url") or ""),
                    str(venture.published_url or "")):
            if url:
                assert "test_dry" in url or "dry-run" in url or \
                    "dry_run" in url, f"live-looking URL in dry run: {url}"
    # Zero spend: no expense entries at all in the ledger.
    expenses = [e for e in store.load_ledger()
                if e.entry_type.value == "expense"]
    assert expenses == []
    assert sum(e.amount_cents for e in expenses) == 0


def test_scenario1_corroboration_without_wtp_not_validated_demand():
    """§15.1: popular complaint, no purchasing evidence -> discovery/probe
    only; commercial-required gate refuses build, WTP not established."""
    entries = [
        {**ENTRIES[0], "quote": "Matching invoices to bank lines by hand is "
                                "annoying and takes me hours every week."},
        {**ENTRIES[1], "quote": "I hate matching invoices to bank lines by hand, "
                                "it eats my whole Friday every week."},
    ]
    items, skipped = external_evidence_items(entries)
    assert skipped == []
    record, gap = _gate(items, commercial_required=True)
    assert gap and "commercial" in gap
    assert record["commercial"]["willingness_to_pay_established"] is False


def test_scenario7_probe_no_visits_inconclusive_not_no_demand():
    """§15.7: window elapsed, visits unknown -> inconclusive, never no-demand."""
    evidence = {
        "probe": {"eligible": True, "waitlist_target": 5},
        "probe_page": {"status": "live", "path": "docs/probes/x/index.html",
                       "slug": "x", "url": "https://owner.github.io/r/probes/x/",
                       "created_at": (NOW - timedelta(days=30)).isoformat(),
                       "waitlist_target": 5},
    }
    lifecycle = evaluate_probe(evidence, now=NOW)
    assert lifecycle["state"] == "probe_inconclusive"
    assert "no-demand not proven" in lifecycle["reason"]


def test_calibration_playbook_phase_b_seeded_pairs(tmp_path):
    """Future intelligence consumes outcome records at scale (n>=5)."""
    store = StateStore(tmp_path / "state", tmp_path / "docs")
    store.ensure_dirs()
    for i in range(6):
        PredictionStore(store.state_dir).append(
            _pred(f"ven_{i}"), now=NOW)
        ActualOutcomeStore(store.state_dir).append(_outcome(f"ven_{i}"))
    predictions = PredictionStore(store.state_dir).load_all()
    outcomes = ActualOutcomeStore(store.state_dir).load_all()
    report = calibration_report(predictions, outcomes, min_samples=5)
    assert report["pairs"] == 6
    assert report["overall"]["metrics"]["revenue_cents"]["status"] == "ok"
    playbook = PlaybookManager(store)
    titles = playbook.derive_lessons_from_outcomes(predictions, outcomes, report)
    assert any("Purchases observed" in t for t in titles)
