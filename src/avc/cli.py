"""The command line: `avc sprint`, and a few commands for the owner."""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import sys
import zlib
from typing import List, Optional

from avc import gaming, keeper, pages
from avc.book import WEBSITE, Book
from avc.chat import Chat, NoModel, build_eyes, build_providers
from avc.config import Settings
from avc.dryrun import practice_copy
from avc.locking import SprintProcessLock
from avc.migrate import migrate
from avc.mock import MockChat
from avc.office import write_office
from avc.protected import HideKeys, Outside, pause_file, remember_keys
from avc.shop import Shop
from avc.studio import Sprint
from avc.trials import try_models
from avc.telegram import Telegram, command
from avc.web import Web


def sprint(settings: Settings, *, mock: bool = False) -> int:
    if mock or settings.llm_backend == "local":
        settings.dry_run = True  # a pretend model never publishes, and "local" is only for practising
    net = keeper.borrow()
    if not settings.dry_run and net is None:
        print("A live sprint is started with `avc live`: only then are the keys kept away from it.", file=sys.stderr)
        return 5
    live_url = settings.public_url
    lock = SprintProcessLock(settings.dry_runs if settings.dry_run else settings.state)
    if not lock.acquire(blocking=False):
        print("Another sprint is running.")
        return 3
    try:
        if settings.dry_run:
            print(f"PRACTICE: nothing is published, sold or sent. Outputs: {practice_copy(settings)}")
        old_site = settings.docs.parent / "docs"
        migrate(settings.state, old_site if settings.moved and old_site.is_dir() else settings.docs)
        book = Book(settings.state)
        if settings.moved and settings.docs != old_site and pages.move(old_site, settings.docs, live_url):
            for p in book.projects:
                if p.status == "listed" and p.url:
                    same = {v for v in (p.digest, p.check.get("digest")) if v == book.digest(p)}
                    pages.readdress([*book.files(p), *settings.docs.rglob("*.html")], p.url.removesuffix(f"p/{p.slug}/"), f"{live_url}/")
                    p.text = p.text.replace(p.url.removesuffix(f"p/{p.slug}/"), f"{live_url}/")
                    new = book.digest(p)  # still the version that was checked and is online
                    p.digest, p.check = new if p.digest in same else p.digest, {**p.check, **({"digest": new} if p.check.get("digest") in same else {})}
                    if p.online:
                        p.online["text"] = str(p.online["text"]).replace(p.url.removesuffix(f"p/{p.slug}/"), f"{live_url}/")
                    p.url = f"{live_url}/" if p.slug == WEBSITE else f"{live_url}/p/{p.slug}/"
            book.save()
        outside = Outside(dry_run=settings.dry_run, transport=net, state=settings.state)
        telegram = Telegram(settings, outside)
        telegram.read(book)
        if book.studio.paused or pause_file(book.dir).exists():
            book.save()
            print("The studio is paused.")
            return 0
        chat = MockChat(seed=zlib.crc32(str(settings.state).encode()), seconds=settings.seconds) if mock else Chat(
            build_providers(settings), seconds=settings.seconds, max_calls=settings.sprint_calls, eyes=build_eyes(settings), transport=net)
        playing = gaming.watch() if settings.llm_backend == "pc" and not mock else lambda: False
        chat.stopped = lambda: telegram.paused(book) or playing()
        chat.limit(book.studio.settings["minutes"] * 60)
        shop = Shop(settings, outside)
        if chat.providers and chat.seconds_left() > 900:
            try_models(book, chat.providers, 240, chat.transport)
        run = Sprint(book, chat, shop, Web(), settings.docs, public_url=live_url, tell=telegram.send)  # type: ignore[arg-type]
        ended = run.run()
        pages.write_product_list(book, settings.docs)
        write_office(book, settings.docs)
        if key := run.places.data.get("indexnow"):
            (settings.docs / f"{key}.txt").write_text(key, encoding="utf-8")
        run.places.save()
        pages.sitemap(book, settings.docs, live_url)
        pages.site_files(settings.docs)
        telegram.send(report(book, run, ended, live_url))
    except NoModel as exc:
        print(f"No sprint: {exc}", file=sys.stderr)
        return 2
    finally:
        lock.release()
    score = book.score()
    print(f"[{run.id}] {ended} | {sum(m['kind'] == 'talk' for m in run.talk)} messages, {run.decisions} decisions | "
          + ("; ".join(run.published) or "nothing published") + f" | score: {score['working']} online, ${score['earned_cents'] / 100:.2f}")
    if settings.dry_run:
        print("A live sprint would have done:\n" + ("\n".join(f"- {w[:200]}" for w in outside.would_have) or "- nothing"))
    return 1 if ended.startswith("error") or not run.talk else 0


