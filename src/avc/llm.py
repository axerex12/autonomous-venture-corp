"""Gemini Interactions API client with rate limiting, retries, and deterministic mock."""

from __future__ import annotations

import logging
import time
from datetime import datetime, timezone
from typing import Protocol, Type, TypeVar

from pydantic import BaseModel

from avc.state import StateStore

logger = logging.getLogger(__name__)

T = TypeVar("T", bound=BaseModel)


class BudgetExceededError(RuntimeError):
    """Raised when the daily Gemini API call budget is exhausted."""


class LLMProtocol(Protocol):
    """Protocol shared by live GeminiInteractionsClient and MockLLMClient."""

    calls_made_in_run: int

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
    """Wrapper around google-genai >= 3.5.0 Interactions API."""

    def __init__(
        self,
        *,
        api_key: str,
        model: str,
        fast_model: str,
        rpm_limit: int,
        daily_call_budget: int,
        state_store: StateStore,
    ) -> None:
        if not api_key:
            raise ValueError("GEMINI_API_KEY is required for live Gemini calls (or use --mock-llm).")
        from google import genai

        self._client = genai.Client(api_key=api_key)
        self.model = model
        self.fast_model = fast_model
        self.daily_call_budget = daily_call_budget
        self.state_store = state_store
        self.rate_limiter = RateLimiter(rpm_limit=rpm_limit)
        self.calls_made_in_run = 0

    def _consume_budget(self) -> None:
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        company = self.state_store.load_company_state()
        if company.llm_calls_date != today:
            company.llm_calls_date = today
            company.llm_calls_today = 0
        if company.llm_calls_today >= self.daily_call_budget:
            raise BudgetExceededError(
                f"Daily LLM call budget ({self.daily_call_budget}) reached for {today}."
            )
        company.llm_calls_today += 1
        self.state_store.save_company_state(company)
        self.calls_made_in_run += 1

    def _call_with_retry(self, fn):
        backoff = 2.0
        for attempt in range(4):
            self.rate_limiter.wait()
            try:
                return fn()
            except Exception as exc:
                msg = str(exc).lower()
                transient = any(code in msg for code in ("429", "500", "502", "503", "504", "rate", "timeout"))
                if not transient or attempt == 3:
                    raise
                logger.warning("Transient Gemini error (attempt %d/4): %s", attempt + 1, exc)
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
        self._consume_budget()
        chosen_model = self.fast_model if fast else self.model

        def _invoke():
            interaction = self._client.interactions.create(
                model=chosen_model,
                system_instruction=system_instruction,
                input=prompt,
                store=False,
                response_format={
                    "type": "text",
                    "mime_type": "application/json",
                    "schema": response_model.model_json_schema(),
                },
            )
            return response_model.model_validate_json(interaction.output_text)

        return self._call_with_retry(_invoke)

    def generate_grounded_text(
        self,
        *,
        system_instruction: str,
        prompt: str,
        use_search: bool = True,
    ) -> str:
        self._consume_budget()
        tools = [{"type": "google_search"}] if use_search else None

        def _invoke():
            kwargs = {
                "model": self.model,
                "system_instruction": system_instruction,
                "input": prompt,
                "store": False,
            }
            if tools:
                kwargs["tools"] = tools
            interaction = self._client.interactions.create(**kwargs)
            return interaction.output_text or ""

        return self._call_with_retry(_invoke)


class MockLLMClient:
    """Deterministic offline LLM client for --mock-llm runs and pytest."""

    def __init__(
        self,
        *,
        qa_approve: bool = True,
        qa_score: int = 88,
        preferred_venture_type: str = "digital_product",
        force_action: str | None = None,
    ) -> None:
        self.qa_approve = qa_approve
        self.qa_score = qa_score
        self.preferred_venture_type = preferred_venture_type
        self.force_action = force_action
        self.calls_made_in_run = 0

    def generate_grounded_text(
        self,
        *,
        system_instruction: str,
        prompt: str,
        use_search: bool = True,
    ) -> str:
        self.calls_made_in_run += 1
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
        self.calls_made_in_run += 1
        name = response_model.__name__

        if name == "ResearchBrief":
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
            for candidate in ("RESEARCHER", "BUILDER", "GROWTH", "QA_CRITIC", "CEO"):
                if candidate in system_instruction.upper():
                    role = candidate
                    break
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
            title = (
                "60-Second AI Side-Hustle Breakdown"
                if self.preferred_venture_type == "short_video"
                else "Freelance Runway & Pricing Calculator Pro"
            )
            return response_model.model_validate(
                {
                    "action": action,
                    "venture_type": self.preferred_venture_type,
                    "target_venture_id": None,
                    "title": title,
                    "thesis": "Solve an immediate pricing/runway pain point with zero external dependencies.",
                    "price_cents": 1200 if self.preferred_venture_type == "digital_product" else 0,
                    "spend_vendor": None,
                    "spend_amount_cents": 0,
                    "spend_purpose": "",
                    "rationale": "Zero-cost creation, strong margin, passes strict QA.",
                }
            )

        if name == "DigitalProductBlueprint":
            html_app = (
                "<!DOCTYPE html><html lang='en'><head><meta charset='UTF-8'>"
                "<meta name='viewport' content='width=device-width,initial-scale=1'>"
                "<title>Freelance Runway & Pricing Calculator</title>"
                "<style>body{font-family:system-ui;background:#0f172a;color:#f8fafc;padding:2rem;}"
                ".card{max-width:640px;margin:auto;background:#1e293b;padding:1.5rem;border-radius:12px;}"
                "input,button{padding:.6rem;margin:.4rem 0;width:100%;border-radius:8px;border:1px solid #334155;}"
                "button{background:#38bdf8;color:#0f172a;font-weight:700;cursor:pointer;}</style></head>"
                "<body><div class='card'><h1>Freelance Runway & Pricing Calculator</h1>"
                "<p>Calculate your sustainable hourly rate, tax buffer, and monthly runway.</p>"
                "<label>Monthly Expenses ($)</label><input id='exp' type='number' value='3500'>"
                "<label>Billable Hours / Month</label><input id='hrs' type='number' value='100'>"
                "<label>Tax & Buffer (%)</label><input id='tax' type='number' value='30'>"
                "<button onclick='calc()'>Calculate Rate</button><h2 id='out'></h2></div>"
                "<script>function calc(){const e=+exp.value,h=Math.max(1,+hrs.value),t=+tax.value/100;"
                "const r=(e/(1-t))/h;out.textContent='Minimum Hourly Rate: $'+r.toFixed(2);}"
                "calc();</script></body></html>"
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
                    "guide_markdown": (
                        "# Freelance Pricing Playbook\n\n"
                        "## 1. Never Price From Gross Salary\n"
                        "Account for 25-35% taxes, unbillable admin time, and equipment.\n\n"
                        "## 2. How to Use `index.html`\n"
                        "Open `index.html` in any browser—works 100% offline.\n"
                    ),
                    "readme_markdown": (
                        "# Freelance Runway & Pricing Calculator Pro\n\n"
                        "Includes `index.html` (interactive calculator) and `guide.md` (pricing playbook).\n"
                    ),
                }
            )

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
