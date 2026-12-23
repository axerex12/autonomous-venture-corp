"""Settings. Every name is an environment variable; the secret names are the ones the GitHub workflow already uses."""

from __future__ import annotations

from pathlib import Path
from typing import Literal, Optional
from urllib.parse import urlparse

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore", populate_by_name=True)

    # -- how it runs
    dry_run: bool = Field(default=True, validation_alias="AVC_DRY_RUN")  # practice; live only with an explicit "false"
    sprint_seconds: int = Field(default=2700, ge=60, validation_alias="AVC_SPRINT_SECONDS")
    sprint_calls: int = Field(default=2000, ge=1, validation_alias="AVC_SPRINT_CALLS")  # only against a loop that never ends; time is the real limit
    root_dir: Path = Field(default_factory=Path.cwd, validation_alias="AVC_ROOT_DIR")
    state_dir: Optional[Path] = Field(default=None, validation_alias="AVC_STATE_DIR")
    docs_dir: Optional[Path] = Field(default=None, validation_alias="AVC_DOCS_DIR")
    dry_run_dir: Optional[Path] = Field(default=None, validation_alias="AVC_DRY_RUN_DIR")
    github_repo_slug: str = Field(default="", validation_alias="GITHUB_REPO_SLUG")
    site_url: str = Field(default="", validation_alias="AVC_STOREFRONT_BASE_URL")  # empty = the GitHub Pages address
    vault_ready: bool = Field(default=True, validation_alias="AVC_ARTIFACT_VAULT_READY")

    # -- models: "local" = only the one on this PC, practice; "pc" = that one and every free cloud one with a key; "cloud" = without the one on this PC
    llm_backend: Literal["cloud", "local", "pc"] = Field(default="cloud", validation_alias="AVC_LLM_BACKEND")
    local_llm_base_url: str = Field(default="http://127.0.0.1:1234/v1", validation_alias="AVC_LOCAL_LLM_BASE_URL")
    local_llm_model: str = Field(default="qwen4-35b-a3b", validation_alias="AVC_LOCAL_LLM_MODEL")
    local_eyes_model: str = Field(default="", validation_alias="AVC_LOCAL_EYES_MODEL")  # can see pictures; "" = nobody looks
    local_llm_context_tokens: int = Field(default=98304, ge=2048, validation_alias="AVC_LOCAL_LLM_CONTEXT_TOKENS")
    local_sprint_seconds: int = Field(default=2700, ge=60, validation_alias="AVC_LOCAL_SPRINT_DEADLINE_SECONDS")
    model: str = Field(default="gemini-4-hydrogen", validation_alias="AVC_MODEL")
    fallback_model: str = Field(default="gemini-3.6-flash", validation_alias="AVC_FALLBACK_MODEL")
    fast_model: str = Field(default="gemini-3.1-flash-lite", validation_alias="AVC_FAST_MODEL")
    nvidia_smart_model: str = Field(default="moonshotai/kimi-k3.1-pro", validation_alias="AVC_NVIDIA_SMART_MODEL")
    gemini_api_key: str = Field(default="", validation_alias="GEMINI_API_KEY")
    groq_api_key: str = Field(default="", validation_alias="GROQ_API_KEY")
    openrouter_api_key: str = Field(default="", validation_alias="OPENROUTER_API_KEY")
    cerebras_api_key: str = Field(default="", validation_alias="CEREBRAS_API_KEY")
    nvidia_api_key: str = Field(default="", validation_alias="NVIDIA_API_KEY")
    mistral_api_key: str = Field(default="", validation_alias="MISTRAL_API_KEY")
    hf_api_token: str = Field(default="", validation_alias="HF_API_TOKEN")
    cloudflare_api_token: str = Field(default="", validation_alias="CLOUDFLARE_API_TOKEN")
    cloudflare_account_id: str = Field(default="", validation_alias="CLOUDFLARE_ACCOUNT_ID")
    self_hosted_llm_url: str = Field(default="", validation_alias="SELF_HOSTED_LLM_URL")
    self_hosted_llm_model: str = Field(default="qwen4-35b-a3b", validation_alias="SELF_HOSTED_LLM_MODEL")
    self_hosted_llm_api_key: str = Field(default="", validation_alias="SELF_HOSTED_LLM_API_KEY")
    cf_access_client_id: str = Field(default="", validation_alias="CF_ACCESS_CLIENT_ID")
    cf_access_client_secret: str = Field(default="", validation_alias="CF_ACCESS_CLIENT_SECRET")

    # -- the shop and the places to post
    polar_access_token: str = Field(default="", validation_alias="POLAR_ACCESS_TOKEN")
    polar_api_base_url: str = Field(default="https://api.polar.sh/v1", validation_alias="AVC_POLAR_API_BASE_URL")
    polar_api_version: str = Field(default="2026-10", validation_alias="AVC_POLAR_API_VERSION")
    polar_currency: str = Field(default="usd", validation_alias="AVC_POLAR_CURRENCY")
    bluesky_handle: str = Field(default="", validation_alias="BLUESKY_HANDLE")
    bluesky_app_password: str = Field(default="", validation_alias="BLUESKY_APP_PASSWORD")
    devto_api_key: str = Field(default="", validation_alias="DEVTO_API_KEY")
    mastodon_url: str = Field(default="", validation_alias="MASTODON_URL")
    mastodon_access_token: str = Field(default="", validation_alias="MASTODON_ACCESS_TOKEN")
    telegram_channel: str = Field(default="", validation_alias="TELEGRAM_CHANNEL")
    avc_nostr_key: str = Field(default="", validation_alias="AVC_NOSTR_KEY")  # the workflow derives it, nobody has to make one
    avc_place_1_key: str = Field(default="", validation_alias="AVC_PLACE_1_KEY")  # five places the agents may choose themselves
    avc_place_2_key: str = Field(default="", validation_alias="AVC_PLACE_2_KEY")
    avc_place_3_key: str = Field(default="", validation_alias="AVC_PLACE_3_KEY")
    avc_place_4_key: str = Field(default="", validation_alias="AVC_PLACE_4_KEY")
    avc_place_5_key: str = Field(default="", validation_alias="AVC_PLACE_5_KEY")
    goatcounter_code: str = Field(default="", validation_alias="AVC_GOATCOUNTER_CODE")
    goatcounter_api_token: str = Field(default="", validation_alias="GOATCOUNTER_API_TOKEN")

    colab_credentials: str = Field(default="", validation_alias="AVC_COLAB_CREDENTIALS")  # path of the owner's Google sign-in file

    # -- the owner
    telegram_bot_token: str = Field(default="", validation_alias="TELEGRAM_BOT_TOKEN")
    telegram_chat_id: str = Field(default="", validation_alias="TELEGRAM_CHAT_ID")

    @field_validator("state_dir", "docs_dir", "dry_run_dir", mode="before")
    @classmethod
    def _empty_path_is_unset(cls, value: object) -> object:
        # "AVC_DRY_RUN_DIR=" would become Path(".") and put practice copies in the current folder
        return None if isinstance(value, str) and not value.strip() else value

    @property
    def state(self) -> Path:
        return self.state_dir or self.root_dir / "state"

    @property
    def docs(self) -> Path:
        """The website's folder. GitHub Pages serves docs/; anywhere else gets site/, and docs/ then only leads the way there."""
        return self.docs_dir or self.root_dir / ("site" if self.moved else "docs")

    @property
    def moved(self) -> bool:
        """The website lives at an address of its own, not on GitHub Pages, which does not allow shops."""
        return bool(self.public_url) and not (urlparse(self.public_url).hostname or "").endswith("github.io")

    @property
    def dry_runs(self) -> Path:
        return self.dry_run_dir or self.root_dir / ".avc-dryrun"

    @property
    def public_url(self) -> str:
        owner, _, repo = self.github_repo_slug.partition("/")
        return (self.site_url or (f"https://{owner}.github.io/{repo}" if owner and repo else "")).rstrip("/")

    @property
    def seconds(self) -> int:
        return self.local_sprint_seconds if self.llm_backend != "cloud" else self.sprint_seconds
