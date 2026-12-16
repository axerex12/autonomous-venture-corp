"""Gemini Batch 6 round 1: 6 blockers. Mock/fixture only, production paths."""
from __future__ import annotations

import json
import zipfile
from pathlib import Path

import httpx
import pytest

from avc.boardroom import BoardroomOrchestrator
from avc.checkout_integrity import CheckoutPriceMismatchError, stamp_checkout_offer
from avc.config import Settings
from avc.contracts import FunnelEvent, FunnelStage
from avc.intelligence.experiments import (
    PricingExperiment, PricingExperimentStore, PricingVariant,
    aggregate_variant_funnel_events, conclude_experiment,
    evaluate_pricing_experiment, stop_experiment,
)
from avc.llm import MockLLMClient
from avc.marketing import (
    build_channel_strategy, channel_performance, extract_commercial_signals,
    find_buyer_matches, marketing_status_for,
)
from avc.models import (
    BoardroomDecision, PublishState, SprintMeeting, VenturePhase,
    VentureRecord, VentureStatus, VentureType,
)
from avc.publishing import PublishStateStore
from avc.research import MarketSignalItem
from avc.state import StateStore
from avc.telegram_bot import TelegramController
from avc.treasury import TreasuryManager
from avc.ventures.digital_product import StripePublisher
from avc.ventures.polar import PolarPublisher
from tests.test_vnext_batch6_growth import _live_experiment, _orch, _propose, _venture


def _start_live(orch, store, tmp_path, price=2900):
    venture = _venture(store, tmp_path)
    stamp_checkout_offer(venture.metadata, provider="polar", product_id="p1",
                         checkout_url=venture.published_url, price_cents=1900,
                         verified=True, source="live_response")
    venture.metadata["cro_variant_checkout"] = {
        "checkout_url": f"https://buy.example/kit{price}", "product_id": "p2",
        "provider": "polar", "checkout_price_cents": price, "verified": True}
    venture.metadata["cro_funnel_capture"] = {"verified": True}
    store.upsert_venture(venture)
    _propose(orch, price)
    out = orch._execute_decision(
        BoardroomDecision(action="run_growth_experiment",
                          target_venture_id="ven_cro6", rationale="t"),
        SprintMeeting(sprint_id="s1"))
    assert "Started" in out
    return PricingExperimentStore(store.state_dir).for_venture("ven_cro6")[-1]


# 1. ID collisions / concurrent running / terminal immutability

def test_refuses_any_new_cro_while_running_and_rerun_unique_id(tmp_path):
    orch, store = _orch(tmp_path, cro_live_pricing_experiments_enabled=True)
    exp1 = _start_live(orch, store, tmp_path)
    # Different price while running: refused, no second experiment.
    _propose(orch, 3900)
    out = orch._execute_decision(
        BoardroomDecision(action="run_growth_experiment",
                          target_venture_id="ven_cro6", rationale="t"),
        SprintMeeting(sprint_id="s2"))
    assert "already running" in out
    # Copy-only while running: refused too.
    _propose(orch, 1900, headline="Sneaky")
    out = orch._execute_decision(
        BoardroomDecision(action="run_growth_experiment",
                          target_venture_id="ven_cro6", rationale="t"),
        SprintMeeting(sprint_id="s3"))
    assert "already running" in out
    assert store.load_ventures()[0].metadata["seo_title"] == "Old Headline"
    assert len(PricingExperimentStore(store.state_dir).for_venture("ven_cro6")) == 1
    # Stop, snapshot, rerun same price: unique ID, stopped record preserved.
    orch._stop_cro_experiment("ven_cro6", "owner")
    stopped = PricingExperimentStore(store.state_dir).for_venture("ven_cro6")[0]
    snap = stopped.model_dump(mode="json")
    _propose(orch, 2900)
    orch._execute_decision(
        BoardroomDecision(action="run_growth_experiment",
                          target_venture_id="ven_cro6", rationale="t"),
        SprintMeeting(sprint_id="s4"))
    exps = PricingExperimentStore(store.state_dir).for_venture("ven_cro6")
    assert len(exps) == 2
    assert exps[0].model_dump(mode="json") == snap
    assert exps[1].experiment_id != exp1.experiment_id
    assert exps[1].experiment_id.startswith("cro_ven_cro6_2900_")


