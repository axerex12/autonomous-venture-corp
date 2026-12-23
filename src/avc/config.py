"""Runtime configuration loaded from environment variables and .env."""

from __future__ import annotations

import ipaddress
from pathlib import Path
from typing import Annotated, Dict, List, Literal
from urllib.parse import urlsplit

from pydantic import Field, ValidationError, ValidationInfo, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


def validate_loopback_base_url(url: str) -> str:
    """Accept only http://<loopback IP literal>:<port>/v1, so local LLM traffic can never leave this machine.

    Host names (even "localhost") are refused: a hosts file or DNS could point them elsewhere.
    """
    if not isinstance(url, str) or url != url.strip() or any(ch.isspace() for ch in url):
        raise ValueError("local LLM base URL must be a plain string without whitespace")
    parts = urlsplit(url)
    if parts.scheme != "http":
        raise ValueError(f"local LLM base URL must use http, got {parts.scheme!r}")
    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        raise ValueError("local LLM base URL must not contain user info")
    if parts.query or parts.fragment or url.endswith(("?", "#")):
        raise ValueError("local LLM base URL must not contain a query or fragment")
    try:
        host_ip = ipaddress.ip_address(parts.hostname or "")
        port = parts.port
    except ValueError as exc:
        raise ValueError(f"local LLM base URL needs a loopback IP literal and a valid port: {exc}") from exc
    if isinstance(host_ip, ipaddress.IPv6Address) and host_ip.ipv4_mapped is not None:
        raise ValueError(f"local LLM base URL must not use IPv4-mapped IPv6 address: {host_ip}")
    if not host_ip.is_loopback:
        raise ValueError(f"local LLM base URL host {host_ip} is not a loopback address")
    if port is None:
        raise ValueError("local LLM base URL needs an explicit port")
    if parts.path.rstrip("/") != "/v1":
        raise ValueError(f"local LLM base URL path must be /v1, got {parts.path!r}")
    return url.rstrip("/")


DEFAULT_ALLOWED_VENDORS = [
    "gemini_api",
    "colab_compute",
    "cloudflare_registrar",
    "namecheap_api",
    "runpod_api",
]


