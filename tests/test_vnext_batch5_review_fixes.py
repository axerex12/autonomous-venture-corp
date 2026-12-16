"""Gemini Batch 5 review blockers: funnel ternary, publish guard/parking,
ecosystem waiver under mandatory acceptance, CRO honesty preservation."""
from __future__ import annotations

from pathlib import Path

from avc.funnel import _render_product_landing_html
from avc.models import VentureRecord, VentureStatus, VentureType


def _landing(**kw):
    base = dict(
        venture_id="ven_x", title="Tool", tagline="Does things",
        sales_copy="Copy.", seo_title="Tool", keywords=["tool"],
        price_cents=1500, checkout_url="https://example.com/buy",
        features=["Feature Alpha", "Feature Beta"])
    base.update(kw)
    return _render_product_landing_html(**base)


def test_funnel_features_both_offer_label_cases():
    with_label = _landing(offer_label="Source-code starter kit (not a hosted service)",
                          delivery_model="source_code_starter_kit",
                          offer_disclosure="Nothing is hosted.")
    assert "What's Included in the Source-code starter kit" in with_label
    assert "Feature Alpha" in with_label and "Feature Beta" in with_label
    assert '<section class="card features-card">' in with_label
    assert "About This Starter Kit" in with_label
    assert "complete source-code bundle" in with_label

    without = _landing()
    assert "What's Included in Full Kit" in without
    assert "Feature Alpha" in without and "Feature Beta" in without
    assert '<section class="card features-card">' in without


def test_funnel_starter_wording_gated_on_delivery_model():
    hosted = _landing(offer_label="Operational hosted service",
                      delivery_model="operational_hosted_service",
                      offer_disclosure="Hosted.")
    assert "About This Starter Kit" not in hosted
    assert "complete source-code bundle" not in hosted
    assert "Feature Alpha" in hosted


def _orch(tmp_path):
    from avc.boardroom import BoardroomOrchestrator
    from avc.config import Settings
    from avc.llm import MockLLMClient
    from avc.state import StateStore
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
    return orch, store


def _approved_micro(orch, store, *, billing="bogus"):
    from avc.boardroom import product_fingerprint
    from avc.ventures.micro_saas_honesty import apply_honesty_metadata

    venture = VentureRecord(
        venture_id="ven_park", title="ParkMe", venture_type=VentureType.MICRO_SAAS,
        thesis="Relay webhooks", price_cents=1500,
        status=VentureStatus.AWAITING_HUMAN,
        metadata={"billing_interval": "month"})
    venture.artifact_dir = str(store.venture_artifact_dir(venture.venture_id))
    Path(venture.artifact_dir).mkdir(parents=True, exist_ok=True)
    apply_honesty_metadata(venture.metadata, venture.price_cents)
    venture.metadata["qa_approval"] = {
        "score": 90,
        "product_sha256": product_fingerprint(venture, store.artifacts_dir),
        "capabilities_verified": [],
        "acceptance_qa": {"passed": True, "entries": []},
        "micro_saas_delivery": {
            "delivery_model": "source_code_starter_kit",
            "delivery_label": venture.metadata["delivery_label"],
            "deployment_state": "not_deployed_starter_kit",
            "is_deployed": False, "billing_interval": "month"},
    }
    venture.metadata["billing_interval"] = billing  # break after approval bind
    store.upsert_venture(venture)
    return venture


def test_ready_human_publish_blockers_park_no_crash_loop(tmp_path):
    orch, store = _orch(tmp_path)
    venture = _approved_micro(orch, store)
    # QA gap (billing changed) or publish_blockers: either way shared guard
    # parks instead of direct publish raising BillingMismatchError.
    orch._approval_gap = lambda v: ""
    orch._spec_gate_gap = lambda v: ""
    plugin = orch.registry.get(VentureType.MICRO_SAAS)
    result = orch._publish_or_request_secrets(plugin, venture)
    assert "Refused to publish" in result and "parked" in result
    parked = store.load_ventures()[0]
    assert parked.status == VentureStatus.AWAITING_HUMAN
    assert parked.metadata["publish_blocked_paused"] is True
    # Finders skip it: no reselection/crash loop.
    assert orch._find_ready_human_venture() is None
    assert orch._find_resumable_single_shot_venture() is None
    # Deduped owner request exists exactly once.
    reqs = [r for r in store.load_human_requests()
            if r.dedupe_key == f"publish_blocked:{venture.venture_id}"]
    assert len(reqs) == 1
    # Fixing the refusal input un-parks.
    parked.metadata["billing_interval"] = "month"
    store.upsert_venture(parked)
    assert orch._publish_block_cleared(store.load_ventures()[0]) is True