def test_terminal_immutable(tmp_path):
    exp = _live_experiment(status="stopped", stopped_reason="x")
    with pytest.raises(ValueError):
        aggregate_variant_funnel_events(exp, [])
    ev = evaluate_pricing_experiment(exp)
    assert ev.decision == "stopped"
    assert conclude_experiment(exp, ev) is None
    store = PricingExperimentStore(tmp_path)
    store.upsert(exp)
    mutated = exp.model_copy(deep=True); mutated.status = "running"
    with pytest.raises(ValueError):
        store.upsert(mutated)
    concluded = _live_experiment(experiment_id="exp2", status="concluded",
                                 winner_variant_id="control")
    assert evaluate_pricing_experiment(concluded).decision == "concluded"
    with pytest.raises(ValueError):
        stop_experiment(concluded, "nope")
    # Store refuses second running for same venture.
    store.upsert(_live_experiment(experiment_id="r1"))
    with pytest.raises(ValueError):
        store.upsert(_live_experiment(experiment_id="r2"))


# 2. Two-pass contamination / anonymous / $0 / None

def test_aggregate_two_pass_money_and_amounts():
    exp = _live_experiment()
    def ev(i, variant, stage, visitor, amount=None):
        return FunnelEvent(event_id=i, venture_id="v1", experiment_id="exp1",
                           variant=variant, stage=stage, visitor_hash=visitor,
                           amount_cents=amount)
    events = [
        # Contaminated visitor buys+refunds BEFORE contaminating view.
        ev("a1", "control", FunnelStage.PURCHASE, "a", 999),
        ev("a2", "control", FunnelStage.REFUND, "a", 999),
        ev("a3", "variant_2900", FunnelStage.PAGE_VIEW, "a"),
        ev("b1", "control", FunnelStage.PAGE_VIEW, "b"),
        ev("b2", "control", FunnelStage.PURCHASE, "b", 0),       # $0 mismatch
        ev("c1", "control", FunnelStage.PURCHASE, "c", None),    # unknown amount
        ev("d1", "control", FunnelStage.REFUND, "d", None),
        ev("anon1", "control", FunnelStage.PURCHASE, None, 1900),
        ev("anon2", "control", FunnelStage.REFUND, "  ", 500),
        ev("anon3", "control", FunnelStage.PAGE_VIEW, None),
    ]
    result = aggregate_variant_funnel_events(exp, events)
    control, variant = exp.variants
    assert result["contaminated_visitors"] == 1
    assert result["anonymous_excluded"] == 3
    assert set(result["missing_amount_events"]) == {"c1", "d1"}
    assert control.purchases == 2 and control.revenue_cents == 0
    assert control.refunds == 1 and control.refunded_cents == 0
    assert variant.purchases == 0 and variant.revenue_cents == 0
    assert [m["transaction_cents"] for m in result["transaction_price_mismatches"]] == [0]


# 3. Rollback crash / micro sales_copy / publish park

def test_rollback_control_mismatch_adopts_checkout_price(tmp_path):
    orch, store = _orch(tmp_path, cro_live_pricing_experiments_enabled=True)
    exp = _start_live(orch, store, tmp_path)
    # Integrity lost: control checkout actually charges 1700, displayed 1900.
    exp.variants[0].checkout_price_cents = 1700
    PricingExperimentStore(store.state_dir).upsert(exp)
    notes = orch._review_cro_experiments()
    assert "stopped" in notes[0] and "1700" not in notes[0] or "$17.00" in notes[0]
    saved = store.load_ventures()[0]
    assert saved.price_cents == 1700
    assert saved.metadata["checkout_price_cents"] == 1700
    assert saved.metadata["checkout_price_verified"] is False
    page = (store.docs_dir / "products" / "kit" / "index.html").read_text()
    assert "$17.00" in page
    assert PricingExperimentStore(store.state_dir).for_venture(
        "ven_cro6")[0].status == "stopped"


def test_publish_checkout_mismatch_parks_not_crashes(tmp_path):
    from tests.test_vnext_batch5_review_fixes import _approved_micro, _orch as orch5
    orch, store = orch5(tmp_path)
    venture = _approved_micro(orch, store, billing="one_time")
    venture.status = VentureStatus.QA_REVIEW
    store.upsert_venture(venture)
    orch._approval_gap = lambda v: ""
    orch._spec_gate_gap = lambda v: ""
    plugin = orch.registry.get(VentureType.MICRO_SAAS)

    class Boom:
        def publish_blockers(self, v): return []
        def publish(self, v):
            raise CheckoutPriceMismatchError("checkout 1700c != displayed 1900c")
    result = orch._publish_or_request_secrets(Boom(), venture)
    assert "parked" in result
    assert store.load_ventures()[0].metadata["publish_blocked_paused"] is True

    class Boom2:
        def publish_blockers(self, v): return []
        def publish(self, v):
            raise ValueError("displayed price 1900c != checkout price 1700c")
    venture2 = store.load_ventures()[0]
    venture2.metadata.pop("publish_blocked_paused", None)
    result = orch._publish_or_request_secrets(Boom2(), venture2)
    assert "parked" in result


