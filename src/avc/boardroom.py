"""Boardroom Orchestrator: coordinates the 5-agent sprint, multi-sprint builds, QA repair loop, and auto-publish."""

from __future__ import annotations

import copy
import hashlib
import inspect
import json
import logging
import random
import re
import time
import uuid
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Callable, Dict, List, Literal, Optional, Sequence, Tuple
from urllib.parse import urlsplit

from pydantic import BaseModel, ValidationError

from avc.agents import (
    FREE_CHOICE_SPARKS,
    MAX_PAIN_CLAIMS,
    SpecGateBlocked,
    spec_blocking_gaps,
    spec_missing_commercial_fields,
    BuilderAgent,
    CEOAgent,
    DebateParticipant,
    GrowthAgent,
    QACriticAgent,
    ResearchBrief,
    ResearcherAgent,
    SpecialistDebateParticipant,
    SpecialistExecutor,
    judge_product_fit,
    judge_shared_problem,
    judge_source_qualification,
)
from avc.checkout_integrity import (
    SHOP_REFUSED,
    CheckoutPriceMismatchError,
    CheckoutRefusedError,
    checkout_offer_gaps,
    recorded_checkout_price,
    stamp_checkout_offer,
)
from avc.config import Settings
from avc.context_budget import (
    ContextSection, effective_context_budget, fit_sections, structured_summary,
)
from avc.contracts import FunnelEvent, FunnelStage
from avc.intelligence.experiments import (
    FunnelEventStore,
    PricingExperiment,
    PricingExperimentStore,
    PricingVariant,
    aggregate_variant_funnel_events,
    conclude_experiment,
    evaluate_pricing_experiment,
    experiment_checkout_gaps,
    stop_experiment,
)
from avc.contracts import commercial_evidence_gaps, commercial_gap_context, has_unnegated_match
from avc.intelligence.predictions import (
    ActualOutcomeStore,
    PredictionStore,
    calibration_context_text,
    calibration_report,
    derive_actual_outcome,
    prediction_from_gate,
)
from avc.portfolio import (
    AllocationPolicy,
    allocation_context_text,
    online_probes,
    bucket_for,
    evaluate_allocation,
)
from avc.funnel import (
    PromoPublisher,
    deploy_product_landing_page,
    fetch_goatcounter_visits,
    inject_analytics,
    single_file_page,
    slugify_title,
)
from avc.marketing import (
    channel_performance,
    find_buyer_matches,
    strategy_from_metadata,
    strategy_to_metadata,
)
from avc.llm import (
    BudgetExceededError,
    Deadline,
    LLMProtocol,
    LocalLLMInvalidOutput,
    LocalLLMUnavailable,
    MockLLMClient,
    MultiProviderLLMClient,
    SprintDeadlineExceeded,
    llm_visual_attachments,
)
from avc.prescreen import LocalPrescreenJudge, find_local_provider
from avc.probe_lifecycle import (
    evaluate_probe,
    probe_build_blocked_dedupe_key,
    probe_commercial_satisfaction,
    probe_summary,
    probe_verdict_dedupe_key,
    record_probe_decision,
    recommended_status_transition,
)
from avc.probe_page import PROBE_PAGE_REQUEST, ensure_probe_pages, evidence_quotes
from avc.qa_acceptance import (
    ecosystem_environment_record,
    ecosystem_promotion_gap,
    run_acceptance_tests,
)
from avc.probe_readback import run_probe_readback, verify_probe_page
from avc.sandbox import PREVIEW_DIR_NAME, build_sandbox
from avc.models import (
    AgentEvent,
    AgentRole,
    BoardroomDecision,
    BoardroomMessage,
    CompanyConfig,
    CompetitorClaim,
    OpportunityRecord,
    ProblemMatchJudgement,
    ProductFitVerdict,
    SourceQualification,
    GPUJob,
    GPUJobStatus,
    HumanRequest,
    HumanRequestCategory,
    HumanRequestStatus,
    QAReviewResult,
    SpecialistAgentConfig,
    SpecialtyStage,
    SpendRequest,
    SprintMeeting,
    SprintMetrics,
    WatchEntry,
    VenturePhase,
    VentureRecord,
    VentureStatus,
    VentureType,
    utc_now,
)
from avc.modal_client import ModalMediaClient
from avc.playbook import PlaybookManager
from avc.research import (
    CompetitorEvidence,
    CompetitorVerifier,
    LiveMarketDigest,
    MarketResearchScraper,
    MockCompetitorVerifier,
    MIN_QUOTE_CHARS,
    QUALIFYING_DEMAND_TYPES,
    MockMarketResearchScraper,
    MAX_WATCH_QUERIES,
    PROMPT_MAX_RECORDS,
    clean_watch_query,
    complaints_about_cited_products,
    corpus_items,
    expand_watch_queries,
    external_evidence_items,
    fence_untrusted,
    merge_corpus,
    normalize_author,
    normalize_quote,
    recently_read_threads,
    stale_record_ids,
)
from avc.scaling import SCALING_VENDORS, CompanyScaler
from avc.self_improve import SelfImprovementEngine
from avc.state import StateStore
from avc.telegram_bot import TelegramController
from avc.treasury import TreasuryManager
from avc.ventures import (
    DigitalProductPlugin,
    EcosystemPackPlugin,
    LemonSqueezyPublisher,
    MicroSaaSPlugin,
    PolarPublisher,
    ShortVideoPlugin,
    StripePublisher,
    VenturePlugin,
    VentureRegistry,
    WildcardExperimentPlugin,
    YouTubePublisher,
)
from avc.ventures.base import load_persisted_spec, promised_capabilities_of
from avc.ventures.micro_saas_honesty import (
    BillingMismatchError,
    apply_honesty_metadata,
    honest_copy,
    scrub_live_claims,
)


logger = logging.getLogger(__name__)

# An opportunity postponed this many times stops being re-researched (kept as "expired").
MAX_POSTPONEMENTS = 3
_NO_VAULT = "the product's files cannot be kept private yet"
_OWN_TITLE = {"probe_page", "match_plan", "free_tool_plan"}  # a page or a question to the owner names one product
from avc.checkout_integrity import is_free_choice, is_free_tool
from avc.orchestration.demand_gate import (
    FREE_CHOICE_MAX_PRICE_CENTS,
    FREE_CHOICE_REQUEST,
    FREE_CHOICE_WISH,
    FREE_TOOL_REQUEST,
    free_tool_key,
    DEMAND_APPROVAL_POLICY,
    FIT_CONTEXT_CHARS,
    MAX_CAPABILITIES,
    QUALIFY_CONTEXT_CHARS,
    SAME_PROBLEM_REQUEST,
    STORED_RECORD_CHARS,
    _also_written_elsewhere,
    _anchored,
    _apply_problem_match,
    _approval_digest,
    _check_pain_quotes,
    _citation_gap,
    _fit_context,
    _grounding_reasons,
    _names_a_problem,
    _order_agreement_gap,
    _order_results,
    _owner_match_gate,
    _owner_review_gap,
    _problem_match_check,
    _same_problem_reasons,
    _stored_records,
    _words,
    banked_qualified_quotes,
    concrete_capabilities,
    undeliverable_capability,
    free_choice_evidence,
    demand_approval_gap,
    demand_approval_record,
    demand_postponement_count,
    is_infra_postponement,
    match_key,
    probe_evaluation,
    product_fit_gap,
    source_eligibility_gap,
    verify_demand_evidence,
)
from avc.orchestration.sprint_context import (
    CEO_PROMPT_HEADROOM_TOKENS,
    RECENT_SPRINTS_IN_CONTEXT,
    _sprint_result,
    action_status_note,
    fit_ceo_context,
    launch_readiness_note,
    local_model_note,
    recent_sprints_text,
    researcher_prompt_budgets,
    self_improve_block_note,
    sprint_tally_text,
)

WATCH_DAYS = 7  # a problem seen once is searched again for a week
WATCH_MAX_ENTRIES = 20
SECOND_PASS_RECORDS = 30


TRACTION_ACTIONS = {
    "revenue": "Look at what sold it; consider more distribution or a related product.",
    "insufficient_distribution": "Share it where buyers ask for help (see its launch task). Too little traffic to judge demand.",
    "poor_conversion": "Review the landing copy, demo, price and checkout flow.",
    "no_demonstrated_demand": "Decide whether to pause, reposition or keep it.",
}


def classify_traction(
    *,
    revenue_cents: int,
    visits: Optional[int],
    clicks: Optional[int],
    min_visits: int,
    demand_visits: int,
    min_click_rate: float,
) -> Tuple[Optional[str], str]:
    """(class, reason). None when analytics are unknown and nothing has sold."""
    if revenue_cents > 0:
        return "revenue", f"${revenue_cents / 100:.2f} in recorded sales"
    if visits is None or clicks is None:
        return None, "analytics unavailable"
    if visits < min_visits:
        return "insufficient_distribution", f"{visits} visitors, below {min_visits}"
    rate = clicks / visits
    if rate >= min_click_rate:
        return "poor_conversion", f"{clicks} checkout clicks ({rate:.1%}) but no sale"
    if visits < demand_visits:
        return "poor_conversion", f"{visits} visitors, {clicks} checkout clicks ({rate:.1%} < {min_click_rate:.0%})"
    return "no_demonstrated_demand", (
        f"{visits} visitors, {clicks} checkout clicks ({rate:.1%} < {min_click_rate:.0%}) at {demand_visits}+ visitors"
    )


def _days_live(venture: VentureRecord, now: datetime) -> Optional[int]:
    """Whole days since publish; None when published_at is unparseable."""
    raw = venture.metadata.get("published_at")
    try:
        published = datetime.fromisoformat(str(raw)) if raw else venture.created_at
        if published.tzinfo is None:
            published = published.replace(tzinfo=timezone.utc)
        return (now - published).days
    except (TypeError, ValueError):
        return None


def _with_specialist_notes(playbook_text: str, notes: str) -> str:
    """Playbook (already fenced) plus specialist notes, which are model text and so fenced too."""
    return f"{playbook_text}\n\n{fence_untrusted('specialist notes', notes)}" if notes else playbook_text


def _evidence_note(venture: VentureRecord) -> str:
    evidence = venture.metadata.get("demand_evidence")
    if not evidence:
        return ""
    free_note = (
        "\n\nThis is a FREE tool: price 0, no checkout, no upgrade prompts and no preview limits; ignore any paid-kit "
        "instructions. In the spec, buyer means who uses it, and defensible_reason_to_buy means why they would use it "
        "instead of the alternatives.") if is_free_tool(venture.metadata) else ""
    if is_free_choice(venture.metadata):
        refused = venture.metadata.get("spec_blocking_gaps")
        return free_note + (
            "\n\nThis product is the team's own free choice: nobody asked for it, so there is no pain to solve and no "
            "evidence to cite. Where the instructions speak of the pain in the thesis, read what makes the idea special. "
            "It opens in a browser from index.html, styles.css, data.js and app.js: no extension, server, network, library, "
            "picture or sound file. In the spec, buyer names who will enjoy it, defensible_reason_to_buy says what it does "
            "that nothing else does, and measurable_outcome counts something a visitor reaches (for example 'a round takes "
            "3 minutes' or '12 levels'). You decide these three, so never leave them empty, even where the instructions say "
            "to leave unknown fields empty. QA's tests see only text on the page and the names of downloaded files: let every "
            "capability put a fixed line of text on the page when it worked (for example 'Floor 2' or 'Souvenir saved'), "
            "quote that line in its expected_result, and never quote something random. QA also requires that it "
            "saves something in localStorage (for example the best score) and offers one download (for example a picture). "
            "Keep it playful and do the one idea really well."
        ) + ("\n\nThe last plan was refused for this, so fix it:\n" + fence_untrusted(
            "why the last plan was refused", "\n".join(refused)) if refused else "")
    return (
        free_note + (
            "\n\ncompetitor_complaints below are low-star reviews of the existing product. A complaint several people "
            "share is a requirement: do that part well. Leave out one-off complaints."
            if evidence.get("competitor_complaints") else "")
        + "\n\nDemand evidence this product must answer:\n"
        + fence_untrusted("demand evidence audit", json.dumps(evidence, indent=1, ensure_ascii=False))
    )


# Earlier verdicts kept in each repair_history entry: they stay in venture state for the audit trail but
# never reach the next QA prompt, so QA judges the current files instead of repeating its last verdict.
_PRIOR_VERDICT_KEYS = ("qa_feedback", "blocking_issues", "static_errors")


def qa_prompt_metadata(metadata: Dict[str, Any]) -> Dict[str, Any]:
    """A copy of venture metadata for the QA prompt: repair entries keep what changed, not why it was asked."""
    shown = {k: v for k, v in metadata.items() if k != "polish_undone"}  # failures of files that were put back
    if shown.get("repair_history"):
        shown["repair_history"] = [
            {k: v for k, v in entry.items() if k not in _PRIOR_VERDICT_KEYS} for entry in shown["repair_history"]
        ]
    return shown


# Record metadata the venture plugins' publish() ships (landing page, checkout, video description).
_PUBLISHED_METADATA_KEYS = (
    "sales_copy", "tagline", "seo_title", "keywords", "features", "description", "experiment_kind",
    "monetization_hook", "checkout_url", "checkout_external_id",
)


def product_fingerprint(venture: VentureRecord, artifacts_root: Path) -> str:
    """sha256 of everything a publish ships: the record fields and metadata the plugins read, every file in the
    venture's artifact folder (the folder publish() deploys) and the bundle. Paths are relative, so a dry-run
    sandbox in another folder gives the same value."""
    digest = hashlib.sha256()
    fields = {
        "type": venture.venture_type.value, "title": venture.title, "thesis": venture.thesis,
        "price_cents": venture.price_cents, "spec": venture.spec,
        "metadata": {key: venture.metadata.get(key) for key in _PUBLISHED_METADATA_KEYS},
    }
    if venture.venture_type == VentureType.MICRO_SAAS:
        # Batch 5: QA approval binds billing + delivery model; changing either
        # after approval voids it.
        for key in ("billing_interval", "delivery_model", "deployment_state", "deploy_target"):
            fields["metadata"][key] = venture.metadata.get(key)
    if venture.venture_type == VentureType.ECOSYSTEM_PACK:
        # Batch 5: QA approval binds the advertised ecosystem; swapping it
        # after approval voids the approval (tested env != advertised).
        fields["metadata"]["target_ecosystem"] = venture.metadata.get("target_ecosystem")
    digest.update(json.dumps(fields, sort_keys=True, default=str).encode("utf-8", "surrogatepass"))
    root = artifacts_root / venture.venture_id
    files = (
        [
            (f.relative_to(root).as_posix(), f)
            for f in sorted(root.rglob("*"))
            if f.is_file() and not f.relative_to(root).as_posix().startswith(".avc_previews/")
        ]
        if root.is_dir()
        else []
    )
    if venture.bundle_path and Path(venture.bundle_path).is_file():
        bundle = Path(venture.bundle_path)
        # Bundle inside the artifact root is already hashed as a file;
        # counting it again made short-video (mp4 bundle) fingerprints
        # inconsistent with zip-bundle types.
        try:
            bundle.resolve().relative_to(root.resolve())
        except ValueError:
            files.append(("<bundle>", bundle))
    for name, path in files:
        digest.update(f"\0{name}\0".encode("utf-8", "surrogatepass"))
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1 << 20), b""):
                digest.update(chunk)
    return digest.hexdigest()


def find_duplicate_venture(title: str, ventures: List[VentureRecord]) -> Optional[VentureRecord]:
    key = title.casefold().strip()
    return next(
        (v for v in ventures if SequenceMatcher(None, key, v.title.casefold().strip()).ratio() >= 0.8),
        None,
    )


def find_opportunity(title: str, opps: List[OpportunityRecord]) -> Optional[OpportunityRecord]:
    """Near-duplicate opportunity; an active one wins over an expired one. Matching expired ones too
    keeps a re-proposed expired idea on its own record (still expired) instead of a fresh 1/5 count."""
    return (find_duplicate_venture(title, [o for o in opps if o.status in ("postponed", "probing")])
            or find_duplicate_venture(title, [o for o in opps if o.status == "expired"]))


def tried_posts(evidence: Optional[Dict[str, Any]]) -> set[str]:
    """The posts an idea was tried with; records from before 2026-12-22 keep only those that qualified."""
    evidence = evidence or {}
    quotes = list((evidence.get("verified") or {}).get("pain_quotes") or []) + list(evidence.get("banked_pain_quotes") or [])
    return set(evidence.get("tried_posts") or []) | {q["source_id"] for q in quotes if q.get("source_id")}


def find_same_idea(title: str, posts: set[str], opps: List[OpportunityRecord]) -> Optional[OpportunityRecord]:
    """The saved idea with this title, or with another title on the same topic for one of the same posts: one Obsidian
    wish was tried 21 times under 8 names."""
    return find_opportunity(title, opps) or next(
        (o for o in reversed(opps) if o.status in ("postponed", "probing", "expired")
         and posts & tried_posts(o.evidence) and _topic_stems(title) & _topic_stems(o.title)), None)


# product-form words say nothing about which problem an idea solves
_FORM_WORDS = frozenset("""
    plugin plugins extension tool tools toolkit app apps saas micro platform service pack ecosystem kit pro
    manager generator dashboard template templates landing page validation smart simple easy
""".split())


def _topic_stems(text: str) -> set[str]:
    return {w[:4] for w in re.findall(r"[a-z0-9]{4,}", text.casefold()) if w not in _FORM_WORDS}


_OWNER_REJECTS = re.compile(r"\b(?:kill|park|reject)\b", re.IGNORECASE)


def owner_rejections(requests: List[HumanRequest]) -> List[HumanRequest]:
    """Answered requests where the owner's note says kill, park or reject. Answering one again replaces its note,
    so that is also how the owner takes a rejection back."""
    return [r for r in requests if r.status != HumanRequestStatus.OPEN
            and has_unnegated_match(_OWNER_REJECTS, r.human_reply)]


def owner_rejection(title: str, requests: List[HumanRequest]) -> Optional[HumanRequest]:
    """The owner's rejection that covers this idea, also under a new title, or None.
    shortcut: 2+ shared 4-letter word stems and over half of the title's; use opportunity ids if it ever misses."""
    topic = _topic_stems(title)
    for req in reversed(owner_rejections(requests)):
        shared = topic & _topic_stems(f"{req.title} {req.human_reply}")
        if len(shared) >= 2 and len(shared) * 2 > len(topic):
            return req
    return None


def off_brief_gap(title: str, brief: Optional[ResearchBrief]) -> str:
    """Why a launch title is not the opportunity this sprint researched, or ''. The gate judges the brief's quotes,
    so a launch of another idea would be judged (and banked, and probed) on evidence about a different problem.
    shortcut: shared 4-letter word stems; a renamed idea with no word in common is refused (fails safe)."""
    researched = (brief.top_opportunity if brief is not None else "").strip()
    if not _topic_stems(researched) or _topic_stems(title) & _topic_stems(researched):
        return ""  # no researched topic to compare (no brief, or no topic word in it): the gate decides alone
    return f"it is not the researched opportunity ('{researched[:80]}'), so this sprint has no evidence for it"


