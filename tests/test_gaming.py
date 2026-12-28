"""No sprint while the owner plays (2026-12-28: a model was loaded in the middle of a game)."""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from avc import gaming
from avc.chat import Chat, OutOfTime, Provider

LIVE = Path(__file__).resolve().parents[1] / "scripts" / "live_sprint.ps1"


def test_a_game_stops_the_sprint_for_good_and_frees_the_card_once(monkeypatch):
    asked, now, running = [], [0.0], [""]
    monkeypatch.setattr(gaming, "ask", lambda what: asked.append(what) or (running[0] if what == gaming.GAME else ""))
    playing = gaming.watch(every=20, clock=lambda: now[0])
    assert not playing() and not playing() and asked == [gaming.GAME]  # not before every single message
    running[0], now[0] = "Marathon", 21.0
    assert playing() and asked == [gaming.GAME, gaming.GAME, gaming.FREE]
    running[0], now[0] = "", 90.0
    assert playing() and len(asked) == 3


def test_a_stopped_chat_asks_no_model():
    chat = Chat([Provider(name="local", url="http://127.0.0.1:9", model="m")])
    chat.stopped = lambda: True
    with pytest.raises(OutOfTime):
        chat.say([{"role": "user", "content": "Hello"}])


def test_without_clipforge_sprints_run_as_always(monkeypatch, tmp_path):
    monkeypatch.setattr(gaming, "CLIPFORGE", tmp_path)
    assert gaming.ask(gaming.GAME) == ""


@pytest.mark.skipif(sys.platform != "win32" or not shutil.which("powershell"), reason="needs Windows PowerShell")
@pytest.mark.parametrize("game", ["Marathon", ""])
def test_the_starter_skips_before_it_wakes_the_model(tmp_path, game):
    """The real script in a folder of its own; its "python" only answers the question and notes what else it is asked."""
    root = tmp_path / "live"
    (root / "scripts").mkdir(parents=True), (root / ".venv" / "Scripts").mkdir(parents=True)
    text = LIVE.read_text(encoding="utf-8").replace("python.exe", "python.cmd")
    assert "http://127.0.0.1:1235/v1" in text
    (root / "scripts" / LIVE.name).write_text(text.replace("http://127.0.0.1:1235/v1", "http://127.0.0.1:9/v1").replace("Start-Sleep -Seconds 60", ""), encoding="utf-8")
    (root / ".venv" / "Scripts" / "python.cmd").write_text(f"@echo off\nif \"%2\"==\"avc.gaming\" (echo.{game}) else (echo started>\"{root}\\started.txt\")\n")
    done = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(root / "scripts" / LIVE.name)], capture_output=True, text=True, timeout=60)
    log = next((root / ".avc-dryrun" / "live-logs").glob("*.log")).read_text()
    assert done.returncode == 0 and (root / "started.txt").exists() is not bool(game), done.stderr
    assert ("Skipped: Marathon is running." in log and "model" not in log) if game else "exit code 0" in log
