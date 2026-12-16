"""Batch 5 (plan 11.1 + 15 scenario 10): micro-SaaS operational honesty.

No safe deployment path exists (Cloudflare credential is Workers-AI-only, no
wrangler/VPS deploy code), so micro-SaaS ships as a labelled source-code
starter kit, billing_interval is honoured by checkout, and an undeployed
bundle is never labelled deployed/hosted anywhere. Mock transports only.
"""
from __future__ import annotations

import json
import zipfile
from pathlib import Path

import httpx
import pytest

from avc.agents import BuilderAgent, GrowthAgent
from avc.dashboard_public import build_public_dashboard_snapshot
from avc.llm import MockLLMClient
from avc.models import (
    CompanyConfig, CompanyPlaybook, CompanyState, VentureRecord, VentureStatus,
    VentureType,
)
from avc.state import StateStore
from avc.ventures.digital_product import LemonSqueezyPublisher, StripePublisher
from avc.ventures.micro_saas import MicroSaaSPlugin, validate_micro_saas
from avc.ventures.micro_saas_honesty import (
    BillingMismatchError, apply_honesty_metadata, classify_delivery,
    normalize_billing_interval, operational_hosted_gaps, verify_billing_payload,
)
from avc.ventures.polar import PolarPublisher


def _plugin(tmp_path, publisher=None):
    store = StateStore(tmp_path / "state", tmp_path / "docs")
    llm = MockLLMClient()
    plugin = MicroSaaSPlugin(
        state_store=store, builder=BuilderAgent(llm), growth=GrowthAgent(llm),
        publisher=publisher or PolarPublisher(access_token="", dry_run=True),
        github_repo_slug="acme/avc")
    return store, plugin


def _built(tmp_path, publisher=None, venture_id="ven_saas_b5"):
    store, plugin = _plugin(tmp_path, publisher)
    venture = VentureRecord(
        venture_id=venture_id, title="WebhookRelay Edge",
        venture_type=VentureType.MICRO_SAAS,
        thesis="Verify and transform webhooks at the edge", price_cents=1500)
    built = plugin.build(venture)
    return store, plugin, built


# ------------------------------------------------------------------- billing

@pytest.mark.parametrize("raw,want", [
    ("month", "month"), ("monthly", "month"), ("year", "year"),
    ("yearly", "year"), ("annual", "year"), ("one_time", "one_time"),
    ("one-time", "one_time")])
def test_billing_interval_normalization(raw, want):
    assert normalize_billing_interval(raw) == want


@pytest.mark.parametrize("raw", ["", None, "weekly", "free", "subscription"])
def test_billing_interval_unknown_blocks(raw):
    with pytest.raises(BillingMismatchError):
        normalize_billing_interval(raw)


@pytest.mark.parametrize("interval,recurring,count", [
    ("month", "month", 1), ("year", "year", 1), ("one_time", None, None)])
def test_polar_dry_run_payload_honours_billing_interval(tmp_path, interval, recurring, count):
    _, plugin, built = _built(tmp_path)
    built.metadata["billing_interval"] = interval
    published = plugin.publish(built)
    audit = json.loads((Path(built.artifact_dir) / "polar_dryrun.json").read_text())
    assert audit["product"]["recurring_interval"] == recurring
    assert audit["product"]["recurring_interval_count"] == count
    assert audit["product"]["metadata"]["billing_interval"] == interval
    assert "starter kit" in audit["product"]["description"].lower()
    assert published.metadata["checkout_billing_interval"] == interval
    assert published.metadata["checkout_billing_verified"] is True
    landing = (tmp_path / "docs" / "products" / published.slug / "index.html").read_text()
    if interval == "one_time":
        assert "One-Time" in landing
    else:
        assert f"/{interval}" in landing and "Recurring" in landing
        assert "Zero subscriptions" not in landing


def _polar_live_handler(captured, bundle_size):
    def handler(request):
        if request.url.host == "uploads.polar.test":
            return httpx.Response(200, headers={"ETag": '"etag1"'})
        path = request.url.path
        if path == "/v1/files/":
            return httpx.Response(201, json={"id": "file_1", "upload": {
                "id": "up_1", "path": "downloadable/bundle.zip",
                "parts": [{"number": 1, "chunk_start": 0, "chunk_end": bundle_size,
                           "url": "https://uploads.polar.test/p1", "headers": {}}]}})
        if path == "/v1/files/file_1/uploaded":
            return httpx.Response(200, json={"id": "file_1"})
        if path == "/v1/benefits/":
            return httpx.Response(201, json={"id": "ben_1"})
        if path == "/v1/products/":
            captured.update(json.loads(request.content))
            return httpx.Response(201, json={
                "id": "prod_1",
                "recurring_interval": captured.get("recurring_interval"),
                "recurring_interval_count": captured.get("recurring_interval_count")})
        if path == "/v1/products/prod_1/benefits":
            return httpx.Response(200, json={"id": "prod_1"})
        if path == "/v1/checkout-links/":
            return httpx.Response(201, json={"id": "cl_1", "url": "https://buy.polar.sh/cl_1"})
        return httpx.Response(404)
    return handler


