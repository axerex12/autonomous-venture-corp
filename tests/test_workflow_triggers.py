"""The cloud sprint never starts on a timer: GitHub's schedule fired it LIVE with no inputs on 2026-12-11, 12-12,
12-13 and 12-14 (owner's choice, 2026-12-14: remove the timer, keep manual dispatch)."""

from pathlib import Path

WORKFLOWS = Path(__file__).resolve().parents[1] / ".github" / "workflows"


def test_no_workflow_runs_on_a_timer() -> None:
    for wf in WORKFLOWS.glob("*.y*ml"):
        assert "schedule:" not in wf.read_text(encoding="utf-8"), wf.name


def test_the_sprint_can_still_be_started_by_hand() -> None:
    assert "workflow_dispatch:" in (WORKFLOWS / "sprint.yml").read_text(encoding="utf-8")
