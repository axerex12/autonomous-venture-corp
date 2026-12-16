"""AVC vNext Batch 2: real probe lifecycle.

Probe eligibility is not market validation. States:
discovered -> commercially_qualified -> probe_eligible -> probing ->
probe_completed -> build_eligible (only with a recorded decision; the build
gate still decides any launch). Completion is impossible without a deployed
page, real (non-simulated) event data, and an explicit recorded decision.
Qualified signups and purchase commitments are separate metrics; unqualified
signups never count toward the target. Unknown visits are None, never zero.
Validation (``validated`` / ``build_eligible``) additionally requires measured
visits > 0: qualified signups with unknown/zero visits are a blocked build
decision, not validation. An ``extend`` decision is consumed into
``probe_decision_history`` (see :func:`record_probe_decision`): it advances the
window and opens a new verdict round, so the owner can be asked again instead
of the probe deadlocking in ``probing`` forever. Extending a probe whose
target is ALREADY met must not immediately re-ask the same verdict: the extend
records a baseline (qualified signups / commitments / visits at extend time)
and readiness re-arms only when the extended window elapses, the min-visits
threshold is crossed after the extend, or new qualified signups/commitments
arrive after it. An owner ``build`` verdict with the target NOT met is an
explicit blocked state (``build_blocked_needs_decision``), never a silent
stall: it cannot validate, and the owner is asked to extend/kill/wait.
Muse may observe these states; nothing here lets it change them.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from avc.contracts import FunnelEvent, FunnelStage
from avc.models import utc_now

STATES = ("discovered", "commercially_qualified", "probe_eligible", "probing",
          "probe_completed", "build_eligible", "probe_inconclusive", "probe_rejected")

VERDICTS = ("build", "kill", "extend")

# Capture-form contract shared by probe_page (renders these field names) and
# probe_readback (parses them back into qualified/commitment events). Changing
# a name here without the other side makes the qualified target unreachable.
FORM_FIELD_OPPORTUNITY_ID = "opportunity_id"
FORM_FIELD_EMAIL = "email"
FORM_FIELD_QUALIFICATION = "has_this_problem"        # required yes/no question
FORM_FIELD_QUALIFICATION_FREQUENCY = "qualification_frequency"
FORM_FIELD_COMMITMENT = "commitment"                 # optional checkbox, value "true"
FORM_FIELD_COMMITMENT_DETAIL = "commitment_detail"   # optional free text, never stored raw
PROBE_FORM_FIELDS = {
    "opportunity_id": FORM_FIELD_OPPORTUNITY_ID,
    "email": FORM_FIELD_EMAIL,
    "qualification": FORM_FIELD_QUALIFICATION,
    "qualification_frequency": FORM_FIELD_QUALIFICATION_FREQUENCY,
    "commitment": FORM_FIELD_COMMITMENT,
    "commitment_detail": FORM_FIELD_COMMITMENT_DETAIL,
}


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


def _parse_dt(value: Any) -> Optional[datetime]:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str) and value.strip():
        try:
            parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def decision_history(evidence: Dict[str, Any]) -> List[Dict[str, Any]]:
    raw = evidence.get("probe_decision_history")
    return [dict(d) for d in raw if isinstance(d, dict)] if isinstance(raw, list) else []


def _extend_decisions(evidence: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Every recorded extend (history + a not-yet-consumed current decision),
    deduped by request_id/at so re-evaluation never advances the window twice."""
    out: List[Dict[str, Any]] = []
    seen: set = set()
    candidates = decision_history(evidence)
    current = evidence.get("probe_decision")
    if isinstance(current, dict):
        candidates = candidates + [current]
    for decision in candidates:
        if decision.get("verdict") != "extend":
            continue
        key = (str(decision.get("request_id") or ""), str(decision.get("at") or ""))
        if key != ("", "") and key in seen:
            continue
        seen.add(key)
        out.append(decision)
    out.sort(key=lambda d: (_parse_dt(d.get("at")) or datetime.min.replace(tzinfo=timezone.utc)))
    return out


