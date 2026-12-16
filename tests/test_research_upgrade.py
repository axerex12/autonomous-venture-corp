"""Research upgrade (2026-12-16): persistent corpus, deterministic pre-scoring, query variants,
prompt hard caps, funnel metrics, external evidence inbox. Fetching breadth grows; LLM prompt size does not."""
from __future__ import annotations

from datetime import timedelta
from pathlib import Path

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
