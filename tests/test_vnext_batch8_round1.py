"""Batch 8 round-1 blockers (Gemini): pacing deferral penalty, CEO fitted
context, structured portfolio schemas, builder/researcher budget wiring.
Plus cheap items: fence-safe truncation, routing mkstemp."""
from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from avc.agents import ResearcherAgent
from avc.boardroom import BoardroomOrchestrator
from avc.config import Settings
from avc.context_budget import ContextSection, effective_context_budget, fit_sections
from avc.llm import (
    GeminiInteractionsClient, MockLLMClient, MultiProviderLLMClient,
    SmartCapPacingDeferred, llm_task_role,
)
from avc.marketing.channel_strategy import build_channel_strategy, strategy_to_metadata
from avc.models import OpportunityRecord, VentureRecord, VentureStatus, VentureType
from avc.probe_lifecycle import probe_summary
from avc.research import fence_untrusted
from avc.routing_metrics import RoutingMetrics
from avc.state import StateStore
from avc.telegram_bot import TelegramController
from avc.treasury import TreasuryManager


def _orch(tmp_path, **settings_kw):
    settings = Settings(root_dir=tmp_path, dry_run=True,
                        github_repo_slug="owner/repo", **settings_kw)
    store = StateStore(tmp_path / "state", tmp_path / "docs")
    store.ensure_dirs()
    treasury = TreasuryManager(store, settings.allowed_vendors)
    tg = TelegramController(bot_token="", chat_id="", state_store=store,
                            treasury=treasury, dry_run=True)
    orch = BoardroomOrchestrator(settings=settings, state_store=store,
                                 llm=MockLLMClient(), treasury=treasury,
                                 telegram=tg)
    return orch, store, settings


# --- 1. smart-cap pacing deferral: no penalty, falls through, judge healthy --
def test_gemini_pacing_raises_dedicated_deferred():
    client = object.__new__(GeminiInteractionsClient)
    client.model, client.fast_model, client.fallback_model = "smart", "fast", ""
    client.smart_model_daily_cap = 18
    client.allow_fast_fallback = False
    client.smart_cap_pacing_enabled = True
    client._smart_exhausted = client._fallback_exhausted = False
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    client.state_store = SimpleNamespace(load_company_state=lambda: SimpleNamespace(
        llm_calls_date=today, smart_model_calls_today=13))  # reserve zone
    client._active_task_role = "growth"
    with pytest.raises(SmartCapPacingDeferred):
        client._select_model(fast=False)
    client._active_task_role = "judge"  # reserve task: same provider healthy
    assert client._select_model(fast=False) == "smart"


def test_pool_pacing_deferral_no_health_metrics_or_exhaustion(tmp_path):
    store = StateStore(tmp_path / "state", tmp_path / "docs")
    store.ensure_dirs()
    metrics = RoutingMetrics(tmp_path / "routing.json")
    paced, other = MockLLMClient(), MockLLMClient()
    paced.name, other.name = "gemini", "other"
    calls = []
    orig = paced.generate_grounded_text

    def paced_call(**kwargs):
        calls.append(getattr(paced, "_active_task_role", ""))
        if getattr(paced, "_active_task_role", "") == "growth":
            raise SmartCapPacingDeferred("pacing reserve")
        return orig(**kwargs)
    paced.generate_grounded_text = paced_call  # type: ignore[method-assign]
    pool = MultiProviderLLMClient([paced, other], health_store=store,
                                  routing_metrics=metrics)
    with llm_task_role(pool, "growth"):
        assert pool.generate_grounded_text(system_instruction="s", prompt="p")
    # Fell through to other; gemini recorded NO failure anywhere.
    assert metrics.stats("growth", "gemini")["calls"] == 0
    assert metrics.stats("growth", "other")["successes"] == 1
    assert pool.provider_health() == {}
    assert store.load_provider_health() == {}
    assert pool.provider_failures == []
    assert pool.exhausted_indices == set()
    assert pool._consecutive_failures.get(id(paced), 0) == 0
    # Next call, reserve task: gemini is first and healthy again.
    with llm_task_role(pool, "judge"):
        assert pool.generate_grounded_text(system_instruction="s", prompt="p")
    assert calls == ["growth", "judge"]
    assert metrics.stats("judge", "gemini")["successes"] == 1
    assert pool.provider_health() == {}


# --- 2. CEO fitted: structured + transcript preserved, optional dropped -----
def test_ceo_decision_fit_preserves_structured_and_transcript():
    sections = [
        ContextSection("research_brief", "BRIEF " + "b" * 2000,
                       priority=100, required=True),
        ContextSection("structured_portfolio", "STRUCTURED-FACTS",
                       priority=95),
        ContextSection("playbook", "P" * 20000, priority=55),
        ContextSection("market_signals", "S" * 20000, priority=10),
    ]
    turns = [f"[CEO R{i}]: turn-{i} " + "t" * 1000 for i in range(3)]
    fitted = BoardroomOrchestrator._fit_ceo_decision_context(
        sections, turns, "CLOSING-NOTE", budget_tokens=1500)
    assert "STRUCTURED-FACTS" in fitted.text
    for i in range(3):
        assert f"turn-{i}" in fitted.text  # every turn; only its tail may be shortened
    assert "CLOSING-NOTE" in fitted.text
    assert "SSSS" not in fitted.text  # the raw posts never reach the final decision
    assert fitted.estimated_tokens <= 1510


