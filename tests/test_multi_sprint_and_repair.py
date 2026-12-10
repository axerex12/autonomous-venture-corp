import json
import zipfile
from pathlib import Path
from typing import List

from avc.boardroom import BoardroomOrchestrator
from avc.config import Settings
from avc.llm import MockLLMClient
from avc.models import GPUJobStatus, VenturePhase, VentureStatus
from avc.research import LiveMarketDigest, MarketResearchScraper, MarketSignalItem
from avc.state import StateStore
from avc.telegram_bot import TelegramController
from avc.treasury import TreasuryManager


class _PromptCapturingMockLLM(MockLLMClient):
    """MockLLMClient subclass that records prompts passed to generate_grounded_text."""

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


class _StubScraper(MarketResearchScraper):
    """Deterministic in-memory MarketResearchScraper for offline tests."""

    def gather_digest(self) -> LiveMarketDigest:
        return LiveMarketDigest(
            sources_succeeded=["hacker_news", "reddit"],
            sources_failed={},
            items=[
                MarketSignalItem(
                    source="hacker_news",
                    title="Show HN: Offline Invoice & Runway Estimator",
                    url="https://news.ycombinator.com/item?id=12345",
                    summary="Solo founders asking for simple offline calculators.",
                    score=142,
                    tags=["show_hn"],
                ),
                MarketSignalItem(
                    source="reddit",
                    title="How do you price freelance retainers?",
                    url="https://reddit.com/r/freelance/comments/abc",
                    summary="Looking for a tax-buffer and rate calculator.",
                    score=88,
                    tags=["r/freelance"],
                ),
            ],
        )


def _make_orchestrator(
    tmp_path: Path,
    *,
    llm: MockLLMClient | None = None,
    multi_sprint_mode: bool = True,
    max_repair_passes: int = 2,
    scraper: MarketResearchScraper | None = None,
):
    settings = Settings(
        AVC_DRY_RUN=True,
        AVC_MULTI_SPRINT_MODE=multi_sprint_mode,
        AVC_MAX_REPAIR_PASSES=max_repair_passes,
        AVC_ENABLE_PLAYWRIGHT_CHECK=False,
        AVC_ROOT_DIR=tmp_path,
        AVC_STATE_DIR=tmp_path / "state",
        AVC_DOCS_DIR=tmp_path / "docs",
        GITHUB_REPO_SLUG="owner/autonomous-venture-corp",
    )
    store = StateStore(settings.resolved_state_dir, settings.resolved_docs_dir)
    treasury = TreasuryManager(store, settings.allowed_vendors)
    telegram = TelegramController(bot_token="", chat_id="", state_store=store, treasury=treasury)
    client = llm or MockLLMClient()
    orch = BoardroomOrchestrator(
        settings=settings,
        state_store=store,
        llm=client,
        treasury=treasury,
        telegram=telegram,
        scraper=scraper,
    )
    return store, orch, client


def test_full_4_sprint_deep_project_lifecycle(tmp_path: Path) -> None:
    store, orch, _ = _make_orchestrator(tmp_path, multi_sprint_mode=True)

    # Sprint 1: SPEC -> BUILD_CORE
    s1 = orch.run_sprint()
    assert s1.status == "completed"
    assert s1.decision is not None and s1.decision.action == "launch_venture"
    v1 = store.load_ventures()[0]
    assert v1.status == VentureStatus.BUILDING
    assert v1.phase == VenturePhase.BUILD_CORE
    assert v1.phase_sprint_count == 1
    assert (Path(v1.artifact_dir) / "spec.json").exists()

    # Sprint 2: BUILD_CORE -> BUILD_POLISH
    s2 = orch.run_sprint()
    assert s2.status == "completed"
    assert s2.decision is not None and s2.decision.action == "advance_venture"
    v2 = store.load_ventures()[0]
    assert v2.status == VentureStatus.BUILDING
    assert v2.phase == VenturePhase.BUILD_POLISH
    assert v2.phase_sprint_count == 2
    for fname in ("index.html", "styles.css", "app.js", "data.js"):
        assert (Path(v2.artifact_dir) / fname).exists()

    # Sprint 3: BUILD_POLISH -> LAUNCH_PAGE
    s3 = orch.run_sprint()
    assert s3.status == "completed"
    assert s3.decision is not None and s3.decision.action == "advance_venture"
    v3 = store.load_ventures()[0]
    assert v3.status == VentureStatus.BUILDING
    assert v3.phase == VenturePhase.LAUNCH_PAGE
    assert v3.phase_sprint_count == 3
    assert (Path(v3.artifact_dir) / "guide.md").exists()
    assert (Path(v3.artifact_dir) / "README.md").exists()
    assert Path(v3.bundle_path).exists()

    # Sprint 4: LAUNCH_PAGE -> QA_REVIEW -> PUBLISHED / POST_LAUNCH
    s4 = orch.run_sprint()
    assert s4.status == "completed"
    assert s4.decision is not None and s4.decision.action == "advance_venture"
    assert s4.qa_result is not None and s4.qa_result.approved
    v4 = store.load_ventures()[0]
    assert v4.status == VentureStatus.PUBLISHED
    assert v4.phase == VenturePhase.POST_LAUNCH
    assert v4.phase_sprint_count == 4
    assert v4.demo_url.endswith(f"/products/{v4.venture_id}/")

    # Verify multi-file bundle.zip contents
    with zipfile.ZipFile(v4.bundle_path, "r") as zf:
        names = set(zf.namelist())
    assert {"index.html", "styles.css", "app.js", "data.js", "guide.md", "README.md"}.issubset(names)

    # Verify deployed landing page, live demo, catalog, promo_posts.json, and promo GPUJob
    docs_dir = tmp_path / "docs"
    assert (docs_dir / "products" / v4.venture_id / "index.html").exists()
    assert (docs_dir / "products" / v4.venture_id / "demo" / "index.html").exists()
    assert (docs_dir / "products" / "index.html").exists()
    assert (Path(v4.artifact_dir) / "promo_posts.json").exists()

    jobs = store.load_gpu_queue()
    assert len(jobs) == 1
    assert jobs[0].venture_id == v4.venture_id
    assert jobs[0].status == GPUJobStatus.QUEUED
    assert jobs[0].spec_path.endswith("promo_render_spec.json")


