from __future__ import annotations

import json
from pathlib import Path

import httpx
import yaml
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
        smart_model="llama-3.3-70b-versatile",
        fast_model="llama-3.1-8b-instant",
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
    assert provider.model_usage == {"groq:llama-3.3-70b-versatile": 1}

    text = provider.generate_grounded_text(
        system_instruction="sys",
        prompt="hi",
        fast=True,
    )
    assert "from-groq" in text
    assert provider.calls_made_in_run == 2
    assert provider.model_usage["groq:llama-3.1-8b-instant"] == 1


def test_multi_provider_pool_rolls_over_on_429() -> None:
    def fail_429(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, json={"error": {"message": "rate limit exceeded"}})

    def succeed(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": '{"answer": "backup-ok"}'}}]},
        )

    p1 = OpenAICompatibleProvider(
        name="github_models",
        endpoint_url="https://models.github.ai/inference/chat/completions",
        api_key="gh-token",
        smart_model="openai/gpt-4o",
        fast_model="openai/gpt-4o-mini",
        rpm_limit=1000,
        transport=httpx.MockTransport(fail_429),
    )
    p2 = OpenAICompatibleProvider(
        name="openrouter",
        endpoint_url="https://openrouter.ai/api/v1/chat/completions",
        api_key="or-token",
        smart_model="openrouter/free",
        fast_model="meta-llama/llama-3.3-70b-instruct:free",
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
        GITHUB_TOKEN="gh-tok",
        GROQ_API_KEY="groq-key",
        OPENROUTER_API_KEY="or-key",
        CEREBRAS_API_KEY="cer-key",
        MISTRAL_API_KEY="mis-key",
        HF_API_TOKEN="hf-key",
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
    assert len(pool.providers) == 7
    assert isinstance(pool.providers[0], GeminiInteractionsClient)
    names = [getattr(p, "name", "gemini") for p in pool.providers]
    assert names == [
        "gemini",
        "github_models",
        "groq",
        "openrouter",
        "cerebras",
        "mistral",
        "huggingface",
    ]


def test_sprint_workflow_has_models_read_permission() -> None:
    repo_root = Path(__file__).resolve().parents[1]
    wf_path = repo_root / ".github" / "workflows" / "sprint.yml"
    wf = yaml.safe_load(wf_path.read_text(encoding="utf-8"))
    assert wf["permissions"]["models"] == "read"
