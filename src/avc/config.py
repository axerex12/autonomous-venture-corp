"""Runtime configuration loaded from environment variables and .env."""

from __future__ import annotations

from pathlib import Path
from typing import List

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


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
    dry_run: bool = Field(default=False, validation_alias="AVC_DRY_RUN")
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
    max_repair_passes: int = Field(default=2, ge=0, le=5, validation_alias="AVC_MAX_REPAIR_PASSES")
    multi_sprint_mode: bool = Field(default=True, validation_alias="AVC_MULTI_SPRINT_MODE")
    enable_live_research: bool = Field(default=True, validation_alias="AVC_ENABLE_LIVE_RESEARCH")
    enable_playwright_check: bool = Field(default=True, validation_alias="AVC_ENABLE_PLAYWRIGHT_CHECK")
    allowed_vendors: List[str] = Field(
        default_factory=lambda: list(DEFAULT_ALLOWED_VENDORS),
        validation_alias="AVC_ALLOWED_VENDORS",
    )

    # Paths
    root_dir: Path = Field(default_factory=lambda: Path.cwd(), validation_alias="AVC_ROOT_DIR")
    state_dir: Path | None = Field(default=None, validation_alias="AVC_STATE_DIR")
    docs_dir: Path | None = Field(default=None, validation_alias="AVC_DOCS_DIR")

    # External API keys (direct env var names)
    gemini_api_key: str = Field(default="", validation_alias="GEMINI_API_KEY")
    groq_api_key: str = Field(default="", validation_alias="GROQ_API_KEY")
    openrouter_api_key: str = Field(default="", validation_alias="OPENROUTER_API_KEY")
    cerebras_api_key: str = Field(default="", validation_alias="CEREBRAS_API_KEY")
    mistral_api_key: str = Field(default="", validation_alias="MISTRAL_API_KEY")
    hf_api_token: str = Field(default="", validation_alias="HF_API_TOKEN")
    cloudflare_api_token: str = Field(default="", validation_alias="CLOUDFLARE_API_TOKEN")
    cloudflare_account_id: str = Field(default="", validation_alias="CLOUDFLARE_ACCOUNT_ID")
    stripe_secret_key: str = Field(default="", validation_alias="STRIPE_SECRET_KEY")
    stripe_currency: str = Field(default="usd", validation_alias="AVC_STRIPE_CURRENCY")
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

    @field_validator("allowed_vendors", mode="before")
    @classmethod
    def _parse_allowed_vendors(cls, value: object) -> List[str]:
        if isinstance(value, str):
            return [v.strip() for v in value.split(",") if v.strip()]
        if isinstance(value, list):
            return [str(v).strip() for v in value if str(v).strip()]
        return list(DEFAULT_ALLOWED_VENDORS)

    @property
    def resolved_state_dir(self) -> Path:
        return self.state_dir if self.state_dir is not None else self.root_dir / "state"

    @property
    def resolved_docs_dir(self) -> Path:
        return self.docs_dir if self.docs_dir is not None else self.root_dir / "docs"
