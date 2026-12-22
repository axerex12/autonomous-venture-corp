"""Gemini Interactions API client with smart model routing, fallback, and deterministic mock."""

from __future__ import annotations

import json
import logging
import math
import re
import struct
import time
import base64
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Protocol, Type, TypeVar
from urllib.parse import urlparse, urlunparse

import httpx
from pydantic import BaseModel, ValidationError

from avc.config import validate_loopback_base_url
from avc.routing_metrics import RoutingMetrics, smart_cap_allows
from avc.state import StateStore

if TYPE_CHECKING:
    from avc.config import Settings

logger = logging.getLogger(__name__)

T = TypeVar("T", bound=BaseModel)

_FALLBACK_ERROR_MARKERS = (
    "429",
    "quota",
    "resource_exhausted",
    "404",
    "not found",
    "unsupported",
    "500",
    "502",
    "503",
    "504",
    "unavailable",
    "overloaded",
    "deadline",
    "server disconnected",
    "disconnected",
    "remoteprotocol",
    "remoteprotocolerror",
    "readtimeout",
    "timeout",
)


# A provider call is not started with less time than this left in the sprint.
MIN_CALL_SECONDS = 15.0


class SprintDeadlineExceeded(RuntimeError):
    """The sprint's time budget is spent: stop calling LLMs, save what exists, retry next sprint."""


class Deadline:
    """Wall-clock budget shared by every LLM call in one sprint. No seconds = unlimited."""

    def __init__(self, seconds: Optional[float] = None, *, clock=time.monotonic) -> None:
        self.clock = clock
        self.expires_at = clock() + seconds if seconds else None

    def remaining(self) -> float:
        return math.inf if self.expires_at is None else self.expires_at - self.clock()

    def call_budget(self, cap: float) -> float:
        """Seconds the next call may take: its own cap, cut to what is left. Raises when too little is left."""
        left = self.remaining()
        if left < MIN_CALL_SECONDS:
            raise SprintDeadlineExceeded(f"sprint time limit reached ({max(left, 0.0):.0f}s left)")
        return min(cap, left - 5.0)  # 5s for parsing and bookkeeping after the call

    def can_wait(self, seconds: float) -> bool:
        return self.remaining() - seconds >= MIN_CALL_SECONDS


# A thinking model needs longer than 30 s for a full CEO or judge prompt: at 30 s it lost 17 of 20 CEO calls.
SMART_CALL_SECONDS = 90.0


class BudgetExceededError(RuntimeError):
    """Raised when the daily Gemini API call budget is exhausted."""


class SmartCapPacingDeferred(RuntimeError):
    """Smart-cap pacing reserve: this provider was not called at all.

    Pacing is a routing decision, not a provider failure: the pool must
    fall through to the next provider without recording a routing-metric
    failure, provider-health/cooldown penalty, consecutive-failure count,
    exhaustion, or provider-failure entry. The same provider stays healthy
    for a reserve task (judge/CEO/QA) on the very next call.
    """


class LLMProtocol(Protocol):
    """Protocol shared by live GeminiInteractionsClient and MockLLMClient."""

    calls_made_in_run: int
    model_usage: dict[str, int]

    def generate_structured(
        self,
        *,
        system_instruction: str,
        prompt: str,
        response_model: Type[T],
        fast: bool = False,
    ) -> T: ...

    def generate_grounded_text(
        self,
        *,
        system_instruction: str,
        prompt: str,
        use_search: bool = True,
        fast: bool = False,
    ) -> str: ...


# (input_usd_per_1m_tokens, output_usd_per_1m_tokens); free-tier / local models default to (0.0, 0.0)
MODEL_COST_PER_1M_TOKENS: Dict[str, tuple[float, float]] = {}


def _estimate_tokens(text: str) -> int:
    if not text:
        return 0
    return max(1, len(text) // 4)


def _estimate_cost_usd(model: str, prompt_tokens: int, completion_tokens: int) -> float:
    rates = MODEL_COST_PER_1M_TOKENS.get(model, (0.0, 0.0))
    return (prompt_tokens * rates[0] + completion_tokens * rates[1]) / 1_000_000.0


class ProviderTelemetry:
    """Tracks per-provider call count, reliability, latency, token usage, and estimated cost."""

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.calls: int = 0
        self.successes: int = 0
        self.failures: int = 0
        self.total_latency_ms: float = 0.0
        self.prompt_tokens: int = 0
        self.completion_tokens: int = 0
        self.total_tokens: int = 0
        self.estimated_cost_usd: float = 0.0

    def record(
        self,
        latency_ms: float,
        *,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
        success: bool = True,
        model: str = "",
    ) -> None:
        self.calls += 1
        if success:
            self.successes += 1
        else:
            self.failures += 1
        self.total_latency_ms += max(0.0, float(latency_ms))
        pt = max(0, int(prompt_tokens))
        ct = max(0, int(completion_tokens))
        self.prompt_tokens += pt
        self.completion_tokens += ct
        self.total_tokens += pt + ct
        self.estimated_cost_usd += _estimate_cost_usd(model, pt, ct)

    @property
    def avg_latency_ms(self) -> float:
        return round(self.total_latency_ms / self.calls, 2) if self.calls else 0.0

    @property
    def success_rate(self) -> float:
        return round(self.successes / self.calls, 4) if self.calls else 0.0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "calls": self.calls,
            "successes": self.successes,
            "failures": self.failures,
            "success_rate": self.success_rate,
            "avg_latency_ms": self.avg_latency_ms,
            "total_latency_ms": round(self.total_latency_ms, 2),
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "total_tokens": self.total_tokens,
            "estimated_cost_usd": round(self.estimated_cost_usd, 6),
        }


@contextmanager
def llm_task_role(llm: Any, role: str):
    """Temporarily tag an LLM client with the active semantic role (e.g. judge, builder, qa_adversarial)."""
    sentinel = object()
    prev = getattr(llm, "_active_task_role", sentinel)
    try:
        setattr(llm, "_active_task_role", role)
        set_ok = True
    except Exception:
        set_ok = False
    try:
        yield
    finally:
        if set_ok:
            if prev is sentinel:
                try:
                    delattr(llm, "_active_task_role")
                except Exception:
                    pass
            else:
                try:
                    setattr(llm, "_active_task_role", prev)
                except Exception:
                    pass


@contextmanager
def llm_visual_attachments(llm: Any, image_paths: List[Path]):
    """Temporarily attach local PNG/JPG screenshots for multimodal QA inspection."""
    sentinel = object()
    prev = getattr(llm, "_active_images", sentinel)
    valid = [Path(p) for p in (image_paths or []) if Path(p).is_file()][:2]
    try:
        setattr(llm, "_active_images", valid)
        set_ok = True
    except Exception:
        set_ok = False
    try:
        yield
    finally:
        if set_ok:
            if prev is sentinel:
                try:
                    delattr(llm, "_active_images")
                except Exception:
                    pass
            else:
                try:
                    setattr(llm, "_active_images", prev)
                except Exception:
                    pass


class RateLimiter:
    """Simple RPM pacer to stay comfortably inside free-tier Gemini limits."""

    def __init__(self, rpm_limit: int) -> None:
        # rpm_limit <= 0 turns pacing off (local inference); cloud callers always pass >= 1
        self.min_interval = 60.0 / rpm_limit if rpm_limit > 0 else 0.0
        self._last_call_ts = 0.0

    def wait(self) -> None:
        if self.min_interval <= 0:
            return
        now = time.monotonic()
        elapsed = now - self._last_call_ts
        if self._last_call_ts > 0 and elapsed < self.min_interval:
            time.sleep(self.min_interval - elapsed)
        self._last_call_ts = time.monotonic()


class GeminiInteractionsClient:
    """Wrapper around google-genai >= 3.5.0 Interactions API with smart/fast routing."""

    can_see = True  # takes screenshots (llm_visual_attachments); the other providers get text only

    def __init__(
        self,
        *,
        api_key: str,
        model: str,
        fast_model: str,
        rpm_limit: int,
        daily_call_budget: int,
        state_store: StateStore,
        smart_model_daily_cap: int = 18,
        fallback_model: str = "",
        allow_fast_fallback: bool = True,
        retry_smart_transient: bool = False,
        name: str = "gemini",
        smart_cap_pacing_enabled: bool = True,
    ) -> None:
        if not api_key:
            raise ValueError("GEMINI_API_KEY is required for live Gemini calls (or use --mock-llm).")
        from google import genai
        from google.genai import types

        self.name = name
        self._client = genai.Client(
            api_key=api_key,
            http_options=types.HttpOptions(
                timeout=int(SMART_CALL_SECONDS * 1000),
                retry_options=types.HttpRetryOptions(attempts=1),
            ),
        )
        self.model = model
        self.fallback_model = (fallback_model or "").strip()
        self.fast_model = fast_model
        self.daily_call_budget = daily_call_budget
        self.smart_model_daily_cap = smart_model_daily_cap
        self.allow_fast_fallback = allow_fast_fallback
        self.retry_smart_transient = retry_smart_transient
        self.smart_cap_pacing_enabled = smart_cap_pacing_enabled
        self._active_task_role: str = ""
        self.state_store = state_store
        self.rate_limiter = RateLimiter(rpm_limit=rpm_limit)
        self.calls_made_in_run = 0
        self.model_usage: dict[str, int] = {}
        self.telemetry = ProviderTelemetry()
        self._billing_disabled: bool = False
        self._billing_disabled_reason: str = ""
        self._smart_exhausted: bool = False
        self._fallback_exhausted: bool = False
        self._smart_transient_failures: int = 0
        self._fallback_transient_failures: int = 0
        self.deadline = Deadline()

    def set_deadline(self, deadline: Deadline) -> None:
        self.deadline = deadline

    def _has_distinct_fallback(self) -> bool:
        return bool(
            self.fallback_model
            and self.fallback_model not in (self.model, self.fast_model)
            and not self._fallback_exhausted
        )

    def _select_model(self, fast: bool) -> str:
        if fast:
            return self.fast_model
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        company = self.state_store.load_company_state()
        smart_calls_today = company.smart_model_calls_today if company.llm_calls_date == today else 0
        if smart_calls_today >= self.smart_model_daily_cap:
            if not self.allow_fast_fallback:
                raise RuntimeError("Smart Gemini daily cap reached; deferring to next smart provider.")
            return self.fast_model
        # Batch 8 smart-cap pacing: reserve the tail of the daily smart cap
        # for judge/CEO/QA tasks; low-priority tasks use fast/next provider.
        if self.smart_cap_pacing_enabled and not smart_cap_allows(
                getattr(self, "_active_task_role", "") or "default",
                used_today=smart_calls_today, cap=self.smart_model_daily_cap):
            if not self.allow_fast_fallback:
                raise SmartCapPacingDeferred(
                    "Smart Gemini cap pacing reserve; deferring to next smart provider.")
            return self.fast_model
        if not self._smart_exhausted and self.model != self.fast_model:
            return self.model
        if self._has_distinct_fallback():
            return self.fallback_model
        if not self.allow_fast_fallback:
            raise RuntimeError("Smart Gemini models exhausted; deferring to next smart provider.")
        return self.fast_model

    def _consume_budget(self, chosen_model: str) -> None:
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        company = self.state_store.load_company_state()
        if company.llm_calls_date != today:
            company.llm_calls_date = today
            company.llm_calls_today = 0
            company.smart_model_calls_today = 0
            company.fast_model_calls_today = 0
        if company.llm_calls_today >= self.daily_call_budget:
            raise BudgetExceededError(
                f"Daily LLM call budget ({self.daily_call_budget}) reached for {today}."
            )
        company.llm_calls_today += 1
        if chosen_model == self.model and self.model != self.fast_model:
            company.smart_model_calls_today += 1
        else:
            company.fast_model_calls_today += 1
        self.state_store.save_company_state(company)
        self.calls_made_in_run += 1
        self.model_usage[chosen_model] = self.model_usage.get(chosen_model, 0) + 1

    def _record_fallback_swap(self, failed_model: str, target_model: str) -> None:
        company = self.state_store.load_company_state()
        if target_model == self.fast_model:
            if company.smart_model_calls_today > 0:
                company.smart_model_calls_today -= 1
            company.fast_model_calls_today += 1
            self.state_store.save_company_state(company)

        if self.model_usage.get(failed_model, 0) > 1:
            self.model_usage[failed_model] -= 1
        else:
            self.model_usage.pop(failed_model, None)
        self.model_usage[target_model] = self.model_usage.get(target_model, 0) + 1

    def _call_seconds(self, target_model: str) -> float:
        return SMART_CALL_SECONDS if target_model == self.model != self.fast_model else 30.0

    def _run_with_cascade(self, chosen_model: str, invoke_fn):
        try:
            result = self._call_with_retry(
                lambda: invoke_fn(chosen_model),
                allow_fallback=chosen_model != self.fast_model,
            )
            if chosen_model == self.model:
                self._smart_transient_failures = 0
            elif chosen_model == self.fallback_model:
                self._fallback_transient_failures = 0
            return result
        except SprintDeadlineExceeded:
            raise  # "deadline" is also a fallback marker: never cascade on the sprint's own limit
        except Exception as exc:
            if chosen_model == self.fast_model or not self._is_fallback_error(exc):
                raise

            if chosen_model == self.model:
                if self.retry_smart_transient and self._is_transient_only_error(exc):
                    self._smart_transient_failures += 1
                    if self._smart_transient_failures >= 2:
                        self._smart_exhausted = True
                else:
                    self._smart_exhausted = True
                if self._has_distinct_fallback():
                    logger.warning(
                        "Smart model %s failed (%s); falling back to mid-tier model %s.",
                        chosen_model,
                        exc,
                        self.fallback_model,
                    )
                    self._record_fallback_swap(chosen_model, self.fallback_model)
                    try:
                        fb_res = self._call_with_retry(
                            lambda: invoke_fn(self.fallback_model),
                            allow_fallback=True,
                        )
                        self._fallback_transient_failures = 0
                        return fb_res
                    except Exception as fb_exc:
                        if not self._is_fallback_error(fb_exc):
                            raise
                        if self.retry_smart_transient and self._is_transient_only_error(fb_exc):
                            self._fallback_transient_failures += 1
                            if self._fallback_transient_failures >= 2:
                                self._fallback_exhausted = True
                        else:
                            self._fallback_exhausted = True
                        if not self.allow_fast_fallback:
                            raise
                        logger.warning(
                            "Mid-tier model %s failed (%s); falling back to fast model %s.",
                            self.fallback_model,
                            fb_exc,
                            self.fast_model,
                        )
                        self._record_fallback_swap(self.fallback_model, self.fast_model)
                        return self._call_with_retry(
                            lambda: invoke_fn(self.fast_model),
                            allow_fallback=False,
                        )
            elif chosen_model == self.fallback_model:
                if self.retry_smart_transient and self._is_transient_only_error(exc):
                    self._fallback_transient_failures += 1
                    if self._fallback_transient_failures >= 2:
                        self._fallback_exhausted = True
                else:
                    self._fallback_exhausted = True

            if not self.allow_fast_fallback:
                raise

            logger.warning(
                "Model %s failed (%s); falling back to fast model %s.",
                chosen_model,
                exc,
                self.fast_model,
            )
            self._record_fallback_swap(chosen_model, self.fast_model)
            return self._call_with_retry(
                lambda: invoke_fn(self.fast_model),
                allow_fallback=False,
            )

    @staticmethod
    def _is_fallback_error(exc: Exception) -> bool:
        msg = f"{type(exc).__name__} {exc}".lower()
        return any(marker in msg for marker in _FALLBACK_ERROR_MARKERS)

    @staticmethod
    def _is_transient_only_error(exc: Exception) -> bool:
        msg = f"{type(exc).__name__} {exc}".lower()
        permanent = (
            "429",
            "quota",
            "resource_exhausted",
            "404",
            "not found",
            "unsupported",
            "permission",
            "invalid_argument",
        )
        transient = (
            "500",
            "502",
            "503",
            "504",
            "unavailable",
            "overloaded",
            "readtimeout",
            "timeout",
            "server disconnected",
            "disconnected",
            "remoteprotocol",
            "remoteprotocolerror",
            "connection",
            "reset",
            "eof",
        )
        return any(m in msg for m in transient) and not any(m in msg for m in permanent)

    def _call_with_retry(self, fn, *, allow_fallback: bool = False):
        max_attempts = 2 if (not allow_fallback or self.retry_smart_transient) else 1
        backoff = 2.0
        for attempt in range(max_attempts):
            self.deadline.call_budget(30.0)  # raises SprintDeadlineExceeded before starting a call
            self.rate_limiter.wait()
            try:
                return fn()
            except SprintDeadlineExceeded:
                raise
            except Exception as exc:
                if allow_fallback and self._is_fallback_error(exc):
                    if not (
                        self.retry_smart_transient
                        and self._is_transient_only_error(exc)
                        and attempt < max_attempts - 1
                    ):
                        raise
                msg = f"{type(exc).__name__} {exc}".lower()
                transient = any(
                    code in msg
                    for code in (
                        "429",
                        "500",
                        "502",
                        "503",
                        "504",
                        "rate",
                        "readtimeout",
                        "timeout",
                        "server disconnected",
                        "disconnected",
                        "connection",
                        "remoteprotocolerror",
                        "remoteprotocol",
                        "reset",
                        "eof",
                    )
                )
                if not transient or attempt >= max_attempts - 1 or not self.deadline.can_wait(backoff):
                    raise
                logger.warning("Transient Gemini error (attempt %d/%d): %s", attempt + 1, max_attempts, exc)
                time.sleep(backoff)
                backoff *= 2.0
        raise RuntimeError("Unreachable retry state")

    def generate_structured(
        self,
        *,
        system_instruction: str,
        prompt: str,
        response_model: Type[T],
        fast: bool = False,
    ) -> T:
        chosen_model = self._select_model(fast=fast)
        self._consume_budget(chosen_model)

        def _invoke(target_model: str) -> T:
            images = list(getattr(self, "_active_images", []) or [])
            input_payload: Any = prompt  # with screenshots: never without them, or it would describe what it never saw
            if images:
                parts: List[Dict[str, Any]] = [{"type": "text", "text": prompt}]
                for img_path in images[:2]:
                    try:
                        if img_path.is_file() and img_path.stat().st_size <= 2 * 1024 * 1024:
                            mime = "image/png" if img_path.suffix.lower() == ".png" else "image/jpeg"
                            b64 = base64.b64encode(img_path.read_bytes()).decode("ascii")
                            parts.append({"type": "image", "data": b64, "mime_type": mime})
                    except OSError:
                        continue
                if len(parts) == 1:
                    raise ValueError("no screenshot could be attached")
                input_payload = parts
            interaction = self._client.interactions.create(
                model=target_model,
                system_instruction=system_instruction,
                input=input_payload,
                store=False,
                timeout=self.deadline.call_budget(self._call_seconds(target_model)),
                response_format={
                    "type": "text",
                    "mime_type": "application/json",
                    "schema": response_model.model_json_schema(),
                },
            )
            return response_model.model_validate_json(interaction.output_text)

        t0 = time.perf_counter()
        try:
            result = self._run_with_cascade(chosen_model, _invoke)
        except Exception:
            self.telemetry.record(
                (time.perf_counter() - t0) * 1000.0,
                prompt_tokens=_estimate_tokens(system_instruction) + _estimate_tokens(prompt),
                completion_tokens=0,
                success=False,
                model=chosen_model,
            )
            raise
        out_text = result.model_dump_json() if isinstance(result, BaseModel) else str(result)
        self.telemetry.record(
            (time.perf_counter() - t0) * 1000.0,
            prompt_tokens=_estimate_tokens(system_instruction) + _estimate_tokens(prompt),
            completion_tokens=_estimate_tokens(out_text),
            success=True,
            model=chosen_model,
        )
        return result

    def generate_grounded_text(
        self,
        *,
        system_instruction: str,
        prompt: str,
        use_search: bool = True,
        fast: bool = False,
    ) -> str:
        chosen_model = self._select_model(fast=fast)
        self._consume_budget(chosen_model)
        tools = [{"type": "google_search"}] if use_search else None

        def _invoke(target_model: str) -> str:
            kwargs: Dict[str, Any] = {
                "model": target_model,
                "system_instruction": system_instruction,
                "input": prompt,
                "store": False,
                "timeout": self.deadline.call_budget(self._call_seconds(target_model)),
            }
            if tools:
                kwargs["tools"] = tools
            interaction = self._client.interactions.create(**kwargs)
            return interaction.output_text or ""

        t0 = time.perf_counter()
        try:
            text = self._run_with_cascade(chosen_model, _invoke)
        except Exception:
            self.telemetry.record(
                (time.perf_counter() - t0) * 1000.0,
                prompt_tokens=_estimate_tokens(system_instruction) + _estimate_tokens(prompt),
                completion_tokens=0,
                success=False,
                model=chosen_model,
            )
            raise
        self.telemetry.record(
            (time.perf_counter() - t0) * 1000.0,
            prompt_tokens=_estimate_tokens(system_instruction) + _estimate_tokens(prompt),
            completion_tokens=_estimate_tokens(text),
            success=True,
            model=chosen_model,
        )
        return text


