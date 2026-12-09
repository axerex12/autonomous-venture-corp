"""Pydantic v2 domain models for Autonomous Venture Corp."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field


def utc_now() -> datetime:
    """Return timezone-aware UTC timestamp."""
    return datetime.now(timezone.utc)


class AgentRole(str, Enum):
    CEO = "CEO"
    RESEARCHER = "RESEARCHER"
    BUILDER = "BUILDER"
    GROWTH = "GROWTH"
    QA_CRITIC = "QA_CRITIC"


class VentureType(str, Enum):
    DIGITAL_PRODUCT = "digital_product"
    SHORT_VIDEO = "short_video"
    WILDCARD_EXPERIMENT = "wildcard_experiment"


class VentureStatus(str, Enum):
    PROPOSED = "proposed"
    BUILDING = "building"
    AWAITING_GPU = "awaiting_gpu"
    AWAITING_HUMAN = "awaiting_human"
    QA_REVIEW = "qa_review"
    QA_REJECTED = "qa_rejected"
    PUBLISHED = "published"
    KILLED = "killed"


class VenturePhase(str, Enum):
    SPEC = "spec"
    BUILD_CORE = "build_core"
    BUILD_POLISH = "build_polish"
    LAUNCH_PAGE = "launch_page"
    POST_LAUNCH = "post_launch"


class HumanRequestStatus(str, Enum):
    OPEN = "open"
    RESOLVED = "resolved"
    DECLINED = "declined"


class HumanRequestCategory(str, Enum):
    API_KEY = "api_key"
    ACCOUNT_SETUP = "account_setup"
    APPROVAL = "approval"
    OTHER = "other"


class LedgerEntryType(str, Enum):
    REVENUE = "revenue"
    EXPENSE = "expense"


class GPUJobStatus(str, Enum):
    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"


class ModelTier(str, Enum):
    FREE = "free"
    PAID_FLASH = "paid_flash"
    PAID_PRO = "paid_pro"


class SpecialtyStage(str, Enum):
    RESEARCH = "research"
    BUILD = "build"
    GROWTH = "growth"
    QA = "qa"
    SELF_IMPROVE = "self_improve"
    GENERAL = "general"


class SpecialistAgentConfig(BaseModel):
    name: str
    system_instruction: str
    focus: str = ""
    specialty_stage: SpecialtyStage = SpecialtyStage.GENERAL
    active: bool = True
    sprints_participated: int = Field(default=0, ge=0)
    ventures_shipped: int = Field(default=0, ge=0)
    ventures_qa_rejected: int = Field(default=0, ge=0)
    revenue_cents: int = Field(default=0, ge=0)
    last_active_sprint: str = ""
    hired_at: datetime = Field(default_factory=utc_now)


class CompanyConfig(BaseModel):
    model_tier: ModelTier = ModelTier.FREE
    max_active_ventures: int = Field(default=3, ge=1, le=10)
    max_specialists: int = Field(default=4, ge=0, le=6)
    daily_call_budget_override: Optional[int] = Field(default=None, ge=50, le=2000)
    smart_model_daily_cap_override: Optional[int] = Field(default=None, ge=0, le=500)
    colab_cu_monthly_budget: float = Field(default=200.0, ge=50.0, le=2000.0)
    gemini_prepaid_cents: int = Field(default=0, ge=0)
    colab_prepaid_cents: int = Field(default=0, ge=0)
    runpod_credit_cents: int = Field(default=0, ge=0)
    specialists: List[SpecialistAgentConfig] = Field(default_factory=list)
    updated_at: datetime = Field(default_factory=utc_now)


class BoardroomMessage(BaseModel):
    role: AgentRole
    specialist_name: Optional[str] = None
    round_number: int = Field(ge=0)
    summary: str
    proposal_or_critique: str
    recommended_action: str

    @property
    def speaker_label(self) -> str:
        return self.specialist_name or self.role.value


class BoardroomDecision(BaseModel):
    action: Literal[
        "launch_venture",
        "advance_venture",
        "iterate_venture",
        "resume_gpu_venture",
        "reinvest_treasury",
        "update_company_config",
        "self_improve",
        "request_deep_think",
        "kill_venture",
        "request_human_help",
        "hold_and_monitor",
    ]
    venture_type: Optional[VentureType] = None
    target_venture_id: Optional[str] = None
    title: str = ""
    thesis: str = ""
    price_cents: int = Field(default=900, ge=0)
    spend_vendor: Optional[str] = None
    spend_amount_cents: int = Field(default=0, ge=0)
    spend_purpose: str = ""
    help_category: Optional[HumanRequestCategory] = None
    help_title: str = ""
    help_why: str = ""
    help_instructions: str = ""
    help_required_secrets: List[str] = Field(default_factory=list)
    hire_specialist_name: str = ""
    hire_specialist_instruction: str = ""
    hire_specialist_focus: str = ""
    hire_specialist_stage: Optional[SpecialtyStage] = None
    retire_specialist_name: str = ""
    fire_specialist_name: str = ""
    new_max_active_ventures: Optional[int] = None
    new_model_tier: Optional[ModelTier] = None
    improve_title: str = ""
    improve_goal: str = ""
    improve_target_files: List[str] = Field(default_factory=list)
    deep_think_prompt: str = ""
    deep_think_context: str = ""
    rationale: str = ""


class QAReviewResult(BaseModel):
    approved: bool
    score: int = Field(ge=0, le=100)
    policy_violations: List[str] = Field(default_factory=list)
    blocking_issues: List[str] = Field(default_factory=list)
    feedback: str = ""


class AgentEvent(BaseModel):
    event_id: str
    seq: int = 0
    timestamp: datetime = Field(default_factory=utc_now)
    sprint_id: str = ""
    actor_role: str
    specialist_name: Optional[str] = None
    kind: Literal[
        "sprint_start",
        "research_signals",
        "research_brief",
        "specialist_work",
        "debate_turn",
        "decision",
        "roster_hire",
        "roster_fire",
        "roster_retire",
        "plan_spec",
        "build_step",
        "qa_check",
        "qa_veto",
        "qa_pass",
        "repair_pass",
        "gpu_queue",
        "publish",
        "self_improve",
        "human_request",
        "sprint_end",
    ]
    bubble_type: Literal["speech", "thought", "action", "none"] = "action"
    room: Literal[
        "research_desk",
        "boardroom",
        "whiteboard",
        "builder_desk",
        "growth_desk",
        "qa_lab",
        "gpu_rack",
        "coffee_nook",
        "entrance",
    ] = "boardroom"
    mood: Literal[
        "neutral",
        "thinking",
        "talking",
        "excited",
        "alert",
        "celebrating",
        "veto",
        "leaving",
    ] = "neutral"
    title: str
    text: str
    detail: str = ""
    duration_ms: int = 0
    model: str = ""
    venture_id: Optional[str] = None
    metadata: Dict[str, Any] = Field(default_factory=dict)


class SprintMeeting(BaseModel):
    sprint_id: str
    started_at: datetime = Field(default_factory=utc_now)
    finished_at: Optional[datetime] = None
    status: Literal["completed", "paused", "skipped_budget", "error"] = "completed"
    research_brief: str = ""
    messages: List[BoardroomMessage] = Field(default_factory=list)
    decision: Optional[BoardroomDecision] = None
    qa_result: Optional[QAReviewResult] = None
    outcome_summary: str = ""
    llm_calls_used: int = 0
    market_signals: List[Dict[str, Any]] = Field(default_factory=list)
    repair_passes: int = 0
    model_usage: Dict[str, int] = Field(default_factory=dict)
    events: List[AgentEvent] = Field(default_factory=list)


class VentureRecord(BaseModel):
    venture_id: str
    title: str
    venture_type: VentureType
    status: VentureStatus = VentureStatus.PROPOSED
    phase: VenturePhase = VenturePhase.SPEC
    phase_sprint_count: int = 0
    thesis: str = ""
    price_cents: int = Field(default=0, ge=0)
    artifact_dir: str = ""
    bundle_path: str = ""
    external_id: str = ""
    published_url: str = ""
    demo_url: str = ""
    spec: Dict[str, Any] = Field(default_factory=dict)
    dry_run: bool = True
    qa_score: Optional[int] = None
    qa_feedback: str = ""
    gpu_job_id: Optional[str] = None
    revenue_cents: int = Field(default=0, ge=0)
    contributing_specialists: List[str] = Field(default_factory=list)
    metadata: Dict[str, Any] = Field(default_factory=dict)
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)


class GPUJob(BaseModel):
    job_id: str
    venture_id: str
    job_type: Literal["short_video_render", "image_pack", "deep_think_llm"] = "short_video_render"
    status: GPUJobStatus = GPUJobStatus.QUEUED
    spec_path: str
    output_path: str = ""
    estimated_cu: float = Field(default=0.3, ge=0.0)
    actual_cu: float = Field(default=0.0, ge=0.0)
    error_message: str = ""
    consumed: bool = False
    created_at: datetime = Field(default_factory=utc_now)
    completed_at: Optional[datetime] = None


class SelfImprovementRecord(BaseModel):
    improvement_id: str
    title: str
    goal: str
    branch_name: str = ""
    status: Literal["pr_opened", "dry_run_passed", "rejected_safety", "failed_tests"]
    files_changed: List[str] = Field(default_factory=list)
    pr_url: str = ""
    repair_passes: int = 0
    error_summary: str = ""
    created_at: datetime = Field(default_factory=utc_now)


class LedgerEntry(BaseModel):
    entry_id: str
    entry_type: LedgerEntryType
    amount_cents: int = Field(gt=0)
    vendor: str
    venture_id: Optional[str] = None
    description: str
    external_ref: Optional[str] = None
    created_at: datetime = Field(default_factory=utc_now)


class SpendRequest(BaseModel):
    vendor: str
    amount_cents: int = Field(gt=0)
    venture_id: Optional[str] = None
    purpose: str


class SpendDecision(BaseModel):
    approved: bool
    reason: str
    available_before_cents: int
    available_after_cents: int
    ledger_entry_id: Optional[str] = None


class CompanyState(BaseModel):
    paused: bool = False
    pause_reason: str = ""
    sprint_count: int = 0
    last_sprint_id: Optional[str] = None
    last_sprint_at: Optional[datetime] = None
    llm_calls_today: int = 0
    llm_calls_date: str = ""
    smart_model_calls_today: int = 0
    fast_model_calls_today: int = 0
    telegram_update_offset: int = 0
    colab_cu_monthly_budget: float = 200.0
    colab_cu_estimated_used: float = 0.0


class HumanRequest(BaseModel):
    request_id: str
    dedupe_key: str = ""
    category: HumanRequestCategory = HumanRequestCategory.OTHER
    title: str
    why_needed: str
    instructions: str
    required_secrets: List[str] = Field(default_factory=list)
    venture_id: Optional[str] = None
    status: HumanRequestStatus = HumanRequestStatus.OPEN
    human_reply: str = ""
    metadata: Dict[str, Any] = Field(default_factory=dict)
    created_at: datetime = Field(default_factory=utc_now)
    resolved_at: Optional[datetime] = None


class PlaybookLesson(BaseModel):
    lesson_id: str
    category: Literal[
        "qa_rejection",
        "saturated_niche",
        "win",
        "pricing",
        "distribution",
        "kill",
        "self_improve",
        "deep_think",
    ]
    venture_id: Optional[str] = None
    title: str = ""
    lesson: str
    tags: List[str] = Field(default_factory=list)
    created_at: datetime = Field(default_factory=utc_now)


class CompanyPlaybook(BaseModel):
    saturated_niches: List[str] = Field(default_factory=list)
    rejected_patterns: List[str] = Field(default_factory=list)
    winning_patterns: List[str] = Field(default_factory=list)
    lessons: List[PlaybookLesson] = Field(default_factory=list)
    updated_at: datetime = Field(default_factory=utc_now)


class DashboardSnapshot(BaseModel):
    generated_at: datetime = Field(default_factory=utc_now)
    dry_run: bool = True
    company: CompanyState
    treasury: Dict[str, int]
    ventures: List[VentureRecord]
    gpu_queue: List[GPUJob]
    human_requests: List[HumanRequest] = Field(default_factory=list)
    recent_ledger: List[LedgerEntry]
    latest_sprint: Optional[SprintMeeting] = None
    recent_sprints: List[SprintMeeting] = Field(default_factory=list)
    playbook: Optional[CompanyPlaybook] = None
    company_config: Optional[CompanyConfig] = None
    colab_notebook_url: str = ""
