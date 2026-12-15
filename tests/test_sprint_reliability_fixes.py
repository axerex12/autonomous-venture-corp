"""Regression tests for sprint reliability fixes:
1. CEO advance_venture targeting a postponed opp_* ID routes into the launch_venture demand gate.
2. HTTP 402 disables OpenAICompatibleProvider for the remainder of the sprint with zero extra HTTP calls.
3. OpenRouter uses max_attempts=1 while preserving its 35s timeout.
4. .github/workflows/sprint.yml pins actions to immutable 40-char SHAs.
"""

from __future__ import annotations

import re
from pathlib import Path

import httpx
import pytest
import yaml

from avc.agents import ResearchBrief
from avc.boardroom import BoardroomOrchestrator
from avc.config import Settings
from avc.llm import (
    MockLLMClient,
    MultiProviderLLMClient,
    OpenAICompatibleProvider,
    _is_exhausting_provider_error,
    build_free_llm_pool,
)
from avc.models import (
    BoardroomDecision,
    OpportunityRecord,
    SprintMeeting,
    VentureType,
)
from avc.research import LiveMarketDigest
from avc.state import StateStore
from avc.telegram_bot import TelegramController
from avc.treasury import TreasuryManager


def _orch(tmp_path: Path) -> tuple[StateStore, BoardroomOrchestrator]:
    settings = Settings(
        AVC_DRY_RUN=True,
        AVC_ROOT_DIR=tmp_path,
        AVC_STATE_DIR=tmp_path / "state",
        AVC_DOCS_DIR=tmp_path / "docs",
        AVC_DRY_RUN_SANDBOX=tmp_path,
    )
    store = StateStore(settings.resolved_state_dir, settings.resolved_docs_dir)
    treasury = TreasuryManager(store, settings.allowed_vendors)
    telegram = TelegramController(bot_token="", chat_id="", state_store=store, treasury=treasury)
    orch = BoardroomOrchestrator(
        settings=settings,
        state_store=store,
        llm=MockLLMClient(),
        treasury=treasury,
        telegram=telegram,
    )
    return store, orch


def test_advance_venture_on_postponed_opp_routes_to_demand_gate_and_backfills(tmp_path: Path) -> None:
    store, orch = _orch(tmp_path)
    opp = OpportunityRecord(
        opportunity_id="opp_463ea303",
        title="Obsidian Single-Line List Control",
        venture_type=VentureType.ECOSYSTEM_PACK,
        thesis="Keyboard commands to move a single list item cleanly.",
        status="postponed",
        postponements=[{"at": "2026-12-15T00:00:00Z", "sprint_id": "spr_1", "reason": "no competitor"}],
    )
    store.upsert_opportunity(opp)

    decision = BoardroomDecision(
        action="advance_venture",
        target_venture_id="opp_463ea303",
    )
    research = LiveMarketDigest(source_status={"pain_search": "ok"}, items=[])
    brief = ResearchBrief(
        summary="s",
        top_opportunity="Obsidian Single-Line List Control",
        recommended_venture_type="ecosystem_pack",
        target_audience="Obsidian users",
    )
    sprint = SprintMeeting(sprint_id="spr_test", company_status="ok")

    result = orch._execute_decision(decision, sprint, brief=brief, research=research)

    assert decision.action == "launch_venture"
    assert decision.target_venture_id is None
    assert decision.title == "Obsidian Single-Line List Control"
    assert decision.venture_type == VentureType.ECOSYSTEM_PACK
    assert decision.thesis == "Keyboard commands to move a single list item cleanly."
    # Must go through the demand gate (postponed because evidence is empty), never bypass it.
    assert result.startswith("Postponed launch of 'Obsidian Single-Line List Control'")
    assert store.load_ventures() == []
    updated_opp = next(o for o in store.load_opportunities() if o.opportunity_id == "opp_463ea303")
    assert len(updated_opp.postponements) == 2


@pytest.mark.parametrize("bad_id", ["opp_madeup99", "ven_madeup99"])
def test_advance_venture_unknown_id_returns_not_found(tmp_path: Path, bad_id: str) -> None:
    store, orch = _orch(tmp_path)
    decision = BoardroomDecision(action="advance_venture", target_venture_id=bad_id)
    sprint = SprintMeeting(sprint_id="spr_test", company_status="ok")

    result = orch._execute_decision(decision, sprint)

    assert f"Target venture {bad_id} not found to advance." == result
    assert store.load_ventures() == []


