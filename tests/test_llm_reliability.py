"""Provider failures must be bounded, recorded, and never parsed as if they were answers."""

from pathlib import Path

import httpx
import pytest
from pydantic import BaseModel

from avc.agents import GrowthKit
from avc.boardroom import BoardroomOrchestrator
from avc.config import Settings
import time

from avc.llm import (
    Deadline,
    MockLLMClient,
    MultiProviderLLMClient,
    OpenAICompatibleProvider,
    ProviderResponseError,
    SprintDeadlineExceeded,
)
from avc.models import VenturePhase
from avc.state import StateStore
from avc.telegram_bot import TelegramController
from avc.treasury import TreasuryManager


class _Answer(BaseModel):
    ok: bool


def _provider(handler, name: str = "groq", **kw) -> OpenAICompatibleProvider:
    return OpenAICompatibleProvider(
        name=name,
        endpoint_url="https://llm.test/v1/chat/completions",
        api_key="k",
        smart_model="m",
        fast_model="m",
        rpm_limit=10_000,
        transport=httpx.MockTransport(handler),
        backoff_seconds=0,
        **kw,
    )


def _ok(content: str = '{"ok": true}', finish: str = "stop") -> httpx.Response:
    return httpx.Response(200, json={"choices": [{"message": {"content": content}, "finish_reason": finish}]})


def _ask(provider) -> _Answer:
    return provider.generate_structured(system_instruction="s", prompt="p", response_model=_Answer)


@pytest.mark.parametrize(
    "response,needle",
    [
        (httpx.Response(200, content=b""), "empty body"),  # GitHub Models, runs 48536257222/48536763318
        (httpx.Response(200, text="<html>busy</html>"), "non-JSON body"),
        (httpx.Response(200, json={"choices": []}), "no choices"),
        (_ok(content="   "), "empty content"),
        (_ok(content='{"ok": tr', finish="length"), "cut off"),  # Groq/Cloudflare truncation, run 48540548818
    ],
)
def test_unusable_responses_raise_provider_response_error(response, needle) -> None:
    with pytest.raises(ProviderResponseError, match=needle):
        _ask(_provider(lambda r: response))


def test_5xx_is_retried_with_bounded_attempts() -> None:
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(503) if len(calls) == 1 else _ok()

    assert _ask(_provider(handler)).ok is True
    assert len(calls) == 2

    calls.clear()
    with pytest.raises(httpx.HTTPStatusError):
        _ask(_provider(lambda r: calls.append(r) or httpx.Response(503), max_attempts=3))
    assert len(calls) == 3  # bounded: never more than max_attempts


def test_429_is_not_retried() -> None:
    calls = []
    with pytest.raises(httpx.HTTPStatusError):
        _ask(_provider(lambda r: calls.append(r) or httpx.Response(429, json={"error": "quota"})))
    assert len(calls) == 1


def test_timeouts_are_retried_then_raised() -> None:
    calls = []

    def handler(request):
        calls.append(request)
        raise httpx.ReadTimeout("slow", request=request)

    with pytest.raises(httpx.ReadTimeout):
        _ask(_provider(handler))
    assert len(calls) == 2


def test_pool_records_which_provider_failed_and_why() -> None:
    empty = _provider(lambda r: httpx.Response(200, content=b""), name="github_models")
    quota = _provider(lambda r: httpx.Response(429, json={"error": "quota"}), name="gemini_backup")
    good = _provider(lambda r: _ok(), name="cloudflare")
    pool = MultiProviderLLMClient([empty, quota, good])

    assert _ask(pool).ok is True
    failures = pool.provider_failures
    assert [f["provider"] for f in failures] == ["github_models", "gemini_backup"]
    assert failures[0]["error_type"] == "ProviderResponseError"
    assert failures[1]["taken_out_of_rotation"] is True


class _GrowthOutageLLM(MockLLMClient):
    growth_down = False

    def generate_structured(self, *args, **kwargs):
        if self.growth_down and kwargs.get("response_model") is GrowthKit:
            raise ProviderResponseError("all providers returned empty bodies")
        return super().generate_structured(*args, **kwargs)


