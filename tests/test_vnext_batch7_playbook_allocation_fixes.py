"""Batch 7 blockers 3-4 regressions: playbook exact-id idempotent support,
lesson/origin refresh, prediction_after_outcome exclusion, production
contradiction wiring; allocation explicit-distribution channel only, probing
cap never blocks builds, queue probe cap gated on enabled, no duplicate
postponement. Plus cheap fixes: trim slice, integrity errors surfaced."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from avc.boardroom import BoardroomOrchestrator
from avc.config import Settings
from avc.intelligence.predictions import (
    ActualOutcomeRecord,
    PredictionRecord,
    PredictionStore,
)
from avc.llm import MockLLMClient
from avc.models import (
    CompanyPlaybook,
    OpportunityRecord,
    PlaybookLesson,
    SprintMeeting,
    VenturePhase,
    VentureRecord,
    VentureStatus,
    VentureType,
)
from avc.playbook import PlaybookManager
from avc.portfolio import AllocationPolicy, channel_of_venture, evaluate_allocation
from avc.state import StateStore
from avc.telegram_bot import TelegramController
from avc.treasury import TreasuryManager

NOW = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)


def _mgr(tmp_path: Path) -> PlaybookManager:
    store = StateStore(tmp_path / "state", tmp_path / "docs")
    store.ensure_dirs()
    return PlaybookManager(store)


def _orch(tmp_path: Path, **settings_kw):
    settings = Settings(root_dir=tmp_path, dry_run=True,
                        github_repo_slug="owner/repo", **settings_kw)
    store = StateStore(tmp_path / "state", tmp_path / "docs")
    store.ensure_dirs()
    treasury = TreasuryManager(store, settings.allowed_vendors)
    tg = TelegramController(bot_token="", chat_id="", state_store=store,
                            treasury=treasury, dry_run=True)
    orch = BoardroomOrchestrator(settings=settings, state_store=store,
                                 llm=MockLLMClient(), treasury=treasury,
                                 telegram=tg)
    return orch, store


def _lesson(mgr: PlaybookManager, title: str) -> PlaybookLesson:
    return [les for les in mgr.load().lessons if les.title == title][0]


def _pred(venture_id: str, **kw) -> PredictionRecord:
    base = dict(
        venture_id=venture_id, prediction_id=f"pred-{venture_id}",
        venture_type="digital_product", expected_channel="hacker_news",
        evidence_level="existing_spend", is_simulated=False,
        created_at=NOW, recorded_at=NOW)
    base.update(kw)
    return PredictionRecord(**base)


def _outcome(venture_id: str, **kw) -> ActualOutcomeRecord:
    base = dict(venture_id=venture_id, outcome_id=f"out-{venture_id}",
                purchases=1, is_simulated=False,
                observed_at=NOW + timedelta(days=30))
    base.update(kw)
    return ActualOutcomeRecord(**base)


# --- 3: playbook -------------------------------------------------------------
def test_support_exact_ids_no_quadratic_inflation_and_refresh(tmp_path):
    mgr = _mgr(tmp_path)
    mgr.record_outcome_lesson(
        title="L", lesson="3/3 recorded purchases",
        evidence_refs=["p1", "o1", "p2", "o2", "p3", "o3"],
        origin="hypothesis", support_count=3,
        support_ids=["v1", "v2", "v3"])
    mgr.record_outcome_lesson(
        title="L", lesson="4/5 recorded purchases",
        evidence_refs=["p1", "o1", "p2", "o2", "p3", "o3", "p4", "o4"],
        origin="observed", support_count=4,
        support_ids=["v1", "v2", "v3", "v4"])
    les = _lesson(mgr, "L")
    assert les.support_count == 4  # not 3 + 4
    assert les.support_refs == ["v1", "v2", "v3", "v4"]
    assert les.lesson == "4/5 recorded purchases"  # refreshed text
    assert les.origin == "observed"  # hypothesis upgraded on real sample
    # identical re-derive is fully idempotent
    for _ in range(3):
        mgr.record_outcome_lesson(
            title="L", lesson="4/5 recorded purchases",
            evidence_refs=["p1", "o1", "p4", "o4"], origin="observed",
            support_count=4, support_ids=["v1", "v2", "v3", "v4"])
    assert _lesson(mgr, "L").support_count == 4


def test_support_no_infinite_inflation_past_evidence_refs_cap(tmp_path):
    mgr = _mgr(tmp_path)
    refs = [f"ref-{i:02d}" for i in range(30)]  # past the 20-ref cap
    for _ in range(5):
        mgr.record_outcome_lesson(
            title="Big", lesson="x", evidence_refs=refs, origin="observed",
            support_count=15, support_ids=[f"v{i}" for i in range(15)])
    les = _lesson(mgr, "Big")
    assert les.support_count == 15  # not 15 per re-derive
    assert len(les.evidence_refs) == 20  # provenance still capped
    assert len(les.support_refs) == 15  # exact ids are not capped away


def test_support_fallback_refs_exact_and_snapshot_count(tmp_path):
    mgr = _mgr(tmp_path)
    mgr.record_outcome_lesson(title="Manual", lesson="x",
                              evidence_refs=["out-1"], origin="observed")
    mgr.record_outcome_lesson(title="Manual", lesson="x",
                              evidence_refs=["out-1"], origin="observed")
    assert _lesson(mgr, "Manual").support_count == 1
    mgr.record_outcome_lesson(title="Manual", lesson="y",
                              evidence_refs=["out-2"], origin="observed")
    les = _lesson(mgr, "Manual")
    assert les.support_count == 2 and les.lesson == "y"
    # no ids at all: support_count is a snapshot, never +=
    mgr.record_outcome_lesson(title="Hypo", lesson="h", evidence_refs=[],
                              origin="hypothesis", support_count=3)
    mgr.record_outcome_lesson(title="Hypo", lesson="h", evidence_refs=[],
                              origin="hypothesis", support_count=3)
    assert _lesson(mgr, "Hypo").support_count == 3


def test_contradict_idempotent_per_exact_id(tmp_path):
    mgr = _mgr(tmp_path)
    mgr.record_outcome_lesson(title="C", lesson="y", evidence_refs=["o1"],
                              origin="observed",
                              support_ids=["v1", "v2", "v3"])
    for _ in range(3):
        mgr.contradict_lesson("C", evidence_ref="v9")
    les = _lesson(mgr, "C")
    assert les.contradiction_count == 1 and les.status == "contradicted"
    assert les.contradiction_refs == ["v9"]
    assert "v9" not in les.evidence_refs  # contradicting id is not support
    mgr.contradict_lesson("C", evidence_refs=["v8", "v9", "v7"])
    les = _lesson(mgr, "C")
    assert les.contradiction_count == 3 and les.status == "retired"


def test_derive_excludes_prediction_after_outcome(tmp_path):
    mgr = _mgr(tmp_path)
    preds = [_pred(f"v{i}", created_at=NOW + timedelta(days=40),
                   recorded_at=NOW + timedelta(days=40)) for i in range(3)]
    outs = [_outcome(f"v{i}", observed_at=NOW) for i in range(3)]
    assert mgr.derive_lessons_from_outcomes(preds, outs) == []
    assert mgr.load().lessons == []
    # outcome naming a different prediction id never teaches either
    preds = [_pred(f"v{i}") for i in range(3)]
    outs = [_outcome(f"v{i}", prediction_id="pred-someone-else")
            for i in range(3)]
    assert mgr.derive_lessons_from_outcomes(preds, outs) == []


def test_derive_contradicts_opposite_lesson_in_production(tmp_path):
    mgr = _mgr(tmp_path)
    preds = [_pred(f"v{i}") for i in range(3)]
    zero = [_outcome(f"v{i}", purchases=0) for i in range(3)]
    mgr.derive_lessons_from_outcomes(preds, zero)
    title = "No purchases yet: evidence level existing_spend"
    assert _lesson(mgr, title).status == "active"
    assert _lesson(mgr, title).support_count == 3
    # data flips: all three now record purchases (newer outcome snapshots;
    # re-presenting the same observed_at is not new support and must not
    # reactivate a retired lesson -- see round-2 regression tests)
    buyers = [_outcome(f"v{i}", outcome_id=f"out2-v{i}", purchases=2,
                       observed_at=NOW + timedelta(days=40))
              for i in range(3)]
    mgr.derive_lessons_from_outcomes(preds, buyers)
    flipped = _lesson(mgr, title)
    assert flipped.contradiction_count == 3
    assert flipped.status == "retired"
    assert title not in mgr.format_for_prompt()
    purchases = _lesson(mgr, "Purchases observed: evidence level existing_spend")
    assert purchases.support_count == 3 and purchases.status == "active"
    # re-deriving the same flipped data inflates neither count
    mgr.derive_lessons_from_outcomes(preds, buyers)
    assert _lesson(mgr, title).contradiction_count == 3
    assert _lesson(mgr, purchases.title).support_count == 3
    # flipping back with newer snapshots re-retires purchases and
    # reactivates no-purchases (genuinely newer support)
    zero_again = [_outcome(f"v{i}", outcome_id=f"out3-v{i}", purchases=0,
                           observed_at=NOW + timedelta(days=50))
                  for i in range(3)]
    mgr.derive_lessons_from_outcomes(preds, zero_again)
    assert _lesson(mgr, purchases.title).status == "retired"
    assert _lesson(mgr, title).status == "active"


def test_trim_slice_protected_at_cap_keeps_no_rest(tmp_path):
    store = StateStore(tmp_path / "state", tmp_path / "docs")
    store.ensure_dirs()
    mgr = PlaybookManager(store)
    lessons = [PlaybookLesson(
        lesson_id=f"les_p{i}", category="deep_think", title=f"Principle {i}",
        lesson="demand evidence + competition gap + distribution channel",
        protected=True) for i in range(PlaybookManager.MAX_LESSONS)]
    lessons += [PlaybookLesson(
        lesson_id=f"les_r{i}", category="outcome", title=f"Rest {i}",
        lesson="x") for i in range(5)]
    pb = mgr._trim_and_save(CompanyPlaybook(lessons=lessons))
    assert len(pb.lessons) == PlaybookManager.MAX_LESSONS
    assert all(les.protected for les in pb.lessons)


# --- 4: allocation -----------------------------------------------------------
def _venture(vid, meta=None, vtype=VentureType.DIGITAL_PRODUCT):
    return VentureRecord(venture_id=vid, title=vid, venture_type=vtype,
                         status=VentureStatus.PUBLISHED,
                         phase=VenturePhase.POST_LAUNCH, metadata=meta or {})


def test_scraper_source_is_not_a_hard_capped_channel():
    scraper = [_venture(f"s{i}", {"allocation_bucket": "exploit",
                                  "prediction": {"expected_channel": "hacker_news"}})
               for i in range(3)]
    scraper += [_venture(f"x{i}", {"allocation_bucket": "exploit",
                                   "prediction": {"expected_channel": "github"}})
                for i in range(2)]
    assert channel_of_venture(scraper[0]) is None
    decision = evaluate_allocation(
        venture_type="micro_saas", evidence_level="existing_spend",
        channel="hacker_news", ventures=scraper, policy=AllocationPolicy())
    assert decision.allowed, decision.reasons
    # generated launch-kit / unknown strategy entries are not distribution
    generated = _venture("g", {"channel_strategy": [
        {"channel": "unknown", "origin": "avc_spec", "status": "planned"},
        {"channel": "hacker_news", "origin": "avc_generated",
         "status": "generated"}]})
    assert channel_of_venture(generated) is None
    # explicit distribution still caps, normalized
    explicit = [_venture(f"e{i}", {"allocation_bucket": "exploit",
                                   "distribution_channel": "Freelancer Forums"})
                for i in range(3)]
    explicit += [_venture(f"o{i}", {"allocation_bucket": "exploit",
                                    "distribution_channel": "github"})
                 for i in range(2)]
    assert channel_of_venture(explicit[0]) == "freelancer_forums"
    decision = evaluate_allocation(
        venture_type="micro_saas", evidence_level="existing_spend",
        channel="freelancer forums", ventures=explicit,
        policy=AllocationPolicy())
    assert not decision.allowed
    assert any("distribution channel" in r for r in decision.reasons)
    # spec-identified strategy channel counts as explicit
    spec = _venture("sp", {"channel_strategy": [
        {"channel": "Bookkeeper communities", "origin": "avc_spec",
         "status": "planned"}]})
    assert channel_of_venture(spec) == "bookkeeper_communities"


def test_probing_cap_does_not_block_builds():
    opps = [OpportunityRecord(opportunity_id=f"opp{i}", title=f"t{i}",
                              venture_type=VentureType.DIGITAL_PRODUCT,
                              status="probing") for i in range(6)]
    decision = evaluate_allocation(
        venture_type="micro_saas", evidence_level="existing_spend",
        opportunities=opps, policy=AllocationPolicy(max_probing=5))
    assert decision.allowed, decision.reasons


def test_queue_probe_cap_gated_on_allocation_enabled(tmp_path):
    orch, store = _orch(tmp_path, portfolio_max_probing=1,
                        portfolio_allocation_enabled=False)
    store.upsert_opportunity(OpportunityRecord(
        opportunity_id="opp_existing", title="Existing probe",
        venture_type=VentureType.DIGITAL_PRODUCT, status="probing"))
    opp = orch._queue_opportunity(
        "Another probe idea", VentureType.DIGITAL_PRODUCT, "thesis", "gap",
        {"commercial": {"highest_level": "problem"}},
        SprintMeeting(sprint_id="s1"),
        probe={"eligible": True, "waitlist_target": 5})
    assert opp.status == "probing"  # disabled policy: no probe cap
    assert len(opp.postponements) == 1


def test_a_full_probe_queue_keeps_the_demand_reason_and_counts_it(tmp_path):
    orch, store = _orch(tmp_path, portfolio_max_probing=1)
    ask = dict(venture_type=VentureType.DIGITAL_PRODUCT)
    store.upsert_opportunity(OpportunityRecord(opportunity_id="opp_waiting", title="Waits for the owner", **ask,
                                               status="probing", evidence={"probe_page": {"status": "waiting_for_owner"}}))

    def queue(title, sprint_id):
        return orch._queue_opportunity(title, VentureType.DIGITAL_PRODUCT, "thesis", "needs 2+ sources, has 1",
                                       {"commercial": {"highest_level": "problem"}}, SprintMeeting(sprint_id=sprint_id),
                                       probe={"eligible": True, "waitlist_target": 5})
    assert queue("Gets the slot", "s0").status == "probing"  # no page is online yet
    store.upsert_opportunity(OpportunityRecord(opportunity_id="opp_live", title="Page online", **ask, status="probing",
                                               evidence={"probe_page": {"status": "live"}}))
    for n in range(1, 3):
        opp = queue("Another probe idea", f"s{n}")
        assert opp.status == "postponed" and len(opp.postponements) == n
        assert opp.postponements[-1]["reason"].startswith("needs 2+ sources, has 1")
        assert opp.postponements[-1]["infra"] is False
    assert queue("Another probe idea", "s3").status == "expired"  # a full queue is no excuse for weak evidence
    # an identical allocation park re-queued directly still adds no second entry
    for _ in range(2):
        opp = orch._queue_opportunity("Blocked idea", VentureType.DIGITAL_PRODUCT, "thesis",
                                      "portfolio allocation blocked launch: wildcard share",
                                      {"commercial": {"highest_level": "problem"}}, SprintMeeting(sprint_id="s6"))
    assert len(opp.postponements) == 1


def test_learning_context_surfaces_integrity_errors(tmp_path):
    orch, store = _orch(tmp_path)
    pred_store = PredictionStore(store.state_dir)
    pred_store.append(_pred("v1", prediction_id=""), now=NOW)
    import json
    raw = json.loads(pred_store.path.read_text())
    raw[0]["expected_price_cents"] = 1  # tamper: hash mismatch
    pred_store.path.write_text(json.dumps(raw))
    text = orch._learning_context()
    assert "integrity errors" in text


def test_failed_products_do_not_use_up_the_portfolio_limits():
    def digital(n, status, url=""):
        return VentureRecord(venture_id=f"ven_{n}", title=f"T{n}", venture_type=VentureType.DIGITAL_PRODUCT,
                             status=status, published_url=url, metadata={"allocation_bucket": "explore"})
    failed = [digital(n, VentureStatus.KILLED if n % 2 else VentureStatus.QA_REJECTED) for n in range(6)]
    launched_then_stopped = [digital(n, VentureStatus.KILLED, "https://example.com/p") for n in range(6)]
    ask = dict(venture_type="digital_product", evidence_level="none", policy=AllocationPolicy())
    assert evaluate_allocation(ventures=failed, **ask).allowed
    assert not evaluate_allocation(ventures=launched_then_stopped, **ask).allowed
