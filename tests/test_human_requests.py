import json
from pathlib import Path

from avc.boardroom import BoardroomOrchestrator
from avc.config import Settings
from avc.llm import MockLLMClient
from avc.models import HumanRequestStatus, VentureStatus
from avc.state import StateStore
from avc.telegram_bot import TelegramController
from avc.treasury import TreasuryManager


def _make_orch(tmp_path: Path, *, dry_run: bool = True, force_action: str | None = None):
    settings = Settings(
        AVC_DRY_RUN=dry_run,
        AVC_MULTI_SPRINT_MODE=False,
        AVC_ROOT_DIR=tmp_path,
        AVC_STATE_DIR=tmp_path / "state",
        AVC_DOCS_DIR=tmp_path / "docs",
        GITHUB_REPO_SLUG="axerex12/autonomous-venture-corp",
    )
    store = StateStore(settings.resolved_state_dir, settings.resolved_docs_dir)
    treasury = TreasuryManager(store, settings.allowed_vendors)
    telegram = TelegramController(bot_token="", chat_id="12345", state_store=store, treasury=treasury)
    llm = MockLLMClient(force_action=force_action)
    orch = BoardroomOrchestrator(
        settings=settings,
        state_store=store,
        llm=llm,
        treasury=treasury,
        telegram=telegram,
    )
    return store, telegram, orch


def test_ceo_request_human_help_creates_and_dedupes(tmp_path: Path) -> None:
    store, _, orch = _make_orch(tmp_path, dry_run=True, force_action="request_human_help")

    s1 = orch.run_sprint()
    assert s1.status == "completed"
    reqs = store.load_human_requests()
    assert len(reqs) == 1
    assert reqs[0].status == HumanRequestStatus.OPEN
    assert "LEMONSQUEEZY_API_KEY" in reqs[0].required_secrets

    # Second sprint with identical help request should deduplicate
    s2 = orch.run_sprint()
    assert s2.status == "completed"
    assert len(store.load_human_requests()) == 1

    dash = json.loads((tmp_path / "docs" / "data" / "dashboard.json").read_text(encoding="utf-8"))
    assert len(dash["human_requests"]) == 1


def test_live_missing_secrets_parks_venture_and_asks_owner(tmp_path: Path) -> None:
    store, _, orch = _make_orch(tmp_path, dry_run=False)
    sprint = orch.run_sprint()

    assert sprint.status == "completed"
    assert "awaiting owner secrets" in sprint.outcome_summary

    ventures = store.load_ventures()
    assert len(ventures) == 1
    assert ventures[0].status == VentureStatus.AWAITING_HUMAN

    reqs = store.load_human_requests()
    assert len(reqs) == 1
    assert reqs[0].dedupe_key == "missing_secrets:digital_product"
    assert set(reqs[0].required_secrets) == {"LEMONSQUEEZY_API_KEY", "LEMONSQUEEZY_STORE_ID"}

    # Resuming in dry-run (or once keys are added) publishes the parked venture & auto-resolves request
    _, _, orch_resume = _make_orch(tmp_path, dry_run=True)
    sprint2 = orch_resume.run_sprint()
    assert sprint2.status == "completed"
    assert "Resumed" in sprint2.outcome_summary
    assert store.load_ventures()[0].status == VentureStatus.PUBLISHED
    assert store.load_human_requests()[0].status == HumanRequestStatus.RESOLVED


def test_telegram_requests_resolve_and_decline(tmp_path: Path) -> None:
    store, tg, orch = _make_orch(tmp_path, dry_run=True, force_action="request_human_help")
    orch.run_sprint()
    req_id = store.load_human_requests()[0].request_id

    handled = tg.process_updates(
        updates=[
            {"update_id": 1, "message": {"chat": {"id": "99999"}, "text": f"/resolve {req_id}"}},
            {"update_id": 2, "message": {"chat": {"id": "12345"}, "text": "/requests"}},
            {"update_id": 3, "message": {"chat": {"id": "12345"}, "text": f"/resolve {req_id} keys added"}},
        ]
    )
    assert handled == ["/requests", "/resolve"]
    req = store.load_human_requests()[0]
    assert req.status == HumanRequestStatus.RESOLVED
    assert req.human_reply == "keys added"

    handled_dec = tg.process_updates(
        updates=[
            {"update_id": 4, "message": {"chat": {"id": "12345"}, "text": f"/decline {req_id} skip youtube"}}
        ]
    )
    assert handled_dec == ["/decline"]
    req_after = store.load_human_requests()[0]
    assert req_after.status == HumanRequestStatus.DECLINED
    assert req_after.human_reply == "skip youtube"