def news(published: List[str]) -> str:
    """One line for each thing that went online, however many versions of it."""
    seen = {}
    for title, again, cost, was in (m.group(2, 1, 3, 4) for m in (re.fullmatch(r'PUBLISHED (a new version of )?"(.*)" for (\S+)(?: \(it was (\S+)\))?', line) for line in published) if m):
        old = seen.get(title, (not again, was, cost))
        seen[title] = (old[0], old[1] or was, cost)
    return "\n".join(f"{'New' if new else 'Updated'}: {title}, " + (f"now {cost} (was {was})" if was and was != cost and not new else cost) for title, (new, was, cost) in seen.items())


def report(book: Book, run: Sprint, ended: str, url: str) -> str:
    score = book.score()
    lines = [f"Sprint {book.studio.sprints}: {score['working']} online and working, ${score['earned_cents'] / 100:.2f} earned.",
             news(run.published), run.diary, f"It ended early: {ended}" if ended not in ("done", "time was up") else "", url]
    return "\n\n".join(line for line in lines if line)


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="avc", description="A studio run by AI agents")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("sprint", help="run one sprint (practice unless AVC_DRY_RUN=false or --live)")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--live", action="store_true")
    p.add_argument("--mock-llm", action="store_true", help="play the sprint without a model, to check for crashes")
    p = sub.add_parser("live", help="one live sprint on this PC, with the keys kept in a process of their own")
    p.add_argument("--practice", action="store_true", help="the same, but on a copy and with nothing going out")
    p = sub.add_parser("keys", help="the keys for live sprints: list, add, import a file, remove")
    p.add_argument("what", nargs="?", default="list", choices=("list", "add", "import", "remove"))
    p.add_argument("name", nargs="?", default="")
    p.add_argument("--site", default="", help="for AVC_PLACE_n_KEY: the address it may go to")
    for name, text in (("status", "score and projects"), ("pause", "stop future sprints"), ("resume", "start them again"), ("requests", "what the agents ask for")):
        sub.add_parser(name, help=text)
    for name in ("yes", "no"):
        p = sub.add_parser(name, help=f"answer {name} to a request")
        p.add_argument("request_id")
        p.add_argument("note", nargs="?", default="")
    args = parser.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        getattr(stream, "reconfigure", lambda **k: None)(line_buffering=True, encoding="utf-8", errors="replace")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s", datefmt="%H:%M:%S")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    for handler in logging.getLogger().handlers:
        handler.addFilter(HideKeys())
    if args.command == "keys":
        print(keeper.manage(args.what, args.name, args.site))
        return 0
    settings = Settings(_env_file=None) if os.environ.get("AVC_KEEPER") else Settings()  # type: ignore[call-arg]  # started by the keeper: no file with keys is read
    remember_keys(settings)
    if args.command == "live":
        return keeper.live(settings.root_dir, settings.state, seconds=settings.seconds, practice=args.practice)
    if args.command == "sprint":
        if args.dry_run or args.live:
            settings.dry_run = args.dry_run
        return sprint(settings, mock=args.mock_llm)
    lock = SprintProcessLock(settings.state)
    if args.command not in ("status", "requests") and not lock.acquire(blocking=False):  # the sprint would write over the answer
        if args.command == "pause":
            pause_file(settings.state).touch()
            print("Paused: the sprint that is running stops too.")
            return 0
        print("A sprint is running. Try again when it is done.")
        return 3
    book = Book(settings.state)
    print(command(book, "/" + args.command, getattr(args, "request_id", ""), getattr(args, "note", "")))
    if args.command == "status":
        print(json.dumps([{k: getattr(p, k) for k in ("title", "status", "price_cents", "url", "works")} for p in book.projects], indent=2))
    else:
        book.save()
    lock.release()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
