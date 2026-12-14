from __future__ import annotations

import json
from pathlib import Path

import httpx
from pydantic import BaseModel

from avc.config import Settings
from avc.llm import (
    GeminiInteractionsClient,
    MultiProviderLLMClient,
    OpenAICompatibleProvider,
    build_free_llm_pool,
)
from avc.state import StateStore


class _AnswerModel(BaseModel):
    answer: str


def test_openai_compatible_provider_strips_fences_and_tracks_usage() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == "Bearer test-token"
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": '```json\n{"answer": "from-groq"}\n```',
                        }
                    }
                ]
            },
        )

    provider = OpenAICompatibleProvider(
        name="groq",
        endpoint_url="https://api.groq.com/openai/v1/chat/completions",
        api_key="test-token",
        smart_model="openai/gpt-oss-120b",
        fast_model="openai/gpt-oss-20b",
        rpm_limit=1000,
        transport=httpx.MockTransport(handler),
    )

    res = provider.generate_structured(
        system_instruction="sys",
        prompt="hi",
        response_model=_AnswerModel,
        fast=False,
    )
    assert res.answer == "from-groq"
    assert provider.calls_made_in_run == 1
    assert provider.model_usage == {"groq:openai/gpt-oss-120b": 1}

    text = provider.generate_grounded_text(
        system_instruction="sys",
        prompt="hi",
        fast=True,
    )
    assert "from-groq" in text
    assert provider.calls_made_in_run == 2
    assert provider.model_usage["groq:openai/gpt-oss-20b"] == 1


def test_multi_provider_pool_rolls_over_on_429() -> None:
    def fail_429(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, json={"error": {"message": "rate limit exceeded"}})

    def succeed(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": '{"answer": "backup-ok"}'}}]},
        )

    p1 = OpenAICompatibleProvider(
        name="cerebras",
        endpoint_url="https://api.cerebras.ai/v1/chat/completions",
        api_key="cer-token",
        smart_model="gpt-oss-120b",
        fast_model="gpt-oss-120b",
        rpm_limit=1000,
        transport=httpx.MockTransport(fail_429),
    )
    p2 = OpenAICompatibleProvider(
        name="openrouter",
        endpoint_url="https://openrouter.ai/api/v1/chat/completions",
        api_key="or-token",
        smart_model="openrouter/free",
        fast_model="openrouter/free",
        rpm_limit=1000,
        transport=httpx.MockTransport(succeed),
    )

    pool = MultiProviderLLMClient([p1, p2])
    res = pool.generate_structured(
        system_instruction="sys",
        prompt="hi",
        response_model=_AnswerModel,
    )
    assert res.answer == "backup-ok"
    assert 0 in pool.exhausted_indices
    assert pool.calls_made_in_run == 1
    assert pool.model_usage == {"openrouter:openrouter/free": 1}


def test_build_free_llm_pool_stacks_all_configured_providers(tmp_path: Path) -> None:
    settings = Settings(
        AVC_ROOT_DIR=tmp_path,
        AVC_STATE_DIR=tmp_path / "state",
        AVC_DOCS_DIR=tmp_path / "docs",
        GEMINI_API_KEY="gem-key",
        GROQ_API_KEY="groq-key",
        OPENROUTER_API_KEY="or-key",
        CEREBRAS_API_KEY="cer-key",
        MISTRAL_API_KEY="mis-key",
        HF_API_TOKEN="hf-key",
        CLOUDFLARE_API_TOKEN="cf-key",
        CLOUDFLARE_ACCOUNT_ID="cf-acct",
        AVC_FALLBACK_MODEL="gemini-3.6-flash",
    )
    store = StateStore(settings.resolved_state_dir, settings.resolved_docs_dir)
    overrides = {
        "model": settings.model,
        "fast_model": settings.fast_model,
        "daily_call_budget": settings.daily_call_budget,
        "smart_model_daily_cap": settings.smart_model_daily_cap,
    }

    pool = build_free_llm_pool(settings, overrides, store)
    assert isinstance(pool, MultiProviderLLMClient)
    assert len(pool.providers) == 8
    assert isinstance(pool.providers[0], GeminiInteractionsClient)
    names = [getattr(p, "name", "gemini") for p in pool.providers]
    assert names == [
        "gemini",
        "cerebras",
        "groq",
        "openrouter",
        "huggingface",
        "cloudflare",
        "mistral",
        "gemini_fast",
    ]
    assert "/accounts/cf-acct/ai/v1/" in pool.providers[5].endpoint_url
    fast_names = [getattr(p, "name", "") for p in pool.fast_providers]
    assert fast_names[:2] == ["gemini_fast", "gemini_backup"]


