"""Gemini Interactions API client with smart model routing, fallback, and deterministic mock."""

from __future__ import annotations

import json
import logging
import re
import time
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Protocol, Type, TypeVar

import httpx
from pydantic import BaseModel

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


class BudgetExceededError(RuntimeError):
    """Raised when the daily Gemini API call budget is exhausted."""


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


class RateLimiter:
    """Simple RPM pacer to stay comfortably inside free-tier Gemini limits."""

    def __init__(self, rpm_limit: int) -> None:
        self.min_interval = 60.0 / max(1, rpm_limit)
        self._last_call_ts = 0.0

    def wait(self) -> None:
        now = time.monotonic()
        elapsed = now - self._last_call_ts
        if self._last_call_ts > 0 and elapsed < self.min_interval:
            time.sleep(self.min_interval - elapsed)
        self._last_call_ts = time.monotonic()


class GeminiInteractionsClient:
    """Wrapper around google-genai >= 3.5.0 Interactions API with smart/fast routing."""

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
        name: str = "gemini",
    ) -> None:
        if not api_key:
            raise ValueError("GEMINI_API_KEY is required for live Gemini calls (or use --mock-llm).")
        from google import genai
        from google.genai import types

        self.name = name
        self._client = genai.Client(
            api_key=api_key,
            http_options=types.HttpOptions(
                timeout=30000,
                retry_options=types.HttpRetryOptions(attempts=1),
            ),
        )
        self.model = model
        self.fallback_model = (fallback_model or "").strip()
        self.fast_model = fast_model
        self.daily_call_budget = daily_call_budget
        self.smart_model_daily_cap = smart_model_daily_cap
        self.allow_fast_fallback = allow_fast_fallback
        self.state_store = state_store
        self.rate_limiter = RateLimiter(rpm_limit=rpm_limit)
        self.calls_made_in_run = 0
        self.model_usage: dict[str, int] = {}
        self._smart_exhausted: bool = False
        self._fallback_exhausted: bool = False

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

    def _run_with_cascade(self, chosen_model: str, invoke_fn):
        try:
            return self._call_with_retry(
                lambda: invoke_fn(chosen_model),
                allow_fallback=chosen_model != self.fast_model,
            )
        except Exception as exc:
            if chosen_model == self.fast_model or not self._is_fallback_error(exc):
                raise

            if chosen_model == self.model:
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
                        return self._call_with_retry(
                            lambda: invoke_fn(self.fallback_model),
                            allow_fallback=True,
                        )
                    except Exception as fb_exc:
                        if not self._is_fallback_error(fb_exc):
                            raise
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
        msg = str(exc).lower()
        return any(marker in msg for marker in _FALLBACK_ERROR_MARKERS)

    def _call_with_retry(self, fn, *, allow_fallback: bool = False):
        max_attempts = 1 if allow_fallback else 2
        backoff = 2.0
        for attempt in range(max_attempts):
            self.rate_limiter.wait()
            try:
                return fn()
            except Exception as exc:
                if allow_fallback and self._is_fallback_error(exc):
                    raise
                msg = str(exc).lower()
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
                if not transient or attempt >= max_attempts - 1:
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
            interaction = self._client.interactions.create(
                model=target_model,
                system_instruction=system_instruction,
                input=prompt,
                store=False,
                timeout=30.0,
                response_format={
                    "type": "text",
                    "mime_type": "application/json",
                    "schema": response_model.model_json_schema(),
                },
            )
            return response_model.model_validate_json(interaction.output_text)

        return self._run_with_cascade(chosen_model, _invoke)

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
                "timeout": 30.0,
            }
            if tools:
                kwargs["tools"] = tools
            interaction = self._client.interactions.create(**kwargs)
            return interaction.output_text or ""

        return self._run_with_cascade(chosen_model, _invoke)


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
        <label for="tax">Tax &amp; Safety Buffer (%)</label>
        <input id="tax" type="number" min="0" max="75" value="30" placeholder="e.g. 30" />
      </div>
      <div>
        <label for="savings">Current Cash Runway ($)</label>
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
      const grossNeeded = expenses / Math.max(0.1, 1 - taxPct);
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
    <label for="exp">Monthly Expenses ($)</label>
    <input id="exp" type="number" value="4000" placeholder="e.g. 5000" />
    <label for="hrs">Billable Hours</label>
    <input id="hrs" type="number" value="100" placeholder="e.g. 100" />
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
        self._qa_index = 0
        self._html_build_count = 0
        self._self_improve_index = 0

    def _record_usage(self, fast: bool) -> None:
        self.calls_made_in_run += 1
        model_name = "mock-fast" if fast else "mock-smart"
        self.model_usage[model_name] = self.model_usage.get(model_name, 0) + 1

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

        if name == "ResearchBrief":
            if self.preferred_venture_type == "wildcard_experiment":
                return response_model.model_validate(
                    {
                        "summary": "High viral potential for browser-based rhythm & logic micro-games with sponsor/tip hooks.",
                        "top_opportunity": "Neon Pulse Circuit — Interactive HTML5 Rhythm & Logic Game",
                        "recommended_venture_type": "wildcard_experiment",
                        "target_audience": "Indie game players, synthwave fans, and casual browser gamers",
                        "estimated_price_cents": 0,
                    }
                )
            return response_model.model_validate(
                {
                    "summary": "High demand for lightweight developer & creator ROI calculators.",
                    "top_opportunity": "Freelance Pricing & Runway Calculator Pack",
                    "recommended_venture_type": self.preferred_venture_type,
                    "target_audience": "Freelance developers and solo SaaS founders",
                    "estimated_price_cents": 1200,
                }
            )

        if name == "DebateTurn":
            role = "CEO"
            matched_core = False
            for candidate in ("RESEARCHER", "BUILDER", "GROWTH", "QA_CRITIC", "CEO"):
                if candidate in system_instruction.upper():
                    role = candidate
                    matched_core = True
                    break
            if not matched_core:
                match = re.search(r"You are\s+([A-Za-z0-9_-]{1,40})", system_instruction)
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
                title = "60-Second AI Side-Hustle Breakdown"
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
            candidates = {
                "product_name": "Freelance Runway & Pricing Calculator Pro",
                "tagline": "Offline-first rate, tax-buffer, and runway planner for solo builders.",
                "target_audience": "Freelance developers, designers, and solo founders",
                "description": "Self-contained HTML/JS toolkit with localStorage persistence and CSV/JSON export.",
                "price_cents": 1200,
                "core_features": [
                    "Sustainable hourly rate & tax buffer calculator",
                    "Cash runway projection with scenario history in localStorage",
                    "10+ pre-built freelancer & consultant templates",
                    "One-click CSV and JSON export via Blob download",
                ],
                "file_plan": ["index.html", "styles.css", "app.js", "data.js", "guide.md", "README.md"],
                "success_criteria": [
                    "Zero external network dependencies",
                    "All inputs have clear placeholder attributes",
                    "Valid JS with no syntax errors",
                ],
            }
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
            match = re.search(r"specialist '([^']+)'", prompt)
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

        if name == "QAReviewResult":
            if self.qa_results_sequence:
                idx = min(self._qa_index, len(self.qa_results_sequence) - 1)
                self._qa_index += 1
                return response_model.model_validate(self.qa_results_sequence[idx])
            if self.qa_approve:
                return response_model.model_validate(
                    {
                        "approved": True,
                        "score": self.qa_score,
                        "policy_violations": [],
                        "blocking_issues": [],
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
    """True when a provider error indicates quota exhaustion, auth failure, or missing model."""
    msg = str(exc).lower()
    markers = (
        "401",
        "402",
        "403",
        "404",
        "429",
        "unauthorized",
        "forbidden",
        "quota",
        "resource_exhausted",
        "rate limit",
        "insufficient",
        "not found",
        "unsupported",
    )
    return any(m in msg for m in markers)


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
    ) -> None:
        if not api_key:
            raise ValueError(f"API key is required for {name}.")
        self.name = name
        self.endpoint_url = endpoint_url
        self.api_key = api_key.strip()
        self.smart_model = smart_model
        self.fast_model = fast_model
        self.extra_headers = dict(extra_headers or {})
        self.transport = transport
        self.max_tokens = max_tokens
        self.rate_limiter = RateLimiter(rpm_limit=rpm_limit)
        self.calls_made_in_run = 0
        self.model_usage: dict[str, int] = {}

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
    ) -> str:
        self.rate_limiter.wait()
        payload: Dict[str, Any] = {
            "model": model,
            "messages": [
                {"role": "system", "content": system_instruction},
                {"role": "user", "content": prompt},
            ],
        }
        if self.max_tokens:
            payload["max_tokens"] = self.max_tokens
        if json_mode:
            payload["response_format"] = {"type": "json_object"}

        with httpx.Client(timeout=30.0, transport=self.transport) as client:
            resp = client.post(self.endpoint_url, headers=self._headers(), json=payload)
            if json_mode and resp.status_code == 400:
                # Some open-weight models reject response_format=json_object; retry without it
                payload.pop("response_format", None)
                resp = client.post(self.endpoint_url, headers=self._headers(), json=payload)
            resp.raise_for_status()
            data = resp.json()

        choices = data.get("choices") or []
        if not choices:
            raise RuntimeError(f"{self.name} returned empty choices")
        content = (choices[0].get("message") or {}).get("content") or ""
        if choices[0].get("finish_reason") == "length":
            logger.warning("%s:%s reply was cut off at its output limit.", self.name, model)
        self.calls_made_in_run += 1
        usage_key = f"{self.name}:{model}"
        self.model_usage[usage_key] = self.model_usage.get(usage_key, 0) + 1
        return str(content)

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
        raw = self._post_chat(
            model=target_model,
            system_instruction=sys_msg,
            prompt=prompt,
            json_mode=True,
        )
        cleaned = _extract_json_text(raw)
        return response_model.model_validate_json(cleaned)

    def generate_grounded_text(
        self,
        *,
        system_instruction: str,
        prompt: str,
        use_search: bool = True,
        fast: bool = False,
    ) -> str:
        target_model = self.fast_model if fast else self.smart_model
        return self._post_chat(
            model=target_model,
            system_instruction=system_instruction,
            prompt=prompt,
            json_mode=False,
        )


