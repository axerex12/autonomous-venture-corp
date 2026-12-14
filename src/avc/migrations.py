"""State schema versioning, lossless migrations, validation, and safe corruption quarantine."""

from __future__ import annotations

import json
import os
import shutil
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional, Type

from pydantic import BaseModel, Field

from avc.autonomy.governance import ApprovalGateRecord
from avc.autonomy.jobs import AutonomyJob, DeadLetterRecord
from avc.autonomy.recovery import SprintCheckpoint
from avc.intelligence.experiments import PricingExperiment
from avc.intelligence.outcomes import VentureOutcomeRecord
from avc.models import (
    CompanyConfig,
    CompanyPlaybook,
    CompanyState,
    GPUJob,
    HumanRequest,
    LedgerEntry,
    OpportunityRecord,
    SelfImprovementRecord,
    SprintMeeting,
    VentureRecord,
    WatchEntry,
    utc_now,
)

CURRENT_STATE_SCHEMA_VERSION = 2
SCHEMA_META_FILENAME = "schema_meta.json"


class CorruptedLedgerError(RuntimeError):
    """Raised when ledger.json is corrupted; financial history never resets silently."""


class StateSchemaMeta(BaseModel):
    schema_version: int
    migrated_at: datetime = Field(default_factory=utc_now)
    previous_version: Optional[int] = None
    notes: List[str] = Field(default_factory=list)


class FileValidationIssue(BaseModel):
    file: str
    severity: Literal["error", "warning"] = "error"
    message: str
    critical: bool = False


class StateValidationReport(BaseModel):
    state_dir: str
    schema_version: int
    target_version: int = CURRENT_STATE_SCHEMA_VERSION
    healthy: bool
    files_checked: int
    issues: List[FileValidationIssue] = Field(default_factory=list)


class MigrationResult(BaseModel):
    from_version: int
    to_version: int
    migrated: bool
    backup_dir: Optional[str] = None
    steps_applied: List[str] = Field(default_factory=list)


_SINGLE_MODEL_FILES: tuple[tuple[str, Type[BaseModel], bool], ...] = (
    ("company_state.json", CompanyState, False),
    ("company_config.json", CompanyConfig, False),
    ("playbook.json", CompanyPlaybook, False),
)

_LIST_MODEL_FILES: tuple[tuple[str, Type[BaseModel], bool], ...] = (
    ("ledger.json", LedgerEntry, True),
    ("ventures.json", VentureRecord, False),
    ("human_requests.json", HumanRequest, False),
    ("opportunities.json", OpportunityRecord, False),
    ("watchlist.json", WatchEntry, False),
    ("gpu_queue.json", GPUJob, False),
    ("self_improvements.json", SelfImprovementRecord, False),
    ("venture_outcomes.json", VentureOutcomeRecord, False),
    ("pricing_experiments.json", PricingExperiment, False),
    ("sprint_checkpoints.json", SprintCheckpoint, False),
    ("autonomy_jobs.json", AutonomyJob, False),
    ("dead_letter_queue.json", DeadLetterRecord, False),
    ("approval_gates.json", ApprovalGateRecord, False),
)


