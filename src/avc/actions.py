"""The actions agents write in their messages, like <search>...</search> or <write file="...">...</write>."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Dict, List, Tuple

NAMES = ("search", "read", "recall", "propose", "agree", "disagree", "note", "forget", "handbook", "lesson", "settings", "models", "next", "think", "me", "mirror", "avatar", "rename", "ask", "studio", "invite", "goodbye",
         "project", "open", "write", "append", "edit", "view", "delete", "undo", "try", "look", "print", "listing", "ready", "publish", "retire",
         "post", "reply", "profile", "account", "picture", "colab", "tool", "use", "source", "change", "say", "done", "verdict", "pass")
_OPEN = re.compile(r"<(" + "|".join(NAMES) + r")((?:\s+[\w-]+\s*=\s*(?:\"[^\"]*\"|'[^']*'|[^\s>\"']+))*)\s*(/?)>", re.IGNORECASE)
_STRAY = re.compile(r"</?(?:" + "|".join(NAMES) + r")\s*/?>", re.IGNORECASE)
_ATTR = re.compile(r"([\w-]+)\s*=\s*(?:\"([^\"]*)\"|'([^']*)'|([^\s>\"']+))")
# <read for="the price" https://a.example/>: on 2026-12-24 a whole sprint could not read one page, because the address was inside the tag
_ADDRESS = re.compile(r"""<read((?:\s+(?:for|about)\s*=\s*(?:"[^"]*"|'[^']*'))*)\s+(?:(?:url|href|address|page|src)\s*=\s*)?["']?(https?://[^\s>"']+?)["']?((?:\s+for\s*=\s*(?:"[^"]*"|'[^']*'))*)\s*/?>(?:\s*</read\s*>)?""", re.IGNORECASE)
_EMPTY = {"agree", "undo", "ready", "publish", "pass", "disagree", "settings", "models", "forget", "source", "mirror", "avatar"}  # these mean something without a body


RAW = ("write", "append", "edit", "tool", "change")  # code: nothing in it is touched


@dataclass
class Action:
    name: str
    body: str = ""
    args: Dict[str, str] = field(default_factory=dict)
    whole: bool = True  # False: the closing tag never came


_BRACKETS = ((re.compile(r"\[(?:i )?agrees?(?: to (?:the|this) plan)?\]", re.IGNORECASE), "<agree/>"),
             (re.compile(r"\[(?:i )?(?:disagrees?|(?:is |am )?against)(?: (?:the|this|to the|with the) plan)?\]", re.IGNORECASE), "<disagree/>"),
             (re.compile(r"\[proposes?\]\s*(.+)\Z", re.IGNORECASE | re.DOTALL), r"<propose>\1</propose>"))


def parse_talk(text: str) -> Tuple[str, List[Action]]:
    """Like `parse`, and it understands the way the room writes votes and plans down, because agents copy that."""
    text = re.sub(r"(?im)^[\s*_]*`<\s*(agree|disagree)\s*/?>`(?=[\s*_.!]*$)", r"<\1/>", text)  # a vote by itself, only dressed up
    text = re.sub(r"(?i)\*\*\s*<?\s*(agree|disagree)\s*/\s*>?\s*\*\*|(?m:^)\s*(agree|disagree)/(?=\s)", lambda m: f"<{(m[1] or m[2]).lower()}/>", text)
    text = re.sub(r"(?im)^\s*\*\*\s*(agree|disagree)\s*[.!]?\s*\*\*", r"<\1/>", text)
    text = re.sub(r"`<\s*/?\s*([\w-]+)[^`\n]*>`", r"\1", text)  # only talking about an action, not using it
    # thinking aloud about the task is no message; what comes after an action in it still counts
    text = re.sub(r"(?is)\A\W*(?:thinking process|thought process)\W*:.*?(?=</think>|<(?:propose|agree|disagree|search|read|recall)\b|\Z)", "", text)
    if "<propose" not in text:
        for pattern, tag in _BRACKETS:
            text = pattern.sub(tag, text)
    return parse(text)


def _own_format(text: str) -> str:
    """Some models slip into the tool format they were trained on: <tool_call><function=read><parameter=url>...</parameter></function></tool_call>,
    or hide a note in an HTML comment."""
    text = re.sub(r"<!--\s*note\b([^>]*)>(.*?)(?:</note>\s*)?(?:-->|\Z)", r"<note\1>\2</note>", text, flags=re.DOTALL | re.IGNORECASE)
    if "<tool_call>" not in text and "<function=" not in text:
        return re.sub(r"</?(?:parameter|function|tool_call)\b[^>]*>", "", text)

    def one(m: "re.Match[str]") -> str:
        inside = m[3]
        named = re.findall(r"<parameter=([\w-]+)>\s*(.*?)\s*</parameter>", inside, re.DOTALL)
        named += re.findall(r'<parameter=([\w-]+)="([^"]*)">', inside)
        args = {k: v for k, v in named if k in ("for", "about", "title", "id", "because", "part", "file", "to", "where", "price")}
        body = "" if any(k not in args for k, _ in named) else re.sub(r"<parameter=.*?</parameter>", "", inside, flags=re.DOTALL)
        body = body or next((v for k, v in named if k not in args), "")
        body = re.sub(r"</?parameter[^>]*>", "", body).strip()
        return f"<{m[1]}{m[2]}" + "".join(f' {k}="{v}"' for k, v in args.items()) + f">{body}</{m[1]}>"

    text = re.sub(r"<function=([\w-]+)([^>/]*)>((?:(?!<function=).)*?)(?:</function>|</\1>|</tool_call>|\Z)", one, text, flags=re.DOTALL)
    return re.sub(r"</?tool_call>|</function>", "", re.sub(r"<function=([\w-]+)", r"<\1", text))


def parse(text: str) -> Tuple[str, List[Action]]:
    """(what is said, the actions in order). What is inside one action is never read as another."""
    text = _ADDRESS.sub(r"<read\1\3>\2</read>", _own_format(text))
    said, actions, at = [], [], 0
    while match := _OPEN.search(text, at):
        said.append(text[at:match.start()])
        name = match.group(1).lower()
        args = {a.lower(): b or c or d for a, b, c, d in _ATTR.findall(match.group(2))}
        kind = name if name != "open" else "view" if "file" in args else "project"  # 2026-12-28: <open project="..."/> did nothing, and the page written after it was lost
        if match.group(3):
            actions.append(Action(kind, "", args))
            at = match.end()
            continue
        close = re.compile(rf"</{name}\s*>", re.IGNORECASE).search(text, match.end())
        if close:
            body, at, whole = text[match.end():close.start()], close.end(), True
        elif name in _EMPTY:
            body, at, whole = "", match.end(), True
        else:  # forgotten closing tag: up to the next action, but a file never ends at something that looks like one
            following = None if name in RAW else _OPEN.search(text, match.end())
            at = following.start() if following else len(text)
            body, whole = text[match.end():at], False
        actions.append(Action(kind, body if name in RAW else _STRAY.sub("", body), args, whole))
    said.append(text[at:])
    words = _STRAY.sub("", "".join(said))
    return re.sub(r"\n{3,}", "\n\n", words).strip(), actions


def file_body(text: str) -> str:
    """A file's content without the code fence models like to put around it."""
    text = text.strip("\n")
    fenced = re.fullmatch(r"\s*```[\w+-]*\n(.*?)\n?```\s*", text, re.DOTALL)
    return (fenced.group(1) if fenced else text) + "\n"
