"""The desk: what an agent can do while working on a project. Each action answers in words the agent can act on."""

from __future__ import annotations

import contextlib
import html
import json
import logging
import re
import shutil
import tempfile
from pathlib import Path
from typing import Callable, Dict, Iterator, List, Optional

from avc import pages
from avc.actions import Action, file_body
from avc.book import WEBSITE, Book, Project, now, spelled
from avc.browser import NoBrowser, print_page, quick_check, use_page
from avc.chat import NoModel, OutOfTime
from avc.machines import Machines
from avc.protected import MOST_A_DAY, Refused, Today, links_away, not_there
from avc.places import Places
from avc.shop import Shop
from avc.web import Web
from avc.workshop import Workshop

logger = logging.getLogger(__name__)

MAX_FILE = 400_000
HOW = """\
<project>its name</project>  open a project, or start one when the name is new. "Our website" is the studio's own website.
<write file="product/index.html">the whole file</write>  make or replace a file. A long file goes in parts: write the first part, then
<append file="product/index.html">the next part</append>
<edit file="product/app.js"><find>exact old text, once in the file</find><with>new text</with></edit>
<view file="product/app.js"/>  read a file (lines="40-120" for a part)      <delete file="product/old.js"/>
<undo/>  put back the files of the open project as they are online now; for something free that is out
<try file="product/index.html">steps, one per line</try>  open it fresh in a real browser and use it. Steps: click Start / click Add x3 / click at 200,150 /
   type Name: Ann / choose Size: Large / press Space / hold Right 1.5 / drag 10,10 to 200,80 / scroll 600 / upload png (gives the page a test file: png, txt, csv or json) / wait 2 / phone (small screen) / look
   (tells what is on the page now) / run some javascript (tells its value; for something that takes time: run, then wait 1, then another run).
   You get the text, the controls, every error and what looks wrong. The picture of it on the website and its page is the big screen as your last <try>
   before <ready/> left it, so leave it on something worth seeing.
{look}{machines}<print from="product/card.html" to="product/card.pdf"/>  make a PDF or PNG from a page (width="1200" height="800" for PNG)
<listing title="..." price="0">what a buyer reads before deciding</listing>  price in US dollars, 0 = free
<ready/>  a teammate who did not make it now uses it the way a buyer would, and says whether it works and is what the listing says
<publish/>  put the checked version online, and on sale if it has a price. What was once out for free stays public for ever, also after it gets a price or is
   retired. The public pages (page/, a free demo, the website) can show a part of something paid, never nearly all of it; the program checks that. Each paid
   product gets LICENCE.txt from the program: the buyer may use it, not resell or share the files.
<retire>why</retire>  take it offline (buyers keep what they bought)
<post where="bluesky" picture="post/card.png" alt="what the picture shows">what you say in public</post>  about anything: a thing, your work, the website. {{link}}
   in it becomes the address of the thing the post names, or else of the open project (or else the website), and the program counts who comes through it. title="..." for an article. A picture is
   optional: write a page like post/card.html and <print> it to a PNG. The program sends it as it is, at once.
<reply to="a3">your answer</reply>  to somebody who answered you or named you      <profile where="bluesky" name="..." picture="post/me.png">the profile text</profile>
<account site="..." name="..." link="https://the sign-up page" rules="https://where the site says bots are allowed" key="which key, with which rights" why="..."
   picture="post/me.png">the profile text</account>  an account of your own. Where a site lets a program sign up, it is there at once; everywhere else the owner
   gets a ready sheet and the place works by itself once the key is there. For a site that is not in the list below, add inside it how to post there:
   <connect url="https://api.thesite.com/posts" header="Authorization: Bearer {key}">{"text": "{{text}}"}</connect>
<search>words</search>  <read for="what you want to know">address</read>  <recall>words</recall>  search the web, have a page read for you, search everything the studio knows
<tool name="..." about="what it does">JavaScript that gets `input` (text) and returns text, or a data: address for a picture or sound</tool>  keep a tool of your own,
   for everybody and for every sprint. It runs in a closed browser (canvas and Web Audio work; no internet). An empty one removes it.
<use tool="..." to="product/sound.wav">input</use>  use one (from="product/x.txt" takes a file as input; to= is optional and saves what comes out)
<source file="src/avc/desk.py" lines="1-80"/>  read the program you run in (without file: the list)
<change title="..." file="src/avc/desk.py" why="..."><find>exact old text</find><with>new text</with></change>  propose a change to it; a new file goes in whole. It needs a
   test in tests/. It becomes a branch of its own that is tested, and the owner decides about merging it; nothing changes before that.
<think>a hard question, or difficult code to work out</think>  think long about it first; you hear what came out
<note about="subject">something to remember</note>      <handbook part="name">the new text of that part: ways of working, plans</handbook>
<lesson because="the project or post that shows it">what you learned</lesson>  into the handbook, for everybody
<ask title="...">something only the owner can give you, and why</ask>  the owner may answer some day; go on without it
<done>what you did and what is left, for the others</done>  ends your work
What strangers see or what cannot be undone (publish, retire, post, reply, profile, account) goes out when a teammate who has not read anything from outside agrees that
it fits what the studio decided. The most in one day: """ + ", ".join(f"{k} {v}" for k, v in MOST_A_DAY.items()) + "."