class Settings(BaseSettings):
    """Application settings with AVC_ prefix for core flags and direct names for external keys."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
    )

    # Core AVC flags (env_prefix="AVC_" simulated via explicit validation aliases so mixed names work cleanly)
    dry_run: bool = Field(default=True, validation_alias="AVC_DRY_RUN")  # live only via explicit AVC_DRY_RUN=false
    # Wall-clock budget for all LLM calls in one sprint; the Actions job is killed at 30 min (setup ~2-3 min)
    sprint_deadline_seconds: int = Field(default=1200, validation_alias="AVC_SPRINT_DEADLINE_SECONDS")
    model: str = Field(default="gemini-4-hydrogen", validation_alias="AVC_MODEL")
    fallback_model: str = Field(default="", validation_alias="AVC_FALLBACK_MODEL")
    fast_model: str = Field(default="gemini-3.1-flash-lite", validation_alias="AVC_FAST_MODEL")
    use_search_grounding: bool = Field(default=False, validation_alias="AVC_USE_SEARCH_GROUNDING")
    rpm_limit: int = Field(default=10, ge=1, validation_alias="AVC_RPM_LIMIT")
    daily_call_budget: int = Field(default=300, ge=1, validation_alias="AVC_DAILY_CALL_BUDGET")
    smart_model_daily_cap: int = Field(default=18, ge=0, validation_alias="AVC_SMART_MODEL_DAILY_CAP")
    max_debate_rounds: int = Field(default=1, ge=1, le=5, validation_alias="AVC_MAX_DEBATE_ROUNDS")
    max_active_ventures: int = Field(default=3, ge=1, validation_alias="AVC_MAX_ACTIVE_VENTURES")
    qa_min_score: int = Field(default=75, ge=0, le=100, validation_alias="AVC_QA_MIN_SCORE")
    # Demand-gate loosening (2026-12-16): a cheap probe tier below the strict build gate, evidence
    # banked across sprints, and infra failures that never expire an opportunity. The probe tier only
    # marks an opportunity "probing" (validation landing page stage); it never builds or charges.
    probe_gate_enabled: bool = Field(default=True, validation_alias="AVC_PROBE_GATE_ENABLED")
    probe_min_qualified_sources: int = Field(default=1, ge=1, validation_alias="AVC_PROBE_MIN_QUALIFIED_SOURCES")
    probe_waitlist_target: int = Field(default=5, ge=1, validation_alias="AVC_PROBE_WAITLIST_TARGET")
    # Probe landing-page stage: a probing opportunity gets a static waitlist page under
    # docs/probes/<slug>/ (copy grounded in its stored evidence quotes, capture via the
    # existing AVC_EMAIL_CAPTURE_ENDPOINT). On by default like the probe gate; without a
    # capture endpoint no page is generated. Never builds, charges or launches by itself.
    probe_page_enabled: bool = Field(default=True, validation_alias="AVC_PROBE_PAGE_ENABLED")
    gate_bank_evidence: bool = Field(default=True, validation_alias="AVC_GATE_BANK_EVIDENCE")
    gate_infra_failures_count: bool = Field(default=False, validation_alias="AVC_GATE_INFRA_FAILURES_COUNT")
    # Advisory when set false: a verified competitor is recorded as confidence, but its absence no
    # longer postpones a launch. Default stays true (pre-loosening behaviour): stored approvals treat
    # a missing verified competitor as corrupted evidence, so flipping the default is a policy change
    # the owner should make explicitly via AVC_GATE_COMPETITOR_REQUIRED=false.
    gate_competitor_required: bool = Field(default=True, validation_alias="AVC_GATE_COMPETITOR_REQUIRED")
    gate_max_demand_postponements: int = Field(default=3, ge=1, validation_alias="AVC_GATE_MAX_DEMAND_POSTPONEMENTS")
    # vNext Batch 1: commercial-intent level recorded on every gate record; hard-requiring an
    # active-search/spend/commitment signal for a BUILD (probe still allowed) is owner policy,
    # off by default like the competitor flip, enabled via AVC_GATE_COMMERCIAL_REQUIRED=true.
    gate_commercial_required: bool = Field(default=False, validation_alias="AVC_GATE_COMMERCIAL_REQUIRED")
    # vNext Batch 2 probe lifecycle thresholds.
    probe_window_days: int = Field(default=14, ge=1, validation_alias="AVC_PROBE_WINDOW_DAYS")
    probe_min_visits_for_verdict: int = Field(default=50, ge=0, validation_alias="AVC_PROBE_MIN_VISITS_FOR_VERDICT")
    probe_commitment_target: int = Field(default=1, ge=1, validation_alias="AVC_PROBE_COMMITMENT_TARGET")
    # vNext Part 2 probe event read-back (Formspree/GoatCounter-style aggregates -> probe_events).
    # Default OFF: enabling it is an owner action (it reads live signup/visit data with a provider
    # token). The token itself is never a setting: only the NAME of the env var holding it is
    # configured here, and the value is read from the environment at call time, never stored/logged.
    probe_readback_enabled: bool = Field(default=False, validation_alias="AVC_PROBE_READBACK_ENABLED")
    probe_readback_provider: str = Field(default="", validation_alias="AVC_PROBE_READBACK_PROVIDER")
    probe_readback_endpoint: str = Field(default="", validation_alias="AVC_PROBE_READBACK_ENDPOINT")
    probe_readback_form_id: str = Field(default="", validation_alias="AVC_PROBE_READBACK_FORM_ID")
    probe_readback_token_env: str = Field(
        default="AVC_PROBE_READBACK_TOKEN", validation_alias="AVC_PROBE_READBACK_TOKEN_ENV")
    # Gemini review: visits and signups may come from different providers (e.g. GoatCounter
    # visits + Formspree signups); each falls back to the legacy single-provider keys above.
    probe_readback_signups_provider: str = Field(
        default="", validation_alias="AVC_PROBE_READBACK_SIGNUPS_PROVIDER")
    probe_readback_visits_provider: str = Field(
        default="", validation_alias="AVC_PROBE_READBACK_VISITS_PROVIDER")
    probe_readback_signups_endpoint: str = Field(
        default="", validation_alias="AVC_PROBE_READBACK_SIGNUPS_ENDPOINT")
    probe_readback_visits_endpoint: str = Field(
        default="", validation_alias="AVC_PROBE_READBACK_VISITS_ENDPOINT")
    probe_readback_signups_form_id: str = Field(
        default="", validation_alias="AVC_PROBE_READBACK_SIGNUPS_FORM_ID")
    probe_readback_signups_token_env: str = Field(
        default="", validation_alias="AVC_PROBE_READBACK_SIGNUPS_TOKEN_ENV")
    probe_readback_visits_token_env: str = Field(
        default="", validation_alias="AVC_PROBE_READBACK_VISITS_TOKEN_ENV")
    probe_verify_grace_minutes: int = Field(
        default=60, ge=0, validation_alias="AVC_PROBE_VERIFY_GRACE_MINUTES")
    # vNext Part 2 deployed-probe HTTP verification (read-only GET of the probe page).
    # Default OFF: a page file written is "deployed (unverified)" until the owner enables this.
    probe_verify_enabled: bool = Field(default=False, validation_alias="AVC_PROBE_VERIFY_ENABLED")
    # vNext Part 2 buyer-community research coverage (operator/business-owner/review-comparison
    # sources beyond the dev-heavy defaults). Default OFF, capped; enabling is an owner action.
    research_buyer_communities_enabled: bool = Field(
        default=False, validation_alias="AVC_RESEARCH_BUYER_COMMUNITIES_ENABLED")
    research_buyer_max_forums: int = Field(
        default=3, ge=1, le=6, validation_alias="AVC_RESEARCH_BUYER_MAX_FORUMS")
    # Research upgrade (2026-12-16): corroboration is the bottleneck, fetching is plain HTTP (no LLM
    # tokens), so breadth grows deterministically while prompt size stays capped. Code defaults preserve
    # pre-upgrade behaviour for tests/local runs; .env.example and the sprint workflow ship the wider
    # production values (30-day watch, 12 queries, variants on, deeper pile-ons).
    research_corpus_enabled: bool = Field(default=True, validation_alias="AVC_RESEARCH_CORPUS_ENABLED")
    research_corpus_max_records: int = Field(default=2000, ge=10, validation_alias="AVC_RESEARCH_CORPUS_MAX_RECORDS")
    research_watch_days: int = Field(default=7, ge=1, validation_alias="AVC_RESEARCH_WATCH_DAYS")
    research_max_watch_queries: int = Field(default=4, ge=1, le=24, validation_alias="AVC_RESEARCH_MAX_WATCH_QUERIES")
    research_query_variants_enabled: bool = Field(default=False, validation_alias="AVC_RESEARCH_QUERY_VARIANTS_ENABLED")
    research_prompt_max_records: int = Field(default=48, ge=1, le=96, validation_alias="AVC_RESEARCH_PROMPT_MAX_RECORDS")
    research_prompt_max_chars: int = Field(default=36000, ge=1000, validation_alias="AVC_RESEARCH_PROMPT_MAX_CHARS")
    research_discourse_topics_per_forum: int = Field(default=3, ge=1, le=10, validation_alias="AVC_RESEARCH_DISCOURSE_TOPICS_PER_FORUM")
    research_discourse_posts_per_topic: int = Field(default=20, ge=1, le=60, validation_alias="AVC_RESEARCH_DISCOURSE_POSTS_PER_TOPIC")
    research_funnel_metrics_enabled: bool = Field(default=True, validation_alias="AVC_RESEARCH_FUNNEL_METRICS_ENABLED")
    external_evidence_enabled: bool = Field(default=True, validation_alias="AVC_EXTERNAL_EVIDENCE_ENABLED")
    # Local pre-screen judge (2026-12-16): calibrated local qwen4-35b-a3b is a safe judge with weak
    # recall (3/6 genuine, 0/5 false accepts), so it answers gate judge calls first and only its
    # accepts are trusted; rejects escalate to the smart pool. Default OFF: enable only where a
    # local/self-hosted model actually runs (Axel's machine or his tunnel). In GitHub Actions with
    # no local provider reachable it degrades to normal routing, never a sprint failure.
    local_prescreen_enabled: bool = Field(default=False, validation_alias="AVC_PRESCREEN_LOCAL_ENABLED")
    # Persistent provider health (2026-12-16): failure/cooldown state survives across sprints in
    # state/provider_health.json instead of resetting, so a provider that died last sprint is not
    # retried first this sprint. Cooldown doubles per consecutive failure, capped.
    provider_health_enabled: bool = Field(default=True, validation_alias="AVC_PROVIDER_HEALTH_ENABLED")
    provider_cooldown_base_seconds: int = Field(
        default=1800, ge=0, validation_alias="AVC_PROVIDER_COOLDOWN_BASE_SECONDS")
    provider_cooldown_cap_seconds: int = Field(
        default=21600, ge=0, validation_alias="AVC_PROVIDER_COOLDOWN_CAP_SECONDS")
    max_repair_passes: int = Field(default=2, ge=0, le=5, validation_alias="AVC_MAX_REPAIR_PASSES")
    multi_sprint_mode: bool = Field(default=True, validation_alias="AVC_MULTI_SPRINT_MODE")
    enable_live_research: bool = Field(default=True, validation_alias="AVC_ENABLE_LIVE_RESEARCH")
    enable_playwright_check: bool = Field(default=True, validation_alias="AVC_ENABLE_PLAYWRIGHT_CHECK")
    require_playwright_qa: bool = Field(default=False, validation_alias="AVC_REQUIRE_PLAYWRIGHT_QA")
    # vNext Batch 4: capability acceptance tests are executed against real product
    # outputs as a mandatory QA gate. Disabling is an explicit owner policy change;
    # browser unavailability is recorded and, when Playwright is required, fails.
    # Batch 5: for ecosystem packs this is the ONLY way past target-environment
    # verification without a verified record — it is recorded in metadata/
    # approval as a waived_owner_policy verdict with its reason, never a pass,
    # and the landing page states the pack was not env-verified.
    qa_acceptance_required: bool = Field(default=True, validation_alias="AVC_QA_ACCEPTANCE_REQUIRED")
    qa_acceptance_timeout_seconds: int = Field(
        default=30, ge=5, le=300, validation_alias="AVC_QA_ACCEPTANCE_TIMEOUT_SECONDS")
    # NoDecode: a comma list from env/.env reaches _parse_allowed_vendors instead of failing as JSON
    allowed_vendors: Annotated[List[str], NoDecode] = Field(
        default_factory=lambda: list(DEFAULT_ALLOWED_VENDORS),
        validation_alias="AVC_ALLOWED_VENDORS",
    )
    treasury_per_sprint_limit_cents: int | None = Field(
        default=None, ge=0, validation_alias="AVC_TREASURY_PER_SPRINT_LIMIT_CENTS"
    )
    treasury_vendor_limits_cents: Dict[str, int] = Field(
        default_factory=dict, validation_alias="AVC_TREASURY_VENDOR_LIMITS_CENTS"
    )

    # Experimental local LLM backend. "local" = Ollama on loopback only, forced dry-run, no cloud provider.
    llm_backend: Literal["cloud", "local"] = Field(default="cloud", validation_alias="AVC_LLM_BACKEND")
    # Which loopback server runs the local model. "lmstudio" is opt-in and needs the model's GGUF file path
    # (pre-flight reads its vocabulary there) and an explicit base URL, e.g. http://127.0.0.1:1234/v1
    local_llm_server: Literal["ollama", "lmstudio"] = Field(default="ollama", validation_alias="AVC_LOCAL_LLM_SERVER")
    local_llm_gguf_path: str = Field(default="", validation_alias="AVC_LOCAL_LLM_GGUF_PATH")
    # LM Studio only: "off" asks for no hidden reasoning and refuses a reply that used any
    local_llm_reasoning: Literal["off", "on"] = Field(default="off", validation_alias="AVC_LOCAL_LLM_REASONING")
    local_llm_judge_reasoning: Literal["off", "on"] = Field(
        default="off", validation_alias="AVC_LOCAL_LLM_JUDGE_REASONING"
    )
    local_llm_base_url: str = Field(default="http://127.0.0.1:11434/v1", validation_alias="AVC_LOCAL_LLM_BASE_URL")
    local_llm_model: str = Field(default="qwen2.5:14b", validation_alias="AVC_LOCAL_LLM_MODEL")
    local_llm_timeout_seconds: int = Field(default=300, ge=10, validation_alias="AVC_LOCAL_LLM_TIMEOUT_SECONDS")
    # Must equal the Ollama server's context length (OLLAMA_CONTEXT_LENGTH); the prompt-size guard uses it
    local_llm_context_tokens: int = Field(default=32768, ge=2048, validation_alias="AVC_LOCAL_LLM_CONTEXT_TOKENS")
    local_llm_max_output_tokens: int = Field(
        default=8192, ge=256, validation_alias="AVC_LOCAL_LLM_MAX_OUTPUT_TOKENS"
    )
    # Covers pre-flight, model loading, warm-up and the whole sprint
    local_sprint_deadline_seconds: int = Field(
        default=3600, ge=60, validation_alias="AVC_LOCAL_SPRINT_DEADLINE_SECONDS"
    )
    # Local backend only. Watch mode is still a dry-run (nothing published, sent to customers or spent), but it
    # keeps one persistent sandbox so sprints build on each other, and Telegram really messages the owner.
    local_watch_mode: bool = Field(default=False, validation_alias="AVC_LOCAL_WATCH_MODE")

    # Paths
    root_dir: Path = Field(default_factory=lambda: Path.cwd(), validation_alias="AVC_ROOT_DIR")
    state_dir: Path | None = Field(default=None, validation_alias="AVC_STATE_DIR")
    docs_dir: Path | None = Field(default=None, validation_alias="AVC_DOCS_DIR")
    # Where dry-runs copy production state to (default <root>/.avc-dryrun); never committed
    dry_run_dir: Path | None = Field(default=None, validation_alias="AVC_DRY_RUN_DIR")
    # Set by isolate_dry_run_storage(): the sandbox this dry-run writes to
    dry_run_sandbox: Path | None = Field(default=None, validation_alias="AVC_DRY_RUN_SANDBOX")

    # External API keys (direct env var names)
    gemini_api_key: str = Field(default="", validation_alias="GEMINI_API_KEY")
    groq_api_key: str = Field(default="", validation_alias="GROQ_API_KEY")
    openrouter_api_key: str = Field(default="", validation_alias="OPENROUTER_API_KEY")
    cerebras_api_key: str = Field(default="", validation_alias="CEREBRAS_API_KEY")
    nvidia_api_key: str = Field(default="", validation_alias="NVIDIA_API_KEY")
    nvidia_smart_model: str = Field(default="moonshotai/kimi-k3.1-pro", validation_alias="AVC_NVIDIA_SMART_MODEL")
    nvidia_fast_model: str = Field(
        default="nvidia/nemotron-3.5-lightning-30b-a3b",
        validation_alias="AVC_NVIDIA_FAST_MODEL",
    )
    mistral_api_key: str = Field(default="", validation_alias="MISTRAL_API_KEY")
    hf_api_token: str = Field(default="", validation_alias="HF_API_TOKEN")
    cloudflare_api_token: str = Field(default="", validation_alias="CLOUDFLARE_API_TOKEN")
    cloudflare_account_id: str = Field(default="", validation_alias="CLOUDFLARE_ACCOUNT_ID")
    self_hosted_llm_url: str = Field(default="", validation_alias="SELF_HOSTED_LLM_URL")
    self_hosted_llm_model: str = Field(default="qwen2.5:14b", validation_alias="SELF_HOSTED_LLM_MODEL")
    self_hosted_llm_api_key: str = Field(default="", validation_alias="SELF_HOSTED_LLM_API_KEY")
    cf_access_client_id: str = Field(default="", validation_alias="CF_ACCESS_CLIENT_ID")
    cf_access_client_secret: str = Field(default="", validation_alias="CF_ACCESS_CLIENT_SECRET")
    # === Stripe (Legacy / Direct Digital Product Storefront) ===
    stripe_secret_key: str = Field(default="", validation_alias="STRIPE_SECRET_KEY")
    stripe_currency: str = Field(default="usd", validation_alias="AVC_STRIPE_CURRENCY")
    # === Polar.sh (Primary Merchant-of-Record Storefront & File Fulfillment) ===
    polar_access_token: str = Field(default="", validation_alias="POLAR_ACCESS_TOKEN")
    polar_api_base_url: str = Field(default="https://api.polar.sh/v1", validation_alias="AVC_POLAR_API_BASE_URL")
    polar_api_version: str = Field(default="2026-10", validation_alias="AVC_POLAR_API_VERSION")
    polar_currency: str = Field(default="usd", validation_alias="AVC_POLAR_CURRENCY")
    # === Storefront ===
    # === Storefront ===
    storefront_base_url: str = Field(default="", validation_alias="AVC_STOREFRONT_BASE_URL")
    storefront_hide_internal_nav: bool = Field(default=True, validation_alias="AVC_STOREFRONT_HIDE_INTERNAL_NAV")
    # Intelligence & routing flags
    enable_cross_model_review: bool = Field(default=False, validation_alias="AVC_ENABLE_CROSS_MODEL_REVIEW")
    skip_debate_when_unlaunchable: bool = Field(default=False, validation_alias="AVC_SKIP_DEBATE_WHEN_UNLAUNCHABLE")
    reddit_client_id: str = Field(default="", validation_alias="REDDIT_CLIENT_ID")
    reddit_client_secret: str = Field(default="", validation_alias="REDDIT_CLIENT_SECRET")
    # Sandbox & Iterative Builder
    sandbox_backend: Literal["none", "docker", "boat"] = Field(
        default="none", validation_alias="AVC_SANDBOX_BACKEND"
    )
    sandbox_docker_image: str = Field(default="avc-sandbox:latest", validation_alias="AVC_SANDBOX_DOCKER_IMAGE")
    boat_api_key: str = Field(default="", validation_alias="BOAT_API_KEY")
    enable_iterative_builder: bool = Field(default=False, validation_alias="AVC_ENABLE_ITERATIVE_BUILDER")
    builder_max_steps: int = Field(default=8, ge=1, le=20, validation_alias="AVC_BUILDER_MAX_STEPS")
    phases_per_sprint: int = Field(default=1, ge=1, le=4, validation_alias="AVC_PHASES_PER_SPRINT")
    # Modal serverless media worker
    modal_endpoint_url: str = Field(default="", validation_alias="MODAL_ENDPOINT_URL")
    modal_auth_token: str = Field(default="", validation_alias="MODAL_AUTH_TOKEN")
    # Phase 5: Automated Marketing & Closed-Loop Growth
    hashnode_api_token: str = Field(default="", validation_alias="HASHNODE_API_TOKEN")
    hashnode_publication_id: str = Field(default="", validation_alias="HASHNODE_PUBLICATION_ID")
    email_capture_endpoint: str = Field(default="", validation_alias="AVC_EMAIL_CAPTURE_ENDPOINT")
    lemonsqueezy_api_key: str = Field(default="", validation_alias="LEMONSQUEEZY_API_KEY")
    lemonsqueezy_store_id: str = Field(default="", validation_alias="LEMONSQUEEZY_STORE_ID")
    youtube_client_id: str = Field(default="", validation_alias="YOUTUBE_CLIENT_ID")
    youtube_client_secret: str = Field(default="", validation_alias="YOUTUBE_CLIENT_SECRET")
    youtube_refresh_token: str = Field(default="", validation_alias="YOUTUBE_REFRESH_TOKEN")
    telegram_bot_token: str = Field(default="", validation_alias="TELEGRAM_BOT_TOKEN")
    telegram_chat_id: str = Field(default="", validation_alias="TELEGRAM_CHAT_ID")
    github_repo_slug: str = Field(default="", validation_alias="GITHUB_REPO_SLUG")
    github_token: str = Field(default="", validation_alias="GITHUB_TOKEN")
    devto_api_key: str = Field(default="", validation_alias="DEVTO_API_KEY")
    bluesky_handle: str = Field(default="", validation_alias="BLUESKY_HANDLE")
    bluesky_app_password: str = Field(default="", validation_alias="BLUESKY_APP_PASSWORD")
    goatcounter_code: str = Field(default="", validation_alias="AVC_GOATCOUNTER_CODE")
    goatcounter_api_token: str = Field(default="", validation_alias="GOATCOUNTER_API_TOKEN")
    # Visits/clicks only feed traction classes after the owner has confirmed one live API response
    # (request format is verified against GoatCounter's source, not yet against a real site)
    goatcounter_verified: bool = Field(default=False, validation_alias="AVC_GOATCOUNTER_VERIFIED")
    # Traction review heuristics (diagnostic only; nothing is killed automatically)
    traction_review_days: int = Field(default=14, ge=1, validation_alias="AVC_TRACTION_REVIEW_DAYS")
    traction_min_visits: int = Field(default=100, ge=1, validation_alias="AVC_TRACTION_MIN_VISITS")
    traction_demand_visits: int = Field(default=300, ge=1, validation_alias="AVC_TRACTION_DEMAND_VISITS")
    traction_min_click_rate: float = Field(default=0.02, gt=0, le=1, validation_alias="AVC_TRACTION_MIN_CLICK_RATE")
    # Batch 6 CRO/checkout integrity: live pricing experiments are disabled
    # by default (fail closed). Enabling is an owner action after a variant
    # checkout at the exact displayed price is provisioned+verified and
    # variant funnel-event capture is verified. Copy-only changes at the
    # current price are not pricing experiments.
    cro_live_pricing_experiments_enabled: bool = Field(
        default=False, validation_alias="AVC_CRO_LIVE_PRICING_EXPERIMENTS_ENABLED")
    cro_min_sample_per_variant: int = Field(
        default=100, ge=1, validation_alias="AVC_CRO_MIN_SAMPLE_PER_VARIANT")
    # Batch 7 outcomes/calibration/playbook/portfolio (§13). Predictions are
    # recorded before building and are immutable; disabling the requirement
    # is an explicit owner policy change (ventures then carry no prediction
    # and can never train calibration). Portfolio allocation is enforced in
    # code at launch (replacing the old moonshot prompt hint): target mix
    # 70/20/10 exploit/explore/wildcard with hard caps, all owner-tunable.
    prediction_required: bool = Field(
        default=True, validation_alias="AVC_PREDICTION_REQUIRED")
    calibration_min_samples: int = Field(
        default=5, ge=1, validation_alias="AVC_CALIBRATION_MIN_SAMPLES")
    playbook_lesson_stale_days: int = Field(
        default=90, ge=1, validation_alias="AVC_PLAYBOOK_LESSON_STALE_DAYS")
    portfolio_allocation_enabled: bool = Field(
        default=True, validation_alias="AVC_PORTFOLIO_ALLOCATION_ENABLED")
    portfolio_window: int = Field(
        default=10, ge=1, validation_alias="AVC_PORTFOLIO_WINDOW")
    portfolio_min_window: int = Field(
        default=4, ge=1, validation_alias="AVC_PORTFOLIO_MIN_WINDOW")
    portfolio_exploit_target_share: float = Field(
        default=0.7, ge=0.0, le=1.0, validation_alias="AVC_PORTFOLIO_EXPLOIT_TARGET_SHARE")
    portfolio_explore_target_share: float = Field(
        default=0.2, ge=0.0, le=1.0, validation_alias="AVC_PORTFOLIO_EXPLORE_TARGET_SHARE")
    portfolio_wildcard_target_share: float = Field(
        default=0.1, ge=0.0, le=1.0, validation_alias="AVC_PORTFOLIO_WILDCARD_TARGET_SHARE")
    portfolio_wildcard_max_share: float = Field(
        default=0.3, ge=0.0, le=1.0, validation_alias="AVC_PORTFOLIO_WILDCARD_MAX_SHARE")
    portfolio_explore_max_share: float = Field(
        default=0.5, ge=0.0, le=1.0, validation_alias="AVC_PORTFOLIO_EXPLORE_MAX_SHARE")
    portfolio_max_venture_type_share: float = Field(
        default=0.6, ge=0.0, le=1.0, validation_alias="AVC_PORTFOLIO_MAX_VENTURE_TYPE_SHARE")
    portfolio_max_same_channel: int = Field(
        default=3, ge=1, validation_alias="AVC_PORTFOLIO_MAX_SAME_CHANNEL")
    portfolio_max_concurrent_builds: int = Field(
        default=3, ge=1, validation_alias="AVC_PORTFOLIO_MAX_CONCURRENT_BUILDS")
    portfolio_max_probing: int = Field(
        default=5, ge=0, validation_alias="AVC_PORTFOLIO_MAX_PROBING")
    portfolio_max_venture_budget_cents: int | None = Field(
        default=None, ge=0, validation_alias="AVC_PORTFOLIO_MAX_VENTURE_BUDGET_CENTS")
    portfolio_max_build_hours: float = Field(
        default=40.0, gt=0.0, validation_alias="AVC_PORTFOLIO_MAX_BUILD_HOURS")
    # one product at a time that the agents pick themselves, without demand evidence (owner's decision, 2026-12-23)
    free_choice_enabled: bool = Field(default=False, validation_alias="AVC_FREE_CHOICE_ENABLED")
    # False when the cloud has no AVC_ARTIFACT_KEY: a paid product's files would be public (artifact_vault.py)
    artifact_vault_ready: bool = Field(default=True, validation_alias="AVC_ARTIFACT_VAULT_READY")
    # Batch 8 context budgets + measured routing (§14). Budgets bound optional
    # prompt sections per agent; required gate/spec/QA sections are never
    # dropped. Routing reorders providers only on measured task outcomes with
    # a minimum sample on both sides; smart-cap pacing reserves cap for
    # judge/CEO/QA tasks. All owner-tunable, safe defaults.
    context_budget_ceo_tokens: int = Field(
        default=24000, ge=1000, validation_alias="AVC_CONTEXT_BUDGET_CEO_TOKENS")
    context_budget_builder_tokens: int = Field(
        default=24000, ge=1000, validation_alias="AVC_CONTEXT_BUDGET_BUILDER_TOKENS")
    context_budget_researcher_tokens: int = Field(
        default=20000, ge=1000, validation_alias="AVC_CONTEXT_BUDGET_RESEARCHER_TOKENS")
    routing_metrics_enabled: bool = Field(
        default=True, validation_alias="AVC_ROUTING_METRICS_ENABLED")
    routing_min_samples: int = Field(
        default=20, ge=1, validation_alias="AVC_ROUTING_MIN_SAMPLES")
    smart_cap_pacing_enabled: bool = Field(
        default=True, validation_alias="AVC_SMART_CAP_PACING_ENABLED")

    @field_validator("allowed_vendors", mode="before")
    @classmethod
    def _parse_allowed_vendors(cls, value: object) -> List[str]:
        if isinstance(value, str):
            return [v.strip() for v in value.split(",") if v.strip()]
        if isinstance(value, list):
            return [str(v).strip() for v in value if str(v).strip()]
        return list(DEFAULT_ALLOWED_VENDORS)

    @field_validator("portfolio_max_venture_budget_cents", mode="before")
    @classmethod
    def _empty_budget_is_unset(cls, value: object) -> object:
        # .env.example / workflow ship this empty = no per-venture cash cap
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("state_dir", "docs_dir", "dry_run_dir", "dry_run_sandbox", mode="before")
    @classmethod
    def _empty_path_is_unset(cls, value: object) -> object:
        # .env.example ships "AVC_DRY_RUN_DIR=": an empty value would become Path(".") and drop
        # dry-run sandboxes into the current (non-ignored) directory instead of <root>/.avc-dryrun
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator(
        "local_llm_server",
        "local_llm_gguf_path",
        "local_llm_reasoning",
        "local_llm_judge_reasoning",
        "local_llm_base_url",
        "local_llm_model",
        "local_llm_timeout_seconds",
        "local_llm_context_tokens",
        "local_llm_max_output_tokens",
        "local_sprint_deadline_seconds",
        mode="wrap",
    )
    @classmethod
    def _local_only(cls, value: object, handler, info: ValidationInfo) -> object:
        """Local settings are enforced strictly only when the local backend is selected.

        In cloud mode a bad local-only value must not break cloud sprints or other commands; the default is
        kept instead (cloud never reads these fields). llm_backend is declared first, so info.data has it.
        """
        local = info.data.get("llm_backend") == "local"
        try:
            parsed = handler(value)
            if info.field_name == "local_llm_base_url" and local:
                parsed = validate_loopback_base_url(parsed)
            return parsed
        except (ValidationError, ValueError):
            if local:
                raise
            return cls.model_fields[info.field_name].default

    @property
    def watch_mode(self) -> bool:
        return self.llm_backend == "local" and self.local_watch_mode

    def apply_local_backend_limits(self) -> None:
        """Local backend: always a dry-run, never execute generated code on host, use the local time budget.

        Called after every CLI/env override, so --live or AVC_DRY_RUN=false cannot turn it off.
        Playwright is only allowed in local mode when isolated inside the --network=none Docker sandbox.
        """
        self.dry_run = True
        if self.sandbox_backend != "docker":
            self.enable_playwright_check = False
        self.sprint_deadline_seconds = self.local_sprint_deadline_seconds

    @property
    def resolved_state_dir(self) -> Path:
        return self.state_dir if self.state_dir is not None else self.root_dir / "state"

    @property
    def resolved_docs_dir(self) -> Path:
        return self.docs_dir if self.docs_dir is not None else self.root_dir / "docs"
