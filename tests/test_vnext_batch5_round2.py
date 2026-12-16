"""Gemini Batch 5 round 2: deferred billing stamps, fail-closed resume,
un-park restoration, and cheap non-blockers. Mock transports only."""
from __future__ import annotations

import json
import zipfile
from pathlib import Path

import httpx
import pytest

from avc.checkout_integrity import CheckoutPriceMismatchError
from avc.models import PublishState, VentureRecord, VentureStatus, VentureType
from avc.publishing import PublishStateStore
from avc.ventures.digital_product import LemonSqueezyPublisher, StripePublisher
from avc.ventures.micro_saas_honesty import (
    BillingMismatchError, classify_delivery, offer_disclosure,
    verify_billing_payload,
)
from avc.ventures.polar import PolarPublisher


def _venture(tmp_path, vid, interval="month"):
    art = tmp_path / vid
    art.mkdir(parents=True)
    bundle = art / "bundle.zip"
    with zipfile.ZipFile(bundle, "w") as zf:
        zf.writestr("README.md", "kit")
    return VentureRecord(
        venture_id=vid, title="Kit", venture_type=VentureType.MICRO_SAAS,
        price_cents=1500, artifact_dir=str(art), bundle_path=str(bundle),
        metadata={"billing_interval": interval,
                  "checkout_billing_verified": True})  # stale stamp must clear


def _polar_handler(bundle_size, product_resp, get_resp=None):
    def handler(request):
        if request.url.host == "uploads.polar.test":
            return httpx.Response(200, headers={"ETag": '"e1"'})
        path = request.url.path
        if path == "/v1/files/":
            return httpx.Response(201, json={"id": "file_1", "upload": {
                "id": "up_1", "path": "d/bundle.zip", "parts": [
                    {"number": 1, "chunk_start": 0, "chunk_end": bundle_size,
                     "url": "https://uploads.polar.test/p1", "headers": {}}]}})
        if path.endswith("/uploaded"):
            return httpx.Response(200, json={"id": "file_1"})
        if path == "/v1/benefits/":
            return httpx.Response(201, json={"id": "ben_1"})
        if path == "/v1/products/" and request.method == "POST":
            return product_resp
        if path.startswith("/v1/products/") and request.method == "GET":
            return get_resp or httpx.Response(404)
        if path.endswith("/benefits"):
            return httpx.Response(200, json={"id": "prod_1"})
        if path == "/v1/checkout-links/":
            return httpx.Response(201, json={"id": "cl_1", "url": "https://buy.polar.sh/cl_1"})
        return httpx.Response(404)
    return handler


@pytest.mark.parametrize("resp", [
    httpx.Response(201, json={"id": "prod_1", "prices": [{"price_amount": 1500}]}),  # missing recurring_interval
    httpx.Response(201, json={"id": "prod_1", "prices": [{"price_amount": 1500}], "recurring_interval": "year",
                              "recurring_interval_count": 1}),
    httpx.Response(201, json={"id": "prod_1", "prices": [{"price_amount": 1500}], "recurring_interval": "month",
                              "recurring_interval_count": 3}),
])
def test_polar_live_unverified_response_blocks_and_no_stamp(tmp_path, resp):
    v = _venture(tmp_path, "ven_polar_r2")
    pub = PolarPublisher(access_token="tok", dry_run=False, transport=httpx.MockTransport(
        _polar_handler(Path(v.bundle_path).stat().st_size, resp)))
    with pytest.raises(BillingMismatchError):
        pub.create_product(v, sales_copy="kit")
    assert v.metadata.get("checkout_billing_verified") is not True


