"""Tests for StateStore playbook persistence and PlaybookManager."""

from __future__ import annotations

from pathlib import Path

from avc.models import CompanyPlaybook, VentureRecord, VentureStatus, VentureType
from avc.playbook import PlaybookManager
from avc.state import StateStore


def _make_venture(
    vid: str,
    title: str,
    status: VentureStatus = VentureStatus.PROPOSED,
    *,
    qa_score: int | None = None,
    qa_feedback: str = "",
    revenue_cents: int = 0,
    price_cents: int = 1200,
) -> VentureRecord:
    return VentureRecord(
        venture_id=vid,
        title=title,
        venture_type=VentureType.DIGITAL_PRODUCT,
        status=status,
        qa_score=qa_score,
        qa_feedback=qa_feedback,
        revenue_cents=revenue_cents,
        price_cents=price_cents,
    )


def test_state_store_playbook_and_dashboard_export(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "state", tmp_path / "docs")
    assert store.playbook_path == tmp_path / "state" / "playbook.json"
    assert store.load_playbook().lessons == []

    pb = CompanyPlaybook(saturated_niches=["freelance pricing"], winning_patterns=["Offline HTML"])
    store.save_playbook(pb)
    loaded = store.load_playbook()
    assert loaded.saturated_niches == ["freelance pricing"]
    assert loaded.winning_patterns == ["Offline HTML"]

    dash_path = store.export_dashboard(dry_run=True, treasury_summary={"available_cents": 1000})
    raw = dash_path.read_text(encoding="utf-8")
    assert "freelance pricing" in raw
    assert "Offline HTML" in raw


def test_playbook_bootstrap_and_saturation_detection(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "state", tmp_path / "docs")
    mgr = PlaybookManager(store)

    ventures = [
        _make_venture("v1", "Freelance Pricing Calculator Pro", VentureStatus.PUBLISHED, qa_score=90, revenue_cents=2400),
        _make_venture("v2", "Freelance Pricing Audit Pack", VentureStatus.QA_REJECTED, qa_feedback="Missing export"),
        _make_venture("v3", "Crypto Arbitrage Bot", VentureStatus.KILLED, qa_feedback="Violates policy"),
    ]

    pb = mgr.bootstrap_from_ventures(ventures)
    assert "freelance pricing" in pb.saturated_niches
    assert len(pb.lessons) == 4
    categories = {les.category for les in pb.lessons}
    assert categories == {"launch", "pricing", "qa_rejection", "kill"}

    # Re-bootstrapping should not duplicate existing lessons
    pb_again = mgr.bootstrap_from_ventures(ventures)
    assert len(pb_again.lessons) == 4


def test_playbook_recording_caps_and_prompt_formatting(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "state", tmp_path / "docs")
    mgr = PlaybookManager(store)

    assert "No prior company playbook" in mgr.format_for_prompt()

    for i in range(45):
        v = _make_venture(f"v_{i}", f"Venture {i}")
        if i % 4 == 0:
            mgr.record_qa_rejection(v, f"Rejection pattern {i % 20}")
        elif i % 4 == 1:
            mgr.record_publish_success(v, qa_score=85)
        elif i % 4 == 2:
            mgr.record_kill(v, f"Kill rationale {i}")
        else:
            mgr.record_revenue_win(v, amount_cents=1500)

    pb = mgr.load()
    assert len(pb.lessons) == 40
    assert len(pb.rejected_patterns) <= 15
    assert len(pb.winning_patterns) <= 15

    prompt_text = mgr.format_for_prompt(max_lessons=5)
    assert "Rejected Patterns:" in prompt_text
    assert "Winning Patterns:" in prompt_text
    assert "Recent Lessons:" in prompt_text
    # Ensure max_lessons=5 is respected
    recent_section = prompt_text.split("Recent Lessons:\n", 1)[1]
    assert len(recent_section.splitlines()) == 5
