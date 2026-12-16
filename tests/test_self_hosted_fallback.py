"""Regression tests for Cloudflare-Access-authenticated self-hosted LLM last-resort fallback."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from avc.config import Settings
from avc.dashboard_public import find_sensitive_leaks, sanitize_public_text
from avc.llm import (
    MultiProviderLLMClient,
    OpenAICompatibleProvider,
    _build_self_hosted_provider,
    _is_exhausting_provider_error,
    _normalize_self_hosted_endpoint,
    build_free_llm_pool,
)
from avc.state import StateStore


def _clear_provider_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for var in (
        "GEMINI_API_KEY",
        "GROQ_API_KEY",
        "OPENROUTER_API_KEY",
        "CEREBRAS_API_KEY",
        "NVIDIA_API_KEY",
        "MISTRAL_API_KEY",
        "HF_API_TOKEN",
        "CLOUDFLARE_API_TOKEN",
        "CLOUDFLARE_ACCOUNT_ID",
        "SELF_HOSTED_LLM_URL",
        "SELF_HOSTED_LLM_MODEL",
        "SELF_HOSTED_LLM_API_KEY",
        "CF_ACCESS_CLIENT_ID",
        "CF_ACCESS_CLIENT_SECRET",
    ):
        monkeypatch.delenv(var, raising=False)


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("https://llm.example.com", "https://llm.example.com/v1/chat/completions"),
        ("https://llm.example.com/", "https://llm.example.com/v1/chat/completions"),
        ("https://llm.example.com/v1", "https://llm.example.com/v1/chat/completions"),
        ("https://llm.example.com/v1/", "https://llm.example.com/v1/chat/completions"),
        ("https://llm.example.com/v1/chat/completions", "https://llm.example.com/v1/chat/completions"),
        ("https://llm.example.com/v1?foo=bar#frag", "https://llm.example.com/v1/chat/completions?foo=bar#frag"),
    ],
)
def test_normalize_self_hosted_endpoint(raw: str, expected: str) -> None:
    assert _normalize_self_hosted_endpoint(raw) == expected


def test_self_hosted_refuses_insecure_http_url(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_provider_env(monkeypatch)
    settings = Settings(
        _env_file=None,
        AVC_DRY_RUN=True,
        AVC_ROOT_DIR=tmp_path,
        SELF_HOSTED_LLM_URL="http://llm.example.com",
        CF_ACCESS_CLIENT_ID="0123456789abcdef0123456789abcdef.access",
        CF_ACCESS_CLIENT_SECRET="cf-secret-token",
    )
    assert _build_self_hosted_provider(settings) is None


def test_self_hosted_refuses_unauthenticated_public_endpoint(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_provider_env(monkeypatch)
    settings = Settings(
        _env_file=None,
        AVC_DRY_RUN=True,
        AVC_ROOT_DIR=tmp_path,
        SELF_HOSTED_LLM_URL="https://llm.example.com",
    )
    assert _build_self_hosted_provider(settings) is None


def test_self_hosted_is_last_resort_and_sends_cf_access_headers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _clear_provider_env(monkeypatch)
    settings = Settings(
        _env_file=None,
        AVC_DRY_RUN=True,
        AVC_ROOT_DIR=tmp_path,
        AVC_STATE_DIR=tmp_path / "state",
        AVC_DOCS_DIR=tmp_path / "docs",
        GEMINI_API_KEY="gem-key",
        GROQ_API_KEY="groq-key",
        SELF_HOSTED_LLM_URL="https://llm.example.com",
        SELF_HOSTED_LLM_MODEL="qwen2.5:14b",
        CF_ACCESS_CLIENT_ID="0123456789abcdef0123456789abcdef.access",
        CF_ACCESS_CLIENT_SECRET="cf-secret-value",
    )
    store = StateStore(settings.resolved_state_dir, settings.resolved_docs_dir)
    pool = build_free_llm_pool(
        settings,
        {"model": settings.model, "fast_model": settings.fast_model, "daily_call_budget": 100, "smart_model_daily_cap": 18},
        store,
    )
    assert isinstance(pool, MultiProviderLLMClient)
    smart_names = [getattr(p, "name", "gemini") for p in pool.providers]
    fast_names = [getattr(p, "name", "gemini") for p in pool.fast_providers]
    assert smart_names == ["gemini", "groq", "gemini_fast", "self_hosted"]
    assert fast_names[-1] == "self_hosted"

    self_hosted = pool.providers[-1]
    assert isinstance(self_hosted, OpenAICompatibleProvider)
    assert self_hosted.endpoint_url == "https://llm.example.com/v1/chat/completions"
    assert self_hosted.max_attempts == 1
    assert self_hosted.timeout_seconds == 120.0
    assert self_hosted.max_tokens == 8192

    captured_headers: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured_headers.update(dict(request.headers))
        return httpx.Response(200, json={"choices": [{"message": {"content": "from local pc"}}]})

    self_hosted.transport = httpx.MockTransport(handler)
    reply = self_hosted.generate_grounded_text(system_instruction="sys", prompt="hi", fast=True)
    assert reply == "from local pc"
    assert captured_headers.get("cf-access-client-id") == "0123456789abcdef0123456789abcdef.access"
    assert captured_headers.get("cf-access-client-secret") == "cf-secret-value"


def test_http_530_exhausts_offline_tunnel_after_one_attempt() -> None:
    req = httpx.Request("POST", "https://llm.example.com/v1/chat/completions")
    resp = httpx.Response(530, request=req)
    exc = httpx.HTTPStatusError("Origin is unreachable", request=req, response=resp)
    assert _is_exhausting_provider_error(exc) is True

    hits = 0

    def handler_530(_request: httpx.Request) -> httpx.Response:
        nonlocal hits
        hits += 1
        return httpx.Response(530, text="Cloudflare Tunnel error: origin is unreachable")

    p_tunnel = OpenAICompatibleProvider(
        name="self_hosted",
        endpoint_url="https://llm.example.com/v1/chat/completions",
        api_key="cf-access-service-token",
        smart_model="qwen2.5:14b",
        fast_model="qwen2.5:14b",
        rpm_limit=100,
        max_attempts=1,
        transport=httpx.MockTransport(handler_530),
    )
    p_cloud_fail = OpenAICompatibleProvider(
        name="groq",
        endpoint_url="https://api.groq.com/openai/v1/chat/completions",
        api_key="groq-key",
        smart_model="m",
        fast_model="m",
        rpm_limit=100,
        max_attempts=1,
        transport=httpx.MockTransport(lambda _r: httpx.Response(429, text="quota")),
    )
    pool = MultiProviderLLMClient([p_cloud_fail, p_tunnel])
    with pytest.raises(httpx.HTTPStatusError):
        pool.generate_grounded_text(system_instruction="sys", prompt="hi")
    assert hits == 1
    assert pool.exhausted_indices == {0, 1}
    # Second call: both cloud and self_hosted are exhausted -> RuntimeError without hitting tunnel again.
    with pytest.raises(RuntimeError, match="exhausted"):
        pool.generate_grounded_text(system_instruction="sys", prompt="hi")
    assert hits == 1


def test_public_dashboard_redacts_cf_access_client_id() -> None:
    hex_id = "0123456789abcdef0123456789abcdef"
    uuid_id = "d20eadb2-7421-4a8c-94cb-a92732b144c7"
    for raw_id in (hex_id, uuid_id):
        full_token = f"{raw_id}.access"
        sample = f"Tunnel auth failed for {full_token}"
        assert find_sensitive_leaks(sample) == ["cf_access_client_id"]
        redacted = sanitize_public_text(sample)
        assert raw_id not in redacted
        assert full_token not in redacted
        assert ".access" not in redacted
        assert "[REDACTED]" in redacted


def test_self_hosted_stays_behind_cloud_after_transient_cloud_failure() -> None:
    cloud_calls = 0

    def cloud_handler(_request: httpx.Request) -> httpx.Response:
        nonlocal cloud_calls
        cloud_calls += 1
        if cloud_calls == 1:
            return httpx.Response(503, text="temporary overload")
        return httpx.Response(200, json={"choices": [{"message": {"content": "from cloud"}}]})

    p_cloud = OpenAICompatibleProvider(
        name="groq",
        endpoint_url="https://api.groq.com/openai/v1/chat/completions",
        api_key="groq-key",
        smart_model="m",
        fast_model="m",
        rpm_limit=100,
        max_attempts=1,
        transport=httpx.MockTransport(cloud_handler),
    )
    p_self = OpenAICompatibleProvider(
        name="self_hosted",
        endpoint_url="https://llm.example.com/v1/chat/completions",
        api_key="cf-access-service-token",
        smart_model="qwen2.5:14b",
        fast_model="qwen2.5:14b",
        rpm_limit=100,
        max_attempts=1,
        transport=httpx.MockTransport(
            lambda _r: httpx.Response(200, json={"choices": [{"message": {"content": "from pc"}}]})
        ),
    )
    pool = MultiProviderLLMClient([p_cloud, p_self], max_consecutive_failures=2)
    # First call: cloud fails 503 once -> rolls over to self_hosted.
    assert pool.generate_grounded_text(system_instruction="sys", prompt="hi") == "from pc"
    # Second call: cloud still has 1 retry left and MUST still be tried before self_hosted!
    ordered_names = [getattr(p, "name", "") for p in pool._ordered_pool(fast=False)]
    assert ordered_names == ["groq", "self_hosted"]
    assert pool.generate_grounded_text(system_instruction="sys", prompt="hi") == "from cloud"


def test_http_502_exhausts_offline_tunnel_but_not_cloud() -> None:
    tunnel_hits = 0

    def handler_502(_request: httpx.Request) -> httpx.Response:
        nonlocal tunnel_hits
        tunnel_hits += 1
        return httpx.Response(502, text="Bad Gateway")

    p_tunnel = OpenAICompatibleProvider(
        name="self_hosted",
        endpoint_url="https://llm.example.com/v1/chat/completions",
        api_key="cf-access-service-token",
        smart_model="qwen2.5:14b",
        fast_model="qwen2.5:14b",
        rpm_limit=100,
        max_attempts=1,
        transport=httpx.MockTransport(handler_502),
    )
    p_cloud_fail = OpenAICompatibleProvider(
        name="groq",
        endpoint_url="https://api.groq.com/openai/v1/chat/completions",
        api_key="groq-key",
        smart_model="m",
        fast_model="m",
        rpm_limit=100,
        max_attempts=1,
        transport=httpx.MockTransport(lambda _r: httpx.Response(429, text="quota")),
    )
    pool = MultiProviderLLMClient([p_cloud_fail, p_tunnel], max_consecutive_failures=2)
    with pytest.raises(httpx.HTTPStatusError):
        pool.generate_grounded_text(system_instruction="sys", prompt="hi")
    assert tunnel_hits == 1
    assert pool.exhausted_indices == {0, 1}
    with pytest.raises(RuntimeError, match="exhausted"):
        pool.generate_grounded_text(system_instruction="sys", prompt="hi")
    assert tunnel_hits == 1
