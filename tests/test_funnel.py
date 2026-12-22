"""Offline unit tests for avc.funnel landing pages and PromoPublisher."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from avc.funnel import PromoPublisher, _copy_experiment_assets, deploy_product_landing_page


def test_deploy_product_landing_page_and_catalog(tmp_path: Path) -> None:
    docs_dir = tmp_path / "docs"
    artifact_1 = tmp_path / "artifacts" / "v_alpha"
    artifact_1.mkdir(parents=True)

    # Web app files to copy
    (artifact_1 / "index.html").write_text("<html><body>Demo App</body></html>", encoding="utf-8")
    (artifact_1 / "styles.css").write_text("body { color: #fff; }", encoding="utf-8")
    (artifact_1 / "app.js").write_text("console.log('ok');", encoding="utf-8")
    (artifact_1 / "templates.json").write_text('{"items": [1, 2]}', encoding="utf-8")

    # Files that must be excluded from demo/
    (artifact_1 / "growth_kit.json").write_text("{}", encoding="utf-8")
    (artifact_1 / "spec.json").write_text("{}", encoding="utf-8")
    (artifact_1 / "lemonsqueezy_dryrun.json").write_text("{}", encoding="utf-8")
    (artifact_1 / "promo_posts.json").write_text("{}", encoding="utf-8")

    landing_path, demo_url = deploy_product_landing_page(
        docs_dir=docs_dir,
        venture_id="v_alpha",
        title='Calc <Pro> & "More"',
        tagline="Fast ROI modeling <script>alert(1)</script>",
        sales_copy="Line one.\nLine two with <b>tags</b>.",
        seo_title="Calc Pro SEO Title",
        keywords=["roi", "saas", "calculator"],
        price_cents=1900,
        checkout_url="https://example.com/buy?id=1&ref=a",
        artifact_dir=artifact_1,
        github_repo_slug="acme/avc-repo",
        features=["Offline-ready", "CSV & JSON export"],
    )

    assert landing_path == docs_dir / "products" / "v_alpha" / "index.html"
    assert landing_path.is_file()
    assert demo_url == "https://acme.github.io/avc-repo/products/v_alpha/"

    demo_dir = docs_dir / "products" / "v_alpha" / "demo"
    assert (demo_dir / "index.html").is_file()
    assert (demo_dir / "styles.css").is_file()
    assert (demo_dir / "app.js").is_file()
    assert (demo_dir / "templates.json").is_file()
    assert not (demo_dir / "growth_kit.json").exists()
    assert not (demo_dir / "spec.json").exists()
    assert not (demo_dir / "lemonsqueezy_dryrun.json").exists()
    assert not (demo_dir / "promo_posts.json").exists()

    meta = json.loads((docs_dir / "products" / "v_alpha" / "meta.json").read_text(encoding="utf-8"))
    assert meta["venture_id"] == "v_alpha"
    assert meta["price_cents"] == 1900
    assert meta["demo_path"] == "./demo/index.html"
    assert "updated_at" in meta

    html_text = landing_path.read_text(encoding="utf-8")
    assert "<title>Calc Pro SEO Title</title>" in html_text
    assert 'name="description"' in html_text
    assert 'name="keywords" content="roi, saas, calculator"' in html_text
    assert 'property="og:title"' in html_text
    assert "$19.00" in html_text
    assert "Buy Full Kit" in html_text
    assert "Open Full-Screen Demo" in html_text
    assert '<iframe class="demo-frame" src="./demo/index.html"' in html_text
    assert 'href="../index.html"' in html_text
    assert 'href="../../index.html"' in html_text
    assert "Offline-ready" in html_text
    assert "<script>alert(1)</script>" not in html_text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html_text
    assert "Calc &lt;Pro&gt; &amp; &quot;More&quot;" in html_text

    # Deploy a second product and verify catalog + relative demo_url fallback
    artifact_2 = tmp_path / "artifacts" / "v_beta"
    artifact_2.mkdir(parents=True)
    (artifact_2 / "index.html").write_text("<html>Beta</html>", encoding="utf-8")

    _, demo_url_2 = deploy_product_landing_page(
        docs_dir=docs_dir,
        venture_id="v_beta",
        title="Beta Kit",
        tagline="Second product",
        sales_copy="Great kit.",
        seo_title="Beta Kit",
        keywords=["beta"],
        price_cents=2900,
        checkout_url="https://example.com/buy-beta",
        artifact_dir=artifact_2,
        github_repo_slug="",
    )
    assert demo_url_2 == "./products/v_beta/"

    catalog_html = (docs_dir / "products" / "index.html").read_text(encoding="utf-8")
    assert "v_alpha" in catalog_html
    assert "v_beta" in catalog_html
    assert "./v_alpha/index.html" in catalog_html
    assert "./v_beta/index.html" in catalog_html
    assert "$29.00" in catalog_html


def test_promo_publisher_dry_run(tmp_path: Path) -> None:
    artifact_dir = tmp_path / "artifacts"
    pub = PromoPublisher(dry_run=True)

    summary = pub.run_promo_campaign(
        venture_id="v_001",
        title="DevOps Cost Calculator",
        tagline="Estimate cloud spend in 30 seconds",
        sales_copy="Full interactive calculator and templates.",
        keywords=["devops", "cloud-cost", "finops", "aws", "extra"],
        demo_url="https://acme.github.io/avc/products/v_001/",
        checkout_url="https://lemonsqueezy.com/checkout/v_001",
        artifact_dir=artifact_dir,
    )

    assert summary["errors"] == {}
    assert summary["devto"]["status"] == "dry_run"
    assert summary["bluesky"]["status"] == "dry_run"
    assert summary["promo_short"]["estimated_cu"] == 0.25

    devto_dry = json.loads((artifact_dir / "devto_dryrun.json").read_text(encoding="utf-8"))
    assert devto_dry["article"]["tags"] == ["devops", "cloudcost", "finops", "aws"]

    bsky_dry = json.loads((artifact_dir / "bluesky_dryrun.json").read_text(encoding="utf-8"))
    assert bsky_dry["collection"] == "app.bsky.feed.post"
    assert "https://acme.github.io/avc/products/v_001/" in bsky_dry["record"]["text"]
    assert "facets" in bsky_dry["record"]

    srt_text = (artifact_dir / "promo_captions.srt").read_text(encoding="utf-8")
    assert "00:00:00,000 --> 00:00:05,000" in srt_text

    spec = json.loads((artifact_dir / "promo_render_spec.json").read_text(encoding="utf-8"))
    assert spec["venture_id"] == "v_001"
    assert spec["aspect_ratio"] == "9:16"
    assert spec["resolution"] == "1080x1920"
    assert spec["fps"] == 30
    assert len(spec["segments"]) >= 3
    assert Path(spec["captions_srt"]).name == "promo_captions.srt"
    assert Path(spec["output_mp4"]).name == "promo_short.mp4"

    posts_summary = json.loads((artifact_dir / "promo_posts.json").read_text(encoding="utf-8"))
    assert posts_summary["venture_id"] == "v_001"


def test_promo_publisher_live_mock_transport(tmp_path: Path) -> None:
    seen_requests: list[tuple[str, str, dict]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8")) if request.content else {}
        seen_requests.append((request.method, str(request.url), body))

        if str(request.url) == "https://dev.to/api/articles":
            assert request.headers.get("api-key") == "devto_secret"
            return httpx.Response(201, json={"id": 42, "url": "https://dev.to/acme/post-42"})

        if str(request.url) == "https://bsky.social/xrpc/com.atproto.server.createSession":
            return httpx.Response(200, json={"accessJwt": "jwt_123", "did": "did:plc:abc"})

        if str(request.url) == "https://bsky.social/xrpc/com.atproto.repo.createRecord":
            assert request.headers.get("authorization") == "Bearer jwt_123"
            assert body["repo"] == "did:plc:abc"
            assert body["collection"] == "app.bsky.feed.post"
            return httpx.Response(
                200,
                json={"uri": "at://did:plc:abc/app.bsky.feed.post/xyz", "cid": "cid_999"},
            )

        return httpx.Response(404)

    pub = PromoPublisher(
        dry_run=False,
        devto_api_key="devto_secret",
        bluesky_handle="acme.bsky.social",
        bluesky_app_password="app-password",
        transport=httpx.MockTransport(handler),
    )

    artifact_dir = tmp_path / "live_artifacts"
    summary = pub.run_promo_campaign(
        venture_id="v_live",
        title="Live Toolkit",
        tagline="Ship faster",
        sales_copy="Detailed copy",
        keywords=["python", "cli"],
        demo_url="https://acme.github.io/avc/products/v_live/",
        checkout_url="https://lemonsqueezy.com/checkout/v_live",
        artifact_dir=artifact_dir,
    )

    assert summary["errors"] == {}
    assert summary["devto"]["status"] == "published"
    assert summary["devto"]["url"] == "https://dev.to/acme/post-42"
    assert summary["bluesky"]["status"] == "published"
    assert summary["bluesky"]["uri"] == "at://did:plc:abc/app.bsky.feed.post/xyz"
    assert len(seen_requests) == 3


def test_promo_campaign_captures_per_platform_errors(tmp_path: Path) -> None:
    def failing_devto_handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == "https://dev.to/api/articles":
            return httpx.Response(500, json={"error": "upstream failure"})
        if str(request.url) == "https://bsky.social/xrpc/com.atproto.server.createSession":
            return httpx.Response(200, json={"accessJwt": "jwt_ok", "did": "did:plc:ok"})
        if str(request.url) == "https://bsky.social/xrpc/com.atproto.repo.createRecord":
            return httpx.Response(200, json={"uri": "at://did:plc:ok/app.bsky.feed.post/1", "cid": "c1"})
        return httpx.Response(404)

    pub = PromoPublisher(
        dry_run=False,
        devto_api_key="devto_secret",
        bluesky_handle="acme.bsky.social",
        bluesky_app_password="pw",
        transport=httpx.MockTransport(failing_devto_handler),
    )

    artifact_dir = tmp_path / "err_artifacts"
    summary = pub.run_promo_campaign(
        venture_id="v_err",
        title="Resilient Kit",
        tagline="Handles errors gracefully",
        sales_copy="Copy",
        keywords=["test"],
        demo_url="https://acme.github.io/avc/products/v_err/",
        checkout_url="https://lemonsqueezy.com/checkout/v_err",
        artifact_dir=artifact_dir,
    )

    assert "devto" in summary["errors"]
    assert summary["devto"]["status"] == "error"
    assert summary["bluesky"]["status"] == "published"
    assert summary["promo_short"]["estimated_cu"] == 0.25
    assert (artifact_dir / "promo_posts.json").is_file()


def test_live_missing_credentials_raise(tmp_path: Path) -> None:
    pub = PromoPublisher(dry_run=False)
    with pytest.raises(ValueError, match="DEVTO_API_KEY"):
        pub.publish_devto(
            title="Test",
            body_markdown="Body",
            tags=["test"],
            canonical_url="",
            artifact_dir=tmp_path,
        )
    with pytest.raises(ValueError, match="BLUESKY_HANDLE"):
        pub.publish_bluesky(
            text="Test",
            link_url="",
            artifact_dir=tmp_path,
        )


def test_a_plugin_page_offers_no_demo_and_gives_no_code_away(tmp_path: Path) -> None:
    pack = tmp_path / "pack"
    pack.mkdir()
    (pack / "main.js").write_text("module.exports = 'the paid product';", encoding="utf-8")
    old_demo = tmp_path / "docs" / "products" / "pack" / "demo"
    old_demo.mkdir(parents=True)
    (old_demo / "main.js").write_text("published by an earlier version", encoding="utf-8")
    page, _ = deploy_product_landing_page(
        docs_dir=tmp_path / "docs", venture_id="ven_pack", slug="pack", title="Pack", tagline="T", sales_copy="S",
        seo_title="Pack", keywords=[], price_cents=1900, checkout_url="https://example.com/buy", artifact_dir=pack,
        offer_label="Obsidian plugin", delivery_model="ecosystem_pack")
    assert not old_demo.exists() and not list((tmp_path / "docs").rglob("main.js"))
    html = page.read_text(encoding="utf-8")
    assert "./demo/" not in html and "https://example.com/buy" in html


def test_an_experiment_goes_online_with_every_file_its_page_uses(tmp_path: Path) -> None:
    app = tmp_path / "app"
    for name in ("index.html", "help.html", "js/app.mjs", "img/logo.png", "spec.json", ".avc_previews/desktop.png"):
        (app / name).parent.mkdir(parents=True, exist_ok=True)
        (app / name).write_text("x", encoding="utf-8")
    assert set(_copy_experiment_assets(app, tmp_path / "out")) == {"index.html", "help.html", "js/app.mjs", "img/logo.png"}
