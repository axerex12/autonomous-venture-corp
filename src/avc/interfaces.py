"""Standardized runtime-checkable integration protocols for AVC subsystems."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Protocol, Tuple, Type, TypeVar, runtime_checkable

from pydantic import BaseModel

if TYPE_CHECKING:
    from avc.models import RevenueSyncReport, VentureRecord
    from avc.research import LiveMarketDigest
    from avc.sandbox import SandboxResult

T = TypeVar("T", bound=BaseModel)


@runtime_checkable
class LLMProviderProtocol(Protocol):
    """Contract shared by live, local, multi-provider, and mock LLM clients."""

    calls_made_in_run: int
    model_usage: dict[str, int]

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
        fast: bool = False,
    ) -> str: ...


@runtime_checkable
class ResearchSourceProtocol(Protocol):
    """Contract shared by live and mock market research scrapers."""

    def gather_digest(self) -> "LiveMarketDigest": ...


@runtime_checkable
class PublishingProviderProtocol(Protocol):
    """Contract shared by digital-product checkout publishers (Polar, Stripe, LemonSqueezy)."""

    def create_product(
        self,
        venture: "VentureRecord",
        sales_copy: str,
    ) -> Tuple[str, str]: ...


@runtime_checkable
class RevenueSyncProtocol(Protocol):
    """Contract shared by payment providers that support paginated revenue reconciliation."""

    def sync_revenue(
        self,
        ventures: List["VentureRecord"],
    ) -> List[tuple[str, int, str, str]]: ...

    def sync_revenue_with_report(
        self,
        ventures: List["VentureRecord"],
        *,
        max_pages: int = 200,
    ) -> Tuple[List[tuple[str, int, str, str]], "RevenueSyncReport"]: ...


@runtime_checkable
class SandboxProviderProtocol(Protocol):
    """Contract shared by isolated execution sandboxes (Docker, Boat VM, fail-closed)."""

    name: str

    def is_available(self) -> bool: ...

    def run_web_check(
        self,
        artifact_dir: Path,
        *,
        record_video: bool = False,
        timeout_seconds: int = 90,
        mandatory: bool = True,
    ) -> "SandboxResult": ...


@runtime_checkable
class GPUWorkerProtocol(Protocol):
    """Contract shared by serverless GPU media renderers (Modal, Colab)."""

    @property
    def is_configured(self) -> bool: ...

    def render_promo_video(
        self,
        *,
        venture_id: str,
        spec_path: Path,
        output_mp4: Path,
        demo_video_path: Optional[Path] = None,
    ) -> Dict[str, Any]: ...


__all__ = [
    "GPUWorkerProtocol",
    "LLMProviderProtocol",
    "PublishingProviderProtocol",
    "ResearchSourceProtocol",
    "RevenueSyncProtocol",
    "SandboxProviderProtocol",
]
