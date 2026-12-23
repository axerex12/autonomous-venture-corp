"""Tests for Phase 5 automated marketing, SEO guides, Hashnode, buyer radar, and CRO loop."""

from __future__ import annotations

import json
from pathlib import Path

import httpx

from avc.agents import GrowthKit, ProductSpec
from avc.boardroom import BoardroomOrchestrator
from avc.config import Settings
from avc.funnel import PromoPublisher, deploy_product_landing_page, rebuild_seo_sitemap
from avc.llm import MockLLMClient
from avc.marketing import (
    build_launch_kit,
    build_technical_tutorial_markdown,
    deploy_seo_guides,
    find_buyer_matches,
    ping_indexnow,
)
from avc.models import (
    BoardroomDecision,
    SprintMeeting,
    VenturePhase,
    VentureRecord,
    VentureStatus,
    VentureType,
)
from avc.research import MarketSignalItem
from avc.state import StateStore
from avc.telegram_bot import TelegramController
from avc.treasury import TreasuryManager


def test_build_launch_kit_writes_multi_channel_assets(tmp_path: Path) -> None:
    kit_path = build_launch_kit(
        tmp_path,
        title="InvoiceFlow Offline",
        thesis="Generate clean PDF and CSV invoices offline without recurring SaaS fees.",
        checkout_url="https://polar.sh/checkout/invoiceflow",
        landing_url="https://example.github.io/avc/products/invoiceflow-offline/",
        growth_kit=GrowthKit(
            seo_title="Offline Invoice Generator for Freelancers",
            sales_copy="Zero subscriptions.",
            social_posts=[],
            keywords=["invoicing", "freelance", "offline-tool"],
        ),
        spec=ProductSpec(
            product_name="InvoiceFlow Offline",
            tagline="Fast offline invoicing",
            target_audience="freelancers",
            price_cents=1500,
            promised_capabilities=["Export PDF invoices", "CSV tax summary"],
            demo_limits=["Max 3 line items in browser demo"],
        ),
    )
    assert kit_path.is_file()
    data = json.loads(kit_path.read_text(encoding="utf-8"))
    assert data["product_hunt"]["tagline"]
    assert data["hacker_news"]["title"].startswith("Show HN:")
    assert len(data["reddit_posts"]) == 2
    assert "polar.sh/checkout/invoiceflow" in data["product_hunt"]["first_comment"]
    assert data["cold_outreach_dm"]


def test_deploy_seo_guides_and_sitemap_inclusion(tmp_path: Path) -> None:
    docs_dir = tmp_path / "docs"
    artifact_dir = tmp_path / "artifacts"
    artifact_dir.mkdir(parents=True)
    (artifact_dir / "index.html").write_text("<html><body>Demo</body></html>", encoding="utf-8")

    _, landing_url = deploy_product_landing_page(
        docs_dir=docs_dir,
        venture_id="ven_123",
        title="InvoiceFlow Offline",
        tagline="Fast offline invoicing",
        sales_copy="Stop paying monthly for simple invoices.",
        seo_title="InvoiceFlow Offline",
        keywords=["invoicing"],
        price_cents=1500,
        checkout_url="https://polar.sh/checkout/invoiceflow",
        artifact_dir=artifact_dir,
        github_repo_slug="owner/repo",
        slug="invoiceflow-offline",
        email_capture_endpoint="https://formspree.io/f/test123",
    )
    landing_html = (docs_dir / "products" / "invoiceflow-offline" / "index.html").read_text(encoding="utf-8")
    assert 'action="https://formspree.io/f/test123"' in landing_html
    assert 'name="email"' in landing_html

    guides = deploy_seo_guides(
        docs_dir=docs_dir,
        slug="invoiceflow-offline",
        title="InvoiceFlow Offline",
        thesis="Fast offline invoicing",
        landing_url=landing_url,
        demo_url=f"{landing_url}demo/",
        checkout_url="https://polar.sh/checkout/invoiceflow",
    )
    assert len(guides) == 2
    sitemap = rebuild_seo_sitemap(docs_dir, "owner/repo")
    assert sitemap is not None
    sitemap_text = sitemap.read_text(encoding="utf-8")
    assert "/products/invoiceflow-offline/guides/how-to-guide.html" in sitemap_text
    assert "/products/invoiceflow-offline/guides/free-vs-full-kit.html" in sitemap_text
    assert "/experiments/" not in sitemap_text  # that page does not exist here: never list a dead link

    md = build_technical_tutorial_markdown(
        title="InvoiceFlow Offline",
        thesis="Fast offline invoicing",
        landing_url=landing_url,
        demo_url=f"{landing_url}demo/",
        checkout_url="https://polar.sh/checkout/invoiceflow",
    )
    assert "# InvoiceFlow Offline:" in md
    assert "polar.sh/checkout/invoiceflow" in md


