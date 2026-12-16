"""Micro-SaaS vertical: source-code starter kits (Cloudflare Worker / VPS Docker).

Batch 5 honesty: AVC has no safe deployment path (no wrangler/deploy code;
the Cloudflare credential is Workers-AI-only; no VPS target), so builds ship
as labelled starter kits -- never as a live hosted service -- unless a
complete operational deployment record proves otherwise (micro_saas_honesty).
"""

from __future__ import annotations

import ast
import json
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from avc.agents import BuilderAgent, GrowthAgent
from avc.funnel import (
    PromoPublisher,
    _compute_demo_url,
    deploy_product_landing_page,
    slugify_title,
)
from avc.checkout_integrity import recorded_checkout_price
from avc.marketing import (
    build_channel_strategy, marketing_status_for, strategy_from_metadata,
    strategy_to_metadata)
from avc.models import VenturePhase, VentureRecord, VentureStatus, VentureType, utc_now
from avc.sandbox import PREVIEW_DIR_NAME
from avc.state import StateStore
from avc.validator import (
    EXCLUDED_METADATA_JSONS,
    _find_unfinished_markers,
    _is_stub_python,
    check_js_syntax,
)
from avc.ventures.base import VenturePlugin, prepare_gated_spec, spec_review_guidance
from avc.ventures.digital_product import (
    LemonSqueezyPublisher,
    StripePublisher,
    _safe_artifact_path,
)
from avc.ventures.micro_saas_honesty import (
    BillingMismatchError,
    apply_honesty_metadata,
    ensure_honest_docs,
    honest_copy,
    normalize_billing_interval,
    publisher_billing_blockers,
    scrub_live_claims,
    verify_billing_payload,
)
from avc.ventures.polar import PolarPublisher

_SAAS_SUFFIXES = {".html", ".css", ".js", ".mjs", ".py", ".md", ".toml", ".txt", ".json"}


def validate_micro_saas(artifact_dir: Path, deploy_target: str) -> Tuple[bool, List[str], Dict[str, Any]]:
    """Structural validation for Cloudflare Worker or VPS Docker micro-SaaS bundles.

    Runtime exercise (Batch 4 acceptance tests) runs in the boardroom QA
    loop via avc.qa_acceptance; this never claims deployment."""
    root = Path(artifact_dir)
    errors: List[str] = []
    metrics: Dict[str, Any] = {"deploy_target": deploy_target, "file_count": 0, "total_code_bytes": 0,
                               "deployment_state": "not_deployed_starter_kit", "is_deployed": False}

    if not root.is_dir():
        return False, [f"Artifact directory does not exist: {root}"], metrics

    guide = root / "guide.md"
    readme = root / "README.md"
    if not guide.is_file() or len(guide.read_text(encoding="utf-8", errors="ignore").strip()) < 300:
        errors.append("guide.md missing or shorter than 300 characters.")
    if not readme.is_file() or not readme.read_text(encoding="utf-8", errors="ignore").strip():
        errors.append("README.md missing or empty.")
    # Batch 5: bundle must label itself a starter kit with deploy instructions;
    # an undeployed bundle may not present as a deployed/hosted service.
    docs_text = ""
    for name in ("README.md", "guide.md", "DEPLOYMENT.md"):
        doc = root / name
        if doc.is_file():
            docs_text += doc.read_text(encoding="utf-8", errors="ignore") + "\n"
    low = docs_text.lower()
    if "starter kit" not in low or "not a hosted" not in low:
        errors.append("Docs must label the bundle a source-code starter kit (not a hosted service).")
    if not (root / "DEPLOYMENT.md").is_file():
        errors.append("DEPLOYMENT.md missing (deployment instructions required).")
    elif not any(k in low for k in ("wrangler deploy", "docker build", "docker run", "docker compose")):
        errors.append("DEPLOYMENT.md lacks concrete deployment commands.")
    if not (root / "index.html").is_file():
        errors.append("index.html missing.")

    js_sources: Dict[str, str] = {}
    py_sources: Dict[str, str] = {}
    for item in sorted(root.rglob("*")):
        if not item.is_file() or item.name == "bundle.zip":
            continue
        rel = item.relative_to(root).as_posix()
        if rel.startswith(f"{PREVIEW_DIR_NAME}/"):
            continue
        if item.name in EXCLUDED_METADATA_JSONS or item.name.endswith("_dryrun.json"):
            continue
        metrics["file_count"] += 1
        metrics["total_code_bytes"] += item.stat().st_size
        text = item.read_text(encoding="utf-8", errors="ignore")
        errors.extend(_find_unfinished_markers(text, rel))
        suf = item.suffix.lower()
        if suf in {".js", ".mjs"}:
            js_sources[rel] = text
        elif suf == ".py":
            py_sources[rel] = text

    if js_sources:
        errors.extend(check_js_syntax(js_sources))

    if deploy_target == "cloudflare_worker":
        worker = root / "worker.js"
        if not worker.is_file():
            errors.append("cloudflare_worker target requires worker.js.")
        elif "fetch" not in worker.read_text(encoding="utf-8", errors="ignore"):
            errors.append("worker.js must define a fetch handler.")
    else:
        app_py = root / "app.py"
        if not app_py.is_file():
            errors.append("vps_docker target requires app.py.")
        else:
            code = app_py.read_text(encoding="utf-8", errors="ignore")
            try:
                ast.parse(code)
            except SyntaxError as exc:
                errors.append(f"Python syntax error in app.py: {exc}")
            if len(code.encode("utf-8")) < 500 or _is_stub_python(code):
                errors.append("app.py is a stub (<500 bytes or empty function bodies).")

    return len(errors) == 0, errors, metrics


