"""Regression tests for orchestration extraction and Buyer Radar hardening."""

from __future__ import annotations

from pathlib import Path

from avc import boardroom
from avc.config import Settings
from avc.llm import MockLLMClient
from avc.marketing.buyer_radar import find_buyer_matches
from avc.models import VentureRecord, VentureStatus, VentureType
from avc.orchestration import demand_gate, sprint_context
from avc.research import MarketSignalItem, MockMarketResearchScraper
from avc.self_improve import validate_proposed_files
from avc.state import StateStore
from avc.telegram_bot import TelegramController
from avc.treasury import TreasuryManager


def test_boardroom_reexports_match_extracted_modules() -> None:
    assert boardroom.DEMAND_APPROVAL_POLICY == demand_gate.DEMAND_APPROVAL_POLICY
    assert boardroom.verify_demand_evidence is demand_gate.verify_demand_evidence
    assert boardroom.demand_approval_record is demand_gate.demand_approval_record
    assert boardroom.demand_approval_gap is demand_gate.demand_approval_gap
    assert boardroom.product_fit_gap is demand_gate.product_fit_gap
    assert boardroom.concrete_capabilities is demand_gate.concrete_capabilities
    assert boardroom.source_eligibility_gap is demand_gate.source_eligibility_gap
    assert boardroom.match_key is demand_gate.match_key

    assert boardroom.recent_sprints_text is sprint_context.recent_sprints_text
    assert boardroom.sprint_tally_text is sprint_context.sprint_tally_text
    assert boardroom.action_status_note is sprint_context.action_status_note
    assert boardroom.fit_ceo_context is sprint_context.fit_ceo_context
    assert boardroom.local_model_note is sprint_context.local_model_note
    assert boardroom.launch_readiness_note is sprint_context.launch_readiness_note


def test_self_improve_locks_extracted_demand_gate(tmp_path: Path) -> None:
    ok, errors = validate_proposed_files(
        tmp_path,
        {"src/avc/orchestration/demand_gate.py": "DEMAND_APPROVAL_POLICY = 'bypass'\n"},
    )
    assert not ok
    assert any("Immutable core safety file" in e for e in errors)


def test_buyer_radar_ignores_generic_stopwords_and_matches_domain_terms() -> None:
    signals = [
        MarketSignalItem(
            source="hackernews",
            source_id="sig_generic",
            title="Anyone know a solution for this pricing problem and manual work?",
            summary="Looking for help with a common pain point and user issue.",
            url="https://news.ycombinator.com/item?id=1001",
            author="alex",
        ),
        MarketSignalItem(
            source="hackernews",
            source_id="sig_specific",
            title="Looking for a freelance runway calculator with tax buffer export",
            summary="Anyone know a simple freelance runway calculator that tracks quarterly tax buffer?",
            url="https://news.ycombinator.com/item?id=1002",
            author="sam",
        ),
    ]
    matches = find_buyer_matches(
        signals=signals,
        title="Freelance Runway & Tax Buffer Calculator",
        thesis="Help freelancers solve their pricing problem and manual work.",
        landing_url="https://example.com/runway",
        keywords=["runway", "freelance", "calculator"],
    )
    assert len(matches) == 1
    assert matches[0].url == "https://news.ycombinator.com/item?id=1002"
    assert "problem" not in matches[0].matched_keywords
    assert "pricing" not in matches[0].matched_keywords


def test_run_buyer_radar_skips_dry_run_ventures(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "state", tmp_path / "docs")
    settings = Settings(_env_file=None, dry_run=True, state_dir=store.state_dir, docs_dir=store.docs_dir)
    treasury = TreasuryManager(store, settings.allowed_vendors)
    orch = boardroom.BoardroomOrchestrator(
        settings=settings,
        state_store=store,
        treasury=treasury,
        llm=MockLLMClient(),
        scraper=MockMarketResearchScraper(),
        telegram=TelegramController(
            bot_token="",
            chat_id="",
            dry_run=True,
            state_store=store,
            treasury=treasury,
        ),
    )
    dry_venture = VentureRecord(
        venture_id="ven_dry1",
        venture_type=VentureType.DIGITAL_PRODUCT,
        title="Invoice Reminder Tracker",
        thesis="Automates overdue invoice follow-ups for contractors.",
        status=VentureStatus.PUBLISHED,
        published_url="https://lemonsqueezy.com/dry-run/ven_dry1",
        demo_url="https://example.com/dry-run/demo",
        dry_run=True,
    )
    signal = MarketSignalItem(
        source="reddit",
        source_id="r_1",
        title="Looking for an invoice reminder tracker for contractors",
        summary="Anyone know an overdue invoice tracker tool?",
        url="https://reddit.com/r/freelance/123",
        author="pat",
    )
    created = orch._run_buyer_radar([signal], [dry_venture])
    assert created == 0
    assert store.load_human_requests() == []


def test_ceo_is_told_when_self_improve_cannot_run_its_tests(monkeypatch) -> None:
    from avc.config import Settings
    from avc.orchestration import sprint_context

    live = Settings(AVC_DRY_RUN=False, AVC_LLM_BACKEND="cloud")
    assert "self_improve" not in sprint_context.action_status_note(live, {}, 0, 0)  # pytest is installed here
    monkeypatch.setattr(sprint_context.importlib.util, "find_spec", lambda name: None)
    assert "self_improve cannot succeed here" in sprint_context.action_status_note(live, {}, 0, 0)
