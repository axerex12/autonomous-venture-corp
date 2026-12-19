"""Probe landing-page stage: probing opportunities get an evidence-grounded waitlist page."""

from __future__ import annotations

from pathlib import Path

from avc.boardroom import BoardroomOrchestrator
from avc.config import Settings
from avc.llm import MockLLMClient
from avc.models import HumanRequestStatus, OpportunityRecord, VentureType
from avc.probe_page import PROBE_PAGE_REQUEST, ensure_probe_pages, probe_slug, valid_capture_endpoint
from avc.state import StateStore
from avc.telegram_bot import TelegramController
from avc.treasury import TreasuryManager

ENDPOINT = "https://formspree.io/f/test123"
QUOTE = "I spend hours every week matching invoices to bank lines by hand."


def _opp(status: str = "probing", **evidence) -> OpportunityRecord:
    base = {
        "verified": {"pain_quotes": [{
            "source_id": "hn-1", "sentence_id": "hn-1#s1", "quote": QUOTE,
            "author": "user-1", "url": "https://news.ycombinator.com/item?id=1",
            "synthetic": False,
        }], "competitors": []},
        "product_fit": {"verdicts": [{"source_id": "hn-1", "verdict": "directly_solves"}]},
        "probe": {"eligible": True, "waitlist_target": 5},
    }
    base.update(evidence)
    return OpportunityRecord(
        opportunity_id="opp_abcd1234", title="Invoice Bank-Line Matcher",
        venture_type=VentureType.DIGITAL_PRODUCT, thesis="A matcher for invoices.",
        status=status, evidence=base,
    )


def _ensure(opps, tmp_path, **kw):
    kw.setdefault("enabled", True)
    kw.setdefault("docs_dir", tmp_path / "docs")
    kw.setdefault("email_capture_endpoint", ENDPOINT)
    kw.setdefault("github_repo_slug", "axerex12/autonomous-venture-corp")
    return ensure_probe_pages(opps, **kw)


def test_generates_evidence_grounded_waitlist_page(tmp_path: Path) -> None:
    opp = _opp()
    changes = _ensure([opp], tmp_path)
    assert len(changes) == 1
    record = opp.evidence["probe_page"]
    page = tmp_path / "docs" / "probes" / record["slug"] / "index.html"
    assert page.is_file()
    assert record["path"] == f"docs/probes/{record['slug']}/index.html"
    assert record["url"] == (
        f"https://axerex12.github.io/autonomous-venture-corp/probes/{record['slug']}/")
    assert record["created_at"] and record["waitlist_target"] == 5
    assert record["waitlist_signups"] is None and record["signups_source"] == "manual"

    html_text = page.read_text(encoding="utf-8")
    # grounded in the opportunity's own evidence: title + verbatim attributed quote
    assert "Invoice Bank-Line Matcher" in html_text
    assert QUOTE in html_text and "user-1" in html_text
    assert "https://news.ycombinator.com/item?id=1" in html_text
    # waitlist capture reuses the existing email-capture endpoint mechanism
    assert f'<form action="{ENDPOINT}" method="post"' in html_text
    assert 'name="opportunity_id" value="opp_abcd1234"' in html_text
    # honest probe copy: nothing invented, nothing for sale
    assert "Nothing is built yet and nothing is for" in html_text
    for invented in ("$", "checkout", "Buy now", "testimonial", "guarantee"):
        assert invented not in html_text
    # sitemap picks the probe page up
    assert f"/probes/{record['slug']}/" in (tmp_path / "docs" / "sitemap.xml").read_text()


def test_idempotent_never_overwrites_and_preserves_manual_signups(tmp_path: Path) -> None:
    opp = _opp()
    _ensure([opp], tmp_path)
    page = tmp_path / "docs" / "probes" / opp.evidence["probe_page"]["slug"] / "index.html"
    page.write_text("OWNER EDITED", encoding="utf-8")
    created_at = opp.evidence["probe_page"]["created_at"]
    opp.evidence["probe_page"]["waitlist_signups"] = 3

    assert _ensure([opp], tmp_path) == []
    assert page.read_text(encoding="utf-8") == "OWNER EDITED"
    assert opp.evidence["probe_page"]["created_at"] == created_at
    assert opp.evidence["probe_page"]["waitlist_signups"] == 3