def test_promo_publisher_hashnode_dryrun_and_live(tmp_path: Path) -> None:
    dry_pub = PromoPublisher(dry_run=True)
    dry_summary = dry_pub.run_promo_campaign(
        venture_id="ven_1",
        title="Demo Kit",
        tagline="Fast kit",
        sales_copy="Try it now.",
        keywords=["python", "cli"],
        demo_url="https://example.com/demo",
        checkout_url="https://polar.sh/c/1",
        artifact_dir=tmp_path / "dry",
    )
    assert dry_summary["hashnode"]["status"] == "dry_run"
    assert (tmp_path / "dry" / "hashnode_dryrun.json").is_file()

    seen_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_urls.append(str(request.url))
        if "gql.hashnode.com" in str(request.url):
            return httpx.Response(
                200,
                json={"data": {"publishPost": {"post": {"id": "hn_1", "url": "https://hashnode.com/p/1", "slug": "demo"}}}},
            )
        if "dev.to" in str(request.url):
            return httpx.Response(201, json={"id": 1, "url": "https://dev.to/u/demo"})
        if "createSession" in str(request.url):
            return httpx.Response(200, json={"accessJwt": "jwt", "did": "did:plc:1"})
        return httpx.Response(200, json={"uri": "at://did:plc:1/app.bsky.feed.post/1"})

    live_pub = PromoPublisher(
        dry_run=False,
        devto_api_key="devto_key",
        hashnode_api_token="hn_tok",
        hashnode_publication_id="pub_123",
        bluesky_handle="user.bsky.social",
        bluesky_app_password="app-pw",
        transport=httpx.MockTransport(handler),
    )
    live_summary = live_pub.run_promo_campaign(
        venture_id="ven_2",
        title="Demo Kit",
        tagline="Fast kit",
        sales_copy="Try it now.",
        keywords=["python", "cli"],
        demo_url="https://example.com/demo",
        checkout_url="https://polar.sh/c/1",
        artifact_dir=tmp_path / "live",
    )
    assert live_summary["hashnode"]["status"] == "published"
    assert live_summary["hashnode"]["url"] == "https://hashnode.com/p/1"
    assert any("gql.hashnode.com" in u for u in seen_urls)


def test_find_buyer_matches_scores_pain_intent() -> None:
    signals = [
        MarketSignalItem(
            source="reddit",
            title="Looking for an offline freelance invoice generator without monthly fees",
            url="https://reddit.com/r/freelance/comments/1",
            summary="Struggling with bloated SaaS billing tools.",
            score=42,
        ),
        MarketSignalItem(
            source="hackernews",
            title="Show HN: Kernel memory allocator benchmarks",
            url="https://news.ycombinator.com/item?id=2",
            summary="C++ allocator",
            score=100,
        ),
    ]
    matches = find_buyer_matches(
        signals=signals,
        title="Freelance Invoice Generator",
        thesis="Offline invoice generator for freelancers without monthly subscriptions.",
        landing_url="https://example.com/products/invoice/",
        keywords=["invoice", "freelance", "offline"],
    )
    assert len(matches) == 1
    assert matches[0].source == "reddit"
    assert matches[0].score >= 3
    assert "https://example.com/products/invoice/demo/" in matches[0].suggested_reply


def test_find_buyer_matches_rejects_single_token_false_positives() -> None:
    signals = [
        MarketSignalItem(
            source="hackernews",
            title="Ask HN: Seeking physics collaborator for quantum simulation",
            url="https://news.ycombinator.com/item?id=99",
            summary="Looking for someone to build a simple calculator.",
            score=25,
        ),
        MarketSignalItem(
            source="hackernews",
            title="Why Google, Microsoft, Anthropic are building monthly online tools",
            url="https://news.ycombinator.com/item?id=100",
            summary="Looking for opinions on startup pricing.",
            score=50,
        ),
    ]
    matches = find_buyer_matches(
        signals=signals,
        title="Freelance Runway & Pricing Calculator Pro",
        thesis="Offline runway and rate calculator for independent consultants.",
        landing_url="https://example.com/products/runway/",
        keywords=["runway", "pricing", "consultant", "calculator"],
    )
    assert matches == []


