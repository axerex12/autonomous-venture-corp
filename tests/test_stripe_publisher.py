import json
from pathlib import Path
from unittest.mock import patch

import httpx

from avc.boardroom import BoardroomOrchestrator
from avc.config import Settings
from avc.llm import MockLLMClient
from avc.models import VentureRecord, VentureType
from avc.state import StateStore
from avc.telegram_bot import TelegramController
from avc.treasury import TreasuryManager
from avc.ventures import StripePublisher


def test_stripe_publisher_dry_run(tmp_path: Path) -> None:
    artifact_dir = tmp_path / "artifacts" / "ven_test"
    artifact_dir.mkdir(parents=True)
    venture = VentureRecord(
        venture_id="ven_test",
        title="Test Kit",
        venture_type=VentureType.DIGITAL_PRODUCT,
        price_cents=1500,
        artifact_dir=str(artifact_dir),
    )

    pub = StripePublisher(secret_key="", dry_run=True, currency="usd")
    ext_id, url = pub.create_product(venture, sales_copy="Awesome kit")

    assert ext_id == "stripe_dry_ven_test"
    assert url == "https://buy.stripe.com/test_dry_ven_test"
    audit = json.loads((artifact_dir / "stripe_dryrun.json").read_text(encoding="utf-8"))
    assert audit["price"]["unit_amount"] == 1500
    assert pub.sync_revenue([venture]) == []


def test_stripe_publisher_live_create_and_sync_revenue(tmp_path: Path) -> None:
    artifact_dir = tmp_path / "artifacts" / "ven_live"
    artifact_dir.mkdir(parents=True)
    venture = VentureRecord(
        venture_id="ven_live",
        title="Live Kit",
        venture_type=VentureType.DIGITAL_PRODUCT,
        price_cents=1900,
        artifact_dir=str(artifact_dir),
    )

    calls: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path))
        if request.url.path == "/v1/products":
            return httpx.Response(200, json={"id": "prod_123"})
        if request.url.path == "/v1/prices":
            return httpx.Response(200, json={"id": "price_456"})
        if request.url.path == "/v1/payment_links":
            return httpx.Response(200, json={"id": "plink_789", "url": "https://buy.stripe.com/test_live789"})
        if request.url.path == "/v1/checkout/sessions":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "id": "cs_test_1",
                            "status": "complete",
                            "payment_status": "paid",
                            "amount_total": 1900,
                            "metadata": {"venture_id": "ven_live"},
                        },
                        {
                            "id": "cs_test_open",
                            "status": "open",
                            "payment_status": "unpaid",
                            "amount_total": 1900,
                            "metadata": {"venture_id": "ven_live"},
                        },
                    ]
                },
            )
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    real_client = httpx.Client

    def mock_client_factory(*args, **kwargs):
        kwargs["transport"] = transport
        return real_client(*args, **kwargs)

    pub = StripePublisher(secret_key="sk_test_fake", dry_run=False, currency="eur")

    with patch("avc.ventures.digital_product.httpx.Client", side_effect=mock_client_factory):
        ext_id, url = pub.create_product(venture, sales_copy="Live kit description")
        assert ext_id == "prod_123"
        assert url == "https://buy.stripe.com/test_live789"
        assert calls == [
            ("POST", "/v1/products"),
            ("POST", "/v1/prices"),
            ("POST", "/v1/payment_links"),
        ]

        rev = pub.sync_revenue([venture])
        assert rev == [
            ("ven_live", 1900, "Stripe checkout cs_test_1 for Live Kit", "stripe_cs_cs_test_1")
        ]

        # Idempotent recording in TreasuryManager
        store = StateStore(tmp_path / "state", tmp_path / "docs")
        treasury = TreasuryManager(store, ["gemini_api"])
        for vid, amt, desc, ref in rev:
            assert treasury.record_revenue(
                amount_cents=amt, vendor="digital_product", venture_id=vid, description=desc, external_ref=ref
            ) is not None
            assert treasury.record_revenue(
                amount_cents=amt, vendor="digital_product", venture_id=vid, description=desc, external_ref=ref
            ) is None
        assert treasury.balance_cents() == 1900


def test_boardroom_selects_stripe_and_reports_no_missing_secrets(tmp_path: Path) -> None:
    settings = Settings(
        AVC_DRY_RUN=False,
        STRIPE_SECRET_KEY="sk_test_configured",
        AVC_ROOT_DIR=tmp_path,
        AVC_STATE_DIR=tmp_path / "state",
        AVC_DOCS_DIR=tmp_path / "docs",
    )
    store = StateStore(settings.resolved_state_dir, settings.resolved_docs_dir)
    treasury = TreasuryManager(store, settings.allowed_vendors)
    tg = TelegramController(bot_token="", chat_id="", state_store=store, treasury=treasury)
    orch = BoardroomOrchestrator(
        settings=settings,
        state_store=store,
        llm=MockLLMClient(),
        treasury=treasury,
        telegram=tg,
    )

    plugin = orch.registry.get(VentureType.DIGITAL_PRODUCT)
    assert isinstance(plugin.publisher, StripePublisher)
    assert orch._missing_publish_secrets(VentureType.DIGITAL_PRODUCT) == []


