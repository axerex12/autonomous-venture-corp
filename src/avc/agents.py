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
        "You are RESEARCHER in Autonomous Venture Corp. Identify high-margin, zero-upfront-cost "
        "digital products or short-form videos that can be built with code/media and sold via Lemon Squeezy or YouTube."
    ),
    AgentRole.CEO: (
        "You are CEO of Autonomous Venture Corp. Maximize long-term net profit with a strict $0 starting budget. "
        "Keep discussions concise, avoid circular debate, and ship high-quality ventures. "
        "If an action requires an external account, API key, or owner approval that agents cannot create themselves, "
        "choose action='request_human_help' with clear instructions. Respect any DECLINED human requests and pivot."
    ),
    AgentRole.BUILDER: (
        "You are BUILDER in Autonomous Venture Corp. Design and build complete, working, self-contained "
        "digital tools, templates, and video render specs with zero broken placeholders."
    ),
    AgentRole.GROWTH: (
        "You are GROWTH in Autonomous Venture Corp. Craft clear positioning, SEO titles, pricing, and launch copy "
        "that converts without spam or clickbait."
    ),
    AgentRole.QA_CRITIC: (
        "You are QA_CRITIC in Autonomous Venture Corp. You hold hard veto power before publishing. "
        "Reject anything broken, generic, placeholder-filled, copyrighted, or violating platform ToS."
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
    ) -> tuple[str, ResearchBrief]:
        prompt_parts = [
            "Find 2 concrete, profitable opportunities for either a downloadable digital micro-product "
            "(sold on Lemon Squeezy) or a short-form educational video (YouTube Shorts).",
            f"Current Portfolio: {portfolio_summary}",
            f"Treasury: {treasury_summary}",
        ]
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
    ) -> ProductSpec:
        playbook_section = f"\nCompany Playbook Lessons:\n{playbook_text}\n" if playbook_text else ""
        return self.llm.generate_structured(
            system_instruction=ROLE_INSTRUCTIONS[AgentRole.BUILDER],
            prompt=(
                "Design a detailed technical specification for a multi-file offline-first web toolkit.\n"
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
    ) -> MultiFileProductCode:
        playbook_section = f"\nCompany Playbook Lessons:\n{playbook_text}\n" if playbook_text else ""
        return self.llm.generate_structured(
            system_instruction=ROLE_INSTRUCTIONS[AgentRole.BUILDER],
            prompt=(
                "Implement the complete core web application as separate clean files in `files`:\n"
                "- index.html (semantic HTML5 linking styles.css, data.js, app.js; all inputs must have placeholders)\n"
                "- styles.css (polished responsive dark/light styling)\n"
                "- data.js (rich pre-built domain templates/presets)\n"
                "- app.js (real interactive logic, localStorage persistence, and CSV/JSON Blob download export)\n"
                "Zero external network dependencies, zero TODO/FIXME/placeholder markers.\n\n"
                f"ProductSpec:\n{spec.model_dump_json(indent=2)}\n"
                f"Thesis: {thesis}\n"
                f"{playbook_section}"
            ),
            response_model=MultiFileProductCode,
            fast=False,
        )

    def polish_and_package(
        self,
        spec: ProductSpec,
        existing_files: Dict[str, str],
        validation_summary: str,
    ) -> PolishPackage:
        files_preview = json.dumps(
            {k: v[:1500] for k, v in existing_files.items()},
            indent=2,
        )
        return self.llm.generate_structured(
            system_instruction=ROLE_INSTRUCTIONS[AgentRole.BUILDER],
            prompt=(
                "Polish and package this digital product for release.\n"
                "Write a comprehensive guide_markdown (>= 400 chars, actionable user playbook) and "
                "readme_markdown. Optionally include updated_files if any UX/polish improvements are needed, "
                "and list smoke_checks performed.\n\n"
                f"ProductSpec:\n{spec.model_dump_json(indent=2)}\n"
                f"Validation Summary: {validation_summary}\n"
                f"Existing Files Preview:\n{files_preview}"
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
                "Evaluate real code richness, multi-file completeness (HTML/CSS/JS/data/docs), "
                "interactivity, persistence/export, and deterministic validation metrics. "
                "Set approved=false if there are placeholders, broken code, thin/trivial output, "
                "copyright risks, or spam.\n\n"
                f"{summary_payload}"
            ),
            response_model=QAReviewResult,
            fast=False,
        )
