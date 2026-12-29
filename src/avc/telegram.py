"""The owner's phone: a short report after each sprint, the agents' requests, and the owner's answers."""

from __future__ import annotations

import logging
import re
import time
from typing import List

from avc.book import Book
from avc.config import Settings
from avc.protected import Outside, Refused, pause_file

logger = logging.getLogger(__name__)
_KEY = re.compile(r"\b(?:AIza|sk_|gh[ps]_|polar_|gsk_|hf_|nvapi-|\d{8,}:)[\w-]{16,}")  # the state folder is public


class Telegram:
    def __init__(self, settings: Settings, outside: Outside) -> None:
        self.s, self.out = settings, outside
        self.looked = time.monotonic()

    def _call(self, what: str, http: str, method: str, **kwargs: object) -> dict:
        """A Telegram problem never stops a sprint."""
        if not self.out.dry_run and not (self.s.telegram_bot_token and self.s.telegram_chat_id):
            return {}
        try:
            return self.out.ask(what, http, f"https://api.telegram.org/bot{self.s.telegram_bot_token.strip()}/{method}", **kwargs) or {}
        except Refused as exc:
            logger.warning("telegram: %s", exc)
            return {}

    def send(self, text: str) -> None:
        text = text.replace("**", "")  # the models write bold that way; here it would only show as stars
        self._call(f"tell the owner: {text[:300]}", "POST", "sendMessage",
                   to_owner=True, json={"chat_id": self.s.telegram_chat_id.strip(), "text": text[:4096], "disable_web_page_preview": True})

    def paused(self, book: Book) -> bool:
        """Asked before everything a model says: the owner's messages are read once a minute, so /pause also stops a sprint that is running."""
        if time.monotonic() - self.looked > 60 and not self.out.dry_run:
            self.looked = time.monotonic()
            self.read(book)
        return pause_file(book.dir).exists()

    def read(self, book: Book) -> List[str]:
        """The owner's commands since the last sprint. Only the owner's own chat counts."""
        got = self._call("read the owner's messages", "GET", "getUpdates", params={"offset": book.studio.telegram_offset, "timeout": 0})
        done: List[str] = []
        for update in got.get("result", []):
            book.studio.telegram_offset = max(book.studio.telegram_offset, int(update.get("update_id", 0)) + 1)
            message = update.get("message") or {}
            if str((message.get("chat") or {}).get("id", "")) != self.s.telegram_chat_id.strip():
                continue
            words = str(message.get("text") or "").split(maxsplit=2)
            if words and words[0].startswith("/"):
                answer = command(book, words[0].split("@")[0].lower(), *words[1:])
                done.append(words[0])
                if answer:
                    self.send(answer)
        return done


def command(book: Book, name: str, request_id: str = "", note: str = "") -> str:
    """One owner command; also used by the command line."""
    if name in ("/pause", "/resume"):
        book.studio.paused = name == "/pause"
        if book.studio.paused:
            pause_file(book.dir).touch()
        else:
            pause_file(book.dir).unlink(missing_ok=True)
        return "Paused. A running sprint stops within a minute, nothing goes out, and no sprint starts until /resume." if book.studio.paused else "Back on."
    if name == "/status":
        score = book.score()
        return f"{'Paused' if book.studio.paused else 'Running'}. {book.studio.sprints} sprints, {score['working']} online and working, ${score['earned_cents'] / 100:.2f} earned."
    if name == "/requests":
        return "\n\n".join(f"{r.id} ({r.who}): {r.title}\n{r.text}" for r in book.requests if r.status == "open") or "No open requests."
    if name in ("/yes", "/no", "/resolve", "/decline"):
        request = next((r for r in book.requests if r.id == request_id), None)
        if not request:
            return f"There is no request {request_id or '(add its number, like r3)'}. /requests shows the open ones."
        request.status, request.answer = ("yes" if name in ("/yes", "/resolve") else "no"), _KEY.sub("[key removed]", note.strip())[:1000]
        return f"Got it: {request.status} to \"{request.title}\". The studio sees your answer from now on."
    return ""