def _extend_baseline(evidence: Dict[str, Any],
                     decision: Dict[str, Any]) -> Dict[str, Any]:
    """Metrics snapshot at extend time: what the owner had already seen.

    New decisions store ``extend_baseline`` explicitly. Legacy extends (no
    stored baseline) derive it from events timestamped at/before the extend,
    so a pre-extend target_met still does not re-arm the verdict; visits have
    no event history, so a legacy baseline leaves them unknown (None) and the
    min-visits crossing check simply does not fire for that round.
    """
    stored = decision.get("extend_baseline")
    if isinstance(stored, dict):
        def _int_or_none(value: Any) -> Optional[int]:
            return value if isinstance(value, int) and not isinstance(value, bool) else None
        return {"qualified_signups": _int_or_none(stored.get("qualified_signups")) or 0,
                "purchase_commitments": _int_or_none(stored.get("purchase_commitments")) or 0,
                "visits": _int_or_none(stored.get("visits")),
                "baseline_recorded": True,
                "at": decision.get("at")}
    decided_at = _parse_dt(decision.get("at"))
    events: List[FunnelEvent] = []
    for event in _events(evidence):
        if event.is_simulated:
            continue
        event_at = _parse_dt(event.at)
        if decided_at is None or event_at is None or event_at <= decided_at:
            events.append(event)
    signups = [e for e in events if e.stage == FunnelStage.SIGNUP_OR_LEAD and not e.commitment]
    return {"qualified_signups": sum(1 for e in signups if e.qualified is True),
            "purchase_commitments": sum(1 for e in events if e.commitment),
            "visits": None,
            "baseline_recorded": False,
            "at": decision.get("at")}


