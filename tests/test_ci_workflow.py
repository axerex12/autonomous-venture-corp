"""Safety and structure checks for .github/workflows/ci.yml."""

from __future__ import annotations

import re
from pathlib import Path

import yaml

CI_WORKFLOW = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "ci.yml"


def test_ci_workflow_triggers_and_permissions() -> None:
    raw = CI_WORKFLOW.read_text(encoding="utf-8")
    wf = yaml.safe_load(raw)
    triggers = wf.get("on", wf.get(True))
    assert "pull_request" in triggers
    assert "push" in triggers
    assert "workflow_dispatch" in triggers
    assert "schedule" not in triggers
    assert "schedule:" not in raw

    assert wf.get("permissions") == {"contents": "read"}
    assert "ci" in wf["jobs"]
    assert wf["jobs"]["ci"]["env"]["AVC_DRY_RUN"] == "true"

    for job in wf["jobs"].values():
        for step in job.get("steps", []):
            uses = step.get("uses")
            if uses:
                assert re.match(r"^[^@]+@[0-9a-f]{40}$", uses), f"Action not pinned to SHA: {uses}"


def test_ci_workflow_never_publishes_or_uses_live_secrets() -> None:
    raw = CI_WORKFLOW.read_text(encoding="utf-8")
    for secret_name in (
        "POLAR_ACCESS_TOKEN",
        "STRIPE_SECRET_KEY",
        "LEMONSQUEEZY_API_KEY",
        "TELEGRAM_BOT_TOKEN",
        "GEMINI_API_KEY",
    ):
        assert secret_name not in raw
    assert "git push" not in raw
    assert "--live" not in raw
