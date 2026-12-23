"""What the agents build for themselves: small tools of their own, and changes they would like in the studio's program.

A tool is JavaScript that runs in the closed browser: no internet, no keys, no files but its input. A change to the program is only
written down here. The workflow tests it in a job without any key and puts it on a branch of its own; the owner merges it or not.
"""

from __future__ import annotations

import ast
import base64
import hashlib
import json
import os
import re
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Tuple

from avc.actions import Action, file_body
from avc.book import Book, day, write_json
from avc.browser import Browser
from avc.protected import has_key, is_protected

ROOT = Path(__file__).resolve().parents[2]
MAX_TOOL, MAX_OUT = 60_000, 20_000_000
PAIRS = re.compile(r"<find>\n?(.*?)\n?</find>\s*<with>\n?(.*?)\n?</with>", re.DOTALL)


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:40] or "x"


class Workshop:
    def __init__(self, book: Book) -> None:
        self.book, self.folder = book, book.dir / "proposals"
        path = book.dir / "tools.json"
        self.tools: Dict[str, Dict[str, Any]] = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}

    # -- tools ---------------------------------------------------------------------------------------------------
    def keep(self, who: str, a: Action) -> str:
        name = _slug(a.args.get("name", ""))
        code = file_body(a.body).strip()
        if not code:
            gone = self.tools.pop(name, None)
            said = f"The tool {name} is gone." if gone else f"There is no tool {name}."
        elif len(code) > MAX_TOOL:
            raise ValueError(f"a tool can have {MAX_TOOL:,} characters at most")
        else:
            self.tools[name] = {"about": a.args.get("about", "").strip()[:300] or self.tools.get(name, {}).get("about", ""), "by": who, "at": day(), "code": code,
                                "used": self.tools.get(name, {}).get("used", 0)}
            said = f'The tool {name} is kept, for everybody. Use it: <use tool="{name}">input</use>'
        write_json(self.book.dir / "tools.json", self.tools)
        return said

    def use(self, name: str, given: str) -> Tuple[str, bytes]:
        """(what it returned as text, the same as a file). A data: address, like a canvas gives, becomes the real picture or sound."""
        tool = self.tools.get(_slug(name))
        if not tool:
            raise LookupError(f"there is no tool {name}. There are: {', '.join(self.tools) or 'none yet'}")
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            (Path(tmp) / "index.html").write_text("<!doctype html><meta charset=utf-8><title>tool</title><canvas></canvas>", encoding="utf-8")
            with Browser(Path(tmp)) as b:
                b.open("index.html")
                out = b.js(f"(async (input) => {{\n{tool['code']}\n}})({json.dumps(given)}).then(r => typeof r === 'string' ? r : JSON.stringify(r) ?? '')")
        text = str(out or "")
        if len(text) > MAX_OUT:
            raise ValueError("the tool returned too much")
        tool["used"] += 1
        write_json(self.book.dir / "tools.json", self.tools)
        found = re.match(r"data:[\w/+.;=-]*?;base64,", text)
        return text, base64.b64decode(text[found.end():]) if found else text.encode("utf-8")

    # -- changes to the program ----------------------------------------------------------------------------------
    def source(self, file: str, lines: str = "") -> str:
        file = file.strip().replace("\\", "/")
        if not file:
            return "The program's files: " + ", ".join(f"{p.relative_to(ROOT).as_posix()} ({len(p.read_text(encoding='utf-8').splitlines())} lines{', cannot be changed' if is_protected(p.relative_to(ROOT).as_posix()) else ''})"
                                                       for folder in ("src/avc", "tests") for p in sorted((ROOT / folder).glob("*.py")))
        path = (ROOT / file).resolve()
        if not (path.parent in (ROOT / "src" / "avc", ROOT / "tests") and path.suffix == ".py" and path.is_file()):
            raise LookupError(f"{file} is not one of the program's files")
        text = path.read_text(encoding="utf-8").splitlines()
        first, last = ([int(n) for n in re.findall(r"\d+", lines)] + [1, len(text)])[:2] if len(re.findall(r"\d+", lines)) >= 2 else (1, len(text))
        return "\n".join(f"{i} {line}" for i, line in enumerate(text[first - 1:last], first))[:16_000]

    def proposals(self) -> List[Dict[str, Any]]:
        return [json.loads(p.read_text(encoding="utf-8")) for p in sorted(self.folder.glob("*.json"))]

    def propose(self, who: str, a: Action) -> str:
        """Add one file's change to a proposal. All its changes have to fit the program as it is now."""
        title, file = " ".join(a.args.get("title", "").split())[:80], a.args.get("file", "").strip().replace("\\", "/")
        if not title:
            raise ValueError('give it a title, like <change title="..." file="src/avc/desk.py">')
        slug = _slug(title)
        path = self.folder / f"{slug}.json"
        p = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {"slug": slug, "title": title, "by": who, "why": "", "edits": []}
        if not a.body.strip():
            path.unlink(missing_ok=True)
            return f'The proposal "{title}" is gone.'
        if is_protected(file) or not file.endswith(".py"):
            raise ValueError(f"{file or 'that'} cannot be changed by a proposal: only Python files in src/avc/ and tests/, and not what holds the limits, the score, practice mode, spending and keys")
        if has_key(a.body):
            raise ValueError("there is a key in it")
        pairs = PAIRS.findall(a.body)
        edits = [{"file": file, "find": old, "with": new} for old, new in pairs] if pairs else [{"file": file, "text": file_body(a.body)}]
        new = {**p, "at": day(), "why": a.args.get("why", "").strip()[:600] or p["why"], "edits": [e for e in p["edits"] if pairs or e["file"] != file] + edits}
        after = result(ROOT, new)
        for name, text in after.items():
            try:
                ast.parse(text)
            except SyntaxError as exc:
                raise ValueError(f"{name} would not be Python any more: {exc.msg}, line {exc.lineno}. Nothing was kept") from None
        write_json(path, new)
        tested = any(f.startswith("tests/") for f in after)
        return f'Kept in the proposal "{title}" ({len(after)} files). ' + ("It goes to the owner on a branch of its own after this sprint." if tested else
                                                                            "It still needs a test: add one the same way, in a file tests/test_....py.")

    def told(self) -> str:
        """For the board: the tools there are and what became of the proposals."""
        lines = []
        if self.tools:
            lines.append("YOUR OWN TOOLS: " + "; ".join(f"{n}: {t['about'] or 'no description'} (used {t['used']} times)" for n, t in self.tools.items()))
        branches = _branches()
        for p in self.proposals():
            tested = any(e["file"].startswith("tests/") for e in p["edits"])
            version, tests = branches.get(p["slug"], ("", ""))
            state = ("the owner merged it, it is part of the program" if is_merged(ROOT, p) else "needs a test first" if not tested else "goes to the owner after this sprint"
                     if version != _version(p) else f"is with the owner; the tests {tests or 'did not run'}")
            lines.append(f'YOUR CHANGE TO THE PROGRAM "{p["title"]}" by {p["by"]}: {state}')
        return "\n".join(lines)


