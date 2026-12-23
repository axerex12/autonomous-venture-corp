"""The cloud workflow: practice unless it is told otherwise, no secrets where they do not belong."""
import re
from pathlib import Path

import yaml

from avc.config import Settings

TEXT = Path(__file__).resolve().parents[1].joinpath(".github/workflows/sprint.yml").read_text(encoding="utf-8")
JOB = yaml.safe_load(TEXT)["jobs"]["run-sprint"]
STEPS = {s["name"]: s for s in JOB["steps"]}


def test_a_run_is_practice_unless_somebody_chose_live():
    trigger = yaml.safe_load(TEXT)[True]
    assert set(trigger) == {"workflow_dispatch"} and trigger["workflow_dispatch"]["inputs"]["dry_run"]["default"] == "true"
    assert JOB["env"]["AVC_DRY_RUN"] == "${{ inputs.mock_llm == 'true' && 'true' || inputs.dry_run || vars.AVC_DRY_RUN || 'true' }}"


def test_only_a_live_run_writes_to_the_repository():
    writers = [s for s in STEPS.values() if "git push" in s.get("run", "") or "git commit" in s.get("run", "")]
    assert [s["name"] for s in writers] == ["Commit & Push Updated State"]
    assert "env.AVC_DRY_RUN == 'false'" in writers[0]["if"] and "env.AVC_DRY_RUN == 'false'" in STEPS["Store product files (paid ones encrypted)"]["if"]


def test_the_vault_key_never_reaches_the_sprint():
    env = STEPS["Run the sprint"]["env"]
    assert "AVC_ARTIFACT_KEY" not in env and env["AVC_ARTIFACT_VAULT_READY"] == "${{ secrets.AVC_ARTIFACT_KEY != '' }}"
    names = list(STEPS)
    assert names.index("Restore product files") < names.index("Run the sprint") < names.index("Store product files (paid ones encrypted)") < names.index("Commit & Push Updated State")


def test_every_setting_in_the_workflow_exists():
    known = {f.validation_alias for f in Settings.model_fields.values()} | {"PYTHONUNBUFFERED"}
    assert set(STEPS["Run the sprint"]["env"]) <= known
    assert int(re.search(r"AVC_SPRINT_SECONDS \|\| '(\d+)'", TEXT).group(1)) / 60 + 12 <= JOB["timeout-minutes"]


def test_plain_product_folders_are_never_committed():
    ignored = Path(__file__).resolve().parents[1].joinpath(".gitignore").read_text(encoding="utf-8").splitlines()
    assert "state/artifacts/*/" in ignored and ".avc-dryrun/" in ignored and ".env" in ignored


def test_proposed_code_runs_without_keys_and_never_reaches_main():
    jobs = yaml.safe_load(TEXT)["jobs"]
    assert set(jobs) == {"run-sprint", "list-proposals", "try-proposal", "branch-proposal"}
    for name in ("list-proposals", "try-proposal", "branch-proposal"):
        assert "secrets." not in str(jobs[name]) and "inputs.dry_run == 'false'" in jobs["list-proposals"]["if"]
    runs = {name: "\n".join(s.get("run", "") for s in job["steps"]) for name, job in jobs.items()}
    assert jobs["try-proposal"]["permissions"] == {"contents": "read"} and jobs["try-proposal"]["steps"][0]["with"]["persist-credentials"] is False
    assert "env -i" in runs["try-proposal"] and "git push" not in runs["try-proposal"]
    assert jobs["branch-proposal"]["permissions"] == {"contents": "write"} and "pytest" not in runs["branch-proposal"]
    assert [line.strip() for line in runs["branch-proposal"].splitlines() if "push" in line] == ['git push --force origin "HEAD:refs/heads/proposal/$name"']
