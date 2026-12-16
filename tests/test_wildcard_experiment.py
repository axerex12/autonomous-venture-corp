import json
from pathlib import Path
from typing import List

from avc.agents import ROLE_INSTRUCTIONS
from avc.boardroom import BoardroomOrchestrator
from avc.config import Settings
from avc.llm import MockLLMClient
from avc.models import AgentRole, GPUJobStatus, VenturePhase, VentureRecord, VentureStatus, VentureType
from avc.state import StateStore
from avc.telegram_bot import TelegramController
from avc.treasury import TreasuryManager


class _PromptCapturingMockLLM(MockLLMClient):
    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self.grounded_prompts: List[str] = []

    def generate_grounded_text(
        self,
        *,
        system_instruction: str,
        prompt: str,
        use_search: bool = True,
        fast: bool = False,
    ) -> str:
        self.grounded_prompts.append(prompt)
        return super().generate_grounded_text(
            system_instruction=system_instruction,
            prompt=prompt,
            use_search=use_search,
            fast=fast,
        )


def _make_orchestrator(
    tmp_path: Path,
    *,
    llm: MockLLMClient,
    multi_sprint_mode: bool = False,
) -> tuple[BoardroomOrchestrator, StateStore]:
    settings = Settings(
        AVC_DRY_RUN=True,
        AVC_MULTI_SPRINT_MODE=multi_sprint_mode,
        AVC_ENABLE_PLAYWRIGHT_CHECK=False,
        AVC_ENABLE_LIVE_RESEARCH=True,  # offline: mock LLM gets MockMarketResearchScraper
        AVC_ROOT_DIR=tmp_path,
        AVC_STATE_DIR=tmp_path / "state",
        AVC_DOCS_DIR=tmp_path / "docs",
        GITHUB_REPO_SLUG="acme/avc-corp",
    )
    state_store = StateStore(settings.resolved_state_dir, settings.resolved_docs_dir)
    treasury = TreasuryManager(state_store, settings.allowed_vendors)
    telegram = TelegramController(bot_token="", chat_id="", state_store=state_store, treasury=treasury)
    orchestrator = BoardroomOrchestrator(
        settings=settings,
        state_store=state_store,
        llm=llm,
        treasury=treasury,
        telegram=telegram,
    )
    return orchestrator, state_store


def test_wildcard_experiment_oneshot_build_validate_qa_publish(tmp_path: Path) -> None:
    llm = MockLLMClient(preferred_venture_type="wildcard_experiment")
    orchestrator, state_store = _make_orchestrator(tmp_path, llm=llm, multi_sprint_mode=False)

    sprint = orchestrator.run_sprint()
    assert sprint.status == "completed"
    assert sprint.decision is not None
    assert sprint.decision.venture_type == VentureType.WILDCARD_EXPERIMENT

    ventures = state_store.load_ventures()
    assert len(ventures) == 1
    v = ventures[0]
    assert v.venture_type == VentureType.WILDCARD_EXPERIMENT
    assert v.status == VentureStatus.PUBLISHED
    assert v.phase == VenturePhase.POST_LAUNCH
    assert v.published_url == f"https://acme.github.io/avc-corp/experiments/{v.venture_id}/"
    assert v.demo_url == v.published_url

    exp_dir = state_store.docs_dir / "experiments" / v.venture_id
    assert (exp_dir / "index.html").is_file()
    assert (exp_dir / "meta.json").is_file()
    assert (exp_dir / "app" / "index.html").is_file()
    assert (exp_dir / "app" / "app.js").is_file()
    assert (exp_dir / "app" / "styles.css").is_file()
    assert (exp_dir / "app" / "data.js").is_file()
    assert (state_store.docs_dir / "experiments" / "index.html").is_file()

    showcase_html = (exp_dir / "index.html").read_text(encoding="utf-8")
    assert '<iframe src="./app/index.html"' in showcase_html
    assert "Launch Full-Screen Experiment" in showcase_html
    assert "../index.html" in showcase_html
    assert "../../index.html" in showcase_html

    artifact_dir = Path(v.artifact_dir)
    assert (artifact_dir / "promo_posts.json").is_file()

    jobs = state_store.load_gpu_queue()
    assert len(jobs) == 1
    assert jobs[0].venture_id == v.venture_id
    assert jobs[0].status == GPUJobStatus.QUEUED


