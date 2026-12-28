"""Is the owner playing a game on this PC? A sprint needs the whole graphics card, so it does not start then, and one that is running stops.

ClipForge, the owner's clip program, already knows this (clipforge/pause.py and `pause:` in its config.yaml), so it is asked: a game or a
program to ignore is set in one place for both. Without ClipForge nothing is known, and sprints run as always.
"""

from __future__ import annotations

import logging
import subprocess
import time
from pathlib import Path
from typing import Callable

from avc.protected import clean_env

logger = logging.getLogger(__name__)
CLIPFORGE = Path.home() / "Desktop" / "AutoClipProject" / "clipforge"
GAME = "print(pause.game_running(util.load_config()) or '')"
FREE = "pause.free_gpu(util.load_config())"  # takes the models off the graphics card


def ask(what: str) -> str:
    python = CLIPFORGE / "venv" / "Scripts" / "python.exe"
    if not python.is_file():
        return ""
    try:
        done = subprocess.run([str(python), "-B", "-c", f"from clipforge import pause, util; {what}"], cwd=CLIPFORGE, env=clean_env(), stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=90, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired) as exc:
        logger.warning("ClipForge could not say whether a game is running: %s", type(exc).__name__)
        return ""
    if done.returncode:
        logger.warning("ClipForge could not say whether a game is running: %s", done.stderr.strip()[-200:])
        return ""
    return done.stdout.strip()


def watch(every: float = 20, clock: Callable[[], float] = time.monotonic) -> Callable[[], bool]:
    """For a sprint that is running, asked before every message. Once a game is seen the sprint is over, also when the game ends again."""
    seen, looked = "", clock() - every

    def playing() -> bool:
        nonlocal seen, looked
        if not seen and clock() - looked >= every:
            looked = clock()
            if seen := ask(GAME):
                logger.info("%s is running: the sprint stops and gives the graphics card back", seen)
                ask(FREE)
        return bool(seen)

    return playing


if __name__ == "__main__":  # live_sprint.ps1 asks before it wakes the model
    print(ask(GAME))
