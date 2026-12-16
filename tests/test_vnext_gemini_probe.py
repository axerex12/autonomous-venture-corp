"""Gemini blockers 6-7: probe lifecycle/read-back/page regressions.

All HTTP is httpx.MockTransport; no live calls or side effects.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import httpx

from avc.contracts import FunnelEvent, FunnelStage
from avc.models import OpportunityRecord, VentureType
from avc.probe_lifecycle import (
    evaluate_probe,
    probe_commercial_satisfaction,
    probe_metrics,
    probe_summary,
    probe_verdict_dedupe_key,
    probe_window,
    record_probe_decision,
    record_probe_event,
    recommended_status_transition,
)
from avc.probe_page import ensure_probe_pages, render_probe_page_html
from avc.probe_readback import apply_readback_aggregate, run_probe_readback, verify_probe_page

NOW = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)
ENDPOINT = "https://formspree.io/f/test123"


def _evidence(**over):
    ev = {"probe": {"eligible": True},
          "probe_page": {"status": "live", "path": "docs/probes/x-123/index.html",
                         "slug": "x-123", "url": "https://owner.github.io/repo/probes/x-123/",
                         "created_at": NOW.isoformat(), "waitlist_target": 5}}
    ev.update(over)
    return ev


def _qualified(ev, n=5):
    for i in range(n):
        ev = record_probe_event(ev, FunnelEvent(
            opportunity_id="opp_1", stage=FunnelStage.SIGNUP_OR_LEAD,
            visitor_hash=f"q{i}", qualified=True, source="form"))
    return ev


def _opp(**evidence):
    base = {"verified": {"pain_quotes": [{
        "source_id": "hn-1", "sentence_id": "hn-1#s1",
        "quote": "I spend hours matching invoices by hand.",
        "author": "user-1", "url": "https://news.ycombinator.com/item?id=1",
        "synthetic": False}], "competitors": []},
        "probe": {"eligible": True, "waitlist_target": 5}}
    base.update(evidence)
    return OpportunityRecord(
        opportunity_id="opp_abcd1234", title="Invoice Bank-Line Matcher",
        venture_type=VentureType.DIGITAL_PRODUCT, thesis="A matcher.",
        status="probing", evidence=base)


# --- blocker 6: lifecycle -----------------------------------------------------

def test_validated_requires_measured_positive_visits():
    ev = _qualified(_evidence(probe_decision={"verdict": "build", "by": "owner"}))
    result = evaluate_probe(ev, now=NOW)  # visits unknown
    assert result["state"] == "probing" and not result["validated"]
    assert "visits_unknown" in result["validation_blockers"]
    assert not result["satisfies_commercial_required"]

    ev["probe_page"]["visits"] = 0  # measured zero is not validation either
    result = evaluate_probe(ev, now=NOW)
    assert result["state"] == "probing" and not result["validated"]
    assert "visits_zero" in result["validation_blockers"]

    ev["probe_page"]["visits"] = 80  # same recorded build decision now validates
    result = evaluate_probe(ev, now=NOW)
    assert result["state"] == "build_eligible" and result["validated"]
    assert result["satisfies_commercial_required"] and result["validation_blockers"] == []
    satisfaction = probe_commercial_satisfaction(ev, now=NOW)
    assert satisfaction["satisfies_commercial_required"]
    assert satisfaction["commercial_level"] == "active_search"
    transition = recommended_status_transition(ev, current_status="probing", now=NOW)
    assert transition["apply"] and transition["recommended_opportunity_status"] == "postponed"
    assert transition["desired_opportunity_status"] == "build_eligible"
    summary = probe_summary(ev, opportunity_id="opp_1", opportunity_status="probing", now=NOW)
    assert summary["validated"] and summary["satisfies_commercial_required"]
    assert summary["desired_opportunity_status"] == "build_eligible"


def test_commitment_target_satisfies_commercial_as_purchase_commitment():
    ev = _evidence(probe_decision={"verdict": "build", "by": "owner"})
    ev["probe_page"]["visits"] = 12
    ev = record_probe_event(ev, FunnelEvent(
        opportunity_id="opp_1", stage=FunnelStage.SIGNUP_OR_LEAD, visitor_hash="c1",
        qualified=True, commitment=True, source="form"))
    satisfaction = probe_commercial_satisfaction(ev, now=NOW)
    assert satisfaction["satisfies_commercial_required"]
    assert satisfaction["commercial_level"] == "purchase_commitment"


def test_extend_advances_window_and_reopens_verdict_round():
    ev = _evidence()
    ev["probe_page"]["visits"] = 80
    assert probe_verdict_dedupe_key("opp_1", ev) == "probe_verdict:opp_1"
    # Window elapses with visits below target -> verdict ready.
    later = NOW + timedelta(days=15)
    assert evaluate_probe(ev, now=later)["verdict_readiness"] == "verdict_ready"
    ev, info = record_probe_decision(ev, "extend", at=later, request_id="req-1")
    assert info["recorded"] and info["verdict_round"] == 2
    assert "probe_decision" not in ev  # consumed, not a permanent blocker
    assert ev["probe_decision_history"][0]["verdict"] == "extend"
    window = probe_window(ev, now=later)
    assert window["ends_at"] == (later + timedelta(days=14)).isoformat()
    result = evaluate_probe(ev, now=later + timedelta(days=1))
    assert result["state"] == "probing" and result["verdict_readiness"] == "not_ready"
    assert probe_verdict_dedupe_key("opp_1", ev) == "probe_verdict:opp_1:r2"
    # Replaying the same request does not extend twice.
    ev2, info2 = record_probe_decision(ev, "extend", at=later, request_id="req-1")
    assert not info2["recorded"] and probe_window(ev2, now=later)["extensions"] == 1
    # New window elapses -> owner is asked again (no deadlock), then can kill.
    again = later + timedelta(days=15)
    assert evaluate_probe(ev, now=again)["verdict_readiness"] == "verdict_ready"
    ev, info = record_probe_decision(ev, "kill", at=again, request_id="req-2")
    assert info["recorded"]
    result = evaluate_probe(ev, now=again)
    assert result["state"] == "probe_rejected"
    transition = recommended_status_transition(ev, current_status="probing", now=again)
    assert transition["recommended_opportunity_status"] == "expired"
    assert transition["desired_opportunity_status"] == "rejected" and transition["apply"]
    # Terminal decisions are never silently overwritten.
    _, info = record_probe_decision(ev, "build", at=again, request_id="req-3")
    assert not info["recorded"]


def test_legacy_unconsumed_extend_rearms_readiness():
    ev = _evidence(probe_decision={"verdict": "extend", "by": "owner",
                                   "at": (NOW + timedelta(days=14)).isoformat()})
    ev["probe_page"]["visits"] = 80
    result = evaluate_probe(ev, now=NOW + timedelta(days=20))
    assert result["state"] == "probing" and result["verdict_readiness"] == "not_ready"
    result = evaluate_probe(ev, now=NOW + timedelta(days=29))
    assert result["verdict_readiness"] == "verdict_ready"  # re-ask possible
    assert result["verdict_round"] == 2


def test_kill_without_any_data_is_terminal():
    ev = _evidence(probe_decision={"verdict": "kill", "by": "owner"})
    result = evaluate_probe(ev, now=NOW)
    assert result["state"] == "probe_rejected"
    assert result["recommended_opportunity_status"] == "expired"


# --- blocker 7: read-back -----------------------------------------------------

def _settings(**kw):
    base = dict(probe_readback_enabled=True, probe_readback_provider="",
                probe_readback_endpoint="", probe_readback_form_id="",
                probe_readback_token_env="AVC_PROBE_READBACK_TOKEN",
                goatcounter_code="", goatcounter_verified=False)
    base.update(kw)
    return SimpleNamespace(**base)


def test_generic_json_qualified_signups_survive_growth():
    settings = _settings(probe_readback_provider="generic_json",
                         probe_readback_endpoint="https://agg.example/probe/{opportunity_id}")
    payloads = [{"signups": 5, "qualified_signups": 0, "visits": 60},
                {"signups": 7, "qualified_signups": 2, "visits": 90},
                {"signups": 9, "qualified_signups": 5, "visits": 120}]
    transport = httpx.MockTransport(
        lambda r: httpx.Response(200, json=payloads.pop(0)))
    ev = _evidence()
    # (5, 5) last: provider unqualified shrank 5->4 (reclassification); recorded
    # events are never deleted, but the qualified count is exact.
    for expected in ((0, 5), (2, 5), (5, 5)):
        ev, _ = run_probe_readback(
            ev, settings=settings, opportunity_id="opp_1", transport=transport,
            environ={"AVC_PROBE_READBACK_TOKEN": "tok"}, now=NOW)
        metrics = probe_metrics(ev)
        assert (metrics["qualified_signups"], metrics["unqualified_signups"]) == expected
    assert evaluate_probe(ev, now=NOW)["target_met"]


def test_generic_json_legacy_index_events_not_double_counted():
    # Pre-fix stored form: qualified slots first under signup:<i> identities.
    import hashlib
    ev = _evidence()
    for i in range(7):
        digest = hashlib.sha256(f"generic_json:opp_1:signup:{i}".encode()).hexdigest()[:32]
        ev = record_probe_event(ev, FunnelEvent(
            event_id=f"rb-{digest}", opportunity_id="opp_1",
            stage=FunnelStage.SIGNUP_OR_LEAD, visitor_hash=digest,
            qualified=i < 2, source="readback:generic_json"))
    count = len(ev["probe_events"])
    ev, summary = apply_readback_aggregate(
        ev, {"signups": 7, "qualified_signups": 2, "visits": 90},
        opportunity_id="opp_1", provider="generic_json", now=NOW)
    metrics = probe_metrics(ev)
    assert (metrics["qualified_signups"], metrics["unqualified_signups"]) == (2, 5)
    # only the visits marker is new; signups are recognised, not duplicated
    assert summary["events_added"] == 1 and len(ev["probe_events"]) == count + 1


def test_zero_visits_emits_no_page_view_event():
    ev, summary = apply_readback_aggregate(
        _evidence(), {"signups": 0, "qualified_signups": 0, "visits": 0},
        opportunity_id="opp_1", provider="generic_json", now=NOW)
    metrics = probe_metrics(ev)
    assert metrics["visits"] == 0 and metrics["real_events"] == 0
    assert summary["events_added"] == 0
    assert not evaluate_probe(ev, now=NOW)["validated"]


def test_formspree_page_fields_qualify_and_commit():
    settings = _settings(probe_readback_provider="formspree",
                         probe_readback_form_id="form1",
                         probe_readback_token_env="FORMSPREE_API_KEY")
    payload = {"submissions": [
        {"id": "s1", "data": {"email": "a@example.com", "opportunity_id": "opp_1",
                              "has_this_problem": "yes",
                              "qualification_frequency": "weekly"}},
        {"id": "s2", "data": {"email": "b@example.com", "opportunity_id": "opp_1",
                              "has_this_problem": "no"}},
        {"id": "s3", "data": {"email": "c@example.com", "opportunity_id": "opp_1",
                              "has_this_problem": "yes", "commitment": "true"}},
        {"id": "s4", "data": {"email": "d@example.com", "opportunity_id": "opp_1"}},
    ]}
    ev, _ = run_probe_readback(
        _evidence(), settings=settings, opportunity_id="opp_1",
        transport=httpx.MockTransport(lambda r: httpx.Response(200, json=payload)),
        environ={"FORMSPREE_API_KEY": "k"}, now=NOW)
    metrics = probe_metrics(ev)
    assert (metrics["qualified_signups"], metrics["unqualified_signups"],
            metrics["purchase_commitments"]) == (1, 2, 1)
    assert ev["probe_readback"]["qualified_signups"] == 1
    assert "example.com" not in json.dumps(ev)
    # Later qualification upgrade for the same submission is not lost.
    payload["submissions"][3]["data"]["has_this_problem"] = "yes"
    ev, _ = run_probe_readback(
        ev, settings=settings, opportunity_id="opp_1",
        transport=httpx.MockTransport(lambda r: httpx.Response(200, json=payload)),
        environ={"FORMSPREE_API_KEY": "k"}, now=NOW)
    assert probe_metrics(ev)["qualified_signups"] == 2
    assert ev["probe_readback"]["events_updated"] == 1


def test_separate_signup_and_visit_providers_combine():
    settings = _settings(
        probe_readback_signups_provider="formspree",
        probe_readback_signups_form_id="form1",
        probe_readback_signups_token_env="FORMSPREE_API_KEY",
        probe_readback_visits_provider="goatcounter",
        probe_readback_visits_token_env="GOATCOUNTER_API_TOKEN",
        goatcounter_code="mysite", goatcounter_verified=True)

    def handler(request):
        if request.url.host == "mysite.goatcounter.com":
            assert request.headers["authorization"] == "Bearer " + "gc-key"
            return httpx.Response(200, json={"hits": [
                {"path": "/probes/x-123/", "count": 90, "path_id": 1},
                {"path": "probe-qualified-x-123", "count": 40, "path_id": 2},
                {"path": "probe-cta-x-123", "count": 6, "path_id": 3}], "more": False})
        assert request.headers["authorization"] == "Bearer " + "fs-key"
        return httpx.Response(200, json={"submissions": [
            {"id": f"s{i}", "data": {"email": f"u{i}@example.com",
                                     "opportunity_id": "opp_1",
                                     "has_this_problem": "yes"}}
            for i in range(5)]})

    ev, note = run_probe_readback(
        _evidence(), settings=settings, opportunity_id="opp_1",
        transport=httpx.MockTransport(handler),
        environ={"FORMSPREE_API_KEY": "fs-key", "GOATCOUNTER_API_TOKEN": "gc-key"},
        now=NOW)
    metrics = probe_metrics(ev)
    assert metrics["qualified_signups"] == 5 and metrics["visits"] == 90, (metrics, ev["probe_readback"], note)
    assert metrics["qualified_visits"] == 40 and metrics["cta_clicks"] == 6
    assert ev["probe_readback"]["provider"] == "formspree+goatcounter"
    assert ev["probe_readback"]["role_status"] == {"signups": "ok", "visits": "ok"}
    assert "fs-key" not in json.dumps(ev) and "gc-key" not in json.dumps(ev)
    # Identical re-read is a no-op (no noisy upsert / note).
    ev2, note2 = run_probe_readback(
        ev, settings=settings, opportunity_id="opp_1",
        transport=httpx.MockTransport(handler),
        environ={"FORMSPREE_API_KEY": "fs-key", "GOATCOUNTER_API_TOKEN": "gc-key"},
        now=NOW + timedelta(hours=2))
    assert note2 == "" and ev2["probe_readback"]["events_added"] == 0
    assert ev2["probe_readback"]["fetched_at"] == ev["probe_readback"]["fetched_at"]
    assert len(ev2["probe_events"]) == len(ev["probe_events"])
    ev3, note3 = run_probe_readback(
        ev2, settings=settings, opportunity_id="opp_1",
        transport=httpx.MockTransport(handler),
        environ={"FORMSPREE_API_KEY": "fs-key", "GOATCOUNTER_API_TOKEN": "gc-key"},
        now=NOW + timedelta(hours=4))
    assert note3 == "" and ev3["probe_readback"] == ev2["probe_readback"]


def test_one_provider_failure_keeps_other_role_and_hides_token():
    settings = _settings(
        probe_readback_signups_provider="generic_json",
        probe_readback_signups_endpoint="https://agg.example/x?token=sekrit-token",
        probe_readback_visits_provider="goatcounter",
        probe_readback_visits_token_env="GOATCOUNTER_API_TOKEN",
        goatcounter_code="mysite", goatcounter_verified=True)

    def handler(request):
        if request.url.host == "mysite.goatcounter.com":
            return httpx.Response(200, json={"hits": [
                {"path": "/probes/x-123/", "count": 33, "path_id": 1}], "more": False})
        return httpx.Response(503, text="down sekrit-token")

    ev, note = run_probe_readback(
        _evidence(), settings=settings, opportunity_id="opp_1",
        transport=httpx.MockTransport(handler),
        environ={"AVC_PROBE_READBACK_TOKEN": "sekrit-token",
                 "GOATCOUNTER_API_TOKEN": "gc"},
        now=NOW)
    assert ev["probe_readback"]["status"] == "partial_error"
    assert probe_metrics(ev)["visits"] == 33  # visits role still applied
    assert "sekrit-token" not in json.dumps(ev) and "sekrit-token" not in note


# --- blocker 7: probe page ----------------------------------------------------

def test_probe_page_qualification_commitment_and_goatcounter_gating():
    opp = _opp()
    html_text = render_probe_page_html(
        opp, email_capture_endpoint=ENDPOINT, waitlist_target=5)
    assert 'name="has_this_problem" value="yes" required' in html_text
    assert 'name="has_this_problem" value="no" required' in html_text
    assert 'name="qualification_frequency"' in html_text
    assert 'type="checkbox" name="commitment" value="true"' in html_text
    assert "goatcounter" not in html_text  # no code configured -> no script/events

    html_text = render_probe_page_html(
        opp, email_capture_endpoint=ENDPOINT, waitlist_target=5,
        goatcounter_code="mysite")
    assert 'data-goatcounter="https://mysite.goatcounter.com/count"' in html_text
    assert 'data-goatcounter-click="probe-qualified-' in html_text
    assert 'data-goatcounter-click="probe-cta-' in html_text
    # Invalid codes never reach the page.
    html_text = render_probe_page_html(
        opp, email_capture_endpoint=ENDPOINT, waitlist_target=5,
        goatcounter_code='bad"><script>alert(1)</script>')
    assert "goatcounter.com/count" not in html_text and "alert(1)" not in html_text


def test_manual_count_never_sets_qualified_target_flag(tmp_path):
    opp = _opp()
    ensure_probe_pages([opp], enabled=True, docs_dir=tmp_path / "docs",
                       email_capture_endpoint=ENDPOINT,
                       github_repo_slug="axerex12/autonomous-venture-corp")
    opp.evidence["probe_page"]["waitlist_signups"] = 9
    opp.evidence["probe_page"]["waitlist_target_reached"] = True  # legacy contradiction
    changes = ensure_probe_pages(
        [opp], enabled=True, docs_dir=tmp_path / "docs",
        email_capture_endpoint=ENDPOINT,
        github_repo_slug="axerex12/autonomous-venture-corp",
        goatcounter_code="mysite")
    record = opp.evidence["probe_page"]
    assert record["manual_waitlist_target_reached"] is True
    assert record["waitlist_target_reached"] is False  # manual = unqualified
    assert changes and "unqualified" in changes[0][1]
    page = tmp_path / "docs" / "probes" / record["slug"] / "index.html"
    assert "mysite.goatcounter.com/count" in page.read_text(encoding="utf-8")
    # Second pass: nothing changes (no noisy upsert).
    assert ensure_probe_pages(
        [opp], enabled=True, docs_dir=tmp_path / "docs",
        email_capture_endpoint=ENDPOINT,
        github_repo_slug="axerex12/autonomous-venture-corp",
        goatcounter_code="mysite") == []


# --- non-blocking: fresh-page verification timing ------------------------------

PAGE_HTML = ('<html><head><title>Invoice Bank-Line Matcher — waitlist</title></head>'
             '<body><form action="https://formspree.io/f/x" method="post">'
             '<input type="email" name="email"></form></body></html>')


def test_fresh_page_404_is_pending_not_failed():
    ev, _ = verify_probe_page(
        _evidence(), title="Invoice Bank-Line Matcher",
        transport=httpx.MockTransport(lambda r: httpx.Response(404, text="nope")),
        now=NOW + timedelta(minutes=5))
    assert ev["probe_verification"]["status"] == "pending_deployment"
    assert probe_metrics(ev)["deployment_verified"] is None  # unknown, not revoked
    # After the grace window the same 404 is a real failure.
    ev, _ = verify_probe_page(
        ev, title="Invoice Bank-Line Matcher",
        transport=httpx.MockTransport(lambda r: httpx.Response(404, text="nope")),
        now=NOW + timedelta(hours=3))
    assert ev["probe_verification"]["status"] == "failed"
    assert probe_metrics(ev)["deployment_verified"] is False
    # Identical repeat preserves the prior record.
    ev2, note = verify_probe_page(
        ev, title="Invoice Bank-Line Matcher",
        transport=httpx.MockTransport(lambda r: httpx.Response(404, text="nope")),
        now=NOW + timedelta(hours=4))
    assert note == "" and ev2["probe_verification"] == ev["probe_verification"]
