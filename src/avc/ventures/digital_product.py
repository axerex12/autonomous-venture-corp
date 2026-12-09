"""Digital Product vertical: builds packaged toolkits and publishes via Lemon Squeezy."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path
from typing import List, Tuple

import httpx

from avc.agents import BuilderAgent, GrowthAgent
from avc.models import VentureRecord, VentureStatus, VentureType, utc_now
from avc.state import StateStore
from avc.ventures.base import VenturePlugin


class LemonSqueezyPublisher:
    """Lemon Squeezy JSON:API client with safe dry-run simulation."""

    BASE_URL = "https://api.lemonsqueezy.com/v1"

    def __init__(self, *, api_key: str, store_id: str, dry_run: bool = True) -> None:
        self.api_key = api_key
        self.store_id = store_id
        self.dry_run = dry_run

    def _headers(self) -> dict[str, str]:
        return {
            "Accept": "application/vnd.api+json",
            "Content-Type": "application/vnd.api+json",
            "Authorization": f"Bearer {self.api_key}",
        }

    def create_product(self, venture: VentureRecord, sales_copy: str) -> Tuple[str, str]:
        """Create product on Lemon Squeezy (or simulate in dry_run). Returns (external_id, url)."""
        payload = {
            "data": {
                "type": "products",
                "attributes": {
                    "name": venture.title,
                    "description": sales_copy,
                    "price": venture.price_cents,
                    "status": "published",
                },
                "relationships": {
                    "store": {
                        "data": {"type": "stores", "id": str(self.store_id or "dry_run_store")}
                    }
                },
            }
        }

        artifact_dir = Path(venture.artifact_dir)
        if self.dry_run:
            audit_path = artifact_dir / "lemonsqueezy_dryrun.json"
            audit_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
            ext_id = f"ls_dry_{venture.venture_id}"
            url = f"https://lemonsqueezy.com/dry-run/products/{venture.venture_id}"
            return ext_id, url

        if not self.api_key or not self.store_id:
            raise ValueError("LEMONSQUEEZY_API_KEY and LEMONSQUEEZY_STORE_ID are required when dry_run=False.")

        with httpx.Client(timeout=30.0) as client:
            resp = client.post(f"{self.BASE_URL}/products", headers=self._headers(), json=payload)
            resp.raise_for_status()
            data = resp.json().get("data", {})
            ext_id = str(data.get("id", ""))
            attrs = data.get("attributes", {})
            url = str(attrs.get("buy_now_url") or f"https://app.lemonsqueezy.com/products/{ext_id}")
            return ext_id, url

    def fetch_paid_orders(self) -> List[dict]:
        """Fetch paid orders from Lemon Squeezy for revenue syncing."""
        if self.dry_run or not self.api_key or not self.store_id:
            return []

        with httpx.Client(timeout=30.0) as client:
            resp = client.get(
                f"{self.BASE_URL}/orders",
                headers=self._headers(),
                params={"filter[store_id]": self.store_id, "filter[status]": "paid"},
            )
            resp.raise_for_status()
            return resp.json().get("data", [])


class DigitalProductPlugin(VenturePlugin):
    """Builds interactive HTML/JS/Markdown toolkits and publishes to Lemon Squeezy."""

    venture_type = VentureType.DIGITAL_PRODUCT

    def __init__(
        self,
        *,
        state_store: StateStore,
        builder: BuilderAgent,
        growth: GrowthAgent,
        publisher: LemonSqueezyPublisher,
    ) -> None:
        self.state_store = state_store
        self.builder = builder
        self.growth = growth
        self.publisher = publisher

    def build(self, venture: VentureRecord) -> VentureRecord:
        venture.status = VentureStatus.BUILDING
        artifact_dir = self.state_store.venture_artifact_dir(venture.venture_id)
        venture.artifact_dir = str(artifact_dir)

        blueprint = self.builder.build_digital_product(
            title=venture.title,
            thesis=venture.thesis,
            price_cents=venture.price_cents or 1200,
        )
        growth_kit = self.growth.create_growth_kit(
            title=blueprint.product_name,
            thesis=venture.thesis,
            venture_type=self.venture_type,
        )

        index_path = artifact_dir / "index.html"
        guide_path = artifact_dir / "guide.md"
        readme_path = artifact_dir / "README.md"
        growth_path = artifact_dir / "growth_kit.json"
        bundle_path = artifact_dir / "bundle.zip"

        index_path.write_text(blueprint.html_tool, encoding="utf-8")
        guide_path.write_text(blueprint.guide_markdown, encoding="utf-8")
        readme_path.write_text(blueprint.readme_markdown, encoding="utf-8")
        growth_path.write_text(growth_kit.model_dump_json(indent=2) + "\n", encoding="utf-8")

        with zipfile.ZipFile(bundle_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.write(index_path, arcname="index.html")
            zf.write(guide_path, arcname="guide.md")
            zf.write(readme_path, arcname="README.md")

        venture.title = blueprint.product_name
        venture.price_cents = blueprint.price_cents
        venture.bundle_path = str(bundle_path)
        venture.status = VentureStatus.QA_REVIEW
        venture.metadata["tagline"] = blueprint.tagline
        venture.metadata["sales_copy"] = growth_kit.sales_copy
        venture.metadata["seo_title"] = growth_kit.seo_title
        venture.metadata["keywords"] = growth_kit.keywords
        venture.updated_at = utc_now()
        return venture

    def static_validate(self, venture: VentureRecord) -> Tuple[bool, List[str]]:
        errors: List[str] = []
        if not venture.bundle_path:
            return False, ["Missing bundle_path."]

        bundle = Path(venture.bundle_path)
        if not bundle.exists() or bundle.stat().st_size == 0:
            return False, [f"Bundle file missing or empty: {bundle}"]

        try:
            with zipfile.ZipFile(bundle, "r") as zf:
                names = set(zf.namelist())
                for required in ("index.html", "guide.md", "README.md"):
                    if required not in names:
                        errors.append(f"Bundle missing required file: {required}")
                if "index.html" in names:
                    html = zf.read("index.html").decode("utf-8", errors="ignore")
                    if "<html" not in html.lower():
                        errors.append("index.html does not appear to be valid HTML.")
                    if "todo" in html.lower() or "placeholder" in html.lower():
                        errors.append("index.html contains unfinished placeholder/TODO markers.")
        except zipfile.BadZipFile:
            errors.append("bundle.zip is corrupted.")

        return len(errors) == 0, errors

    def publish(self, venture: VentureRecord) -> VentureRecord:
        sales_copy = str(venture.metadata.get("sales_copy") or venture.thesis)
        ext_id, url = self.publisher.create_product(venture, sales_copy=sales_copy)
        venture.external_id = ext_id
        venture.published_url = url
        venture.dry_run = self.publisher.dry_run
        venture.status = VentureStatus.PUBLISHED
        venture.updated_at = utc_now()
        return venture

    def sync_metrics(self, ventures: List[VentureRecord]) -> List[tuple[str, int, str, str]]:
        orders = self.publisher.fetch_paid_orders()
        if not orders:
            return []

        by_ext = {v.external_id: v for v in ventures if v.external_id}
        results: List[tuple[str, int, str, str]] = []
        for order in orders:
            order_id = str(order.get("id", ""))
            attrs = order.get("attributes", {})
            total_cents = int(attrs.get("total", 0))
            first_item = attrs.get("first_order_item") or {}
            prod_id = str(first_item.get("product_id", ""))
            venture = by_ext.get(prod_id)
            if venture and total_cents > 0 and order_id:
                results.append(
                    (
                        venture.venture_id,
                        total_cents,
                        f"Lemon Squeezy order #{order_id} for {venture.title}",
                        f"ls_order_{order_id}",
                    )
                )
        return results
