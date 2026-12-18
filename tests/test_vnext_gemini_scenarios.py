"""Gemini blocker 9: missing §7.5/§15 scenarios + §5.9 Muse-integration tests,
plus parent integration (probe->gate, kill/extend status, spec-gate ordering).
Real production paths: verify_demand_evidence, BoardroomOrchestrator probe stage,
StateStore evidence merge. No live calls."""
from __future__ import annotations

import copy
import hashlib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from avc.agents import ResearchBrief
from avc.boardroom import BoardroomOrchestrator, verify_demand_evidence
from avc.config import Settings
from avc.contracts import FunnelEvent, FunnelStage, PredictionOutcome
from avc.llm import MockLLMClient
from avc.models import (
    CompetitorClaim, HumanRequest, HumanRequestCategory, HumanRequestStatus,
    OpportunityRecord, VenturePhase, VentureRecord, VentureStatus, VentureType,
)
from avc.probe_lifecycle import evaluate_probe, probe_summary, record_probe_event
from avc.research import LiveMarketDigest, MarketSignalItem, external_evidence_items
from avc.state import StateStore
from avc.telegram_bot import TelegramController
from avc.treasury import TreasuryManager
from avc.ventures.digital_product import DigitalProductPlugin

from _fit import FIT, judgement

NOW = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)
TEXTS = [
    "I spend hours every week matching invoices to bank lines by hand.",
    "Matching invoices to bank lines by hand takes me hours every week.",
]


def _item(n, text, author):
    return MarketSignalItem(
        source="pain_search", title=f"Ask HN: topic {n}",
        url=f"https://news.ycombinator.com/item?id={n}", summary=text, author=author)


def _brief(n=2, competitors=None):
    return ResearchBrief(
        summary="s", top_opportunity="invoice matching",
        recommended_venture_type="digital_product", target_audience="freelancers",
        competitors=competitors if competitors is not None else [CompetitorClaim(
            name="Acme", url="https://acme.example/pricing", job_terms=["invoice reconciliation"])],
        pain_quotes=[{"source_id": f"hn-{i}", "sentence_id": f"hn-{i}#s1",
                      "why_unmet_need": "states a pain", "demand_type": "unresolved_problem"}
                     for i in range(1, n + 1)])


def _verify(items, brief=None, judge=None, **kw):
    from test_vnext_gemini_research import _verifier
    return verify_demand_evidence(
        brief or _brief(len(items)),
        LiveMarketDigest(source_status={"pain_search": "ok"}, items=items),
        lambda claims: _verifier().verify(claims),
        judge_problem=judge or (lambda quotes: judgement(quotes)),
        **{**FIT, **kw})


# --- §15.2/§7.5: similar wording, unrelated problems must not merge ----------------
def test_similar_wording_unrelated_problems_not_merged():
    items = [_item(1, "I spend hours every week matching invoices to bank lines by hand.", "sam"),
             _item(2, "I spend hours every week matching socks to drawers by hand.", "jo")]
    record, gap = _verify(items, judge=lambda q: judgement(
        q, shared="", relation="related_but_distinct", same_task="no",
        same_desired_outcome="no", members=[q[0]["sentence_id"]]))
    assert gap  # postponed, not approved
    assert record["commercial"]["willingness_to_pay_established"] is False


# --- §15.3/§7.5: different wording, same workflow recognised -----------------------
def test_different_wording_same_workflow_recognised():
    items = [_item(1, TEXTS[0], "sam"),
             _item(2, "Reconciling what clients paid against what I billed eats my Fridays.", "jo")]
    record, gap = _verify(items)
    assert gap == ""
    assert len(record["verified"]["pain_quotes"]) == 2


# --- same author, many quotes: never independent corroboration ---------------------
def test_same_author_many_quotes_count_once():
    items = [_item(n, TEXTS[n % 2], "sam") for n in (1, 2, 3)]
    record, gap = _verify(items, brief=_brief(3))
    assert gap  # needs 2+ distinct authors
    authors = {q["author"] for q in record["verified"]["pain_quotes"]}
    assert authors == {"sam"} and len(record["verified"]["pain_quotes"]) == 1