def test_growth_kit_outage_defers_launch_prep_instead_of_failing_sprint(tmp_path: Path) -> None:
    settings = Settings(
        AVC_DRY_RUN=True,
        AVC_MULTI_SPRINT_MODE=True,
        AVC_ROOT_DIR=tmp_path,
        AVC_STATE_DIR=tmp_path / "state",
        AVC_DOCS_DIR=tmp_path / "docs",
        AVC_ENABLE_PLAYWRIGHT_CHECK=False,
    )
    store = StateStore(settings.resolved_state_dir, settings.resolved_docs_dir)
    treasury = TreasuryManager(store, settings.allowed_vendors)
    llm = _GrowthOutageLLM(preferred_venture_type="wildcard_experiment")
    orch = BoardroomOrchestrator(
        settings=settings,
        state_store=store,
        llm=llm,
        treasury=treasury,
        telegram=TelegramController(bot_token="", chat_id="", state_store=store, treasury=treasury),
    )
    for _ in range(5):
        if store.load_ventures() and store.load_ventures()[0].phase == VenturePhase.LAUNCH_PAGE:
            break
        orch.run_sprint()
    assert store.load_ventures()[0].phase == VenturePhase.LAUNCH_PAGE

    llm.growth_down = True
    sprint = orch.run_sprint()
    assert sprint.status == "completed"
    assert "Launch prep deferred" in sprint.outcome_summary
    assert store.load_ventures()[0].phase == VenturePhase.LAUNCH_PAGE


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def _deadline(seconds_left: float) -> Deadline:
    clock = _Clock()
    return Deadline(seconds_left, clock=clock)


def test_deadline_caps_each_call_and_refuses_when_nearly_spent() -> None:
    clock = _Clock()
    d = Deadline(100, clock=clock)
    assert d.call_budget(30) == 30
    clock.now += 70  # 30s left: a call may use what is left minus 5s of bookkeeping
    assert d.call_budget(30) == 25
    assert d.can_wait(10) is True and d.can_wait(16) is False
    clock.now += 16  # 14s left
    with pytest.raises(SprintDeadlineExceeded):
        d.call_budget(30)
    assert Deadline().call_budget(30) == 30  # no deadline configured


def test_provider_call_timeout_is_cut_to_the_remaining_sprint_time() -> None:
    seen = []

    def handler(request):
        seen.append(request.extensions["timeout"])
        return _ok()

    provider = _provider(handler)
    provider.set_deadline(_deadline(25))
    _ask(provider)
    assert seen[0]["read"] == 20 and seen[0]["connect"] == 10


def test_provider_refuses_to_start_a_call_after_the_deadline() -> None:
    calls = []
    provider = _provider(lambda r: calls.append(r) or _ok())
    provider.set_deadline(_deadline(5))
    with pytest.raises(SprintDeadlineExceeded):
        _ask(provider)
    assert calls == []


def test_a_slow_drip_response_is_cut_at_the_total_call_limit() -> None:
    def drip():
        for _ in range(5):
            time.sleep(0.1)
            yield b" "

    # MockTransport enforces no per-read timeout; only the total-time check can stop this
    provider = _provider(lambda r: httpx.Response(200, content=drip()), timeout_seconds=0.25, max_attempts=1)
    started = time.monotonic()
    with pytest.raises(httpx.ReadTimeout, match="total limit"):
        _ask(provider)
    assert time.monotonic() - started < 0.45


def test_retry_is_skipped_when_backoff_would_overrun_the_deadline() -> None:
    calls = []
    provider = _provider(lambda r: calls.append(r) or httpx.Response(503), max_attempts=3)
    provider.backoff_seconds = 10
    provider.set_deadline(_deadline(20))  # 20s left - 10s backoff < 15s minimum for another call
    with pytest.raises(httpx.HTTPStatusError):
        _ask(provider)
    assert len(calls) == 1


def test_pool_stops_at_the_deadline_without_rolling_over_or_blaming_providers() -> None:
    calls = []
    pool = MultiProviderLLMClient([_provider(lambda r: calls.append(r) or _ok(), name=n) for n in ("a", "b")])
    pool.set_deadline(_deadline(3))
    with pytest.raises(SprintDeadlineExceeded):
        _ask(pool)
    assert calls == [] and pool.provider_failures == []


class _OutOfTimeLLM(MockLLMClient):
    deadline = None

    def set_deadline(self, deadline) -> None:
        self.deadline = deadline

    def generate_grounded_text(self, *args, **kwargs):
        raise SprintDeadlineExceeded("sprint time limit reached (4s left)")


def test_sprint_at_its_deadline_stops_cleanly_and_saves(tmp_path: Path) -> None:
    settings = Settings(
        AVC_DRY_RUN=True,
        AVC_ROOT_DIR=tmp_path,
        AVC_STATE_DIR=tmp_path / "state",
        AVC_DOCS_DIR=tmp_path / "docs",
        AVC_SPRINT_DEADLINE_SECONDS=600,
    )
    store = StateStore(settings.resolved_state_dir, settings.resolved_docs_dir)
    treasury = TreasuryManager(store, settings.allowed_vendors)
    llm = _OutOfTimeLLM()
    orch = BoardroomOrchestrator(
        settings=settings,
        state_store=store,
        llm=llm,
        treasury=treasury,
        telegram=TelegramController(bot_token="", chat_id="", state_store=store, treasury=treasury),
    )
    sprint = orch.run_sprint()
    assert 590 < llm.deadline.remaining() <= 600  # the sprint handed its budget to the LLM client
    assert sprint.status == "deadline"
    assert "retries next sprint" in sprint.outcome_summary
    assert store.load_latest_sprint().status == "deadline"
