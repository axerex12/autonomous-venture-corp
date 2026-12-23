"""Pydantic v2 domain models for Autonomous Venture Corp."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr, field_validator, model_validator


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
    ECOSYSTEM_PACK = "ecosystem_pack"
    MICRO_SAAS = "micro_saas"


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


class PublishState(str, Enum):
    NOT_STARTED = "NOT_STARTED"
    BUNDLE_UPLOADED = "BUNDLE_UPLOADED"
    BENEFIT_CREATED = "BENEFIT_CREATED"
    PRODUCT_CREATED = "PRODUCT_CREATED"
    BENEFIT_ATTACHED = "BENEFIT_ATTACHED"
    CHECKOUT_CREATED = "CHECKOUT_CREATED"
    PUBLISHED = "PUBLISHED"
    FAILED = "FAILED"
    RECOVERY_REQUIRED = "RECOVERY_REQUIRED"


class PublishCheckpoint(BaseModel):
    venture_id: str
    provider: str
    state: PublishState = PublishState.NOT_STARTED
    dry_run: bool = True
    file_id: str = ""
    bundle_sha256: str = ""  # of the uploaded file
    benefit_id: str = ""
    benefit_attached: bool = False
    product_id: str = ""
    price_id: str = ""
    checkout_id: str = ""
    checkout_url: str = ""
    last_error: str = ""
    attempts: int = 0
    history: List[Dict[str, Any]] = Field(default_factory=list)
    updated_at: datetime = Field(default_factory=utc_now)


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
    use_gemini_free: bool = False  # local backend: the CEO's choice, from the next sprint (owner, 2026-12-14)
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
        "run_growth_experiment",
        "kill_venture",
        "request_human_help",
        "hold_and_monitor",
    ]
    venture_type: Optional[VentureType] = None
    target_venture_id: Optional[str] = Field(
        default=None,
        description=(
            "Existing ven_* venture_id from the Portfolio (for advance_venture, iterate_venture, "
            "resume_gpu_venture, kill_venture). Never pass a postponed opportunity id (opp_*); "
            "re-attempting an opp_* must use action='launch_venture'."
        ),
    )
    title: str = ""
    thesis: str = ""
    target_audience: str = Field(default="", description=(
        "For launch_venture: the people this product is for, in a few plain words. Your own choice."))
    # the demand gate checks each source's problem against ONLY these; a launch without concrete ones is postponed
    product_capabilities: List[str] = Field(
        default_factory=list,
        description=(
            "For launch_venture: 2-6 concrete things the product itself does, each one action on one thing "
            "(e.g. 'finds the escalation email of a named manager at a company'). Vague claims such as "
            "'helps users solve problems' do not count, and the product is judged on these alone. A digital_product "
            "or wildcard_experiment is files that run in the buyer's browser: it has no server, so it cannot send "
            "emails or alerts, watch a site, run in the background, or have accounts."
        ),
    )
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
    new_use_gemini_free: Optional[bool] = None
    improve_title: str = ""
    improve_goal: str = ""
    improve_target_files: List[str] = Field(default_factory=list)
    deep_think_prompt: str = ""
    deep_think_context: str = ""
    rationale: str = ""


class QAOutcome(str, Enum):
    PASSED = "PASSED"
    FAILED = "FAILED"
    SKIPPED = "SKIPPED"


class QACheckResult(BaseModel):
    name: str
    outcome: QAOutcome
    mandatory: bool = True
    detail: str = ""


class CapabilityVerification(BaseModel):
    number: int = Field(ge=1)
    capability: str = ""
    implemented: bool
    evidence: str = ""


class QAReviewResult(BaseModel):
    approved: bool
    score: int = Field(ge=0, le=100)
    policy_violations: List[str] = Field(default_factory=list)
    blocking_issues: List[str] = Field(default_factory=list)
    capability_checks: List[CapabilityVerification] = Field(default_factory=list)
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


class SprintMetrics(BaseModel):
    """Explicit separation between technical execution status and commercial business progress."""

    execution_status: Literal[
        "completed", "paused", "skipped_budget", "deadline", "error", "local_llm_error"
    ] = "completed"
    dry_run: bool = True
    research_status: Literal["not_run", "ok", "partial", "empty", "unavailable"] = "not_run"
    research_quality_score: float = Field(default=0.0, ge=0.0, le=1.0)
    opportunities_discovered: int = Field(default=0, ge=0)
    opportunities_qualified: int = Field(default=0, ge=0)
    ventures_created: int = Field(default=0, ge=0)
    ventures_advanced: int = Field(default=0, ge=0)
    qa_passes: int = Field(default=0, ge=0)
    qa_failures: int = Field(default=0, ge=0)
    products_simulated: int = Field(default=0, ge=0)
    products_published_live: int = Field(default=0, ge=0)
    revenue_generated_cents: int = Field(default=0, ge=0)
    simulated_revenue_cents: int = Field(default=0, ge=0)
    actual_expenses_cents: int = Field(default=0, ge=0)
    business_progress: bool = False
    business_outcome: Literal[
        "commercial_progress",
        "pipeline_progress_only",
        "simulated_only",
        "no_business_progress",
        "blocked",
    ] = "no_business_progress"
    blocking_reasons: List[str] = Field(default_factory=list)


class SprintMeeting(BaseModel):
    sprint_id: str
    started_at: datetime = Field(default_factory=utc_now)
    finished_at: Optional[datetime] = None
    status: Literal["completed", "paused", "skipped_budget", "deadline", "error", "local_llm_error"] = "completed"
    research_brief: str = ""
    messages: List[BoardroomMessage] = Field(default_factory=list)
    decision: Optional[BoardroomDecision] = None
    qa_result: Optional[QAReviewResult] = None
    outcome_summary: str = ""
    llm_calls_used: int = 0
    market_signals: List[Dict[str, Any]] = Field(default_factory=list)
    # source -> "ok" | "empty" | "partial: ..." | "unavailable: ..."; empty dict = research did not run
    research_sources: Dict[str, str] = Field(default_factory=dict)
    # every fetched pain_search record, full text, so launch evidence can be audited later
    evidence_records: List[Dict[str, Any]] = Field(default_factory=list)
    repair_passes: int = 0
    model_usage: Dict[str, int] = Field(default_factory=dict)
    # LLM provider calls that failed this sprint: provider, error type, message, taken out of rotation
    provider_failures: List[Dict[str, Any]] = Field(default_factory=list)
    # dry-run only: external or public actions that were skipped and would have happened live
    dry_run_actions: List[str] = Field(default_factory=list)
    events: List[AgentEvent] = Field(default_factory=list)
    metrics: Optional[SprintMetrics] = None


class PainQuoteClaim(BaseModel):
    """A model-proposed pain sentence, by id only. AVC looks the sentence up in the fetched record and copies
    its exact text itself; any text or URL the model adds is ignored."""

    source_id: str = Field(default="", description="The id of a fetched pain_search record, e.g. hn-123. Never a URL.")
    sentence_id: str = Field(default="", description="The id of one sentence of that record, e.g. hn-123#s2 (or hn-123#t for its title).")
    why_unmet_need: str = Field(default="", description="One short line: what problem or wish of the author this sentence states.")
    demand_type: str = Field(
        default="",
        description=(
            "What the WHOLE post is: unresolved_problem (author has it now, no fix yet), recurring_workaround "
            "(author repeats a slow manual fix), weak_wish, question_or_survey, announcement_or_solved (author built "
            "or found the fix), promotion, personal_story. If unsure: weak_wish."
        ),
    )

    @field_validator("source_id")
    @classmethod
    def _record_id_only(cls, value: str) -> str:
        # the home PC's model also writes the sentence id here ("src-1a2b#s1"); the gate still checks the sentence
        return value.partition("#")[0].strip().strip("[]")


class ProblemVerdict(BaseModel):
    """The cross-source judge's own reading of one author's original record. Never evidence by itself.
    No per-author decision here: a judge that decided first stopped comparing (Stage 7H.4), so membership in the
    shared need is answered last, in ProblemMatchJudgement.authors_with_shared_need."""

    sentence_id: str = ""
    evidence: str = Field(default="", description="Words copied exactly from this sentence that state the problem.")
    actor: str = Field(default="", description="Who has the problem, by role (e.g. the account owner).")
    task: str = Field(default="", description="What this author is trying to accomplish.")
    desired_outcome: str = Field(default="", description="The result this author actually wants.")
    obstacle: str = Field(default="", description="What prevents that result.")
    manifestation: str = Field(default="", description="How the obstacle shows up in this author's case.")


class ProblemMatchJudgement(BaseModel):
    """Independent check that qualified sentences from different people state ONE specific unmet need. Fields are
    in answer order: each author's problem, the differences and why they matter, the comparisons, the relation,
    and only then which authors have the need. Task and wanted result decide; the obstacle and its manifestation
    are supporting evidence, since different mechanisms can block the same need. Whether a product solves the
    need is NOT asked here: the per-author product-fit judge decides that separately."""

    authors: List[ProblemVerdict] = Field(default_factory=list)
    manifestation_differences: str = Field(default="", description="How the authors' cases differ, if at all.")
    differences_explanation: str = Field(
        default="", description="Why those differences do or do not change what each author needs."
    )
    # the gate needs yes on same_task and same_desired_outcome, and same_specific_need (missing = unclear)
    same_task: Literal["yes", "no", "unclear"] = "unclear"
    same_desired_outcome: Literal["yes", "no", "unclear"] = "unclear"
    same_obstacle: Literal["yes", "no", "unclear"] = "unclear"  # supporting only: kept for the audit
    # required: a reply without it (or with another word) fails validation, and the gate postpones
    relation: Literal["same_specific_need", "related_but_distinct", "different_problem", "insufficient_evidence"]
    shared_problem: str = Field(
        default="", description="The one specific unmet need the authors share (task and wanted result), or empty."
    )
    authors_with_shared_need: List[str] = Field(default_factory=list)


class SourceQualification(BaseModel):
    """One cited sentence, classified on its own by an independent call before any comparison. Facts about the whole
    post come FIRST (a model that has already said "unresolved" stops reporting what contradicts it), then the
    category, then the author's problem. Strict: extra keys or other category words fail validation, and that
    source is not counted. AVC decides eligibility from all of it and checks the copied words."""

    model_config = ConfigDict(extra="forbid")

    source_id: StrictStr
    built_or_offers_evidence: StrictStr = Field(
        description="Words copied from the post where its author says they made, built, launched, sell or offer "
        "something for this problem; empty if none."
    )
    solved_evidence: StrictStr = Field(
        description="Words copied from the post saying the author's problem is solved or a fix already works; "
        "empty if none."
    )
    affected: Literal[
        "the_author", "people_or_users_in_general", "a_company_product_or_industry", "nobody_specific", "unclear"
    ] = Field(description="Who the cited sentence itself says has the problem.")
    specificity: Literal["concrete_task_blocked", "feeling_or_mood_only", "general_criticism", "unclear"] = Field(
        description="Whether the sentence names something concrete the author is trying to do that fails or is "
        "blocked, or only a feeling, mood or criticism."
    )
    kind: Literal[
        "own_unresolved_problem", "already_solved", "announcement_or_pitch", "general_opinion",
        "question_or_survey", "promotion", "quoted_from_someone_else", "ambiguous",
    ]
    experience_evidence: StrictStr = Field(
        description="Words copied from the cited sentence showing the author has this problem now (3+ words)."
    )
    actor: StrictStr
    task: StrictStr
    obstacle: StrictStr
    desired_outcome: StrictStr


class CapabilityCitation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    number: StrictInt = Field(description="The listed capability's number.")
    how_it_solves: StrictStr = Field(
        description="One sentence of its own: what this capability does to the problem in the verified sentence."
    )


class ProductFitVerdict(BaseModel):
    """One author's product-fit verdict from an independent call. Strict: extra keys, other verdict words or
    non-integer capability numbers fail validation, and the gate then postpones."""

    model_config = ConfigDict(extra="forbid")

    source_id: StrictStr
    sentence_evidence: StrictStr = Field(
        description="Words copied exactly from the verified sentence that state the problem (3+ words)."
    )
    author_problem: StrictStr = Field(description="The problem those words state, in one line.")
    verdict: Literal["directly_solves", "partially_addresses", "does_not_solve", "uncertain"]
    citations: List[CapabilityCitation] = Field(
        default_factory=list,
        description="Only for directly_solves: the minimum capabilities needed to remove that problem.",
    )
    explanation: StrictStr = Field(description="One sentence.")


class CompetitorClaim(BaseModel):
    """A model-generated competitor claim. Unverified until CompetitorVerifier checks its page.

    Verification fails closed: without job_terms (or a job they derive from)
    naming the capability the paid plan must cover, a price on a page proves
    nothing about the same job and the claim is NOT verified. A
    free_substitute/manual_workaround can never verify as a paid competitor.
    """

    name: str
    url: str = Field(default="", description="The competitor's own pricing or product page.")
    claimed_price: str = ""
    job: str = Field(
        default="",
        description="The one job/capability this competitor's paid plan performs for the buyer, "
                    "in a short phrase, e.g. 'invoice reconciliation'. Required for verification.")
    job_terms: List[str] = Field(
        default_factory=list,
        description="1-4 short phrases naming that job/capability as the competitor's own pricing "
                    "page would word it, e.g. ['invoice reconciliation', 'bank matching']. AVC checks "
                    "a term appears near a price; leave empty only if you cannot name the job, "
                    "in which case the competitor cannot be verified.")
    relation: str = Field(
        default="unknown",
        description="direct (paid product doing the same job) | adjacent | free_substitute | "
                    "manual_workaround | unknown. Only direct/adjacent paid products can verify.")
    buyer_segment: str = Field(
        default="",
        description="Who pays for this competitor, e.g. 'freelancers', 'small business owners', "
                    "'finance teams'. AVC records buyer signals on the pricing page against it.")

    @model_validator(mode="after")
    def _derive_job_terms_and_relation(self) -> "CompetitorClaim":
        self.job_terms = list(dict.fromkeys(
            str(t).strip().lower() for t in self.job_terms if str(t).strip()))[:4]
        if not self.job_terms and self.job.strip():
            self.job_terms = [self.job.strip().lower()]
        relation = str(self.relation or "unknown").strip().lower().replace("-", "_").replace(" ", "_")
        self.relation = relation if relation in (
            "direct", "adjacent", "free_substitute", "manual_workaround") else "unknown"
        self.buyer_segment = str(self.buyer_segment or "").strip()
        return self


class WatchEntry(BaseModel):
    """A sprint's problems that only one person wrote about: searched again for a second person in later sprints."""
    queries: List[str] = Field(default_factory=list)  # model-written, cleaned by research.clean_watch_query
    hn_ids: List[str] = Field(default_factory=list)  # the one person's HN post, fetched again as fresh evidence
    seen_at: datetime = Field(default_factory=utc_now)