# --- §5.9#5: unverified Muse evidence cannot silently pass the gate ---------------
def test_unverified_muse_evidence_cannot_pass_gate():
    entry = {"quote": "I spend hours every week matching invoices to bank lines by hand.",
             "url": "https://forum.example/t/1", "author": "sam", "source": "muse",
             "fetched_at": "2026-12-16T09:00:00+00:00", "research_priority": 1.0}
    items, skipped = external_evidence_items([entry])
    assert not skipped and len(items) == 1
    # Brief cites a source that was never fetched/verified in the digest.
    record, gap = _verify(items, brief=_brief(2))
    assert gap
    # And a single verified muse quote alone still cannot pass (needs 2 authors).
    brief = _brief(1)
    brief.pain_quotes[0].source_id = items[0].source_id
    brief.pain_quotes[0].sentence_id = f"{items[0].source_id}#s1"
    record, gap = _verify(items, brief=brief)
    assert gap


# --- §5.9#7 (deep): research_priority is not calibrated profit / gate input -------
def test_research_priority_never_satisfies_gate_or_calibration():
    items = [_item(n, TEXTS[n - 1], f"user-{n}") for n in (1, 2)]
    for it in items:
        it.research_priority = 1.0
    # Commercial-required still blocks: priority 1.0 is not active-search evidence.
    record, gap = _verify(items, commercial_required=True)
    assert "commercial" in gap
    # No prediction/outcome pair can be formed from a priority score alone.
    po = PredictionOutcome(venture_id="v1", predicted_viability=None)
    assert po.calibration_pair("predicted_viability", "actual_qa_score") is None


# --- §5.9#10/#11: ingestion triggers nothing, touches only the evidence file -----
def test_evidence_ingestion_no_side_effects_and_boundaries(tmp_path):
    store = StateStore(tmp_path / "state", tmp_path / "docs")
    (tmp_path / "state").mkdir(parents=True, exist_ok=True)
    (tmp_path / "state" / "playbook.json").write_text('{"lessons": []}')
    (tmp_path / "docs").mkdir(exist_ok=True)
    (tmp_path / "docs" / "index.html").write_text("<html>hi</html>")
    before = {p: hashlib.sha256(p.read_bytes()).hexdigest()
              for p in tmp_path.rglob("*") if p.is_file()}
    entry = {"quote": TEXTS[0], "url": "https://forum.example/t/1", "author": "sam",
             "source": "muse", "fetched_at": "2026-12-16T09:00:00+00:00"}
    merged = store.merge_external_evidence([entry])
    assert merged == {"added": 1, "duplicates": 0, "total": 1}
    # merge returns stats, not entries: load the inbox back through the store
    # (passing the stats dict to external_evidence_items yields [] vacuously).
    items, skipped = external_evidence_items(store.load_external_evidence())
    assert skipped == [] and len(items) == 1
    item = items[0]
    assert item.summary == TEXTS[0] and item.author == "sam"
    assert item.url == "https://forum.example/t/1"
    assert item.origin == "muse" and item.evidence_id
    assert item.retrieved_at is not None
    assert item.retrieved_at.isoformat() == "2026-12-16T09:00:00+00:00"
    assert item.created_at is None  # fetched_at is never copied to created_at
    assert "external_evidence" in item.tags
    digest = LiveMarketDigest(items=[])
    digest.add_items(items)
    after = {p: hashlib.sha256(p.read_bytes()).hexdigest()
             for p in tmp_path.rglob("*") if p.is_file()}
    changed = {p.relative_to(tmp_path).as_posix() for p in after
               if before.get(p) != after[p]}
    assert changed <= {"state/external_evidence.json", "state/.external_evidence.lock"}
    assert store.load_ventures() == [] and store.load_human_requests() == []
    assert store.load_opportunities() == []


# --- §5.9#9: watcher reads (summary/lifecycle) never mutate state -----------------
def test_watcher_reads_do_not_mutate_approvals_or_state(tmp_path):
    ev = {"probe": {"eligible": True},
          "probe_page": {"status": "live", "path": "docs/probes/x/index.html",
                         "url": "https://owner.github.io/r/probes/x/",
                         "created_at": NOW.isoformat(), "waitlist_target": 5},
          "probe_decision": {"verdict": "build", "by": "owner"}}
    ev = record_probe_event(ev, FunnelEvent(stage=FunnelStage.PAGE_VIEW, visitor_hash="v1", at=NOW))
    for i in range(5):
        ev = record_probe_event(ev, FunnelEvent(
            stage=FunnelStage.SIGNUP_OR_LEAD, visitor_hash=f"s{i}", qualified=True, at=NOW))
    snapshot = copy.deepcopy(ev)
    summary = probe_summary(ev, opportunity_id="opp_1", title="T", now=NOW)
    lifecycle = evaluate_probe(ev, now=NOW)
    assert ev == snapshot  # read-only
    assert summary["state"] == lifecycle["state"]