def _version(proposal: Dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(proposal["edits"], sort_keys=True).encode()).hexdigest()[:12]


def _branches() -> Dict[str, Tuple[str, str]]:
    """What the workflow found on the proposals' branches: name -> (version, how the tests went)."""
    rows = [line.strip().split("|") for line in os.environ.get("AVC_PROPOSALS", "").splitlines()]
    return {r[0]: (r[1], r[2]) for r in rows if len(r) == 3}


def is_merged(root: Path, proposal: Dict[str, Any]) -> bool:
    def there(e: Dict[str, str]) -> bool:
        path = root / e["file"]
        text = path.read_text(encoding="utf-8") if path.is_file() else ""
        return text == e["text"] if "text" in e else e["with"] in text and e["find"] not in text.replace(e["with"], "")
    return bool(proposal["edits"]) and all(there(e) for e in proposal["edits"])


def result(root: Path, proposal: Dict[str, Any]) -> Dict[str, str]:
    """The files as they would be. Checked again here, because this is also what the workflow applies."""
    after: Dict[str, str] = {}
    for e in proposal["edits"]:
        name = e["file"]
        if is_protected(name) or not name.endswith(".py"):
            raise ValueError(f"{name} is protected")
        if "text" in e:
            after[name] = e["text"]
            continue
        path = root / name
        if name not in after and not path.is_file():
            raise LookupError(f"there is no file {name}")
        text = after.get(name) or path.read_text(encoding="utf-8")
        if not e["find"].strip() or text.count(e["find"]) != 1:
            raise LookupError(f'this text is there {text.count(e["find"]) if e["find"].strip() else 0} times instead of once in {name}: "{e["find"].strip()[:120]}"')
        after[name] = text.replace(e["find"], e["with"])
    return after


if __name__ == "__main__":  # for the workflow: `list` names the finished proposals, `apply NAME` writes one into this checkout
    folder = ROOT / "state" / "proposals"
    if sys.argv[1] == "list":
        every = [json.loads(f.read_text(encoding="utf-8")) for f in sorted(folder.glob("*.json"))]
        print(json.dumps([p["slug"] for p in every if any(e["file"].startswith("tests/") for e in p["edits"]) and not is_merged(ROOT, p)
                          and _branches().get(p["slug"], ("",))[0] != _version(p)][:5]))
    elif sys.argv[1] == "apply":
        chosen = json.loads((folder / f"{_slug(sys.argv[2])}.json").read_text(encoding="utf-8"))
        for name, text in result(ROOT, chosen).items():
            (ROOT / name).write_text(text, encoding="utf-8", newline="\n")
        print(f"{chosen['title']}\n\n{chosen['why']}\n\nProposed by {chosen['by']}, one of the agents.\n\nProposal-Version: {_version(chosen)}")
