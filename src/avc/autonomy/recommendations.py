"""Advisory agent performance recommendations derived from verifiable scorecards."""

from __future__ import annotations

from typing import Any, Dict, List, Literal

from pydantic import BaseModel, Field

from avc.intelligence.agent_metrics import AgentScorecardReport


class AutonomyRecommendation(BaseModel):
    recommendation_id: str
    target_role: str
    priority: Literal["high", "medium", "low"]
    finding: str
    recommended_action: str
    requires_human_approval: bool = True
    metric_evidence: Dict[str, Any] = Field(default_factory=dict)


def generate_performance_recommendations(
    scorecards: AgentScorecardReport,
    intelligence_summary: Dict[str, Any],
) -> List[AutonomyRecommendation]:
    """Produce advisory, non-auto-executing recommendations from verifiable role scorecards."""
    recs: List[AutonomyRecommendation] = []

    res = scorecards.roles.get("RESEARCHER")
    if res is not None:
        vqp = res.metrics.get("verified_quote_precision")
        arq = res.metrics.get("avg_research_quality")
        if vqp is not None and vqp < 0.5:
            recs.append(
                AutonomyRecommendation(
                    recommendation_id="rec_researcher_quote_precision",
                    target_role="RESEARCHER",
                    priority="high",
                    finding=f"Verified quote precision is {vqp:.0%} (< 50%).",
                    recommended_action="Tighten source-qualification filters and prioritize high-reliability domains.",
                    metric_evidence={"verified_quote_precision": vqp},
                )
            )
        if arq is not None and arq < 0.5:
            recs.append(
                AutonomyRecommendation(
                    recommendation_id="rec_researcher_quality",
                    target_role="RESEARCHER",
                    priority="medium",
                    finding=f"Average research quality score is {arq:.2f} (< 0.50).",
                    recommended_action="Increase corroboration queries and filter low-intent discussions.",
                    metric_evidence={"avg_research_quality": arq},
                )
            )

    bld = scorecards.roles.get("BUILDER")
    if bld is not None:
        acc = bld.metrics.get("qa_acceptance_rate")
        defect = bld.metrics.get("defect_rate")
        if (acc is not None and acc < 0.6) or (defect is not None and defect > 0.4):
            recs.append(
                AutonomyRecommendation(
                    recommendation_id="rec_builder_qa_reliability",
                    target_role="BUILDER",
                    priority="high",
                    finding=f"Builder QA acceptance={acc} / defect_rate={defect}.",
                    recommended_action="Enable iterative spec review and tighten static self-checks before QA handoff.",
                    metric_evidence={"qa_acceptance_rate": acc, "defect_rate": defect},
                )
            )

    ceo = scorecards.roles.get("CEO")
    if ceo is not None:
        non_skip = ceo.metrics.get("non_skipped_action_rate")
        roi = ceo.metrics.get("capital_allocation_roi")
        if non_skip is not None and non_skip < 0.6:
            recs.append(
                AutonomyRecommendation(
                    recommendation_id="rec_ceo_action_efficiency",
                    target_role="CEO",
                    priority="medium",
                    finding=f"Non-skipped sprint action rate is {non_skip:.0%} (< 60%).",
                    recommended_action="Review recurring skipped actions in sprint history and refine CEO prompt constraints.",
                    metric_evidence={"non_skipped_action_rate": non_skip},
                )
            )
        if roi is not None and roi < 0.0:
            recs.append(
                AutonomyRecommendation(
                    recommendation_id="rec_ceo_negative_roi",
                    target_role="CEO",
                    priority="high",
                    finding=f"Real capital allocation ROI is negative ({roi:.2f}).",
                    recommended_action="Pause paid acquisition experiments until unit economics recover.",
                    metric_evidence={"capital_allocation_roi": roi},
                )
            )

    grw = scorecards.roles.get("GROWTH")
    if grw is not None:
        conv = grw.metrics.get("avg_conversion_rate")
        if conv is not None and conv < 0.01:
            recs.append(
                AutonomyRecommendation(
                    recommendation_id="rec_growth_conversion",
                    target_role="GROWTH",
                    priority="medium",
                    finding=f"Average real conversion rate is {conv:.2%} (< 1%).",
                    recommended_action="Run a controlled pricing experiment or revise landing page value proposition.",
                    metric_evidence={"avg_conversion_rate": conv},
                )
            )

    qa = scorecards.roles.get("QA_CRITIC")
    if qa is not None:
        fpr = qa.metrics.get("false_positive_rate")
        rec_val = qa.metrics.get("defect_detection_recall")
        if (fpr is not None and fpr > 0.3) or (rec_val is not None and rec_val < 0.7):
            recs.append(
                AutonomyRecommendation(
                    recommendation_id="rec_qa_calibration",
                    target_role="QA_CRITIC",
                    priority="high",
                    finding=f"QA Critic FPR={fpr}, recall={rec_val}.",
                    recommended_action="Calibrate QA blocking criteria against labelled defect cases.",
                    metric_evidence={"false_positive_rate": fpr, "defect_detection_recall": rec_val},
                )
            )

    real_count = int(intelligence_summary.get("real_outcomes_count", 0) or 0)
    if real_count == 0:
        recs.append(
            AutonomyRecommendation(
                recommendation_id="rec_system_collect_real_outcomes",
                target_role="SYSTEM",
                priority="low",
                finding="Zero real-world commercial outcomes recorded so far.",
                recommended_action="Keep dry-run safeguards active until owner explicitly authorizes a live launch.",
                requires_human_approval=True,
                metric_evidence={"real_outcomes_count": real_count},
            )
        )

    return recs
