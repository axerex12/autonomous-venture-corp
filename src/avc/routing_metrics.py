"""Measured model routing (vNext Batch 8).

Routing adapts only on measured task outcomes, never on subjective model
impressions: every provider attempt is recorded per task type (success,
failure, latency, tokens, estimated cost), and downstream quality outcomes
(spec accepted, QA pass, gate precision...) can be recorded against the
provider that produced the work. Reordering requires a minimum sample on
BOTH providers and a statistically meaningful success-rate gap (Wilson
lower bound); below that threshold the configured order is untouched.
Fallback, provider-health cooldowns and the conservative local prescreen
(accept=trust, reject=escalate) are preserved by the caller.
"""

from __future__ import annotations

import json
import math
import os
import tempfile
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

DEFAULT_MIN_SAMPLES = 20
DEFAULT_MIN_GAP = 0.05
# Only these days decide the order: a provider that had a bad week is tried again once its bad calls are this old
ROUTING_WINDOW_DAYS = 5

# Task types whose calls are worth reserving scarce smart-model cap for.
SMART_RESERVE_TASKS = {"judge", "orchestrator", "qa_adversarial"}
# Only known low-priority tasks are paced; unknown/default/builder calls are
# never silently downgraded by pacing.
SMART_PACED_TASKS = {"growth", "researcher", "specialist", "debate"}
SMART_RESERVE_FRACTION = 0.25


def _wilson_lower(successes: int, calls: int, z: float = 1.96) -> float:
    if calls <= 0:
        return 0.0
    p = successes / calls
    denom = 1 + z * z / calls
    centre = p + z * z / (2 * calls)
    margin = z * math.sqrt(p * (1 - p) / calls + z * z / (4 * calls * calls))
    return max(0.0, (centre - margin) / denom)


def smart_cap_allows(task: str, *, used_today: int, cap: int) -> bool:
    """Pace the smart-model daily cap: low-priority tasks stop consuming it
    once only the reserve fraction remains, so judge/CEO/QA calls late in the
    day are not starved by earlier growth/research calls. Cap 0 = no smart
    calls for anyone (existing semantics); reserve tasks may use the full cap.
    """
    if cap <= 0:
        return False
    if used_today >= cap:
        return False
    if task not in SMART_PACED_TASKS:
        return True
    reserve = max(1, math.ceil(cap * SMART_RESERVE_FRACTION))
    return used_today < cap - reserve


