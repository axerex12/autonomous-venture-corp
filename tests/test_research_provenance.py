"""Stage 7A/7C: pain evidence is cited by record and sentence id; AVC copies the exact sentence text itself."""

from __future__ import annotations

from pathlib import Path

import httpx

from avc.agents import ResearchBrief, judge_shared_problem
from avc.boardroom import BoardroomOrchestrator, off_brief_gap, verify_demand_evidence
from avc.config import Settings
from avc.llm import MockLLMClient
from avc.models import CompetitorClaim, VentureRecord, VentureType
from avc.research import (
    CompetitorEvidence,
    LiveMarketDigest,
    MarketResearchScraper,
    MarketSignalItem,
    MockMarketResearchScraper,
    _clean_markdown,
    sentence_spans,
    source_id_for,
)
from avc.state import StateStore
from avc.telegram_bot import TelegramController
from avc.treasury import TreasuryManager
from _fit import FIT  # noqa: E402

POSTS = {
    "hn-101": "I keep losing track of which clients have paid. Is there a simple tool for that?",
    "hn-102": "Would pay for an app that sends polite invoice reminders for me.",
    "hn-103": "My spreadsheet for tracking retainers is a mess every month.",
}
BONSAI = CompetitorClaim(name="Bonsai", url="https://www.hellobonsai.com/pricing", claimed_price="$21/mo")
UNKNOWN = "unknown source id: not a fetched pain_search record"


def _digest(status: str = "ok", posts: dict[str, str] = POSTS, **item_kw) -> LiveMarketDigest:
    return LiveMarketDigest(
        source_status={"pain_search": status},
        items=[
            MarketSignalItem(
                source="pain_search", title=f"Ask HN: post {sid}",
                url=f"https://news.ycombinator.com/item?id={sid[3:]}", summary=text,
                **{"author": f"user-{sid}", **item_kw},
            )
            for sid, text in posts.items()
        ],
    )


def _claim(source_id: str, sentence: str = "s1", why: str = "states a pain", **extra) -> dict:
    return {"source_id": source_id, "sentence_id": f"{source_id}#{sentence}", "why_unmet_need": why,
            "demand_type": "unresolved_problem", **extra}


def _brief(*claims) -> ResearchBrief:
    return ResearchBrief(
        summary="s", top_opportunity="t", recommended_venture_type="digital_product", target_audience="a",
        pain_quotes=list(claims), competitors=[BONSAI],
    )


def _verified(claims):
    return [CompetitorEvidence(name=c.name, url=c.url, status="verified", price_evidence=["$21"]) for c in claims]

def _same(quotes):
    """The offline judge: every verified sentence states the one shared problem."""
    return judge_shared_problem(MockLLMClient(), quotes)



def _check(*claims, digest=None, **kw):
    return verify_demand_evidence(_brief(*claims), digest or _digest(), _verified, judge_problem=_same, **{**FIT, **kw})


def _reasons(record) -> list[str]:
    return [q["reason"] for q in record["unverified"]["pain_quotes"]]


def _orch(tmp_path: Path, llm: MockLLMClient) -> tuple[StateStore, BoardroomOrchestrator]:
    settings = Settings(
        AVC_DRY_RUN=True, AVC_MULTI_SPRINT_MODE=False, AVC_ROOT_DIR=tmp_path,
        AVC_STATE_DIR=tmp_path / "state", AVC_DOCS_DIR=tmp_path / "docs",
    )
    store = StateStore(settings.resolved_state_dir, settings.resolved_docs_dir)
    treasury = TreasuryManager(store, settings.allowed_vendors)
    telegram = TelegramController(bot_token="", chat_id="", state_store=store, treasury=treasury)
    return store, BoardroomOrchestrator(settings=settings, state_store=store, llm=llm, treasury=treasury, telegram=telegram)


# --- sentence index -------------------------------------------------------------------------------------

def test_source_ids_are_stable_and_assigned_by_avc() -> None:
    assert source_id_for("https://news.ycombinator.com/item?id=42") == "hn-42"
    assert source_id_for("https://example.com/a") == source_id_for("http://EXAMPLE.com/a/")
    assert source_id_for("") == ""