def latest_extend_baseline(evidence: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Baseline of the most recent extend, or None when never extended."""
    extensions = _extend_decisions(evidence)
    return _extend_baseline(evidence, extensions[-1]) if extensions else None


def verdict_round(evidence: Dict[str, Any]) -> int:
    """1 for the first verdict request; +1 per recorded extend decision."""
    return 1 + len(_extend_decisions(evidence))


def probe_verdict_dedupe_key(opportunity_id: str, evidence: Dict[str, Any]) -> str:
    """Human-request dedupe key for the CURRENT verdict round.

    Round 1 keeps the legacy ``probe_verdict:<opp>`` key; after an extend the
    round suffix makes a fresh verdict request possible (the old request stays
    resolved in history instead of blocking re-asking forever).
    """
    round_no = verdict_round(evidence)
    base = f"probe_verdict:{opportunity_id}"
    return base if round_no <= 1 else f"{base}:r{round_no}"


def probe_build_blocked_dedupe_key(opportunity_id: str, evidence: Dict[str, Any]) -> str:
    """Human-request dedupe key for a build verdict blocked by an unmet target.

    Separate from the verdict key (that request is already resolved with the
    owner's ``build``); one blocked-build request per verdict round.
    """
    return f"probe_build_blocked:{opportunity_id}:r{verdict_round(evidence)}"


def probe_window(evidence: Dict[str, Any], *, window_days: int = 14,
                 now: Optional[datetime] = None) -> Dict[str, Any]:
    """Effective probe window, advanced once per recorded extend decision.

    Each extension moves the end to max(old_end + window, decision_at + window):
    extending early still adds a full window, extending late still grants a
    full collecting window from the decision. Pure/derived from stored
    decisions, so repeated evaluation is stable.
    """
    now = now or utc_now()
    page_raw = evidence.get("probe_page")
    page: Dict[Any, Any] = page_raw if isinstance(page_raw, dict) else {}
    started = _parse_dt(page.get("created_at"))
    ends = started + timedelta(days=window_days) if started else None
    extensions = _extend_decisions(evidence)
    for decision in extensions:
        if ends is None:
            break
        candidate = ends + timedelta(days=window_days)
        decided_at = _parse_dt(decision.get("at"))
        if decided_at is not None:
            candidate = max(candidate, decided_at + timedelta(days=window_days))
        ends = candidate
    return {
        "started_at": started.isoformat() if started else None,
        "ends_at": ends.isoformat() if ends else None,
        "window_days": window_days,
        "extensions": len(extensions),
        "verdict_round": 1 + len(extensions),
        "elapsed": bool(ends is not None and now >= ends),
    }


def record_probe_decision(evidence: Dict[str, Any], verdict: str, *, by: str = "owner",
                          at: Optional[datetime] = None, request_id: str = "",
                          source: str = "human_request_reply",
                          window_days: int = 14,
                          supersede_blocked_build: bool = False) -> Any:
    """Record an explicit owner build/kill/extend decision. Returns (evidence, info).

    - ``extend`` is consumed into ``probe_decision_history`` and the current
      decision is cleared: the window advances (see :func:`probe_window`) and
      a new verdict round opens, so build/kill can be recorded later. The
      extend stores an ``extend_baseline`` metrics snapshot so a target that
      was already met does not immediately re-arm the verdict (see
      :func:`evaluate_probe`).
    - ``build``/``kill`` become the current decision. A prior unconsumed
      ``extend`` is archived first. An existing terminal build/kill is never
      silently overwritten (``recorded=False``); the same request_id replayed
      is idempotent. The one exception is ``supersede_blocked_build``: the
      owner answering the explicit build-blocked request (build verdict, target
      not met) may replace that build with extend/kill; the superseded build
      is archived into history, never deleted. A ``kill`` is never superseded.
    - ``info`` carries verdict_round, the dedupe key for the next verdict
      request, the advanced window, and the recommended opportunity-status
      transition for the caller (boardroom) to apply.
    """
    verdict = str(verdict or "").strip().lower()
    now = at or utc_now()
    current_raw = evidence.get("probe_decision")
    current: Optional[Dict[Any, Any]] = (
        current_raw if isinstance(current_raw, dict) else None)
    history = decision_history(evidence)

    def info(recorded: bool, reason: str, ev: Dict[str, Any]) -> Dict[str, Any]:
        window = probe_window(ev, window_days=window_days, now=now)
        return {"recorded": recorded, "reason": reason, "verdict": verdict,
                "verdict_round": window["verdict_round"], "window": window,
                "dedupe_key_suffix": "" if window["verdict_round"] <= 1
                else f":r{window['verdict_round']}"}

    if verdict not in VERDICTS:
        return evidence, info(False, f"verdict must be one of {VERDICTS}", evidence)
    # Idempotent replay of the same human request.
    if request_id and any(str(d.get("request_id") or "") == request_id
                          for d in history + ([current] if current else [])):
        return evidence, info(False, "decision for this request already recorded", evidence)
    superseding = bool(supersede_blocked_build and current
                       and current.get("verdict") == "build" and verdict in ("extend", "kill"))
    if current and current.get("verdict") in ("build", "kill") and not superseding:
        return evidence, info(
            False, f"terminal {current['verdict']} decision already recorded; not overwritten",
            evidence)
    decision = {"verdict": verdict, "by": by, "at": now.isoformat(),
                "request_id": request_id, "source": source,
                "round": verdict_round(evidence)}
    if superseding and current is not None:
        history = history + [{**current, "superseded_by": verdict,
                              "superseded_at": now.isoformat()}]
    if current and current.get("verdict") == "extend":
        history = history + [current]  # archive a legacy unconsumed extend first
    if verdict == "extend":
        metrics = probe_metrics(evidence)
        decision["extend_baseline"] = {
            "qualified_signups": metrics["qualified_signups"],
            "purchase_commitments": metrics["purchase_commitments"],
            "visits": metrics["visits"],
        }
        ev = {**evidence, "probe_decision_history": history + [decision]}
        ev.pop("probe_decision", None)
        return ev, info(True, "extend recorded; window advanced and a new verdict "
                              "round opened", ev)
    ev = {**evidence, "probe_decision": decision, "probe_decision_history": history}
    return ev, info(True, f"{verdict} decision recorded", ev)


def deployment_verification(evidence: Dict[str, Any]) -> Dict[str, Any]:
    """HTTP verification record for the probe page ({} when it never ran).

    Honesty rule (Part 2): a written page file is only "deployed (unverified)".
    ``deployment_verified`` is True only after a successful read-only HTTP check,
    False after a failed/errored check, and None when verification never ran.
    An explicitly failed check means the page is NOT claimed live and cannot
    validate; never-ran keeps the pre-existing lifecycle semantics (existing
    probes are not retroactively invalidated) but is reported as unverified.
    """
    raw = evidence.get("probe_verification")
    return dict(raw) if isinstance(raw, dict) else {}


def probe_metrics(evidence: Dict[str, Any]) -> Dict[str, Any]:
    events = [e for e in _events(evidence) if not e.is_simulated]
    page_raw = evidence.get("probe_page")
    page: Dict[Any, Any] = page_raw if isinstance(page_raw, dict) else {}
    visits = page.get("visits")
    if isinstance(visits, bool) or not isinstance(visits, int):
        visits = None  # unknown != 0 (and True is not "1 visit")
    signups = [e for e in events if e.stage == FunnelStage.SIGNUP_OR_LEAD and not e.commitment]
    # legacy manual count: unqualified by definition (no per-signup record/qualification)
    manual_raw = page.get("waitlist_signups")
    manual = manual_raw if isinstance(manual_raw, int) and not isinstance(manual_raw, bool) else 0
    verification = deployment_verification(evidence)
    v_status = str(verification.get("status") or "")
    deployment_verified: Optional[bool] = (
        True if v_status == "verified" else False if v_status in ("failed", "error") else None)
    deployed_file = bool(page.get("path")) and page.get("status") == "live"
    return {
        # effective deployment for validation: an explicitly failed HTTP check
        # revokes the "live" claim; unverified (never checked) keeps old semantics
        "deployed": deployed_file and deployment_verified is not False,
        "deployed_file": deployed_file,
        "deployment_verified": deployment_verified,
        "verification_status": v_status or "never_ran",
        "visits": visits,
        "manual_waitlist_signups": manual,  # owner-entered, unqualified by definition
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
    """Pure lifecycle evaluation stored at evidence['probe_lifecycle'].

    ``validated`` (state ``build_eligible``) requires ALL of: deployed page,
    qualified/commitment target met, a recorded build decision, and measured
    visits > 0. The result also carries the commercial-required satisfaction
    and the recommended opportunity-status transition so gate/boardroom code
    reads the lifecycle instead of it being write-only.
    """
    now = now or utc_now()
    probe_raw = evidence.get("probe")
    probe: Dict[Any, Any] = probe_raw if isinstance(probe_raw, dict) else {}
    commercial_raw = evidence.get("commercial")
    commercial: Dict[Any, Any] = (
        commercial_raw if isinstance(commercial_raw, dict) else {})
    metrics = probe_metrics(evidence)
    decision = evidence.get("probe_decision") if isinstance(evidence.get("probe_decision"), dict) else None
    verdict = decision.get("verdict") if decision else None
    window = probe_window(evidence, window_days=window_days, now=now)
    window_elapsed = window["elapsed"]
    target_met = (metrics["qualified_signups"] >= waitlist_target
                  or metrics["purchase_commitments"] >= commitment_target)
    visits = metrics["visits"]
    visits_measured_positive = visits is not None and visits > 0
    enough_visits = visits is not None and visits >= min_visits_for_verdict \
        and (visits > 0 or min_visits_for_verdict <= 0)
    has_real_data = metrics["real_events"] > 0 or visits_measured_positive
    blockers: List[str] = []
    if not metrics["deployed"]:
        blockers.append("page_not_deployed")
    if not target_met:
        blockers.append("qualified_target_not_met")
    if verdict != "build":
        blockers.append("no_recorded_build_decision")
    if visits is None:
        blockers.append("visits_unknown")
    elif visits <= 0:
        blockers.append("visits_zero")
    # Round-2: extending a target_met probe must not immediately re-fire the
    # :rN verdict in the same sprint. During the extended window readiness
    # re-arms only on new qualified signups/commitments after the extend
    # (event time or count growth vs the extend baseline) or on crossing the
    # min-visits threshold after the extend; window elapse always re-arms.
    baseline = latest_extend_baseline(evidence)
    new_since_extend = False
    visits_crossed_after_extend = False
    if baseline is not None and not window_elapsed:
        extend_at = _parse_dt(baseline.get("at"))
        new_events = extend_at is not None and any(
            (e.qualified is True or e.commitment)
            and (_parse_dt(e.at) or extend_at) > extend_at
            for e in _events(evidence) if not e.is_simulated)
        counts_grew = (metrics["qualified_signups"] > baseline["qualified_signups"]
                       or metrics["purchase_commitments"] > baseline["purchase_commitments"])
        new_since_extend = bool(new_events or counts_grew)
        base_visits = baseline.get("visits")
        visits_crossed_after_extend = bool(
            visits is not None and visits >= min_visits_for_verdict
            and ((base_visits is not None and base_visits < min_visits_for_verdict)
                 or (base_visits is None and baseline.get("baseline_recorded"))))
    extend_suppresses_verdict = bool(
        baseline is not None and not window_elapsed
        and not new_since_extend and not visits_crossed_after_extend)
    # A recorded build that cannot validate for ANY reason (target not met,
    # visits unknown/zero, page not deployed) is blocked, never silently
    # stranded in decision_recorded.
    build_blocked = bool(probe.get("eligible") and verdict == "build"
                         and not (target_met and visits_measured_positive
                                  and metrics["deployed"]))

    if not probe.get("eligible"):
        state, reason = "discovered", "probe gate not passed"
        if commercial.get("active_search_established"):
            state, reason = "commercially_qualified", "commercial signal present, probe gate not passed"
    elif verdict == "kill":
        # An explicit owner kill is terminal even with no measured data / no
        # deployed page (abandoning a probe must not deadlock in probing).
        state = "probe_rejected"
        reason = ("recorded kill decision with real event data" if has_real_data
                  else "recorded kill decision (no measured event data)")
    elif not metrics["deployed"]:
        if metrics["deployed_file"] and metrics["deployment_verified"] is False:
            state, reason = ("probe_eligible",
                             "probe page file exists but HTTP verification failed; "
                             "not claimed live and cannot validate")
        else:
            state, reason = "probe_eligible", "eligible but no deployed probe page; cannot validate"
    elif verdict == "build" and target_met and visits_measured_positive:
        state, reason = ("build_eligible",
                         "qualified target met + measured visits + recorded build "
                         "decision (build gate still decides)")
    elif verdict == "build" and target_met:
        state = "probing"
        reason = ("qualified target met + recorded build decision, but visits are "
                  f"{'unknown' if visits is None else 'zero'}; validation refused "
                  "until measured visits > 0 are read back")
    elif verdict == "build":
        # Explicit blocked state, not a silent stall: the build cannot
        # validate until the qualified target is met; boardroom surfaces a
        # build-blocked human request (extend/kill/wait) for this readiness.
        if not has_real_data:
            state, reason = ("probing", "build decision recorded but qualified target not met "
                             "and no real event data; build blocked, completion refused")
        else:
            state, reason = ("probe_completed", "build decision recorded but qualified "
                             "target not met; build blocked, not build-eligible")
    elif target_met and extend_suppresses_verdict:
        state, reason = ("probing",
                         f"probe extended (round {window['verdict_round']}); qualified target "
                         "was already met at extend time, collecting until "
                         f"{window['ends_at']} or new qualified signups/commitments arrive")
    elif target_met:
        # Also the post-extend path: an extend is consumed (history), so a
        # target met (or newly grown) in the new window asks for a fresh verdict.
        state, reason = "probing", "qualified target met; awaiting recorded decision (never auto-validates)"
    elif window_elapsed and not enough_visits:
        state, reason = "probe_inconclusive", "window elapsed without enough measured visits; no-demand not proven"
    elif window_elapsed and enough_visits:
        state, reason = "probing", "window elapsed with measured visits below target; awaiting recorded decision"
    elif verdict == "extend" or window["extensions"]:
        state, reason = ("probing",
                         f"probe extended (round {window['verdict_round']}); collecting "
                         f"measured events until {window['ends_at']}")
    else:
        state, reason = "probing", "collecting measured events"
    if metrics["deployed"] and metrics["deployment_verified"] is None:
        reason += " (deployment HTTP-unverified: page file written, live check never ran)"
    # Verdict readiness is about needing a HUMAN decision; it never decides.
    # A kill (or a build that can validate) is recorded; a build whose target
    # is not met is blocked and needs a fresh owner call. An extend is NOT a
    # terminal decision: it opened a new round, so readiness re-arms when the
    # advanced window elapses, new qualified demand arrives after the extend,
    # or the min-visits threshold is crossed after it — never merely because
    # the target was already met when the owner chose to extend.
    if build_blocked:
        readiness = "build_blocked_needs_decision"
    elif verdict in ("build", "kill"):
        readiness = "decision_recorded"
    elif state == "probe_inconclusive":
        readiness = "inconclusive_needs_decision"
    elif state == "probing" and ((target_met and not extend_suppresses_verdict)
                                 or (window_elapsed and enough_visits)):
        readiness = "verdict_ready"
    else:
        readiness = "not_ready"
    validated = state == "build_eligible"
    transition = _status_transition(state, verdict=verdict, validated=validated)
    return {"state": state, "reason": reason, "metrics": metrics,
            "waitlist_target": waitlist_target, "commitment_target": commitment_target,
            "target_met": target_met, "window_elapsed": window_elapsed,
            "window": window, "verdict_round": window["verdict_round"],
            "extensions": window["extensions"],
            "enough_visits_for_verdict": enough_visits,
            "verdict_readiness": readiness,
            "extend_baseline": baseline,
            "new_since_extend": new_since_extend,
            "visits_crossed_after_extend": visits_crossed_after_extend,
            "verdict_rearm_suppressed_by_extend": bool(
                extend_suppresses_verdict and target_met),
            "build_blocked": build_blocked,
            "decision": decision,
            "decision_history": decision_history(evidence),
            "evaluated_at": now.isoformat(),
            "validated": validated,
            "validation_blockers": [] if validated else blockers,
            # A validated probe is measured commercial demand: it satisfies a
            # commercial-required build gate even without active-search quotes.
            "commercial_satisfied": validated,
            "satisfies_commercial_required": validated,
            **transition}


def _status_transition(state: str, *, verdict: Optional[str],
                       validated: bool) -> Dict[str, Any]:
    """Recommended opportunity-status transition for a lifecycle state.

    ``recommended_opportunity_status`` is always a value in the CURRENT
    OpportunityRecord status literal (postponed/probing/launched/expired), so
    boardroom can apply it today; ``desired_opportunity_status`` is the
    lifecycle-named status to use if/when that literal is expanded.
    ``None`` means: leave opp.status unchanged.
    """
    if state == "probe_rejected":
        return {"recommended_opportunity_status": "expired",
                "desired_opportunity_status": "rejected",
                "status_transition_reason": "kill decision: stop probing/re-researching"}
    if validated:
        return {"recommended_opportunity_status": "postponed",
                "desired_opportunity_status": "build_eligible",
                "status_transition_reason": "validated probe: leave the probing stage "
                                            "and re-enter the build-gate pool"}
    if state in ("probing", "probe_inconclusive", "probe_completed"):
        return {"recommended_opportunity_status": "probing",
                "desired_opportunity_status": "probing",
                "status_transition_reason": "probe still collecting / awaiting verdict"}
    return {"recommended_opportunity_status": None,
            "desired_opportunity_status": None,
            "status_transition_reason": "no probe-driven status change"}


def probe_commercial_satisfaction(evidence: Dict[str, Any], *, waitlist_target: int = 5,
                                  commitment_target: int = 1,
                                  min_visits_for_verdict: int = 50,
                                  window_days: int = 14,
                                  now: Optional[datetime] = None) -> Dict[str, Any]:
    """Does this probe satisfy a commercial-required build gate?

    True only for a validated probe (target met + measured visits > 0 +
    recorded build decision + deployed page). Target-met-awaiting-decision,
    unqualified/manual signups, and unknown/zero visits never satisfy it.
    Gate integration: pass ``satisfies_commercial_required`` into the demand
    gate so ``commercial_required and not active_search and not probe`` blocks.
    """
    lifecycle = evaluate_probe(
        evidence, waitlist_target=waitlist_target, commitment_target=commitment_target,
        min_visits_for_verdict=min_visits_for_verdict, window_days=window_days, now=now)
    metrics = lifecycle["metrics"]
    level = None
    if lifecycle["validated"]:
        level = ("purchase_commitment"
                 if metrics["purchase_commitments"] >= commitment_target
                 else "active_search")
    return {
        "satisfies_commercial_required": lifecycle["validated"],
        "commercial_satisfied": lifecycle["validated"],
        "validated": lifecycle["validated"],
        "state": lifecycle["state"],
        "commercial_level": level,
        "target_met": lifecycle["target_met"],
        "visits": metrics["visits"],
        "qualified_signups": metrics["qualified_signups"],
        "purchase_commitments": metrics["purchase_commitments"],
        "validation_blockers": lifecycle["validation_blockers"],
        "reason": lifecycle["reason"],
    }


def recommended_status_transition(evidence: Dict[str, Any], *,
                                  current_status: str = "",
                                  waitlist_target: int = 5,
                                  commitment_target: int = 1,
                                  min_visits_for_verdict: int = 50,
                                  window_days: int = 14,
                                  now: Optional[datetime] = None) -> Dict[str, Any]:
    """Status transition boardroom should apply after evaluating a probe.

    kill -> expired (desired: rejected); validated build -> postponed
    (desired: build_eligible); extend/collecting -> probing. ``apply`` is
    False when the recommendation equals ``current_status`` (no noisy upsert).
    """
    lifecycle = evaluate_probe(
        evidence, waitlist_target=waitlist_target, commitment_target=commitment_target,
        min_visits_for_verdict=min_visits_for_verdict, window_days=window_days, now=now)
    recommended = lifecycle["recommended_opportunity_status"]
    return {
        "state": lifecycle["state"],
        "validated": lifecycle["validated"],
        "current_status": current_status,
        "recommended_opportunity_status": recommended,
        "desired_opportunity_status": lifecycle["desired_opportunity_status"],
        "apply": bool(recommended) and recommended != current_status,
        "reason": lifecycle["status_transition_reason"],
        "verdict_round": lifecycle["verdict_round"],
        "verdict_readiness": lifecycle["verdict_readiness"],
    }


def probe_summary(evidence: Dict[str, Any], *, opportunity_id: str = "", title: str = "",
                  opportunity_status: str = "", waitlist_target: int = 5,
                  commitment_target: int = 1, min_visits_for_verdict: int = 50,
                  window_days: int = 14, now: Optional[datetime] = None) -> Dict[str, Any]:
    """Structured probe summary for the Boardroom, dashboard and human review.

    Stored at evidence['probe_summary'] each sprint and exported (allowlisted)
    in docs/data/dashboard.json. Unknown visits stay None; an unverified
    deployment is labelled as such, never claimed live.
    """
    now = now or utc_now()
    lifecycle = evaluate_probe(
        evidence, waitlist_target=waitlist_target, commitment_target=commitment_target,
        min_visits_for_verdict=min_visits_for_verdict, window_days=window_days, now=now)
    metrics = lifecycle["metrics"]
    page_raw = evidence.get("probe_page")
    page: Dict[Any, Any] = page_raw if isinstance(page_raw, dict) else {}
    verification = deployment_verification(evidence)
    readback_raw = evidence.get("probe_readback")
    readback: Dict[Any, Any] = readback_raw if isinstance(readback_raw, dict) else {}
    window = lifecycle["window"]  # extension-aware, not just created_at + window_days
    return {
        "opportunity_id": opportunity_id,
        "title": title,
        "opportunity_status": opportunity_status,
        "state": lifecycle["state"],
        "reason": lifecycle["reason"],
        "page_url": str(page.get("url") or ""),
        "page_slug": str(page.get("slug") or ""),
        "deployed_file": metrics["deployed_file"],
        "deployment_verified": metrics["deployment_verified"],
        "verification_status": metrics["verification_status"],
        "verification_checked_at": verification.get("checked_at"),
        "visits": metrics["visits"],
        "qualified_visits": metrics["qualified_visits"],
        "cta_clicks": metrics["cta_clicks"],
        "qualified_signups": metrics["qualified_signups"],
        "unqualified_signups": metrics["unqualified_signups"],
        "purchase_commitments": metrics["purchase_commitments"],
        "real_events": metrics["real_events"],
        "waitlist_target": waitlist_target,
        "commitment_target": commitment_target,
        "manual_waitlist_signups": metrics["manual_waitlist_signups"],
        "target_met": lifecycle["target_met"],
        "window": {"started_at": window["started_at"], "ends_at": window["ends_at"],
                   "window_days": window_days, "elapsed": lifecycle["window_elapsed"],
                   "extensions": window["extensions"]},
        "verdict_round": lifecycle["verdict_round"],
        "verdict_dedupe_key": (probe_verdict_dedupe_key(opportunity_id, evidence)
                               if opportunity_id else ""),
        "min_visits_for_verdict": min_visits_for_verdict,
        "verdict_readiness": lifecycle["verdict_readiness"],
        "extend_baseline": lifecycle["extend_baseline"],
        "new_since_extend": lifecycle["new_since_extend"],
        "verdict_rearm_suppressed_by_extend": lifecycle["verdict_rearm_suppressed_by_extend"],
        "build_blocked": lifecycle["build_blocked"],
        "build_blocked_dedupe_key": (probe_build_blocked_dedupe_key(opportunity_id, evidence)
                                     if opportunity_id else ""),
        "decision": lifecycle["decision"],
        "validated": lifecycle["validated"],
        "validation_blockers": lifecycle["validation_blockers"],
        "commercial_satisfied": lifecycle["commercial_satisfied"],
        "satisfies_commercial_required": lifecycle["satisfies_commercial_required"],
        "recommended_opportunity_status": lifecycle["recommended_opportunity_status"],
        "desired_opportunity_status": lifecycle["desired_opportunity_status"],
        "readback_status": str(readback.get("status") or "never_ran"),
        "readback_provider": str(readback.get("provider") or ""),
        "readback_at": readback.get("fetched_at") or readback.get("attempted_at"),
        "generated_at": now.isoformat(),
    }