class MultiProviderLLMClient:
    """Stacks multiple free-tier LLM providers with best-to-worst smart routing."""

    def __init__(
        self,
        providers: List[LLMProtocol],
        *,
        fast_providers: Optional[List[LLMProtocol]] = None,
    ) -> None:
        if not providers:
            raise ValueError("MultiProviderLLMClient requires at least one provider.")
        self.providers = list(providers)
        self.fast_providers = list(fast_providers) if fast_providers else list(providers)
        self.exhausted_indices: set[int] = set()
        self._exhausted_ids: set[int] = set()
        self.calls_made_in_run = 0
        self.model_usage: dict[str, int] = {}

    def _all_unique_providers(self) -> List[LLMProtocol]:
        seen: set[int] = set()
        unique: List[LLMProtocol] = []
        for p in self.providers + self.fast_providers:
            pid = id(p)
            if pid not in seen:
                seen.add(pid)
                unique.append(p)
        return unique

    def _sync_stats(self) -> None:
        unique = self._all_unique_providers()
        self.calls_made_in_run = sum(p.calls_made_in_run for p in unique)
        merged: dict[str, int] = {}
        for p in unique:
            for k, v in p.model_usage.items():
                merged[k] = merged.get(k, 0) + v
        self.model_usage = merged

    def _mark_exhausted(self, provider: LLMProtocol) -> None:
        self._exhausted_ids.add(id(provider))
        for idx, p in enumerate(self.providers):
            if p is provider:
                self.exhausted_indices.add(idx)

    def _call_across_pool(self, fn, *, fast: bool = False):
        pool = self.fast_providers if fast else self.providers
        last_exc: Optional[Exception] = None
        for idx, provider in enumerate(pool):
            if id(provider) in self._exhausted_ids:
                continue
            try:
                result = fn(provider)
                self._sync_stats()
                return result
            except BudgetExceededError as exc:
                last_exc = exc
                self._mark_exhausted(provider)
                logger.warning("Provider #%d exhausted budget (%s); trying next provider.", idx + 1, exc)
            except Exception as exc:
                last_exc = exc
                if _is_exhausting_provider_error(exc):
                    self._mark_exhausted(provider)
                logger.warning("Provider #%d (%s) failed (%s); rolling over.", idx + 1, type(provider).__name__, exc)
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
            fast=fast,
        )


