"""Fail-closed permission boundaries and human approval gates for controlled autonomy."""

from __future__ import annotations

import json
import os
import tempfile
import uuid
from datetime import datetime, timedelta, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional, Sequence

from pydantic import BaseModel, Field

from avc.models import utc_now


class AutonomyAction(str, Enum):
    RESEARCH = "research"
    SPEC = "spec"
    BUILD_ARTIFACT = "build_artifact"
    RUN_QA = "run_qa"
    SELF_IMPROVE_SAFE = "self_improve_safe"
    PUBLISH_LIVE = "publish_live"
    SPEND_TREASURY = "spend_treasury"
    SEND_CUSTOMER_MESSAGE = "send_customer_message"
    REQUEUE_DEAD_LETTER = "requeue_dead_letter"
    MODIFY_SAFETY_CODE = "modify_safety_code"
    ENABLE_LIVE_SCHEDULE = "enable_live_schedule"


class PermissionDecision(str, Enum):
    ALLOW = "allow"
    REQUIRE_HUMAN_APPROVAL = "require_human_approval"
    DENY = "deny"


ALWAYS_DENIED_ACTIONS = frozenset(
    {
        AutonomyAction.MODIFY_SAFETY_CODE,
        AutonomyAction.ENABLE_LIVE_SCHEDULE,
    }
)

LIVE_GATED_ACTIONS = frozenset(
    {
        AutonomyAction.PUBLISH_LIVE,
        AutonomyAction.SPEND_TREASURY,
        AutonomyAction.SEND_CUSTOMER_MESSAGE,
    }
)

APPROVAL_REQUIRED_ACTIONS = LIVE_GATED_ACTIONS | frozenset({AutonomyAction.REQUEUE_DEAD_LETTER})

AUTONOMOUS_SAFE_ACTIONS = frozenset(
    {
        AutonomyAction.RESEARCH,
        AutonomyAction.SPEC,
        AutonomyAction.BUILD_ARTIFACT,
        AutonomyAction.RUN_QA,
        AutonomyAction.SELF_IMPROVE_SAFE,
    }
)


class ApprovalGateRecord(BaseModel):
    gate_id: str
    action: AutonomyAction
    actor: str
    target: str
    rationale: str = ""
    status: Literal["pending", "approved", "denied", "expired"] = "pending"
    resolved_by: str = ""
    created_at: datetime = Field(default_factory=utc_now)
    resolved_at: Optional[datetime] = None
    expires_at: Optional[datetime] = None


class PolicyEvaluation(BaseModel):
    action: AutonomyAction
    decision: PermissionDecision
    allowed: bool
    requires_approval: bool
    blocked: bool
    reason: str
    gate_id: Optional[str] = None


