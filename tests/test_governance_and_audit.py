"""Tests for governance permission boundaries, human approval gates, and hash-chained audit logs."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

from avc.autonomy.audit import OperationalAuditLog
from avc.autonomy.governance import (
    ApprovalGateStore,
    AutonomyAction,
    GovernancePolicy,
    PermissionDecision,
)
from avc.models import utc_now


def test_governance_policy_boundaries_and_fail_closed_gates(tmp_path: Path) -> None:
    gates = ApprovalGateStore(tmp_path / "state")
    policy = GovernancePolicy(gates)

    # Always denied, even if someone tries to pass a gate
    for forbidden in (AutonomyAction.MODIFY_SAFETY_CODE, AutonomyAction.ENABLE_LIVE_SCHEDULE):
        g = gates.request_approval(action=forbidden, actor="agent", target="safety")
        gates.approve(g.gate_id, approved_by="owner")
        ev = policy.evaluate(forbidden, dry_run=False, gate_id=g.gate_id)
        assert ev.decision == PermissionDecision.DENY
        assert ev.allowed is False
        assert ev.blocked is True

    # Dry-run always blocks live commercial actions
    ev_dry = policy.evaluate(AutonomyAction.PUBLISH_LIVE, dry_run=True)
    assert ev_dry.decision == PermissionDecision.DENY
    assert ev_dry.allowed is False

    # Live mode requires explicit human approval for exact action
    ev_req = policy.evaluate(AutonomyAction.PUBLISH_LIVE, dry_run=False)
    assert ev_req.decision == PermissionDecision.REQUIRE_HUMAN_APPROVAL
    assert ev_req.requires_approval is True
    assert ev_req.allowed is False

    # Wrong-action gate fails closed
    spend_gate = gates.request_approval(action=AutonomyAction.SPEND_TREASURY, actor="ceo", target="ads")
    gates.approve(spend_gate.gate_id, approved_by="owner")
    assert policy.evaluate(AutonomyAction.PUBLISH_LIVE, dry_run=False, gate_id=spend_gate.gate_id).allowed is False

    # Correct approved gate allows action
    pub_gate = gates.request_approval(action=AutonomyAction.PUBLISH_LIVE, actor="builder", target="ven_1")
    gates.approve(pub_gate.gate_id, approved_by="owner")
    assert policy.evaluate(AutonomyAction.PUBLISH_LIVE, dry_run=False, gate_id=pub_gate.gate_id).allowed is True

    # Expired gate fails closed
    assert (
        policy.evaluate(
            AutonomyAction.PUBLISH_LIVE,
            dry_run=False,
            gate_id=pub_gate.gate_id,
            now=utc_now() + timedelta(days=5),
        ).allowed
        is False
    )

    # Safe autonomous actions allowed in dry-run
    assert policy.evaluate(AutonomyAction.RESEARCH, dry_run=True).allowed is True


def test_operational_audit_log_hash_chain_tamper_detection_and_scrubbing(tmp_path: Path) -> None:
    log = OperationalAuditLog(tmp_path / "state")
    fake_secret = "sk_" + "live_" + "9876543210abcdef"
    e1 = log.append(
        actor="cli",
        action="sprint_start",
        outcome="allowed",
        dry_run=True,
        target="spr_1",
        details={"api_key": "secret-val", "note": f"leaked {fake_secret}"},
    )
    e2 = log.append(
        actor="boardroom",
        action="publish_live",
        outcome="denied",
        dry_run=True,
        target="ven_1",
    )

    assert e1.details["api_key"] == "[REDACTED]"
    assert fake_secret not in str(e1.details)
    assert e2.prev_hash == e1.entry_hash

    ok, errs = log.verify_integrity()
    assert ok is True and errs == []

    # Tamper with line 1 target and confirm verify_integrity catches both tampered hash and broken chain
    raw_lines = log.path.read_text(encoding="utf-8").splitlines()
    raw_lines[0] = raw_lines[0].replace('"spr_1"', '"spr_tampered"')
    log.path.write_text("\n".join(raw_lines) + "\n", encoding="utf-8")

    ok_after, errs_after = log.verify_integrity()
    assert ok_after is False
    assert any("tampered" in err for err in errs_after)