def test_polar_resume_non200_and_missing_interval_fail_closed(tmp_path):
    for name, get_resp in [
            ("non200", httpx.Response(500, json={})),
            ("missing", httpx.Response(200, json={"id": "prod_1", "prices": [{"price_amount": 1500}]}))]:
        v = _venture(tmp_path, f"ven_polar_resume_{name}")
        store = PublishStateStore(v.artifact_dir, v.venture_id, "polar")
        cp = store.load(dry_run=False)
        cp.attempts = 1
        store.transition(cp, PublishState.PRODUCT_CREATED, product_id="prod_1",
                         file_id="file_1", benefit_id="ben_1")
        pub = PolarPublisher(access_token="tok", dry_run=False,
                             transport=httpx.MockTransport(_polar_handler(
                                 10, httpx.Response(201, json={}), get_resp)))
        with pytest.raises((BillingMismatchError, CheckoutPriceMismatchError)):
            pub.create_product(v, sales_copy="kit")
        assert v.metadata.get("checkout_billing_verified") is not True


def _stripe_handler(price_resp, get_resp=None):
    def handler(request):
        path = request.url.path
        if path == "/v1/products" and request.method == "POST":
            return httpx.Response(200, json={"id": "prod_s"})
        if path == "/v1/prices" and request.method == "POST":
            return price_resp
        if path.startswith("/v1/prices/") and request.method == "GET":
            return get_resp or httpx.Response(404)
        if path == "/v1/payment_links":
            return httpx.Response(200, json={"id": "plink_1",
                                             "url": "https://buy.stripe.com/x"})
        return httpx.Response(404)
    return handler


@pytest.mark.parametrize("price", [
    {"id": "price_1", "unit_amount": 1500},  # no recurring evidence
    {"id": "price_1", "unit_amount": 1500, "recurring": {"interval": "year", "interval_count": 1}},
    {"id": "price_1", "unit_amount": 1500, "recurring": None},
    {"id": "price_1", "unit_amount": 1500, "recurring": {"interval": "month", "interval_count": 2}},
])
def test_stripe_live_price_mismatch_blocks_and_no_stamp(tmp_path, price):
    v = _venture(tmp_path, "ven_stripe_r2")
    pub = StripePublisher(secret_key="sk", dry_run=False, transport=httpx.MockTransport(
        _stripe_handler(httpx.Response(200, json=price))))
    with pytest.raises(BillingMismatchError):
        pub.create_product(v, sales_copy="kit")
    assert v.metadata.get("checkout_billing_verified") is not True


def test_stripe_live_price_verified_and_resume_get(tmp_path):
    good = {"id": "price_1", "unit_amount": 1500, "recurring": {"interval": "month", "interval_count": 1}}
    v = _venture(tmp_path, "ven_stripe_ok")
    pub = StripePublisher(secret_key="sk", dry_run=False, transport=httpx.MockTransport(
        _stripe_handler(httpx.Response(200, json=good))))
    assert pub.create_product(v, sales_copy="kit")[0] == "prod_s"
    assert v.metadata["checkout_billing_verified"] is True

    # Resume with checkpoint price_id: GET verifies; mismatch fails closed.
    v2 = _venture(tmp_path, "ven_stripe_resume")
    store = PublishStateStore(v2.artifact_dir, v2.venture_id, "stripe")
    cp = store.load(dry_run=False)
    cp.attempts = 1
    store.transition(cp, PublishState.PRODUCT_CREATED,
                     product_id="prod_s", price_id="price_1")
    bad = httpx.Response(200, json={"id": "price_1", "unit_amount": 1500, "recurring": None})
    pub2 = StripePublisher(secret_key="sk", dry_run=False, transport=httpx.MockTransport(
        _stripe_handler(httpx.Response(200, json=good), bad)))
    with pytest.raises(BillingMismatchError):
        pub2.create_product(v2, sales_copy="kit")
    assert v2.metadata.get("checkout_billing_verified") is not True
    # Non-200 GET also fails closed.
    pub3 = StripePublisher(secret_key="sk", dry_run=False, transport=httpx.MockTransport(
        _stripe_handler(httpx.Response(200, json=good), httpx.Response(500))))
    with pytest.raises((BillingMismatchError, CheckoutPriceMismatchError)):
        pub3.create_product(v2, sales_copy="kit")
    assert v2.metadata.get("checkout_billing_verified") is not True


