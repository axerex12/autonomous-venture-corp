"""Persistent sprint checkpointing and interrupted sprint recovery."""

from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from pydantic import BaseModel, Field

from avc.models import utc_now


class SprintStage(str, Enum):
    INIT = "init"
    RESEARCH = "research"
    DEBATE = "debate"
    DECISION = "decision"
    EXECUTE = "execute"
    QA = "qa"
    PUBLISH = "publish"
    FINALIZE = "finalize"
    COMPLETED = "completed"
    FAILED = "failed"
    INTERRUPTED = "interrupted"


TERMINAL_SPRINT_STAGES = frozenset({SprintStage.COMPLETED, SprintStage.FAILED})


class SprintCheckpoint(BaseModel):
    sprint_id: str
    owner_id: str
    dry_run: bool = True
    stage: SprintStage = SprintStage.INIT
    completed_stages: List[str] = Field(default_factory=list)
    step_outputs: Dict[str, Any] = Field(default_factory=dict)
    started_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)
    heartbeat_at: datetime = Field(default_factory=utc_now)
    resumed_count: int = Field(default=0, ge=0)
    last_error: str = ""


def _atomic_write_json(path: Path, payload: List[Dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, indent=2) + "\n"
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=".tmp_", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(tmp_name, path)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise


def _as_utc(dt: datetime) -> datetime:
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


class SprintRecoveryManager:
    """Tracks sprint checkpoints and recovers interrupted sprints idempotently."""

    FILENAME = "sprint_checkpoints.json"

    def __init__(self, state_dir: Path) -> None:
        self.state_dir = Path(state_dir)
        self.path = self.state_dir / self.FILENAME

    def load_all(self) -> List[SprintCheckpoint]:
        if not self.path.exists():
            return []
        raw = self.path.read_text(encoding="utf-8").strip()
        if not raw:
            return []
        items = json.loads(raw)
        return [SprintCheckpoint.model_validate(item) for item in items]

    def save_all(self, checkpoints: Sequence[SprintCheckpoint]) -> None:
        _atomic_write_json(self.path, [c.model_dump(mode="json") for c in checkpoints])

    def get(self, sprint_id: str) -> Optional[SprintCheckpoint]:
        return next((c for c in self.load_all() if c.sprint_id == sprint_id), None)

    def _upsert(self, checkpoint: SprintCheckpoint) -> SprintCheckpoint:
        items = self.load_all()
        for idx, existing in enumerate(items):
            if existing.sprint_id == checkpoint.sprint_id:
                items[idx] = checkpoint
                self.save_all(items)
                return checkpoint
        items.append(checkpoint)
        self.save_all(items)
        return checkpoint

    def start_sprint(
        self,
        sprint_id: str,
        *,
        owner_id: str,
        dry_run: bool = True,
    ) -> SprintCheckpoint:
        existing = self.get(sprint_id)
        if existing is not None and existing.stage not in TERMINAL_SPRINT_STAGES:
            return existing
        now = utc_now()
        cp = SprintCheckpoint(
            sprint_id=sprint_id,
            owner_id=owner_id,
            dry_run=dry_run,
            stage=SprintStage.INIT,
            started_at=now,
            updated_at=now,
            heartbeat_at=now,
        )
        return self._upsert(cp)

    def advance_stage(
        self,
        sprint_id: str,
        stage: SprintStage,
        *,
        step_output: Optional[Dict[str, Any]] = None,
    ) -> SprintCheckpoint:
        cp = self.get(sprint_id)
        if cp is None:
            raise KeyError(f"Unknown sprint checkpoint: {sprint_id}")
        if cp.stage in TERMINAL_SPRINT_STAGES:
            raise ValueError(f"Cannot advance terminal sprint {sprint_id} (stage={cp.stage.value}).")

        completed = list(cp.completed_stages)
        if cp.stage != stage and cp.stage.value not in completed and cp.stage != SprintStage.INTERRUPTED:
            completed.append(cp.stage.value)

        outputs = dict(cp.step_outputs)
        if step_output:
            outputs[stage.value] = step_output

        now = utc_now()
        updated = cp.model_copy(
            update={
                "stage": stage,
                "completed_stages": completed,
                "step_outputs": outputs,
                "updated_at": now,
                "heartbeat_at": now,
            }
        )
        return self._upsert(updated)

    def mark_completed(self, sprint_id: str, *, summary: str = "") -> SprintCheckpoint:
        cp = self.get(sprint_id)
        if cp is None:
            raise KeyError(f"Unknown sprint checkpoint: {sprint_id}")
        completed = list(cp.completed_stages)
        if cp.stage not in TERMINAL_SPRINT_STAGES and cp.stage.value not in completed:
            completed.append(cp.stage.value)
        outputs = dict(cp.step_outputs)
        if summary:
            outputs["summary"] = summary
        now = utc_now()
        updated = cp.model_copy(
            update={
                "stage": SprintStage.COMPLETED,
                "completed_stages": completed,
                "step_outputs": outputs,
                "updated_at": now,
                "heartbeat_at": now,
            }
        )
        return self._upsert(updated)

    def mark_failed(self, sprint_id: str, error: str) -> SprintCheckpoint:
        cp = self.get(sprint_id)
        if cp is None:
            raise KeyError(f"Unknown sprint checkpoint: {sprint_id}")
        now = utc_now()
        updated = cp.model_copy(
            update={
                "stage": SprintStage.FAILED,
                "last_error": str(error)[:500],
                "updated_at": now,
                "heartbeat_at": now,
            }
        )
        return self._upsert(updated)

    def mark_interrupted(self, sprint_id: str, reason: str = "heartbeat_expired") -> SprintCheckpoint:
        cp = self.get(sprint_id)
        if cp is None:
            raise KeyError(f"Unknown sprint checkpoint: {sprint_id}")
        if cp.stage in TERMINAL_SPRINT_STAGES:
            return cp
        now = utc_now()
        updated = cp.model_copy(
            update={
                "stage": SprintStage.INTERRUPTED,
                "last_error": str(reason)[:500],
                "updated_at": now,
            }
        )
        return self._upsert(updated)

    def detect_interrupted_sprints(
        self,
        *,
        stale_after_seconds: int = 3600,
        now: Optional[datetime] = None,
    ) -> List[SprintCheckpoint]:
        ref = _as_utc(now or utc_now())
        stale: List[SprintCheckpoint] = []
        for cp in self.load_all():
            if cp.stage in TERMINAL_SPRINT_STAGES:
                continue
            if cp.stage == SprintStage.INTERRUPTED:
                stale.append(cp)
                continue
            age = (ref - _as_utc(cp.heartbeat_at)).total_seconds()
            if age > stale_after_seconds:
                stale.append(cp)
        return stale

    def resume_sprint(
        self,
        sprint_id: str,
        *,
        new_owner_id: str,
    ) -> Tuple[SprintCheckpoint, List[str]]:
        cp = self.get(sprint_id)
        if cp is None:
            raise KeyError(f"Unknown sprint checkpoint: {sprint_id}")
        if cp.stage == SprintStage.COMPLETED:
            raise ValueError(f"Refusing to resume already completed sprint {sprint_id}.")
        now = utc_now()
        next_stage = cp.stage if cp.stage not in (SprintStage.INTERRUPTED, SprintStage.FAILED) else SprintStage.INIT
        updated = cp.model_copy(
            update={
                "owner_id": new_owner_id,
                "stage": next_stage,
                "resumed_count": cp.resumed_count + 1,
                "updated_at": now,
                "heartbeat_at": now,
            }
        )
        self._upsert(updated)
        return updated, list(updated.completed_stages)