_RICH_HTML_APP = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Freelance Runway &amp; Pricing Calculator Pro</title>
  <style>
    :root { --bg: #0f172a; --panel: #1e293b; --accent: #38bdf8; --text: #f8fafc; --muted: #94a3b8; }
    * { box-sizing: border-box; }
    body { margin: 0; font-family: system-ui, -apple-system, sans-serif; background: var(--bg); color: var(--text); padding: 2rem 1rem; }
    .container { max-width: 820px; margin: 0 auto; background: var(--panel); padding: 2rem; border-radius: 14px; border: 1px solid #334155; }
    h1 { margin-top: 0; font-size: 1.75rem; }
    .subtitle { color: var(--muted); margin-bottom: 1.5rem; }
    .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 1rem; }
    label { display: block; font-size: 0.875rem; color: var(--muted); margin-bottom: 0.25rem; }
    input, select { width: 100%; padding: 0.65rem 0.75rem; border-radius: 8px; border: 1px solid #475569; background: #0f172a; color: var(--text); }
    .actions { display: flex; flex-wrap: wrap; gap: 0.75rem; margin-top: 1.25rem; }
    button { padding: 0.65rem 1.1rem; border-radius: 8px; border: none; font-weight: 600; cursor: pointer; background: var(--accent); color: #0f172a; }
    button.secondary { background: #334155; color: var(--text); }
    .results { margin-top: 1.5rem; padding: 1.25rem; border-radius: 10px; background: #0f172a; border: 1px solid #334155; }
    .metric { font-size: 1.4rem; font-weight: 700; color: var(--accent); }
    table { width: 100%; border-collapse: collapse; margin-top: 1rem; font-size: 0.9rem; }
    th, td { text-align: left; padding: 0.5rem; border-bottom: 1px solid #334155; }
  </style>
</head>
<body>
  <main class="container">
    <h1>Freelance Runway &amp; Pricing Calculator Pro</h1>
    <p class="subtitle">Offline-first rate, tax-buffer, and runway planner with local persistence and CSV/JSON export.</p>
    <div class="grid">
      <div>
        <label for="exp">Monthly Living &amp; Business Expenses ($)</label>
        <input id="exp" type="number" min="0" value="4000" placeholder="e.g. 5000" />
      </div>
      <div>
        <label for="hrs">Billable Hours per Month</label>
        <input id="hrs" type="number" min="1" value="100" placeholder="e.g. 100" />
      </div>
      <div>
        <label for="income">Target Income ($)</label>
        <input id="income" type="number" min="0" value="5000" placeholder="e.g. 6000" />
      </div>
      <div>
        <label for="tax">Tax &amp; Safety Buffer (%)</label>
        <input id="tax" type="number" min="0" max="75" value="30" placeholder="e.g. 30" />
      </div>
      <div>
        <label for="savings">Bank Balance ($)</label>
        <input id="savings" type="number" min="0" value="18000" placeholder="e.g. 18000" />
      </div>
    </div>
    <div class="actions">
      <button type="button" id="calcBtn">Calculate &amp; Save Scenario</button>
      <button type="button" class="secondary" id="csvBtn">Export CSV</button>
      <button type="button" class="secondary" id="jsonBtn">Export JSON</button>
    </div>
    <section class="results" aria-live="polite">
      <div class="metric" id="rateOut">Minimum Hourly Rate: $57.14</div>
      <p id="runwayOut">Estimated Cash Runway: 4.5 months</p>
      <table>
        <thead><tr><th>Scenario</th><th>Hourly Rate</th><th>Monthly Gross</th><th>Runway</th></tr></thead>
        <tbody id="historyBody"></tbody>
      </table>
    </section>
  </main>
  <script>
    const STORAGE_KEY = "avc_freelance_runway_scenarios_v1";
    const expEl = document.getElementById("exp");
    const hrsEl = document.getElementById("hrs");
    const taxEl = document.getElementById("tax");
    const savEl = document.getElementById("savings");
    const incomeEl = document.getElementById("income");
    const rateOut = document.getElementById("rateOut");
    const runwayOut = document.getElementById("runwayOut");
    const historyBody = document.getElementById("historyBody");

    function loadScenarios() {
      try {
        return JSON.parse(localStorage.getItem(STORAGE_KEY) || "[]");
      } catch (err) {
        return [];
      }
    }

    function saveScenarios(items) {
      localStorage.setItem(STORAGE_KEY, JSON.stringify(items.slice(-10)));
    }

    function computeMetrics() {
      const expenses = Math.max(0, Number(expEl.value) || 0);
      const hours = Math.max(1, Number(hrsEl.value) || 1);
      const taxPct = Math.min(75, Math.max(0, Number(taxEl.value) || 0)) / 100;
      const savings = Math.max(0, Number(savEl.value) || 0);
      const grossNeeded = Math.max(expenses / Math.max(0.1, 1 - taxPct),
        Math.max(0, Number(incomeEl.value) || 0));
      const hourlyRate = grossNeeded / hours;
      const runwayMonths = expenses > 0 ? savings / expenses : 0;
      return { expenses, hours, taxPct, savings, grossNeeded, hourlyRate, runwayMonths };
    }

    function renderHistory() {
      const items = loadScenarios();
      historyBody.innerHTML = items.map((item, idx) =>
        `<tr><td>#${idx + 1}</td><td>$${item.hourlyRate.toFixed(2)}/hr</td><td>$${item.grossNeeded.toFixed(0)}</td><td>${item.runwayMonths.toFixed(1)} mo</td></tr>`
      ).join("");
    }

    function calculate(persist) {
      const m = computeMetrics();
      rateOut.textContent = `Minimum Hourly Rate: $${m.hourlyRate.toFixed(2)}`;
      runwayOut.textContent = `Estimated Cash Runway: ${m.runwayMonths.toFixed(1)} months (Target Gross: $${m.grossNeeded.toFixed(0)}/mo)`;
      if (persist) {
        const items = loadScenarios();
        items.push({ ...m, savedAt: new Date().toISOString() });
        saveScenarios(items);
        renderHistory();
      }
    }

    function triggerDownload(filename, content, mimeType) {
      const blob = new Blob([content], { type: mimeType });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = filename;
      document.body.appendChild(a);
      a.click();
      document.body.removeChild(a);
      URL.revokeObjectURL(url);
    }

    document.getElementById("calcBtn").addEventListener("click", () => calculate(true));
    document.getElementById("csvBtn").addEventListener("click", () => {
      const m = computeMetrics();
      const csv = "expenses,hours,tax_pct,gross_needed,hourly_rate,runway_months\\n" +
        `${m.expenses},${m.hours},${(m.taxPct * 100).toFixed(0)},${m.grossNeeded.toFixed(2)},${m.hourlyRate.toFixed(2)},${m.runwayMonths.toFixed(2)}\\n`;
      triggerDownload("freelance-rate-plan.csv", csv, "text/csv;charset=utf-8");
    });
    document.getElementById("jsonBtn").addEventListener("click", () => {
      const payload = { current: computeMetrics(), savedScenarios: loadScenarios() };
      triggerDownload("freelance-rate-plan.json", JSON.stringify(payload, null, 2), "application/json");
    });

    calculate(false);
    renderHistory();
  </script>
</body>
</html>"""

_RICH_GUIDE_MD = """# Freelance Runway & Pricing Playbook

## 1. Never Price From Gross Salary
Most independent builders divide their target take-home pay by 160 hours and wonder why margins vanish. Realistically, only 55% to 65% of your work week is billable once you account for proposals, bookkeeping, client comms, and maintenance.

## 2. Build a 30% Tax & Buffer Floor
Always reserve 25% to 35% of gross revenue for income taxes, self-employment contributions, software subscriptions, and equipment replacement before calculating net runway.

## 3. How to Use the Calculator (`index.html`)
1. Open `index.html` in any modern browser—everything runs 100% offline with zero external dependencies.
2. Enter your monthly expenses, realistic billable hours, tax buffer percentage, and current cash savings.
3. Click **Calculate & Save Scenario** to store comparisons in `localStorage`.
4. Use **Export CSV** or **Export JSON** to archive snapshots for quarterly reviews or client proposals.

## 4. Retainer & Value-Pricing Tiers
- **Starter Retainer**: 1.2x your minimum sustainable hourly rate for predictable 20+ hr/mo commitments.
- **Priority Sprint**: 1.5x rate for fixed-scope 1-week turnarounds.
- **Emergency / Rush**: 2.0x rate for weekend or 48-hour delivery.
"""

_DATA_JS_TEMPLATES = """window.AVC_TEMPLATES = [
  { id: "tpl-01", name: "Solo SaaS Founder", expenses: 4500, hours: 90, tax: 30, savings: 27000 },
  { id: "tpl-02", name: "Fractional CTO", expenses: 8000, hours: 80, tax: 35, savings: 48000 },
  { id: "tpl-03", name: "Frontend Contractor", expenses: 3800, hours: 110, tax: 28, savings: 15200 },
  { id: "tpl-04", name: "Product Designer", expenses: 4200, hours: 100, tax: 30, savings: 21000 },
  { id: "tpl-05", name: "AI Automation Consultant", expenses: 5200, hours: 85, tax: 32, savings: 31200 },
  { id: "tpl-06", name: "Technical Writer", expenses: 3200, hours: 105, tax: 25, savings: 12800 },
  { id: "tpl-07", name: "DevOps Retainer", expenses: 6000, hours: 95, tax: 32, savings: 36000 },
  { id: "tpl-08", name: "No-Code Agency", expenses: 5500, hours: 100, tax: 30, savings: 22000 },
  { id: "tpl-09", name: "Indie Mobile Dev", expenses: 4000, hours: 95, tax: 28, savings: 20000 },
  { id: "tpl-10", name: "Growth & SEO Advisor", expenses: 4600, hours: 90, tax: 30, savings: 18400 }
];
"""

_STYLES_CSS = """:root { --bg: #0f172a; --panel: #1e293b; --accent: #38bdf8; --text: #f8fafc; }
body { margin: 0; font-family: system-ui, sans-serif; background: var(--bg); color: var(--text); padding: 2rem; }
.card { max-width: 820px; margin: 0 auto; background: var(--panel); padding: 1.75rem; border-radius: 12px; }
input, select, button { padding: 0.65rem; border-radius: 8px; border: 1px solid #334155; }
button { background: var(--accent); color: #0f172a; font-weight: 700; cursor: pointer; }
"""

_APP_JS = """(function () {
  const KEY = "avc_multi_file_state_v1";
  function loadState() {
    try { return JSON.parse(localStorage.getItem(KEY) || "{}"); } catch (e) { return {}; }
  }
  function saveState(state) {
    localStorage.setItem(KEY, JSON.stringify(state));
  }
  function downloadFile(name, content, type) {
    const blob = new Blob([content], { type });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = name;
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    URL.revokeObjectURL(url);
  }
  function inputs() {
    return { expenses: Number(document.getElementById("exp").value), hours: Number(document.getElementById("hrs").value) };
  }
  document.getElementById("calc").addEventListener("click", function () {
    var balance = Number(document.getElementById("balance").value);
    var income = Number(document.getElementById("income").value);
    var v = inputs();
    var runway = v.expenses > 0 ? balance / v.expenses : 0;
    var rate = v.hours > 0 ? income / v.hours : 0;
    document.getElementById("runwayOut").textContent = "Runway: " + runway.toFixed(1) + " months";
    document.getElementById("rateOut").textContent = "Suggested hourly rate: " + rate.toFixed(2) + " per hour";
    saveState({ balance: balance, income: income, expenses: v.expenses, hours: v.hours, runway: runway, rate: rate });
  });
  document.getElementById("exportCsv").addEventListener("click", function () {
    const v = inputs();
    saveState(v);
    downloadFile("runway.csv", "expenses,hours\\n" + v.expenses + "," + v.hours + "\\n", "text/csv");
  });
  document.getElementById("exportJson").addEventListener("click", function () {
    saveState(inputs());
    downloadFile("runway.json", JSON.stringify(inputs(), null, 2), "application/json");
  });
  window.AVCApp = { loadState, saveState, downloadFile };
})();
"""

_MULTI_INDEX_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Freelance Runway &amp; Pricing Suite</title>
  <link rel="stylesheet" href="styles.css" />
</head>
<body>
  <main class="card">
    <h1>Freelance Runway &amp; Pricing Suite</h1>
    <label for="balance">Bank Balance ($)</label>
    <input id="balance" type="number" value="12000" placeholder="e.g. 12000" />
    <label for="exp">Monthly Expenses ($)</label>
    <input id="exp" type="number" value="4000" placeholder="e.g. 5000" />
    <label for="income">Target Income ($)</label>
    <input id="income" type="number" value="6000" placeholder="e.g. 6000" />
    <label for="hrs">Billable Hours</label>
    <input id="hrs" type="number" value="100" placeholder="e.g. 100" />
    <button id="calc" type="button">Calculate</button>
    <p id="runwayOut"></p>
    <p id="rateOut"></p>
    <button id="exportCsv" type="button">Export CSV</button>
    <button id="exportJson" type="button">Export JSON</button>
  </main>
  <script src="data.js"></script>
  <script src="app.js"></script>
</body>
</html>
"""

_WILDCARD_INDEX_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Neon Pulse Circuit — Interactive Logic &amp; Rhythm Game</title>
  <link rel="stylesheet" href="styles.css" />
</head>
<body>
  <main class="shell">
    <header class="hud">
      <div>
        <h1>Neon Pulse Circuit</h1>
        <p class="sub">Match the target frequency sequence before the buffer overflows.</p>
      </div>
      <div class="stats">
        <span class="pill">Score: <strong id="scoreVal">0</strong></span>
        <span class="pill">Streak: <strong id="streakVal">0</strong></span>
        <span class="pill">Level: <strong id="levelVal">1</strong></span>
      </div>
    </header>
    <section class="controls">
      <label>Player Callsign
        <input id="callsignInput" type="text" placeholder="Enter pilot callsign" />
      </label>
      <label>Circuit Mode
        <select id="modeSelect"></select>
      </label>
      <button id="startBtn" type="button">Start Pulse</button>
      <button id="resetBtn" type="button">Reset Board</button>
    </section>
    <section id="board" class="board" aria-label="Circuit Pads"></section>
    <section class="status-panel">
      <p id="statusText">Press Start Pulse to begin the circuit challenge.</p>
      <ul id="logList"></ul>
    </section>
  </main>
  <script src="data.js"></script>
  <script src="app.js"></script>
</body>
</html>
"""

_WILDCARD_STYLES_CSS = """:root { --bg: #070b14; --panel: #111827; --accent: #38bdf8; --pulse: #a855f7; --text: #f8fafc; }
* { box-sizing: border-box; }
body { margin: 0; font-family: system-ui, -apple-system, sans-serif; background: var(--bg); color: var(--text); }
.shell { max-width: 900px; margin: 24px auto; padding: 20px; }
.hud { display: flex; justify-content: space-between; align-items: center; gap: 16px; flex-wrap: wrap; margin-bottom: 18px; }
.sub { color: #94a3b8; margin: 4px 0 0; }
.stats { display: flex; gap: 10px; flex-wrap: wrap; }
.pill { background: var(--panel); border: 1px solid #263248; padding: 6px 12px; border-radius: 999px; font-size: 0.9rem; }
.controls { display: flex; gap: 12px; align-items: end; flex-wrap: wrap; background: var(--panel); padding: 14px; border-radius: 12px; border: 1px solid #263248; margin-bottom: 18px; }
.controls label { display: flex; flex-direction: column; gap: 6px; font-size: 0.85rem; color: #cbd5e1; }
input, select { padding: 8px 10px; border-radius: 8px; border: 1px solid #334155; background: #0f172a; color: var(--text); }
button { padding: 9px 16px; border: 0; border-radius: 8px; background: linear-gradient(135deg, var(--accent), var(--pulse)); color: #070b14; font-weight: 700; cursor: pointer; }
.board { display: grid; grid-template-columns: repeat(4, minmax(70px, 1fr)); gap: 12px; margin-bottom: 18px; }
.pad { padding: 26px 12px; border-radius: 12px; border: 1px solid #334155; background: #1e293b; color: var(--text); font-weight: 700; font-size: 1rem; cursor: pointer; transition: transform 0.12s ease; }
.pad.active { background: var(--accent); color: #070b14; transform: scale(1.03); }
.status-panel { background: var(--panel); border: 1px solid #263248; border-radius: 12px; padding: 14px; }
#logList { margin: 8px 0 0; padding-left: 18px; color: #94a3b8; font-size: 0.88rem; }
"""

_WILDCARD_DATA_JS = """window.CIRCUIT_MODES = [
  { id: "chill", name: "Chill Synth (4 Nodes)", padCount: 4, basePoints: 100 },
  { id: "arcade", name: "Arcade Overdrive (8 Nodes)", padCount: 8, basePoints: 200 },
  { id: "quantum", name: "Quantum Grid (12 Nodes)", padCount: 12, basePoints: 350 }
];
window.CIRCUIT_LABELS = ["ALPHA", "BETA", "GAMMA", "DELTA", "EPSILON", "ZETA", "ETA", "THETA", "IOTA", "KAPPA", "LAMBDA", "OMEGA"];
"""

_WILDCARD_APP_JS = """(function () {
  var state = { score: 0, streak: 0, level: 1, targetIndex: 0, running: false };
  var scoreEl = document.getElementById("scoreVal");
  var streakEl = document.getElementById("streakVal");
  var levelEl = document.getElementById("levelVal");
  var statusEl = document.getElementById("statusText");
  var modeEl = document.getElementById("modeSelect");
  var boardEl = document.getElementById("board");
  var logEl = document.getElementById("logList");
  var callsignEl = document.getElementById("callsignInput");

  function getMode() {
    var modes = window.CIRCUIT_MODES || [];
    var idx = modeEl ? modeEl.selectedIndex : 0;
    return modes[idx >= 0 ? idx : 0] || { id: "chill", name: "Chill Synth", padCount: 4, basePoints: 100 };
  }

  function renderHud() {
    if (scoreEl) scoreEl.textContent = String(state.score);
    if (streakEl) streakEl.textContent = String(state.streak);
    if (levelEl) levelEl.textContent = String(state.level);
  }

  function appendLog(msg) {
    if (!logEl) return;
    var li = document.createElement("li");
    li.textContent = msg;
    logEl.insertBefore(li, logEl.firstChild);
    while (logEl.children.length > 5) {
      logEl.removeChild(logEl.lastChild);
    }
  }

  function pickNextTarget() {
    var mode = getMode();
    state.targetIndex = Math.floor(Math.random() * mode.padCount);
    var pads = boardEl ? boardEl.querySelectorAll(".pad") : [];
    for (var i = 0; i < pads.length; i++) {
      pads[i].classList.toggle("active", i === state.targetIndex);
    }
  }

  function renderBoard() {
    if (!boardEl) return;
    var mode = getMode();
    var labels = window.CIRCUIT_LABELS || [];
    boardEl.innerHTML = "";
    for (var i = 0; i < mode.padCount; i++) {
      (function (padIdx) {
        var btn = document.createElement("button");
        btn.type = "button";
        btn.className = "pad";
        btn.textContent = labels[padIdx] || ("NODE-" + (padIdx + 1));
        btn.addEventListener("click", function () {
          if (!state.running) {
            if (statusEl) statusEl.textContent = "Click Start Pulse to activate the circuit.";
            return;
          }
          if (padIdx === state.targetIndex) {
            state.streak += 1;
            state.score += mode.basePoints + state.streak * 15;
            state.level = 1 + Math.floor(state.streak / 4);
            var pilot = (callsignEl && callsignEl.value.trim()) || "Pilot";
            if (statusEl) statusEl.textContent = pilot + " hit " + btn.textContent + "! Keep the streak alive.";
            appendLog(pilot + " scored +" + mode.basePoints + " on " + btn.textContent);
            pickNextTarget();
          } else {
            state.streak = 0;
            if (statusEl) statusEl.textContent = "Circuit miss on " + btn.textContent + ". Streak reset.";
            appendLog("Missed target node.");
          }
          renderHud();
        });
        boardEl.appendChild(btn);
      })(i);
    }
  }

  if (modeEl && window.CIRCUIT_MODES) {
    window.CIRCUIT_MODES.forEach(function (m) {
      var opt = document.createElement("option");
      opt.value = m.id;
      opt.textContent = m.name;
      modeEl.appendChild(opt);
    });
    modeEl.addEventListener("change", function () {
      renderBoard();
      if (state.running) pickNextTarget();
    });
  }

  var startBtn = document.getElementById("startBtn");
  if (startBtn) {
    startBtn.addEventListener("click", function () {
      state.running = true;
      pickNextTarget();
      if (statusEl) statusEl.textContent = "Circuit live! Click the highlighted node.";
    });
  }

  var resetBtn = document.getElementById("resetBtn");
  if (resetBtn) {
    resetBtn.addEventListener("click", function () {
      state.score = 0;
      state.streak = 0;
      state.level = 1;
      state.running = false;
      renderBoard();
      renderHud();
      if (statusEl) statusEl.textContent = "Board reset. Press Start Pulse to begin.";
    });
  }

  renderBoard();
  renderHud();
})();
"""


def _adapt_payload_for_model(response_model: Type[BaseModel], candidates: Dict[str, Any]) -> Dict[str, Any]:
    """Adapt candidate dict keys to match response_model.model_fields cleanly."""
    fields = getattr(response_model, "model_fields", {})
    if not fields:
        return candidates
    adapted: Dict[str, Any] = {}
    for field_name, field_info in fields.items():
        if field_name in candidates:
            value = candidates[field_name]
            # Handle files field if schema expects list instead of dict
            if field_name == "files" and isinstance(value, dict):
                ann_str = str(field_info.annotation).lower()
                if "list" in ann_str:
                    value = [{"path": k, "filename": k, "content": v} for k, v in value.items()]
            adapted[field_name] = value
        elif field_info.is_required():
            ann_str = str(field_info.annotation).lower()
            if "int" in ann_str:
                adapted[field_name] = 0
            elif "float" in ann_str:
                adapted[field_name] = 0.0
            elif "bool" in ann_str:
                adapted[field_name] = True
            elif "list" in ann_str:
                adapted[field_name] = []
            elif "dict" in ann_str:
                adapted[field_name] = {}
            else:
                adapted[field_name] = f"Mock {field_name}"
    return adapted


MOCK_PRODUCT_CAPABILITIES = [
    "calculates a freelancer's monthly runway from bank balance and expenses",
    "suggests an hourly rate from target income and billable hours",
]


class MockLLMClient:
    """Deterministic offline LLM client for --mock-llm runs and pytest."""

    def __init__(
        self,
        *,
        qa_approve: bool = True,
        qa_score: int = 88,
        preferred_venture_type: str = "digital_product",
        force_action: str | None = None,
        qa_results_sequence: list[dict] | None = None,
        initial_bad_html: bool = False,
        decision_overrides: dict | None = None,
        self_improve_files: dict[str, str] | None = None,
        self_improve_sequence: list[dict[str, str]] | None = None,
    ) -> None:
        self.qa_approve = qa_approve
        self.qa_score = qa_score
        self.preferred_venture_type = preferred_venture_type
        self.force_action = force_action
        self.qa_results_sequence = list(qa_results_sequence) if qa_results_sequence else None
        self.initial_bad_html = initial_bad_html
        self.decision_overrides = dict(decision_overrides) if decision_overrides else None
        self.self_improve_files = dict(self_improve_files) if self_improve_files else None
        self.self_improve_sequence = list(self_improve_sequence) if self_improve_sequence else None
        self.calls_made_in_run = 0
        self.model_usage: dict[str, int] = {}
        self.telemetry = ProviderTelemetry()
        self._billing_disabled: bool = False
        self._billing_disabled_reason: str = ""
        self._qa_index = 0
        self._html_build_count = 0
        self._self_improve_index = 0

    def _record_usage(
        self,
        fast: bool,
        *,
        prompt_text: str = "",
        output_text: str = "",
        latency_ms: float = 0.5,
    ) -> None:
        self.calls_made_in_run += 1
        model_name = "mock-fast" if fast else "mock-smart"
        self.model_usage[model_name] = self.model_usage.get(model_name, 0) + 1
        self.telemetry.record(
            latency_ms,
            prompt_tokens=_estimate_tokens(prompt_text) if prompt_text else 32,
            completion_tokens=_estimate_tokens(output_text) if output_text else 32,
            success=True,
            model=model_name,
        )

    def generate_grounded_text(
        self,
        *,
        system_instruction: str,
        prompt: str,
        use_search: bool = True,
        fast: bool = False,
    ) -> str:
        self._record_usage(fast=fast)
        return (
            "Market Signal Brief:\n"
            "1. Solo founders & indie creators actively buy lightweight, offline-first HTML/JS "
            "productivity calculators and Notion/CSV companion packs ($9-$19).\n"
            "2. Short-form vertical tech/productivity explainers (<45s) perform well for top-of-funnel.\n"
            "Recommendation: Ship a high-utility micro-product first for immediate Lemon Squeezy revenue."
        )

    def generate_structured(
        self,
        *,
        system_instruction: str,
        prompt: str,
        response_model: Type[T],
        fast: bool = False,
    ) -> T:
        self._record_usage(fast=fast)
        name = response_model.__name__

        if name == "ResearchPlan":
            return response_model.model_validate(
                {"audiences": ["freelance designers"], "why": "Mock choice (offline run).", "subreddits": ["freelance"],
                 "plugin_searches": ["invoice"]})

        if name == "ResearchBrief":
            if self.preferred_venture_type == "wildcard_experiment":
                return response_model.model_validate(
                    {
                        "summary": "High viral potential for browser-based rhythm & logic micro-games with sponsor/tip hooks.",
                        "top_opportunity": "Neon Pulse Circuit — Interactive HTML5 Rhythm & Logic Game",
                        "recommended_venture_type": "wildcard_experiment",
                        "target_audience": "Indie game players, synthwave fans, and casual browser gamers",
                        "estimated_price_cents": 0,
                        "pain_quotes": [
                            {"source_id": "hn-9003", "sentence_id": "hn-9003#s2", "why_unmet_need": "wants a short browser game", "demand_type": "unresolved_problem"},
                            {"source_id": "hn-9004", "sentence_id": "hn-9004#s2", "why_unmet_need": "wants a rhythm game that works offline", "demand_type": "unresolved_problem"},
                        ],
                        "competitors": [
                            {"name": "Rhythm Doctor", "url": "https://rhythmdr.com/", "claimed_price": "$15"}
                        ],
                        "differentiator": "Free in-browser, no install, 2-minute sessions.",
                    }
                )
            return response_model.model_validate(
                {
                    "summary": "High demand for lightweight developer & creator ROI calculators.",
                    "top_opportunity": "Freelance Pricing & Runway Calculator Pack",
                    "recommended_venture_type": self.preferred_venture_type,
                    "target_audience": "Freelance developers and solo SaaS founders",
                    "estimated_price_cents": 1200,
                    "pain_quotes": [
                        {"source_id": "hn-9001", "sentence_id": "hn-9001#s2", "why_unmet_need": "cannot work out what to charge", "demand_type": "unresolved_problem"},
                        {"source_id": "hn-9002", "sentence_id": "hn-9002#s2", "why_unmet_need": "wants a runway tracker", "demand_type": "unresolved_problem"},
                    ],
                    "competitors": [
                        {"name": "Bonsai", "url": "https://www.hellobonsai.com/pricing", "claimed_price": "$21/month"}
                    ],
                    "differentiator": "One-time price, works offline, no account.",
                }
            )

        if name == "ProductFitVerdict":
            sid = re.search(r"^Source id: (\S+)", prompt, flags=re.MULTILINE)
            said = re.search(r"^Verified sentence: (.*)$", prompt, flags=re.MULTILINE)
            first = re.search(r"^1\. (.*)$", prompt, flags=re.MULTILINE)
            sentence = said.group(1) if said else ""
            return response_model.model_validate(
                {"source_id": sid.group(1) if sid else "", "sentence_evidence": sentence,
                 "author_problem": "Mock problem (offline run).", "verdict": "directly_solves",
                 # mock only: names the capability and the sentence, so it passes the gate's form checks
                 "citations": [{"number": 1, "how_it_solves": f"{first.group(1) if first else ''}, for: {sentence}"}],
                 "explanation": "Mock fit (offline run)."}
            )

        if name == "ProblemMatchJudgement":
            # each block: "[id] post title: ..." then "Cited sentence: <exact sentence as JSON>"; evidence = sentence
            ids = re.findall(r"^\[([^\]\s]+#[^\]\s]+)\] post title: ", prompt, flags=re.MULTILINE)
            rows = list(zip(ids, re.findall(r"^Cited sentence: (\".*\")$", prompt, flags=re.MULTILINE)))
            return response_model.model_validate(
                {
                    "authors": [
                        # mock only: task and wanted result read from that author's own sentence, as the gate requires
                        {"sentence_id": i, "evidence": json.loads(q), "actor": "mock actor", "task": json.loads(q),
                         "desired_outcome": json.loads(q), "obstacle": "mock obstacle", "manifestation": "mock case"}
                        for i, q in rows
                    ],
                    "same_task": "yes", "same_desired_outcome": "yes", "same_obstacle": "yes",
                    "relation": "same_specific_need",
                    "shared_problem": "Mock shared problem (offline run).",
                    "authors_with_shared_need": [i for i, _ in rows],
                }
            )

        if name == "SourceQualification":
            sid = re.search(r"^Source id: (\S+)", prompt, flags=re.MULTILINE)
            sentence = re.search(r"^Cited sentence: (.*)$", prompt, flags=re.MULTILINE)
            text = sentence.group(1) if sentence else ""
            return response_model.model_validate(
                {"source_id": sid.group(1) if sid else "", "built_or_offers_evidence": "", "solved_evidence": "",
                 "affected": "the_author", "specificity": "concrete_task_blocked", "kind": "own_unresolved_problem", "experience_evidence": text,
                 "actor": "mock author", "task": "mock task", "obstacle": "mock obstacle", "desired_outcome": "mock outcome"}
            )

        if name == "DebateTurn":
            role = "CEO"
            matched_core = False
            for candidate in ("RESEARCHER", "BUILDER", "GROWTH", "QA_CRITIC", "CEO"):
                if candidate in system_instruction.upper():
                    role = candidate
                    matched_core = True
                    break
            if not matched_core:  # hired specialist: its name is in the fenced role brief of the prompt
                match = re.search(r"^Name: ([A-Za-z0-9_-]{1,40})", prompt, flags=re.MULTILINE)
                if match:
                    role = match.group(1)
            return response_model.model_validate(
                {
                    "summary": f"{role} reviewed the market brief and active portfolio.",
                    "proposal_or_critique": (
                        f"As {role}, I recommend shipping a polished, self-contained deliverable "
                        "that passes automated validation and can be listed immediately."
                    ),
                    "recommended_action": "launch_venture",
                }
            )

        if name == "BoardroomDecision":
            action = self.force_action or "launch_venture"
            if self.decision_overrides:
                base_payload: Dict[str, Any] = {
                    "action": action,
                    "venture_type": None,
                    "target_venture_id": None,
                    "title": "",
                    "thesis": "",
                    "price_cents": 0,
                    "spend_vendor": None,
                    "spend_amount_cents": 0,
                    "spend_purpose": "",
                    "rationale": "Mock decision override.",
                    "product_capabilities": list(MOCK_PRODUCT_CAPABILITIES),
                }
                base_payload.update(self.decision_overrides)
                return response_model.model_validate(base_payload)
            if action == "self_improve":
                return response_model.model_validate(
                    {
                        "action": "self_improve",
                        "venture_type": None,
                        "target_venture_id": None,
                        "title": "",
                        "thesis": "",
                        "price_cents": 0,
                        "improve_title": "Add Keyword Opportunity Scorer Tool",
                        "improve_goal": "Create a reusable keyword opportunity scoring utility with unit tests.",
                        "improve_target_files": ["src/avc/tools/keyword_scorer.py", "tests/test_keyword_scorer.py"],
                        "rationale": "Team needs deterministic keyword scoring without extra LLM calls.",
                    }
                )
            if action == "request_deep_think":
                return response_model.model_validate(
                    {
                        "action": "request_deep_think",
                        "venture_type": None,
                        "target_venture_id": None,
                        "title": "",
                        "thesis": "",
                        "price_cents": 0,
                        "deep_think_prompt": "Analyze why recent micro-products stalled and design a high-conversion funnel.",
                        "deep_think_context": "Portfolio has $0 revenue; need deeper architectural and pricing synthesis.",
                        "rationale": "Complex strategy synthesis benefits from Colab local 32B deep-think burst.",
                    }
                )
            if action == "request_human_help":
                return response_model.model_validate(
                    {
                        "action": "request_human_help",
                        "venture_type": None,
                        "target_venture_id": None,
                        "title": "",
                        "thesis": "",
                        "price_cents": 0,
                        "spend_vendor": None,
                        "spend_amount_cents": 0,
                        "spend_purpose": "",
                        "help_category": "api_key",
                        "help_title": "Connect Lemon Squeezy Storefront Keys",
                        "help_why": "Storefront payouts require human identity/tax verification.",
                        "help_instructions": "Add LEMONSQUEEZY_API_KEY and LEMONSQUEEZY_STORE_ID to GitHub Secrets, then reply /resolve.",
                        "help_required_secrets": ["LEMONSQUEEZY_API_KEY", "LEMONSQUEEZY_STORE_ID"],
                        "rationale": "Cannot create payout-enabled storefront without owner verification.",
                    }
                )
            if self.preferred_venture_type == "short_video":
                title = "60-Second Freelance Pricing Breakdown"  # on the mock brief's topic, or launch is refused
            elif self.preferred_venture_type == "wildcard_experiment":
                title = "Neon Pulse Circuit — Interactive HTML5 Rhythm & Logic Game"
            else:
                title = "Freelance Runway & Pricing Calculator Pro"
            return response_model.model_validate(
                {
                    "action": action,
                    "venture_type": self.preferred_venture_type,
                    "target_venture_id": None,
                    "title": title,
                    "thesis": "Solve an immediate pricing/runway pain point or deliver a viral interactive experience with zero external dependencies.",
                    "price_cents": 1200 if self.preferred_venture_type == "digital_product" else 0,
                    "spend_vendor": None,
                    "spend_amount_cents": 0,
                    "spend_purpose": "",
                    "rationale": "Zero-cost creation, strong upside, passes strict QA.",
                    "product_capabilities": list(MOCK_PRODUCT_CAPABILITIES),
                }
            )

        if name == "WildcardExperimentBlueprint":
            self._html_build_count += 1
            index_html = (
                "<html><body><h1>Broken</h1><script>const x = ;</script></body>"
                if (self.initial_bad_html and self._html_build_count == 1)
                else _WILDCARD_INDEX_HTML
            )
            return response_model.model_validate(
                {
                    "title": "Neon Pulse Circuit — Interactive HTML5 Rhythm & Logic Game",
                    "tagline": "Fast-paced browser circuit-matching game with 3 arcade difficulty modes.",
                    "experiment_kind": "html5_game",
                    "monetization_hook": "Sponsorable leaderboard + optional Ko-fi / tip jar & pro level pack.",
                    "files": {
                        "index.html": index_html,
                        "styles.css": _WILDCARD_STYLES_CSS,
                        "app.js": _WILDCARD_APP_JS,
                        "data.js": _WILDCARD_DATA_JS,
                    },
                    "readme_markdown": (
                        "# Neon Pulse Circuit\n\n"
                        "An offline-first, zero-dependency HTML5 rhythm & logic game with three circuit modes, "
                        "live score/streak tracking, and instant browser play.\n\n"
                        "## How to Play\n"
                        "1. Enter your pilot callsign and select a circuit mode.\n"
                        "2. Click **Start Pulse** and hit the highlighted node to build your streak.\n"
                    ),
                    "launch_notes": "Embed directly on GitHub Pages Experiments Lab and share companion Short.",
                }
            )

        if name == "DigitalProductBlueprint":
            self._html_build_count += 1
            html_app = (
                "<html><body><h1>Broken</h1><script>function broken( {</script></body>"
                if (self.initial_bad_html and self._html_build_count == 1)
                else _RICH_HTML_APP
            )
            return response_model.model_validate(
                {
                    "product_name": "Freelance Runway & Pricing Calculator Pro",
                    "tagline": "Offline-first interactive rate, tax-buffer, and runway toolkit for solo builders.",
                    "description": (
                        "A zero-dependency HTML/JS financial toolkit plus a practical pricing playbook "
                        "helping freelancers and indie hackers set profitable rates in 2 minutes."
                    ),
                    "price_cents": 1200,
                    "html_tool": html_app,
                    "guide_markdown": _RICH_GUIDE_MD,
                    "readme_markdown": (
                        "# Freelance Runway & Pricing Calculator Pro\n\n"
                        "Includes `index.html` (interactive calculator) and `guide.md` (pricing playbook).\n"
                    ),
                }
            )

        if name == "ProductSpec":
            # Complete Batch 3 spec: commercial fields + capability test mapping,
            # so mock flows pass the same deterministic spec gate as real ones.
            candidates = {
                    "product_name": "Freelance Runway & Pricing Calculator Pro",
                    "tagline": "Offline-first rate, tax-buffer, and runway planner for solo builders.",
                    "target_audience": "Freelance developers, designers, and solo founders",
                    "price_cents": 1200,
                    "features": [
                        "Calculates a freelancer's monthly runway from bank balance and expenses",
                        "Suggests an hourly rate from target income and billable hours",
                        "Sustainable hourly rate & tax buffer calculator",
                        "Cash runway projection with scenario history in localStorage",
                        "10+ pre-built freelancer & consultant templates",
                        "One-click CSV and JSON export via Blob download",
                    ],
                    "file_layout": ["index.html", "styles.css", "app.js", "data.js", "guide.md", "README.md"],
                    "acceptance_criteria": [
                        "Entering bank balance and monthly expenses shows runway in months",
                        "Entering target income and billable hours shows a suggested hourly rate",
                        "Zero external network dependencies",
                        "All inputs have clear placeholder attributes",
                        "Valid JS with no syntax errors",
                    ],
                    "demo_limits": ["Max 3 sample presets in preview", "Bulk export gated in preview"],
                    "promised_capabilities": list(MOCK_PRODUCT_CAPABILITIES),
                    "architecture_notes": "Offline-first modular HTML/CSS/JS toolkit.",
                    "buyer": "Solo freelance developers and designers who price their own client work",
                    "end_user": "The same freelancer, at quote/invoice time",
                    "problem_workflow": "Quoting a project without knowing runway or a sustainable rate",
                    "current_alternatives": ["Spreadsheet templates", "General-purpose AI chat estimates"],
                    "existing_spending": "About 2 hours per quote rebuilding spreadsheet formulas",
                    "defensible_reason_to_buy": (
                        "Pre-built freelancer tax-buffer and runway model with saved scenarios and export, "
                        "instead of rebuilding spreadsheet formulas or trusting generic AI arithmetic"
                    ),
                    "measurable_outcome": "Produces a runway figure and hourly rate in under 5 minutes per quote",
                    "pricing_model": "One-time purchase",
                    "distribution_channel": "Freelancer communities and search for rate calculators",
                    "supporting_evidence_ids": [],
                    "capability_acceptance_tests": [
                        {
                            "capability": MOCK_PRODUCT_CAPABILITIES[0],
                            "acceptance_test": "Enter bank balance 12000 and monthly expenses 3000, submit the form",
                            "expected_result": "Runway displayed as '4.0 months'",
                            "verification_method": "Automated browser journey reading the runway output",
                        },
                        {
                            "capability": MOCK_PRODUCT_CAPABILITIES[1],
                            "acceptance_test": "Enter target income 6000 and billable hours 100, submit the form",
                            "expected_result": "Suggested hourly rate displayed as '60.00' per hour",
                            "verification_method": "Automated browser journey reading the rate output",
                        },
                    ],
            }
            if "short" in prompt.lower() and "video" in prompt.lower():
                candidates["capability_acceptance_tests"] = [
                    {"capability": MOCK_PRODUCT_CAPABILITIES[0],
                     "acceptance_test": "Play the rendered video and read captions",
                     "expected_result": "Captions show 'undercharge by 35%'",
                     "verification_method": "Media probe + caption check"},
                    {"capability": MOCK_PRODUCT_CAPABILITIES[1],
                     "acceptance_test": "Play the rendered video and read captions",
                     "expected_result": "Captions show '90 billable hours'",
                     "verification_method": "Media probe + caption check"},
                ]
            candidates["core_features"] = candidates["features"]
            candidates["file_plan"] = candidates["file_layout"]
            candidates["success_criteria"] = candidates["acceptance_criteria"]
            return response_model.model_validate(_adapt_payload_for_model(response_model, candidates))

        if name == "MultiFileProductCode":
            self._html_build_count += 1
            index_html = (
                "<html><body><h1>Broken</h1><script>const x = ;</script></body>"
                if (self.initial_bad_html and self._html_build_count == 1)
                else _MULTI_INDEX_HTML
            )
            files = {
                "index.html": index_html,
                "styles.css": _STYLES_CSS,
                "app.js": _APP_JS,
                "data.js": _DATA_JS_TEMPLATES,
            }
            candidates = {
                "product_name": "Freelance Runway & Pricing Calculator Pro",
                "files": files,
                "html_tool": index_html,
                "entry_point": "index.html",
                "summary": "Multi-file interactive calculator suite with 10 templates, localStorage, and CSV/JSON export.",
            }
            return response_model.model_validate(_adapt_payload_for_model(response_model, candidates))

        if name == "PolishPackage":
            candidates = {
                "guide_markdown": _RICH_GUIDE_MD,
                "readme_markdown": (
                    "# Freelance Runway & Pricing Calculator Pro\n\n"
                    "Includes `index.html`, `styles.css`, `app.js`, `data.js`, and `guide.md`.\n"
                ),
                "seo_title": "Freelance Runway & Pricing Calculator Pro | Offline Indie Toolkit",
                "sales_copy": (
                    "Stop guessing your hourly rate. Calculate sustainable rates, tax buffers, "
                    "and cash runway offline with CSV/JSON export."
                ),
                "social_posts": [
                    "Built an offline-first freelance pricing & runway calculator with 10 templates.",
                    "Stop forgetting tax & unbillable hours—new $12 micro-toolkit is live.",
                ],
                "keywords": ["freelance pricing", "runway calculator", "indie hacker", "offline tool"],
                "changelog": "Polished copy, 10 scenario templates, and export documentation.",
            }
            return response_model.model_validate(_adapt_payload_for_model(response_model, candidates))

        if name == "RepairPatch":
            files = {
                "index.html": _MULTI_INDEX_HTML,
                "styles.css": _STYLES_CSS,
                "app.js": _APP_JS,
                "data.js": _DATA_JS_TEMPLATES,
            }
            candidates = {
                "html_tool": _RICH_HTML_APP,
                "files": files,
                "fixes_applied": [
                    "Replaced broken markup/script with valid HTML5 and ES6 JavaScript",
                    "Added placeholder attributes, localStorage persistence, and CSV/JSON Blob export",
                ],
                "summary": "Repaired HTML/JS syntax and restored full interactive export functionality.",
            }
            return response_model.model_validate(_adapt_payload_for_model(response_model, candidates))

        if name == "ShortVideoBlueprint":
            return response_model.model_validate(
                {
                    "title": "Why 90% of Freelancers Undercharge (30s Fix)",
                    "hook": "Stop dividing your rent by 160 hours—here is the real formula.",
                    "script_segments": [
                        {
                            "start_sec": 0,
                            "end_sec": 6,
                            "narration": "Most freelancers undercharge by 35% because they forget unbillable hours.",
                            "visual_prompt": "Minimalist dark-mode kinetic typography showing 35% margin leak",
                        },
                        {
                            "start_sec": 6,
                            "end_sec": 18,
                            "narration": "Divide your monthly target by 90 billable hours, then add a 30% tax buffer.",
                            "visual_prompt": "Clean animated calculator formula on deep slate background",
                        },
                        {
                            "start_sec": 18,
                            "end_sec": 28,
                            "narration": "Grab our free calculator checklist in the pinned comment to lock in your rate.",
                            "visual_prompt": "Call-to-action card with sleek neon cyan highlight",
                        },
                    ],
                    "tags": ["freelance", "pricing", "solopreneur", "shorts"],
                    "description": "Quick pricing formula for solo builders and freelancers. #shorts",
                }
            )

        if name == "SpecialistExecutionContribution":
            spec_name = "Specialist"
            match = re.search(r"^Name: (.+)$", prompt, flags=re.MULTILINE)
            if match:
                spec_name = match.group(1)
            stage_match = re.search(r"real '([^']+)' stage", prompt)
            stage_name = stage_match.group(1) if stage_match else "build"
            return response_model.model_validate(
                {
                    "specialist_name": spec_name,
                    "stage": stage_name,
                    "contribution": (
                        f"{spec_name} ({stage_name}) provided concrete domain execution guidance: "
                        "tighten UX polish, interactive responsiveness, and conversion clarity."
                    ),
                    "checklist": [
                        f"[{spec_name}] Verify interactive state persistence",
                        f"[{spec_name}] Verify clear call-to-action and zero placeholders",
                    ],
                }
            )

        if name == "SelfImprovementProposal":
            if self.self_improve_sequence:
                idx = min(self._self_improve_index, len(self.self_improve_sequence) - 1)
                self._self_improve_index += 1
                files = dict(self.self_improve_sequence[idx])
            elif self.self_improve_files is not None:
                files = dict(self.self_improve_files)
            else:
                files = {
                    "src/avc/tools/__init__.py": '"""Autonomous self-built tools."""\n',
                    "src/avc/tools/keyword_scorer.py": (
                        '"""Score niche keywords deterministically."""\n\n'
                        "def score_keyword(term: str) -> int:\n"
                        "    cleaned = term.strip()\n"
                        "    if not cleaned:\n"
                        "        return 0\n"
                        "    return min(100, 30 + len(cleaned.split()) * 15)\n"
                    ),
                    "tests/test_keyword_scorer.py": (
                        "from avc.tools.keyword_scorer import score_keyword\n\n"
                        "def test_score_keyword() -> None:\n"
                        '    assert score_keyword("") == 0\n'
                        '    assert score_keyword("mcp server index") == 75\n'
                    ),
                }
            return response_model.model_validate(
                {
                    "summary": "Added deterministic keyword opportunity scorer tool and unit tests.",
                    "files": files,
                    "pr_title": "feat(self-improve): add keyword opportunity scorer tool",
                    "pr_body": "Autonomous self-improvement PR verified by pytest.",
                }
            )

        if name == "GrowthKit":
            return response_model.model_validate(
                {
                    "seo_title": "Freelance Pricing & Runway Calculator Pro | Indie Toolkit",
                    "sales_copy": (
                        "Stop guessing your hourly rate. Use this instant offline calculator and "
                        "pricing playbook to protect your margins."
                    ),
                    "social_posts": [
                        "Built a tiny offline calculator so freelancers stop forgetting tax & unbillable hours.",
                        "New drop: Freelance Runway & Pricing Calculator Pro ($12).",
                    ],
                    "keywords": ["freelance pricing", "runway calculator", "indie hacker", "toolkit"],
                }
            )

        if name == "CROExperimentProposal":
            return response_model.model_validate(
                {
                    "new_headline": "Calculate True Freelance Rates in 60 Seconds — Offline Kit",
                    "new_sales_copy": (
                        "Try the interactive calculator free in your browser, then unlock unlimited CSV/JSON "
                        "exports and tax-buffer presets with the full offline kit."
                    ),
                    "new_price_cents": 1400,
                    "rationale": "Clarifies immediate 60-second value proposition and highlights free browser demo.",
                }
            )

        if name == "EcosystemPackBlueprint":
            return response_model.model_validate(
                {
                    "product_name": "TabGuard MV3 Extension",
                    "tagline": "One-click tab & session archiver for Chrome",
                    "target_ecosystem": "chrome_extension",
                    "price_cents": 1900,
                    "files": {
                        "manifest.json": json.dumps(
                            {
                                "manifest_version": 3,
                                "name": "TabGuard MV3 Extension",
                                "version": "1.0.0",
                                "permissions": ["tabs", "storage"],
                                "action": {"default_popup": "popup.html"},
                            },
                            indent=2,
                        ),
                        "popup.html": "<!DOCTYPE html><html><body><h1>TabGuard</h1><button id='save'>Save</button><script src='popup.js'></script></body></html>",
                        "popup.js": "document.getElementById('save').addEventListener('click', () => { console.log('saved'); });\n",
                    },
                    "guide_markdown": "# TabGuard MV3 Guide\n\n" + ("Load unpacked in chrome://extensions and click Save.\n" * 10),
                    "readme_markdown": "# TabGuard MV3\n\nChrome extension package.",
                    "install_steps": ["Open chrome://extensions", "Enable Developer Mode", "Load unpacked folder"],
                }
            )

        if name == "MicroSaaSBlueprint":
            return response_model.model_validate(
                {
                    "product_name": "WebhookRelay Edge",
                    "tagline": "Serverless webhook verifier & transformer on Cloudflare Workers",
                    "price_cents": 1500,
                    "billing_interval": "month",
                    "deploy_target": "cloudflare_worker",
                    "files": {
                        "worker.js": (
                            "export default {\n"
                            "  async fetch(request) {\n"
                            "    return new Response(JSON.stringify({ ok: true }), { headers: { 'content-type': 'application/json' } });\n"
                            "  }\n"
                            "};\n"
                        ),
                        "wrangler.toml": 'name = "webhookrelay-edge"\nmain = "worker.js"\ncompatibility_date = "2026-01-01"\n',
                        "index.html": "<!DOCTYPE html><html><head><title>WebhookRelay</title></head><body><h1>WebhookRelay Edge</h1></body></html>",
                    },
                    "guide_markdown": "# WebhookRelay Edge Guide\n\n" + ("Deploy with wrangler deploy and set your signing secret.\n" * 10),
                    "readme_markdown": "# WebhookRelay Edge\n\nCloudflare Worker micro-SaaS.",
                }
            )

        if name == "BuilderToolAction":
            m = re.search(r"Iterative Build Step (\d+)/", prompt)
            step = int(m.group(1)) if m else 1
            if step == 1:
                return response_model.model_validate(
                    {"action": "write_file", "path": "index.html", "content": _MULTI_INDEX_HTML}
                )
            if step == 2:
                return response_model.model_validate(
                    {"action": "write_file", "path": "styles.css", "content": _STYLES_CSS}
                )
            if step == 3:
                return response_model.model_validate(
                    {"action": "write_file", "path": "data.js", "content": _DATA_JS_TEMPLATES}
                )
            if step == 4:
                return response_model.model_validate(
                    {"action": "write_file", "path": "app.js", "content": _APP_JS}
                )
            if step == 5:
                return response_model.model_validate({"action": "run_checks"})
            return response_model.model_validate({"action": "finish", "summary": "Mock iterative build complete."})

        if name == "SpecReviewNote":
            return response_model.model_validate(
                {
                    "approved": True,
                    "gaps": [],
                    "implementation_guidance": "Implement all promised capabilities cleanly with addEventListener.",
                }
            )

        if name == "QAReviewResult":
            auto_checks: List[Dict[str, Any]] = []
            try:
                match = re.search(r'"product_fit"\s*:\s*\{', prompt)
                if match:
                    start_brace = prompt.rfind("{", 0, match.start())
                    # Best-effort extraction of product_fit capabilities & cited numbers
                    caps_m = re.search(r'"capabilities"\s*:\s*(\[.*?\])', prompt[match.start():], re.DOTALL)
                    caps = json.loads(caps_m.group(1)) if caps_m else []
                    nums = sorted({int(n) for n in re.findall(r'"number"\s*:\s*(\d+)', prompt[match.start():])})
                    for n in nums:
                        cap_text = caps[n - 1] if 1 <= n <= len(caps) else f"Capability {n}"
                        auto_checks.append(
                            {
                                "number": n,
                                "capability": cap_text,
                                "implemented": True,
                                "evidence": f"Implemented in index.html / app.js for capability #{n}.",
                            }
                        )
            except Exception:
                auto_checks = []

            if self.qa_results_sequence:
                idx = min(self._qa_index, len(self.qa_results_sequence) - 1)
                self._qa_index += 1
                item = dict(self.qa_results_sequence[idx])
                if item.get("approved") and "capability_checks" not in item and auto_checks:
                    item["capability_checks"] = auto_checks
                return response_model.model_validate(item)
            if self.qa_approve:
                return response_model.model_validate(
                    {
                        "approved": True,
                        "score": self.qa_score,
                        "policy_violations": [],
                        "blocking_issues": [],
                        "capability_checks": auto_checks,
                        "feedback": "Deliverable is complete, self-contained, and compliant.",
                    }
                )
            return response_model.model_validate(
                {
                    "approved": False,
                    "score": 42,
                    "policy_violations": [],
                    "blocking_issues": ["Mock QA rejection: quality threshold not met."],
                    "feedback": "Rejected by QA Critic.",
                }
            )

        raise ValueError(f"MockLLMClient does not support schema: {name}")


def _extract_json_text(raw: str) -> str:
    """Strip markdown code fences and isolate the outermost JSON object/array if needed."""
    text = (raw or "").strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].lstrip().startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    if text.startswith("{") or text.startswith("["):
        return text
    first_obj = text.find("{")
    last_obj = text.rfind("}")
    if first_obj != -1 and last_obj > first_obj:
        return text[first_obj : last_obj + 1]
    return text


def _is_exhausting_provider_error(exc: Exception) -> bool:
    """True when a provider error indicates quota exhaustion, billing/payment failure, auth failure, missing/retired model, or unreachable tunnel."""
    status_code = getattr(getattr(exc, "response", None), "status_code", None)
    if status_code in {401, 402, 403, 404, 410, 429, 530}:
        return True
    msg = str(exc).lower()
    markers = (
        "401",
        "402",
        "403",
        "404",
        "410",
        "429",
        "530",
        "unauthorized",
        "forbidden",
        "payment required",
        "credit balance",
        "billing",
        "depleted",
        "quota",
        "resource_exhausted",
        "rate limit",
        "insufficient",
        "not found",
        "gone",
        "unsupported",
        "origin is unreachable",
        "cloudflare tunnel",
    )
    return any(m in msg for m in markers)


def _is_offline_tunnel_error(provider: LLMProtocol, exc: Exception) -> bool:
    """True when the self-hosted Cloudflare Tunnel returns a gateway/origin error (502/503/504/524/530)."""
    if getattr(provider, "name", "") != "self_hosted":
        return False
    status_code = getattr(getattr(exc, "response", None), "status_code", None)
    return status_code in {502, 503, 504, 524, 530}


class ProviderResponseError(RuntimeError):
    """A provider answered, but with nothing usable (empty, non-JSON, or cut off). Never parsed further."""


_RETRYABLE_STATUS = frozenset({500, 502, 503, 504})


class OpenAICompatibleProvider:
    """Generic OpenAI-compatible chat completions client for free inference APIs."""

    def __init__(
        self,
        *,
        name: str,
        endpoint_url: str,
        api_key: str,
        smart_model: str,
        fast_model: str,
        rpm_limit: int = 15,
        extra_headers: Optional[Dict[str, str]] = None,
        transport: Optional[httpx.BaseTransport] = None,
        max_tokens: Optional[int] = None,
        max_attempts: int = 2,
        backoff_seconds: float = 2.0,
        timeout_seconds: float = 30.0,
        trust_env: bool = True,
        max_prompt_chars: Optional[int] = None,
        schema_repair_retries: int = 0,
        fast_extra_body: Optional[Dict[str, Any]] = None,
    ) -> None:
        if not api_key:
            raise ValueError(f"API key is required for {name}.")
        # False = ignore proxy settings from the environment and the Windows registry (local backend)
        self.trust_env = trust_env
        self.name = name
        self.endpoint_url = endpoint_url
        self.api_key = api_key.strip()
        self.smart_model = smart_model
        self.fast_model = fast_model
        self.last_served_model = ""
        self.extra_headers = dict(extra_headers or {})
        self.transport = transport
        self.max_tokens = max_tokens
        self.max_attempts = max(1, max_attempts)
        # cloud: an HTTP 400 on response_format is retried once without it; the local provider turns this off
        self.json_mode_fallback = True
        self.backoff_seconds = backoff_seconds
        self.timeout_seconds = timeout_seconds
        self.max_prompt_chars = max_prompt_chars
        self._short_version = ("", "")  # (text, the version to send when the whole text is over the limit)
        self.schema_repair_retries = max(0, int(schema_repair_retries))
        self.fast_extra_body: Dict[str, Any] = dict(fast_extra_body or {})
        self.deadline = Deadline()
        self.rate_limiter = RateLimiter(rpm_limit=rpm_limit)
        self.calls_made_in_run = 0
        self.model_usage: dict[str, int] = {}
        self.telemetry = ProviderTelemetry()
        self._billing_disabled: bool = False
        self._billing_disabled_reason: str = ""

    def _headers(self) -> Dict[str, str]:
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        headers.update(self.extra_headers)
        return headers

    def _post_chat(
        self,
        *,
        model: str,
        system_instruction: str,
        prompt: str,
        json_mode: bool = False,
        extra_body: Optional[Dict[str, Any]] = None,
    ) -> str:
        if self._billing_disabled:
            raise RuntimeError(f"{self.name} disabled for remainder of sprint: {self._billing_disabled_reason}")
        self.rate_limiter.wait()
        final_prompt = prompt
        full, short = self._short_version
        if full and self.max_prompt_chars and len(final_prompt) > self.max_prompt_chars:
            final_prompt = final_prompt.replace(full, short)
        if self.max_prompt_chars and len(final_prompt) > self.max_prompt_chars:
            marker = "\n...[trimmed to fit provider request limit]...\n"
            budget = max(200, self.max_prompt_chars - len(marker))
            head = budget * 2 // 3
            tail = budget - head
            final_prompt = final_prompt[:head] + marker + (final_prompt[-tail:] if tail > 0 else "")
        payload: Dict[str, Any] = {
            "model": model,
            "messages": [
                {"role": "system", "content": system_instruction},
                {"role": "user", "content": final_prompt},
            ],
        }
        if self.max_tokens:
            payload["max_tokens"] = self.max_tokens
        if json_mode:
            payload["response_format"] = {"type": "json_object"}
        if extra_body:
            for k, v in extra_body.items():
                if k not in ("model", "messages"):
                    payload[k] = v

        t0 = time.perf_counter()
        try:
            resp = self._post_with_retries(payload, json_mode=json_mode)
            if not resp.content.strip():
                raise ProviderResponseError(f"{self.name}:{model} returned an empty body (HTTP {resp.status_code})")
            try:
                data = resp.json()
            except ValueError as exc:
                raise ProviderResponseError(f"{self.name}:{model} returned a non-JSON body: {resp.text[:120]!r}") from exc
            if not isinstance(data, dict):
                raise ProviderResponseError(f"{self.name}:{model} returned JSON that is not an object")
            # passive: the model the provider actually served (an alias like openrouter/free resolves here)
            self.last_served_model = str(data.get("model") or "")

            choices = data.get("choices") or []
            if not choices or not isinstance(choices[0], dict):
                raise ProviderResponseError(f"{self.name}:{model} returned no choices")
            if choices[0].get("finish_reason") == "length":
                # a cut-off reply is incomplete JSON/code: never parse it
                raise ProviderResponseError(
                    f"{self.name}:{model} reply was cut off at its output limit (max_tokens={self.max_tokens})"
                )
            content = (choices[0].get("message") or {}).get("content") or ""
            if not str(content).strip():
                raise ProviderResponseError(f"{self.name}:{model} returned empty content")
        except Exception:
            self.telemetry.record(
                (time.perf_counter() - t0) * 1000.0,
                prompt_tokens=_estimate_tokens(system_instruction) + _estimate_tokens(final_prompt),
                completion_tokens=0,
                success=False,
                model=model,
            )
            raise
        raw_usage = data.get("usage")
        usage: Dict[str, Any] = raw_usage if isinstance(raw_usage, dict) else {}
        pt = usage.get("prompt_tokens")
        ct = usage.get("completion_tokens")
        prompt_tokens = pt if type(pt) is int and pt >= 0 else (_estimate_tokens(system_instruction) + _estimate_tokens(final_prompt))
        completion_tokens = ct if type(ct) is int and ct >= 0 else _estimate_tokens(str(content))
        self.telemetry.record(
            (time.perf_counter() - t0) * 1000.0,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            success=True,
            model=model,
        )
        self.calls_made_in_run += 1
        usage_key = f"{self.name}:{model}"
        self.model_usage[usage_key] = self.model_usage.get(usage_key, 0) + 1
        return str(content)

    def set_deadline(self, deadline: Deadline) -> None:
        self.deadline = deadline

    def offer_short_version(self, full: str, short: str) -> None:
        self._short_version = (full, short)

    def _post_once(self, payload: Dict[str, Any]) -> httpx.Response:
        """One POST whose TOTAL time is capped (httpx's own timeout is per read, so a slow drip could run on).

        shortcut: the cap is checked between body chunks; connect (<=10s) and the wait for the first byte
        (<= budget) are bounded by httpx itself. Use a worker thread if a hard wall-clock kill is ever needed.
        """
        budget = self.deadline.call_budget(self.timeout_seconds)
        ends = time.monotonic() + budget
        timeout = httpx.Timeout(budget, connect=min(10.0, budget))
        with httpx.Client(
            timeout=timeout, transport=self.transport, trust_env=self.trust_env, follow_redirects=False
        ) as client:
            with client.stream("POST", self.endpoint_url, headers=self._headers(), json=payload) as resp:
                body = bytearray()
                for chunk in resp.iter_bytes():
                    body.extend(chunk)
                    if time.monotonic() > ends:
                        raise httpx.ReadTimeout(
                            f"{self.name} call exceeded its {budget:.0f}s total limit", request=resp.request
                        )
                # body is already decoded: drop the headers that describe the wire encoding
                headers = {
                    k: v for k, v in resp.headers.items()
                    if k.lower() not in ("content-encoding", "content-length", "transfer-encoding")
                }
                return httpx.Response(resp.status_code, headers=headers, content=bytes(body), request=resp.request)

    def _post_with_retries(self, payload: Dict[str, Any], *, json_mode: bool) -> httpx.Response:
        """POST with bounded retries + exponential backoff for 5xx and network errors only.

        429 and auth errors are not retried: the pool marks the provider exhausted and rolls over.
        A retry is skipped when its backoff would eat into the sprint's remaining time.
        """
        delay = self.backoff_seconds
        for attempt in range(1, self.max_attempts + 1):
            failure: Optional[Exception] = None
            try:
                resp = self._post_once(payload)
                if resp.status_code == 400 and "chat_template_kwargs" in payload:
                    payload.pop("chat_template_kwargs", None)
                    resp = self._post_once(payload)
                if json_mode and resp.status_code == 400 and "response_format" in payload and self.json_mode_fallback:
                    # Some open-weight models reject response_format=json_object; retry without it
                    payload.pop("response_format", None)
                    resp = self._post_once(payload)
                if resp.status_code not in _RETRYABLE_STATUS or attempt >= self.max_attempts:
                    if resp.status_code == 402:
                        self._billing_disabled = True
                        self._billing_disabled_reason = f"HTTP 402 Payment Required ({self.name})"
                        logger.warning(
                            "%s returned HTTP 402 Payment Required; disabling provider for remainder of sprint "
                            "(remove secret or add credits).",
                            self.name,
                        )
                    resp.raise_for_status()
                    return resp
                reason = f"HTTP {resp.status_code}"
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                if attempt >= self.max_attempts:
                    raise
                failure, reason = exc, f"network error: {exc}"
            if not self.deadline.can_wait(delay):
                logger.warning("%s %s; not retrying, the sprint time limit is near", self.name, reason)
                if failure is not None:
                    raise failure
                resp.raise_for_status()
            logger.warning(
                "%s %s (attempt %d/%d); retrying in %.1fs", self.name, reason, attempt, self.max_attempts, delay
            )
            time.sleep(delay)
            delay *= 2.0
        raise RuntimeError("Unreachable retry state")

    def generate_structured(
        self,
        *,
        system_instruction: str,
        prompt: str,
        response_model: Type[T],
        fast: bool = False,
    ) -> T:
        target_model = self.fast_model if fast else self.smart_model
        schema_json = json.dumps(response_model.model_json_schema())
        sys_msg = (
            f"{system_instruction}\n\n"
            "CRITICAL: Respond ONLY with valid JSON matching this JSON Schema (no markdown fences or commentary):\n"
            f"{schema_json}"
        )
        extra_body = self.fast_extra_body if (fast and self.fast_extra_body) else None
        raw = self._post_chat(
            model=target_model,
            system_instruction=sys_msg,
            prompt=prompt,
            json_mode=True,
            extra_body=extra_body,
        )
        cleaned = _extract_json_text(raw)
        try:
            return response_model.model_validate_json(cleaned)
        except ValidationError as exc:
            if self.schema_repair_retries <= 0 or not self.deadline.can_wait(5.0):
                raise
            limit = self.max_prompt_chars or 10**9
            repair_prompt = (
                f"----- You answered this task before -----\n{cleaned}\n\n"
                f"----- That answer failed JSON schema validation -----\n{str(exc)[:min(2000, limit // 4)]}\n\n"
                "Return the whole answer again as ONE valid JSON object matching the JSON Schema, these errors corrected."
            )
            if len(repair_prompt) > limit:
                raise  # it would see its own answer with the middle cut out
            if len(prompt) + len(repair_prompt) + 2 <= limit:
                repair_prompt = f"{prompt}\n\n{repair_prompt}"
            repaired = self._post_chat(
                model=target_model,
                system_instruction=sys_msg,
                prompt=repair_prompt,
                json_mode=True,
                extra_body=extra_body,
            )
            return response_model.model_validate_json(_extract_json_text(repaired))

    def generate_grounded_text(
        self,
        *,
        system_instruction: str,
        prompt: str,
        use_search: bool = True,
        fast: bool = False,
    ) -> str:
        target_model = self.fast_model if fast else self.smart_model
        extra_body = self.fast_extra_body if (fast and self.fast_extra_body) else None
        return self._post_chat(
            model=target_model,
            system_instruction=system_instruction,
            prompt=prompt,
            json_mode=False,
            extra_body=extra_body,
        )


class LocalLLMUnavailable(SprintDeadlineExceeded):
    """The local LLM failed or was refused: the whole run stops, with no fallback to any other provider.

    shortcut: subclasses the sprint-stop exception so every existing re-raise path (repair, provider steps)
    carries it to run_sprint unchanged; give it its own except clauses if those paths ever diverge.
    """


class LocalLLMInvalidOutput(LocalLLMUnavailable):
    """The local model answered, but its reply failed the response schema (pydantic ValidationError, which
    includes invalid JSON). Still stops the run, except where a caller catches this subclass on purpose: the
    demand gate postpones the one opportunity. HTTP, timeout, truncation, empty-reply, prompt-size and
    pre-flight failures never raise it."""


# Evidence (qwen2.5:14b vocabulary from /api/show verbose): all 20 control tokens are "<|...|>"; two
# user-defined tokens are "<tool_call>" and "</tool_call>"; 399 unused tokens are "[PADn]". Such strings in
# prompt text can be matched as single special tokens. "<|" is always escaped; pre-flight adds every other
# non-normal token of the served model (types other than 1 normal / 6 byte), so the list comes from the model.
_ALWAYS_ESCAPED_PREFIX = "<|"
_NORMAL_OR_BYTE_TOKEN_TYPES = (1, 6)
# Bytes of the static chat-template text around one system + one user message (measured: 80) plus slack
CHAT_TEMPLATE_RESERVE_TOKENS = 128
CONTEXT_SAFETY_FRACTION = 0.85
# Local only: a structured reply with a small, known shape reserves less output, so its larger prompt fits.
# The reserve is also sent as max_tokens, so a longer reply ends with finish_reason "length" and is refused.
# QAReviewResult (bool, score, two short lists, feedback) used 172 tokens in Stage 6B; 2048 leaves ~12x room.
# BoardroomDecision (one action + short strings) used 308 and 338 tokens in Stages 5C/6A; 2048 leaves ~6x room.
LOCAL_OUTPUT_TOKENS_BY_SCHEMA = {"QAReviewResult": 2048, "BoardroomDecision": 2048}
# Verification judges only, local backend only: temperature 0 and a fixed seed REDUCE run-to-run variation; they do
# not make replies identical (a 7H.1a repeat gave the same verdict with different wording), and nothing carries over
# between model versions, quantizations, hardware or Ollama releases. Judgments stay model output, not reproducible.
LOCAL_VERIFY_SCHEMAS = frozenset({"SourceQualification", "ProblemMatchJudgement", "ProductFitVerdict"})
LOCAL_VERIFY_SAMPLING = {"temperature": 0.0, "seed": 42}


def special_token_pattern(extra_tokens: Any = ()) -> "re.Pattern[str]":
    """One regex for "<|" plus the model's other special-token strings (longest first)."""
    extras = sorted({t for t in extra_tokens if t and not t.startswith(_ALWAYS_ESCAPED_PREFIX)}, key=len, reverse=True)
    return re.compile("|".join([re.escape(_ALWAYS_ESCAPED_PREFIX)] + [re.escape(t) for t in extras]))


_DEFAULT_SPECIAL_PATTERN = special_token_pattern()


def escape_control_tokens(text: str, pattern: "re.Pattern[str]" = _DEFAULT_SPECIAL_PATTERN) -> tuple[str, int]:
    """Insert a space after the first character of every special-token string ("<|" -> "< |",
    "<tool_call>" -> "< tool_call>"), so none can be tokenized as a special token. Fails closed if any remain."""
    escaped, count = pattern.subn(lambda m: m.group(0)[0] + " " + m.group(0)[1:], text)
    if pattern.search(escaped):
        raise ProviderResponseError("a special-token string survived escaping; not sent")
    return escaped, count


def utf8_token_upper_bound(text: str) -> int:
    """Upper bound on the token count of `text` for a byte-level BPE tokenizer: its UTF-8 byte length.

    Valid because every byte-level BPE token covers at least one byte. Qwen2.5 in Ollama reports
    tokenizer.ggml.model == "gpt2" (byte-level BPE); pre-flight refuses any other tokenizer type, for
    which this is NOT a proven bound. Very conservative for English (~4 bytes per real token).
    Raises UnicodeEncodeError for text that is not valid UTF-8 (e.g. a lone surrogate).
    """
    return len(text.encode("utf-8"))


class LocalOllamaProvider(OpenAICompatibleProvider):
    """Ollama on loopback: one model, no pacing, no retries, no proxies, prompt-size guard, fail-stop errors."""

    def __init__(
        self,
        *,
        base_url: str,
        model: str,
        timeout_seconds: float,
        context_tokens: int,
        max_output_tokens: int,
        transport: Optional[httpx.BaseTransport] = None,
        name: str = "ollama",
    ) -> None:
        super().__init__(
            name=name,
            endpoint_url=f"{base_url}/chat/completions",
            api_key="ollama",  # placeholder: the loopback server needs no key and no real credential is ever sent
            smart_model=model,
            fast_model=model,
            rpm_limit=0,
            transport=transport,
            max_tokens=max_output_tokens,
            max_attempts=1,
            timeout_seconds=timeout_seconds,
            trust_env=False,
        )
        self.json_mode_fallback = False  # an HTTP 400 is a failure, never a second request
        self.base_url = base_url
        self.context_tokens = context_tokens
        self.usable_context_tokens = int(context_tokens * CONTEXT_SAFETY_FRACTION)
        self.special_pattern = _DEFAULT_SPECIAL_PATTERN  # pre-flight extends it with the model's own tokens
        self.control_tokens_escaped = 0
        self.provider_failures: List[Dict[str, Any]] = []
        self.preflight: Dict[str, Any] = {}
        self._sampling: Dict[str, Any] = {}  # set only while a verification judge's request is being sent
        self._prompt_bound = 0  # byte bound + template reserve of the request being sent

    def _post_with_retries(self, payload: Dict[str, Any], *, json_mode: bool) -> httpx.Response:
        return super()._post_with_retries({**payload, **self._sampling}, json_mode=json_mode)

    def _post_chat(
        self,
        *,
        model: str,
        system_instruction: str,
        prompt: str,
        json_mode: bool = False,
        extra_body: Optional[Dict[str, Any]] = None,
    ) -> str:
        # escape first, then measure exactly the text that is sent; the message structure stays system + user
        system_instruction, n_system = escape_control_tokens(system_instruction, self.special_pattern)
        prompt, n_prompt = escape_control_tokens(prompt, self.special_pattern)
        self.control_tokens_escaped += n_system + n_prompt
        try:
            prompt_bound = utf8_token_upper_bound(system_instruction) + utf8_token_upper_bound(prompt)
        except UnicodeEncodeError as exc:
            raise ProviderResponseError(f"{self.name}:{model} prompt is not valid UTF-8; not sent") from exc
        needed = prompt_bound + CHAT_TEMPLATE_RESERVE_TOKENS + (self.max_tokens or 0)
        if needed > self.usable_context_tokens:
            raise ProviderResponseError(
                f"{self.name}:{model} prompt may need {needed} tokens (byte bound {prompt_bound} + template "
                f"{CHAT_TEMPLATE_RESERVE_TOKENS} + output {self.max_tokens}), over the {self.usable_context_tokens} "
                f"usable of {self.context_tokens}; not sent"
            )
        self._prompt_bound = prompt_bound + CHAT_TEMPLATE_RESERVE_TOKENS
        return super()._post_chat(
            model=model,
            system_instruction=system_instruction,
            prompt=prompt,
            json_mode=json_mode,
            extra_body=extra_body,
        )

    def _fail(self, exc: Exception) -> LocalLLMUnavailable:
        invalid_output = isinstance(exc, ValidationError)
        message = f"{type(exc).__name__}: {exc}"
        if isinstance(exc, httpx.HTTPStatusError) and exc.response.text.strip():
            # the status alone hides why: LM Studio answers 400 after its engine crashed out of memory
            message += f" | server said: {' '.join(exc.response.text.split())[:200]}"
        message = message[:500]
        self.provider_failures.append(
            {
                "provider": self.name,
                "model": self.smart_model,
                "error_type": type(exc).__name__,
                "message": message,
                "taken_out_of_rotation": not invalid_output,
                "at": datetime.now(timezone.utc).isoformat(),
            }
        )
        error = LocalLLMInvalidOutput if invalid_output else LocalLLMUnavailable
        return error(f"local LLM {self.name}:{self.smart_model} failed, run stopped: {message}")

    def generate_structured(
        self, *, system_instruction: str, prompt: str, response_model: Type[T], fast: bool = False
    ) -> T:
        configured = self.max_tokens
        reserve = LOCAL_OUTPUT_TOKENS_BY_SCHEMA.get(response_model.__name__)
        if reserve and configured:
            self.max_tokens = min(configured, reserve)  # the guard and the request both use this limit
        if response_model.__name__ in LOCAL_VERIFY_SCHEMAS:
            self._sampling = dict(LOCAL_VERIFY_SAMPLING)
        try:
            return super().generate_structured(
                system_instruction=system_instruction, prompt=prompt, response_model=response_model, fast=fast
            )
        except SprintDeadlineExceeded:
            raise  # includes LocalLLMUnavailable
        except Exception as exc:
            raise self._fail(exc) from exc
        finally:
            self.max_tokens = configured
            self._sampling = {}

    def generate_grounded_text(
        self, *, system_instruction: str, prompt: str, use_search: bool = True, fast: bool = False
    ) -> str:
        try:
            return super().generate_grounded_text(
                system_instruction=system_instruction, prompt=prompt, use_search=False, fast=fast
            )
        except SprintDeadlineExceeded:
            raise
        except Exception as exc:
            raise self._fail(exc) from exc


# LM Studio's OpenAI endpoint refuses response_format json_object ("must be 'json_schema' or 'text'"). A schema that
# only says "an object" is the same constraint Ollama's json_object gives; the pydantic model stays the real check.
LMSTUDIO_JSON_OBJECT = {"type": "json_schema", "json_schema": {"name": "reply", "schema": {"type": "object"}}}
# Gemma 4's reasoning-channel strings (from its GGUF vocabulary) and the common <think> tags: hidden reasoning that
# reaches the reply text is refused, never parsed around
_REASONING_MARKERS = ("<|channel>", "<channel|>", "<|think|>", "<think>", "</think>")
# Tokenizers for which "tokens <= UTF-8 bytes" holds: byte-level BPE (gpt2), and gemma4 = BPE merges over characters
# with 256 byte-fallback tokens, so every token covers at least one input byte. LM Studio also reports the real
# prompt_tokens of every reply, and a reply over the bound stops the run, so the bound is checked, not assumed.
LMSTUDIO_TOKENIZERS = frozenset({"gpt2", "gemma4"})


class LocalLMStudioProvider(LocalOllamaProvider):
    """LM Studio on loopback: every Ollama guard, plus JSON-object mode through json_schema, hidden reasoning off unless
    configured, reasoning text never parsed, and each reply's reported prompt size checked against the byte bound."""

    def __init__(self, *, reasoning: str = "off", judge_reasoning: str = "off", **kwargs: Any) -> None:
        super().__init__(name="lmstudio", **kwargs)
        self.reasoning = reasoning
        self.judge_reasoning = judge_reasoning
        self.reasoning_tokens = 0

    def _effective_reasoning(self) -> str:
        if self.reasoning == "on":
            return "on"
        if self.judge_reasoning == "on" and getattr(self, "_active_task_role", "") == "judge":
            return "on"
        return "off"

    def _post_with_retries(self, payload: Dict[str, Any], *, json_mode: bool) -> httpx.Response:
        payload = dict(payload)
        if "response_format" in payload:
            payload["response_format"] = LMSTUDIO_JSON_OBJECT
        if self._effective_reasoning() == "off":
            payload["reasoning_effort"] = "none"
        resp = super()._post_with_retries(payload, json_mode=json_mode)
        self._check_reply(resp)
        return resp

    def _check_reply(self, resp: httpx.Response) -> None:
        where = f"{self.name}:{self.smart_model}"
        try:
            data = resp.json()
            message = data["choices"][0]["message"]
            usage = data.get("usage")
            content = str(message.get("content") or "")
        except (ValueError, KeyError, IndexError, TypeError, AttributeError):
            return  # a malformed body is refused by the shared parser with its own message
        if any(marker in content for marker in _REASONING_MARKERS):
            raise ProviderResponseError(f"{where} reply contains reasoning-channel text; not parsed")
        usage = usage if isinstance(usage, dict) else {}
        details = usage.get("completion_tokens_details")
        thought = details.get("reasoning_tokens") if isinstance(details, dict) else None
        thought = thought if type(thought) is int else 0
        if self._effective_reasoning() == "off" and (thought or str(message.get("reasoning_content") or "").strip()):
            raise ProviderResponseError(f"{where} used {thought} reasoning tokens although reasoning is off")
        self.reasoning_tokens += thought
        used = usage.get("prompt_tokens")
        if type(used) is not int or used > self._prompt_bound:
            raise ProviderResponseError(
                f"{where} reported prompt_tokens={used!r}, over the byte bound {self._prompt_bound}: "
                "the prompt-size guard does not hold for this model"
            )


_GGUF_SCALARS = {0: "<B", 1: "<b", 2: "<H", 3: "<h", 4: "<I", 5: "<i", 6: "<f", 7: "<?", 10: "<Q", 11: "<q", 12: "<d"}
_GGUF_STRING, _GGUF_ARRAY = 8, 9
_GGUF_KEPT_ARRAYS = ("tokenizer.ggml.tokens", "tokenizer.ggml.token_type")


def read_gguf_metadata(path: str) -> Dict[str, Any]:
    """The key/value metadata of a GGUF v2/v3 file header. Of the arrays only the vocabulary (tokens, token types) is
    kept; the others are skipped and read as None. Raises ValueError for a file that is not a readable GGUF."""

    def take(f: Any, n: int) -> bytes:
        data = f.read(n)
        if len(data) != n:
            raise ValueError("truncated GGUF header")
        return data

    def num(f: Any, fmt: str) -> Any:
        return struct.unpack(fmt, take(f, struct.calcsize(fmt)))[0]

    def value(f: Any, kind: int, keep: bool) -> Any:
        if kind == _GGUF_STRING:
            return take(f, num(f, "<Q")).decode("utf-8")
        if kind == _GGUF_ARRAY:
            item, count = num(f, "<I"), num(f, "<Q")
            if keep:
                return [value(f, item, True) for _ in range(count)]
            if item in _GGUF_SCALARS:
                f.seek(count * struct.calcsize(_GGUF_SCALARS[item]), 1)
            elif item == _GGUF_STRING:
                for _ in range(count):
                    f.seek(num(f, "<Q"), 1)
            else:
                raise ValueError(f"unsupported GGUF array item type {item}")
            return None
        if kind not in _GGUF_SCALARS:
            raise ValueError(f"unknown GGUF value type {kind}")
        return num(f, _GGUF_SCALARS[kind])

    with open(path, "rb") as f:
        if take(f, 4) != b"GGUF":
            raise ValueError("not a GGUF file")
        version = num(f, "<I")
        if version not in (2, 3):
            raise ValueError(f"unsupported GGUF version {version}")
        num(f, "<Q")  # tensor count
        meta: Dict[str, Any] = {}
        for _ in range(num(f, "<Q")):
            key = take(f, num(f, "<Q")).decode("utf-8")
            meta[key] = value(f, num(f, "<I"), key in _GGUF_KEPT_ARRAYS)
    return meta


def _lmstudio_instance(client: httpx.Client, provider: LocalOllamaProvider, settings: "Settings") -> tuple:
    """The single loaded LM Studio instance of the model and its load config (LM Studio REST GET /api/v1/models)."""
    model = provider.smart_model
    listed = _preflight_json(client, "GET", f"{provider.base_url[: -len('/v1')]}/api/v1/models")
    found = [
        (entry, instance)
        for entry in listed.get("models") or [] if isinstance(entry, dict)
        for instance in entry.get("loaded_instances") or [] if isinstance(instance, dict) and instance.get("id") == model
    ]
    if len(found) != 1:
        raise LocalLLMUnavailable(f"LM Studio has {len(found)} loaded instances of {model!r}; load it exactly once")
    entry, instance = found[0]
    raw_config = instance.get("config")
    config: Dict[str, Any] = raw_config if isinstance(raw_config, dict) else {}
    context = config.get("context_length")
    if type(context) is not int or context != settings.local_llm_context_tokens:
        raise LocalLLMUnavailable(
            f"LM Studio runs {model!r} with context_length={context!r}, but AVC_LOCAL_LLM_CONTEXT_TOKENS="
            f"{settings.local_llm_context_tokens}; load it with that context (lms load -c)"
        )
    # shortcut: parallel 1 is required because the guard assumes one request owns the whole context; allow more
    # slots once LM Studio reports the per-slot context
    if config.get("parallel") != 1:
        raise LocalLLMUnavailable(f"LM Studio runs {model!r} with parallel={config.get('parallel')!r}; load it with --parallel 1")
    return entry, config


def _gguf_vocabulary(settings: "Settings", entry: Dict[str, Any]) -> tuple:
    """Tokenizer, trained context and special tokens from the model's GGUF file, tied to the served model by its
    architecture and trained context (LM Studio does not serve its vocabulary).

    shortcut: the file is matched by architecture and trained context only, not by a hash of the loaded weights.
    """
    path = settings.local_llm_gguf_path
    if not path:
        raise LocalLLMUnavailable("AVC_LOCAL_LLM_GGUF_PATH must name the served model's GGUF file")
    try:
        meta = read_gguf_metadata(path)
    except (OSError, ValueError) as exc:
        raise LocalLLMUnavailable(f"cannot read the GGUF file {path!r}: {exc}") from exc
    arch = meta.get("general.architecture")
    if arch != entry.get("architecture"):
        raise LocalLLMUnavailable(f"GGUF architecture {arch!r} is not the served model's {entry.get('architecture')!r}")
    tokenizer = meta.get("tokenizer.ggml.model")
    if tokenizer not in LMSTUDIO_TOKENIZERS:
        raise LocalLLMUnavailable(
            f"GGUF tokenizer is {tokenizer!r}; the prompt-size bound is only argued for {sorted(LMSTUDIO_TOKENIZERS)}"
        )
    trained = meta.get(f"{arch}.context_length")
    if type(trained) is not int or trained != entry.get("max_context_length"):
        raise LocalLLMUnavailable(
            f"GGUF trained context {trained!r} is not the served model's {entry.get('max_context_length')!r}"
        )
    if settings.local_llm_context_tokens > trained:
        raise LocalLLMUnavailable(
            f"configured context {settings.local_llm_context_tokens} exceeds the model's trained context {trained}"
        )
    tokens, types = meta.get("tokenizer.ggml.tokens"), meta.get("tokenizer.ggml.token_type")
    if not isinstance(tokens, list) or not isinstance(types, list) or len(tokens) != len(types) or not tokens:
        raise LocalLLMUnavailable(f"cannot read the vocabulary in {path!r} to find its special tokens")
    special = [t for t, ty in zip(tokens, types) if ty not in _NORMAL_OR_BYTE_TOKEN_TYPES and isinstance(t, str)]
    return tokenizer, trained, special


def _preflight_json(client: httpx.Client, method: str, url: str, body: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    resp = client.request(method, url, json=body)
    if resp.status_code != 200:  # a 3xx is a failure too: redirects are never followed
        raise LocalLLMUnavailable(f"pre-flight {method} {url} returned HTTP {resp.status_code}")
    try:
        data = resp.json()
    except ValueError as exc:
        raise LocalLLMUnavailable(f"pre-flight {method} {url} returned a non-JSON body") from exc
    if not isinstance(data, dict):
        raise LocalLLMUnavailable(f"pre-flight {method} {url} returned JSON that is not an object")
    return data


def preflight_local_llm(provider: LocalOllamaProvider, settings: "Settings", *, clock=time.monotonic) -> Dict[str, Any]:
    """Prove the local model is served, uses a byte-level tokenizer and answers, inside the local time budget.

    Lowers settings.sprint_deadline_seconds by the time spent here, so pre-flight, model loading and
    warm-up all count against local_sprint_deadline_seconds. The warm-up call is reset out of the
    sprint's call statistics and reported in the returned record instead.
    """
    model = settings.local_llm_model
    started = clock()
    provider.set_deadline(Deadline(settings.local_sprint_deadline_seconds, clock=clock))
    server_root = provider.base_url[: -len("/v1")]
    try:
        with httpx.Client(
            timeout=httpx.Timeout(10.0), transport=provider.transport, trust_env=False, follow_redirects=False
        ) as client:
            listed = _preflight_json(client, "GET", f"{provider.base_url}/models")
            served = [m.get("id") for m in listed.get("data") or [] if isinstance(m, dict)]
            if model not in served:
                raise LocalLLMUnavailable(f"model {model!r} is not served by {provider.name}; available: {served}")
            lmstudio = isinstance(provider, LocalLMStudioProvider)
            extra: Dict[str, Any] = {}
            if lmstudio:
                entry, _ = _lmstudio_instance(client, provider, settings)
                tokenizer, trained, special = _gguf_vocabulary(settings, entry)
            else:
                show = _preflight_json(client, "POST", f"{server_root}/api/show", {"model": model, "verbose": True})
                info = show.get("model_info") or {}
                tokenizer = info.get("tokenizer.ggml.model")
                if tokenizer != "gpt2":
                    raise LocalLLMUnavailable(
                        f"model {model!r} tokenizer is {tokenizer!r}; the prompt-size bound is only proven for byte-level BPE (gpt2)"
                    )
                trained = next(
                    (v for k, v in info.items() if k.endswith(".context_length") and type(v) is int), None
                )
                if trained is None or settings.local_llm_context_tokens > trained:
                    raise LocalLLMUnavailable(
                        f"configured context {settings.local_llm_context_tokens} exceeds the model's trained context {trained}"
                    )
                tokens, types = info.get("tokenizer.ggml.tokens"), info.get("tokenizer.ggml.token_type")
                if not isinstance(tokens, list) or not isinstance(types, list) or len(tokens) != len(types) or not tokens:
                    raise LocalLLMUnavailable(f"cannot read model {model!r} vocabulary to find its special tokens")
                special = [t for t, ty in zip(tokens, types) if ty not in _NORMAL_OR_BYTE_TOKEN_TYPES and isinstance(t, str)]
            provider.special_pattern = special_token_pattern(special)
            listed_at = clock()
            provider.generate_grounded_text(
                system_instruction="You are a health check. Reply with the single word OK.", prompt="OK?", use_search=False
            )
            if isinstance(provider, LocalLMStudioProvider):
                # checked again after the warm-up: a just-in-time load could have started another instance
                entry, config = _lmstudio_instance(client, provider, settings)
                served_context = config["context_length"]
                quantization = entry.get("quantization")
                extra = {
                    "server": "lmstudio",
                    "architecture": entry.get("architecture"),
                    "quantization": quantization.get("name") if isinstance(quantization, dict) else quantization,
                    "parallel": config.get("parallel"),
                    "reasoning": provider.reasoning,
                    "gguf_path": settings.local_llm_gguf_path,
                }
            else:
                # /api/ps context_length (Ollama v0.40.16 api.ProcessModelResponse) = the per-request context the runner
                # was started with; the prompt-size guard is only valid if it equals the configured value exactly
                loaded = _preflight_json(client, "GET", f"{server_root}/api/ps").get("models") or []
                entry = next(
                    (m for m in loaded if isinstance(m, dict) and model in (m.get("model"), m.get("name"))), None
                )
                served_context = entry.get("context_length") if entry else None
                if type(served_context) is not int or served_context != settings.local_llm_context_tokens:
                    raise LocalLLMUnavailable(
                        f"Ollama runs {model!r} with context_length={served_context!r}, but AVC_LOCAL_LLM_CONTEXT_TOKENS="
                        f"{settings.local_llm_context_tokens}; make them equal (OLLAMA_CONTEXT_LENGTH on the server)"
                    )
    except LocalLLMUnavailable:
        raise
    except SprintDeadlineExceeded as exc:
        raise LocalLLMUnavailable(f"pre-flight ran out of time: {exc}") from exc
    except Exception as exc:
        raise LocalLLMUnavailable(f"pre-flight failed: {type(exc).__name__}: {exc}"[:500]) from exc
    finished = clock()
    remaining = settings.local_sprint_deadline_seconds - (finished - started)
    if remaining < MIN_CALL_SECONDS:
        raise LocalLLMUnavailable(f"pre-flight used the local time budget ({remaining:.0f}s left)")
    settings.sprint_deadline_seconds = int(remaining)
    provider.calls_made_in_run = 0  # the warm-up is not an agent task
    provider.model_usage = {}
    provider.telemetry.reset()
    provider.preflight = {
        "model": model,
        "tokenizer": tokenizer,
        "trained_context_tokens": trained,
        "configured_context_tokens": settings.local_llm_context_tokens,
        "served_context_tokens": served_context,
        "model_special_tokens_escaped": len(special),
        "checks_seconds": round(listed_at - started, 3),
        "warmup_seconds": round(finished - listed_at, 3),
        "preflight_seconds": round(finished - started, 3),
        "sprint_deadline_seconds_left": settings.sprint_deadline_seconds,
        "warmup_counted_in_sprint_stats": False,
        **extra,
    }
    return provider.preflight


def build_local_llm(settings: "Settings", *, transport: Optional[httpx.BaseTransport] = None) -> LocalOllamaProvider:
    """The local backend's only provider. Reads no cloud credential field and builds no cloud provider."""
    if not settings.dry_run or settings.dry_run_sandbox is None or (
        settings.enable_playwright_check and settings.sandbox_backend != "docker"
    ):
        raise LocalLLMUnavailable(
            "local LLM backend refused: it requires a sandboxed dry-run with host Playwright off (or docker sandbox)"
        )
    base_url = validate_loopback_base_url(settings.local_llm_base_url)
    provider: LocalOllamaProvider
    if settings.local_llm_server == "lmstudio":
        provider = LocalLMStudioProvider(
            reasoning=settings.local_llm_reasoning,
            judge_reasoning=settings.local_llm_judge_reasoning,
            base_url=base_url,
            model=settings.local_llm_model,
            timeout_seconds=settings.local_llm_timeout_seconds,
            context_tokens=settings.local_llm_context_tokens,
            max_output_tokens=settings.local_llm_max_output_tokens,
            transport=transport,
        )
    else:
        provider = LocalOllamaProvider(
            base_url=base_url,
            model=settings.local_llm_model,
            timeout_seconds=settings.local_llm_timeout_seconds,
            context_tokens=settings.local_llm_context_tokens,
            max_output_tokens=settings.local_llm_max_output_tokens,
            transport=transport,
        )
    preflight_local_llm(provider, settings)
    return provider


# Owner, 2026-12-17: on fast calls the home PC's model answers before the cloud fast models clearly weaker than it.
# shortcut: a fixed list (model size/generation plus the 12-17 eval), not live measurements; replace with the
# measured routing of the model-routing plan's Phase 3.
SELF_HOSTED_OUTRANKS: Dict[str, frozenset] = {
    "qwen4-35b-a3b": frozenset({"nvidia/nemotron-3.5-lightning-30b-a3b", "openai/gpt-oss-20b",
                                "@cf/openai/gpt-oss-20b", "open-mistral-7b"}),
}
# The home PC answers in ~25-40 s (12-17 eval); with less sprint time left than this, the cloud goes first again.
SELF_HOSTED_AHEAD_MIN_SECONDS = 300.0


class MultiProviderLLMClient:
    """Stacks multiple free-tier LLM providers with best-to-worst smart routing."""

    def __init__(
        self,
        providers: List[LLMProtocol],
        *,
        fast_providers: Optional[List[LLMProtocol]] = None,
        max_consecutive_failures: int = 2,
        health_store: Optional[StateStore] = None,
        cooldown_base_seconds: int = 1800,
        cooldown_cap_seconds: int = 21600,
        clock=None,
        routing_metrics: Optional[RoutingMetrics] = None,
        routing_min_samples: int = 20,
    ) -> None:
        if not providers:
            raise ValueError("MultiProviderLLMClient requires at least one provider.")
        self.providers = list(providers)
        self.fast_providers = list(fast_providers) if fast_providers else list(providers)
        self.max_consecutive_failures = max(1, int(max_consecutive_failures))
        # Persistent provider health: failure/cooldown state survives across sprints so a provider
        # that died last sprint is demoted/skipped this sprint instead of retried first. No store
        # (unit tests, mock runs) means in-memory only, exactly the old behaviour.
        self._health_store = health_store
        self._cooldown_base = max(0, int(cooldown_base_seconds))
        self._cooldown_cap = max(0, int(cooldown_cap_seconds))
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._health: Dict[str, Dict[str, Any]] = {}
        # Cooldown skipping applies only to health loaded at sprint start (earlier sprints).
        # Failures THIS run are handled by in-run demotion/exhaustion and persisted for next sprint;
        # skipping immediately would break transient-failure retry semantics within a sprint.
        self._loaded_cooldown_names: set = set()
        if health_store is not None:
            try:
                loaded = health_store.load_provider_health()
                self._health = {str(k): dict(v) for k, v in loaded.items() if isinstance(v, dict)}
                now = self._clock()
                self._loaded_cooldown_names = {
                    name
                    for name, rec in self._health.items()
                    if (until := self._parse_iso_utc(rec.get("cooldown_until"))) is not None and until > now
                }
            except Exception:  # noqa: BLE001 - corrupt health must never break a sprint
                self._health = {}
        self.exhausted_indices: set[int] = set()
        self._exhausted_ids: set[int] = set()
        self._consecutive_failures: dict[int, int] = {}
        self.calls_made_in_run = 0
        self.model_usage: dict[str, int] = {}
        self.telemetry = ProviderTelemetry()
        self._billing_disabled: bool = False
        self._billing_disabled_reason: str = ""
        # every failed provider call this run: which provider, why, and whether it was taken out of rotation
        self.provider_failures: List[Dict[str, Any]] = []
        self._active_task_role: str = ""
        self.routing_metrics = routing_metrics
        self.routing_min_samples = max(1, int(routing_min_samples))
        self._last_builder_provider: str = ""
        self._last_provider: Dict[str, str] = {}  # task -> who gave the answer that no check has judged yet
        self._active_images: List[Path] = []

    @property
    def can_see(self) -> bool:
        return any(getattr(p, "can_see", False) for p in self._all_unique_providers())

    def set_deadline(self, deadline: Deadline) -> None:
        for p in self._all_unique_providers():
            if hasattr(p, "set_deadline"):
                p.set_deadline(deadline)

    def _all_unique_providers(self) -> List[LLMProtocol]:
        seen: set[int] = set()
        unique: List[LLMProtocol] = []
        for p in self.providers + self.fast_providers:
            pid = id(p)
            if pid not in seen:
                seen.add(pid)
                unique.append(p)
        return unique

    @property
    def max_prompt_chars(self) -> Optional[int]:
        """The smallest prompt limit among the smart providers: any of them may get the next call."""
        return min(filter(None, (getattr(p, "max_prompt_chars", None) for p in self.providers)), default=None)

    def offer_short_version(self, full: str, short: str) -> None:
        """For a prompt part that was shortened with care: a provider with a small limit uses `short` instead of
        cutting the middle out; the others get it all."""
        for p in self._all_unique_providers():
            if hasattr(p, "offer_short_version"):
                p.offer_short_version(full, short)

    def record_quality(self, task: str, passed: bool) -> None:
        """The next check accepted or rejected the task's latest answer. Each answer is judged once."""
        provider = self._last_provider.pop(task, "")
        if provider and self.routing_metrics is not None:
            self.routing_metrics.record_quality_outcome(task=task, provider=provider, passed=passed)

    def _sync_stats(self) -> None:
        unique = self._all_unique_providers()
        self.calls_made_in_run = sum(p.calls_made_in_run for p in unique)
        merged: dict[str, int] = {}
        for p in unique:
            for k, v in p.model_usage.items():
                merged[k] = merged.get(k, 0) + v
        self.model_usage = merged

    def provider_telemetry(self) -> Dict[str, Any]:
        """Aggregate per-provider call, latency, token, and cost telemetry across the pool."""
        providers_map: Dict[str, Dict[str, Any]] = {}
        tot_calls = tot_ok = tot_fail = tot_pt = tot_ct = tot_tokens = 0
        tot_latency = 0.0
        tot_cost = 0.0
        for p in self._all_unique_providers():
            pname = getattr(p, "name", type(p).__name__)
            t = getattr(p, "telemetry", None)
            if t is None:
                continue
            d = t.to_dict()
            providers_map[pname] = d
            tot_calls += d["calls"]
            tot_ok += d["successes"]
            tot_fail += d["failures"]
            tot_latency += d["total_latency_ms"]
            tot_pt += d["prompt_tokens"]
            tot_ct += d["completion_tokens"]
            tot_tokens += d["total_tokens"]
            tot_cost += d["estimated_cost_usd"]
        return {
            "providers": providers_map,
            "provider_health": self.provider_health(),
            "routing_metrics": self.routing_metrics.summary() if self.routing_metrics else {},
            "totals": {
                "calls": tot_calls,
                "successes": tot_ok,
                "failures": tot_fail,
                "success_rate": round(tot_ok / tot_calls, 4) if tot_calls else 0.0,
                "avg_latency_ms": round(tot_latency / tot_calls, 2) if tot_calls else 0.0,
                "total_latency_ms": round(tot_latency, 2),
                "prompt_tokens": tot_pt,
                "completion_tokens": tot_ct,
                "total_tokens": tot_tokens,
                "estimated_cost_usd": round(tot_cost, 6),
            },
        }

    def _mark_exhausted(self, provider: LLMProtocol) -> None:
        self._exhausted_ids.add(id(provider))
        for idx, p in enumerate(self.providers):
            if p is provider:
                self.exhausted_indices.add(idx)

    def _record_failure(self, provider: LLMProtocol, exc: Exception, *, exhausted: bool) -> None:
        self.provider_failures.append(
            {
                "provider": getattr(provider, "name", type(provider).__name__),
                "error_type": type(exc).__name__,
                "message": str(exc)[:500],
                "taken_out_of_rotation": exhausted,
                "at": datetime.now(timezone.utc).isoformat(),
            }
        )

    # --- persistent provider health ---
    def _provider_name(self, provider: LLMProtocol) -> str:
        return getattr(provider, "name", type(provider).__name__)

    @staticmethod
    def _parse_iso_utc(raw: Any) -> Optional[datetime]:
        if not raw:
            return None
        try:
            until = datetime.fromisoformat(str(raw))
        except ValueError:
            return None
        return until if until.tzinfo else until.replace(tzinfo=timezone.utc)

    def _cooldown_until(self, provider: LLMProtocol) -> Optional[datetime]:
        raw = (self._health.get(self._provider_name(provider)) or {}).get("cooldown_until")
        return self._parse_iso_utc(raw)

    def _cooldown_sort_key(self, provider: LLMProtocol) -> tuple[bool, datetime]:
        dt = self._cooldown_until(provider) or self._clock()
        if isinstance(dt, datetime):
            return (False, dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc))
        return (True, datetime.min.replace(tzinfo=timezone.utc))

    def _in_cooldown(self, provider: LLMProtocol) -> bool:
        if self._provider_name(provider) not in self._loaded_cooldown_names:
            return False
        until = self._cooldown_until(provider)
        return until is not None and until > self._clock()

    def _save_health(self) -> None:
        if self._health_store is None:
            return
        try:
            self._health_store.save_provider_health(self._health)
        except Exception:  # noqa: BLE001 - health persistence must never break a sprint
            logger.warning("provider health save failed", exc_info=True)

    def _health_success(self, provider: LLMProtocol) -> None:
        name = self._provider_name(provider)
        self._loaded_cooldown_names.discard(name)
        if name in self._health:
            del self._health[name]  # success resets consecutive failures and cooldown
            self._save_health()

    def _health_failure(self, provider: LLMProtocol, exc: Exception) -> None:
        name = self._provider_name(provider)
        record = dict(self._health.get(name) or {})
        failures = int(record.get("consecutive_failures") or 0) + 1
        now = self._clock()
        cooldown = min(self._cooldown_cap, self._cooldown_base * (2 ** (failures - 1))) if self._cooldown_base else 0
        record.update({
            "consecutive_failures": failures,
            "last_failure_at": now.isoformat(),
            "last_error_type": type(exc).__name__,
            "cooldown_until": (now + timedelta(seconds=cooldown)).isoformat() if cooldown else None,
        })
        self._health[name] = record
        self._save_health()

    def provider_health(self) -> Dict[str, Dict[str, Any]]:
        return {name: dict(record) for name, record in self._health.items()}

    def _ordered_pool(self, *, fast: bool) -> List[LLMProtocol]:
        pool = list(self.fast_providers if fast else self.providers)
        # self_hosted is never reordered by cloud failure counts; _place_self_hosted decides where it goes.
        cloud = [p for p in pool if getattr(p, "name", type(p).__name__) != "self_hosted"]
        self_hosted = [p for p in pool if getattr(p, "name", type(p).__name__) == "self_hosted"]
        # Demote cloud providers that recently failed (timeouts/truncations) behind healthy ones, preserving tie order.
        # Persisted cooldown (from earlier sprints) demotes hardest; then this run's failure count.
        cloud.sort(key=lambda p: (self._in_cooldown(p), self._consecutive_failures.get(id(p), 0)))
        # Batch 8: measured task-outcome routing. Only reorders when both the
        # leader and a challenger have enough recorded calls for this task
        # and the challenger's Wilson lower bound clearly beats the leader's;
        # cooldown demotion above still wins (never promote a cooling provider).
        if self.routing_metrics is not None and len(cloud) > 1 and not self._in_cooldown(cloud[0]):
            healthy_cloud = [p for p in cloud if not self._in_cooldown(p)]
            cooling_cloud = [p for p in cloud if self._in_cooldown(p)]
            cloud = self.routing_metrics.order_providers(
                healthy_cloud, task=self._active_task_role or "default",
                min_samples=self.routing_min_samples) + cooling_cloud
        if self._active_task_role == "qa_adversarial" and self._last_builder_provider:
            other = [
                p for p in cloud
                if getattr(p, "name", type(p).__name__) != self._last_builder_provider
            ]
            same = [
                p for p in cloud
                if getattr(p, "name", type(p).__name__) == self._last_builder_provider
            ]
            if other:
                cloud = other + same
        return self._place_self_hosted(cloud, self_hosted, fast=fast)

    def _place_self_hosted(self, cloud: List[LLMProtocol], self_hosted: List[LLMProtocol], *,
                           fast: bool) -> List[LLMProtocol]:
        """Self-hosted stays last resort, except on fast calls: a local model listed in SELF_HOSTED_OUTRANKS goes
        just before the first cloud fast model it clearly outranks, while it is not cooling down after failures
        and the sprint still has SELF_HOSTED_AHEAD_MIN_SECONDS left. Smart calls (CEO, judges) are unchanged."""
        if fast and self_hosted:
            local = self_hosted[0]
            weaker = SELF_HOSTED_OUTRANKS.get(getattr(local, "fast_model", ""), frozenset())
            deadline = getattr(local, "deadline", None)
            time_left = deadline.remaining() if deadline is not None else math.inf
            if weaker and not self._in_cooldown(local) and time_left >= SELF_HOSTED_AHEAD_MIN_SECONDS:
                idx = next((i for i, p in enumerate(cloud) if getattr(p, "fast_model", None) in weaker), None)
                if idx is not None:
                    return cloud[:idx] + self_hosted + cloud[idx:]
        return cloud + self_hosted

    def _call_across_pool(self, fn, *, prompt: str = "", fast: bool = False):
        pool = self._ordered_pool(fast=fast)
        # Skip providers in persisted cooldown, but never skip ALL: if every candidate is cooling
        # down, try them earliest-cooldown-expiry first (least-recently-failed in effect).
        candidates = [p for p in pool if id(p) not in self._exhausted_ids]
        cloud_candidates = [p for p in candidates if self._provider_name(p) != "self_hosted"]
        self_hosted = [p for p in candidates if self._provider_name(p) == "self_hosted"]
        healthy_cloud = [p for p in cloud_candidates if not self._in_cooldown(p)]
        cooling_cloud = sorted(
            (p for p in cloud_candidates if self._in_cooldown(p)),
            key=self._cooldown_sort_key,
        )
        # Cooled cloud providers are last-resort cloud fallbacks, not excluded:
        # if every healthy cloud provider fails (2026-12-16 sprint: Gemini in
        # cooldown, rest 429), try cooling cloud providers before waking the
        # self_hosted home-PC tunnel (last resort, or ahead of weaker fast models: _place_self_hosted).
        pool = self._place_self_hosted(healthy_cloud + cooling_cloud, self_hosted, fast=fast)
        if self._active_images:
            pool = [p for p in pool if getattr(p, "can_see", False)]
        if self._active_task_role == "builder":
            # a provider that cuts the prompt loses the middle of the code, and its answer would replace the whole file
            pool = [p for p in pool if not 0 < (getattr(p, "max_prompt_chars", None) or 0) < len(prompt)] or pool
        last_exc: Optional[Exception] = None
        for idx, provider in enumerate(pool):
            if id(provider) in self._exhausted_ids:
                continue
            _attempt_started = time.perf_counter()
            _tel_before = getattr(provider, "telemetry", None)
            _pt0 = getattr(_tel_before, "prompt_tokens", 0) or 0
            _ct0 = getattr(_tel_before, "completion_tokens", 0) or 0
            _cost0 = getattr(_tel_before, "estimated_cost_usd", 0.0) or 0.0
            try:
                with llm_task_role(provider, self._active_task_role), llm_visual_attachments(
                    provider, self._active_images
                ):
                    result = fn(provider)
                if self.routing_metrics is not None:
                    self._last_provider[self._active_task_role or "default"] = self._provider_name(provider)
                    _t = getattr(provider, "telemetry", None)
                    self.routing_metrics.record_attempt(
                        task=self._active_task_role or "default",
                        provider=self._provider_name(provider), success=True,
                        latency_ms=(time.perf_counter() - _attempt_started) * 1000,
                        prompt_tokens=max(0, (getattr(_t, "prompt_tokens", 0) or 0) - _pt0),
                        completion_tokens=max(0, (getattr(_t, "completion_tokens", 0) or 0) - _ct0),
                        cost_usd=max(0.0, (getattr(_t, "estimated_cost_usd", 0.0) or 0.0) - _cost0))
                self._consecutive_failures[id(provider)] = 0
                self._health_success(provider)
                if self._active_task_role == "builder":
                    self._last_builder_provider = getattr(provider, "name", type(provider).__name__)
                self._sync_stats()
                return result
            except SprintDeadlineExceeded:
                self._sync_stats()
                raise  # no provider may start: the whole sprint is out of time
            except SmartCapPacingDeferred as exc:
                # Not a failure: no call was made. Fall through with no
                # routing-metric, health/cooldown, consecutive-failure,
                # exhaustion or provider-failure penalty, so this provider
                # is first in line again for a reserve task next call.
                last_exc = exc
                logger.info(
                    "Provider #%d (%s) deferred by smart-cap pacing; trying next provider.",
                    idx + 1, getattr(provider, "name", type(provider).__name__),
                )
            except BudgetExceededError as exc:
                last_exc = exc
                if self.routing_metrics is not None:
                    self.routing_metrics.record_attempt(
                        task=self._active_task_role or "default",
                        provider=self._provider_name(provider), success=False,
                        latency_ms=(time.perf_counter() - _attempt_started) * 1000)
                self._health_failure(provider, exc)
                self._mark_exhausted(provider)
                self._record_failure(provider, exc, exhausted=True)
                logger.warning("Provider #%d exhausted budget (%s); trying next provider.", idx + 1, exc)
            except Exception as exc:
                last_exc = exc
                if self._active_images and not _is_exhausting_provider_error(exc):
                    logger.warning("Provider #%d could not look at the screenshots: %s", idx + 1, exc)
                    continue  # about these images: it says nothing about the provider's text work
                if self.routing_metrics is not None:
                    self.routing_metrics.record_attempt(
                        task=self._active_task_role or "default",
                        provider=self._provider_name(provider), success=False,
                        latency_ms=(time.perf_counter() - _attempt_started) * 1000)
                self._health_failure(provider, exc)
                fail_count = self._consecutive_failures.get(id(provider), 0) + 1
                self._consecutive_failures[id(provider)] = fail_count
                exhausted = (
                    _is_exhausting_provider_error(exc)
                    or _is_offline_tunnel_error(provider, exc)
                    or fail_count >= self.max_consecutive_failures
                )
                if exhausted:
                    self._mark_exhausted(provider)
                self._record_failure(provider, exc, exhausted=exhausted)
                logger.warning(
                    "Provider #%d (%s) failed (%s: %s); rolling over.",
                    idx + 1, getattr(provider, "name", type(provider).__name__), type(exc).__name__, exc,
                )
        self._sync_stats()
        if last_exc is not None:
            raise last_exc
        raise RuntimeError("All free LLM providers in the pool were exhausted.")

    def generate_structured(
        self,
        *,
        system_instruction: str,
        prompt: str,
        response_model: Type[T],
        fast: bool = False,
    ) -> T:
        return self._call_across_pool(
            lambda p: p.generate_structured(
                system_instruction=system_instruction,
                prompt=prompt,
                response_model=response_model,
                fast=fast,
            ),
            prompt=prompt,
            fast=fast,
        )

    def generate_grounded_text(
        self,
        *,
        system_instruction: str,
        prompt: str,
        use_search: bool = True,
        fast: bool = False,
    ) -> str:
        return self._call_across_pool(
            lambda p: p.generate_grounded_text(
                system_instruction=system_instruction,
                prompt=prompt,
                use_search=use_search,
                fast=fast,
            ),
            prompt=prompt,
            fast=fast,
        )


def _health_kwargs(settings: "Settings", state_store: StateStore) -> Dict[str, Any]:
    kwargs: Dict[str, Any] = {}
    if getattr(settings, "provider_health_enabled", True):
        kwargs.update({
            "health_store": state_store,
            "cooldown_base_seconds": getattr(settings, "provider_cooldown_base_seconds", 1800),
            "cooldown_cap_seconds": getattr(settings, "provider_cooldown_cap_seconds", 21600),
        })
    # Batch 8 measured routing: persisted under state_dir (dry-run isolation
    # covers it); disabled = no recording and no reordering.
    if getattr(settings, "routing_metrics_enabled", True) and state_store is not None:
        kwargs["routing_metrics"] = RoutingMetrics(
            state_store.state_dir / "routing_metrics.json")
        kwargs["routing_min_samples"] = getattr(settings, "routing_min_samples", 20)
    return kwargs


def build_free_llm_pool(
    settings: "Settings",
    overrides: Dict[str, Any],
    state_store: StateStore,
) -> LLMProtocol:
    """Build an ordered multi-provider pool trying best smart models first before fast fallbacks."""
    if settings.llm_backend == "local":
        local = build_local_llm(settings)
        # the CEO may turn on the owner's free Gemini key (owner, 2026-12-14); off by default, and no key is read then
        if state_store is None or not state_store.load_company_config().use_gemini_free or not settings.gemini_api_key:
            return local
        gemini_smart = GeminiInteractionsClient(
            api_key=settings.gemini_api_key,
            model=overrides["model"],
            fast_model=overrides["fast_model"],
            rpm_limit=settings.rpm_limit,
            daily_call_budget=overrides["daily_call_budget"],
            state_store=state_store,
            smart_model_daily_cap=overrides["smart_model_daily_cap"],
            smart_cap_pacing_enabled=getattr(settings, "smart_cap_pacing_enabled", True),
            fallback_model=settings.fallback_model,
            allow_fast_fallback=False,
            retry_smart_transient=True,
            name="gemini",
        )
        gemini_fast = GeminiInteractionsClient(
            api_key=settings.gemini_api_key,
            model=overrides["fast_model"],
            fast_model=overrides["fast_model"],
            rpm_limit=settings.rpm_limit,
            daily_call_budget=overrides["daily_call_budget"],
            state_store=state_store,
            smart_model_daily_cap=overrides["smart_model_daily_cap"],
            smart_cap_pacing_enabled=getattr(settings, "smart_cap_pacing_enabled", True),
            allow_fast_fallback=True,
            name="gemini_fast",
        )
        return MultiProviderLLMClient(
            [gemini_smart, local, gemini_fast],
            fast_providers=[gemini_fast, local],
            **_health_kwargs(settings, state_store),
        )  # local Qwen answers smart calls whenever Gemini fails, before flash-lite
    extra_providers: List[LLMProtocol] = []

    # Ordered best -> worst for smart coding, planning, and QA tasks
    if settings.cerebras_api_key:
        extra_providers.append(
            OpenAICompatibleProvider(
                name="cerebras",
                endpoint_url="https://api.cerebras.ai/v1/chat/completions",
                api_key=settings.cerebras_api_key,
                smart_model="gpt-oss-120b",
                fast_model="gpt-oss-120b",
                rpm_limit=20,
                schema_repair_retries=1,
            )
        )

    if settings.nvidia_api_key:
        extra_providers.append(
            OpenAICompatibleProvider(
                name="nvidia",
                endpoint_url="https://integrate.api.nvidia.com/v1/chat/completions",
                api_key=settings.nvidia_api_key,
                smart_model=settings.nvidia_smart_model,
                fast_model=settings.nvidia_fast_model,
                rpm_limit=15,
                max_tokens=8192,
                max_attempts=1,
                timeout_seconds=90.0,
                schema_repair_retries=1,
                fast_extra_body={"chat_template_kwargs": {"enable_thinking": False}},
            )
        )

    if settings.groq_api_key:
        extra_providers.append(
            OpenAICompatibleProvider(
                name="groq",
                endpoint_url="https://api.groq.com/openai/v1/chat/completions",
                api_key=settings.groq_api_key,
                smart_model="openai/gpt-oss-120b",
                fast_model="openai/gpt-oss-20b",
                rpm_limit=20,
                max_tokens=8192,
                max_prompt_chars=18000,
                schema_repair_retries=1,
            )
        )

    if settings.openrouter_api_key:
        extra_providers.append(
            OpenAICompatibleProvider(
                name="openrouter",
                endpoint_url="https://openrouter.ai/api/v1/chat/completions",
                api_key=settings.openrouter_api_key,
                smart_model="openrouter/free",
                fast_model="openrouter/free",
                rpm_limit=15,
                max_tokens=16000,
                max_attempts=1,
                timeout_seconds=35.0,
                schema_repair_retries=1,
                extra_headers={
                    "HTTP-Referer": "https://github.com/axerex12/autonomous-venture-corp",
                    "X-Title": "Autonomous Venture Corp",
                },
            )
        )

    if settings.hf_api_token:
        extra_providers.append(
            OpenAICompatibleProvider(
                name="huggingface",
                endpoint_url="https://router.huggingface.co/v1/chat/completions",
                api_key=settings.hf_api_token,
                smart_model="Qwen/Qwen2.5-72B-Instruct",
                fast_model="meta-llama/Llama-3.3-70B-Instruct",
                rpm_limit=10,
                max_tokens=8192,  # Qwen2.5-72B model card: "generation 8192 tokens"
                schema_repair_retries=1,
            )
        )

    if settings.cloudflare_api_token and settings.cloudflare_account_id:
        extra_providers.append(
            OpenAICompatibleProvider(
                name="cloudflare",
                endpoint_url=(
                    "https://api.cloudflare.com/client/v4/accounts/"
                    f"{settings.cloudflare_account_id.strip()}/ai/v1/chat/completions"
                ),
                api_key=settings.cloudflare_api_token,
                smart_model="@cf/openai/gpt-oss-120b",
                fast_model="@cf/openai/gpt-oss-20b",
                rpm_limit=15,
                # Cloudflare's documented default is max_tokens=256 when omitted, far too small for code
                max_tokens=16000,
                schema_repair_retries=1,
            )
        )

    if settings.mistral_api_key:
        extra_providers.append(
            OpenAICompatibleProvider(
                name="mistral",
                endpoint_url="https://api.mistral.ai/v1/chat/completions",
                api_key=settings.mistral_api_key,
                smart_model="mistral-small-latest",
                fast_model="open-mistral-7b",
                rpm_limit=15,
                schema_repair_retries=1,
            )
        )

    self_hosted = _build_self_hosted_provider(settings)

    if not settings.gemini_api_key:
        if self_hosted is not None:
            extra_providers.append(self_hosted)
        if not extra_providers:
            raise ValueError(
                "No LLM provider credentials configured (set GEMINI_API_KEY, GROQ_API_KEY, "
                "OPENROUTER_API_KEY, CEREBRAS_API_KEY, NVIDIA_API_KEY, CLOUDFLARE_API_TOKEN, MISTRAL_API_KEY, HF_API_TOKEN, or SELF_HOSTED_LLM_URL, or use --mock-llm)."
            )
        if len(extra_providers) == 1:
            return extra_providers[0]
        return MultiProviderLLMClient(extra_providers, **_health_kwargs(settings, state_store))

    gemini_smart = GeminiInteractionsClient(
        api_key=settings.gemini_api_key,
        model=overrides["model"],
        fast_model=overrides["fast_model"],
        rpm_limit=settings.rpm_limit,
        daily_call_budget=overrides["daily_call_budget"],
        state_store=state_store,
        smart_model_daily_cap=overrides["smart_model_daily_cap"],
            smart_cap_pacing_enabled=getattr(settings, "smart_cap_pacing_enabled", True),
        fallback_model=settings.fallback_model,
        allow_fast_fallback=False,
        retry_smart_transient=True,
        name="gemini",
    )
    gemini_fast = GeminiInteractionsClient(
        api_key=settings.gemini_api_key,
        model=overrides["fast_model"],
        fast_model=overrides["fast_model"],
        rpm_limit=settings.rpm_limit,
        daily_call_budget=overrides["daily_call_budget"],
        state_store=state_store,
        smart_model_daily_cap=overrides["smart_model_daily_cap"],
            smart_cap_pacing_enabled=getattr(settings, "smart_cap_pacing_enabled", True),
        allow_fast_fallback=True,
        name="gemini_fast",
    )

    smart_providers: List[LLMProtocol] = [gemini_smart] + extra_providers + [gemini_fast]
    fast_providers: List[LLMProtocol] = [gemini_fast]
    backup = (settings.fallback_model or "").strip()
    if backup and backup != overrides["fast_model"]:
        fast_providers.append(
            GeminiInteractionsClient(
                api_key=settings.gemini_api_key,
                model=backup,
                fast_model=backup,
                rpm_limit=settings.rpm_limit,
                daily_call_budget=overrides["daily_call_budget"],
                state_store=state_store,
                name="gemini_backup",
            )
        )
    fast_providers += extra_providers
    if self_hosted is not None:
        # Last resort, except fast calls it outranks a cloud fast model for (SELF_HOSTED_OUTRANKS).
        smart_providers.append(self_hosted)
        fast_providers.append(self_hosted)
    return MultiProviderLLMClient(smart_providers, fast_providers=fast_providers, **_health_kwargs(settings, state_store))


def _normalize_self_hosted_endpoint(raw_url: str) -> str:
    """Validate an https:// self-hosted tunnel URL and normalize its path to .../v1/chat/completions."""
    parsed = urlparse(raw_url.strip())
    if parsed.scheme != "https" or not parsed.hostname:
        raise ValueError("SELF_HOSTED_LLM_URL must be an https:// URL")
    path = parsed.path.rstrip("/")
    if not path.endswith("/chat/completions"):
        if path.endswith("/v1"):
            path = f"{path}/chat/completions"
        else:
            path = f"{path}/v1/chat/completions"
    return urlunparse(parsed._replace(path=path))


def _build_self_hosted_provider(settings: "Settings") -> Optional[OpenAICompatibleProvider]:
    """Build an authenticated last-resort self-hosted LLM provider (fail-closed on http:// or missing auth)."""
    raw_url = (settings.self_hosted_llm_url or "").strip()
    if not raw_url:
        return None
    try:
        endpoint_url = _normalize_self_hosted_endpoint(raw_url)
    except ValueError as exc:
        logger.warning("Ignoring self-hosted fallback URL (%s).", exc)
        return None

    cf_id = (settings.cf_access_client_id or "").strip()
    cf_secret = (settings.cf_access_client_secret or "").strip()
    has_cf_access = bool(cf_id and cf_secret)
    bearer_key = (settings.self_hosted_llm_api_key or "").strip()
    if not has_cf_access and not bearer_key:
        logger.warning(
            "Ignoring SELF_HOSTED_LLM_URL: refusing unauthenticated public endpoint "
            "(set CF_ACCESS_CLIENT_ID + CF_ACCESS_CLIENT_SECRET or SELF_HOSTED_LLM_API_KEY)."
        )
        return None

    extra_headers: Dict[str, str] = {}
    if has_cf_access:
        extra_headers["CF-Access-Client-Id"] = cf_id
        extra_headers["CF-Access-Client-Secret"] = cf_secret

    model = (settings.self_hosted_llm_model or "").strip() or "qwen2.5:14b"
    return OpenAICompatibleProvider(
        name="self_hosted",
        endpoint_url=endpoint_url,
        api_key=bearer_key or "cf-access-service-token",
        smart_model=model,
        fast_model=model,
        rpm_limit=15,
        max_tokens=8192,
        max_attempts=1,
        timeout_seconds=120.0,
        schema_repair_retries=1,
        extra_headers=extra_headers,
    )