def test_lemonsqueezy_stamp_only_after_success(tmp_path):
    v = _venture(tmp_path, "ven_ls_r2", interval="one_time")

    def fail(request):
        return httpx.Response(500, json={})

    pub = LemonSqueezyPublisher(api_key="k", store_id="1", dry_run=False,
                                transport=httpx.MockTransport(fail))
    with pytest.raises(httpx.HTTPStatusError):
        pub.create_product(v, sales_copy="kit")
    assert v.metadata.get("checkout_billing_verified") is not True


def test_verify_payload_counts_and_stripe_explicit():
    assert verify_billing_payload("polar", "month",
        {"recurring_interval": "month", "recurring_interval_count": 1}) == []
    assert verify_billing_payload("polar", "month",
        {"recurring_interval": "month"})  # count missing
    assert verify_billing_payload("stripe", "one_time", {"recurring": None}) == []
    assert verify_billing_payload("stripe", "one_time", {})  # implicit != proof
    assert verify_billing_payload("stripe", "month",
        {"recurring[interval]": "month", "recurring[interval_count]": "1"}) == []


def test_unpark_month_to_one_time_fix_through_finders(tmp_path):
    from tests.test_vnext_batch5_review_fixes import _approved_micro, _orch
    orch, store = _orch(tmp_path)
    venture = _approved_micro(orch, store, billing="month")
    venture.status = VentureStatus.QA_REVIEW
    store.upsert_venture(venture)
    orch._approval_gap = lambda v: ""
    orch._spec_gate_gap = lambda v: ""
    plugin = orch.registry.get(VentureType.MICRO_SAAS)
    # Lemon Squeezy cannot honour month -> park; owner fix month->one_time.
    plugin.publisher = LemonSqueezyPublisher(api_key="", store_id="", dry_run=True)
    result = orch._publish_or_request_secrets(plugin, venture)
    assert "parked" in result
    parked = store.load_ventures()[0]
    assert parked.status == VentureStatus.AWAITING_HUMAN
    assert parked.metadata["publish_blocked_prev_status"] == "qa_review"
    assert parked.metadata["publish_blocked_publisher"] == "LemonSqueezyPublisher"
    assert orch._find_resumable_single_shot_venture() is None
    parked.metadata["billing_interval"] = "one_time"
    store.upsert_venture(parked)
    found = orch._find_resumable_single_shot_venture()
    assert found is not None and found.venture_id == venture.venture_id
    assert found.status == VentureStatus.QA_REVIEW  # restored, not stranded
    assert "fresh QA required" in found.qa_feedback  # billing fix voids QA bind
    assert not found.metadata.get("publish_blocked_paused")


def test_nonblocking_honesty_bits(tmp_path):
    hosted = {"delivery_model": "operational_hosted_service",
              "service_url": "https://x.example", "operational_status": "operational",
              "billing_interval": "month"}
    text = offer_disclosure(hosted, 1500)
    assert "for the hosted service" in text and "starter-kit" not in text
    # Invalid interval cannot classify hosted even with complete record.
    record = {
        "deployed_url": "https://x.example", "deployed_at": "2026-01-01",
        "environment_configured": True,
        "health_check": {"status": "passed", "checked_at": "2026-01-01"},
        "functional_check": {"status": "passed", "checked_at": "2026-01-01"},
        "auth_required": False, "storage_required": False,
        "payment_verified": True, "operational_status": "operational",
        "status_checked_at": "2026-01-01",
        "checkout_billing_interval": "month"}
    cls = classify_delivery({"billing_interval": "bogus",
                             "operational_deployment": record})
    assert cls["is_deployed"] is False
    # Manifest traversal rejected.
    from avc.ventures.ecosystem_pack import _manifest_file_within
    root = tmp_path / "pack"
    root.mkdir()
    (tmp_path / "outside.html").write_text("x")
    assert not _manifest_file_within(root, "../outside.html")
    assert not _manifest_file_within(root, "/etc/passwd")
