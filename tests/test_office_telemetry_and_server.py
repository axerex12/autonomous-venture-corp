import json
import threading
import time
import urllib.request
from pathlib import Path

from avc.boardroom import BoardroomOrchestrator
from avc.config import Settings
from avc.llm import MockLLMClient
from avc.server import create_office_server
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
        enable_live_research=False,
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
    store, orch = _make_orchestrator(tmp_path, llm)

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
    assert store.live_events_path.exists()
    live_events = store.read_live_events(after_seq=0)
    assert len(live_events) == len(sprint.events)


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


def test_office_server_serves_health_static_and_isolated_demo_sprint(tmp_path: Path) -> None:
    store = StateStore(state_dir=tmp_path / "state", docs_dir=tmp_path / "docs")
    (store.docs_dir / "index.html").write_text("<h1>Office HQ</h1>", encoding="utf-8")
    store.export_dashboard(
        dry_run=True,
        treasury_summary={"total_revenue_cents": 0, "total_expense_cents": 0, "available_balance_cents": 0},
    )

    server = create_office_server(store, host="127.0.0.1", port=0)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    try:
        base = f"http://127.0.0.1:{port}"
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(f"{base}/api/health", timeout=5) as resp:
            assert resp.status == 200
            health = json.loads(resp.read().decode("utf-8"))
            assert health["ok"] is True
            assert health["mode"] == "local_live"

        with opener.open(f"{base}/data/dashboard.json", timeout=5) as resp:
            assert resp.status == 200
            dash = json.loads(resp.read().decode("utf-8"))
            assert dash["dry_run"] is True

        req = urllib.request.Request(f"{base}/api/demo-sprint", method="POST", data=b"")
        with opener.open(req, timeout=5) as resp:
            assert resp.status == 202
            body = json.loads(resp.read().decode("utf-8"))
            assert body["ok"] is True

        # Wait briefly for isolated demo sprint to finish and verify real state was NOT touched
        deadline = time.monotonic() + 20.0
        while time.monotonic() < deadline:
            with opener.open(f"{base}/api/health", timeout=5) as resp:
                if not json.loads(resp.read().decode("utf-8"))["demo_running"]:
                    break
            time.sleep(0.2)

        assert store.load_ventures() == []
        assert store.load_company_state().sprint_count == 0
    finally:
        server.shutdown()
        server.server_close()