@pytest.mark.parametrize("interval,recurring", [
    ("month", "month"), ("year", "year"), ("one_time", None)])
def test_polar_live_mock_payload_honours_billing_interval(tmp_path, interval, recurring):
    art = tmp_path / "art"
    art.mkdir()
    bundle = art / "bundle.zip"
    with zipfile.ZipFile(bundle, "w") as zf:
        zf.writestr("README.md", "starter kit")
    venture = VentureRecord(
        venture_id=f"ven_polar_{interval}", title="Kit",
        venture_type=VentureType.MICRO_SAAS, price_cents=1500,
        artifact_dir=str(art), bundle_path=str(bundle),
        metadata={"billing_interval": interval, "delivery_model": "source_code_starter_kit"})
    captured = {}
    pub = PolarPublisher(access_token="polar_test_token", dry_run=False,
                         transport=httpx.MockTransport(
                             _polar_live_handler(captured, bundle.stat().st_size)))
    ext_id, url = pub.create_product(venture, sales_copy="Starter kit copy")
    assert (ext_id, url) == ("prod_1", "https://buy.polar.sh/cl_1")
    assert captured["recurring_interval"] == recurring
    assert captured["metadata"]["billing_interval"] == interval
    assert venture.metadata["checkout_billing_verified"] is True


def test_polar_live_response_billing_mismatch_blocks(tmp_path):
    art = tmp_path / "art"
    art.mkdir()
    bundle = art / "bundle.zip"
    with zipfile.ZipFile(bundle, "w") as zf:
        zf.writestr("README.md", "kit")
    venture = VentureRecord(
        venture_id="ven_polar_mismatch", title="Kit",
        venture_type=VentureType.MICRO_SAAS, price_cents=1500,
        artifact_dir=str(art), bundle_path=str(bundle),
        metadata={"billing_interval": "year"})

    def handler(request):
        base = _polar_live_handler({}, bundle.stat().st_size)
        if request.url.path == "/v1/products/":
            # Provider created a monthly product for a yearly venture.
            return httpx.Response(201, json={"id": "prod_1", "recurring_interval": "month", "recurring_interval_count": 1})
        return base(request)

    pub = PolarPublisher(access_token="polar_test_token", dry_run=False,
                         transport=httpx.MockTransport(handler))
    with pytest.raises(BillingMismatchError, match="Billing mismatch"):
        pub.create_product(venture, sales_copy="kit")


def test_verify_billing_payload_mismatch_and_implicit():
    assert verify_billing_payload("polar", "month", {"recurring_interval": "month", "recurring_interval_count": 1}) == []
    assert verify_billing_payload("polar", "one_time", {"recurring_interval": None, "recurring_interval_count": None}) == []
    assert verify_billing_payload("polar", "year", {"recurring_interval": "month"})
    # Old implicit payload (no field) is not proof of one-time for micro-SaaS.
    assert verify_billing_payload("polar", "one_time", {"prices": []})


def test_recorded_checkout_mismatch_blocks_publish_before_external_call(tmp_path):
    _, plugin, built = _built(tmp_path)
    built.metadata["billing_interval"] = "year"
    built.metadata["checkout_billing_interval"] = "month"
    assert plugin.publish_blockers(built)
    with pytest.raises(BillingMismatchError, match="mismatch|Recorded"):
        plugin.publish(built)
    assert built.status != VentureStatus.PUBLISHED
    assert not (Path(built.artifact_dir) / "polar_dryrun.json").exists()


def test_tampered_checkout_audit_blocks_publish_and_landing(tmp_path):
    class WrongBillingPolar(PolarPublisher):
        def create_product(self, venture, sales_copy, *, redirect_url=""):
            art = Path(venture.artifact_dir)
            (art / "polar_dryrun.json").write_text(json.dumps(
                {"product": {"recurring_interval": None,
                             "recurring_interval_count": None}}))
            venture.metadata["checkout_billing_interval"] = "month"
            return "polar_dry_x", "https://buy.polar.sh/dry-run/x"

    _, plugin, built = _built(tmp_path, WrongBillingPolar(access_token="", dry_run=True))
    with pytest.raises(BillingMismatchError, match="Billing mismatch"):
        plugin.publish(built)
    assert not (tmp_path / "docs" / "products" / (built.slug or "") / "index.html").exists()


