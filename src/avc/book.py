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

WEBSITE = "website"  # the project that is the studio's own website


def now() -> datetime:
    return datetime.now(timezone.utc)


def day(when: Optional[datetime] = None) -> str:
    return (when or now()).strftime("%Y-%m-%d")


class Agent(BaseModel):
    name: str
    about: str = ""  # in the agent's own words; how it starts is only a way of thinking, and it can change it
    notes: List[str] = Field(default_factory=list)
    joined: str = Field(default_factory=day)


class Project(BaseModel):
    slug: str
    title: str
    text: str = ""  # what the listing says
    price_cents: int = 0
    status: str = "making"  # making -> checked -> listed -> retired
    made_by: List[str] = Field(default_factory=list)
    history: List[str] = Field(default_factory=list)
    check: Dict[str, Any] = Field(default_factory=dict)  # the last buyer check: by, works, honest, says, digest, at
    digest: str = ""  # of the version that is online
    shop: Dict[str, Any] = Field(default_factory=dict)  # what the shop calls it; kept for ever, buyers depend on it
    url: str = ""
    works: bool = False  # as the program last saw it online
    practice: bool = False  # listed in a practice sprint: nothing is really online
    visits: int = 0
    started: str = Field(default_factory=day)
    listed: str = ""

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
        f.write(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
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


class Book:
    def __init__(self, state: Path) -> None:
        self.dir = Path(state)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.studio = Studio.model_validate(self._read("studio.json", {}))
        if not self.studio.team:
            self.studio.team = [a.model_copy(deep=True) for a in FIRST_TEAM]
        self.projects = [Project.model_validate(p) for p in self._read("projects.json", [])]
        self.requests = [Request.model_validate(r) for r in self._read("requests.json", [])]

    def _read(self, name: str, empty: Any) -> Any:
        path = self.dir / name
        # a broken file stops the sprint: starting empty would overwrite the only record of products and buyers
        return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else empty

    def save(self) -> None:
        write_json(self.dir / "studio.json", self.studio.model_dump())
        write_json(self.dir / "projects.json", [p.model_dump() for p in self.projects])
        write_json(self.dir / "requests.json", [r.model_dump() for r in self.requests])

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
        return next((p for p in self.projects if p.slug == want or slugify(p.title) == want), None)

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

    def add_sale(self, key: str, slug: str, cents: int, currency: str, at: str = "", source: str = "") -> bool:
        """One line per payment (or refund, below zero). The same one twice is ignored."""
        if cents == 0 or any(s["key"] == key for s in self.sales):
            return False
        with (self.dir / "sales.jsonl").open("a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps({"key": key, "project": slug, "cents": cents, "currency": currency, "at": at or now().isoformat(),
                                **({"from": source} if source else {})}) + "\n")
        return True

    def earned(self, slug: Optional[str] = None) -> int:
        return sum(s["cents"] for s in self.sales if slug is None or s["project"] == slug)

    def score(self) -> Dict[str, int]:
        return {"working": sum(p.status == "listed" and p.works for p in self.projects), "earned_cents": self.earned()}

    # -- talks --------------------------------------------------------------------------------------------------
    def save_talk(self, sprint: str, talk: List[Dict[str, Any]], **about: Any) -> None:
        write_json(self.dir / "talks" / f"{sprint}.json", {"sprint": sprint, **about, "talk": talk})

    def talks(self, last: int = 1000) -> List[Dict[str, Any]]:
        files = sorted((self.dir / "talks").glob("*.json"))[-last:]
        return [json.loads(f.read_text(encoding="utf-8")) for f in files]

    def recall(self, words: str, limit: int = 8) -> str:
        """Old messages and diary lines that share the most words with the question."""
        want = {w for w in re.findall(r"\w{4,}", words.lower())}
        found = []
        for t in self.talks():
            for m in t["talk"]:
                hits = len(want & set(re.findall(r"\w{4,}", m["text"].lower())))
                if hits:
                    found.append((hits, t["sprint"], f"{t['sprint'][:8]} {m['who']}: {m['text'][:400]}"))
        found += [(len(want & set(re.findall(r"\w{4,}", d.lower()))), "", f"diary: {d}") for d in self.studio.diary]
        found = sorted((f for f in found if f[0]), key=lambda f: (-f[0], f[1]))[:limit]
        return "\n".join(f[2] for f in found) or "Nothing about that in earlier talks."