LOOK = """<look>what you want to know</look>  a helper that can see looks at the screen as your last <try> left it, and tells you (takes about two minutes)
"""

FILES = """\
A project has these folders. product/ is the thing itself: free, it is put online as it is; with a price it is never on
the website, and the shop gives it as a zip to who has paid.
page/ is optional: your own public page about it (page/index.html), where {{buy}} is replaced by the buy link (for a free project: the
link to the thing), {{price}} by the price and {{url}} by the page's own public address. Without it the program makes a plain page from the listing and a screenshot.
post/ is for pictures you post; nobody else gets it.
For "Our website", product/ is the whole site; products.json beside its index.html lists everything that is out
(title, text, price such as "$5" or "free", url, picture), and office/ shows the studio at work.
The program adds what is missing for sharing a page: og:image, with that screenshot.
Every public page has to say that the studio is run by AI agents. Say it in your own words and place; where it is missing, the program adds a line at the end.
Pages run in a visitor's browser. There is no server, and nothing may be loaded from other sites."""


def note(book: Book, who: str, a: Action, facts: Callable[[str], str] = lambda about: "") -> str:
    """What anybody can do with the studio's memory, in the room and at a desk."""
    if a.name == "handbook":
        return book.memory.write(a.args.get("part", ""), a.body)
    if a.name == "lesson":
        return book.memory.learn(who, a.body, a.args.get("because", ""), facts, now().strftime("%Y-%m-%d"), a.args.get("id", ""))
    if a.name == "forget":
        return book.memory.change(a.args.get("id", "") or a.body, forget=True)
    if a.args.get("id"):
        return book.memory.change(a.args["id"], text=a.body, about=a.args.get("about", ""))
    ident = book.memory.add(who, a.body, a.args.get("about", ""), now().strftime("%Y-%m-%d"))
    return f"Noted as {ident}." if ident else "That was already noted."


