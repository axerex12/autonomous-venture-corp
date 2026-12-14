"""Read-only live probe for pile-on market research (no LLM, no state writes)."""

from __future__ import annotations

import sys
import time
from collections import Counter
from pathlib import Path
from typing import Dict, List

import httpx

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from avc.research import (  # noqa: E402
    MarketResearchScraper,
    MarketSignalItem,
    normalize_author,
    record_disqualifier,
    states_need,
    thread_id_of,
)


class _CountingTransport(httpx.BaseTransport):
    def __init__(self) -> None:
        self._inner = httpx.HTTPTransport()
        self.total_requests = 0
        self.by_host: Counter[str] = Counter()
        self.github_searches = 0
        self.github_comments = 0

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        self.total_requests += 1
        host = request.url.host or "unknown"
        self.by_host[host] += 1
        if host == "api.github.com":
            if request.url.path == "/search/issues":
                self.github_searches += 1
            elif request.url.path.endswith("/comments"):
                self.github_comments += 1
        return self._inner.handle_request(request)

    def close(self) -> None:
        self._inner.close()


def _author_states_need(item: MarketSignalItem) -> bool:
    if record_disqualifier(item):
        return False
    return any(states_need(str(s["text"])) for s in item.sentences().values())


def main() -> int:
    transport = _CountingTransport()
    scraper = MarketResearchScraper(transport=transport)
    t0 = time.monotonic()
    try:
        digest = scraper.gather_digest()
    finally:
        transport.close()
    elapsed = time.monotonic() - t0

    pain_records = [i for i in digest.items if i.source == "pain_search"]
    by_thread: Dict[str, List[MarketSignalItem]] = {}
    for rec in pain_records:
        tid = thread_id_of(rec)
        if tid:
            by_thread.setdefault(tid, []).append(rec)

    rows = []
    for tid, group in by_thread.items():
        authors = {normalize_author(r.author) for r in group if normalize_author(r.author)}
        need_authors = {normalize_author(r.author) for r in group if normalize_author(r.author) and _author_states_need(r)}
        opener = next((r for r in group if r.title), group[0])
        rows.append((len(need_authors), len(authors), len(group), tid, opener.title))

    rows.sort(key=lambda r: (-r[0], -r[1], -r[2], r[3]))
    multi_author = [r for r in rows if r[1] >= 2]
    multi_need = [r for r in rows if r[0] >= 2]

    print(f"Elapsed: {elapsed:.2f}s | Total HTTP requests: {transport.total_requests}")
    print(f"GitHub search/issues: {transport.github_searches} | GitHub comments: {transport.github_comments}")
    print("Requests by host:")
    for host, count in transport.by_host.most_common():
        print(f"  {host}: {count}")
    print("\nSource status:")
    for name, status in digest.source_status.items():
        err = scraper.partial_errors.get(name) or ([digest.sources_failed[name]] if name in digest.sources_failed else [])
        suffix = f" ({err[0][:100]})" if err else ""
        print(f"  {name}: {status}{suffix}")

    print(f"\nMulti-author threads ({len(multi_author)} total, {len(multi_need)} with 2+ distinct authors stating a need):")
    for need_n, auth_n, post_n, tid, title in multi_author:
        print(f"  [{tid}] authors={auth_n} need_authors={need_n} posts={post_n} | {title[:80]}")

    print(
        f"\nTotals: pain_records={len(pain_records)}, threads={len(by_thread)}, "
        f"threads_2plus_authors={len(multi_author)}, threads_2plus_need_authors={len(multi_need)}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
