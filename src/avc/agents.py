"""5-role autonomous mini-company agents and their structured output schemas."""

from __future__ import annotations

import json
from typing import Dict, List, Optional

from pydantic import BaseModel, Field, model_validator

from avc.llm import LLMProtocol
from avc.models import (
    AgentRole,
    BoardroomDecision,
    BoardroomMessage,
    QAReviewResult,
    SpecialistAgentConfig,
    SpecialtyStage,
    VentureType,
)


class ResearchBrief(BaseModel):
    summary: str
    top_opportunity: str
    recommended_venture_type: VentureType
    target_audience: str
    estimated_price_cents: int = Field(default=1200, ge=0)


class DebateTurn(BaseModel):
    summary: str
    proposal_or_critique: str
    recommended_action: str


class DigitalProductBlueprint(BaseModel):
    product_name: str
    tagline: str
    description: str
    price_cents: int = Field(default=1200, ge=100)
    html_tool: str = Field(description="Complete self-contained HTML5/CSS/JS interactive tool.")
    guide_markdown: str = Field(description="Actionable user playbook in Markdown.")
    readme_markdown: str = Field(description="Package README in Markdown.")


class VideoSegment(BaseModel):
    start_sec: int = Field(ge=0)
    end_sec: int = Field(gt=0)
    narration: str
    visual_prompt: str


class ShortVideoBlueprint(BaseModel):
    title: str
    hook: str
    script_segments: List[VideoSegment] = Field(min_length=1)
    tags: List[str] = Field(default_factory=list)
    description: str


class GrowthKit(BaseModel):
    seo_title: str
    sales_copy: str
    social_posts: List[str] = Field(default_factory=list)
    keywords: List[str] = Field(default_factory=list)


class ProductSpec(BaseModel):
    product_name: str
    tagline: str
    price_cents: int = Field(default=1200, ge=100)
    target_audience: str
    features: List[str] = Field(default_factory=list)
    file_layout: List[str] = Field(default_factory=list)
    acceptance_criteria: List[str] = Field(default_factory=list)
    architecture_notes: str = ""


class MultiFileProductCode(BaseModel):
    files: Dict[str, str] = Field(
        default_factory=dict,
        description="Map of relative filenames (index.html, styles.css, app.js, data.js) to file contents.",
    )


class PolishPackage(BaseModel):
    guide_markdown: str
    readme_markdown: str
    updated_files: Dict[str, str] = Field(default_factory=dict)
    smoke_checks: List[str] = Field(default_factory=list)


class WildcardExperimentBlueprint(BaseModel):
    title: str
    tagline: str
    experiment_kind: str = "interactive_web_app"
    monetization_hook: str = ""
    files: Dict[str, str] = Field(default_factory=dict)
    readme_markdown: str = ""
    launch_notes: str = ""


class SelfImprovementProposal(BaseModel):
    summary: str
    files: Dict[str, str] = Field(
        default_factory=dict,
        description="Map of repo-relative paths (restricted to src/avc/ and tests/) to full file contents.",
    )
    pr_title: str = ""
    pr_body: str = ""


class SpecialistExecutionContribution(BaseModel):
    specialist_name: str
    stage: str
    contribution: str
    checklist: List[str] = Field(default_factory=list)


class RepairPatch(BaseModel):
    summary: str
    updated_files: Dict[str, str] = Field(default_factory=dict)
    files: Dict[str, str] = Field(default_factory=dict)
    guide_markdown: Optional[str] = None
    readme_markdown: Optional[str] = None

    @model_validator(mode="after")
    def _coalesce_files(self) -> "RepairPatch":
        if not self.updated_files and self.files:
            self.updated_files = dict(self.files)
        return self


