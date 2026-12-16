"""Batch 7 round-2 blocker: record_outcome_lesson stamped
last_supported_at=utc_now() and forced status="active" on every re-derive,
so decay could never mark a derived lesson stale and retired lessons
un-retired on unchanged data. Fix: supported_at = max observed_at of the
supporting outcomes, advance/reactivate only on genuinely new/newer
support, skip the save when nothing changed, derive before decay in
boardroom _learning_context. Plus format_for_prompt rest[-0:] slice."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from avc.boardroom import BoardroomOrchestrator
from avc.config import Settings
from avc.intelligence.predictions import (
    ActualOutcomeRecord,
    ActualOutcomeStore,
    PredictionRecord,
    PredictionStore,
)
from avc.llm import MockLLMClient
from avc.models import CompanyPlaybook, PlaybookLesson, utc_now
from avc.playbook import PlaybookManager
from avc.state import StateStore
from avc.telegram_bot import TelegramController
from avc.treasury import TreasuryManager

NOW = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)


def _mgr(tmp_path: Path) -> PlaybookManager:
    store = StateStore(tmp_path / "state", tmp_path / "docs")
    store.ensure_dirs()
    return PlaybookManager(store)


def _orch(tmp_path: Path):
    settings = Settings(root_dir=tmp_path, dry_run=True,
                        github_repo_slug="owner/repo")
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


def _playbook_bytes(store: StateStore) -> bytes:
    return (store.state_dir / "playbook.json").read_bytes()


def _pred(venture_id: str, base: datetime) -> PredictionRecord:
    return PredictionRecord(
        venture_id=venture_id, prediction_id=f"pred-{venture_id}",
        venture_type="digital_product", expected_channel="hacker_news",
        evidence_level="existing_spend", is_simulated=False,
        created_at=base, recorded_at=base)


def _outcome(venture_id: str, observed: datetime, **kw) -> ActualOutcomeRecord:
    base = dict(venture_id=venture_id, outcome_id=f"out-{venture_id}",
                purchases=1, is_simulated=False, observed_at=observed)
    base.update(kw)
    return ActualOutcomeRecord(**base)


# --- production path: 120-day-old outcome decays stale ---------------------
def test_old_outcome_decays_stale_via_learning_context(tmp_path):
    orch, store = _orch(tmp_path)
    now = utc_now()
    pred_base = now - timedelta(days=150)
    observed = now - timedelta(days=120)  # past the 90-day stale window
    preds = PredictionStore(store.state_dir)
    outs = ActualOutcomeStore(store.state_dir)
    for i in range(3):
        preds.append(_pred(f"v{i}", pred_base), now=pred_base)
        outs.append(_outcome(f"v{i}", observed), now=observed)

    orch._learning_context()  # derive, then decay, in one sprint pass
    title = "Purchases observed: evidence level existing_spend"
    les = _lesson(orch.playbook, title)
    assert les.last_supported_at == observed  # evidence time, not now
    assert les.status == "stale"
    assert title not in orch.playbook.format_for_prompt()

    # Re-running the same sprint pass on unchanged data: still stale, and
    # the playbook file is not even re-saved.
    before = _playbook_bytes(store)
    orch._learning_context()
    orch._learning_context()
    assert _lesson(orch.playbook, title).status == "stale"
    assert _lesson(orch.playbook, title).last_supported_at == observed
    assert _playbook_bytes(store) == before

    # Genuinely newer support (new snapshots, same ventures) reactivates.
    fresh = now - timedelta(days=1)
    for i in range(3):
        outs.append(_outcome(f"v{i}", fresh, outcome_id=f"out2-v{i}",
                             purchases=2), now=fresh)
    orch._learning_context()
    les = _lesson(orch.playbook, title)
    assert les.status == "active"
    assert les.last_supported_at == fresh


# --- retired stays retired without new support ------------------------------
def test_retired_lesson_stays_retired_on_rederive(tmp_path):
    mgr = _mgr(tmp_path)
    preds = [_pred(f"v{i}", NOW) for i in range(3)]
    zero = [_outcome(f"v{i}", NOW + timedelta(days=30), purchases=0)
            for i in range(3)]
    mgr.derive_lessons_from_outcomes(preds, zero)
    title = "No purchases yet: evidence level existing_spend"
    assert _lesson(mgr, title).status == "active"
    assert _lesson(mgr, title).last_supported_at == NOW + timedelta(days=30)

    buyers = [_outcome(f"v{i}", NOW + timedelta(days=40),
                       outcome_id=f"out2-v{i}", purchases=2)
              for i in range(3)]
    mgr.derive_lessons_from_outcomes(preds, buyers)
    assert _lesson(mgr, title).status == "retired"

    # Re-deriving the identical outcomes must not un-retire it, must not
    # advance the purchases lesson's support stamp to now, and must not
    # re-save the playbook at all.
    before = _playbook_bytes(mgr.state_store)
    for _ in range(3):
        mgr.derive_lessons_from_outcomes(preds, buyers)
    assert _lesson(mgr, title).status == "retired"
    purchases = _lesson(
        mgr, "Purchases observed: evidence level existing_spend")
    assert purchases.last_supported_at == NOW + timedelta(days=40)
    assert _playbook_bytes(mgr.state_store) == before


def test_record_supported_at_advance_and_reactivate_rules(tmp_path):
    mgr = _mgr(tmp_path)
    old = NOW - timedelta(days=120)
    mgr.record_outcome_lesson(
        title="L", lesson="x", evidence_refs=["o1"], origin="observed",
        support_ids=["v1"], supported_at=old)
    assert _lesson(mgr, "L").last_supported_at == old  # not utc_now()
    mgr.apply_lesson_decay(now=NOW, stale_days=90)
    assert _lesson(mgr, "L").status == "stale"
    # identical re-record: stays stale, no save
    before = _playbook_bytes(mgr.state_store)
    mgr.record_outcome_lesson(
        title="L", lesson="x", evidence_refs=["o1"], origin="observed",
        support_ids=["v1"], supported_at=old)
    assert _lesson(mgr, "L").status == "stale"
    assert _playbook_bytes(mgr.state_store) == before
    # newer support for the same venture reactivates and advances the stamp
    mgr.record_outcome_lesson(
        title="L", lesson="x", evidence_refs=["o2"], origin="observed",
        support_ids=["v1"], supported_at=NOW - timedelta(days=1))
    les = _lesson(mgr, "L")
    assert les.status == "active"
    assert les.last_supported_at == NOW - timedelta(days=1)
    # an older supported_at never moves the stamp backwards
    mgr.record_outcome_lesson(
        title="L", lesson="x", evidence_refs=["o1"], origin="observed",
        support_ids=["v1"], supported_at=old)
    assert _lesson(mgr, "L").last_supported_at == NOW - timedelta(days=1)

    # retired: same support does not un-retire; new support id does
    mgr.record_outcome_lesson(
        title="R", lesson="y", evidence_refs=["o1"], origin="observed",
        support_ids=["v1"], supported_at=NOW)
    mgr.contradict_lesson("R", evidence_ref="v9")
    assert _lesson(mgr, "R").status == "retired"
    mgr.record_outcome_lesson(
        title="R", lesson="y", evidence_refs=["o1"], origin="observed",
        support_ids=["v1"], supported_at=NOW)
    assert _lesson(mgr, "R").status == "retired"
    mgr.record_outcome_lesson(
        title="R", lesson="y", evidence_refs=["o1", "o3"], origin="observed",
        support_ids=["v1", "v2"], supported_at=NOW)
    les = _lesson(mgr, "R")
    assert les.status == "active" and les.support_count == 2


# --- format_for_prompt rest[-0:] ---------------------------------------------
def test_format_for_prompt_principle_at_cap_keeps_no_rest(tmp_path):
    store = StateStore(tmp_path / "state", tmp_path / "docs")
    store.ensure_dirs()
    mgr = PlaybookManager(store)
    lessons = [PlaybookLesson(
        lesson_id=f"les_p{i}", category="deep_think", title=f"Principle {i}",
        lesson="demand evidence + competition gap + distribution channel",
        protected=True) for i in range(4)]
    lessons += [PlaybookLesson(
        lesson_id=f"les_r{i}", category="outcome", title=f"Rest {i}",
        lesson="x") for i in range(5)]
    store.save_playbook(CompanyPlaybook(lessons=lessons))
    text = mgr.format_for_prompt(max_lessons=3)
    assert "Rest " not in text  # rest[-0:] would have included all of them
    assert text.count("- [") == 3
    # and the normal case still fills up to the cap with recent rest lessons
    text = mgr.format_for_prompt(max_lessons=6)
    assert text.count("- [") == 6 and "Rest 4" in text
