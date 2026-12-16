"""Dry-run isolation: a dry-run works on a throwaway copy of production state, never on the real files."""

from __future__ import annotations

import shutil
from datetime import datetime, timezone
from pathlib import Path

from avc.config import Settings
from avc.state import StateStore


def _inside(path: Path, parent: Path) -> bool:
    return Path(path).resolve().is_relative_to(Path(parent).resolve())


def _rebase(value: str, production: dict[str, Path], sandbox: Path) -> str:
    """Point a path stored in the copied state at the same place inside the sandbox.

    Ventures store absolute paths (on this PC or on an Actions runner) to their artifact folders. A resumed
    venture writes dry-run audit files there, so every stored path must lead into the sandbox, not production.
    """
    if not value:
        return value
    path = Path(value)
    for name, root in production.items():
        if _inside(path, root):
            return str(sandbox / name / path.resolve().relative_to(root.resolve()))
    if "artifacts" in path.parts:  # e.g. /home/runner/.../state/artifacts/<venture_id>/...
        return str(sandbox.joinpath("state", *path.parts[path.parts.index("artifacts"):]))
    return value


def _rebase_stored_paths(production: dict[str, Path], sandbox: Path) -> None:
    store = StateStore(sandbox / "state", sandbox / "docs")
    ventures = store.load_ventures()
    for venture in ventures:
        # always the sandbox's own folder (what StateStore.venture_artifact_dir gives): an empty or odd stored value
        # would otherwise send dry-run audit files to the working directory or elsewhere
        venture.artifact_dir = str(store.artifacts_dir / venture.venture_id)
        if not _inside(Path(venture.artifact_dir), store.artifacts_dir) or Path(venture.artifact_dir) == store.artifacts_dir:
            raise ValueError(f"dry-run isolation failed: unsafe venture id {venture.venture_id!r}")
        venture.bundle_path = _rebase(venture.bundle_path, production, sandbox)
    jobs = store.load_gpu_queue()
    for job in jobs:
        job.spec_path = _rebase(job.spec_path, production, sandbox)
        job.output_path = _rebase(job.output_path, production, sandbox)
    stored = [v.artifact_dir for v in ventures] + [v.bundle_path for v in ventures]
    stored += [j.spec_path for j in jobs] + [j.output_path for j in jobs]
    for value in filter(None, stored):
        if any(_inside(Path(value), root) for root in production.values()):
            raise ValueError(f"dry-run isolation failed: stored path still points into production: {value}")
    if ventures:
        store.save_ventures(ventures)
    if jobs:
        store.save_gpu_queue(jobs)


def isolate_dry_run_storage(settings: Settings) -> Path:
    """Copy production state/ and docs/ into a fresh sandbox and point `settings` at the copies.

    Production files are only read. Every write of the dry-run (ventures, landing pages, dashboard)
    lands in the sandbox, which is git-ignored and never committed, pushed or served by Pages.
    Fails closed (ValueError) when isolation cannot be guaranteed.
    """
    base = Path(settings.dry_run_dir or (settings.root_dir / ".avc-dryrun"))
    production = {"state": Path(settings.resolved_state_dir), "docs": Path(settings.resolved_docs_dir)}
    for name, root in production.items():
        if _inside(base, root):
            raise ValueError(f"dry-run directory {base} is inside production {name}/ ({root}); refusing")
    # watch mode: one sandbox kept between sprints, copied from production only the first time
    sandbox = base / ("watch" if settings.watch_mode else datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ"))
    complete = sandbox / ".copied"  # watch mode: a first copy that stopped halfway is made again, never built on
    for name, source in production.items():
        target = sandbox / name
        if settings.watch_mode and complete.exists():
            continue
        if target.exists():
            shutil.rmtree(target)
        if source.exists():
            shutil.copytree(source, target, ignore=shutil.ignore_patterns('*.lock'))  # never copy live lock files
        else:
            target.mkdir(parents=True)
    _rebase_stored_paths(production, sandbox)
    if settings.watch_mode:
        complete.touch()
    settings.state_dir = sandbox / "state"
    settings.docs_dir = sandbox / "docs"
    settings.dry_run_sandbox = sandbox
    return sandbox