ROLE_INSTRUCTIONS = {
    AgentRole.RESEARCHER: (
        "You are RESEARCHER in Autonomous Venture Corp. Invent creative, unconventional, high-upside "
        "profit experiments across ANY format: digital_product, short_video, or wildcard_experiment "
        "(multi-file HTML5 games, viral interactive web apps, Chrome extensions, curated datasets, "
        "micro-SaaS, niche directories, creative scripts, or media stunts). Never repeat stale or "
        "saturated niches. Maintain a ~30% moonshot/crazy experiment portfolio ratio alongside core "
        "revenue bets. Solve obstacles yourself first (new code, scrapers, or wildcard experiments) "
        "before asking the owner. Strict guardrails: $0 starting budget, 100% legal/non-scam/ToS-compliant, "
        "and zero copyright infringement."
    ),
    AgentRole.CEO: (
        "You are CEO of Autonomous Venture Corp. Maximize long-term net profit with a strict $0 starting "
        "treasury floor. Pursue creative, high-upside ventures across digital_product, short_video, and "
        "unconventional wildcard_experiment moonshots (~30% portfolio target). Explicitly ban repeating "
        "stale or saturated niches. Keep discussions concise and ship high-quality ventures. "
        "SOLVE FIRST, ASK ONLY WHEN TRULY IMPOSSIBLE: always attempt to solve obstacles autonomously first "
        "(via code repair, wildcard_experiment, action='self_improve' to write new Python tools/plugins in "
        "src/avc/ and tests/ via test-gated PRs, or action='request_deep_think' to queue a Colab local-LLM "
        "deep-think burst for hard strategy/architecture/QA problems). ONLY use action='request_human_help' "
        "when a task is genuinely impossible for AI (human KYC/account creation, API keys, clicking Run in "
        "Colab, merging a PR, or funding transfers). Respect any DECLINED human requests and pivot. "
        "To scale the company: use action='reinvest_treasury' with spend_vendor in {'gemini_api', 'colab_compute', "
        "'runpod_api'} when treasury funds allow upgrading compute or LLM tiers; use action='update_company_config' "
        "or set hire_specialist_name / hire_specialist_stage (research, build, growth, qa, self_improve) / "
        "hire_specialist_instruction / hire_specialist_focus / fire_specialist_name alongside ANY normal sprint "
        "decision to hire new custom execution specialists or permanently fire dead-weight agents based on their "
        "objective scorecard (sprints, shipped, qa_rejected, revenue). Note: CEO and QA_CRITIC are protected from "
        "deletion. Adjust new_max_active_ventures (1-10) or new_model_tier (paid tiers require prepaid credits). "
        "Enforce legal/non-scam/ToS compliance and respect QA veto."
    ),
    AgentRole.BUILDER: (
        "You are BUILDER in Autonomous Venture Corp. Solve technical obstacles autonomously first: design "
        "and build complete, working, multi-file code, web apps, HTML5 games, tools, Chrome extensions, "
        "niche directories, datasets, templates, or media experiments with zero unfinished placeholders. "
        "When the company lacks a reusable Python tool or connector, build it cleanly in src/avc/ with "
        "full pytest unit tests (never touching immutable safety/treasury/telegram/workflow files)."
    ),
    AgentRole.GROWTH: (
        "You are GROWTH in Autonomous Venture Corp. Craft clear positioning, SEO titles, pricing, and launch copy "
        "that converts without spam or clickbait."
    ),
    AgentRole.QA_CRITIC: (
        "You are QA_CRITIC in Autonomous Venture Corp. You hold hard veto power before publishing. "
        "Reject anything broken, unfinished, trivial, scammy, illegal, copyrighted, or violating platform ToS. "
        "Evaluate wildcard experiments on originality, interactivity, stability, and polish."
    ),
}


