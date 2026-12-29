"""What the studio remembers: the team, its projects, talks, sales and requests. Plain JSON files in state/."""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field

from avc import protected
from avc.memory import Memory

WEBSITE = "website"  # the project that is the studio's own website


def now() -> datetime:
    return datetime.now(timezone.utc)


def day(when: Optional[datetime] = None) -> str:
    return (when or now()).strftime("%Y-%m-%d")


def ago(when: str) -> str:
    """How long ago, in words; "" when it is not known."""
    try:
        then = datetime.fromisoformat(when)
    except ValueError:
        return ""
    hours = (now() - (then if then.tzinfo else then.replace(tzinfo=timezone.utc))).total_seconds() / 3600
    return "less than an hour" if hours < 1 else f"{hours:.0f} hours" if hours < 48 else f"{hours / 24:.0f} days"


class Agent(BaseModel):
    name: str
    about: str = ""  # in the agent's own words; how it starts is only a way of thinking, and it can change it
    notes: List[str] = Field(default_factory=list)
    joined: str = Field(default_factory=day)
    look: Dict[str, str] = Field(default_factory=dict)  # see avatar.py; the agent chooses it
    names: List[str] = Field(default_factory=list)  # what it was called before
    next_name: str = ""  # chosen this sprint; a plan and its votes go by name, so it starts after the sprint


class Project(BaseModel):
    slug: str
    title: str
    names: List[str] = Field(default_factory=list)  # what it was called before; the others may still use that
    text: str = ""  # what the listing says
    price_cents: int = 0
    online: Dict[str, Any] = Field(default_factory=dict)  # title, text and price as they were published; the ones above can be a draft
    status: str = "making"  # making -> checked -> listed -> retired
    made_by: List[str] = Field(default_factory=list)
    history: List[str] = Field(default_factory=list)
    check: Dict[str, Any] = Field(default_factory=dict)  # the last buyer check: by, works, honest, says, digest, at
    digest: str = ""  # of the version that is online
    sold_at: int = -1  # the price it is online with; -1: not known
    built_with: str = ""  # the model that made the newest version; another one checks it when there is one
    shop: Dict[str, Any] = Field(default_factory=dict)  # what the shop calls it; kept for ever, buyers depend on it
    url: str = ""
    copy_of: str = ""  # the older thing this one is nearly the same as
    works: bool = False  # as the program last saw it online
    practice: bool = False  # listed in a practice sprint: nothing is really online
    visits: int = 0
    started: str = Field(default_factory=day)
    listed: str = ""

    @property
    def public(self) -> Dict[str, Any]:
        """What strangers may read about it: never a draft that nobody checked."""
        return self.online if self.status == "listed" and self.online else {"title": self.title, "text": self.text, "price_cents": self.price_cents}

    def log(self, what: str) -> None:
        self.history.append(f"{day()}: {what[:300]}")
        del self.history[:-30]


class Request(BaseModel):
    id: str
    who: str
    title: str
    text: str
    at: str = Field(default_factory=day)
    status: str = "open"  # open, yes, no
    answer: str = ""


class Studio(BaseModel):
    name: str = ""
    team: List[Agent] = Field(default_factory=list)
    diary: List[str] = Field(default_factory=list)
    sprints: int = 0
    last_sprint: str = ""
    paused: bool = False
    telegram_offset: int = 0
    # what the agents set themselves, together, inside the bounds of protected.py
    settings: Dict[str, int] = Field(default_factory=lambda: {"minutes": 40, "messages": 40, "desk": 10, "words": 100})
    models: Dict[str, str] = Field(default_factory=dict)  # which model does which job; empty = the first that answers
    purpose: str = ""  # what they said the next sprint is for
    took: Dict[str, float] = Field(default_factory=dict)  # seconds that things took lately


FIRST_TEAM = [
    # how they think and talk, never what they like: they need to differ, or four copies of one model just nod
    Agent(name="Mira", about="I notice how a thing feels to the person using it, and I say so plainly."),
    Agent(name="Tove", about="I doubt first. I ask what would go wrong, and I change my mind when the answer is good."),
    Agent(name="Jules", about="I follow odd thoughts and build on what others say. I think out loud."),
    Agent(name="Okko", about="I like to know things. I look something up before I believe it, also when I said it myself."),
]


