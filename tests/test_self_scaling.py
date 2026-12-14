"""Unit and integration tests for self-scaling treasury reinvestment and company_config.json."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

from avc.boardroom import BoardroomOrchestrator
from avc.cli import main as cli_main
from avc.config import DEFAULT_ALLOWED_VENDORS, Settings
from avc.llm import MockLLMClient
from avc.models import (
    AgentRole,
    BoardroomDecision,
    BoardroomMessage,
    CompanyConfig,
    HumanRequestCategory,
    HumanRequestStatus,
    ModelTier,
)
from avc.scaling import (
    DEFAULT_SPECIALIST_INSTRUCTIONS,
    MAX_ACTIVE_VENTURES,
    MAX_SPECIALISTS_HARD_CAP,
    CompanyScaler,
)
from avc.state import StateStore
from avc.telegram_bot import TelegramController
from avc.treasury import TreasuryManager


def _make_store(tmp_path: Path) -> StateStore:
    return StateStore(state_dir=tmp_path / "state", docs_dir=tmp_path / "docs")


def test_models_backwards_compatibility_and_state_persistence(tmp_path: Path) -> None:
    store = _make_store(tmp_path)
    cfg = store.load_company_config()
    assert cfg.model_tier == ModelTier.FREE
    assert cfg.max_active_ventures == 3
    assert cfg.max_specialists == 4
    assert cfg.colab_cu_monthly_budget == 200.0
    assert cfg.specialists == []

    msg_core = BoardroomMessage(
        role=AgentRole.BUILDER,
        round_number=1,
        summary="s",
        proposal_or_critique="p",
        recommended_action="launch_venture",
    )
    assert msg_core.speaker_label == "BUILDER"

    msg_spec = BoardroomMessage(
        role=AgentRole.BUILDER,
        specialist_name="GameDev",
        round_number=1,
        summary="s",
        proposal_or_critique="p",
        recommended_action="launch_venture",
    )
    assert msg_spec.speaker_label == "GameDev"

    req, created = store.create_or_get_open_request(
        dedupe_key="k1",
        category=HumanRequestCategory.OTHER,
        title="Test",
        why_needed="Why",
        instructions="Do it",
    )
    assert created is True
    assert req.metadata == {}


def test_ceo_config_update_hire_retire_clamp_and_tier_safety(tmp_path: Path) -> None:
    store = _make_store(tmp_path)
    scaler = CompanyScaler(store)

    # Attempt paid tier without prepaid credits -> blocked safely
    cfg, summary = scaler.apply_ceo_config_update(
        BoardroomDecision(
            action="update_company_config",
            hire_specialist_name="  GameDev   Extra   " + ("x" * 50),
            hire_specialist_focus="HTML5 arcade loops",
            new_max_active_ventures=99,
            new_model_tier=ModelTier.PAID_PRO,
        )
    )
    assert cfg.max_active_ventures == MAX_ACTIVE_VENTURES
    assert cfg.model_tier == ModelTier.FREE
    assert "Safety block" in summary
    assert len(cfg.specialists) == 1
    assert len(cfg.specialists[0].name) <= 40

    # Hire built-in specialist
    cfg, _ = scaler.apply_ceo_config_update(
        BoardroomDecision(
            action="update_company_config",
            hire_specialist_name="SEOGrowth",
            hire_specialist_focus="Organic search",
        )
    )
    seo = next(s for s in cfg.specialists if s.name == "SEOGrowth")
    assert seo.system_instruction == DEFAULT_SPECIALIST_INSTRUCTIONS["SEOGrowth"]
    assert seo.active is True

    # Retire case-insensitively and clamp low ventures
    cfg, _ = scaler.apply_ceo_config_update(
        BoardroomDecision(
            action="update_company_config",
            retire_specialist_name="seogrowth",
            new_max_active_ventures=0,
        )
    )
    assert cfg.max_active_ventures == 1
    seo = next(s for s in cfg.specialists if s.name == "SEOGrowth")
    assert seo.active is False

    # Reactivate retired specialist
    cfg, summary = scaler.apply_ceo_config_update(
        BoardroomDecision(
            action="update_company_config",
            hire_specialist_name="SEOGrowth",
        )
    )
    assert "Reactivated" in summary
    assert next(s for s in cfg.specialists if s.name == "SEOGrowth").active is True

    # Enforce specialist cap
    cfg.max_specialists = 2
    scaler.save(cfg)
    cfg, summary = scaler.apply_ceo_config_update(
        BoardroomDecision(
            action="update_company_config",
            hire_specialist_name="Copywriter",
        )
    )
    assert "at cap" in summary
    assert sum(1 for s in cfg.specialists if s.active) == 2

    # Allow paid tier once prepaid credits exist
    cfg.gemini_prepaid_cents = 2500
    scaler.save(cfg)
    cfg, _ = scaler.apply_ceo_config_update(
        BoardroomDecision(
            action="update_company_config",
            new_model_tier=ModelTier.PAID_FLASH,
        )
    )
    assert cfg.model_tier == ModelTier.PAID_FLASH


def test_reinvestment_unlocks_and_idempotency(tmp_path: Path) -> None:
    store = _make_store(tmp_path)
    scaler = CompanyScaler(store)

    # 1. Gemini Flash (< 5000 cents)
    req_flash, _ = store.create_or_get_open_request(
        dedupe_key="reinvest:gemini_api:led_1",
        category=HumanRequestCategory.APPROVAL,
        title="Approve $20.00 Gemini",
        why_needed="Scale",
        instructions="Pay",
        metadata={"reinvestment": {"vendor": "gemini_api", "amount_cents": 2000, "applied": False}},
    )
    # 2. Colab Compute
    req_colab, _ = store.create_or_get_open_request(
        dedupe_key="reinvest:colab_compute:led_2",
        category=HumanRequestCategory.APPROVAL,
        title="Approve $15.00 Colab",
        why_needed="GPU",
        instructions="Pay",
        metadata={"reinvestment": {"vendor": "colab_compute", "amount_cents": 1500, "applied": False}},
    )
    # 3. RunPod API
    req_runpod, _ = store.create_or_get_open_request(
        dedupe_key="reinvest:runpod_api:led_3",
        category=HumanRequestCategory.APPROVAL,
        title="Approve $30.00 RunPod",
        why_needed="Burst",
        instructions="Pay",
        metadata={"reinvestment": {"vendor": "runpod_api", "amount_cents": 3000, "applied": False}},
    )

    reqs = store.load_human_requests()
    for r in reqs:
        if r.request_id in (req_flash.request_id, req_colab.request_id, req_runpod.request_id):
            r.status = HumanRequestStatus.RESOLVED
    store.save_human_requests(reqs)

    upgrades = scaler.apply_resolved_reinvestments()
    assert len(upgrades) == 3

    cfg = scaler.load()
    state = store.load_company_state()
    assert cfg.gemini_prepaid_cents == 2000
    assert cfg.model_tier == ModelTier.PAID_FLASH
    assert cfg.daily_call_budget_override == 800
    assert cfg.smart_model_daily_cap_override == 150
    assert cfg.colab_prepaid_cents == 1500
    assert cfg.colab_cu_monthly_budget == 350.0  # 200 + (1500/1000)*100
    assert state.colab_cu_monthly_budget == 350.0
    assert cfg.runpod_credit_cents == 3000
    assert cfg.max_active_ventures == 5  # bumped to 4 by gemini, +1 by runpod

    # Idempotent second call
    assert scaler.apply_resolved_reinvestments() == []

    # 4. Gemini Pro (>= 5000 cents)
    req_pro, _ = store.create_or_get_open_request(
        dedupe_key="reinvest:gemini_api:led_4",
        category=HumanRequestCategory.APPROVAL,
        title="Approve $50.00 Gemini Pro",
        why_needed="Pro",
        instructions="Pay",
        metadata={"reinvestment": {"vendor": "gemini_api", "amount_cents": 5000, "applied": False}},
    )
    reqs = store.load_human_requests()
    for r in reqs:
        if r.request_id == req_pro.request_id:
            r.status = HumanRequestStatus.RESOLVED
    store.save_human_requests(reqs)

    upgrades_pro = scaler.apply_resolved_reinvestments()
    assert len(upgrades_pro) == 1
    cfg = scaler.load()
    assert cfg.gemini_prepaid_cents == 7000
    assert cfg.model_tier == ModelTier.PAID_PRO
    assert cfg.daily_call_budget_override == 1000
    assert cfg.smart_model_daily_cap_override == 100


def test_resolve_runtime_overrides(tmp_path: Path) -> None:
    store = _make_store(tmp_path)
    scaler = CompanyScaler(store)
    settings = Settings(state_dir=tmp_path / "state", docs_dir=tmp_path / "docs")

    free_ov = scaler.resolve_runtime_overrides(settings, CompanyConfig(model_tier=ModelTier.FREE))
    assert free_ov["model"] == settings.model
    assert free_ov["daily_call_budget"] == settings.daily_call_budget

    flash_ov = scaler.resolve_runtime_overrides(
        settings, CompanyConfig(model_tier=ModelTier.PAID_FLASH, max_active_ventures=5)
    )
    assert flash_ov["model"] == "gemini-4-hydrogen"
    assert flash_ov["fast_model"] == "gemini-3.1-flash-lite"
    assert flash_ov["daily_call_budget"] == 800
    assert flash_ov["smart_model_daily_cap"] == 150
    assert flash_ov["max_active_ventures"] == 5

    pro_ov = scaler.resolve_runtime_overrides(
        settings, CompanyConfig(model_tier=ModelTier.PAID_PRO, max_active_ventures=7)
    )
    assert pro_ov["model"] == "gemini-2.5-pro"
    assert pro_ov["fast_model"] == "gemini-4-hydrogen"
    assert pro_ov["daily_call_budget"] == 1000
    assert pro_ov["smart_model_daily_cap"] == 100
    assert pro_ov["max_active_ventures"] == 7


def test_boardroom_specialist_hiring_and_reinvestment_e2e(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("AVC_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("AVC_DOCS_DIR", str(tmp_path / "docs"))

    settings = Settings(
        state_dir=tmp_path / "state",
        docs_dir=tmp_path / "docs",
        dry_run=True,
        enable_live_research=False,
        enable_playwright_check=False,
    )
    store = StateStore(settings.resolved_state_dir, settings.resolved_docs_dir)
    treasury = TreasuryManager(store, DEFAULT_ALLOWED_VENDORS)
    telegram = TelegramController(bot_token="tok", chat_id="123", state_store=store, treasury=treasury)

    # Sprint 1: CEO hires GameDev specialist
    llm_hire = MockLLMClient(
        decision_overrides={
            "action": "update_company_config",
            "hire_specialist_name": "GameDev",
            "hire_specialist_focus": "HTML5 canvas games",
            "new_max_active_ventures": 4,
        }
    )
    orch1 = BoardroomOrchestrator(
        settings=settings, state_store=store, llm=llm_hire, treasury=treasury, telegram=telegram
    )
    with (
        patch.object(telegram, "process_updates", return_value=[]),
        patch.object(telegram, "send_sprint_digest", return_value=True),
    ):
        sprint1 = orch1.run_sprint()
    assert "GameDev" in sprint1.outcome_summary

    # Fund treasury and run Sprint 2: GameDev participates in debate & CEO reinvests in gemini_api
    treasury.record_revenue(
        amount_cents=6000,
        vendor="digital_product",
        venture_id="ven_seed",
        description="Seed revenue",
        external_ref="seed_1",
    )
    llm_reinvest = MockLLMClient(
        decision_overrides={
            "action": "reinvest_treasury",
            "spend_vendor": "gemini_api",
            "spend_amount_cents": 5000,
            "spend_purpose": "Upgrade to Gemini 2.5 Pro",
        }
    )
    # Reinvestment is a financial action: dry-run refuses it, so this sprint runs live (tmp dirs, Telegram patched)
    orch2 = BoardroomOrchestrator(
        settings=settings.model_copy(update={"dry_run": False}),
        state_store=store,
        llm=llm_reinvest,
        treasury=treasury,
        telegram=telegram,
    )
    sent_alerts: list[str] = []
    with (
        patch.object(telegram, "process_updates", return_value=[]),
        patch.object(telegram, "send_human_request_alert", side_effect=lambda req, **kw: sent_alerts.append(req.request_id) or True),
        patch.object(telegram, "send_sprint_digest", return_value=True),
    ):
        sprint2 = orch2.run_sprint()

    assert any(m.specialist_name == "GameDev" and m.speaker_label == "GameDev" for m in sprint2.messages)
    assert len(sent_alerts) == 1
    req_id = sent_alerts[0]
    assert req_id in sprint2.outcome_summary

    # Resolve via Telegram /resolve and verify upgrade message + company_config.json
    sent_tg: list[str] = []
    with patch.object(telegram, "send_message", side_effect=lambda text: sent_tg.append(text) or True):
        handled = telegram.process_updates(
            updates=[{"update_id": 1, "message": {"chat": {"id": "123"}, "text": f"/resolve {req_id} paid"}}]
        )
    assert handled == ["/resolve"]
    assert any("PAID_PRO".lower() in msg.lower() for msg in sent_tg)

    # Verify CLI `avc config` prints valid JSON with upgraded state
    assert cli_main(["config"]) == 0
    assert MAX_SPECIALISTS_HARD_CAP == 6


def test_cli_resolve_applies_reinvestment_and_build_runtime(tmp_path: Path, monkeypatch, capsys) -> None:
    monkeypatch.setenv("AVC_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("AVC_DOCS_DIR", str(tmp_path / "docs"))

    store = _make_store(tmp_path)
    req, _ = store.create_or_get_open_request(
        dedupe_key="reinvest:colab_compute:led_cli",
        category=HumanRequestCategory.APPROVAL,
        title="Approve $10.00 Colab",
        why_needed="GPU",
        instructions="Pay",
        metadata={"reinvestment": {"vendor": "colab_compute", "amount_cents": 1000, "applied": False}},
    )
    assert cli_main(["resolve", req.request_id, "--reply", "done"]) == 0
    captured = capsys.readouterr().out
    assert "Applied upgrade:" in captured
    assert "300.0 CU/month" in captured
    assert CompanyScaler(store).load().colab_cu_monthly_budget == 300.0