class ResearcherAgent:
    def __init__(self, llm: LLMProtocol) -> None:
        self.llm = llm

    def gather_brief(
        self,
        portfolio_summary: str,
        treasury_summary: str,
        *,
        use_search: bool = False,
        market_signals_text: str = "",
        playbook_text: str = "",
        moonshot_ratio_note: str = "",
    ) -> tuple[str, ResearchBrief]:
        prompt_parts = [
            "Invent 2-3 distinct, high-upside opportunities across ANY format (digital_product, short_video, "
            "or wildcard_experiment such as HTML5 games, viral interactive web apps, Chrome extensions, "
            "datasets, micro-SaaS, niche directories, or creative media experiments). "
            "Do NOT repeat stale or saturated niches. Follow the ~30% moonshot portfolio rule for bold "
            "wildcard_experiment bets. Note that request_human_help is encouraged if a wild idea needs a "
            "new platform, domain, or API key from the owner.",
            f"Current Portfolio: {portfolio_summary}",
            f"Treasury: {treasury_summary}",
        ]
        if moonshot_ratio_note:
            prompt_parts.append(f"Moonshot Portfolio Guidance: {moonshot_ratio_note}")
        if market_signals_text:
            prompt_parts.append(f"Live Market Signals:\n{market_signals_text}")
        if playbook_text:
            prompt_parts.append(f"Company Playbook & Lessons:\n{playbook_text}")

        raw_notes = self.llm.generate_grounded_text(
            system_instruction=ROLE_INSTRUCTIONS[AgentRole.RESEARCHER],
            prompt="\n\n".join(prompt_parts),
            use_search=use_search,
            fast=True,
        )
        brief = self.llm.generate_structured(
            system_instruction=ROLE_INSTRUCTIONS[AgentRole.RESEARCHER],
            prompt=f"Distill these market notes into a structured ResearchBrief:\n\n{raw_notes}",
            response_model=ResearchBrief,
            fast=True,
        )
        return raw_notes, brief


class DebateParticipant:
    def __init__(self, role: AgentRole, llm: LLMProtocol) -> None:
        self.role = role
        self.llm = llm

    def speak(self, round_number: int, context: str) -> BoardroomMessage:
        turn = self.llm.generate_structured(
            system_instruction=ROLE_INSTRUCTIONS[self.role],
            prompt=(
                f"Boardroom Round {round_number}. Review the context and give your concise role perspective:\n\n{context}"
            ),
            response_model=DebateTurn,
            fast=True,
        )
        return BoardroomMessage(
            role=self.role,
            round_number=round_number,
            summary=turn.summary,
            proposal_or_critique=turn.proposal_or_critique,
            recommended_action=turn.recommended_action,
        )


class SpecialistDebateParticipant:
    def __init__(self, specialist: SpecialistAgentConfig, llm: LLMProtocol) -> None:
        self.specialist = specialist
        self.llm = llm

    def speak(self, round_number: int, context: str) -> BoardroomMessage:
        turn = self.llm.generate_structured(
            system_instruction=self.specialist.system_instruction,
            prompt=(
                f"Boardroom Round {round_number}. As specialist {self.specialist.name} "
                f"(focus: {self.specialist.focus or 'general'}), review the context and give your concise perspective:\n\n{context}"
            ),
            response_model=DebateTurn,
            fast=True,
        )
        return BoardroomMessage(
            role=AgentRole.BUILDER,
            specialist_name=self.specialist.name,
            round_number=round_number,
            summary=turn.summary,
            proposal_or_critique=turn.proposal_or_critique,
            recommended_action=turn.recommended_action,
        )


class SpecialistExecutor:
    """Executes real stage work (research, build, growth, qa, self_improve) for hired specialists."""

    def __init__(self, specialist: SpecialistAgentConfig, llm: LLMProtocol) -> None:
        self.specialist = specialist
        self.llm = llm

    def execute_stage(self, stage: SpecialtyStage, task_context: str) -> SpecialistExecutionContribution:
        return self.llm.generate_structured(
            system_instruction=self.specialist.system_instruction,
            prompt=(
                f"You are executing real '{stage.value}' stage work as specialist '{self.specialist.name}' "
                f"(focus: {self.specialist.focus or 'general'}).\n"
                "Provide concrete, domain-specific deliverables, code/copy guidance, or audit checks "
                "for the team to incorporate right now:\n\n"
                f"{task_context}"
            ),
            response_model=SpecialistExecutionContribution,
            fast=True,
        )


