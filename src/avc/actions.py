"""The actions agents write in their messages, like <search>...</search> or <write file="...">...</write>."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Dict, List, Tuple

NAMES = ("search", "read", "recall", "propose", "agree", "disagree", "note", "me", "ask", "studio", "invite", "goodbye",
         "project", "write", "append", "edit", "view", "delete", "try", "print", "listing", "ready", "publish", "retire",
         "post", "say", "done", "verdict", "pass")
_OPEN = re.compile(r"<(" + "|".join(NAMES) + r")((?:\s+[\w-]+\s*=\s*(?:\"[^\"]*\"|'[^']*'|[^\s>\"']+))*)\s*(/?)>", re.IGNORECASE)
_ATTR = re.compile(r"([\w-]+)\s*=\s*(?:\"([^\"]*)\"|'([^']*)'|([^\s>\"']+))")
_EMPTY = {"agree", "ready", "publish", "pass", "disagree"}  # these mean something without a body


@dataclass
class Action:
    name: str
    body: str = ""
    args: Dict[str, str] = field(default_factory=dict)
    whole: bool = True  # False: the closing tag never came


def parse(text: str) -> Tuple[str, List[Action]]:
    """(what is said, the actions in order). What is inside one action is never read as another."""
    said, actions, at = [], [], 0
    while match := _OPEN.search(text, at):
        said.append(text[at:match.start()])
        name = match.group(1).lower()
        args = {a.lower(): b or c or d for a, b, c, d in _ATTR.findall(match.group(2))}
        if match.group(3):
            actions.append(Action(name, "", args))
            at = match.end()
            continue
        close = re.compile(rf"</{name}\s*>", re.IGNORECASE).search(text, match.end())
        if close:
            body, at, whole = text[match.end():close.start()], close.end(), True
        elif name in _EMPTY:
            body, at, whole = "", match.end(), True
        else:  # forgotten closing tag: up to the next action, but a file never ends at something that looks like one
            following = None if name in ("write", "append", "edit") else _OPEN.search(text, match.end())
            at = following.start() if following else len(text)
            body, whole = text[match.end():at], False
        actions.append(Action(name, body, args, whole))
    said.append(text[at:])
    words = re.sub(r"</?(?:" + "|".join(NAMES) + r")\s*/?>", "", "".join(said))
    return re.sub(r"\n{3,}", "\n\n", words).strip(), actions


def file_body(text: str) -> str:
    """A file's content without the code fence models like to put around it."""
    text = text.strip("\n")
    fenced = re.fullmatch(r"\s*```[\w+-]*\n(.*?)\n?```\s*", text, re.DOTALL)
    return (fenced.group(1) if fenced else text) + "\n"
