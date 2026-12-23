"""Base plugin interface and registry for venture verticals."""

from __future__ import annotations

import hashlib
import json
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from avc.agents import (
    ProductSpec,
    QACriticAgent,
    SpecGateBlocked,
    spec_blocking_gaps,
    spec_missing_commercial_fields,
)
from avc.checkout_integrity import is_free_choice, is_free_tool
from avc.llm import BudgetExceededError, SprintDeadlineExceeded
from avc.models import VentureRecord, VentureType
from avc.qa_acceptance import run_acceptance_tests
from avc.research import fence_untrusted
from avc.sandbox import PREVIEW_DIR_NAME


def promised_capabilities_of(venture: VentureRecord) -> List[str]:
    caps = ((venture.metadata.get("demand_evidence") or {}).get("product_fit") or {}).get(
        "capabilities"
    ) or []
    return [str(c).strip() for c in caps if str(c).strip()]


def evidence_ids_of(venture: VentureRecord) -> List[str]:
    """Every evidence_id recorded in demand evidence (the only citable ids)."""
    found: List[str] = []

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                if key == "evidence_id" and isinstance(value, str) and value.strip():
                    if value.strip() not in found:
                        found.append(value.strip())
                else:
                    walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(venture.metadata.get("demand_evidence") or {})
    return found