def test_http_402_disables_provider_for_sprint_without_extra_requests() -> None:
    hits_402 = 0

    def handler_402(_request: httpx.Request) -> httpx.Response:
        nonlocal hits_402
        hits_402 += 1
        return httpx.Response(402, json={"error": "Payment Required"})

    p_402 = OpenAICompatibleProvider(
        name="mistral",
        endpoint_url="https://api.mistral.ai/v1/chat/completions",
        api_key="test-key",
        smart_model="mistral-small-latest",
        fast_model="open-mistral-7b",
        rpm_limit=100,
        transport=httpx.MockTransport(handler_402),
    )

    with pytest.raises(httpx.HTTPStatusError):
        p_402.generate_grounded_text(system_instruction="sys", prompt="hi", fast=True)
    assert hits_402 == 1
    assert p_402._billing_disabled is True

    # Calling again directly must fail immediately without making any HTTP request.
    with pytest.raises(RuntimeError, match="disabled for remainder of sprint"):
        p_402.generate_grounded_text(system_instruction="sys", prompt="hi", fast=True)
    assert hits_402 == 1

    # Inside MultiProviderLLMClient, a 402 provider is immediately taken out of rotation.
    hits_402_pool = 0

    def handler_402_pool(_request: httpx.Request) -> httpx.Response:
        nonlocal hits_402_pool
        hits_402_pool += 1
        return httpx.Response(402, json={"error": "Payment Required"})

    p_pool_402 = OpenAICompatibleProvider(
        name="huggingface",
        endpoint_url="https://router.huggingface.co/v1/chat/completions",
        api_key="test-key",
        smart_model="Qwen/Qwen2.5-72B-Instruct",
        fast_model="meta-llama/Llama-3.3-70B-Instruct",
        rpm_limit=100,
        transport=httpx.MockTransport(handler_402_pool),
    )
    p_ok = OpenAICompatibleProvider(
        name="cerebras",
        endpoint_url="https://api.cerebras.ai/v1/chat/completions",
        api_key="test-key",
        smart_model="gpt-oss-120b",
        fast_model="gpt-oss-120b",
        rpm_limit=100,
        transport=httpx.MockTransport(
            lambda _r: httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})
        ),
    )
    pool = MultiProviderLLMClient([p_pool_402, p_ok])
    assert pool.generate_grounded_text(system_instruction="sys", prompt="hi") == "ok"
    assert pool.generate_grounded_text(system_instruction="sys", prompt="hi") == "ok"
    assert hits_402_pool == 1
    assert pool.exhausted_indices == {0}


def test_is_exhausting_provider_error_recognizes_402_and_billing_strings() -> None:
    req = httpx.Request("POST", "https://api.mistral.ai/v1/chat/completions")
    resp = httpx.Response(402, request=req)
    exc = httpx.HTTPStatusError("billing issue", request=req, response=resp)
    assert _is_exhausting_provider_error(exc) is True
    assert _is_exhausting_provider_error(RuntimeError("Payment Required")) is True
    assert _is_exhausting_provider_error(RuntimeError("Your credit balance is too low")) is True


def test_openrouter_uses_single_attempt_with_35s_timeout(tmp_path: Path) -> None:
    settings = Settings(
        AVC_DRY_RUN=True,
        AVC_ROOT_DIR=tmp_path,
        AVC_STATE_DIR=tmp_path / "state",
        AVC_DOCS_DIR=tmp_path / "docs",
        OPENROUTER_API_KEY="or-key",
    )
    store = StateStore(settings.resolved_state_dir, settings.resolved_docs_dir)
    provider = build_free_llm_pool(
        settings,
        {"model": "m", "fast_model": "f", "daily_call_budget": 100, "smart_model_daily_cap": 18},
        store,
    )
    assert isinstance(provider, OpenAICompatibleProvider)
    assert provider.name == "openrouter"
    assert provider.max_attempts == 1
    assert provider.timeout_seconds == 35.0
    assert provider.schema_repair_retries == 1


def test_sprint_workflow_pins_actions_to_40_char_shas() -> None:
    wf_path = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "sprint.yml"
    wf = yaml.safe_load(wf_path.read_text(encoding="utf-8"))
    for step in wf["jobs"]["run-sprint"]["steps"]:
        uses = step.get("uses")
        if uses:
            assert re.match(r"^[^@]+@[0-9a-f]{40}$", uses), f"Action not pinned to SHA: {uses}"


