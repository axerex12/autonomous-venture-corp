"""vNext Batch 3 completion: commercial ProductSpec fields, structured
capability->acceptance-test mapping, and the blocking spec gate on every
build path (multi-sprint BUILD_CORE and all single-shot/fallback plugins)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from avc.agents import (
    BuilderAgent,
    ProductSpec,
    SpecGateBlocked,
    spec_blocking_gaps,
    spec_missing_commercial_fields,
)
from avc.boardroom import BoardroomOrchestrator
from avc.config import Settings
from avc.llm import MockLLMClient
from avc.models import SprintMeeting, VenturePhase, VentureRecord, VentureStatus, VentureType
from avc.state import StateStore
from avc.telegram_bot import TelegramController
from avc.treasury import TreasuryManager
from avc.ventures import (
    DigitalProductPlugin,
    EcosystemPackPlugin,
    MicroSaaSPlugin,
    PolarPublisher,
    ShortVideoPlugin,
    WildcardExperimentPlugin,
    YouTubePublisher,
)
from avc.ventures.base import enforce_spec_gate

CAP = "export invoices to CSV"


def complete_spec(**overrides) -> ProductSpec:
    data = dict(
        product_name="Invoice Exporter",
        tagline="Accountant-ready CSV in minutes",
        target_audience="bookkeepers",
        features=[CAP, "saved export presets"],
        acceptance_criteria=["CSV downloads with one row per invoice"],
        promised_capabilities=[CAP],
        buyer="Solo bookkeepers who bill clients monthly",
        end_user="The same bookkeeper at month-end close",
        problem_workflow="Month-end close: invoices must reach the accountant as clean CSV",
        current_alternatives=["Spreadsheet copy-paste", "General-purpose AI chat"],
        existing_spending="About 3 hours of manual reformatting every month",
        defensible_reason_to_buy=(
            "Maps this firm's invoice schema to accountant-ready CSV that generic AI exports get wrong"
        ),
        measurable_outcome="Exports 500 invoices in under 2 minutes",
        pricing_model="One-time purchase",
        distribution_channel="Bookkeeper communities",
        supporting_evidence_ids=["ev_1"],
        capability_acceptance_tests=[
            {
                "capability": CAP,
                "acceptance_test": "Load 3 invoices and click Export CSV",
                "expected_result": "CSV downloads with 3 invoice rows",
                "verification_method": "Automated browser journey inspecting the downloaded file",
            }
        ],
    )
    data.update(overrides)
    return ProductSpec(**data)


def test_complete_spec_passes_gate():
    spec = complete_spec()
    assert spec_blocking_gaps(spec, [CAP]) == []
    assert spec_missing_commercial_fields(spec) == []
    venture = VentureRecord(venture_id="ven_ok", title="X", venture_type=VentureType.DIGITAL_PRODUCT)
    assert enforce_spec_gate(venture, spec, [CAP]) is spec
    assert venture.metadata["spec_blocking_gaps"] == []


@pytest.mark.parametrize(
    "overrides,needle",
    [
        ({"buyer": ""}, "buyer"),
        ({"buyer": "unknown"}, "buyer"),
        ({"buyer": "everyone"}, "buyer"),
        ({"defensible_reason_to_buy": ""}, "defensible reason"),
        ({"defensible_reason_to_buy": "uses AI"}, "generic"),
        ({"defensible_reason_to_buy": "AI-powered modern interface"}, "generic"),
        ({"measurable_outcome": ""}, "measurable outcome"),
        ({"measurable_outcome": "saves time and feels great"}, "not measurable"),
        ({"acceptance_criteria": []}, "acceptance criteria"),
        ({"capability_acceptance_tests": []}, "capability-to-acceptance-test"),
        (
            {"capability_acceptance_tests": [
                {"capability": "unrelated feature", "acceptance_test": "click it",
                 "expected_result": "works", "verification_method": "browser journey"}]},
            "no mapped acceptance test",
        ),
        (
            {"capability_acceptance_tests": [
                {"capability": CAP, "acceptance_test": "", "expected_result": "",
                 "verification_method": ""}]},
            "no acceptance test",
        ),
    ],
)
def test_missing_critical_fields_block_building(overrides, needle):
    spec = complete_spec(**overrides)
    gaps = spec_blocking_gaps(spec, [CAP])
    assert any(needle in g for g in gaps), gaps
    venture = VentureRecord(venture_id="ven_bad", title="X", venture_type=VentureType.DIGITAL_PRODUCT)
    with pytest.raises(SpecGateBlocked):
        enforce_spec_gate(venture, spec, [CAP])
    assert venture.metadata["spec_blocking_gaps"] == gaps


def test_missing_noncritical_commercial_fields_surfaced_not_blocking():
    spec = complete_spec(end_user="", existing_spending="", supporting_evidence_ids=[])
    assert spec_blocking_gaps(spec, [CAP]) == []
    assert spec_missing_commercial_fields(spec) == [
        "end_user", "existing_spending", "supporting_evidence_ids",
    ]


def test_old_persisted_spec_json_still_loads_and_blocks():
    old = json.dumps({
        "product_name": "Legacy", "tagline": "t", "price_cents": 1200,
        "target_audience": "bookkeepers", "features": [CAP],
        "file_layout": ["index.html"], "acceptance_criteria": ["CSV downloads"],
    })
    spec = ProductSpec.model_validate_json(old)  # back-compat: loads fine
    assert spec.buyer == "" and spec.capability_acceptance_tests == []
    gaps = spec_blocking_gaps(spec, [CAP])  # ...but cannot build until completed
    assert any("buyer" in g for g in gaps)
    assert any("capability-to-acceptance-test" in g for g in gaps)


class _CapturingLLM:
    def __init__(self, spec: ProductSpec) -> None:
        self.spec = spec
        self.prompt = ""

    def generate_structured(self, *, system_instruction, prompt, response_model, fast=False):
        self.prompt = prompt
        return self.spec


def test_create_product_spec_prompt_and_unknown_normalisation():
    llm = _CapturingLLM(complete_spec(
        buyer="unknown", existing_spending="TBD", supporting_evidence_ids=["ev_1", "ev_invented"],
    ))
    spec = BuilderAgent(llm).create_product_spec(
        "T", "thesis", 1200, promised_capabilities=[CAP], supporting_evidence_ids=["ev_1"],
    )
    for field in ("buyer", "end_user", "problem_workflow", "current_alternatives",
                  "existing_spending", "defensible_reason_to_buy", "measurable_outcome",
                  "pricing_model", "distribution_channel", "supporting_evidence_ids",
                  "capability_acceptance_tests"):
        assert field in llm.prompt
    assert "NEVER invent" in llm.prompt
    assert spec.buyer == "" and spec.existing_spending == ""  # explicit unknown, not filler
    assert spec.supporting_evidence_ids == ["ev_1"]  # invented id dropped
    assert spec.promised_capabilities == [CAP]
    assert any("buyer" in g for g in spec_blocking_gaps(spec, [CAP]))


class _IncompleteSpecBuilder:
    """Spec generation returns an incomplete spec; any blueprint/code
    generation is a gate bypass and fails the test."""

    llm = None

    def create_product_spec(self, **kwargs):
        return ProductSpec(product_name="X", tagline="t", target_audience="someone",
                           features=["dashboard"], acceptance_criteria=["works"])

    def __getattr__(self, name):
        def _bypass(*args, **kwargs):
            raise AssertionError(f"code generation reached via {name} despite spec gate")
        return _bypass


def _plugins(tmp_path: Path):
    store = StateStore(tmp_path / "state", tmp_path / "docs")
    builder, growth = _IncompleteSpecBuilder(), object()
    polar = PolarPublisher(access_token="", dry_run=True)
    return {
        VentureType.DIGITAL_PRODUCT: DigitalProductPlugin(
            state_store=store, builder=builder, growth=growth, publisher=polar,
            enable_playwright=False),
        VentureType.WILDCARD_EXPERIMENT: WildcardExperimentPlugin(
            state_store=store, builder=builder, growth=growth, enable_playwright=False),
        VentureType.ECOSYSTEM_PACK: EcosystemPackPlugin(
            state_store=store, builder=builder, growth=growth, publisher=polar),
        VentureType.MICRO_SAAS: MicroSaaSPlugin(
            state_store=store, builder=builder, growth=growth, publisher=polar),
        VentureType.SHORT_VIDEO: ShortVideoPlugin(
            state_store=store, builder=builder, growth=growth,
            publisher=YouTubePublisher(client_id="", client_secret="", refresh_token="", dry_run=True)),
    }


@pytest.mark.parametrize("vtype", list(VentureType))
def test_every_fallback_build_path_blocked_by_spec_gate(tmp_path: Path, vtype):
    plugin = _plugins(tmp_path)[vtype]
    venture = VentureRecord(
        venture_id=f"ven_{vtype.value}", title="X", venture_type=vtype,
        thesis="thesis", price_cents=1200,
        metadata={"demand_evidence": {"product_fit": {"capabilities": [CAP]}}},
    )
    with pytest.raises(SpecGateBlocked) as excinfo:
        plugin.build(venture)
    assert any("buyer" in g for g in excinfo.value.gaps)
    assert venture.metadata["spec_blocking_gaps"] == excinfo.value.gaps
    # spec persisted for inspection, with unknowns explicit
    spec_json = json.loads((Path(venture.artifact_dir) / "spec.json").read_text(encoding="utf-8"))
    assert spec_json["buyer"] == ""


def test_fallback_build_with_complete_spec_persists_mapping(tmp_path: Path):
    store = StateStore(tmp_path / "state", tmp_path / "docs")
    llm = MockLLMClient()
    plugin = EcosystemPackPlugin(
        state_store=store, builder=BuilderAgent(llm), growth=_GrowthStub(),
        publisher=PolarPublisher(access_token="", dry_run=True),
    )
    venture = VentureRecord(
        venture_id="ven_eco_ok", title="TabGuard", venture_type=VentureType.ECOSYSTEM_PACK,
        thesis="Save browser sessions", price_cents=1900,
    )
    built = plugin.build(venture)
    assert built.spec["buyer"]
    assert built.spec["capability_acceptance_tests"]
    assert built.metadata["spec_blocking_gaps"] == []


class _GrowthStub:
    def create_growth_kit(self, **kwargs):
        from avc.agents import GrowthKit
        return GrowthKit(seo_title="t", sales_copy="copy", social_posts=[], keywords=[])


def _orch(tmp_path: Path) -> tuple[StateStore, BoardroomOrchestrator]:
    settings = Settings(
        AVC_DRY_RUN=True, AVC_MULTI_SPRINT_MODE=True, AVC_ENABLE_PLAYWRIGHT_CHECK=False,
        AVC_ROOT_DIR=tmp_path, AVC_STATE_DIR=tmp_path / "state",
        AVC_DOCS_DIR=tmp_path / "docs", AVC_DRY_RUN_SANDBOX=tmp_path,
    )
    store = StateStore(settings.resolved_state_dir, settings.resolved_docs_dir)
    treasury = TreasuryManager(store, settings.allowed_vendors)
    tg = TelegramController(bot_token="", chat_id="", state_store=store, treasury=treasury)
    return store, BoardroomOrchestrator(
        settings=settings, state_store=store, llm=MockLLMClient(),
        treasury=treasury, telegram=tg,
    )


def test_boardroom_build_core_blocked_even_with_mock_llm(tmp_path: Path):
    """Deterministic gate is unconditional: no cross-model review, mock LLM."""
    store, orch = _orch(tmp_path)
    plugin = orch.registry.get(VentureType.DIGITAL_PRODUCT)
    venture = VentureRecord(
        venture_id="ven_core_blocked", title="X", venture_type=VentureType.DIGITAL_PRODUCT,
        thesis="thesis", status=VentureStatus.BUILDING, phase=VenturePhase.BUILD_CORE,
        spec=complete_spec(buyer="").model_dump(mode="json"),
        metadata={"demand_evidence": {"product_fit": {"capabilities": [CAP]}}},
    )
    venture.artifact_dir = str(store.venture_artifact_dir(venture.venture_id))
    ok, venture, msg = orch._advance_single_phase(
        plugin, venture, SprintMeeting(sprint_id="spr_1"), ""
    )
    assert ok is False
    assert "buyer" in msg
    assert venture.phase == VenturePhase.BUILD_CORE  # not advanced, no code generated
    assert not (Path(venture.artifact_dir) / "index.html").exists()


def test_boardroom_repair_and_publish_blocked_without_gated_spec(tmp_path: Path):
    store, orch = _orch(tmp_path)
    plugin = orch.registry.get(VentureType.DIGITAL_PRODUCT)
    venture = VentureRecord(
        venture_id="ven_no_spec", title="X", venture_type=VentureType.DIGITAL_PRODUCT,
        thesis="thesis", status=VentureStatus.QA_REJECTED,
    )
    assert orch._try_repair(plugin, venture, static_errors=[], qa_feedback="",
                             blocking_issues=[]) is None
    assert "no ProductSpec" in venture.qa_feedback
    assert orch._spec_gate_gap(venture).startswith("no ProductSpec")


def test_qa_payload_carries_capability_mapping(tmp_path: Path):
    store, orch = _orch(tmp_path)
    venture = VentureRecord(
        venture_id="ven_qa", title="X", venture_type=VentureType.DIGITAL_PRODUCT,
        spec=complete_spec().model_dump(mode="json"),
    )
    payload = json.loads(orch._build_qa_payload(venture))
    assert payload["product_spec"]["buyer"] == complete_spec().buyer
    assert payload["product_spec"]["capability_acceptance_tests"][0]["capability"] == CAP