def test_wildcard_experiment_multisprint_lifecycle(tmp_path: Path) -> None:
    llm = MockLLMClient(preferred_venture_type="wildcard_experiment")
    orchestrator, state_store = _make_orchestrator(tmp_path, llm=llm, multi_sprint_mode=True)

    # Sprint 1: SPEC -> BUILD_CORE
    s1 = orchestrator.run_sprint()
    assert s1.status == "completed"
    v = state_store.load_ventures()[0]
    assert v.venture_type == VentureType.WILDCARD_EXPERIMENT
    assert v.status == VentureStatus.BUILDING
    assert v.phase == VenturePhase.BUILD_CORE

    # Sprint 2: BUILD_CORE -> BUILD_POLISH
    s2 = orchestrator.run_sprint()
    assert s2.status == "completed"
    v = state_store.load_ventures()[0]
    assert v.status == VentureStatus.BUILDING
    assert v.phase == VenturePhase.BUILD_POLISH

    # Sprint 3: BUILD_POLISH -> LAUNCH_PAGE
    s3 = orchestrator.run_sprint()
    assert s3.status == "completed"
    v = state_store.load_ventures()[0]
    assert v.status == VentureStatus.BUILDING
    assert v.phase == VenturePhase.LAUNCH_PAGE
    assert v.bundle_path and Path(v.bundle_path).is_file()

    # Sprint 4: LAUNCH_PAGE -> QA_REVIEW -> PUBLISHED
    s4 = orchestrator.run_sprint()
    assert s4.status == "completed"
    v = state_store.load_ventures()[0]
    assert v.status == VentureStatus.PUBLISHED
    assert v.phase == VenturePhase.POST_LAUNCH
    assert (state_store.docs_dir / "experiments" / v.venture_id / "index.html").is_file()
    assert (state_store.docs_dir / "experiments" / v.venture_id / "app" / "index.html").is_file()


def test_wildcard_experiment_self_healing_qa_repair_loop(tmp_path: Path) -> None:
    llm = MockLLMClient(preferred_venture_type="wildcard_experiment", initial_bad_html=True)
    orchestrator, state_store = _make_orchestrator(tmp_path, llm=llm, multi_sprint_mode=False)

    sprint = orchestrator.run_sprint()
    assert sprint.status == "completed"

    v = state_store.load_ventures()[0]
    assert v.status == VentureStatus.PUBLISHED
    assert len(v.metadata.get("repair_history") or []) >= 1
    assert (state_store.docs_dir / "experiments" / v.venture_id / "app" / "index.html").is_file()


def test_creative_independence_prompts_and_allocation_context_injection(tmp_path: Path) -> None:
    researcher_prompt = ROLE_INSTRUCTIONS[AgentRole.RESEARCHER].lower()
    assert "lemon squeezy" not in researcher_prompt
    assert "demand evidence" in researcher_prompt
    assert "stale" in researcher_prompt or "saturated" in researcher_prompt
    assert "$0" in researcher_prompt
    assert "tos" in researcher_prompt
    assert "copyright" in researcher_prompt

    ceo_prompt = ROLE_INSTRUCTIONS[AgentRole.CEO].lower()
    # Batch 7: no moonshot prompt hint/target; allocation is code-enforced.
    assert "moonshot" not in ceo_prompt and "30%" not in ceo_prompt
    assert "portfolio allocation" in ceo_prompt
    assert "request_human_help" in ceo_prompt
    assert "stale" in ceo_prompt or "saturated" in ceo_prompt
    assert "$0" in ceo_prompt
    assert "qa veto" in ceo_prompt

    llm = _PromptCapturingMockLLM(preferred_venture_type="wildcard_experiment")
    orchestrator, state_store = _make_orchestrator(tmp_path, llm=llm, multi_sprint_mode=False)

    # Seed 4 digital_product ventures; allocation state goes to the researcher
    for i in range(4):
        state_store.upsert_venture(
            VentureRecord(
                venture_id=f"ven_seed_{i}",
                title=f"Seed Product {i}",
                venture_type=VentureType.DIGITAL_PRODUCT,
                status=VentureStatus.PUBLISHED,
                phase=VenturePhase.POST_LAUNCH,
            )
        )

    orchestrator.run_sprint()
    assert llm.grounded_prompts
    captured = llm.grounded_prompts[0]
    assert "moonshot" not in captured.lower()
    assert "Portfolio allocation (enforced in code at launch" in captured
    assert "wildcard" in captured