class RoutingMetrics:
    """Aggregated per-(task, provider) outcome metrics, optionally persisted.

    Persistence is a single JSON file written atomically (tmp + fsync +
    replace) under a lock; a corrupt/missing file starts empty and never
    breaks a sprint.
    """

    def __init__(self, path: Optional[Path] = None) -> None:
        self.path = Path(path) if path else None
        self._lock = threading.Lock()
        self._data: Dict[str, Dict[str, Dict[str, Any]]] = {}
        if self.path is not None and self.path.exists():
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8") or "{}")
                if isinstance(raw, dict):
                    self._data = {
                        str(task): {str(p): dict(rec) for p, rec in providers.items()
                                    if isinstance(rec, dict)}
                        for task, providers in raw.items() if isinstance(providers, dict)
                    }
            except (OSError, ValueError):
                self._data = {}

    # -- recording ---------------------------------------------------------
    def _record(self, task: str, provider: str) -> Dict[str, Any]:
        return self._data.setdefault(task or "default", {}).setdefault(provider, {
            "calls": 0, "successes": 0, "failures": 0,
            "total_latency_ms": 0.0, "prompt_tokens": 0, "completion_tokens": 0,
            "estimated_cost_usd": 0.0, "quality_outcomes": 0, "quality_passes": 0,
            "last_at": None,
        })

    @staticmethod
    def _today(rec: Dict[str, Any]) -> Dict[str, int]:
        """Today's calls and good answers; days outside the routing window are dropped."""
        today = datetime.now(timezone.utc).date()
        first = (today - timedelta(days=ROUTING_WINDOW_DAYS - 1)).isoformat()
        rec["days"] = {day: count for day, count in (rec.get("days") or {}).items() if day >= first}
        return rec["days"].setdefault(today.isoformat(), {"calls": 0, "good": 0})

    def record_attempt(self, *, task: str, provider: str, success: bool,
                       latency_ms: float = 0.0, prompt_tokens: int = 0,
                       completion_tokens: int = 0, cost_usd: float = 0.0) -> None:
        with self._lock:
            rec = self._record(task, provider)
            rec["calls"] += 1
            rec["successes" if success else "failures"] += 1
            today = self._today(rec)
            today["calls"] += 1
            today["good"] += bool(success)
            rec["total_latency_ms"] += max(0.0, float(latency_ms))
            rec["prompt_tokens"] += max(0, int(prompt_tokens))
            rec["completion_tokens"] += max(0, int(completion_tokens))
            rec["estimated_cost_usd"] += max(0.0, float(cost_usd))
            rec["last_at"] = datetime.now(timezone.utc).isoformat()
            self._save_locked()

    def record_quality_outcome(self, *, task: str, provider: str, passed: bool) -> None:
        """The next check's verdict on work a provider produced. A rejected answer no longer counts as good."""
        with self._lock:
            rec = self._record(task, provider)
            rec["quality_outcomes"] += 1
            if passed:
                rec["quality_passes"] += 1
            else:
                today = self._today(rec)
                today["good"] = max(0, today["good"] - 1)
            rec["last_at"] = datetime.now(timezone.utc).isoformat()
            self._save_locked()

    def _save_locked(self) -> None:
        if self.path is None:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            # Unique tmp per writer: a fixed ".tmp" name lets concurrent
            # processes clobber each other's half-written metrics file.
            fd, tmp_name = tempfile.mkstemp(
                dir=str(self.path.parent), prefix=self.path.name + ".",
                suffix=".tmp")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    fh.write(json.dumps(self._data, indent=2, sort_keys=True) + "\n")
                    fh.flush()
                    os.fsync(fh.fileno())
                os.replace(tmp_name, self.path)
            except BaseException:
                try:
                    os.unlink(tmp_name)
                except OSError:
                    pass
                raise
        except OSError:
            pass  # metrics persistence must never break a sprint

    # -- reading / routing ---------------------------------------------------
    def stats(self, task: str, provider: str) -> Dict[str, Any]:
        rec = (self._data.get(task or "default") or {}).get(provider) or {}
        calls = int(rec.get("calls") or 0)
        successes = int(rec.get("successes") or 0)
        quality = int(rec.get("quality_outcomes") or 0)
        return {
            "calls": calls,
            "successes": successes,
            "failures": int(rec.get("failures") or 0),
            "success_rate": round(successes / calls, 4) if calls else None,
            "wilson_lower": round(_wilson_lower(successes, calls), 4) if calls else None,
            "avg_latency_ms": round(float(rec.get("total_latency_ms") or 0.0) / calls, 2)
            if calls else None,
            "estimated_cost_usd": round(float(rec.get("estimated_cost_usd") or 0.0), 6),
            "quality_outcomes": quality,
            "quality_pass_rate": round(int(rec.get("quality_passes") or 0) / quality, 4)
            if quality else None,
        }

    def summary(self) -> Dict[str, Any]:
        return {task: {p: self.stats(task, p) for p in providers}
                for task, providers in sorted(self._data.items())}

    def order_providers(self, providers: Sequence[Any], *, task: str,
                        min_samples: int = DEFAULT_MIN_SAMPLES,
                        min_gap: float = DEFAULT_MIN_GAP) -> List[Any]:
        """Reorder only on measured evidence from the last ROUTING_WINDOW_DAYS days.

        A provider may move ahead of the configured leader only when both it
        and the leader have >= min_samples recent calls for this task and the
        Wilson lower bound of its good answers (it answered, and the next check
        did not reject the answer) beats the leader's by >= min_gap. Providers
        without enough data keep their configured relative order and are
        never demoted below measured-worse ones on speculation.
        """
        pool = list(providers)
        if len(pool) < 2:
            return pool

        def name(p: Any) -> str:
            return getattr(p, "name", type(p).__name__)

        first = (datetime.now(timezone.utc).date() - timedelta(days=ROUTING_WINDOW_DAYS - 1)).isoformat()

        def recent(p: Any) -> tuple[int, float]:
            rec = (self._data.get(task or "default") or {}).get(name(p)) or {}
            days = [count for day, count in (rec.get("days") or {}).items() if day >= first]
            calls = sum(d["calls"] for d in days)
            return calls, _wilson_lower(sum(d["good"] for d in days), calls)

        leader_calls, leader_lb = recent(pool[0])
        if leader_calls < min_samples:
            return pool
        challengers, rest = [], []
        for p in pool[1:]:
            calls, lower = recent(p)
            if calls >= min_samples and lower >= leader_lb + min_gap:
                challengers.append((-lower, p))
            else:
                rest.append(p)
        if not challengers:
            return pool
        challengers.sort(key=lambda pair: pair[0])
        return [p for _, p in challengers] + [pool[0]] + rest