def test_sentence_offsets_map_to_the_exact_original_text_including_typos_and_odd_punctuation() -> None:
    text = (
        "i work as a dev in a startup and it fells a little off to me... so i am tinking.  "
        "Is there a tool (e.g. something at example.com) for this?! \"Yes,\" they said. no punctuation at end"
    )
    spans = sentence_spans(text)
    pieces = [text[a:b] for a, b in spans]
    assert pieces == [
        "i work as a dev in a startup and it fells a little off to me...",
        "so i am tinking.",
        "Is there a tool (e.g. something at example.com) for this?!",
        "\"Yes,\" they said.",
        "no punctuation at end",
    ]
    # nothing but whitespace lies between or around the sentences: no character is dropped or changed
    rebuilt, last = [], 0
    for a, b in spans:
        assert text[last:a].strip() == ""
        rebuilt.append(text[a:b])
        last = b
    assert text[last:].strip() == ""
    assert "".join(text.split()) == "".join("".join(p.split()) for p in pieces)

    item = MarketSignalItem(source="pain_search", title="Ask HN: Dev?", url="https://news.ycombinator.com/item?id=5",
                            summary=text)
    sentences = item.sentences()
    assert sentences["hn-5#t"] == {"field": "title", "start": 0, "end": 12, "text": "Ask HN: Dev?"}
    s2 = sentences["hn-5#s2"]
    assert s2["text"] == "so i am tinking." == text[s2["start"]:s2["end"]]
    assert list(sentences) == ["hn-5#t", "hn-5#s1", "hn-5#s2", "hn-5#s3", "hn-5#s4", "hn-5#s5"]


def test_markdown_headings_and_list_lines_are_their_own_sentences() -> None:
    """A heading glued to the problem line after it made judges read a heading; wrapped prose stays one sentence."""
    text = _clean_markdown(
        "### Use case or problem\n\nIn my workflow, I keep checklist tasks in groups separated by a blank\n"
        "line, for example:\n> someone else\n* [ ] Read\n\nAlternative title: **Separate shortcut**\n"
        "I can't move one line without its children.")
    assert [text[a:b] for a, b in sentence_spans(text)] == [
        "### Use case or problem",
        "In my workflow, I keep checklist tasks in groups separated by a blank\nline, for example:",
        "* [ ] Read",
        "Alternative title: **Separate shortcut**",
        "I can't move one line without its children.",
    ]


def test_a_period_inside_inline_code_does_not_end_the_sentence() -> None:
    text = "When I move `- [ ] Work` down, it pulls `Study 1. pom` up into the upper group. Then it breaks."
    assert [text[a:b] for a, b in sentence_spans(text)] == [
        "When I move `- [ ] Work` down, it pulls `Study 1. pom` up into the upper group.", "Then it breaks."]


def test_a_launch_of_another_idea_than_the_researched_one_is_refused() -> None:
    brief = _brief().model_copy(update={"top_opportunity": "Obsidian Smart Lists granular control plugin (ecosystem_pack)"})
    assert "not the researched opportunity" in off_brief_gap("Recurring Automation Scheduler for GitHub Actions", brief)
    assert off_brief_gap("Obsidian List Edit Pro", brief) == ""  # renamed, same idea
    assert off_brief_gap("Smart Plugin Pack", brief)  # form words alone never tie a title to the research
    assert off_brief_gap("Anything", None) == ""  # no brief: the gate postpones on its own


def test_empty_text_has_only_a_title_sentence() -> None:
    item = MarketSignalItem(source="pain_search", title="Ask HN: x", url="https://news.ycombinator.com/item?id=6")
    assert list(item.sentences()) == ["hn-6#t"]
    assert sentence_spans("   ") == []


# --- demand gate -------------------------------------------------------------------------------------------

def test_valid_sentence_ids_are_accepted_and_avc_fills_the_exact_text() -> None:
    record, gap = _check(
        # any quote or url the model adds is ignored: the text and URL come from the record
        _claim("hn-101", "s2", quote="Invented words", url="https://evil.example/x"),
        {"source_id": "[hn-102]", "sentence_id": "[hn-102#s1]", "why_unmet_need": "states a pain",
         "demand_type": " recurring_workaround "},
    )
    # provenance passes (checked below); "for that?" names no problem on its own, so source qualification rejects
    # it before any comparison (7H.3; product fit did in 7H.1b), and the second source is then not worth a call
    assert gap == "needs 2+ sources by distinct authors that each state their own open problem, has 0"
    assert _reasons(record) == ["source qualification: has no words copied from the sentence showing its author has "
                                "the problem",
                                "source qualification: not reached"]
    first, second = [{k: v for k, v in q.items() if k not in ("reason", "qualification")}
                     for q in record["unverified"]["pain_quotes"]]
    # AVC-scraped provenance is populated at creation (evidence_id/retrieved_at
    # are real values, asserted by shape; the rest of the record is exact)
    assert first.pop("evidence_id").startswith("ev-")
    assert first.pop("retrieved_at") is not None
    assert first == {
        "source_id": "hn-101",
        "sentence_id": "hn-101#s2",
        "quote": "Is there a simple tool for that?",
        "field": "summary",
        "start": 48,
        "end": 80,
        "url": "https://news.ycombinator.com/item?id=101",
        "title": "Ask HN: post hn-101",
        "author": "user-hn-101",
        "domain": "news.ycombinator.com",
        "source": "pain_search",
        "synthetic": False,
        "need_claim_unverified": "states a pain",
        "demand_type_unverified": "unresolved_problem",
        # vNext Batch 0 provenance carried on every gate quote
        "origin": "avc_researcher",
        "created_at": None,
    }
    assert POSTS["hn-101"][48:80] == first["quote"]
    assert second["sentence_id"] == "hn-102#s1" and second["quote"] == POSTS["hn-102"]


