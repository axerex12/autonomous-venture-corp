"""AVC vNext round-4: boardroom/builder_loop fixes.

A. Resumable single-shot ventures: a spec.json-only artifact dir triggers a
   rebuild (not a QA resume/skip); plugin.build is called with a signature
   the plugin actually accepts (ShortVideoPlugin.build has no playbook_text);
   SpecGateBlocked from that build pauses the venture immediately;
   _spec_block_cleared is checked before the status filter so a paused
   (AWAITING_HUMAN) venture can un-pause back into the resumable finder.
B. QA payload: no file_previews duplication of source_files; a Dockerfile
   dropped for budget marks inspection incomplete.
C. Builder loop: venture_type / require_playwright plumbing (loop + callers).
D. Repair forwards the persisted spec; merge_external_evidence schema
   validation matches ingestion (fetched_at required, ISO or epoch).
No live calls; MockLLM + tmp state only.
"""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from avc.agents import SpecGateBlocked
from avc.boardroom import BoardroomOrchestrator
from avc.builder_loop import BuilderToolAction, IterativeBuilderLoop
from avc.config import Settings
from avc.llm import MockLLMClient
from avc.models import (
    SprintMeeting, VenturePhase, VentureRecord, VentureStatus, VentureType,
)
from avc.state import StateStore
from avc.telegram_bot import TelegramController
from avc.treasury import TreasuryManager

from test_vnext_batch3_spec_gate import complete_spec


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


def _venture(tmp_path, venture_type=VentureType.MICRO_SAAS, **kw):
    kw.setdefault("status", VentureStatus.BUILDING)
    kw.setdefault("phase", VenturePhase.BUILD_CORE)
    return VentureRecord(
        venture_id="ven_1", title="Invoice Matcher", venture_type=venture_type,
        thesis="t", artifact_dir=str(tmp_path / "art"), metadata={}, **kw)


class _NoPlaybookPlugin:
    """ShortVideoPlugin-shaped build(): no playbook_text parameter."""

    def __init__(self, exc=None):
        self.calls = 0
        self.exc = exc

    def build(self, venture):
        self.calls += 1
        if self.exc is not None:
            raise self.exc
        venture.status = VentureStatus.QA_REVIEW
        return venture


# --- A. resumable venture ----------------------------------------------------

def test_has_built_artifacts_requires_real_product_files(tmp_path):
    art = tmp_path / "art"
    art.mkdir()
    venture = _venture(tmp_path)
    assert BoardroomOrchestrator._has_built_artifacts(venture) is False
    (art / "spec.json").write_text("{}", encoding="utf-8")
    (art / "growth_kit.json").write_text("{}", encoding="utf-8")
    (art / "README.md").write_text("# readme", encoding="utf-8")
    (art / "guide.md").write_text("# guide", encoding="utf-8")
    assert BoardroomOrchestrator._has_built_artifacts(venture) is False
    (art / "index.html").write_text("", encoding="utf-8")  # empty != built
    assert BoardroomOrchestrator._has_built_artifacts(venture) is False
    (art / "index.html").write_text("<h1>app</h1>", encoding="utf-8")
    assert BoardroomOrchestrator._has_built_artifacts(venture) is True


def test_has_built_artifacts_bundle_path_counts(tmp_path):
    venture = _venture(tmp_path)
    bundle = tmp_path / "bundle.zip"
    bundle.write_bytes(b"PK\x03\x04payload")
    venture.bundle_path = str(bundle)
    assert BoardroomOrchestrator._has_built_artifacts(venture) is True