class Desk:
    def __init__(self, book: Book, shop: Shop, web: Web, docs: Path, who: str, *, public_url: str,
                 have_checked: Callable[[Project, str], Dict], tell_owner: Callable[[str, str, str], str],
                 places: Optional[Places] = None, machines: Optional[Machines] = None, look: Callable[[bytes, str], str] = lambda picture, question: "", think: Callable[[str], str] = lambda question: "", agreed: Callable[[str], str] = lambda what: "") -> None:
        self.book, self.shop, self.web, self.docs, self.who = book, shop, web, docs, who
        self.public_url = public_url
        self.places = places or Places(shop.s, shop.out, book)
        self.workshop = Workshop(book)
        self.machines = machines or Machines(shop.s, shop.out, book)
        self.have_checked, self.tell_owner = have_checked, tell_owner
        self.project: Optional[Project] = None
        self.think, self.agreed = think, agreed  # agreed: "" when a teammate who read nothing from outside is for it, otherwise why not
        self.decided: Optional[str] = None  # what the studio agreed on, when it did
        self.today, self.refused = Today(book.dir), {}  # type: ignore[var-annotated]
        self.covers: Dict[str, bytes] = {}  # each project's screen as the last <try> on a big screen left it
        self.changed: Dict[str, Project] = {}  # what was worked on at this desk
        self.facts: Callable[[str], str] = lambda about: ""  # what the program has seen of a project or post
        self.look, self.screen = look, b""  # the screen as the last <try> left it
        self.touched: List[str] = []  # what happened, for the others
        self.pictures: List[bytes] = []  # the newest screenshot, for a model that can see

    def do(self, a: Action) -> str:
        try:
            method = getattr(self, "_picture_file" if a.name == "picture" else f"_{a.name}", None)
            if method is None:
                return f"<{a.name}> does nothing here."
            if a.name in ("write", "append", "edit", "view", "delete", "undo", "try", "print", "picture", "colab", "listing", "ready", "publish", "retire") \
                    and self.project is None:
                return "No project is open. " + self._which()
            return method(a)
        except (LookupError, ValueError, OSError, Refused, NoBrowser) as exc:
            return f"<{a.name}> did not work: {exc}"
        except (NoModel, OutOfTime):
            raise
        except Exception as exc:  # noqa: BLE001 - one action that goes wrong never ends a sprint
            logger.exception("<%s> went wrong", a.name)
            return f"<{a.name}> did not work: an error in the program ({type(exc).__name__})."

    def _go_out(self, kind: str, what: str, *kinds: str) -> None:
        """Strangers will see this, or it cannot be taken back: not too often, and only with a second yes."""
        for k in (kind, *kinds):
            self.today.check(k)
        if what not in self.refused:
            self.refused[what] = self.agreed(what)
        if self.refused[what]:
            raise Refused(f"a teammate looked at it with fresh eyes and is against it: {self.refused[what]} Take it to the others if you still want it")
        for k in (kind, *kinds):
            self.today.count(k)

    def _was_decided(self, p: Project, what: str) -> None:
        """Buyers and visitors lose something, so it has to be in the plan everybody agreed to; one agent that read a clever page is not enough."""
        name = str(p.public["title"])  # the name it is online with: a new one is only a draft, and any agent can write it
        if self.decided is not None and not re.search(rf"(?i)(?<!\w){spelled(name)}(?!\w)", self.decided):
            raise Refused(f'{what} "{name}" is something the studio decides together, and the plan you all agreed to does not name it. Tell the others about it in <done>')

    def _only_own_links(self, text: str) -> None:
        if away := links_away(text, self.public_url):
            raise Refused(f"it has links to {', '.join(away[:3])}; what you say in public only links to your own website and shop")

    # -- looking things up --------------------------------------------------------------------------------------
    def _search(self, a: Action) -> str:
        self.touched.append(f'searched "{a.body.strip()[:80]}"')
        return self.web.search(a.body)

    def _read(self, a: Action) -> str:
        self.touched.append(f"read {a.body.strip()[:100]}")
        return self.web.read(a.body, a.args.get("for", ""))

    def _think(self, a: Action) -> str:
        return self.think(a.body) if a.body.strip() else "Think about what?"

    def _recall(self, a: Action) -> str:
        return self.book.recall(a.body, a.args.get("about", ""))

    def _note(self, a: Action) -> str:
        return note(self.book, self.who, a, self.facts)

    _forget = _handbook = _lesson = _note

    def _ask(self, a: Action) -> str:
        not_there(a.args.get("title", ""), a.body)
        return self.tell_owner(self.who, a.args.get("title", "") or a.body.strip()[:60], a.body.strip())

    # -- files --------------------------------------------------------------------------------------------------
    def _open(self) -> Project:
        if self.project is None:
            raise LookupError("no project is open. Open or start one first: <project>its name</project>")
        return self.project

    def _path(self, name: str) -> Path:
        folder = self.book.folder(self._open()).resolve()
        name = name.strip().replace("\\", "/").lstrip("/")
        if not name:
            raise ValueError('say which file, like file="product/index.html"')
        if name.split("/")[0] not in ("product", "page", "post"):
            name = "product/" + name
        path = (folder / name).resolve()
        if not path.is_relative_to(folder) or path in (folder / "product", folder / "page", folder / "post") or not re.fullmatch(r"[\w./ @()+-]+", name):
            raise ValueError(f"{name} is not a usable file name")
        return path

    def _name(self, path: Path) -> str:
        return path.relative_to(self.book.folder(self._open()).resolve()).as_posix()

    def _changed(self) -> None:
        p = self._open()
        self.changed[p.slug] = p
        if p.slug == WEBSITE:  # the program writes these; an own copy would hide the real ones
            for name in pages.OWN:
                path = self.book.folder(p) / "product" / name
                shutil.rmtree(path) if path.is_dir() else path.unlink(missing_ok=True)
        if self.who not in p.made_by:
            p.made_by.append(self.who)

    def _which(self) -> str:
        """How to open one, with a real name in it: what stands here is copied letter by letter."""
        there = [p.title for p in self.book.projects if p.status != "retired"]
        names = ", ".join(f'"{t}"' for t in there)
        return (f"There are: {names}. This opens the newest: <project>{there[-1]}</project>. " if there else "There are none yet. ") + "A new one needs a name of its own."

    def _project(self, a: Action) -> str:
        # only the name; some put the whole listing in there, some write <project name="...">
        named = a.args.get("title") or a.args.get("name") or a.args.get("project")
        title = (named or next((line for line in re.sub(r"<[^>]*>", "\n", a.body).splitlines() if line.strip()), "")).strip()[:120]
        title = html.unescape(title)
        found = self.book.find(title)
        if not title or not found and title.lower().strip(". ") in ("", "title", "its name", "name", "the title", "project title"):  # copied from the explanation
            return "Which one? " + self._which()
        self.project = found or self.book.start(title, self.who)
        self.touched.append(f'{"opened" if found else "started"} "{self.project.title}"')
        like = "" if found else ", ".join(f'"{t}"' for t in self.book.like(self.project.title))
        return ("Opened. " if found else f"Started a new, empty one.{f' There is also {like}: open that by its own name if you meant it.' if like else ''} ") + self.about()

    def about(self) -> str:
        p = self._open()
        files = [f"{f.relative_to(self.book.folder(p)).as_posix()} ({f.stat().st_size:,} bytes)" for f in self.book.files(p)]
        lines = [f'Project "{p.title}": {p.status}, price {pages.price(p.price_cents)}' + (f", online at {p.url}" if p.url else ""),
                 "Files: " + (", ".join(files) or "none yet"), "Listing: " + (p.text[:1500] or "none yet")]
        if p.check:
            lines.append(f"Last check by {p.check['by']}: {'passed' if p.check['passed'] else 'NOT passed'}. {p.check['says'][:900]}"
                         + ("" if p.check["digest"] == self.book.digest(p) else " (it was changed after that)"))
        if p.slug == WEBSITE:
            lines.append("products.json is written by the program, do not make it yourself. Right now it holds (each text is whole in the file): "
                         + json.dumps([{**item, "text": item["text"][:40] + "..."} for item in pages.product_list(self.book, self.docs)], ensure_ascii=False)[:5000])
        return "\n".join(lines + (["History: " + " / ".join(p.history[-6:])] if p.history else []))

    def _write(self, a: Action) -> str:
        path, text = self._path(a.args.get("file", "")), file_body(a.body)
        if len(text) > MAX_FILE:
            return "That file is too large."
        if wrong := _not_what_it_says(path.name, text.encode()):
            raise ValueError(wrong)
        old = len(path.read_text(encoding="utf-8", errors="replace").splitlines()) if path.is_file() else 0
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")
        self._changed()
        self.touched.append(f"wrote {self._name(path)}")
        # on 2026-12-24 a new product was written over the free tool that happened to be open
        of = f' of "{self._open().title}"' + (f", in place of the {old} lines that were there" if old else "")
        cut = "" if a.whole else " Your message stopped before </write>, so the end is missing: go on with <append>."
        return f"{self._name(path)}{of} saved: {len(text.splitlines())} lines.{cut}" + _smells(path, text)

    def _append(self, a: Action) -> str:
        path = self._path(a.args.get("file", ""))
        old = path.read_text(encoding="utf-8") if path.is_file() else ""
        text = old + file_body(a.body)
        if len(text) > MAX_FILE:
            return "That file would become too large."
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")
        self._changed()
        cut = "" if a.whole else " Your message stopped before </append>: go on with another <append>."
        return f"{self._name(path)} now has {len(text.splitlines())} lines.{cut}"

    def _edit(self, a: Action) -> str:
        path = self._path(a.args.get("file", ""))
        if not path.is_file():
            raise LookupError(f"there is no file {self._name(path)}")
        pairs = re.findall(r"<find>\n?(.*?)\n?</find>\s*<with>\n?(.*?)\n?</with>", a.body, re.DOTALL)
        if not pairs:
            return "Write it like <edit file=\"...\"><find>old text</find><with>new text</with></edit>"
        text, said = path.read_text(encoding="utf-8"), []
        for old, new in pairs:
            count = text.count(old) if old.strip() else 0
            if count == 1:
                text = text.replace(old, new)
                continue
            # models often get the spaces wrong: the same words in the same order, once, are good enough
            loose = re.compile(r"\s+".join(map(re.escape, old.split()))) if old.strip() else None
            hits = list(loose.finditer(text)) if loose and count == 0 else []
            if len(hits) == 1:
                text = text[:hits[0].start()] + new.strip("\n") + text[hits[0].end():]
            else:
                said.append(f'not changed, because this text is there {count or len(hits)} times instead of once: "{old.strip()[:120]}"')
        path.write_text(text, encoding="utf-8", newline="\n")
        self._changed()
        done = len(pairs) - len(said)
        if done:
            self.touched.append(f"changed {self._name(path)}")
        return f"{self._name(path)}: {done} of {len(pairs)} changes made." + "".join("\n- " + s for s in said)

    def _view(self, a: Action) -> str:
        path = self._path(a.args.get("file", "") or a.body)
        if not path.is_file():
            raise LookupError(f"there is no file {self._name(path)}")
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except UnicodeDecodeError:
            return f"{self._name(path)} is not text ({path.stat().st_size:,} bytes)."
        first, last = 1, len(lines)
        if part := re.match(r"(\d+)\s*-\s*(\d+)", a.args.get("lines", "")):
            first, last = max(1, int(part.group(1))), min(len(lines), int(part.group(2)))
        text = "\n".join(lines[first - 1:last])
        return f"{self._name(path)}, lines {first}-{last} of {len(lines)}:\n{text[:24000]}" + ("\n[cut here]" if len(text) > 24000 else "")

    def _delete(self, a: Action) -> str:
        path = self._path(a.args.get("file", "") or a.body)
        if not path.is_file():
            raise LookupError(f"there is no file {self._name(path)}")
        path.unlink()
        self._changed()
        return f"{self._name(path)} is gone."

    def _undo(self, a: Action) -> str:
        p = self._open()
        online = self.docs if p.slug == WEBSITE else self.docs / "p" / p.slug
        online = online / "app" if (online / "app").is_dir() else online
        if p.status != "listed" or p.price_cents or not online.is_dir():
            return "Only for something free that is online now; of anything else there is no readable older copy."
        mine = self.book.folder(p) / "product"
        not_mine = pages.OWN if p.slug == WEBSITE else () if online.name == "app" else ("picture.png",)
        shutil.rmtree(mine, ignore_errors=True)
        shutil.copytree(online, mine, ignore=lambda d, names: [n for n in names if n in not_mine and Path(d) == online])
        self._changed()
        return f'The files in product/ of "{p.title}" are again as they are online: ' + ", ".join(self._name(f) for f in sorted(mine.rglob("*")) if f.is_file())

    # -- using it -----------------------------------------------------------------------------------------------
    def _try(self, a: Action) -> str:
        name, _, asked = (a.args.get("file", "") or "product/index.html").partition("?")
        path = self._path(name)
        if not path.is_file():
            raise LookupError(f"there is no file {self._name(path)}")
        folder = self.book.folder(self._open()) / self._name(path).split("/")[0]
        file = path.relative_to(folder.resolve()).as_posix()
        with self._around(folder, self.shop.counter) as folder:
            report, picture, _ = use_page(folder, file + (f"?{asked}" if asked else ""), a.body)
        self.pictures, self.screen = [picture] if picture else [], picture
        if picture and self._name(path).startswith("product/") and int.from_bytes(picture[16:20], "big") >= 800:  # a PNG's width: not the phone
            self.covers[self._open().slug] = picture
        return report

    def _look(self, a: Action) -> str:
        if not self.screen:
            return "There is no screen to look at yet: <try> it first."
        return self.look(self.screen, a.body or "How does it look?") or "Nobody could look at it just now."

    @contextlib.contextmanager
    def _around(self, folder: Path, counter: str = "") -> Iterator[Path]:
        """The website is opened with the other pages around it, as visitors will see it; anything else as it is."""
        p = self._open()
        if p.slug != WEBSITE:
            yield folder
            return
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            pages.stage(self.book, p, self.docs, Path(tmp) / "web", public_url=self.public_url, counter=counter)
            yield Path(tmp) / "web"

    def _print(self, a: Action) -> str:
        source, target = self._path(a.args.get("from", "")), self._path(a.args.get("to", ""))
        if not source.is_file():
            raise LookupError(f"there is no file {self._name(source)}")
        if target.suffix.lower() not in (".pdf", ".png"):
            raise ValueError("it can make .pdf and .png files")
        width, height = (min(4000, max(16, int(re.sub(r"\D", "", a.args.get(k, "")) or d))) for k, d in (("width", 1200), ("height", 800)))
        folder = self.book.folder(self._open()) / self._name(source).split("/")[0]
        print_page(folder, source.relative_to(folder.resolve()).as_posix(), target, width=width, height=height)
        self._changed()
        return f"{self._name(target)} made ({target.stat().st_size:,} bytes)."

    def _tool(self, a: Action) -> str:
        return self.workshop.keep(self.who, a)

    def _use(self, a: Action) -> str:
        given = self._path(a.args["from"]).read_text(encoding="utf-8") if a.args.get("from") else a.body.strip()
        try:
            text, data = self.workshop.use(a.args.get("tool", ""), given)
        except RuntimeError as exc:
            return f"The tool stopped with an error: {exc}"
        if not a.args.get("to"):
            return f"It returned:\n{text[:4000]}"
        path = self._path(a.args["to"])
        self._keep(path, data)
        self.touched.append(f"made {self._name(path)} with the tool {a.args.get('tool', '')}")
        return f"{self._name(path)} made ({len(data):,} bytes)."

    def _source(self, a: Action) -> str:
        return self.workshop.source(a.args.get("file", "") or a.body, a.args.get("lines", ""))

    def _change(self, a: Action) -> str:
        return self.workshop.propose(self.who, a)

    def _keep(self, path: Path, data: bytes, sure: bool = True) -> None:
        """sure=False: it cost something to make, so it is kept even when something is wrong with it."""
        if sure and (wrong := _not_what_it_says(path.name, data)):
            raise ValueError(wrong)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        self._changed()

    def _picture_file(self, a: Action) -> str:
        path = self._path(a.args.get("file", ""))
        if path.suffix.lower() not in (".jpg", ".jpeg"):
            raise ValueError("the picture is a JPEG, so call it something.jpg")
        self._keep(path, self.machines.picture(a.body))
        self.touched.append(f"made the picture {self._name(path)}")
        return f"{self._name(path)} made ({path.stat().st_size:,} bytes)."

    def _colab(self, a: Action) -> str:
        folder = a.args.get("to", "product").strip().strip("/") or "product"
        minutes = float(found.group()) if (found := re.search(r"\d+(?:\.\d+)?", a.args.get("minutes", ""))) else 10.0
        said, files = self.machines.job(self.who, file_body(a.body), gpu=a.args.get("gpu", ""), minutes=minutes, models=a.args.get("models", ""))
        for name, data in files.items():
            self._keep(self._path(f"{folder}/{name}"), data, sure=False)
        self.touched.append(f"ran a job on Colab: {said.splitlines()[0]}")
        return said + ("\nNew files: " + ", ".join(f"{folder}/{n} ({len(d):,} bytes)" + (f" BUT {wrong.split('. <print>')[0]}" if (wrong := _not_what_it_says(n, d)) else "") for n, d in files.items()) if files else "")

    # -- selling it ---------------------------------------------------------------------------------------------
    def _listing(self, a: Action) -> str:
        p = self._open()
        cents = p.price_cents
        if "price" in a.args:
            number = re.search(r"\d+(?:[.,]\d{1,2})?", a.args["price"])
            if not number and "free" not in a.args["price"].lower():
                raise ValueError(f'"{a.args["price"]}" is not a price')
            cents = round(float(number.group().replace(",", ".")) * 100) if number else 0
        if 0 < cents < 100 or cents > 99_999_900:
            raise ValueError("the shop takes prices from $1; 0 means free")
        if p.slug == WEBSITE and cents:
            raise ValueError("the studio's own website has no price")
        title = " ".join(html.unescape(a.args.get("title", "")).split())[:80]
        if title and p.slug != WEBSITE:
            other = self.book.find(title)
            if other and other is not p:
                raise ValueError(f'there is already a project called "{title}"')
            if title != p.title:
                p.names = [n for n in p.names if n != title] + [p.title]
            p.title = title  # the address stays what it was: links to it must keep working
        p.text, p.price_cents = a.body.strip()[:5000] or p.text, cents
        self._changed()
        self.touched.append(f'listing: "{p.title}", {pages.price(cents)}')
        out = " A version of it was already out for free; that one stays public." if cents and p.status == "listed" and p.sold_at == 0 else ""
        return f'Listing saved: "{p.title}", {pages.price(cents)}, {len(p.text.split())} words.{out}'

    def problems(self) -> List[str]:
        """What the program can see by itself, before it takes a teammate's time."""
        p, folder = self._open(), self.book.folder(self._open())
        files = [f for f in self.book.files(p) if f.is_relative_to(folder / "product")]
        found = [] if files else ["there are no files in product/"]
        if not p.text.strip() and p.slug != WEBSITE:
            found.append("there is no <listing> yet")
        found += [f"{f.relative_to(folder).as_posix()} is over 25 MB, more than the website takes" for f in files if f.stat().st_size > pages.MAX_FILE]
        if p.slug == WEBSITE and not (folder / "product" / "index.html").is_file():
            found.append("the website needs product/index.html")
        for part in ("product", "page"):
            if not (folder / part / "index.html").is_file():
                if part == "page" and (folder / "page").is_dir() and any((folder / "page").iterdir()):
                    found.append("page/ needs an index.html")
                continue
            with self._around(folder / part) as shown:  # without the program's own counter: it wants the internet, and no version of the website passed (2026-12-29)
                wrong, picture, seen = quick_check(shown, "index.html")
            # four agents and two buyers read past it on 2026-12-24
            twice = {"$" + pages.price(q.price_cents) for q in self.book.projects if q.price_cents > 0 and "$" + pages.price(q.price_cents) in (seen or {}).get("text", "")}
            wrong += [f"visitors read {t}, with two dollar signs" for t in sorted(twice)]
            found += [f"{part}/index.html: {w}" for w in wrong]
            if picture:
                (folder / "picture.png").write_bytes(self.covers.get(p.slug) or picture)
        found += filter(None, (_not_what_it_says(f.name, f.read_bytes()[:400]) for f in self.book.files(p)))
        for f in (f for f in self.book.files(p) if f.suffix == ".html"):
            text = f.read_text(encoding="utf-8", errors="replace")
            if re.search(r"""(?i)<meta[^>]+http-equiv=["']?refresh[^>]+url=\s*["']?(?:https?:)?//""", text) or re.search(r"""(?i)<form[^>]+action=["']?(?:https?:)?//""", text):
                found.append(f"{f.relative_to(folder).as_posix()} sends visitors or what they type to another website")
            if re.search(r"""(?i)autocomplete=["']?cc-|name=["']?(?:card.?number|cvc|cvv)""", text):
                found.append(f"{f.relative_to(folder).as_posix()} asks for card details; only the shop may do that")
        page = folder / "page" / "index.html"
        if p.price_cents > 0 and page.is_file() and "{{buy}}" not in page.read_text(encoding="utf-8", errors="replace"):
            found.append('page/index.html has no buy link: put <a href="{{buy}}"> in it')
        return found + self._given_away()

    def _given_away(self) -> List[str]:
        """Builds the public website with this project in it, aside, and looks what of the paid products is in there."""
        p = self._open()
        aside = self.book.folder(p).parent / f".{p.slug}-public"
        try:
            shutil.rmtree(aside, ignore_errors=True)
            if self.docs.is_dir():
                shutil.copytree(self.docs, aside, ignore=shutil.ignore_patterns("office"))
            if (self.book.folder(p) / "product").is_dir():
                pages.build(self.book, p, aside)
            return pages.given_away(self.book, p, aside)
        finally:
            shutil.rmtree(aside, ignore_errors=True)

    def _ready(self, a: Action) -> str:
        p = self._open()
        pages.licence(self.book, p)
        again = p.check.get("digest") == self.book.digest(p)
        if again and (p.check.get("passed") or p.check.get("second")):
            return f"This version was already checked{' twice' if p.check.get('second') else ''}: {self.about()}"
        p.check = {**p.check, "disputed": True} if again else p.check
        found = self.problems()
        if found:
            return "Not ready for a buyer yet:\n- " + "\n- ".join(found[:12])
        result = self.have_checked(p, self.who)
        if not result["says"]:
            return f"{result['by']} came to no verdict. That says nothing about it: ask again with <ready/>."
        p.check = {**result, "digest": self.book.digest(p), **({"second": True} if again else {})}
        passed = result["passed"]
        p.status = p.status if p.status == "listed" else "checked" if passed else "making"
        p.log(f"{result['by']} used it like a buyer: {'it works and is what the listing says' if passed else 'not good yet'}")
        self.touched.append(f'"{p.title}" was checked by {result["by"]}: {"passed" if passed else "not passed"}')
        return f"{result['by']} used it like a buyer. {'PASSED' if passed else 'NOT PASSED'}.\n{result['says']}" \
               + ("\nThis version can go out with <publish/>, or you can make it better first." if passed else
                  "\nChange what is wrong and ask again." + ("" if again else " If it is not true, <ready/> without a change gets you one second opinion, from somebody else."))

    def _publish(self, a: Action) -> str:
        p, dry = self._open(), self.shop.out.dry_run
        pages.licence(self.book, p)
        if not p.check.get("passed") or p.check.get("digest") != self.book.digest(p):
            return "This version has not passed a check yet: use <ready/> first."
        if p.price_cents > 0 and not self.shop.can_sell:
            return "The shop is not connected, so nothing can be sold right now. It could go out free, or wait. The owner can connect it."
        if taken := self._given_away():  # again: other things may have gone online since the check
            return "Not published:\n- " + "\n- ".join(taken)
        away = sorted({h for f in self.book.files(p) if f.suffix in (".html", ".js", ".md", ".txt", ".svg") for h in links_away(f.read_text(encoding="utf-8", errors="replace"), self.public_url, code=True)})
        dearer = p.status == "listed" and p.sold_at not in (-1, p.price_cents)
        if dearer:
            self._was_decided(p, "a new price for")
        self._go_out("new version" if p.status == "listed" else "new thing", f'put {"a new version of " if p.status == "listed" else ""}"{p.title}" online, {pages.price(p.price_cents)}'
                     + (f" (it was {pages.price(p.sold_at)})" if dearer else "") + ("; it then stays public for ever and can never be sold as something only buyers have" if p.price_cents <= 0 and p.status != "listed" and p.slug != WEBSITE else "")
                     + f". What people read about it: {p.text[:900]}" + (f"\nIt names other websites: {', '.join(away[:12])}" if away else ""),
                     *(["price"] if dearer else []))
        where = "" if p.slug == WEBSITE else f"p/{p.slug}/"
        url = f"{self.public_url}/{where}"
        link = self.shop.put_on_sale(p, pages.bundle(self.book, p), url, self.book.save) if p.price_cents > 0 else ""
        if p.price_cents <= 0 and p.shop.get("product"):  # it had a price before
            self.shop.take_off_sale(p)
        first, before = p.status != "listed", p.sold_at
        p.status, p.url, p.digest, p.works, p.practice, p.sold_at = "listed", url, self.book.digest(p), True, dry, p.price_cents
        p.online = {"title": p.title, "text": p.text, "price_cents": p.price_cents}
        p.listed = p.listed or now().isoformat(timespec="minutes")
        pages.build(self.book, p, self.docs, link=link, counter=self.shop.counter)
        pages.write_product_list(self.book, self.docs)
        p.log(f"{self.who} put {'it' if first else 'a new version'} online, {pages.price(p.price_cents)}")
        self.book.save()
        self.touched.append(f'PUBLISHED {"" if first else "a new version of "}"{p.title}" for {pages.price(p.price_cents)}'
                            + (f" (it was {pages.price(before)})" if not first and before not in (-1, p.price_cents) else ""))
        return f'"{p.title}" is out: {url} ({pages.price(p.price_cents)}). You can post about it on: {", ".join(self.places.open) or "nowhere yet"}.' \
               + (f" {missing}" if (missing := pages.front_page(self.book, self.docs)) else "")

    def _retire(self, a: Action) -> str:
        p = self._open()
        if p.slug == WEBSITE and p.status == "listed":
            return "The website stays up until a new version replaces it."
        if p.status == "listed":
            self._was_decided(p, "taking down")
            self._go_out("retire", f'take "{p.title}" offline for good. The reason given: {a.body.strip()[:500]}')
        self.shop.take_off_sale(p)
        pages.remove(p, self.docs)
        p.status, p.works, p.url = "retired", False, ""
        p.log(f"{self.who} retired it: {a.body.strip()}")
        pages.write_product_list(self.book, self.docs)
        self.touched.append(f'retired "{p.title}"')
        return "Retired."

    # -- telling people -----------------------------------------------------------------------------------------
    def _picture(self, a: Action) -> bytes:
        if not a.args.get("picture"):
            return b""
        if self.project is None:
            raise ValueError("a picture lies in a project: open one first")
        path = self._path(a.args["picture"])
        if path.suffix.lower() != ".png" or not path.is_file():
            raise LookupError(f"there is no picture {self._name(path)}; <print> makes one from a page")
        if path.stat().st_size > 950_000:
            raise ValueError("the picture is over 950 KB; print it smaller")
        return path.read_bytes()

    def _post(self, a: Action) -> str:
        p, named = self.project, self.book.named(f"{a.args.get('title', '')}\n{a.body}")
        if named and p not in named:  # 2026-12-29: a post about the table editor led to the UUID generator, which lay open
            p = named[0]
        url = p.url if p and p.status == "listed" else f"{self.public_url}/"
        leads = f" {{{{link}}}} in it leads to {url}." if "{{link}}" in a.body else ""
        place = a.args.get("where", "").strip().lower()
        not_there(place, a.body, a.args.get("title", ""))
        self.places.fits(place, a.body)
        if place != "dev.to":  # an article may name its sources; the teammate hears which
            self._only_own_links(a.body)
        if taken := pages.given_away(self.book, None, None, a.body):
            return "Not posted: " + "; ".join(taken)
        away = links_away(a.body, self.public_url)
        self._go_out("post", f"post on {place}: {a.args.get('title', '')}\n{a.body.strip()[:4000]}" + (f"\n{leads.strip()}" if leads else "") + (f"\nIt links to other websites: {', '.join(away)}" if away else ""))
        where = self.places.post(self.who, place, a.body, title=a.args.get("title", ""), project=p, url=url, picture=self._picture(a), alt=a.args.get("alt", ""))
        if p:
            p.log(f"{self.who} posted about it on {place}")
        self.touched.append(f"posted on {place}")
        if self.shop.out.dry_run:  # agents who looked for their post on the web called three working places dead
            return f"Posted: {where}.{leads} This sprint is a rehearsal: the post counts as sent but stays on this computer, so nobody, you included, can find it or a profile on the web. That says nothing about the place."
        return f"Posted: {where}.{leads} The program keeps an eye on it: answers, likes and visits come on the board by themselves, so nobody has to look for it."

    def _reply(self, a: Action) -> str:
        self._only_own_links(a.body)
        heard = next((h for h in self.places.data["answers"] if h["id"] == a.args.get("to", "").strip()), {})
        self._go_out("reply", f"answer somebody on {heard.get('place', '?')} in public: {a.body.strip()[:1500]}")
        where = self.places.answer(self.who, a.args.get("to", ""), a.body)
        self.touched.append(f"answered {a.args.get('to', '')}")
        return f"Answered: {where}"

    def _profile(self, a: Action) -> str:
        self._only_own_links(a.body)
        self._go_out("profile", f"change the studio's public profile on {a.args.get('where', '')}: {a.args.get('name', '')} - {a.body.strip()[:600]}")
        said = self.places.profile(a.args.get("where", ""), a.body, title=a.args.get("name", ""), picture=self._picture(a))
        self.touched.append(f"changed the profile on {a.args.get('where', '')}")
        return said

    def _account(self, a: Action) -> str:
        site, picture = a.args.get("site", ""), self._picture(a)
        self._go_out("account", f"ask for an account of the studio on {site} (sign-up page {a.args.get('link', '-')}), because: {a.args.get('why', '-')[:400]}\nIts name and public profile text: {a.args.get('name', '-')} - {re.sub(r'<connect.*?(?:</connect>|$)', '', a.body, flags=re.DOTALL).strip()[:900]}")
        shown = ""
        if picture:  # the owner, and Nostr, need an address for it
            name = re.sub(r"[^a-z0-9.-]", "", site.lower().split("//")[-1].split("/")[0]) or "account"
            (self.docs / "pictures").mkdir(parents=True, exist_ok=True)
            (self.docs / "pictures" / f"{name}.png").write_bytes(picture)
            shown = f"{self.public_url}/pictures/{name}.png"
        about = re.sub(r"<connect.*?(?:</connect>|\Z)", "", a.body, flags=re.DOTALL).strip()
        said, sheet = self.places.want(self.who, site, about, name=a.args.get("name", ""), link=a.args.get("link", ""), rules=a.args.get("rules", ""),
                                       key=a.args.get("key", ""), why=a.args.get("why", ""), picture=shown, connect=a.body)
        if sheet:
            self.tell_owner(self.who, f"An account on {site}", sheet)
        self.touched.append(f"asked for an account on {site}" if sheet else f"account on {site}: {said}")
        return said