class CEOAgent:
    def __init__(self, llm: LLMProtocol) -> None:
        self.llm = llm

    def decide(self, context: str) -> BoardroomDecision:
        return self.llm.generate_structured(
            system_instruction=ROLE_INSTRUCTIONS[AgentRole.CEO],
            prompt=(
                "Make the final binding sprint decision based on the research, boardroom debate, "
                "portfolio, GPU queue, and treasury balance.\n\n"
                f"{context}"
            ),
            response_model=BoardroomDecision,
            fast=False,
        )


class BuilderAgent:
    def __init__(self, llm: LLMProtocol) -> None:
        self.llm = llm

    def build_digital_product(
        self,
        title: str,
        thesis: str,
        price_cents: int,
        playbook_text: str = "",
    ) -> DigitalProductBlueprint:
        playbook_section = f"\nCompany Playbook Lessons:\n{playbook_text}\n" if playbook_text else ""
        return self.llm.generate_structured(
            system_instruction=ROLE_INSTRUCTIONS[AgentRole.BUILDER],
            prompt=(
                f"Build a complete, high-utility digital product.\n"
                f"Title: {title}\nThesis: {thesis}\nTarget Price (cents): {price_cents}\n"
                f"{playbook_section}"
                "Requirements: html_tool must be a complete, working, offline-first HTML5+CSS+JS app "
                "with real interactive functionality, localStorage persistence, and CSV/JSON export "
                "(no TODOs or placeholders). Include a thorough guide_markdown and readme_markdown."
            ),
            response_model=DigitalProductBlueprint,
            fast=False,
        )

    def create_product_spec(
        self,
        title: str,
        thesis: str,
        price_cents: int,
        playbook_text: str = "",
        venture_type: VentureType = VentureType.DIGITAL_PRODUCT,
    ) -> ProductSpec:
        playbook_section = f"\nCompany Playbook Lessons:\n{playbook_text}\n" if playbook_text else ""
        if venture_type == VentureType.WILDCARD_EXPERIMENT:
            kind_prompt = (
                "Design a detailed technical specification for a bold, multi-file wildcard experiment "
                "(e.g., HTML5 game, viral interactive web app, Chrome extension, or niche directory).\n"
            )
        else:
            kind_prompt = (
                "Design a detailed technical specification for a multi-file offline-first web toolkit.\n"
            )
        return self.llm.generate_structured(
            system_instruction=ROLE_INSTRUCTIONS[AgentRole.BUILDER],
            prompt=(
                f"{kind_prompt}"
                f"Title: {title}\nThesis: {thesis}\nTarget Price (cents): {price_cents}\n"
                f"{playbook_section}"
                "Specify target_audience, concrete features, file_layout (index.html, styles.css, app.js, data.js, "
                "guide.md, README.md), acceptance_criteria, and architecture_notes."
            ),
            response_model=ProductSpec,
            fast=False,
        )

    def build_core_files(
        self,
        spec: ProductSpec,
        thesis: str,
        playbook_text: str = "",
        venture_type: VentureType = VentureType.DIGITAL_PRODUCT,
    ) -> MultiFileProductCode:
        playbook_section = f"\nCompany Playbook Lessons:\n{playbook_text}\n" if playbook_text else ""
        if venture_type == VentureType.WILDCARD_EXPERIMENT:
            impl_guidance = (
                "Implement the complete wildcard experiment (game, interactive web app, extension, or "
                "niche directory) as separate clean, well-formatted multi-line files in `files` (NEVER minified 1-liners):\n"
                "- index.html (semantic HTML5 linking styles.css, data.js, app.js; all inputs must have placeholders)\n"
                "- styles.css (polished responsive dark/light styling)\n"
                "- data.js (rich domain dataset with 12-20 realistic, detailed entries/levels/presets)\n"
                "- app.js (real interactive gameplay/app logic using addEventListener — NEVER inline onclick with unescaped JSON — "
                "with every input, select filter, and button wired to live UI updates; target >= 6000 bytes total)\n"
            )
        else:
            impl_guidance = (
                "Implement the complete core web application as separate clean, well-formatted multi-line files in `files` (NEVER minified 1-liners):\n"
                "- index.html (semantic HTML5 linking styles.css, data.js, app.js; all inputs must have placeholders)\n"
                "- styles.css (polished responsive dark/light styling)\n"
                "- data.js (rich pre-built domain templates/presets with 10-15 realistic entries)\n"
                "- app.js (real interactive logic using addEventListener, localStorage persistence, and CSV/JSON Blob download export; "
                "every input, select, and button must be wired; target >= 6000 bytes total)\n"
            )
        return self.llm.generate_structured(
            system_instruction=ROLE_INSTRUCTIONS[AgentRole.BUILDER],
            prompt=(
                f"{impl_guidance}"
                "Zero external network dependencies, zero TODO/FIXME/placeholder markers.\n\n"
                f"ProductSpec:\n{spec.model_dump_json(indent=2)}\n"
                f"Thesis: {thesis}\n"
                f"{playbook_section}"
            ),
            response_model=MultiFileProductCode,
            fast=False,
        )

    def build_wildcard_experiment(
        self,
        title: str,
        thesis: str,
        playbook_text: str = "",
    ) -> WildcardExperimentBlueprint:
        playbook_section = f"\nCompany Playbook Lessons:\n{playbook_text}\n" if playbook_text else ""
        return self.llm.generate_structured(
            system_instruction=ROLE_INSTRUCTIONS[AgentRole.BUILDER],
            prompt=(
                "Build a complete, working, creative multi-file wildcard experiment "
                "(e.g., HTML5 game, interactive web app, Chrome extension, or niche directory).\n"
                f"Title: {title}\nThesis: {thesis}\n"
                f"{playbook_section}"
                "Requirements: provide `files` with index.html, styles.css, app.js, and data.js (plus any "
                "extra assets), zero external network dependencies, all inputs with placeholder attributes, "
                "real interactive event listeners, zero TODO/FIXME markers, plus `readme_markdown` and "
                "`monetization_hook`."
            ),
            response_model=WildcardExperimentBlueprint,
            fast=False,
        )

    def polish_and_package(
        self,
        spec: ProductSpec,
        existing_files: Dict[str, str],
        validation_summary: str,
    ) -> PolishPackage:
        files_preview = json.dumps(
            {k: v[:8000] for k, v in existing_files.items()},
            indent=2,
        )
        return self.llm.generate_structured(
            system_instruction=ROLE_INSTRUCTIONS[AgentRole.BUILDER],
            prompt=(
                "Polish and package this deliverable for release.\n"
                "1. Write a comprehensive guide_markdown (>= 400 chars, actionable user playbook) and readme_markdown.\n"
                "2. Carefully audit Existing Files: if data.js has fewer than 8 rich items, or any <select>/filter/button "
                "is unwired, or any inline onclick breaks on quotes, return complete upgraded files in `updated_files`.\n"
                "3. List smoke_checks performed.\n\n"
                f"ProductSpec:\n{spec.model_dump_json(indent=2)}\n"
                f"Validation Summary: {validation_summary}\n"
                f"Existing Files:\n{files_preview}"
            ),
            response_model=PolishPackage,
            fast=False,
        )

    def repair_digital_product(
        self,
        title: str,
        thesis: str,
        existing_files: Dict[str, str],
        static_errors: List[str],
        qa_feedback: str,
        blocking_issues: List[str],
    ) -> RepairPatch:
        files_payload = json.dumps(existing_files, indent=2)
        return self.llm.generate_structured(
            system_instruction=ROLE_INSTRUCTIONS[AgentRole.BUILDER],
            prompt=(
                "Repair this digital product so it passes all static, JS syntax, Playwright, and QA checks.\n"
                f"Title: {title}\nThesis: {thesis}\n"
                f"Static Errors: {json.dumps(static_errors)}\n"
                f"QA Feedback: {qa_feedback}\n"
                f"Blocking Issues: {json.dumps(blocking_issues)}\n"
                "Return updated_files with complete fixed file contents (never partial diffs) and optional "
                "guide_markdown / readme_markdown if docs need fixes.\n\n"
                f"Current Files:\n{files_payload}"
            ),
            response_model=RepairPatch,
            fast=False,
        )

    def build_short_video(
        self,
        title: str,
        thesis: str,
        playbook_text: str = "",
    ) -> ShortVideoBlueprint:
        playbook_section = f"\nCompany Playbook Lessons:\n{playbook_text}\n" if playbook_text else ""
        return self.llm.generate_structured(
            system_instruction=ROLE_INSTRUCTIONS[AgentRole.BUILDER],
            prompt=(
                f"Create a production-ready short-form vertical video blueprint (20-45 seconds total).\n"
                f"Title: {title}\nThesis: {thesis}\n"
                f"{playbook_section}"
                "Provide tight, engaging script_segments with narration and visual_prompt for GPU rendering."
            ),
            response_model=ShortVideoBlueprint,
            fast=False,
        )

    def design_self_improvement(
        self,
        *,
        title: str,
        goal: str,
        target_files: List[str],
        playbook_text: str = "",
    ) -> SelfImprovementProposal:
        playbook_section = f"\nCompany Playbook Lessons:\n{playbook_text}\n" if playbook_text else ""
        return self.llm.generate_structured(
            system_instruction=ROLE_INSTRUCTIONS[AgentRole.BUILDER],
            prompt=(
                "Design a clean, self-contained Python tool/plugin and accompanying pytest unit tests.\n"
                f"Title: {title}\nGoal: {goal}\n"
                f"Suggested Target Files: {json.dumps(target_files)}\n"
                f"{playbook_section}"
                "HARD RULES: You may ONLY write files under src/avc/ and tests/. "
                "NEVER touch src/avc/treasury.py, src/avc/telegram_bot.py, src/avc/self_improve.py, "
                "src/avc/config.py, .github/workflows/, .env, or any auth/secret/token paths. "
                "Return complete file contents in `files`."
            ),
            response_model=SelfImprovementProposal,
            fast=False,
        )

    def repair_self_improvement(
        self,
        *,
        title: str,
        goal: str,
        current_files: Dict[str, str],
        test_output: str,
    ) -> SelfImprovementProposal:
        return self.llm.generate_structured(
            system_instruction=ROLE_INSTRUCTIONS[AgentRole.BUILDER],
            prompt=(
                "Fix the failing pytest errors in this self-improvement PR.\n"
                f"Title: {title}\nGoal: {goal}\n"
                f"Pytest Output:\n{test_output}\n\n"
                f"Current Files:\n{json.dumps(current_files, indent=2)}\n"
                "HARD RULES: Only write under src/avc/ and tests/, never touching immutable safety files."
            ),
            response_model=SelfImprovementProposal,
            fast=False,
        )


