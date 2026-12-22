"""AVC vNext Part 2: close Batch 0-2 gaps.

Probe read-back adapter, deployed-page HTTP verification, probe summary
(Boardroom + dashboard), verdict human-request, buyer-community research,
Researcher commercial-gap focus, AVC_GATE_COMMERCIAL_REQUIRED both settings.
All HTTP is httpx.MockTransport: no live calls, no real deployments/signups.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx

from avc.agents import ResearchBrief, ResearcherAgent, judge_shared_problem
from avc.boardroom import BoardroomOrchestrator, verify_demand_evidence
from avc.config import Settings
from avc.contracts import FunnelEvent, FunnelStage, commercial_evidence_gaps, commercial_gap_context
from avc.llm import MockLLMClient
from avc.models import CompetitorClaim, HumanRequestStatus, OpportunityRecord, VentureType
from avc.orchestration.demand_gate import probe_evaluation
from avc.probe_lifecycle import evaluate_probe, probe_metrics, probe_summary, record_probe_event
from avc.probe_readback import run_probe_readback, verify_probe_page
from avc.research import (
    CompetitorEvidence, LiveMarketDigest, MarketResearchScraper, MarketSignalItem,
    external_evidence_items,
)
from avc.state import StateStore
from avc.telegram_bot import TelegramController
from avc.treasury import TreasuryManager

from _fit import FIT

ENDPOINT = "https://formspree.io/f/test123"
QUOTE = "I spend hours every week matching invoices to bank lines by hand."
NOW = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)


def _evidence(**over):
    ev = {"probe": {"eligible": True},
          "probe_page": {"status": "live", "path": "docs/probes/x-123/index.html",
                         "slug": "x-123", "url": "https://owner.github.io/repo/probes/x-123/",
                         "created_at": NOW.isoformat(), "waitlist_target": 5}}
    ev.update(over)
    return ev


def _opp(status="probing", evidence=None, title="Invoice Bank-Line Matcher"):
    base = {"verified": {"pain_quotes": [{
        "source_id": "hn-1", "sentence_id": "hn-1#s1", "quote": QUOTE,
        "author": "user-1", "url": "https://news.ycombinator.com/item?id=1",
        "synthetic": False}], "competitors": []},
        "probe": {"eligible": True, "waitlist_target": 5}}
    if evidence:
        base.update(evidence)
    return OpportunityRecord(
        opportunity_id="opp_abcd1234", title=title,
        venture_type=VentureType.DIGITAL_PRODUCT, thesis="A matcher.",
        status=status, evidence=base)


def _orchestrator(tmp_path: Path, opp=None, transport=None, **settings_kw):
    kwargs = dict(
        AVC_ROOT_DIR=tmp_path, AVC_STATE_DIR=tmp_path / "state",
        AVC_DOCS_DIR=tmp_path / "docs", AVC_EMAIL_CAPTURE_ENDPOINT=ENDPOINT,
        GITHUB_REPO_SLUG="axerex12/autonomous-venture-corp", AVC_DRY_RUN=False,
    )
    kwargs.update(settings_kw)
    settings = Settings(**kwargs)
    store = StateStore(settings.resolved_state_dir, settings.resolved_docs_dir)
    treasury = TreasuryManager(store, settings.allowed_vendors)
    telegram = TelegramController(bot_token="", chat_id="", state_store=store, treasury=treasury)
    orch = BoardroomOrchestrator(settings=settings, state_store=store,
                                 llm=MockLLMClient(), treasury=treasury, telegram=telegram,
                                 probe_http_transport=transport)
    store.upsert_opportunity(opp or _opp())
    for stored in store.load_opportunities():  # a page recorded as live is already on disk, so nobody is asked about it
        if path := (stored.evidence.get("probe_page") or {}).get("path"):
            page = settings.resolved_docs_dir.parent / path
            page.parent.mkdir(parents=True, exist_ok=True)
            page.write_text(PAGE_HTML, encoding="utf-8")
    return settings, store, orch


# --- 1. probe event read-back adapter -------------------------------------------------

def test_readback_defaults_off_and_disabled_is_noop():
    settings = Settings()
    assert settings.probe_readback_enabled is False
    assert settings.probe_verify_enabled is False
    assert settings.research_buyer_communities_enabled is False
    ev = _evidence()
    out, note = run_probe_readback(ev, settings=settings, opportunity_id="opp_1", environ={})
    assert out is ev and note == ""


def test_readback_generic_json_idempotent_and_separates_qualified():
    settings = Settings(
        AVC_PROBE_READBACK_ENABLED=True, AVC_PROBE_READBACK_PROVIDER="generic_json",
        AVC_PROBE_READBACK_ENDPOINT="https://agg.example/probe/{opportunity_id}")
    seen = []

    def handler(request):
        seen.append(str(request.url))
        assert request.headers["authorization"] == "Bearer tok-123"
        return httpx.Response(200, json={
            "signups": 7, "qualified_signups": 2, "commitments": 1,
            "visits": 120, "qualified_visits": 30, "cta_clicks": 9})

    transport = httpx.MockTransport(handler)
    ev, note = run_probe_readback(
        _evidence(), settings=settings, opportunity_id="opp_1",
        transport=transport, environ={"AVC_PROBE_READBACK_TOKEN": "tok-123"}, now=NOW)
    assert "probe read-back (generic_json)" in note
    metrics = probe_metrics(ev)
    assert metrics["qualified_signups"] == 2
    assert metrics["unqualified_signups"] == 5
    assert metrics["purchase_commitments"] == 1
    assert metrics["visits"] == 120 and metrics["qualified_visits"] == 30
    assert metrics["cta_clicks"] == 9
    assert ev["probe_readback"]["status"] == "ok"
    assert "tok-123" not in json.dumps(ev)  # token never stored
    # re-reading the same provider state adds nothing
    count = len(ev["probe_events"])
    ev2, note2 = run_probe_readback(
        ev, settings=settings, opportunity_id="opp_1",
        transport=transport, environ={"AVC_PROBE_READBACK_TOKEN": "tok-123"}, now=NOW)
    assert len(ev2["probe_events"]) == count and ev2["probe_readback"]["events_added"] == 0
    assert seen == ["https://agg.example/probe/opp_1"] * 2


def test_readback_formspree_filters_by_opportunity_and_hashes_email():
    settings = Settings(
        AVC_PROBE_READBACK_ENABLED=True, AVC_PROBE_READBACK_PROVIDER="formspree",
        AVC_PROBE_READBACK_FORM_ID="form1", AVC_PROBE_READBACK_TOKEN_ENV="FORMSPREE_API_KEY")
    payload = {"submissions": [
        {"id": "s1", "created_at": "2026-12-15T10:00:00Z",
         "data": {"email": "Ada@Example.com", "opportunity_id": "opp_1"}},
        {"id": "s2", "data": {"email": "bo@example.com", "opportunity_id": "opp_1",
                               "qualified": "true"}},
        {"id": "s3", "data": {"email": "cy@example.com", "opportunity_id": "opp_1",
                               "commitment": True}},
        {"id": "s4", "data": {"email": "di@example.com", "opportunity_id": "other"}},
    ]}

    def handler(request):
        assert str(request.url) == "https://formspree.io/api/0/forms/form1/submissions"
        return httpx.Response(200, json=payload)

    ev, _ = run_probe_readback(
        _evidence(), settings=settings, opportunity_id="opp_1",
        transport=httpx.MockTransport(handler), environ={"FORMSPREE_API_KEY": "k"}, now=NOW)
    metrics = probe_metrics(ev)
    # no qualification data on s1 = unqualified; s2 qualified; s3 commitment; s4 filtered out
    assert (metrics["qualified_signups"], metrics["unqualified_signups"],
            metrics["purchase_commitments"]) == (1, 1, 1)
    assert ev["probe_readback"]["attribution"] == "opportunity_id"
    assert "example.com" not in json.dumps(ev)  # raw emails never stored


def test_readback_goatcounter_visits_only_no_invented_qualified():
    settings = Settings(
        AVC_PROBE_READBACK_ENABLED=True, AVC_PROBE_READBACK_PROVIDER="goatcounter",
        AVC_GOATCOUNTER_CODE="mysite", AVC_GOATCOUNTER_VERIFIED=True,
        AVC_PROBE_READBACK_TOKEN_ENV="GOATCOUNTER_API_TOKEN")

    def handler(request):
        assert request.url.host == "mysite.goatcounter.com"
        return httpx.Response(200, json={"hits": [
            {"path": "/probes/x-123/", "count": 80, "path_id": 1},
            {"path": "probe-cta-x-123", "count": 4, "path_id": 2}], "more": False})

    ev, _ = run_probe_readback(
        _evidence(), settings=settings, opportunity_id="opp_1",
        transport=httpx.MockTransport(handler),
        environ={"GOATCOUNTER_API_TOKEN": "k"}, now=NOW)
    metrics = probe_metrics(ev)
    assert metrics["visits"] == 80 and metrics["cta_clicks"] == 4
    assert metrics["qualified_visits"] == 0  # source does not distinguish them
    assert ev["probe_readback"]["qualified_visits"] is None  # unknown, not zero-claimed


def test_readback_failure_and_config_error_leave_state_intact():
    settings = Settings(
        AVC_PROBE_READBACK_ENABLED=True, AVC_PROBE_READBACK_PROVIDER="generic_json",
        AVC_PROBE_READBACK_ENDPOINT="https://agg.example/x")
    ok = httpx.MockTransport(lambda r: httpx.Response(200, json={"signups": 3, "visits": 40}))
    ev, _ = run_probe_readback(_evidence(), settings=settings, opportunity_id="opp_1",
                               transport=ok, environ={"AVC_PROBE_READBACK_TOKEN": "k"}, now=NOW)
    before_events, before_visits = list(ev["probe_events"]), ev["probe_page"]["visits"]
    bad = httpx.MockTransport(lambda r: httpx.Response(503, text="down"))
    ev2, note = run_probe_readback(ev, settings=settings, opportunity_id="opp_1",
                                   transport=bad, environ={"AVC_PROBE_READBACK_TOKEN": "k"}, now=NOW)
    assert ev2["probe_readback"]["status"] == "error" and "error" in note
    assert ev2["probe_events"] == before_events and ev2["probe_page"]["visits"] == before_visits
    # missing token = recorded config error, no call, state intact
    ev3, _ = run_probe_readback(ev, settings=settings, opportunity_id="opp_1",
                                transport=bad, environ={}, now=NOW)
    assert ev3["probe_readback"]["status"] == "config_error"
    assert ev3["probe_events"] == before_events


# --- 2. HTTP verification of deployed probe pages -------------------------------------

PAGE_HTML = ('<html><head><title>Invoice Bank-Line Matcher — waitlist</title></head>'
             '<body><h1>Invoice Bank-Line Matcher</h1>'
             '<form action="https://formspree.io/f/x" method="post">'
             '<input type="email" name="email"></form></body></html>')


def test_verify_probe_page_success_failure_and_lifecycle_honesty():
    ev, note = verify_probe_page(
        _evidence(), title="Invoice Bank-Line Matcher",
        transport=httpx.MockTransport(lambda r: httpx.Response(200, text=PAGE_HTML)), now=NOW)
    assert ev["probe_verification"]["status"] == "verified"
    assert ev["probe_verification"]["checks"] == {
        "http_200": True, "expected_marker": True, "capture_form": True}
    assert probe_metrics(ev)["deployment_verified"] is True

    # 404 / missing form after the deployment grace window: failed verification
    # revokes the "live" claim (a fresh page would be pending_deployment)
    ev_bad, _ = verify_probe_page(
        _evidence(), title="Invoice Bank-Line Matcher",
        transport=httpx.MockTransport(lambda r: httpx.Response(404, text="nope")),
        now=NOW + timedelta(hours=3))
    assert ev_bad["probe_verification"]["status"] == "failed"
    for i in range(5):
        ev_bad = record_probe_event(ev_bad, FunnelEvent(
            opportunity_id="opp_1", stage=FunnelStage.SIGNUP_OR_LEAD,
            visitor_hash=f"q{i}", qualified=True, source="form"))
    ev_bad["probe_decision"] = {"verdict": "build", "by": "owner"}
    result = evaluate_probe(ev_bad, now=NOW + timedelta(hours=3))
    assert result["state"] == "probe_eligible" and not result["validated"]
    assert "HTTP verification failed" in result["reason"]

    # never ran: existing semantics kept, but honestly labelled unverified
    result = evaluate_probe(_evidence(), now=NOW)
    assert result["state"] == "probing"
    assert result["metrics"]["deployment_verified"] is None
    assert "HTTP-unverified" in result["reason"]

    # relative URL cannot be verified
    ev_rel = _evidence()
    ev_rel["probe_page"]["url"] = "./probes/x-123/"
    ev_rel, _ = verify_probe_page(ev_rel, title="t",
                                  transport=httpx.MockTransport(
                                      lambda r: httpx.Response(200, text=PAGE_HTML)), now=NOW)
    assert ev_rel["probe_verification"]["status"] == "not_verifiable"


# --- 3. probe summary + dashboard ------------------------------------------------------

def test_probe_summary_and_dashboard_export(tmp_path):
    ev = _evidence()
    ev["probe_page"]["visits"] = 120
    for i in range(5):
        ev = record_probe_event(ev, FunnelEvent(
            opportunity_id="opp_abcd1234", stage=FunnelStage.SIGNUP_OR_LEAD,
            visitor_hash=f"q{i}", qualified=True, source="form"))
    summary = probe_summary(ev, opportunity_id="opp_abcd1234", title="Invoice Bank-Line Matcher",
                            opportunity_status="probing", now=NOW)
    assert summary["state"] == "probing" and summary["verdict_readiness"] == "verdict_ready"
    assert summary["visits"] == 120 and summary["qualified_signups"] == 5
    assert summary["deployment_verified"] is None
    assert summary["window"]["started_at"] == NOW.isoformat()
    assert summary["window"]["ends_at"] == (NOW + timedelta(days=14)).isoformat()
    assert summary["decision"] is None

    _, store, orch = _orchestrator(tmp_path, opp=_opp(evidence=ev))
    orch._run_probe_page_stage()
    stored = store.load_opportunities()[0]
    assert stored.evidence["probe_summary"]["qualified_signups"] == 5
    out = store.export_dashboard(dry_run=False, treasury_summary={})
    data = json.loads(out.read_text(encoding="utf-8"))
    assert len(data["probe_summaries"]) == 1
    dash = data["probe_summaries"][0]
    assert dash["state"] == "probing" and dash["verdict_readiness"] == "verdict_ready"
    assert dash["qualified_signups"] == 5 and dash["visits"] == 120
    assert dash["deployment_verified"] is None and dash["page_url"].endswith("/probes/x-123/")


# --- 4. human-review request at verdict stage ------------------------------------------

def test_verdict_human_request_exactly_once_and_owner_reply_decides(tmp_path):
    opp = _opp(evidence=_evidence())  # its page is already online
    for i in range(5):
        opp.evidence = record_probe_event(opp.evidence, FunnelEvent(
            opportunity_id=opp.opportunity_id, stage=FunnelStage.SIGNUP_OR_LEAD,
            visitor_hash=f"q{i}", qualified=True, source="form"))
    _, store, orch = _orchestrator(tmp_path, opp=opp)
    notes = orch._run_probe_page_stage()
    assert any("probe verdict human request created" in n for n in notes)
    reqs = store.load_human_requests()
    assert len(reqs) == 1
    req = reqs[0]
    assert req.dedupe_key == f"probe_verdict:{opp.opportunity_id}"
    assert req.metadata["options"] == ["build", "kill", "extend"]
    assert req.metadata["probe_summary"]["qualified_signups"] == 5
    assert "build / kill / extend" in req.title
    # second sprint: no duplicate, and no auto-decision
    orch._run_probe_page_stage()
    assert len(store.load_human_requests()) == 1
    assert "probe_decision" not in store.load_opportunities()[0].evidence
    # measured visits read back, then owner replies with an explicit verdict
    # word -> recorded, lifecycle advances (validated requires visits > 0)
    stored_opp = store.load_opportunities()[0]
    stored_opp.evidence["probe_page"]["visits"] = 80
    store.upsert_opportunity(stored_opp)
    req.status = HumanRequestStatus.RESOLVED
    req.human_reply = "build please"
    req.resolved_at = NOW
    store.upsert_human_request(req)
    orch._run_probe_page_stage()
    stored = store.load_opportunities()[0]
    assert stored.evidence["probe_decision"]["verdict"] == "build"
    assert stored.evidence["probe_lifecycle"]["state"] == "build_eligible"
    assert len(store.load_human_requests()) == 1  # still exactly once


def test_inconclusive_probe_requests_decision(tmp_path):
    opp = _opp()
    opp.evidence["probe_page"] = {
        "status": "live", "path": "docs/probes/x/index.html", "slug": "x",
        "url": "https://owner.github.io/repo/probes/x/",
        "created_at": (datetime.now(timezone.utc) - timedelta(days=30)).isoformat(),
        "waitlist_target": 5}
    page = tmp_path / "docs" / "probes" / "x" / "index.html"
    page.parent.mkdir(parents=True)
    page.write_text(PAGE_HTML, encoding="utf-8")
    _, store, orch = _orchestrator(tmp_path, opp=opp)
    orch._run_probe_page_stage()
    reqs = store.load_human_requests()
    assert len(reqs) == 1
    assert reqs[0].metadata["probe_summary"]["verdict_readiness"] == "inconclusive_needs_decision"
    assert reqs[0].metadata["probe_summary"]["visits"] is None  # unknown, never 0


def test_boardroom_readback_and_verify_with_mock_transport(tmp_path):
    def handler(request):
        if request.url.host == "agg.example":
            return httpx.Response(200, json={"signups": 6, "qualified_signups": 5,
                                             "visits": 90, "qualified_visits": 40})
        return httpx.Response(200, text=PAGE_HTML)

    _, store, orch = _orchestrator(
        tmp_path, opp=_opp(evidence=_evidence()), transport=httpx.MockTransport(handler),
        AVC_PROBE_READBACK_ENABLED=True, AVC_PROBE_READBACK_PROVIDER="generic_json",
        AVC_PROBE_READBACK_ENDPOINT="https://agg.example/probe/{opportunity_id}",
        AVC_PROBE_VERIFY_ENABLED=True)
    import os
    os.environ["AVC_PROBE_READBACK_TOKEN"] = "tok"
    try:
        notes = orch._run_probe_page_stage()
    finally:
        del os.environ["AVC_PROBE_READBACK_TOKEN"]
    stored = store.load_opportunities()[0]
    summary = stored.evidence["probe_summary"]
    assert summary["qualified_signups"] == 5 and summary["visits"] == 90
    assert summary["deployment_verified"] is True
    assert summary["readback_status"] == "ok"
    assert any("probe read-back" in n for n in notes)


def test_dry_run_sandboxed_never_calls_probe_http(tmp_path):
    sandbox = tmp_path / "sandbox"
    _, store, orch = _orchestrator(
        tmp_path, AVC_DRY_RUN=True, AVC_DRY_RUN_SANDBOX=sandbox,
        AVC_STATE_DIR=sandbox / "state", AVC_DOCS_DIR=sandbox / "docs",
        AVC_PROBE_READBACK_ENABLED=True, AVC_PROBE_READBACK_PROVIDER="generic_json",
        AVC_PROBE_READBACK_ENDPOINT="https://127.0.0.1:9/probe",
        AVC_PROBE_VERIFY_ENABLED=True)
    orch._run_probe_page_stage()
    stored = store.load_opportunities()[0]
    assert "probe_readback" not in stored.evidence
    assert "probe_verification" not in stored.evidence
    assert stored.evidence["probe_summary"]["readback_status"] == "never_ran"


# --- 5. buyer-community research coverage ----------------------------------------------

def _discourse_handler(calls):
    def handler(request):
        calls.append(str(request.url))
        if request.url.path == "/search.json":
            return httpx.Response(200, json={
                "topics": [{"id": 7, "title": "Alternative to spreadsheet invoicing?"}],
                "posts": [{"id": 11}, {"id": 12}]})
        post_id = int(request.url.path.split("/")[2].split(".")[0])
        return httpx.Response(200, json={
            "id": post_id, "topic_id": 7, "post_number": post_id - 10,
            "username": f"shopowner{post_id}",
            "raw": "I run a small shop and I am looking for a tool to match invoices; "
                   "the spreadsheet workaround takes hours every week.",
            "created_at": "2026-12-10T10:00:00Z"})
    return handler


def test_buyer_discourse_capped_tagged_and_funnel_origin():
    calls = []
    scraper = MarketResearchScraper(
        transport=httpx.MockTransport(_discourse_handler(calls)),
        buyer_communities_enabled=True, buyer_max_forums=2)
    with httpx.Client(transport=httpx.MockTransport(_discourse_handler(calls))) as client:
        items = scraper.fetch_buyer_communities(client)
    searches = [c for c in calls if "/search.json" in c]
    assert len(searches) == 2  # capped forums per sprint
    assert items and all("buyer_community" in i.tags for i in items)
    assert all(i.source == "pain_search" for i in items)
    digest = LiveMarketDigest(items=items, source_status={"pain_buyer": "ok"})
    funnel = digest.funnel_metrics()
    assert funnel["buyer_community"]["fetched"] == len(items)
    assert digest.demand_research_available
    # disabled: no fetch at all
    off = MarketResearchScraper(transport=httpx.MockTransport(_discourse_handler([])))
    with httpx.Client(transport=httpx.MockTransport(_discourse_handler([]))) as client:
        assert off.fetch_buyer_communities(client) == []


def test_buyer_stackexchange_and_reddit_expansion():
    from avc import research

    sites = []

    def se_handler(request):
        sites.append(request.url.params.get("site"))
        return httpx.Response(200, json={"items": []})

    scraper = MarketResearchScraper(buyer_communities_enabled=True)
    with httpx.Client(transport=httpx.MockTransport(se_handler)) as client:
        scraper.fetch_stackexchange(client)
    assert sites == ["softwarerecs", "webapps", "freelancing", "workplace", "money"]

    seen = {}

    def reddit_handler(request):
        if "access_token" in str(request.url):
            return httpx.Response(200, json={"access_token": "t"})
        seen.setdefault("urls", []).append(str(request.url))
        seen["q"] = request.url.params.get("q")
        if "invented_name" in str(request.url):
            return httpx.Response(404)
        return httpx.Response(200, json={"data": {"children": [{"data": {
            "author": "owner1", "subreddit": "smallbusiness",
            "title": "What do you use for invoicing?",
            "selftext": "I am looking for a tool; spreadsheets eat my Fridays.",
            "permalink": "/r/smallbusiness/comments/abc/x/", "score": 5,
            "created_utc": 1765000000}}]}})

    scraper = MarketResearchScraper(
        buyer_communities_enabled=True, reddit_client_id="cid", reddit_client_secret="sec")
    with httpx.Client(transport=httpx.MockTransport(reddit_handler)) as client:
        scraper.subreddits = ["choir", "Equestrian"]  # the Researcher's own choice
        items = scraper.fetch_reddit_oauth(client)
        assert "/r/choir/" in seen["urls"][0] and "/r/Equestrian/" in seen["urls"][1]
        assert scraper.partial_errors == {"pain_reddit": []}
        items = items[:1]
        scraper.subreddits = ["invented_name"]  # refused: read the starter mix, and say so
        assert len(scraper.fetch_reddit_oauth(client)) == 1
        assert f"/r/{'+'.join(research.STARTER_SUBREDDITS)}/" in seen["urls"][-1]
        assert "404" in scraper.partial_errors["pain_reddit"][0]
    assert "alternative to" in seen["q"]
    assert len(items) == 1 and items[0].tags == ["reddit_oauth", "r/smallbusiness"]
    assert items[0].created_at is not None


# --- 6. Researcher commercial-gap focus -------------------------------------------------

def test_commercial_gap_summary_marks_muse_and_lists_gaps():
    items, skipped = external_evidence_items([{
        "quote": "Matching invoices by hand eats my Fridays every single week.",
        "url": "https://forum.example/t/1", "author": "jjspace",
        "source": "claude-weekly-research", "fetched_at": "2026-12-16T12:00:00Z",
        "problem_hint": "invoice matching"}])
    assert not skipped
    opp = _opp(evidence={"commercial": {
        "highest_level": "workaround", "active_search_established": False,
        "existing_spend_established": False, "willingness_to_pay_established": False}})
    summary = commercial_evidence_gaps(external_items=items, opportunity_records=[opp])
    assert summary["muse_evidence_count"] == 1
    assert summary["muse_evidence"][0]["origin"] == "muse"
    assert summary["highest_level"] == "workaround"
    assert summary["gaps"] == ["active_search", "existing_spend", "willingness_to_pay",
                               "buyer_segment", "competitor_pricing"]
    context = commercial_gap_context(summary)
    assert "origin=muse" in context and items[0].evidence_id in context
    assert "do NOT search for the same quotes again" in context
    assert "active_search" in context and "willingness to pay" in context


def test_researcher_prompt_contains_gap_context():
    prompts = []

    class StubLLM:
        def generate_grounded_text(self, *, system_instruction, prompt, use_search, fast):
            prompts.append(prompt)
            return "notes"

        def generate_structured(self, *, system_instruction, prompt, response_model, fast):
            prompts.append(prompt)
            return ResearchBrief(summary="s", top_opportunity="t",
                                 recommended_venture_type="digital_product",
                                 target_audience="a")

    context = commercial_gap_context(commercial_evidence_gaps())
    ResearcherAgent(StubLLM()).gather_brief(
        "portfolio", "treasury", commercial_gap_context=context)
    assert "Commercial evidence gaps" in prompts[0]
    assert "Gaps to fill this sprint: active_search" in prompts[0]


# --- 7. AVC_GATE_COMMERCIAL_REQUIRED both settings ---------------------------------------

BONSAI = CompetitorClaim(name="Bonsai", url="https://www.hellobonsai.com/pricing",
                         claimed_price="$21/mo")


def _gate(texts, *, commercial_required):
    items = [MarketSignalItem(
        source="pain_search", title=f"Ask HN: post {n}",
        url=f"https://news.ycombinator.com/item?id={n}", summary=text,
        tags=["ask_hn", "query:is there a tool"], author=f"user-{n}")
        for n, text in enumerate(texts, 1)]
    brief = ResearchBrief(
        summary="s", top_opportunity="t", recommended_venture_type="digital_product",
        target_audience="a", competitors=[BONSAI],
        pain_quotes=[{"source_id": f"hn-{n}", "sentence_id": f"hn-{n}#s1",
                      "why_unmet_need": "states a pain", "demand_type": "unresolved_problem"}
                     for n in range(1, len(texts) + 1)])
    return verify_demand_evidence(
        brief, LiveMarketDigest(source_status={"pain_search": "ok"}, items=items),
        lambda claims: [CompetitorEvidence(name=c.name, url=c.url, status="verified",
                                           price_evidence=["$21"]) for c in claims],
        judge_problem=lambda quotes: judge_shared_problem(MockLLMClient(), quotes),
        commercial_required=commercial_required, **FIT)


def test_gate_commercial_required_both_settings():
    assert Settings().gate_commercial_required is False  # default unchanged
    problem_only = [
        "I spend hours every week matching invoices to bank lines by hand.",
        "Matching invoices to bank lines by hand takes me hours every week.",
    ]
    # off: problem/workaround-only evidence can build if the rest of the gate passes
    record, gap = _gate(problem_only, commercial_required=False)
    assert gap == "" and record["commercial"]["highest_level"] == "workaround"
    # on: problem-only is blocked for build, but the probe tier still allows it
    record, gap = _gate(problem_only, commercial_required=True)
    assert "commercial evidence below active-search" in gap
    assert probe_evaluation(record)["eligible"] is True
    # on + active-search evidence passes
    active = [
        "I am looking for a tool to match invoices to bank lines automatically.",
        "We are looking for an alternative to matching invoices by hand every week.",
    ]
    record, gap = _gate(active, commercial_required=True)
    assert gap == "" and record["commercial"]["active_search_established"] is True
