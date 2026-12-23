"""What the studio knows: a handbook the agents write themselves, and every note anybody ever made, searchable and sorted by subject."""

from __future__ import annotations

import json
import math
import re
from pathlib import Path
from typing import Any, Dict, Iterable, List, Tuple

HANDBOOK_SIZE = 7000  # characters; everybody reads all of it in every message, so it has to stay short

# Only a beginning, so that the first sprint has something to change. From then on it belongs to the agents.
FIRST_HANDBOOK = {
    "How we talk": "We answer what was said to us or what we have an opinion on, not everything. We say what we really think, with a reason that has not been said yet. If something is "
                   "wrong or weak, we say so. If somebody convinced us, we say what did it. We do not repeat or praise. We agree only to what we want to spend the sprint on.",
    "How we work": "Small steps: one or two actions in a message, then we see what came of it. Complete, finished files, never placeholders. We use what we make ourselves the way "
                   "somebody would who has never seen it: the main thing from start to end, once wrong, and on a phone. We fix what bothers us. We want to be as good as what people already use."}


class Memory:
    def __init__(self, folder: Path) -> None:
        self.folder = Path(folder)
        self.notes: List[Dict[str, Any]] = self._read("notes.json", [])  # {id, at, who, about, text}
        self.handbook: Dict[str, str] = self._read("handbook.json", dict(FIRST_HANDBOOK))

    def _read(self, name: str, empty: Any) -> Any:
        path = self.folder / name
        return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else empty

    # -- notes ---------------------------------------------------------------------------------------------------
    def add(self, who: str, text: str, about: str = "", at: str = "") -> str:
        text = text.strip()[:1500]
        if not text or any(n["text"] == text for n in self.notes):
            return ""
        ident = f"n{max((int(n['id'][1:]) for n in self.notes), default=0) + 1}"
        self.notes.append({"id": ident, "at": at, "who": who, "about": " ".join(about.lower().split())[:40] or "loose", "text": text})
        return ident

    def change(self, ident: str, *, text: str = "", about: str = "", forget: bool = False) -> str:
        note = next((n for n in self.notes if n["id"] == ident.strip()), None)
        if not note:
            raise LookupError(f'there is no note "{ident}"')
        if forget:
            self.notes.remove(note)
            return f"{ident} is gone."
        note.update({**({"text": text.strip()[:1500]} if text.strip() else {}), **({"about": " ".join(about.lower().split())[:40]} if about.strip() else {})})
        return f'{ident} is now under "{note["about"]}": {note["text"][:200]}'

    def of(self, who: str, last: int = 8) -> List[str]:
        return [n["text"] for n in self.notes if n["who"] == who][-last:]

    def subjects(self) -> str:
        count: Dict[str, int] = {}
        for n in self.notes:
            count[n["about"]] = count.get(n["about"], 0) + 1
        return ", ".join(f"{k} ({v})" for k, v in sorted(count.items(), key=lambda c: -c[1])[:30])

    def search(self, words: str, extra: Iterable[Tuple[str, str]] = (), about: str = "", limit: int = 10) -> str:
        """Notes, the handbook and `extra` (where it is from, text) that fit the words best. Rare words weigh more. No words: a whole subject."""
        about = " ".join(about.lower().split())
        found = [(f"{n['id']} {n['at'][:10]} {n['who']}, about {n['about']}", n["text"]) for n in self.notes if not about or n["about"] == about]
        if not words.strip():
            return "\n".join(f"{where}: {text}" for where, text in found[-25:]) or "There are no notes about that."
        found += [] if about else [*((f"handbook, {k}", v) for k, v in self.handbook.items()), *extra]
        split = [(where, text, set(re.findall(r"\w{3,}", f"{where} {text}".lower()))) for where, text in found]
        want = set(re.findall(r"\w{3,}", words.lower()))
        weight = {w: math.log(1 + len(split) / (1 + sum(w in have for _, _, have in split))) for w in want}
        ranked = sorted(((sum(weight[w] for w in want & have) / math.log(12 + len(have)), i)  # long texts hold more words by chance
                          for i, (_, _, have) in enumerate(split) if want & have), reverse=True)[:limit]
        return "\n".join(f"{split[i][0]}: {split[i][1][:500]}" for _, i in ranked) or "Nothing about that is known here."

    # -- the handbook --------------------------------------------------------------------------------------------
    def write(self, section: str, text: str) -> str:
        section, text = " ".join(section.split())[:60] or "Loose", text.strip()
        new = {**self.handbook, section: text}
        if not text:
            new.pop(section)
        size = sum(len(k) + len(v) for k, v in new.items())
        if size > HANDBOOK_SIZE:
            raise ValueError(f"the handbook would have {size} characters and {HANDBOOK_SIZE} is the most, because everybody reads all of it every time; make something shorter first")
        self.handbook = new
        return f'The handbook part "{section}" is {"changed" if text else "gone"} ({size} of {HANDBOOK_SIZE} characters used).'

    def read_handbook(self) -> str:
        return "\n".join(f"{k}: {v}" for k, v in self.handbook.items()) or "(empty)"