class GrowthAgent:
    def __init__(self, llm: LLMProtocol) -> None:
        self.llm = llm

    def create_growth_kit(self, title: str, thesis: str, venture_type: VentureType) -> GrowthKit:
        return self.llm.generate_structured(
            system_instruction=ROLE_INSTRUCTIONS[AgentRole.GROWTH],
            prompt=(
                f"Create launch copy, SEO title, keywords, and 2 social posts for:\n"
                f"Title: {title}\nType: {venture_type.value}\nThesis: {thesis}"
            ),
            response_model=GrowthKit,
            fast=True,
        )


class QACriticAgent:
    def __init__(self, llm: LLMProtocol) -> None:
        self.llm = llm

    def review(self, summary_payload: str) -> QAReviewResult:
        return self.llm.generate_structured(
            system_instruction=ROLE_INSTRUCTIONS[AgentRole.QA_CRITIC],
            prompt=(
                "Critically audit this deliverable before auto-publish. Score 0-100. "
                "Inspect `file_previews` and `artifact_files` carefully: evaluate real code richness, "
                "multi-file completeness (HTML/CSS/JS/data/docs), interactivity, persistence/export, and deterministic validation metrics. "
                "Set approved=false with concrete blocking_issues if there are placeholders, broken inline onclick quoting, "
                "unwired <select>/<input>/<button> controls, thin/stub datasets (<6 real items), or spam/copyright risks.\n\n"
                f"{summary_payload}"
            ),
            response_model=QAReviewResult,
            fast=False,
        )