def test_boardroom_run_growth_experiment_price_change_blocked_checkout_integrity(tmp_path: Path) -> None:
    # Batch 6 (§15 scenario 11): CRO cannot change the displayed price
    # without a verified checkout at the same price. Mock proposal is
    # 1200 -> 1400 with no variant checkout, so it must be blocked and
    # the live price/landing left untouched.
    settings = Settings(
        root_dir=tmp_path,
        dry_run=True,
        github_repo_slug="owner/repo",
    )
    store = StateStore(tmp_path / "state", tmp_path / "docs")
    store.ensure_dirs()
    artifact_dir = tmp_path / "state" / "artifacts" / "ven_cro"
    artifact_dir.mkdir(parents=True)
    (artifact_dir / "index.html").write_text("<html><body>Demo</body></html>", encoding="utf-8")

    venture = VentureRecord(
        venture_id="ven_cro",
        slug="freelance-runway",
        title="Freelance Runway",
        thesis="Calculate freelance rates offline.",
        venture_type=VentureType.DIGITAL_PRODUCT,
        status=VentureStatus.PUBLISHED,
        phase=VenturePhase.POST_LAUNCH,
        price_cents=1200,
        published_url="https://polar.sh/checkout/ven_cro",
        demo_url="https://owner.github.io/repo/products/freelance-runway/",
        artifact_dir=str(artifact_dir),
        metadata={"seo_title": "Old Headline", "visits": 250},
    )
    store.upsert_venture(venture)

    treasury = TreasuryManager(store, settings.allowed_vendors)
    tg = TelegramController(bot_token="", chat_id="", state_store=store, treasury=treasury, dry_run=True)
    orch = BoardroomOrchestrator(
        settings=settings,
        state_store=store,
        llm=MockLLMClient(),
        treasury=treasury,
        telegram=tg,
    )
    sprint = SprintMeeting(sprint_id="sprint_cro")

    skip_msg = orch._execute_decision(
        BoardroomDecision(action="run_growth_experiment", rationale="No target"),
        sprint,
    )
    assert "Skipped run_growth_experiment" in skip_msg

    msg = orch._execute_decision(
        BoardroomDecision(
            action="run_growth_experiment",
            target_venture_id="ven_cro",
            rationale="Low checkout conversion after 250 visits.",
        ),
        sprint,
    )
    assert "blocked" in msg and "NOT applied" in msg
    updated = next(v for v in store.load_ventures() if v.venture_id == "ven_cro")
    assert updated.price_cents == 1200
    assert updated.metadata.get("seo_title") == "Old Headline"
    assert len(updated.metadata["cro_history"]) == 1
    assert updated.metadata["cro_experiment"]["status"] == "blocked"
    assert not (tmp_path / "docs" / "products" / "freelance-runway" / "index.html").is_file()


def test_ping_indexnow_and_benchcraft_catalog_branding(tmp_path: Path) -> None:
    dry_res = ping_indexnow(
        urls=["https://example.com/products/kit/", "https://example.com/products/kit/guides/how-to-guide.html"],
        artifact_dir=tmp_path / "art",
        dry_run=True,
    )
    assert dry_res["status"] == "dry_run"
    assert dry_res["url_count"] == 2
    assert (tmp_path / "art" / "indexnow_dryrun.json").is_file()

    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(200)

    live_res = ping_indexnow(
        urls=["https://example.com/products/kit/"],
        artifact_dir=tmp_path / "art_live",
        dry_run=False,
        transport=httpx.MockTransport(handler),
    )
    assert live_res["status"] == "submitted"
    assert len(seen) == 1
    assert seen[0]["host"] == "example.com"

    docs_dir = tmp_path / "docs"
    art_dir = tmp_path / "art_prod"
    art_dir.mkdir(parents=True)
    (art_dir / "index.html").write_text("<html><body>App</body></html>", encoding="utf-8")
    deploy_product_landing_page(
        docs_dir=docs_dir,
        venture_id="ven_brand",
        title="Brand Tool",
        tagline="Clean toolkit",
        sales_copy="Works offline.",
        seo_title="Brand Tool",
        keywords=["tool"],
        price_cents=1200,
        checkout_url="https://polar.sh/c/brand",
        artifact_dir=art_dir,
        github_repo_slug="owner/repo",
        slug="brand-tool",
        preview_image="./preview_desktop.png",
        email_capture_endpoint="https://formspree.io/f/test123",
    )
    catalog_html = (docs_dir / "products" / "index.html").read_text(encoding="utf-8")
    assert "Benchcraft Tools" in catalog_html
    assert "./brand-tool/preview_desktop.png" in catalog_html
    landing_html = (docs_dir / "products" / "brand-tool" / "index.html").read_text(encoding="utf-8")
    assert "#updates-feedback" in landing_html
