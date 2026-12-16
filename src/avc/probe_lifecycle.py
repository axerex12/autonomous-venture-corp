"""AVC vNext Batch 2: real probe lifecycle.

Probe eligibility is not market validation. States:
discovered -> commercially_qualified -> probe_eligible -> probing ->
probe_completed -> build_eligible (only with a recorded decision; the build
gate still decides any launch). Completion is impossible without a deployed
page, real (non-simulated) event data, and an explicit recorded decision.
Qualified signups and purchase commitments are separate metrics; unqualified
signups never count toward the target. Unknown visits are None, never zero.
Muse may observe these states; nothing here lets it change them.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from avc.contracts import FunnelEvent, FunnelStage
from avc.models import utc_now

STATES = ("discovered", "commercially_qualified", "probe_eligible", "probing",
          "probe_completed", "build_eligible", "probe_inconclusive", "probe_rejected")


def _events(evidence: Dict[str, Any]) -> List[FunnelEvent]:
    out = []
    for raw in evidence.get("probe_events") or []:
        try:
            out.append(FunnelEvent.model_validate(raw))
        except Exception:  # noqa: BLE001 - malformed stored event never counts
            continue
    return out


def record_probe_event(evidence: Dict[str, Any], event: FunnelEvent) -> Dict[str, Any]:
    """Append idempotently (same event_id, or same visitor+stage+commitment, once)."""
    events = _events(evidence)
    key = (event.visitor_hash, event.stage, event.commitment)
    if any(e.event_id == event.event_id for e in events):
        return evidence
    if event.visitor_hash and event.stage in (FunnelStage.SIGNUP_OR_LEAD, FunnelStage.PURCHASE) \
            and any((e.visitor_hash, e.stage, e.commitment) == key for e in events):
        return evidence
    evidence = {**evidence, "probe_events": [e.model_dump(mode="json") for e in events + [event]]}
    return evidence


def probe_metrics(evidence: Dict[str, Any]) -> Dict[str, Any]:
    events = [e for e in _events(evidence) if not e.is_simulated]
    page = evidence.get("probe_page") if isinstance(evidence.get("probe_page"), dict) else {}
    visits = page.get("visits")
    signups = [e for e in events if e.stage == FunnelStage.SIGNUP_OR_LEAD and not e.commitment]
    # legacy manual count: unqualified by definition (no per-signup record/qualification)
    manual = page.get("waitlist_signups") if isinstance(page.get("waitlist_signups"), int) else 0
    return {
        "deployed": bool(page.get("path")) and page.get("status") == "live",
        "visits": visits if isinstance(visits, int) else None,  # unknown != 0
        "qualified_visits": sum(1 for e in events if e.stage == FunnelStage.QUALIFIED_VISIT),
        "cta_clicks": sum(1 for e in events if e.stage == FunnelStage.CTA_CLICK),
        "qualified_signups": sum(1 for e in signups if e.qualified is True),
        "unqualified_signups": sum(1 for e in signups if e.qualified is not True) + max(0, manual - len(signups)),
        "purchase_commitments": sum(1 for e in events if e.commitment),
        "real_events": len(events),
    }


def evaluate_probe(evidence: Dict[str, Any], *, waitlist_target: int = 5,
                   commitment_target: int = 1, min_visits_for_verdict: int = 50,
                   window_days: int = 14, now: Optional[datetime] = None) -> Dict[str, Any]:
    """Pure lifecycle evaluation stored at evidence['probe_lifecycle']."""
    now = now or utc_now()
    probe = evidence.get("probe") if isinstance(evidence.get("probe"), dict) else {}
    commercial = evidence.get("commercial") if isinstance(evidence.get("commercial"), dict) else {}
    metrics = probe_metrics(evidence)
    decision = evidence.get("probe_decision") if isinstance(evidence.get("probe_decision"), dict) else None
    page = evidence.get("probe_page") if isinstance(evidence.get("probe_page"), dict) else {}
    started = page.get("created_at")
    window_elapsed = False
    if isinstance(started, str):
        try:
            start = datetime.fromisoformat(started.replace("Z", "+00:00"))
            if start.tzinfo is None:
                start = start.replace(tzinfo=timezone.utc)
            window_elapsed = now >= start + timedelta(days=window_days)
        except ValueError:
            pass
    target_met = (metrics["qualified_signups"] >= waitlist_target
                  or metrics["purchase_commitments"] >= commitment_target)
    enough_visits = metrics["visits"] is not None and metrics["visits"] >= min_visits_for_verdict
    has_real_data = metrics["real_events"] > 0 or metrics["visits"] is not None

    if not probe.get("eligible"):
        state, reason = "discovered", "probe gate not passed"
        if commercial.get("active_search_established"):
            state, reason = "commercially_qualified", "commercial signal present, probe gate not passed"
    elif not metrics["deployed"]:
        state, reason = "probe_eligible", "eligible but no deployed probe page; cannot validate"
    elif decision and decision.get("verdict") in ("build", "kill", "extend"):
        if not has_real_data or (metrics["visits"] in (None, 0) and metrics["real_events"] == 0):
            state, reason = "probing", "decision recorded but no real event data; completion refused"
        elif decision["verdict"] == "build" and target_met:
            state, reason = "build_eligible", "qualified target met + recorded build decision (build gate still decides)"
        elif decision["verdict"] == "kill":
            state, reason = "probe_rejected", "recorded kill decision with real event data"
        elif decision["verdict"] == "extend":
            state, reason = "probing", "recorded extend decision"
        else:
            state, reason = "probe_completed", "decision recorded; target not met, not build-eligible"
    elif target_met:
        state, reason = "probing", "qualified target met; awaiting recorded decision (never auto-validates)"
    elif window_elapsed and not enough_visits:
        state, reason = "probe_inconclusive", "window elapsed without enough measured visits; no-demand not proven"
    elif window_elapsed and enough_visits:
        state, reason = "probing", "window elapsed with measured visits below target; awaiting recorded decision"
    else:
        state, reason = "probing", "collecting measured events"
    return {"state": state, "reason": reason, "metrics": metrics,
            "waitlist_target": waitlist_target, "commitment_target": commitment_target,
            "target_met": target_met, "window_elapsed": window_elapsed,
            "decision": decision, "evaluated_at": now.isoformat(),
            "validated": state == "build_eligible"}
