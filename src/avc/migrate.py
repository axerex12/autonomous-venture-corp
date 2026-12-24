"""Moves the old version's state/ and docs/ to the new one, once, at the first sprint after the switch."""

from __future__ import annotations

import json
import logging
import shutil
from pathlib import Path
from typing import Any

from avc.book import Book, Project, slugify

logger = logging.getLogger(__name__)

OLD_FILES = ("actual_outcomes.json", "audit_log.jsonl", "company_config.json", "company_state.json", "external_evidence.example.json",
             "external_evidence.json", "human_requests.json", "opportunities.json", "playbook.json", "predictions.json", "provider_health.json",
             "research_corpus.json", "research_funnel.json", "routing_metrics.json", "self_improvements.json", "source_reliability.json",
             "sprint_checkpoints.json", "venture_outcomes.json", "ventures.json", "watchlist.json", "gpu_queue.json", "autonomy_jobs.json")


def _read(path: Path, empty: Any) -> Any:
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else empty


def migrate(state: Path, docs: Path) -> bool:
    """Keeps every sale, every product that a customer may have bought, and the owner's settings. The old sprint
    records and gate files go; git history still has them. Returns whether there was anything to move."""
    if (state / "studio.json").is_file() or not (state / "company_state.json").is_file():
        return False
    old = _read(state / "company_state.json", {})
    book = Book(state)
    book.studio.sprints = int(old.get("sprint_count") or 0)
    book.studio.paused = bool(old.get("paused"))
    book.studio.telegram_offset = int(old.get("telegram_update_offset") or 0)
    names = {}
    for v in _read(state / "ventures.json", []):
        meta, spec = v.get("metadata") or {}, v.get("spec") or {}
        p = Project(slug=slugify(v.get("slug") or v["title"]), title=v["title"], text=v.get("thesis") or spec.get("tagline") or "",
                    price_cents=int(v.get("price_cents") or 0), made_by=["the studio before"])
        names[v["venture_id"]] = p.slug
        sold = bool(v.get("external_id")) and not v.get("dry_run", False) and "dry" not in str(v.get("external_id"))
        if sold:  # it is in the real shop: its numbers are needed to book its sales and to keep its buyers' downloads
            p.shop = {"product": v["external_id"], "attached": True, "old_venture": v["venture_id"]}
            p.status, p.url, p.works = "listed", v.get("published_url") or "", True
            p.online = {"title": p.title, "text": p.text, "price_cents": p.price_cents}
        p.log(f"made by an earlier version of the studio; it was {v.get('status')}")
        before, after = state / "artifacts" / v["venture_id"], state / "artifacts" / p.slug
        if before.is_dir() and not after.exists():
            product = [f for f in before.iterdir() if not f.name.startswith((".", "publish_state", "polar_")) and f.name != "bundle.zip"]
            (after / "product").mkdir(parents=True)
            for item in product:
                shutil.move(str(item), str(after / "product" / item.name))
            shutil.rmtree(before)
            for stored in (state / "artifacts").glob(f"{v['venture_id']}.zip*"):
                stored.unlink()
            book.projects.append(p)
        elif sold:
            book.projects.append(p)
    ledger = _read(state / "ledger.json", [])
    for e in ledger if isinstance(ledger, list) else ledger.get("entries", []):
        kind = str(e.get("entry_type") or e.get("type") or e.get("kind") or "").lower()
        if "revenue" in kind and not e.get("simulated"):
            key = str(e.get("external_ref") or e.get("entry_id") or e.get("id")).removeprefix("polar_order_")
            book.add_sale(key, names.get(e.get("venture_id"), ""), int(e.get("amount_cents") or 0), "usd", str(e.get("created_at") or e.get("timestamp") or ""))
    book.save()
    for name in OLD_FILES:  # ledger.json stays: it is a money record
        (state / name).unlink(missing_ok=True)
    for folder in (state / "sprints", docs / "probes", docs / "data"):
        shutil.rmtree(folder, ignore_errors=True)
    logger.info("moved the old state: %d projects, %d sales", len(book.projects), len(book.sales))
    return True
