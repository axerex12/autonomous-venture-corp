"""Evidence-backed, calibrated 10-factor opportunity scoring for product selection."""

from __future__ import annotations

from typing import List, Literal, Optional, Tuple

from pydantic import BaseModel, Field

from avc.intelligence.calibration import ProbabilityCalibrator

UNVERIFIED_FACTOR_CAP = 0.35


class FactorEvidence(BaseModel):
    score: float = Field(ge=0.0, le=1.0)
    evidence: List[str] = Field(default_factory=list)


class OpportunityScoringInput(BaseModel):
    title: str
    problem_category: str = "general"
    proposed_price_cents: int = Field(default=1900, ge=0)
    problem_severity: FactorEvidence
    market_size: FactorEvidence
    competition_intensity: FactorEvidence
    willingness_to_pay: FactorEvidence
    distribution_difficulty: FactorEvidence
    development_cost: FactorEvidence
    maintenance_cost: FactorEvidence
    time_to_market: FactorEvidence
    competitive_differentiation: FactorEvidence
    expected_profitability: FactorEvidence


class FactorBreakdown(BaseModel):
    factor: str
    raw_score: float
    effective_score: float
    weight: float
    has_evidence: bool
    capped_unverified: bool


class CalibratedOpportunityScore(BaseModel):
    title: str
    raw_composite_score: float = Field(ge=0.0, le=1.0)
    calibrated_score: float = Field(ge=0.0, le=1.0)
    evidence_coverage: float = Field(ge=0.0, le=1.0)
    unverified_factors: List[str] = Field(default_factory=list)
    recommendation: Literal["APPROVE", "HOLD_FOR_EVIDENCE", "REJECT"]
    confidence_band: Literal["high", "medium", "low"]
    factors: List[FactorBreakdown] = Field(default_factory=list)
    notes: List[str] = Field(default_factory=list)


# (field_name, weight, invert_score_because_higher_is_worse)
_FACTOR_WEIGHTS: Tuple[Tuple[str, float, bool], ...] = (
    ("problem_severity", 0.16, False),
    ("willingness_to_pay", 0.16, False),
    ("expected_profitability", 0.14, False),
    ("market_size", 0.10, False),
    ("competitive_differentiation", 0.10, False),
    ("competition_intensity", 0.08, True),
    ("distribution_difficulty", 0.08, True),
    ("development_cost", 0.07, True),
    ("maintenance_cost", 0.05, True),
    ("time_to_market", 0.06, True),
)


def score_opportunity(
    inp: OpportunityScoringInput,
    *,
    calibrator: Optional[ProbabilityCalibrator] = None,
) -> CalibratedOpportunityScore:
    """Compute calibrated opportunity score while capping unsupported AI confidence scores."""
    breakdowns: List[FactorBreakdown] = []
    unverified: List[str] = []
    weighted_sum = 0.0

    for name, weight, inverted in _FACTOR_WEIGHTS:
        fe: FactorEvidence = getattr(inp, name)
        has_ev = any(bool(str(item).strip()) for item in fe.evidence)
        oriented = (1.0 - float(fe.score)) if inverted else float(fe.score)
        oriented = max(0.0, min(1.0, oriented))

        capped = False
        effective = oriented
        if not has_ev:
            unverified.append(name)
            if effective > UNVERIFIED_FACTOR_CAP:
                effective = UNVERIFIED_FACTOR_CAP
                capped = True

        weighted_sum += effective * weight
        breakdowns.append(
            FactorBreakdown(
                factor=name,
                raw_score=round(float(fe.score), 4),
                effective_score=round(effective, 4),
                weight=weight,
                has_evidence=has_ev,
                capped_unverified=capped,
            )
        )

    raw_composite = round(max(0.0, min(1.0, weighted_sum)), 4)
    calibrated = (
        calibrator.calibrate(raw_composite)
        if calibrator is not None and calibrator.fitted
        else raw_composite
    )
    coverage = round((len(_FACTOR_WEIGHTS) - len(unverified)) / len(_FACTOR_WEIGHTS), 4)
    notes: List[str] = []
    if unverified:
        notes.append(f"Capped {len(unverified)} unverified factor(s) at <= {UNVERIFIED_FACTOR_CAP}.")

    if coverage < 0.7:
        rec: Literal["APPROVE", "HOLD_FOR_EVIDENCE", "REJECT"] = (
            "REJECT" if calibrated < 0.40 else "HOLD_FOR_EVIDENCE"
        )
        conf: Literal["high", "medium", "low"] = "low"
        notes.append("Evidence coverage below 70%; cannot APPROVE without supporting facts.")
    elif calibrated >= 0.65:
        rec = "APPROVE"
        conf = "high" if coverage >= 0.9 else "medium"
    elif calibrated >= 0.45:
        rec = "HOLD_FOR_EVIDENCE"
        conf = "medium"
    else:
        rec = "REJECT"
        conf = "high" if coverage >= 0.8 else "medium"

    return CalibratedOpportunityScore(
        title=inp.title,
        raw_composite_score=raw_composite,
        calibrated_score=calibrated,
        evidence_coverage=coverage,
        unverified_factors=unverified,
        recommendation=rec,
        confidence_band=conf,
        factors=breakdowns,
        notes=notes,
    )
