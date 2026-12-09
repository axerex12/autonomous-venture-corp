"""5-role autonomous mini-company agents and their structured output schemas."""

from __future__ import annotations

from typing import List

from pydantic import BaseModel, Field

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
        self, portfolio_summary: str, treasury_summary: str, *, use_search: bool = False
    ) -> tuple[str, ResearchBrief]:
        raw_notes = self.llm.generate_grounded_text(
            system_instruction=ROLE_INSTRUCTIONS[AgentRole.RESEARCHER],
            prompt=(
                "Find 2 concrete, profitable opportunities for either a downloadable digital micro-product "
                "(sold on Lemon Squeezy) or a short-form educational video (YouTube Shorts).\n"
                f"Current Portfolio: {portfolio_summary}\n"
                f"Treasury: {treasury_summary}"
            ),
            use_search=use_search,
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

    def build_digital_product(self, title: str, thesis: str, price_cents: int) -> DigitalProductBlueprint:
        return self.llm.generate_structured(
            system_instruction=ROLE_INSTRUCTIONS[AgentRole.BUILDER],
            prompt=(
                f"Build a complete, high-utility digital product.\n"
                f"Title: {title}\nThesis: {thesis}\nTarget Price (cents): {price_cents}\n"
                "Requirements: html_tool must be a complete, working, offline-first HTML5+CSS+JS app "
                "with real interactive functionality (no TODOs or placeholders). Include a thorough guide_markdown."
            ),
            response_model=DigitalProductBlueprint,
            fast=False,
        )

    def build_short_video(self, title: str, thesis: str) -> ShortVideoBlueprint:
        return self.llm.generate_structured(
            system_instruction=ROLE_INSTRUCTIONS[AgentRole.BUILDER],
            prompt=(
                f"Create a production-ready short-form vertical video blueprint (20-45 seconds total).\n"
                f"Title: {title}\nThesis: {thesis}\n"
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
                "Set approved=false if there are placeholders, broken code, copyright risks, or spam.\n\n"
                f"{summary_payload}"
            ),
            response_model=QAReviewResult,
            fast=False,
        )