# 4. Polar/Stripe resume/existing/PUBLISHED live price verification

def _live_venture(tmp_path, vid, vtype=VentureType.DIGITAL_PRODUCT):
    art = tmp_path / vid; art.mkdir(parents=True)
    bundle = art / "bundle.zip"
    with zipfile.ZipFile(bundle, "w") as zf:
        zf.writestr("README.md", "kit")
    v = VentureRecord(venture_id=vid, title="Kit", venture_type=vtype,
                      price_cents=1900, artifact_dir=str(art),
                      bundle_path=str(bundle), metadata={})
    # Prior verified stamp at displayed price must NOT be trusted on resume.
    stamp_checkout_offer(v.metadata, provider="polar", product_id="prod_1",
                         checkout_url="https://buy.example/x", price_cents=1900,
                         verified=True, source="live_response")
    return v


def test_polar_published_and_resume_price_mismatch_blocks(tmp_path):
    for state in (PublishState.PUBLISHED, PublishState.PRODUCT_CREATED):
        v = _live_venture(tmp_path, f"ven_polar_{state.value}")
        store = PublishStateStore(v.artifact_dir, v.venture_id, "polar")
        cp = store.load(dry_run=False); cp.attempts = 1
        store.transition(cp, state, product_id="prod_1", file_id="f",
                         benefit_id="b", benefit_attached=True,
                         checkout_url="https://buy.polar.sh/x")
        def handler(request):
            if request.method == "GET":
                return httpx.Response(200, json={
                    "id": "prod_1", "prices": [{"price_amount": 1700}]})
            return httpx.Response(404)
        pub = PolarPublisher(access_token="tok", dry_run=False,
                             transport=httpx.MockTransport(handler))
        with pytest.raises(CheckoutPriceMismatchError):
            pub.create_product(v, sales_copy="kit")


def test_polar_published_match_stamps_live_lookup(tmp_path):
    v = _live_venture(tmp_path, "ven_polar_ok")
    store = PublishStateStore(v.artifact_dir, v.venture_id, "polar")
    cp = store.load(dry_run=False)
    store.transition(cp, PublishState.PUBLISHED, product_id="prod_1",
                     checkout_url="https://buy.polar.sh/x")
    pub = PolarPublisher(access_token="tok", dry_run=False,
                         transport=httpx.MockTransport(lambda r: httpx.Response(
                             200, json={"id": "prod_1",
                                        "prices": [{"price_amount": 1900}]})))
    assert pub.create_product(v, sales_copy="kit")[0] == "prod_1"
    assert v.metadata["checkout_price_verified"] is True
    assert v.metadata["checkout_price_source"] == "live_lookup"


def test_stripe_published_and_resume_unit_amount_mismatch_blocks(tmp_path):
    for state in (PublishState.PUBLISHED, PublishState.PRODUCT_CREATED):
        v = _live_venture(tmp_path, f"ven_stripe_{state.value}")
        store = PublishStateStore(v.artifact_dir, v.venture_id, "stripe")
        cp = store.load(dry_run=False); cp.attempts = 1
        store.transition(cp, state, product_id="prod_s", price_id="price_1",
                         checkout_url="https://buy.stripe.com/x")
        def handler(request):
            if request.method == "GET":
                return httpx.Response(200, json={"id": "price_1",
                                                 "unit_amount": 1700,
                                                 "recurring": None})
            return httpx.Response(404)
        pub = StripePublisher(secret_key="sk", dry_run=False,
                              transport=httpx.MockTransport(handler))
        with pytest.raises(CheckoutPriceMismatchError):
            pub.create_product(v, sales_copy="kit")


def test_stripe_published_match_stamps_live_lookup(tmp_path):
    v = _live_venture(tmp_path, "ven_stripe_ok")
    store = PublishStateStore(v.artifact_dir, v.venture_id, "stripe")
    cp = store.load(dry_run=False)
    store.transition(cp, PublishState.PUBLISHED, product_id="prod_s",
                     price_id="price_1", checkout_url="https://buy.stripe.com/x")
    pub = StripePublisher(secret_key="sk", dry_run=False,
                          transport=httpx.MockTransport(lambda r: httpx.Response(
                              200, json={"id": "price_1", "unit_amount": 1900,
                                         "recurring": None})))
    assert pub.create_product(v, sales_copy="kit")[0] == "prod_s"
    assert v.metadata["checkout_price_source"] == "live_lookup"


# 5. Channel merge + refund netting

