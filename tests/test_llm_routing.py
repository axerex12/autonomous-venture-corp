"""Tests for config defaults, backwards-compatible models, smart LLM routing, fallback, and MockLLMClient."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List

import pytest
from pydantic import BaseModel

from avc.agents import DigitalProductBlueprint
from avc.config import Settings
from avc.llm import BudgetExceededError, GeminiInteractionsClient, MockLLMClient
from avc.models import (
    BoardroomDecision,
    CompanyState,
    DashboardSnapshot,
    QAReviewResult,
    SprintMeeting,
    VenturePhase,
    VentureRecord,
    VentureType,
)
from avc.state import StateStore


class _DummyOutput(BaseModel):
    answer: str


class ProductSpec(BaseModel):
    product_name: str
    tagline: str
    core_features: List[str]


class MultiFileProductCode(BaseModel):
    product_name: str
    files: Dict[str, str]


class PolishPackage(BaseModel):
    guide_markdown: str
    readme_markdown: str
    seo_title: str


class RepairPatch(BaseModel):
    html_tool: str
    fixes_applied: List[str]


class _FakeInteractions:
    def __init__(self, handler) -> None:
        self._handler = handler
        self.calls: List[Dict[str, Any]] = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        text = self._handler(kwargs)
        return SimpleNamespace(output_text=text)


def _make_live_client(
    tmp_path: Path,
    handler,
    *,
    model: str = "gemini-4-hydrogen",
    fast_model: str = "gemini-3.1-flash-lite",
    daily_call_budget: int = 300,
    smart_model_daily_cap: int = 18,
) -> tuple[GeminiInteractionsClient, StateStore, _FakeInteractions]:
    store = StateStore(tmp_path / "state", tmp_path / "docs")
    client = GeminiInteractionsClient(
        api_key="test-key",
        model=model,
        fast_model=fast_model,
        rpm_limit=1000,
        daily_call_budget=daily_call_budget,
        smart_model_daily_cap=smart_model_daily_cap,
        state_store=store,
    )
    fake_interactions = _FakeInteractions(handler)
    client._client = SimpleNamespace(interactions=fake_interactions)
    return client, store, fake_interactions


def test_settings_defaults_and_new_fields(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AVC_MODEL", raising=False)
    monkeypatch.delenv("AVC_FAST_MODEL", raising=False)
    monkeypatch.delenv("AVC_DAILY_CALL_BUDGET", raising=False)
    settings = Settings(_env_file=None)
    assert settings.model == "gemini-4-hydrogen"
    assert settings.fast_model == "gemini-3.1-flash-lite"
    assert settings.daily_call_budget == 300
    assert settings.smart_model_daily_cap == 18
    assert settings.max_repair_passes == 2
    assert settings.multi_sprint_mode is True
    assert settings.enable_live_research is True
    assert settings.enable_playwright_check is True
    assert settings.devto_api_key == ""
    assert settings.bluesky_handle == ""
    assert settings.bluesky_app_password == ""


def test_models_backwards_compatible_and_new_enums() -> None:
    legacy_company = CompanyState.model_validate({"sprint_count": 3, "llm_calls_today": 5})
    assert legacy_company.smart_model_calls_today == 0
    assert legacy_company.fast_model_calls_today == 0

    legacy_venture = VentureRecord.model_validate(
        {"venture_id": "v1", "title": "Legacy", "venture_type": "digital_product"}
    )
    assert legacy_venture.phase == VenturePhase.SPEC
    assert legacy_venture.phase_sprint_count == 0
    assert legacy_venture.demo_url == ""
    assert legacy_venture.spec == {}

    legacy_sprint = SprintMeeting.model_validate({"sprint_id": "s1"})
    assert legacy_sprint.market_signals == []
    assert legacy_sprint.repair_passes == 0
    assert legacy_sprint.model_usage == {}

    legacy_dash = DashboardSnapshot.model_validate(
        {
            "company": legacy_company.model_dump(),
            "treasury": {"available_cents": 0},
            "ventures": [legacy_venture.model_dump()],
            "gpu_queue": [],
            "recent_ledger": [],
        }
    )
    assert legacy_dash.playbook is None

    d1 = BoardroomDecision(action="advance_venture", target_venture_id="v1")
    d2 = BoardroomDecision(action="iterate_venture", target_venture_id="v1")
    assert d1.action == "advance_venture"
    assert d2.action == "iterate_venture"


def test_smart_fast_routing_and_daily_cap(tmp_path: Path) -> None:
    client, store, fake = _make_live_client(
        tmp_path,
        lambda kw: '{"answer": "ok"}',
        smart_model_daily_cap=2,
    )

    client.generate_structured(system_instruction="sys", prompt="p1", response_model=_DummyOutput, fast=False)
    client.generate_structured(system_instruction="sys", prompt="p2", response_model=_DummyOutput, fast=False)
    # 3rd call exceeds smart_model_daily_cap=2 -> routes to fast_model
    client.generate_structured(system_instruction="sys", prompt="p3", response_model=_DummyOutput, fast=False)
    # Explicit fast=True -> fast_model
    client.generate_grounded_text(system_instruction="sys", prompt="p4", use_search=False, fast=True)

    assert [c["model"] for c in fake.calls] == [
        "gemini-4-hydrogen",
        "gemini-4-hydrogen",
        "gemini-3.1-flash-lite",
        "gemini-3.1-flash-lite",
    ]
    company = store.load_company_state()
    assert company.llm_calls_today == 4
    assert company.smart_model_calls_today == 2
    assert company.fast_model_calls_today == 2
    assert client.model_usage == {"gemini-4-hydrogen": 2, "gemini-3.1-flash-lite": 2}


def test_date_rollover_and_budget_exceeded(tmp_path: Path) -> None:
    client, store, fake = _make_live_client(
        tmp_path,
        lambda kw: '{"answer": "ok"}',
        daily_call_budget=2,
        smart_model_daily_cap=1,
    )
    store.save_company_state(
        CompanyState(
            llm_calls_date="2020-01-01",
            llm_calls_today=999,
            smart_model_calls_today=50,
            fast_model_calls_today=949,
        )
    )

    client.generate_structured(system_instruction="sys", prompt="p1", response_model=_DummyOutput)
    client.generate_structured(system_instruction="sys", prompt="p2", response_model=_DummyOutput)
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    company = store.load_company_state()
    assert company.llm_calls_date == today
    assert company.llm_calls_today == 2
    assert company.smart_model_calls_today == 1
    assert company.fast_model_calls_today == 1
    assert len(fake.calls) == 2

    with pytest.raises(BudgetExceededError):
        client.generate_structured(system_instruction="sys", prompt="p3", response_model=_DummyOutput)


@pytest.mark.parametrize(
    "error_text",
    [
        "429 RESOURCE_EXHAUSTED: Quota exceeded",
        "404 Not Found: model unsupported",
    ],
)
def test_automatic_smart_to_fast_fallback(tmp_path: Path, error_text: str) -> None:
    def _handler(kw):
        if kw["model"] == "gemini-4-hydrogen":
            raise RuntimeError(error_text)
        return '{"answer": "fallback-ok"}'

    client, store, fake = _make_live_client(tmp_path, _handler, smart_model_daily_cap=18)

    res = client.generate_structured(
        system_instruction="sys",
        prompt="p1",
        response_model=_DummyOutput,
        fast=False,
    )
    assert res.answer == "fallback-ok"
    assert client._smart_exhausted is True

    # Next call should go straight to fast_model without even trying smart model
    text = client.generate_grounded_text(
        system_instruction="sys",
        prompt="p2",
        use_search=False,
        fast=False,
    )
    assert text == '{"answer": "fallback-ok"}'
    assert [c["model"] for c in fake.calls] == [
        "gemini-4-hydrogen",
        "gemini-3.1-flash-lite",
        "gemini-3.1-flash-lite",
    ]
    company = store.load_company_state()
    assert company.smart_model_calls_today == 0
    assert company.fast_model_calls_today == 2
    assert client.model_usage == {"gemini-3.1-flash-lite": 2}


def test_disconnect_triggers_retry_and_smart_fallback(tmp_path: Path) -> None:
    attempts = {"fast": 0}

    def _handler(kw):
        if kw["model"] == "gemini-4-hydrogen":
            raise RuntimeError("Server disconnected without sending a response.")
        attempts["fast"] += 1
        if attempts["fast"] == 1:
            raise RuntimeError("Server disconnected without sending a response.")
        return '{"answer": "recovered"}'

    client, _, fake = _make_live_client(tmp_path, _handler, smart_model_daily_cap=18)
    res = client.generate_structured(
        system_instruction="sys",
        prompt="p1",
        response_model=_DummyOutput,
        fast=False,
    )
    assert res.answer == "recovered"
    assert client._smart_exhausted is True
    assert [(c["model"], c["timeout"]) for c in fake.calls] == [
        ("gemini-4-hydrogen", 90.0),  # a thinking model gets longer
        ("gemini-3.1-flash-lite", 30.0),
        ("gemini-3.1-flash-lite", 30.0),
    ]


@pytest.mark.parametrize(
    "err_msg",
    [
        "ReadTimeout: timed out reading response",
        "RemoteProtocolError: Server disconnected without sending a response.",
    ],
)
def test_read_timeout_and_remote_protocol_fallback(tmp_path: Path, err_msg: str) -> None:
    def _handler(kw):
        if kw["model"] == "gemini-4-hydrogen":
            raise RuntimeError(err_msg)
        return "recovered text"

    client, _, fake = _make_live_client(tmp_path, _handler, smart_model_daily_cap=18)
    out = client.generate_grounded_text(
        system_instruction="sys",
        prompt="hello",
        use_search=False,
        fast=False,
    )
    assert out == "recovered text"
    assert client._smart_exhausted is True
    assert [(c["model"], c["timeout"]) for c in fake.calls] == [("gemini-4-hydrogen", 90.0),
                                                                ("gemini-3.1-flash-lite", 30.0)]


def test_gemini_client_disables_sdk_retries_and_caps_fast_retries(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "state", tmp_path / "docs")
    real_client = GeminiInteractionsClient(
        api_key="test-key",
        model="gemini-4-hydrogen",
        fast_model="gemini-3.1-flash-lite",
        rpm_limit=1000,
        daily_call_budget=300,
        smart_model_daily_cap=18,
        state_store=store,
    )
    http_opts = real_client._client._api_client._http_options
    assert http_opts.timeout == 90000
    assert http_opts.retry_options is not None
    assert http_opts.retry_options.attempts == 1

    calls = 0

    def _always_timeout(_kw):
        nonlocal calls
        calls += 1
        raise RuntimeError("ReadTimeout: timed out")

    real_client._client = SimpleNamespace(interactions=_FakeInteractions(_always_timeout))
    with pytest.raises(RuntimeError, match="ReadTimeout"):
        real_client.generate_structured(
            system_instruction="sys",
            prompt="p",
            response_model=_DummyOutput,
            fast=True,
        )
    assert calls == 2


def test_mock_llm_client_rich_outputs_and_new_schemas() -> None:
    mock = MockLLMClient(
        qa_results_sequence=[
            {
                "approved": False,
                "score": 55,
                "policy_violations": [],
                "blocking_issues": ["Needs repair"],
                "feedback": "Fix JS",
            },
            {
                "approved": True,
                "score": 91,
                "policy_violations": [],
                "blocking_issues": [],
                "feedback": "Looks great",
            },
        ],
        initial_bad_html=True,
    )

    bad_bp = mock.generate_structured(
        system_instruction="BUILDER",
        prompt="build",
        response_model=DigitalProductBlueprint,
    )
    assert "Broken" in bad_bp.html_tool

    good_bp = mock.generate_structured(
        system_instruction="BUILDER",
        prompt="rebuild",
        response_model=DigitalProductBlueprint,
        fast=True,
    )
    assert len(good_bp.html_tool.encode("utf-8")) > 2500
    assert "placeholder=" in good_bp.html_tool
    assert "localStorage" in good_bp.html_tool
    assert "Blob" in good_bp.html_tool and "download" in good_bp.html_tool
    assert len(good_bp.guide_markdown) > 500

    spec = mock.generate_structured(system_instruction="SPEC", prompt="spec", response_model=ProductSpec)
    assert spec.product_name
    assert len(spec.core_features) >= 3

    multi = mock.generate_structured(system_instruction="CODE", prompt="code", response_model=MultiFileProductCode)
    assert set(multi.files.keys()) == {"index.html", "styles.css", "app.js", "data.js"}
    assert "tpl-10" in multi.files["data.js"]
    assert "localStorage" in multi.files["app.js"]
    assert "Blob" in multi.files["app.js"]
    assert "placeholder=" in multi.files["index.html"]

    polish = mock.generate_structured(system_instruction="POLISH", prompt="polish", response_model=PolishPackage)
    assert len(polish.guide_markdown) > 500

    repair = mock.generate_structured(system_instruction="REPAIR", prompt="repair", response_model=RepairPatch)
    assert len(repair.html_tool) > 2500

    qa1 = mock.generate_structured(system_instruction="QA", prompt="qa1", response_model=QAReviewResult)
    qa2 = mock.generate_structured(system_instruction="QA", prompt="qa2", response_model=QAReviewResult)
    assert qa1.approved is False and qa1.score == 55
    assert qa2.approved is True and qa2.score == 91
    assert mock.model_usage["mock-smart"] > 0
    assert mock.model_usage["mock-fast"] == 1
