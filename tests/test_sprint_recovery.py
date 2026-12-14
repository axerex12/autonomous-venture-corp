"""Tests for persistent sprint checkpointing and interrupted sprint recovery."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest

from avc.autonomy.recovery import SprintRecoveryManager, SprintStage
from avc.models import utc_now


def test_sprint_checkpoint_progression_and_completion(tmp_path: Path) -> None:
    mgr = SprintRecoveryManager(tmp_path / "state")
    cp = mgr.start_sprint("spr_1", owner_id="worker-a", dry_run=True)
    assert cp.stage == SprintStage.INIT

    cp = mgr.advance_stage("spr_1", SprintStage.RESEARCH, step_output={"signals": 12})
    cp = mgr.advance_stage("spr_1", SprintStage.DECISION, step_output={"action": "hold_and_monitor"})
    cp = mgr.mark_completed("spr_1", summary="Held cleanly")

    assert cp.stage == SprintStage.COMPLETED
    assert cp.completed_stages == ["init", "research", "decision"]
    assert cp.step_outputs["research"] == {"signals": 12}

    with pytest.raises(ValueError, match="already completed"):
        mgr.resume_sprint("spr_1", new_owner_id="worker-b")


def test_detect_interrupted_sprint_and_idempotent_resume(tmp_path: Path) -> None:
    mgr = SprintRecoveryManager(tmp_path / "state")
    mgr.start_sprint("spr_stale", owner_id="worker-a", dry_run=True)
    mgr.advance_stage("spr_stale", SprintStage.RESEARCH, step_output={"brief": "ok"})
    mgr.advance_stage("spr_stale", SprintStage.DECISION)

    # Backdate heartbeat to simulate runner crash 2 hours ago.
    items = mgr.load_all()
    items[0] = items[0].model_copy(update={"heartbeat_at": utc_now() - timedelta(hours=2)})
    mgr.save_all(items)

    interrupted = mgr.detect_interrupted_sprints(stale_after_seconds=1800)
    assert [c.sprint_id for c in interrupted] == ["spr_stale"]

    mgr.mark_interrupted("spr_stale", reason="runner_timeout")
    resumed, completed = mgr.resume_sprint("spr_stale", new_owner_id="worker-b")
    assert resumed.owner_id == "worker-b"
    assert resumed.resumed_count == 1
    assert "init" in completed
    assert "research" in completed