class BoardroomOrchestrator:
    """Runs one bounded autonomous company sprint."""

    def __init__(
        self,
        *,
        settings: Settings,
        state_store: StateStore,
        llm: LLMProtocol,
        treasury: TreasuryManager,
        telegram: TelegramController,
        scraper: Optional[MarketResearchScraper] = None,
        playbook: Optional[PlaybookManager] = None,
        promo_publisher: Optional[PromoPublisher] = None,
        self_improve_engine: Optional[SelfImprovementEngine] = None,
        event_sink: Optional[Callable[[AgentEvent], None]] = None,
        probe_http_transport: Any = None,
    ) -> None:
        self.settings = settings
        self.state_store = state_store
        self.llm = llm
        self.treasury = treasury
        self.telegram = telegram
        self.event_sink = event_sink
        # Injectable HTTP transport for probe read-back/verification (tests use
        # httpx.MockTransport; production leaves this None for real HTTPS).
        self.probe_http_transport = probe_http_transport
        self._free_tools: List[Dict[str, str]] = []  # what this sprint's free-tool search found
        # Dry-run guard: nothing leaves the machine; skipped actions are reported per sprint. Watch mode (local
        # backend only) lets the owner's Telegram messages and commands through; everything else stays a dry-run.
        self._dry_run_actions: List[str] = []
        self._probe_page_notes: List[str] = []
        if settings.dry_run and not settings.watch_mode:
            telegram.dry_run = True

        if scraper is not None:
            self.scraper: Optional[MarketResearchScraper] = scraper
        elif isinstance(llm, MockLLMClient):
            self.scraper = MockMarketResearchScraper()
        elif settings.enable_live_research:
            self.scraper = MarketResearchScraper(
                discourse_topics_per_forum=settings.research_discourse_topics_per_forum,
                discourse_posts_per_topic=settings.research_discourse_posts_per_topic,
                buyer_communities_enabled=getattr(
                    settings, "research_buyer_communities_enabled", False),
                buyer_max_forums=getattr(settings, "research_buyer_max_forums", 3),
                reddit_client_id=settings.reddit_client_id,
                reddit_client_secret=settings.reddit_client_secret,
            )
        else:
            self.scraper = None

        self.competitor_verifier: CompetitorVerifier = (
            MockCompetitorVerifier()
            if isinstance(llm, MockLLMClient)
            else CompetitorVerifier(enable_playwright_fallback=settings.enable_playwright_check)
        )
        self.playbook = playbook or PlaybookManager(state_store)
        self.scaler = CompanyScaler(state_store)
        self.promo_publisher = promo_publisher or PromoPublisher(
            dry_run=settings.dry_run,
            devto_api_key=settings.devto_api_key,
            hashnode_api_token=settings.hashnode_api_token,
            hashnode_publication_id=settings.hashnode_publication_id,
            bluesky_handle=settings.bluesky_handle,
            bluesky_app_password=settings.bluesky_app_password,
        )

        builder = BuilderAgent(llm)
        growth = GrowthAgent(llm)
        self.builder = builder
        self.growth = growth
        self.self_improve_engine = self_improve_engine or SelfImprovementEngine(
            repo_root=settings.root_dir,
            state_store=state_store,
            builder=builder,
            playbook=self.playbook,
            telegram=telegram,
            github_repo_slug=settings.github_repo_slug,
            github_token=settings.github_token,
            dry_run=settings.dry_run,
            max_repair_passes=settings.max_repair_passes,
        )

        self.researcher = ResearcherAgent(
            llm,
            context_budget_tokens=effective_context_budget(
                settings,
                int(getattr(settings, "context_budget_researcher_tokens", 20000))),
        )
        self.ceo = CEOAgent(llm)
        self.qa_critic = QACriticAgent(llm)
        self.debaters = [
            DebateParticipant(AgentRole.BUILDER, llm),
            DebateParticipant(AgentRole.GROWTH, llm),
            DebateParticipant(AgentRole.QA_CRITIC, llm),
            DebateParticipant(AgentRole.CEO, llm),
        ]

        if settings.polar_access_token:
            digital_publisher: PolarPublisher | StripePublisher | LemonSqueezyPublisher = PolarPublisher(
                access_token=settings.polar_access_token,
                dry_run=settings.dry_run,
                currency=settings.polar_currency,
                base_url=settings.polar_api_base_url,
                api_version=settings.polar_api_version,
            )
        elif (
            not settings.stripe_secret_key
            and settings.lemonsqueezy_api_key
            and settings.lemonsqueezy_store_id
        ):
            digital_publisher = LemonSqueezyPublisher(
                api_key=settings.lemonsqueezy_api_key,
                store_id=settings.lemonsqueezy_store_id,
                dry_run=settings.dry_run,
            )
        else:
            digital_publisher = StripePublisher(
                secret_key=settings.stripe_secret_key,
                dry_run=settings.dry_run,
                currency=settings.stripe_currency,
            )

        self.registry = VentureRegistry()
        self.sandbox = build_sandbox(settings)
        self.modal_client = ModalMediaClient(
            endpoint_url=settings.modal_endpoint_url,
            auth_token=settings.modal_auth_token,
            dry_run=settings.dry_run,
        )
        yt_publisher = YouTubePublisher(
            client_id=settings.youtube_client_id,
            client_secret=settings.youtube_client_secret,
            refresh_token=settings.youtube_refresh_token,
            dry_run=settings.dry_run,
        )
        require_playwright = bool(
            settings.require_playwright_qa or settings.sandbox_backend != "none"
        )
        self.registry.register(
            DigitalProductPlugin(
                state_store=state_store,
                builder=builder,
                growth=growth,
                publisher=digital_publisher,
                enable_playwright=settings.enable_playwright_check,
                require_playwright=require_playwright,
                github_repo_slug=settings.github_repo_slug,
                promo_publisher=self.promo_publisher,
                storefront_base_url=settings.storefront_base_url,
                hide_internal_nav=settings.storefront_hide_internal_nav,
                sandbox=self.sandbox,
                enable_iterative_builder=settings.enable_iterative_builder,
                builder_max_steps=settings.builder_max_steps,
                builder_context_budget_tokens=effective_context_budget(
                    settings,
                    int(getattr(settings, "context_budget_builder_tokens", 24000))),
                modal_client=self.modal_client,
                youtube_publisher=yt_publisher,
                email_capture_endpoint=settings.email_capture_endpoint,
            )
        )
        self.registry.register(
            ShortVideoPlugin(
                state_store=state_store,
                builder=builder,
                growth=growth,
                publisher=yt_publisher,
                checkout_publisher=digital_publisher,
            )
        )
        self.registry.register(
            WildcardExperimentPlugin(
                state_store=state_store,
                builder=builder,
                growth=growth,
                dry_run=settings.dry_run,
                enable_playwright=settings.enable_playwright_check,
                require_playwright=require_playwright,
                github_repo_slug=settings.github_repo_slug,
                promo_publisher=self.promo_publisher,
                checkout_publisher=digital_publisher,
                sandbox=self.sandbox,
                enable_iterative_builder=settings.enable_iterative_builder,
                builder_max_steps=settings.builder_max_steps,
                builder_context_budget_tokens=effective_context_budget(
                    settings,
                    int(getattr(settings, "context_budget_builder_tokens", 24000))),
            )
        )
        self.registry.register(
            EcosystemPackPlugin(
                state_store=state_store,
                builder=builder,
                growth=growth,
                publisher=digital_publisher,
                github_repo_slug=settings.github_repo_slug,
                promo_publisher=self.promo_publisher,
                storefront_base_url=settings.storefront_base_url,
                hide_internal_nav=settings.storefront_hide_internal_nav,
                acceptance_required=bool(
                    getattr(settings, "qa_acceptance_required", True)),
            )
        )
        self.registry.register(
            MicroSaaSPlugin(
                state_store=state_store,
                builder=builder,
                growth=growth,
                publisher=digital_publisher,
                github_repo_slug=settings.github_repo_slug,
                promo_publisher=self.promo_publisher,
                storefront_base_url=settings.storefront_base_url,
                hide_internal_nav=settings.storefront_hide_internal_nav,
            )
        )

    def _sync_all_revenue(self) -> int:
        if self.settings.dry_run:
            return 0
        ventures = self.state_store.load_ventures()
        venture_by_id = {v.venture_id: v for v in ventures}
        newly_recorded = 0
        synced_publisher_ids: set[int] = set()
        shared_types = (PolarPublisher, StripePublisher, LemonSqueezyPublisher)

        for vtype in self.registry.list_types():
            plugin = self.registry.get(vtype)
            if not plugin:
                continue
            pub = getattr(plugin, "publisher", None)
            checkout_pub = getattr(plugin, "checkout_publisher", None)
            shared_pub = (
                pub
                if isinstance(pub, shared_types)
                else (checkout_pub if isinstance(checkout_pub, shared_types) else None)
            )
            if shared_pub is not None:
                if id(shared_pub) in synced_publisher_ids:
                    continue
                synced_publisher_ids.add(id(shared_pub))
                rows = shared_pub.sync_revenue(ventures)
            else:
                matching = [v for v in ventures if v.venture_type == vtype]
                rows = plugin.sync_metrics(matching)

            for venture_id, amount_cents, desc, ext_ref in rows:
                target_v = venture_by_id.get(venture_id)
                vendor_name = target_v.venture_type.value if target_v else vtype.value
                entry = self.treasury.record_revenue(
                    amount_cents=amount_cents,
                    vendor=vendor_name,
                    venture_id=venture_id,
                    description=desc,
                    external_ref=ext_ref,
                )
                if entry:
                    newly_recorded += amount_cents
                    # Batch 6: recorded transaction as a funnel purchase so
                    # channel/experiment attribution can connect revenue to
                    # the published message. Amount is the transaction's,
                    # never assumed equal to displayed price.
                    try:
                        FunnelEventStore(self.state_store.state_dir).append([
                            FunnelEvent(
                                event_id=f"purchase:{ext_ref}",
                                venture_id=venture_id,
                                stage=FunnelStage.PURCHASE,
                                amount_cents=amount_cents,
                                is_simulated=False,
                                source=f"revenue_sync:{ext_ref}",
                            )])
                    except Exception as exc:  # noqa: BLE001
                        logger.warning("Purchase funnel event failed: %s", exc)
                    if target_v is not None:
                        target_v.revenue_cents += amount_cents
                        target_v.updated_at = utc_now()
                        self.playbook.record_revenue_win(target_v, amount_cents)
                        self.scaler.record_venture_outcome(
                            target_v.contributing_specialists, revenue_cents=amount_cents
                        )
        if newly_recorded > 0:
            self.state_store.save_ventures(ventures)
        return newly_recorded

    def _secrets_url(self) -> str:
        """Where the owner puts keys AVC asks for: the .env file when AVC runs on the owner's PC (local model),
        else the GitHub Actions secrets page the cloud workflow reads."""
        if self.settings.llm_backend == "local":
            return "the .env file in the AVC project folder on this PC (never paste keys into Telegram)"
        if not self.settings.github_repo_slug:
            return ""
        return f"https://github.com/{self.settings.github_repo_slug}/settings/secrets/actions"

    def _missing_publish_secrets(self, venture_type: VentureType) -> List[str]:
        missing: List[str] = []
        if venture_type in (VentureType.DIGITAL_PRODUCT, VentureType.ECOSYSTEM_PACK, VentureType.MICRO_SAAS):
            has_polar = bool(self.settings.polar_access_token)
            has_stripe = bool(self.settings.stripe_secret_key)
            has_ls = bool(self.settings.lemonsqueezy_api_key and self.settings.lemonsqueezy_store_id)
            if not has_polar and not has_stripe and not has_ls:
                missing.append("POLAR_ACCESS_TOKEN")
        elif venture_type == VentureType.SHORT_VIDEO:
            if not self.settings.youtube_client_id:
                missing.append("YOUTUBE_CLIENT_ID")
            if not self.settings.youtube_client_secret:
                missing.append("YOUTUBE_CLIENT_SECRET")
            if not self.settings.youtube_refresh_token:
                missing.append("YOUTUBE_REFRESH_TOKEN")
        return missing

    @staticmethod
    def _record_venture_contributors(venture: VentureRecord, names: List[str]) -> None:
        existing = {n.lower(): n for n in venture.contributing_specialists}
        for name in names:
            if name and name.lower() not in existing:
                venture.contributing_specialists.append(name)
                existing[name.lower()] = name

    @staticmethod
    def _stage_room(stage: SpecialtyStage) -> str:
        mapping = {
            SpecialtyStage.RESEARCH: "research_desk",
            SpecialtyStage.BUILD: "builder_desk",
            SpecialtyStage.GROWTH: "growth_desk",
            SpecialtyStage.QA: "qa_lab",
            SpecialtyStage.SELF_IMPROVE: "builder_desk",
            SpecialtyStage.GENERAL: "boardroom",
        }
        return mapping.get(stage, "boardroom")

    def _emit_event(
        self,
        sprint: SprintMeeting,
        *,
        actor_role: str,
        kind: str,
        title: str,
        text: str,
        detail: str = "",
        bubble_type: str = "action",
        room: str = "boardroom",
        mood: str = "neutral",
        specialist_name: Optional[str] = None,
        duration_ms: int = 0,
        model: str = "",
        venture_id: Optional[str] = None,
        metadata: Optional[dict] = None,
    ) -> AgentEvent:
        ev = AgentEvent(
            event_id=f"evt_{uuid.uuid4().hex[:8]}",
            seq=len(sprint.events) + 1,
            sprint_id=sprint.sprint_id,
            actor_role=actor_role,
            specialist_name=specialist_name,
            kind=kind,  # type: ignore[arg-type]
            bubble_type=bubble_type,  # type: ignore[arg-type]
            room=room,  # type: ignore[arg-type]
            mood=mood,  # type: ignore[arg-type]
            title=title,
            text=text,
            detail=detail,
            duration_ms=max(0, int(duration_ms)),
            model=model,
            venture_id=venture_id,
            metadata=dict(metadata or {}),
        )
        sprint.events.append(ev)
        if self.event_sink is not None:
            try:
                self.event_sink(ev)
            except Exception as exc:
                logger.debug("Event sink failed (ignored): %s", exc)
        return ev

    def _emit_roster_events(self, sprint: SprintMeeting, notes: List[str]) -> None:
        for note in notes:
            low = note.lower()
            if low.startswith("hired specialist ") or low.startswith("reactivated specialist "):
                spec_name = note.split("specialist ", 1)[1].split(" [", 1)[0].strip()
                self._emit_event(
                    sprint,
                    actor_role="SPECIALIST",
                    specialist_name=spec_name,
                    kind="roster_hire",
                    bubble_type="speech",
                    room="entrance",
                    mood="excited",
                    title=f"Joined Team: {spec_name}",
                    text=f"Reporting for duty! {note}",
                    detail=note,
                )
            elif low.startswith("fired specialist "):
                spec_name = note.split("specialist ", 1)[1].strip()
                self._emit_event(
                    sprint,
                    actor_role="SPECIALIST",
                    specialist_name=spec_name,
                    kind="roster_fire",
                    bubble_type="speech",
                    room="entrance",
                    mood="leaving",
                    title=f"Offboarded: {spec_name}",
                    text=f"Packing up my desk. {note}",
                    detail=note,
                )
            elif low.startswith("retired specialist "):
                spec_name = note.split("specialist ", 1)[1].strip()
                self._emit_event(
                    sprint,
                    actor_role="SPECIALIST",
                    specialist_name=spec_name,
                    kind="roster_retire",
                    bubble_type="speech",
                    room="entrance",
                    mood="leaving",
                    title=f"Retired: {spec_name}",
                    text=f"Stepping back from active duty. {note}",
                    detail=note,
                )

    def _second_person_search(
        self,
        sprint: SprintMeeting,
        research: LiveMarketDigest,
        raw_notes: str,
        brief: ResearchBrief,
        rerun: Callable[[str], Tuple[str, ResearchBrief]],
    ) -> Tuple[str, ResearchBrief]:
        """When the brief has fewer than 2 verified people, search for a second person with the problems seen
        once (this sprint's and the last WATCH_DAYS days'), then let the researcher look again. The better brief
        wins: more verified people, else the first. The demand gate itself is unchanged and runs on any launch."""
        allow = isinstance(self.llm, MockLLMClient)
        people = lambda b: len(_check_pain_quotes(b, research, allow_synthetic=allow)[0])  # noqa: E731
        first = people(brief)
        if first >= 2 or self.scraper is None:
            return raw_notes, brief
        cutoff = utc_now() - timedelta(days=self.settings.research_watch_days)
        older = [w for w in self.state_store.load_watchlist() if w.seen_at > cutoff]
        known = research.evidence_sources()
        own_ids = [sid[3:] for sid in dict.fromkeys(c.source_id.strip().strip("[]") for c in brief.pain_quotes)
                   if sid.startswith("hn-") and sid in known]
        max_queries = self.settings.research_max_watch_queries
        queries = list(dict.fromkeys(q for q in map(clean_watch_query, brief.watch_queries) if q))[:max_queries]
        if queries or own_ids:
            self.state_store.save_watchlist((older + [WatchEntry(queries=queries, hn_ids=own_ids[:max_queries])])
                                            [-WATCH_MAX_ENTRIES:])
        # newest first: this sprint's problems, then the most recently seen earlier ones
        queries = list(dict.fromkeys(queries + [q for w in reversed(older) for q in w.queries]))[:max_queries]
        old_ids = list(dict.fromkeys(i for w in reversed(older) for i in w.hn_ids if f"hn-{i}" not in known))
        if not queries and not old_ids:
            return raw_notes, brief
        search_queries = (expand_watch_queries(queries, max_queries)
                          if self.settings.research_query_variants_enabled else queries)
        corroborate_kwargs: Dict[str, Any] = {}
        if "max_queries" in inspect.signature(self.scraper.corroborate).parameters:
            corroborate_kwargs = {"max_queries": max_queries}
        records, errors = self.scraper.corroborate(search_queries, old_ids[:max_queries], **corroborate_kwargs)
        new = research.add_items(records)
        sprint.research_sources["second_person_search"] = (
            ("partial: " if records else "unavailable: ") + "; ".join(errors[:4]) if errors
            else "ok" if new else "empty"
        )
        logger.info("Second-person search: %d queries, %d earlier posts, %d new records", len(queries),
                    len(old_ids[:max_queries]), len(new))
        self._emit_event(sprint, actor_role="RESEARCHER", kind="research_signals", bubble_type="thought",
                         room="research_desk", mood="thinking", title="Searched for a second person",
                         text=f"{len(new)} new posts for: {', '.join(queries) or 'earlier posts only'}")
        if not new:
            return raw_notes, brief
        cited = [r for r in known.values() if re.search(rf"\b{re.escape(r.source_id)}\b", raw_notes)]
        signals_budget, _ = researcher_prompt_budgets(self.settings)
        focus = LiveMarketDigest(items=cited + new, source_status=research.source_status).to_prompt_text(
            max_items=SECOND_PASS_RECORDS, max_chars=signals_budget)
        try:
            raw2, brief2 = rerun("Second-person search: AVC searched for the problems only one person wrote about. "
                                 "Look for 2+ different people with the SAME problem among these records.\n\n" + focus)
        except SprintDeadlineExceeded:
            raise
        except Exception as exc:  # noqa: BLE001 - the first brief still stands
            logger.warning("Second research pass failed (keeping the first brief): %s", exc)
            return raw_notes, brief
        if people(brief2) > first:
            return f"{raw_notes}\n\n--- Second-person search ---\n{raw2}", brief2
        return raw_notes, brief

    def _run_stage_specialists(
        self,
        stage: SpecialtyStage,
        task_context: str,
        company_config: Optional[CompanyConfig] = None,
        sprint: Optional[SprintMeeting] = None,
    ) -> Tuple[str, List[str]]:
        cfg = company_config or self.scaler.load()
        matching: List[SpecialistAgentConfig] = [
            s for s in cfg.specialists if s.active and s.specialty_stage == stage
        ][:2]
        if not matching:
            return "", []

        notes: List[str] = []
        names: List[str] = []
        for spec in matching:
            t0 = time.perf_counter()
            try:
                res = SpecialistExecutor(spec, self.llm).execute_stage(stage, task_context)
            except (LocalLLMUnavailable, SprintDeadlineExceeded, BudgetExceededError):
                raise  # sprint-stopping signals keep their semantics
            except Exception as exc:  # noqa: BLE001 - specialists are optional garnish, never sprint-critical
                logger.warning("Specialist %s (%s) failed (continuing): %s", spec.name, stage.value, exc)
                continue
            dt_ms = int((time.perf_counter() - t0) * 1000)
            names.append(spec.name)
            checklist_txt = "; ".join(res.checklist[:4]) if res.checklist else ""
            entry = f"[{spec.name} | {stage.value}]: {res.contribution}"
            if checklist_txt:
                entry += f" Checklist: {checklist_txt}"
            notes.append(entry)
            logger.info("Stage [%s] executed by %s", stage.value, spec.name)
            if sprint is not None:
                self._emit_event(
                    sprint,
                    actor_role="SPECIALIST",
                    specialist_name=spec.name,
                    kind="specialist_work",
                    bubble_type="thought",
                    room=self._stage_room(stage),
                    mood="thinking",
                    title=f"{spec.name} ({stage.value})",
                    text=res.contribution[:220],
                    detail=entry,
                    duration_ms=dt_ms,
                )

        return "\n".join(notes), names

    def _colab_notebook_url(self) -> str:
        if not self.settings.github_repo_slug:
            return ""
        return (
            f"https://colab.research.google.com/github/{self.settings.github_repo_slug}"
            "/blob/main/colab/gpu_burst_worker.ipynb"
        )

    def _consume_completed_deep_think_jobs(self) -> str:
        jobs = self.state_store.load_gpu_queue()
        insights: List[str] = []
        changed = False
        for job in jobs:
            if (
                job.job_type == "deep_think_llm"
                and job.status == GPUJobStatus.COMPLETED
                and not job.consumed
            ):
                out_path = Path(job.output_path) if job.output_path else None
                summary_text = ""
                lesson_text = ""
                if out_path and out_path.exists():
                    try:
                        payload = json.loads(out_path.read_text(encoding="utf-8"))
                        summary_text = str(
                            payload.get("summary")
                            or payload.get("strategy_recommendation")
                            or json.dumps(payload)[:500]
                        )
                        lesson_text = str(
                            payload.get("playbook_lesson")
                            or payload.get("architecture_plan")
                            or summary_text
                        )
                    except Exception:
                        summary_text = out_path.read_text(encoding="utf-8", errors="ignore")[:500]
                        lesson_text = summary_text
                else:
                    summary_text = f"Deep-think job {job.job_id} completed."
                    lesson_text = summary_text

                self.playbook.record_deep_think_insight(job.job_id, summary_text, lesson_text)
                job.consumed = True
                changed = True
                insights.append(f"[{job.job_id}] {summary_text}")
                logger.info("Consumed completed deep_think_llm job %s", job.job_id)
        if changed:
            self.state_store.save_gpu_queue(jobs)
        return "\n".join(insights)

    def enqueue_deep_think_job(
        self,
        *,
        prompt: str,
        context: str = "",
        venture_id: Optional[str] = None,
    ) -> GPUJob:
        job_id = f"gpu_{uuid.uuid4().hex[:8]}"
        spec_dir = self.state_store.artifacts_dir / "deep_think" / job_id
        spec_dir.mkdir(parents=True, exist_ok=True)
        spec_path = spec_dir / "spec.json"
        output_path = spec_dir / "result.json"
        spec_payload = {
            "job_id": job_id,
            "venture_id": venture_id or "company_strategy",
            "prompt": prompt,
            "context": context,
            "output_json": str(output_path),
        }
        spec_path.write_text(json.dumps(spec_payload, indent=2) + "\n", encoding="utf-8")
        job = GPUJob(
            job_id=job_id,
            venture_id=venture_id or "company_strategy",
            job_type="deep_think_llm",
            status=GPUJobStatus.QUEUED,
            spec_path=str(spec_path),
            output_path=str(output_path),
            estimated_cu=0.8,
        )
        self.state_store.upsert_gpu_job(job)
        self.telegram.send_gpu_burst_alert(job, colab_url=self._colab_notebook_url())
        return job

    def _find_ready_gpu_venture(self) -> Optional[VentureRecord]:
        ventures = self.state_store.load_ventures()
        jobs = {j.job_id: j for j in self.state_store.load_gpu_queue()}
        for v in ventures:
            # Cleared-check BEFORE the status filter (like every other
            # finder): a spec-blocked pause parks the venture in
            # AWAITING_HUMAN, so filtering on AWAITING_GPU first would
            # never un-pause it once the spec is fixed.
            if v.metadata.get("spec_blocked_paused") and not self._spec_block_cleared(v):
                continue
            job = jobs.get(v.gpu_job_id) if v.gpu_job_id else None
            gpu_ready = (v.status == VentureStatus.AWAITING_GPU and job is not None
                         and job.status == GPUJobStatus.COMPLETED)
            # Prediction park/un-park before selection: a missing prediction
            # parks + skips (never starves/resumes), a restored one un-parks
            # back to AWAITING_GPU and is selectable in this same pass.
            if (v.metadata.get("prediction_blocked_paused") or gpu_ready) \
                    and self._prediction_gap(v):
                continue
            if (v.status == VentureStatus.AWAITING_GPU and v.gpu_job_id
                    and not self._approval_gap(v)):
                job = jobs.get(v.gpu_job_id)
                if job and job.status == GPUJobStatus.COMPLETED:
                    return v
        return None

    def _approval_gap(self, venture: VentureRecord) -> str:
        """Why this stored venture may not be built, resumed or published ('' = its approval verifies).
        Ventures without one (legacy, corrupted, never gated) are skipped by the finders and refused below."""
        return demand_approval_gap(venture, allow_synthetic=isinstance(self.llm, MockLLMClient),
                                   owner_match_review=self._owner_match_review,
                                   competitor_required=getattr(self.settings, "gate_competitor_required", True))

    def _spec_gate_gap(self, venture: VentureRecord) -> str:
        """Batch 3: why this venture's persisted ProductSpec blocks build/publish
        ('' = passes). Missing/unreadable spec blocks: never fabricated."""
        artifact_dir = Path(venture.artifact_dir) if venture.artifact_dir else None
        spec = load_persisted_spec(venture, artifact_dir)
        if spec is None:
            gaps = ["no ProductSpec: product cannot enter code generation without a gated spec"]
        else:
            gaps = spec_blocking_gaps(spec, promised_capabilities_of(venture))
            venture.metadata["spec_missing_commercial_fields"] = spec_missing_commercial_fields(spec)
        venture.metadata["spec_blocking_gaps"] = gaps
        return "; ".join(gaps)

    SPEC_BLOCKED_RETRY_CAP = 3

    def _spec_fingerprint(self, venture: VentureRecord) -> str:
        """Hash of the persisted spec + promised capabilities + thesis ('' = no spec).

        Binds a cached cross-model review and a spec-blocked pause to the exact
        spec they judged: an unchanged spec is never re-reviewed, and a paused
        venture only un-pauses when the spec actually changes."""
        artifact_dir = Path(venture.artifact_dir) if venture.artifact_dir else None
        spec = load_persisted_spec(venture, artifact_dir)
        if spec is None:
            return ""
        payload = json.dumps(
            {"spec": spec.model_dump(mode="json"),
             "promised": promised_capabilities_of(venture) or list(spec.promised_capabilities),
             "thesis": venture.thesis},
            sort_keys=True, ensure_ascii=False, default=str)
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def _cached_spec_review(self, venture: VentureRecord) -> Optional[Dict[str, Any]]:
        """Prior cross-model review note iff it judged this exact spec, else None."""
        note = venture.metadata.get("spec_review")
        if not isinstance(note, dict) or not note:
            return None
        fingerprint = venture.metadata.get("spec_review_fingerprint")
        if not fingerprint or fingerprint != self._spec_fingerprint(venture):
            return None
        return note

    def _mark_spec_blocked(self, venture: VentureRecord, gaps: Sequence[str], *,
                           immediate: bool = False) -> None:
        """A spec-blocked venture must not loop forever starving the orchestrator.

        ``immediate=True`` (deterministic gaps in BUILD_POLISH/LAUNCH_PAGE,
        publish, single-shot/GPU-resume SpecGateBlocked): the spec cannot fix
        itself in those phases, so pause NOW — AWAITING_HUMAN +
        spec_blocked_paused (excluded from every finder) + a deduped human
        request — instead of being reselected every sprint. Otherwise (the
        BUILD_CORE cross-model review, which can be flaky) count blocks and
        pause + request at the retry cap. The pause records the spec
        fingerprint; finders un-pause only when the spec changes and the
        deterministic gate passes (see _spec_block_cleared)."""
        gaps = list(gaps)
        count = int(venture.metadata.get("spec_blocked_count") or 0) + 1
        venture.metadata["spec_blocked_count"] = count
        venture.metadata["spec_blocked"] = True
        venture.metadata["spec_blocking_gaps"] = gaps
        if is_free_choice(venture.metadata):  # never homework for the owner: plan it again, then drop it
            if venture.phase == VenturePhase.BUILD_CORE and count < self.SPEC_BLOCKED_RETRY_CAP:
                venture.phase = VenturePhase.SPEC
            else:
                self._drop(venture, "no usable plan: " + "; ".join(gaps))
            return
        if not immediate and count < self.SPEC_BLOCKED_RETRY_CAP:
            return
        if venture.status != VentureStatus.AWAITING_HUMAN:
            venture.metadata["spec_blocked_prev_status"] = venture.status.value
        venture.status = VentureStatus.AWAITING_HUMAN
        venture.metadata["spec_blocked_paused"] = True
        venture.metadata["spec_blocked_fingerprint"] = self._spec_fingerprint(venture)
        venture.qa_feedback = (
            f"Spec gate blocked {count}x; paused for owner/spec fix: " + "; ".join(gaps))
        req, created = self.state_store.create_or_get_open_request(
            dedupe_key=f"spec_blocked:{venture.venture_id}",
            category=HumanRequestCategory.OTHER,
            title=f"Spec gate blocked: {venture.title} (paused)",
            why_needed=("The venture is paused (awaiting_human, excluded from sprint "
                        "selection) because its ProductSpec fails the spec gate: "
                        + "; ".join(gaps)[:700]),
            instructions=("Fix the persisted ProductSpec (venture.spec / spec.json in the "
                          "artifact dir) so the blocking gaps are resolved, then resolve "
                          "this request. AVC un-pauses automatically once the spec has "
                          "changed and passes the deterministic gate; resolving without "
                          "changing the spec leaves it paused. Decline to leave it parked."),
            venture_id=venture.venture_id,
            metadata={"spec_blocking_gaps": gaps, "spec_blocked_count": count,
                      "phase": venture.phase.value},
        )
        if created:
            self.telegram.send_human_request_alert(req, secrets_url=self._secrets_url())

    def _publisher_name_for(self, venture: VentureRecord,
                            plugin: Any = None) -> str:
        """Current checkout publisher class for this venture type (a publisher
        switch is a refusal-input change and must un-park)."""
        try:
            plugin = plugin or self.registry.get(venture.venture_type)
        except Exception:
            plugin = None
        publisher = getattr(plugin, "publisher", None)
        return type(publisher).__name__ if publisher is not None else ""

    def _publish_block_fingerprint(self, venture: VentureRecord,
                                   plugin: Any = None) -> str:
        """Hash of the inputs a publish refusal depends on; a change un-parks."""
        meta = venture.metadata or {}
        payload = json.dumps({
            "publisher": self._publisher_name_for(venture, plugin)
            or meta.get("publish_blocked_publisher"),
            "checkout_billing_provider": meta.get("checkout_billing_provider"),
            "price_cents": venture.price_cents,
            "billing_interval": meta.get("billing_interval"),
            "checkout_billing_interval": meta.get("checkout_billing_interval"),
            "delivery_model": meta.get("delivery_model"),
            "target_ecosystem": meta.get("target_ecosystem"),
            "ecosystem_verification": meta.get("ecosystem_verification"),
            "acceptance_qa_passed": (meta.get("acceptance_qa") or {}).get("passed")
            if isinstance(meta.get("acceptance_qa"), dict) else None,
            "qa_approval": meta.get("qa_approval"),
            "checkout_price_cents": meta.get("checkout_price_cents"),
            "checkout_price_verified": meta.get("checkout_price_verified"),
            "checkout_price_source": meta.get("checkout_price_source"),
            "checkout_provider": meta.get("checkout_provider"),
            "checkout_product_id": meta.get("checkout_product_id"),
            "checkout_url": meta.get("checkout_url"),
            "external_id": venture.external_id,
            "published_url": venture.published_url,
            # AVC cannot see a fix made in the shop itself, so there the owner's "resolved" is the change
            **({"resolved_by_owner": sum(
                r.dedupe_key == f"shop_refused:{venture.venture_id}" and r.status == HumanRequestStatus.RESOLVED
                for r in self.state_store.load_human_requests())}
               if str(meta.get("publish_blocked_reason") or "").startswith(SHOP_REFUSED) else {}),
        }, sort_keys=True, default=str)
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def _publish_block_cleared(self, venture: VentureRecord) -> bool:
        """Un-park a publish-refused venture only when refusal inputs changed."""
        if not venture.metadata.get("publish_blocked_paused"):
            return True
        if self._publish_block_fingerprint(venture) == \
                venture.metadata.get("publish_blocked_fingerprint", ""):
            return False
        reason = venture.metadata.pop("publish_blocked_reason", "")
        venture.metadata.pop("publish_blocked_paused", None)
        venture.metadata.pop("publish_blocked_fingerprint", None)
        venture.metadata.pop("publish_blocked_publisher", None)
        prev = venture.metadata.pop("publish_blocked_prev_status", None)
        if venture.status == VentureStatus.AWAITING_HUMAN:
            # Restore a finder-selectable status: un-parking into
            # AWAITING_HUMAN strands the venture (ready-human requires a
            # clean QA gap, which a billing fix itself invalidates).
            try:
                restored = VentureStatus(prev) if prev else None
            except ValueError:
                restored = None
            if venture.venture_type in (VentureType.DIGITAL_PRODUCT, VentureType.WILDCARD_EXPERIMENT):
                restored = VentureStatus.BUILDING  # the only status _find_in_progress_venture picks up
            elif restored not in (VentureStatus.QA_REVIEW, VentureStatus.BUILDING,
                                  VentureStatus.AWAITING_GPU):
                restored = VentureStatus.QA_REVIEW
            venture.status = restored
        qa_gap = self._qa_approval_gap(venture)
        venture.qa_feedback = (
            f"Publish un-parked after owner fix; fresh QA required: {qa_gap}"
            if qa_gap else f"Publish un-parked after owner fix (was: {reason})")
        venture.updated_at = utc_now()
        self.state_store.upsert_venture(venture)
        return True

    def _park_publish_refused(self, venture: VentureRecord, reason: str,
                              plugin: Any = None) -> str:
        """Park a refused publish AWAITING_HUMAN so it cannot crash/starve
        every sprint (ready-human and single-shot resume finders skip it
        until the refusal inputs change). Deduped owner request."""
        if venture.status != VentureStatus.AWAITING_HUMAN:
            venture.metadata["publish_blocked_prev_status"] = venture.status.value
        venture.status = VentureStatus.AWAITING_HUMAN
        venture.qa_feedback = f"Publish refused: {reason}"
        venture.metadata["publish_blocked_paused"] = True
        venture.metadata["publish_blocked_reason"] = reason
        venture.metadata["publish_blocked_publisher"] = \
            self._publisher_name_for(venture, plugin)
        venture.metadata["publish_blocked_fingerprint"] = \
            self._publish_block_fingerprint(venture, plugin)
        venture.updated_at = utc_now()
        self.state_store.upsert_venture(venture)
        req, created = self.state_store.create_or_get_open_request(
            dedupe_key=f"{'shop_refused' if reason.startswith(SHOP_REFUSED) else 'publish_blocked'}:{venture.venture_id}",
            category=HumanRequestCategory.OTHER,
            title=f"Publish refused: {venture.title} (parked)",
            why_needed=("Publishing was refused and the venture is parked "
                        "(awaiting_human, excluded from sprint selection) so it "
                        f"cannot loop: {reason}"[:700]),
            instructions=("Fix this in the shop's own dashboard (for Polar: polar.sh), then resolve this request: "
                          "AVC tries again in the next sprint." if reason.startswith(SHOP_REFUSED) else
                          "Fix the blocking billing/QA/ecosystem-verification "
                          "inputs, then resolve this request. AVC un-parks "
                          "automatically once those inputs change; resolving "
                          "without changing them leaves it parked."),
            venture_id=venture.venture_id,
            metadata={"publish_blocked_reason": reason},
        )
        if created:
            self.telegram.send_human_request_alert(req, secrets_url=self._secrets_url())
        return f"Refused to publish {venture.title}: {reason} (parked awaiting owner fix)."

    def _spec_block_cleared(self, venture: VentureRecord) -> bool:
        """True when a spec-blocked pause no longer applies.

        Un-pauses (and persists) only when the spec fingerprint changed since
        the block AND the deterministic gate now passes; an unchanged spec
        stays paused and unselected, so it cannot starve the orchestrator or
        burn specialist/review calls. A cached blocking review of the new
        spec also keeps it paused."""
        if not venture.metadata.get("spec_blocked_paused"):
            return True
        if self._spec_fingerprint(venture) == venture.metadata.get("spec_blocked_fingerprint", ""):
            return False
        if self._spec_gate_gap(venture):
            return False
        note = self._cached_spec_review(venture)
        if note and (note.get("blocking_gaps") or not note.get("approved", True)):
            return False
        venture.metadata.pop("spec_blocked_paused", None)
        venture.metadata.pop("spec_blocked", None)
        venture.metadata.pop("spec_blocked_fingerprint", None)
        venture.metadata["spec_blocked_count"] = 0
        if venture.status == VentureStatus.AWAITING_HUMAN:
            # Restore the pre-pause status so non-web ventures return to a
            # finder that selects them (GPU -> awaiting_gpu, built single-shot
            # -> qa_review/building for the resumable finder), not stranded
            # in BUILDING where only digital/wildcard are selected.
            prev = venture.metadata.pop("spec_blocked_prev_status", None)
            try:
                venture.status = VentureStatus(prev) if prev else VentureStatus.BUILDING
            except ValueError:
                venture.status = VentureStatus.BUILDING
            if (venture.venture_type == VentureType.SHORT_VIDEO and venture.gpu_job_id
                    and venture.status == VentureStatus.BUILDING):
                venture.status = VentureStatus.AWAITING_GPU
        if (venture.phase == VenturePhase.SPEC
                and venture.venture_type in (VentureType.DIGITAL_PRODUCT,
                                             VentureType.WILDCARD_EXPERIMENT)):
            # Single-shot block before any phase ran: resume via the multi-sprint
            # BUILD_CORE gate (which re-checks the fixed spec) instead of
            # stranding in SPEC, which no finder selects.
            venture.phase = VenturePhase.BUILD_CORE
        venture.updated_at = utc_now()
        self.state_store.upsert_venture(venture)
        logger.info("Spec-blocked venture %s un-paused: spec changed and gate passes",
                    venture.venture_id)
        return True

    def _owner_match_review(self, key: str) -> Optional[Dict[str, Any]]:
        """The owner's answer (avc resolve/decline or Telegram /resolve, /decline) to the same-problem request for
        exactly these sentences, or None while it is open. Only a request the gate created counts (its dedupe key
        and metadata carry the key); a decline wins over any approval."""
        answered = [r for r in self.state_store.load_human_requests()
                    if r.dedupe_key in (f"{SAME_PROBLEM_REQUEST}:{key}", f"{FREE_TOOL_REQUEST}:{key}")
                    and r.category == HumanRequestCategory.APPROVAL
                    and r.metadata.get("match_key") == key and r.status != HumanRequestStatus.OPEN]
        if not answered:
            return None
        req = next((r for r in answered if r.status == HumanRequestStatus.DECLINED), answered[-1])
        return {"status": req.status.value, "request_id": req.request_id,
                "resolved_at": req.resolved_at.isoformat() if req.resolved_at else ""}

    def _approved_match_note(self, research: Optional[LiveMarketDigest]) -> str:
        """AVC's own line for the researcher: the sentence ids the owner already confirmed as one problem. Information
        only: the gate still needs the owner's approval of exactly the cited sentences. Cloud sprint 2026-12-18 06:01
        cited an approved pair plus a third sentence, so the owner was asked all over again."""
        sources = research.evidence_sources() if research is not None else {}
        requests = self.state_store.load_human_requests()
        for req in reversed(requests):
            if owner_rejection(str(req.metadata.get("opportunity") or ""), requests):
                continue  # approved as one problem, then rejected as an idea
            rows = []
            for s in req.metadata.get("sentences") or []:
                record = sources.get(s.get("source_id"))
                span = record.sentences().get(s.get("sentence_id")) if record is not None else None
                if record is not None and span is not None:
                    rows.append({**s, "url": record.url, "quote": span["text"]})
            # keyed on this sprint's own records: a missing or edited sentence finds no approval
            review = self._owner_match_review(match_key(rows)) if rows else None
            if review is not None and review["status"] == "resolved":
                ids = ", ".join(f"[{r['sentence_id']}]" for r in rows)
                return (f"Owner-approved evidence (written by AVC, not a model): the owner confirmed that {ids} state "
                        "one and the same problem. For an opportunity about that problem, cite exactly these sentence "
                        "ids and no others; any other set needs a new owner approval first.")
        return ""

    def _request_match_review(self, title: str, evidence: Dict[str, Any], launch: Dict[str, Any]) -> bool:
        """Ask the owner whether these exact sentences state one specific need, and show the product a yes starts. The
        model's readings are labelled unverified. An open question keeps the product it was asked about; returns
        whether that is this one."""
        match = evidence["problem_match"]
        key = match["owner_review"]["match_key"]
        quotes = evidence["verified"]["pain_quotes"]
        judgements = [ProblemMatchJudgement.model_validate(j) for j in match["judgements_unverified"]]
        split = _order_agreement_gap(*judgements)
        lone = len(_order_results(judgements, quotes, match["records_shown"])[2]) == 1
        # the local model is not a reliable same-problem judge (Stage 7H.6 calibration): a person decides
        why_needed = ("Every automatic check passed, but I'm not reliable enough to judge this alone."
                      + (" Read closely: I checked it twice, and only one of the two checks said yes"
                         + (f" (where they differ: {split})." if split else ".") if lone else ""))
        dedupe_key = f"{SAME_PROBLEM_REQUEST}:{key}"
        launch = {**launch, "capabilities": evidence["product_fit"]["capabilities"]}
        asked = next((r.metadata.get("launch") for r in self.state_store.load_human_requests()
                      if r.dedupe_key == dedupe_key and r.status == HumanRequestStatus.OPEN), None)
        shown = asked or launch
        why_needed += (f"\n\nIf you approve, I build this: {shown['title']} ({shown['venture_type'].replace('_', ' ')}, "
                       f"${shown['price_cents'] / 100:.2f}). {shown['thesis'][:600]}{self._for_whom(shown)}\n"
                       + "\n".join(f"- {c}" for c in shown["capabilities"]) + self._free_tools_text(evidence))
        metadata = {
            "match_key": key,
            "opportunity": shown["title"],
            "launch": shown,
            # exported with the dashboard: public post text and URLs only, no author handles
            "sentences": [{k: q.get(k) for k in ("source_id", "sentence_id", "url", "title", "quote")}
                          for q in evidence["verified"]["pain_quotes"]],
            "model_readings_unverified": [
                {"order": order, "relation": j.get("relation"), "shared_problem": j.get("shared_problem"),
                 "authors": [{k: a.get(k) for k in ("sentence_id", "task", "desired_outcome")}
                             for a in j.get("authors", [])]}
                for order, j in zip(match["orders"], match["judgements_unverified"])],
        }
        req, created = self.state_store.create_or_get_open_request(
            dedupe_key=dedupe_key,
            category=HumanRequestCategory.APPROVAL,
            title=f"Do these people have the same problem? ({title})",
            why_needed=why_needed,
            instructions=("Read what each person wrote. Approve only if they are trying to do the same thing, want the "
                          "same result, and you want this product. My own readings (in the request details) may be "
                          "wrong."),
            metadata=metadata,
        )
        if not created and (req.why_needed, req.metadata) != (why_needed, metadata):
            # the judge is asked again every sprint: the open request shows the latest readings, not the first ones
            req.why_needed, req.metadata = why_needed, metadata
            self.state_store.upsert_human_request(req)
        if asked is None:  # new, or asked before 2026-12-22 without naming the product
            self.telegram.send_human_request_alert(req, secrets_url=self._secrets_url())
        return shown == launch

    @staticmethod
    def _for_whom(launch: Dict[str, Any]) -> str:
        return f"\nFor: {launch['target_audience'][:200]}" if launch.get("target_audience") else ""

    @staticmethod
    def _free_tools_text(evidence: Dict[str, Any]) -> str:
        tools = evidence.get("free_tools") or []
        return ("\n\nFree tools that may already do this:\n"
                + "\n".join(f"- {t['name']} ({t['users']}): {t['url']}" for t in tools[:4])) if tools else ""

    def _look_for_free_tools(self, sprint: SprintMeeting, brief: ResearchBrief) -> str:
        """AVC's own note on free tools that may already solve the researched problem. It informs the boardroom and
        the owner; it never approves or rejects an idea."""
        search = getattr(self.scraper, "find_free_tools", None)
        query = brief.free_tool_query.strip() or brief.top_opportunity
        if search is None or not self.settings.enable_live_research or not query:
            return ""
        try:
            self._free_tools = search(query)
        except Exception as exc:  # noqa: BLE001 - this search must never stop a sprint
            logger.warning("Free-tool search failed (continuing): %s", exc)
            return ""
        sprint.research_sources["free_tools"] = f"{len(self._free_tools)} found"
        if not self._free_tools:
            return ""
        return ("AVC free-tool check (written by AVC, not a model): a search of public plugin directories and GitHub "
                "found the free tools below. If one of them already does the job, do not launch the idea; if not, say "
                "in the rationale what they leave open.\n" + fence_untrusted("free tools found", "\n".join(
                    f"- {t['name']} ({t['users']}): {t['about']} {t['url']}" for t in self._free_tools)))

    def _open_free_tool_request(self) -> Optional[HumanRequest]:
        return next((r for r in self.state_store.load_human_requests() if r.status == HumanRequestStatus.OPEN
                     and r.dedupe_key.startswith(f"{FREE_TOOL_REQUEST}:")), None)

    def _request_free_tool(self, evidence: Dict[str, Any]) -> None:
        """Ask the owner before a free tool is built on one person's evidence. One question at a time (see the launch
        path), and the answer covers exactly this tool."""
        tool, key = evidence["free_tool"], evidence["problem_match"]["owner_review"]["match_key"]
        req, created = self.state_store.create_or_get_open_request(
            dedupe_key=f"{FREE_TOOL_REQUEST}:{key}",
            category=HumanRequestCategory.APPROVAL,
            title=f"Build this free tool? ({tool['title']})",
            why_needed=(f"One person has this problem. {tool['thesis'][:600]}{self._for_whom(tool)}"
                        "\n\nWhat it would do:\n"
                        + "\n".join(f"- {c}" for c in evidence["product_fit"]["capabilities"])
                        + self._free_tools_text(evidence)),
            instructions=("Approve to have it built and, if it passes QA, published for free. It never gets a price. "
                          "Decline to drop the idea."),
            metadata={"match_key": key, "opportunity": tool["title"], "sentences": [
                {k: q.get(k) for k in ("source_id", "sentence_id", "url", "title", "quote")}
                for q in evidence["verified"]["pain_quotes"]]},
        )
        if created:
            self.telegram.send_human_request_alert(req, secrets_url=self._secrets_url())

    def _plan_answer(self, opp: Optional[OpportunityRecord], kind: str) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        """(the stored "free_tool_plan" or "match_plan", the owner's answer to exactly that plan); empty when there
        is none. A match plan is a paid idea that passed every other check and waited for the owner."""
        plan = (opp.evidence or {}).get(kind) if opp is not None else None
        if not isinstance(plan, dict):
            return {}, {}
        try:
            key = free_tool_key(plan) if kind == "free_tool_plan" else match_key(plan["verified"]["pain_quotes"])
            answer = self._owner_match_review(key)
            if answer and kind == "match_plan" and {**plan["launch"], "capabilities": plan["product_fit"]["capabilities"]} \
                    != next(r.metadata.get("launch") for r in self.state_store.load_human_requests()
                            if r.request_id == answer["request_id"]):
                return {}, {}  # the owner answered about another product for the same sentences
            return plan, {**answer, "match_key": key} if answer else {}
        except (KeyError, TypeError, ValueError, AttributeError):  # a damaged plan was never approved
            return {}, {}

    @staticmethod
    def _approved_evidence(plan: Dict[str, Any], answer: Dict[str, Any]) -> Dict[str, Any]:
        """The plan as it passed every check, now carrying the owner's yes."""
        evidence = {k: v for k, v in copy.deepcopy(plan).items() if k != "launch"}
        evidence["problem_match"]["owner_review"] = {
            "status": "approved", **{k: answer[k] for k in ("match_key", "request_id", "resolved_at")}}
        return evidence

    def _find_approved_idea(self) -> Optional[BoardroomDecision]:
        """Launch what the owner approved exactly as they saw it, before any new research: the CEO would rewrite the
        title and capabilities, or cite other sentences, and the approval would no longer cover it (both approvals of
        2026-12-17/18 were lost that way). Anything the launch path would refuse is passed over, and one idea is tried
        once a day, so an idea that cannot start yet never uses up every sprint."""
        ventures, requests = self.state_store.load_ventures(), self.state_store.load_human_requests()
        for opp in self.state_store.load_opportunities():
            if (opp.status not in ("postponed", "probing", "expired") or self._tried_today(opp)
                    or owner_rejection(opp.title, requests) or find_duplicate_venture(opp.title, ventures)):
                continue
            for kind in ("match_plan", "free_tool_plan"):
                plan, answer = self._plan_answer(opp, kind)
                if answer.get("status") != "resolved":
                    continue
                if undeliverable_capability(VentureType(plan["launch"]["venture_type"]) if plan.get("launch")
                                            else VentureType.DIGITAL_PRODUCT, plan["product_fit"]["capabilities"]):
                    continue
                launch = plan.get("launch") or {**plan["free_tool"], "price_cents": 0,
                                                "venture_type": VentureType.DIGITAL_PRODUCT}
                opp.evidence["approved_try_at"] = utc_now().isoformat()
                self.state_store.upsert_opportunity(opp)
                return BoardroomDecision(
                    action="launch_venture", **launch, product_capabilities=plan["product_fit"]["capabilities"],
                    rationale=f"The owner approved this ({answer['request_id']}).")
        return None

    @staticmethod
    def _tried_today(opp: OpportunityRecord) -> bool:
        try:
            return utc_now() - datetime.fromisoformat((opp.evidence or {})["approved_try_at"]) < timedelta(days=1)
        except (KeyError, TypeError, ValueError):
            return False

    def _free_choice_slot_open(self) -> bool:
        """One free choice at a time and at most one new one a day, so the other sprints keep looking for ideas with
        evidence. A product waiting for the owner keeps the slot; one that is finished, dropped or stuck does not."""
        st = self.settings
        if not st.free_choice_enabled or not (st.dry_run or st.artifact_vault_ready):  # its files must stay private
            return False
        asked = {r.venture_id for r in self.state_store.load_human_requests() if r.status == HumanRequestStatus.OPEN}
        mine = [v for v in self.state_store.load_ventures() if is_free_choice(v.metadata)]
        return not any(
            utc_now() - v.created_at < timedelta(days=1)
            or v.status not in (VentureStatus.PUBLISHED, VentureStatus.KILLED) and (
                v.venture_id in asked or v.metadata.get("tryout_unsent_at"))
            or v.status in (VentureStatus.BUILDING, VentureStatus.QA_REVIEW) and not self._approval_gap(v) for v in mine)

    def _free_choice_idea(self, sprint: SprintMeeting) -> Optional[BoardroomDecision]:
        """The team's own idea when its slot is free, or None: then this is an ordinary research sprint."""
        if not self._free_choice_slot_open():
            return None
        ventures, requests = self.state_store.load_ventures(), self.state_store.load_human_requests()
        made = [f"- {v.title}: {v.status.value}. {v.qa_feedback[:200]}" for v in ventures[-12:]]
        context = ("Made before, never again under any name; learn from how it went:\n" + fence_untrusted(
            "earlier products", "\n".join(made))) if made else "This is the studio's first free choice."
        wishes = [r for r in requests if r.dedupe_key.startswith(f"{FREE_CHOICE_WISH}:")]
        if wishes:
            context += (
                "\n\nWhat the studio asked the owner for, and the answers. A yes means the owner arranges it; use it only "
                "once it is in the list of what you can make by yourselves:\n" + fence_untrusted("requests", "\n".join(
                    f"- {r.title}: " + ("no answer yet" if r.status == HumanRequestStatus.OPEN
                                        else "no" if r.status == HumanRequestStatus.DECLINED or owner_rejections([r])
                                        else "yes") + f". {r.human_reply[:300]}" for r in wishes[-12:])))
        try:
            for participant, spark in zip(self.debaters, random.sample(FREE_CHOICE_SPARKS, len(self.debaters))):
                msg = participant.pitch(context, spark)
                sprint.messages.append(msg)
                self._emit_event(sprint, actor_role=msg.role.value, kind="debate_turn", bubble_type="speech",
                                 mood="excited", title=f"Free choice: {msg.speaker_label}", text=msg.summary,
                                 detail=msg.proposal_or_critique, metadata={"round": 1, "summary": msg.summary})
            context += "\n\nThe pitches:\n" + fence_untrusted("pitches", "\n\n".join(
                f"{m.speaker_label}: {m.summary}\n{m.proposal_or_critique}\nPrice and needs: {m.recommended_action}"
                for m in sprint.messages))
            for _ in range(2):
                pick = self.ceo.choose_freely(context)
                asks = pick.action == "request_human_help"
                capabilities = concrete_capabilities(pick.product_capabilities)
                promise = undeliverable_capability(VentureType.DIGITAL_PRODUCT, capabilities)
                problem = (
                    "it has no title or idea" if not pick.title.strip() or not pick.thesis.strip()
                    else "the owner rejected this idea" if owner_rejection(pick.title, requests)
                    else self._wish_problem(pick, wishes) if asks
                    else "product_capabilities names fewer than 2 things a visitor can do" if len(capabilities) < 2
                    else f"files in a browser cannot do this: {promise}" if promise
                    else "it was made before" if find_duplicate_venture(pick.title, ventures) else "")
                if not problem and asks:
                    # the model's text is cut, so that Telegram's length limit never cuts off AVC's own lines after it
                    return BoardroomDecision(
                        action="request_human_help", title=pick.title.strip(), thesis=pick.thesis,
                        help_title=f"{pick.title.strip()[:80]}: {pick.help_title.strip()[:120]}",
                        help_why=f"{pick.thesis.strip()[:600]}\n\n{pick.help_why.strip()[:900]}".strip(),
                        help_instructions=(
                            f"{pick.help_instructions.strip()[:1200]}\n\n"
                            "The team wrote these steps and prices itself: check them before you pay or sign up.\n"
                            "Yes means you will arrange it. AVC cannot use a new account, store or tool until it is built "
                            "in: paste this message into Claude Code for that.\n"
                            "Never put a password or key in your note: it is saved in the public repository."),
                        rationale=f"The team's own free choice. {pick.rationale}".strip())
                if not problem:
                    # only the idea itself: a hire, a payment or another action in the answer goes nowhere
                    return BoardroomDecision(
                        action="launch_venture", venture_type=VentureType.DIGITAL_PRODUCT, title=pick.title.strip(),
                        thesis=pick.thesis, target_audience=pick.target_audience, product_capabilities=capabilities,
                        price_cents=pick.price_cents and min(max(pick.price_cents, 100), FREE_CHOICE_MAX_PRICE_CENTS),
                        rationale=f"The team's own free choice. {pick.rationale}".strip())
                context += f"\n\nYour last pick ({pick.title!r}) is not possible: {problem}. Pick again."
                logger.info("Free choice %r refused: %s", pick.title, problem)
        except (BudgetExceededError, SprintDeadlineExceeded, LocalLLMUnavailable):
            raise
        except Exception as exc:  # noqa: BLE001 - a failed pick must never cost the sprint
            logger.warning("Free choice failed (an ordinary sprint instead): %s", exc)
        return None

    @staticmethod
    def _wish_problem(pick: BoardroomDecision, wishes: List[HumanRequest]) -> str:
        """Why the agents may not ask the owner for this now ('' = they may): one open question and one a day."""
        if not pick.help_title.strip() or not pick.help_instructions.strip():
            return "help_title or help_instructions does not say what you need from the owner"
        if any(r.title.casefold().startswith(f"{pick.title.strip()[:80].casefold()}:") for r in wishes):
            return "you asked the owner about it before"
        if any(r.status == HumanRequestStatus.OPEN or utc_now() - r.created_at < timedelta(days=1) for r in wishes):
            return "you asked the owner for something else just now, so choose what you can make by yourselves"
        return ""

    def _tryout_request(self, venture: VentureRecord) -> Optional[HumanRequest]:
        """The question whether exactly this free-choice product may go online; None when it was never asked."""
        key = f"{FREE_CHOICE_REQUEST}:{venture.venture_id}:{product_fingerprint(venture, self.state_store.artifacts_dir)}"
        return next((r for r in reversed(self.state_store.load_human_requests()) if r.dedupe_key == key), None)

    def _ask_to_try(self, venture: VentureRecord) -> str:
        """Send the owner the finished free-choice product and ask before it goes online. '' = the owner said yes to
        exactly this product; any change to it is a new question."""
        req = self._tryout_request(venture)
        if req is not None and req.status == HumanRequestStatus.RESOLVED and not owner_rejections([req]):
            return ""
        venture.status, venture.updated_at = VentureStatus.AWAITING_HUMAN, utc_now()
        self.state_store.upsert_venture(venture)
        if req is not None:
            return f"{venture.title} waits for the owner's answer ({req.request_id})."
        price = f"${venture.price_cents / 100:.2f}" if venture.price_cents else "free"
        sent = self.telegram.send_page(
            f"{venture.slug or venture.venture_id}.html",
            single_file_page(self.state_store.venture_artifact_dir(venture.venture_id)),
            f"Try it: {venture.title} ({price}). Open this file in a browser, best on a computer.")
        if not self.settings.dry_run and not sent:  # never a question about something the owner has not seen
            venture.metadata["tryout_unsent_at"] = utc_now().isoformat()
            self.state_store.upsert_venture(venture)
            return f"{venture.title} is finished, but I could not send it to you; I try again tomorrow."
        venture.metadata.pop("tryout_unsent_at", None)
        self.state_store.upsert_venture(venture)
        req, _ = self.state_store.create_or_get_open_request(
            dedupe_key=f"{FREE_CHOICE_REQUEST}:{venture.venture_id}:"
                       f"{product_fingerprint(venture, self.state_store.artifacts_dir)}",
            category=HumanRequestCategory.APPROVAL,
            title=f"Put this online? ({venture.title})",
            why_needed=(f"The team made this on its own idea, so there is no proof that people want it. {venture.thesis[:600]}"
                        f"{self._for_whom(venture.metadata)}\n\nWhat you can do in it:\n"
                        + "\n".join(f"- {c}" for c in venture.metadata["demand_evidence"]["product_fit"]["capabilities"])),
            instructions=("Open the file I just sent and try it. Yes puts it online for free." if not venture.price_cents else
                          f"Open the file I just sent and try it. Yes puts it online, sells it for {price} in your shop "
                          "and posts about it.") + " No drops it for good, and your note helps the team choose the next one.",
            venture_id=venture.venture_id,
        )
        self.telegram.send_human_request_alert(req, secrets_url=self._secrets_url())
        return f"{venture.title} is finished and passed QA. I sent it to you to try ({req.request_id})."

    def _drop(self, venture: VentureRecord, reason: str) -> None:
        venture.status, venture.qa_feedback, venture.updated_at = VentureStatus.KILLED, reason, utc_now()
        self.state_store.upsert_venture(venture)
        self.playbook.record_kill(venture, reason)

    def _drop_declined_products(self) -> None:
        for venture in self.state_store.load_ventures():
            if is_free_choice(venture.metadata) and venture.status == VentureStatus.AWAITING_HUMAN:
                req = self._tryout_request(venture)
                if req is not None and (req.status == HumanRequestStatus.DECLINED or owner_rejections([req])):
                    self._drop(venture, f"The owner tried it and said no: {req.human_reply}")

    def _reopen_rejected_products(self) -> None:
        """A product that failed QA gets one more try before any new idea starts: it goes back into the build line,
        whose checks hand the repair step the concrete failures. All 13 products rejected before 2026-12 were dropped,
        some over a fault in the test environment."""
        requests = self.state_store.load_human_requests()
        for venture in self.state_store.load_ventures():
            if (venture.status == VentureStatus.QA_REVIEW and venture.phase == VenturePhase.LAUNCH_PAGE
                    and venture.venture_type in (VentureType.DIGITAL_PRODUCT, VentureType.WILDCARD_EXPERIMENT)):
                venture.status = VentureStatus.BUILDING  # the last sprint stopped during its QA: no finder looks there
                self.state_store.upsert_venture(venture)
                continue
            if (venture.status != VentureStatus.QA_REJECTED or venture.metadata.get("qa_second_try_at")
                    or venture.metadata.get("spec_blocked_paused") or not self._has_built_artifacts(venture)
                    or self._approval_gap(venture) or owner_rejection(venture.title, requests)):
                continue
            venture.metadata["qa_second_try_at"] = utc_now().isoformat()
            venture.status, venture.updated_at = VentureStatus.BUILDING, utc_now()
            self.state_store.upsert_venture(venture)
            logger.info("Second try for %s after: %s", venture.venture_id, venture.qa_feedback[:300])

    def _find_ready_human_venture(self) -> Optional[VentureRecord]:
        for v in self.state_store.load_ventures():
            # A spec-blocked pause is not "ready after owner input": skip it
            # (it must not starve the sprint) unless the spec changed and the
            # gate passes, which un-pauses it to BUILDING for the finder below.
            if v.metadata.get("spec_blocked_paused") and not self._spec_block_cleared(v):
                continue
            if v.metadata.get("publish_blocked_paused") and not self._publish_block_cleared(v):
                continue
            # A prediction-parked venture is also AWAITING_HUMAN but is not
            # "ready after owner input": park/skip it (owner request filed)
            # unless the prediction was restored, which un-parks it here.
            if (v.metadata.get("prediction_blocked_paused")
                    or v.status == VentureStatus.AWAITING_HUMAN) \
                    and self._prediction_gap(v):
                continue
            if is_free_choice(v.metadata) and (req := self._tryout_request(v)) and req.status == HumanRequestStatus.OPEN:
                continue  # the owner is still trying it
            if (unsent := v.metadata.get("tryout_unsent_at")) and utc_now() - datetime.fromisoformat(unsent) < timedelta(days=1):
                continue  # Telegram did not take the file: once a day is enough, the other sprints go on
            if v.status == VentureStatus.AWAITING_HUMAN and not self._approval_gap(v) and not self._qa_approval_gap(v):
                if (self.settings.dry_run or is_free_tool(v.metadata)  # needs no payment key
                        or not self._missing_publish_secrets(v.venture_type)):
                    return v
        return None

    def _find_resumable_single_shot_venture(self) -> Optional[VentureRecord]:
        """Micro-SaaS/ecosystem/short-video ventures stranded in
        BUILDING/QA_REVIEW (no multi-sprint finder selects them): resume via
        validate -> QA -> publish, rebuilding only if no real built artifact
        exists (a spec.json-only dir is not built; see _has_built_artifacts).
        _spec_block_cleared runs BEFORE the status filter: a spec-blocked
        pause parks the venture in AWAITING_HUMAN, so filtering on status
        first would never un-pause it once the spec is fixed."""
        for v in self.state_store.load_ventures():
            if v.venture_type in (VentureType.DIGITAL_PRODUCT, VentureType.WILDCARD_EXPERIMENT):
                continue
            if v.metadata.get("spec_blocked_paused") and not self._spec_block_cleared(v):
                continue
            if v.metadata.get("publish_blocked_paused") and not self._publish_block_cleared(v):
                continue
            # Prediction-missing candidates park + skip instead of being
            # resumed every sprint; restored predictions un-park to
            # BUILDING/QA_REVIEW and are selectable in this same pass.
            if (v.metadata.get("prediction_blocked_paused")
                    or v.status in (VentureStatus.BUILDING, VentureStatus.QA_REVIEW)) \
                    and self._prediction_gap(v):
                continue
            if v.status not in (VentureStatus.BUILDING, VentureStatus.QA_REVIEW):
                continue  # incl. un-pause restoring e.g. awaiting_gpu; its finder owns it
            if not self._approval_gap(v):
                return v
        return None

    @staticmethod
    def _has_built_artifacts(venture: VentureRecord) -> bool:
        """True only when a real built product exists on disk.

        Directory existence is not enough: prepare_gated_spec creates the
        artifact dir and writes spec.json before any code generation, so a
        crash/block there leaves a spec-only dir that must trigger build(),
        not a validate/QA resume of nothing. Spec/marketing/docs files and
        previews never count; a non-empty bundle or any other non-empty
        product file (index.html, app.py, manifest.json, script.json, ...)
        does."""
        if venture.bundle_path:
            bundle = Path(venture.bundle_path)
            if bundle.is_file() and bundle.stat().st_size > 0:
                return True
        if not venture.artifact_dir:
            return False
        root = Path(venture.artifact_dir)
        if not root.is_dir():
            return False
        non_product = {"spec.json", "growth_kit.json", "readme.md", "guide.md"}
        for item in root.rglob("*"):
            if not item.is_file():
                continue
            rel = item.relative_to(root).as_posix()
            if rel.startswith(f"{PREVIEW_DIR_NAME}/"):
                continue
            if item.name.lower() in non_product:
                continue
            if item.stat().st_size > 0:
                return True
        return False

    @staticmethod
    def _call_plugin_build(plugin: VenturePlugin, venture: VentureRecord,
                           playbook_text: str) -> VentureRecord:
        """plugin.build with playbook_text only when the plugin accepts it
        (ShortVideoPlugin.build(venture) has no such parameter, unlike the
        other single-shot plugins)."""
        params = inspect.signature(plugin.build).parameters
        if "playbook_text" in params or any(
                p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()):
            return plugin.build(venture, playbook_text=playbook_text)
        return plugin.build(venture)

    def _resume_single_shot_venture(self, plugin: VenturePlugin,
                                    venture: VentureRecord,
                                    sprint: SprintMeeting,
                                    playbook_text: str) -> str:
        """Resume one resumable venture: build first when no real built
        artifact exists, then validate -> QA -> publish. A SpecGateBlocked
        build pauses the venture immediately (same as the launch path)
        instead of orphaning it for reselection every sprint."""
        if gap := self._prediction_gap(venture):
            return (f"Refused to resume {venture.title}: {gap} "
                    "(parked awaiting owner fix).")
        if not self._has_built_artifacts(venture):
            try:
                venture = self._call_plugin_build(plugin, venture, playbook_text)
            except SpecGateBlocked as exc:
                venture.qa_feedback = str(exc)
                self._mark_spec_blocked(venture, exc.gaps, immediate=True)
                self.state_store.upsert_venture(venture)
                return (f"Spec gate blocked resumed build of {venture.title}: "
                        f"{'; '.join(exc.gaps)}")
            self.state_store.upsert_venture(venture)
        if venture.status == VentureStatus.AWAITING_GPU:
            return f"Resumed {venture.title}: waiting on GPU render."
        passed, venture, qa_result = self._validate_and_qa_with_repairs(
            plugin, venture, sprint, run_qa_critic=True)
        if passed and qa_result is not None and self._qa_passes(qa_result, venture):
            return self._publish_or_request_secrets(plugin, venture, sprint=sprint)
        if passed:
            return f"Refused to publish {venture.title}: no fresh QA approval."
        return f"QA rejected resumed {venture.title}: {venture.qa_feedback}"

    def _find_in_progress_venture(self) -> Optional[VentureRecord]:
        for v in self.state_store.load_ventures():
            if v.venture_type not in (VentureType.DIGITAL_PRODUCT, VentureType.WILDCARD_EXPERIMENT):
                continue
            # Spec-blocked ventures are parked AWAITING_HUMAN; only a changed,
            # gate-passing spec un-pauses one back to BUILDING (see
            # _spec_block_cleared; a SPEC-phase block resumes at BUILD_CORE).
            # Unchanged = never reselected.
            if v.metadata.get("spec_blocked_paused") and not self._spec_block_cleared(v):
                continue
            if v.metadata.get("publish_blocked_paused") and not self._publish_block_cleared(v):
                continue
            # Parked check BEFORE the phase filter (a park can strand the
            # venture in SPEC); candidate check after it parks + skips a
            # prediction-missing BUILDING venture instead of starving every
            # sprint on a refused advance. Restored = un-parked + selectable.
            if v.metadata.get("prediction_blocked_paused") and self._prediction_gap(v):
                continue
            if v.phase not in (
                VenturePhase.SPEC,  # the provider failed during the launch
                VenturePhase.BUILD_CORE,
                VenturePhase.BUILD_POLISH,
                VenturePhase.LAUNCH_PAGE,
            ):
                continue
            if v.status == VentureStatus.BUILDING and self._prediction_gap(v):
                continue
            if v.status == VentureStatus.BUILDING and not self._approval_gap(v):
                return v
        return None

    def _allocation_policy(self) -> AllocationPolicy:
        return AllocationPolicy.from_settings(self.settings)

    def _calibration_report(self) -> Dict[str, Any]:
        predictions, _errors = PredictionStore(
            self.state_store.state_dir).load_all_with_errors()
        outcomes = ActualOutcomeStore(self.state_store.state_dir).load_all()
        return calibration_report(
            predictions, outcomes,
            min_samples=int(getattr(self.settings, "calibration_min_samples", 5)))

    def _learning_context(self) -> str:
        """Batch 7: decay/derive playbook lessons from real outcomes and
        return the calibration signal for CEO/research ranking. Deterministic
        AVC text (counts/status only); a failure here never blocks a sprint."""
        try:
            predictions, integrity_errors = PredictionStore(
                self.state_store.state_dir).load_all_with_errors()
            outcomes = ActualOutcomeStore(self.state_store.state_dir).load_all()
            report = calibration_report(
                predictions, outcomes,
                min_samples=int(getattr(self.settings, "calibration_min_samples", 5)))
            # Derive BEFORE decay: a lesson first derived from an old outcome
            # carries that outcome's observed_at as last_supported_at, so the
            # decay pass right after marks it stale in the same sprint.
            # (Decay-first + a now-stamp on re-derive meant lessons derived
            # from old outcomes stayed active forever.)
            self.playbook.derive_lessons_from_outcomes(predictions, outcomes, report)
            self.playbook.apply_lesson_decay(
                stale_days=int(getattr(self.settings,
                                       "playbook_lesson_stale_days", 90)))
            text = calibration_context_text(report)
            # Integrity failures are surfaced, never silently dropped: a
            # tampered/unreadable prediction excluded from learning must be
            # visible in the same context that reports calibration.
            if integrity_errors:
                logger.warning("Prediction store integrity errors: %s",
                               "; ".join(integrity_errors))
                text += ("\n- prediction store integrity errors "
                         f"({len(integrity_errors)} record(s) excluded): "
                         + "; ".join(integrity_errors[:3]))
            # Calibrated stats (only where the sample earned a mean) ride
            # along; small samples stay ranges-only in the base text.
            overall = (report.get("overall") or {}).get("metrics") or {}
            for metric in ("conversion_rate", "revenue_cents", "traffic"):
                summary = overall.get(metric) or {}
                if summary.get("status") == "ok":
                    text += (f"\n- {metric} calibrated: n={summary.get('n')} "
                             f"mean_predicted={summary.get('mean_predicted')} "
                             f"mean_actual={summary.get('mean_actual')} "
                             f"actual_to_predicted_ratio="
                             f"{summary.get('actual_to_predicted_ratio')}")
            return text
        except Exception as exc:  # noqa: BLE001
            logger.warning("Outcome learning context failed (continuing): %s", exc)
            return ""

    @staticmethod
    def _fit_ceo_decision_context(sections, debate_turns, closing, budget_tokens):
        """Final CEO fit: structured sections + every debate turn preserved.

        The original sections are re-fitted as sections (never one blob, so
        required/structured facts cannot be prefix-truncated away) and the
        debate transcript rides as its own required section. The raw market
        signals stay out: the brief digests them and the debaters read them,
        and their 35,000 characters pushed most of the debate past the
        provider's limit. When the turns do not fit, the longest are
        shortened; optional sections share what is left.
        """
        fitted_sections = [
            ContextSection(sec.name, sec.text, priority=sec.priority,
                           required=sec.required or sec.name == "structured_portfolio")
            for sec in sections if sec.name != "market_signals"
        ]
        if debate_turns:
            left = 4 * budget_tokens - len(closing) - 620 - sum(  # 620: the fence around the transcript
                len(s.text) + 2 for s in fitted_sections if s.required)
            room = max(left * 2 // 3, left - sum(len(s.text) + 2 for s in fitted_sections if not s.required))
            cap = max(len(turn) for turn in debate_turns)
            while cap > 200 and sum(min(len(turn), cap) + 1 for turn in debate_turns) > room:
                cap = cap * 9 // 10
            fitted_sections.append(ContextSection(
                "debate_transcript", "Boardroom debate transcript:\n" + fence_untrusted(
                    "debate turns (model-written)", "\n".join(
                        turn if len(turn) <= cap else turn[:cap - 2].rstrip() + " …" for turn in debate_turns)),
                priority=100, required=True))
        if closing.strip():
            fitted_sections.append(ContextSection(
                "closing_notes", closing, priority=100, required=True))
        return fit_sections(fitted_sections, agent="ceo",
                            budget_tokens=budget_tokens)

    def _structured_portfolio_context(self, ventures) -> str:
        """Batch 8: compact structured state for CEO/debate — relevant
        summaries only (commercial evidence, probe, QA blockers, channel,
        revenue), unknowns explicit, no raw state dump. Deterministic AVC
        text from stored records; model-written titles stay fenced by caller
        via portfolio_summary, this carries ids/status/counts only.

        Reads the REAL stored schemas: commercial level at
        opportunity.evidence["commercial"]["highest_level"], probe state at
        evidence["probe_summary"] (probe_lifecycle.probe_summary), blockers
        from venture.qa_feedback / metadata qa_approval.blocking_issues /
        publish|spec|prediction_blocked_paused+reason, and channel_strategy
        as the LIST strategy_to_metadata() writes."""
        try:
            opportunities = self.state_store.load_opportunities()
        except Exception:  # noqa: BLE001
            opportunities = []
        probing = [o for o in opportunities if getattr(o, "status", "") == "probing"]
        commercial, probes = [], []
        for o in opportunities[-10:]:
            evidence = getattr(o, "evidence", None)
            evidence = evidence if isinstance(evidence, dict) else {}
            commercial_rec = evidence.get("commercial")
            level = (commercial_rec.get("highest_level")
                     if isinstance(commercial_rec, dict) else None)
            if level:
                commercial.append(f"{o.opportunity_id}:{level}")
            summary = evidence.get("probe_summary")
            if isinstance(summary, dict) and summary.get("state"):
                probes.append(
                    f"{o.opportunity_id}:{summary['state']}"
                    f" validated={summary.get('validated')}"
                    f" visits={summary.get('visits') if summary.get('visits') is not None else 'unknown'}"
                    f" qualified_signups={summary.get('qualified_signups')}"
                    f" commitments={summary.get('purchase_commitments')}"
                    f" deployment_verified={summary.get('deployment_verified')}")
        qa_blocked, channels, revenue = [], [], 0
        for v in ventures:
            meta = getattr(v, "metadata", None) or {}
            reasons = []
            approval = meta.get("qa_approval")
            if isinstance(approval, dict):
                for key in ("blocking_issues", "policy_violations"):
                    issues = approval.get(key)
                    if isinstance(issues, list) and issues:
                        reasons.append(f"{key}={len(issues)}")
            for kind in ("publish", "spec", "prediction"):
                if meta.get(f"{kind}_blocked_paused"):
                    reason = str(meta.get(f"{kind}_blocked_reason") or "").strip()
                    reasons.append(f"{kind}_blocked" + (f"({reason[:80]})" if reason else ""))
            if reasons:
                qa_blocked.append(f"{v.venture_id}:" + ",".join(reasons))
            elif str(getattr(v, "qa_feedback", "") or "").strip() and \
                    getattr(v, "status", None) not in (
                        VentureStatus.PUBLISHED, VentureStatus.KILLED):
                qa_blocked.append(f"{v.venture_id}:qa_feedback")
            strategy = meta.get("channel_strategy")
            if isinstance(strategy, list):  # strategy_to_metadata() writes a list
                for entry in strategy[:3]:
                    if isinstance(entry, dict) and entry.get("channel"):
                        channels.append(
                            f"{v.venture_id}/{entry['channel']}:"
                            f"{entry.get('status') or 'unknown'}"
                            f"/{entry.get('performance_status') or 'unverified'}")
            revenue += int(getattr(v, "revenue_cents", 0) or 0)
        return structured_summary("Structured portfolio state (AVC records):", {
            "ventures_total": len(ventures),
            "opportunities_total": len(opportunities),
            "probing_opportunities": [o.opportunity_id for o in probing] or None,
            "commercial_levels_recent": commercial or None,
            "probe_results": probes or None,
            "qa_or_publish_blocked": qa_blocked or None,
            "channel_strategy_recent": channels[:6] or None,
            "revenue_cents_total": revenue,
            "watcher_reports": None,
        })


    def _prediction_gap(self, venture: VentureRecord) -> str:
        """Batch 7: a venture created under the prediction requirement whose
        stored prediction is missing/unreadable may not build, resume or
        publish (fail closed). The gap is real parking, not just a refusal
        string: the venture is parked AWAITING_HUMAN (prediction_blocked_
        paused, excluded from every finder so it cannot starve the sprint)
        with a deduped owner request. Finders call this before their status
        filter, so restoring the prediction record un-parks the venture back
        to its pre-park status in the same finder pass. Legacy ventures
        (created before Batch 7, no prediction_required flag) are labelled
        legacy_no_prediction and proceed — never backfilled or backdated,
        and excluded from calibration — so they cannot starve."""
        flag = venture.metadata.get("prediction_required")
        if flag is None or flag is False:
            # Only an explicit bool False / absent flag is legacy; a corrupted
            # non-bool value (0, "false", ...) fails closed as required.
            if venture.metadata.get("prediction_blocked_paused"):
                self._unpark_prediction(venture, status="legacy_no_prediction")
            elif venture.metadata.get("prediction_status") != "recorded":
                venture.metadata.setdefault(
                    "prediction_status", "legacy_no_prediction")
            return ""
        try:
            stored = PredictionStore(
                self.state_store.state_dir).for_venture(venture.venture_id)
        except Exception as exc:  # noqa: BLE001 - integrity failure = fail closed
            gap = f"stored prediction unreadable ({exc}); refusing to build"
            self._park_prediction_missing(venture, gap)
            return gap
        if stored is None:
            gap = ("no stored pre-build prediction for this venture; parked "
                   "until the prediction record is restored (predictions are "
                   "never reconstructed after the fact)")
            self._park_prediction_missing(venture, gap)
            return gap
        if venture.metadata.get("prediction_blocked_paused"):
            self._unpark_prediction(venture, status="recorded")
        return ""

    def _park_prediction_missing(self, venture: VentureRecord, gap: str) -> None:
        """Park a prediction-missing venture AWAITING_HUMAN + owner request.

        Idempotent while parked (pre-park status is preserved, no repeat
        alert; an owner decline leaves it parked without re-asking), and
        self-healing if a crash left it parked with no request on file.
        Terminal ventures are refused by the caller but never un-published/
        un-killed into the park."""
        if venture.status in (VentureStatus.PUBLISHED, VentureStatus.KILLED):
            return
        already_parked = bool(venture.metadata.get("prediction_blocked_paused"))
        if not already_parked:
            venture.metadata["prediction_blocked_prev_status"] = venture.status.value
            venture.qa_feedback = f"Prediction missing: {gap}"
        venture.status = VentureStatus.AWAITING_HUMAN
        venture.metadata["prediction_blocked_paused"] = True
        venture.metadata["prediction_blocked_reason"] = gap
        venture.metadata["prediction_status"] = "missing_parked"
        venture.updated_at = utc_now()
        self.state_store.upsert_venture(venture)
        dedupe_key = f"prediction_blocked:{venture.venture_id}"
        if already_parked and any(
                r.dedupe_key == dedupe_key
                for r in self.state_store.load_human_requests()):
            return  # owner already asked (open, resolved or declined)
        req, created = self.state_store.create_or_get_open_request(
            dedupe_key=dedupe_key,
            category=HumanRequestCategory.OTHER,
            title=f"Prediction missing: {venture.title} (parked)",
            why_needed=("The venture is parked (awaiting_human, excluded from "
                        "sprint selection) because its stored pre-build "
                        f"prediction is missing/unreadable: {gap}"[:700]),
            instructions=("Restore the original prediction record "
                          "(state/predictions.json) for this venture, then "
                          "resolve this request. AVC un-parks automatically "
                          "once a valid stored prediction is present; "
                          "resolving without restoring it leaves it parked, "
                          "and predictions are never reconstructed after "
                          "the fact. Decline to leave it parked."),
            venture_id=venture.venture_id,
            metadata={"prediction_blocked_reason": gap},
        )
        if created:
            self.telegram.send_human_request_alert(req, secrets_url=self._secrets_url())

    def _unpark_prediction(self, venture: VentureRecord, *, status: str) -> None:
        """Un-park once the prediction is restored (or the owner policy no
        longer requires one): restore the pre-park status so a finder can
        select the venture again, and auto-resolve the owner request."""
        reason = venture.metadata.pop("prediction_blocked_reason", "")
        venture.metadata.pop("prediction_blocked_paused", None)
        prev = venture.metadata.pop("prediction_blocked_prev_status", None)
        venture.metadata["prediction_status"] = status
        if venture.status == VentureStatus.AWAITING_HUMAN:
            try:
                restored = VentureStatus(prev) if prev else None
            except ValueError:
                restored = None
            if restored is None or restored in (
                    VentureStatus.PUBLISHED, VentureStatus.KILLED):
                restored = (VentureStatus.BUILDING
                            if venture.venture_type in (
                                VentureType.DIGITAL_PRODUCT,
                                VentureType.WILDCARD_EXPERIMENT)
                            else VentureStatus.QA_REVIEW)
            venture.status = restored
            if (venture.phase == VenturePhase.SPEC
                    and venture.status == VentureStatus.BUILDING
                    and venture.venture_type in (
                        VentureType.DIGITAL_PRODUCT,
                        VentureType.WILDCARD_EXPERIMENT)):
                venture.phase = VenturePhase.BUILD_CORE
        venture.qa_feedback = f"Prediction restored; un-parked (was: {reason})"
        venture.updated_at = utc_now()
        self.state_store.upsert_venture(venture)
        dedupe_key = f"prediction_blocked:{venture.venture_id}"
        requests = self.state_store.load_human_requests()
        changed = False
        for req in requests:
            if req.dedupe_key == dedupe_key and req.status == HumanRequestStatus.OPEN:
                req.status = HumanRequestStatus.RESOLVED
                req.human_reply = "Stored prediction restored; venture un-parked."
                req.resolved_at = utc_now()
                changed = True
        if changed:
            self.state_store.save_human_requests(requests)
        logger.info("Prediction-parked venture %s un-parked: prediction present",
                    venture.venture_id)

    def _park_without_vault(self, title: str, vtype: VentureType, thesis: str, evidence: Dict[str, Any],
                            sprint: Optional[SprintMeeting]) -> str:
        """A paid product's files would be stored in the public repo, where anyone can download them."""
        reason = f"{_NO_VAULT}: the secret AVC_ARTIFACT_KEY is not set"
        opp = self._queue_opportunity(title, vtype, thesis, reason, evidence, sprint)
        req, created = self.state_store.create_or_get_open_request(
            dedupe_key="missing_secrets:artifact_vault", category=HumanRequestCategory.API_KEY,
            title="Add AVC_ARTIFACT_KEY so paid products stay private",
            why_needed=(f"{title} is ready to be built and sold, but this repo is public: without the key anyone could "
                        "download the paid files."),
            instructions=("Add a random text of 32 characters or more as the GitHub Repository Secret AVC_ARTIFACT_KEY, "
                          "keep a copy in your password manager, then approve this request."),
            required_secrets=["AVC_ARTIFACT_KEY"])
        if created:
            self.telegram.send_human_request_alert(req, secrets_url=self._secrets_url())
        return f"Parked launch of '{title}': {reason}. Queued as {opp.opportunity_id}."

    def _auto_resolve_secret_request(self, venture_type: VentureType) -> None:
        dedupe_key = f"missing_secrets:{venture_type.value}"
        requests = self.state_store.load_human_requests()
        changed = False
        for req in requests:
            if req.dedupe_key == dedupe_key and req.status == HumanRequestStatus.OPEN:
                req.status = HumanRequestStatus.RESOLVED
                req.human_reply = "Secrets detected in environment."
                req.resolved_at = utc_now()
                changed = True
        if changed:
            self.state_store.save_human_requests(requests)

    @staticmethod
    def _cited_capability_numbers(venture: VentureRecord) -> List[int]:
        fit = (venture.metadata.get("demand_evidence") or {}).get("product_fit") or {}
        verdicts = fit.get("verdicts") if isinstance(fit, dict) else None
        if not isinstance(verdicts, list):
            return []
        nums: set[int] = set()
        for v in verdicts:
            if not isinstance(v, dict):
                continue
            for c in v.get("citations") or []:
                if isinstance(c, dict) and type(c.get("number")) is int and c["number"] >= 1:
                    nums.add(c["number"])
        return sorted(nums)

    def _qa_passes(self, qa: QAReviewResult, venture: Optional[VentureRecord] = None) -> bool:
        if not (
            qa.approved
            and qa.score >= self.settings.qa_min_score
            and not qa.policy_violations
            and not qa.blocking_issues
        ):
            return False
        if venture is not None:
            # Batch 4: LLM approval never overrides executed acceptance tests
            # or an incomplete source inspection.
            if getattr(self.settings, "qa_acceptance_required", True):
                acc = venture.metadata.get("acceptance_qa")
                if not isinstance(acc, dict) or acc.get("passed") is not True:
                    return False
            if venture.venture_type == VentureType.ECOSYSTEM_PACK:
                # Batch 5: structural + LLM approval never promote a pack;
                # target-environment verification (or recorded owner-policy
                # waiver) for the advertised ecosystem is mandatory.
                if ecosystem_promotion_gap(
                        venture.metadata,
                        acceptance_required=bool(
                            getattr(self.settings, "qa_acceptance_required", True))):
                    return False
            inspection = getattr(self, "_qa_inspection_by_venture", {}).get(venture.venture_id) \
                or venture.metadata.get("qa_inspection")
            if isinstance(inspection, dict) and inspection.get("complete") is False:
                return False
            cited = self._cited_capability_numbers(venture)
            if cited:
                by_num = {c.number: c for c in qa.capability_checks}
                for num in cited:
                    chk = by_num.get(num)
                    if chk is None or not chk.implemented or not chk.evidence.strip():
                        return False
        return True

    def _export_dashboard(self) -> None:
        self.state_store.export_dashboard(
            dry_run=self.settings.dry_run,
            treasury_summary=self.treasury.summary(),
            github_repo_slug=self.settings.github_repo_slug,
            probe_thresholds=self._probe_thresholds(),
        )

    @staticmethod
    def _hydrate_venture_spec(venture: VentureRecord) -> None:
        """Load venture.spec from artifact spec.json when not in memory.

        Acceptance QA and the QA payload read venture.spec; a venture
        resumed from disk may carry the spec only as spec.json, which
        previously made QA run spec-blind (no capability tests)."""
        if venture is not None and not venture.spec:
            artifact_dir = Path(venture.artifact_dir) if venture.artifact_dir else None
            persisted = load_persisted_spec(venture, artifact_dir)
            if persisted is not None:
                venture.spec = persisted.model_dump(mode="json")

    def _build_qa_payload(self, venture: VentureRecord) -> str:
        """Batch 4: complete QA input — full spec, acceptance/static/browser
        results, complete relevant source files (segmented when large), and
        an explicit not-inspected manifest. Truncation is never silent:
        anything not fully included is listed and marks inspection
        incomplete, which deterministically blocks QA approval."""
        self._hydrate_venture_spec(venture)
        artifact_files: List[dict] = []
        file_segments: Dict[str, List[dict]] = {}
        not_inspected: List[dict] = []
        total_chars = 0
        is_small_local = self.settings.llm_backend == "local" and self.settings.local_llm_context_tokens <= 65536
        max_total = 60000 if is_small_local else 160000
        segment_chars = 8000 if is_small_local else 16000
        text_suffixes = {".html", ".js", ".mjs", ".ts", ".css", ".md", ".json",
                         ".py", ".toml", ".yaml", ".yml", ".srt", ".vtt", ".txt"}
        entry_names = {"index.html", "app.js", "main.js", "worker.js", "app.py",
                       "cli.py", "server.py", "manifest.json", "popup.html"}

        candidates: List[Path] = []
        if venture.artifact_dir and Path(venture.artifact_dir).exists():
            root = Path(venture.artifact_dir)
            for item in sorted(root.rglob("*")):
                if not item.is_file() or item.name == "bundle.zip":
                    continue
                rel = item.relative_to(root).as_posix()
                if rel.startswith(".avc_previews/"):
                    continue
                artifact_files.append({"path": rel, "bytes": item.stat().st_size})
                candidates.append(item)
            # Entry files first so budget starvation hits docs, not code.
            candidates.sort(key=lambda q: (q.name not in entry_names,
                                           q.suffix.lower() not in text_suffixes,
                                           q.relative_to(root).as_posix()))
            for item in candidates:
                rel = item.relative_to(root).as_posix()
                if item.suffix.lower() not in text_suffixes and item.name != "Dockerfile":
                    not_inspected.append({"path": rel, "reason": "binary/non-text artifact"})
                    continue
                if item.name in ("growth_kit.json",):
                    not_inspected.append({"path": rel, "reason": "marketing metadata, not product source"})
                    continue
                content = item.read_text(encoding="utf-8", errors="ignore")
                if total_chars + len(content) > max_total:
                    not_inspected.append({
                        "path": rel, "reason": "exceeds QA payload budget",
                        "bytes": len(content), "budget_remaining": max(0, max_total - total_chars),
                    })
                    continue
                segments = []
                for offset in range(0, max(len(content), 1), segment_chars):
                    segments.append({"offset": offset,
                                     "text": content[offset:offset + segment_chars]})
                file_segments[rel] = segments
                total_chars += len(content)
        # spec.json duplicates venture.spec (included complete below).
        # Dockerfile has no text suffix but is product source: dropping it
        # for budget must mark inspection incomplete like any source file.
        inspection_complete = not any(
            (Path(n["path"]).suffix.lower() in text_suffixes
             or Path(n["path"]).name == "Dockerfile")
            and "budget" in n["reason"] for n in not_inspected)
        if not hasattr(self, "_qa_inspection_by_venture"):
            self._qa_inspection_by_venture = {}
        self._qa_inspection_by_venture[venture.venture_id] = {
            "complete": inspection_complete,
            "not_inspected": not_inspected,
            "files_included": sorted(file_segments),
            "total_source_chars": total_chars,
        }
        return json.dumps(
            {
                "venture_id": venture.venture_id,
                "title": venture.title,
                "type": venture.venture_type.value,
                "phase": venture.phase.value,
                "thesis": venture.thesis,
                "price_cents": venture.price_cents,
                "bundle_path": venture.bundle_path,
                "artifact_files": artifact_files,
                # Complete relevant source, segmented with offsets. No
                # file_previews copy: joining the segments back into a
                # second full copy doubled the payload past the budget
                # total_chars accounted for.
                "source_files": file_segments,
                "not_inspected": not_inspected,
                "inspection_complete": inspection_complete,
                # Complete ProductSpec, not a subset.
                "product_spec": venture.spec if isinstance(venture.spec, dict) and venture.spec else None,
                "acceptance_criteria": (
                    venture.spec.get("acceptance_criteria")
                    if isinstance(venture.spec, dict) else None),
                "capability_acceptance_tests": (
                    venture.spec.get("capability_acceptance_tests")
                    if isinstance(venture.spec, dict) else None),
                # Executed results the critic must not override.
                "acceptance_qa": venture.metadata.get("acceptance_qa"),
                "validation_summary": venture.metadata.get("validation_summary"),
                "validation_metrics": venture.metadata.get("validation_metrics"),
                "metadata": qa_prompt_metadata(venture.metadata),
            },
            indent=2,
        )

    def _try_repair(self, plugin: VenturePlugin, venture: VentureRecord, **feedback) -> Optional[VentureRecord]:
        """A failed repair must not crash the sprint; None means the venture is unchanged.
        Repair is code generation, so the Batch 3 spec gate applies here too."""
        gate = getattr(self, "_spec_gate_gap", None)
        if venture is not None and gate is not None and (gap := gate(venture)):
            logger.warning("Repair blocked by spec gate for %s: %s", venture.venture_id, gap)
            venture.qa_feedback = f"Spec gate blocked build: {gap}"
            return None
        # Plugins forward venture.spec to the repair model; hydrate from
        # spec.json or repair runs spec-blind.
        BoardroomOrchestrator._hydrate_venture_spec(venture)
        try:
            return plugin.repair(venture, **feedback)
        except (BudgetExceededError, SprintDeadlineExceeded):
            raise
        except Exception as exc:
            logger.warning("Repair failed for %s: %s", venture.venture_id, exc)
            return None

    def _visual_check(self, title: str, screenshots: List[Path]) -> str:
        """What a model that can see says about the page. The reviewer itself is picked for independence, and most of
        those models read text only."""
        unseen = "no model that can see looked at the page, so how it looks is unknown."
        if not getattr(self.llm, "can_see", False):
            return unseen
        try:
            with llm_visual_attachments(self.llm, screenshots):
                return self.qa_critic.look(title).model_dump_json()
        except (LocalLLMUnavailable, SprintDeadlineExceeded):
            raise
        except Exception as exc:  # noqa: BLE001 - the look is extra: every other check still decides
            logger.warning("Visual check of %s failed: %s", title, exc)
            return unseen

    def _try_provider_step(
        self, step: Callable[[], VentureRecord], venture: VentureRecord, label: str
    ) -> Optional[VentureRecord]:
        """Like _try_repair: a provider failure defers the venture instead of failing the sprint."""
        try:
            return step()
        except (BudgetExceededError, SprintDeadlineExceeded):
            raise
        except Exception as exc:  # noqa: BLE001
            logger.warning("%s failed for %s: %s: %s", label, venture.venture_id, type(exc).__name__, exc)
            return None

    def _judge_answer(self, task: str, passed: bool) -> None:
        """Routing learns which model does good work, not only which one answers."""
        if record := getattr(self.llm, "record_quality", None):
            record(task, passed)

    def _validate_and_qa_with_repairs(
        self,
        plugin: VenturePlugin,
        venture: VentureRecord,
        sprint: SprintMeeting,
        *,
        run_qa_critic: bool = True,
    ) -> Tuple[bool, VentureRecord, Optional[QAReviewResult]]:
        self._hydrate_venture_spec(venture)
        max_attempts = 1 + max(0, self.settings.max_repair_passes)
        last_qa: Optional[QAReviewResult] = None
        venture.metadata.pop("qa_approval", None)  # only this run's review can approve: an older one never counts

        for attempt in range(max_attempts):
            valid, errors = plugin.static_validate(venture)
            if valid:
                # Batch 4: execute capability acceptance tests against real
                # outputs. Failure feeds the same repair loop as static QA.
                if getattr(self.settings, "qa_acceptance_required", True):
                    acc = run_acceptance_tests(
                        Path(venture.artifact_dir or ""),
                        venture.spec if isinstance(venture.spec, dict) else {},
                        venture_type=venture.venture_type.value,
                        target_ecosystem=str(venture.metadata.get("target_ecosystem") or ""),
                        require_browser=bool(
                            self.settings.require_playwright_qa
                            or self.settings.sandbox_backend != "none"),
                        timeout=self.settings.qa_acceptance_timeout_seconds,
                    )
                    venture.metadata["acceptance_qa"] = acc
                    if venture.venture_type == VentureType.ECOSYSTEM_PACK:
                        venture.metadata["ecosystem_verification"] = \
                            acc.get("target_environment")
                    if not acc["passed"]:
                        valid = False
                        errors = list(acc["errors"])
                else:
                    venture.metadata["acceptance_qa"] = {
                        "passed": None, "mandatory": False,
                        "policy": [], "entries": [],
                        "errors": [], "disabled_by_owner_policy": True,
                    }
                    if venture.venture_type == VentureType.ECOSYSTEM_PACK:
                        # Explicit documented owner policy (config:
                        # AVC_QA_ACCEPTANCE_REQUIRED=false) waives env
                        # verification; recorded as a waiver, never as a pass.
                        venture.metadata["ecosystem_verification"] = \
                            ecosystem_environment_record(
                                venture.metadata.get("target_ecosystem"),
                                status="waived_owner_policy", owner_policy=True,
                                reason="owner policy AVC_QA_ACCEPTANCE_REQUIRED=false "
                                       "disables mandatory acceptance/target-"
                                       "environment verification")
            self._judge_answer("builder", valid)
            if not valid:
                self._emit_event(
                    sprint,
                    actor_role="QA_CRITIC",
                    kind="qa_veto",
                    bubble_type="speech",
                    room="qa_lab",
                    mood="veto",
                    title=f"Static Check Failed: {venture.title}",
                    text="; ".join(errors[:2]) or "Static validation failed.",
                    detail="\n".join(errors),
                    venture_id=venture.venture_id,
                    metadata={"errors": errors, "attempt": attempt + 1},
                )
                if attempt < self.settings.max_repair_passes:
                    sprint.repair_passes += 1
                    self._emit_event(
                        sprint,
                        actor_role="BUILDER",
                        kind="repair_pass",
                        bubble_type="thought",
                        room="builder_desk",
                        mood="alert",
                        title=f"Repair Pass #{sprint.repair_passes}: {venture.title}",
                        text=f"Fixing static validation issues: {'; '.join(errors[:2])}",
                        detail="\n".join(errors),
                        venture_id=venture.venture_id,
                    )
                    t_rep = time.perf_counter()
                    repaired = self._try_repair(
                        plugin,
                        venture,
                        static_errors=errors,
                        qa_feedback="Static validation failed.",
                        blocking_issues=errors,
                    )
                    if repaired is not None:
                        venture = repaired
                        self._emit_event(
                            sprint,
                            actor_role="BUILDER",
                            kind="build_step",
                            bubble_type="action",
                            room="builder_desk",
                            mood="neutral",
                            title=f"Applied Repair #{sprint.repair_passes}",
                            text=f"Updated files for {venture.title}, re-submitting to QA.",
                            duration_ms=int((time.perf_counter() - t_rep) * 1000),
                            venture_id=venture.venture_id,
                        )
                        self.state_store.upsert_venture(venture)
                        continue

                venture.status = VentureStatus.QA_REJECTED
                venture.qa_score = 0
                venture.qa_feedback = "; ".join(errors)
                venture.updated_at = utc_now()
                self.state_store.upsert_venture(venture)
                self.playbook.record_qa_rejection(venture, venture.qa_feedback)
                self.scaler.record_venture_outcome(venture.contributing_specialists, qa_rejected=True)
                return False, venture, None

            if not run_qa_critic:
                return True, venture, None

            qa_payload = self._build_qa_payload(venture)
            qa_spec_notes, qa_spec_names = self._run_stage_specialists(
                SpecialtyStage.QA,
                qa_payload[:2500],
                sprint=sprint,
            )
            if qa_spec_names:
                self._record_venture_contributors(venture, qa_spec_names)
                self.state_store.upsert_venture(venture)
                qa_payload = f"{qa_payload}\n\nSpecialist QA Notes:\n{qa_spec_notes}"

            self._emit_event(
                sprint,
                actor_role="QA_CRITIC",
                kind="qa_check",
                bubble_type="thought",
                room="qa_lab",
                mood="thinking",
                title=f"Auditing {venture.title}",
                text=f"Inspecting {venture.title} for completeness, polish, and policy compliance...",
                venture_id=venture.venture_id,
            )
            t_qa = time.perf_counter()
            screenshots: List[Path] = []
            if venture.artifact_dir:
                previews = Path(venture.artifact_dir) / PREVIEW_DIR_NAME
                for shot_name in ("preview_desktop.png", "preview_mobile.png"):
                    shot = previews / shot_name
                    if shot.is_file():
                        screenshots.append(shot)
            if screenshots:
                qa_payload += f"\n\nVisual check: {self._visual_check(venture.title, screenshots)}"
            qa_result = self.qa_critic.review(qa_payload)
            dt_qa = int((time.perf_counter() - t_qa) * 1000)
            last_qa = qa_result
            sprint.qa_result = qa_result
            venture.qa_score = qa_result.score
            venture.qa_feedback = qa_result.feedback

            if self._qa_passes(qa_result, venture):
                cited = self._cited_capability_numbers(venture)
                # binds the approval to the exact product reviewed; any later change voids it (_qa_approval_gap)
                venture.metadata["qa_approval"] = {
                    "product_sha256": product_fingerprint(venture, self.state_store.artifacts_dir),
                    "score": qa_result.score,
                    "approved_at": utc_now().isoformat(),
                    "capabilities_verified": cited,
                    "capabilities_status": "verified_in_built_product" if cited else "none_cited",
                    "acceptance_qa": venture.metadata.get("acceptance_qa"),
                    # Batch 5: approval records advertised vs tested env.
                    "ecosystem_verification": (
                        venture.metadata.get("ecosystem_verification")
                        if venture.venture_type == VentureType.ECOSYSTEM_PACK else None),
                    "policy_violations": list(qa_result.policy_violations),
                    "blocking_issues": list(qa_result.blocking_issues),
                    "qa_inspection": getattr(self, "_qa_inspection_by_venture", {}).get(venture.venture_id),
                    # Batch 5: what delivery/billing QA approved (micro-SaaS honesty).
                    "micro_saas_delivery": (
                        {key: venture.metadata.get(key) for key in
                         ("delivery_model", "delivery_label", "deployment_state",
                          "is_deployed", "billing_interval")}
                        if venture.venture_type == VentureType.MICRO_SAAS else None),
                }
                self._emit_event(
                    sprint,
                    actor_role="QA_CRITIC",
                    kind="qa_pass",
                    bubble_type="speech",
                    room="qa_lab",
                    mood="celebrating",
                    title=f"QA Approved ({qa_result.score}/100)",
                    text=qa_result.feedback or f"{venture.title} passed QA with {qa_result.score}/100!",
                    detail=qa_result.model_dump_json(indent=2),
                    duration_ms=dt_qa,
                    venture_id=venture.venture_id,
                    metadata={"score": qa_result.score},
                )
                return True, venture, qa_result

            if qa_result.approved and not qa_result.blocking_issues:
                cited = self._cited_capability_numbers(venture)
                by_num = {c.number: c for c in qa_result.capability_checks}
                missing_caps = [
                    n for n in cited
                    if n not in by_num or not by_num[n].implemented or not by_num[n].evidence.strip()
                ]
                if missing_caps:
                    qa_result.blocking_issues.append(
                        f"Missing verified implementation for cited promised capabilities: {missing_caps}"
                    )

            self._emit_event(
                sprint,
                actor_role="QA_CRITIC",
                kind="qa_veto",
                bubble_type="speech",
                room="qa_lab",
                mood="veto",
                title=f"QA Veto ({qa_result.score}/100)",
                text="; ".join(qa_result.blocking_issues[:2]) or qa_result.feedback or "Quality bar not met.",
                detail=qa_result.model_dump_json(indent=2),
                duration_ms=dt_qa,
                venture_id=venture.venture_id,
                metadata={"score": qa_result.score, "blocking_issues": qa_result.blocking_issues},
            )

            if attempt < self.settings.max_repair_passes:
                sprint.repair_passes += 1
                self._emit_event(
                    sprint,
                    actor_role="BUILDER",
                    kind="repair_pass",
                    bubble_type="thought",
                    room="builder_desk",
                    mood="alert",
                    title=f"Repair Pass #{sprint.repair_passes}: {venture.title}",
                    text=f"Addressing QA feedback: {qa_result.feedback[:180]}",
                    detail=json.dumps(qa_result.blocking_issues),
                    venture_id=venture.venture_id,
                )
                t_rep = time.perf_counter()
                repaired = self._try_repair(
                    plugin,
                    venture,
                    static_errors=[],
                    qa_feedback=qa_result.feedback,
                    blocking_issues=qa_result.blocking_issues,
                )
                if repaired is not None:
                    venture = repaired
                    self._emit_event(
                        sprint,
                        actor_role="BUILDER",
                        kind="build_step",
                        bubble_type="action",
                        room="builder_desk",
                        mood="neutral",
                        title=f"Applied Repair #{sprint.repair_passes}",
                        text=f"Repaired {venture.title} and re-queued for QA audit.",
                        duration_ms=int((time.perf_counter() - t_rep) * 1000),
                        venture_id=venture.venture_id,
                    )
                    self.state_store.upsert_venture(venture)
                    continue

            venture.status = VentureStatus.QA_REJECTED
            venture.updated_at = utc_now()
            self.state_store.upsert_venture(venture)
            reason = (
                "; ".join(qa_result.blocking_issues)
                if qa_result.blocking_issues
                else qa_result.feedback
            )
            self.playbook.record_qa_rejection(venture, reason)
            self.scaler.record_venture_outcome(venture.contributing_specialists, qa_rejected=True)
            return False, venture, qa_result

        return False, venture, last_qa

    def _qa_approval_gap(self, venture: VentureRecord) -> str:
        """Why the venture's QA approval does not cover the product as it is now; "" when it does."""
        record = venture.metadata.get("qa_approval")
        if not isinstance(record, dict) or not isinstance(record.get("score"), int) or isinstance(record["score"], bool):
            return "no QA approval of this product on record"
        if record["score"] < self.settings.qa_min_score:
            return f"its QA approval score {record['score']} is below {self.settings.qa_min_score}"
        if record.get("product_sha256") != product_fingerprint(venture, self.state_store.artifacts_dir):
            return "the product changed after its QA approval"
        cited = self._cited_capability_numbers(venture)
        if cited and not set(cited) <= set(record.get("capabilities_verified") or []):
            return "QA approval does not verify all promised capabilities"
        if getattr(self.settings, "qa_acceptance_required", True):
            acc = record.get("acceptance_qa") or venture.metadata.get("acceptance_qa")
            if not isinstance(acc, dict) or acc.get("passed") is not True:
                return "mandatory acceptance tests did not pass on the approved product"
        if venture.venture_type == VentureType.ECOSYSTEM_PACK:
            merged = dict(venture.metadata)
            if isinstance(record.get("ecosystem_verification"), dict):
                merged["ecosystem_verification"] = record["ecosystem_verification"]
            if gap := ecosystem_promotion_gap(
                    merged,
                    acceptance_required=bool(
                        getattr(self.settings, "qa_acceptance_required", True))):
                return gap
        if record.get("policy_violations") or record.get("blocking_issues"):
            return "QA approval carries policy violations or blocking issues"
        if venture.venture_type == VentureType.MICRO_SAAS:
            snap = record.get("micro_saas_delivery")
            if not isinstance(snap, dict) or not snap.get("delivery_model"):
                return "QA approval does not record the micro-SaaS delivery model/billing"
            for key in ("delivery_model", "deployment_state", "billing_interval"):
                if snap.get(key) != venture.metadata.get(key):
                    return f"micro-SaaS {key} changed after QA approval"
        inspection = record.get("qa_inspection") or venture.metadata.get("qa_inspection")
        if isinstance(inspection, dict) and inspection.get("complete") is False:
            return "QA source inspection was incomplete"
        val_summary = venture.metadata.get("validation_summary")
        if isinstance(val_summary, dict):
            if val_summary.get("mandatory_passed") is False:
                return "mandatory static/sandbox QA checks did not pass"
            if self.settings.require_playwright_qa or self.settings.sandbox_backend != "none":
                for chk in val_summary.get("checks") or []:
                    if isinstance(chk, dict) and chk.get("name") == "playwright_render" and chk.get("outcome") != "PASSED":
                        return f"mandatory Playwright render check did not pass ({chk.get('outcome')})"
        return ""

    def _publish_or_request_secrets(
        self,
        plugin: VenturePlugin,
        venture: VentureRecord,
        sprint: Optional[SprintMeeting] = None,
    ) -> str:
        # every action route publishes through here: stored pre-build
        # prediction, demand approval and a QA approval of this exact product
        if gap := self._prediction_gap(venture):
            return (f"Refused to publish {venture.title}: {gap} "
                    "(parked awaiting owner fix).")
        if gap := self._approval_gap(venture):
            return f"Refused to publish {venture.title}: {gap}."
        if gap := self._spec_gate_gap(venture):
            # Pause + human request: otherwise the venture stays BUILDING and
            # is reselected (specialists + QA) every sprint only to be refused.
            venture.qa_feedback = f"Spec gate blocked publish: {gap}"
            self._mark_spec_blocked(
                venture, venture.metadata.get("spec_blocking_gaps") or [gap], immediate=True)
            self.state_store.upsert_venture(venture)
            return f"Refused to publish {venture.title}: {gap}."
        if gap := self._qa_approval_gap(venture):
            return self._park_publish_refused(venture, gap, plugin)
        if is_free_choice(venture.metadata) and (waiting := self._ask_to_try(venture)):
            return waiting
        qa_score = venture.metadata["qa_approval"]["score"]
        if not self.settings.dry_run and not is_free_tool(venture.metadata):  # a free tool needs no payment key
            missing = self._missing_publish_secrets(venture.venture_type)
            if missing:
                venture.status = VentureStatus.AWAITING_HUMAN
                venture.updated_at = utc_now()
                self.state_store.upsert_venture(venture)
                req, created = self.state_store.create_or_get_open_request(
                    dedupe_key=f"missing_secrets:{venture.venture_type.value}",
                    category=HumanRequestCategory.API_KEY,
                    title=f"Add {', '.join(missing)} for live {venture.venture_type.value} publishing",
                    why_needed=(
                        f"{venture.title} passed QA ({qa_score}/100) and is ready to publish live, "
                        "but external platform credentials are missing (agents cannot create payout/OAuth accounts themselves)."
                    ),
                    instructions=(
                        f"Add {', '.join(missing)} to "
                        + ("the .env file on this PC" if self.settings.llm_backend == "local" else "GitHub Repository Secrets")
                        + ", then run /resolve <id> (or wait for next sprint)."
                    ),
                    required_secrets=missing,
                    venture_id=venture.venture_id,
                )
                if created:
                    self.telegram.send_human_request_alert(req, secrets_url=self._secrets_url())
                if sprint is not None:
                    self._emit_event(
                        sprint,
                        actor_role="CEO",
                        kind="human_request",
                        bubble_type="speech",
                        room="boardroom",
                        mood="alert",
                        title=f"Awaiting Owner Secrets ({req.request_id})",
                        text=f"{venture.title} is ready! Need {', '.join(missing)} to publish live.",
                        venture_id=venture.venture_id,
                    )
                return (
                    f"Built & QA-approved {venture.title} ({qa_score}/100); "
                    f"awaiting owner secrets ({', '.join(missing)}) [request {req.request_id}]."
                )

        # Shared pre-flight for every type (micro-SaaS billing, ecosystem
        # promotion): refused publishes park instead of looping.
        blockers = plugin.publish_blockers(venture) \
            if hasattr(plugin, "publish_blockers") else []
        if blockers:
            return self._park_publish_refused(venture, "; ".join(blockers), plugin)
        t_pub = time.perf_counter()
        try:
            venture = plugin.publish(venture)
        except (BillingMismatchError, CheckoutPriceMismatchError, CheckoutRefusedError) as exc:
            return self._park_publish_refused(venture, str(exc), plugin)
        except ValueError as exc:
            if "displayed price" in str(exc) or "checkout" in str(exc).lower():
                return self._park_publish_refused(venture, str(exc), plugin)
            raise
        except RuntimeError as exc:
            if str(exc).startswith("Refused to publish"):
                return self._park_publish_refused(venture, str(exc), plugin)
            raise
        dt_pub = int((time.perf_counter() - t_pub) * 1000)
        if not venture.dry_run:
            venture.metadata["published_at"] = utc_now().isoformat()
        self.state_store.upsert_venture(venture)
        if not venture.dry_run:
            self._request_launch_posts(venture)
        self.scaler.record_venture_outcome(venture.contributing_specialists, shipped=True)
        if venture.dry_run:
            self._would_publish(venture)
        if qa_score is not None:
            self.playbook.record_publish_success(venture, qa_score)
        if sprint is not None:
            self._emit_event(
                sprint,
                actor_role="GROWTH",
                kind="publish",
                bubble_type="speech",
                room="whiteboard",
                mood="celebrating",
                title=f"Shipped: {venture.title}",
                text=f"Published {venture.title} ({'DRY-RUN' if venture.dry_run else 'LIVE'})! QA {qa_score}/100.",
                detail=venture.published_url,
                duration_ms=dt_pub,
                venture_id=venture.venture_id,
                metadata={"published_url": venture.published_url, "qa_score": qa_score},
            )
        _label = venture.metadata.get('delivery_label')
        _billing = venture.metadata.get('billing_interval')
        delivery = (f" [{_label}; billing {_billing}]"
                    if venture.venture_type == VentureType.MICRO_SAAS
                    and _label and _billing else "")
        return (
            f"Published {venture.title} ({'DRY-RUN' if venture.dry_run else 'LIVE'}){delivery} -> "
            f"{venture.published_url} (QA {qa_score}/100)"
        )

    def _queue_opportunity(
        self,
        title: str,
        vtype: VentureType,
        thesis: str,
        reason: str,
        evidence: Optional[Dict[str, Any]],
        sprint: Optional[SprintMeeting],
        probe: Optional[Dict[str, Any]] = None,
    ) -> OpportunityRecord:
        """Save or update a postponed opportunity; near-identical titles are the same opportunity.

        Qualified evidence banks across sprints (merged into evidence["banked_pain_quotes"]), infra
        postponements are recorded but do not count toward expiry unless configured to, and a
        probe-eligible opportunity is marked "probing" (validation landing page stage) instead of
        plain "postponed" — it still may not build or charge until the build gate passes."""
        opps = self.state_store.load_opportunities()
        opp = find_same_idea(title, tried_posts(evidence), opps)
        if opp is not None and find_opportunity(title, [opp]) is None:
            if _OWN_TITLE & set(opp.evidence or {}):
                opp = None
            else:
                opp.title = title  # later lookups are by title
        if opp is None:
            opp = OpportunityRecord(
                opportunity_id=f"opp_{uuid.uuid4().hex[:8]}", title=title, venture_type=vtype, thesis=thesis
            )
        # No duplicate postponement: re-queueing under the identical
        # allocation park (infra, never counts toward expiry) is the same
        # park repeated, not a new postponement. Demand reasons still append
        # every sprint — that counting is what expires stale opportunities.
        appended_postponement = not (
            "portfolio allocation" in reason
            and opp.postponements
            and isinstance(opp.postponements[-1], dict)
            and opp.postponements[-1].get("reason") == reason)
        if appended_postponement:
            opp.postponements.append(
                {"at": utc_now().isoformat(), "sprint_id": sprint.sprint_id if sprint else "", "reason": reason,
                 "infra": is_infra_postponement(reason)}
            )
        if evidence:
            if getattr(self.settings, "gate_bank_evidence", True):
                banked = banked_qualified_quotes(opp.evidence, allow_synthetic=isinstance(self.llm, MockLLMClient))
                banked += banked_qualified_quotes(evidence, allow_synthetic=isinstance(self.llm, MockLLMClient))
                # dedupe by sentence, keeping the first (oldest banked) copy
                seen: set[str] = set()
                merged = []
                for quote in banked:
                    if quote["sentence_id"] not in seen:
                        seen.add(quote["sentence_id"])
                        merged.append(quote)
                if merged:
                    evidence = {**evidence, "banked_pain_quotes": merged}
            if probe is not None:
                evidence = {**evidence, "probe": probe}
            evidence = {**evidence, "tried_posts": sorted(tried_posts(evidence) | tried_posts(opp.evidence))}
            # vNext Batch 2 + Part 2: probe page/events/decision/read-back/
            # verification/summary survive evidence replacement on re-queue
            for key in ("free_tool_plan", "match_plan", "approved_try_at", "probe_page", "probe_events", "probe_decision", "probe_decision_history",
                        "probe_lifecycle", "probe_readback", "probe_verification", "probe_summary"):
                if key not in evidence and isinstance(opp.evidence, dict) and key in opp.evidence:
                    evidence = {**evidence, key: opp.evidence[key]}
            opp.evidence = evidence
        max_postponements = getattr(self.settings, "gate_max_demand_postponements", MAX_POSTPONEMENTS)
        counted = demand_postponement_count(
            opp.postponements, count_infra=getattr(self.settings, "gate_infra_failures_count", False))
        # Gemini review: a killed probe stays dead and a validated probe re-enters the
        # build pool; postponement counting must not resurrect/demote either.
        transition = recommended_status_transition(
            opp.evidence or {}, current_status=opp.status, **self._probe_thresholds())
        if transition.get("desired_opportunity_status") in ("rejected", "build_eligible"):
            opp.status = transition["recommended_opportunity_status"]
        elif counted >= max_postponements:
            opp.status = "expired"  # stop re-researching; the record and its reasons stay
        elif probe and probe.get("eligible") and self._allocation_policy().enabled and online_probes(
                o for o in opps if o.opportunity_id != opp.opportunity_id) >= self._allocation_policy().max_probing:
            # Batch 7 allocation: probe cap reached; park as postponed (the
            # probe evidence is kept and it re-enters when a slot frees). Only
            # a page that is online takes a slot, not an idea that waits for
            # the owner's OK. Gated on the allocation policy being enabled: an
            # owner who disabled allocation must not still be probe-capped.
            # The gate's own reason stays and counts as what it is: a slot is
            # no excuse for missing evidence.
            opp.status = "postponed"
            if appended_postponement:
                opp.postponements[-1]["reason"] = f"{reason} (and all waitlist-page slots are taken)"
        elif probe and probe.get("eligible"):
            opp.status = "probing"
        else:
            opp.status = "postponed"
        opp.updated_at = utc_now()
        self.state_store.upsert_opportunity(opp)
        return opp

    def _probe_thresholds(self) -> Dict[str, int]:
        return {
            "waitlist_target": getattr(self.settings, "probe_waitlist_target", 5),
            "commitment_target": getattr(self.settings, "probe_commitment_target", 1),
            "min_visits_for_verdict": getattr(self.settings, "probe_min_visits_for_verdict", 50),
            "window_days": getattr(self.settings, "probe_window_days", 14),
        }

    def _apply_owner_probe_reply(self, opp: OpportunityRecord) -> str:
        """Record the owner's explicit build/kill/extend reply as probe_decision.

        Only an explicit first word in the owner's reply to the probe-verdict
        human request counts; a bare resolve/decline decides nothing.
        """
        # Match the current verdict round (extend opens a new round with a new
        # dedupe key); a terminal build/kill is never overwritten, extend is
        # consumed into history and advances the window via
        # record_probe_decision. The build-blocked request (build verdict,
        # target not met) is checked second: its extend/kill reply supersedes
        # that blocked build (archived, never deleted); "wait" decides nothing
        # and the build stays recorded for when the target is met.
        requests = self.state_store.load_human_requests()
        notes: List[str] = []
        for dedupe_key, supersede in (
            (probe_verdict_dedupe_key(opp.opportunity_id, opp.evidence or {}), False),
            (probe_build_blocked_dedupe_key(opp.opportunity_id, opp.evidence or {}), True),
        ):
            for req in requests:
                if req.dedupe_key != dedupe_key or req.status != HumanRequestStatus.RESOLVED:
                    continue
                words = re.findall(r"[a-z]+", (req.human_reply or "").lower())
                # owner may answer "yes, build" / "yes build it": first verdict
                # word wins, a bare yes/no/wait decides nothing.
                verdict = next((w for w in words if w in ("build", "kill", "extend")), "")
                if not verdict or (supersede and verdict == "build"):
                    continue
                opp.evidence, info = record_probe_decision(
                    opp.evidence or {}, verdict, by="owner",
                    at=req.resolved_at or utc_now(), request_id=req.request_id,
                    source="human_request_reply",
                    window_days=self._probe_thresholds()["window_days"],
                    supersede_blocked_build=supersede)
                if info.get("recorded") or info.get("consumed_extend"):
                    notes.append(
                        f"owner probe decision recorded for {opp.title!r}: {verdict}")
        return "; ".join(notes)

    def _request_probe_verdict(self, opp: OpportunityRecord, summary: Dict[str, Any]) -> str:
        """Ask the owner for a build/kill/extend decision exactly once per probe.

        Never auto-decides: reaching a target or elapsing the window only
        raises this request (existing human_requests + Telegram alert path).
        """
        if summary.get("verdict_readiness") not in ("verdict_ready", "inconclusive_needs_decision"):
            return ""
        dedupe_key = summary.get("verdict_dedupe_key") or probe_verdict_dedupe_key(
            opp.opportunity_id, opp.evidence or {})
        if any(r.dedupe_key == dedupe_key for r in self.state_store.load_human_requests()):
            return ""  # exactly once per verdict round, even after the owner answers
        visits = summary.get("visits")
        lines = [
            f"Probe {summary['state']} ({summary['verdict_readiness']}): {summary['reason']}",
            f"Page: {summary.get('page_url') or 'none'} "
            f"(deployment_verified={summary.get('deployment_verified')})",
            f"Visits: {visits if visits is not None else 'unknown'}; "
            f"qualified visits {summary['qualified_visits']}; CTA clicks {summary['cta_clicks']}",
            f"Qualified signups {summary['qualified_signups']}/{summary['waitlist_target']}; "
            f"unqualified {summary['unqualified_signups']}; "
            f"purchase commitments {summary['purchase_commitments']}/{summary['commitment_target']}",
            f"Window: {summary['window'].get('started_at')} -> {summary['window'].get('ends_at')} "
            f"(elapsed={summary['window'].get('elapsed')})",
        ]
        req, created = self.state_store.create_or_get_open_request(
            dedupe_key=dedupe_key,
            category=HumanRequestCategory.APPROVAL,
            title=f"Probe verdict needed: {opp.title} (build / kill / extend?)",
            why_needed=" ".join(lines)[:900],
            instructions=(
                "Reply with one word first: build, kill or extend "
                "(e.g. /resolve <request_id> build). AVC records that as the probe "
                "decision and never decides by itself; a build still has to pass "
                "the full demand/spec gates. Unqualified signups never count "
                "toward the qualified target."),
            metadata={"probe_summary": summary, "opportunity_id": opp.opportunity_id,
                      "options": ["build", "kill", "extend"]},
        )
        if created:
            self.telegram.send_human_request_alert(req, secrets_url=self._secrets_url())
            return f"probe verdict human request created for {opp.title!r} ({req.request_id})"
        return ""

    def _request_probe_build_blocked(self, opp: OpportunityRecord,
                                     summary: Dict[str, Any]) -> str:
        """Surface an owner build verdict that cannot validate yet.

        Without this the probe strands silently in probing/probe_completed:
        decision_recorded, never validated, never re-asked. Exactly once per
        verdict round; extend/kill supersede the blocked build, wait keeps it
        recorded for when the qualified target is met.
        """
        if summary.get("verdict_readiness") != "build_blocked_needs_decision":
            return ""
        dedupe_key = summary.get("build_blocked_dedupe_key") or probe_build_blocked_dedupe_key(
            opp.opportunity_id, opp.evidence or {})
        if any(r.dedupe_key == dedupe_key for r in self.state_store.load_human_requests()):
            return ""  # exactly once per round, even after the owner answers
        req, created = self.state_store.create_or_get_open_request(
            dedupe_key=dedupe_key,
            category=HumanRequestCategory.APPROVAL,
            title=f"Probe build blocked (cannot validate yet): {opp.title} (extend / kill / wait?)",
            why_needed=(
                f"You recorded a build verdict, but the probe cannot validate yet "
                f"(qualified signups {summary['qualified_signups']}/{summary['waitlist_target']}; "
                f"purchase commitments {summary['purchase_commitments']}/"
                f"{summary['commitment_target']}; visits "
                f"{summary['visits'] if summary['visits'] is not None else 'unknown'}), so the "
                "probe cannot validate or build yet and would otherwise stall silently. "
                f"State: {summary['state']}; {summary['reason']}")[:900],
            instructions=(
                "Reply with one word first: extend (keep collecting; replaces the blocked "
                "build), kill (stop probing), or wait (keep the build decision recorded; "
                "it validates automatically once target + measured visits + deployed page all hold). "
                "Unqualified signups never count toward the qualified target."),
            metadata={"probe_summary": summary, "opportunity_id": opp.opportunity_id,
                      "options": ["extend", "kill", "wait"]},
        )
        if created:
            self.telegram.send_human_request_alert(req, secrets_url=self._secrets_url())
            return f"probe build-blocked human request created for {opp.title!r} ({req.request_id})"
        return ""

    def _owner_allows_probe_page(self, opp: OpportunityRecord) -> bool:
        """Whether the owner approved putting this exact title and these exact quotes on the public site; asks once
        when they have not answered. A decline ends the idea's demand test, so it frees its probe slot."""
        quotes = evidence_quotes(opp)
        content = hashlib.sha256(json.dumps([opp.title, quotes], ensure_ascii=False).encode("utf-8")).hexdigest()
        key = f"{PROBE_PAGE_REQUEST}:{opp.opportunity_id}"
        asked = [r for r in self.state_store.load_human_requests()
                 if r.dedupe_key == key and r.category == HumanRequestCategory.APPROVAL]
        declined = next((r for r in asked if r.status == HumanRequestStatus.DECLINED), None)
        if declined is not None:
            opp.evidence, _ = record_probe_decision(
                opp.evidence or {}, "kill", by="owner", at=declined.resolved_at or utc_now(),
                request_id=declined.request_id, source="probe_page_declined",
                window_days=self._probe_thresholds()["window_days"])
            return False
        if any(r.status == HumanRequestStatus.RESOLVED and r.metadata.get("content_sha256") == content for r in asked):
            return True
        req, created = self.state_store.create_or_get_open_request(
            dedupe_key=key,
            category=HumanRequestCategory.APPROVAL,
            title=f"Put a public waitlist page online? ({opp.title})",
            why_needed=("The page asks whether people want this before anything is built. "
                        + ("It quotes the people below, each under their username." if quotes
                           else "It quotes nobody.")),
            instructions=("Approve only if nothing quoted is private or off topic. "
                          "Declining drops this idea."),
            metadata={"content_sha256": content, "opportunity_id": opp.opportunity_id,
                      "sentences": [{"quote": q["quote"], "url": q["url"]} for q in quotes]},
        )
        if created:
            self.telegram.send_human_request_alert(req, secrets_url=self._secrets_url())
        return False

    def _run_probe_page_stage(self, sprint: Optional[SprintMeeting] = None) -> List[str]:
        """Probe stage: pages, read-back, HTTP verification, lifecycle, summary, verdict request.

        Runs at sprint start and again after the decision executes. A page is
        evidence-grounded copy plus the existing email-capture form; it never
        builds, charges or launches. Read-back/verification are config-gated
        (default off, owner enables) and never touch the network in a dry-run
        unless a mock transport was injected. An unsandboxed dry-run records
        what it would publish and writes nothing.
        """
        opps = [o for o in self.state_store.load_opportunities() if o.status == "probing"]
        if not opps:
            return []
        if self.settings.dry_run and self.settings.dry_run_sandbox is None:
            notes = [f"Publish probe waitlist page for {o.title!r} to GitHub Pages (docs/probes/)"
                     for o in opps
                     if not ((o.evidence or {}).get("probe_page") or {}).get("path")]
            self._dry_run_actions.extend(notes)
            return notes
        # Snapshot before any mutation so the persist check below can tell a
        # real change (page/read-back/decision/status) from volatile
        # lifecycle/summary timestamps, which otherwise upsert + touch
        # updated_at every stage run (twice per sprint) for no change.
        def _without_volatile(evidence: Dict[str, Any]) -> Dict[str, Any]:
            stripped = copy.deepcopy(evidence or {})
            for key, field in (("probe_lifecycle", "evaluated_at"),
                               ("probe_summary", "generated_at")):
                if isinstance(stripped.get(key), dict):
                    stripped[key].pop(field, None)
            return stripped

        snapshots = {o.opportunity_id: _without_volatile(o.evidence or {}) for o in opps}
        changes = ensure_probe_pages(
            opps,
            enabled=getattr(self.settings, "probe_page_enabled", True),
            docs_dir=self.state_store.docs_dir,
            email_capture_endpoint=self.settings.email_capture_endpoint,
            waitlist_target=getattr(self.settings, "probe_waitlist_target", 5),
            github_repo_slug=self.settings.github_repo_slug,
            storefront_base_url=self.settings.storefront_base_url,
            allow_synthetic=isinstance(self.llm, MockLLMClient),
            goatcounter_code=getattr(self.settings, "goatcounter_code", ""),
            may_publish=None if self.settings.dry_run else self._owner_allows_probe_page,
        )
        notes: List[str] = [note for _, note in changes]
        # Live HTTP (read-back/verification) only when not dry-running, or when
        # a transport was injected (tests). Sandboxed dry-runs stay offline.
        http_allowed = (not self.settings.dry_run) or self.probe_http_transport is not None
        thresholds = self._probe_thresholds()
        for opp in opps:
            evidence = opp.evidence or {}
            if http_allowed and getattr(self.settings, "probe_readback_enabled", False):
                evidence, note = run_probe_readback(
                    evidence, settings=self.settings, opportunity_id=opp.opportunity_id,
                    transport=self.probe_http_transport)
                if note:
                    notes.append(note)
            if http_allowed and getattr(self.settings, "probe_verify_enabled", False) \
                    and ((evidence.get("probe_page") or {}).get("path")):
                evidence, note = verify_probe_page(
                    evidence, title=opp.title, transport=self.probe_http_transport,
                    deployment_grace_minutes=getattr(
                        self.settings, "probe_verify_grace_minutes", 60))
                if note:
                    notes.append(note)
            opp.evidence = evidence
            if note := self._apply_owner_probe_reply(opp):
                notes.append(note)
                evidence = opp.evidence or {}
            lifecycle = evaluate_probe(evidence, **thresholds)
            summary = probe_summary(
                evidence, opportunity_id=opp.opportunity_id, title=opp.title,
                opportunity_status=opp.status, **thresholds)
            new_evidence = {**evidence, "probe_lifecycle": lifecycle, "probe_summary": summary}
            # Gemini review: lifecycle drives status — kill stops probing (expired),
            # validated re-enters the build pool (postponed/build_eligible desired).
            transition = recommended_status_transition(
                new_evidence, current_status=opp.status, **thresholds)
            new_status = (transition["recommended_opportunity_status"]
                          if transition.get("apply") else opp.status)
            if (_without_volatile(new_evidence) != snapshots.get(opp.opportunity_id)
                    or new_status != opp.status):
                opp.evidence = new_evidence
                if new_status != opp.status:
                    notes.append(
                        f"probe status for {opp.title!r}: {opp.status} -> {new_status} "
                        f"({transition.get('reason', '')})")
                    opp.status = new_status
                opp.updated_at = utc_now()
                self.state_store.upsert_opportunity(opp)
            else:
                # Nothing changed but volatile timestamps: keep the stored
                # lifecycle/summary (and updated_at) exactly as they were.
                opp.evidence = {**evidence,
                                **{k: (opp.evidence or {})[k]
                                   for k in ("probe_lifecycle", "probe_summary")
                                   if k in (opp.evidence or {})}}
            if note := self._request_probe_verdict(opp, summary):
                notes.append(note)
            if note := self._request_probe_build_blocked(opp, summary):
                notes.append(note)
        for opp, note in changes:
            logger.info("Probe page stage: %s", note)
            if sprint is not None:
                self._emit_event(
                    sprint, actor_role="GROWTH", kind="publish", bubble_type="speech",
                    room="whiteboard", mood="celebrating",
                    title=f"Probe page: {opp.title}", text=note,
                    detail=str(((opp.evidence or {}).get("probe_page") or {}).get("url") or ""),
                )
        self._probe_page_notes.extend(notes)
        return notes

    def _mark_opportunity_launched(self, venture: VentureRecord) -> None:
        opp = find_opportunity(venture.title, self.state_store.load_opportunities())
        if opp:
            opp.status, opp.venture_id, opp.updated_at = "launched", venture.venture_id, utc_now()
            self.state_store.upsert_opportunity(opp)

    def _record_opportunity_outcome(self, venture_id: str, label: str) -> None:
        for opp in self.state_store.load_opportunities():
            if opp.venture_id == venture_id:
                opp.outcome, opp.updated_at = label, utc_now()
                self.state_store.upsert_opportunity(opp)

    def _expire_owner_rejected(self) -> None:
        """Queued ideas the owner rejected stop being re-researched and free their probe slot; records are kept."""
        requests = self.state_store.load_human_requests()
        for opp in self.state_store.load_opportunities():
            if opp.status not in ("postponed", "probing"):
                continue
            req, answer = owner_rejection(opp.title, requests), self._plan_answer(opp, "free_tool_plan")[1]
            if req or answer.get("status") == "declined":
                logger.info("Opportunity %s expired: the owner rejected it (%s)", opp.opportunity_id,
                            req.request_id if req else answer["request_id"])
                opp.status, opp.updated_at = "expired", utc_now()
                self.state_store.upsert_opportunity(opp)

    def _owner_rejected_text(self) -> str:
        replies = [r.human_reply[:500] for r in owner_rejections(self.state_store.load_human_requests())[-5:]]
        return (
            "Ideas the company owner rejected, in the owner's words. Never make one of them, or another product for "
            "the same problem, your top opportunity, however many people the signals quote:\n"
            + "\n".join(f"- {reply}" for reply in replies)
        ) if replies else ""

    def _choose_audience(self, sprint: SprintMeeting, portfolio_summary: str, learning_context: str) -> str:
        """The Researcher decides whom to listen to before anything is read (owner's decision, 2026-12-22: no fixed
        customer groups). Returns the choice in one line. Without one AVC reads a mix of everyone: this never stops a
        sprint."""
        self.scraper.subreddits = self.scraper.plugin_searches = ()
        history = "\n".join(
            f"- {s.started_at:%m-%d %H:%M} UTC, {s.research_sources['audience']} -> "
            f"{s.decision.action if s.decision else 'no decision'}: {s.outcome_summary[:200]}"
            for s in self.state_store.load_recent_sprints(limit=12) if (s.research_sources or {}).get("audience"))
        try:
            plan = self.researcher.choose_audience(
                history=history, portfolio_summary=portfolio_summary, learning_context=learning_context,
                owner_rejected=self._owner_rejected_text(), queued=self._queued_opportunities_text())
        except Exception as exc:  # noqa: BLE001 - see above
            if isinstance(exc, (SprintDeadlineExceeded, BudgetExceededError)) and not isinstance(exc, LocalLLMInvalidOutput):
                raise  # out of time or budget, or the local model is gone
            logger.warning("Choosing an audience failed, reading a mix of everyone: %s", exc)
            return "a mix of everyone (no choice was made)"
        self.scraper.subreddits, self.scraper.plugin_searches = plan.subreddits, plan.plugin_searches
        self._emit_event(
            sprint, actor_role="RESEARCHER", kind="research_signals", bubble_type="thought", room="research_desk",
            mood="thinking", title="Chose whom to listen to", text=f"{', '.join(plan.audiences)}. {plan.why}".strip(),
            metadata=plan.model_dump())
        return (", ".join(plan.audiences)
                + (f" (r/{', r/'.join(plan.subreddits)})" if plan.subreddits else "")
                + (f" (plugin reviews: {', '.join(plan.plugin_searches)})" if plan.plugin_searches else ""))

    def _queued_opportunities_text(self) -> str:
        requests = self.state_store.load_human_requests()
        # a rejected idea is only in the owner's own list: new quotes must not bring it back
        all_opps = [o for o in self.state_store.load_opportunities() if owner_rejection(o.title, requests) is None]
        expired = [o.title for o in all_opps if o.status == "expired"][-5:]
        # the instruction is AVC's; titles are model-written data
        expired_text = (
            "Expired opportunities (postponement limit reached). Do not re-propose one, under this or a "
            "similar title, unless the signals above quote a person its earlier attempts never had; "
            "otherwise it is postponed again and stays expired:\n"
            + fence_untrusted("expired opportunities", "\n".join(f"- {t}" for t in expired))
        ) if expired else ""
        opps = [o for o in all_opps if o.status in ("postponed", "probing")][-3:]
        if not opps:
            return expired_text
        lines = [
            f"- {o.title} ({o.venture_type.value})"
            + (" [probing: passed the probe gate, validation landing page stage]" if o.status == "probing" else "")
            + f"; last postponed because: {o.postponements[-1]['reason']}"
            for o in opps
        ]
        # the instruction is AVC's; titles (model-written) and reasons (may quote model text) are data
        return (
            "Postponed opportunities (re-check and launch one with action='launch_venture', never "
            "'advance_venture' — these are NOT active ventures — only if the signals above now give the "
            "missing evidence; reuse its exact title):\n" + fence_untrusted("postponed opportunities", "\n".join(lines))
            + (f"\n\n{expired_text}" if expired_text else "")
        )

    def _would_publish(self, venture: VentureRecord) -> None:
        if is_free_tool(venture.metadata):
            self._dry_run_actions.append(f"Publish the free tool {venture.title!r} to GitHub Pages (no checkout)")
            return
        self._dry_run_actions.append(
            f"Publish {venture.title!r}: create a ${venture.price_cents / 100:.2f} checkout "
            f"({type(getattr(self.registry.get(venture.venture_type), 'publisher', None)).__name__}), "
            "post promos (Dev.to/Bluesky) and deploy its landing page to GitHub Pages"
        )

    def _request_launch_posts(self, venture: VentureRecord) -> None:
        """Ask the owner to share a live product where its buyers already are: zero visitors means zero sales."""
        evidence = venture.metadata.get("demand_evidence") or {}
        threads = list((evidence.get("verified") or {}).get("pain_quotes", []))[:5]
        lines = [f"Share {venture.demo_url or venture.published_url} where buyers already are (about 15 min):"]
        # older ventures stored quotes as strings with the URL inside; newer ones as verified records
        lines += [
            f"- Reply helpfully in this thread: {q if isinstance(q, str) else q['quote'] + ' (' + q['url'] + ')'}"
            for q in threads
        ] or [
            "- Post in 1-2 communities where the target buyers ask for help."
        ]
        lines += [f"- Draft post: {post}" for post in list(venture.metadata.get("social_posts") or [])[:2]]
        lines.append("Say you built it. No spam, no fake reviews.")
        req, created = self.state_store.create_or_get_open_request(
            dedupe_key=f"launch_posts:{venture.venture_id}",
            category=HumanRequestCategory.OTHER,
            title=f"Share {venture.title} in 3 threads",
            why_needed="Agents cannot post as you in communities, and a product with no visitors makes no sales.",
            instructions="\n".join(lines),
            venture_id=venture.venture_id,
        )
        if created:
            self.telegram.send_human_request_alert(req, secrets_url=self._secrets_url())

    def _review_traction(self) -> List[str]:
        """Classify live products from sales + analytics and file human-review tasks.

        Never changes a product's status or deletes anything: classifications are heuristics for a human.
        Analytics that are unconfigured or failing mean "unknown", never zero visits.
        """
        st = self.settings
        visits_by_path: Optional[Dict[str, int]] = None
        if st.goatcounter_code and st.goatcounter_api_token and not st.goatcounter_verified:
            logger.info("GoatCounter not marked verified (AVC_GOATCOUNTER_VERIFIED); only revenue is reviewed.")
        elif st.goatcounter_code and st.goatcounter_api_token:
            try:
                visits_by_path = fetch_goatcounter_visits(st.goatcounter_code, st.goatcounter_api_token)
            except Exception as exc:  # noqa: BLE001 - analytics outage must not classify or crash
                logger.warning("GoatCounter unavailable; only revenue is reviewed this sprint: %s", exc)

        ventures = self.state_store.load_ventures()
        now = utc_now()
        reviewed: List[str] = []
        for v in ventures:
            if v.status != VentureStatus.PUBLISHED or v.dry_run:
                continue
            days_live = _days_live(v, now)
            if days_live is None:
                logger.warning("Venture %s has an invalid published_at; skipping traffic review.", v.venture_id)
            visits = clicks = None
            if visits_by_path is not None:
                clicks = visits_by_path.get(f"checkout-{v.venture_id}", 0)
                slug_token = f"/products/{v.slug}" if v.slug else ""
                visits = sum(
                    n for path, n in visits_by_path.items()
                    if (v.venture_id in path or (slug_token and slug_token in path))
                    and not path.startswith("checkout-")
                )
            if v.revenue_cents == 0 and (days_live is None or days_live < st.traction_review_days):
                continue
            label, why = classify_traction(
                revenue_cents=v.revenue_cents,
                visits=visits,
                clicks=clicks,
                min_visits=st.traction_min_visits,
                demand_visits=st.traction_demand_visits,
                min_click_rate=st.traction_min_click_rate,
            )
            if label is None:
                continue
            previous = (v.metadata.get("traction") or {}).get("class")
            v.metadata["traction"] = {
                "class": label,
                "why": why,
                "visits_30d": visits,
                "checkout_clicks_30d": clicks,
                "revenue_cents": v.revenue_cents,
                "days_live": days_live,
                "reviewed_at": now.isoformat(),
            }
            # Batch 6: actual channel attribution from funnel events;
            # generated/published material alone never verifies a channel.
            strategy = strategy_from_metadata(v.metadata.get("channel_strategy"))
            if strategy:
                try:
                    events = FunnelEventStore(
                        self.state_store.state_dir).load_all()
                    v.metadata["channel_strategy"] = strategy_to_metadata(
                        channel_performance(strategy, events,
                                            venture_id=v.venture_id))
                except Exception as exc:  # noqa: BLE001
                    logger.warning("Channel performance update failed: %s", exc)
            if label != previous:
                self._request_traction_review(v, label, why)
                self.playbook.record_traction(v, label, why)
                self._record_opportunity_outcome(v.venture_id, label)
            reviewed.append(f"{v.title}: {label}")
        self.state_store.save_ventures(ventures)
        return reviewed

    def _request_traction_review(self, venture: VentureRecord, label: str, why: str) -> None:
        t = venture.metadata["traction"]
        lines = [
            f"Classification: {label} ({why}).",
            f"Last 30 days: {t['visits_30d'] if t['visits_30d'] is not None else 'unknown'} visitors, "
            f"{t['checkout_clicks_30d'] if t['checkout_clicks_30d'] is not None else 'unknown'} checkout clicks. "
            f"Revenue to date: ${venture.revenue_cents / 100:.2f}. Days live: {t['days_live']}.",
            f"Suggested next step: {TRACTION_ACTIONS[label]}",
            "Nothing was changed automatically. Thresholds (AVC_TRACTION_*) are heuristics, not statistical proof.",
        ]
        req, created = self.state_store.create_or_get_open_request(
            dedupe_key=f"traction:{venture.venture_id}:{label}",
            category=HumanRequestCategory.OTHER,
            title=f"Review {venture.title}: {label.replace('_', ' ')}",
            why_needed="A human decides what to do with a live product; agents only report the numbers.",
            instructions="\n".join(lines),
            venture_id=venture.venture_id,
            metadata={"traction": t},
        )
        if created:
            self.telegram.send_human_request_alert(req, secrets_url=self._secrets_url())

    def run_sprint(self) -> SprintMeeting:
        sprint_id = datetime.now(timezone.utc).strftime("sprint_%Y%m%d_%H%M%S_") + uuid.uuid4().hex[:4]
        sprint = SprintMeeting(sprint_id=sprint_id)
        getattr(self.llm, "set_deadline", lambda d: None)(Deadline(self.settings.sprint_deadline_seconds))
        self._dry_run_actions = []
        self._probe_page_notes = []
        self.telegram.suppressed.clear()
        logger.info("Starting sprint %s (dry_run=%s)", sprint_id, self.settings.dry_run)
        self._emit_event(
            sprint,
            actor_role="CEO",
            kind="sprint_start",
            bubble_type="action",
            room="whiteboard",
            mood="neutral",
            title=f"Sprint Started: {sprint_id}",
            text=f"Kicking off autonomous sprint ({'DRY-RUN' if self.settings.dry_run else 'LIVE'} mode).",
        )

        # 1. Poll Telegram commands (including /pause kill switch) & apply resolved reinvestments
        self.telegram.process_updates()
        self.scaler.apply_resolved_reinvestments()
        company_config = self.scaler.load()
        company = self.state_store.load_company_state()
        if company.paused:
            logger.info("Sprint %s skipped: company is paused.", sprint_id)
            sprint.status = "paused"
            sprint.outcome_summary = f"Sprint skipped: {company.pause_reason or 'Company paused.'}"
            sprint.finished_at = utc_now()
            sprint.metrics = self._compute_sprint_metrics(
                sprint,
                before_ventures={},
                before_opps=0,
                before_expense_cents=self.treasury.total_expense_cents(),
                revenue_synced_cents=0,
                pause_reason=company.pause_reason or "Company paused.",
            )
            self.state_store.save_sprint(sprint)
            self._export_dashboard()
            return sprint

        self._expire_owner_rejected()  # before the probe stage, so a rejected idea gets no new page
        self._drop_declined_products()
        self._reopen_rejected_products()

        # 1b. Probe pages for opportunities already probing (cheap, deterministic, no LLM)
        try:
            self._run_probe_page_stage(sprint)
        except Exception as exc:  # noqa: BLE001 - a probe-page bug must never block the sprint
            logger.warning("Probe page stage failed (continuing): %s", exc)

        # 2. Sync revenue from live publishers & consume any completed Colab deep-think bursts
        before_expense_cents = self.treasury.total_expense_cents()
        revenue_synced_cents = self._sync_all_revenue()
        deep_think_notes = self._consume_completed_deep_think_jobs()

        ventures = self.state_store.load_ventures()
        before_ventures = {v.venture_id: (v.status, v.phase) for v in ventures}
        before_opps = len(self.state_store.load_opportunities())
        self.playbook.bootstrap_from_ventures(ventures)
        learning_context = self._learning_context()
        saturated_niches = self.playbook.detect_saturated_niches(ventures)
        # stored lessons are model text (QA feedback, kill reasons, deep-think output): prompts get a fenced copy
        playbook_text = fence_untrusted("company playbook lessons", self.playbook.format_for_prompt())

        # a QA-rejected venture is finished unless someone iterates it: it must not read as a filled slot
        active_ventures = [
            v for v in ventures
            if v.status not in (VentureStatus.KILLED, VentureStatus.PUBLISHED, VentureStatus.QA_REJECTED)
        ]
        portfolio_summary = json.dumps(
            [
                {
                    "id": v.venture_id,
                    "title": v.title,
                    "type": v.venture_type.value,
                    "status": v.status.value,
                    "phase": v.phase.value,
                    "revenue_cents": v.revenue_cents,
                }
                for v in ventures[-10:]
            ]
        )
        treasury_summary = json.dumps(self.treasury.summary())
        brief: Optional[ResearchBrief] = None
        launch_note = ""
        own_pick: Optional[BoardroomDecision] = None
        self._free_tools = []
        research: Optional[LiveMarketDigest] = None

        try:
            try:
                reviewed = self._review_traction()
                if reviewed:
                    logger.info("Traction review: %s", "; ".join(reviewed))
            except Exception as exc:  # noqa: BLE001 - a review bug must never block building
                logger.warning("Traction review failed (continuing): %s", exc)
            try:
                cro_notes = self._review_cro_experiments()
                if cro_notes:
                    logger.info("CRO experiment review: %s", "; ".join(cro_notes))
            except Exception as exc:  # noqa: BLE001 - never block building
                logger.warning("CRO experiment review failed (continuing): %s", exc)

            # 3. Check if a Colab GPU job, human-assisted venture, or multi-sprint build is ready to advance
            ready_gpu_venture = self._find_ready_gpu_venture()
            ready_human_venture = self._find_ready_human_venture() if not ready_gpu_venture else None
            in_progress_venture = (
                self._find_in_progress_venture()
                if (self.settings.multi_sprint_mode and not ready_gpu_venture and not ready_human_venture)
                else None
            )
            resumable_venture = (
                self._find_resumable_single_shot_venture()
                if not ready_gpu_venture and not ready_human_venture and not in_progress_venture
                else None
            )

            if ready_gpu_venture:
                decision = BoardroomDecision(
                    action="resume_gpu_venture",
                    venture_type=ready_gpu_venture.venture_type,
                    target_venture_id=ready_gpu_venture.venture_id,
                    title=ready_gpu_venture.title,
                    thesis=ready_gpu_venture.thesis,
                    rationale="Colab GPU render completed; advancing to QA and auto-publish.",
                )
                sprint.decision = decision
            elif ready_human_venture:
                self._auto_resolve_secret_request(ready_human_venture.venture_type)
                plugin = self.registry.get(ready_human_venture.venture_type)
                if plugin:
                    # Shared publish guard (spec/QA/publish_blockers/billing):
                    # direct plugin.publish bypassed blockers and a
                    # BillingMismatchError crashed every sprint in a loop.
                    result = self._publish_or_request_secrets(
                        plugin, ready_human_venture, sprint=sprint)
                    if result.startswith("Published "):
                        sprint.outcome_summary = (
                            f"Resumed {ready_human_venture.title} after owner input: {result}")
                    elif result.startswith("Refused to publish "):
                        sprint.outcome_summary = (
                            f"Held {ready_human_venture.title} after owner input: "
                            + result.split(": ", 1)[-1])
                    else:
                        sprint.outcome_summary = result
                else:
                    sprint.outcome_summary = f"No plugin for {ready_human_venture.venture_type.value}."
                decision = None
            elif resumable_venture:
                plugin = self.registry.get(resumable_venture.venture_type)
                if plugin is None:
                    sprint.outcome_summary = f"No plugin for {resumable_venture.venture_type.value}."
                else:
                    sprint.outcome_summary = self._resume_single_shot_venture(
                        plugin, resumable_venture, sprint, playbook_text)
                decision = None
            elif in_progress_venture:
                decision = BoardroomDecision(
                    action="advance_venture",
                    venture_type=in_progress_venture.venture_type,
                    target_venture_id=in_progress_venture.venture_id,
                    title=in_progress_venture.title,
                    thesis=in_progress_venture.thesis,
                    price_cents=in_progress_venture.price_cents,
                    rationale=f"Advancing multi-sprint project from phase {in_progress_venture.phase.value}.",
                )
                sprint.decision = decision
            elif approved_idea := self._find_approved_idea():
                decision = sprint.decision = approved_idea
            elif own_pick := self._free_choice_idea(sprint):
                decision = sprint.decision = own_pick
            else:
                # 4. Live Research + bounded 5-agent boardroom discussion
                logger.info("Gathering live market research signals...")
                market_signals_text = audience = ""
                signals_budget, evidence_budget = researcher_prompt_budgets(self.settings)
                if self.scraper is not None and self.settings.enable_live_research:
                    t_sig = time.perf_counter()
                    audience = (self._choose_audience(sprint, portfolio_summary, learning_context)
                                if self.settings.research_buyer_communities_enabled else "")
                    try:
                        corpus = self.state_store.load_research_corpus() if self.settings.research_corpus_enabled else []
                        self.scraper.read_threads = recently_read_threads(corpus)
                        digest = self.scraper.gather_digest()
                        digest.stale_ids = stale_record_ids(corpus)
                        digest.seed_source_reliability(
                            self.state_store.load_source_reliability())
                        if self.settings.research_corpus_enabled:
                            # singletons from earlier sprints can corroborate today's posts; corpus
                            # records are ordinary pain records, prompt size stays capped below
                            digest.add_items(corpus_items(self.state_store.load_research_corpus()))
                            if not self.settings.dry_run or self.settings.dry_run_sandbox is not None:
                                self.state_store.save_research_corpus(merge_corpus(
                                    self.state_store.load_research_corpus(), digest.items,
                                    max_records=self.settings.research_corpus_max_records))
                        ext_note = ""
                        if self.settings.external_evidence_enabled:
                            ext_items, ext_skipped = external_evidence_items(
                                self.state_store.load_external_evidence())
                            added_ext = digest.add_items(ext_items)  # dedupes vs fetched by source_id
                            ext_note = (f"{len(added_ext)} merged, {len(ext_items) - len(added_ext)} duplicates, "
                                        f"{len(ext_skipped)} skipped"
                                        + (f": {'; '.join(ext_skipped[:4])}" if ext_skipped else ""))
                        research = digest
                        if not self.settings.dry_run or self.settings.dry_run_sandbox is not None:
                            self.state_store.save_source_reliability(digest.source_reliability)
                        market_signals_text = digest.to_prompt_text(
                            max_items=self.settings.research_prompt_max_records,
                            max_chars=min(signals_budget, self.settings.research_prompt_max_chars),
                        )
                        sprint.market_signals = [
                            item.model_dump(mode="json") for item in digest.items[:10]
                        ]
                        sprint.research_sources = {
                            name: (
                                f"{status}: {'; '.join(getattr(self.scraper, 'partial_errors', {}).get(name, []))}"
                                if status == "partial"
                                else (
                                    f"unavailable: "
                                    f"{digest.sources_failed.get(name) or '; '.join(getattr(self.scraper, 'partial_errors', {}).get(name, []))}"
                                )
                                if status == "unavailable"
                                else status
                            )
                            for name, status in digest.source_status.items()
                        }
                        sprint.evidence_records = _stored_records(digest)
                        if ext_note:
                            sprint.research_sources["external_evidence"] = ext_note
                        if audience:
                            sprint.research_sources["audience"] = audience
                        if getattr(digest, "quality_report", None):
                            # Valid JSON summary, never a truncated dump.
                            sprint.research_sources["source_quality"] = json.dumps(
                                {k: v for k, v in digest.quality_report.items()
                                 if k != "assessments"}, sort_keys=True, default=str)
                        if self.settings.research_funnel_metrics_enabled:
                            funnel = digest.funnel_metrics()
                            sprint.research_sources["funnel_metrics"] = "; ".join(
                                f"{origin} {c['fetched']}/{c['verbatim']}/{c['need_stating']}/"
                                f"{c['multi_author_thread']}" for origin, c in sorted(funnel.items()))
                            if not self.settings.dry_run or self.settings.dry_run_sandbox is not None:
                                self.state_store.append_research_funnel(
                                    {"at": utc_now().isoformat(), "sprint_id": sprint.sprint_id, "funnel": funnel})
                        try:
                            self._run_buyer_radar(digest.items, ventures)
                        except Exception as radar_exc:
                            logger.debug("Buyer radar check failed (non-fatal): %s", radar_exc)
                        self._emit_event(
                            sprint,
                            actor_role="RESEARCHER",
                            kind="research_signals",
                            bubble_type="thought",
                            room="research_desk",
                            mood="thinking",
                            title="Scanned Live Market Signals",
                            text=f"Collected {len(sprint.market_signals)} fresh HN/GitHub signals.",
                            detail=market_signals_text[:1200],
                            duration_ms=int((time.perf_counter() - t_sig) * 1000),
                            metadata={"signals_count": len(sprint.market_signals)},
                        )
                    except Exception as exc:
                        logger.warning("Live market scraper failed (continuing): %s", exc)
                        market_signals_text = ""

                allocation_context = allocation_context_text(
                    ventures, self.state_store.load_opportunities(),
                    self._allocation_policy())
                sprint.research_sources["portfolio_allocation"] = (
                    allocation_context.splitlines()[2] if len(
                        allocation_context.splitlines()) > 2 else "")
                if learning_context:
                    sprint.research_sources["calibration"] = (
                        learning_context.splitlines()[1]
                        if len(learning_context.splitlines()) > 1 else "")
                research_spec_notes, _ = self._run_stage_specialists(
                    SpecialtyStage.RESEARCH,
                    f"Portfolio: {portfolio_summary}\nSignals:\n{market_signals_text}",  # the researcher's records too
                    company_config=company_config,
                    sprint=sprint,
                )
                combined_signals = market_signals_text
                if research_spec_notes:
                    combined_signals = (
                        f"{combined_signals}\n\nSpecialist Research Notes:\n{research_spec_notes}".strip()
                    )
                # §5.5: internal Researcher fills commercial gaps vs duplicating
                # Muse's weekly research. Existing external (Muse) evidence and
                # queued opportunities' gate commercial levels go into its context.
                gap_summary = commercial_evidence_gaps(
                    external_items=research.items if research is not None else (),
                    opportunity_records=[o for o in self.state_store.load_opportunities()
                                         if o.status in ("postponed", "probing")],
                )
                gap_context = commercial_gap_context(gap_summary)
                sprint.research_sources["commercial_gaps"] = (
                    f"highest={gap_summary['highest_level']} "
                    f"muse_evidence={gap_summary['muse_evidence_count']} "
                    f"gaps={','.join(gap_summary['gaps']) or 'none'}")
                logger.info("Running RESEARCHER brief...")
                t_res = time.perf_counter()
                raw_notes, brief = self.researcher.gather_brief(
                    portfolio_summary,
                    treasury_summary,
                    use_search=self.settings.use_search_grounding,
                    market_signals_text=combined_signals,
                    playbook_text=playbook_text,
                    allocation_context=allocation_context,
                    learning_context=learning_context,
                    evidence=research,
                    postponed_opportunities=self._queued_opportunities_text(),
                    owner_rejected=self._owner_rejected_text(),
                    approved_match_note=self._approved_match_note(research),
                    max_evidence_chars=evidence_budget,
                    commercial_gap_context=gap_context,
                    audience=audience,
                )
                if research is not None and research.demand_research_available:
                    raw_notes, brief = self._second_person_search(
                        sprint, research, raw_notes, brief,
                        lambda signals: self.researcher.gather_brief(
                            portfolio_summary,
                            treasury_summary,
                            use_search=self.settings.use_search_grounding,
                            market_signals_text=signals,
                            playbook_text=playbook_text,
                            allocation_context=allocation_context,
                    learning_context=learning_context,
                            evidence=research,
                            owner_rejected=self._owner_rejected_text(),
                            max_evidence_chars=evidence_budget,
                            commercial_gap_context=gap_context,
                            audience=audience,
                        ),
                    )
                dt_res = int((time.perf_counter() - t_res) * 1000)
                sprint.research_brief = raw_notes
                if research is not None:
                    sprint.evidence_records = _stored_records(research, cited_in=raw_notes)
                self._emit_event(
                    sprint,
                    actor_role="RESEARCHER",
                    kind="research_brief",
                    bubble_type="speech",
                    room="whiteboard",
                    mood="talking",
                    title=f"Research Brief: {brief.top_opportunity}",
                    text=brief.summary,
                    detail=raw_notes,
                    duration_ms=dt_res,
                    metadata={
                        "top_opportunity": brief.top_opportunity,
                        "venture_type": brief.recommended_venture_type.value,
                        "target_audience": brief.target_audience,
                    },
                )

                recent_requests = self.state_store.load_human_requests()[-10:]
                # titles are model-written (data); replies come from the owner (/resolve, `avc resolve`): trusted
                human_reqs_summary = json.dumps(
                    [{"id": r.request_id, "title": r.title, "status": r.status.value} for r in recent_requests]
                )
                owner_replies = json.dumps({r.request_id: r.human_reply for r in recent_requests if r.human_reply})
                # Batch 8: structured, prioritized context. Required sections
                # (brief, allocation, treasury, owner replies, action/launch
                # notes) are never dropped; raw signals/playbook/history are
                # truncated or dropped first. Estimates logged per sprint.
                past = self.state_store.load_recent_sprints(limit=1_000_000)
                open_requests = sum(r.status == HumanRequestStatus.OPEN for r in recent_requests)
                practice_note = self_improve_block_note(self.settings)
                launch_note = launch_readiness_note(
                    brief, research, allow_synthetic=isinstance(self.llm, MockLLMClient),
                    free_tool_open=self._open_free_tool_request() is not None)
                if launch_note:
                    logger.info("Launch check: %s", launch_note)
                    self._emit_event(sprint, actor_role="RESEARCHER", kind="research_brief", bubble_type="thought",
                                     room="whiteboard", mood="thinking", title="Not enough people for a launch",
                                     text=launch_note)
                signals_part = fence_untrusted("market signals", market_signals_text) if market_signals_text else ""
                _ceo_budget = effective_context_budget(
                    self.settings,
                    int(getattr(self.settings, "context_budget_ceo_tokens", 24000)))
                _ceo_sections = [
                    ContextSection("research_brief",
                        "Research Brief:\n" + fence_untrusted(
                            'research brief written from web data', brief.model_dump_json()),
                        priority=100, required=True),
                    ContextSection("structured_portfolio",
                        self._structured_portfolio_context(ventures),
                        priority=95, required=True),
                    ContextSection("portfolio",
                        f"Portfolio ({len(active_ventures)}/{company_config.max_active_ventures} active; "
                        "killed, published and qa_rejected ventures take no slot):\n"
                        + fence_untrusted('portfolio (model-written titles)', portfolio_summary),
                        priority=90),
                    ContextSection("specialist_roster",
                        fence_untrusted('specialist roster',
                                        self.scaler.format_for_prompt(company_config)),
                        priority=40),
                    ContextSection("allocation", allocation_context,
                                   priority=100, required=True),
                    ContextSection("learning", learning_context, priority=85),
                    ContextSection("treasury", f"Treasury: {treasury_summary}",
                                   priority=100, required=True),
                    ContextSection("owner_requests",
                        "Owner Requests History:\n" + fence_untrusted(
                            'owner request titles (model-written)', human_reqs_summary),
                        priority=60),
                    ContextSection("owner_replies",
                        "Owner Replies (written by the company owner; follow them): "
                        + owner_replies, priority=100, required=True),
                    ContextSection("saturated_niches",
                        "Saturated Niches:\n" + fence_untrusted(
                            'saturated niches', ', '.join(saturated_niches) or 'None'),
                        priority=50),
                    ContextSection("playbook", f"Company Playbook:\n{playbook_text}",
                                   priority=55),
                    ContextSection("sprint_tally", sprint_tally_text(past), priority=45),
                    ContextSection("recent_sprints",
                        "Recent sprints (AVC's record, oldest first):\n" + fence_untrusted(
                            "recent sprint outcomes (model-written titles)",
                            recent_sprints_text(past[-RECENT_SPRINTS_IN_CONTEXT:])),
                        priority=65),
                    ContextSection("action_status",
                        action_status_note(self.settings, self.treasury.summary(),
                                           open_requests, len(active_ventures)),
                        priority=100, required=True),
                    ContextSection("practice_note", practice_note,
                                   priority=100, required=bool(practice_note)),
                    ContextSection("local_model_note",
                        local_model_note(self.settings, company_config)
                        if self.settings.llm_backend == "local" else "", priority=70),
                    ContextSection("launch_note", launch_note,
                                   priority=100, required=bool(launch_note)),
                    ContextSection("free_tools", self._look_for_free_tools(sprint, brief), priority=92),
                    ContextSection("deep_think",
                        "Colab Deep-Think Burst Insights:\n" + fence_untrusted(
                            "deep-think output", deep_think_notes) if deep_think_notes else "",
                        priority=35),
                    ContextSection("market_signals", signals_part, priority=10),
                ]
                _fitted = fit_sections(_ceo_sections, agent="ceo",
                                       budget_tokens=_ceo_budget)
                debate_context = _fitted.text
                logger.info("%s", _fitted.log_line())
                sprint.research_sources["context_budget"] = _fitted.log_line()

                participants = list(self.debaters) + [
                    SpecialistDebateParticipant(spec, self.llm)
                    for spec in company_config.specialists
                    if spec.active
                ]
                messages: List[BoardroomMessage] = []
                _debate_turns: List[str] = []
                skip_debate = bool(self.settings.skip_debate_when_unlaunchable and launch_note and not [
                    v for v in active_ventures if not is_free_choice(v.metadata)])  # those are not the CEO's to steer
                if not skip_debate:
                    for rnd in range(1, self.settings.max_debate_rounds + 1):
                        for participant in participants:
                            t_msg = time.perf_counter()
                            msg = participant.speak(round_number=rnd, context=debate_context)
                            dt_msg = int((time.perf_counter() - t_msg) * 1000)
                            messages.append(msg)
                            logger.info("Boardroom R%d [%s]: %s", rnd, msg.speaker_label, msg.summary)
                            # a debater may repeat text from a fence: its turn is model text, fenced again
                            _turn = fence_untrusted(
                                "debate turn", f"[{msg.speaker_label} R{rnd}]: {msg.proposal_or_critique}"
                            )
                            # the recommendation and summary first: they must survive when a long turn is shortened
                            _debate_turns.append(f"[{msg.speaker_label} R{rnd}] recommends: {msg.recommended_action}\n"
                                                 f"In short: {msg.summary}\n{msg.proposal_or_critique}")
                            debate_context += "\n" + _turn
                            self._emit_event(
                                sprint,
                                actor_role="SPECIALIST" if msg.specialist_name else msg.role.value,
                                specialist_name=msg.specialist_name,
                                kind="debate_turn",
                                bubble_type="speech",
                                room="boardroom",
                                mood="talking",
                                title=f"Boardroom Round {rnd}: {msg.speaker_label}",
                                text=msg.proposal_or_critique,
                                detail=f"Summary: {msg.summary}\nRecommended: {msg.recommended_action}",
                                duration_ms=dt_msg,
                                metadata={
                                    "round": rnd,
                                    "summary": msg.summary,
                                    "recommended_action": msg.recommended_action,
                                },
                            )
                sprint.messages = messages

                logger.info("CEO making final sprint decision...")
                t_dec = time.perf_counter()
                # repeated last: the CEO reads a long debate after the first copy, and must not lose it
                closing = "\n\n".join(n for n in (practice_note, launch_note) if n)  # launch note stays last
                _ceo_fitted = self._fit_ceo_decision_context(
                    _ceo_sections, _debate_turns, closing, _ceo_budget)
                if _limit := getattr(self.llm, "max_prompt_chars", None):  # 400: the CEO's own first line
                    self.llm.offer_short_version(_ceo_fitted.text, self._fit_ceo_decision_context(
                        _ceo_sections, _debate_turns, closing, (_limit - 400) // 4).text)
                logger.info("%s", _ceo_fitted.log_line())
                decision = self.ceo.decide(_ceo_fitted.text)
                dt_dec = int((time.perf_counter() - t_dec) * 1000)
                sprint.decision = decision
                logger.info("CEO Decision: action=%s title=%s", decision.action, decision.title or decision.improve_title)
                self._emit_event(
                    sprint,
                    actor_role="CEO",
                    kind="decision",
                    bubble_type="speech",
                    room="boardroom",
                    mood="excited",
                    title=f"CEO Decision: {decision.action}",
                    text=decision.rationale or f"Executing {decision.action}: {decision.title or decision.improve_title}",
                    detail=decision.model_dump_json(indent=2),
                    duration_ms=dt_dec,
                    metadata={
                        "action": decision.action,
                        "title": decision.title or decision.improve_title,
                        "thesis": decision.thesis,
                    },
                )

            # 5. Apply inline roster changes alongside any normal sprint decision, then execute
            roster_notes: List[str] = []
            if decision is not None and decision.action != "update_company_config":
                _, roster_notes = self.scaler.apply_inline_roster_changes(decision)
                if roster_notes:
                    logger.info("Inline roster updates: %s", "; ".join(roster_notes))
                    self._emit_roster_events(sprint, roster_notes)

            if decision is not None:
                sprint.outcome_summary = self._execute_decision(
                    decision,
                    sprint,
                    playbook_text=playbook_text,
                    brief=brief,
                    research=research,
                    free_choice=own_pick is not None,
                )
                self._judge_answer("orchestrator", not (
                    sprint.outcome_summary.startswith("Refused")
                    or launch_note and sprint.outcome_summary.startswith("Postponed launch")  # it was told so
                    and not is_infra_postponement(sprint.outcome_summary)))
                if roster_notes:
                    sprint.outcome_summary += f" | Roster: {'; '.join(roster_notes)}"

            try:
                self._run_probe_page_stage(sprint)
            except Exception as exc:  # noqa: BLE001 - as above, never block the sprint
                logger.warning("Probe page stage failed (continuing): %s", exc)

            active_names = [s.name for s in self.scaler.load().specialists if s.active]
            self.scaler.record_sprint_participation(active_names, sprint_id)

        except LocalLLMUnavailable as exc:
            # local backend only (always a sandboxed dry-run): no fallback, the run stops and says why
            sprint.status = "local_llm_error"
            sprint.outcome_summary = f"Sprint stopped: {exc}"
            logger.error("Sprint %s stopped by a local LLM failure: %s", sprint_id, exc)
        except SprintDeadlineExceeded as exc:
            # a clean stop before Actions kills the job: state so far is saved below and committed (live)
            sprint.status = "deadline"
            sprint.outcome_summary = f"Sprint stopped at its time limit; unfinished work retries next sprint ({exc})."
            logger.warning("Sprint %s stopped at its deadline: %s", sprint_id, exc)
        except BudgetExceededError as exc:
            sprint.status = "skipped_budget"
            sprint.outcome_summary = str(exc)
            logger.warning("Sprint %s skipped due to budget: %s", sprint_id, exc)
        except Exception as exc:
            sprint.status = "error"
            sprint.outcome_summary = f"Sprint error: {exc}"
            logger.exception("Sprint %s failed: %s", sprint_id, exc)

        if self._probe_page_notes:
            probe_note = "Probe pages: " + "; ".join(dict.fromkeys(self._probe_page_notes))
            if probe_note not in sprint.outcome_summary:
                sprint.outcome_summary = (f"{sprint.outcome_summary} | {probe_note}"
                                          if sprint.outcome_summary else probe_note)
        sprint.llm_calls_used = self.llm.calls_made_in_run
        sprint.model_usage = dict(getattr(self.llm, "model_usage", {}))
        sprint.provider_failures = list(getattr(self.llm, "provider_failures", []))
        sprint.finished_at = utc_now()
        if self.settings.dry_run:
            sprint.dry_run_actions = (
                self._dry_run_actions
                + [f"Telegram: send {m.splitlines()[0][:100]!r}" for m in self.telegram.suppressed]
                + ([] if self.settings.watch_mode else ["Telegram: send the sprint digest to the owner"])  # sent
            )
        sprint.metrics = self._compute_sprint_metrics(
            sprint,
            before_ventures=before_ventures,
            before_opps=before_opps,
            before_expense_cents=before_expense_cents,
            revenue_synced_cents=revenue_synced_cents,
        )
        self._emit_event(
            sprint,
            actor_role="CEO",
            kind="sprint_end",
            bubble_type="speech",
            room="boardroom",
            mood="celebrating" if sprint.status == "completed" else "alert",
            title=f"Sprint Finished ({sprint.status})",
            text=sprint.outcome_summary,
            metadata={
                "status": sprint.status,
                "llm_calls_used": sprint.llm_calls_used,
                "model_usage": sprint.model_usage,
                "metrics": sprint.metrics.model_dump(mode="json"),
            },
        )

        company = self.state_store.load_company_state()
        company.sprint_count += 1
        company.last_sprint_id = sprint.sprint_id
        company.last_sprint_at = sprint.finished_at
        self.state_store.save_company_state(company)

        self.state_store.save_sprint(sprint)
        self._record_venture_outcomes_snapshot()
        self._record_sprint_autonomy_audit(sprint)
        self._export_dashboard()
        if self.settings.goatcounter_code:
            try:
                inject_analytics(self.state_store.docs_dir, self.settings.goatcounter_code)
            except OSError as exc:  # tracking is optional; the sprint result is already saved
                logger.warning("Analytics snippet injection failed: %s", exc)
        self.telegram.send_sprint_digest(sprint, dry_run=self.settings.dry_run)
        logger.info("Finished sprint %s: %s", sprint_id, sprint.outcome_summary)
        return sprint

    def _record_venture_outcomes_snapshot(self) -> None:
        """Persist actual outcomes (Batch 7) + legacy lifecycle snapshots.

        Actuals are derived from funnel events/revenue ledger (unknown stays
        None, simulated excluded from calibration); the legacy record copies
        predicted_* ONLY from a stored pre-build prediction, never rebuilt."""
        try:
            from avc.intelligence.outcomes import OutcomeStore

            store = OutcomeStore(self.state_store.state_dir)
            actual_store = ActualOutcomeStore(self.state_store.state_dir)
            predictions, _errors = PredictionStore(
                self.state_store.state_dir).load_all_with_errors()
            pred_by_venture = {p.venture_id: p for p in predictions if p.venture_id}
            try:
                funnel_events = FunnelEventStore(
                    self.state_store.state_dir).load_all()
            except Exception:  # noqa: BLE001
                funnel_events = []
            ventures = self.state_store.load_ventures()
            ledger = self.state_store.load_ledger()
            for venture in ventures:
                prediction = pred_by_venture.get(venture.venture_id)
                actual = derive_actual_outcome(
                    venture, funnel_events=funnel_events, ledger=ledger,
                    prediction=prediction, dry_run=self.settings.dry_run)
                actual_store.append(actual)
                rec = OutcomeStore.record_from_venture(
                    venture,
                    ledger=ledger,
                    dry_run=self.settings.dry_run,
                    prediction=prediction,
                    actual=actual,
                )
                store.upsert(rec)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Venture outcome snapshot skipped: %s", exc)

    def _record_sprint_autonomy_audit(self, sprint: SprintMeeting) -> None:
        """Persist sprint checkpoint completion and append a hash-chained operational audit event."""
        try:
            import os

            from avc.autonomy.audit import OperationalAuditLog
            from avc.autonomy.recovery import SprintRecoveryManager

            mgr = SprintRecoveryManager(self.state_store.state_dir)
            mgr.start_sprint(
                sprint.sprint_id,
                owner_id=f"pid:{os.getpid()}",
                dry_run=self.settings.dry_run,
            )
            if sprint.status == "completed":
                mgr.mark_completed(sprint.sprint_id, summary=sprint.outcome_summary[:300])
            else:
                mgr.mark_failed(sprint.sprint_id, sprint.outcome_summary[:300] or sprint.status)

            audit = OperationalAuditLog(self.state_store.state_dir)
            audit.append(
                actor="boardroom",
                action=f"sprint:{sprint.decision.action if sprint.decision else 'none'}",
                outcome="succeeded" if sprint.status == "completed" else "failed",
                dry_run=self.settings.dry_run,
                target=sprint.sprint_id,
                details={
                    "status": sprint.status,
                    "llm_calls_used": sprint.llm_calls_used,
                    "outcome_summary": sprint.outcome_summary[:240],
                },
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("Sprint autonomy audit skipped: %s", exc)

    def _compute_sprint_metrics(
        self,
        sprint: SprintMeeting,
        *,
        before_ventures: Dict[str, Tuple[VentureStatus, VenturePhase]],
        before_opps: int,
        before_expense_cents: int,
        revenue_synced_cents: int,
        pause_reason: str = "",
    ) -> SprintMetrics:
        """Compute explicit execution vs commercial progress metrics for a sprint."""
        sources = sprint.research_sources or {}
        if not sources:
            research_status: Literal["not_run", "ok", "partial", "empty", "unavailable"] = "not_run"
            source_score = 0.0
        else:
            vals = [str(v).lower() for v in sources.values()]
            ok_count = sum(1 for v in vals if v == "ok")
            if ok_count == len(vals):
                research_status = "ok"
            elif all(v.startswith("unavailable") for v in vals):
                research_status = "unavailable"
            elif all(v == "empty" for v in vals):
                research_status = "empty"
            else:
                research_status = "partial"
            source_score = ok_count / max(1, len(vals))

        evidence_count = len(sprint.evidence_records) + len(sprint.market_signals)
        evidence_score = min(1.0, evidence_count / 10.0)
        research_quality = round(0.5 * source_score + 0.5 * evidence_score, 3) if sources else 0.0

        after_ventures = self.state_store.load_ventures()
        after_opps = len(self.state_store.load_opportunities())
        opps_discovered = max(0, after_opps - before_opps) + len(sprint.market_signals)
        opps_qualified = 0

        ventures_created = 0
        ventures_advanced = 0
        products_simulated = 0
        products_published_live = 0

        for v in after_ventures:
            prev = before_ventures.get(v.venture_id)
            if prev is None:
                ventures_created += 1
                if v.metadata.get("demand_approval"):
                    opps_qualified += 1
                if v.status == VentureStatus.PUBLISHED:
                    if v.dry_run:
                        products_simulated += 1
                    else:
                        products_published_live += 1
            else:
                prev_status, prev_phase = prev
                if v.status != prev_status or v.phase != prev_phase:
                    ventures_advanced += 1
                if prev_status != VentureStatus.PUBLISHED and v.status == VentureStatus.PUBLISHED:
                    if v.dry_run:
                        products_simulated += 1
                    else:
                        products_published_live += 1

        qa_passes = sum(1 for e in sprint.events if e.kind == "qa_pass")
        qa_failures = sum(1 for e in sprint.events if e.kind == "qa_veto")
        actual_expenses_cents = max(0, self.treasury.total_expense_cents() - before_expense_cents)
        live_rev = 0 if self.settings.dry_run else max(0, int(revenue_synced_cents))

        blocking_reasons: List[str] = []
        if pause_reason:
            blocking_reasons.append(pause_reason)
        if self.settings.dry_run:
            blocking_reasons.append("Dry-run mode active: live publishing and real revenue disabled.")
        if sprint.status != "completed":
            blocking_reasons.append(f"Sprint execution ended with status '{sprint.status}'.")
        summary_lower = (sprint.outcome_summary or "").lower()
        if "postponed" in summary_lower:
            blocking_reasons.append("Demand gate postponed launch due to insufficient verified evidence.")
        if "vetoed" in summary_lower or (qa_failures > 0 and qa_passes == 0):
            blocking_reasons.append("QA gate rejected build.")
        if "awaiting owner secrets" in summary_lower:
            blocking_reasons.append("Missing external publishing credentials (awaiting owner).")
        if sprint.decision and sprint.decision.action == "hold_and_monitor":
            blocking_reasons.append("CEO chose hold_and_monitor.")

        if self.settings.dry_run:
            business_progress = False
            if sprint.status != "completed":
                business_outcome: Literal[
                    "commercial_progress",
                    "pipeline_progress_only",
                    "simulated_only",
                    "no_business_progress",
                    "blocked",
                ] = "blocked"
            elif products_simulated > 0 or ventures_created > 0 or ventures_advanced > 0:
                business_outcome = "simulated_only"
            else:
                business_outcome = "no_business_progress"
        else:
            business_progress = (
                products_published_live > 0
                or live_rev > 0
                or ventures_created > 0
                or ventures_advanced > 0
            )
            if sprint.status != "completed":
                business_outcome = "blocked"
            elif products_published_live > 0 or live_rev > 0:
                business_outcome = "commercial_progress"
            elif ventures_created > 0 or ventures_advanced > 0:
                business_outcome = "pipeline_progress_only"
            elif blocking_reasons:
                business_outcome = "blocked"
            else:
                business_outcome = "no_business_progress"

        return SprintMetrics(
            execution_status=sprint.status,
            dry_run=self.settings.dry_run,
            research_status=research_status,
            research_quality_score=research_quality,
            opportunities_discovered=opps_discovered,
            opportunities_qualified=opps_qualified,
            ventures_created=ventures_created,
            ventures_advanced=ventures_advanced,
            qa_passes=qa_passes,
            qa_failures=qa_failures,
            products_simulated=products_simulated,
            products_published_live=products_published_live,
            revenue_generated_cents=live_rev,
            simulated_revenue_cents=0,
            actual_expenses_cents=actual_expenses_cents,
            business_progress=business_progress,
            business_outcome=business_outcome,
            blocking_reasons=blocking_reasons,
        )

    def _run_spec(self, plugin: DigitalProductPlugin | WildcardExperimentPlugin, venture: VentureRecord,
                  sprint: SprintMeeting, playbook_text: str) -> Tuple[VentureRecord, str]:
        build_notes, build_names = self._run_stage_specialists(
            SpecialtyStage.BUILD,
            f"Spec & architecture for {venture.title}: {venture.thesis}",
            sprint=sprint,
        )
        self._record_venture_contributors(venture, build_names)
        eff_pb = _with_specialist_notes(playbook_text, build_notes)
        eff_pb += _evidence_note(venture)
        t_sp = time.perf_counter()
        venture = plugin.run_spec_phase(venture, playbook_text=eff_pb)
        self._emit_event(
            sprint,
            actor_role="BUILDER",
            kind="plan_spec",
            bubble_type="thought",
            room="whiteboard",
            mood="thinking",
            title=f"Architecture Spec: {venture.title}",
            text=f"Designed spec & acceptance criteria for {venture.title}.",
            detail=json.dumps(venture.spec, indent=2),
            duration_ms=int((time.perf_counter() - t_sp) * 1000),
            venture_id=venture.venture_id,
            metadata={"spec": venture.spec},
        )
        self.state_store.upsert_venture(venture)
        return venture, f"Created spec for {venture.title}; advancing to {venture.phase.value}."

    def _advance_single_phase(
        self,
        plugin: DigitalProductPlugin | WildcardExperimentPlugin,
        venture: VentureRecord,
        sprint: SprintMeeting,
        playbook_text: str,
    ) -> Tuple[bool, VentureRecord, str]:
        if venture.phase == VenturePhase.SPEC:
            return True, *self._run_spec(plugin, venture, sprint, playbook_text)

        if venture.phase == VenturePhase.BUILD_CORE:
            # Gemini review: spec gate FIRST — specialists (LLM calls) run only after
            # the gate passes, so a blocked venture burns no specialist calls per sprint.
            eff_pb = playbook_text + _evidence_note(venture)
            # Batch 3 spec gate: deterministic gaps ALWAYS block (incl. mock /
            # single-provider runs); cross-model review blocking_gaps block too.
            # Fail closed: an unreadable spec or a failed review stops the build.
            spec_obj = load_persisted_spec(
                venture, Path(venture.artifact_dir) if venture.artifact_dir else None
            )
            promised_caps = promised_capabilities_of(venture) or list(
                spec_obj.promised_capabilities if spec_obj else []
            )
            if spec_obj is None:
                blocking = ["no ProductSpec: product cannot enter code generation without a gated spec"]
            else:
                blocking = spec_blocking_gaps(spec_obj, promised_caps)
                venture.metadata["spec_missing_commercial_fields"] = spec_missing_commercial_fields(spec_obj)
            deterministic_blocking = bool(blocking)
            cached_blocking = False
            multi_providers = (
                isinstance(self.llm, MultiProviderLLMClient)
                and len(self.llm._all_unique_providers()) >= 2
            )
            if (
                not blocking
                and (self.settings.enable_cross_model_review or multi_providers)
                and not isinstance(self.llm, MockLLMClient)
            ):
                # Cheap: an unchanged spec is never re-reviewed (GPU/resume
                # polls and retry sprints reuse the cached note bound to the
                # spec fingerprint). A failed review is never cached.
                cached = self._cached_spec_review(venture)
                if cached is not None:
                    cached_blocking = bool(cached.get("blocking_gaps")) or not cached.get("approved")
                    blocking += list(cached.get("blocking_gaps") or []) + (
                        [] if cached.get("approved") else ["spec review not approved"]
                    )
                    if not blocking and (cached.get("gaps")
                                         or cached.get("implementation_guidance")):
                        eff_pb += "\n\n" + fence_untrusted(
                            "cross-model spec review",
                            json.dumps(cached, indent=1, ensure_ascii=False),
                        )
                else:
                    try:
                        note = self.qa_critic.review_spec(spec_obj, promised_caps, venture.thesis)
                    except (BudgetExceededError, SprintDeadlineExceeded):
                        raise
                    except Exception as exc:  # noqa: BLE001 - fail closed, never skip review silently
                        blocking = [f"spec review could not run ({type(exc).__name__}: {exc})"]
                    else:
                        venture.metadata["spec_review"] = note.model_dump(mode="json")
                        venture.metadata["spec_review_fingerprint"] = self._spec_fingerprint(venture)
                        blocking += list(note.blocking_gaps) + (
                            [] if note.approved else ["spec review not approved"]
                        )
                        if not blocking and (note.gaps or note.implementation_guidance):
                            eff_pb += "\n\n" + fence_untrusted(
                                "cross-model spec review",
                                json.dumps(note.model_dump(), indent=1, ensure_ascii=False),
                            )
            if blocking and not deterministic_blocking and is_free_choice(venture.metadata):
                # here the review is advice: QA tests the finished product and the owner tries it
                eff_pb += "\n\n" + fence_untrusted("spec review advice", "\n".join(blocking))
                blocking = []
            venture.metadata["spec_blocking_gaps"] = blocking
            if blocking:
                venture.qa_feedback = "Spec gate blocked build: " + "; ".join(blocking)
                # Deterministic gaps cannot self-fix in this phase: pause +
                # human request now. Review-derived blocks keep the retry cap
                # (a flaky reviewer gets bounded retries, then the same pause).
                # A cached rejected review judged this exact spec: retrying
                # cannot change the verdict, so pause immediately like
                # deterministic gaps. Only a fresh review keeps the retry cap.
                self._mark_spec_blocked(
                    venture, blocking,
                    immediate=deterministic_blocking or cached_blocking)
                self.state_store.upsert_venture(venture)
                if venture.phase == VenturePhase.SPEC:  # a free choice: plan it again now, not in the next sprint
                    return True, *self._run_spec(plugin, venture, sprint, playbook_text)
                return False, venture, venture.qa_feedback
            venture.metadata.pop("spec_blocked", None)
            venture.metadata["spec_blocked_count"] = 0
            build_notes, build_names = self._run_stage_specialists(
                SpecialtyStage.BUILD,
                f"Building core files for {venture.title}: {venture.thesis}",
                sprint=sprint,
            )
            self._record_venture_contributors(venture, build_names)
            eff_pb = _with_specialist_notes(eff_pb, build_notes)
            self._emit_event(
                sprint,
                actor_role="BUILDER",
                kind="build_step",
                bubble_type="thought",
                room="builder_desk",
                mood="thinking",
                title=f"Building Core: {venture.title}",
                text=f"Coding index.html, styles.css, app.js, and data.js for {venture.title}...",
                venture_id=venture.venture_id,
            )
            t_b = time.perf_counter()
            venture = plugin.run_build_core_phase(venture, playbook_text=eff_pb)
            self._emit_event(
                sprint,
                actor_role="BUILDER",
                kind="build_step",
                bubble_type="action",
                room="builder_desk",
                mood="neutral",
                title=f"Core Build Complete: {venture.title}",
                text=f"Core files written; advancing to {venture.phase.value}.",
                duration_ms=int((time.perf_counter() - t_b) * 1000),
                venture_id=venture.venture_id,
            )
            self.state_store.upsert_venture(venture)
            passed, venture, _ = self._validate_and_qa_with_repairs(
                plugin, venture, sprint, run_qa_critic=False
            )
            if not passed:
                return False, venture, f"Static validation failed for {venture.title}: {venture.qa_feedback}"
            return True, venture, f"Built core files for {venture.title}; next phase: {venture.phase.value}."

        if venture.phase == VenturePhase.BUILD_POLISH:
            if gap := self._spec_gate_gap(venture):
                # Round-2: mark spec-blocked (pause + human request) instead of
                # returning unmarked — an unmarked BUILDING venture is reselected
                # every sprint and starves the orchestrator.
                venture.qa_feedback = f"Spec gate blocked build: {gap}"
                self._mark_spec_blocked(
                    venture, venture.metadata.get("spec_blocking_gaps") or [gap],
                    immediate=True)
                self.state_store.upsert_venture(venture)
                return False, venture, venture.qa_feedback
            build_notes, build_names = self._run_stage_specialists(
                SpecialtyStage.BUILD,
                f"Polishing {venture.title}: {venture.thesis}",
                sprint=sprint,
            )
            if build_names:
                self._record_venture_contributors(venture, build_names)
                venture.metadata["specialist_build_notes"] = build_notes
            self._emit_event(
                sprint,
                actor_role="BUILDER",
                kind="build_step",
                bubble_type="thought",
                room="builder_desk",
                mood="thinking",
                title=f"Polishing & Docs: {venture.title}",
                text=f"Writing guide.md, README.md, and running polish checks for {venture.title}...",
                venture_id=venture.venture_id,
            )
            t_b = time.perf_counter()
            venture = plugin.run_build_polish_phase(venture)
            self._emit_event(
                sprint,
                actor_role="BUILDER",
                kind="build_step",
                bubble_type="action",
                room="builder_desk",
                mood="neutral",
                title=f"Polish Complete: {venture.title}",
                text=f"Package bundled; advancing to {venture.phase.value}.",
                duration_ms=int((time.perf_counter() - t_b) * 1000),
                venture_id=venture.venture_id,
            )
            self.state_store.upsert_venture(venture)
            passed, venture, _ = self._validate_and_qa_with_repairs(
                plugin, venture, sprint, run_qa_critic=False
            )
            if not passed:
                return False, venture, f"Static validation failed for {venture.title}: {venture.qa_feedback}"
            return True, venture, f"Polished and packaged {venture.title}; next phase: {venture.phase.value}."

        if venture.phase == VenturePhase.LAUNCH_PAGE:
            if gap := self._spec_gate_gap(venture):
                # Round-2: mark spec-blocked (pause + human request) instead of
                # returning unmarked — an unmarked BUILDING venture is reselected
                # every sprint and starves the orchestrator.
                venture.qa_feedback = f"Spec gate blocked build: {gap}"
                self._mark_spec_blocked(
                    venture, venture.metadata.get("spec_blocking_gaps") or [gap],
                    immediate=True)
                self.state_store.upsert_venture(venture)
                return False, venture, venture.qa_feedback
            growth_notes, growth_names = self._run_stage_specialists(
                SpecialtyStage.GROWTH,
                f"Preparing launch & conversion copy for {venture.title}: {venture.thesis}",
                sprint=sprint,
            )
            if growth_names:
                self._record_venture_contributors(venture, growth_names)
                venture.metadata["specialist_growth_notes"] = growth_notes
            self._emit_event(
                sprint,
                actor_role="GROWTH",
                kind="build_step",
                bubble_type="thought",
                room="growth_desk",
                mood="thinking",
                title=f"Launch Prep: {venture.title}",
                text=f"Crafting SEO title, landing copy, and social posts for {venture.title}...",
                venture_id=venture.venture_id,
            )
            t_g = time.perf_counter()
            prepared = self._try_provider_step(
                lambda: plugin.run_launch_prep_phase(venture), venture, "Launch prep (growth kit)"
            )
            if prepared is None:
                return (
                    False,
                    venture,
                    f"Launch prep deferred for {venture.title}: every AI provider failed; "
                    "it stays in launch_page and retries next sprint.",
                )
            venture = prepared
            self._emit_event(
                sprint,
                actor_role="GROWTH",
                kind="build_step",
                bubble_type="action",
                room="growth_desk",
                mood="neutral",
                title=f"Launch Kit Ready: {venture.title}",
                text=f"Growth kit attached; submitting {venture.title} for QA review.",
                duration_ms=int((time.perf_counter() - t_g) * 1000),
                venture_id=venture.venture_id,
            )
            self.state_store.upsert_venture(venture)
            passed, venture, qa_result = self._validate_and_qa_with_repairs(
                plugin, venture, sprint, run_qa_critic=True
            )
            if not passed:
                if qa_result is not None:
                    return (
                        False,
                        venture,
                        f"QA VETOED {venture.title} (score={qa_result.score}): "
                        f"{qa_result.blocking_issues or qa_result.feedback}",
                    )
                return False, venture, f"Static validation failed for {venture.title}: {venture.qa_feedback}"
            return True, venture, self._publish_or_request_secrets(plugin, venture, sprint=sprint)

        return False, venture, f"Venture {venture.venture_id} is in phase {venture.phase.value}; nothing to advance."

    def _run_buyer_radar(self, signals: list[Any], ventures: list[VentureRecord]) -> int:
        """Match fresh market signals to published products and surface high-intent leads."""
        if not signals or not ventures:
            return 0
        published = [
            v
            for v in ventures
            if v.status == VentureStatus.PUBLISHED
            and not v.dry_run
            and (v.demo_url or v.published_url)
            and "dry-run" not in (v.demo_url or "").lower()
            and "dry-run" not in (v.published_url or "").lower()
        ]
        if not published:
            return 0
        created_count = 0
        seen_signal_keys: set[str] = set()
        for venture in published[-3:]:
            landing = venture.demo_url or venture.published_url
            spec = venture.spec if isinstance(venture.spec, dict) else {}
            matches = find_buyer_matches(
                signals=signals,
                title=venture.title,
                thesis=venture.thesis,
                landing_url=landing,
                keywords=list(venture.metadata.get("keywords") or []),
                max_matches=2,
                buyer_segment=str(spec.get("buyer") or spec.get("target_audience") or ""),
            )
            for match in matches:
                # Only commercially qualified matches become leads;
                # overlap-only discussions stay discovery, not buyers.
                if match.score < 3 or not match.qualified:
                    continue
                sig_key = (match.url or match.title[:60]).strip().lower()
                if sig_key in seen_signal_keys:
                    continue
                seen_signal_keys.add(sig_key)
                dedupe_key = f"buyer_radar:{venture.venture_id}:{match.url or match.title[:48]}"
                req, created = self.state_store.create_or_get_open_request(
                    dedupe_key=dedupe_key,
                    category=HumanRequestCategory.OTHER,
                    title=f"Buyer Lead for {venture.title}: {match.title[:70]}",
                    why_needed=(
                        f"Matched on {match.source} (score={match.score}, "
                        f"qualified={match.qualified}, confidence={match.confidence}, "
                        f"evidence={match.evidence_level}, "
                        f"signals={match.commercial_signals}, "
                        f"keywords={', '.join(match.matched_keywords)}). "
                        "Human approval required before any outreach; "
                        "never contact automatically."
                    ),
                    instructions=(
                        f"Thread: {match.url or '(no URL)'}\n"
                        f"Source traceability: {match.source_traceability}\n"
                        f"Confidence reasons: {'; '.join(match.confidence_reasons)}\n\n"
                        f"Suggested helpful reply (human sends only after approval):\n"
                        f"{match.suggested_reply}"
                    ),
                    venture_id=venture.venture_id,
                    metadata={"buyer_match": match.model_dump(mode="json")},
                )
                if created:
                    created_count += 1
                    self.telegram.send_human_request_alert(req, secrets_url=self._secrets_url())
        return created_count

    @staticmethod
    def _traction_visits_clicks(
        venture: VentureRecord,
    ) -> Tuple[Optional[int], Optional[int]]:
        """Visits/clicks from where traction actually writes them
        (metadata['traction']['visits_30d']). Legacy metadata['visits'] is
        only a fallback; unknown stays None, never zero."""
        traction = venture.metadata.get("traction")
        if isinstance(traction, dict) and (
                "visits_30d" in traction or "checkout_clicks_30d" in traction):
            visits = traction.get("visits_30d")
            clicks = traction.get("checkout_clicks_30d")
            return (
                visits if isinstance(visits, int) and not isinstance(visits, bool) else None,
                clicks if isinstance(clicks, int) and not isinstance(clicks, bool) else None,
            )
        legacy = venture.metadata.get("visits")
        return (
            legacy if isinstance(legacy, int) and not isinstance(legacy, bool) else None,
            None,
        )

    def _redeploy_landing(
        self, venture: VentureRecord, *, headline: str, price_cents: int,
        checkout_url: str, checkout_price_cents: Optional[int],
    ) -> bool:
        """Redeploy landing at an explicit displayed price + checkout,
        preserving offer label/disclosure. Refuses (ValueError from the
        funnel guard) when displayed != recorded checkout price."""
        artifact_dir = Path(venture.artifact_dir)
        if not artifact_dir.is_dir() or not checkout_url:
            return False
        page_key = venture.slug or slugify_title(
            venture.title, fallback=venture.venture_id)
        _eco = venture.metadata.get("ecosystem_verification")
        _offer_label = str(venture.metadata.get("delivery_label")
                           or venture.metadata.get("offer_label") or "")
        _offer_disclosure = str(venture.metadata.get("offer_disclosure") or "")
        if venture.venture_type == VentureType.ECOSYSTEM_PACK and isinstance(_eco, dict):
            _offer_label = _offer_label or str(
                _eco.get("advertised_deliverable") or
                f"{venture.metadata.get('target_ecosystem', 'ecosystem')} pack")
            _offer_disclosure = _offer_disclosure or (
                f"Verified in target environment: {_eco.get('tested_environment', '')}"
                if _eco.get("status") == "verified" else
                f"Target-environment verification waived by owner policy "
                f"({_eco.get('reason', '')}); not env-verified")
            venture.metadata["offer_label"] = _offer_label
            venture.metadata["offer_disclosure"] = _offer_disclosure
        deploy_product_landing_page(
            docs_dir=self.state_store.docs_dir,
            venture_id=venture.venture_id,
            title=venture.title,
            tagline=str(venture.metadata.get("tagline") or venture.thesis),
            sales_copy=str(venture.metadata.get("sales_copy") or venture.thesis),
            seo_title=headline,
            keywords=list(venture.metadata.get("keywords") or []),
            price_cents=price_cents,
            checkout_url=checkout_url,
            artifact_dir=artifact_dir,
            github_repo_slug=self.settings.github_repo_slug,
            features=list(venture.metadata.get("features") or []),
            slug=page_key,
            storefront_base_url=self.settings.storefront_base_url,
            demo_limits=list(venture.metadata.get("demo_limits") or []),
            hide_internal_nav=self.settings.storefront_hide_internal_nav,
            email_capture_endpoint=self.settings.email_capture_endpoint,
            billing_interval=str(venture.metadata.get("billing_interval") or ""),
            offer_label=_offer_label,
            offer_disclosure=_offer_disclosure,
            delivery_model=str(venture.metadata.get("delivery_model") or
                               ("ecosystem_pack" if venture.venture_type
                                == VentureType.ECOSYSTEM_PACK else "")),
            checkout_price_cents=checkout_price_cents,
        )
        return True

    def _cro_history(self, venture: VentureRecord, entry: Dict[str, Any]) -> None:
        history = list(venture.metadata.get("cro_history") or [])
        history.append({"timestamp": utc_now().isoformat(), **entry})
        venture.metadata["cro_history"] = history[-10:]

    def _run_cro_decision(self, target_v: VentureRecord) -> str:
        """Batch 6 CRO: displayed price == checkout price, always.

        Copy/headline changes at the current price may apply directly.
        A price change is only ever a controlled experiment: control +
        variant, each bound to a verified checkout at its displayed
        price, deterministic allocation, variant funnel events, minimum
        sample + statistical rules, inconclusive on low traffic, live
        default changed only after conclusion. Until all of that is
        proven (and the owner enables live pricing experiments), the
        experiment is recorded blocked and the live price/headline/
        landing are left untouched — fail closed.
        """
        if is_free_tool(target_v.metadata):
            return f"CRO refused for {target_v.title}: it is a free tool and never gets a price."
        if is_free_choice(target_v.metadata):
            return f"CRO refused for {target_v.title}: the owner said yes to exactly this page and price."
        _exp_store = PricingExperimentStore(self.state_store.state_dir)
        _running = next((e for e in _exp_store.for_venture(target_v.venture_id)
                         if e.status == "running"), None)
        if _running is not None:
            return (
                f"CRO refused for {target_v.title}: pricing experiment "
                f"{_running.experiment_id} already running; no new experiment "
                "or copy change until it concludes or is stopped. "
                "Live default unchanged.")
        current_headline = str(target_v.metadata.get("seo_title") or target_v.title)
        visits, clicks = self._traction_visits_clicks(target_v)
        recorded_price = recorded_checkout_price(target_v.metadata)
        proposal = self.growth.propose_cro_experiment(
            title=target_v.title,
            thesis=target_v.thesis,
            current_headline=current_headline,
            current_price_cents=target_v.price_cents,
            visits=visits,
            revenue_cents=target_v.revenue_cents,
            checkout_clicks=clicks,
            checkout_price_cents=recorded_price,
        )
        proposed_price = max(100, int(proposal.new_price_cents))

        if proposed_price == target_v.price_cents:
            # Copy-only: no price change, so no checkout mismatch can be
            # introduced. A pre-existing recorded mismatch blocks even
            # this redeploy until the owner fixes the checkout.
            if recorded_price is not None and recorded_price != target_v.price_cents:
                gaps = checkout_offer_gaps(
                    target_v.metadata,
                    displayed_price_cents=target_v.price_cents,
                    checkout_url=target_v.published_url)
                self._cro_history(target_v, {
                    "kind": "copy_blocked_checkout_mismatch",
                    "gaps": gaps, "rationale": proposal.rationale})
                target_v.updated_at = utc_now()
                self.state_store.upsert_venture(target_v)
                return (
                    f"CRO blocked for {target_v.title}: displayed price "
                    f"${target_v.price_cents / 100:.2f} already disagrees with "
                    f"recorded checkout price ${recorded_price / 100:.2f}; "
                    "landing not redeployed until checkout is fixed.")
            new_headline = proposal.new_headline
            tagline = str(target_v.metadata.get("tagline") or target_v.thesis)
            if target_v.venture_type == VentureType.MICRO_SAAS:
                cls = apply_honesty_metadata(target_v.metadata, target_v.price_cents)
                new_headline = scrub_live_claims(new_headline, cls)
                tagline = scrub_live_claims(tagline, cls)
                target_v.metadata["tagline"] = tagline
                target_v.metadata["sales_copy"] = honest_copy(
                    proposal.new_sales_copy, cls, target_v.price_cents)
            else:
                target_v.metadata["sales_copy"] = proposal.new_sales_copy
            target_v.metadata["seo_title"] = new_headline
            self._cro_history(target_v, {
                "kind": "copy_only", "new_headline": new_headline,
                "new_price_cents": target_v.price_cents,
                "visits_30d": visits, "rationale": proposal.rationale})
            target_v.updated_at = utc_now()
            self._redeploy_landing(
                target_v, headline=new_headline,
                price_cents=target_v.price_cents,
                checkout_url=target_v.published_url,
                checkout_price_cents=recorded_price)
            self.state_store.upsert_venture(target_v)
            return (
                f"Applied CRO copy update to {target_v.title}: "
                f"headline='{new_headline}', price unchanged at "
                f"${target_v.price_cents / 100:.2f} (displayed == checkout).")

        # Price change: build the controlled experiment; never apply live.
        variant_checkout = target_v.metadata.get("cro_variant_checkout")
        variant_checkout = variant_checkout if isinstance(variant_checkout, dict) else {}
        capture = target_v.metadata.get("cro_funnel_capture")
        capture_verified = bool(
            isinstance(capture, dict) and capture.get("verified") is True)
        control_verified = (
            target_v.metadata.get("checkout_price_verified") is True
            and recorded_price == target_v.price_cents
            and str(target_v.metadata.get("checkout_price_source") or "")
            != "dry_run_audit" and not target_v.dry_run)
        _existing_ids = {e.experiment_id for e in _exp_store.load_all()}
        _base_id = f"cro_{target_v.venture_id}_{proposed_price}"
        _experiment_id = f"{_base_id}_{uuid.uuid4().hex[:8]}"
        while _experiment_id in _existing_ids:
            _experiment_id = f"{_base_id}_{uuid.uuid4().hex[:8]}"
        experiment = PricingExperiment(
            experiment_id=_experiment_id,
            venture_id=target_v.venture_id,
            is_simulated=bool(target_v.dry_run),
            min_sample_per_variant=int(
                getattr(self.settings, "cro_min_sample_per_variant", 100) or 100),
            status="blocked",
            hypothesis=proposal.rationale,
            rationale=proposal.rationale,
            funnel_capture_verified=capture_verified,
            variants=[
                PricingVariant(
                    variant_id="control", price_cents=target_v.price_cents,
                    is_control=True, headline=current_headline,
                    checkout_url=target_v.published_url,
                    checkout_product_id=str(
                        target_v.metadata.get("checkout_product_id")
                        or target_v.external_id or ""),
                    checkout_provider=str(
                        target_v.metadata.get("checkout_provider") or ""),
                    checkout_price_cents=recorded_price,
                    checkout_price_verified=control_verified,
                ),
                PricingVariant(
                    variant_id=f"variant_{proposed_price}",
                    price_cents=proposed_price, headline=proposal.new_headline,
                    checkout_url=str(variant_checkout.get("checkout_url") or ""),
                    checkout_product_id=str(
                        variant_checkout.get("product_id") or ""),
                    checkout_provider=str(variant_checkout.get("provider") or ""),
                    checkout_price_cents=(
                        variant_checkout.get("checkout_price_cents")
                        if isinstance(variant_checkout.get("checkout_price_cents"), int)
                        else None),
                    checkout_price_verified=bool(
                        variant_checkout.get("verified") is True
                        and variant_checkout.get("checkout_price_cents") == proposed_price),
                ),
            ],
        )
        gaps = experiment_checkout_gaps(experiment)
        live_enabled = bool(getattr(
            self.settings, "cro_live_pricing_experiments_enabled", False))
        if not live_enabled:
            gaps.append(
                "live pricing experiments disabled "
                "(AVC_CRO_LIVE_PRICING_EXPERIMENTS_ENABLED=false; owner must "
                "enable after verifying variant checkout + funnel capture)")
        if target_v.dry_run:
            gaps.append("venture is dry-run; no live pricing experiment")
        experiment.blocked_reasons = gaps
        experiment.status = "running" if not gaps else "blocked"
        _exp_store.upsert(experiment)
        self._cro_history(target_v, {
            "kind": "pricing_experiment_" + experiment.status,
            "experiment_id": experiment.experiment_id,
            "control_price_cents": target_v.price_cents,
            "proposed_price_cents": proposed_price,
            "new_headline": proposal.new_headline,
            "visits_30d": visits, "blocked_reasons": gaps,
            "rationale": proposal.rationale})
        target_v.metadata["cro_experiment"] = {
            "experiment_id": experiment.experiment_id,
            "status": experiment.status,
            "control_price_cents": target_v.price_cents,
            "variant_price_cents": proposed_price,
            "blocked_reasons": gaps,
            "min_sample_per_variant": experiment.min_sample_per_variant,
        }
        target_v.updated_at = utc_now()
        self.state_store.upsert_venture(target_v)
        if experiment.status == "running":
            return (
                f"Started CRO pricing experiment {experiment.experiment_id} for "
                f"{target_v.title}: control ${target_v.price_cents / 100:.2f} vs "
                f"variant ${proposed_price / 100:.2f}, each bound to its verified "
                f"checkout; live default unchanged until it concludes "
                f"(min {experiment.min_sample_per_variant} visitors/variant).")
        req, created = self.state_store.create_or_get_open_request(
            dedupe_key=f"cro_checkout:{target_v.venture_id}:{proposed_price}",
            category=HumanRequestCategory.OTHER,
            title=f"CRO price test blocked for {target_v.title}",
            why_needed=(
                f"Proposed price ${proposed_price / 100:.2f} cannot go live: "
                + "; ".join(gaps)),
            instructions=(
                "Provision a checkout product at exactly the proposed price, "
                "record it in venture metadata cro_variant_checkout "
                "({checkout_url, product_id, provider, checkout_price_cents, "
                "verified: true}), verify variant funnel-event capture "
                "(cro_funnel_capture {verified: true}), then set "
                "AVC_CRO_LIVE_PRICING_EXPERIMENTS_ENABLED=true. Until then the "
                "live displayed price stays equal to the current checkout price."),
            venture_id=target_v.venture_id,
        )
        if created:
            self.telegram.send_human_request_alert(
                req, secrets_url=self._secrets_url())
        return (
            f"CRO pricing experiment blocked for {target_v.title}: proposed "
            f"${proposed_price / 100:.2f} NOT applied; live price stays "
            f"${target_v.price_cents / 100:.2f} == checkout. Reasons: "
            + "; ".join(gaps))

    def _review_cro_experiments(self) -> List[str]:
        """Evaluate running pricing experiments from variant funnel events.

        Insufficient/inconclusive: recorded, live default untouched.
        Winner: conclude and only then switch the live default to the
        winner's verified checkout. Broken checkout integrity: stop and
        roll back to control.
        """
        store = PricingExperimentStore(self.state_store.state_dir)
        experiments = store.load_all()
        running = [e for e in experiments if e.status == "running"]
        if not running:
            return []
        events = FunnelEventStore(self.state_store.state_dir).load_all()
        ventures = {v.venture_id: v for v in self.state_store.load_ventures()}
        notes: List[str] = []
        for experiment in running:
            venture = ventures.get(experiment.venture_id)
            if venture is None:
                continue
            gaps = experiment_checkout_gaps(experiment)
            if gaps:
                control = stop_experiment(
                    experiment, "checkout integrity lost: " + "; ".join(gaps))
                store.upsert(experiment)
                _note = self._apply_cro_variant(venture, control, experiment)
                notes.append(f"{experiment.experiment_id}: stopped, rolled back "
                             f"to control ${venture.price_cents / 100:.2f}"
                             + (f" ({_note})" if _note else ""))
                continue
            aggregate = aggregate_variant_funnel_events(experiment, events)
            evaluation = evaluate_pricing_experiment(experiment)
            winner = conclude_experiment(experiment, evaluation)
            store.upsert(experiment)
            venture.metadata["cro_experiment"] = {
                "experiment_id": experiment.experiment_id,
                "status": experiment.status,
                "last_decision": evaluation.decision,
                "last_reason": evaluation.reason,
                "contaminated_visitors": aggregate["contaminated_visitors"],
                "anonymous_excluded": aggregate.get("anonymous_excluded", 0),
                "missing_amount_events": aggregate.get("missing_amount_events", []),
                "transaction_price_mismatches":
                    aggregate["transaction_price_mismatches"],
            }
            if winner is not None:
                _note = self._apply_cro_variant(venture, winner, experiment)
                notes.append(
                    f"{experiment.experiment_id}: concluded, winner "
                    f"{winner.variant_id} ${winner.price_cents / 100:.2f} "
                    "is now the live default")
            else:
                venture.updated_at = utc_now()
                self.state_store.upsert_venture(venture)
                notes.append(
                    f"{experiment.experiment_id}: {evaluation.decision} "
                    "(inconclusive; live default unchanged)")
        return notes

    def _apply_cro_variant(
        self, venture: VentureRecord, variant: PricingVariant,
        experiment: PricingExperiment,
    ) -> str:
        """Switch live default to a concluded winner / rollback control.

        If the variant's recorded checkout price disagrees with its
        displayed price (integrity lost — the rollback-crash case), the
        displayed price adopts the actual checkout price and is stamped
        as such; never redeploy a mismatched landing and never crash.
        A landing ValueError persists the venture (experiment terminal
        state is already stored by callers) and returns a note.
        Returns "" on clean apply, else a human-readable note."""
        checkout_price = variant.checkout_price_cents
        effective_price = checkout_price if checkout_price is not None \
            else variant.price_cents
        mismatch = checkout_price is not None and checkout_price != variant.price_cents
        venture.price_cents = effective_price
        venture.published_url = variant.checkout_url or venture.published_url
        if variant.checkout_product_id:
            venture.external_id = variant.checkout_product_id
        stamp_checkout_offer(
            venture.metadata, provider=variant.checkout_provider or "cro",
            product_id=variant.checkout_product_id,
            checkout_url=venture.published_url,
            price_cents=effective_price,
            verified=bool(variant.checkout_price_verified and not mismatch),
            source="owner_verified" if variant.checkout_price_verified and not mismatch
            else "request_payload")
        headline = variant.headline or str(
            venture.metadata.get("seo_title") or venture.title)
        if venture.venture_type == VentureType.MICRO_SAAS:
            _old_disclosure = str(venture.metadata.get("offer_disclosure") or "")
            cls = apply_honesty_metadata(venture.metadata, venture.price_cents)
            headline = scrub_live_claims(headline, cls)
            _copy = str(venture.metadata.get("sales_copy") or venture.thesis)
            if _old_disclosure:
                _copy = _copy.replace(_old_disclosure, "").strip()
            _copy = re.sub(r"Billing: \$[\d,.]+[^.]*\.", "", _copy).strip()
            venture.metadata["sales_copy"] = honest_copy(
                _copy, cls, venture.price_cents)
            if venture.metadata.get("tagline"):
                venture.metadata["tagline"] = scrub_live_claims(
                    str(venture.metadata["tagline"]), cls)
        venture.metadata["seo_title"] = headline
        self._cro_history(venture, {
            "kind": "experiment_" + experiment.status,
            "experiment_id": experiment.experiment_id,
            "applied_variant": variant.variant_id,
            "new_price_cents": effective_price,
            "checkout_price_mismatch_adopted": mismatch,
            "rationale": experiment.conclusion})
        venture.updated_at = utc_now()
        note = ""
        if mismatch:
            note = (f"control displayed ${variant.price_cents / 100:.2f} != "
                    f"checkout ${effective_price / 100:.2f}; displayed price "
                    "set to the actual checkout price")
        try:
            self._redeploy_landing(
                venture, headline=headline, price_cents=effective_price,
                checkout_url=venture.published_url,
                checkout_price_cents=checkout_price)
        except ValueError as exc:
            self._cro_history(venture, {
                "kind": "rollback_landing_failed",
                "experiment_id": experiment.experiment_id,
                "error": str(exc)})
            venture.updated_at = utc_now()
            self.state_store.upsert_venture(venture)
            return (note + "; " if note else "") + \
                f"landing redeploy refused ({exc}); experiment state persisted"
        self.state_store.upsert_venture(venture)
        return note

    def _stop_cro_experiment(self, venture_id: str, reason: str) -> str:
        """Safe stop/rollback for running experiment(s) (owner/operator).
        Stops every running experiment for the venture (legacy duplicates
        included), persists stopped state first, then rolls back once."""
        store = PricingExperimentStore(self.state_store.state_dir)
        running = [e for e in store.for_venture(venture_id)
                   if e.status == "running"]
        if not running:
            return f"No running CRO experiment for {venture_id}."
        venture = next((v for v in self.state_store.load_ventures()
                        if v.venture_id == venture_id), None)
        control = None
        stopped_ids = []
        for experiment in running:
            control = stop_experiment(experiment, reason)
            store.upsert(experiment)
            stopped_ids.append(experiment.experiment_id)
        note = ""
        if venture is not None and control is not None:
            note = self._apply_cro_variant(venture, running[-1].variants[
                next(i for i, v in enumerate(running[-1].variants) if v.is_control)]
                if any(v.is_control for v in running[-1].variants) else control,
                running[-1]) or ""
        return (f"Stopped CRO experiment(s) {', '.join(stopped_ids)}; rolled "
                f"back to control ${control.price_cents / 100:.2f}."
                + (f" {note}" if note else ""))


    _PROBE_FAIL_VERDICT_RE = re.compile(
        r"\b(?:fail(?:ed|ure|ing|s)?|kill(?:ed|ing|s)?|reject(?:ed|ing|ion|s)?|dead|no[- ]demand)\b"
    )

    def _probe_failure_guard(self, decision: BoardroomDecision) -> Optional[str]:
        """No-data probe != failed probe. CEO verdicts declaring a probing
        opportunity failed/killed/rejected are refused (inconclusive) unless
        measured visit data at/above the verdict threshold exists."""
        if decision.action in (
            "launch_venture",
            "hold_and_monitor",
            "request_deep_think",
            "reinvest_treasury",
            "update_company_config",
            "request_human_help",
        ):
            return None
        target_text = " ".join(str(x or "") for x in (
            decision.title, decision.improve_title, decision.improve_goal,
            decision.target_venture_id)).lower()
        full_text = f"{target_text} {decision.rationale or ''}".lower()
        if "probe" not in full_text and not (decision.target_venture_id or "").startswith("opp_"):
            return None
        if not self._PROBE_FAIL_VERDICT_RE.search(full_text):
            return None
        min_visits = int(getattr(self.settings, "probe_min_visits_for_verdict", 50) or 50)
        for opp in self.state_store.load_opportunities():
            if opp.status != "probing":
                continue
            if opp.opportunity_id not in target_text and opp.title.lower() not in target_text:
                continue
            summary = (opp.evidence or {}).get("probe_summary") or {}
            visits = summary.get("visits")
            if visits is None or not isinstance(visits, (int, float)) or visits < min_visits:
                return (
                    f"Probe verdict refused for {opp.title!r}: visits={visits!r} "
                    f"(need >={min_visits} measured) — inconclusive, not failure. "
                    "Probe keeps running; no-data never proves no-demand.")
        return None

    def _execute_decision(
        self,
        decision: BoardroomDecision,
        sprint: SprintMeeting,
        *,
        playbook_text: str = "",
        brief: Optional[ResearchBrief] = None,
        research: Optional[LiveMarketDigest] = None,
        free_choice: bool = False,
    ) -> str:
        """free_choice: the decision comes from _free_choice_idea, so a launch needs no demand evidence. Never set from a
        model's answer."""
        guard = self._probe_failure_guard(decision)
        if guard:
            logger.warning(guard)
            return guard
        if decision.action == "hold_and_monitor":
            return f"Held position: {decision.rationale}"

        if decision.action == "run_growth_experiment":
            if not decision.target_venture_id:
                return "Skipped run_growth_experiment: no target_venture_id given."
            ventures = self.state_store.load_ventures()
            target_v = next((v for v in ventures if v.venture_id == decision.target_venture_id), None)
            if target_v is None:
                return f"Target venture {decision.target_venture_id} not found for growth experiment."
            return self._run_cro_decision(target_v)

        if decision.action == "kill_venture" and decision.target_venture_id:
            ventures = self.state_store.load_ventures()
            for v in ventures:
                if v.venture_id == decision.target_venture_id:
                    if is_free_choice(v.metadata) and v.status == VentureStatus.AWAITING_HUMAN:
                        return f"Refused to kill {v.venture_id}: the owner is trying it and decides."
                    v.status = VentureStatus.KILLED
                    v.updated_at = utc_now()
                    self.state_store.save_ventures(ventures)
                    self.playbook.record_kill(v, decision.rationale or "Killed by boardroom decision.")
                    return f"Killed venture {v.venture_id} ({v.title})."
            return f"Target venture {decision.target_venture_id} not found to kill."

        if decision.action == "request_human_help":
            title = decision.help_title or "Owner Input Needed"
            dedupe_key = f"{FREE_CHOICE_WISH if free_choice else 'ceo_help'}:{title.lower().strip()}"
            req, created = self.state_store.create_or_get_open_request(
                dedupe_key=dedupe_key,
                category=decision.help_category or HumanRequestCategory.OTHER,
                title=title,
                why_needed=decision.help_why or decision.rationale or "Agent team requires owner setup.",
                instructions=decision.help_instructions or "Check dashboard and reply with /resolve or /decline.",
                required_secrets=decision.help_required_secrets,
                venture_id=decision.target_venture_id,
            )
            if created:
                self.telegram.send_human_request_alert(req, secrets_url=self._secrets_url())
            self._emit_event(
                sprint,
                actor_role="CEO",
                kind="human_request",
                bubble_type="speech",
                room="boardroom",
                mood="alert",
                title=f"Owner Request: {req.title}",
                text=req.why_needed[:220],
                detail=req.instructions,
                venture_id=decision.target_venture_id,
            )
            return f"Requested owner help ({req.request_id}): {req.title}"

        if decision.action == "update_company_config":
            _, summary = self.scaler.apply_ceo_config_update(decision)
            self._emit_roster_events(sprint, [n.strip() for n in summary.split(";") if n.strip()])
            return f"Updated company config: {summary}"

        if decision.action == "self_improve" and self.settings.dry_run:
            # the engine edits, tests and commits in settings.root_dir (the real git checkout by default): no
            # dry-run may run it, sandboxed or not; a missing sandbox never falls through to the live branch
            self._dry_run_actions.append(
                f"Self-improve: edit src/ on a new branch, run tests, commit, push and open a PR "
                f"({decision.improve_title or decision.title})"
            )
            return "Dry-run: self-improvement skipped (it would modify the git checkout)."

        if decision.action == "self_improve" and self_improve_block_note(self.settings):
            # without a test runner the model spent its repairs writing a fake pytest package (2026-12-17, 12-20)
            return "Self-improvement skipped: pytest is not installed here, so no change can be tested."

        if decision.action == "self_improve":
            si_notes, _ = self._run_stage_specialists(
                SpecialtyStage.SELF_IMPROVE,
                f"Title: {decision.improve_title or decision.title}\nGoal: {decision.improve_goal or decision.rationale}",
                sprint=sprint,
            )
            si_playbook = _with_specialist_notes(playbook_text, si_notes)
            self._emit_event(
                sprint,
                actor_role="BUILDER",
                kind="self_improve",
                bubble_type="thought",
                room="builder_desk",
                mood="thinking",
                title=f"Self-Improve: {decision.improve_title or decision.title}",
                text=decision.improve_goal or decision.rationale or "Upgrading company tooling.",
            )
            try:
                rec = self.self_improve_engine.run_improvement(
                    title=decision.improve_title or decision.title or "Autonomous Tool Upgrade",
                    goal=decision.improve_goal or decision.rationale or "Add missing capability with tests.",
                    target_files=decision.improve_target_files,
                    playbook_text=si_playbook,
                )
            except (LocalLLMUnavailable, SprintDeadlineExceeded, BudgetExceededError):
                raise
            except Exception as exc:  # noqa: BLE001 - optional stage must never kill sprint/state commit
                logger.warning("Self-improvement failed (continuing sprint): %s", exc)
                return f"Self-improvement skipped (optional stage failed: {exc}); sprint continues."
            if rec.status in ("pr_opened", "dry_run_passed"):
                pr_info = f" -> {rec.pr_url}" if rec.pr_url else f" (branch {rec.branch_name})"
                return f"Self-improvement {rec.status}: {rec.title}{pr_info}"
            return f"Self-improvement {rec.status}: {rec.title} ({rec.error_summary[:180]})"

        if decision.action == "request_deep_think" and self.settings.dry_run_sandbox is not None:
            # the Colab worker reads the repo's state/gpu_queue.json, never the sandbox's: a job queued here never
            # runs (12-14 12:00 watch sprint queued gpu_291e0468 expecting an answer)
            self._dry_run_actions.append("Deep-think: queue a Colab GPU job for the owner's Colab worker")
            return "Dry-run: deep-think skipped (no Colab worker reads a practice run's queue)."

        if decision.action == "request_deep_think":
            job = self.enqueue_deep_think_job(
                prompt=decision.deep_think_prompt or decision.rationale or "Deep strategic & architectural analysis.",
                context=decision.deep_think_context or playbook_text,
                venture_id=decision.target_venture_id,
            )
            self._emit_event(
                sprint,
                actor_role="CEO",
                kind="gpu_queue",
                bubble_type="action",
                room="gpu_rack",
                mood="thinking",
                title=f"Queued Deep-Think GPU Job {job.job_id}",
                text=f"Offloading deep analysis ({job.estimated_cu:.2f} CU) to Colab GPU worker.",
                venture_id=decision.target_venture_id,
            )
            return f"Queued Colab deep_think_llm burst job {job.job_id} ({job.estimated_cu:.2f} CU)."

        if decision.action == "reinvest_treasury" and self.settings.dry_run:
            # financial guard: no ledger spend and no "please transfer money" request from a dry-run
            self._dry_run_actions.append(
                f"Treasury: authorize ${decision.spend_amount_cents / 100:.2f} to {decision.spend_vendor} "
                "and ask the owner to transfer it"
            )
            return "Dry-run: treasury reinvestment skipped (no ledger entry, no owner payment request)."

        if decision.action == "reinvest_treasury":
            if not decision.spend_vendor or decision.spend_amount_cents <= 0:
                return "Reinvest requested with invalid vendor or zero amount; skipped."
            spend_res = self.treasury.authorize_spend(
                SpendRequest(
                    vendor=decision.spend_vendor,
                    amount_cents=decision.spend_amount_cents,
                    venture_id=decision.target_venture_id,
                    purpose=decision.spend_purpose or decision.rationale,
                    sprint_id=sprint.sprint_id,
                    idempotency_key=f"sprint:{sprint.sprint_id}:reinvest:{decision.spend_vendor}:{decision.spend_amount_cents}",
                )
            )
            if (
                spend_res.approved
                and decision.spend_vendor in SCALING_VENDORS
                and spend_res.ledger_entry_id
            ):
                vendor = decision.spend_vendor
                dollars = decision.spend_amount_cents / 100.0
                req, created = self.state_store.create_or_get_open_request(
                    dedupe_key=f"reinvest:{vendor}:{spend_res.ledger_entry_id}",
                    category=HumanRequestCategory.APPROVAL,
                    title=f"Approve ${dollars:.2f} treasury reinvestment for {vendor}",
                    why_needed=(
                        f"CEO authorized ${dollars:.2f} ({decision.spend_amount_cents} cents) from earned "
                        f"treasury for {vendor}: {decision.spend_purpose or decision.rationale}"
                    ),
                    instructions=(
                        f"Transfer/top-up ${dollars:.2f} to {vendor}, then reply /resolve <request_id> "
                        "to unlock the automated scaling upgrade."
                    ),
                    venture_id=decision.target_venture_id,
                    metadata={
                        "reinvestment": {
                            "vendor": vendor,
                            "amount_cents": decision.spend_amount_cents,
                            "ledger_entry_id": spend_res.ledger_entry_id,
                            "applied": False,
                        }
                    },
                )
                if created:
                    self.telegram.send_human_request_alert(req, secrets_url=self._secrets_url())
                return f"{spend_res.reason} Reinvestment request {req.request_id} filed for owner approval."
            return spend_res.reason

        if decision.action == "advance_venture" and decision.target_venture_id:
            ventures = self.state_store.load_ventures()
            venture = next((v for v in ventures if v.venture_id == decision.target_venture_id), None)
            if not venture:
                opp = next(
                    (
                        o
                        for o in self.state_store.load_opportunities()
                        if o.opportunity_id == decision.target_venture_id and o.status == "postponed"
                    ),
                    None,
                )
                if opp is None:
                    return f"Target venture {decision.target_venture_id} not found to advance."
                logger.warning(
                    "CEO targeted postponed opportunity %s with advance_venture; routing to launch_venture demand gate.",
                    decision.target_venture_id,
                )
                decision.title = decision.title or opp.title
                decision.venture_type = decision.venture_type or opp.venture_type
                decision.thesis = decision.thesis or opp.thesis
                decision.action = "launch_venture"
                decision.target_venture_id = None
            else:
                if gap := self._approval_gap(venture):
                    return f"Refused to advance {venture.venture_id}: {gap}."
                if gap := self._prediction_gap(venture):
                    return f"Refused to advance {venture.venture_id}: {gap}."
                if venture.metadata.get("spec_blocked_paused") and not self._spec_block_cleared(venture):
                    return (f"Refused to advance {venture.venture_id}: spec-blocked and paused "
                            "for owner/spec fix (spec unchanged).")
                if venture.status != VentureStatus.BUILDING:
                    return f"Refused to advance {venture.venture_id}: it is {venture.status.value}, not building."
                plugin = self.registry.get(venture.venture_type)
                if not isinstance(plugin, (DigitalProductPlugin, WildcardExperimentPlugin)):
                    return f"Venture {venture.venture_id} does not support multi-sprint advancement."

                max_phases = max(1, int(self.settings.phases_per_sprint))
                last_msg = f"Venture {venture.venture_id} is in phase {venture.phase.value}; nothing to advance."
                for step_idx in range(max_phases):
                    if venture.status != VentureStatus.BUILDING or venture.phase not in (
                        VenturePhase.SPEC,
                        VenturePhase.BUILD_CORE,
                        VenturePhase.BUILD_POLISH,
                        VenturePhase.LAUNCH_PAGE,
                    ):
                        break
                    try:
                        ok, venture, last_msg = self._advance_single_phase(plugin, venture, sprint, playbook_text)
                    except SprintDeadlineExceeded:
                        if step_idx == 0:
                            raise
                        break
                    if not ok or venture.status != VentureStatus.BUILDING:
                        break
                return last_msg

        if decision.action == "iterate_venture" and decision.target_venture_id:
            ventures = self.state_store.load_ventures()
            venture = next((v for v in ventures if v.venture_id == decision.target_venture_id), None)
            if not venture:
                return f"Target venture {decision.target_venture_id} not found to iterate."
            if gap := self._approval_gap(venture):
                return f"Refused to iterate {venture.venture_id}: {gap}."
            if gap := self._prediction_gap(venture):
                return f"Refused to iterate {venture.venture_id}: {gap}."
            if venture.status != VentureStatus.QA_REJECTED:
                # allowlist: building -> advance_venture, awaiting_gpu -> resume_gpu_venture, awaiting_human -> the
                # owner's reply; published/killed/unknown never (iterating ends in a publish, so it would skip phases)
                status = getattr(venture.status, "value", venture.status)
                return f"Refused to iterate {venture.venture_id}: it is {status!r}, only qa_rejected can be iterated."
            plugin = self.registry.get(venture.venture_type)
            if not plugin:
                return f"No VenturePlugin registered for {venture.venture_type.value}."

            repaired = self._try_repair(
                plugin,
                venture,
                static_errors=[],
                qa_feedback=decision.rationale or "Post-launch polish and iteration.",
                blocking_issues=[],
            )
            if repaired is None:
                return f"Iteration skipped for {venture.title}: no AI provider returned a usable repair."
            venture = repaired
            self.state_store.upsert_venture(venture)
            passed, venture, qa_result = self._validate_and_qa_with_repairs(
                plugin, venture, sprint, run_qa_critic=True
            )
            if not passed:
                if qa_result is not None:
                    return (
                        f"QA VETOED {venture.title} (score={qa_result.score}): "
                        f"{qa_result.blocking_issues or qa_result.feedback}"
                    )
                return f"Static validation failed for {venture.title}: {venture.qa_feedback}"
            if qa_result is None or not self._qa_passes(qa_result):
                # only the QA review of the repaired product may publish it, never an older score on the record
                return f"Refused to publish {venture.title}: no fresh QA approval of the repaired product."
            return self._publish_or_request_secrets(plugin, venture, sprint=sprint)

        # resume_gpu_venture (a stored, approved venture whose GPU job finished) or launch_venture (a new one)
        if decision.action == "resume_gpu_venture" and decision.target_venture_id:
            ventures = self.state_store.load_ventures()
            venture = next((v for v in ventures if v.venture_id == decision.target_venture_id), None)
            if not venture:
                return f"GPU venture {decision.target_venture_id} not found."
            if gap := self._approval_gap(venture):
                return f"Refused to resume {venture.venture_id}: {gap}."
            if gap := self._prediction_gap(venture):
                return f"Refused to resume {venture.venture_id}: {gap}."
            if venture.metadata.get("spec_blocked_paused") and not self._spec_block_cleared(venture):
                return (f"Refused to resume {venture.venture_id}: spec-blocked and paused "
                        "for owner/spec fix (spec unchanged).")
            job = next((j for j in self.state_store.load_gpu_queue() if j.job_id == venture.gpu_job_id), None)
            if venture.status != VentureStatus.AWAITING_GPU or not job or job.status != GPUJobStatus.COMPLETED:
                return f"Refused to resume {venture.venture_id}: it is not waiting on a completed GPU job."
        elif decision.action != "launch_venture":
            # a venture action without its target never falls through to creating a new venture
            return f"Skipped {decision.action}: no target_venture_id given (only launch_venture creates a venture)."
        else:
            vtype = decision.venture_type or VentureType.DIGITAL_PRODUCT
            title = decision.title or "Untitled Venture"
            duplicate = find_duplicate_venture(title, self.state_store.load_ventures())
            if duplicate:
                return f"Skipped launch of '{title}': duplicate of {duplicate.venture_id} ('{duplicate.title}')."
            if rejection := owner_rejection(title, self.state_store.load_human_requests()):
                return f"Skipped launch of '{title}': the owner rejected this idea ({rejection.request_id})."
            # a queued idea is exempt: its own banked quotes can carry a re-attempt in a sprint researching another
            if (off_brief := off_brief_gap(title, brief)) \
                    and find_opportunity(title, self.state_store.load_opportunities()) is None:
                return f"Skipped launch of '{title}': {off_brief}."
            if promise := undeliverable_capability(vtype, decision.product_capabilities):
                return (f"Skipped launch of '{title}': a {vtype.value} is files in the buyer's browser, without a server, "
                        f"so it cannot keep this promise: '{promise}'.")
            # every venture type passes the demand gate (short_video was exempt before Stage 7G)
            opportunity = f"{title}: {decision.thesis or decision.rationale}"
            # Banked qualified quotes from this opportunity's earlier sprints count toward the build
            # gate, so evidence accumulates instead of being re-derived every sprint.
            banked = []
            # expired ideas included: their banked quotes plus a quote from a new person can still pass
            posts = {q.source_id for q in (brief.pain_quotes if brief is not None else []) if q.source_id}
            existing = find_same_idea(title, posts, self.state_store.load_opportunities())
            # owner's choice, 2026-12-21: a free browser tool may start from one person, with the owner's OK
            # left out when unnamed: plans the owner answered before 2026-12-22 have no such key
            audience = {"target_audience": decision.target_audience} if decision.target_audience else {}
            free_tool = ({"title": title, "thesis": decision.thesis or decision.rationale, **audience}
                         if vtype == VentureType.DIGITAL_PRODUCT and decision.price_cents == 0 else None)
            launch = {"title": title, "thesis": decision.thesis or decision.rationale, "venture_type": vtype.value,
                      "price_cents": decision.price_cents, **audience}
            plan, answer = self._plan_answer(existing, "free_tool_plan" if free_tool else "match_plan")
            approved_plan = answer.get("status") == "resolved" and (
                plan.get("free_tool") == free_tool if free_tool else plan.get("launch") == launch)
            if free_tool and not approved_plan and not free_choice and (waiting := self._open_free_tool_request()):
                return (f"Skipped launch of '{title}': the owner has not answered the last free tool yet "
                        f"({waiting.request_id}).")
            if existing is not None and existing.status == "expired" and not approved_plan and not free_choice and posts \
                    and posts <= tried_posts(existing.evidence):
                return (f"Skipped launch of '{title}': it was tried {len(existing.postponements)} times as "
                        f"'{existing.title}' ({existing.opportunity_id}, expired) and no new person is quoted.")
            if existing is not None and getattr(self.settings, "gate_bank_evidence", True):
                banked = banked_qualified_quotes(
                    existing.evidence, allow_synthetic=isinstance(self.llm, MockLLMClient))
            # Gemini review: a validated probe (real visits + qualified signups/commitment
            # + owner build decision) satisfies commercial-required; lifecycle is read by
            # the gate, not write-only.
            probe_satisfied = bool(existing is not None and probe_commercial_satisfaction(
                existing.evidence or {}, **self._probe_thresholds()
            )["satisfies_commercial_required"])
            # Local pre-screen (opt-in): calibrated local judge answers first, accepts are trusted,
            # rejects escalate to the smart pool. No local provider reachable (e.g. GitHub Actions
            # without the tunnel) degrades to normal routing, never a sprint failure.
            prescreen = None
            if getattr(self.settings, "local_prescreen_enabled", False):
                local_provider = find_local_provider(self.llm)
                if local_provider is not None and local_provider is not self.llm:
                    prescreen = LocalPrescreenJudge(local_provider, self.llm)
            evidence, gap = (free_choice_evidence(
                title, decision.thesis, decision.price_cents, decision.product_capabilities), "") if free_choice else (
                self._approved_evidence(plan, answer), "") if approved_plan else verify_demand_evidence(
                brief, research, self.competitor_verifier.verify,
                judge_problem=(prescreen.judge_problem if prescreen
                               else lambda quotes: judge_shared_problem(self.llm, quotes)),
                qualify_source=(prescreen.qualify_source if prescreen
                                else lambda author: judge_source_qualification(self.llm, author)),
                judge_fit=lambda authors, capabilities: judge_product_fit(
                    self.llm, title, decision.thesis or decision.rationale, capabilities, authors),
                product_capabilities=decision.product_capabilities,
                owner_match_review=self._owner_match_review,
                owner_approval_first=True,
                allow_synthetic=isinstance(self.llm, MockLLMClient),
                competitor_required=getattr(self.settings, "gate_competitor_required", True),
                banked_quotes=banked,
                qualify_below_build_minimum=getattr(self.settings, "probe_gate_enabled", False),
                commercial_required=getattr(self.settings, "gate_commercial_required", False),
                probe_commercial_satisfied=probe_satisfied,
                free_tool=free_tool,
            )
            # Round-2: gate outcomes folded into digest.source_reliability by
            # verify_demand_evidence must persist, or reliability never moves
            # on gate outcomes across sprints (seen-id dedupe alone only
            # prevents inflation).
            if (not self.settings.dry_run or self.settings.dry_run_sandbox is not None) \
                    and getattr(research, "source_reliability", None):
                self.state_store.save_source_reliability(research.source_reliability)
            if posts:
                evidence["tried_posts"] = sorted(posts)
            if self._free_tools:
                evidence["free_tools"] = self._free_tools
            if complaints := complaints_about_cited_products(research, evidence["verified"]["pain_quotes"]):
                evidence["competitor_complaints"] = complaints
            if prescreen is not None and prescreen.audit:
                evidence["prescreen_audit"] = prescreen.audit
                sprint.research_sources["local_prescreen"] = prescreen.summary()
            if (evidence.get("problem_match") or {}).get("owner_review", {}).get("status") == "pending":
                if free_tool:
                    self._request_free_tool(evidence)
                    evidence = {**evidence, "free_tool_plan": copy.deepcopy(evidence)}
                elif (not plan or answer.get("status") == "declined"  # one question at a time for one idea
                      or plan["problem_match"]["owner_review"]["match_key"]
                      == evidence["problem_match"]["owner_review"]["match_key"]):
                    if self._request_match_review(title, evidence, launch):
                        evidence = {**evidence, "match_plan": {**copy.deepcopy(evidence), "launch": launch}}
            if gap:
                # postponed, not rejected: missing evidence is not proof nobody wants it. The probe
                # gate may still pass it to the validation-landing-page stage (never a build/charge).
                probe = None
                if getattr(self.settings, "probe_gate_enabled", False) and not free_tool:  # the tool is the test
                    probe = probe_evaluation(
                        evidence,
                        min_qualified_sources=getattr(self.settings, "probe_min_qualified_sources", 1),
                        waitlist_target=getattr(self.settings, "probe_waitlist_target", 5),
                        allow_synthetic=isinstance(self.llm, MockLLMClient),
                    )
                opp = self._queue_opportunity(
                    title, vtype, decision.thesis or decision.rationale, gap, evidence, sprint, probe=probe)
                counted = demand_postponement_count(
                    opp.postponements, count_infra=getattr(self.settings, "gate_infra_failures_count", False))
                max_postponements = getattr(self.settings, "gate_max_demand_postponements", MAX_POSTPONEMENTS)
                probe_note = (
                    f" Probe-eligible: validation landing page stage "
                    f"(waitlist target {probe['waitlist_target']})."
                    if probe and probe.get("eligible") and opp.status == "probing" else ""
                )
                expired_note = " Idea is expired: no more retries without new evidence." if opp.status == "expired" else ""
                return (
                    f"Postponed launch of '{title}': {gap}. Queued as {opp.opportunity_id} "
                    f"(postponement {counted}/{max_postponements}).{probe_note}{expired_note}"
                )
            if (not free_tool or free_choice) and not self.settings.dry_run and not self.settings.artifact_vault_ready:
                return self._park_without_vault(title, vtype, launch["thesis"], evidence, sprint)
            # Batch 7 (§13.1/13.5): allocation is enforced and the pre-build
            # prediction is recorded immutably BEFORE the venture exists.
            # A cap violation parks the opportunity with a reason; a missing/
            # failed prediction recording fails closed (unless the owner
            # disabled AVC_PREDICTION_REQUIRED, an explicit policy change).
            venture_id = f"ven_{uuid.uuid4().hex[:8]}"
            commercial = evidence.get("commercial") or {}
            evidence_level = str(commercial.get("highest_level") or "none")
            bucket = bucket_for(
                venture_type=vtype.value, evidence_level=evidence_level,
                probe_validated=probe_satisfied) if not free_choice else "wildcard"
            prediction = prediction_from_gate(
                venture_id=venture_id, title=title, venture_type=vtype.value,
                price_cents=decision.price_cents, evidence=evidence,
                segment=(brief.target_audience if brief is not None else None),
                allocation_bucket=bucket,
                opportunity_id=(existing.opportunity_id if existing else None),
                is_simulated=self.settings.dry_run)
            # Channel diversity caps explicit distribution only. Never pass
            # prediction.expected_channel: it is derived from the scraper/
            # evidence source the pain quotes came from, not a distribution
            # commitment, and hard-capping on it blocked launches for merely
            # sharing an evidence source. No explicit channel is known at
            # launch unless the gate evidence carries one.
            explicit_channel = evidence.get("distribution_channel")
            explicit_channel = (explicit_channel.strip()
                                if isinstance(explicit_channel, str)
                                and explicit_channel.strip() else None)
            allocation = evaluate_allocation(
                venture_type=vtype.value, evidence_level=evidence_level,
                channel=explicit_channel,
                expected_cost_cents=prediction.expected_cost_cents,
                expected_build_hours=prediction.expected_build_hours,
                probe_validated=probe_satisfied,
                ventures=self.state_store.load_ventures(),
                opportunities=self.state_store.load_opportunities(),
                policy=self._allocation_policy())
            if not allocation.allowed and not free_choice:  # its slot is its own limit (_free_choice_slot_open)
                reason = ("portfolio allocation blocked launch: "
                          + "; ".join(allocation.reasons))
                opp = self._queue_opportunity(
                    title, vtype, decision.thesis or decision.rationale,
                    reason, evidence, sprint)
                return (f"Parked launch of '{title}': {reason}. Queued as "
                        f"{opp.opportunity_id}; it re-enters when the "
                        "portfolio window/caps allow (other buckets remain open).")
            stored_prediction = None
            try:
                stored_prediction = PredictionStore(
                    self.state_store.state_dir).append(prediction)
            except Exception as exc:  # noqa: BLE001
                if getattr(self.settings, "prediction_required", True):
                    reason = (f"prediction recording failed ({exc}); launch "
                              "parked fail-closed, no venture created")
                    opp = self._queue_opportunity(
                        title, vtype, decision.thesis or decision.rationale,
                        reason, evidence, sprint)
                    return f"Parked launch of '{title}': {reason}. Queued as {opp.opportunity_id}."
                logger.warning("Prediction recording failed, owner policy "
                               "allows proceeding without one: %s", exc)
            venture = VentureRecord(
                venture_id=venture_id,
                title=title,
                venture_type=vtype,
                phase=VenturePhase.SPEC,
                status=VentureStatus.BUILDING,  # so a launch that breaks off is picked up by the next sprint
                thesis=decision.thesis or decision.rationale,
                price_cents=decision.price_cents,
                dry_run=self.settings.dry_run,
            )
            venture.metadata.update(audience)
            venture.metadata["demand_evidence"] = evidence
            venture.metadata["demand_approval"] = demand_approval_record(venture.venture_id, evidence)
            venture.metadata["allocation_bucket"] = bucket
            venture.metadata["allocation"] = {
                "bucket": bucket, "shares_after": allocation.shares_after,
                "window_size": allocation.window_size,
                "distribution_channel": explicit_channel}
            if explicit_channel:
                venture.metadata["distribution_channel"] = explicit_channel
            if stored_prediction is not None:
                venture.metadata["prediction_required"] = True
                venture.metadata["prediction_status"] = "recorded"
                venture.metadata["prediction"] = {
                    "prediction_id": stored_prediction.prediction_id,
                    "content_hash": stored_prediction.content_hash,
                    "recorded_at": (stored_prediction.recorded_at.isoformat()
                                    if stored_prediction.recorded_at else None),
                    "evidence_level": stored_prediction.evidence_level,
                    "expected_segment": stored_prediction.expected_segment,
                    "expected_channel": stored_prediction.expected_channel,
                    "allocation_bucket": bucket,
                }
            else:
                venture.metadata["prediction_status"] = "missing_owner_policy"
            self.state_store.upsert_venture(venture)
            self._mark_opportunity_launched(venture)

        plugin = self.registry.get(venture.venture_type)
        if not plugin:
            return f"No VenturePlugin registered for {venture.venture_type.value}."

        if (
            self.settings.multi_sprint_mode
            and isinstance(plugin, (DigitalProductPlugin, WildcardExperimentPlugin))
            and decision.action == "launch_venture"
        ):
            return self._run_spec(plugin, venture, sprint, playbook_text)[1]

        # Round-2 single-shot/GPU-resume pre-gate: when a spec is already
        # persisted (resume, retry, GPU poll), gate BEFORE specialists burn
        # LLM calls. A fresh launch has no spec yet — the plugin generates
        # and gates it inside build(), and SpecGateBlocked below pauses
        # immediately instead of orphaning a BUILDING venture at count=1.
        artifact_dir = Path(venture.artifact_dir) if venture.artifact_dir else None
        if load_persisted_spec(venture, artifact_dir) is not None:
            pre_gaps: List[str] = []
            if gap := self._spec_gate_gap(venture):
                pre_gaps = list(venture.metadata.get("spec_blocking_gaps") or [gap])
            else:
                cached = self._cached_spec_review(venture)
                if cached is not None and (cached.get("blocking_gaps")
                                           or not cached.get("approved", True)):
                    pre_gaps = list(cached.get("blocking_gaps") or []) + (
                        [] if cached.get("approved") else ["spec review not approved"])
            if pre_gaps:
                venture.qa_feedback = "Spec gate blocked build: " + "; ".join(pre_gaps)
                self._mark_spec_blocked(venture, pre_gaps, immediate=True)
                self.state_store.upsert_venture(venture)
                return f"Spec gate blocked build of {venture.title}: {'; '.join(pre_gaps)}"

        build_notes, build_names = self._run_stage_specialists(
            SpecialtyStage.BUILD,
            f"Building {venture.title}: {venture.thesis}",
            sprint=sprint,
        )
        self._record_venture_contributors(venture, build_names)
        growth_notes, growth_names = self._run_stage_specialists(
            SpecialtyStage.GROWTH,
            f"Launch copy & positioning for {venture.title}: {venture.thesis}",
            sprint=sprint,
        )
        if growth_names:
            self._record_venture_contributors(venture, growth_names)
            venture.metadata["specialist_growth_notes"] = growth_notes

        self._emit_event(
            sprint,
            actor_role="BUILDER",
            kind="build_step",
            bubble_type="thought",
            room="builder_desk",
            mood="thinking",
            title=f"Building {venture.title}",
            text=f"Assembling {venture.title} ({venture.venture_type.value})...",
            venture_id=venture.venture_id,
        )
        eff_pb = _with_specialist_notes(playbook_text, build_notes)
        eff_pb += _evidence_note(venture)
        t_bld = time.perf_counter()
        try:
            if isinstance(plugin, (DigitalProductPlugin, WildcardExperimentPlugin)):
                venture = plugin.build(venture, playbook_text=eff_pb)
            else:
                venture = plugin.build(venture)
        except SpecGateBlocked as exc:
            # Immediate pause + human request: never orphan a BUILDING venture
            # at spec_blocked_count=1 for the finders to reselect every sprint.
            venture.qa_feedback = str(exc)
            self._mark_spec_blocked(venture, exc.gaps, immediate=True)
            self.state_store.upsert_venture(venture)
            return f"Spec gate blocked build of {venture.title}: {'; '.join(exc.gaps)}"
        self._emit_event(
            sprint,
            actor_role="BUILDER",
            kind="build_step",
            bubble_type="action",
            room="builder_desk",
            mood="neutral",
            title=f"Build Ready: {venture.title}",
            text=f"Completed build for {venture.title}; sending to QA.",
            duration_ms=int((time.perf_counter() - t_bld) * 1000),
            venture_id=venture.venture_id,
        )
        self.state_store.upsert_venture(venture)

        if venture.status == VentureStatus.AWAITING_GPU:
            jobs = self.state_store.load_gpu_queue()
            job = next((j for j in jobs if j.job_id == venture.gpu_job_id), None)
            if job:
                colab_url = ""
                if self.settings.github_repo_slug:
                    colab_url = (
                        f"https://colab.research.google.com/github/{self.settings.github_repo_slug}"
                        "/blob/main/colab/gpu_burst_worker.ipynb"
                    )
                self.telegram.send_gpu_burst_alert(job, colab_url=colab_url)
            self._emit_event(
                sprint,
                actor_role="BUILDER",
                kind="gpu_queue",
                bubble_type="action",
                room="gpu_rack",
                mood="thinking",
                title=f"Queued GPU Job {venture.gpu_job_id}",
                text=f"Waiting for Colab GPU render for {venture.title}.",
                venture_id=venture.venture_id,
            )
            return f"Built spec for {venture.title}; queued Colab GPU job {venture.gpu_job_id}."

        passed, venture, qa_result = self._validate_and_qa_with_repairs(
            plugin, venture, sprint, run_qa_critic=True
        )
        if not passed:
            if qa_result is not None:
                return (
                    f"QA VETOED {venture.title} (score={qa_result.score}): "
                    f"{qa_result.blocking_issues or qa_result.feedback}"
                )
            return f"Static validation failed for {venture.title}: {venture.qa_feedback}"

        return self._publish_or_request_secrets(plugin, venture, sprint=sprint)