def test_title_sentence_can_be_cited() -> None:
    digest = _digest()
    digest.items[0].title = "Ask HN: Is there a tool for unpaid invoices?"
    record, _ = _check(_claim("hn-101", "t"), digest=digest)
    assert record["verified"]["pain_quotes"][0]["quote"] == "Ask HN: Is there a tool for unpaid invoices?"
    assert record["verified"]["pain_quotes"][0]["field"] == "title"


def test_invented_urls_and_unknown_source_ids_are_rejected() -> None:
    record, gap = _check(
        {"source_id": "https://news.ycombinator.com/item?id=101", "sentence_id": "hn-101#s1", "why_unmet_need": "x"},
        {"source_id": "hn-101", "sentence_id": "https://news.ycombinator.com/item?id=101", "why_unmet_need": "x"},
        _claim("hn-999"),
        {"source_id": "", "sentence_id": "hn-102#s1", "why_unmet_need": "x"},
    )
    assert _reasons(record) == [UNKNOWN, "sentence id does not belong to the cited source", UNKNOWN, UNKNOWN]
    assert "has 0 of 4" in gap


def test_invalid_sentence_ids_are_rejected() -> None:
    record, gap = _check(
        _claim("hn-101", "s9"),
        _claim("hn-101", "x"),
        {"source_id": "hn-101", "sentence_id": "s1", "why_unmet_need": "bare local id"},
        {"source_id": "hn-101", "sentence_id": "", "why_unmet_need": "none"},
    )
    assert _reasons(record) == [
        "unknown sentence id for this source",
        "unknown sentence id for this source",
        "sentence id does not belong to the cited source",
        "no sentence id",
    ]
    assert "has 0 of 4" in gap


def test_sentence_attributed_to_the_wrong_source_is_rejected() -> None:
    record, gap = _check(
        {"source_id": "hn-101", "sentence_id": "hn-102#s1", "why_unmet_need": "x"},
        {"source_id": "hn-102", "sentence_id": "hn-101#s2", "why_unmet_need": "x"},
    )
    assert _reasons(record) == ["sentence id does not belong to the cited source"] * 2
    assert "has 0 of 2" in gap


def test_a_sentence_id_written_as_the_source_id_still_names_its_record() -> None:
    # Qwen4, 2026-12-23: three real posts were thrown out as "unknown source id"
    record, _ = _check(
        {**_claim("hn-101"), "source_id": "hn-101#s1"},
        {**_claim("hn-102"), "source_id": "[hn-102#s1]"},
    )
    assert [q["source_id"] for q in record["verified"]["pain_quotes"]] == ["hn-101", "hn-102"]
    record, gap = _check({**_claim("hn-102"), "source_id": "hn-101#s1"}, {**_claim("hn-999"), "source_id": "hn-999#s1"})
    assert _reasons(record) == ["sentence id does not belong to the cited source", UNKNOWN]
    assert "has 0 of 2" in gap


def test_claims_without_an_explanation_or_too_short_are_rejected() -> None:
    short = _digest(posts={"hn-301": "Thanks. Would pay for an app that sends polite invoice reminders."})
    record, gap = _check(_claim("hn-301", "s1"), _claim("hn-301", "s2", why="  "), digest=short)
    assert _reasons(record) == ["sentence shorter than 20 characters", "no explanation of the unmet need"]
    assert "has 0 of 2" in gap


def test_records_from_other_sources_or_unfetched_pages_cannot_count() -> None:
    digest = _digest(posts={"hn-101": POSTS["hn-101"]})
    # a trending Show HN item is fetched, but it is not a pain_search record
    digest.items.append(
        MarketSignalItem(source="hacker_news", title="Show HN", url="https://news.ycombinator.com/item?id=555",
                         summary=POSTS["hn-102"])
    )
    record, gap = _check(_claim("hn-101"), _claim("hn-555"), _claim("hn-103"), digest=digest)  # 103: never fetched
    assert _reasons(record) == [UNKNOWN, UNKNOWN]
    assert "has 1 of 3" in gap


