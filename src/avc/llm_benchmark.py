"""Fixed offline/live LLM evaluation benchmark for schema adherence, grounded text, and latency."""

from __future__ import annotations

import time
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field

from avc.agents import ResearchBrief
from avc.llm import LLMProtocol, MultiProviderLLMClient
from avc.models import BoardroomDecision, QAReviewResult


class BenchmarkCaseResult(BaseModel):
    case_id: str
    kind: str
    passed: bool
    latency_ms: float
    error: str = ""


class BenchmarkReport(BaseModel):
    passed_cases: int
    total_cases: int
    pass_rate: float
    avg_latency_ms: float
    total_tokens: int = 0
    estimated_cost_usd: float = 0.0
    model_usage: Dict[str, int] = Field(default_factory=dict)
    results: List[BenchmarkCaseResult] = Field(default_factory=list)


BENCHMARK_CASES: tuple[Dict[str, Any], ...] = (
    {
        "case_id": "structured_boardroom_decision",
        "kind": "structured",
        "model": BoardroomDecision,
        "system": "You are the CEO making a structured sprint decision.",
        "prompt": "Action options: hold_and_monitor or launch_venture. Return valid JSON.",
        "fast": False,
    },
    {
        "case_id": "structured_qa_review",
        "kind": "structured",
        "model": QAReviewResult,
        "system": "You are the adversarial QA critic.",
        "prompt": "Review the artifact and return a valid QAReviewResult.",
        "fast": False,
    },
    {
        "case_id": "structured_research_brief",
        "kind": "structured",
        "model": ResearchBrief,
        "system": "You are the market researcher.",
        "prompt": "Summarize market demand signals into ResearchBrief.",
        "fast": False,
    },
    {
        "case_id": "grounded_text_synthesis",
        "kind": "grounded_text",
        "system": "You synthesize concise market briefs.",
        "prompt": "Summarize key buyer signals in 2 sentences.",
        "fast": True,
    },
)


def _extract_telemetry_totals(llm: LLMProtocol) -> tuple[int, float]:
    if isinstance(llm, MultiProviderLLMClient):
        totals = llm.provider_telemetry().get("totals") or {}
        return int(totals.get("total_tokens", 0)), float(totals.get("estimated_cost_usd", 0.0))
    t = getattr(llm, "telemetry", None)
    if t is not None:
        return int(getattr(t, "total_tokens", 0)), float(getattr(t, "estimated_cost_usd", 0.0))
    return 0, 0.0


def run_llm_benchmark(llm: LLMProtocol) -> BenchmarkReport:
    """Execute the fixed evaluation benchmark suite against any LLMProtocol implementation."""
    results: List[BenchmarkCaseResult] = []
    for case in BENCHMARK_CASES:
        t0 = time.perf_counter()
        err = ""
        passed = False
        try:
            if case["kind"] == "structured":
                model_cls = case["model"]
                out = llm.generate_structured(
                    system_instruction=case["system"],
                    prompt=case["prompt"],
                    response_model=model_cls,
                    fast=bool(case["fast"]),
                )
                passed = isinstance(out, model_cls)
                if not passed:
                    err = f"Expected {model_cls.__name__}, got {type(out).__name__}"
            else:
                text = llm.generate_grounded_text(
                    system_instruction=case["system"],
                    prompt=case["prompt"],
                    use_search=False,
                    fast=bool(case["fast"]),
                )
                passed = isinstance(text, str) and len(text.strip()) >= 10
                if not passed:
                    err = "Empty or too short grounded text response"
        except Exception as exc:  # noqa: BLE001
            err = f"{type(exc).__name__}: {exc}"[:300]
        latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        results.append(
            BenchmarkCaseResult(
                case_id=case["case_id"],
                kind=case["kind"],
                passed=passed,
                latency_ms=latency_ms,
                error=err,
            )
        )

    total = len(results)
    passed_count = sum(1 for r in results if r.passed)
    avg_latency = round(sum(r.latency_ms for r in results) / total, 2) if total else 0.0
    total_tokens, total_cost = _extract_telemetry_totals(llm)
    return BenchmarkReport(
        passed_cases=passed_count,
        total_cases=total,
        pass_rate=round(passed_count / total, 4) if total else 0.0,
        avg_latency_ms=avg_latency,
        total_tokens=total_tokens,
        estimated_cost_usd=round(total_cost, 6),
        model_usage=dict(getattr(llm, "model_usage", {}) or {}),
        results=results,
    )
