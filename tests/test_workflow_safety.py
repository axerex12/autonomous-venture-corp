"""The sprint workflow must stay dry-run unless live mode is chosen explicitly."""

import re
from pathlib import Path

import pytest
import yaml

from avc.config import Settings

WORKFLOW = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "sprint.yml"


def _workflow() -> dict:
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))


def _triggers(wf: dict) -> dict:
    return wf.get("on", wf.get(True))  # PyYAML reads the bare key `on` as boolean True


def _dry_run_expression(wf: dict) -> str:
    job = wf["jobs"]["run-sprint"]
    for step in job["steps"]:  # one job-level mode; no step may override it
        assert "AVC_DRY_RUN" not in (step.get("env") or {}), step.get("name")
    return job["env"]["AVC_DRY_RUN"]


def _step(wf: dict, name: str) -> dict:
    return next(s for s in wf["jobs"]["run-sprint"]["steps"] if s.get("name", "").startswith(name))


def _evaluate(expression: str, inputs: dict, variables: dict) -> str:
    """GitHub `a == 'x' && 'y' || b || 'c'`: the first operand that is a non-empty string wins."""
    body = re.fullmatch(r"\$\{\{(.*)\}\}", expression.strip()).group(1)
    for operand in (o.strip() for o in body.split("||")):
        if "&&" in operand:
            condition, result = (x.strip() for x in operand.split("&&"))
            ref, expected = (x.strip() for x in condition.split("=="))
            actual = inputs.get(ref.removeprefix("inputs."), "")
            value = result.strip("'") if actual == expected.strip("'") else ""
        elif operand.startswith("'"):
            value = operand.strip("'")
        elif operand.startswith("inputs."):
            value = inputs.get(operand.removeprefix("inputs."), "")
        elif operand.startswith("vars."):
            value = variables.get(operand.removeprefix("vars."), "")
        else:
            raise AssertionError(f"unexpected operand {operand}")
        if value:
            return value
    return ""


def test_no_workflow_runs_on_a_timer() -> None:
    # GitHub's schedule fired the sprint LIVE on 2026-12-11..14; the owner removed it (2026-12-14), dispatch stays
    assert "schedule" not in _triggers(_workflow()) and "workflow_dispatch" in _triggers(_workflow())
    for wf in WORKFLOW.parent.glob("*.y*ml"):
        assert "schedule:" not in wf.read_text(encoding="utf-8"), wf.name


def test_manual_dispatch_defaults_to_dry_run() -> None:
    wf = _workflow()
    default = _triggers(wf)["workflow_dispatch"]["inputs"]["dry_run"]["default"]
    assert default == "true"
    value = _evaluate(_dry_run_expression(wf), {"dry_run": default}, {})
    assert Settings(AVC_DRY_RUN=value).dry_run is True


@pytest.mark.parametrize("variables", [{}, {"AVC_DRY_RUN": ""}, {"AVC_DRY_RUN": "true"}])
def test_scheduled_run_cannot_publish_without_explicit_opt_in(variables: dict) -> None:
    # scheduled runs have no inputs
    value = _evaluate(_dry_run_expression(_workflow()), {}, variables)
    assert Settings(AVC_DRY_RUN=value).dry_run is True


def test_live_requires_explicit_false() -> None:
    expr = _dry_run_expression(_workflow())
    assert Settings(AVC_DRY_RUN=_evaluate(expr, {}, {"AVC_DRY_RUN": "false"})).dry_run is False
    assert Settings(AVC_DRY_RUN=_evaluate(expr, {"dry_run": "false"}, {})).dry_run is False


