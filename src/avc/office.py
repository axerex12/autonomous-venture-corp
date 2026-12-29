"""What the public office page shows: the talks, the team and the projects. Never the owner's answers or unsold files."""

from __future__ import annotations

from pathlib import Path

from avc.book import WEBSITE, Book, now, write_json
from avc.pages import price

SPRINTS = 12


def write_office(book: Book, docs: Path) -> None:
    replies = [r.answer for r in book.requests if len(r.answer) > 15]
    now_called = {old: a.name for a in book.studio.team for old in a.names}
    sprints = [{"id": t["sprint"], "at": t["talk"][0]["at"] if t["talk"] else "", "talk": [
        {**{k: m[k] for k in ("at", "kind", "text")}, "who": now_called.get(m["who"], m["who"]), "looked": m.get("looked", []),
         **({"text": "(about the owner's private answer)"} if any(a in m["text"] for a in replies) else {})} for m in t["talk"]]}
        for t in book.talks(SPRINTS)]
    write_json(Path(docs) / "office" / "data.json", {
        "updated": now().isoformat(timespec="seconds"), "name": book.studio.name, "score": book.score(),
        "team": [{"name": a.name, "about": a.about, "joined": a.joined, "look": a.look, "names": a.names} for a in book.studio.team],
        "projects": [{"title": p.public["title"], "text": p.public["text"][:400], "status": p.status, "price": price(p.public["price_cents"]),
                      "path": "../" if p.slug == WEBSITE else f"../p/{p.slug}/", "check": p.check.get("says", "")[:400]} for p in book.projects],
        "diary": book.studio.diary[-20:],
        "requests": [{"title": r.title, "who": r.who, "text": r.text[:500], "status": r.status} for r in book.requests[-20:]],
        "sprints": sprints})