def test_waitlist_target_reached_flagged_from_manual_count(tmp_path: Path) -> None:
    opp = _opp()
    _ensure([opp], tmp_path)
    opp.evidence["probe_page"]["waitlist_signups"] = 5
    changes = _ensure([opp], tmp_path)
    # Manual count is unqualified: it sets only the manual flag, never the
    # qualified waitlist_target_reached (that would contradict the lifecycle).
    assert len(changes) == 1 and "unqualified" in changes[0][1]
    assert opp.evidence["probe_page"]["manual_waitlist_target_reached"] is True
    assert opp.evidence["probe_page"]["waitlist_target_reached"] is False
    assert opp.status == "probing"  # bookkeeping only: never auto-launches
    assert _ensure([opp], tmp_path) == []  # flagged once


def test_config_off_and_non_probing_are_skipped(tmp_path: Path) -> None:
    opp = _opp()
    assert _ensure([opp], tmp_path, enabled=False) == []
    assert not (tmp_path / "docs" / "probes").exists()
    assert "probe_page" not in opp.evidence
    assert _ensure([_opp(status="postponed")], tmp_path) == []
    assert Settings().probe_page_enabled is True  # on by default, like the probe gate
    assert Settings(AVC_PROBE_PAGE_ENABLED=False).probe_page_enabled is False


def test_no_capture_endpoint_waits_instead_of_formless_page(tmp_path: Path) -> None:
    opp = _opp()
    changes = _ensure([opp], tmp_path, email_capture_endpoint="")
    assert len(changes) == 1 and "AVC_EMAIL_CAPTURE_ENDPOINT" in changes[0][1]
    assert opp.evidence["probe_page"]["status"] == "waiting_for_capture_endpoint"
    assert not (tmp_path / "docs" / "probes").exists()
    # once the endpoint is configured the page generates normally
    assert len(_ensure([opp], tmp_path)) == 1
    assert opp.evidence["probe_page"]["status"] == "live"
    # unsafe endpoints are treated as unconfigured, never rendered as a form action
    assert valid_capture_endpoint("javascript:alert(1)") == ""
    assert valid_capture_endpoint("http://formspree.io/f/x") == ""
    assert valid_capture_endpoint(ENDPOINT) == ENDPOINT


def test_quotes_escaped_and_synthetic_excluded(tmp_path: Path) -> None:
    opp = _opp()
    opp.evidence["verified"]["pain_quotes"] = [
        {"source_id": "hn-1", "quote": "<script>alert(1)</script> this hurts every week", "author": "a<b>",
         "url": "https://example.com/x", "synthetic": False},
        {"source_id": "hn-1", "quote": "synthetic mock pain that must not publish", "author": "mock",
         "url": "https://example.com/y", "synthetic": True},
    ]
    _ensure([opp], tmp_path)
    page = tmp_path / "docs" / "probes" / probe_slug(opp) / "index.html"
    html_text = page.read_text(encoding="utf-8")
    assert "<script>alert(1)</script>" not in html_text
    assert "&lt;script&gt;" in html_text
    assert "synthetic mock pain" not in html_text


def test_nobody_is_quoted_on_a_page_for_a_product_that_was_not_shown_to_solve_their_problem(tmp_path: Path) -> None:
    # live on 2026-12-17: a banked quote from an unrelated thread, with its author's name, on a public product page
    other = {"source_id": "hn-2", "quote": "I have been struggling with something private for years.", "author": "user-2",
             "url": "https://news.ycombinator.com/item?id=2", "synthetic": False}
    for n, fit in enumerate((None, {"verdicts": [{"source_id": "hn-1", "verdict": "directly_solves"},
                                                 {"source_id": "hn-2", "verdict": "does_not_solve"}]})):
        opp = _opp(banked_pain_quotes=[other], product_fit=fit)
        _ensure([opp], tmp_path / str(n))
        html_text = (tmp_path / str(n) / "docs" / "probes" / probe_slug(opp) / "index.html").read_text(encoding="utf-8")
        assert "something private" not in html_text and "user-2" not in html_text
        assert (QUOTE in html_text) == (fit is not None)  # never checked: no one is quoted
        assert 'name="has_this_problem"' in html_text  # the waitlist itself still works


def _orchestrator(tmp_path: Path, **settings_kw):
    kwargs = dict(
        AVC_ROOT_DIR=tmp_path, AVC_STATE_DIR=tmp_path / "state",
        AVC_DOCS_DIR=tmp_path / "docs", AVC_EMAIL_CAPTURE_ENDPOINT=ENDPOINT,
        GITHUB_REPO_SLUG="axerex12/autonomous-venture-corp",
    )
    kwargs.update(settings_kw)
    settings = Settings(**kwargs)
    store = StateStore(settings.resolved_state_dir, settings.resolved_docs_dir)
    treasury = TreasuryManager(store, settings.allowed_vendors)
    telegram = TelegramController(bot_token="", chat_id="", state_store=store, treasury=treasury)
    orch = BoardroomOrchestrator(settings=settings, state_store=store,
                                 llm=MockLLMClient(), treasury=treasury, telegram=telegram)
    store.upsert_opportunity(_opp())
    return settings, store, orch


