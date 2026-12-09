"""Base plugin interface and registry for venture verticals."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Dict, List, Optional, Tuple

from avc.models import VentureRecord, VentureType


class VenturePlugin(ABC):
    """Abstract vertical plugin (digital products, short videos, future Roblox, etc.)."""

    venture_type: VentureType

    @abstractmethod
    def build(self, venture: VentureRecord) -> VentureRecord:
        """Generate deliverable artifacts or enqueue a Colab GPU job."""

    @abstractmethod
    def static_validate(self, venture: VentureRecord) -> Tuple[bool, List[str]]:
        """Deterministic validation before LLM QA Critic review."""

    def repair(
        self,
        venture: VentureRecord,
        *,
        static_errors: List[str],
        qa_feedback: str,
        blocking_issues: List[str],
    ) -> VentureRecord:
        """Optional self-healing repair hook when static validation or QA fails."""
        return venture

    @abstractmethod
    def publish(self, venture: VentureRecord) -> VentureRecord:
        """Publish to the live storefront/platform (or simulate in dry_run mode)."""

    @abstractmethod
    def sync_metrics(self, ventures: List[VentureRecord]) -> List[tuple[str, int, str, str]]:
        """Return list of (venture_id, amount_cents, description, external_ref) for newly earned revenue."""


class VentureRegistry:
    """Registry mapping VentureType -> VenturePlugin."""

    def __init__(self) -> None:
        self._plugins: Dict[VentureType, VenturePlugin] = {}

    def register(self, plugin: VenturePlugin) -> None:
        self._plugins[plugin.venture_type] = plugin

    def get(self, venture_type: VentureType) -> Optional[VenturePlugin]:
        return self._plugins.get(venture_type)

    def list_types(self) -> List[VentureType]:
        return list(self._plugins.keys())
