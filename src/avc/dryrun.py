"""Practice sprints work on a throwaway copy of state/ and docs/, never on the real files."""

from __future__ import annotations

import shutil
from datetime import datetime, timezone
from pathlib import Path

from avc.config import Settings


def practice_copy(settings: Settings) -> Path:
    """Copy state/ and docs/ into a fresh folder and point `settings` at the copies. Refuses when they could mix."""
    base = settings.dry_runs.resolve()
    real = {"state": settings.state.resolve(), "docs": settings.docs.resolve()}
    for name, root in real.items():
        if base.is_relative_to(root):
            raise ValueError(f"the practice folder {base} is inside {name}/; refusing")
    copy = base / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    for name, root in real.items():
        if root.exists():
            shutil.copytree(root, copy / name, ignore=shutil.ignore_patterns("*.lock", ".tmp_*"))
        else:
            (copy / name).mkdir(parents=True)
    settings.dry_run = True
    settings.state_dir, settings.docs_dir = copy / "state", copy / "docs"
    return copy