def test_gemini_only_pool_survives_busy_flash_lite(tmp_path: Path) -> None:
    from types import SimpleNamespace

    settings = Settings(
        AVC_ROOT_DIR=tmp_path,
        AVC_STATE_DIR=tmp_path / "state",
        AVC_DOCS_DIR=tmp_path / "docs",
        GEMINI_API_KEY="gem-key",
        AVC_FALLBACK_MODEL="gemini-3.6-flash",
    )
    store = StateStore(settings.resolved_state_dir, settings.resolved_docs_dir)
    overrides = {
        "model": "gemini-4-hydrogen",
        "fast_model": "gemini-3.1-flash-lite",
        "daily_call_budget": 300,
        "smart_model_daily_cap": 60,
    }
    pool = build_free_llm_pool(settings, overrides, store)

    calls: list[str] = []

    def _create(**kw):
        calls.append(kw["model"])
        if kw["model"] == "gemini-3.1-flash-lite":
            raise RuntimeError("503 service_unavailable")
        return SimpleNamespace(output_text='{"answer": "from-backup"}')

    for p in pool.providers + pool.fast_providers:
        p._client = SimpleNamespace(interactions=SimpleNamespace(create=_create))
        p._call_with_retry = lambda fn, **_: fn()  # no real backoff sleeps

    res = pool.generate_structured(
        system_instruction="sys", prompt="fast", response_model=_AnswerModel, fast=True
    )
    assert res.answer == "from-backup"
    assert calls == ["gemini-3.1-flash-lite", "gemini-3.6-flash"]


def test_failing_provider_is_demoted_then_exhausted_and_402_rotates_out(tmp_path: Path) -> None:
    call_order: list[str] = []

    def timeout_handler(request: httpx.Request) -> httpx.Response:
        call_order.append("openrouter")
        raise httpx.ReadTimeout("timed out", request=request)

    def ok_handler(_request: httpx.Request) -> httpx.Response:
        call_order.append("cloudflare")
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"answer": "cf-ok"}'}}]})

    p_timeout = OpenAICompatibleProvider(
        name="openrouter",
        endpoint_url="https://openrouter.ai/api/v1/chat/completions",
        api_key="or-k",
        smart_model="openrouter/free",
        fast_model="openrouter/free",
        rpm_limit=1000,
        max_attempts=1,
        transport=httpx.MockTransport(timeout_handler),
    )
    p_ok = OpenAICompatibleProvider(
        name="cloudflare",
        endpoint_url="https://api.cloudflare.com/client/v4/accounts/a/ai/v1/chat/completions",
        api_key="cf-k",
        smart_model="@cf/openai/gpt-oss-120b",
        fast_model="@cf/openai/gpt-oss-20b",
        rpm_limit=1000,
        max_attempts=1,
        transport=httpx.MockTransport(ok_handler),
    )

    pool = MultiProviderLLMClient([p_timeout, p_ok], max_consecutive_failures=2)
    # First call: openrouter times out, cloudflare succeeds
    r1 = pool.generate_structured(system_instruction="sys", prompt="p1", response_model=_AnswerModel)
    assert r1.answer == "cf-ok"
    assert call_order == ["openrouter", "cloudflare"]

    # Second call: openrouter was demoted behind healthy cloudflare, so cloudflare is tried first
    call_order.clear()
    r2 = pool.generate_structured(system_instruction="sys", prompt="p2", response_model=_AnswerModel)
    assert r2.answer == "cf-ok"
    assert call_order == ["cloudflare"]

    # 402 Payment Required immediately exhausts a provider
    p_402 = OpenAICompatibleProvider(
        name="huggingface",
        endpoint_url="https://router.huggingface.co/v1/chat/completions",
        api_key="hf-k",
        smart_model="qwen",
        fast_model="llama",
        rpm_limit=1000,
        max_attempts=1,
        transport=httpx.MockTransport(lambda _r: httpx.Response(402, json={"error": "payment required"})),
    )
    pool2 = MultiProviderLLMClient([p_402, p_ok])
    assert pool2.generate_structured(system_instruction="sys", prompt="p3", response_model=_AnswerModel).answer == "cf-ok"
    assert 0 in pool2.exhausted_indices
    assert pool2.provider_failures[-1]["taken_out_of_rotation"] is True


def test_build_free_llm_pool_configures_groq_max_tokens_and_openrouter_timeout(tmp_path: Path) -> None:
    settings = Settings(
        AVC_ROOT_DIR=tmp_path,
        AVC_STATE_DIR=tmp_path / "state",
        AVC_DOCS_DIR=tmp_path / "docs",
        GROQ_API_KEY="groq-key",
        OPENROUTER_API_KEY="or-key",
    )
    store = StateStore(settings.resolved_state_dir, settings.resolved_docs_dir)
    pool = build_free_llm_pool(
        settings,
        {"model": "m", "fast_model": "f", "daily_call_budget": 100, "smart_model_daily_cap": 10},
        store,
    )
    by_name = {p.name: p for p in pool.providers}
    assert by_name["groq"].max_tokens == 8192
    assert by_name["openrouter"].timeout_seconds == 35.0