class OpportunityRecord(BaseModel):
    """An opportunity the CEO picked but the evidence gate postponed; re-researched in later sprints."""

    opportunity_id: str
    title: str
    venture_type: VentureType
    thesis: str = ""
    # "probing": passed the loose probe gate (validation landing page stage) but not the build gate yet
    status: Literal["postponed", "probing", "launched", "expired"] = "postponed"
    postponements: List[Dict[str, Any]] = Field(default_factory=list)  # [{at, sprint_id, reason}]
    evidence: Dict[str, Any] = Field(default_factory=dict)  # latest verified/unverified/assumptions record
    venture_id: Optional[str] = None  # set when it finally launches
    outcome: str = ""  # latest traction class of the launched venture
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)


class VentureRecord(BaseModel):
    venture_id: str
    title: str
    slug: str = ""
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
    status: Literal["pr_opened", "dry_run_passed", "rejected_safety", "failed_tests", "failed_llm"]
    files_changed: List[str] = Field(default_factory=list)
    pr_url: str = ""
    repair_passes: int = 0
    error_summary: str = ""
    created_at: datetime = Field(default_factory=utc_now)


class LedgerEntry(BaseModel):
    entry_id: str
    transaction_id: str = ""
    entry_type: LedgerEntryType
    amount_cents: int = Field(gt=0)
    vendor: str
    venture_id: Optional[str] = None
    description: str
    external_ref: Optional[str] = None
    idempotency_key: Optional[str] = None
    sprint_id: Optional[str] = None
    currency: str = "usd"
    simulated: bool = False
    created_at: datetime = Field(default_factory=utc_now)