def test_resume_spec_only_dir_triggers_build_without_playbook_kwarg(tmp_path):
    store, orch = _orch(tmp_path)
    art = tmp_path / "art"
    art.mkdir()
    (art / "spec.json").write_text(
        complete_spec().model_dump_json(), encoding="utf-8")
    venture = _venture(tmp_path, VentureType.SHORT_VIDEO)
    store.upsert_venture(venture)
    plugin = _NoPlaybookPlugin()
    orch._validate_and_qa_with_repairs = (
        lambda p, v, s, run_qa_critic=True: (False, v, None))
    outcome = orch._resume_single_shot_venture(
        plugin, venture, SprintMeeting(sprint_id="s1"), "playbook")
    assert plugin.calls == 1  # built, not resumed/skipped into QA
    assert "QA rejected resumed" in outcome


def test_resume_built_artifacts_skip_build(tmp_path):
    store, orch = _orch(tmp_path)
    art = tmp_path / "art"
    art.mkdir()
    (art / "index.html").write_text("<h1>app</h1>", encoding="utf-8")
    venture = _venture(tmp_path)
    store.upsert_venture(venture)
    plugin = _NoPlaybookPlugin()
    orch._validate_and_qa_with_repairs = (
        lambda p, v, s, run_qa_critic=True: (False, v, None))
    orch._resume_single_shot_venture(
        plugin, venture, SprintMeeting(sprint_id="s1"), "playbook")
    assert plugin.calls == 0


def test_resume_build_spec_gate_blocked_pauses_immediately(tmp_path):
    store, orch = _orch(tmp_path)
    art = tmp_path / "art"
    art.mkdir()
    (art / "spec.json").write_text(
        complete_spec(buyer="").model_dump_json(), encoding="utf-8")
    venture = _venture(tmp_path, VentureType.SHORT_VIDEO)
    store.upsert_venture(venture)
    plugin = _NoPlaybookPlugin(exc=SpecGateBlocked(["buyer missing"]))
    orch._validate_and_qa_with_repairs = (
        lambda p, v, s, run_qa_critic=True: pytest.fail("QA must not run"))
    outcome = orch._resume_single_shot_venture(
        plugin, venture, SprintMeeting(sprint_id="s1"), "playbook")
    assert "Spec gate blocked" in outcome
    stored = store.load_ventures()[0]
    assert stored.status == VentureStatus.AWAITING_HUMAN
    assert stored.metadata["spec_blocked_paused"] is True
    assert [r for r in store.load_human_requests()
            if r.dedupe_key == "spec_blocked:ven_1"]


def test_resumable_finder_unpauses_changed_spec_before_status_filter(tmp_path):
    store, orch = _orch(tmp_path)
    orch._approval_gap = lambda v: ""  # isolate the spec gate
    venture = _venture(
        tmp_path, status=VentureStatus.AWAITING_HUMAN,
        spec=complete_spec().model_dump(mode="json"))
    venture.metadata.update({
        "spec_blocked_paused": True, "spec_blocked": True,
        "spec_blocked_fingerprint": "stale-fingerprint",
        "spec_blocked_prev_status": VentureStatus.BUILDING.value,
    })
    store.upsert_venture(venture)
    found = orch._find_resumable_single_shot_venture()
    assert found is not None and found.venture_id == "ven_1"
    assert found.status == VentureStatus.BUILDING
    assert "spec_blocked_paused" not in found.metadata


def test_resumable_finder_keeps_unchanged_spec_paused(tmp_path):
    store, orch = _orch(tmp_path)
    orch._approval_gap = lambda v: ""
    venture = _venture(
        tmp_path, status=VentureStatus.AWAITING_HUMAN,
        spec=complete_spec().model_dump(mode="json"))
    venture.metadata.update({
        "spec_blocked_paused": True, "spec_blocked": True,
        "spec_blocked_fingerprint": orch._spec_fingerprint(venture),
        "spec_blocked_prev_status": VentureStatus.BUILDING.value,
    })
    store.upsert_venture(venture)
    assert orch._find_resumable_single_shot_venture() is None


# --- B. QA payload -----------------------------------------------------------

