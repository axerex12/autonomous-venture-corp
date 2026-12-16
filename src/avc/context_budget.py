"""Structured, prioritized prompt-context budgets (vNext Batch 8).

Sections carry an explicit priority and a ``required`` flag. Required
sections (demand-gate blockers, gated ProductSpec + acceptance tests, QA
blocking issues) are NEVER dropped or truncated: if they alone exceed the
budget the result is honestly reported as over-budget instead of silently
losing the very facts a decision depends on. Optional sections are admitted
highest-priority first and truncated with a visible marker, or dropped, and
every decision is reported so token estimates can be logged per agent.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Sequence

# Default per-agent prompt budgets in estimated tokens. Deliberately generous
# for cloud models (the point is bounded, relevant context, not starvation);
# local backends clamp further via Settings.local_llm_context_tokens.
DEFAULT_CONTEXT_BUDGETS: Dict[str, int] = {
    "ceo": 24000,
    "debate": 20000,
    "researcher": 20000,
    "builder": 24000,
    "repair": 24000,
    "growth": 12000,
    "qa": 20000,
    "judge": 8000,
    "specialist": 12000,
    "default": 16000,
}

_TRUNCATION_MARKER = "\n[... truncated to fit context budget ...]"


def estimate_tokens(text: str) -> int:
    """Cheap, deterministic token estimate (~4 chars/token), never zero for text."""
    if not text:
        return 0
    return max(1, math.ceil(len(text) / 4))


@dataclass(frozen=True)
class ContextSection:
    name: str
    text: str
    priority: int = 50  # higher admitted first
    required: bool = False


@dataclass
class FittedContext:
    text: str
    agent: str
    budget_tokens: int
    estimated_tokens: int
    included: List[str] = field(default_factory=list)
    truncated: List[str] = field(default_factory=list)
    dropped: List[str] = field(default_factory=list)
    required_tokens: int = 0
    over_budget_required: bool = False

    def report(self) -> Dict[str, Any]:
        return {
            "agent": self.agent,
            "budget_tokens": self.budget_tokens,
            "estimated_tokens": self.estimated_tokens,
            "required_tokens": self.required_tokens,
            "over_budget_required": self.over_budget_required,
            "included": list(self.included),
            "truncated": list(self.truncated),
            "dropped": list(self.dropped),
        }

    def log_line(self) -> str:
        return (
            f"context[{self.agent}] est_tokens={self.estimated_tokens}/"
            f"{self.budget_tokens} required={self.required_tokens} "
            f"included={','.join(self.included) or '-'} "
            f"truncated={','.join(self.truncated) or '-'} "
            f"dropped={','.join(self.dropped) or '-'}"
            + (" OVER_BUDGET_REQUIRED" if self.over_budget_required else "")
        )


def budget_for(agent: str, override: int | None = None) -> int:
    if override is not None and int(override) > 0:
        return int(override)
    return DEFAULT_CONTEXT_BUDGETS.get(agent, DEFAULT_CONTEXT_BUDGETS["default"])


def effective_context_budget(settings: Any, configured_tokens: int) -> int:
    """Configured per-agent budget, clamped to the local model's window.

    On the local backend the prompt must leave room for the model's output
    plus headroom inside ``local_llm_context_tokens``; cloud budgets pass
    through unchanged. Floor of 1000 so required sections still report
    honestly instead of a zero/negative budget.
    """
    budget = max(1000, int(configured_tokens))
    if getattr(settings, "llm_backend", "") == "local":
        local_cap = (
            int(getattr(settings, "local_llm_context_tokens", 32768))
            - int(getattr(settings, "local_llm_max_output_tokens", 8192))
            - 4096
        )
        budget = min(budget, max(1000, local_cap))
    return budget


_FENCE_START_RE = re.compile(
    r"<<<UNTRUSTED DATA ([0-9a-f]+): (.*?)\. Text from public", re.DOTALL)
_FENCE_END_RE = re.compile(r"<<<END UNTRUSTED DATA ([0-9a-f]+):")


def _close_untrusted_fences(text: str) -> str:
    """Append END markers for any fence a truncation cut open.

    A truncated section must never leave an untrusted-data fence open:
    everything after it in the prompt would read as inside the fence.
    """
    ended = set(_FENCE_END_RE.findall(text))
    closers = [
        f"\n<<<END UNTRUSTED DATA {block_id}: {label}>>>"
        for block_id, label in _FENCE_START_RE.findall(text)
        if block_id not in ended
    ]
    return text + "".join(reversed(closers))


def fit_sections(
    sections: Sequence[ContextSection],
    *,
    agent: str = "default",
    budget_tokens: int | None = None,
) -> FittedContext:
    """Fit sections into a token budget, preserving original order in output.

    Required sections always survive whole. Optional sections compete by
    priority (ties: original order); a section that only partly fits is
    truncated with a marker when at least ~200 chars can be kept, else dropped.
    Empty sections are ignored entirely (not reported as dropped).
    """
    budget = budget_for(agent, budget_tokens)
    live = [(i, s) for i, s in enumerate(sections) if s.text and s.text.strip()]
    required_tokens = sum(estimate_tokens(s.text) for _, s in live if s.required)
    remaining = budget - required_tokens

    chosen: Dict[int, str] = {}
    truncated: List[str] = []
    dropped: List[str] = []
    for i, s in live:
        if s.required:
            chosen[i] = s.text
    optional = sorted(
        ((i, s) for i, s in live if not s.required),
        key=lambda pair: (-pair[1].priority, pair[0]),
    )
    for i, s in optional:
        cost = estimate_tokens(s.text)
        if cost <= remaining:
            chosen[i] = s.text
            remaining -= cost
            continue
        # Partial fit: keep a prefix only if it stays meaningful.
        keep_chars = remaining * 4 - len(_TRUNCATION_MARKER)
        if keep_chars >= 200:
            prefix = s.text[:keep_chars].rstrip()
            closed = _close_untrusted_fences(prefix)
            if len(closed) > len(prefix):
                # Reserve room for the fence closers so the fitted section
                # stays inside the budget it was admitted under.
                prefix = s.text[:max(0, keep_chars - (len(closed) - len(prefix)))].rstrip()
                closed = _close_untrusted_fences(prefix)
            chosen[i] = closed + _TRUNCATION_MARKER
            truncated.append(s.name)
            remaining = 0
        else:
            dropped.append(s.name)

    ordered = [chosen[i] for i, _ in live if i in chosen]
    text = "\n\n".join(ordered)
    return FittedContext(
        text=text,
        agent=agent,
        budget_tokens=budget,
        estimated_tokens=estimate_tokens(text),
        included=[s.name for i, s in live if i in chosen and s.name not in truncated],
        truncated=truncated,
        dropped=dropped,
        required_tokens=required_tokens,
        over_budget_required=required_tokens > budget,
    )


def structured_summary(title: str, fields: Dict[str, Any]) -> str:
    """Compact ``key: value`` summary; unknowns stay explicit, never omitted."""
    lines = [title]
    for key, value in fields.items():
        if value is None or value == "" or value == [] or value == {}:
            rendered = "unknown"
        elif isinstance(value, (list, tuple)):
            rendered = ", ".join(str(v) for v in value) or "unknown"
        else:
            rendered = str(value)
        lines.append(f"- {key}: {rendered}")
    return "\n".join(lines)