def build_free_llm_pool(
    settings: "Settings",
    overrides: Dict[str, Any],
    state_store: StateStore,
) -> LLMProtocol:
    """Build an ordered multi-provider pool trying best smart models first before fast fallbacks."""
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
                max_tokens=16000,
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
            )
        )

    if not settings.gemini_api_key:
        if not extra_providers:
            raise ValueError(
                "No LLM provider credentials configured (set GEMINI_API_KEY, GROQ_API_KEY, "
                "OPENROUTER_API_KEY, CEREBRAS_API_KEY, CLOUDFLARE_API_TOKEN, MISTRAL_API_KEY, or HF_API_TOKEN, or use --mock-llm)."
            )
        if len(extra_providers) == 1:
            return extra_providers[0]
        return MultiProviderLLMClient(extra_providers)

    gemini_smart = GeminiInteractionsClient(
        api_key=settings.gemini_api_key,
        model=overrides["model"],
        fast_model=overrides["fast_model"],
        rpm_limit=settings.rpm_limit,
        daily_call_budget=overrides["daily_call_budget"],
        state_store=state_store,
        smart_model_daily_cap=overrides["smart_model_daily_cap"],
        fallback_model=settings.fallback_model,
        allow_fast_fallback=False,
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
    return MultiProviderLLMClient(smart_providers, fast_providers=fast_providers)