def test_failed_source_fetch_cannot_count() -> None:
    record, gap = _check(_claim("hn-101"), _claim("hn-102"), _claim("hn-103"), digest=_digest("unavailable"))
    assert gap == "demand research unavailable this sprint"
    assert record["verified"]["pain_quotes"] == []


def test_duplicate_claims_cannot_satisfy_the_threshold() -> None:
    record, gap = _check(_claim("hn-101", "s1"), _claim("hn-101", "s1"), _claim("hn-101", "s2"))
    assert _reasons(record) == ["duplicate: this source is already counted"] * 2
    assert gap.startswith("needs 2+") and "has 1 of 3" in gap

    copied = "I keep losing track of which clients have paid."
    record, gap = _check(_claim("hn-201"), _claim("hn-202"), digest=_digest(posts={"hn-201": copied, "hn-202": copied}))
    # 7H.3: a sentence found in two records counts in neither (its author is unclear); was: the first counted
    assert _reasons(record) == ["cited sentence also appears in another fetched record: its author is unclear"] * 2
    assert "has 0 of 2" in gap


def test_synthetic_records_never_pass_the_production_gate() -> None:
    digest = MockMarketResearchScraper().gather_digest()
    brief = MockLLMClient(preferred_venture_type="digital_product").generate_structured(
        system_instruction="", prompt="", response_model=ResearchBrief
    )
    record, gap = verify_demand_evidence(brief, digest, _verified, judge_problem=_same)
    assert _reasons(record) == ["synthetic test record, not market evidence"] * 2
    assert "has 0 of 2" in gap
    # offline mock runs may use them, and every counted sentence keeps its synthetic label
    record, gap = verify_demand_evidence(brief, digest, _verified, judge_problem=_same, allow_synthetic=True, **FIT)
    assert gap == ""
    assert all(q["synthetic"] for q in record["verified"]["pain_quotes"])
    assert all("SYNTHETIC" in i.summary for i in digest.items)


class _ProductionLLM:
    """Not a MockLLMClient, so the orchestrator applies the production gate; answers come from the mock."""

    def __init__(self) -> None:
        self._mock = MockLLMClient(preferred_venture_type="digital_product")

    def __getattr__(self, name):
        return getattr(self._mock, name)


def test_sprint_with_only_synthetic_evidence_is_postponed(tmp_path: Path) -> None:
    store, orch = _orch(tmp_path, MockLLMClient(preferred_venture_type="digital_product"))
    assert isinstance(orch.scraper, MockMarketResearchScraper)
    orch.llm = _ProductionLLM()
    sprint = orch.run_sprint()
    assert sprint.outcome_summary.startswith("Postponed launch")
    assert store.load_ventures() == []
    [opp] = store.load_opportunities()
    assert _reasons(opp.evidence) == ["synthetic test record, not market evidence"] * 2


def test_bare_string_and_old_quote_claims_are_rejected_without_their_text() -> None:
    brief = _brief('"Is there a simple tool for that?" (https://news.ycombinator.com/item?id=101)',
                   {"source_id": "hn-101", "quote": "Is there a simple tool for that?"})
    assert [c.sentence_id for c in brief.pain_quotes] == ["", ""]
    record, gap = verify_demand_evidence(brief, _digest(), _verified, judge_problem=_same)
    assert _reasons(record) == [UNKNOWN, "no sentence id"]
    assert "has 0 of 2" in gap


def test_launch_posts_list_verified_record_threads(tmp_path: Path) -> None:
    store, orch = _orch(tmp_path, MockLLMClient())
    venture = VentureRecord(
        venture_id="v10", title="Product v10", venture_type=VentureType.DIGITAL_PRODUCT,
        demo_url="https://example.github.io/demo/",
    )
    record, _ = _check(_claim("hn-101", "s2"))
    venture.metadata["demand_evidence"] = record
    orch._request_launch_posts(venture)
    [req] = store.load_human_requests()
    assert "Is there a simple tool for that? (https://news.ycombinator.com/item?id=101)" in req.instructions


# --- prompts and retrieval ---------------------------------------------------------------------------------

def test_prompts_show_sentence_ids_and_the_brief_step_gets_the_cited_records() -> None:
    digest = _digest()
    assert ("- [hn-101#t] Ask HN: post hn-101 [hn-101#s1] I keep losing track of which clients have paid. "
            "[hn-101#s2] Is there a simple tool for that? (https://news.ycombinator.com/item?id=101)") in digest.to_prompt_text()
    cited = digest.evidence_prompt_text(cited_in="notes cite [hn-103#s1] only")
    # the cited record comes first; the others follow so the brief can still reach independent sources
    assert [line.split("#")[0] for line in cited.splitlines()] == ["[hn-103", "[hn-102", "[hn-101"]  # would-pay pre-scores first
    assert digest.evidence_prompt_text(cited_in="no ids").count("\n") == 2  # none cited: all records


