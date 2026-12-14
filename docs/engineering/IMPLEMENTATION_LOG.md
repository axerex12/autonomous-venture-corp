# AVC Mission 1 Implementation Log

Records files changed, implementation decisions, tests executed, actual results, commit SHAs, remaining risks, and blockers for each task in Mission 1.

---

## Step 0 — Branch Setup & Engineering Tracking Docs
- **Branch:** `mission-1-safety-ci` (from `main` at `4720f1f`)
- **Files created:** `docs/engineering/IMPROVEMENT_MASTER_PLAN.md`, `docs/engineering/IMPLEMENTATION_LOG.md`
- **Baseline test run on `main`:** `933 passed, 2 failed` (pre-existing Windows sandbox-only failures: `tests/test_clipforge_pause.py::test_stop_targets_the_autopilot_never_the_dashboard` and `tests/test_local_llm.py::test_cloud_provider_keeps_its_json_mode_fallback_on_400`).

## Task 1.1 — Fix Sandbox Fail-Open Behavior & Explicit QA Outcomes
- **Files changed:** `src/avc/models.py`, `src/avc/config.py`, `src/avc/sandbox.py`, `src/avc/validator.py`, `src/avc/ventures/digital_product.py`, `src/avc/ventures/wildcard_experiment.py`, `src/avc/boardroom.py`, `.github/workflows/sprint.yml`, `tests/test_sandbox_runner.py`, `tests/test_validator.py`, `tests/test_sandbox_fail_closed.py`
- **Decisions:** Added `QAOutcome` (`PASSED`/`FAILED`/`SKIPPED`), `QACheckResult`, fail-closed `SandboxResult` validator, non-zero exit codes in `_DOCKER_CHECK_SCRIPT`, `mandatory` flag on sandbox checks, `AVC_REQUIRE_PLAYWRIGHT_QA` setting (auto-enabled in live mode when `enable_playwright_check=True`), and publishing gate enforcement in `_qa_approval_gap`.
- **Tests executed:** `.venv\Scripts\python -m pytest -q tests/test_sandbox_runner.py tests/test_validator.py tests/test_sandbox_fail_closed.py tests/test_workflow_safety.py tests/test_workflow_triggers.py` -> `55 passed in 4.78s`.

## Task 1.2 — Implement Dedicated CI Workflow
- **Files changed:** `.github/workflows/ci.yml`, `pyproject.toml`, `tests/test_ci_workflow.py`
- **Decisions:** Added dedicated read-only `ci.yml` (`AVC_DRY_RUN=true`, zero live secrets, PR/push/dispatch triggers, no `schedule:`), `ci` optional dependency group in `pyproject.toml`, and `dependency-audit` (`pip-audit`) job. Action commit SHA pinning is `BLOCKED` in offline sandbox (no GitHub API access to verify SHAs; left `@v4`/`@v5` with comment).
- **Tests executed:** `.venv\Scripts\python -m pytest -q tests/test_ci_workflow.py tests/test_workflow_safety.py tests/test_workflow_triggers.py` -> `23 passed in 0.33s`; local import & config validation passed.
