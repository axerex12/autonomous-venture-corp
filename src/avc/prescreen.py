"""Local pre-screen judge with smart-pool escalation (2026-12-16).

Calibration of Axel's local qwen4-35b-a3b as gate judge: 3/6 genuine pairs passed,
0/5 false accepts, 3/3 unqualified rejected. Safe judge, weak recall. So the local
model answers gate judge calls first and only its ACCEPTS are trusted (no smart
call spent); every reject, uncertain answer, disagreement or local failure
escalates to the normal smart pool instead of killing the source/pair.

Acceptance is decided by the same deterministic checks the gate itself applies
(source_eligibility_gap for qualification; relation + same_task +
same_desired_outcome + named shared need + all authors named for the problem
comparison), and the returned judgement object is stored and rechecked by the
gate exactly as a smart-pool judgement would be. Verbatim/distinct-author and
owner-approval checks are untouched: a prescreen accept never bypasses them.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from avc.agents import judge_shared_problem, judge_source_qualification
from avc.llm import LLMProtocol, SprintDeadlineExceeded
from avc.models import ProblemMatchJudgement, SourceQualification
from avc.orchestration.demand_gate import source_eligibility_gap

logger = logging.getLogger(__name__)

LOCAL_PROVIDER_NAMES = ("self_hosted", "ollama", "lmstudio")


def find_local_provider(llm: Any) -> Optional[Any]:
    """The local/self-hosted provider inside a pool, or the llm itself if it is one."""
    if getattr(llm, "name", "") in LOCAL_PROVIDER_NAMES:
        return llm
    for provider in list(getattr(llm, "providers", []) or []) + list(getattr(llm, "fast_providers", []) or []):
        if getattr(provider, "name", "") in LOCAL_PROVIDER_NAMES:
            return provider
    return None


def _problem_accept(judgement: ProblemMatchJudgement, quotes: List[Dict[str, Any]]) -> bool:
    """Strict accept: same specific need, yes on task and wanted result, a named shared
    problem, and every quoted author named. Anything less escalates. The gate's own
    grounding/anchoring checks still run on the returned judgement afterwards."""
    ids = {str(q.get("sentence_id")) for q in quotes}
    named = {str(s).strip().strip("[]") for s in judgement.authors_with_shared_need}
    return (
        judgement.relation == "same_specific_need"
        and judgement.same_task == "yes"
        and judgement.same_desired_outcome == "yes"
        and bool(judgement.shared_problem.strip())
        and ids <= named
    )


class LocalPrescreenJudge:
    """Gate judge callables: local first, accept = trust, anything else escalates."""

    def __init__(self, local_llm: LLMProtocol, smart_llm: LLMProtocol, *, local_name: str = "") -> None:
        self.local_llm = local_llm
        self.smart_llm = smart_llm
        self.local_name = local_name or getattr(local_llm, "name", "local")
        self.audit: List[Dict[str, Any]] = []

    def _record(self, kind: str, subject: str, outcome: str, detail: str = "") -> None:
        self.audit.append(
            {"judge": kind, "subject": subject, "outcome": outcome,
             "local_provider": self.local_name, "detail": detail[:200]}
        )

    def qualify_source(self, author: Dict[str, Any]) -> SourceQualification:
        subject = str(author.get("source_id") or "")
        try:
            result = judge_source_qualification(self.local_llm, author)
        except SprintDeadlineExceeded:
            raise
        except Exception as exc:  # local unreachable/off-schema: normal routing, never a sprint failure
            self._record("source_qualification", subject, "escalated_local_unavailable", type(exc).__name__)
            return judge_source_qualification(self.smart_llm, author)
        gap = source_eligibility_gap(result.model_dump(), {"source_id": subject, "quote": author.get("quote", "")})
        if not gap:
            self._record("source_qualification", subject, "accepted_local")
            return result
        self._record("source_qualification", subject, "escalated_local_reject", gap)
        return judge_source_qualification(self.smart_llm, author)

    def judge_problem(self, quotes: List[Dict[str, Any]]) -> ProblemMatchJudgement:
        subject = ",".join(str(q.get("sentence_id")) for q in quotes)
        try:
            result = judge_shared_problem(self.local_llm, quotes)
        except SprintDeadlineExceeded:
            raise
        except Exception as exc:
            self._record("same_problem", subject, "escalated_local_unavailable", type(exc).__name__)
            return judge_shared_problem(self.smart_llm, quotes)
        if _problem_accept(result, quotes):
            self._record("same_problem", subject, "accepted_local", result.relation)
            return result
        self._record("same_problem", subject, "escalated_local_reject", result.relation)
        return judge_shared_problem(self.smart_llm, quotes)

    def summary(self) -> str:
        accepted = sum(1 for a in self.audit if a["outcome"] == "accepted_local")
        escalated = len(self.audit) - accepted
        return f"local prescreen ({self.local_name}): {accepted} accepted locally, {escalated} escalated to smart pool"