def test_missing_billing_interval_blocks_publish(tmp_path):
    _, plugin, built = _built(tmp_path)
    built.metadata.pop("billing_interval")
    with pytest.raises(BillingMismatchError):
        plugin.publish(built)


def test_stripe_and_lemonsqueezy_billing_honesty(tmp_path):
    _, plugin, built = _built(
        tmp_path, StripePublisher(secret_key="", dry_run=True))
    built.metadata["billing_interval"] = "year"
    plugin.publish(built)
    audit = json.loads((Path(built.artifact_dir) / "stripe_dryrun.json").read_text())
    assert audit["price"]["recurring[interval]"] == "year"

    _, plugin2, built2 = _built(
        tmp_path / "ls", LemonSqueezyPublisher(api_key="", store_id="", dry_run=True),
        venture_id="ven_saas_ls")
    built2.metadata["billing_interval"] = "month"
    with pytest.raises(BillingMismatchError, match="Lemon Squeezy"):
        plugin2.publish(built2)
    built2.metadata["billing_interval"] = "one_time"
    assert plugin2.publish(built2).status == VentureStatus.PUBLISHED


# ------------------------------------------------- scenario 10: not deployed

def test_scenario10_undeployed_micro_saas_not_labelled_deployed_anywhere(tmp_path):
    store, plugin, built = _built(tmp_path)
    passed, errors = plugin.static_validate(built)
    assert passed, errors
    # Even a sales-copy live-service claim is scrubbed before publish.
    built.metadata["sales_copy"] = "Our live hosted service is fully managed, no deployment needed!"
    built.metadata["tagline"] = "Hosted micro-SaaS, ready to use online"
    published = plugin.publish(built)
    meta = published.metadata
    assert meta["delivery_model"] == "source_code_starter_kit"
    assert meta["is_deployed"] is False
    assert meta["deployment_state"] == "not_deployed_starter_kit"
    assert meta["operational_status"] == "not_deployed"
    assert meta["service_url"] == ""

    art = Path(built.artifact_dir)
    landing_dir = tmp_path / "docs" / "products" / published.slug
    surfaces = {
        "landing": (landing_dir / "index.html").read_text(),
        "catalog": (tmp_path / "docs" / "products" / "index.html").read_text(),
        "meta_json": (landing_dir / "meta.json").read_text(),
        "checkout_audit": (art / "polar_dryrun.json").read_text(),
        "readme": (art / "README.md").read_text(),
        "guide": (art / "guide.md").read_text(),
        "deployment": (art / "DEPLOYMENT.md").read_text(),
        "metadata": json.dumps(meta),
        "promo": json.dumps(meta.get("promo_posts") or [])
                 + (art / "devto_dryrun.json").read_text()
                 + (art / "bluesky_dryrun.json").read_text(),
    }
    with zipfile.ZipFile(art / "bundle.zip") as zf:
        assert "DEPLOYMENT.md" in zf.namelist()
        surfaces["bundle_readme"] = zf.read("README.md").decode()
        surfaces["bundle_deployment"] = zf.read("DEPLOYMENT.md").decode()

    snapshot = build_public_dashboard_snapshot(
        dry_run=False, company=CompanyState(), treasury_summary={},
        ventures=[published], gpu_queue=[], human_requests=[], ledger=[],
        recent_sprints=[], playbook=CompanyPlaybook(),
        company_config=CompanyConfig())
    surfaces["dashboard"] = snapshot.model_dump_json()
    dash_meta = snapshot.ventures[0].metadata
    assert dash_meta["delivery_model"] == "source_code_starter_kit"
    assert dash_meta["is_deployed"] is False
    assert "service_url" not in dash_meta

    for name, text in surfaces.items():
        low = text.lower()
        assert "starter kit" in low, f"{name} missing starter-kit label"
        for claim in ("live hosted service", "hosted service is live",
                      "fully managed", "no deployment needed",
                      "operational hosted service", "deployed_operational",
                      '"is_deployed": true', '"is_deployed":true'):
            assert claim not in low, f"{name} claims {claim!r}"
    assert "wrangler deploy" in surfaces["deployment"]
    assert "not a hosted" in surfaces["landing"].lower()


def test_validate_requires_honest_docs_and_deployment_instructions(tmp_path):
    root = tmp_path / "bundle"
    root.mkdir()
    (root / "guide.md").write_text("Deploy guide. " * 40)
    (root / "README.md").write_text("# App\nA live hosted service!")
    (root / "index.html").write_text("<html><body>App</body></html>")
    (root / "worker.js").write_text(
        "export default { async fetch(r) { return new Response('ok'); } };")
    passed, errors, metrics = validate_micro_saas(root, "cloudflare_worker")
    assert not passed
    assert any("starter kit" in e for e in errors)
    assert any("DEPLOYMENT.md" in e for e in errors)
    assert metrics["is_deployed"] is False


