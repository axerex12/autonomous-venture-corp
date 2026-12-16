"""Round-2 coordinator integration: build-blocked visits, review cache, exports."""
from __future__ import annotations

from datetime import datetime, timezone

from avc.contracts import FunnelEvent, FunnelStage
from avc.probe_lifecycle import evaluate_probe, record_probe_decision, record_probe_event

NOW = datetime(2026, 12, 16, tzinfo=timezone.utc)


def _ev(visits=None):
    ev = {"probe": {"eligible": True},
          "probe_page": {"status": "live", "path": "docs/probes/x/index.html",
                         "url": "https://owner.github.io/r/probes/x/",
                         "created_at": NOW.isoformat(), "waitlist_target": 5,
                         "visits": visits}}
    for i in range(5):
        ev = record_probe_event(ev, FunnelEvent(
            stage=FunnelStage.SIGNUP_OR_LEAD, visitor_hash=f"s{i}",
            qualified=True, at=NOW))
    ev, _ = record_probe_decision(ev, "build", at=NOW)
    return ev


def test_build_target_met_visits_unknown_is_blocked_not_stranded():
    life = evaluate_probe(_ev(visits=None), now=NOW)
    assert life["target_met"] is True and life["validated"] is False
    assert life["build_blocked"] is True
    assert life["verdict_readiness"] == "build_blocked_needs_decision"
    assert "visits_unknown" in life["validation_blockers"]


def test_build_target_met_visits_positive_validates_not_blocked():
    life = evaluate_probe(_ev(visits=80), now=NOW)
    assert life["validated"] is True and life["build_blocked"] is False


def test_intelligence_exports_gate_outcome_helpers():
    from avc.intelligence import apply_gate_outcome, signal_identity
    assert callable(apply_gate_outcome) and callable(signal_identity)


def test_review_gated_spec_reuses_cached_approved_review():
    from avc.agents import ProductSpec
    from avc.models import VentureRecord, VentureType
    from avc.ventures.base import review_gated_spec

    venture = VentureRecord(venture_id="ven_x", title="T",
                            venture_type=VentureType.DIGITAL_PRODUCT, thesis="th")
    spec = ProductSpec(product_name="Exporter", tagline="CSV in minutes",
                       target_audience="bookkeepers", features=["export csv"],
                       acceptance_criteria=["CSV downloads"],
                       promised_capabilities=["export csv"])

    class CountingReviewer:
        calls = 0

        def review_spec(self, spec, promised, thesis):
            from avc.agents import SpecReviewNote
            type(self).calls += 1
            return SpecReviewNote(approved=True)

    class Builder:
        llm = object()

    review_gated_spec(venture, spec, Builder(), ["export csv"],
                      qa_critic=CountingReviewer())
    review_gated_spec(venture, spec, Builder(), ["export csv"],
                      qa_critic=CountingReviewer())
    assert CountingReviewer.calls == 1  # unchanged spec: cached, no re-review
    assert venture.metadata.get("spec_review_fingerprint")
