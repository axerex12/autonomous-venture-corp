import json
from pathlib import Path

from avc.boardroom import BoardroomOrchestrator
from avc.config import Settings
from avc.dashboard_public import _sanitize_venture, _worker_log
from avc.llm import MockLLMClient
from avc.models import AgentEvent, SprintMeeting, VentureRecord, VentureType
from avc.state import StateStore
from avc.telegram_bot import TelegramController
from avc.treasury import TreasuryManager


def _make_orchestrator(tmp_path: Path, llm: MockLLMClient) -> tuple[StateStore, BoardroomOrchestrator]:
    state_store = StateStore(state_dir=tmp_path / "state", docs_dir=tmp_path / "docs")
    settings = Settings(
        root_dir=tmp_path,
        state_dir=tmp_path / "state",
        docs_dir=tmp_path / "docs",
        dry_run=True,
        multi_sprint_mode=False,
        enable_live_research=True,  # offline: mock LLM gets MockMarketResearchScraper
        enable_playwright_check=False,
    )
    treasury = TreasuryManager(state_store, settings.allowed_vendors)
    telegram = TelegramController(bot_token="", chat_id="", state_store=state_store, treasury=treasury)
    orch = BoardroomOrchestrator(
        settings=settings,
        state_store=state_store,
        llm=llm,
        treasury=treasury,
        telegram=telegram,
    )
    return state_store, orch


def test_sprint_emits_ordered_events_with_zero_extra_llm_calls(tmp_path: Path) -> None:
    llm = MockLLMClient(initial_bad_html=True)
    _, orch = _make_orchestrator(tmp_path, llm)

    sprint = orch.run_sprint()

    assert sprint.status == "completed"
    assert len(sprint.events) >= 8
    seqs = [ev.seq for ev in sprint.events]
    assert seqs == list(range(1, len(sprint.events) + 1))

    kinds = [ev.kind for ev in sprint.events]
    assert kinds[0] == "sprint_start"
    assert "research_brief" in kinds
    assert "debate_turn" in kinds
    assert "decision" in kinds
    assert "qa_veto" in kinds
    assert "repair_pass" in kinds
    assert "qa_pass" in kinds
    assert "publish" in kinds
    assert kinds[-1] == "sprint_end"

    # Observer telemetry must never add extra LLM calls (MockLLMClient counts calls_made_in_run)
    assert sprint.llm_calls_used == llm.calls_made_in_run


def test_roster_hire_and_fire_emit_specialist_events(tmp_path: Path) -> None:
    hire_llm = MockLLMClient(
        decision_overrides={
            "action": "update_company_config",
            "hire_specialist_name": "GameDev",
            "hire_specialist_focus": "HTML5 Canvas",
        }
    )
    _, orch_hire = _make_orchestrator(tmp_path, hire_llm)
    s1 = orch_hire.run_sprint()
    hire_events = [ev for ev in s1.events if ev.kind == "roster_hire"]
    assert len(hire_events) == 1
    assert hire_events[0].specialist_name == "GameDev"

    fire_llm = MockLLMClient(
        decision_overrides={
            "action": "update_company_config",
            "fire_specialist_name": "GameDev",
        }
    )
    _, orch_fire = _make_orchestrator(tmp_path, fire_llm)
    s2 = orch_fire.run_sprint()
    fire_events = [ev for ev in s2.events if ev.kind == "roster_fire"]
    assert len(fire_events) == 1
    assert fire_events[0].specialist_name == "GameDev"


def test_export_dashboard_includes_recent_sprints(tmp_path: Path) -> None:
    llm = MockLLMClient()
    store, orch = _make_orchestrator(tmp_path, llm)
    s1 = orch.run_sprint()
    s2 = orch.run_sprint()

    out = store.export_dashboard(
        dry_run=True,
        treasury_summary={"total_revenue_cents": 0, "total_expense_cents": 0, "available_balance_cents": 0},
    )
    data = json.loads(out.read_text(encoding="utf-8"))
    assert "recent_sprints" in data
    ids = [sp["sprint_id"] for sp in data["recent_sprints"]]
    assert set(ids) == {s1.sprint_id, s2.sprint_id}
    assert data["latest_sprint"]["sprint_id"] == ids[-1]


def test_worker_log_keeps_each_workers_last_steps_newest_first() -> None:
    def ev(n: int, role: str, kind: str, text: str, **extra) -> AgentEvent:
        return AgentEvent(event_id=f"e{n}", seq=n, sprint_id="s", actor_role=role, kind=kind, title=kind, text=text, **extra)

    sprints = [SprintMeeting(sprint_id="s", events=[
        ev(1, "CEO", "sprint_start", "Kicking off"),
        *[ev(n, "BUILDER", "debate_turn", f"turn {n}") for n in range(2, 22)],
        ev(22, "RESEARCHER", "research_brief", "AVC launch check (written by AVC, not a model): 1 quote"),
        ev(23, "SPECIALIST", "specialist_work", "long text", specialist_name="WpDev",
           metadata={"summary": "short, see C:\\Users\\someone\\file.txt"}),
        ev(24, "GROWTH", "debate_turn", "The owner said 'Start building something, already!' so we launch"),
        ev(25, "QA_CRITIC", "debate_turn", "There is no willingness to pay evidence here"),
    ])]
    log = _worker_log(sprints, ["start building something already", "ok", "Find quotes with willingness to pay evidence first"])

    assert set(log) == {"BUILDER", "WpDev", "GROWTH", "QA_CRITIC"}  # a sprint start and AVC's own notes are nobody's work
    assert log["BUILDER"]["counts"] == {"debate_turn": 20}
    assert [e["text"] for e in log["BUILDER"]["entries"]] == [f"turn {n}" for n in range(21, 5, -1)]
    assert log["WpDev"]["entries"][0]["text"] == "short, see [REDACTED_PATH]"
    assert log["GROWTH"]["entries"][0]["text"] == ""  # the owner's own words stay private
    assert log["QA_CRITIC"]["entries"][0]["text"]  # a common phrase is not a quote


def test_public_venture_says_what_it_started_from() -> None:
    def started(evidence: dict) -> str:
        venture = VentureRecord(venture_id="v", title="T", venture_type=VentureType.DIGITAL_PRODUCT, thesis="x",
                                metadata={"demand_evidence": evidence})
        return _sanitize_venture(venture).metadata["started_from"]

    assert started({"free_choice": {}, "free_tool": {}}) == "free_choice"
    assert started({"free_tool": {}}) == "one_person"
    assert started({"verified": {}}) == "two_people"
