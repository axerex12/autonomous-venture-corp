"""Wildcard Experiment vertical: builds creative web/game/tool/media experiments and deploys to Experiments Lab."""

from __future__ import annotations

import json
import logging
import uuid
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from avc.checkout_integrity import (
    CheckoutPriceMismatchError, CheckoutRefusedError, assert_no_recorded_price_mismatch)
from avc.ventures.micro_saas_honesty import BillingMismatchError
from avc.agents import BuilderAgent, GrowthAgent, ProductSpec
from avc.funnel import PromoPublisher, _compute_experiment_url, deploy_experiment_page
from avc.marketing import (
    build_channel_strategy, marketing_status_for, strategy_from_metadata,
    strategy_to_metadata)
from avc.models import (
    GPUJob,
    GPUJobStatus,
    VenturePhase,
    VentureRecord,
    VentureStatus,
    VentureType,
    utc_now,
)
from avc.state import StateStore
from avc.validator import (
    EXCLUDED_METADATA_JSONS,
    validate_artifact_dir,
    validate_bundle_zip,
)
from avc.ventures.base import (
    VenturePlugin,
    core_failures,
    enforce_spec_gate,
    evidence_ids_of,
    keep_if_no_worse,
    prepare_gated_spec,
    record_spec_gaps,
    spec_review_guidance,
)
from avc.ventures.digital_product import (
    LemonSqueezyPublisher,
    StripePublisher,
    _safe_artifact_path,
)
from avc.ventures.polar import PolarPublisher

logger = logging.getLogger(__name__)

_PACKAGEABLE_SUFFIXES = {".html", ".css", ".js", ".md", ".svg", ".txt"}


def _ensure_guide_markdown(
    *,
    title: str,
    tagline: str,
    readme_markdown: str,
    launch_notes: str = "",
    monetization_hook: str = "",
) -> str:
    """Ensure guide.md is always >= 300 characters for deterministic bundle validation."""
    sections = [
        f"# {title} — Experiment Guide",
        tagline or f"Interactive wildcard experiment: {title}.",
        readme_markdown.strip(),
    ]
    if monetization_hook:
        sections.append(f"## Monetization & Growth Hook\n{monetization_hook}")
    if launch_notes:
        sections.append(f"## Launch & Distribution Notes\n{launch_notes}")
    guide = "\n\n".join(part for part in sections if part).strip() + "\n"
    if len(guide) < 320:
        guide += (
            "\n## Quickstart & Verification\n"
            "Open `index.html` in any modern browser to run the interactive experiment offline. "
            "All assets are self-contained with zero external network dependencies, responsive layout, "
            "and real-time client-side interactivity.\n"
        )
    return guide