def test_channel_merge_duplicate_keys_and_refund_netting():
    entries = build_channel_strategy(
        venture_id="ven_x", title="Kit", thesis="Offline kit.",
        landing_url="https://example.com/products/kit/",
        checkout_url="https://buy.example/kit",
        distribution_channel="reddit",
        promo_summary={"reddit": {"status": "published",
                                  "url": "https://reddit.example/post/1"}},
        muse_channel_signals=[{"channel": "reddit", "why_relevant": "signal"}])
    reddit = [e for e in entries if e.attribution_key == "reddit"]
    assert len(reddit) == 1
    assert reddit[0].status == "published"
    assert reddit[0].published_url == "https://reddit.example/post/1"
    assert "utm_campaign=ven_x" in reddit[0].landing_url
    assert marketing_status_for(entries) == "published_unverified_conversion"
    events = [
        FunnelEvent(event_id="p1", venture_id="ven_x", stage=FunnelStage.PURCHASE,
                    channel="reddit", visitor_hash="a", amount_cents=1900),
        FunnelEvent(event_id="r1", venture_id="ven_x", stage=FunnelStage.REFUND,
                    channel="reddit", visitor_hash="a", amount_cents=1900),
    ]
    channel_performance(entries, events, venture_id="ven_x")
    assert reddit[0].revenue_cents == 0 and reddit[0].refunded_cents == 1900
    assert reddit[0].performance_status == "measured_no_conversion"  # fully refunded
    # Partial refund nets and still converts.
    events[1] = events[1].model_copy(update={"amount_cents": 400})
    channel_performance(entries, events, venture_id="ven_x")
    assert reddit[0].revenue_cents == 1500
    assert reddit[0].performance_status == "verified_converting"


# 6. Buyer Radar hard refusal vs competitor refusal

def test_buyer_radar_hard_refusal_disqualifies_despite_search():
    signals = [
        MarketSignalItem(
            source="reddit", title="Looking for invoice generator alternative",
            url="https://reddit.example/hard",
            summary="Agency owner looking for a replacement invoice generator, "
                    "alternative to spreadsheet, but no budget and will not pay "
                    "for a subscription, free only."),
        MarketSignalItem(
            source="reddit", title="Switching invoice generator, not paying Acme",
            url="https://reddit.example/competitor",
            summary="Agency owner not paying Acme anymore, looking for an "
                    "alternative invoice generator replacement, budget approved "
                    "$20/month, recommend a paid tool?"),
    ]
    matches = find_buyer_matches(
        signals=signals, title="Freelance Invoice Generator",
        thesis="Offline invoice generator for freelancers.",
        landing_url="https://example.com/products/invoice/",
        keywords=["invoice", "generator"])
    assert [m.url for m in matches] == ["https://reddit.example/competitor"]
    assert extract_commercial_signals(
        "looking for alternative, will not pay for a subscription"
    )["purchase_refusal"] is True
    comp = extract_commercial_signals("not paying Acme anymore, budget approved")
    assert comp["purchase_refusal"] is False and comp["competitor_refusal"] is True


def test_apply_variant_refreshes_micro_sales_copy(tmp_path):
    orch, store = _orch(tmp_path)
    venture = _venture(store, tmp_path)
    venture.venture_type = VentureType.MICRO_SAAS
    venture.metadata.update({
        "billing_interval": "one_time",
        "offer_disclosure": "Source-code starter kit. Billing: $19.00 one-time.",
        "sales_copy": "Source-code starter kit. Billing: $19.00 one-time.\n\nGreat kit.",
        "tagline": "Live hosted app"})
    store.upsert_venture(venture)
    exp = _live_experiment(venture_id="ven_cro6", status="stopped")
    note = orch._apply_cro_variant(venture, exp.variants[0], exp)
    saved = store.load_ventures()[0]
    assert saved.metadata["sales_copy"].count("Billing:") == 1
    assert "Great kit." in saved.metadata["sales_copy"]


def test_buyer_price_cap_and_channel_promo_guards():
    cap = extract_commercial_signals(
        "Looking for alternative, won't pay more than $20/month, budget set")
    assert cap["purchase_refusal"] is False
    entries = build_channel_strategy(
        venture_id="ven_x", title="Kit", thesis="t",
        landing_url="https://example.com/kit/", checkout_url="https://buy.example/k",
        promo_summary={"errors": {}, "promo_short": {"url": "https://x.example"},
                       "bluesky": {"status": "published", "uri": "at://did/post/1"}})
    channels = {e.channel for e in entries}
    assert "errors" not in channels and "promo_short" not in channels
    assert "utm_campaign=ven_x" in entries[0].landing_url
