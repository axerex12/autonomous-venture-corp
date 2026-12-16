"""Tests for sprint process locking, CLI health/migrate commands, and deployment hardening."""

from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
import yaml

from avc.cli import main as cli_main
from avc.locking import SprintLockAcquisitionError, SprintProcessLock
from avc.self_improve import validate_proposed_files

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_sprint_process_lock_prevents_concurrent_thread_acquisition(tmp_path: Path) -> None:
    state_dir = tmp_path / "state"
    lock1 = SprintProcessLock(state_dir)
    assert lock1.acquire(blocking=False) is True

    results: list[bool] = []

    def try_second() -> None:
        lock2 = SprintProcessLock(state_dir)
        results.append(lock2.acquire(blocking=False))

    t = threading.Thread(target=try_second)
    t.start()
    t.join(timeout=5)
    assert results == [False]

    status = SprintProcessLock.inspect(state_dir)
    assert status.locked is True
    assert status.pid is not None

    lock1.release()
    assert SprintProcessLock.inspect(state_dir).locked is False


def test_sprint_process_lock_context_manager_and_subprocess_exclusion(tmp_path: Path) -> None:
    state_dir = tmp_path / "state"
    holder_code = (
        "import sys, time; from pathlib import Path; "
        "from avc.locking import SprintProcessLock; "
        "lk = SprintProcessLock(Path(sys.argv[1])); "
        "assert lk.acquire(blocking=False); "
        "print('LOCKED', flush=True); "
        "time.sleep(3.0); "
        "lk.release()"
    )
    proc = subprocess.Popen(
        [sys.executable, "-c", holder_code, str(state_dir)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        assert proc.stdout is not None
        line = proc.stdout.readline().strip()
        assert line == "LOCKED"

        with pytest.raises(SprintLockAcquisitionError):
            with SprintProcessLock(state_dir):
                pass
    finally:
        proc.terminate()
        proc.wait(timeout=5)


def test_cli_sprint_returns_skipped_locked_when_dry_run_lock_held(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    dry_dir = tmp_path / "dryrun"
    dry_state_dir = dry_dir / "state"
    dry_docs_dir = dry_dir / "docs"
    dry_state_dir.mkdir(parents=True)
    dry_docs_dir.mkdir(parents=True)

    def fake_isolate(settings):
        settings.dry_run_sandbox = dry_dir
        settings.state_dir = dry_state_dir
        settings.docs_dir = dry_docs_dir
        return dry_dir

    monkeypatch.setattr("avc.cli.isolate_dry_run_storage", fake_isolate)
    monkeypatch.setenv("AVC_DRY_RUN_DIR", str(tmp_path / "dryrun-root"))
    (tmp_path / "dryrun-root").mkdir(parents=True, exist_ok=True)

    # Dry-run lock is taken on the stable dry-run dir BEFORE isolation
    # (not inside the fresh sandbox), so a held lock blocks the dry-run.
    lock = SprintProcessLock(tmp_path / "dryrun-root")
    assert lock.acquire(blocking=False) is True
    try:
        rc = cli_main(["sprint", "--dry-run", "--mock-llm"])
        assert rc == 3
        out = capsys.readouterr().out
        assert "status=skipped_locked" in out
    finally:
        lock.release()


def test_cli_health_and_migrate_on_isolated_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    state_dir = tmp_path / "state"
    docs_dir = tmp_path / "docs"
    state_dir.mkdir(parents=True)
    docs_dir.mkdir(parents=True)
    monkeypatch.setenv("AVC_STATE_DIR", str(state_dir))
    monkeypatch.setenv("AVC_DOCS_DIR", str(docs_dir))
    monkeypatch.setenv("AVC_DRY_RUN", "true")

    rc_migrate = cli_main(["migrate"])
    assert rc_migrate == 0
    mig_payload = json.loads(capsys.readouterr().out)
    assert mig_payload["migrated"] is True
    assert mig_payload["to_version"] == 2

    rc_health = cli_main(["health"])
    assert rc_health == 0
    health_payload = json.loads(capsys.readouterr().out)
    assert health_payload["healthy"] is True
    assert health_payload["dry_run"] is True
    assert health_payload["schema_version"] == 2

    # Corrupted ledger fails health closed
    (state_dir / "ledger.json").write_text("[{broken", encoding="utf-8")
    rc_bad = cli_main(["health"])
    assert rc_bad == 1
    bad_payload = json.loads(capsys.readouterr().out)
    assert bad_payload["healthy"] is False
    assert any(i["file"] == "ledger.json" and i["critical"] for i in bad_payload["issues"])

    # Treasury reconciliation returning ok=False also fails health closed
    (state_dir / "ledger.json").write_text("[]\n", encoding="utf-8")
    monkeypatch.setattr("avc.treasury.TreasuryManager.reconcile", lambda self: {"ok": False, "issues": ["drift"]})
    rc_drift = cli_main(["health"])
    assert rc_drift == 1
    drift_payload = json.loads(capsys.readouterr().out)
    assert drift_payload["healthy"] is False


def test_deployment_configs_have_healthcheck_lockfile_and_hardening() -> None:
    dockerfile = (REPO_ROOT / "deploy" / "Dockerfile").read_text(encoding="utf-8")
    assert "requirements.lock" in dockerfile
    assert "HEALTHCHECK" in dockerfile
    assert "AVC_DRY_RUN=true" in dockerfile

    compose = yaml.safe_load((REPO_ROOT / "deploy" / "docker-compose.yml").read_text(encoding="utf-8"))
    svc = compose["services"]["avc"]
    assert "healthcheck" in svc
    assert svc["healthcheck"]["test"] == ["CMD", "avc", "health"]
    assert any("AVC_DRY_RUN" in str(item) for item in svc.get("environment", []))

    systemd = (REPO_ROOT / "deploy" / "systemd" / "avc-sprint.service").read_text(encoding="utf-8")
    assert "flock -n /var/lock/avc-sprint.lock" in systemd
    assert "NoNewPrivileges=true" in systemd
    assert "PrivateTmp=true" in systemd
    assert "ProtectSystem=strict" in systemd


def test_self_improve_locks_locking_module(tmp_path: Path) -> None:
    ok, errors = validate_proposed_files(
        tmp_path,
        {"src/avc/locking.py": "class SprintProcessLock: pass\n"},
    )
    assert not ok
    assert any("Immutable core safety file" in e for e in errors)
