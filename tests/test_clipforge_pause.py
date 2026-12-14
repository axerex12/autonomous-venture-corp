"""The watch runner pauses ClipForge (the owner's clip app, same GPU and LM Studio) around a sprint, the way its own
Pause button does, and undoes only its own pause (owner's request, 2026-12-12)."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
POWERSHELL = shutil.which("powershell") or shutil.which("pwsh")


def _run(action: str, pause_file: Path) -> str:
    script = (f". '{SCRIPTS / 'clipforge_pause.ps1'}'; "
              + ("Suspend-ClipForge" if action == "suspend" else "Resume-ClipForge") + f" '{pause_file}'")
    return subprocess.run([POWERSHELL, "-NoProfile", "-NonInteractive", "-Command", script],
                          capture_output=True, text=True, timeout=60, check=True).stdout.strip()


@pytest.mark.skipif(sys.platform != "win32" or POWERSHELL is None, reason="needs Windows PowerShell (Win32_Process)")
def test_pause_then_resume_round_trip(tmp_path: Path) -> None:
    f = tmp_path / "pause.json"
    f.write_text('{"paused": false}', encoding="utf-8")
    assert _run("suspend", f) == "True"
    state = json.loads(f.read_text(encoding="utf-8"))  # ClipForge reads it with json.loads
    assert state["paused"] is True and state["by"] == "avc" and isinstance(state["since"], int)
    _run("resume", f)
    assert json.loads(f.read_text(encoding="utf-8")) == {"paused": False}


@pytest.mark.skipif(sys.platform != "win32" or POWERSHELL is None, reason="needs Windows PowerShell (Win32_Process)")
def test_the_owners_own_pause_is_never_touched(tmp_path: Path) -> None:
    f = tmp_path / "pause.json"
    f.write_text('{"paused": true, "since": 1}', encoding="utf-8")  # pressed Pause on ClipForge's dashboard
    assert _run("suspend", f) == "False"
    _run("resume", f)
    assert json.loads(f.read_text(encoding="utf-8")) == {"paused": True, "since": 1}


@pytest.mark.skipif(sys.platform != "win32" or POWERSHELL is None, reason="needs Windows PowerShell (Win32_Process)")
def test_an_owner_change_during_the_sprint_wins(tmp_path: Path) -> None:
    f = tmp_path / "pause.json"
    f.write_text('{"paused": false}', encoding="utf-8")
    _run("suspend", f)
    f.write_text('{"paused": true, "since": 5}', encoding="utf-8")  # the owner paused it meanwhile
    _run("resume", f)
    assert json.loads(f.read_text(encoding="utf-8"))["paused"] is True


@pytest.mark.skipif(sys.platform != "win32" or POWERSHELL is None, reason="needs Windows PowerShell (Win32_Process)")
def test_no_clipforge_means_nothing_is_written(tmp_path: Path) -> None:
    assert _run("suspend", tmp_path / "missing.json") == "False"
    assert not (tmp_path / "missing.json").exists()


def test_the_runner_pauses_before_the_gpu_check_and_resumes_in_cleanup() -> None:
    text = (SCRIPTS / "watch_sprint.ps1").read_text(encoding="utf-8")
    suspend = text.index("Suspend-ClipForge $clipForgePause")
    # before the GPU check and the model load, so ClipForge's "lms unload --all" cannot hit AVC's model
    assert suspend < text.index("Get-Counter") < text.index("& $lms load")
    assert text.index("} finally {") < text.index("Resume-ClipForge $clipForgePause")


@pytest.mark.skipif(sys.platform != "win32" or POWERSHELL is None, reason="needs Windows PowerShell (Win32_Process)")
def test_stop_targets_the_autopilot_never_the_dashboard() -> None:
    # dummies whose command lines look like ClipForge's; only listed here, nothing is stopped
    sleep = [sys.executable, "-c", "import time; time.sleep(60)"]
    autopilot = subprocess.Popen(sleep + ["-m", "clipforge", "cycle", "--loop"])
    dashboard = subprocess.Popen(sleep + ["-m", "clipforge", "dashboard", "--no-open"])
    try:
        script = f". '{SCRIPTS / 'clipforge_pause.ps1'}'; Get-ClipForgeAutopilot | ForEach-Object {{ $_.ProcessId }}"
        out = subprocess.run([POWERSHELL, "-NoProfile", "-NonInteractive", "-Command", script],
                             capture_output=True, text=True, timeout=60, check=True).stdout.split()
        assert str(autopilot.pid) in out and str(dashboard.pid) not in out
    finally:
        autopilot.kill()
        dashboard.kill()


def test_the_runner_stops_clipforge_after_the_pause_and_restarts_it_after_the_resume() -> None:
    text = (SCRIPTS / "watch_sprint.ps1").read_text(encoding="utf-8")
    # stopped only once paused (a fresh autopilot that starts paused never unloads AVC's model), before the load
    assert text.index("Start-Sleep -Seconds 45") < text.index("(Stop-ClipForge)") < text.index("& $lms load")
    assert text.index("Resume-ClipForge $clipForgePause") < text.index("Start-ClipForge;")


def test_clipforge_watchdog_is_off_while_stopped_and_back_on_before_the_restart() -> None:
    # 2026-12-13 12:08: the watchdog restarted ClipForge mid-sprint; its "lms server start" dropped AVC's request
    text = (SCRIPTS / "clipforge_pause.ps1").read_text(encoding="utf-8")
    stop, start = text.index("function Stop-ClipForge"), text.index("function Start-ClipForge")
    assert stop < text.index("Disable-ScheduledTask", stop) < text.index("Get-ClipForgeAutopilot", stop) < start
    assert text.index("Enable-ScheduledTask", start) < text.index("Start-ScheduledTask", start)
