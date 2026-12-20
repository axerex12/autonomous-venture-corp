import re
from datetime import timedelta
from pathlib import Path

import httpx
import pytest

import avc.boardroom as boardroom_module

from avc.agents import ResearchBrief, judge_shared_problem
from avc.boardroom import (BoardroomOrchestrator, classify_traction, find_duplicate_venture, find_opportunity,
                           owner_rejection, verify_demand_evidence)
from avc.config import Settings
from avc.funnel import fetch_goatcounter_visits, inject_analytics
from avc.llm import MockLLMClient
from avc.models import (CompetitorClaim, HumanRequest, HumanRequestStatus, OpportunityRecord, VentureRecord, VentureStatus,
                        VentureType, utc_now)
from avc.research import (
    CompetitorEvidence,
    CompetitorVerifier,
    LiveMarketDigest,
    MarketResearchScraper,
    MarketSignalItem,
    source_id_for,
)
from avc.state import StateStore
from avc.telegram_bot import TelegramController
from avc.treasury import TreasuryManager
from _fit import FIT, qualify_all  # noqa: E402


def _brief(**kw) -> ResearchBrief:
    base = dict(
        summary="s",
        top_opportunity="t",
        recommended_venture_type="digital_product",
        target_audience="a",
    )
    return ResearchBrief(**{**base, **kw})


def _orch(tmp_path: Path, llm: MockLLMClient) -> tuple[StateStore, BoardroomOrchestrator]:
    settings = Settings(
        AVC_DRY_RUN=True,
        AVC_MULTI_SPRINT_MODE=False,
        AVC_ROOT_DIR=tmp_path,
        AVC_STATE_DIR=tmp_path / "state",
        AVC_DOCS_DIR=tmp_path / "docs",
    )
    store = StateStore(settings.resolved_state_dir, settings.resolved_docs_dir)
    treasury = TreasuryManager(store, settings.allowed_vendors)
    telegram = TelegramController(bot_token="", chat_id="", state_store=store, treasury=treasury)
    return store, BoardroomOrchestrator(
        settings=settings, state_store=store, llm=llm, treasury=treasury, telegram=telegram
    )


# url -> fetched post text
FETCHED = {
    "https://news.ycombinator.com/item?id=1": "I spend hours every week chasing unpaid invoices by hand.",
    "https://news.ycombinator.com/item?id=2": "Would pay for something that reminds my clients automatically.",
}


def _digest(status: str, records: dict[str, str] | None = None) -> LiveMarketDigest:
    return LiveMarketDigest(
        source_status={"pain_search": status},
        items=[
            MarketSignalItem(source="pain_search", title=f"Ask HN {u}", url=u, summary=text, author=f"user-{n}")
            for n, (u, text) in enumerate((records or {}).items())
        ],
    )


def _quotes(records: dict[str, str] = FETCHED) -> list[dict[str, str]]:
    """One sentence claim per record: each FETCHED text is a single sentence (#s1)."""
    return [
        {"source_id": source_id_for(u), "sentence_id": f"{source_id_for(u)}#s1", "why_unmet_need": "states a pain",
         "demand_type": "unresolved_problem"}
        for u in records
    ]


BONSAI = CompetitorClaim(name="Bonsai", url="https://www.hellobonsai.com/pricing", claimed_price="$21/mo")


def _verified(claims):
    return [
        CompetitorEvidence(name=c.name, url=c.url, status="verified", price_evidence=["$21"]) for c in claims
    ]

def _same(quotes):
    """The offline judge: every verified sentence states the one shared problem."""
    return judge_shared_problem(MockLLMClient(), quotes)



def _unverified(claims):
    return [CompetitorEvidence(name=c.name, url=c.url, status="unreachable", detail="timeout") for c in claims]


def _never(claims):
    raise AssertionError("competitor pages must not be fetched before demand is established")


