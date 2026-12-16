"""Gemini blockers 1-3 (spec gate) regression tests.

Blocker 1: capability coverage matched spec.promised_capabilities against
itself (paths overwrite it with the mandatory list), so coverage was dead.
Blocker 2: all 5 fallback build() paths discarded the gated ProductSpec;
builders never saw spec/capability_acceptance_tests and review_spec never ran.
Blocker 3: half-empty capability_acceptance_tests passed (and instead of or)
and _capability_matches substring-matched "to"/"a".

The fallback tests exercise the real plugin.build() entry points with a
recording mock LLM, asserting call order (spec -> review_spec -> blueprint),
that the gated spec reaches the blueprint prompt, and that blocked specs
never reach review or blueprint generation.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from test_vnext_batch3_spec_gate import CAP, _GrowthStub, complete_spec

from avc.agents import BuilderAgent, SpecGateBlocked, SpecReviewNote, spec_blocking_gaps
from avc.builder_loop import BuilderToolAction, IterativeBuilderLoop
from avc.llm import MOCK_PRODUCT_CAPABILITIES, MockLLMClient
from avc.models import GPUJob, GPUJobStatus, VentureRecord, VentureStatus, VentureType
from avc.state import StateStore
from avc.ventures import (
    DigitalProductPlugin,
    EcosystemPackPlugin,
    MicroSaaSPlugin,
    PolarPublisher,
    ShortVideoPlugin,
    WildcardExperimentPlugin,
    YouTubePublisher,
)

BLUEPRINT_MODELS = {
    VentureType.DIGITAL_PRODUCT: "DigitalProductBlueprint",
    VentureType.WILDCARD_EXPERIMENT: "WildcardExperimentBlueprint",
    VentureType.ECOSYSTEM_PACK: "EcosystemPackBlueprint",
    VentureType.MICRO_SAAS: "MicroSaaSBlueprint",
    VentureType.SHORT_VIDEO: "ShortVideoBlueprint",
}


class RecordingLLM(MockLLMClient):
    """Mock LLM that records (response_model, prompt) for every call."""

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self.calls: list[tuple[str, str]] = []

    def generate_structured(self, *, system_instruction, prompt, response_model, fast=False):
        self.calls.append((response_model.__name__, prompt))
        return super().generate_structured(
            system_instruction=system_instruction, prompt=prompt,
            response_model=response_model, fast=fast,
        )

    def models_called(self) -> list[str]:
        return [name for name, _ in self.calls]

    def prompt_for(self, model: str) -> str:
        return next(prompt for name, prompt in self.calls if name == model)


class RejectingReviewLLM(RecordingLLM):
    def generate_structured(self, *, system_instruction, prompt, response_model, fast=False):
        if response_model.__name__ == "SpecReviewNote":
            self.calls.append((response_model.__name__, prompt))
            return SpecReviewNote(approved=False, blocking_gaps=["review says no"])
        return super().generate_structured(
            system_instruction=system_instruction, prompt=prompt,
            response_model=response_model, fast=fast,
        )


def _plugin(tmp_path: Path, vtype: VentureType, builder) -> object:
    store = StateStore(tmp_path / "state", tmp_path / "docs")
    polar = PolarPublisher(access_token="", dry_run=True)
    plugins = {
        VentureType.DIGITAL_PRODUCT: DigitalProductPlugin(
            state_store=store, builder=builder, growth=_GrowthStub(),
            publisher=polar, enable_playwright=False),
        VentureType.WILDCARD_EXPERIMENT: WildcardExperimentPlugin(
            state_store=store, builder=builder, growth=_GrowthStub(),
            enable_playwright=False),
        VentureType.ECOSYSTEM_PACK: EcosystemPackPlugin(
            state_store=store, builder=builder, growth=_GrowthStub(), publisher=polar),
        VentureType.MICRO_SAAS: MicroSaaSPlugin(
            state_store=store, builder=builder, growth=_GrowthStub(), publisher=polar),
        VentureType.SHORT_VIDEO: ShortVideoPlugin(
            state_store=store, builder=builder, growth=_GrowthStub(),
            publisher=YouTubePublisher(client_id="", client_secret="",
                                       refresh_token="", dry_run=True)),
    }
    return plugins[vtype]


def _venture(vtype: VentureType, capabilities) -> VentureRecord:
    return VentureRecord(
        venture_id=f"ven_{vtype.value}", title="X", venture_type=vtype,
        thesis="thesis", price_cents=1200,
        metadata={"demand_evidence": {"product_fit": {"capabilities": list(capabilities)}}},
    )


# --- Blocker 2: gated spec + review_spec reach every fallback builder ------

@pytest.mark.parametrize("vtype", list(VentureType))
def test_fallback_build_reviews_spec_then_passes_it_to_blueprint(tmp_path: Path, vtype):
    llm = RecordingLLM()
    plugin = _plugin(tmp_path, vtype, BuilderAgent(llm))
    venture = _venture(vtype, MOCK_PRODUCT_CAPABILITIES)

    plugin.build(venture)

    models = llm.models_called()
    blueprint = BLUEPRINT_MODELS[vtype]
    # spec generation, then QACriticAgent.review_spec, then blueprint
    assert models.index("ProductSpec") < models.index("SpecReviewNote") < models.index(blueprint)
    review_prompt = llm.prompt_for("SpecReviewNote")
    assert "capability_acceptance_tests" in review_prompt
    blueprint_prompt = llm.prompt_for(blueprint)
    # the gated spec itself (buyer, promised capabilities, acceptance tests)
    # is in the builder prompt, not just title/thesis
    assert "GATED ProductSpec" in blueprint_prompt
    assert "capability_acceptance_tests" in blueprint_prompt
    assert MOCK_PRODUCT_CAPABILITIES[0] in blueprint_prompt
    assert venture.spec["buyer"] in blueprint_prompt
    assert venture.spec["capability_acceptance_tests"][0]["acceptance_test"] in blueprint_prompt
    assert venture.metadata["spec_review"]["approved"] is True
    assert "Implement all promised capabilities cleanly" in blueprint_prompt  # review guidance
    assert venture.metadata["spec_blocking_gaps"] == []


@pytest.mark.parametrize("vtype", list(VentureType))
def test_fallback_build_blocked_by_review_never_reaches_blueprint(tmp_path: Path, vtype):
    llm = RejectingReviewLLM()
    plugin = _plugin(tmp_path, vtype, BuilderAgent(llm))
    venture = _venture(vtype, MOCK_PRODUCT_CAPABILITIES)

    with pytest.raises(SpecGateBlocked) as excinfo:
        plugin.build(venture)

    assert "review says no" in excinfo.value.gaps
    assert BLUEPRINT_MODELS[vtype] not in llm.models_called()
    assert venture.metadata["spec_blocking_gaps"] == excinfo.value.gaps


def test_short_video_gpu_completion_still_reviews_spec(tmp_path: Path):
    llm = RecordingLLM()
    plugin = _plugin(tmp_path, VentureType.SHORT_VIDEO, BuilderAgent(llm))
    store = plugin.state_store
    store.upsert_gpu_job(GPUJob(
        job_id="gpu_done", venture_id="ven_short_video", job_type="short_video_render",
        status=GPUJobStatus.COMPLETED, spec_path="render_spec.json",
        output_path=str(tmp_path / "final.mp4"),
    ))
    venture = _venture(VentureType.SHORT_VIDEO, [CAP])
    venture.gpu_job_id = "gpu_done"
    venture.spec = complete_spec().model_dump(mode="json")

    built = plugin.build(venture)

    assert built.status == VentureStatus.QA_REVIEW
    assert "SpecReviewNote" in llm.models_called()
    assert "ShortVideoBlueprint" not in llm.models_called()


def test_builder_loop_prompt_carries_capability_acceptance_tests(tmp_path: Path):
    prompts: list[str] = []

    class _FinishLLM:
        def generate_structured(self, *, system_instruction, prompt, response_model, fast=False):
            prompts.append(prompt)
            return BuilderToolAction(action="finish", summary="done")

    result = IterativeBuilderLoop(llm=_FinishLLM(), max_steps=1).run(
        artifact_dir=tmp_path / "art", spec=complete_spec(), thesis="thesis",
    )
    assert result["steps_used"] == 1
    assert "capability_acceptance_tests" in prompts[0]
    assert "Load 3 invoices and click Export CSV" in prompts[0]
    assert "CSV downloads with 3 invoice rows" in prompts[0]


# --- Blocker 1: coverage must come from features, not promised itself ------

class _UncoveredSpecBuilder:
    """Complete spec except features do not cover the promised capability.
    Any blueprint generation is a gate bypass."""

    def __init__(self, llm) -> None:
        self.llm = llm

    def create_product_spec(self, **kwargs):
        return complete_spec(features=["dashboard", "settings page"])

    def __getattr__(self, name):
        def _bypass(*args, **kwargs):
            raise AssertionError(f"blueprint generation reached via {name} despite spec gate")
        return _bypass


@pytest.mark.parametrize("vtype", list(VentureType))
def test_fallback_build_blocked_when_features_do_not_cover_capability(tmp_path: Path, vtype):
    llm = RecordingLLM()
    plugin = _plugin(tmp_path, vtype, _UncoveredSpecBuilder(llm))
    venture = _venture(vtype, [CAP])

    with pytest.raises(SpecGateBlocked) as excinfo:
        plugin.build(venture)

    assert any("not covered by spec features" in g and CAP in g for g in excinfo.value.gaps)
    # deterministic gate fires first: no review, no blueprint
    assert llm.models_called() == []


def test_coverage_ignores_promised_capabilities_self_match():
    spec = complete_spec(features=["saved export presets"])
    assert spec.promised_capabilities == [CAP]  # would self-match before the fix
    gaps = spec_blocking_gaps(spec, [CAP])
    assert any("not covered by spec features" in g for g in gaps)
    # a feature that genuinely covers the capability still passes
    assert spec_blocking_gaps(complete_spec(features=["Export invoices to CSV file"]), [CAP]) == []


# --- Blocker 3: incomplete acceptance tests + short-token matching ---------

@pytest.mark.parametrize(
    "entry",
    [
        {"capability": CAP, "acceptance_test": "Load 3 invoices and click Export CSV",
         "expected_result": "", "verification_method": "browser journey"},
        {"capability": CAP, "acceptance_test": "",
         "expected_result": "CSV downloads with 3 invoice rows",
         "verification_method": "browser journey"},
        {"capability": CAP, "acceptance_test": "unknown",
         "expected_result": "CSV downloads", "verification_method": "browser journey"},
    ],
)
def test_half_empty_capability_acceptance_test_blocks(entry):
    gaps = spec_blocking_gaps(complete_spec(capability_acceptance_tests=[entry]), [CAP])
    assert any("both acceptance_test and expected_result are required" in g for g in gaps), gaps


@pytest.mark.parametrize("feature", ["to", "a", "export", "csv", "invoices"])
def test_short_or_single_word_feature_does_not_cover_capability(feature):
    gaps = spec_blocking_gaps(complete_spec(features=[feature]), [CAP])
    assert any("not covered by spec features" in g for g in gaps), gaps


def test_short_token_acceptance_entry_does_not_map_capability():
    entry = {"capability": "to", "acceptance_test": "click it",
             "expected_result": "works", "verification_method": "browser journey"}
    gaps = spec_blocking_gaps(complete_spec(capability_acceptance_tests=[entry]), [CAP])
    assert any("no mapped acceptance test" in g for g in gaps), gaps


# --- Non-blocking: measurable word boundaries, padded weak differentiation -

@pytest.mark.parametrize(
    "outcome", ["hourly updates feel great", "secondhand reports feel great",
                "a percentage-ish improvement in vibes"]
)
def test_measurable_outcome_requires_word_boundary_unit(outcome):
    gaps = spec_blocking_gaps(complete_spec(measurable_outcome=outcome), [CAP])
    assert any("not measurable" in g for g in gaps), gaps


@pytest.mark.parametrize(
    "outcome", ["one clean export per month-end close", "month-end close in under an hour",
                "zero manual reformatting steps"]
)
def test_measurable_outcome_with_real_unit_passes(outcome):
    assert spec_blocking_gaps(complete_spec(measurable_outcome=outcome), [CAP]) == []


def test_padded_weak_differentiation_still_blocks():
    reason = ("Uses AI and has a chatbot with a modern interface, many features, "
              "looks polished and is easy to use for everyone everywhere")
    assert len(reason) > 60  # bypassed the old length-capped check
    gaps = spec_blocking_gaps(complete_spec(defensible_reason_to_buy=reason), [CAP])
    assert any("generic" in g for g in gaps), gaps


def test_specific_reason_mentioning_weak_phrase_passes():
    reason = ("Maps this firm's invoice schema to accountant-ready CSV that generic AI "
              "exports get wrong, and is easy to use")
    assert spec_blocking_gaps(complete_spec(defensible_reason_to_buy=reason), [CAP]) == []