def test_self_healing_qa_repair_loop(tmp_path: Path) -> None:
    llm = MockLLMClient(
        qa_results_sequence=[
            {
                "approved": False,
                "score": 55,
                "policy_violations": [],
                "blocking_issues": ["Missing CSV export button label"],
                "feedback": "Fix export button clarity before shipping.",
            },
            {
                "approved": True,
                "score": 91,
                "policy_violations": [],
                "blocking_issues": [],
                "feedback": "Repaired and verified.",
            },
        ]
    )
    store, orch, _ = _make_orchestrator(tmp_path, llm=llm, multi_sprint_mode=False)
    sprint = orch.run_sprint()

    assert sprint.status == "completed"
    assert sprint.repair_passes == 1
    assert sprint.qa_result is not None and sprint.qa_result.approved
    v = store.load_ventures()[0]
    assert v.status == VentureStatus.PUBLISHED
    assert len(v.metadata.get("repair_history", [])) == 1


def test_failed_repair_rejects_instead_of_crashing(tmp_path: Path, monkeypatch) -> None:
    def boom(*_args, **_kwargs):
        raise RuntimeError("503 service_unavailable")

    monkeypatch.setattr("avc.agents.BuilderAgent.repair_digital_product", boom)
    llm = MockLLMClient(qa_approve=False, qa_score=40)
    store, orch, _ = _make_orchestrator(tmp_path, llm=llm, multi_sprint_mode=False)
    sprint = orch.run_sprint()

    assert sprint.status == "completed"
    assert "VETOED" in sprint.outcome_summary
    assert store.load_ventures()[0].status == VentureStatus.QA_REJECTED


def test_self_healing_static_validation_repair_loop(tmp_path: Path) -> None:
    llm = MockLLMClient(initial_bad_html=True, qa_approve=True, qa_score=90)
    store, orch, _ = _make_orchestrator(tmp_path, llm=llm, multi_sprint_mode=False)
    sprint = orch.run_sprint()

    assert sprint.status == "completed"
    assert sprint.repair_passes == 1
    assert sprint.qa_result is not None and sprint.qa_result.approved
    v = store.load_ventures()[0]
    assert v.status == VentureStatus.PUBLISHED
    assert len(v.metadata.get("repair_history", [])) == 1


def test_playbook_memory_loop_persists_and_injects_lessons(tmp_path: Path) -> None:
    llm_reject = _PromptCapturingMockLLM(qa_approve=False, qa_score=40)
    store, orch1, _ = _make_orchestrator(
        tmp_path,
        llm=llm_reject,
        multi_sprint_mode=False,
        max_repair_passes=0,
    )
    s1 = orch1.run_sprint()
    assert s1.status == "completed"
    assert "VETOED" in s1.outcome_summary

    pb = store.load_playbook()
    assert any(les.category == "qa_rejection" for les in pb.lessons)
    assert len(pb.rejected_patterns) >= 1

    # Second sprint should inject the recorded playbook lesson into Researcher prompt
    llm_next = _PromptCapturingMockLLM(qa_approve=True, qa_score=88)
    _, orch2, _ = _make_orchestrator(tmp_path, llm=llm_next, multi_sprint_mode=False)
    s2 = orch2.run_sprint()
    assert s2.status == "completed"
    assert llm_next.grounded_prompts
    assert "Company Playbook & Lessons" in llm_next.grounded_prompts[0]
    assert "Mock QA rejection" in llm_next.grounded_prompts[0]


def test_live_research_injection_into_researcher_and_sprint(tmp_path: Path) -> None:
    llm = _PromptCapturingMockLLM()
    store, orch, _ = _make_orchestrator(
        tmp_path,
        llm=llm,
        multi_sprint_mode=False,
        scraper=_StubScraper(),
    )
    sprint = orch.run_sprint()

    assert sprint.status == "completed"
    assert len(sprint.market_signals) == 2
    assert sprint.market_signals[0]["source"] == "hacker_news"
    assert llm.grounded_prompts
    assert "Live Market Signals" in llm.grounded_prompts[0]
    assert "Offline Invoice & Runway Estimator" in llm.grounded_prompts[0]
