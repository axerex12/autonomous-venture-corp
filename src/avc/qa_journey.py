"""Turns the words of one acceptance test into steps on the page that was really built.

"Enter 5000 in 'Monthly income' and 3200 in 'Monthly costs', then click 'Calculate'" names two fields, two values
and one button. The page says which quoted words are names and which are values, so every step is planned against
the fields and buttons that are on the page at that moment. Pure text work: qa_acceptance.py drives the page.

A field is {"names": [label, placeholder, ...], "kind": "text"|"number"|"select", "options": [[value, text], ...]}.
A button is {"name": str, "kind": "button"|"link"|"toggle"|"area"|"inner"}; an area is any other thing that
reacts to a click, "inner" is a text inside one.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

_APOSTROPHE = "\x01"  # an apostrophe inside a word ("Bob's") must not end a quoted value
_IGNORED = {"the", "a", "an", "of", "in", "into", "to", "for", "and", "as", "enter", "type", "set", "with", "field",
            "input", "box", "value", "button", "tab", "link", "checkbox", "option", "on", "is"}
_SECONDARY = re.compile(
    r"\b(clear|reset|delete|remove|help|about|cancel|close|menu|theme|dark|light|print|sign|log ?in|log ?out|upgrade|"
    r"buy|info|settings|undo|sample|demo|example|back|dismiss)\b", re.I)
_CLICK = re.compile(
    r"(?<![\w'])(click|press|tap|hit|push|check|tick|untick|uncheck|toggle|enable|disable|select|choose|open|submit|"
    r"switch to)(?:s|es|ing)?\b(?! that\b)\s*(?:on\s+)?(?:the\s+|a\s+)?"
    r"(?:(?:[\w-]+\s+){0,3}?(?:button|tab|link|checkbox|option)\s+(?:(?:label+ed|named|called|marked|titled|saying|reading|"
    r"(?:that|which)\s+(?:says|reads)|with\s+(?:the\s+)?(?:text|label|name))\s+)?(?='))?"  # the button labeled 'Go'
    r"(?:(?:[\w-]+\s+){1,2}?(?:label+ed|named|called|marked|titled)\s+(?=')|"  # the area labeled 'Timeline'
    r"(?:area|cell|tile|card|square|shape|item|icon|image|box)\s+(?='))?"  # the cell 'A1'
    r"(?:'([^']{1,60})'|([A-Za-z0-9][\w&+/ -]{0,50}?)"
    r"(?=\s*\b(?:button|tab|link|checkbox|option|and|then|to|with|after|again|twice|once|for|in)\b|\s*[.,;:()']|\s*$))?",
    re.I)
_SURE_CLICK = {"click", "press", "tap", "hit", "push"}
_TOGGLES = {"check", "tick", "untick", "uncheck", "toggle", "enable", "disable"}
# what the tester should see is not something to type
_OBSERVE = re.compile(
    r"(?<!')\b(?:verify|expect|observe|assert|ensure|make sure|should|shows|displays|appears|"
    r"(?:confirm|check|see) (?:that|the|whether))\b[^.;\n]*", re.I)
_TIMES = re.compile(r"(?:'[^']*'|(?!\b(?:and|then)\b)[^.;,']){0,90}?\b(?:twice|(\d\d?|two|three|four|five|six|seven|eight|nine|ten)"
                    r"\s+(?:more\s+)?times)\b", re.I)
_COUNT = {w: n for n, w in enumerate("two three four five six seven eight nine ten".split(), 2)}
_VALUE = re.compile(r"([\w.+-]+@[\w-]+\.[\w.]*\w)|'([^']{1,200})'|(?<![\w.])(-?\d[\d,]*(?:\.\d+)?)(?![\w])")
_INTO = re.compile(r"\s*(?:%|usd|eur|dollars?|euros?)?\s*(?:in|into|as|for|under)\s+([^.;]*)", re.I)
_TYPING = re.compile(r"\b(?:enter|type|paste|input|fill|write|put|add|set|search|provide|use)(?:s|ing)?\b", re.I)
_PICKING = r"\b(?:select|choose|pick|set)\b[^.;]{0,60}?(?<!\w)"


def normalise(text: str) -> str:
    text = re.sub(r"(?<=\w)['\u2019](?=\w)", _APOSTROPHE, text or "")
    return re.sub(r"[\"`\u2018\u2019\u201c\u201d]", "'", text)


def _words(text: str) -> frozenset:
    spaced = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", text or "").replace("_", " ")
    return frozenset(w[:-1] if len(w) > 3 and w.endswith("s") else w
                     for w in re.findall(r"[a-z0-9]+", spaced.lower()) if w not in _IGNORED)


def _find_button(phrase: str, buttons: Sequence[Dict[str, Any]], kinds: Sequence[str]) -> Optional[int]:
    """The button with this name; else the closest one whose name contains it, or is contained in it."""
    want, close = _words(phrase), []
    for i, button in enumerate(buttons):
        if button["kind"] not in kinds:
            continue
        have = _words(button["name"])
        if button["name"].strip().lower() == phrase.strip().lower() or (want and have == want):
            return i
        if want and have and (want <= have or have <= want):
            close.append((len(want ^ have), i))
    return min(close)[1] if close else None


_AREAS = ("area", "inner")


def find_button(phrase: str, buttons: Sequence[Dict[str, Any]]) -> Optional[int]:
    return _find_button(phrase, buttons, ("button", "link", "toggle"))


def _find_area(phrase: str, buttons: Sequence[Dict[str, Any]]) -> Optional[int]:
    """The clickable area whose name has all these words; else the text inside one that says just this."""
    want = _words(phrase)
    close = [(b["kind"] == "inner", len(_words(b["name"]) - want), i) for i, b in enumerate(buttons)
             if want and (b["kind"] == "area" and want <= _words(b["name"])
                          or b["kind"] == "inner" and want == _words(b["name"]))]
    return min(close)[2] if close else None


@dataclass
class Step:
    fills: List[Tuple[int, str]] = field(default_factory=list)
    click: Optional[int] = None  # the button the test names
    times: int = 1  # "click 'Next' three times"
    any_button: bool = False  # the test says "click" without naming a button that exists
    enter_key: bool = False
    missing: str = ""  # a button the test names and the page lacks
    rest: Optional[str] = None  # the words after this click; None = nothing left


def next_step(text: str, fields: Sequence[Dict[str, Any]], buttons: Sequence[Dict[str, Any]]) -> Step:
    """What to fill in up to the first click the text asks for, and that click."""
    step, start, end = Step(), len(text), len(text)
    for m in _CLICK.finditer(text):
        verb, phrase = m.group(1).lower(), (m.group(2) or m.group(3) or "").strip()
        sure = verb in _SURE_CLICK
        found = _find_button(phrase, buttons, ("toggle",) if verb in _TOGGLES else ("button", "link", "toggle"))
        if sure and _words(phrase) and any(_words(phrase) == _words(n) for f in fields for n in f["names"]) and (
                found is None or _words(buttons[found]["name"]) != _words(phrase)):
            continue  # "click the field labeled 'Email' and type ..." is part of filling it in
        if found is None and sure:
            found = _find_area(phrase, buttons)
        if found is None and not sure:
            continue  # "select 'Weekly'" picks a list option; "check the total" is only looking
        if found is not None:
            step.click = found
        elif phrase.lower() == "enter":
            step.enter_key = True
        else:
            step.any_button, step.missing = True, phrase if _words(phrase) else ""
        start, end = m.start(), m.end()
        if step.click is not None and (often := _TIMES.match(text, start)):
            count = (often.group(1) or "two").lower()
            step.times, end = min(int(_COUNT.get(count, count)), 30), max(end, often.end())
        break
    clicks = step.click is not None or step.any_button or step.enter_key
    before, rest = text[:start], text[end:]
    late = re.match(r"[^.;,]{0,12}?\b(?:after|with|having|once|when)\b[^.;]*", rest) if clicks else None
    if late:  # "click Calculate with income 5000": the values come first
        before, rest = before + "; " + late.group(0), rest[late.end():]
    step.fills = _fills(before, fields, buttons)
    step.rest = rest if clicks and rest.strip(" .,;'") else None
    return step


def _fills(text: str, fields: Sequence[Dict[str, Any]], buttons: Sequence[Dict[str, Any]]) -> List[Tuple[int, str]]:
    text = _OBSERVE.sub(" ", text)
    chosen: Dict[int, str] = {}
    for i, f in enumerate(fields):  # "choose Weekly in 'Period'"
        for value, label in f.get("options") or []:
            named = "|".join(re.escape(n.strip()) for n in f["names"] if n.strip())
            if label.strip() and (re.search(_PICKING + re.escape(label.strip()) + r"(?!\w)", text, re.I) or named and re.search(
                    rf"(?<!\w)(?:{named})'?\s*(?:=|:|is|to)?\s*'?{re.escape(label.strip())}(?!\w)", text, re.I)):
                chosen[i] = value

    names = [_words(n) for f in fields for n in f["names"]] + [
        _words(b["name"]) for b in buttons if b["kind"] not in _AREAS]
    values: List[Tuple[int, int, str, bool]] = []  # start, end, value, is it a bare number
    for m in _VALUE.finditer(text):
        value = (m.group(1) or m.group(2) or m.group(3) or "").replace(_APOSTROPHE, "'").strip()
        if m.group(3):
            value = value.replace(",", "")
        words = _words(value)
        is_name = m.group(2) and words and not re.fullmatch(r"-?[\d.,]+", value) and any(words <= n for n in names)
        if value and not is_name and value not in chosen.values():
            values.append((m.start(), m.end(), value, bool(m.group(3))))

    # the words around each value say which field it belongs to; the best match is settled first
    scored = []
    for n, (start, end, value, _) in enumerate(values):
        next_start = values[n + 1][0] if n + 1 < len(values) else len(text)
        after = _INTO.match(text[end:next_start])
        before = re.split(r"[.;]", text[values[n - 1][1] if n else 0:start])[-1]
        for context in ([after.group(1)] if after else []) + [before]:
            found = [(len(_words(context) & _words(name)), len(_words(name) - _words(context)), i)
                     for i, f in enumerate(fields) for name in f["names"] if _words(context) & _words(name)]
            if found:
                scored += [(-hits, extra, n, i) for hits, extra, i in found]
                break
    placed = set()
    for _, _, n, i in sorted(scored):
        value = _fitting(values[n][2], fields[i])
        if n not in placed and i not in chosen and value is not None:
            chosen[i] = value
            placed.add(n)

    for clause in re.split(r"[.;,]|\band\b", text):  # "leave 'Income' empty"
        if re.search(r"\b(empty|blank|without|clear)\b", clause, re.I):
            blank = [(-len(_words(clause) & _words(name)), i) for i, f in enumerate(fields) for name in f["names"]
                     if f["kind"] != "select" and _words(clause) & _words(name)]
            if blank and min(blank)[1] not in chosen:
                chosen[min(blank)[1]] = ""

    left = [v for n, v in enumerate(values) if n not in placed and _TYPING.search(text[:v[0]])]
    if chosen or any(not is_number for *_, is_number in left):  # "for 30 days" is no input when others are named
        left = [v for v in left if not v[3]]
    for _, _, value, _ in left:  # a value without a field name goes in the next free field that can hold it
        free = next((i for i, f in enumerate(fields) if i not in chosen and _fitting(value, f) is not None), None)
        if free is not None:
            chosen[free] = _fitting(value, fields[free]) or ""
    return sorted(chosen.items())


def _fitting(value: str, f: Dict[str, Any]) -> Optional[str]:
    """The value as this field takes it, or None when it cannot."""
    if f["kind"] == "select":
        low = value.lower()
        return next((v for v, label in f.get("options") or [] if low in (v.lower(), label.strip().lower())), None)
    if f["kind"] == "number":
        plain = re.sub(r"[,$\u20ac\u00a3%\s]", "", value)
        return plain if re.fullmatch(r"-?\d+(?:\.\d+)?", plain) else None
    return value


def main_buttons(buttons: Sequence[Dict[str, Any]]) -> List[int]:
    """Which buttons to try when the test names none: never Clear, Delete or Help if there is another one."""
    plain = [i for i, b in enumerate(buttons) if b["kind"] == "button"]
    return ([i for i in plain if not _SECONDARY.search(buttons[i]["name"])] or plain)[:6]


def walk(text: str, observe: Callable[[], Dict[str, Any]], act: Callable[[Dict[str, Any]], None],
         *, blank_all: bool = False, patience: int = 0) -> List[str]:
    """Carry out the test on the page. `observe` returns the page's current fields and buttons, `act` performs one
    {"fill": [[index, value]]}, {"click": [index]} or {"key": "Enter"}. Returns notes for the failure message.
    `blank_all`: the test wants empty input and gives no value, so every text field is emptied.
    `patience`: how often to look again for a named button that a running animation has yet to show."""
    rest, notes, clicked = normalise(text), [], False
    for turn in range(8):
        page = observe()
        step = next_step(rest, page["fields"], page["buttons"])
        for _ in range(patience if clicked else 0):
            if not step.missing:
                break
            act({})
            page = observe()
            step = next_step(rest, page["fields"], page["buttons"])
        if not turn and blank_all and not step.fills:
            step.fills = [(i, "") for i, f in enumerate(page["fields"]) if f["kind"] != "select"]
        if step.fills:
            act({"fill": [list(f) for f in step.fills]})
        names = [b["name"] for b in page["buttons"]]
        if step.missing:
            shown = [b["name"] for b in page["buttons"] if b["kind"] not in _AREAS]
            notes.append(f"the test names a button {step.missing!r} that the page does not have "
                         f"(it has: {shown[:8]})")
        if step.click is not None:
            name = names[step.click]
            clicked = clicked or page["buttons"][step.click]["kind"] != "toggle"
            for n in range(step.times):
                if n:  # the first click may have moved the buttons around
                    step.click = next((i for i, b in enumerate(observe()["buttons"]) if b["name"] == name), step.click)
                act({"click": [step.click]})
        elif step.enter_key:
            act({"key": "Enter"})
            clicked = True
        elif step.any_button:
            act({"click": main_buttons(page["buttons"])})
            clicked = True
        if step.rest is None:
            break
        rest = step.rest
    if not clicked:
        act({"click": main_buttons(observe()["buttons"])})
    return notes
