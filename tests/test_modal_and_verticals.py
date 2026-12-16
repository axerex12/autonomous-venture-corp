"""Tests for ModalMediaClient, deploy files, EcosystemPackPlugin, and MicroSaaSPlugin."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

import httpx
import yaml

from avc.agents import BuilderAgent, GrowthAgent
from avc.llm import MockLLMClient
from avc.modal_client import ModalMediaClient
from avc.models import VentureRecord, VentureStatus, VentureType
from avc.state import StateStore
from avc.ventures import (
    DigitalProductPlugin,
    EcosystemPackPlugin,
    MicroSaaSPlugin,
    PolarPublisher,
    YouTubePublisher,
)
from avc.ventures.ecosystem_pack import validate_ecosystem_pack
from avc.ventures.micro_saas import validate_micro_saas


def test_modal_client_dry_run_has_zero_network(tmp_path: Path) -> None:
    spec_path = tmp_path / "promo_render_spec.json"
    spec_path.write_text(json.dumps({"title": "Demo", "segments": []}), encoding="utf-8")

    def fail_transport(request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"Dry-run made network request: {request.method} {request.url}")

    client = ModalMediaClient(
        endpoint_url="https://modal.example.com",
        auth_token="tok_secret",
        dry_run=True,
        transport=httpx.MockTransport(fail_transport),
    )
    res = client.render_promo_video(
        venture_id="ven_m1",
        spec_path=spec_path,
        output_mp4=tmp_path / "promo_short.mp4",
    )
    assert res["status"] == "dry_run"
    assert (tmp_path / "modal_dryrun.json").is_file()


def test_modal_client_live_and_digital_product_auto_youtube_upload(tmp_path: Path, monkeypatch) -> None:
    store = StateStore(tmp_path / "state", tmp_path / "docs")
    art = store.venture_artifact_dir("ven_live_m")
    (art / "index.html").write_text("<html><head></head><body>Tool</body></html>", encoding="utf-8")
    (art / "guide.md").write_text("# Guide\n\n" + ("x" * 350), encoding="utf-8")
    (art / "README.md").write_text("# Readme", encoding="utf-8")
    bundle = art / "bundle.zip"
    with zipfile.ZipFile(bundle, "w") as zf:
        zf.write(art / "index.html", arcname="index.html")

    def modal_handler(request: httpx.Request) -> httpx.Response:
        assert request.headers.get("authorization") == "Bearer modal_tok"
        assert request.url.path == "/render-demo-video"
        return httpx.Response(200, content=b"FAKE_MP4_BYTES")

    modal_client = ModalMediaClient(
        endpoint_url="https://modal.example.test",
        auth_token="modal_tok",
        dry_run=False,
        transport=httpx.MockTransport(modal_handler),
    )

    yt_pub = YouTubePublisher(
        client_id="cid", client_secret="csec", refresh_token="rtok", dry_run=False
    )
    monkeypatch.setattr(yt_pub, "upload_video", lambda v, video_path: ("yt_123", "https://youtube.com/shorts/yt_123"))

    polar_pub = PolarPublisher(access_token="polar_tok", dry_run=True)
    # Force live Modal branch while keeping Polar mocked
    monkeypatch.setattr(polar_pub, "dry_run", False)
    monkeypatch.setattr(polar_pub, "create_product", lambda v, sales_copy, redirect_url="": ("prod_1", "https://buy.polar.sh/p1"))

    llm = MockLLMClient()
    plugin = DigitalProductPlugin(
        state_store=store,
        builder=BuilderAgent(llm),
        growth=GrowthAgent(llm),
        publisher=polar_pub,
        enable_playwright=False,
        github_repo_slug="acme/avc",
        modal_client=modal_client,
        youtube_publisher=yt_pub,
    )
    venture = VentureRecord(
        venture_id="ven_live_m",
        title="Modal Video Tool",
        venture_type=VentureType.DIGITAL_PRODUCT,
        thesis="Auto video upload test",
        price_cents=1500,
        artifact_dir=str(art),
        bundle_path=str(bundle),
    )
    published = plugin.publish(venture)
    assert published.metadata["modal_promo_render"]["status"] == "completed"
    assert (art / "promo_short.mp4").read_bytes() == b"FAKE_MP4_BYTES"
    assert published.metadata["promo_youtube_url"] == "https://youtube.com/shorts/yt_123"


def test_ecosystem_pack_plugin_and_validators(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "state", tmp_path / "docs")
    llm = MockLLMClient()
    plugin = EcosystemPackPlugin(
        state_store=store,
        builder=BuilderAgent(llm),
        growth=GrowthAgent(llm),
        publisher=PolarPublisher(access_token="", dry_run=True),
        github_repo_slug="acme/avc",
    )
    venture = VentureRecord(
        venture_id="ven_eco1",
        title="TabGuard MV3",
        venture_type=VentureType.ECOSYSTEM_PACK,
        thesis="Save browser sessions cleanly",
        price_cents=1900,
    )
    built = plugin.build(venture)
    passed, errors = plugin.static_validate(built)
    assert passed is True, errors
    # Batch 5: structural pass alone cannot publish; env verification (or a
    # documented owner-policy waiver, used here) is required.
    import pytest
    with pytest.raises(RuntimeError, match="structural checks alone"):
        plugin.publish(built)
    from avc.qa_acceptance import ecosystem_environment_record
    built.metadata["ecosystem_verification"] = ecosystem_environment_record(
        "chrome_extension", status="waived_owner_policy", owner_policy=True,
        reason="test owner policy waiver")
    plugin.acceptance_required = False  # owner policy: AVC_QA_ACCEPTANCE_REQUIRED=false
    published = plugin.publish(built)
    assert published.status == VentureStatus.PUBLISHED
    assert published.demo_url.endswith("/products/tabguard-mv3-extension/")

    # Invalid MV3 manifest fails
    bad_ext = tmp_path / "bad_ext"
    bad_ext.mkdir()
    (bad_ext / "guide.md").write_text("x" * 350, encoding="utf-8")
    (bad_ext / "README.md").write_text("# Ext", encoding="utf-8")
    (bad_ext / "manifest.json").write_text(json.dumps({"manifest_version": 2, "name": "Old"}), encoding="utf-8")
    ok, errs, _ = validate_ecosystem_pack(bad_ext, "chrome_extension")
    assert ok is False and any("manifest_version: 3" in e for e in errs)

    # n8n workflow validation
    n8n_dir = tmp_path / "n8n"
    n8n_dir.mkdir()
    (n8n_dir / "guide.md").write_text("x" * 350, encoding="utf-8")
    (n8n_dir / "README.md").write_text("# n8n", encoding="utf-8")
    (n8n_dir / "workflow.json").write_text(json.dumps({"nodes": [{"id": "1"}], "connections": {}}), encoding="utf-8")
    assert validate_ecosystem_pack(n8n_dir, "n8n_workflow")[0] is True
    (n8n_dir / "workflow.json").write_text(json.dumps({"nodes": [], "connections": {}}), encoding="utf-8")
    assert validate_ecosystem_pack(n8n_dir, "n8n_workflow")[0] is False

    # cli_tool stub rejection
    cli_dir = tmp_path / "cli"
    cli_dir.mkdir()
    (cli_dir / "guide.md").write_text("x" * 350, encoding="utf-8")
    (cli_dir / "README.md").write_text("# CLI", encoding="utf-8")
    (cli_dir / "tool.py").write_text("def run():\n    pass\n", encoding="utf-8")
    assert validate_ecosystem_pack(cli_dir, "cli_tool")[0] is False


def test_micro_saas_plugin_and_validators(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "state", tmp_path / "docs")
    llm = MockLLMClient()
    plugin = MicroSaaSPlugin(
        state_store=store,
        builder=BuilderAgent(llm),
        growth=GrowthAgent(llm),
        publisher=PolarPublisher(access_token="", dry_run=True),
        github_repo_slug="acme/avc",
    )
    venture = VentureRecord(
        venture_id="ven_saas1",
        title="WebhookRelay Edge",
        venture_type=VentureType.MICRO_SAAS,
        thesis="Verify and transform webhooks at the edge",
        price_cents=1500,
    )
    built = plugin.build(venture)
    passed, errors = plugin.static_validate(built)
    assert passed is True, errors
    published = plugin.publish(built)
    assert published.status == VentureStatus.PUBLISHED

    # vps_docker stub rejection
    vps_dir = tmp_path / "vps_bad"
    vps_dir.mkdir()
    (vps_dir / "guide.md").write_text("x" * 350, encoding="utf-8")
    (vps_dir / "README.md").write_text("# SaaS", encoding="utf-8")
    (vps_dir / "index.html").write_text("<html><body>App</body></html>", encoding="utf-8")
    (vps_dir / "app.py").write_text("def health():\n    pass\n", encoding="utf-8")
    assert validate_micro_saas(vps_dir, "vps_docker")[0] is False


def test_deploy_blueprint_files_exist_and_parse() -> None:
    root = Path(__file__).resolve().parents[1]
    assert (root / "deploy" / "Dockerfile").is_file()
    assert (root / "deploy" / "sandbox" / "Dockerfile").is_file()
    assert (root / "deploy" / "systemd" / "avc-sprint.service").is_file()
    assert (root / "deploy" / "systemd" / "avc-sprint.timer").is_file()
    assert (root / "deploy" / "README_VPS.md").is_file()
    compose = yaml.safe_load((root / "deploy" / "docker-compose.yml").read_text(encoding="utf-8"))
    assert "avc" in compose["services"]