def test_verify_rejects_fabricated_and_unsourced_quotes() -> None:
    brief = _brief(
        pain_quotes=[
            _quotes()[0],
            {"source_id": "hn-999", "sentence_id": "hn-999#s1", "why_unmet_need": "invented record"},
            '"no source id at all, just a string" (https://news.ycombinator.com/item?id=2)',
        ],
        competitors=[BONSAI],
    )
    record, gap = verify_demand_evidence(brief, _digest("ok", FETCHED), _never, judge_problem=_same, qualify_source=qualify_all)
    assert [q["source_id"] for q in record["verified"]["pain_quotes"]] == ["hn-1"]
    assert [q["reason"] for q in record["unverified"]["pain_quotes"]] == [
        "unknown source id: not a fetched pain_search record"
    ] * 2
    assert "has 1 of 3 claimed" in gap


def test_verify_needs_a_competitor_whose_paid_offering_was_observed() -> None:
    quotes = _quotes()
    digest = _digest("ok", FETCHED)
    assert verify_demand_evidence(_brief(pain_quotes=quotes), digest, _never, judge_problem=_same, qualify_source=qualify_all)[1] == (
        "no competitor named with its own pricing page"
    )
    # a model-generated claim that could not be checked never counts as payment evidence
    record, gap = verify_demand_evidence(_brief(pain_quotes=quotes, competitors=[BONSAI]), digest, _unverified, judge_problem=_same, qualify_source=qualify_all)
    assert gap == "no competitor's paid offering could be verified (Bonsai: unreachable)"
    assert record["verified"]["competitors"] == [] and record["unverified"]["competitors"][0]["name"] == "Bonsai"

    record, gap = verify_demand_evidence(_brief(pain_quotes=quotes, competitors=[BONSAI]), digest, _verified, judge_problem=_same, **FIT)
    assert gap == "" and [q["quote"] for q in record["verified"]["pain_quotes"]] == list(FETCHED.values())
    assert record["verified"]["competitors"][0]["price_evidence"] == ["$21"]
    # the model's own price claim is kept apart, as an assumption
    assert record["assumptions"]["claimed_competitor_prices"] == {"Bonsai": "$21/mo"}


def test_competitor_verifier_crash_postpones() -> None:
    def boom(claims):
        raise httpx.ConnectError("dns")

    quotes = _quotes()
    gap = verify_demand_evidence(_brief(pain_quotes=quotes, competitors=[BONSAI]), _digest("ok", FETCHED), boom, judge_problem=_same, qualify_source=qualify_all)[1]
    assert gap == "competitor verification unavailable (ConnectError)"


def test_unavailable_research_postpones_but_empty_results_do_not_mean_unavailable() -> None:
    full = _brief(pain_quotes=_quotes(), competitors=[BONSAI])
    assert verify_demand_evidence(full, None, _never, judge_problem=_same, qualify_source=qualify_all)[1] == "demand research unavailable this sprint"
    assert verify_demand_evidence(full, _digest("unavailable"), _never, judge_problem=_same, qualify_source=qualify_all)[1] == "demand research unavailable this sprint"
    # the source answered with zero posts: research ran, the quotes simply cannot be verified
    assert "has 0 of 2" in verify_demand_evidence(full, _digest("empty"), _never, judge_problem=_same, qualify_source=qualify_all)[1]


def _page(html: str, status: int = 200):
    return httpx.MockTransport(lambda r: httpx.Response(status, text=html, headers={"content-type": "text/html"}))


@pytest.mark.parametrize(
    "claim_url,transport,status",
    [
        ("https://www.hellobonsai.com/pricing", _page("<h1>Bonsai pricing</h1><p>Starter $21/month</p>"), "verified"),
        ("https://www.hellobonsai.com/pricing", _page("<h1>Bonsai</h1><p>Contact sales</p>"), "no_price_found"),
        ("https://www.example.com/pricing", _page("<h1>Acme</h1><p>$9/month</p>"), "not_identified"),
        ("https://www.hellobonsai.com/pricing", _page("gone", status=404), "unreachable"),
        ("http://www.hellobonsai.com/pricing", _page(""), "invalid_url"),
        ("https://news.ycombinator.com/item?id=1", _page("Bonsai $21"), "invalid_url"),
        ("https://127.0.0.1/pricing", _page("Bonsai $21"), "invalid_url"),
    ],
)
def test_competitor_verifier_statuses(claim_url, transport, status) -> None:
    claim = CompetitorClaim(name="Bonsai", url=claim_url, claimed_price="$21/mo",
                            job_terms=["pricing"])  # fail-closed: no job terms, no verification
    result = CompetitorVerifier(transport=transport).verify([claim])[0]
    assert result.status == status
    if status == "verified":
        assert result.price_evidence == ["$21"]