# ------------------------------------------------------- operational hosted

_COMPLETE_RECORD = {
    "deployed_url": "https://svc.example.com", "deployed_at": "2026-12-16T00:00:00Z",
    "environment_configured": True,
    "health_check": {"status": "passed", "checked_at": "2026-12-16T01:00:00Z"},
    "functional_check": {"status": "passed", "checked_at": "2026-12-16T01:00:00Z"},
    "auth_required": True, "auth_verified": True,
    "storage_required": True, "storage_verified": True,
    "payment_verified": True, "checkout_billing_interval": "month",
    "operational_status": "operational", "status_checked_at": "2026-12-16T01:00:00Z",
}


def test_hosted_claim_requires_complete_operational_record():
    meta = {"billing_interval": "month", "delivery_model": "operational_hosted_service",
            "operational_deployment": {"deployed_url": "https://svc.example.com"}}
    cls = classify_delivery(meta)
    assert cls["delivery_model"] == "source_code_starter_kit"
    assert cls["is_deployed"] is False and cls["hosted_claim_gaps"]
    apply_honesty_metadata(meta, 1500)
    assert meta["hosted_claim_rejected"] and meta["service_url"] == ""

    for missing in ("health_check", "functional_check", "auth_verified",
                    "storage_verified", "payment_verified", "operational_status",
                    "environment_configured", "deployed_at"):
        record = {k: v for k, v in _COMPLETE_RECORD.items() if k != missing}
        assert operational_hosted_gaps(record, billing_interval="month"), missing
    # Billing disagreement alone also rejects the hosted claim.
    record = dict(_COMPLETE_RECORD, checkout_billing_interval="year")
    assert operational_hosted_gaps(record, billing_interval="month")

    meta = {"billing_interval": "month", "operational_deployment": dict(_COMPLETE_RECORD)}
    cls = classify_delivery(meta)
    assert cls["delivery_model"] == "operational_hosted_service"
    assert cls["is_deployed"] is True
    assert cls["service_url"] == "https://svc.example.com"
    assert cls["operational_status"] == "operational"


# ------------------------------------------------------------- approval bind

def test_qa_approval_binds_delivery_and_billing(tmp_path):
    from avc.boardroom import BoardroomOrchestrator, product_fingerprint
    from avc.config import Settings
    from avc.telegram_bot import TelegramController
    from avc.treasury import TreasuryManager

    settings = Settings(AVC_ROOT_DIR=tmp_path, AVC_STATE_DIR=tmp_path / "state",
                        AVC_DOCS_DIR=tmp_path / "docs", AVC_DRY_RUN=True)
    store = StateStore(settings.resolved_state_dir, settings.resolved_docs_dir)
    treasury = TreasuryManager(store, settings.allowed_vendors)
    orch = BoardroomOrchestrator(
        settings=settings, state_store=store, llm=MockLLMClient(),
        treasury=treasury,
        telegram=TelegramController(bot_token="", chat_id="", state_store=store,
                                    treasury=treasury))
    _, _, built = _built(tmp_path / "build")
    built.artifact_dir = str(store.venture_artifact_dir(built.venture_id))
    Path(built.artifact_dir).mkdir(parents=True, exist_ok=True)
    apply_honesty_metadata(built.metadata, built.price_cents)
    built.metadata["qa_approval"] = {
        "score": 90,
        "product_sha256": product_fingerprint(built, store.artifacts_dir),
        "capabilities_verified": [],
        "acceptance_qa": {"passed": True, "entries": []},
        "micro_saas_delivery": {
            "delivery_model": "source_code_starter_kit",
            "delivery_label": built.metadata["delivery_label"],
            "deployment_state": "not_deployed_starter_kit",
            "is_deployed": False, "billing_interval": "month"},
    }
    assert orch._qa_approval_gap(built) == ""
    # Changing billing after approval voids it (fingerprint + snapshot).
    built.metadata["billing_interval"] = "year"
    assert orch._qa_approval_gap(built) != ""
    # Legacy approval with no delivery snapshot is not publishable.
    built.metadata["billing_interval"] = "month"
    built.metadata["qa_approval"].pop("micro_saas_delivery")
    built.metadata["qa_approval"]["product_sha256"] = product_fingerprint(
        built, store.artifacts_dir)
    assert "delivery model" in orch._qa_approval_gap(built)
