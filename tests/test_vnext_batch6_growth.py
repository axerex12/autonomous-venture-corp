"""Batch 6 (§12, §15 scenarios 11-12): CRO/checkout integrity, Buyer Radar
commercial signals, channel strategy/attribution. Mock/fixture only."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from avc.agents import CROExperimentProposal
from avc.boardroom import BoardroomOrchestrator
from avc.checkout_integrity import (
    CheckoutPriceMismatchError,
    checkout_offer_gaps,
    stamp_checkout_offer,
)
from avc.config import Settings
from avc.contracts import FunnelEvent, FunnelStage
from avc.funnel import deploy_product_landing_page
from avc.intelligence.experiments import (
    FunnelEventStore,
    PricingExperiment,
    PricingExperimentStore,
    PricingVariant,
    aggregate_variant_funnel_events,
    allocate_variant,
    evaluate_pricing_experiment,
    experiment_checkout_gaps,
    stop_experiment,
)
from avc.llm import MockLLMClient
from avc.marketing import (
    build_channel_strategy,
    build_launch_kit,
    channel_performance,
    extract_commercial_signals,
    find_buyer_matches,
    record_channel_publication,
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
from avc.ventures import PolarPublisher
from avc.agents import GrowthKit, ProductSpec


def _orch(tmp_path: Path, **settings_kw):
    settings = Settings(root_dir=tmp_path, dry_run=True,
                        github_repo_slug="owner/repo", **settings_kw)
    store = StateStore(tmp_path / "state", tmp_path / "docs")
    store.ensure_dirs()
    treasury = TreasuryManager(store, settings.allowed_vendors)
    tg = TelegramController(bot_token="", chat_id="", state_store=store,
                            treasury=treasury, dry_run=True)
    orch = BoardroomOrchestrator(settings=settings, state_store=store,
                                 llm=MockLLMClient(), treasury=treasury,
                                 telegram=tg)
    return orch, store


def _venture(store: StateStore, tmp_path: Path, **kw) -> VentureRecord:
    art = tmp_path / "state" / "artifacts" / kw.get("venture_id", "ven_cro6")
    art.mkdir(parents=True, exist_ok=True)
    (art / "index.html").write_text("<html><body>Demo</body></html>", encoding="utf-8")
    venture = VentureRecord(
        venture_id=kw.pop("venture_id", "ven_cro6"), slug="kit",
        title="Kit", thesis="Offline kit for freelancers.",
        venture_type=VentureType.DIGITAL_PRODUCT,
        status=VentureStatus.PUBLISHED, phase=VenturePhase.POST_LAUNCH,
        price_cents=1900, published_url="https://buy.example/kit1900",
        demo_url="https://owner.github.io/repo/products/kit/",
        artifact_dir=str(art), dry_run=False,
        metadata={"seo_title": "Old Headline",
                  "traction": {"visits_30d": 250, "checkout_clicks_30d": 3}},
        **kw)
    store.upsert_venture(venture)
    return venture


def _propose(orch, price: int, headline: str = "New Headline"):
    seen = {}

    def fake(**kw):
        seen.update(kw)
        return CROExperimentProposal(
            new_headline=headline, new_sales_copy="Better copy.",
            new_price_cents=price, rationale="test")
    orch.growth.propose_cro_experiment = fake
    return seen


# --- §15 scenario 11: displayed price cannot change without checkout ---

def test_scenario11_cro_price_change_blocked_live_untouched(tmp_path):
    orch, store = _orch(tmp_path)
    _venture(store, tmp_path)
    seen = _propose(orch, 2900)
    out = orch._execute_decision(
        BoardroomDecision(action="run_growth_experiment",
                          target_venture_id="ven_cro6", rationale="low conv"),
        SprintMeeting(sprint_id="s1"))
    assert "blocked" in out and "NOT applied" in out
    saved = store.load_ventures()[0]
    assert saved.price_cents == 1900
    assert saved.metadata["seo_title"] == "Old Headline"
    assert saved.published_url == "https://buy.example/kit1900"
    assert not (store.docs_dir / "products" / "kit" / "index.html").exists()
    exps = PricingExperimentStore(store.state_dir).for_venture("ven_cro6")
    assert len(exps) == 1 and exps[0].status == "blocked"
    assert [v.price_cents for v in exps[0].variants] == [1900, 2900]
    assert exps[0].blocked_reasons
    # Traction mismatch fixed: CRO read visits where traction writes them.
    assert seen["visits"] == 250 and seen["checkout_clicks"] == 3
    # Owner request filed exactly once (dedupe on repeat).
    orch._execute_decision(
        BoardroomDecision(action="run_growth_experiment",
                          target_venture_id="ven_cro6", rationale="again"),
        SprintMeeting(sprint_id="s2"))
    reqs = [r for r in store.load_human_requests()
            if r.dedupe_key == "cro_checkout:ven_cro6:2900"]
    assert len(reqs) == 1


def test_cro_copy_only_at_current_price_applies(tmp_path):
    orch, store = _orch(tmp_path)
    venture = _venture(store, tmp_path)
    stamp_checkout_offer(venture.metadata, provider="polar", product_id="p1",
                         checkout_url=venture.published_url, price_cents=1900,
                         verified=True, source="live_response")
    store.upsert_venture(venture)
    _propose(orch, 1900)
    out = orch._execute_decision(
        BoardroomDecision(action="run_growth_experiment",
                          target_venture_id="ven_cro6", rationale="copy"),
        SprintMeeting(sprint_id="s1"))
    assert "copy update" in out and "$19.00" in out
    saved = store.load_ventures()[0]
    assert saved.price_cents == 1900
    assert saved.metadata["seo_title"] == "New Headline"
    page = (store.docs_dir / "products" / "kit" / "index.html").read_text()
    assert "$19.00" in page and "https://buy.example/kit1900" in page
    meta = json.loads((store.docs_dir / "products" / "kit" / "meta.json").read_text())
    assert meta["price_cents"] == meta["checkout_price_cents"] == 1900


def test_cro_unknown_visits_not_zero(tmp_path):
    orch, store = _orch(tmp_path)
    venture = _venture(store, tmp_path)
    venture.metadata.pop("traction")
    store.upsert_venture(venture)
    seen = _propose(orch, 1900)
    orch._execute_decision(
        BoardroomDecision(action="run_growth_experiment",
                          target_venture_id="ven_cro6", rationale="copy"),
        SprintMeeting(sprint_id="s1"))
    assert seen["visits"] is None  # unknown, never fabricated zero


def test_landing_deploy_refuses_displayed_checkout_mismatch(tmp_path):
    art = tmp_path / "art"; art.mkdir()
    (art / "index.html").write_text("<html>demo</html>", encoding="utf-8")
    with pytest.raises(ValueError, match="displayed price"):
        deploy_product_landing_page(
            docs_dir=tmp_path / "docs", venture_id="v1", title="Kit",
            tagline="t", sales_copy="s", seo_title="Kit", keywords=[],
            price_cents=2900, checkout_url="https://buy.example/kit1900",
            artifact_dir=art, slug="kit", checkout_price_cents=1900)


def test_publisher_refuses_repricing_existing_checkout(tmp_path):
    art = tmp_path / "art"; art.mkdir()
    (art / "bundle.zip").write_bytes(b"zip-bytes")
    venture = VentureRecord(
        venture_id="v1", title="Kit", venture_type=VentureType.DIGITAL_PRODUCT,
        price_cents=2900, artifact_dir=str(art), bundle_path=str(art / "bundle.zip"))
    stamp_checkout_offer(venture.metadata, provider="polar", product_id="p1",
                         checkout_url="https://buy.example/kit1900",
                         price_cents=1900, verified=True, source="live_response")
    pub = PolarPublisher(access_token="tok", dry_run=True)
    with pytest.raises(CheckoutPriceMismatchError):
        pub.create_product(venture, sales_copy="copy")
    # Same price republishes fine and stamps the dry-run audit honestly.
    venture.price_cents = 1900
    ext_id, url = pub.create_product(venture, sales_copy="copy")
    assert venture.metadata["checkout_price_cents"] == 1900
    assert venture.metadata["checkout_price_source"] == "dry_run_audit"
    gaps = checkout_offer_gaps(venture.metadata, displayed_price_cents=1900,
                               checkout_url=url)
    assert any("dry-run" in g for g in gaps)  # not live proof


def _live_experiment(**kw) -> PricingExperiment:
    base = dict(
        experiment_id="exp1", venture_id="v1", is_simulated=False,
        funnel_capture_verified=True, status="running",
        min_sample_per_variant=30,
        variants=[
            PricingVariant(variant_id="control", price_cents=1900, is_control=True,
                           checkout_url="https://buy.example/c",
                           checkout_price_cents=1900, checkout_price_verified=True),
            PricingVariant(variant_id="variant_2900", price_cents=2900,
                           checkout_url="https://buy.example/v",
                           checkout_price_cents=2900, checkout_price_verified=True),
        ])
    base.update(kw)
    return PricingExperiment(**base)


def test_experiment_checkout_gaps_and_allocation():
    exp = _live_experiment()
    assert experiment_checkout_gaps(exp) == []
    a = allocate_variant(exp, "visitor-hash-1")
    assert a is not None and allocate_variant(exp, "visitor-hash-1") is a
    seen = {allocate_variant(exp, f"visitor-{i}").variant_id for i in range(50)}
    assert seen == {"control", "variant_2900"}
    # Shared checkout at two displayed prices is a gap; blocked allocates nobody.
    exp.variants[1].checkout_url = exp.variants[0].checkout_url
    assert any("share one checkout" in g for g in experiment_checkout_gaps(exp))
    assert allocate_variant(exp, "visitor-hash-1") is None
    ev = evaluate_pricing_experiment(exp)
    assert ev.decision == "blocked_checkout_integrity" and ev.winner_variant_id is None


# --- §15 scenario 12: insufficient traffic is inconclusive ---

def test_scenario12_insufficient_traffic_inconclusive_no_winner():
    exp = _live_experiment()
    events = []
    for i in range(10):  # far below min sample, variant "winning" 50%
        events.append(FunnelEvent(
            event_id=f"c{i}", venture_id="v1", experiment_id="exp1",
            variant="control", stage=FunnelStage.PAGE_VIEW, visitor_hash=f"c{i}"))
        events.append(FunnelEvent(
            event_id=f"v{i}", venture_id="v1", experiment_id="exp1",
            variant="variant_2900", stage=FunnelStage.PAGE_VIEW, visitor_hash=f"v{i}"))
        if i < 5:
            events.append(FunnelEvent(
                event_id=f"vp{i}", venture_id="v1", experiment_id="exp1",
                variant="variant_2900", stage=FunnelStage.PURCHASE,
                visitor_hash=f"v{i}", amount_cents=2900))
    aggregate_variant_funnel_events(exp, events)
    ev = evaluate_pricing_experiment(exp)
    assert ev.decision == "insufficient_sample"
    assert ev.winner_variant_id is None
    assert "Inconclusive" in ev.reason and "live default unchanged" in ev.reason


def test_variant_events_contamination_and_transaction_mismatch():
    exp = _live_experiment()
    events = [
        FunnelEvent(event_id="1", venture_id="v1", experiment_id="exp1",
                    variant="control", stage=FunnelStage.PAGE_VIEW, visitor_hash="a"),
        FunnelEvent(event_id="2", venture_id="v1", experiment_id="exp1",
                    variant="variant_2900", stage=FunnelStage.PAGE_VIEW, visitor_hash="a"),
        FunnelEvent(event_id="3", venture_id="v1", experiment_id="exp1",
                    variant="control", stage=FunnelStage.PAGE_VIEW, visitor_hash="b"),
        FunnelEvent(event_id="4", venture_id="v1", experiment_id="exp1",
                    variant="control", stage=FunnelStage.PURCHASE,
                    visitor_hash="b", amount_cents=999),  # != checkout 1900
        FunnelEvent(event_id="5", venture_id="v1", experiment_id="exp1",
                    variant="control", stage=FunnelStage.PURCHASE,
                    visitor_hash="sim", amount_cents=1900, is_simulated=True),
        FunnelEvent(event_id="6", venture_id="v1", experiment_id=None,
                    variant=None, stage=FunnelStage.PAGE_VIEW, visitor_hash="z"),
    ]
    result = aggregate_variant_funnel_events(exp, events)
    control = exp.variants[0]
    assert result["contaminated_visitors"] == 1
    assert control.visitors == 1  # contaminated "a" excluded everywhere
    assert result["simulated_excluded"] == 1
    assert result["unattributed_events"] == 1
    assert result["transaction_price_mismatches"][0]["transaction_cents"] == 999


def test_running_experiment_concludes_only_with_winner_and_rolls_back(tmp_path):
    orch, store = _orch(tmp_path, cro_live_pricing_experiments_enabled=True,
                        cro_min_sample_per_variant=30)
    venture = _venture(store, tmp_path)
    stamp_checkout_offer(venture.metadata, provider="polar", product_id="p1",
                         checkout_url=venture.published_url, price_cents=1900,
                         verified=True, source="live_response")
    venture.metadata["cro_variant_checkout"] = {
        "checkout_url": "https://buy.example/kit2900", "product_id": "p2",
        "provider": "polar", "checkout_price_cents": 2900, "verified": True}
    venture.metadata["cro_funnel_capture"] = {"verified": True}
    store.upsert_venture(venture)
    _propose(orch, 2900)
    out = orch._execute_decision(
        BoardroomDecision(action="run_growth_experiment",
                          target_venture_id="ven_cro6", rationale="test"),
        SprintMeeting(sprint_id="s1"))
    assert "Started CRO pricing experiment" in out
    saved = store.load_ventures()[0]
    assert saved.price_cents == 1900  # live default unchanged while running

    # Insufficient traffic: review is inconclusive, default unchanged.
    notes = orch._review_cro_experiments()
    assert "insufficient_sample" in notes[0]
    assert store.load_ventures()[0].price_cents == 1900

    # Enough variant funnel events with a clear winner -> conclude + apply.
    _exp_id = PricingExperimentStore(store.state_dir).for_venture("ven_cro6")[0].experiment_id
    assert _exp_id.startswith("cro_ven_cro6_2900_")
    events = []
    for i in range(200):
        events.append(FunnelEvent(
            event_id=f"cv{i}", venture_id="ven_cro6",
            experiment_id=_exp_id, variant="control",
            stage=FunnelStage.PAGE_VIEW, visitor_hash=f"c{i}"))
        events.append(FunnelEvent(
            event_id=f"vv{i}", venture_id="ven_cro6",
            experiment_id=_exp_id, variant="variant_2900",
            stage=FunnelStage.PAGE_VIEW, visitor_hash=f"v{i}"))
        if i < 6:
            events.append(FunnelEvent(
                event_id=f"cp{i}", venture_id="ven_cro6",
                experiment_id=_exp_id, variant="control",
                stage=FunnelStage.PURCHASE, visitor_hash=f"c{i}", amount_cents=1900))
        if i < 24:
            events.append(FunnelEvent(
                event_id=f"vp{i}", venture_id="ven_cro6",
                experiment_id=_exp_id, variant="variant_2900",
                stage=FunnelStage.PURCHASE, visitor_hash=f"v{i}", amount_cents=2900))
    FunnelEventStore(store.state_dir).append(events)
    notes = orch._review_cro_experiments()
    assert "concluded" in notes[0]
    saved = store.load_ventures()[0]
    assert saved.price_cents == 2900
    assert saved.published_url == "https://buy.example/kit2900"
    assert saved.metadata["checkout_price_cents"] == 2900
    page = (store.docs_dir / "products" / "kit" / "index.html").read_text()
    assert "$29.00" in page and "kit2900" in page


def test_stop_experiment_rolls_back_and_never_wins(tmp_path):
    orch, store = _orch(tmp_path, cro_live_pricing_experiments_enabled=True)
    venture = _venture(store, tmp_path)
    stamp_checkout_offer(venture.metadata, provider="polar", product_id="p1",
                         checkout_url=venture.published_url, price_cents=1900,
                         verified=True, source="live_response")
    venture.metadata["cro_variant_checkout"] = {
        "checkout_url": "https://buy.example/kit2900", "product_id": "p2",
        "provider": "polar", "checkout_price_cents": 2900, "verified": True}
    venture.metadata["cro_funnel_capture"] = {"verified": True}
    store.upsert_venture(venture)
    _propose(orch, 2900)
    orch._execute_decision(
        BoardroomDecision(action="run_growth_experiment",
                          target_venture_id="ven_cro6", rationale="test"),
        SprintMeeting(sprint_id="s1"))
    out = orch._stop_cro_experiment("ven_cro6", "owner stop")
    assert "rolled back to control $19.00" in out
    saved = store.load_ventures()[0]
    assert saved.price_cents == 1900
    assert saved.published_url == "https://buy.example/kit1900"
    exp = PricingExperimentStore(store.state_dir).for_venture("ven_cro6")[0]
    assert exp.status == "stopped"
    assert evaluate_pricing_experiment(exp).decision == "stopped"


# --- Buyer Radar commercial signals ---

def test_buyer_radar_commercial_signals_and_price_terms():
    signals = [
        MarketSignalItem(
            source="reddit", title="Agency owner looking for invoice pricing alternative",
            url="https://reddit.example/1", author="ops_lead",
            summary="We pay $49/month for invoicing, too expensive. Currently using "
                    "a spreadsheet workaround. Budget approved, recommend a paid "
                    "replacement for our freelance invoice workflow?",
            buyer_segment="agency owners", existing_solution="spreadsheet"),
        MarketSignalItem(
            source="hn", title="Invoice generator pricing discussion",
            url="https://hn.example/2",
            summary="Opinions about invoice generator pricing in general."),
        MarketSignalItem(
            source="reddit", title="Freelance invoice generator, will not pay",
            url="https://reddit.example/3",
            summary="No budget, will not pay for invoice pricing tools, free only."),
    ]
    matches = find_buyer_matches(
        signals=signals, title="Freelance Invoice Generator",
        thesis="Offline invoice generator for freelancers; pricing without subscriptions.",
        landing_url="https://example.com/products/invoice/",
        keywords=["invoice", "freelance", "pricing"])
    assert [m.url for m in matches] == ["https://reddit.example/1"]
    match = matches[0]
    assert match.qualified is True
    assert {"buyer_role", "active_search", "replacement", "current_workaround",
            "budget_or_spending", "explicit_purchase_request"} <= set(match.commercial_signals)
    assert "pricing" in match.matched_keywords  # price terms retained
    assert match.confidence > 0.5 and match.confidence_reasons
    assert match.source_traceability["author"] == "ops_lead"
    assert match.source_traceability["existing_solution"] == "spreadsheet"
    assert match.requires_human_approval is True and match.auto_contact is False
    assert match.outreach_status == "human_approval_required"


def test_buyer_radar_refusal_is_not_intent():
    result = extract_commercial_signals(
        "No budget and I will not pay; pricing is expensive, free only.")
    assert result["purchase_refusal"] is True
    assert "budget_or_spending" not in result["signals"]


# --- Channel strategy ---

def test_channel_strategy_generated_is_not_published_or_proof(tmp_path):
    kit_path = build_launch_kit(
        tmp_path, title="InvoiceFlow", thesis="Offline invoices for freelancers.",
        checkout_url="https://buy.example/invoice",
        landing_url="https://example.com/products/invoiceflow/",
        growth_kit=GrowthKit(seo_title="Offline Invoices", sales_copy="s",
                             social_posts=[], keywords=["invoicing"]),
        spec=ProductSpec(product_name="InvoiceFlow", tagline="t",
                         target_audience="freelancers", price_cents=1500,
                         buyer="freelance bookkeepers",
                         distribution_channel="freelancer forums"),
        venture_id="ven_inv")
    payload = json.loads(kit_path.read_text())
    assert payload["status"] == "generated_not_published"
    strategy = payload["channel_strategy"]
    assert strategy[0]["channel"] == "freelancer forums"
    assert strategy[0]["status"] == "planned"
    assert "utm_source=freelancer-forums" in strategy[0]["landing_url"]
    generated = [e for e in strategy if e["status"] == "generated"]
    assert generated and all(e["performance_status"] == "unverified" for e in strategy)
    assert all(e["purchases"] is None for e in strategy)  # unknown, not zero proof


def test_channel_publication_and_attribution_chain():
    entries = build_channel_strategy(
        venture_id="v1", title="Kit", thesis="Offline kit.",
        landing_url="https://example.com/products/kit/",
        checkout_url="https://buy.example/kit",
        distribution_channel="freelancer forums",
        muse_channel_signals=[{"channel": "bookkeeping subreddit",
                               "why_relevant": "Muse research signal",
                               "evidence_refs": ["ev-1"]}])
    muse = next(e for e in entries if e.origin == "muse_research_signal")
    assert muse.status == "planned" and muse.performance_status == "unverified"
    with pytest.raises(ValueError):
        record_channel_publication(entries, channel="product_hunt",
                                   published_url="https://example.com/dry-run/post")
    record_channel_publication(entries, channel="product_hunt",
                               published_url="https://producthunt.example/posts/kit")
    events = [
        FunnelEvent(event_id="q1", venture_id="v1", stage=FunnelStage.QUALIFIED_VISIT,
                    channel="product-hunt", visitor_hash="a"),
        FunnelEvent(event_id="l1", venture_id="v1", stage=FunnelStage.SIGNUP_OR_LEAD,
                    channel="product-hunt", visitor_hash="a"),
        FunnelEvent(event_id="c1", venture_id="v1", stage=FunnelStage.CHECKOUT_STARTED,
                    channel="product-hunt", visitor_hash="a"),
        FunnelEvent(event_id="p1", venture_id="v1", stage=FunnelStage.PURCHASE,
                    channel="product-hunt", visitor_hash="a", amount_cents=1900),
        FunnelEvent(event_id="sim", venture_id="v1", stage=FunnelStage.PURCHASE,
                    channel="freelancer-forums", visitor_hash="s",
                    amount_cents=1900, is_simulated=True),
    ]
    channel_performance(entries, events, venture_id="v1")
    ph = next(e for e in entries if e.channel == "product_hunt")
    assert ph.status == "published"
    assert (ph.qualified_visits, ph.leads, ph.checkout_starts,
            ph.purchases, ph.revenue_cents) == (1, 1, 1, 1, 1900)
    assert ph.performance_status == "verified_converting"
    forums = next(e for e in entries if e.channel == "freelancer forums")
    assert forums.performance_status == "unverified"  # simulated never verifies
    assert forums.purchases is None