def test_wildcard_experiment_live_stripe_checkout_and_sync(tmp_path: Path) -> None:
    from avc.agents import BuilderAgent, GrowthAgent
    from avc.ventures.wildcard_experiment import WildcardExperimentPlugin

    store = StateStore(tmp_path / "state", tmp_path / "docs")
    art_dir = store.venture_artifact_dir("ven_wc_live")
    (art_dir / "index.html").write_text("<h1>MCP Index</h1>", encoding="utf-8")

    venture = VentureRecord(
        venture_id="ven_wc_live",
        title="MCP-Index.ai",
        venture_type=VentureType.WILDCARD_EXPERIMENT,
        thesis="Verified MCP server registry",
        price_cents=1999,
        artifact_dir=str(art_dir),
        dry_run=False,
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/products":
            return httpx.Response(200, json={"id": "prod_wc_1"})
        if request.url.path == "/v1/prices":
            return httpx.Response(200, json={"id": "price_wc_1"})
        if request.url.path == "/v1/payment_links":
            return httpx.Response(200, json={"id": "plink_wc_1", "url": "https://buy.stripe.com/wc_live_1"})
        if request.url.path == "/v1/checkout/sessions":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "id": "cs_wc_1",
                            "status": "complete",
                            "payment_status": "paid",
                            "amount_total": 1999,
                            "metadata": {"venture_id": "ven_wc_live"},
                        }
                    ]
                },
            )
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    real_client = httpx.Client

    def mock_client_factory(*args, **kwargs):
        kwargs["transport"] = transport
        return real_client(*args, **kwargs)

    stripe_pub = StripePublisher(secret_key="sk_test_fake", dry_run=False, currency="eur")
    llm = MockLLMClient()
    plugin = WildcardExperimentPlugin(
        state_store=store,
        builder=BuilderAgent(llm),
        growth=GrowthAgent(llm),
        dry_run=False,
        enable_playwright=False,
        github_repo_slug="acme/avc",
        checkout_publisher=stripe_pub,
    )

    with patch("avc.ventures.digital_product.httpx.Client", side_effect=mock_client_factory):
        published = plugin.publish(venture)
        assert published.published_url == "https://buy.stripe.com/wc_live_1"
        assert published.demo_url == "https://acme.github.io/avc/experiments/ven_wc_live/"
        assert published.metadata["checkout_url"] == "https://buy.stripe.com/wc_live_1"
        showcase_html = (store.docs_dir / "experiments" / "ven_wc_live" / "index.html").read_text(encoding="utf-8")
        assert "https://buy.stripe.com/wc_live_1" in showcase_html
        assert "Support / Unlock Pro" in showcase_html

        rev = plugin.sync_metrics([published])
        assert rev == [
            ("ven_wc_live", 1999, "Stripe checkout cs_wc_1 for MCP-Index.ai", "stripe_cs_cs_wc_1")
        ]


def test_short_video_creates_checkout_link_and_syncs_revenue(tmp_path: Path) -> None:
    from avc.agents import BuilderAgent, GrowthAgent
    from avc.ventures.short_video import ShortVideoPlugin, YouTubePublisher

    store = StateStore(tmp_path / "state", tmp_path / "docs")
    art_dir = store.venture_artifact_dir("ven_vid_1")
    video_path = art_dir / "final.mp4"
    video_path.write_bytes(b"mp4bytes")

    venture = VentureRecord(
        venture_id="ven_vid_1",
        title="AI Agents in 30s",
        venture_type=VentureType.SHORT_VIDEO,
        thesis="Quick explainer with pro template pack",
        price_cents=900,
        artifact_dir=str(art_dir),
        bundle_path=str(video_path),
        dry_run=True,
    )

    llm = MockLLMClient()
    stripe_pub = StripePublisher(secret_key="", dry_run=True, currency="eur")
    yt_pub = YouTubePublisher(client_id="", client_secret="", refresh_token="", dry_run=True)
    plugin = ShortVideoPlugin(
        state_store=store,
        builder=BuilderAgent(llm),
        growth=GrowthAgent(llm),
        publisher=yt_pub,
        checkout_publisher=stripe_pub,
    )

    published = plugin.publish(venture)
    assert published.metadata["checkout_url"] == "https://buy.stripe.com/test_dry_ven_vid_1"
    assert "https://buy.stripe.com/test_dry_ven_vid_1" in published.metadata["description"]
    assert plugin.sync_metrics([published]) == []
