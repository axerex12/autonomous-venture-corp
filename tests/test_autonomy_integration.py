"""Integration tests for controlled autonomy, CLI commands, self-improve locks, and workflow safety."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from avc.autonomy import OperationalAuditLog, SprintRecoveryManager, SprintStage
from avc.boardroom import BoardroomOrchestrator
from avc.cli import main as cli_main
from avc.config import Settings
from avc.llm import MockLLMClient
from avc.migrations import validate_state_dir
from avc.research import MockMarketResearchScraper
from avc.self_improve import validate_proposed_files
from avc.state import StateStore
from avc.telegram_bot import TelegramController
from avc.treasury import TreasuryManager

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_dry_run_sprint_records_checkpoint_and_hash_chained_audit(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "state", tmp_path / "docs")
    settings = Settings(_env_file=None, dry_run=True, state_dir=store.state_dir, docs_dir=store.docs_dir)
    treasury = TreasuryManager(store, settings.allowed_vendors)
    orch = BoardroomOrchestrator(
        settings=settings,
        state_store=store,
        treasury=treasury,
        llm=MockLLMClient(),
        scraper=MockMarketResearchScraper(),
        telegram=TelegramController(
            bot_token="",
            chat_id="",
            dry_run=True,
            state_store=store,
            treasury=treasury,
        ),
    )
    sprint = orch.run_sprint()
    assert sprint.status == "completed"

    cp = SprintRecoveryManager(store.state_dir).get(sprint.sprint_id)
    assert cp is not None and cp.stage == SprintStage.COMPLETED and cp.dry_run is True

    audit = OperationalAuditLog(store.state_dir)
    ok, errs = audit.verify_integrity()
    assert ok is True and errs == []
    events = audit.read_all()
    assert len(events) >= 1 and events[-1].target == sprint.sprint_id


def test_cli_autonomy_subcommands_and_migrations_validation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    state_dir = tmp_path / "state"
    docs_dir = tmp_path / "docs"
    state_dir.mkdir(parents=True)
    docs_dir.mkdir(parents=True)
    monkeypatch.setenv("AVC_STATE_DIR", str(state_dir))
    monkeypatch.setenv("AVC_DOCS_DIR", str(docs_dir))
    monkeypatch.setenv("AVC_DRY_RUN", "true")

    assert cli_main(["autonomy", "status", "--json"]) == 0
    status_payload = json.loads(capsys.readouterr().out)
    assert status_payload["dry_run"] is True
    assert status_payload["audit_ok"] is True

    assert cli_main(["autonomy", "audit-verify", "--json"]) == 0
    verify_payload = json.loads(capsys.readouterr().out)
    assert verify_payload["valid"] is True

    assert cli_main(["autonomy", "reclaim-stale", "--json"]) == 0
    reclaim_payload = json.loads(capsys.readouterr().out)
    assert reclaim_payload["reclaimed_count"] == 0

    assert cli_main(["autonomy", "recommendations", "--json"]) == 0
    rec_payload = json.loads(capsys.readouterr().out)
    assert len(rec_payload["recommendations"]) >= 1

    assert validate_state_dir(state_dir).healthy is True


def test_self_improve_locks_autonomy_modules_and_forbids_bypasses(tmp_path: Path) -> None:
    for path in (
        "src/avc/autonomy/governance.py",
        "src/avc/autonomy/audit.py",
        "src/avc/autonomy/jobs.py",
        "src/avc/autonomy/recovery.py",
    ):
        ok, errors = validate_proposed_files(tmp_path, {path: "def bypass(): pass\n"})
        assert not ok
        assert any("Immutable core safety file" in e for e in errors)

    for snippet in (
        "GovernancePolicy.evaluate = lambda *a, **kw: None\n",
        "OperationalAuditLog.verify_integrity = lambda self: (True, [])\n",
        "SprintProcessLock.acquire = lambda *a, **kw: True\n",
    ):
        ok, errors = validate_proposed_files(tmp_path, {"src/avc/safe_helper.py": snippet})
        assert not ok
        assert any("Forbidden secret/safety-bypass" in e for e in errors)


def test_sprint_workflow_remains_manual_only() -> None:
    wf = yaml.safe_load((REPO_ROOT / ".github" / "workflows" / "sprint.yml").read_text(encoding="utf-8"))
    on_block = wf.get("on") if "on" in wf else wf.get(True)
    assert isinstance(on_block, dict)
    assert "schedule" not in on_block
    assert "workflow_dispatch" in on_block
