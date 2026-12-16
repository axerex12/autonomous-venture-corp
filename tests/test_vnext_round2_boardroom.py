"""AVC vNext round-2 worker B: boardroom/probe starvation + re-arm fixes.

1. BUILD_POLISH/LAUNCH_PAGE (and publish/ready-human) spec blocks mark
   spec-blocked: immediate pause + deduped human request, never reselected.
2. Single-shot/GPU-resume: deterministic pre-gate before specialists when a
   spec is persisted; SpecGateBlocked pauses immediately (no BUILDING orphan).
3. Probe extend on a target_met probe does not re-fire the :r2 verdict until
   window elapse / new qualified demand / min-visits crossing after extend.
4. Cheap: no noisy probe upserts, build-without-target surfaces a request,
   unchanged spec is not re-reviewed.
No live calls; MockLLM + tmp state only.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from avc.agents import SpecGateBlocked
from avc.boardroom import BoardroomOrchestrator
from avc.config import Settings
from avc.contracts import FunnelEvent, FunnelStage
from avc.llm import MockLLMClient
from avc.models import (
    BoardroomDecision, GPUJob, GPUJobStatus, HumanRequest, HumanRequestCategory,
    HumanRequestStatus, OpportunityRecord, VenturePhase, VentureRecord,
    SprintMeeting, VentureStatus, VentureType,
)
from avc.probe_lifecycle import evaluate_probe, record_probe_decision, record_probe_event
from avc.state import StateStore
from avc.telegram_bot import TelegramController
from avc.treasury import TreasuryManager

from test_vnext_batch3_spec_gate import complete_spec

NOW = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)


def _orch(tmp_path, **settings_kw):
    settings = Settings(AVC_ROOT_DIR=tmp_path, AVC_STATE_DIR=tmp_path / "state",
                        AVC_DOCS_DIR=tmp_path / "docs",
                        AVC_EMAIL_CAPTURE_ENDPOINT="https://formspree.io/f/test123",
                        GITHUB_REPO_SLUG="axerex12/autonomous-venture-corp",
                        AVC_DRY_RUN=False, **settings_kw)
    store = StateStore(settings.resolved_state_dir, settings.resolved_docs_dir)
    treasury = TreasuryManager(store, settings.allowed_vendors)
    telegram = TelegramController(bot_token="", chat_id="", state_store=store,
                                  treasury=treasury)
    orch = BoardroomOrchestrator(settings=settings, state_store=store,
                                 llm=MockLLMClient(), treasury=treasury,
                                 telegram=telegram)
    return store, orch


def _venture(tmp_path, phase, **kw):
    return VentureRecord(
        venture_id="ven_1", title="Invoice Matcher",
        venture_type=VentureType.DIGITAL_PRODUCT, phase=phase,
        status=VentureStatus.BUILDING, thesis="t",
        artifact_dir=str(tmp_path / "art"), metadata={}, **kw)


def _spec_requests(store):
    return [r for r in store.load_human_requests()
            if r.dedupe_key == "spec_blocked:ven_1"]


# --- 1. BUILD_POLISH / LAUNCH_PAGE spec blocks pause + request ---------------
@pytest.mark.parametrize("phase", [VenturePhase.BUILD_POLISH, VenturePhase.LAUNCH_PAGE])
def test_polish_launch_spec_block_pauses_and_requests(tmp_path, phase):
    store, orch = _orch(tmp_path)
    venture = _venture(tmp_path, phase)  # no persisted spec -> deterministic gap
    store.upsert_venture(venture)
    calls = []
    orch._run_stage_specialists = lambda *a, **k: calls.append(1) or ("", [])
    plugin = orch.registry.get(VentureType.DIGITAL_PRODUCT)

    ok, venture, note = orch._advance_single_phase(plugin, venture, None, "")
    assert not ok and "Spec gate blocked" in note
    assert calls == []  # gate before specialists
    assert venture.status == VentureStatus.AWAITING_HUMAN
    assert venture.metadata["spec_blocked_paused"] is True
    assert venture.metadata["spec_blocked_count"] == 1
    requests = _spec_requests(store)
    assert len(requests) == 1 and requests[0].status == HumanRequestStatus.OPEN
    # Not reselected by any finder while the spec is unchanged.
    assert orch._find_in_progress_venture() is None
    assert orch._find_ready_human_venture() is None
    # A repeat direct advance does not create a second open request.
    orch._advance_single_phase(plugin, venture, None, "")
    assert len(_spec_requests(store)) == 1


def test_spec_block_unpauses_only_when_spec_changes_and_passes(tmp_path):
    store, orch = _orch(tmp_path)
    venture = _venture(tmp_path, VenturePhase.BUILD_POLISH)
    store.upsert_venture(venture)
    plugin = orch.registry.get(VentureType.DIGITAL_PRODUCT)
    orch._advance_single_phase(plugin, venture, None, "")
    assert venture.metadata["spec_blocked_paused"] is True
    assert orch._spec_block_cleared(venture) is False  # unchanged spec
    venture.spec = complete_spec().model_dump(mode="json")  # owner fixes spec
    store.upsert_venture(venture)
    assert orch._spec_block_cleared(venture) is True
    assert venture.status == VentureStatus.BUILDING
    assert "spec_blocked_paused" not in venture.metadata
    assert venture.metadata["spec_blocked_count"] == 0


# --- 2. Single-shot / GPU-resume pre-gate + immediate pause ------------------
def _gpu_venture(store, tmp_path, **kw):
    venture = _venture(tmp_path, VenturePhase.SPEC, **kw)
    venture.status = VentureStatus.AWAITING_GPU
    venture.gpu_job_id = "gpu_1"
    store.upsert_venture(venture)
    store.upsert_gpu_job(GPUJob(job_id="gpu_1", venture_id="ven_1",
                                status=GPUJobStatus.COMPLETED, spec_path="spec.json"))
    return venture


def test_gpu_resume_pre_gates_before_specialists(tmp_path):
    store, orch = _orch(tmp_path)
    bad = complete_spec(buyer="").model_dump(mode="json")
    _gpu_venture(store, tmp_path, spec=bad)
    orch._approval_gap = lambda v: ""  # isolate the spec gate
    calls = []
    orch._run_stage_specialists = lambda *a, **k: calls.append(1) or ("", [])
    decision = BoardroomDecision(action="resume_gpu_venture", target_venture_id="ven_1")
    note = orch._execute_decision(decision, SprintMeeting(sprint_id="s1"))
    assert "Spec gate blocked" in note
    assert calls == []  # specialists never burned on a blocked persisted spec
    venture = store.load_ventures()[0]
    assert venture.status == VentureStatus.AWAITING_HUMAN
    assert venture.metadata["spec_blocked_paused"] is True
    assert len(_spec_requests(store)) == 1
    assert orch._find_ready_gpu_venture() is None  # not reselected


def test_single_shot_spec_gate_blocked_pauses_immediately(tmp_path):
    store, orch = _orch(tmp_path)
    _gpu_venture(store, tmp_path)  # no persisted spec: gate fires inside build()
    orch._approval_gap = lambda v: ""
    orch._run_stage_specialists = lambda *a, **k: ("", [])

    class _Plugin:
        def build(self, venture):
            venture.status = VentureStatus.BUILDING  # the old orphan state
            raise SpecGateBlocked(["buyer is unresolved"])

    orch.registry.get = lambda venture_type: _Plugin()
    decision = BoardroomDecision(action="resume_gpu_venture", target_venture_id="ven_1")
    note = orch._execute_decision(decision, SprintMeeting(sprint_id="s1"))
    assert "Spec gate blocked" in note
    venture = store.load_ventures()[0]
    assert venture.metadata["spec_blocked_count"] == 1
    assert venture.status == VentureStatus.AWAITING_HUMAN  # not BUILDING-active
    assert venture.metadata["spec_blocked_paused"] is True
    assert len(_spec_requests(store)) == 1
    assert orch._find_in_progress_venture() is None


# --- 4c. Unchanged spec is not re-reviewed -----------------------------------
def test_unchanged_spec_review_cached_across_retries(tmp_path):
    store, orch = _orch(tmp_path, AVC_ENABLE_CROSS_MODEL_REVIEW=True)
    orch.llm = object()  # not Mock, not multi-provider: review condition met
    venture = _venture(tmp_path, VenturePhase.BUILD_CORE,
                       spec=complete_spec().model_dump(mode="json"))
    store.upsert_venture(venture)
    calls = []

    def review_spec(spec, promised, thesis):
        calls.append(1)
        return SimpleNamespace(
            blocking_gaps=["capability not covered"], approved=False, gaps=[],
            implementation_guidance="",
            model_dump=lambda **kw: {"blocking_gaps": ["capability not covered"],
                                     "approved": False, "gaps": [],
                                     "implementation_guidance": ""})

    orch.qa_critic = SimpleNamespace(review_spec=review_spec)
    orch._run_stage_specialists = lambda *a, **k: ("", [])
    plugin = orch.registry.get(VentureType.DIGITAL_PRODUCT)
    for expected_count in (1, 2, 3):
        ok, venture, note = orch._advance_single_phase(plugin, venture, None, "")
        assert not ok and "capability not covered" in note
        assert venture.metadata["spec_blocked_count"] == expected_count
    assert calls == [1]  # reviewed once; retries reuse the cached note
    assert venture.status == VentureStatus.AWAITING_HUMAN  # paused at retry cap
    assert len(_spec_requests(store)) == 1


# --- 3. Probe extend on target_met does not re-fire the verdict --------------
def _probe_evidence(qualified=5, visits=80, created_days_ago=20):
    ev = {"probe": {"eligible": True},
          "probe_page": {"status": "live", "path": "docs/probes/x/index.html",
                         "slug": "x", "url": "https://owner.github.io/r/probes/x/",
                         "created_at": (NOW - timedelta(days=created_days_ago)).isoformat(),
                         "waitlist_target": 5, "visits": visits}}
    for i in range(qualified):
        ev = record_probe_event(ev, FunnelEvent(
            opportunity_id="opp_1", stage=FunnelStage.SIGNUP_OR_LEAD,
            visitor_hash=f"q{i}", qualified=True, source="form",
            at=NOW - timedelta(days=1)))
    return ev


def test_extend_at_target_met_no_verdict_same_sprint():
    ev = _probe_evidence()
    assert evaluate_probe(ev, now=NOW)["verdict_readiness"] == "verdict_ready"
    ev, info = record_probe_decision(ev, "extend", at=NOW, request_id="req-1")
    assert info["recorded"]
    result = evaluate_probe(ev, now=NOW)  # same sprint, immediately after extend
    assert result["target_met"] is True
    assert result["verdict_readiness"] == "not_ready"
    assert result["verdict_rearm_suppressed_by_extend"] is True
    assert result["extend_baseline"]["qualified_signups"] == 5
    assert result["extend_baseline"]["visits"] == 80
    assert "already met at extend" in result["reason"]


def test_extend_rearms_on_new_signup_after_extend():
    ev, _ = record_probe_decision(_probe_evidence(), "extend", at=NOW, request_id="req-1")
    assert evaluate_probe(ev, now=NOW)["verdict_readiness"] == "not_ready"
    ev = record_probe_event(ev, FunnelEvent(
        opportunity_id="opp_1", stage=FunnelStage.SIGNUP_OR_LEAD,
        visitor_hash="q-new", qualified=True, source="form", at=NOW + timedelta(hours=1)))
    result = evaluate_probe(ev, now=NOW + timedelta(hours=2))
    assert result["new_since_extend"] is True
    assert result["verdict_readiness"] == "verdict_ready"


def test_extend_rearms_on_window_elapse_and_visits_crossing():
    ev, _ = record_probe_decision(_probe_evidence(), "extend", at=NOW, request_id="req-1")
    later = NOW + timedelta(days=15)  # extended window (14d from extend) elapsed
    assert evaluate_probe(ev, now=later)["verdict_readiness"] == "verdict_ready"

    low_visits = _probe_evidence(visits=10)  # below min_visits=50 at extend
    ev2, _ = record_probe_decision(low_visits, "extend", at=NOW, request_id="req-1")
    assert evaluate_probe(ev2, now=NOW)["verdict_readiness"] == "not_ready"
    ev2["probe_page"]["visits"] = 60  # crosses min-visits after the extend
    result = evaluate_probe(ev2, now=NOW + timedelta(days=1))
    assert result["visits_crossed_after_extend"] is True
    assert result["verdict_readiness"] == "verdict_ready"


def test_legacy_extend_without_baseline_still_suppresses():
    ev = _probe_evidence()
    ev["probe_decision_history"] = [{"verdict": "extend", "by": "owner",
                                     "at": NOW.isoformat(), "request_id": "req-old"}]
    result = evaluate_probe(ev, now=NOW)
    assert result["verdict_readiness"] == "not_ready"
    assert result["extend_baseline"]["baseline_recorded"] is False


def _probe_opp(evidence):
    base = {"verified": {"pain_quotes": [{
        "source_id": "hn-1", "sentence_id": "hn-1#s1", "quote": "q",
        "author": "user-1", "url": "https://news.ycombinator.com/item?id=1",
        "synthetic": False}], "competitors": []}}
    base.update(evidence)
    return OpportunityRecord(opportunity_id="opp_abcd1234", title="Invoice Matcher",
                             venture_type=VentureType.DIGITAL_PRODUCT, thesis="A matcher.",
                             status="probing", evidence=base)


def test_boardroom_extend_at_target_met_creates_no_r2_request(tmp_path):
    real_now = datetime.now(timezone.utc)
    ev = _probe_evidence()
    ev["probe_page"]["created_at"] = (real_now - timedelta(days=20)).isoformat()
    for event in ev["probe_events"]:
        event["at"] = (real_now - timedelta(days=1)).isoformat()
    store, orch = _orch(tmp_path)
    store.upsert_opportunity(_probe_opp(ev))
    store.upsert_human_request(HumanRequest(
        request_id="req_probe1", dedupe_key="probe_verdict:opp_abcd1234",
        category=HumanRequestCategory.APPROVAL, title="Probe verdict",
        why_needed="w", instructions="i", status=HumanRequestStatus.RESOLVED,
        human_reply="extend", resolved_at=real_now))
    orch._run_probe_page_stage()
    keys = {r.dedupe_key for r in store.load_human_requests()}
    assert "probe_verdict:opp_abcd1234:r2" not in keys  # no same-sprint refire
    opp = store.load_opportunities()[0]
    assert opp.evidence["probe_summary"]["verdict_readiness"] == "not_ready"
    assert opp.evidence["probe_summary"]["verdict_rearm_suppressed_by_extend"] is True


# --- 4a/4b. Build-without-target request + no noisy upserts ------------------
def test_build_without_target_surfaces_request_and_extend_supersedes(tmp_path):
    real_now = datetime.now(timezone.utc)
    ev = _probe_evidence(qualified=2)
    ev["probe_page"]["created_at"] = (real_now - timedelta(days=20)).isoformat()
    ev["probe_decision"] = {"verdict": "build", "by": "owner",
                            "at": real_now.isoformat(), "request_id": "req-v1"}
    lifecycle = evaluate_probe(ev, now=real_now)
    assert lifecycle["state"] == "probe_completed"
    assert lifecycle["verdict_readiness"] == "build_blocked_needs_decision"
    assert lifecycle["build_blocked"] is True

    store, orch = _orch(tmp_path)
    store.upsert_opportunity(_probe_opp(ev))
    orch._run_probe_page_stage()
    blocked = [r for r in store.load_human_requests()
               if r.dedupe_key.startswith("probe_build_blocked:")]
    assert len(blocked) == 1
    orch._run_probe_page_stage()  # exactly once per round
    assert len([r for r in store.load_human_requests()
                if r.dedupe_key.startswith("probe_build_blocked:")]) == 1

    # Owner answers extend: the blocked build is superseded (archived).
    req = blocked[0]
    req.status = HumanRequestStatus.RESOLVED
    req.human_reply = "extend"
    req.resolved_at = real_now
    store.upsert_human_request(req)
    orch._run_probe_page_stage()
    opp = store.load_opportunities()[0]
    assert "probe_decision" not in opp.evidence
    history = opp.evidence["probe_decision_history"]
    assert any(d.get("verdict") == "build" and d.get("superseded_by") == "extend"
               for d in history)
    assert any(d.get("verdict") == "extend" for d in history)
    assert opp.evidence["probe_summary"]["verdict_readiness"] != "build_blocked_needs_decision"


def test_probe_stage_no_noisy_upsert_when_nothing_changed(tmp_path):
    real_now = datetime.now(timezone.utc)
    ev = _probe_evidence(qualified=0, visits=None, created_days_ago=1)
    ev["probe_page"]["created_at"] = (real_now - timedelta(days=1)).isoformat()
    store, orch = _orch(tmp_path)
    store.upsert_opportunity(_probe_opp(ev))
    orch._run_probe_page_stage()  # creates page + lifecycle/summary
    first = store.load_opportunities()[0]
    upserts = []
    original = store.upsert_opportunity
    store.upsert_opportunity = lambda opp: upserts.append(opp.opportunity_id) or original(opp)
    orch._run_probe_page_stage()
    orch._run_probe_page_stage()
    assert upserts == []  # volatile timestamps alone never upsert/touch
    second = store.load_opportunities()[0]
    assert second.updated_at == first.updated_at
    assert second.evidence == first.evidence