def _atomic_write_json(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=".tmp_", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(tmp_name, path)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise


def get_state_schema_version(state_dir: Path) -> int:
    """Return the persisted schema version, defaulting to v1 for legacy unversioned directories."""
    meta_path = state_dir / SCHEMA_META_FILENAME
    if not meta_path.exists():
        return 1
    raw = meta_path.read_text(encoding="utf-8").strip()
    if not raw:
        return 1
    meta = StateSchemaMeta.model_validate_json(raw)
    return int(meta.schema_version)


def _validate_single_file(path: Path, model_cls: Type[BaseModel], *, critical: bool) -> Optional[FileValidationIssue]:
    try:
        raw = path.read_text(encoding="utf-8").strip()
        if not raw:
            if critical:
                return FileValidationIssue(file=path.name, severity="error", message="Critical file is empty", critical=True)
            return None
        model_cls.model_validate_json(raw)
        return None
    except Exception as exc:  # noqa: BLE001
        return FileValidationIssue(
            file=path.name,
            severity="error",
            message=f"{type(exc).__name__}: {exc}"[:300],
            critical=critical,
        )


def _validate_list_file(path: Path, item_cls: Type[BaseModel], *, critical: bool) -> Optional[FileValidationIssue]:
    try:
        raw = path.read_text(encoding="utf-8").strip()
        if not raw:
            if critical:
                return FileValidationIssue(file=path.name, severity="error", message="Critical ledger file is empty", critical=True)
            return None
        data = json.loads(raw)
        if not isinstance(data, list):
            return FileValidationIssue(
                file=path.name,
                severity="error",
                message="Expected a JSON array",
                critical=critical,
            )
        for item in data:
            item_cls.model_validate(item)
        return None
    except Exception as exc:  # noqa: BLE001
        return FileValidationIssue(
            file=path.name,
            severity="error",
            message=f"{type(exc).__name__}: {exc}"[:300],
            critical=critical,
        )


def validate_state_dir(state_dir: Path) -> StateValidationReport:
    """Validate all persisted state JSON files without mutating any state."""
    issues: List[FileValidationIssue] = []
    files_checked = 0

    try:
        schema_version = get_state_schema_version(state_dir)
    except Exception as exc:  # noqa: BLE001
        schema_version = 0
        issues.append(
            FileValidationIssue(
                file=SCHEMA_META_FILENAME,
                severity="error",
                message=f"Invalid schema metadata: {exc}"[:300],
                critical=True,
            )
        )

    for filename, model_cls, critical in _SINGLE_MODEL_FILES:
        path = state_dir / filename
        if path.exists():
            files_checked += 1
            if issue := _validate_single_file(path, model_cls, critical=critical):
                issues.append(issue)

    for filename, item_cls, critical in _LIST_MODEL_FILES:
        path = state_dir / filename
        if path.exists():
            files_checked += 1
            if issue := _validate_list_file(path, item_cls, critical=critical):
                issues.append(issue)

    sprints_dir = state_dir / "sprints"
    if sprints_dir.is_dir():
        for sp_path in sorted(sprints_dir.glob("*.json")):
            files_checked += 1
            if issue := _validate_single_file(sp_path, SprintMeeting, critical=False):
                issue.file = f"sprints/{sp_path.name}"
                issues.append(issue)

    return StateValidationReport(
        state_dir=str(state_dir),
        schema_version=schema_version,
        target_version=CURRENT_STATE_SCHEMA_VERSION,
        healthy=len(issues) == 0,
        files_checked=files_checked,
        issues=issues,
    )


def _ensure_ledger_valid(state_dir: Path) -> None:
    ledger_path = state_dir / "ledger.json"
    if not ledger_path.exists():
        return
    if issue := _validate_list_file(ledger_path, LedgerEntry, critical=True):
        raise CorruptedLedgerError(f"Refusing operation on corrupted ledger.json: {issue.message}")


def _backup_state_files(state_dir: Path, from_version: int) -> Optional[Path]:
    json_files = [p for p in state_dir.glob("*.json") if p.is_file()]
    if not json_files:
        return None
    stamp = utc_now().strftime("%Y%m%dT%H%M%SZ")
    backup_dir = state_dir / ".backups" / f"v{from_version}_{stamp}"
    backup_dir.mkdir(parents=True, exist_ok=True)
    for src in json_files:
        shutil.copy2(src, backup_dir / src.name)
    return backup_dir


def migrate_state_dir(state_dir: Path, *, backup: bool = True) -> MigrationResult:
    """Losslessly and idempotently migrate state_dir to CURRENT_STATE_SCHEMA_VERSION."""
    state_dir.mkdir(parents=True, exist_ok=True)
    _ensure_ledger_valid(state_dir)

    current = get_state_schema_version(state_dir)
    if current > CURRENT_STATE_SCHEMA_VERSION:
        raise ValueError(
            f"State schema version {current} is newer than supported version {CURRENT_STATE_SCHEMA_VERSION}; "
            "refusing silent downgrade."
        )
    if current == CURRENT_STATE_SCHEMA_VERSION:
        return MigrationResult(
            from_version=current,
            to_version=CURRENT_STATE_SCHEMA_VERSION,
            migrated=False,
            backup_dir=None,
            steps_applied=[],
        )

    backup_dir = _backup_state_files(state_dir, current) if backup else None
    steps: List[str] = []

    if current < 2:
        # Normalize single-object configs/states while preserving every existing field & historical record.
        for filename, model_cls, _ in _SINGLE_MODEL_FILES:
            path = state_dir / filename
            if path.exists() and path.read_text(encoding="utf-8").strip():
                model = model_cls.model_validate_json(path.read_text(encoding="utf-8"))
                _atomic_write_json(path, model.model_dump_json(indent=2) + "\n")
                steps.append(f"normalized:{filename}")
        steps.append("write_schema_meta:v2")

    meta = StateSchemaMeta(
        schema_version=CURRENT_STATE_SCHEMA_VERSION,
        previous_version=current,
        notes=[f"Migrated v{current} -> v{CURRENT_STATE_SCHEMA_VERSION}"],
    )
    _atomic_write_json(state_dir / SCHEMA_META_FILENAME, meta.model_dump_json(indent=2) + "\n")

    return MigrationResult(
        from_version=current,
        to_version=CURRENT_STATE_SCHEMA_VERSION,
        migrated=True,
        backup_dir=str(backup_dir) if backup_dir else None,
        steps_applied=steps,
    )


def quarantine_corrupted_file(path: Path, state_dir: Path) -> Path:
    """Move a non-financial corrupted state file into state_dir/.corrupted/ for inspection.

    Fails closed on ledger.json so financial history can never be silently quarantined or reset.
    """
    if path.name == "ledger.json":
        raise CorruptedLedgerError("Refusing to quarantine or reset ledger.json; manual recovery required.")
    if not path.exists():
        raise FileNotFoundError(f"Cannot quarantine missing file: {path}")
    corrupt_dir = state_dir / ".corrupted"
    corrupt_dir.mkdir(parents=True, exist_ok=True)
    stamp = utc_now().strftime("%Y%m%dT%H%M%SZ")
    dest = corrupt_dir / f"{path.name}.{stamp}.corrupt"
    os.replace(path, dest)
    return dest