def test_settings_default_is_dry_run(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AVC_DRY_RUN", raising=False)
    assert Settings().dry_run is True


def _commit_runs(mode: str) -> bool:
    """Evaluates the commit step's `env.AVC_DRY_RUN == 'false'` (GitHub string compare is case-insensitive)."""
    return mode.lower() == "false"


@pytest.mark.parametrize(
    "inputs,variables,commits",
    [
        ({}, {}, False),  # scheduled, nothing configured
        ({"dry_run": "true"}, {}, False),  # manual default
        ({"dry_run": "false", "mock_llm": "true"}, {}, False),  # a mock run is always dry
        ({}, {"AVC_DRY_RUN": "false"}, True),  # explicit live opt-in
        ({"dry_run": "false", "mock_llm": "false"}, {}, True),
    ],
)
def test_only_explicit_live_runs_commit_push_or_deploy_pages(inputs, variables, commits) -> None:
    wf = _workflow()
    mode = _evaluate(_dry_run_expression(wf), inputs, variables)
    assert _commit_runs(mode) is commits
    assert Settings(AVC_DRY_RUN=mode).dry_run is (not commits)


def test_push_happens_only_in_the_live_gated_step() -> None:
    wf = _workflow()
    commit = _step(wf, "Commit & Push")
    # live-gated, and always(): errored live sprints still persist probe pages and state
    assert commit["if"] == "${{ always() && env.AVC_DRY_RUN == 'false' }}"
    pushing = [s.get("name") for s in wf["jobs"]["run-sprint"]["steps"] if "git push" in (s.get("run") or "")]
    assert pushing == ["Commit & Push Updated State"]
    assert _step(wf, "Dry-run summary")["if"] == "${{ env.AVC_DRY_RUN != 'false' }}"


def test_sprints_never_run_concurrently() -> None:
    assert _workflow()["concurrency"] == {"group": "avc-sprint", "cancel-in-progress": False}


def test_workflow_never_selects_the_local_llm_backend() -> None:
    # the local backend is for experiments on the owner's PC only; Actions runners cannot reach it anyway
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "AVC_LLM_BACKEND" not in text and "AVC_LOCAL_" not in text


def test_workflow_wires_nvidia_and_self_hosted_cloudflare_fallback_safely() -> None:
    wf = _workflow()
    step = _step(wf, "Run Boardroom Sprint")
    env = step["env"]
    assert env["AVC_NVIDIA_SMART_MODEL"] == "${{ vars.AVC_NVIDIA_SMART_MODEL || 'moonshotai/kimi-k3.1-pro' }}"
    assert env["AVC_NVIDIA_FAST_MODEL"] == "${{ vars.AVC_NVIDIA_FAST_MODEL || 'nvidia/nemotron-3.5-lightning-30b-a3b' }}"
    assert env["SELF_HOSTED_LLM_URL"] == "${{ secrets.SELF_HOSTED_LLM_URL }}"
    assert env["SELF_HOSTED_LLM_MODEL"] == "${{ vars.SELF_HOSTED_LLM_MODEL || 'qwen2.5:14b' }}"
    assert env["SELF_HOSTED_LLM_API_KEY"] == "${{ secrets.SELF_HOSTED_LLM_API_KEY }}"
    assert env["CF_ACCESS_CLIENT_ID"] == "${{ secrets.CF_ACCESS_CLIENT_ID }}"
    assert env["CF_ACCESS_CLIENT_SECRET"] == "${{ secrets.CF_ACCESS_CLIENT_SECRET }}"
    assert '&& [ -z "$SELF_HOSTED_LLM_URL" ]' in step["run"]


# --- the local watch runner (scripts/watch_sprint.ps1): the only other path that pushes --------------------------

WATCH = Path(__file__).resolve().parents[1] / "scripts" / "watch_sprint.ps1"


def test_the_watch_runner_stays_a_dry_run_and_pushes_only_the_dashboard() -> None:
    text = WATCH.read_text(encoding="utf-8")
    assert '$env:AVC_DRY_RUN = "true"' in text and '$env:AVC_LOCAL_WATCH_MODE = "true"' in text
    assert '$env:AVC_LLM_BACKEND = "local"' in text  # watch mode exists only for the local backend
    in_publish = re.findall(r"Invoke-Git ([^\r\n]*)", text)  # git -C <the publish worktree>
    assert [c for c in in_publish if c.startswith(("add", "push"))] == ["add docs/data", "push -q origin HEAD:main"]
    assert set(re.findall(r"git -C \$repo (\w+)", text)) == {"fetch", "remote", "worktree"}
    assert re.findall(r"git -C \$repo remote [^)]*", text) == ["git -C $repo remote get-url origin"]  # a read  # the owner's checkout: read only
    assert "reset -q --hard origin/main" in in_publish
    # the hard reset only ever runs in the publish worktree, checked first
    assert text.index("rev-parse --show-toplevel") < text.index("reset -q --hard")

def test_the_watch_runner_never_waits_for_a_github_login() -> None:
    text = WATCH.read_text(encoding="utf-8")  # 2026-12-13: an expired login opened a window at 00:06
    no_prompt = text.index('$env:GCM_INTERACTIVE = "never"; $env:GIT_TERMINAL_PROMPT = "0"')
    assert no_prompt < text.index("git -C $repo fetch") and no_prompt < text.index("Invoke-Git push")


def test_the_watch_runner_never_waits_for_a_signing_passphrase() -> None:
    # 2026-12-13: gpg's prompt timed out at 03:00, 06:00 and 09:00 and the dashboard never reached main
    commits = [c for c in re.findall(r"Invoke-Git ([^\r\n]*)", WATCH.read_text(encoding="utf-8")) if " commit " in f" {c} "]
    assert commits and all("-c commit.gpgsign=false" in c and "user.name=avc-watch" in c for c in commits)


def test_the_watch_runner_loads_the_context_it_tells_avc() -> None:
    # pre-flight refuses a model whose loaded context differs from AVC_LOCAL_LLM_CONTEXT_TOKENS
    text = WATCH.read_text(encoding="utf-8")
    loaded = re.findall(r"& \$lms load \$model -c (\d+) ", text)
    told = re.findall(r'\$env:AVC_LOCAL_LLM_CONTEXT_TOKENS = "(\d+)"', text)
    assert len(loaded) == len(told) == 1 and loaded == told


def test_the_job_outlives_the_sprints_own_time_limit() -> None:
    # AVC stops itself and saves; if GitHub kills the job first, that sprint's state is never committed
    job_minutes = _workflow()["jobs"]["run-sprint"]["timeout-minutes"]
    assert job_minutes * 60 - Settings.model_fields["sprint_deadline_seconds"].default >= 8 * 60


def test_product_files_are_locked_before_the_commit_and_the_sprint_never_sees_the_key() -> None:
    steps = _workflow()["jobs"]["run-sprint"]["steps"]
    names = [s.get("name", "") for s in steps]
    restore, run, store, commit = (next(i for i, n in enumerate(names) if n.startswith(start)) for start in (
        "Restore product", "Run Boardroom", "Store product", "Commit & Push"))
    assert restore < run < store < commit
    assert steps[store]["if"] == steps[commit]["if"] and "AVC_DRY_RUN == 'false'" in steps[store]["if"]
    assert [i for i, s in enumerate(steps) if "AVC_ARTIFACT_KEY" in (s.get("env") or {})] == [restore, store]
    assert steps[run]["env"]["AVC_ARTIFACT_VAULT_READY"] == "${{ secrets.AVC_ARTIFACT_KEY != '' }}"
    assert Settings(AVC_ARTIFACT_VAULT_READY="false").artifact_vault_ready is False


def test_the_owner_can_turn_the_free_choice_slot_off_in_the_repository_settings() -> None:
    run = next(s for s in _workflow()["jobs"]["run-sprint"]["steps"] if s.get("name", "").startswith("Run Boardroom"))
    assert run["env"]["AVC_FREE_CHOICE_ENABLED"] == "${{ vars.AVC_FREE_CHOICE_ENABLED || 'true' }}"
    assert Settings(_env_file=None).free_choice_enabled is False
    assert Settings(_env_file=None, AVC_FREE_CHOICE_ENABLED="true").free_choice_enabled is True
