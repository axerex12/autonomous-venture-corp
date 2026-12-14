"""Regression tests ensuring sandbox and QA checks fail closed on all error/missing paths."""

from __future__ import annotations

import builtins
import json
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from avc.boardroom import BoardroomOrchestrator, demand_approval_record, product_fingerprint
from avc.config import Settings
from avc.llm import MockLLMClient
from avc.models import QAOutcome, VentureRecord, VentureStatus, VentureType
from avc.sandbox import _DOCKER_CHECK_SCRIPT, PREVIEW_DIR_NAME, BoatSandbox, DockerSandbox, SandboxResult
from avc.state import StateStore
from avc.telegram_bot import TelegramController
from avc.treasury import TreasuryManager
from avc.validator import validate_artifact_dir
from avc.ventures import DigitalProductPlugin, PolarPublisher


def _make_valid_app(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "index.html").write_text(
        """<!DOCTYPE html>
<html><head><title>App</title></head>
<body><main><h1>Tool</h1><p>Useful offline tool with enough rendered text to pass checks.</p>
<button id="go">Go</button></main><script src="app.js"></script></body></html>""",
        encoding="utf-8",
    )
    (root / "app.js").write_text(
        """
const KEY = "k";
function save(v) { localStorage.setItem(KEY, JSON.stringify(v)); }
function exportIt() {
  const b = new Blob(["ok"], {type: "text/csv"});
  const u = URL.createObjectURL(b);
  const a = document.createElement("a");
  a.href = u; a.download = "out.csv"; a.click();
}
document.getElementById("go").addEventListener("click", () => { save({ok: 1}); exportIt(); });
// """ + ("x" * 1800),
        encoding="utf-8",
    )
    (root / "guide.md").write_text("# Guide\n\n" + ("Detailed guide text. " * 25), encoding="utf-8")
    (root / "README.md").write_text("# App\n\nOpen index.html.", encoding="utf-8")
    return root


def test_sandbox_result_model_validator_enforces_fail_closed() -> None:
    # Errors or non-zero exit code must force passed=False and outcome=FAILED
    res = SandboxResult(passed=True, outcome=QAOutcome.PASSED, exit_code=1, errors=[])
    assert res.passed is False
    assert res.outcome == QAOutcome.FAILED

    res_err = SandboxResult(passed=True, outcome=QAOutcome.PASSED, exit_code=0, errors=["boom"])
    assert res_err.passed is False
    assert res_err.outcome == QAOutcome.FAILED

    res_skip = SandboxResult(passed=True, outcome=QAOutcome.SKIPPED, exit_code=0, errors=[])
    assert res_skip.passed is False
    assert res_skip.outcome == QAOutcome.SKIPPED


def test_docker_sandbox_fails_closed_when_docker_unavailable(tmp_path: Path) -> None:
    app = _make_valid_app(tmp_path / "app")
    sb = DockerSandbox()
    with patch("avc.sandbox.subprocess.run", side_effect=FileNotFoundError("docker missing")):
        res = sb.run_web_check(app, mandatory=True)
    assert res.passed is False
    assert res.outcome == QAOutcome.FAILED
    assert res.errors

    with patch("avc.sandbox.subprocess.run", side_effect=subprocess.TimeoutExpired(cmd="docker", timeout=5)):
        res_opt = sb.run_web_check(app, mandatory=False)
    assert res_opt.passed is False
    assert res_opt.outcome == QAOutcome.SKIPPED
    assert res_opt.warnings


