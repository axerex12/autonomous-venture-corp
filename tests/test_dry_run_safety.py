"""A dry-run must never leave the machine or touch production state."""

import hashlib
import json
from pathlib import Path

import httpx
import pytest

from avc import cli
from avc.boardroom import BoardroomOrchestrator
from avc.config import Settings
from avc.dryrun import isolate_dry_run_storage
from avc.llm import MockLLMClient
from avc.state import StateStore
from avc.telegram_bot import TelegramController
from avc.treasury import TreasuryManager


@pytest.fixture
def no_network(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Any HTTP request at all fails the test."""
    attempts: list[str] = []

    def refuse(self, request, *args, **kwargs):
        attempts.append(f"{request.method} {request.url}")
        raise AssertionError(f"dry-run made a network request: {request.method} {request.url}")

    monkeypatch.setattr(httpx.Client, "send", refuse)
    return attempts


def _tree_hash(root: Path) -> dict[str, str]:
    return {
        str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def _production(tmp_path: Path) -> Path:
    """A fake production checkout with existing state and a published docs page."""
    root = tmp_path / "repo"
    (root / "state").mkdir(parents=True)
    (root / "state" / "ventures.json").write_text("[]\n", encoding="utf-8")
    (root / "docs").mkdir()
    (root / "docs" / "index.html").write_text("<html><head></head><body>live</body></html>", encoding="utf-8")
    return root


def test_cli_dry_run_sprint_is_offline_and_leaves_production_untouched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, no_network: list[str], capsys
) -> None:
    root = _production(tmp_path)
    before = _tree_hash(root)
    monkeypatch.chdir(root)
    for var in ("AVC_STATE_DIR", "AVC_DOCS_DIR", "AVC_DRY_RUN_DIR", "AVC_DRY_RUN"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("AVC_ROOT_DIR", str(root))
    monkeypatch.setenv("AVC_MULTI_SPRINT_MODE", "false")
    monkeypatch.setenv("AVC_ENABLE_PLAYWRIGHT_CHECK", "false")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:abc")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "42")

    assert cli.main(["sprint", "--mock-llm"]) == 0

    out = capsys.readouterr().out
    assert "DRY-RUN REPORT" in out
    assert no_network == []
    # production files are byte-identical; only the git-ignored sandbox was added
    after = {k: v for k, v in _tree_hash(root).items() if not k.startswith(".avc-dryrun")}
    assert after == before
    report = json.loads(next((root / ".avc-dryrun").glob("*/dry_run_report.json")).read_text(encoding="utf-8"))
    actions = report["would_have_happened"]
    assert any(a.startswith("Publish ") and "GitHub Pages" in a for a in actions)
    assert any(a.startswith("Telegram:") for a in actions)
    assert "git push" in report["not_done"]


def test_isolation_copies_state_and_redirects_writes(tmp_path: Path) -> None:
    root = _production(tmp_path)
    settings = Settings(AVC_ROOT_DIR=root, AVC_DRY_RUN=True)
    sandbox = isolate_dry_run_storage(settings)
    assert settings.resolved_state_dir == sandbox / "state"
    assert settings.resolved_docs_dir == sandbox / "docs"
    assert (sandbox / "state" / "ventures.json").read_text(encoding="utf-8") == "[]\n"
    assert settings.dry_run_sandbox == sandbox and sandbox.is_relative_to(root / ".avc-dryrun")


def test_empty_dry_run_dir_from_dotenv_keeps_sandbox_in_ignored_dir(tmp_path: Path, monkeypatch) -> None:
    # .env.example ships "AVC_DRY_RUN_DIR=" empty; that once became Path(".") and put sandboxes in the cwd
    root = _production(tmp_path)
    cwd = tmp_path / "elsewhere"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    env = tmp_path / ".env"
    env.write_text("AVC_DRY_RUN_DIR=\nAVC_STATE_DIR=\nAVC_DOCS_DIR= \nAVC_DRY_RUN_SANDBOX=\n", encoding="utf-8")
    settings = Settings(_env_file=env, AVC_ROOT_DIR=root, AVC_DRY_RUN=True)
    assert settings.dry_run_dir is None and settings.state_dir is None and settings.docs_dir is None
    sandbox = isolate_dry_run_storage(settings)
    assert sandbox.is_relative_to(root / ".avc-dryrun")
    assert list(cwd.iterdir()) == []


def _dry_orch(tmp_path: Path, llm: MockLLMClient, *, sandboxed: bool = False):
    settings = Settings(
        AVC_DRY_RUN=True,
        AVC_MULTI_SPRINT_MODE=False,
        AVC_ROOT_DIR=tmp_path,
        AVC_STATE_DIR=tmp_path / "state",
        AVC_DOCS_DIR=tmp_path / "docs",
        AVC_ENABLE_PLAYWRIGHT_CHECK=False,
    )
    if sandboxed:
        settings.dry_run_sandbox = tmp_path
    store = StateStore(settings.resolved_state_dir, settings.resolved_docs_dir)
    treasury = TreasuryManager(store, settings.allowed_vendors)
    # constructed live on purpose: the orchestrator must force it into dry-run
    telegram = TelegramController(bot_token="123:abc", chat_id="42", state_store=store, treasury=treasury)
    return store, treasury, telegram, BoardroomOrchestrator(
        settings=settings, state_store=store, llm=llm, treasury=treasury, telegram=telegram
    )


def test_telegram_is_silenced_and_commands_are_not_consumed(tmp_path: Path, no_network: list[str]) -> None:
    store, _, telegram, _ = _dry_orch(tmp_path, MockLLMClient())
    assert telegram.dry_run is True
    assert telegram.send_message("hello owner") is False
    assert telegram.suppressed == ["hello owner"]
    assert telegram.process_updates() == []  # no getUpdates call, offsets untouched
    assert no_network == []


def test_dry_run_never_spends_treasury(tmp_path: Path, no_network: list[str]) -> None:
    llm = MockLLMClient(
        decision_overrides={"action": "reinvest_treasury", "spend_vendor": "gemini_api", "spend_amount_cents": 5000}
    )
    store, treasury, _, orch = _dry_orch(tmp_path, llm)
    treasury.record_revenue(amount_cents=9000, vendor="digital_product", venture_id="v", description="d", external_ref="r")
    ledger_before = store.load_ledger()

    sprint = orch.run_sprint()

    assert "treasury reinvestment skipped" in sprint.outcome_summary
    assert store.load_ledger() == ledger_before
    assert store.load_human_requests() == []
    assert any(a.startswith("Treasury: authorize $50.00 to gemini_api") for a in sprint.dry_run_actions)


class _ExplodingEngine:
    def run_improvement(self, *args, **kwargs):
        raise AssertionError("self-improvement ran during a sandboxed dry-run")


def test_sandboxed_dry_run_never_touches_the_git_checkout(tmp_path: Path, no_network: list[str]) -> None:
    llm = MockLLMClient(decision_overrides={"action": "self_improve", "improve_title": "Add a scraper"})
    _, _, _, orch = _dry_orch(tmp_path, llm, sandboxed=True)
    orch.self_improve_engine = _ExplodingEngine()
    sprint = orch.run_sprint()
    assert sprint.status == "completed"
    assert "self-improvement skipped" in sprint.outcome_summary
    assert any(a.startswith("Self-improve:") for a in sprint.dry_run_actions)


def test_dry_run_publish_is_reported_not_performed(tmp_path: Path, no_network: list[str]) -> None:
    store, _, _, orch = _dry_orch(tmp_path, MockLLMClient(preferred_venture_type="digital_product"))
    sprint = orch.run_sprint()
    assert no_network == []
    assert store.load_ventures()[0].dry_run is True
    assert store.load_human_requests() == []  # no launch-post task for a dry-run product
    assert any(a.startswith("Publish ") for a in sprint.dry_run_actions)
    assert sprint.dry_run_actions[-1] == "Telegram: send the sprint digest to the owner"
