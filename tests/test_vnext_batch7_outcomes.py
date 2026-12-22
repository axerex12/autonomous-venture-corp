"""Batch 7 (§13, §15 scenarios 13-14): immutable predictions, actual outcomes,
calibration, playbook learning, enforceable portfolio allocation.
Mock/fixture only; production paths via BoardroomOrchestrator where stated."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from avc.boardroom import BoardroomOrchestrator
from avc.config import Settings
from avc.contracts import FunnelEvent, FunnelStage
from avc.intelligence.predictions import (
    ActualOutcomeRecord,
    ActualOutcomeStore,
    PredictionImmutabilityError,
    PredictionRecord,
    PredictionStore,
    calibration_report,
    derive_actual_outcome,
    prediction_from_gate,
)
from avc.llm import MockLLMClient
from avc.models import (
    BoardroomDecision,
    CompanyPlaybook,
    GPUJob,
    GPUJobStatus,
    HumanRequestStatus,
    LedgerEntry,
    LedgerEntryType,
    OpportunityRecord,
    PlaybookLesson,
    SprintMeeting,
    VenturePhase,
    VentureRecord,
    VentureStatus,
    VentureType,
)
from avc.playbook import PlaybookManager, is_principle_lesson
from avc.portfolio import AllocationPolicy, evaluate_allocation
from avc.state import StateStore
from avc.telegram_bot import TelegramController
from avc.treasury import TreasuryManager

NOW = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)


def _orch(tmp_path: Path, llm=None, **settings_kw):
    settings = Settings(root_dir=tmp_path, dry_run=True,
                        github_repo_slug="owner/repo", **settings_kw)
    store = StateStore(tmp_path / "state", tmp_path / "docs")
    store.ensure_dirs()
    treasury = TreasuryManager(store, settings.allowed_vendors)
    tg = TelegramController(bot_token="", chat_id="", state_store=store,
                            treasury=treasury, dry_run=True)
    orch = BoardroomOrchestrator(settings=settings, state_store=store,
                                 llm=llm or MockLLMClient(), treasury=treasury,
                                 telegram=tg)
    return orch, store


def _pred(venture_id="ven_1", **kw) -> PredictionRecord:
    base = dict(
        venture_id=venture_id, title="Kit", venture_type="digital_product",
        allocation_bucket="exploit", expected_segment="freelancers",
        expected_channel="hacker_news", evidence_level="existing_spend",
        evidence_basis=["evidence_level:existing_spend"],
        uncertainty="medium", predicted_viability=0.3,
        expected_traffic_30d_low=50, expected_traffic_30d_high=150,
        expected_qualified_leads_30d_low=1, expected_qualified_leads_30d_high=9,
        expected_conversion_rate_low=0.01, expected_conversion_rate_high=0.03,
        expected_price_cents=1900,
        expected_revenue_cents_30d_low=950, expected_revenue_cents_30d_high=8550,
        expected_cost_cents=0, expected_build_hours=6.0,
        expected_time_to_revenue_days_low=7, expected_time_to_revenue_days_high=45,
        created_at=NOW)
    base.update(kw)
    return PredictionRecord(**base)


def _outcome(venture_id="ven_1", **kw) -> ActualOutcomeRecord:
    base = dict(venture_id=venture_id, venture_type="digital_product",
                channel="hacker_news", evidence_level="existing_spend",
                traffic=100, qualified_leads=5, checkout_starts=4, purchases=2,
                refunds_count=0, refunds_cents=0, revenue_cents=3800,
                costs_cents=0, build_hours=8.0, is_simulated=False,
                observed_at=NOW + timedelta(days=30))
    base.update(kw)
    return ActualOutcomeRecord(**base)


# --- prediction immutability -------------------------------------------------
def test_prediction_append_only_idempotent_and_mutation_rejected(tmp_path):
    store = PredictionStore(tmp_path)
    stored = store.append(_pred(), now=NOW)
    assert stored.prediction_id.startswith("pred-") and stored.content_hash
    assert stored.recorded_at == NOW
    # identical re-record is idempotent
    assert store.append(_pred(), now=NOW).prediction_id == stored.prediction_id
    # a different prediction for the same venture (rewriting after outcomes) is rejected
    with pytest.raises(PredictionImmutabilityError):
        store.append(_pred(expected_revenue_cents_30d_high=999999), now=NOW)
    # tampering with the file is detected by hash on load
    raw = json.loads(store.path.read_text())
    raw[0]["expected_price_cents"] = 1
    store.path.write_text(json.dumps(raw))
    with pytest.raises(PredictionImmutabilityError):
        store.load_all()
    records, errors = store.load_all_with_errors()
    assert records == [] and errors


def test_prediction_recorded_at_tamper_breaks_hash(tmp_path):
    store = PredictionStore(tmp_path)
    stored = store.append(_pred(), now=NOW)
    # identical re-record at a later stamp still returns the original
    later = store.append(_pred(), now=NOW + timedelta(hours=1))
    assert later.prediction_id == stored.prediction_id
    assert later.recorded_at == NOW
    # backdating recorded_at in the file is detected (stamp is in the hash)
    raw = json.loads(store.path.read_text())
    raw[0]["recorded_at"] = (NOW - timedelta(days=7)).isoformat()
    store.path.write_text(json.dumps(raw))
    records, errors = store.load_all_with_errors()
    assert records == [] and errors


def test_prediction_backdating_rejected(tmp_path):
    store = PredictionStore(tmp_path)
    with pytest.raises(PredictionImmutabilityError, match="backdated"):
        store.append(_pred(created_at=NOW - timedelta(days=30)), now=NOW)
    with pytest.raises(PredictionImmutabilityError, match="future"):
        store.append(_pred(created_at=NOW + timedelta(days=1)), now=NOW)


def test_prediction_from_gate_records_basis_uncertainty_ranges():
    pred = prediction_from_gate(
        venture_id="ven_x", title="Kit", venture_type="digital_product",
        price_cents=1900,
        evidence={"commercial": {"highest_level": "existing_spend"},
                  "verified": {"pain_quotes": [
                      {"source": "hacker_news", "author": "a"},
                      {"source": "github", "author": "b"}]}},
        segment="freelancers", allocation_bucket="exploit", now=NOW)
    assert pred.expected_segment == "freelancers"
    assert pred.expected_channel  # derived from quote sources, labelled in basis
    assert "distinct_authors:2" in pred.evidence_basis
    assert pred.uncertainty in ("medium", "high")
    assert pred.expected_traffic_30d_low < pred.expected_traffic_30d_high
    assert pred.expected_revenue_cents_30d_high > 0


# --- actual outcomes: unknown != 0, simulated excluded ------------------------
def test_derive_outcome_unknown_is_none_not_zero():
    venture = VentureRecord(
        venture_id="ven_1", title="Kit", venture_type=VentureType.DIGITAL_PRODUCT,
        status=VentureStatus.PUBLISHED, phase=VenturePhase.POST_LAUNCH,
        price_cents=1900, dry_run=False)
    actual = derive_actual_outcome(venture, dry_run=False, now=NOW)
    assert actual.traffic is None and actual.purchases is None
    assert actual.revenue_cents is None and actual.costs_cents is None
    assert actual.qualified_leads is None and actual.checkout_starts is None
    assert actual.net_revenue_cents is None


def test_derive_outcome_from_funnel_and_ledger_simulated_excluded():
    venture = VentureRecord(
        venture_id="ven_1", title="Kit", venture_type=VentureType.DIGITAL_PRODUCT,
        status=VentureStatus.PUBLISHED, phase=VenturePhase.POST_LAUNCH,
        price_cents=1900, dry_run=False,
        metadata={"traction": {"class": "revenue", "visits_30d": 999}})
    events = [
        FunnelEvent(venture_id="ven_1", stage=FunnelStage.PAGE_VIEW,
                    channel="hacker_news", visitor_hash="v1"),
        FunnelEvent(venture_id="ven_1", stage=FunnelStage.PAGE_VIEW,
                    channel="hacker_news", visitor_hash="v2"),
        FunnelEvent(venture_id="ven_1", stage=FunnelStage.SIGNUP_OR_LEAD,
                    channel="hacker_news", visitor_hash="v1"),
        FunnelEvent(venture_id="ven_1", stage=FunnelStage.PURCHASE,
                    channel="hacker_news", visitor_hash="v1", amount_cents=1900),
        FunnelEvent(venture_id="ven_1", stage=FunnelStage.PURCHASE,
                    visitor_hash="sim", amount_cents=1900, is_simulated=True),
        FunnelEvent(venture_id="ven_other", stage=FunnelStage.PURCHASE,
                    amount_cents=1900),
    ]
    ledger = [LedgerEntry(entry_id="e1", entry_type=LedgerEntryType.REVENUE,
                          amount_cents=1900, vendor="polar", venture_id="ven_1",
                          description="sale"),
              LedgerEntry(entry_id="e2", entry_type=LedgerEntryType.EXPENSE,
                          amount_cents=500, vendor="x", venture_id="ven_1",
                          description="cost", simulated=True)]
    actual = derive_actual_outcome(venture, funnel_events=events, ledger=ledger,
                                   dry_run=False, now=NOW)
    assert actual.traffic == 2 and actual.qualified_leads == 1
    assert actual.purchases == 1 and actual.revenue_cents == 1900
    assert actual.costs_cents == 0  # ledger exists; simulated expense excluded
    # no checkout/refund capture -> unknown, never measured zero
    assert actual.checkout_starts is None and actual.refunds_count is None
    assert actual.failure_stage == "none"
    assert actual.is_simulated is False


def test_explicit_outcome_api_and_append_history(tmp_path):
    store = ActualOutcomeStore(tmp_path)
    first = store.record_actual_outcome(
        "ven_1", traffic=10, purchases=None, is_simulated=False, observed_at=NOW)
    assert first.purchases is None  # unknown preserved through the API
    again = store.append(first.model_copy(update={"outcome_id": ""}), now=NOW)
    assert again.outcome_id == first.outcome_id  # identical snapshot deduped
    store.record_actual_outcome("ven_1", traffic=20, purchases=1,
                                is_simulated=False,
                                observed_at=NOW + timedelta(days=1))
    assert len(store.load_all()) == 2
    assert store.latest_by_venture()["ven_1"].traffic == 20


# --- §15 scenario 13 + calibration -------------------------------------------
def test_scenario13_outcome_without_prediction_never_trains(tmp_path):
    # Production path: boardroom outcome snapshot + calibration report.
    orch, store = _orch(tmp_path)
    store.upsert_venture(VentureRecord(
        venture_id="ven_legacy", title="Legacy Kit",
        venture_type=VentureType.DIGITAL_PRODUCT, status=VentureStatus.PUBLISHED,
        phase=VenturePhase.POST_LAUNCH, price_cents=1900, dry_run=False,
        revenue_cents=3800))
    orch.settings.dry_run = False
    orch._record_venture_outcomes_snapshot()
    outcomes = ActualOutcomeStore(store.state_dir).load_all()
    assert outcomes and outcomes[0].venture_id == "ven_legacy"
    report = orch._calibration_report()
    assert report["pairs"] == 0
    assert report["excluded"].get("no_stored_prediction") == 1
    # legacy intelligence record carries no reconstructed prediction either
    from avc.intelligence.outcomes import OutcomeStore
    legacy = OutcomeStore(store.state_dir).load_all()[0]
    assert legacy.predicted_viability_score is None
    assert legacy.predicted_revenue_cents is None


def test_calibration_pairs_groups_and_small_sample_labelling(tmp_path):
    preds, outs = [], []
    for i in range(3):
        p = PredictionStore(tmp_path / f"s{i}").append(
            _pred(f"ven_{i}"), now=NOW)
        preds.append(p)
        outs.append(_outcome(f"ven_{i}", prediction_id=p.prediction_id))
    outs.append(_outcome("ven_nopred"))                       # scenario 13
    outs.append(_outcome("ven_0", is_simulated=True,
                         observed_at=NOW + timedelta(days=31)))  # simulated latest
    report = calibration_report(preds, outs, min_samples=5)
    # ven_0's latest is simulated -> excluded; ven_1/ven_2 pair up
    assert report["pairs"] == 2
    assert report["excluded"] == {"no_stored_prediction": 1, "simulated": 1}
    conv = report["overall"]["metrics"]["conversion_rate"]
    assert conv["n"] == 2 and conv["status"] == "insufficient_data"
    assert "mean_actual" not in conv  # no false precision on small samples
    assert report["by_venture_type"]["digital_product"]["ventures"] == 2
    assert report["by_channel"]["hacker_news"]["ventures"] == 2
    assert report["by_evidence_level"]["existing_spend"]["ventures"] == 2
    # enough samples -> calibrated means appear
    for i in range(3, 8):
        p = PredictionStore(tmp_path / f"s{i}").append(_pred(f"ven_{i}"), now=NOW)
        preds.append(p)
        outs.append(_outcome(f"ven_{i}"))
    report = calibration_report(preds, outs, min_samples=5)
    conv = report["overall"]["metrics"]["conversion_rate"]
    assert conv["status"] == "ok" and conv["mean_actual"] == pytest.approx(0.02)


def test_calibration_prediction_after_outcome_excluded(tmp_path):
    pred = PredictionStore(tmp_path).append(
        _pred(created_at=NOW + timedelta(days=40)), now=NOW + timedelta(days=40))
    report = calibration_report([pred], [_outcome()], min_samples=1)
    assert report["pairs"] == 0
    assert report["excluded"] == {"prediction_after_outcome": 1}


def test_calibration_unknown_actual_not_counted_as_zero(tmp_path):
    pred = PredictionStore(tmp_path).append(_pred(), now=NOW)
    report = calibration_report(
        [pred], [_outcome(traffic=None, purchases=None, revenue_cents=None)],
        min_samples=1)
    assert report["pairs"] == 1
    assert report["overall"]["metrics"]["traffic"]["n"] == 0
    assert report["overall"]["metrics"]["revenue_cents"]["status"] == "insufficient_data"


# --- playbook learning ---------------------------------------------------------
def _seed_principle(store: StateStore) -> PlaybookManager:
    pb = CompanyPlaybook(
        winning_patterns=["demand evidence + competition gap + distribution "
                          "channel predicts profit chance"],
        lessons=[PlaybookLesson(
            lesson_id="les_research_ranking_20261216", category="deep_think",
            title="Ranking by chance of profit (weekly researcher principle)",
            lesson=("Rank on demand evidence + a competition gap + a "
                    "distribution channel first."),
            tags=["research", "ranking"],
            created_at=NOW - timedelta(days=365))])
    store.save_playbook(pb)
    return PlaybookManager(store)


def test_principle_never_decays_retires_or_trims(tmp_path):
    store = StateStore(tmp_path / "state", tmp_path / "docs")
    store.ensure_dirs()
    mgr = _seed_principle(store)
    mgr.contradict_lesson(
        "Ranking by chance of profit (weekly researcher principle)",
        evidence_ref="out-x")
    pb = mgr.apply_lesson_decay(now=NOW + timedelta(days=365), stale_days=30)
    principle = [l for l in pb.lessons if is_principle_lesson(l)]
    assert principle and principle[0].status == "active" and principle[0].protected
    # flood lessons past the cap; principle survives trimming + leads prompt
    for i in range(50):
        mgr.record_outcome_lesson(
            title=f"Lesson {i}", lesson="observed thing",
            evidence_refs=[f"out-{i}"], origin="observed")
    pb = mgr.load()
    assert any(is_principle_lesson(l) for l in pb.lessons)
    assert any("competition gap" in w for w in pb.winning_patterns)
    text = mgr.format_for_prompt()
    assert "principle" in text and "competition gap" in text


def test_lesson_decay_stale_and_contradiction_retirement(tmp_path):
    store = StateStore(tmp_path / "state", tmp_path / "docs")
    store.ensure_dirs()
    mgr = PlaybookManager(store)
    mgr.record_outcome_lesson(title="Old lesson", lesson="x",
                              evidence_refs=["out-1"], origin="observed")
    pb = mgr.load()
    pb.lessons[0].last_supported_at = NOW - timedelta(days=200)
    pb.lessons[0].created_at = NOW - timedelta(days=200)
    store.save_playbook(pb)
    pb = mgr.apply_lesson_decay(now=NOW, stale_days=90)
    assert pb.lessons[0].status == "stale"
    assert "Old lesson" not in mgr.format_for_prompt()
    # contradiction at/above support retires
    mgr.record_outcome_lesson(title="Wrong lesson", lesson="y",
                              evidence_refs=["out-2"], origin="observed")
    pb = mgr.contradict_lesson("Wrong lesson", evidence_ref="out-3")
    wrong = [l for l in pb.lessons if l.title == "Wrong lesson"][0]
    assert wrong.status == "retired"
    assert "Wrong lesson" not in mgr.format_for_prompt()
    # observed lessons without evidence refs are refused
    with pytest.raises(ValueError):
        mgr.record_outcome_lesson(title="No refs", lesson="z",
                                  evidence_refs=[], origin="observed")


def test_derive_lessons_from_outcomes_with_refs(tmp_path):
    store = StateStore(tmp_path / "state", tmp_path / "docs")
    store.ensure_dirs()
    mgr = _seed_principle(store)
    preds = [PredictionStore(tmp_path / f"p{i}").append(_pred(f"ven_{i}"), now=NOW)
             for i in range(3)]
    outs = [_outcome(f"ven_{i}", outcome_id=f"out-{i}") for i in range(3)]
    titles = mgr.derive_lessons_from_outcomes(preds, outs)
    assert any("Purchases observed" in t for t in titles)
    lessons = [l for l in mgr.load().lessons if l.category == "outcome"]
    assert lessons and all(l.evidence_refs for l in lessons)
    assert all(l.origin == "observed" for l in lessons)
    # simulated outcomes teach nothing
    titles = mgr.derive_lessons_from_outcomes(
        preds, [_outcome(f"ven_{i}", is_simulated=True) for i in range(3)])
    assert titles == []


# --- portfolio allocation ------------------------------------------------------
def _venture(vid, vtype, bucket=None, channel=None, status=VentureStatus.PUBLISHED):
    meta = {}
    if bucket:
        meta["allocation_bucket"] = bucket
    if channel:
        # explicit distribution channel only; prediction.expected_channel is
        # a scraper/evidence source and must not hard-cap (see regression file)
        meta["distribution_channel"] = channel
    return VentureRecord(venture_id=vid, title=vid, venture_type=vtype,
                         status=status, phase=VenturePhase.POST_LAUNCH,
                         metadata=meta)


def test_allocation_caps_diversity_budget_time_builds():
    policy = AllocationPolicy()
    wild = [_venture(f"ven_w{i}", VentureType.WILDCARD_EXPERIMENT, "wildcard")
            for i in range(3)]
    core = [_venture(f"ven_c{i}", VentureType.DIGITAL_PRODUCT, "exploit")
            for i in range(7)]
    blocked = evaluate_allocation(
        venture_type="wildcard_experiment", ventures=wild + core, policy=policy)
    assert not blocked.allowed and "wildcard share" in blocked.reasons[0]
    # exploit remains open (a different venture type: digital_product itself
    # is at the type-diversity cap in this window)
    allowed = evaluate_allocation(
        venture_type="micro_saas", evidence_level="existing_spend",
        ventures=wild + core, policy=policy)
    assert allowed.allowed and allowed.bucket == "exploit"
    assert not evaluate_allocation(
        venture_type="digital_product", evidence_level="existing_spend",
        ventures=wild + core, policy=policy).allowed
    # young portfolio is not starved by share caps
    assert evaluate_allocation(venture_type="wildcard_experiment",
                               ventures=wild[:1], policy=policy).allowed
    # budget / time caps (known values only)
    capped = AllocationPolicy(max_venture_budget_cents=1000, max_build_hours=10)
    assert not evaluate_allocation(
        venture_type="digital_product", evidence_level="existing_spend",
        expected_cost_cents=5000, policy=capped).allowed
    assert not evaluate_allocation(
        venture_type="digital_product", evidence_level="existing_spend",
        expected_build_hours=99, policy=capped).allowed
    assert evaluate_allocation(
        venture_type="digital_product", evidence_level="existing_spend",
        expected_cost_cents=None, policy=capped).allowed  # unknown != over cap
    # concurrent build cap
    building = [_venture(f"ven_b{i}", VentureType.DIGITAL_PRODUCT, "exploit",
                         status=VentureStatus.BUILDING) for i in range(3)]
    assert not evaluate_allocation(
        venture_type="micro_saas", evidence_level="existing_spend",
        ventures=building, policy=policy).allowed
    # channel diversity cap
    same_channel = [_venture(f"ven_h{i}", VentureType.DIGITAL_PRODUCT, "exploit",
                             channel="hacker_news") for i in range(3)]
    same_channel += [_venture(f"ven_o{i}", VentureType.ECOSYSTEM_PACK, "exploit",
                              channel="github") for i in range(2)]
    decision = evaluate_allocation(
        venture_type="micro_saas", evidence_level="existing_spend",
        channel="hacker_news", ventures=same_channel, policy=policy)
    assert not decision.allowed
    assert any("channel diversity" in r for r in decision.reasons)
    # owner can disable / retune via policy (config-backed)
    assert evaluate_allocation(
        venture_type="wildcard_experiment", ventures=wild + core,
        policy=AllocationPolicy(enabled=False)).allowed


def test_scenario14_allocation_changes_production_decision(tmp_path):
    """Wildcard launch that breaches the cap is parked by the production
    launch path (not merely discouraged in a prompt); exploit stays open."""
    orch, store = _orch(tmp_path, llm=MockLLMClient(
        preferred_venture_type="wildcard_experiment"))
    for i in range(3):
        store.upsert_venture(_venture(
            f"ven_w{i}", VentureType.WILDCARD_EXPERIMENT, "wildcard"))
    for i in range(7):
        store.upsert_venture(_venture(
            f"ven_c{i}", VentureType.DIGITAL_PRODUCT, "exploit"))
    sprint = orch.run_sprint()
    assert "portfolio allocation blocked launch" in sprint.outcome_summary
    assert len(store.load_ventures()) == 10  # no new venture created
    opps = store.load_opportunities()
    assert opps and "portfolio allocation" in opps[-1].postponements[-1]["reason"]
    # no prediction was recorded for the blocked launch
    assert PredictionStore(store.state_dir).load_all() == []


def test_launch_records_prediction_before_venture(tmp_path):
    orch, store = _orch(tmp_path)
    sprint = orch.run_sprint()
    assert sprint.status == "completed"
    ventures = store.load_ventures()
    assert len(ventures) == 1
    venture = ventures[0]
    assert venture.metadata["prediction_status"] == "recorded"
    assert venture.metadata["allocation_bucket"] in ("exploit", "explore", "wildcard")
    stored = PredictionStore(store.state_dir).for_venture(venture.venture_id)
    assert stored is not None
    assert stored.recorded_at <= venture.created_at + timedelta(minutes=5)
    assert stored.expected_segment or stored.expected_channel
    assert stored.evidence_basis and stored.uncertainty
    assert stored.is_simulated is True  # dry-run: recorded, never trained on
    # outcome snapshot exists and is simulated, so calibration stays empty
    assert ActualOutcomeStore(store.state_dir).load_all()
    assert orch._calibration_report()["pairs"] == 0


def test_prediction_missing_parks_new_venture_but_legacy_proceeds(tmp_path):
    orch, store = _orch(tmp_path)
    legacy = _venture("ven_legacy", VentureType.DIGITAL_PRODUCT,
                      status=VentureStatus.BUILDING)
    assert orch._prediction_gap(legacy) == ""
    assert legacy.metadata["prediction_status"] == "legacy_no_prediction"
    new = _venture("ven_new", VentureType.DIGITAL_PRODUCT,
                   status=VentureStatus.BUILDING)
    new.metadata["prediction_required"] = True
    assert "no stored pre-build prediction" in orch._prediction_gap(new)
    # production advance path refuses the new venture, visibly
    store.upsert_venture(new)
    out = orch._execute_decision(
        BoardroomDecision(action="advance_venture", target_venture_id="ven_new"),
        SprintMeeting(sprint_id="s1"))
    assert "Refused to advance" in out


def test_probe_cap_parks_additional_probing(tmp_path):
    orch, store = _orch(tmp_path, portfolio_max_probing=1)
    store.upsert_opportunity(OpportunityRecord(
        opportunity_id="opp_existing", title="Existing probe",
        venture_type=VentureType.DIGITAL_PRODUCT, status="probing",
        evidence={"probe_page": {"status": "live"}}))
    opp = orch._queue_opportunity(
        "Another probe idea", VentureType.DIGITAL_PRODUCT, "thesis", "gap",
        {"commercial": {"highest_level": "problem"}},
        SprintMeeting(sprint_id="s1"),
        probe={"eligible": True, "waitlist_target": 5})
    assert opp.status == "postponed"
    assert opp.postponements[-1]["reason"] == "gap (and all waitlist-page slots are taken)"
    assert len(opp.postponements) == 1  # one queueing = one postponement


def test_purchase_event_alone_does_not_prove_zero_traffic():
    venture = VentureRecord(
        venture_id="ven_1", title="Kit", venture_type=VentureType.DIGITAL_PRODUCT,
        status=VentureStatus.PUBLISHED, phase=VenturePhase.POST_LAUNCH,
        price_cents=1900, dry_run=False)
    actual = derive_actual_outcome(
        venture, dry_run=False, now=NOW,
        funnel_events=[FunnelEvent(
            venture_id="ven_1", stage=FunnelStage.PURCHASE, amount_cents=1900,
            source="revenue_sync:ord_1")])
    assert actual.purchases == 1 and actual.revenue_cents == 1900
    assert actual.traffic is None and actual.qualified_leads is None
    assert actual.refunds_count is None and actual.net_revenue_cents is None


# --- Batch 7 blockers 1-2: prediction parking / derive_actual_outcome -------
def _published(metadata=None):
    return VentureRecord(
        venture_id="ven_1", title="Kit", venture_type=VentureType.DIGITAL_PRODUCT,
        status=VentureStatus.PUBLISHED, phase=VenturePhase.POST_LAUNCH,
        price_cents=1900, dry_run=False, metadata=metadata or {})


def test_derive_traction_fallback_whenever_traffic_or_checkout_unknown():
    venture = _published({"traction": {"visits_30d": 999,
                                        "checkout_clicks_30d": 7}})
    # a captured PURCHASE does not suppress the traction fallback
    actual = derive_actual_outcome(
        venture, dry_run=False, now=NOW,
        funnel_events=[FunnelEvent(venture_id="ven_1", stage=FunnelStage.PURCHASE,
                                   amount_cents=1900)])
    assert actual.traffic == 999 and actual.checkout_starts == 7
    assert actual.purchases == 1 and actual.revenue_cents == 1900
    # captured funnel stages win; traction only fills the unknown one
    actual = derive_actual_outcome(
        venture, dry_run=False, now=NOW,
        funnel_events=[FunnelEvent(venture_id="ven_1", stage=FunnelStage.PAGE_VIEW),
                       FunnelEvent(venture_id="ven_1", stage=FunnelStage.PAGE_VIEW)])
    assert actual.traffic == 2 and actual.checkout_starts == 7
    actual = derive_actual_outcome(
        venture, dry_run=False, now=NOW,
        funnel_events=[FunnelEvent(venture_id="ven_1",
                                   stage=FunnelStage.CHECKOUT_STARTED)])
    assert actual.traffic == 999 and actual.checkout_starts == 1


def test_derive_page_view_and_qualified_visit_are_independent():
    qualified = [FunnelEvent(venture_id="ven_1", stage=FunnelStage.QUALIFIED_VISIT)
                 for _ in range(5)]
    views = [FunnelEvent(venture_id="ven_1", stage=FunnelStage.PAGE_VIEW)
             for _ in range(3)]
    # qualified-only: traffic is not fabricated 0, and never below qualified
    actual = derive_actual_outcome(_published(), dry_run=False, now=NOW,
                                   funnel_events=qualified)
    assert actual.qualified_visits == 5 and actual.traffic == 5
    # page-view-only: qualified stays unknown, not measured 0
    actual = derive_actual_outcome(_published(), dry_run=False, now=NOW,
                                   funnel_events=views)
    assert actual.traffic == 3 and actual.qualified_visits is None
    # inconsistent capture (qualified > views / traction) floors traffic
    actual = derive_actual_outcome(_published(), dry_run=False, now=NOW,
                                   funnel_events=views[:2] + qualified)
    assert actual.traffic == 5 and actual.qualified_visits == 5
    actual = derive_actual_outcome(
        _published({"traction": {"visits_30d": 3}}), dry_run=False, now=NOW,
        funnel_events=qualified)
    assert actual.traffic == 5 and actual.qualified_visits == 5


def test_derive_expense_only_ledger_keeps_revenue_and_purchases_unknown():
    expense = [LedgerEntry(entry_id="e1", entry_type=LedgerEntryType.EXPENSE,
                           amount_cents=500, vendor="x", venture_id="ven_1",
                           description="cost")]
    # funnel revenue/purchases survive an expense-only ledger
    actual = derive_actual_outcome(
        _published(), dry_run=False, now=NOW, ledger=expense,
        funnel_events=[FunnelEvent(venture_id="ven_1", stage=FunnelStage.PURCHASE,
                                   amount_cents=1900)])
    assert actual.revenue_cents == 1900 and actual.purchases == 1
    assert actual.costs_cents == 500
    # alone it proves costs only: revenue/purchases stay unknown, never 0
    actual = derive_actual_outcome(_published(), dry_run=False, now=NOW,
                                   ledger=expense)
    assert actual.revenue_cents is None and actual.purchases is None
    assert actual.costs_cents == 500


def test_derive_bool_is_not_a_count_or_measure():
    venture = _published({"traction": {"visits_30d": True,
                                        "checkout_clicks_30d": True},
                          "build_hours": True,
                          "support": {"tickets": True, "hours": True}})
    actual = derive_actual_outcome(venture, dry_run=False, now=NOW)
    assert actual.traffic is None and actual.checkout_starts is None
    assert actual.build_hours is None
    assert actual.support_tickets is None and actual.support_hours is None


def _missing_prediction_venture(vid, vtype=VentureType.DIGITAL_PRODUCT,
                                status=VentureStatus.BUILDING,
                                phase=VenturePhase.BUILD_CORE):
    venture = _venture(vid, vtype, status=status)
    venture.phase = phase
    venture.metadata["prediction_required"] = True
    return venture


def _prediction_requests(store):
    return [r for r in store.load_human_requests()
            if r.dedupe_key.startswith("prediction_blocked:")]


def test_prediction_gap_parks_requests_and_finder_unparks_without_starvation(tmp_path):
    orch, store = _orch(tmp_path)
    orch._approval_gap = lambda v: ""  # isolate prediction parking from demand gate
    blocked = _missing_prediction_venture("ven_blocked")
    legacy = _venture("ven_legacy2", VentureType.DIGITAL_PRODUCT,
                      status=VentureStatus.BUILDING)
    legacy.phase = VenturePhase.BUILD_CORE
    store.upsert_venture(blocked)
    store.upsert_venture(legacy)
    # finder parks + skips the blocked venture, next venture is selectable
    assert orch._find_in_progress_venture().venture_id == "ven_legacy2"
    parked = {v.venture_id: v for v in store.load_ventures()}["ven_blocked"]
    assert parked.status == VentureStatus.AWAITING_HUMAN
    assert parked.metadata["prediction_blocked_paused"] is True
    assert parked.metadata["prediction_blocked_prev_status"] == "building"
    assert parked.metadata["prediction_status"] == "missing_parked"
    requests = _prediction_requests(store)
    assert len(requests) == 1 and requests[0].status == HumanRequestStatus.OPEN
    assert requests[0].venture_id == "ven_blocked"
    # repeat passes neither re-select it nor duplicate the owner request
    assert orch._find_in_progress_venture().venture_id == "ven_legacy2"
    assert len(_prediction_requests(store)) == 1
    # owner decline: stays parked, never re-asked
    requests[0].status = HumanRequestStatus.DECLINED
    store.save_human_requests(requests)
    assert orch._find_in_progress_venture().venture_id == "ven_legacy2"
    assert len(_prediction_requests(store)) == 1
    # restoring the stored prediction un-parks in the finder, same pass
    PredictionStore(store.state_dir).append(_pred("ven_blocked"), now=NOW)
    found = orch._find_in_progress_venture()
    assert found.venture_id == "ven_blocked"
    assert found.status == VentureStatus.BUILDING
    assert "prediction_blocked_paused" not in found.metadata
    assert found.metadata["prediction_status"] == "recorded"


def test_prediction_parking_in_resumable_ready_human_and_gpu_finders(tmp_path):
    orch, store = _orch(tmp_path)
    orch._approval_gap = lambda v: ""
    orch._qa_approval_gap = lambda v: ""
    single = _missing_prediction_venture(
        "ven_single", VentureType.MICRO_SAAS, phase=VenturePhase.POST_LAUNCH)
    human = _missing_prediction_venture(
        "ven_human", VentureType.DIGITAL_PRODUCT,
        status=VentureStatus.AWAITING_HUMAN, phase=VenturePhase.POST_LAUNCH)
    gpu = _missing_prediction_venture(
        "ven_gpu", VentureType.SHORT_VIDEO,
        status=VentureStatus.AWAITING_GPU, phase=VenturePhase.POST_LAUNCH)
    gpu.gpu_job_id = "job_1"
    for venture in (single, human, gpu):
        store.upsert_venture(venture)
    store.upsert_gpu_job(GPUJob(job_id="job_1", venture_id="ven_gpu",
                                status=GPUJobStatus.COMPLETED,
                                spec_path="spec.json"))
    assert orch._find_resumable_single_shot_venture() is None
    assert orch._find_ready_human_venture() is None
    assert orch._find_ready_gpu_venture() is None
    parked = {v.venture_id: v for v in store.load_ventures()}
    assert all(v.status == VentureStatus.AWAITING_HUMAN
               and v.metadata["prediction_blocked_paused"]
               for v in parked.values())
    assert parked["ven_single"].metadata["prediction_blocked_prev_status"] == "building"
    assert parked["ven_human"].metadata["prediction_blocked_prev_status"] == "awaiting_human"
    assert parked["ven_gpu"].metadata["prediction_blocked_prev_status"] == "awaiting_gpu"
    assert len(_prediction_requests(store)) == 3
    # restore all: each finder un-parks back to its own selectable status
    for vid in ("ven_single", "ven_human", "ven_gpu"):
        PredictionStore(store.state_dir).append(_pred(vid), now=NOW)
    assert orch._find_resumable_single_shot_venture().venture_id == "ven_single"
    assert orch._find_ready_human_venture().venture_id == "ven_human"
    assert orch._find_ready_gpu_venture().venture_id == "ven_gpu"
    restored = {v.venture_id: v for v in store.load_ventures()}
    assert restored["ven_single"].status == VentureStatus.BUILDING
    assert restored["ven_human"].status == VentureStatus.AWAITING_HUMAN
    assert restored["ven_gpu"].status == VentureStatus.AWAITING_GPU
    assert all(r.status == HumanRequestStatus.RESOLVED
               for r in _prediction_requests(store))


def test_prediction_gap_enforced_on_resume_single_shot_and_publish(tmp_path):
    orch, store = _orch(tmp_path)

    class _ExplodingPlugin:
        def build(self, venture, **kw):
            raise AssertionError("build must not run without a prediction")

        def publish(self, venture):
            raise AssertionError("publish must not run without a prediction")

    venture = _missing_prediction_venture(
        "ven_single", VentureType.MICRO_SAAS, phase=VenturePhase.POST_LAUNCH)
    store.upsert_venture(venture)
    out = orch._resume_single_shot_venture(
        _ExplodingPlugin(), venture, SprintMeeting(sprint_id="s1"), "")
    assert out.startswith("Refused to resume") and "parked" in out
    assert store.load_ventures()[0].status == VentureStatus.AWAITING_HUMAN
    assert len(_prediction_requests(store)) == 1

    venture2 = _missing_prediction_venture(
        "ven_pub", VentureType.DIGITAL_PRODUCT,
        status=VentureStatus.QA_REVIEW, phase=VenturePhase.POST_LAUNCH)
    store.upsert_venture(venture2)
    out = orch._publish_or_request_secrets(_ExplodingPlugin(), venture2)
    assert out.startswith("Refused to publish") and "parked" in out
    parked = {v.venture_id: v for v in store.load_ventures()}["ven_pub"]
    assert parked.status == VentureStatus.AWAITING_HUMAN
    assert parked.metadata["prediction_blocked_prev_status"] == "qa_review"
    assert len(_prediction_requests(store)) == 2


def test_prediction_required_non_bool_fails_closed(tmp_path):
    orch, store = _orch(tmp_path)
    for vid, flag in (("ven_zero", 0), ("ven_str", "false")):
        venture = _venture(vid, VentureType.DIGITAL_PRODUCT,
                           status=VentureStatus.BUILDING)
        venture.metadata["prediction_required"] = flag
        store.upsert_venture(venture)
        assert "no stored pre-build prediction" in orch._prediction_gap(venture)
        assert venture.status == VentureStatus.AWAITING_HUMAN
    legacy = _venture("ven_off", VentureType.DIGITAL_PRODUCT,
                      status=VentureStatus.BUILDING)
    legacy.metadata["prediction_required"] = False
    assert orch._prediction_gap(legacy) == ""
    assert legacy.status == VentureStatus.BUILDING