def test_docker_sandbox_fails_closed_on_missing_or_corrupt_report_and_nonzero_exit(tmp_path: Path) -> None:
    app = _make_valid_app(tmp_path / "app")
    sb = DockerSandbox()

    # Exit 0 but no sandbox_report.json -> must fail closed
    with patch("avc.sandbox.subprocess.run", return_value=subprocess.CompletedProcess(["docker"], 0, "", "")):
        res_no_report = sb.run_web_check(app, mandatory=True)
    assert res_no_report.passed is False
    assert res_no_report.outcome == QAOutcome.FAILED
    assert res_no_report.errors

    # Corrupt sandbox_report.json -> must fail closed
    def write_corrupt(cmd, **kwargs):
        (app / PREVIEW_DIR_NAME / "sandbox_report.json").write_text("{corrupt", encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    with patch("avc.sandbox.subprocess.run", side_effect=write_corrupt):
        res_corrupt = sb.run_web_check(app, mandatory=True)
    assert res_corrupt.passed is False
    assert res_corrupt.outcome == QAOutcome.FAILED
    assert res_corrupt.errors

    # Non-zero exit code even with empty errors in report -> must fail closed
    def write_ok_report_with_nonzero_exit(cmd, **kwargs):
        (app / PREVIEW_DIR_NAME / "sandbox_report.json").write_text(
            json.dumps({"errors": [], "warnings": [], "metrics": {"playwright_checked": True}, "screenshots": []}),
            encoding="utf-8",
        )
        return subprocess.CompletedProcess(cmd, 137, "", "Killed")

    with patch("avc.sandbox.subprocess.run", side_effect=write_ok_report_with_nonzero_exit):
        res_nonzero = sb.run_web_check(app, mandatory=True)
    assert res_nonzero.passed is False
    assert res_nonzero.outcome == QAOutcome.FAILED
    assert any("137" in e for e in res_nonzero.errors)


def test_docker_check_script_exits_nonzero_when_playwright_missing() -> None:
    assert "raise SystemExit(2)" in _DOCKER_CHECK_SCRIPT
    assert 'report["errors"].append(f"Playwright unavailable in sandbox:' in _DOCKER_CHECK_SCRIPT


def test_boat_sandbox_fails_closed_for_mandatory_when_unconfigured_or_stub(tmp_path: Path) -> None:
    sb_nokey = BoatSandbox(api_key="", dry_run=False)
    res_m = sb_nokey.run_web_check(tmp_path, mandatory=True)
    assert res_m.passed is False and res_m.outcome == QAOutcome.FAILED and res_m.errors

    res_o = sb_nokey.run_web_check(tmp_path, mandatory=False)
    assert res_o.passed is False and res_o.outcome == QAOutcome.SKIPPED

    sb_stub = BoatSandbox(api_key="boat_live_key", dry_run=False)
    res_stub = sb_stub.run_web_check(tmp_path, mandatory=True)
    assert res_stub.passed is False and res_stub.outcome == QAOutcome.FAILED and res_stub.errors


def test_validate_artifact_dir_with_sandbox_fails_closed_when_sandbox_skips_or_fails(tmp_path: Path) -> None:
    app = _make_valid_app(tmp_path / "app")
    sb = DockerSandbox()
    with patch("avc.sandbox.subprocess.run", side_effect=FileNotFoundError("no docker")):
        res = validate_artifact_dir(app, enable_playwright=True, sandbox=sb)
    assert res.passed is False
    assert res.outcome == QAOutcome.FAILED
    assert res.mandatory_passed is False


def test_publish_refuses_when_mandatory_qa_did_not_pass(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    real_import = builtins.__import__

    def no_playwright(name: str, *args: object, **kwargs: object) -> object:
        if name.startswith("playwright"):
            raise ImportError("No module named 'playwright'")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", no_playwright)

    settings = Settings(
        AVC_DRY_RUN=False,
        AVC_REQUIRE_PLAYWRIGHT_QA=True,
        AVC_ENABLE_PLAYWRIGHT_CHECK=True,
        POLAR_ACCESS_TOKEN="polar_tok",
        AVC_ROOT_DIR=tmp_path,
        AVC_STATE_DIR=tmp_path / "state",
        AVC_DOCS_DIR=tmp_path / "docs",
    )
    store = StateStore(settings.resolved_state_dir, settings.resolved_docs_dir)
    treasury = TreasuryManager(store, settings.allowed_vendors)
    tg = TelegramController(bot_token="", chat_id="", state_store=store, treasury=treasury)
    orch = BoardroomOrchestrator(settings=settings, state_store=store, llm=MockLLMClient(), treasury=treasury, telegram=tg)

    art = _make_valid_app(store.venture_artifact_dir("ven_fail_qa"))
    venture = VentureRecord(
        venture_id="ven_fail_qa",
        title="Needs Playwright",
        venture_type=VentureType.DIGITAL_PRODUCT,
        price_cents=1200,
        artifact_dir=str(art),
        status=VentureStatus.QA_REVIEW,
        dry_run=False,
    )
    plugin = DigitalProductPlugin(
        state_store=store,
        builder=orch.builder,
        growth=orch.growth,
        publisher=PolarPublisher(access_token="polar_tok", dry_run=False),
        enable_playwright=True,
        require_playwright=True,
    )
    ok, errs = plugin.static_validate(venture)
    assert ok is False
    assert any("Mandatory Playwright" in e for e in errs)
    assert venture.metadata["validation_summary"]["mandatory_passed"] is False

    # Even if qa_approval existed, _publish_or_request_secrets refuses because mandatory_passed is False
    venture.metadata["demand_approval"] = demand_approval_record(venture.venture_id, {"verified": {"pain_quotes": []}})
    venture.metadata["qa_approval"] = {
        "score": 90,
        "product_sha256": product_fingerprint(venture, store.artifacts_dir),
    }
    res_msg = orch._publish_or_request_secrets(plugin, venture)
    assert "Refused to publish" in res_msg