def test_qa_payload_has_no_file_previews_duplication(tmp_path):
    _, orch = _orch(tmp_path)
    art = tmp_path / "art"
    art.mkdir()
    (art / "index.html").write_text("<h1>App</h1>", encoding="utf-8")
    (art / "app.js").write_text("console.log(1)", encoding="utf-8")
    (art / "Dockerfile").write_text("FROM python:3.12\n", encoding="utf-8")
    venture = _venture(tmp_path, spec=complete_spec().model_dump(mode="json"))
    payload = json.loads(orch._build_qa_payload(venture))
    assert "file_previews" not in payload
    assert "".join(s["text"] for s in payload["source_files"]["index.html"]) \
        == "<h1>App</h1>"
    assert "Dockerfile" in payload["source_files"]
    assert payload["inspection_complete"] is True


def test_qa_payload_dockerfile_over_budget_marks_inspection_incomplete(tmp_path):
    _, orch = _orch(tmp_path)
    art = tmp_path / "art"
    art.mkdir()
    (art / "index.html").write_text("<h1>App</h1>", encoding="utf-8")
    (art / "Dockerfile").write_text("#" + "x" * 200_000, encoding="utf-8")
    venture = _venture(tmp_path, spec=complete_spec().model_dump(mode="json"))
    payload = json.loads(orch._build_qa_payload(venture))
    assert any(n["path"] == "Dockerfile" and "budget" in n["reason"]
               for n in payload["not_inspected"])
    assert payload["inspection_complete"] is False


# --- C. builder_loop plumbing ------------------------------------------------

class _FinishLLM:
    def generate_structured(self, **kw):
        return BuilderToolAction(action="finish", summary="done")


def _capture_loop_checks(monkeypatch):
    seen = {}

    def fake_validate(root, **kw):
        seen["validate"] = kw
        return SimpleNamespace(passed=True, errors=[], metrics={})

    def fake_acceptance(root, spec, **kw):
        seen["acceptance"] = kw
        return {"passed": True, "errors": []}

    monkeypatch.setattr("avc.builder_loop.validate_artifact_dir", fake_validate)
    monkeypatch.setattr("avc.builder_loop.run_acceptance_tests", fake_acceptance)
    return seen


def test_builder_loop_forwards_venture_type_and_require_playwright(
        tmp_path, monkeypatch):
    seen = _capture_loop_checks(monkeypatch)
    result = IterativeBuilderLoop(
        llm=_FinishLLM(), max_steps=1, enable_playwright=False, sandbox=None,
    ).run(artifact_dir=tmp_path / "art", spec=complete_spec(), thesis="t",
          venture_type="wildcard_experiment", require_playwright=True)
    assert result["last_validation_passed"] is True
    assert seen["acceptance"]["venture_type"] == "wildcard_experiment"
    assert seen["acceptance"]["require_browser"] is True
    assert seen["validate"]["require_playwright"] is True


def test_builder_loop_defaults_stay_digital_product(tmp_path, monkeypatch):
    seen = _capture_loop_checks(monkeypatch)
    IterativeBuilderLoop(llm=_FinishLLM(), max_steps=1).run(
        artifact_dir=tmp_path / "art", spec=complete_spec(), thesis="t")
    assert seen["acceptance"]["venture_type"] == "digital_product"
    assert seen["acceptance"]["require_browser"] is False