def test_truncation_closes_untrusted_fence():
    fenced = fence_untrusted("market signals", "x " * 5000)
    fitted = fit_sections([
        ContextSection("required", "R" * 400, required=True),
        ContextSection("signals", fenced, priority=10),
    ], agent="ceo", budget_tokens=600)
    assert fitted.truncated == ["signals"]
    assert "<<<END UNTRUSTED DATA" in fitted.text
    assert fitted.text.index("<<<END UNTRUSTED DATA") < \
        fitted.text.index("[... truncated")


# --- 3. structured portfolio reads real schemas ------------------------------
def test_structured_portfolio_real_record_schemas(tmp_path):
    orch, store, _ = _orch(tmp_path)
    evidence = {
        "commercial": {"highest_level": "active_search",
                       "willingness_to_pay_established": False},
        "probe_page": {"status": "live", "slug": "x",
                       "url": "https://owner.github.io/r/probes/x/",
                       "visits": 60},
    }
    evidence["probe_summary"] = probe_summary(
        evidence, opportunity_id="opp_1", opportunity_status="probing")
    store.upsert_opportunity(OpportunityRecord(
        opportunity_id="opp_1", title="T", venture_type=VentureType.DIGITAL_PRODUCT,
        status="probing", evidence=evidence))
    strategy = strategy_to_metadata(build_channel_strategy(
        venture_id="ven_1", title="T", thesis="th",
        landing_url="https://owner.github.io/r/products/t/",
        distribution_channel="hacker_news"))
    venture = VentureRecord(
        venture_id="ven_1", title="T", venture_type=VentureType.DIGITAL_PRODUCT,
        status=VentureStatus.AWAITING_HUMAN, revenue_cents=1900,
        qa_feedback="workflow broken",
        metadata={
            "channel_strategy": strategy,  # real schema: a LIST
            "qa_approval": {"blocking_issues": ["a", "b"],
                            "policy_violations": []},
            "publish_blocked_paused": True,
            "publish_blocked_reason": "checkout price mismatch",
        })
    text = orch._structured_portfolio_context([venture])
    assert "opp_1:active_search" in text
    assert "opp_1:" in text and "validated=" in text  # probe_summary read
    assert "ven_1:blocking_issues=2,publish_blocked(checkout price mismatch)" in text
    assert "ven_1/hacker_news:generated/unverified" in text
    assert "revenue_cents_total: 1900" in text
    assert "probe_results: unknown" not in text


# --- 4. builder/researcher budgets wired + local-clamped ---------------------
def test_budgets_wired_and_local_clamped(tmp_path):
    orch, _, settings = _orch(
        tmp_path, llm_backend="local", local_llm_context_tokens=16384,
        local_llm_max_output_tokens=4096,
        context_budget_builder_tokens=24000,
        context_budget_researcher_tokens=20000,
        context_budget_ceo_tokens=24000)
    # local cap = 16384 - 4096 - 4096 = 8192
    assert effective_context_budget(settings, 24000) == 8192
    assert orch.researcher.context_budget_tokens == 8192
    for vtype in (VentureType.DIGITAL_PRODUCT, VentureType.WILDCARD_EXPERIMENT):
        plugin = orch.registry.get(vtype)
        assert plugin.builder_context_budget_tokens == 8192
    # Cloud: configured budgets pass through.
    cloud = Settings(root_dir=tmp_path, context_budget_builder_tokens=12345)
    assert effective_context_budget(cloud, 12345) == 12345


def test_researcher_fits_to_wired_budget():
    llm = MockLLMClient()
    agent = ResearcherAgent(llm, context_budget_tokens=1200)
    agent.gather_brief("portfolio", "treasury",
                       market_signals_text="signal " * 5000,
                       playbook_text="lesson " * 5000)
    assert agent.last_context_report["budget_tokens"] == 1200
    dropped = agent.last_context_report["dropped"] + \
        agent.last_context_report["truncated"]
    assert dropped  # optional bulk did not sail through at the default 20000


# --- cheap: routing tmp via mkstemp ------------------------------------------
def test_routing_metrics_save_no_fixed_tmp(tmp_path):
    path = tmp_path / "routing.json"
    metrics = RoutingMetrics(path)
    metrics.record_attempt(task="builder", provider="a", success=True)
    metrics.record_attempt(task="builder", provider="a", success=False)
    assert RoutingMetrics(path).stats("builder", "a")["calls"] == 2
    assert list(tmp_path.glob("*.tmp")) == []
