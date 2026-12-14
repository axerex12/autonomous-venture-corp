"""Independent, non-self-graded performance measurement for AVC agent roles."""

from __future__ import annotations

from typing import Dict, List, Literal, Optional, Sequence

from pydantic import BaseModel, Field

from avc.intelligence.outcomes import VentureOutcomeRecord
from avc.models import AgentRole, LedgerEntry, LedgerEntryType, SprintMeeting, VentureRecord


class QAGroundTruthCase(BaseModel):
    venture_id: str
    qa_predicted_pass: bool
    actually_defective: bool


class RoleScorecard(BaseModel):
    role: AgentRole
    sample_size: int
    metrics: Dict[str, Optional[float]] = Field(default_factory=dict)
    notes: List[str] = Field(default_factory=list)


class AgentScorecardReport(BaseModel):
    self_graded: Literal[False] = False
    real_outcomes_only: bool = True
    sprints_analyzed: int
    roles: Dict[str, RoleScorecard] = Field(default_factory=dict)


def _mean_or_none(values: Sequence[float]) -> Optional[float]:
    if not values:
        return None
    return round(sum(values) / len(values), 4)


def compute_agent_scorecards(
    sprints: Sequence[SprintMeeting],
    ventures: Sequence[VentureRecord],
    outcomes: Sequence[VentureOutcomeRecord],
    ledger: Sequence[LedgerEntry],
    *,
    qa_ground_truth: Optional[Sequence[QAGroundTruthCase]] = None,
) -> AgentScorecardReport:
    """Compute verifiable per-role metrics from stored operational artifacts (never agent self-scores)."""
    real_outcomes = [r for r in outcomes if not r.is_simulated]
    real_ledger = [e for e in ledger if not e.simulated]

    # --- RESEARCHER ---
    research_qualities: List[float] = []
    opp_disc = 0
    opp_qual = 0
    for sp in sprints:
        if sp.metrics is not None and sp.metrics.research_status != "not_run":
            research_qualities.append(float(sp.metrics.research_quality_score))
            opp_disc += int(sp.metrics.opportunities_discovered)
            opp_qual += int(sp.metrics.opportunities_qualified)

    quote_verified = 0
    quote_total = 0
    for v in ventures:
        ev = v.metadata.get("demand_evidence") if isinstance(v.metadata, dict) else None
        if not isinstance(ev, dict):
            continue
        ver_q = (ev.get("verified") or {}).get("pain_quotes")
        unv_q = (ev.get("unverified") or {}).get("pain_quotes")
        vc = len(ver_q) if isinstance(ver_q, list) else 0
        uc = len(unv_q) if isinstance(unv_q, list) else 0
        quote_verified += vc
        quote_total += vc + uc

    researcher_card = RoleScorecard(
        role=AgentRole.RESEARCHER,
        sample_size=len(research_qualities),
        metrics={
            "avg_research_quality": _mean_or_none(research_qualities),
            "opportunities_qualified_rate": round(opp_qual / opp_disc, 4) if opp_disc > 0 else None,
            "verified_quote_precision": round(quote_verified / quote_total, 4) if quote_total > 0 else None,
        },
        notes=["Derived from SprintMetrics and demand_evidence audit records."],
    )

    # --- CEO ---
    non_skipped_sprints = sum(
        1
        for sp in sprints
        if sp.status == "completed" and "skipped" not in (sp.outcome_summary or "").lower()
    )
    real_rev = sum(e.amount_cents for e in real_ledger if e.entry_type == LedgerEntryType.REVENUE)
    real_exp = sum(e.amount_cents for e in real_ledger if e.entry_type == LedgerEntryType.EXPENSE)
    ceo_roi = round((real_rev - real_exp) / real_exp, 4) if real_exp > 0 else None
    viability_rate = (
        round(sum(1 for r in real_outcomes if r.is_commercially_viable) / len(real_outcomes), 4)
        if real_outcomes
        else None
    )
    ceo_card = RoleScorecard(
        role=AgentRole.CEO,
        sample_size=len(sprints),
        metrics={
            "non_skipped_action_rate": round(non_skipped_sprints / len(sprints), 4) if sprints else None,
            "real_venture_viability_rate": viability_rate,
            "capital_allocation_roi": ceo_roi,
        },
        notes=["Commercial metrics exclude simulated/dry-run ventures and simulated ledger entries."],
    )

    # --- BUILDER ---
    qa_passes = sum(sp.metrics.qa_passes for sp in sprints if sp.metrics is not None)
    qa_failures = sum(sp.metrics.qa_failures for sp in sprints if sp.metrics is not None)
    qa_total = qa_passes + qa_failures
    repair_list = [float(sp.repair_passes) for sp in sprints if sp.qa_result is not None]
    builder_card = RoleScorecard(
        role=AgentRole.BUILDER,
        sample_size=qa_total,
        metrics={
            "qa_acceptance_rate": round(qa_passes / qa_total, 4) if qa_total > 0 else None,
            "defect_rate": round(qa_failures / qa_total, 4) if qa_total > 0 else None,
            "avg_repair_passes": _mean_or_none(repair_list),
        },
        notes=["Measured from mandatory QA outcomes and repair pass counts."],
    )

    # --- GROWTH ---
    conv_rates = [r.conversion_rate for r in real_outcomes if r.conversion_rate is not None]
    rpv_vals = [
        r.revenue_cents / r.visits
        for r in real_outcomes
        if r.visits is not None and r.visits > 0
    ]
    total_real_sales = sum(r.sales_count for r in real_outcomes)
    total_real_expenses = sum(r.expenses_cents for r in real_outcomes)
    growth_card = RoleScorecard(
        role=AgentRole.GROWTH,
        sample_size=len(real_outcomes),
        metrics={
            "avg_conversion_rate": _mean_or_none(conv_rates),
            "avg_revenue_per_visitor_cents": _mean_or_none(rpv_vals),
            "cac_cents": round(total_real_expenses / total_real_sales, 2) if total_real_sales > 0 else None,
        },
        notes=["Computed from real-world traffic and conversion records only."],
    )

    # --- QA_CRITIC ---
    qa_reviews = [sp.qa_result for sp in sprints if sp.qa_result is not None]
    veto_rate = (
        round(sum(1 for q in qa_reviews if not q.approved) / len(qa_reviews), 4)
        if qa_reviews
        else None
    )
    precision: Optional[float] = None
    recall: Optional[float] = None
    fpr: Optional[float] = None
    if qa_ground_truth:
        tp = sum(1 for c in qa_ground_truth if (not c.qa_predicted_pass) and c.actually_defective)
        fp = sum(1 for c in qa_ground_truth if (not c.qa_predicted_pass) and (not c.actually_defective))
        fn = sum(1 for c in qa_ground_truth if c.qa_predicted_pass and c.actually_defective)
        tn = sum(1 for c in qa_ground_truth if c.qa_predicted_pass and (not c.actually_defective))
        precision = round(tp / (tp + fp), 4) if (tp + fp) > 0 else None
        recall = round(tp / (tp + fn), 4) if (tp + fn) > 0 else None
        fpr = round(fp / (fp + tn), 4) if (fp + tn) > 0 else None

    qa_card = RoleScorecard(
        role=AgentRole.QA_CRITIC,
        sample_size=len(qa_reviews),
        metrics={
            "veto_rate": veto_rate,
            "defect_detection_precision": precision,
            "defect_detection_recall": recall,
            "false_positive_rate": fpr,
        },
        notes=["Precision/recall/FPR require independent QAGroundTruthCase labels; never fabricated."],
    )

    return AgentScorecardReport(
        self_graded=False,
        real_outcomes_only=True,
        sprints_analyzed=len(sprints),
        roles={
            AgentRole.RESEARCHER.value: researcher_card,
            AgentRole.CEO.value: ceo_card,
            AgentRole.BUILDER.value: builder_card,
            AgentRole.GROWTH.value: growth_card,
            AgentRole.QA_CRITIC.value: qa_card,
        },
    )
