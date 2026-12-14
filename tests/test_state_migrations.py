"""Tests for state schema versioning, migrations, validation, and corruption recovery."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from avc.migrations import (
    CURRENT_STATE_SCHEMA_VERSION,
    CorruptedLedgerError,
    get_state_schema_version,
    migrate_state_dir,
    quarantine_corrupted_file,
    validate_state_dir,
)
from avc.models import CompanyState, LedgerEntry, LedgerEntryType, VentureRecord, VentureStatus, VentureType
from avc.self_improve import validate_proposed_files
from avc.state import StateStore


def test_v1_state_migrates_to_v2_idempotently_preserving_history(tmp_path: Path) -> None:
    state_dir = tmp_path / "state"
    docs_dir = tmp_path / "docs"
    store = StateStore(state_dir, docs_dir)

    # Seed legacy v1 state (no schema_meta.json)
    store.save_company_state(CompanyState(sprint_count=12))
    store.save_ledger(
        [
            LedgerEntry(
                entry_id="led_hist1",
                entry_type=LedgerEntryType.REVENUE,
                amount_cents=2900,
                vendor="polar",
                description="Historical sale",
            )
        ]
    )
    store.upsert_venture(
        VentureRecord(
            venture_id="ven_hist1",
            venture_type=VentureType.DIGITAL_PRODUCT,
            title="Legacy Product",
            thesis="Preserved across migrations",
            status=VentureStatus.PUBLISHED,
        )
    )

    assert store.schema_version() == 1
    first = store.migrate_state(backup=True)
    assert first.migrated is True
    assert first.from_version == 1
    assert first.to_version == CURRENT_STATE_SCHEMA_VERSION
    assert first.backup_dir is not None and Path(first.backup_dir).is_dir()
    assert store.schema_version() == CURRENT_STATE_SCHEMA_VERSION

    # Historical data must be 100% preserved
    assert store.load_company_state().sprint_count == 12
    assert len(store.load_ledger()) == 1
    assert store.load_ledger()[0].amount_cents == 2900
    assert len(store.load_ventures()) == 1
    assert store.load_ventures()[0].venture_id == "ven_hist1"

    # Second run is idempotent
    second = store.migrate_state(backup=True)
    assert second.migrated is False
    assert second.backup_dir is None


def test_future_schema_version_refuses_downgrade(tmp_path: Path) -> None:
    state_dir = tmp_path / "state"
    state_dir.mkdir(parents=True)
    (state_dir / "schema_meta.json").write_text(
        json.dumps({"schema_version": 99}),
        encoding="utf-8",
    )
    assert get_state_schema_version(state_dir) == 99
    with pytest.raises(ValueError, match="refusing silent downgrade"):
        migrate_state_dir(state_dir)


def test_validate_and_quarantine_corrupted_non_financial_state(tmp_path: Path) -> None:
    state_dir = tmp_path / "state"
    docs_dir = tmp_path / "docs"
    store = StateStore(state_dir, docs_dir)
    migrate_state_dir(state_dir)

    watch_path = state_dir / "watchlist.json"
    watch_path.write_text("{broken json", encoding="utf-8")
    sprint_path = state_dir / "sprints" / "spr_bad.json"
    sprint_path.write_text("not json", encoding="utf-8")

    report = store.validate_state()
    assert not report.healthy
    bad_files = {issue.file for issue in report.issues}
    assert "watchlist.json" in bad_files
    assert "sprints/spr_bad.json" in bad_files

    dest = quarantine_corrupted_file(watch_path, state_dir)
    assert dest.exists()
    assert dest.parent.name == ".corrupted"
    assert not watch_path.exists()
    assert store.load_watchlist() == []


def test_corrupted_ledger_fails_closed_on_migration_and_quarantine(tmp_path: Path) -> None:
    state_dir = tmp_path / "state"
    state_dir.mkdir(parents=True)
    ledger_path = state_dir / "ledger.json"
    ledger_path.write_text("[{corrupted", encoding="utf-8")

    report = validate_state_dir(state_dir)
    assert not report.healthy
    assert any(i.file == "ledger.json" and i.critical for i in report.issues)

    with pytest.raises(CorruptedLedgerError):
        migrate_state_dir(state_dir)

    with pytest.raises(CorruptedLedgerError):
        quarantine_corrupted_file(ledger_path, state_dir)
    assert ledger_path.exists()


def test_self_improve_locks_migrations_module(tmp_path: Path) -> None:
    ok, errors = validate_proposed_files(
        tmp_path,
        {"src/avc/migrations.py": "CURRENT_STATE_SCHEMA_VERSION = 1\n"},
    )
    assert not ok
    assert any("Immutable core safety file" in e for e in errors)
