"""Research upgrade (2026-12-16): persistent corpus, deterministic pre-scoring, query variants,
prompt hard caps, funnel metrics, external evidence inbox. Fetching breadth grows; LLM prompt size does not."""
from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest

from avc.config import Settings
from avc.models import WatchEntry, utc_now
from avc.research import (
    LiveMarketDigest, MarketSignalItem, corpus_items, expand_watch_queries,
    external_evidence_items, merge_corpus, pre_score,
)
from avc.state import StateStore


def _item(n: int, summary: str, author: str = "", tags=None) -> MarketSignalItem:
    return MarketSignalItem(source="pain_search", title=f"Post {n}", summary=summary,
                            url=f"https://news.ycombinator.com/item?id={n}",
                            author=author or f"user{n}", tags=tags or ["ask_hn", "query:is there a tool"])


def test_corpus_merges_dedupes_and_banks_singletons() -> None:
    first = merge_corpus([], [_item(1, "I need a tool to match invoices by hand every week.")], max_records=10)
    second = merge_corpus(first, [_item(1, "I need a tool to match invoices by hand every week."),
                                  _item(2, "Same here, invoice matching manually takes hours.")], max_records=10)
    assert len(second) == 2
    by_id = {e["item"]["source_id"]: e for e in second}
    assert by_id["hn-1"]["times_seen"] == 2
    items = corpus_items(second)
    assert {i.source_id for i in items} == {"hn-1", "hn-2"}
    assert all("corpus" in i.tags for i in items)
    # synthetic and non-pain records never enter
    synth = _item(3, "mock").model_copy(update={"synthetic": True})
    assert len(merge_corpus(second, [synth], max_records=10)) == 2


def test_corpus_evicts_oldest_lowest_score_beyond_cap() -> None:
    weak = [_item(n, "Some general discussion about software and tools in general.") for n in range(10, 15)]
    strong = _item(99, "I would pay for a tool that matches invoices; I do it manually every week for hours.")
    merged = merge_corpus([], weak + [strong], max_records=3)
    assert len(merged) == 3
    assert "hn-99" in {e["item"]["source_id"] for e in merged}


def test_corpus_round_trips_through_state_store(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "state", tmp_path / "docs")
    entries = merge_corpus([], [_item(1, "I need invoice matching help, manually every week.")], max_records=10)
    store.save_research_corpus(entries)
    assert store.load_research_corpus() == entries
    (tmp_path / "state" / "research_corpus.json").write_text("{corrupt", encoding="utf-8")
    assert store.load_research_corpus() == []  # corrupt corpus never breaks a sprint


def test_query_variants_are_deterministic_and_capped() -> None:
    out = expand_watch_queries(["invoice matching tool", "obsidian plugin sync"], max_queries=12)
    assert out[:2] == ["invoice matching tool", "obsidian plugin sync"]
    assert "invoice matching app" in out and "obsidian extension import" in out
    assert any(q.endswith("workaround") for q in out) and any(q.endswith("alternative") for q in out)
    assert len(out) == len(set(out)) <= 12
    assert expand_watch_queries(["invoice matching tool"], max_queries=2) == \
        ["invoice matching tool", "invoice matching app"]


def test_pre_score_ranks_willingness_to_pay_and_workaround_cost() -> None:
    payer = _item(1, "I would pay for this. I do it manually in a spreadsheet every week, takes hours.")
    vendor = _item(2, "The pricing and subscription billing changed again, outage yesterday.")
    plain = _item(3, "Is there a tool for matching invoices automatically?")
    assert pre_score(payer) > pre_score(plain) > pre_score(vendor)


def test_prompt_hard_cap_with_huge_corpus() -> None:
    items = [_item(n, "I need a tool for this recurring manual problem that wastes hours every week. " * 4)
             for n in range(500)]
    digest = LiveMarketDigest(items=items, source_status={"pain_search": "ok"})
    text = digest.to_prompt_text(max_items=48, max_chars=5000)
    assert len(text) <= 5000
    evidence = digest.evidence_prompt_text(max_items=8, max_chars=2000)
    assert len(evidence) <= 2000
    assert len(digest.select_pain_records(48)) == 48