def test_plugin_callers_pass_venture_type_and_require_playwright(
        tmp_path, monkeypatch):
    """Wildcard/digital BUILD_CORE hand their own type + require_playwright
    to the loop instead of the loop assuming digital_product."""
    import avc.builder_loop as builder_loop_mod
    import avc.ventures.digital_product as digital_mod
    import avc.ventures.wildcard_experiment as wildcard_mod
    from avc.ventures import DigitalProductPlugin, WildcardExperimentPlugin

    captured = []

    class FakeLoop:
        def __init__(self, **kw):
            captured.append(("init", kw))

        def run(self, **kw):
            captured.append(("run", kw))
            return {"steps_used": 1, "files_written": [],
                    "last_validation_passed": True, "last_errors": []}

    monkeypatch.setattr(builder_loop_mod, "IterativeBuilderLoop", FakeLoop)
    ok = SimpleNamespace(passed=True, errors=[], metrics={})
    monkeypatch.setattr(digital_mod, "validate_artifact_dir",
                        lambda *a, **k: ok)
    monkeypatch.setattr(wildcard_mod, "validate_artifact_dir",
                        lambda *a, **k: ok)
    store = StateStore(tmp_path / "state", tmp_path / "docs")
    builder = SimpleNamespace(
        llm=MockLLMClient(),
        build_core_files=lambda **kw: SimpleNamespace(
            files={"index.html": "<h1>x</h1>"}))
    growth = SimpleNamespace()
    publisher = SimpleNamespace(dry_run=True)

    for plugin_cls, vtype, extra in (
        (DigitalProductPlugin, VentureType.DIGITAL_PRODUCT,
         {"publisher": publisher}),
        (WildcardExperimentPlugin, VentureType.WILDCARD_EXPERIMENT,
         {"dry_run": True}),
    ):
        captured.clear()
        plugin = plugin_cls(
            state_store=store, builder=builder, growth=growth,
            enable_playwright=False, require_playwright=True,
            enable_iterative_builder=True, **extra)
        venture = VentureRecord(
            venture_id=f"ven_{vtype.value}", title="T", venture_type=vtype,
            status=VentureStatus.BUILDING, phase=VenturePhase.BUILD_CORE,
            thesis="t", spec=complete_spec().model_dump(mode="json"))
        plugin.run_build_core_phase(venture)
        run_kw = dict(captured)["run"]
        init_kw = dict(captured)["init"]
        plumbing = {**init_kw, **run_kw}
        assert plumbing.get("venture_type") == vtype.value, vtype
        assert plumbing.get("require_playwright") is True, vtype


# --- D. repair spec forwarding + merge schema validation ---------------------

def test_repair_forwards_persisted_spec_when_venture_spec_empty(tmp_path):
    _, orch = _orch(tmp_path)
    art = tmp_path / "art"
    art.mkdir()
    (art / "spec.json").write_text(
        complete_spec().model_dump_json(), encoding="utf-8")
    venture = _venture(tmp_path)  # venture.spec == {} ; spec only on disk
    seen = {}

    class RepairPlugin:
        def repair(self, v, **feedback):
            seen["spec"] = v.spec
            return v

    repaired = orch._try_repair(
        RepairPlugin(), venture, static_errors=["boom"],
        qa_feedback="fix it", blocking_issues=["boom"])
    assert repaired is venture
    assert seen["spec"]["product_name"] == complete_spec().product_name
    assert seen["spec"]["capability_acceptance_tests"]


_ENTRY = {
    "quote": "a sufficiently long verbatim pain quote here",
    "url": "https://example.com/post", "author": "sam", "source": "claude",
}


def test_merge_external_evidence_requires_fetched_at_like_ingestion(tmp_path):
    store = StateStore(tmp_path / "state", tmp_path / "docs")
    # retrieved_at alone is skipped by external_evidence_items, so the merge
    # must refuse it instead of storing an entry ingestion will never use.
    with pytest.raises(ValueError, match="fetched_at"):
        store.merge_external_evidence(
            [{**_ENTRY, "retrieved_at": "2026-12-16T10:00:00+00:00"}])
    assert store.load_external_evidence() == []


def test_merge_external_evidence_accepts_epoch_fetched_at(tmp_path):
    store = StateStore(tmp_path / "state", tmp_path / "docs")
    # Ingestion (_created_at) accepts epoch seconds; merge must not refuse.
    ok = store.merge_external_evidence([{**_ENTRY, "fetched_at": 1765882800}])
    assert ok["added"] == 1
