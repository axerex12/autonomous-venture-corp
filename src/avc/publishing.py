"""Persistent publishing checkpoint state machine for idempotent & recoverable launches."""

from __future__ import annotations

import os
import tempfile
import time
from pathlib import Path
from typing import Any, Optional

from avc.models import PublishCheckpoint, PublishState, utc_now


class PublishStateStore:
    """Persists per-venture, per-provider publishing checkpoints atomically inside artifact_dir."""

    def __init__(self, artifact_dir: Optional[Path | str], venture_id: str, provider: str) -> None:
        self.artifact_dir = Path(artifact_dir) if artifact_dir else None
        self.venture_id = venture_id
        self.provider = provider.strip().lower()

    @property
    def path(self) -> Optional[Path]:
        if self.artifact_dir is None:
            return None
        return self.artifact_dir / f"publish_state_{self.provider}.json"

    def load(self, *, dry_run: bool = True) -> PublishCheckpoint:
        p = self.path
        if p is not None and p.is_file():
            raw = p.read_text(encoding="utf-8").strip()
            if raw:
                return PublishCheckpoint.model_validate_json(raw)
        return PublishCheckpoint(venture_id=self.venture_id, provider=self.provider, dry_run=dry_run)

    def save(self, checkpoint: PublishCheckpoint) -> None:
        p = self.path
        if p is None:
            return
        p.parent.mkdir(parents=True, exist_ok=True)
        checkpoint.updated_at = utc_now()
        text = checkpoint.model_dump_json(indent=2) + "\n"
        fd, tmp_name = tempfile.mkstemp(dir=str(p.parent), prefix=".tmp_pub_", suffix=".json")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(text)
            for attempt in range(5):
                try:
                    os.replace(tmp_name, p)
                    break
                except PermissionError:
                    if attempt == 4:
                        raise
                    time.sleep(0.01 * (attempt + 1))
        except Exception:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)
            raise

    def transition(
        self,
        checkpoint: PublishCheckpoint,
        new_state: PublishState,
        *,
        error: str = "",
        **updates: Any,
    ) -> PublishCheckpoint:
        for key, value in updates.items():
            if hasattr(checkpoint, key):
                setattr(checkpoint, key, value)
        checkpoint.state = new_state
        checkpoint.last_error = error
        checkpoint.history.append(
            {
                "at": utc_now().isoformat(),
                "state": new_state.value,
                "error": error[:300] if error else "",
            }
        )
        self.save(checkpoint)
        return checkpoint

    def mark_failure(self, checkpoint: PublishCheckpoint, exc: Exception) -> PublishCheckpoint:
        has_remote_ids = any(
            bool(getattr(checkpoint, field, ""))
            for field in ("file_id", "benefit_id", "product_id", "price_id", "checkout_id")
        )
        next_state = PublishState.RECOVERY_REQUIRED if has_remote_ids else PublishState.FAILED
        return self.transition(checkpoint, next_state, error=str(exc))