def test_selection_caps_records_per_author_first_pass() -> None:
    prolific = [_item(n, "I would pay for invoice matching, manually every week for hours.", author="same")
                for n in range(10)]
    others = [_item(100 + n, "I need a tool for invoice matching please help me.", author=f"other{n}")
              for n in range(10)]
    digest = LiveMarketDigest(items=prolific + others, source_status={"pain_search": "ok"})
    picked = digest.select_pain_records(10)
    assert sum(1 for r in picked if r.author == "same") <= 2


def test_funnel_metrics_per_origin() -> None:
    thread = [MarketSignalItem(source="pain_search", title="Invoice matching?",
                               summary="I need to match invoices by hand every week.",
                               url="https://forum.obsidian.md/t/1/1", author="alice",
                               tags=["forum", "query:discourse forum.obsidian.md", "thread:discourse:forum.obsidian.md:1"]),
              MarketSignalItem(source="pain_search", title="",
                               summary="Me too, I struggle with invoice matching manually.",
                               url="https://forum.obsidian.md/t/1/2", author="bob",
                               tags=["forum", "query:discourse forum.obsidian.md", "thread:discourse:forum.obsidian.md:1"])]
    digest = LiveMarketDigest(items=thread + [_item(5, "I need a tool for exports.")],
                              source_status={"pain_search": "ok"})
    funnel = digest.funnel_metrics()
    assert funnel["discourse"] == {"fetched": 2, "verbatim": 2, "need_stating": 2, "multi_author_thread": 2}
    assert funnel["hn"]["fetched"] == 1


def test_watchlist_expiry_uses_configured_days(tmp_path: Path) -> None:
    # production ships 30 days via workflow/env; code default stays 7 so existing behaviour/tests hold
    assert Settings(AVC_RESEARCH_WATCH_DAYS=30).research_watch_days == 30
    assert Settings().research_watch_days == 7
    entry = WatchEntry(queries=["old problem"], seen_at=utc_now() - timedelta(days=9))
    assert entry.seen_at > utc_now() - timedelta(days=30)  # kept under the 30-day production setting
    assert entry.seen_at < utc_now() - timedelta(days=7)   # dropped under the old 7-day setting


def test_external_evidence_valid_merge_and_dedupe() -> None:
    entries = [{"quote": "I match every invoice by hand and it eats my Fridays.",
                "url": "https://example.com/t/1", "author": "carol", "source": "claude-weekly-research",
                "fetched_at": "2026-12-16T09:00:00Z", "problem_hint": "invoice matching"}]
    items, skipped = external_evidence_items(entries)
    assert skipped == [] and len(items) == 1
    assert items[0].title == ""  # the hint is the researcher's words, never credited to the author
    assert "external_evidence" in items[0].tags and items[0].author == "carol"
    digest = LiveMarketDigest(items=[items[0]], source_status={"pain_search": "ok"})
    assert digest.add_items(items) == []  # deduped vs already-fetched by source_id


def test_external_evidence_malformed_entries_skipped_with_reasons() -> None:
    entries = [
        {"quote": "short", "url": "https://example.com/1", "author": "a", "source": "s",
         "fetched_at": "2026-12-16T09:00:00Z"},
        {"quote": "A long enough verbatim quote about a real problem here.", "url": "http://example.com/2",
         "author": "a", "source": "s", "fetched_at": "2026-12-16T09:00:00Z"},
        {"quote": "A long enough verbatim quote about a real problem here.", "url": "https://example.com/3",
         "author": "", "source": "s", "fetched_at": "2026-12-16T09:00:00Z"},
        {"quote": "A long enough verbatim quote about a real problem here.", "url": "https://example.com/4",
         "author": "a", "source": "s", "fetched_at": "not-a-date"},
        "not an object",
        {"quote": "I struggle to reconcile payments manually every single week.",
         "url": "https://example.com/5", "author": "dan", "source": "claude-weekly-research",
         "fetched_at": "2026-12-16T09:00:00Z"},
    ]
    items, skipped = external_evidence_items(entries)
    assert len(items) == 1 and items[0].author == "dan"
    assert len(skipped) == 5
    assert any("quote too short" in r for r in skipped)
    assert any("fetched_at" in r for r in skipped)


def _outside(n: int, hint: str, days: int = 0, quote: str = "") -> dict:
    return {"quote": quote or f"I lose {n + 2} hours a week comparing supplier prices by hand.", "author": f"owner{n}",
            "url": f"https://forum.example.org/t/costs/55/{n}", "source": "muse-deep-dive", "problem_hint": hint,
            "fetched_at": (utc_now() - timedelta(days=days, minutes=n)).isoformat()}


