"""Ecosystem Pack vertical: Chrome MV3 extensions, Obsidian plugins, n8n workflows, MCP servers, and CLI tools."""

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
from avc.ventures.polar import PolarPublisher

_PACK_SUFFIXES = {".html", ".css", ".js", ".mjs", ".ts", ".py", ".md", ".txt", ".toml", ".yaml", ".yml", ".svg"}


def validate_ecosystem_pack(artifact_dir: Path, target_ecosystem: str) -> Tuple[bool, List[str], Dict[str, Any]]:
    """Structural validator for ecosystem packs (MV3, Obsidian, n8n, MCP/CLI).

    Target-environment execution (Batch 4 acceptance tests) runs in the
    boardroom QA loop via avc.qa_acceptance, not here."""
    root = Path(artifact_dir)
    errors: List[str] = []
    metrics: Dict[str, Any] = {"target_ecosystem": target_ecosystem, "file_count": 0, "total_code_bytes": 0}

    if not root.is_dir():
        return False, [f"Artifact directory does not exist: {root}"], metrics

    guide = root / "guide.md"
    readme = root / "README.md"
    if not guide.is_file() or len(guide.read_text(encoding="utf-8", errors="ignore").strip()) < 300:
        errors.append("guide.md missing or shorter than 300 characters.")
    if not readme.is_file() or not readme.read_text(encoding="utf-8", errors="ignore").strip():
        errors.append("README.md missing or empty.")

    js_sources: Dict[str, str] = {}
    py_sources: Dict[str, str] = {}
    json_sources: Dict[str, Any] = {}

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
        elif suf == ".json":
            try:
                json_sources[rel] = json.loads(text)
            except json.JSONDecodeError as exc:
                errors.append(f"Invalid JSON in {rel}: {exc}")

    if js_sources:
        errors.extend(check_js_syntax(js_sources))

    if target_ecosystem == "chrome_extension":
        manifest = json_sources.get("manifest.json")
        if not isinstance(manifest, dict):
            errors.append("chrome_extension requires valid manifest.json.")
        else:
            if manifest.get("manifest_version") != 3:
                errors.append("chrome_extension manifest.json must use manifest_version: 3.")
            popup = ((manifest.get("action") or {}).get("default_popup") or "").strip()
            if popup and not (root / popup).is_file():
                errors.append(f"manifest.json action.default_popup missing on disk: {popup}")
            sw = ((manifest.get("background") or {}).get("service_worker") or "").strip()
            if sw and not (root / sw).is_file():
                errors.append(f"manifest.json background.service_worker missing on disk: {sw}")
    elif target_ecosystem == "obsidian_plugin":
        manifest = json_sources.get("manifest.json")
        if not isinstance(manifest, dict):
            errors.append("obsidian_plugin requires valid manifest.json.")
        else:
            for req_key in ("id", "name", "version", "minAppVersion"):
                if not str(manifest.get(req_key) or "").strip():
                    errors.append(f"obsidian_plugin manifest.json missing '{req_key}'.")
        if not (root / "main.js").is_file():
            errors.append("obsidian_plugin requires main.js.")
    elif target_ecosystem == "n8n_workflow":
        workflows = [
            data
            for data in json_sources.values()
            if isinstance(data, dict) and isinstance(data.get("nodes"), list) and isinstance(data.get("connections"), dict)
        ]
        if not workflows or not any(len(w["nodes"]) >= 1 for w in workflows):
            errors.append("n8n_workflow requires at least one workflow JSON with non-empty 'nodes' and 'connections'.")
    elif target_ecosystem in ("mcp_server", "cli_tool"):
        real_py = [
            (name, code)
            for name, code in py_sources.items()
            if not Path(name).name.startswith("test_") and Path(name).name != "__init__.py"
        ]
        for name, code in real_py:
            try:
                ast.parse(code)
            except SyntaxError as exc:
                errors.append(f"Python syntax error in {name}: {exc}")
            if len(code.encode("utf-8")) < 500 or _is_stub_python(code):
                errors.append(f"{name} is a stub (<500 bytes or empty function bodies).")
        if not real_py and not js_sources:
            errors.append(f"{target_ecosystem} requires at least one real Python or JS implementation file.")
        tests = [code for name, code in py_sources.items() if Path(name).name.startswith("test_")]
        if real_py and not any("assert" in t for t in tests):
            errors.append(f"{target_ecosystem} Python packs require at least one test_*.py file with assertions.")

    return len(errors) == 0, errors, metrics