def test_cro_price_headline_and_ecosystem_disclosure_preserved(tmp_path):
    from avc.agents import CROExperimentProposal
    from avc.models import BoardroomDecision, SprintMeeting

    orch, store = _orch(tmp_path)
    # Ecosystem venture: CRO redeploy must keep label/disclosure.
    art = store.venture_artifact_dir("ven_eco_cro")
    art.mkdir(parents=True, exist_ok=True)
    (art / "index.html").write_text("<html><body>demo</body></html>", encoding="utf-8")
    venture = VentureRecord(
        venture_id="ven_eco_cro", title="EcoPack", slug="ecopack",
        venture_type=VentureType.ECOSYSTEM_PACK, thesis="Pack",
        price_cents=1900, status=VentureStatus.PUBLISHED,
        published_url="https://example.com/buy", artifact_dir=str(art),
        metadata={
            "target_ecosystem": "cli_tool",
            "ecosystem_verification": {
                "target_ecosystem": "cli_tool", "status": "verified",
                "advertised_deliverable": "CLI tool pack",
                "tested_environment": "local CLI subprocess", "reason": ""},
            "features": ["Feature Alpha"], "visits": 10,
        })
    store.upsert_venture(venture)
    orch.growth.propose_cro_experiment = lambda **kw: CROExperimentProposal(
        new_headline="EcoPack Pro", new_sales_copy="Better copy.",
        new_price_cents=1900, rationale="test")  # copy-only; price change blocks (Batch 6)
    sprint = SprintMeeting(sprint_id="s1")
    out = orch._execute_decision(
        BoardroomDecision(action="run_growth_experiment",
                          target_venture_id="ven_eco_cro",
                          venture_type=VentureType.ECOSYSTEM_PACK,
                          title="EcoPack", thesis="Pack"),
        sprint)
    assert "$19.00" in out and "copy update" in out
    page = (store.docs_dir / "products" / "ecopack" / "index.html").read_text()
    assert "CLI tool pack" in page
    assert "Verified in target environment: local CLI subprocess" in page
    assert "Feature Alpha" in page
    saved = store.load_ventures()[0]
    assert saved.metadata["offer_disclosure"].startswith("Verified in target")


def test_cro_micro_stale_price_and_headline_scrubbed(tmp_path):
    from avc.agents import CROExperimentProposal
    from avc.models import BoardroomDecision, SprintMeeting

    orch, store = _orch(tmp_path)
    art = store.venture_artifact_dir("ven_micro_cro")
    art.mkdir(parents=True, exist_ok=True)
    (art / "index.html").write_text("<html><body>demo</body></html>", encoding="utf-8")
    venture = VentureRecord(
        venture_id="ven_micro_cro", title="Relay", slug="relay",
        venture_type=VentureType.MICRO_SAAS, thesis="Relay webhooks",
        price_cents=1500, status=VentureStatus.PUBLISHED,
        published_url="https://example.com/buy", artifact_dir=str(art),
        metadata={"billing_interval": "month", "tagline": "Our live service relays",
                  "features": ["Feature Alpha"], "visits": 10})
    store.upsert_venture(venture)
    orch.growth.propose_cro_experiment = lambda **kw: CROExperimentProposal(
        new_headline="Live service relay, fully managed",
        new_sales_copy="Sign up and start using our hosted service.",
        new_price_cents=1500, rationale="test")  # copy-only; price change blocks (Batch 6)
    sprint = SprintMeeting(sprint_id="s2")
    orch._execute_decision(
        BoardroomDecision(action="run_growth_experiment",
                          target_venture_id="ven_micro_cro",
                          venture_type=VentureType.MICRO_SAAS,
                          title="Relay", thesis="Relay webhooks"),
        sprint)
    saved = store.load_ventures()[0]
    assert saved.price_cents == 1500
    assert "$15.00/month" in saved.metadata["offer_disclosure"]
    assert "live service" not in saved.metadata["seo_title"].lower()
    assert "fully managed" not in saved.metadata["seo_title"].lower()
    assert "live service" not in saved.metadata["tagline"].lower()
    page = (store.docs_dir / "products" / "relay" / "index.html").read_text()
    assert "$15.00" in page and "Feature Alpha" in page
    assert "Source-code starter kit" in page


def test_dashboard_ecosystem_verification_exported(tmp_path):
    from avc.dashboard_public import _sanitize_venture

    venture = VentureRecord(
        venture_id="ven_dash", title="Eco", venture_type=VentureType.ECOSYSTEM_PACK,
        thesis="Pack", metadata={
            "target_ecosystem": "cli_tool",
            "ecosystem_verification": {
                "target_ecosystem": "cli_tool", "status": "waived_owner_policy",
                "reason": "owner policy", "advertised_deliverable": "CLI pack",
                "tested_environment": "none", "blocked": False,
                "owner_policy": True},
            "offer_label": "CLI pack",
            "offer_disclosure": "Waived by owner policy; not env-verified"})
    public = _sanitize_venture(venture)
    assert public.metadata["ecosystem_verification"]["status"] == "waived_owner_policy"
    assert public.metadata["ecosystem_verification"]["owner_policy"] is True
    assert public.metadata["offer_disclosure"].startswith("Waived")