def _as_utc(dt: datetime) -> datetime:
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def _atomic_write_json(path: Path, payload: List[Dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, indent=2) + "\n"
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=".tmp_", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(tmp_name, path)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise


class ApprovalGateStore:
    """Atomic persistence for explicit human approval gates."""

    FILENAME = "approval_gates.json"

    def __init__(self, state_dir: Path) -> None:
        self.state_dir = Path(state_dir)
        self.path = self.state_dir / self.FILENAME

    def load_all(self) -> List[ApprovalGateRecord]:
        if not self.path.exists():
            return []
        raw = self.path.read_text(encoding="utf-8").strip()
        if not raw:
            return []
        return [ApprovalGateRecord.model_validate(item) for item in json.loads(raw)]

    def save_all(self, gates: Sequence[ApprovalGateRecord]) -> None:
        _atomic_write_json(self.path, [g.model_dump(mode="json") for g in gates])

    def get(self, gate_id: str) -> Optional[ApprovalGateRecord]:
        return next((g for g in self.load_all() if g.gate_id == gate_id), None)

    def request_approval(
        self,
        *,
        action: AutonomyAction,
        actor: str,
        target: str,
        rationale: str = "",
        ttl_hours: int = 24,
    ) -> ApprovalGateRecord:
        now = utc_now()
        gate = ApprovalGateRecord(
            gate_id=f"gate_{uuid.uuid4().hex[:10]}",
            action=action,
            actor=actor,
            target=target,
            rationale=rationale,
            status="pending",
            created_at=now,
            expires_at=now + timedelta(hours=max(1, ttl_hours)),
        )
        gates = self.load_all()
        gates.append(gate)
        self.save_all(gates)
        return gate

    def _resolve(self, gate_id: str, *, status: Literal["approved", "denied"], by: str) -> ApprovalGateRecord:
        gates = self.load_all()
        for idx, gate in enumerate(gates):
            if gate.gate_id == gate_id:
                updated = gate.model_copy(
                    update={
                        "status": status,
                        "resolved_by": by,
                        "resolved_at": utc_now(),
                    }
                )
                gates[idx] = updated
                self.save_all(gates)
                return updated
        raise KeyError(f"Unknown approval gate: {gate_id}")

    def approve(self, gate_id: str, *, approved_by: str = "owner") -> ApprovalGateRecord:
        return self._resolve(gate_id, status="approved", by=approved_by)

    def deny(self, gate_id: str, *, denied_by: str = "owner") -> ApprovalGateRecord:
        return self._resolve(gate_id, status="denied", by=denied_by)

    def is_approved(
        self,
        gate_id: Optional[str],
        *,
        action: AutonomyAction,
        now: Optional[datetime] = None,
    ) -> bool:
        if not gate_id:
            return False
        gate = self.get(gate_id)
        if gate is None or gate.action != action or gate.status != "approved":
            return False
        if gate.expires_at is not None:
            ref = _as_utc(now or utc_now())
            if _as_utc(gate.expires_at) <= ref:
                return False
        return True


class GovernancePolicy:
    """Evaluates whether an autonomous action is allowed, blocked, or requires human approval."""

    def __init__(self, gate_store: Optional[ApprovalGateStore] = None) -> None:
        self.gate_store = gate_store

    def evaluate(
        self,
        action: AutonomyAction,
        *,
        dry_run: bool = True,
        gate_id: Optional[str] = None,
        now: Optional[datetime] = None,
    ) -> PolicyEvaluation:
        if action in ALWAYS_DENIED_ACTIONS:
            return PolicyEvaluation(
                action=action,
                decision=PermissionDecision.DENY,
                allowed=False,
                requires_approval=False,
                blocked=True,
                reason=f"Action {action.value!r} is permanently blocked by safety policy.",
            )

        if dry_run and action in LIVE_GATED_ACTIONS:
            return PolicyEvaluation(
                action=action,
                decision=PermissionDecision.DENY,
                allowed=False,
                requires_approval=False,
                blocked=True,
                reason=f"Action {action.value!r} is blocked while dry_run=True.",
            )

        if action in APPROVAL_REQUIRED_ACTIONS:
            if self.gate_store is not None and self.gate_store.is_approved(gate_id, action=action, now=now):
                return PolicyEvaluation(
                    action=action,
                    decision=PermissionDecision.ALLOW,
                    allowed=True,
                    requires_approval=False,
                    blocked=False,
                    reason=f"Action {action.value!r} approved via human gate {gate_id}.",
                    gate_id=gate_id,
                )
            return PolicyEvaluation(
                action=action,
                decision=PermissionDecision.REQUIRE_HUMAN_APPROVAL,
                allowed=False,
                requires_approval=True,
                blocked=False,
                reason=f"Action {action.value!r} requires explicit human approval gate.",
                gate_id=gate_id,
            )

        if action in AUTONOMOUS_SAFE_ACTIONS:
            return PolicyEvaluation(
                action=action,
                decision=PermissionDecision.ALLOW,
                allowed=True,
                requires_approval=False,
                blocked=False,
                reason=f"Action {action.value!r} is permitted within autonomous safe boundaries.",
            )

        return PolicyEvaluation(
            action=action,
            decision=PermissionDecision.DENY,
            allowed=False,
            requires_approval=False,
            blocked=True,
            reason=f"Unknown action {action.value!r} failed closed.",
        )