def test_prompt_shows_whole_sentences_only() -> None:
    long = " ".join(f"Sentence number {n} is here." for n in range(60))
    text = _digest(posts={"hn-401": long}).items[0].indexed_text(max_chars=100)
    # title (19) + 3 sentences (24 each) = 91 chars; a 4th would pass 100, so it is left out, never cut
    assert text.endswith("[hn-401#s3] Sentence number 2 is here.")


def test_same_post_from_several_queries_is_one_record_that_keeps_every_query() -> None:
    hit = {"objectID": "7", "title": "Ask HN: Is there a tool for X?", "story_text": "I need X."}

    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.host == "hn.algolia.com" and "query=" in str(request.url):
            return httpx.Response(200, json={"hits": [hit]})
        return httpx.Response(404)

    digest = MarketResearchScraper(transport=httpx.MockTransport(answer)).gather_digest()
    [record] = [i for i in digest.items if i.source == "pain_search"]
    assert [t for t in record.tags if t.startswith("query:")] == [
        "query:is there a tool", "query:is there an app", "query:would pay for", "query:looking for a tool",
        "query:wish there was",
    ]


def _verified_ids(record) -> list[str]:
    return [q["sentence_id"] for q in record["verified"]["pain_quotes"]]


def _thread_digest(posts: dict[str, tuple[str, str]]) -> LiveMarketDigest:
    """sid -> (text, thread story id or ""): a thread starter is a titled post, a reply is title-less and tagged."""
    return LiveMarketDigest(source_status={"pain_search": "ok"}, items=[
        MarketSignalItem(source="pain_search", title="" if thread else f"Ask HN: post {sid}", summary=text,
                         url=f"https://news.ycombinator.com/item?id={sid[3:]}", author=f"user-{sid}",
                         tags=["comment", f"query:thread hn-{thread}"] if thread else ["ask_hn"])
        for sid, (text, thread) in posts.items()])


def test_short_sentence_inside_anothers_longer_sentence_is_not_a_copy() -> None:
    # 7H.8: two people in different threads both wrote "I want to learn driving"; a short common phrase is not copied
    posts = {"hn-201": "I want to learn driving.", "hn-202": "I enjoy transit, but I want to learn driving."}
    record, _ = _check(_claim("hn-201"), _claim("hn-202"), digest=_digest(posts=posts))
    assert "hn-201#s1" in _verified_ids(record)
    # 6 words is still short; 7 words found inside another sentence is a copy again
    six = {"hn-201": "I really want to learn driving.", "hn-202": "Sure, but I really want to learn driving."}
    record, _ = _check(_claim("hn-201"), _claim("hn-202"), digest=_digest(posts=six))
    assert "hn-201#s1" in _verified_ids(record)
    seven = {"hn-201": "I really want to learn driving now.", "hn-202": "Sure, but I really want to learn driving now."}
    record, _ = _check(_claim("hn-201"), _claim("hn-202"), digest=_digest(posts=seven))
    assert "hn-201#s1" not in _verified_ids(record)
    # an exact copy still counts in neither record, however short
    record, gap = _check(_claim("hn-201"), _claim("hn-202"),
                         digest=_digest(posts={"hn-201": "I want to learn driving.", "hn-202": "I want to learn driving."}))
    assert _reasons(record) == ["cited sentence also appears in another fetched record: its author is unclear"] * 2


def test_reply_quoting_the_thread_starter_without_a_quote_mark_never_adds_an_author() -> None:
    # 7H.8 review: inside one thread a reply often repeats the post it answers without '>'
    short = _thread_digest({"hn-301": ("I cannot export my invoices.", ""),
                            "hn-302": ('He said "I cannot export my invoices." Have you tried a CSV?', "301")})
    record, gap = _check(_claim("hn-301"), _claim("hn-302"), digest=short)
    assert len(_verified_ids(record)) <= 1 and gap.startswith("needs 2+")
    long = _thread_digest({"hn-401": ("My exported invoices never open in the accounting app.", ""),
                           "hn-402": ("Same: my exported invoices never open in the accounting app.", "401")})
    record, gap = _check(_claim("hn-401"), _claim("hn-402"), digest=long)
    assert _verified_ids(record) == [] and gap.startswith("needs 2+")