class EcosystemPackPlugin(VenturePlugin):
    """Builds and ships ecosystem packs (Chrome extensions, Obsidian plugins, n8n workflows, MCP/CLI tools)."""

    venture_type = VentureType.ECOSYSTEM_PACK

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
                if item.suffix.lower() in _PACK_SUFFIXES or item.suffix.lower() == ".json":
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
                                  price_cents=venture.price_cents or 1900)
        blueprint = self.builder.build_ecosystem_pack(
            title=venture.title,
            thesis=venture.thesis,
            price_cents=venture.price_cents or 1900,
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
        (artifact_dir / "guide.md").write_text(blueprint.guide_markdown, encoding="utf-8")
        (artifact_dir / "README.md").write_text(blueprint.readme_markdown, encoding="utf-8")
        (artifact_dir / "growth_kit.json").write_text(growth_kit.model_dump_json(indent=2) + "\n", encoding="utf-8")

        bundle_path = self._package_bundle(artifact_dir)
        venture.title = blueprint.product_name
        if not venture.slug:
            venture.slug = slugify_title(blueprint.product_name, venture.venture_id)
        venture.price_cents = blueprint.price_cents
        venture.bundle_path = str(bundle_path)
        venture.status = VentureStatus.QA_REVIEW
        venture.metadata["target_ecosystem"] = blueprint.target_ecosystem
        venture.metadata["tagline"] = blueprint.tagline
        venture.metadata["features"] = list(blueprint.install_steps)
        venture.metadata["sales_copy"] = growth_kit.sales_copy
        venture.metadata["seo_title"] = growth_kit.seo_title
        venture.metadata["keywords"] = growth_kit.keywords
        venture.metadata["social_posts"] = growth_kit.social_posts
        venture.updated_at = utc_now()
        return venture

    def static_validate(self, venture: VentureRecord) -> Tuple[bool, List[str]]:
        if not venture.artifact_dir or not Path(venture.artifact_dir).is_dir():
            return False, ["Missing artifact_dir."]
        target_eco = str(venture.metadata.get("target_ecosystem") or "chrome_extension")
        passed, errors, metrics = validate_ecosystem_pack(Path(venture.artifact_dir), target_eco)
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
        venture.bundle_path = str(self._package_bundle(artifact_dir))
        venture.updated_at = utc_now()
        return venture

    def publish(self, venture: VentureRecord) -> VentureRecord:
        artifact_dir = self.state_store.venture_artifact_dir(venture.venture_id)
        venture.artifact_dir = str(artifact_dir)
        page_key = venture.slug or slugify_title(venture.title, venture.venture_id)
        venture.slug = page_key
        expected_landing_url = _compute_demo_url(
            self.github_repo_slug,
            page_key,
            storefront_base_url=self.storefront_base_url,
        )

        sales_copy = str(venture.metadata.get("sales_copy") or venture.thesis)
        if isinstance(self.publisher, (PolarPublisher, StripePublisher)):
            ext_id, url = self.publisher.create_product(
                venture, sales_copy=sales_copy, redirect_url=expected_landing_url
            )
        else:
            ext_id, url = self.publisher.create_product(venture, sales_copy=sales_copy)

        venture.external_id = ext_id
        venture.published_url = url
        venture.dry_run = self.publisher.dry_run

        tagline = str(venture.metadata.get("tagline") or venture.thesis or venture.title)
        seo_title = str(venture.metadata.get("seo_title") or venture.title)
        keywords = list(venture.metadata.get("keywords") or [])
        features = list(venture.metadata.get("features") or [])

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
            features=features,
            slug=page_key,
            storefront_base_url=self.storefront_base_url,
            demo_limits=[f"Installable {venture.metadata.get('target_ecosystem', 'pack')} delivered in bundle.zip"],
            hide_internal_nav=self.hide_internal_nav,
        )
        venture.demo_url = demo_url
        venture.metadata["promo_posts"] = self.promo_publisher.run_promo_campaign(
            venture_id=venture.venture_id,
            title=venture.title,
            tagline=tagline,
            sales_copy=sales_copy,
            keywords=keywords,
            demo_url=demo_url,
            checkout_url=url,
            artifact_dir=artifact_dir,
        )
        venture.phase = VenturePhase.POST_LAUNCH
        venture.status = VentureStatus.PUBLISHED
        venture.updated_at = utc_now()
        return venture

    def sync_metrics(self, ventures: List[VentureRecord]) -> List[tuple[str, int, str, str]]:
        return self.publisher.sync_revenue(ventures)