def _answer(store, status: HumanRequestStatus):
    [req] = [r for r in store.load_human_requests()
             if r.dedupe_key.startswith(PROBE_PAGE_REQUEST) and r.status == HumanRequestStatus.OPEN]
    req.status = status
    store.upsert_human_request(req)
    return req


def test_a_live_page_waits_for_the_owner_and_is_asked_about_once(tmp_path: Path) -> None:
    _, store, orch = _orchestrator(tmp_path, AVC_DRY_RUN=False)
    sent: list = []
    orch.telegram.send_message = lambda text, **kw: sent.append(text) or True
    assert "waits for the owner's OK" in orch._run_probe_page_stage()[0]
    assert orch._run_probe_page_stage() == []
    assert not (tmp_path / "docs" / "probes").exists()
    assert store.load_opportunities()[0].evidence["probe_page"]["status"] == "waiting_for_owner"
    assert len(sent) == 1 and QUOTE in sent[0] and "/resolve" in sent[0]  # the owner reads the exact quotes


def test_the_owners_ok_covers_only_the_quotes_they_read(tmp_path: Path) -> None:
    _, store, orch = _orchestrator(tmp_path, AVC_DRY_RUN=False)
    orch._run_probe_page_stage()
    first = _answer(store, HumanRequestStatus.RESOLVED)
    opp = store.load_opportunities()[0]
    opp.evidence["verified"]["pain_quotes"][0]["quote"] = "Something private the owner never saw."
    store.upsert_opportunity(opp)
    orch._run_probe_page_stage()
    assert not (tmp_path / "docs" / "probes").exists()
    second = _answer(store, HumanRequestStatus.RESOLVED)
    assert second.request_id != first.request_id
    assert "probe waitlist page published" in orch._run_probe_page_stage()[0]


def test_declining_a_page_publishes_nothing_and_frees_the_probe_slot(tmp_path: Path) -> None:
    _, store, orch = _orchestrator(tmp_path, AVC_DRY_RUN=False)
    orch._run_probe_page_stage()
    _answer(store, HumanRequestStatus.DECLINED)
    orch._run_probe_page_stage()
    assert store.load_opportunities()[0].status == "expired"
    assert orch._run_probe_page_stage() == [] and not (tmp_path / "docs" / "probes").exists()


def test_boardroom_stage_live_writes_page_and_state(tmp_path: Path) -> None:
    _, store, orch = _orchestrator(tmp_path, AVC_DRY_RUN=False)
    orch._run_probe_page_stage()
    _answer(store, HumanRequestStatus.RESOLVED)
    notes = orch._run_probe_page_stage()
    assert len(notes) == 1 and "probe waitlist page published" in notes[0]
    stored = store.load_opportunities()[0]
    assert stored.evidence["probe_page"]["status"] == "live"
    assert (tmp_path / "docs" / "probes" / stored.evidence["probe_page"]["slug"]
            / "index.html").is_file()
    assert orch._run_probe_page_stage() == []  # idempotent across sprints


def test_boardroom_stage_dry_run_unsandboxed_writes_nothing(tmp_path: Path) -> None:
    _, store, orch = _orchestrator(tmp_path, AVC_DRY_RUN=True)
    notes = orch._run_probe_page_stage()
    assert notes and "Publish probe waitlist page" in notes[0]
    assert not (tmp_path / "docs" / "probes").exists()
    assert "probe_page" not in store.load_opportunities()[0].evidence


def test_boardroom_stage_dry_run_sandboxed_writes_only_in_sandbox(tmp_path: Path) -> None:
    sandbox = tmp_path / "sandbox"
    settings, store, orch = _orchestrator(
        tmp_path, AVC_DRY_RUN=True, AVC_DRY_RUN_SANDBOX=sandbox,
        AVC_STATE_DIR=sandbox / "state", AVC_DOCS_DIR=sandbox / "docs")
    assert settings.dry_run_sandbox == sandbox
    notes = orch._run_probe_page_stage()
    assert len(notes) == 1 and store.load_human_requests() == []  # nothing goes public, so nobody is asked
    assert list((sandbox / "docs" / "probes").rglob("index.html"))
    assert not (tmp_path / "docs" / "probes").exists()


def test_boardroom_stage_config_off(tmp_path: Path) -> None:
    _, store, orch = _orchestrator(tmp_path, AVC_DRY_RUN=False, AVC_PROBE_PAGE_ENABLED=False)
    assert orch._run_probe_page_stage() == []
    assert not (tmp_path / "docs" / "probes").exists()