def test_nvidia_nim_provider_wired_in_pool_order(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AVC_NVIDIA_SMART_MODEL", raising=False)
    monkeypatch.delenv("AVC_NVIDIA_FAST_MODEL", raising=False)
    settings = Settings(
        _env_file=None,
        AVC_DRY_RUN=True,
        AVC_ROOT_DIR=tmp_path,
        AVC_STATE_DIR=tmp_path / "state",
        AVC_DOCS_DIR=tmp_path / "docs",
        GEMINI_API_KEY="gem-key",
        CEREBRAS_API_KEY="cer-key",
        NVIDIA_API_KEY="nvapi-1234567890abcdefghij",
        GROQ_API_KEY="groq-key",
    )
    store = StateStore(settings.resolved_state_dir, settings.resolved_docs_dir)
    pool = build_free_llm_pool(
        settings,
        {"model": settings.model, "fast_model": settings.fast_model, "daily_call_budget": 100, "smart_model_daily_cap": 18},
        store,
    )
    assert isinstance(pool, MultiProviderLLMClient)
    names = [getattr(p, "name", "gemini") for p in pool.providers]
    assert names == ["gemini", "cerebras", "nvidia", "groq", "gemini_fast"]
    nvidia = pool.providers[2]
    assert isinstance(nvidia, OpenAICompatibleProvider)
    assert nvidia.endpoint_url == "https://integrate.api.nvidia.com/v1/chat/completions"
    assert nvidia.smart_model == "moonshotai/kimi-k3.1-pro"
    assert nvidia.fast_model == "nvidia/nemotron-3.5-lightning-30b-a3b"
    assert nvidia.timeout_seconds == 90.0
    assert nvidia.max_attempts == 1
    assert nvidia.fast_extra_body == {"chat_template_kwargs": {"enable_thinking": False}}

    # Verify fast calls attach chat_template_kwargs while smart calls do not.
    import json

    seen_payloads: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_payloads.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    nvidia.transport = httpx.MockTransport(handler)
    nvidia.rpm_limit = 1000
    assert nvidia.generate_grounded_text(system_instruction="sys", prompt="hi", fast=True) == "ok"
    assert nvidia.generate_grounded_text(system_instruction="sys", prompt="hi", fast=False) == "ok"
    assert seen_payloads[0]["chat_template_kwargs"] == {"enable_thinking": False}
    assert "chat_template_kwargs" not in seen_payloads[1]


def test_http_410_gone_is_exhausting_provider_error() -> None:
    req = httpx.Request("POST", "https://integrate.api.nvidia.com/v1/chat/completions")
    resp = httpx.Response(410, request=req)
    exc = httpx.HTTPStatusError("410 Gone", request=req, response=resp)
    assert _is_exhausting_provider_error(exc) is True


def test_public_dashboard_redacts_nvidia_api_keys() -> None:
    from avc.dashboard_public import find_sensitive_leaks, sanitize_public_text

    sample = "Failed with key nvapi-AbCdEfGhIjKlMnOpQrStUvWxYz123456"
    assert find_sensitive_leaks(sample) == ["nvidia_api_key"]
    redacted = sanitize_public_text(sample)
    assert "nvapi-" not in redacted
    assert "[REDACTED]" in redacted


def test_sprint_workflow_passes_nvidia_api_key() -> None:
    wf_path = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "sprint.yml"
    raw = wf_path.read_text(encoding="utf-8")
    wf = yaml.safe_load(raw)
    step = next(s for s in wf["jobs"]["run-sprint"]["steps"] if s.get("name") == "Run Boardroom Sprint")
    assert step["env"]["NVIDIA_API_KEY"] == "${{ secrets.NVIDIA_API_KEY }}"
    assert step["env"]["AVC_NVIDIA_SMART_MODEL"] == "${{ vars.AVC_NVIDIA_SMART_MODEL || 'moonshotai/kimi-k3.1-pro' }}"
    assert step["env"]["AVC_NVIDIA_FAST_MODEL"] == "${{ vars.AVC_NVIDIA_FAST_MODEL || 'nvidia/nemotron-3.5-lightning-30b-a3b' }}"
    assert '&& [ -z "$NVIDIA_API_KEY" ]' in step["run"]
