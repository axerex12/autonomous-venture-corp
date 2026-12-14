# Build, Reproducibility & Deployment Guide

## Supported Python Versions

- **Python 3.11** (primary CI & Docker runtime)
- **Python 3.12** (supported via `requires-python = ">=3.11"`)

## Reproducible Installation

Core runtime dependencies are pinned in [`requirements.lock`](../../requirements.lock):

```bash
python -m pip install --upgrade pip "setuptools>=84.1.0"
pip install -r requirements.lock
pip install --no-deps -e .
```

For development & CI tooling (`pytest`, `ruff`, `mypy`, `pip-audit`):

```bash
pip install -e ".[ci]"
```

## Operational CLI Commands

- **Health Check:** `avc health`
  - Validates `Settings`, `state/` JSON schemas (`validate_state_dir`), treasury reconciliation (`treasury.reconcile()`), and active sprint lock status (`SprintProcessLock.inspect()`).
  - Exits `0` when healthy, `1` when any state/treasury/stale-lock error is detected.
- **State Schema Migration:** `avc migrate [--no-backup]`
  - Atomically migrates legacy v1 `state/` directories to `CURRENT_STATE_SCHEMA_VERSION = 2` (`schema_meta.json`), backing up top-level JSON files to `state/.backups/` first. Fails closed on corrupted `ledger.json`.
- **LLM Evaluation Benchmark:** `avc benchmark --mock-llm [--json]`
  - Runs the fixed 4-case evaluation suite (`BoardroomDecision`, `QAReviewResult`, `ResearchBrief`, grounded text) with latency, token, and cost telemetry.
- **Dry-Run Sprint:** `avc sprint --dry-run --mock-llm`
  - Protected by `SprintProcessLock` (`state/.sprint.lock` or `<dry_run_dir>/.sprint.lock`). Overlapping runs return exit code `3` (`skipped_locked`) instead of corrupting state.

## Container & Systemd Deployment

- **Docker (`deploy/Dockerfile`):** Installs pinned dependencies from `requirements.lock`, defaults `AVC_DRY_RUN=true`, runs as non-root user `avc`, and defines `HEALTHCHECK` using `avc health`.
- **Docker Compose (`deploy/docker-compose.yml`):** Preserves `AVC_DRY_RUN=${AVC_DRY_RUN:-true}`, adds `healthcheck` and resource limits (`mem_limit: 1g`, `cpus: "1.0"`).
- **Systemd (`deploy/systemd/avc-sprint.service`):** Enforces `/usr/bin/flock -n /var/lock/avc-sprint.lock` alongside `NoNewPrivileges=true`, `PrivateTmp=true`, `ProtectSystem=strict`, and explicit `ReadWritePaths`.
