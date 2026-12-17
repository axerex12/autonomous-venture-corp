from pathlib import Path

from avc.boardroom import BoardroomOrchestrator
from avc.config import Settings
from avc.llm import MockLLMClient
from avc.models import (
    BoardroomDecision,
    SpecialistAgentConfig,
    SpecialtyStage,
    VentureStatus,
    VentureType,
)
from avc.scaling import CompanyScaler
from avc.state import StateStore
from avc.telegram_bot import TelegramController
from avc.treasury import TreasuryManager


def _make_setup(tmp_path: Path, *, llm: MockLLMClient, multi_sprint_mode: bool = False):
    settings = Settings(
        AVC_DRY_RUN=True,
        AVC_MULTI_SPRINT_MODE=multi_sprint_mode,
        AVC_ENABLE_LIVE_RESEARCH=True,  # offline: mock LLM gets MockMarketResearchScraper
        AVC_ENABLE_PLAYWRIGHT_CHECK=False,
        AVC_ROOT_DIR=tmp_path,
        AVC_STATE_DIR=tmp_path / "state",
        AVC_DOCS_DIR=tmp_path / "docs",
        GITHUB_REPO_SLUG="axerex12/autonomous-venture-corp",
    )
    store = StateStore(settings.resolved_state_dir, settings.resolved_docs_dir)
    treasury = TreasuryManager(store, settings.allowed_vendors)
    tg = TelegramController(bot_token="", chat_id="", state_store=store, treasury=treasury)
    orch = BoardroomOrchestrator(
        settings=settings,
        state_store=store,
        llm=llm,
        treasury=treasury,
        telegram=tg,
    )
    return store, CompanyScaler(store), treasury, orch


def test_permanent_fire_and_core_role_protection(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "state", tmp_path / "docs")
    scaler = CompanyScaler(store)

    # Hire a specialist
    cfg, summary = scaler.apply_ceo_config_update(
        BoardroomDecision(
            action="update_company_config",
            hire_specialist_name="DeadWeightBot",
            hire_specialist_stage=SpecialtyStage.GROWTH,
            hire_specialist_focus="Generic hype",
        )
    )
    assert "Hired specialist DeadWeightBot [growth]" in summary
    assert len(cfg.specialists) == 1

    # Protected core roles cannot be fired, retired, or overwritten
    for protected in ("CEO", "QA_CRITIC", "qa critic"):
        cfg, msg = scaler.apply_ceo_config_update(
            BoardroomDecision(
                action="update_company_config",
                fire_specialist_name=protected,
                retire_specialist_name=protected,
                hire_specialist_name=protected,
            )
        )
        assert "Safety block" in msg

    # Permanent fire removes DeadWeightBot completely from state/company_config.json
    cfg, msg = scaler.apply_ceo_config_update(
        BoardroomDecision(action="update_company_config", fire_specialist_name="DeadWeightBot")
    )
    assert "Fired specialist DeadWeightBot" in msg
    assert cfg.specialists == []


def test_concurrent_hire_fire_and_stage_execution_in_single_sprint(tmp_path: Path) -> None:
    # Seed an underperforming specialist to be fired inline while hiring a new BUILD specialist
    llm = MockLLMClient(
        decision_overrides={
            "action": "launch_venture",
            "venture_type": "digital_product",
            "title": "Freelance Runway Planner",  # the mock brief's researched topic
            "thesis": "Runway planning for freelancers",
            "price_cents": 1900,
            "fire_specialist_name": "OldSlacker",
            "hire_specialist_name": "PixelCraft",
            "hire_specialist_stage": "build",
            "hire_specialist_focus": "Interactive UI & Canvas",
            "hire_specialist_instruction": "You are PixelCraft, an expert UI/Canvas builder.",
        }
    )
    store, scaler, _, orch = _make_setup(tmp_path, llm=llm, multi_sprint_mode=False)

    cfg = scaler.load()
    cfg.specialists.append(
        SpecialistAgentConfig(
            name="OldSlacker",
            system_instruction="Old slacker.",
            specialty_stage=SpecialtyStage.GROWTH,
            sprints_participated=5,
            ventures_qa_rejected=3,
        )
    )
    scaler.save(cfg)

    sprint = orch.run_sprint()
    assert sprint.status == "completed"
    assert "Published" in sprint.outcome_summary
    assert "Fired specialist OldSlacker" in sprint.outcome_summary
    assert "Hired specialist PixelCraft [build]" in sprint.outcome_summary

    # Verify PixelCraft executed during BUILD stage and got credited on venture + scorecard
    ventures = store.load_ventures()
    assert len(ventures) == 1
    assert "PixelCraft" in ventures[0].contributing_specialists

    cfg_after = scaler.load()
    assert [s.name for s in cfg_after.specialists] == ["PixelCraft"]
    pixel = cfg_after.specialists[0]
    assert pixel.specialty_stage == SpecialtyStage.BUILD
    assert pixel.sprints_participated == 1
    assert pixel.ventures_shipped == 1
    assert pixel.ventures_qa_rejected == 0


def test_all_specialty_stages_execute_and_track_outcomes(tmp_path: Path) -> None:
    llm = MockLLMClient(preferred_venture_type="digital_product")
    store, scaler, treasury, orch = _make_setup(tmp_path, llm=llm, multi_sprint_mode=False)

    cfg = scaler.load()
    cfg.max_specialists = 5
    cfg.specialists = [
        SpecialistAgentConfig(
            name="TrendScout",
            system_instruction="You are TrendScout.",
            specialty_stage=SpecialtyStage.RESEARCH,
        ),
        SpecialistAgentConfig(
            name="ArchBuilder",
            system_instruction="You are ArchBuilder.",
            specialty_stage=SpecialtyStage.BUILD,
        ),
        SpecialistAgentConfig(
            name="ViralCopywriter",
            system_instruction="You are ViralCopywriter.",
            specialty_stage=SpecialtyStage.GROWTH,
        ),
        SpecialistAgentConfig(
            name="SecurityAuditor",
            system_instruction="You are SecurityAuditor.",
            specialty_stage=SpecialtyStage.QA,
        ),
    ]
    scaler.save(cfg)

    sprint = orch.run_sprint()
    assert sprint.status == "completed"
    assert "TrendScout" in sprint.research_brief or len(sprint.messages) > 0

    venture = store.load_ventures()[0]
    assert venture.status == VentureStatus.PUBLISHED
    assert "ArchBuilder" in venture.contributing_specialists
    assert "ViralCopywriter" in venture.contributing_specialists
    assert "SecurityAuditor" in venture.contributing_specialists
    assert "specialist_growth_notes" in venture.metadata

    # Simulate revenue attribution for contributing specialists
    scaler.record_venture_outcome(venture.contributing_specialists, revenue_cents=2500)
    prompt_line = scaler.format_for_prompt()
    assert "ArchBuilder[build]" in prompt_line
    assert "rev=$25.00" in prompt_line

    # Verify QA rejection increments ventures_qa_rejected
    # (rename first: relaunching the same mock title would be skipped as a duplicate)
    venture.title = "Earlier Shipped Product"
    store.upsert_venture(venture)
    llm_reject = MockLLMClient(qa_approve=False, preferred_venture_type="digital_product")
    orch_reject = BoardroomOrchestrator(
        settings=orch.settings,
        state_store=store,
        llm=llm_reject,
        treasury=treasury,
        telegram=orch.telegram,
    )
    orch_reject.run_sprint()
    arch_after = next(s for s in scaler.load().specialists if s.name == "ArchBuilder")
    assert arch_after.ventures_qa_rejected == 1
