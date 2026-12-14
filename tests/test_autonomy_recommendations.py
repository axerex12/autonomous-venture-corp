"""Tests for advisory agent performance-based recommendations."""

from __future__ import annotations

from avc.autonomy.recommendations import generate_performance_recommendations
from avc.intelligence.agent_metrics import AgentScorecardReport, RoleScorecard
from avc.models import AgentRole


def test_recommendations_flag_underperforming_roles_and_zero_real_outcomes() -> None:
    report = AgentScorecardReport(
        sprints_analyzed=10,
        roles={
            "RESEARCHER": RoleScorecard(
                role=AgentRole.RESEARCHER,
                sample_size=10,
                metrics={"verified_quote_precision": 0.3, "avg_research_quality": 0.4},
            ),
            "BUILDER": RoleScorecard(
                role=AgentRole.BUILDER,
                sample_size=10,
                metrics={"qa_acceptance_rate": 0.4, "defect_rate": 0.6},
            ),
            "CEO": RoleScorecard(
                role=AgentRole.CEO,
                sample_size=10,
                metrics={"non_skipped_action_rate": 0.5, "capital_allocation_roi": -0.2},
            ),
            "GROWTH": RoleScorecard(
                role=AgentRole.GROWTH,
                sample_size=4,
                metrics={"avg_conversion_rate": 0.005},
            ),
            "QA_CRITIC": RoleScorecard(
                role=AgentRole.QA_CRITIC,
                sample_size=10,
                metrics={"false_positive_rate": 0.4, "defect_detection_recall": 0.5},
            ),
        },
    )
    recs = generate_performance_recommendations(report, {"real_outcomes_count": 0})
    roles = {r.target_role for r in recs}
    assert {"RESEARCHER", "BUILDER", "CEO", "GROWTH", "QA_CRITIC", "SYSTEM"} <= roles
    assert all(r.requires_human_approval is True for r in recs)


def test_healthy_metrics_produce_no_high_priority_alerts() -> None:
    report = AgentScorecardReport(
        sprints_analyzed=5,
        roles={
            "RESEARCHER": RoleScorecard(
                role=AgentRole.RESEARCHER,
                sample_size=5,
                metrics={"verified_quote_precision": 0.85, "avg_research_quality": 0.8},
            ),
            "BUILDER": RoleScorecard(
                role=AgentRole.BUILDER,
                sample_size=5,
                metrics={"qa_acceptance_rate": 0.9, "defect_rate": 0.1},
            ),
        },
    )
    recs = generate_performance_recommendations(report, {"real_outcomes_count": 5})
    assert recs == []
