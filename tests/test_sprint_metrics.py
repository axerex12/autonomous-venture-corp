"""Tests verifying execution status is separated from commercial business progress."""

from __future__ import annotations

import json
from pathlib import Path

import httpx

from avc.boardroom import BoardroomOrchestrator
from avc.config import Settings
from avc.llm import MockLLMClient
from avc.models import SprintMeeting, VentureType
from avc.state import StateStore
from avc.telegram_bot import TelegramController
from avc.treasury import TreasuryManager


def _make_orch(
    tmp_path: Path,
    *,
    dry_run: bool = True,
    qa_approve: bool = True,
    force_action: str | None = None,
    polar_token: str = "",
) -> tuple[StateStore, BoardroomOrchestrator]:
    settings = Settings(
        AVC_DRY_RUN=dry_run,
        AVC_MULTI_SPRINT_MODE=False,
        AVC_ENABLE_PLAYWRIGHT_CHECK=False,
        POLAR_ACCESS_TOKEN=polar_token,
        AVC_ROOT_DIR=tmp_path,
        AVC_STATE_DIR=tmp_path / "state",
        AVC_DOCS_DIR=tmp_path / "docs",
    )
    store = StateStore(settings.resolved_state_dir, settings.resolved_docs_dir)
    treasury = TreasuryManager(store, settings.allowed_vendors)
    tg = TelegramController(bot_token="", chat_id="", state_store=store, treasury=treasury)
    llm = MockLLMClient(qa_approve=qa_approve, force_action=force_action, preferred_venture_type="digital_product")
    orch = BoardroomOrchestrator(settings=settings, state_store=store, llm=llm, treasury=treasury, telegram=tg)
    return store, orch


def test_dry_run_simulated_publish_reports_no_live_business_progress(tmp_path: Path) -> None:
    _, orch = _make_orch(tmp_path, dry_run=True, qa_approve=True)
    sprint = orch.run_sprint()

    assert sprint.metrics is not None
    assert sprint.metrics.execution_status == "completed"
    assert sprint.metrics.dry_run is True
    assert sprint.metrics.products_simulated == 1
    assert sprint.metrics.products_published_live == 0
    assert sprint.metrics.business_progress is False
    assert sprint.metrics.business_outcome == "simulated_only"
    assert sprint.metrics.qa_passes >= 1


def test_paused_sprint_reports_blocked_outcome(tmp_path: Path) -> None:
    store, orch = _make_orch(tmp_path, dry_run=True)
    company = store.load_company_state()
    company.paused = True
    company.pause_reason = "Owner pause"
    store.save_company_state(company)

    sprint = orch.run_sprint()
    assert sprint.metrics is not None
    assert sprint.metrics.execution_status == "paused"
    assert sprint.metrics.business_progress is False
    assert sprint.metrics.business_outcome == "blocked"
    assert any("Owner pause" in r for r in sprint.metrics.blocking_reasons)


def test_qa_veto_reports_qa_failure_and_no_publish(tmp_path: Path) -> None:
    _, orch = _make_orch(tmp_path, dry_run=True, qa_approve=False)
    sprint = orch.run_sprint()

    assert sprint.metrics is not None
    assert sprint.metrics.execution_status == "completed"
    assert sprint.metrics.qa_failures >= 1
    assert sprint.metrics.products_published_live == 0
    assert sprint.metrics.business_progress is False


def test_hold_and_monitor_reports_no_business_progress(tmp_path: Path) -> None:
    _, orch = _make_orch(tmp_path, dry_run=True, force_action="hold_and_monitor")
    sprint = orch.run_sprint()

    assert sprint.metrics is not None
    assert sprint.metrics.execution_status == "completed"
    assert sprint.metrics.business_progress is False
    assert sprint.metrics.business_outcome == "no_business_progress"
    assert any("hold_and_monitor" in r for r in sprint.metrics.blocking_reasons)


def test_live_mocked_publish_and_revenue_sync_reports_commercial_progress(tmp_path: Path) -> None:
    store, orch = _make_orch(tmp_path, dry_run=False, qa_approve=True, polar_token="polar_live_tok")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "uploads.polar.test":
            return httpx.Response(200, headers={"ETag": '"etag1"'})
        if request.method == "POST" and request.url.path == "/v1/files/":
            return httpx.Response(
                201,
                json={
                    "id": "file_1",
                    "upload": {
                        "id": "up_1",
                        "path": "bundle.zip",
                        "parts": [{"number": 1, "chunk_start": 0, "chunk_end": 1, "url": "https://uploads.polar.test/p1", "headers": {}}],
                    },
                },
            )
        if request.method == "POST" and request.url.path == "/v1/files/file_1/uploaded":
            return httpx.Response(200, json={"id": "file_1", "is_uploaded": True})
        if request.method == "POST" and request.url.path == "/v1/benefits/":
            return httpx.Response(201, json={"id": "ben_1"})
        if request.method == "POST" and request.url.path == "/v1/products/":
            return httpx.Response(201, json={"id": "prod_1"})
        if request.method == "POST" and request.url.path == "/v1/products/prod_1/benefits":
            return httpx.Response(200, json={"id": "prod_1"})
        if request.method == "POST" and request.url.path == "/v1/checkout-links/":
            return httpx.Response(201, json={"id": "cl_1", "url": "https://buy.polar.sh/cl_1"})
        if request.method == "GET" and request.url.path == "/v1/orders/":
            return httpx.Response(200, json={"items": []})
        return httpx.Response(404)

    dp = orch.registry.get(VentureType.DIGITAL_PRODUCT)
    dp.publisher.transport = httpx.MockTransport(handler)
    # Bypass live external demand gate network/LLM strictness by mocking _sync_all_revenue after publish or testing direct metric
    sprint = orch.run_sprint()

    assert sprint.metrics is not None
    assert sprint.metrics.execution_status == "completed"
    assert sprint.metrics.products_published_live == 1
    assert sprint.metrics.products_simulated == 0
    assert sprint.metrics.business_progress is True
    assert sprint.metrics.business_outcome == "commercial_progress"


def test_legacy_sprint_json_without_metrics_deserializes_cleanly() -> None:
    raw = json.dumps({"sprint_id": "sprint_legacy", "status": "completed", "outcome_summary": "Done"})
    loaded = SprintMeeting.model_validate_json(raw)
    assert loaded.metrics is None