def test_competitor_verifier_only_reads_and_is_bounded() -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.method)
        return httpx.Response(200, text="Bonsai $21")

    claims = [BONSAI.model_copy(update={"url": f"https://www.hellobonsai.com/p{i}"}) for i in range(5)]
    CompetitorVerifier(transport=httpx.MockTransport(handler)).verify(claims)
    assert seen == ["GET"] * 3


def test_find_duplicate_venture_matches_near_identical_titles() -> None:
    existing = [VentureRecord(venture_id="v1", title="Freelance Runway & Pricing Calculator Pro", venture_type=VentureType.DIGITAL_PRODUCT)]
    assert find_duplicate_venture("Freelance Runway & Pricing Calculator", existing).venture_id == "v1"
    assert find_duplicate_venture("Unpaid Invoice Chaser", existing) is None


class _NoEvidenceLLM(MockLLMClient):
    def generate_structured(self, *args, **kwargs):
        result = super().generate_structured(*args, **kwargs)
        if isinstance(result, ResearchBrief):
            return result.model_copy(update={"pain_quotes": [], "competitors": []})
        return result


def test_launch_without_demand_evidence_is_postponed_not_rejected(tmp_path: Path) -> None:
    store, orch = _orch(tmp_path, _NoEvidenceLLM(preferred_venture_type="digital_product"))
    sprint = orch.run_sprint()
    assert sprint.outcome_summary.startswith("Postponed launch")
    assert "Queued as opp_" in sprint.outcome_summary
    assert store.load_ventures() == []
    assert not orch.playbook.load().rejected_patterns


def test_postponed_opportunity_is_queued_retried_deduped_and_expires(tmp_path: Path) -> None:
    store, orch = _orch(tmp_path, _NoEvidenceLLM(preferred_venture_type="digital_product"))
    first = orch.run_sprint()
    [opp] = store.load_opportunities()
    assert opp.status == "postponed" and opp.title in first.outcome_summary
    assert opp.postponements[0]["sprint_id"] == first.sprint_id
    assert "has 0 of 0 claimed" in opp.postponements[0]["reason"]
    assert opp.evidence["assumptions"]  # what the model claimed is kept, marked as assumption

    # next sprint: the researcher is asked to re-check it
    assert opp.title in orch._queued_opportunities_text()
    for _ in range(4):
        orch.run_sprint()
    [opp] = store.load_opportunities()  # same opportunity, never duplicated
    assert len(opp.postponements) == 5 and opp.status == "expired"
    note = orch._queued_opportunities_text()
    assert "Postponed opportunities" not in note
    assert "Expired opportunities" in note and opp.title in note  # the CEO is told before deciding

    # re-proposed after expiry: same record, still expired, no fresh 1/5 count
    sixth = orch.run_sprint()
    [opp] = store.load_opportunities()
    assert len(opp.postponements) == 6 and opp.status == "expired"
    assert "Idea is expired" in sixth.outcome_summary


def _answered(title: str, reply: str, status=HumanRequestStatus.RESOLVED) -> HumanRequest:
    return HumanRequest(request_id="req_1", title=title, why_needed="w", instructions="i", status=status,
                        human_reply=reply)


