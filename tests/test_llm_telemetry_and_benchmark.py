"""Tests for per-provider LLM telemetry and fixed offline evaluation benchmark."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from avc.cli import main as cli_main
from avc.config import Settings
from avc.llm import (
    LocalLLMUnavailable,
    MockLLMClient,
    MultiProviderLLMClient,
    OpenAICompatibleProvider,
    build_local_llm,
)
from avc.llm_benchmark import run_llm_benchmark
from avc.models import BoardroomDecision


class _BrokenStructuredLLM:
    calls_made_in_run = 0
    model_usage: dict[str, int] = {}

    def generate_structured(self, *, system_instruction, prompt, response_model, fast=False):
        self.calls_made_in_run += 1
        raise ValueError("invalid JSON schema")

    def generate_grounded_text(self, *, system_instruction, prompt, use_search=True, fast=False):
        self.calls_made_in_run += 1
        return "Valid grounded synthesis text for benchmark verification."


def test_openai_compatible_provider_records_real_and_fallback_telemetry() -> None:
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(
                200,
                json={
                    "choices": [{"message": {"content": json.dumps({"action": "hold_and_monitor", "rationale": "Wait"})}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 120, "completion_tokens": 35},
                },
            )
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": "Grounded summary output."}, "finish_reason": "stop"}],
            },
        )

    provider = OpenAICompatibleProvider(
        name="test_openai",
        endpoint_url="https://example.invalid/v1/chat/completions",
        api_key="test-key",
        smart_model="smart-m",
        fast_model="fast-m",
        rpm_limit=0,
        transport=httpx.MockTransport(handler),
    )

    decision = provider.generate_structured(
        system_instruction="sys",
        prompt="prompt",
        response_model=BoardroomDecision,
    )
    assert decision.action == "hold_and_monitor"
    assert provider.telemetry.calls == 1
    assert provider.telemetry.successes == 1
    assert provider.telemetry.prompt_tokens == 120
    assert provider.telemetry.completion_tokens == 35
    assert provider.telemetry.total_tokens == 155

    text = provider.generate_grounded_text(system_instruction="sys", prompt="prompt text", use_search=False, fast=True)
    assert "Grounded summary" in text
    assert provider.telemetry.calls == 2
    assert provider.telemetry.prompt_tokens > 120
    assert provider.telemetry.completion_tokens > 35


def test_multi_provider_telemetry_aggregates_failures_and_failover() -> None:
    def failing_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"error": "server error"})

    p1 = OpenAICompatibleProvider(
        name="p_fail",
        endpoint_url="https://example.invalid/v1/chat/completions",
        api_key="k1",
        smart_model="m1",
        fast_model="m1",
        rpm_limit=0,
        max_attempts=1,
        transport=httpx.MockTransport(failing_handler),
    )
    p2 = MockLLMClient()
    pool = MultiProviderLLMClient([p1, p2])

    out = pool.generate_grounded_text(system_instruction="sys", prompt="hi", use_search=False)
    assert "Market Signal Brief" in out

    summary = pool.provider_telemetry()
    assert summary["providers"]["p_fail"]["failures"] == 1
    assert summary["providers"]["p_fail"]["successes"] == 0
    assert summary["providers"]["MockLLMClient"]["successes"] == 1
    assert summary["totals"]["calls"] == 2
    assert summary["totals"]["failures"] == 1
    assert summary["totals"]["successes"] == 1


def test_run_llm_benchmark_mock_and_broken_provider() -> None:
    mock = MockLLMClient()
    report = run_llm_benchmark(mock)
    assert report.total_cases == 4
    assert report.passed_cases == 4
    assert report.pass_rate == 1.0
    assert report.total_tokens > 0
    assert report.estimated_cost_usd == 0.0

    broken = _BrokenStructuredLLM()
    bad_report = run_llm_benchmark(broken)  # type: ignore[arg-type]
    assert bad_report.total_cases == 4
    assert bad_report.passed_cases == 1
    assert bad_report.pass_rate == 0.25


def test_local_llm_isolation_preserved() -> None:
    settings = Settings(_env_file=None, dry_run=False, llm_backend="local")
    with pytest.raises(LocalLLMUnavailable):
        build_local_llm(settings)


def test_cli_benchmark_mock_llm_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("AVC_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("AVC_DOCS_DIR", str(tmp_path / "docs"))
    rc = cli_main(["benchmark", "--mock-llm", "--json"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["passed_cases"] == 4
    assert payload["total_cases"] == 4
    assert payload["pass_rate"] == 1.0