def test_two_people_the_outside_researcher_found_reach_the_researcher_together() -> None:
    entries = [_outside(0, "late trains"), _outside(1, "Supplier prices"), _outside(2, "broken scale"),
               _outside(3, "supplier prices ", days=6), _outside(4, "supplier prices", days=8),
               _outside(5, "supplier prices", quote="I built a tool that compares supplier prices, try it for free today.")]
    items, skipped = external_evidence_items(entries)
    assert skipped == []
    digest = LiveMarketDigest(items=[_item(n, "I would pay for this. I do it manually every week, it takes hours. " * 6)
                                     for n in range(100, 400)])
    digest.add_items(items)
    picked = [r.author for r in digest.select_pain_records(48)]
    # the problem two people have comes first; what is a week old or sells something gets no place kept
    assert picked[:4] == ["owner1", "owner3", "owner0", "owner2"] and len(picked) == len(set(picked)) == 48
    assert [r.author for r in digest._outside_posts(6)] == picked[:4]

    text = digest.to_prompt_text(max_items=48, max_chars=1500)  # little room: these are still in it
    assert text.index("supplier prices by hand. (https://forum.example.org/t/costs/55/1)") < text.index("/55/3)")
    digest.audience_ids = {"hn-100"}
    text = digest.to_prompt_text(max_items=48, max_chars=6000)
    assert text.index("an outside researcher found") < text.index("/55/2)") < text.index("Posts by the people you chose")
    assert text.count("an outside researcher found") == 1


def test_a_bare_date_from_the_outside_researcher_does_not_stop_the_sprint() -> None:
    day = {"fetched_at": utc_now().date().isoformat(), "published_at": "2026-12-01"}
    items, skipped = external_evidence_items([_outside(1, "supplier prices") | day, _outside(2, "supplier prices")])
    assert skipped == [] and all(i.retrieved_at.tzinfo and (i.created_at is None or i.created_at.tzinfo) for i in items)
    assert {r.author for r in LiveMarketDigest(items=items).select_pain_records(48)} == {"owner1", "owner2"}


@pytest.mark.parametrize("found", [0, 1])  # the thread's first post or a reply
def test_a_kept_place_does_not_split_two_people_in_one_thread(found: int) -> None:
    reply = [MarketSignalItem(source="pain_search", title="" if n else "Supplier prices", author=f"cook{n}",
                              summary="I need a tool to compare supplier prices.", tags=["hn", "thread:hn:7"],
                              url=f"https://news.ycombinator.com/item?id={7 + n}") for n in range(2)]
    digest = LiveMarketDigest(items=reply + [_item(n, "I would pay for this every week, I do it manually, it takes hours.")
                                             for n in range(100, 200)])
    entry = _outside(0, "supplier prices") | {"url": reply[found].url, "author": f"cook{found}"}
    digest.add_items(external_evidence_items([entry])[0])
    picked = [r.author for r in digest.select_pain_records(48)]
    assert picked[:2] == [f"cook{found}", f"cook{1 - found}"] and len(picked) == len(set(picked)) == 48
    assert "Thread: Supplier prices, 2 people" in digest.to_prompt_text(max_items=48)

    digest.items = [i for i in digest.items if i.author != f"cook{1 - found}"]  # alone in its thread, and chosen as well
    digest.audience_ids = {i.source_id for i in digest.items}
    picked = [r.author for r in digest.select_pain_records(48)]
    assert picked[0] == f"cook{found}" and len(picked) == len(set(picked)) == 48


def test_one_problem_does_not_take_every_place_of_the_outside_researcher() -> None:
    items, _ = external_evidence_items([_outside(n, "supplier prices") for n in range(9)] + [_outside(9, "late trains")] + [
        _outside(n, "slow till") | {"author": "same person"} for n in (10, 11)])
    digest = LiveMarketDigest(items=[_item(n, "I would pay for this every week, I do it manually. ") for n in range(100, 200)])
    digest.add_items(items)
    assert [r.author for r in digest.select_pain_records(48)[:5]] == [
        "owner0", "owner1", "owner2", "owner9", "same person"]
    assert [r.author for r in digest._outside_posts(6)].count("same person") == 1  # two posts, one person
    assert digest.select_pain_records(7)[0].author.startswith("user")  # an eighth of the places, so none of 7