class MicroSaaSPlugin(VenturePlugin):
    """Builds/publishes micro-SaaS source-code starter kits (not hosted services)."""

    venture_type = VentureType.MICRO_SAAS

    def __init__(
        self,
        *,
        state_store: StateStore,
        builder: BuilderAgent,
        growth: GrowthAgent,
        publisher: PolarPublisher | StripePublisher | LemonSqueezyPublisher,
        github_repo_slug: str = "",
        promo_publisher: Optional[PromoPublisher] = None,
        storefront_base_url: str = "",
        hide_internal_nav: bool = True,
    ) -> None:
        self.state_store = state_store
        self.builder = builder
        self.growth = growth
        self.publisher = publisher
        self.github_repo_slug = github_repo_slug
        self.promo_publisher = promo_publisher or PromoPublisher(dry_run=publisher.dry_run)
        self.storefront_base_url = storefront_base_url.strip().rstrip("/")
        self.hide_internal_nav = hide_internal_nav

    @staticmethod
    def _write_files_safely(artifact_dir: Path, files: Dict[str, str]) -> None:
        for raw_name, content in files.items():
            target = _safe_artifact_path(artifact_dir, raw_name)
            if target is None:
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")

    @staticmethod
    def _package_bundle(artifact_dir: Path) -> Path:
        bundle_path = artifact_dir / "bundle.zip"
        with zipfile.ZipFile(bundle_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for item in sorted(artifact_dir.rglob("*")):
                if not item.is_file() or item == bundle_path:
                    continue
                rel = item.relative_to(artifact_dir).as_posix()
                if rel.startswith(f"{PREVIEW_DIR_NAME}/"):
                    continue
                if item.name in EXCLUDED_METADATA_JSONS or item.name.endswith("_dryrun.json"):
                    continue
                if item.suffix.lower() in _SAAS_SUFFIXES or item.name == "Dockerfile":
                    zf.write(item, arcname=rel)
        return bundle_path

    def build(self, venture: VentureRecord, playbook_text: str = "") -> VentureRecord:
        venture.status = VentureStatus.BUILDING
        artifact_dir = self.state_store.venture_artifact_dir(venture.venture_id)
        venture.artifact_dir = str(artifact_dir)

        promised_caps = list(
            ((venture.metadata.get("demand_evidence") or {}).get("product_fit") or {}).get("capabilities") or []
        )
        spec = prepare_gated_spec(venture, self.builder, artifact_dir, playbook_text=playbook_text,
                                  price_cents=venture.price_cents or 1500)
        blueprint = self.builder.build_micro_saas(
            title=venture.title,
            thesis=venture.thesis,
            price_cents=venture.price_cents or 1500,
            playbook_text=playbook_text + spec_review_guidance(venture),
            promised_capabilities=promised_caps or list(spec.promised_capabilities),
            spec=spec,
        )
        growth_kit = self.growth.create_growth_kit(
            title=blueprint.product_name,
            thesis=venture.thesis,
            venture_type=self.venture_type,
        )
        self._write_files_safely(artifact_dir, blueprint.files)
        billing_interval = normalize_billing_interval(blueprint.billing_interval)
        readme_md, guide_md, deployment_md = ensure_honest_docs(
            blueprint.readme_markdown, blueprint.guide_markdown,
            blueprint.deploy_target, billing_interval)
        (artifact_dir / "guide.md").write_text(guide_md, encoding="utf-8")
        (artifact_dir / "README.md").write_text(readme_md, encoding="utf-8")
        (artifact_dir / "DEPLOYMENT.md").write_text(deployment_md, encoding="utf-8")
        (artifact_dir / "growth_kit.json").write_text(growth_kit.model_dump_json(indent=2) + "\n", encoding="utf-8")

        bundle_path = self._package_bundle(artifact_dir)
        venture.title = blueprint.product_name  # scrubbed below once classified
        if not venture.slug:
            venture.slug = slugify_title(blueprint.product_name, venture.venture_id)
        venture.price_cents = blueprint.price_cents
        venture.bundle_path = str(bundle_path)
        venture.status = VentureStatus.QA_REVIEW
        venture.metadata["deploy_target"] = blueprint.deploy_target
        venture.metadata["billing_interval"] = billing_interval
        classification = apply_honesty_metadata(venture.metadata, venture.price_cents)
        venture.title = scrub_live_claims(venture.title, classification)
        venture.metadata["seo_title"] = scrub_live_claims(
            str(venture.metadata.get("seo_title") or venture.title), classification) \
            if venture.metadata.get("seo_title") else venture.title
        venture.metadata["tagline"] = scrub_live_claims(blueprint.tagline, classification)
        venture.metadata["sales_copy"] = honest_copy(
            growth_kit.sales_copy, classification, venture.price_cents)
        venture.metadata["seo_title"] = scrub_live_claims(growth_kit.seo_title, classification)
        venture.metadata["keywords"] = growth_kit.keywords
        venture.metadata["social_posts"] = growth_kit.social_posts
        venture.updated_at = utc_now()
        return venture

    def static_validate(self, venture: VentureRecord) -> Tuple[bool, List[str]]:
        if not venture.artifact_dir or not Path(venture.artifact_dir).is_dir():
            return False, ["Missing artifact_dir."]
        target = str(venture.metadata.get("deploy_target") or "cloudflare_worker")
        apply_honesty_metadata(venture.metadata, venture.price_cents)
        passed, errors, metrics = validate_micro_saas(Path(venture.artifact_dir), target)
        venture.metadata["validation_metrics"] = metrics
        return passed, errors

    def repair(
        self,
        venture: VentureRecord,
        *,
        static_errors: List[str],
        qa_feedback: str,
        blocking_issues: List[str],
    ) -> VentureRecord:
        artifact_dir = self.state_store.venture_artifact_dir(venture.venture_id)
        existing: Dict[str, str] = {}
        for item in sorted(artifact_dir.rglob("*")):
            if item.is_file() and item.name != "bundle.zip" and not item.relative_to(artifact_dir).as_posix().startswith(f"{PREVIEW_DIR_NAME}/"):
                existing[item.relative_to(artifact_dir).as_posix()] = item.read_text(encoding="utf-8", errors="ignore")
        patch = self.builder.repair_digital_product(
            title=venture.title,
            thesis=venture.thesis,
            existing_files=existing,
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
        readme_md, guide_md, deployment_md = ensure_honest_docs(
            (artifact_dir / "README.md").read_text(encoding="utf-8", errors="ignore")
            if (artifact_dir / "README.md").is_file() else "",
            (artifact_dir / "guide.md").read_text(encoding="utf-8", errors="ignore")
            if (artifact_dir / "guide.md").is_file() else "",
            str(venture.metadata.get("deploy_target") or "cloudflare_worker"),
            str(venture.metadata.get("billing_interval") or ""))
        (artifact_dir / "README.md").write_text(readme_md, encoding="utf-8")
        (artifact_dir / "guide.md").write_text(guide_md, encoding="utf-8")
        (artifact_dir / "DEPLOYMENT.md").write_text(deployment_md, encoding="utf-8")
        apply_honesty_metadata(venture.metadata, venture.price_cents)
        venture.bundle_path = str(self._package_bundle(artifact_dir))
        venture.updated_at = utc_now()
        return venture

    def _provider_name(self) -> str:
        if isinstance(self.publisher, PolarPublisher):
            return "polar"
        if isinstance(self.publisher, StripePublisher):
            return "stripe"
        return "lemonsqueezy"

    def publish_blockers(self, venture: VentureRecord) -> List[str]:
        """Batch 5 pre-flight: billing must be valid, honourable and consistent."""
        blockers: List[str] = []
        try:
            interval = normalize_billing_interval(venture.metadata.get("billing_interval"))
        except BillingMismatchError as exc:
            return [str(exc)]
        blockers.extend(publisher_billing_blockers(self._provider_name(), interval))
        recorded = venture.metadata.get("checkout_billing_interval")
        if recorded:
            try:
                if normalize_billing_interval(recorded) != interval:
                    blockers.append(
                        f"Recorded checkout billing {recorded!r} != billing_interval "
                        f"{interval!r}; publishing would sell mismatched billing.")
            except BillingMismatchError:
                blockers.append(f"Recorded checkout billing {recorded!r} is invalid.")
        return blockers

    def publish(self, venture: VentureRecord) -> VentureRecord:
        artifact_dir = self.state_store.venture_artifact_dir(venture.venture_id)
        venture.artifact_dir = str(artifact_dir)
        # Fail closed before any external call: unknown/unhonourable/mismatched
        # billing blocks publish (boardroom turns this into a refusal).
        blockers = self.publish_blockers(venture)
        if blockers:
            raise BillingMismatchError("; ".join(blockers))
        interval = normalize_billing_interval(venture.metadata.get("billing_interval"))
        venture.metadata["billing_interval"] = interval
        classification = apply_honesty_metadata(venture.metadata, venture.price_cents)
        venture.title = scrub_live_claims(venture.title, classification)
        page_key = venture.slug or slugify_title(venture.title, venture.venture_id)
        venture.slug = page_key
        expected_landing_url = _compute_demo_url(
            self.github_repo_slug,
            page_key,
            storefront_base_url=self.storefront_base_url,
        )

        # Checkout copy carries the starter-kit/hosted disclosure up front.
        sales_copy = honest_copy(
            str(venture.metadata.get("sales_copy") or venture.thesis),
            classification, venture.price_cents)
        venture.metadata["sales_copy"] = sales_copy
        if isinstance(self.publisher, (PolarPublisher, StripePublisher)):
            ext_id, url = self.publisher.create_product(
                venture, sales_copy=sales_copy, redirect_url=expected_landing_url
            )
        else:
            ext_id, url = self.publisher.create_product(venture, sales_copy=sales_copy)

        # Verify what checkout actually encodes (dry-run audit payload) before
        # any landing/promo goes out; a mismatch blocks publish.
        provider = self._provider_name()
        audit_name = {"polar": "polar_dryrun.json", "stripe": "stripe_dryrun.json"}.get(provider)
        if self.publisher.dry_run and audit_name:
            audit_path = artifact_dir / audit_name
            if not audit_path.is_file():
                raise BillingMismatchError(
                    f"{provider} dry-run produced no audit payload; checkout billing unverified.")
            errors = verify_billing_payload(
                provider, interval, json.loads(audit_path.read_text(encoding="utf-8")))
            if errors:
                raise BillingMismatchError("; ".join(errors))
        if venture.metadata.get("checkout_billing_interval") != interval or \
                venture.metadata.get("checkout_billing_verified") is not True:
            raise BillingMismatchError(
                "Checkout billing was not verified as matching billing_interval; "
                "refusing to publish unverified billing.")

        venture.external_id = ext_id
        venture.published_url = url
        venture.dry_run = self.publisher.dry_run
        # Batch 6: unset displayed price adopts the actual checkout price;
        # a landing must never display $0 against a paid checkout.
        _recorded = recorded_checkout_price(venture.metadata)
        if venture.price_cents <= 0 and _recorded:
            venture.price_cents = _recorded

        tagline = scrub_live_claims(
            str(venture.metadata.get("tagline") or venture.thesis or venture.title),
            classification)
        venture.metadata["tagline"] = tagline
        seo_title = scrub_live_claims(
            str(venture.metadata.get("seo_title") or venture.title), classification)
        keywords = list(venture.metadata.get("keywords") or [])
        disclosure = str(venture.metadata["offer_disclosure"])

        _, demo_url = deploy_product_landing_page(
            docs_dir=self.state_store.docs_dir,
            venture_id=venture.venture_id,
            title=venture.title,
            tagline=tagline,
            sales_copy=sales_copy,
            seo_title=seo_title,
            keywords=keywords,
            price_cents=venture.price_cents,
            checkout_url=url,
            artifact_dir=artifact_dir,
            github_repo_slug=self.github_repo_slug,
            features=[disclosure,
                      "Application source code, documentation and DEPLOYMENT.md "
                      "deployment instructions in the download bundle."],
            slug=page_key,
            storefront_base_url=self.storefront_base_url,
            demo_limits=[
                disclosure,
                f"Preview only: the {venture.metadata.get('deploy_target', 'micro_saas')} "
                "app itself is not deployed or hosted by us."
                if not classification["is_deployed"] else
                f"Operational hosted service: {classification['service_url']}"],
            hide_internal_nav=self.hide_internal_nav,
            billing_interval=interval,
            offer_label=classification["delivery_label"],
            offer_disclosure=disclosure,
            delivery_model=classification["delivery_model"],
            checkout_price_cents=recorded_checkout_price(venture.metadata),
        )
        venture.demo_url = demo_url
        venture.metadata["landing_url_kind"] = "sales_landing_page_not_hosted_service"
        venture.metadata["promo_posts"] = self.promo_publisher.run_promo_campaign(
            venture_id=venture.venture_id,
            title=venture.title,
            # Promo copy carries the delivery label too (e.g. Bluesky text).
            tagline=f"{classification['delivery_label']}. {tagline}",
            sales_copy=sales_copy,
            keywords=keywords,
            demo_url=demo_url,
            checkout_url=url,
            artifact_dir=artifact_dir,
        )
        _spec = venture.spec if isinstance(venture.spec, dict) else {}
        venture.metadata["channel_strategy"] = strategy_to_metadata(
            build_channel_strategy(
                venture_id=venture.venture_id, title=venture.title,
                thesis=venture.thesis, landing_url=demo_url, checkout_url=url,
                buyer=str(_spec.get("buyer") or _spec.get("target_audience") or ""),
                distribution_channel=str(_spec.get("distribution_channel") or ""),
                keywords=keywords,
                promo_summary=venture.metadata.get("promo_posts"),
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
        return self.publisher.sync_revenue(ventures)
