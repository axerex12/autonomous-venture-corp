"""Tests for independent, non-self-graded per-role agent performance scorecards."""

from __future__ import annotations

from avc.intelligence.agent_metrics import QAGroundTruthCase, compute_agent_scorecards
from avc.intelligence.outcomes import VentureOutcomeRecord
from avc.models import (
    LedgerEntry,
    LedgerEntryType,
    QAReviewResult,
    SprintMeeting,
    SprintMetrics,
    VentureRecord,
    VentureType,
)


def test_agent_scorecards_exclude_simulated_and_compute_qa_confusion_matrix() -> None:
    sprints = [
        SprintMeeting(
            sprint_id="spr_1",
            outcome_summary="Launched live product",
            repair_passes=1,
            qa_result=QAReviewResult(approved=True, score=90, feedback="Good"),
            metrics=SprintMetrics(
                research_status="ok",
                research_quality_score=0.8,
                opportunities_discovered=4,
                opportunities_qualified=2,
                qa_passes=1,
                qa_failures=0,
            ),
        ),
        SprintMeeting(
            sprint_id="spr_2",
            outcome_summary="QA rejected build",
            repair_passes=2,
            qa_result=QAReviewResult(approved=False, score=45, feedback="Broken"),
            metrics=SprintMetrics(
                research_status="ok",
                research_quality_score=0.6,
                opportunities_discovered=2,
                opportunities_qualified=0,
                qa_passes=0,
                qa_failures=1,
            ),
        ),
    ]
    ventures = [
        VentureRecord(
            venture_id="v1",
            venture_type=VentureType.DIGITAL_PRODUCT,
            title="V1",
            thesis="T1",
            metadata={
                "demand_evidence": {
                    "verified": {"pain_quotes": [{"source_id": "a"}, {"source_id": "b"}]},
                    "unverified": {"pain_quotes": [{"source_id": "c"}]},
                }
            },
        )
    ]
    outcomes = [
        VentureOutcomeRecord(
            venture_id="v_sim",
            title="Fake",
            venture_type="digital_product",
            is_simulated=True,
            published_live=False,
            visits=10,
            sales_count=5,
            revenue_cents=99999,
        ),
        VentureOutcomeRecord(
            venture_id="v1",
            title="V1",
            venture_type="digital_product",
            is_simulated=False,
            published_live=True,
            visits=100,
            sales_count=5,
            revenue_cents=10000,
            expenses_cents=2500,
        ),
    ]
    ledger = [
        LedgerEntry(
            entry_id="l_sim",
            entry_type=LedgerEntryType.REVENUE,
            amount_cents=50000,
            vendor="polar",
            description="Sim",
            simulated=True,
        ),
        LedgerEntry(
            entry_id="l_rev",
            entry_type=LedgerEntryType.REVENUE,
            amount_cents=10000,
            vendor="polar",
            description="Real",
            simulated=False,
        ),
        LedgerEntry(
            entry_id="l_exp",
            entry_type=LedgerEntryType.EXPENSE,
            amount_cents=2500,
            vendor="modal",
            description="GPU",
            simulated=False,
        ),
    ]
    truth = [
        QAGroundTruthCase(venture_id="v1", qa_predicted_pass=False, actually_defective=True),
        QAGroundTruthCase(venture_id="v2", qa_predicted_pass=False, actually_defective=False),
        QAGroundTruthCase(venture_id="v3", qa_predicted_pass=True, actually_defective=False),
        QAGroundTruthCase(venture_id="v4", qa_predicted_pass=True, actually_defective=False),
    ]

    report = compute_agent_scorecards(sprints, ventures, outcomes, ledger, qa_ground_truth=truth)
    assert report.self_graded is False

    res_m = report.roles["RESEARCHER"].metrics
    assert res_m["avg_research_quality"] == 0.7
    assert res_m["opportunities_qualified_rate"] == round(2 / 6, 4)
    assert res_m["verified_quote_precision"] == round(2 / 3, 4)

    ceo_m = report.roles["CEO"].metrics
    assert ceo_m["real_venture_viability_rate"] == 1.0
    assert ceo_m["capital_allocation_roi"] == 3.0  # (10000 - 2500) / 2500; simulated 50000 excluded

    bld_m = report.roles["BUILDER"].metrics
    assert bld_m["qa_acceptance_rate"] == 0.5
    assert bld_m["defect_rate"] == 0.5
    assert bld_m["avg_repair_passes"] == 1.5

    grw_m = report.roles["GROWTH"].metrics
    assert grw_m["avg_conversion_rate"] == 0.05
    assert grw_m["cac_cents"] == 500.0  # 2500 / 5

    qa_m = report.roles["QA_CRITIC"].metrics
    assert qa_m["veto_rate"] == 0.5
    assert qa_m["defect_detection_precision"] == 0.5  # TP=1, FP=1
    assert qa_m["defect_detection_recall"] == 1.0  # TP=1, FN=0
    assert qa_m["false_positive_rate"] == round(1 / 3, 4)  # FP=1, TN=2


def test_qa_ground_truth_absent_leaves_confusion_metrics_none() -> None:
    report = compute_agent_scorecards([], [], [], [], qa_ground_truth=None)
    qa_m = report.roles["QA_CRITIC"].metrics
    assert qa_m["defect_detection_precision"] is None
    assert qa_m["defect_detection_recall"] is None
    assert qa_m["false_positive_rate"] is None
