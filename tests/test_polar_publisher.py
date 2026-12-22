"""Offline unit tests for PolarPublisher and Polar.sh storefront integration."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

import httpx
import pytest

from avc.boardroom import BoardroomOrchestrator
from avc.config import Settings
from avc.llm import MockLLMClient
from avc.models import VentureRecord, VentureType
from avc.state import StateStore
from avc.telegram_bot import TelegramController
from avc.treasury import TreasuryManager
from avc.ventures import PolarPublisher


def _make_bundle(artifact_dir: Path) -> Path:
    artifact_dir.mkdir(parents=True, exist_ok=True)
    (artifact_dir / "index.html").write_text("<html><body>App</body></html>", encoding="utf-8")
    bundle = artifact_dir / "bundle.zip"
    with zipfile.ZipFile(bundle, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.write(artifact_dir / "index.html", arcname="index.html")
    return bundle


def test_polar_publisher_dry_run_has_zero_network(tmp_path: Path) -> None:
    artifact_dir = tmp_path / "artifacts" / "ven_polar_dry"
    bundle = _make_bundle(artifact_dir)
    venture = VentureRecord(
        venture_id="ven_polar_dry",
        title="Dry Polar Kit",
        venture_type=VentureType.DIGITAL_PRODUCT,
        price_cents=1900,
        artifact_dir=str(artifact_dir),
        bundle_path=str(bundle),
    )

    def fail_transport(request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"Dry-run must not make network calls: {request.method} {request.url}")

    pub = PolarPublisher(
        access_token="polar_secret",
        dry_run=True,
        currency="usd",
        transport=httpx.MockTransport(fail_transport),
    )
    ext_id, url = pub.create_product(
        venture,
        sales_copy="Full offline kit",
        redirect_url="https://tools.example.com/products/dry-polar-kit/",
    )

    assert ext_id == "polar_dry_ven_polar_dry"
    assert url == "https://buy.polar.sh/dry-run/ven_polar_dry"
    audit = json.loads((artifact_dir / "polar_dryrun.json").read_text(encoding="utf-8"))
    assert audit["file"]["name"] == "bundle.zip"
    assert audit["file"]["size"] > 0
    assert audit["benefit"]["type"] == "downloadables"
    assert audit["product"]["prices"][0]["price_amount"] == 1900
    assert audit["checkout_link"]["return_url"] == "https://tools.example.com/products/dry-polar-kit/"
    assert pub.sync_revenue([venture]) == []


def test_polar_publisher_live_uploads_bundle_and_syncs_orders(tmp_path: Path) -> None:
    artifact_dir = tmp_path / "artifacts" / "ven_polar_live"
    bundle = _make_bundle(artifact_dir)
    venture = VentureRecord(
        venture_id="ven_polar_live",
        title="Live Polar Kit",
        venture_type=VentureType.DIGITAL_PRODUCT,
        price_cents=2400,
        artifact_dir=str(artifact_dir),
        bundle_path=str(bundle),
    )

    calls: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path))
        if request.url.host == "uploads.polar.test":
            assert request.method == "PUT"
            assert request.content == bundle.read_bytes()
            return httpx.Response(200, headers={"ETag": '"etag-part-1"'})

        assert request.headers.get("authorization") == "Bearer polar_live_tok"
        assert request.headers.get("polar-version") == "2026-10"

        if request.method == "POST" and request.url.path == "/v1/files/":
            body = json.loads(request.content.decode("utf-8"))
            assert body["service"] == "downloadable"
            assert body["name"] == "bundle.zip"
            return httpx.Response(
                201,
                json={
                    "id": "file_123",
                    "upload": {
                        "id": "up_1",
                        "path": "downloadable/bundle.zip",
                        "parts": [
                            {
                                "number": 1,
                                "chunk_start": 0,
                                "chunk_end": bundle.stat().st_size,
                                "url": "https://uploads.polar.test/part1",
                                "headers": {},
                            }
                        ],
                    },
                },
            )
        if request.method == "POST" and request.url.path == "/v1/files/file_123/uploaded":
            body = json.loads(request.content.decode("utf-8"))
            assert body["parts"][0]["checksum_etag"] == "etag-part-1"
            return httpx.Response(200, json={"id": "file_123", "is_uploaded": True})
        if request.method == "POST" and request.url.path == "/v1/benefits/":
            body = json.loads(request.content.decode("utf-8"))
            assert body["type"] == "downloadables"
            assert body["properties"]["files"] == ["file_123"]
            return httpx.Response(201, json={"id": "ben_456"})
        if request.method == "POST" and request.url.path == "/v1/products/":
            body = json.loads(request.content.decode("utf-8"))
            assert body["prices"][0]["price_amount"] == 2400
            return httpx.Response(201, json={"id": "prod_789"})
        if request.method == "POST" and request.url.path == "/v1/products/prod_789/benefits":
            body = json.loads(request.content.decode("utf-8"))
            assert body["benefits"] == ["ben_456"]
            return httpx.Response(200, json={"id": "prod_789"})
        if request.method == "POST" and request.url.path == "/v1/checkout-links/":
            body = json.loads(request.content.decode("utf-8"))
            assert body["products"] == ["prod_789"]
            assert body["return_url"] == "https://tools.example.com/products/live-polar-kit/"
            assert "success_url" not in body  # the buyer stays on the page that holds the download
            return httpx.Response(201, json={"id": "cl_1", "url": "https://buy.polar.sh/polar_cl_1"})
        if request.method == "GET" and request.url.path == "/v1/orders/":
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "id": "ord_1",
                            "status": "paid",
                            "product_id": "prod_789",
                            "net_amount": 2280,
                            "metadata": {"venture_id": "ven_polar_live"},
                        },
                        {
                            "id": "ord_open",
                            "status": "pending",
                            "product_id": "prod_789",
                            "net_amount": 2280,
                        },
                    ]
                },
            )
        return httpx.Response(404)

    pub = PolarPublisher(
        access_token="polar_live_tok",
        dry_run=False,
        currency="usd",
        transport=httpx.MockTransport(handler),
    )

    ext_id, url = pub.create_product(
        venture,
        sales_copy="Complete toolkit",
        redirect_url="https://tools.example.com/products/live-polar-kit/",
    )
    assert ext_id == "prod_789"
    assert url == "https://buy.polar.sh/polar_cl_1"
    assert calls == [
        ("POST", "/v1/files/"),
        ("PUT", "/part1"),
        ("POST", "/v1/files/file_123/uploaded"),
        ("POST", "/v1/benefits/"),
        ("POST", "/v1/products/"),
        ("POST", "/v1/products/prod_789/benefits"),
        ("POST", "/v1/checkout-links/"),
    ]

    venture.external_id = ext_id
    rev = pub.sync_revenue([venture])
    assert rev == [("ven_polar_live", 2280, "Polar order ord_1 for Live Polar Kit", "polar_order_ord_1")]

    store = StateStore(tmp_path / "state", tmp_path / "docs")
    treasury = TreasuryManager(store, ["gemini_api"])
    for vid, amt, desc, ref in rev:
        assert treasury.record_revenue(
            amount_cents=amt, vendor="digital_product", venture_id=vid, description=desc, external_ref=ref
        ) is not None
        assert treasury.record_revenue(
            amount_cents=amt, vendor="digital_product", venture_id=vid, description=desc, external_ref=ref
        ) is None
    assert treasury.balance_cents() == 2280


def test_polar_publisher_refuses_live_digital_product_without_bundle(tmp_path: Path) -> None:
    artifact_dir = tmp_path / "artifacts" / "ven_no_bundle"
    artifact_dir.mkdir(parents=True)
    venture = VentureRecord(
        venture_id="ven_no_bundle",
        title="Missing Bundle",
        venture_type=VentureType.DIGITAL_PRODUCT,
        price_cents=1200,
        artifact_dir=str(artifact_dir),
    )
    pub = PolarPublisher(access_token="polar_live_tok", dry_run=False)
    with pytest.raises(ValueError, match="bundle.zip"):
        pub.create_product(venture, sales_copy="No bundle")


def test_boardroom_selects_polar_when_token_configured(tmp_path: Path) -> None:
    settings = Settings(
        AVC_DRY_RUN=False,
        POLAR_ACCESS_TOKEN="polar_test_token",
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
    assert isinstance(plugin.publisher, PolarPublisher)
    assert orch._missing_publish_secrets(VentureType.DIGITAL_PRODUCT) == []