class SpendRequest(BaseModel):
    vendor: str
    amount_cents: int = Field(gt=0)
    venture_id: Optional[str] = None
    purpose: str
    idempotency_key: Optional[str] = None
    sprint_id: Optional[str] = None


class SpendDecision(BaseModel):
    approved: bool
    reason: str
    available_before_cents: int
    available_after_cents: int
    ledger_entry_id: Optional[str] = None
    transaction_id: Optional[str] = None
    duplicate: bool = False


class RevenueSyncReport(BaseModel):
    provider: str
    pages_fetched: int = 0
    orders_scanned: int = 0
    matched_orders: int = 0
    unmatched_orders: int = 0
    duplicate_orders_skipped: int = 0
    simulated_orders_skipped: int = 0
    total_amount_by_currency: Dict[str, int] = Field(default_factory=dict)
    truncated: bool = False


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
        "launch",
        "traction",
        "pricing",
        "distribution",
        "kill",
        "self_improve",
        "deep_think",
        "outcome",
        "calibration",
        "allocation",
    ]
    venture_id: Optional[str] = None
    title: str = ""
    lesson: str
    tags: List[str] = Field(default_factory=list)
    created_at: datetime = Field(default_factory=utc_now)
    # Batch 7 playbook learning: provenance + lifecycle. Legacy lessons load
    # with defaults; observed facts require evidence_refs, hypotheses and
    # model recommendations are labelled as such and never authoritative.
    evidence_refs: List[str] = Field(default_factory=list)
    origin: Literal["observed", "hypothesis", "model_recommendation", "muse",
                    "owner_principle", "legacy"] = "legacy"
    status: Literal["active", "stale", "retired", "contradicted"] = "active"
    support_count: int = Field(default=0, ge=0)
    contradiction_count: int = Field(default=0, ge=0)
    # Exact IDs behind the counts (venture ids from outcome derivation, or
    # caller evidence refs). Counts are derived from these sets so re-deriving
    # the same outcomes is idempotent; evidence_refs above is a capped
    # provenance display list and must never drive the counts (refs past the
    # cap would look "new" on every re-derive and inflate support forever).
    support_refs: List[str] = Field(default_factory=list)
    contradiction_refs: List[str] = Field(default_factory=list)
    last_supported_at: Optional[datetime] = None
    protected: bool = False  # owner principle: never decays/retires/trims away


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
    # what each worker did lately, for the site's "click a worker" panel: see dashboard_public._worker_log
    worker_log: Dict[str, Dict[str, Any]] = Field(default_factory=dict)
    # vNext Part 2: allowlisted probe summaries (state, page, verification,
    # visits/signups/commitments, verdict readiness); [] on legacy snapshots.
    probe_summaries: List[Dict[str, Any]] = Field(default_factory=list)