def load_persisted_spec(venture: VentureRecord, artifact_dir: Optional[Path] = None) -> Optional[ProductSpec]:
    """Persisted spec only; None when absent/unreadable (never fabricated)."""
    try:
        if venture.spec:
            return ProductSpec.model_validate(venture.spec)
        if artifact_dir is not None:
            spec_path = Path(artifact_dir) / "spec.json"
            if spec_path.exists():
                return ProductSpec.model_validate_json(spec_path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 - unreadable spec must fail closed at the gate
        return None
    return None


def enforce_spec_gate(
    venture: VentureRecord,
    spec: Optional[ProductSpec],
    promised_capabilities: Optional[List[str]] = None,
) -> ProductSpec:
    """Batch 3 gate for every build/publish path. Records gaps on the venture
    and raises SpecGateBlocked (fail closed) before any code generation."""
    if spec is None:
        gaps = ["no ProductSpec: product cannot enter code generation without a gated spec"]
        venture.metadata["spec_blocking_gaps"] = gaps
        venture.qa_feedback = "Spec gate blocked build: " + "; ".join(gaps)
        raise SpecGateBlocked(gaps)
    gaps = spec_blocking_gaps(
        spec,
        promised_capabilities if promised_capabilities is not None else promised_capabilities_of(venture),
    )
    venture.metadata["spec_blocking_gaps"] = gaps
    venture.metadata["spec_missing_commercial_fields"] = spec_missing_commercial_fields(spec)
    if gaps:
        venture.qa_feedback = "Spec gate blocked build: " + "; ".join(gaps)
        raise SpecGateBlocked(gaps)
    return spec


def record_spec_gaps(venture: VentureRecord, spec: ProductSpec) -> List[str]:
    """Surface blocking/missing commercial fields at spec creation (no raise:
    the gate itself fires before code generation)."""
    gaps = spec_blocking_gaps(spec, promised_capabilities_of(venture))
    venture.metadata["spec_blocking_gaps"] = gaps
    venture.metadata["spec_missing_commercial_fields"] = spec_missing_commercial_fields(spec)
    return gaps


def review_gated_spec(
    venture: VentureRecord,
    spec: ProductSpec,
    builder: Any,
    promised_capabilities: Optional[List[str]] = None,
    *,
    qa_critic: Any = None,
) -> ProductSpec:
    """QACriticAgent.review_spec on an already deterministically gated spec,
    for every fallback build path (unconditional here; BUILD_CORE review is conditional on cross-model settings): blocking
    gaps / not-approved / a review that cannot run all fail closed with
    SpecGateBlocked before any blueprint/code generation. Budget/deadline
    exhaustion propagates so the sprint can stop and retry.

    The reviewer defaults to QACriticAgent(builder.llm) — the same LLM the
    boardroom's qa_critic wraps; callers may inject their own qa_critic."""
    # Canonical promised list (same formula as boardroom._spec_fingerprint):
    # an explicitly empty list must not suppress the spec fallback, or
    # short-video GPU resume fingerprints diverge and re-review every poll.
    promised = (
        promised_capabilities or promised_capabilities_of(venture)
        or list(spec.promised_capabilities)
    )
    # Round-2: honor the cached review of this exact spec (same fingerprint
    # formula as boardroom) — single-shot/GPU-resume retries must not burn a
    # fresh review_spec LLM call on an unchanged, already-approved spec.
    fingerprint = hashlib.sha256(json.dumps(
        {"spec": spec.model_dump(mode="json"), "promised": promised,
         "thesis": venture.thesis},
        sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")).hexdigest()
    cached = venture.metadata.get("spec_review")
    if (isinstance(cached, dict) and cached
            and venture.metadata.get("spec_review_fingerprint") == fingerprint):
        blocking = list(cached.get("blocking_gaps") or []) + (
            [] if cached.get("approved", True) else ["spec review not approved"])
        venture.metadata["spec_blocking_gaps"] = blocking
        if blocking:
            venture.qa_feedback = "Spec gate blocked build: " + "; ".join(blocking)
            raise SpecGateBlocked(blocking)
        return spec
    reviewer = qa_critic
    if reviewer is None:
        llm = getattr(builder, "llm", None)
        if llm is None:
            gaps = ["spec review could not run (no LLM available for QACriticAgent.review_spec)"]
            venture.metadata["spec_blocking_gaps"] = gaps
            venture.qa_feedback = "Spec gate blocked build: " + "; ".join(gaps)
            raise SpecGateBlocked(gaps)
        reviewer = QACriticAgent(llm)
    try:
        note = reviewer.review_spec(spec, promised, venture.thesis)
    except (BudgetExceededError, SprintDeadlineExceeded):
        raise
    except SpecGateBlocked:
        raise
    except Exception as exc:  # noqa: BLE001 - fail closed, never skip review silently
        gaps = [f"spec review could not run ({type(exc).__name__}: {exc})"]
        venture.metadata["spec_blocking_gaps"] = gaps
        venture.qa_feedback = "Spec gate blocked build: " + "; ".join(gaps)
        raise SpecGateBlocked(gaps) from exc
    venture.metadata["spec_review"] = note.model_dump(mode="json")
    venture.metadata["spec_review_fingerprint"] = fingerprint
    blocking = list(note.blocking_gaps) + ([] if note.approved else ["spec review not approved"])
    venture.metadata["spec_blocking_gaps"] = blocking
    if blocking:
        venture.qa_feedback = "Spec gate blocked build: " + "; ".join(blocking)
        raise SpecGateBlocked(blocking)
    return spec


def spec_review_guidance(venture: VentureRecord) -> str:
    """Non-blocking review gaps/guidance from review_gated_spec, fenced as
    data for the blueprint prompt (mirrors BUILD_CORE appending the note to
    its playbook). Empty when the review had nothing to add."""
    note = venture.metadata.get("spec_review") or {}
    if not (note.get("gaps") or note.get("implementation_guidance")):
        return ""
    return "\n\n" + fence_untrusted(
        "cross-model spec review",
        json.dumps(
            {"gaps": note.get("gaps") or [],
             "implementation_guidance": note.get("implementation_guidance") or ""},
            indent=1, ensure_ascii=False,
        ),
    )


def prepare_gated_spec(
    venture: VentureRecord,
    builder: Any,
    artifact_dir: Path,
    *,
    playbook_text: str = "",
    price_cents: Optional[int] = None,
    qa_critic: Any = None,
) -> ProductSpec:
    """Single-shot/fallback paths: reuse a persisted spec or generate one,
    persist it, then enforce the same gate as the multi-sprint BUILD_CORE path
    (deterministic spec_blocking_gaps, then QACriticAgent.review_spec).
    Raises SpecGateBlocked before any blueprint/code generation; callers must
    pass the returned spec into their blueprint builder."""
    artifact_dir = Path(artifact_dir)
    artifact_dir.mkdir(parents=True, exist_ok=True)
    promised = promised_capabilities_of(venture)
    spec = load_persisted_spec(venture, artifact_dir)
    if spec is None:
        spec = builder.create_product_spec(
            title=venture.title,
            thesis=venture.thesis,
            price_cents=price_cents or build_price(venture, 1200),
            playbook_text=playbook_text,
            venture_type=venture.venture_type,
            promised_capabilities=promised,
            supporting_evidence_ids=evidence_ids_of(venture),
            target_audience=str(venture.metadata.get("target_audience") or ""),
        )
    if promised:
        spec.promised_capabilities = promised
    venture.spec = spec.model_dump(mode="json")
    (artifact_dir / "spec.json").write_text(spec.model_dump_json(indent=2) + "\n", encoding="utf-8")
    # Deterministic gate first: a blocked spec never reaches review_spec or
    # blueprint generation. Then the QA spec review, same as BUILD_CORE.
    gated = enforce_spec_gate(venture, spec, promised)
    return review_gated_spec(venture, gated, builder, promised, qa_critic=qa_critic)


def core_failures(plugin: Any, artifact_dir: Path, spec: ProductSpec) -> List[str]:
    """Everything the built files fail right now, by the tests QA will run."""
    return list(plugin.validate_core(artifact_dir).errors) + run_acceptance_tests(
        artifact_dir, spec, venture_type=plugin.venture_type.value,
        require_browser=bool(plugin.require_playwright),
        timeout=10)["errors"]  # these files are on this computer: slower than that is broken


def keep_if_no_worse(artifact_dir: Path, change: Callable[[], None], failures: Callable[[], List[str]],
                     had: List[str]) -> List[str]:
    """Make the change, test again, and put every file back when more checks fail than before. Returns those failures;
    [] means the change stays."""
    def files() -> Dict[Path, bytes]:
        return {p: p.read_bytes() for p in artifact_dir.rglob("*") if p.is_file() and PREVIEW_DIR_NAME not in p.parts}

    before, broken = files(), None
    try:
        change()
        broken = failures()
    finally:
        worse = broken is None or len(broken) > len(had)  # None: stopped halfway
        if worse:
            for path in files().keys() - before.keys():
                path.unlink()
            for path, content in before.items():
                path.write_bytes(content)
    return broken if worse else []


def build_price(venture: VentureRecord, default: int) -> int:
    """The price to design for: 0 for a free tool, never the default."""
    return 0 if is_free_tool(venture.metadata) else venture.price_cents or default


def final_price(venture: VentureRecord, planned: int) -> int:
    """0 for a free tool, the price it was picked with for a free choice (never above $19), else the planned one."""
    return 0 if is_free_tool(venture.metadata) else venture.price_cents if is_free_choice(venture.metadata) else planned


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