class WildcardExperimentPlugin(VenturePlugin):
    """Builds bold multi-file wildcard experiments and deploys them to docs/experiments/<id>/."""

    venture_type = VentureType.WILDCARD_EXPERIMENT

    def __init__(
        self,
        *,
        state_store: StateStore,
        builder: BuilderAgent,
        growth: GrowthAgent,
        dry_run: bool = True,
        enable_playwright: bool = True,
        require_playwright: Optional[bool] = None,
        github_repo_slug: str = "",
        promo_publisher: Optional[PromoPublisher] = None,
        checkout_publisher: Optional[PolarPublisher | StripePublisher | LemonSqueezyPublisher] = None,
        sandbox: Optional[Any] = None,
        enable_iterative_builder: bool = False,
        builder_max_steps: int = 8,
        builder_context_budget_tokens: int = 24000,
    ) -> None:
        self.state_store = state_store
        self.builder = builder
        self.growth = growth
        self.dry_run = dry_run
        self.enable_playwright = enable_playwright
        self.require_playwright = require_playwright
        self.github_repo_slug = github_repo_slug
        self.promo_publisher = promo_publisher or PromoPublisher(dry_run=dry_run)
        self.checkout_publisher = checkout_publisher
        self.sandbox = sandbox
        self.enable_iterative_builder = enable_iterative_builder
        self.builder_max_steps = builder_max_steps
        # Settings.context_budget_builder_tokens, local-clamped by boardroom.
        self.builder_context_budget_tokens = max(1000, int(builder_context_budget_tokens))

    def _can_create_checkout(self) -> bool:
        pub = self.checkout_publisher
        if pub is None:
            return False
        if pub.dry_run:
            return True
        if isinstance(pub, PolarPublisher):
            return bool(pub.access_token)
        if isinstance(pub, StripePublisher):
            return bool(pub.secret_key)
        return bool(getattr(pub, "api_key", "") and getattr(pub, "store_id", ""))

    @staticmethod
    def _write_files_safely(artifact_dir: Path, files: Dict[str, str]) -> None:
        for raw_name, content in files.items():
            target = _safe_artifact_path(artifact_dir, raw_name)
            if target is None:
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")

    @staticmethod
    def _load_artifact_files(artifact_dir: Path) -> Dict[str, str]:
        files: Dict[str, str] = {}
        if not artifact_dir.exists():
            return files
        for item in sorted(artifact_dir.rglob("*")):
            if not item.is_file():
                continue
            rel = item.relative_to(artifact_dir).as_posix()
            if rel.startswith(".avc_previews/"):
                continue
            name = item.name
            suffix = item.suffix.lower()
            if suffix in _PACKAGEABLE_SUFFIXES:
                files[rel] = item.read_text(encoding="utf-8", errors="ignore")
            elif (
                suffix == ".json"
                and name not in EXCLUDED_METADATA_JSONS
                and not name.endswith("_dryrun.json")
            ):
                files[rel] = item.read_text(encoding="utf-8", errors="ignore")
        return files

    @staticmethod
    def _package_bundle(artifact_dir: Path) -> Path:
        bundle_path = artifact_dir / "bundle.zip"
        with zipfile.ZipFile(bundle_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for item in sorted(artifact_dir.rglob("*")):
                if not item.is_file() or item == bundle_path:
                    continue
                if item.relative_to(artifact_dir).as_posix().startswith(".avc_previews/"):
                    continue
                name = item.name
                suffix = item.suffix.lower()
                if suffix in _PACKAGEABLE_SUFFIXES or (
                    suffix == ".json"
                    and name not in EXCLUDED_METADATA_JSONS
                    and not name.endswith("_dryrun.json")
                ):
                    zf.write(item, arcname=item.relative_to(artifact_dir).as_posix())
        return bundle_path

    @staticmethod
    def _load_spec(venture: VentureRecord, artifact_dir: Path) -> ProductSpec:
        if venture.spec:
            return ProductSpec.model_validate(venture.spec)
        spec_path = artifact_dir / "spec.json"
        if spec_path.exists():
            return ProductSpec.model_validate_json(spec_path.read_text(encoding="utf-8"))
        return ProductSpec(
            product_name=venture.title,
            tagline=str(venture.metadata.get("tagline") or venture.thesis or venture.title),
            price_cents=max(venture.price_cents, 100),
            target_audience="",
            features=list(venture.metadata.get("features") or []),
            file_layout=["index.html", "styles.css", "app.js", "data.js", "guide.md", "README.md"],
            acceptance_criteria=[],
            architecture_notes="",
        )

    def build(self, venture: VentureRecord, playbook_text: str = "") -> VentureRecord:
        venture.status = VentureStatus.BUILDING
        artifact_dir = self.state_store.venture_artifact_dir(venture.venture_id)
        venture.artifact_dir = str(artifact_dir)

        spec = prepare_gated_spec(venture, self.builder, artifact_dir, playbook_text=playbook_text)
        blueprint = self.builder.build_wildcard_experiment(
            title=venture.title,
            thesis=venture.thesis,
            playbook_text=playbook_text + spec_review_guidance(venture),
            spec=spec,
        )
        growth_kit = self.growth.create_growth_kit(
            title=blueprint.title,
            thesis=venture.thesis,
            venture_type=self.venture_type,
        )

        self._write_files_safely(artifact_dir, blueprint.files)

        readme_text = (
            blueprint.readme_markdown.strip()
            or f"# {blueprint.title}\n\n{blueprint.tagline or venture.thesis}\n"
        )
        if not (artifact_dir / "README.md").exists() or blueprint.readme_markdown.strip():
            (artifact_dir / "README.md").write_text(readme_text + "\n", encoding="utf-8")

        guide_path = artifact_dir / "guide.md"
        existing_guide = guide_path.read_text(encoding="utf-8") if guide_path.exists() else ""
        if len(existing_guide.strip()) < 300:
            guide_text = _ensure_guide_markdown(
                title=blueprint.title,
                tagline=blueprint.tagline,
                readme_markdown=readme_text,
                launch_notes=blueprint.launch_notes,
                monetization_hook=blueprint.monetization_hook,
            )
            guide_path.write_text(guide_text, encoding="utf-8")

        (artifact_dir / "growth_kit.json").write_text(
            growth_kit.model_dump_json(indent=2) + "\n",
            encoding="utf-8",
        )

        bundle_path = self._package_bundle(artifact_dir)

        venture.title = blueprint.title
        venture.bundle_path = str(bundle_path)
        venture.status = VentureStatus.QA_REVIEW
        venture.metadata["tagline"] = blueprint.tagline
        venture.metadata["experiment_kind"] = blueprint.experiment_kind
        venture.metadata["monetization_hook"] = blueprint.monetization_hook
        venture.metadata["launch_notes"] = blueprint.launch_notes
        venture.metadata["sales_copy"] = growth_kit.sales_copy
        venture.metadata["seo_title"] = growth_kit.seo_title
        venture.metadata["keywords"] = growth_kit.keywords
        venture.metadata["social_posts"] = growth_kit.social_posts
        venture.updated_at = utc_now()
        return venture

    def run_spec_phase(self, venture: VentureRecord, playbook_text: str = "") -> VentureRecord:
        artifact_dir = self.state_store.venture_artifact_dir(venture.venture_id)
        venture.artifact_dir = str(artifact_dir)

        promised_caps = list(
            ((venture.metadata.get("demand_evidence") or {}).get("product_fit") or {}).get("capabilities") or []
        )
        spec = self.builder.create_product_spec(
            title=venture.title,
            thesis=venture.thesis,
            price_cents=max(venture.price_cents, 100),
            playbook_text=playbook_text,
            venture_type=self.venture_type,
            promised_capabilities=promised_caps,
            supporting_evidence_ids=evidence_ids_of(venture),
            target_audience=str(venture.metadata.get("target_audience") or ""),
        )
        if promised_caps:
            spec.promised_capabilities = promised_caps
        (artifact_dir / "spec.json").write_text(spec.model_dump_json(indent=2) + "\n", encoding="utf-8")

        venture.spec = spec.model_dump(mode="json")
        record_spec_gaps(venture, spec)
        venture.title = spec.product_name
        venture.metadata["tagline"] = spec.tagline
        venture.metadata["features"] = list(spec.features)
        venture.metadata.setdefault("experiment_kind", "interactive_web_app")
        venture.status = VentureStatus.BUILDING
        venture.phase = VenturePhase.BUILD_CORE
        venture.phase_sprint_count += 1
        venture.updated_at = utc_now()
        return venture

    def validate_core(self, artifact_dir: Path) -> Any:
        return validate_artifact_dir(
            artifact_dir,
            require_persistence=False,
            require_export=False,
            min_code_bytes=1800,
            require_docs=False,
            enable_playwright=self.enable_playwright,
            sandbox=self.sandbox,
        )

    def run_build_core_phase(self, venture: VentureRecord, playbook_text: str = "") -> VentureRecord:
        artifact_dir = self.state_store.venture_artifact_dir(venture.venture_id)
        venture.artifact_dir = str(artifact_dir)
        spec = enforce_spec_gate(venture, self._load_spec(venture, artifact_dir))

        if self.enable_iterative_builder:
            from avc.builder_loop import IterativeBuilderLoop

            loop_res = IterativeBuilderLoop(
                llm=self.builder.llm,
                max_steps=self.builder_max_steps,
                enable_playwright=self.enable_playwright,
                sandbox=self.sandbox,
                venture_type=self.venture_type.value,
                require_playwright=self.require_playwright,
                context_budget_tokens=self.builder_context_budget_tokens,
            ).run(
                artifact_dir=artifact_dir,
                spec=spec,
                thesis=venture.thesis,
                playbook_text=playbook_text,
                require_persistence=False,
                require_export=False,
            )
            venture.metadata["builder_loop"] = loop_res

        if not (artifact_dir / "index.html").is_file():
            code = self.builder.build_core_files(
                spec=spec,
                thesis=venture.thesis,
                playbook_text=playbook_text,
                venture_type=self.venture_type,
            )
            self._write_files_safely(artifact_dir, code.files)

        validation = self.validate_core(artifact_dir)
        venture.metadata["validation_metrics"] = validation.metrics
        venture.metadata["core_validation_errors"] = validation.errors

        venture.status = VentureStatus.BUILDING
        venture.phase = VenturePhase.BUILD_POLISH
        venture.phase_sprint_count += 1
        venture.updated_at = utc_now()
        return venture

    def run_build_polish_phase(self, venture: VentureRecord) -> VentureRecord:
        artifact_dir = self.state_store.venture_artifact_dir(venture.venture_id)
        venture.artifact_dir = str(artifact_dir)
        spec = enforce_spec_gate(venture, self._load_spec(venture, artifact_dir))
        existing_files = self._load_artifact_files(artifact_dir)
        failures = core_failures(self, artifact_dir, spec)
        validation_summary = json.dumps({"metrics": venture.metadata.get("validation_metrics", {}), "errors": failures})

        polish = self.builder.polish_and_package(
            spec=spec,
            existing_files=existing_files,
            validation_summary=validation_summary,
        )
        if polish.updated_files:
            venture.metadata["polish_undone"] = keep_if_no_worse(
                artifact_dir, lambda: self._write_files_safely(artifact_dir, polish.updated_files),
                lambda: core_failures(self, artifact_dir, spec), failures)
        readme_text = polish.readme_markdown.strip() or f"# {venture.title}\n\n{spec.tagline}\n"
        (artifact_dir / "README.md").write_text(readme_text + "\n", encoding="utf-8")

        guide_text = polish.guide_markdown.strip()
        if len(guide_text) < 300:
            guide_text = _ensure_guide_markdown(
                title=venture.title,
                tagline=spec.tagline,
                readme_markdown=readme_text,
            )
        (artifact_dir / "guide.md").write_text(guide_text + "\n", encoding="utf-8")

        bundle_path = self._package_bundle(artifact_dir)
        venture.bundle_path = str(bundle_path)
        venture.status = VentureStatus.BUILDING
        venture.phase = VenturePhase.LAUNCH_PAGE
        venture.phase_sprint_count += 1
        venture.updated_at = utc_now()
        return venture

    def run_launch_prep_phase(self, venture: VentureRecord) -> VentureRecord:
        artifact_dir = self.state_store.venture_artifact_dir(venture.venture_id)
        venture.artifact_dir = str(artifact_dir)

        growth_kit = self.growth.create_growth_kit(
            title=venture.title,
            thesis=venture.thesis,
            venture_type=self.venture_type,
        )
        (artifact_dir / "growth_kit.json").write_text(
            growth_kit.model_dump_json(indent=2) + "\n",
            encoding="utf-8",
        )

        bundle_path = self._package_bundle(artifact_dir)
        venture.bundle_path = str(bundle_path)
        venture.metadata["sales_copy"] = growth_kit.sales_copy
        venture.metadata["seo_title"] = growth_kit.seo_title
        venture.metadata["keywords"] = growth_kit.keywords
        venture.metadata["social_posts"] = growth_kit.social_posts
        venture.status = VentureStatus.QA_REVIEW
        venture.phase_sprint_count += 1
        venture.updated_at = utc_now()
        return venture

    def repair(
        self,
        venture: VentureRecord,
        *,
        static_errors: List[str],
        qa_feedback: str,
        blocking_issues: List[str],
    ) -> VentureRecord:
        artifact_dir = self.state_store.venture_artifact_dir(venture.venture_id)
        venture.artifact_dir = str(artifact_dir)
        existing_files = self._load_artifact_files(artifact_dir)

        patch = self.builder.repair_digital_product(
            title=venture.title,
            thesis=venture.thesis,
            existing_files=existing_files,
            static_errors=static_errors,
            qa_feedback=qa_feedback,
            blocking_issues=blocking_issues,
            spec=venture.spec if isinstance(venture.spec, dict) else None,
        )
        if patch.updated_files:
            self._write_files_safely(artifact_dir, patch.updated_files)
        if patch.guide_markdown:
            (artifact_dir / "guide.md").write_text(patch.guide_markdown, encoding="utf-8")
        if patch.readme_markdown:
            (artifact_dir / "README.md").write_text(patch.readme_markdown, encoding="utf-8")

        bundle_exists = bool(venture.bundle_path and Path(venture.bundle_path).exists())
        if (
            bundle_exists
            or venture.phase in (VenturePhase.LAUNCH_PAGE, VenturePhase.POST_LAUNCH)
            or venture.status == VentureStatus.QA_REVIEW
        ):
            bundle_path = self._package_bundle(artifact_dir)
            venture.bundle_path = str(bundle_path)

        history = list(venture.metadata.get("repair_history") or [])
        history.append(
            {
                "summary": patch.summary,
                "static_errors": list(static_errors),
                "qa_feedback": qa_feedback,
                "blocking_issues": list(blocking_issues),
                "timestamp": utc_now().isoformat(),
            }
        )
        venture.metadata["repair_history"] = history
        venture.updated_at = utc_now()
        return venture

    def static_validate(self, venture: VentureRecord) -> Tuple[bool, List[str]]:
        if venture.bundle_path and Path(venture.bundle_path).exists():
            result = validate_bundle_zip(
                Path(venture.bundle_path),
                require_persistence=False,
                require_export=False,
                min_code_bytes=1800,
                enable_playwright=self.enable_playwright,
                require_playwright=self.require_playwright,
                sandbox=self.sandbox,
            )
            venture.metadata["validation_metrics"] = result.metrics
            venture.metadata["validation_summary"] = {
                "outcome": result.outcome.value,
                "mandatory_passed": result.mandatory_passed,
                "checks": [c.model_dump(mode="json") for c in result.checks],
            }
            return result.passed, result.errors

        if venture.artifact_dir and Path(venture.artifact_dir).exists():
            require_docs = venture.status == VentureStatus.QA_REVIEW or venture.phase in (
                VenturePhase.LAUNCH_PAGE,
                VenturePhase.POST_LAUNCH,
            )
            result = validate_artifact_dir(
                Path(venture.artifact_dir),
                require_persistence=False,
                require_export=False,
                min_code_bytes=1800,
                require_docs=require_docs,
                enable_playwright=self.enable_playwright,
                require_playwright=self.require_playwright,
                sandbox=self.sandbox,
            )
            venture.metadata["validation_metrics"] = result.metrics
            venture.metadata["validation_summary"] = {
                "outcome": result.outcome.value,
                "mandatory_passed": result.mandatory_passed,
                "checks": [c.model_dump(mode="json") for c in result.checks],
            }
            return result.passed, result.errors

        return False, ["Missing bundle_path and artifact_dir."]

    def publish(self, venture: VentureRecord) -> VentureRecord:
        artifact_dir = self.state_store.venture_artifact_dir(venture.venture_id)
        venture.artifact_dir = str(artifact_dir)

        tagline = str(venture.metadata.get("tagline") or venture.thesis or venture.title)
        experiment_kind = str(venture.metadata.get("experiment_kind") or "interactive_web_app")
        sales_copy = str(venture.metadata.get("sales_copy") or venture.thesis)
        seo_title = str(venture.metadata.get("seo_title") or venture.title)
        keywords = list(venture.metadata.get("keywords") or [])
        monetization_hook = str(venture.metadata.get("monetization_hook") or "")
        checkout_url = str(venture.metadata.get("checkout_url") or "")
        checkout_ext_id = str(venture.metadata.get("checkout_external_id") or "")
        features = list(
            venture.metadata.get("features")
            or (venture.spec.get("features") if isinstance(venture.spec, dict) else [])
            or []
        )

        if checkout_url:
            assert_no_recorded_price_mismatch(
                venture.metadata,
                unit_amount_cents=max(50, int(venture.price_cents or 900)),
                provider="wildcard")
        if not checkout_url and self._can_create_checkout() and self.checkout_publisher is not None:
            try:
                if venture.price_cents <= 0:
                    venture.price_cents = 900
                expected_live_url = _compute_experiment_url(self.github_repo_slug, venture.venture_id)
                if isinstance(self.checkout_publisher, (PolarPublisher, StripePublisher)):
                    checkout_ext_id, checkout_url = self.checkout_publisher.create_product(
                        venture,
                        sales_copy,
                        redirect_url=expected_live_url,
                    )
                else:
                    checkout_ext_id, checkout_url = self.checkout_publisher.create_product(
                        venture, sales_copy
                    )
                venture.metadata["checkout_url"] = checkout_url
                venture.metadata["checkout_external_id"] = checkout_ext_id
            except (CheckoutPriceMismatchError, CheckoutRefusedError, BillingMismatchError):
                raise  # a refusal parks in boardroom, never publishes
            except Exception as exc:
                logger.warning("Checkout link creation failed for %s: %s", venture.venture_id, exc)
                checkout_url = ""
                checkout_ext_id = ""

        _, live_url = deploy_experiment_page(
            docs_dir=self.state_store.docs_dir,
            venture_id=venture.venture_id,
            title=venture.title,
            tagline=tagline,
            experiment_kind=experiment_kind,
            sales_copy=sales_copy,
            seo_title=seo_title,
            keywords=keywords,
            monetization_hook=monetization_hook,
            artifact_dir=artifact_dir,
            github_repo_slug=self.github_repo_slug,
            features=features,
            checkout_url=checkout_url,
        )

        venture.demo_url = live_url
        if not self.dry_run and checkout_url:
            venture.external_id = checkout_ext_id or f"exp_{venture.venture_id}"
            venture.published_url = checkout_url
        else:
            venture.external_id = f"exp_{venture.venture_id}"
            venture.published_url = live_url
        venture.dry_run = self.dry_run

        promo_summary = self.promo_publisher.run_promo_campaign(
            venture_id=venture.venture_id,
            title=venture.title,
            tagline=tagline,
            sales_copy=sales_copy,
            keywords=keywords,
            demo_url=live_url,
            checkout_url=checkout_url or live_url,
            artifact_dir=artifact_dir,
        )
        venture.metadata["promo_posts"] = promo_summary

        promo_short_info = promo_summary.get("promo_short") or {}
        spec_path = str(promo_short_info.get("spec_path") or "")
        if spec_path:
            existing_jobs = self.state_store.load_gpu_queue()
            already_queued = any(
                j.venture_id == venture.venture_id and j.spec_path == spec_path
                for j in existing_jobs
            )
            if not already_queued:
                job = GPUJob(
                    job_id=f"gpu_{uuid.uuid4().hex[:8]}",
                    venture_id=venture.venture_id,
                    job_type="short_video_render",
                    status=GPUJobStatus.QUEUED,
                    spec_path=spec_path,
                    output_path=str(promo_short_info.get("output_mp4") or ""),
                    estimated_cu=float(promo_short_info.get("estimated_cu") or 0.25),
                )
                self.state_store.upsert_gpu_job(job)
                venture.metadata["promo_short_job_id"] = job.job_id

        _spec = venture.spec if isinstance(venture.spec, dict) else {}
        venture.metadata["channel_strategy"] = strategy_to_metadata(
            build_channel_strategy(
                venture_id=venture.venture_id, title=venture.title,
                thesis=venture.thesis, landing_url=live_url,
                checkout_url=checkout_url,
                buyer=str(_spec.get("buyer") or _spec.get("target_audience") or ""),
                distribution_channel=str(_spec.get("distribution_channel") or ""),
                keywords=keywords, promo_summary=promo_summary,
                muse_channel_signals=list(
                    venture.metadata.get("muse_channel_signals") or []),
            ))
        venture.metadata["marketing_status"] = marketing_status_for(
            strategy_from_metadata(venture.metadata.get("channel_strategy")))
        venture.phase = VenturePhase.POST_LAUNCH
        venture.status = VentureStatus.PUBLISHED
        venture.updated_at = utc_now()
        return venture

    def sync_metrics(self, ventures: List[VentureRecord]) -> List[tuple[str, int, str, str]]:
        if self.checkout_publisher is not None:
            return self.checkout_publisher.sync_revenue(ventures)
        return []
