"""Tests for persistent recoverable publishing state machine across Polar, Stripe, and LemonSqueezy."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

import httpx
import pytest

from avc.models import PublishState, VentureRecord, VentureType
from avc.publishing import PublishStateStore
from avc.ventures.digital_product import LemonSqueezyPublisher, StripePublisher
from avc.ventures.polar import PolarPublisher


def _make_venture(tmp_path: Path, vid: str = "ven_rec") -> VentureRecord:
    art = tmp_path / "artifacts" / vid
    art.mkdir(parents=True, exist_ok=True)
    (art / "index.html").write_text("<html><body>App</body></html>", encoding="utf-8")
    bundle = art / "bundle.zip"
    with zipfile.ZipFile(bundle, "w") as zf:
        zf.write(art / "index.html", arcname="index.html")
    return VentureRecord(
        venture_id=vid,
        title="Recoverable Kit",
        venture_type=VentureType.DIGITAL_PRODUCT,
        price_cents=1900,
        artifact_dir=str(art),
        bundle_path=str(bundle),
    )


def test_polar_resumes_from_partial_failure_without_duplicating_steps(tmp_path: Path) -> None:
    venture = _make_venture(tmp_path, "ven_polar_rec")
    calls: list[tuple[str, str]] = []
    fail_on = {"target": "/v1/products/"}

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path))
        if request.url.host == "uploads.polar.test":
            return httpx.Response(200, headers={"ETag": '"etag1"'})
        if request.method == "POST" and request.url.path == "/v1/files/":
            return httpx.Response(
                201,
                json={
                    "id": "file_1",
                    "upload": {
                        "id": "u1",
                        "path": "bundle.zip",
                        "parts": [
                            {
                                "number": 1,
                                "chunk_start": 0,
                                "chunk_end": Path(venture.bundle_path).stat().st_size,
                                "url": "https://uploads.polar.test/p1",
                                "headers": {},
                            }
                        ],
                    },
                },
            )
        if request.method == "POST" and request.url.path == "/v1/files/file_1/uploaded":
            return httpx.Response(200, json={"id": "file_1"})
        if request.method == "POST" and request.url.path == "/v1/benefits/":
            return httpx.Response(201, json={"id": "ben_1"})
        if request.method == "GET" and request.url.path == "/v1/products/":
            return httpx.Response(200, json={"items": []})
        if request.method == "POST" and request.url.path == "/v1/products/":
            if fail_on["target"] == "/v1/products/":
                return httpx.Response(500, json={"error": "transient"})
            return httpx.Response(201, json={"id": "prod_1"})
        if request.method == "GET" and request.url.path == "/v1/products/prod_1":
            return httpx.Response(200, json={"id": "prod_1", "prices": [{"price_amount": 1900}]})
        if request.method == "POST" and request.url.path == "/v1/products/prod_1/benefits":
            return httpx.Response(200, json={"id": "prod_1"})
        if request.method == "POST" and request.url.path == "/v1/checkout-links/":
            return httpx.Response(201, json={"id": "cl_1", "url": "https://buy.polar.sh/cl_1"})
        return httpx.Response(404)

    pub = PolarPublisher(access_token="polar_tok", dry_run=False, transport=httpx.MockTransport(handler))
    with pytest.raises(httpx.HTTPStatusError):
        pub.create_product(venture, sales_copy="Copy")

    cp = PublishStateStore(venture.artifact_dir, venture.venture_id, "polar").load(dry_run=False)
    assert cp.state == PublishState.RECOVERY_REQUIRED
    assert cp.file_id == "file_1"
    assert cp.benefit_id == "ben_1"
    assert cp.product_id == ""

    # Retry: must NOT re-upload file or re-create benefit
    calls.clear()
    fail_on["target"] = ""
    ext_id, url = pub.create_product(venture, sales_copy="Copy")
    assert ext_id == "prod_1"
    assert url == "https://buy.polar.sh/cl_1"
    assert ("POST", "/v1/files/") not in calls
    assert ("POST", "/v1/benefits/") not in calls
    assert ("GET", "/v1/products/") in calls
    assert ("POST", "/v1/products/") in calls

    # Third call: PUBLISHED -> only live price verification GET (Batch 6)
    calls.clear()
    ext_id2, url2 = pub.create_product(venture, sales_copy="Copy")
    assert (ext_id2, url2) == ("prod_1", "https://buy.polar.sh/cl_1")
    assert calls == [("GET", "/v1/products/prod_1")]


def test_polar_skips_benefit_attach_when_checkout_link_fails_and_retries(tmp_path: Path) -> None:
    venture = _make_venture(tmp_path, "ven_polar_attach_once")
    calls: list[tuple[str, str]] = []
    fail_checkout = {"on": True}

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path))
        if request.url.host == "uploads.polar.test":
            return httpx.Response(200, headers={"ETag": '"etag1"'})
        if request.method == "POST" and request.url.path == "/v1/files/":
            return httpx.Response(
                201,
                json={
                    "id": "file_1",
                    "upload": {
                        "id": "u1",
                        "path": "bundle.zip",
                        "parts": [
                            {
                                "number": 1,
                                "chunk_start": 0,
                                "chunk_end": Path(venture.bundle_path).stat().st_size,
                                "url": "https://uploads.polar.test/p1",
                                "headers": {},
                            }
                        ],
                    },
                },
            )
        if request.method == "POST" and request.url.path == "/v1/files/file_1/uploaded":
            return httpx.Response(200, json={"id": "file_1"})
        if request.method == "POST" and request.url.path == "/v1/benefits/":
            return httpx.Response(201, json={"id": "ben_1"})
        if request.method == "POST" and request.url.path == "/v1/products/":
            return httpx.Response(201, json={"id": "prod_1"})
        if request.method == "GET" and request.url.path == "/v1/products/prod_1":
            return httpx.Response(200, json={"id": "prod_1", "prices": [{"price_amount": 1900}]})
        if request.method == "POST" and request.url.path == "/v1/products/prod_1/benefits":
            return httpx.Response(200, json={"id": "prod_1"})
        if request.method == "POST" and request.url.path == "/v1/checkout-links/":
            if fail_checkout["on"]:
                return httpx.Response(500, json={"error": "checkout failed"})
            return httpx.Response(201, json={"id": "cl_1", "url": "https://buy.polar.sh/cl_1"})
        return httpx.Response(404)

    pub = PolarPublisher(access_token="polar_tok", dry_run=False, transport=httpx.MockTransport(handler))
    with pytest.raises(httpx.HTTPStatusError):
        pub.create_product(venture, sales_copy="Copy")

    cp = PublishStateStore(venture.artifact_dir, venture.venture_id, "polar").load(dry_run=False)
    assert cp.state == PublishState.RECOVERY_REQUIRED
    assert cp.benefit_attached is True

    calls.clear()
    fail_checkout["on"] = False
    ext_id, url = pub.create_product(venture, sales_copy="Copy")
    assert (ext_id, url) == ("prod_1", "https://buy.polar.sh/cl_1")
    assert ("POST", "/v1/products/prod_1/benefits") not in calls


def test_polar_recovery_detects_existing_remote_product_and_avoids_duplicate(tmp_path: Path) -> None:
    venture = _make_venture(tmp_path, "ven_polar_dup")
    store = PublishStateStore(venture.artifact_dir, venture.venture_id, "polar")
    cp = store.load(dry_run=False)
    cp.attempts = 1
    cp.file_id = "file_1"
    cp.benefit_id = "ben_1"
    store.transition(cp, PublishState.RECOVERY_REQUIRED, error="timeout after product creation")

    calls: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path))
        if request.method == "GET" and request.url.path == "/v1/products/":
            return httpx.Response(
                200,
                json={"items": [{"id": "prod_existing_99", "metadata": {"venture_id": "ven_polar_dup"}}]},
            )
        if request.method == "GET" and request.url.path == "/v1/products/prod_existing_99":
            return httpx.Response(200, json={"id": "prod_existing_99", "prices": [{"price_amount": 1900}]})
        if request.method == "POST" and request.url.path == "/v1/products/prod_existing_99/benefits":
            return httpx.Response(200, json={"id": "prod_existing_99"})
        if request.method == "POST" and request.url.path == "/v1/checkout-links/":
            return httpx.Response(201, json={"id": "cl_99", "url": "https://buy.polar.sh/cl_99"})
        raise AssertionError(f"Unexpected call: {request.method} {request.url.path}")

    pub = PolarPublisher(access_token="polar_tok", dry_run=False, transport=httpx.MockTransport(handler))
    ext_id, url = pub.create_product(venture, sales_copy="Copy")
    assert ext_id == "prod_existing_99"
    assert url == "https://buy.polar.sh/cl_99"
    assert ("POST", "/v1/products/") not in calls


def test_stripe_resumes_after_partial_failure_and_supports_cleanup(tmp_path: Path) -> None:
    venture = _make_venture(tmp_path, "ven_stripe_rec")
    calls: list[tuple[str, str]] = []
    fail_prices = {"on": True}

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path))
        if request.method == "POST" and request.url.path == "/v1/products":
            return httpx.Response(200, json={"id": "prod_s1"})
        if request.method == "POST" and request.url.path == "/v1/prices":
            if fail_prices["on"]:
                return httpx.Response(500, json={"error": "boom"})
            return httpx.Response(200, json={"id": "price_s1"})
        if request.method == "POST" and request.url.path == "/v1/payment_links":
            return httpx.Response(200, json={"id": "plink_s1", "url": "https://buy.stripe.com/s1"})
        if request.method == "POST" and request.url.path == "/v1/products/prod_s1":
            return httpx.Response(200, json={"id": "prod_s1", "active": False})
        return httpx.Response(404)

    pub = StripePublisher(secret_key="sk_test_1", dry_run=False, transport=httpx.MockTransport(handler))
    with pytest.raises(httpx.HTTPStatusError):
        pub.create_product(venture, sales_copy="Copy")

    cp = PublishStateStore(venture.artifact_dir, venture.venture_id, "stripe").load(dry_run=False)
    assert cp.state == PublishState.RECOVERY_REQUIRED
    assert cp.product_id == "prod_s1"

    # Verify dry-run cleanup never hits network
    dry_pub = StripePublisher(
        secret_key="sk_test_1",
        dry_run=True,
        transport=httpx.MockTransport(lambda req: (_ for _ in ()).throw(AssertionError("dry-run cleanup network"))),
    )
    plan = dry_pub.cleanup_partial_publish(venture)
    assert plan["action"] == "dry_run_plan"
    assert plan["would_deactivate_product_id"] == "prod_s1"

    # Resume live publish -> must NOT re-create product
    calls.clear()
    fail_prices["on"] = False
    ext_id, url = pub.create_product(venture, sales_copy="Copy")
    assert (ext_id, url) == ("prod_s1", "https://buy.stripe.com/s1")
    assert ("POST", "/v1/products") not in calls


def test_lemonsqueezy_idempotent_retry_and_dry_run_never_publishes(tmp_path: Path) -> None:
    venture = _make_venture(tmp_path, "ven_ls_rec")
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        return httpx.Response(
            201,
            json={"data": {"id": "ls_prod_1", "attributes": {"buy_now_url": "https://ls.test/p/1"}}},
        )

    pub = LemonSqueezyPublisher(
        api_key="ls_key", store_id="123", dry_run=False, transport=httpx.MockTransport(handler)
    )
    assert pub.create_product(venture, "Copy") == ("ls_prod_1", "https://ls.test/p/1")
    assert pub.create_product(venture, "Copy") == ("ls_prod_1", "https://ls.test/p/1")
    assert len(calls) == 1

    # Dry-run never hits network even if checkpoint exists
    dry_pub = LemonSqueezyPublisher(
        api_key="ls_key",
        store_id="123",
        dry_run=True,
        transport=httpx.MockTransport(lambda r: (_ for _ in ()).throw(AssertionError("no net"))),
    )
    ext_id, url = dry_pub.create_product(venture, "Copy")
    assert ext_id.startswith("ls_dry_") and "dry-run" in url
    assert json.loads((Path(venture.artifact_dir) / "lemonsqueezy_dryrun.json").read_text(encoding="utf-8"))
