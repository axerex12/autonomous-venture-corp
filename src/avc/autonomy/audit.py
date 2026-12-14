"""Tamper-evident hash-chained operational audit log with secret scrubbing."""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional, Tuple

from pydantic import BaseModel, Field

from avc.models import utc_now

GENESIS_HASH = "GENESIS"

_SECRET_PATTERNS = (
    re.compile(r"sk_(?:live|test)_[A-Za-z0-9]{10,}"),
    re.compile(r"AIza[0-9A-Za-z\-_]{20,}"),
    re.compile(r"ghp_[A-Za-z0-9]{20,}"),
    re.compile(r"(?i)bearer\s+[A-Za-z0-9._\-]{12,}"),
)
_SECRET_KEYS = frozenset({"api_key", "token", "secret", "password", "authorization", "credential"})


def _scrub_value(val: Any, key_hint: str = "") -> Any:
    if key_hint.lower() in _SECRET_KEYS and val:
        return "[REDACTED]"
    if isinstance(val, dict):
        return {str(k): _scrub_value(v, str(k)) for k, v in val.items()}
    if isinstance(val, list):
        return [_scrub_value(item, key_hint) for item in val]
    if isinstance(val, str):
        out = val
        for pat in _SECRET_PATTERNS:
            out = pat.sub("[REDACTED]", out)
        return out
    return val


class AuditEvent(BaseModel):
    event_id: str
    timestamp: datetime = Field(default_factory=utc_now)
    actor: str
    action: str
    outcome: Literal[
        "allowed",
        "denied",
        "approval_required",
        "succeeded",
        "failed",
        "recovered",
        "dead_lettered",
    ]
    dry_run: bool = True
    target: str = ""
    details: Dict[str, Any] = Field(default_factory=dict)
    prev_hash: str
    entry_hash: str


def _compute_entry_hash(payload: Dict[str, Any]) -> str:
    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class OperationalAuditLog:
    """Append-only SHA-256 hash-chained operational audit log under state_dir/audit_log.jsonl."""

    FILENAME = "audit_log.jsonl"

    def __init__(self, state_dir: Path) -> None:
        self.state_dir = Path(state_dir)
        self.path = self.state_dir / self.FILENAME

    def read_all(self) -> List[AuditEvent]:
        if not self.path.exists():
            return []
        events: List[AuditEvent] = []
        for line in self.path.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if not stripped:
                continue
            events.append(AuditEvent.model_validate_json(stripped))
        return events

    def _last_hash(self) -> str:
        events = self.read_all()
        return events[-1].entry_hash if events else GENESIS_HASH

    def append(
        self,
        *,
        actor: str,
        action: str,
        outcome: Literal[
            "allowed",
            "denied",
            "approval_required",
            "succeeded",
            "failed",
            "recovered",
            "dead_lettered",
        ],
        dry_run: bool = True,
        target: str = "",
        details: Optional[Dict[str, Any]] = None,
    ) -> AuditEvent:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        prev_hash = self._last_hash()
        scrubbed = _scrub_value(dict(details or {}))
        now = utc_now()
        event_id = f"aud_{uuid.uuid4().hex[:12]}"

        body = {
            "event_id": event_id,
            "timestamp": now.astimezone(timezone.utc).isoformat(),
            "actor": actor,
            "action": action,
            "outcome": outcome,
            "dry_run": bool(dry_run),
            "target": _scrub_value(target),
            "details": scrubbed,
            "prev_hash": prev_hash,
        }
        entry_hash = _compute_entry_hash(body)
        event = AuditEvent(
            event_id=event_id,
            timestamp=now,
            actor=actor,
            action=action,
            outcome=outcome,
            dry_run=bool(dry_run),
            target=str(body["target"]),
            details=scrubbed,
            prev_hash=prev_hash,
            entry_hash=entry_hash,
        )
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(event.model_dump_json() + "\n")
        return event

    def verify_integrity(self) -> Tuple[bool, List[str]]:
        if not self.path.exists():
            return True, []
        errors: List[str] = []
        expected_prev = GENESIS_HASH
        lines = self.path.read_text(encoding="utf-8").splitlines()
        for line_no, raw_line in enumerate(lines, start=1):
            stripped = raw_line.strip()
            if not stripped:
                continue
            try:
                raw_obj = json.loads(stripped)
                event = AuditEvent.model_validate(raw_obj)
            except Exception as exc:  # noqa: BLE001
                errors.append(f"Line {line_no}: invalid audit event ({exc})")
                continue
            if event.prev_hash != expected_prev:
                errors.append(
                    f"Line {line_no} ({event.event_id}): prev_hash mismatch (expected {expected_prev[:12]}, got {event.prev_hash[:12]})"
                )
            body = {
                "event_id": event.event_id,
                "timestamp": event.timestamp.astimezone(timezone.utc).isoformat(),
                "actor": event.actor,
                "action": event.action,
                "outcome": event.outcome,
                "dry_run": event.dry_run,
                "target": event.target,
                "details": event.details,
                "prev_hash": event.prev_hash,
            }
            recomputed = _compute_entry_hash(body)
            if event.entry_hash != recomputed:
                errors.append(f"Line {line_no} ({event.event_id}): entry_hash tampered")
            expected_prev = event.entry_hash
        return len(errors) == 0, errors