def write_json(path: Path, data: Any) -> None:
    """Whole or not at all: a crash never leaves half a file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp_")
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
        f.write(protected.hide_keys(json.dumps(data, indent=2, ensure_ascii=False)) + "\n")
    for attempt in range(6):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:  # Windows: a virus scanner or viewer has it open for a moment
            if attempt == 5:
                raise
            time.sleep(0.1 * (attempt + 1))


def slugify(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:50].strip("-") or "project"


def spelled(name: str) -> str:
    """A pattern for a name in a text: "table-editor" is also the table editor."""
    return r"[\s_-]+".join(map(re.escape, re.split(r"[\s_-]+", name)))


class Book:
    def __init__(self, state: Path) -> None:
        self.dir = Path(state)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.studio = Studio.model_validate(self._read("studio.json", {}))
        if not self.studio.team:
            self.studio.team = [a.model_copy(deep=True) for a in FIRST_TEAM]
        self.projects = [Project.model_validate(p) for p in self._read("projects.json", [])]
        self.models: Dict[str, Any] = self._read("models.json", {})  # how each model did in the trials
        self.memory = Memory(self.dir)
        for agent in self.studio.team:  # until 2026-12-23 every agent kept its own last few
            for note in agent.notes:
                self.memory.add(agent.name, note)
            agent.notes = []
        self.requests = [Request.model_validate(r) for r in self._read("requests.json", [])]

    def _read(self, name: str, empty: Any) -> Any:
        path = self.dir / name
        # a broken file stops the sprint: starting empty would overwrite the only record of products and buyers
        return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else empty

    def save(self) -> None:
        write_json(self.dir / "studio.json", self.studio.model_dump())
        write_json(self.dir / "projects.json", [p.model_dump() for p in self.projects])
        write_json(self.dir / "notes.json", self.memory.notes)
        write_json(self.dir / "handbook.json", self.memory.handbook)
        write_json(self.dir / "lessons.json", self.memory.lessons)
        write_json(self.dir / "requests.json", [r.model_dump() for r in self.requests])

    def rename(self, agent: Agent) -> None:
        """The agent gets the name it chose, and everything that is kept under the old one goes along."""
        old, agent.name, agent.next_name = agent.name, agent.next_name, ""
        agent.names = [n for n in (*agent.names, old) if n != agent.name]
        for kept in (*self.memory.notes, *self.memory.lessons):
            kept["who"] = agent.name if kept["who"] == old else kept["who"]
        for p in self.projects:
            p.made_by = [agent.name if who == old else who for who in p.made_by]
            if p.check.get("by") == old:
                p.check["by"] = agent.name
        for r in self.requests:
            r.who = agent.name if r.who == old else r.who

    # -- projects -----------------------------------------------------------------------------------------------
    def folder(self, project: Project) -> Path:
        return self.dir / "artifacts" / project.slug

    def files(self, project: Project) -> List[Path]:
        folder = self.folder(project)
        return sorted(p for p in folder.rglob("*") if p.is_file()) if folder.is_dir() else []

    def find(self, title: str) -> Optional[Project]:
        want = slugify(title)
        if want in ("our-website", "the-website", "studio-website", "own-website", WEBSITE):
            want = WEBSITE
        return next((p for p in self.projects if p.slug == want or slugify(p.title) == want), None) or \
            next((p for p in self.projects if want in map(slugify, p.names)), None)

    def named(self, words: str) -> List[Project]:
        """The projects that are named in a text, by their names as whole words, the first one first."""
        found = []
        for p in self.projects:
            name = "|".join(map(spelled, [p.title, *p.names])) + (r"|(?:our |the |studio'?s? )?(?:website|home ?page|landing page|front page)" if p.slug == WEBSITE else "")
            if p.status != "retired" and (m := re.search(rf"(?i)(?<!\w)(?:{name})(?!\w)", words)):
                found.append((m.start(), -len(m.group()), p))
        return [f[2] for f in sorted(found, key=lambda f: f[:2])]

    def like(self, title: str) -> List[str]:
        """Other projects whose name begins the same way: "Lamp" and "Lamp: the big one"."""
        head = lambda t: slugify(re.split(r"\s+[-\u2013\u2014|]\s+|:\s", t)[0])  # noqa: E731
        return [p.title for p in self.projects if p.title != title and p.status != "retired" and head(p.title) == head(title)]

    def start(self, title: str, who: str) -> Project:
        title = " ".join(title.split())[:80]
        slug = WEBSITE if slugify(title) in ("our-website", "the-website", "studio-website", "own-website", WEBSITE) else slugify(title)
        project = Project(slug=slug, title=title, made_by=[who])
        project.log(f"{who} started it")
        self.projects.append(project)
        return project

    def digest(self, project: Project) -> str:
        """Changes when anything a buyer gets or reads changes, so an old check never covers a new version."""
        h = hashlib.sha256(f"{project.title}\0{project.text}\0{project.price_cents}".encode())
        for path in self.files(project):
            if path.is_relative_to(self.folder(project) / "post"):  # pictures for posts are no part of the thing
                continue
            h.update(path.relative_to(self.folder(project)).as_posix().encode() + b"\0" + path.read_bytes())
        return h.hexdigest()[:16]

    # -- money: only ever added to ------------------------------------------------------------------------------
    @property
    def sales(self) -> List[Dict[str, Any]]:
        path = self.dir / "sales.jsonl"
        lines = path.read_text(encoding="utf-8").splitlines() if path.is_file() else []
        return [json.loads(line) for line in lines if line.strip()]

    def add_sale(self, key: str, slug: str, cents: int, currency: str, at: str = "", source: str = "", fee: int = 0) -> bool:
        """One line per payment (or refund, below zero, or dispute, only a fee). The same one twice is ignored."""
        if cents == 0 and fee == 0 or any(s["key"] == key for s in self.sales):
            return False
        with (self.dir / "sales.jsonl").open("a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps({"key": key, "project": slug, "cents": cents, "currency": currency, "at": at or now().isoformat(),
                                **({"from": source} if source else {}), **({"fee": fee} if fee else {})}) + "\n")
        return True

    def earned(self, slug: Optional[str] = None) -> int:
        return sum(s["cents"] for s in self.sales if slug is None or s["project"] == slug)

    def left(self, slug: str) -> int:
        """What is left of a thing's payments after refunds and what the shop keeps."""
        return sum(s["cents"] - (s["fee"] if "fee" in s else protected.fee(s["cents"])) for s in self.sales if s["project"] == slug)

    def words(self, project: Project) -> str:
        """Everything a visitor gets, as one text, to see how much two things are alike."""
        parts = [p.read_text(encoding="utf-8", errors="replace") for p in self.files(project) if p.suffix in (".html", ".js", ".css", ".md", ".txt", ".csv", ".svg") and p.is_relative_to(self.folder(project) / "product")]
        return "\n".join(parts)

    def find_copies(self) -> None:
        """Which things are nearly the same as an older one; those do not count."""
        out = [p for p in self.projects if p.status == "listed" and p.slug != WEBSITE]
        texts = {p.slug: (p.text, self.words(p)) for p in out}
        for i, p in enumerate(out):
            p.copy_of = next((q.title for q in out[:i] if not q.copy_of and protected.alike(texts[p.slug], texts[q.slug])), "")

    def score(self) -> Dict[str, int]:
        return protected.score(self.projects, self.sales)

    # -- talks --------------------------------------------------------------------------------------------------
    def save_talk(self, sprint: str, talk: List[Dict[str, Any]], **about: Any) -> None:
        write_json(self.dir / "talks" / f"{sprint}.json", {"sprint": sprint, **about, "talk": talk})

    def talks(self, last: int = 1000) -> List[Dict[str, Any]]:
        files = sorted((self.dir / "talks").glob("*.json"))[-last:]
        return [json.loads(f.read_text(encoding="utf-8")) for f in files]

    def recall(self, words: str, about: str = "") -> str:
        """Search everything the studio knows: notes, handbook, old talks, the diary and what happened to each project."""
        extra = [(f"{t['sprint'][:8]} {m['who']}", m["text"]) for t in self.talks() for m in t["talk"]]
        extra += [("diary", d) for d in self.studio.diary] + [(f'project "{p.title}"', h) for p in self.projects for h in p.history]
        return self.memory.search(words, extra, about)
