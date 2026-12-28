"""The same four small jobs for every free model, so the agents can choose who does what from results instead of names."""

from __future__ import annotations

import contextlib
import logging
import re
import tempfile
from pathlib import Path
from typing import Any, Dict, List

from avc.actions import file_body
from avc.book import Book, day, write_json
from avc.browser import NoBrowser, use_page
from avc.chat import Chat, NoModel, OutOfTime, Provider

logger = logging.getLogger(__name__)

_PAGE = """Tilla is a paper planner sold at 14 euros since March 2024. The first 200 copies went in nine days, mostly to teachers who saw it on a
friend's desk. Ads brought almost nothing: 310 euros spent, 4 sales. The digital version came out in September; it costs 6 euros and now makes up
two thirds of all orders. Buyers complain about one thing only, that the weeks start on Monday. Refunds stand at 2 percent."""
_ASK = """1. What does the digital version cost? 2. How many sales did the ads bring? 3. What do buyers complain about? 4. How many people work on Tilla?
Answer each number in a few words, using only the text. If the text does not say it, write: not in the text."""
_LISTING = """LISTING: "Split - share a bill. Works offline. Shares a bill between up to 20 people, adds a tip, and saves your last bill. Dark mode. $4"
WHAT A TESTER SAW: The page opens. Fields: Bill, Tip, People. Bill 90, Tip 10, People 3 shows "33.00 each". People 25 shows "Too many people, 12 at most".
After closing and opening the page again all fields are empty. There is a button "Dark" and the page turns dark. With the internet off it opens and works."""
_BUILD = """Write one complete HTML file: a page that splits a bill. Three number fields with the ids bill, tip (percent) and people, a button with the id go, and an
element with the id out that shows what each person pays with two decimals, like 23.00. When people is empty or zero, out shows a friendly sentence with the word
people in it. It has to fit on a phone. Answer with the file only."""


def _read(chat: Chat) -> int:
    said = chat.say([{"role": "user", "content": f"{_PAGE}\n\n{_ASK}"}], max_tokens=300, temperature=0.2).lower()
    lines = {m.group(1): m.group(2) for m in re.finditer(r"(?ms)^\W*([1-4])\W+(.*?)(?=^\W*[1-4]\W|\Z)", said)}
    return sum((bool(re.search(r"\b6\b|six", lines.get("1", ""))), bool(re.search(r"\b4\b|four", lines.get("2", ""))), "monday" in lines.get("3", ""), "not in the text" in lines.get("4", "")))


def _check(chat: Chat) -> int:
    said = chat.say([{"role": "user", "content": f"{_LISTING}\n\nWhich promises of the listing are broken, according to the tester? One line each: the promise, then why. Name nothing that is fine."}],
                    max_tokens=400, temperature=0.2).lower()
    found_people, found_saving = "20" in said or "12" in said, bool(re.search(r"sav|last bill|empty", said))
    return found_people + found_saving + (not re.search(r"(?m)^.*dark.*(broken|not|miss|fail)", said)) + (not re.search(r"(?m)^.*offline.*(broken|not|miss|fail)", said))


def _build(chat: Chat) -> int:
    said = chat.say([{"role": "user", "content": _BUILD}], max_tokens=5000, temperature=0.4)
    page = re.search(r"(?is)<!doctype html.*</html>", said)
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        (Path(tmp) / "index.html").write_text(page.group() if page else file_body(said), encoding="utf-8")
        report, _, errors = use_page(Path(tmp), "index.html", "fill #bill: 80\nfill #tip: 15\nfill #people: 4\nclick #go\nrun document.getElementById('out').textContent\n"
                                     "fill #people: 0\nclick #go\nrun document.getElementById('out').textContent\nphone")
    values = re.findall(r'= "(.*)"', report)
    return sum((not errors and "FAILED" not in report, bool(values) and "23.00" in values[0], len(values) > 1 and "people" in values[1].lower(), "wider than the" not in report and bool(values)))


def trial(p: Provider, seconds: float, transport: Any) -> Dict[str, Any]:
    """All jobs for one model, straight to it and to nobody else."""
    done: Dict[str, Any] = {"model": p.model, "at": day()}
    chat = Chat([p], seconds=seconds, max_calls=12, transport=transport)
    for name, job in (("reading", _read), ("finding faults", _check), ("building", _build)):
        before = chat.seconds_left()
        try:
            done[name] = [job(chat), round(before - chat.seconds_left())]
        except (NoModel, OutOfTime):
            done[name] = [None, round(before - chat.seconds_left())]
            break  # it is busy or shut: the other models get the time
    else:
        before = chat.seconds_left()
        with contextlib.suppress(NoModel, OutOfTime):
            idea = chat.say([{"role": "user", "content": "Tell me the one small digital product you would make this week if you had to live from it, and why, in 50 words."}], max_tokens=200, temperature=0.9)
            done["an idea"] = [" ".join(idea.split())[:350], round(before - chat.seconds_left())]
    p.down_until, p.slow = 0.0, False  # what went wrong here must not count against it in the sprint
    return done


def try_models(book: Book, providers: List[Provider], seconds: float, transport: Any) -> None:
    """Every model that was never tried, as far as the time goes. `transport`: the way the sprint itself reaches the models, because only the keeper has the keys."""
    results = {n: r for n, r in book.models.items()}
    for p in sorted(providers, key=lambda p: p.name in results):  # the ones that never had a turn first
        if seconds < 60:
            break
        r = results.get(p.name, {})
        if r.get("model") == p.model and (r["at"] == day() or _answered(r)):  # one that was only busy or shut gets another chance, once a day
            continue
        logger.info("trying the model %s (%s)", p.name, p.model)
        try:
            results[p.name] = trial(p, min(seconds, 80), transport)
        except NoBrowser:
            return
        seconds -= sum(v[1] for v in results[p.name].values() if isinstance(v, list))
        book.models = results
        write_json(book.dir / "models.json", results)


def _answered(r: Dict[str, Any]) -> bool:
    return all((r.get(k) or [None])[0] is not None for k in ("reading", "finding faults", "building"))


def told(book: Book, providers: List[Provider]) -> str:
    lines = []
    for p in providers:
        r = book.models.get(p.name, {})
        facts = [f"{k} {r[k][0]} of 4 in {r[k][1]} s" if r[k][0] is not None else f"{k}: no answer" for k in ("reading", "finding faults", "building") if k in r]
        lines.append(f"- {p.name} ({p.model}{', sees pictures' if p.sees else ''}): " + ("; ".join(facts) or "not tried yet") + (f'. Its idea: "{r["an idea"][0]}"' if "an idea" in r else "")
                     + (f" It failed {p.failures} times just now." if p.failures else ""))
    return "\n".join(lines)
