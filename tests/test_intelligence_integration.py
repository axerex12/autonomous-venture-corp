"""Integration tests for Mission 3 intelligence subsystem, CLI, locks, and migrations."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from avc.boardroom import BoardroomOrchestrator
from avc.cli import main as cli_main
from avc.config import Settings
from avc.intelligence import OutcomeStore, PricingExperiment, PricingExperimentStore, PricingVariant
from avc.llm import MockLLMClient
from avc.migrations import validate_state_dir
from avc.research import MockMarketResearchScraper
from avc.self_improve import validate_proposed_files
from avc.state import StateStore
from avc.telegram_bot import TelegramController
from avc.treasury import TreasuryManager


def test_dry_run_sprint_records_simulated_outcomes_only(tmp_path: Path) -> None:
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

    out_store = OutcomeStore(store.state_dir)
    all_recs = out_store.load_all()
    assert len(all_recs) >= 1
    assert all(r.is_simulated is True for r in all_recs)
    assert out_store.load_real_outcomes() == []


def test_cli_intelligence_json_and_state_validation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    state_dir = tmp_path / "state"
    docs_dir = tmp_path / "docs"
    state_dir.mkdir(parents=True)
    docs_dir.mkdir(parents=True)
    monkeypatch.setenv("AVC_STATE_DIR", str(state_dir))
    monkeypatch.setenv("AVC_DOCS_DIR", str(docs_dir))

    PricingExperimentStore(state_dir).save_all(
        [
            PricingExperiment(
                experiment_id="exp_1",
                venture_id="v1",
                is_simulated=True,
                variants=[PricingVariant(variant_id="ctrl", price_cents=1900, is_control=True)],
            )
        ]
    )

    rc = cli_main(["intelligence", "--json"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["intelligence"]["real_outcomes_count"] == 0
    assert payload["agent_scorecards"]["self_graded"] is False

    report = validate_state_dir(state_dir)
    assert report.healthy is True


def test_self_improve_locks_outcomes_and_evaluation(tmp_path: Path) -> None:
    for path in ("src/avc/intelligence/outcomes.py", "src/avc/intelligence/evaluation.py"):
        ok, errors = validate_proposed_files(tmp_path, {path: "def tampered(): pass\n"})
        assert not ok
        assert any("Immutable core safety file" in e for e in errors)
