"""Tests for free-vs-paid demo gating and buyer-credible storefront pages."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

from avc.agents import BuilderAgent, GrowthAgent
from avc.funnel import _copy_demo_assets, deploy_product_landing_page, slugify_title
from avc.llm import MockLLMClient
from avc.models import VentureRecord, VentureType
from avc.state import StateStore
from avc.ventures import DigitalProductPlugin, PolarPublisher


def test_copy_demo_assets_gates_demo_without_modifying_bundle(tmp_path: Path) -> None:
    artifact_dir = tmp_path / "artifacts" / "ven_gate"
    artifact_dir.mkdir(parents=True)
    orig_html = "<!DOCTYPE html><html><head><title>App</title></head><body><h1>Tool</h1></body></html>"
    (artifact_dir / "index.html").write_text(orig_html, encoding="utf-8")
    (artifact_dir / "app.js").write_text("console.log('ok');", encoding="utf-8")

    bundle = artifact_dir / "bundle.zip"
    with zipfile.ZipFile(bundle, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.write(artifact_dir / "index.html", arcname="index.html")
        zf.write(artifact_dir / "app.js", arcname="app.js")

    demo_dir = tmp_path / "docs" / "products" / "clean-tool" / "demo"
    _copy_demo_assets(
        artifact_dir,
        demo_dir,
        checkout_url="https://buy.polar.sh/test",
        demo_limits=["Max 3 sample rows", "CSV export unlocked in Full Kit"],
        inject_demo_gate=True,
    )

    demo_html = (demo_dir / "index.html").read_text(encoding="utf-8")
    assert "window.AVC_DEMO_MODE = true;" in demo_html
    assert "https://buy.polar.sh/test" in demo_html
    assert "Interactive Preview Mode" in demo_html

    # Original artifact & paid bundle.zip remain 100% untouched/unlocked
    assert (artifact_dir / "index.html").read_text(encoding="utf-8") == orig_html
    with zipfile.ZipFile(bundle, "r") as zf:
        bundled_html = zf.read("index.html").decode("utf-8")
    assert "AVC_DEMO_MODE" not in bundled_html


def test_storefront_slug_custom_domain_and_hidden_internal_nav(tmp_path: Path) -> None:
    docs_dir = tmp_path / "docs"
    artifact_dir = tmp_path / "artifacts" / "ven_slug"
    artifact_dir.mkdir(parents=True)
    (artifact_dir / "index.html").write_text("<html><head></head><body>App</body></html>", encoding="utf-8")

    landing_path, live_url = deploy_product_landing_page(
        docs_dir=docs_dir,
        venture_id="ven_slug",
        slug="obsidian-csv-cleaner",
        title="Obsidian CSV Cleaner",
        tagline="Clean messy CSV imports in one click",
        sales_copy="Stop wasting hours fixing broken CSV columns.",
        seo_title="Obsidian CSV Cleaner",
        keywords=["obsidian", "csv"],
        price_cents=1900,
        checkout_url="https://buy.polar.sh/obsidian-csv",
        artifact_dir=artifact_dir,
        github_repo_slug="acme/avc",
        features=["Batch column mapping", "Offline-first privacy"],
        storefront_base_url="https://tools.example.com",
        demo_limits=["Preview limited to 3 sample presets"],
        hide_internal_nav=True,
    )

    assert landing_path == docs_dir / "products" / "obsidian-csv-cleaner" / "index.html"
    assert live_url == "https://tools.example.com/products/obsidian-csv-cleaner/"

    html_text = landing_path.read_text(encoding="utf-8")
    assert "Company Dashboard" not in html_text
    assert "../../index.html" not in html_text
    assert "ven_slug" not in html_text.split("data-goatcounter-click")[0]
    assert "Free Preview vs. Full Kit" in html_text
    assert "Preview limited to 3 sample presets" in html_text
    assert "Delivery &amp; FAQ" in html_text

    sitemap = (docs_dir / "sitemap.xml").read_text(encoding="utf-8")
    assert "https://tools.example.com/products/obsidian-csv-cleaner/" in sitemap


def test_digital_product_plugin_uses_slug_and_polar_dry_run(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "state", tmp_path / "docs")
    art_dir = store.venture_artifact_dir("ven_dp1")
    (art_dir / "index.html").write_text("<html><head></head><body>Tool</body></html>", encoding="utf-8")
    (art_dir / "guide.md").write_text("# Guide\n\n" + ("x" * 350), encoding="utf-8")
    (art_dir / "README.md").write_text("# Readme", encoding="utf-8")
    bundle = art_dir / "bundle.zip"
    with zipfile.ZipFile(bundle, "w") as zf:
        zf.write(art_dir / "index.html", arcname="index.html")

    venture = VentureRecord(
        venture_id="ven_dp1",
        title="Invoice Split Pro!",
        venture_type=VentureType.DIGITAL_PRODUCT,
        thesis="Split client retainers cleanly",
        price_cents=1500,
        artifact_dir=str(art_dir),
        bundle_path=str(bundle),
        dry_run=True,
    )
    llm = MockLLMClient()
    plugin = DigitalProductPlugin(
        state_store=store,
        builder=BuilderAgent(llm),
        growth=GrowthAgent(llm),
        publisher=PolarPublisher(access_token="", dry_run=True),
        enable_playwright=False,
        github_repo_slug="acme/avc",
        storefront_base_url="https://tools.example.com",
        hide_internal_nav=True,
    )

    published = plugin.publish(venture)
    assert published.slug == slugify_title("Invoice Split Pro!")
    assert published.slug == "invoice-split-pro"
    assert published.demo_url == "https://tools.example.com/products/invoice-split-pro/"
    assert (art_dir / "polar_dryrun.json").is_file()
    meta = json.loads((store.docs_dir / "products" / "invoice-split-pro" / "meta.json").read_text(encoding="utf-8"))
    assert meta["slug"] == "invoice-split-pro"