def test_owner_rejection_covers_renames_but_not_other_ideas() -> None:
    # cloud sprints 2026-12-19 22:01 and 12-20 06:01 researched this idea again after the owner's reply
    rejected = [_answered("Verify absence of existing Obsidian plugin for legacy move/indent behavior",
                          "Already exists free. Smart List Tweaks already does single-line move. Kill/park this.")]
    for title in ("Obsidian Legacy Move Lines Plugin", "Obsidian List Edit Pro", "Obsidian Smart Lists Toggle"):
        assert owner_rejection(title, rejected), title
    for title in ("Obsidian Kanban Sync", "Recurring Automation Scheduler for GitHub Actions", ""):
        assert owner_rejection(title, rejected) is None, title

    title = "Obsidian List Edit Pro"
    assert owner_rejection(title, [_answered(title, "Looks good, build it")]) is None
    assert owner_rejection(title, [_answered(title, "Please don't kill this one")]) is None
    assert owner_rejection(title, [_answered(title, "kill it", HumanRequestStatus.OPEN)]) is None


def test_owner_rejected_idea_is_dropped_and_not_launched(tmp_path: Path) -> None:
    llm = _NoEvidenceLLM(preferred_venture_type="digital_product")
    store, orch = _orch(tmp_path, llm)
    orch.run_sprint()
    [opp] = store.load_opportunities()
    store.save_human_requests([_answered(f"Check {opp.title}", "Free tools exist. Kill this.")])
    prompts = []
    grounded, structured = llm.generate_grounded_text, llm.generate_structured
    llm.generate_grounded_text = lambda **kw: prompts.append(kw["prompt"]) or grounded(**kw)
    llm.generate_structured = lambda **kw: prompts.append(kw["prompt"]) or structured(**kw)

    sprint = orch.run_sprint()
    [after] = store.load_opportunities()
    assert after.status == "expired" and len(after.postponements) == 1
    assert f"Skipped launch of '{opp.title}': the owner rejected this idea (req_1)" in sprint.outcome_summary
    assert store.load_ventures() == []
    for step in ("Step 1, evidence candidates", "Distill these market notes"):  # both steps pick an idea
        seen = [p for p in prompts if step in p]
        assert seen and all("- Free tools exist. Kill this." in p for p in seen), step
    assert opp.title not in orch._queued_opportunities_text()


def test_find_opportunity_prefers_active_over_expired() -> None:
    expired = OpportunityRecord(opportunity_id="o1", title="Obsidian Smart Lists Toggle",
                                venture_type=VentureType.DIGITAL_PRODUCT, thesis="t", status="expired")
    active = expired.model_copy(update={"opportunity_id": "o2", "status": "postponed"})
    assert find_opportunity("Obsidian Smart Lists Toggle", [expired, active]).opportunity_id == "o2"
    assert find_opportunity("Obsidian Smart Lists Toggle", [expired]).opportunity_id == "o1"
    assert find_opportunity("Unpaid Invoice Chaser", [expired]) is None


def test_queued_opportunity_tracks_launch_and_outcome(tmp_path: Path) -> None:
    store, orch = _orch(tmp_path, MockLLMClient(preferred_venture_type="digital_product"))
    title = "Freelance Runway & Pricing Calculator Pro"
    opp = orch._queue_opportunity(title, VentureType.DIGITAL_PRODUCT, "t", "research unavailable", None, None)
    orch.run_sprint()  # the mock now has evidence and launches the same title
    venture = store.load_ventures()[0]
    [opp] = store.load_opportunities()
    assert venture.title == title
    assert (opp.status, opp.venture_id) == ("launched", venture.venture_id)
    orch._record_opportunity_outcome(venture.venture_id, "insufficient_distribution")
    assert store.load_opportunities()[0].outcome == "insufficient_distribution"


class _DeadScraper(MarketResearchScraper):
    def gather_digest(self) -> LiveMarketDigest:
        raise RuntimeError("network down")


def test_research_outage_postpones_launch(tmp_path: Path) -> None:
    store, orch = _orch(tmp_path, MockLLMClient(preferred_venture_type="digital_product"))
    orch.scraper = _DeadScraper()
    sprint = orch.run_sprint()
    assert "demand research unavailable" in sprint.outcome_summary
    assert store.load_ventures() == []