_BEGINS = {".png": (b"\x89PNG",), ".jpg": (b"\xff\xd8",), ".jpeg": (b"\xff\xd8",), ".gif": (b"GIF8",), ".webp": (b"RIFF",), ".wav": (b"RIFF",), ".pdf": (b"%PDF",), ".zip": (b"PK",),
           ".mp3": (b"ID3", b"\xff\xfb", b"\xff\xf3", b"\xff\xf2"), ".ogg": (b"OggS",), ".woff2": (b"wOF2",)}


def _not_what_it_says(name: str, data: bytes) -> str:
    """A picture that is really text looks like a file and opens for nobody."""
    kind = Path(name).suffix.lower()
    if kind not in _BEGINS or data.startswith(_BEGINS[kind]):
        return ""
    really = "an SVG, so call it .svg" if b"<svg" in data[:400] else "text" if data[:200].isascii() else "something else"
    return f"{name} is not a real {kind[1:].upper()} file; what is in it is {really}. <print> makes a real PNG or PDF from a page, a tool can return the data: address of a canvas"


def _smells(path: Path, text: str) -> str:
    """Leftovers that a buyer would trip over."""
    if path.suffix.lower() not in (".html", ".js", ".css", ".md", ".txt", ".svg"):
        return ""
    found = sorted({m.group().strip() for m in re.finditer(
        r"(?i)lorem ipsum|\bTODO\b|your (?:code|content) here|(?:rest|remainder) of (?:the )?(?:code|file|content)[^\n]{0,20}|coming soon", text)})
    return f" It still says: {', '.join(found[:4])}." if found else ""