# --- parent integration: validated probe satisfies commercial-required ------------
def test_probe_satisfied_passes_commercial_required_gate():
    items = [_item(n, TEXTS[n - 1], f"user-{n}") for n in (1, 2)]
    record, gap = _verify(items, commercial_required=True, probe_commercial_satisfied=True)
    assert gap == "" and record["commercial"]["probe_satisfied"] is True


# --- parent integration: boardroom probe stage kill/extend transitions ------------
def _orch(tmp_path, opp):
    settings = Settings(AVC_ROOT_DIR=tmp_path, AVC_STATE_DIR=tmp_path / "state",
                        AVC_DOCS_DIR=tmp_path / "docs",
                        AVC_EMAIL_CAPTURE_ENDPOINT="https://formspree.io/f/test123",
                        GITHUB_REPO_SLUG="axerex12/autonomous-venture-corp", AVC_DRY_RUN=False)
    store = StateStore(settings.resolved_state_dir, settings.resolved_docs_dir)
    treasury = TreasuryManager(store, settings.allowed_vendors)
    telegram = TelegramController(bot_token="", chat_id="", state_store=store, treasury=treasury)
    orch = BoardroomOrchestrator(settings=settings, state_store=store, llm=MockLLMClient(),
                                 treasury=treasury, telegram=telegram)
    store.upsert_opportunity(opp)
    return store, orch


def _probe_opp(evidence):
    base = {"verified": {"pain_quotes": [{
        "source_id": "hn-1", "sentence_id": "hn-1#s1", "quote": TEXTS[0],
        "author": "user-1", "url": "https://news.ycombinator.com/item?id=1",
        "synthetic": False}], "competitors": []},
        "probe": {"eligible": True, "waitlist_target": 5},
        "probe_page": {"status": "live", "path": "docs/probes/x/index.html", "slug": "x",
                       "url": "https://owner.github.io/r/probes/x/",
                       "created_at": (NOW - timedelta(days=20)).isoformat(),
                       "waitlist_target": 5}}
    base.update(evidence)
    return OpportunityRecord(opportunity_id="opp_abcd1234", title="Invoice Matcher",
                             venture_type=VentureType.DIGITAL_PRODUCT, thesis="A matcher.",
                             status="probing", evidence=base)


def _verdict_request(store, reply, key="probe_verdict:opp_abcd1234"):
    store.upsert_human_request(HumanRequest(
        request_id="req_probe1", dedupe_key=key, category=HumanRequestCategory.APPROVAL,
        title="Probe verdict", why_needed="w", instructions="i",
        status=HumanRequestStatus.RESOLVED, human_reply=reply, resolved_at=NOW))


def test_boardroom_kill_stops_probing(tmp_path):
    store, orch = _orch(tmp_path, _probe_opp({}))
    _verdict_request(store, "kill it")
    orch._run_probe_page_stage()
    opp = store.load_opportunities()[0]
    assert opp.status == "expired"
    assert opp.evidence["probe_lifecycle"]["state"] == "probe_rejected"


def test_boardroom_extend_rearms_verdict_request(tmp_path):
    store, orch = _orch(tmp_path, _probe_opp({}))
    _verdict_request(store, "yes, extend")
    orch._run_probe_page_stage()
    opp = store.load_opportunities()[0]
    assert opp.status == "probing"
    assert opp.evidence.get("probe_decision_history")  # extend consumed, window advanced
    keys = {r.dedupe_key for r in store.load_human_requests()}
    assert any(k.endswith(":r2") for k in keys) or opp.evidence["probe_summary"][
        "verdict_dedupe_key"].endswith(":r2")


# --- parent integration: BUILD_CORE spec gate runs before specialists -------------
def test_build_core_gate_before_specialists_and_bounded_retry(tmp_path):
    opp = _probe_opp({})
    store, orch = _orch(tmp_path, opp)
    venture = VentureRecord(
        venture_id="ven_1", title="Invoice Matcher", venture_type=VentureType.DIGITAL_PRODUCT,
        phase=VenturePhase.BUILD_CORE, status=VentureStatus.BUILDING, thesis="t",
        artifact_dir=str(tmp_path / "art"), metadata={})
    calls = []
    orch._run_stage_specialists = lambda *a, **k: calls.append(1) or ("", [])
    plugin = orch.registry.get(VentureType.DIGITAL_PRODUCT)
    for _ in range(3):
        ok, venture, note = orch._advance_single_phase(plugin, venture, None, "")
        assert not ok and "Spec gate blocked" in note
    assert calls == []  # no specialist LLM calls burned on a blocked venture
    assert venture.status == VentureStatus.AWAITING_HUMAN  # paused at retry cap
    assert venture.metadata["spec_blocked_paused"] is True