def test_launch_with_evidence_persists_sources_and_full_records(tmp_path: Path) -> None:
    store, orch = _orch(tmp_path, MockLLMClient(preferred_venture_type="digital_product"))
    sprint = orch.run_sprint()
    evidence = store.load_ventures()[0].metadata["demand_evidence"]
    assert len(evidence["verified"]["pain_quotes"]) == 2
    assert evidence["verified"]["competitors"][0]["status"] == "verified"
    assert "differentiator" in evidence["assumptions"]
    assert sprint.research_sources["pain_search"] == "ok"
    assert sprint.research_sources["funnel_metrics"].startswith("hn ")
    assert sprint.research_sources["external_evidence"].endswith("0 skipped")
    assert [r["url"] for r in sprint.evidence_records] == [
        f"https://news.ycombinator.com/item?id={n}" for n in (9001, 9002, 9003, 9004)
    ]


def _hn_transport(handler_for_query):
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "query=" in url:
            return handler_for_query(request)
        return httpx.Response(404)

    return httpx.MockTransport(handler)


def test_pain_search_http_403_is_unavailable() -> None:
    scraper = MarketResearchScraper(transport=_hn_transport(lambda r: httpx.Response(403, text="Blocked")))
    digest = scraper.gather_digest()
    assert digest.source_status["pain_search"] == "unavailable"
    assert "403" in digest.sources_failed["pain_search"]
    assert not digest.demand_research_available


def test_pain_search_zero_hits_is_empty_not_unavailable() -> None:
    scraper = MarketResearchScraper(transport=_hn_transport(lambda r: httpx.Response(200, json={"hits": []})))
    digest = scraper.gather_digest()
    assert digest.source_status["pain_search"] == "empty"
    assert digest.demand_research_available


def test_pain_search_partial_failure_keeps_results_and_full_text() -> None:
    long_text = "I would pay for this. " * 200

    def by_query(request: httpx.Request) -> httpx.Response:
        if "would%20pay%20for" in str(request.url) or "would+pay+for" in str(request.url):
            return httpx.Response(200, json={"hits": [{"title": "Ask HN: invoices?", "objectID": "77", "story_text": long_text}]})
        return httpx.Response(503)

    scraper = MarketResearchScraper(transport=_hn_transport(by_query))
    digest = scraper.gather_digest()
    assert digest.source_status["pain_search"] == "partial"
    assert len(scraper.partial_errors["pain_search"]) == 4
    item = next(i for i in digest.items if i.source == "pain_search")
    assert item.url == "https://news.ycombinator.com/item?id=77"
    assert item.summary == long_text.strip()


def test_pain_queries_use_plain_words_only() -> None:
    from avc.research import PAIN_QUERIES

    assert all('"' not in q and " OR " not in q for q in PAIN_QUERIES)


def _live_venture(vid: str, days_live: int, revenue_cents: int = 0) -> VentureRecord:
    return VentureRecord(
        venture_id=vid,
        title=f"Product {vid}",
        venture_type=VentureType.DIGITAL_PRODUCT,
        status=VentureStatus.PUBLISHED,
        dry_run=False,
        revenue_cents=revenue_cents,
        metadata={"published_at": (utc_now() - timedelta(days=days_live)).isoformat()},
    )


TH = dict(min_visits=100, demand_visits=300, min_click_rate=0.02)


@pytest.mark.parametrize(
    "revenue,visits,clicks,expected",
    [
        (1900, None, None, "revenue"),  # a sale counts even without analytics
        (0, None, None, None),  # unknown traffic is never read as zero
        (0, 99, 0, "insufficient_distribution"),
        (0, 150, 1, "poor_conversion"),  # weak checkout engagement
        (0, 150, 9, "poor_conversion"),  # clicks but no sale
        (0, 300, 2, "no_demonstrated_demand"),
        (0, 300, 6, "poor_conversion"),  # 2% clicked: interest exists
    ],
)
def test_classify_traction(revenue, visits, clicks, expected) -> None:
    assert classify_traction(revenue_cents=revenue, visits=visits, clicks=clicks, **TH)[0] == expected


def _analytics_orch(tmp_path: Path, monkeypatch, visits) -> tuple[StateStore, BoardroomOrchestrator]:
    store, orch = _orch(tmp_path, MockLLMClient())
    orch.settings.goatcounter_code = "mysite"
    orch.settings.goatcounter_api_token = "tok"
    orch.settings.goatcounter_verified = True

    def fake_fetch(code, token):
        if isinstance(visits, Exception):
            raise visits
        return visits

    monkeypatch.setattr(boardroom_module, "fetch_goatcounter_visits", fake_fetch)
    return store, orch


def test_review_classifies_and_files_deduped_task_without_killing(tmp_path: Path, monkeypatch) -> None:
    visits = {"/repo/products/old/": 250, "/repo/products/old/demo/": 50, "checkout-old": 2, "/repo/products/new/": 5}
    store, orch = _analytics_orch(tmp_path, monkeypatch, visits)
    store.save_ventures([_live_venture("old", 30), _live_venture("new", 3), _live_venture("paid", 30, 1900)])

    assert sorted(orch._review_traction()) == ["Product old: no_demonstrated_demand", "Product paid: revenue"]
    orch._review_traction()  # second sprint: same classes, no duplicate tasks

    ventures = {v.venture_id: v for v in store.load_ventures()}
    assert all(v.status == VentureStatus.PUBLISHED for v in ventures.values())
    assert ventures["old"].metadata["traction"]["visits_30d"] == 300
    assert ventures["old"].metadata["traction"]["checkout_clicks_30d"] == 2
    assert "traction" not in ventures["new"].metadata  # too new to judge
    reqs = store.load_human_requests()
    assert len(reqs) == 2
    old_req = next(r for r in reqs if r.venture_id == "old")
    assert "300 visitors, 2 checkout clicks" in old_req.instructions
    assert "Nothing was changed automatically" in old_req.instructions


def test_class_change_files_a_new_review(tmp_path: Path, monkeypatch) -> None:
    visits = {"/p/old/": 50}
    store, orch = _analytics_orch(tmp_path, monkeypatch, visits)
    store.save_ventures([_live_venture("old", 30)])
    orch._review_traction()
    visits["/p/old/"] = 400
    orch._review_traction()
    titles = [r.title for r in store.load_human_requests()]
    assert titles == ["Review Product old: insufficient distribution", "Review Product old: no demonstrated demand"]


@pytest.mark.parametrize("failure", [httpx.HTTPStatusError("401", request=httpx.Request("GET", "https://x"), response=httpx.Response(401)), RuntimeError("down")])
def test_analytics_failure_classifies_nothing(tmp_path: Path, monkeypatch, failure) -> None:
    store, orch = _analytics_orch(tmp_path, monkeypatch, failure)
    store.save_ventures([_live_venture("old", 30)])
    assert orch._review_traction() == []
    assert store.load_human_requests() == []


def test_missing_credentials_mean_unknown_not_zero(tmp_path: Path) -> None:
    store, orch = _orch(tmp_path, MockLLMClient())
    store.save_ventures([_live_venture("old", 60), _live_venture("paid", 60, 500)])
    assert orch._review_traction() == ["Product paid: revenue"]


def test_invalid_published_at_does_not_crash_the_sprint(tmp_path: Path) -> None:
    store, orch = _orch(tmp_path, MockLLMClient())
    bad = _live_venture("bad", 30)
    bad.metadata["published_at"] = "not-a-date"
    store.save_ventures([bad])
    assert orch._review_traction() == []
    assert orch.run_sprint().status == "completed"


def test_checkout_buttons_carry_click_tracking() -> None:
    from avc.funnel import _render_product_landing_html

    page = _render_product_landing_html(
        venture_id="ven_1", title="T", tagline="t", sales_copy="c", seo_title="T", keywords=[],
        price_cents=900, checkout_url="https://shop/x", features=[],
    )
    assert 'data-goatcounter-click="checkout-ven_1"' in page


def test_launch_posts_request_lists_pain_threads(tmp_path: Path) -> None:
    store, orch = _orch(tmp_path, MockLLMClient())
    venture = _live_venture("v9", 0)
    venture.demo_url = "https://example.github.io/demo/"
    venture.metadata["demand_evidence"] = {"verified": {"pain_quotes": ['"help" (https://reddit.com/r/x/1)']}}
    orch._request_launch_posts(venture)
    orch._request_launch_posts(venture)  # deduped
    reqs = store.load_human_requests()
    assert len(reqs) == 1
    assert "https://reddit.com/r/x/1" in reqs[0].instructions
    assert "https://example.github.io/demo/" in reqs[0].instructions


def test_inject_analytics_is_idempotent_and_rejects_bad_codes(tmp_path: Path) -> None:
    page = tmp_path / "products" / "v1" / "index.html"
    page.parent.mkdir(parents=True)
    page.write_text("<html><head><title>x</title></head><body></body></html>", encoding="utf-8")
    assert inject_analytics(tmp_path, "bad code\"><script>") == 0
    assert inject_analytics(tmp_path, "mysite") == 1
    assert inject_analytics(tmp_path, "mysite") == 0
    assert page.read_text(encoding="utf-8").count("mysite.goatcounter.com/count") == 1


def test_fetch_goatcounter_sends_hour_rounded_datetime_and_bearer() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"hits": [{"path": "/repo/products/v1/", "path_id": 7, "count": 12}, {"path": ""}], "more": False})

    visits = fetch_goatcounter_visits("mysite", "tok", transport=httpx.MockTransport(handler), page_delay=0)
    assert visits == {"/repo/products/v1/": 12}
    req = seen[0]
    assert req.url.host == "mysite.goatcounter.com" and req.url.path == "/api/v0/stats/hits"
    assert req.headers["Authorization"] == "Bearer tok"
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:00:00Z", req.url.params["start"])
    assert req.url.params["limit"] == "100"


def test_fetch_goatcounter_paginates_with_exclude_paths() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if "exclude_paths" not in request.url.params:
            return httpx.Response(200, json={"hits": [{"path": "/a/", "path_id": 1, "count": 5}, {"path": "/b/", "path_id": 2, "count": 4}], "more": True})
        return httpx.Response(200, json={"hits": [{"path": "checkout-v1", "path_id": 3, "count": 1, "event": True}], "more": False})

    visits = fetch_goatcounter_visits("mysite", "tok", transport=httpx.MockTransport(handler), page_delay=0)
    assert visits == {"/a/": 5, "/b/": 4, "checkout-v1": 1}
    assert seen[1].url.params["exclude_paths"] == "1,2"


def test_fetch_goatcounter_unbounded_pagination_is_refused() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"hits": [], "more": True})

    with pytest.raises(RuntimeError, match="pagination"):
        fetch_goatcounter_visits("mysite", "tok", transport=httpx.MockTransport(handler), page_delay=0, max_pages=3)


@pytest.mark.parametrize(
    "response",
    [httpx.Response(401, json={"error": "unauthorized"}), httpx.Response(403, json={"error": "forbidden"}), httpx.Response(200, text="<html>")],
)
def test_fetch_goatcounter_auth_and_parse_failures_raise(response: httpx.Response) -> None:
    with pytest.raises(Exception):
        fetch_goatcounter_visits("mysite", "tok", transport=httpx.MockTransport(lambda r: response), page_delay=0)


def test_fetch_goatcounter_missing_credentials_is_unavailable_not_zero() -> None:
    assert fetch_goatcounter_visits("mysite", "") is None
    assert fetch_goatcounter_visits("", "tok") is None
    assert fetch_goatcounter_visits("bad code!", "tok") is None


def test_unverified_analytics_never_feed_traction_classes(tmp_path: Path, monkeypatch) -> None:
    visits = {"/repo/products/old/": 250, "/repo/products/old/demo/": 50, "checkout-old": 2}
    store, orch = _analytics_orch(tmp_path, monkeypatch, visits)
    orch.settings.goatcounter_verified = False
    monkeypatch.setattr(boardroom_module, "fetch_goatcounter_visits", lambda c, t: pytest.fail("fetched"))
    store.save_ventures([_live_venture("old", 30), _live_venture("paid", 30, 1900)])
    assert orch._review_traction() == ["Product paid: revenue"]  # revenue still counts
    assert store.load_human_requests()[0].dedupe_key == "traction:paid:revenue"
