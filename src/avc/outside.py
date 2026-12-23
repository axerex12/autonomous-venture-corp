"""The only door to the outside for anything that publishes, sells or sends. In practice mode it is shut."""

from __future__ import annotations

import json
import logging
import re
import time
from typing import Any, List, Optional

import httpx
from websockets.exceptions import WebSocketException
from websockets.sync.client import connect

logger = logging.getLogger(__name__)
_BOT_TOKEN = re.compile(r"(api\.telegram\.org/bot)[^/\s]+/")


class _HideBotToken(logging.Filter):
    """httpx logs every address, and a Telegram address contains the bot's key."""

    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        if "api.telegram.org/bot" in message:
            record.msg, record.args = _BOT_TOKEN.sub(r"\1<hidden>/", message), None
        return True


logging.getLogger("httpx").addFilter(_HideBotToken())


class Refused(RuntimeError):
    """The other side said no; the text is its own reason."""


class Outside:
    def __init__(self, *, dry_run: bool, transport: Optional[httpx.BaseTransport] = None) -> None:
        self.dry_run = dry_run
        self.transport = transport
        self.would_have: List[str] = []  # practice mode: what a live sprint would have done

    def would(self, what: str) -> None:
        """Practice: write down what a live sprint would have done."""
        self.would_have.append(what)
        logger.info("practice, not done: %s", what)

    def relay(self, what: str, url: str, message: List[Any], until: str) -> List[List[Any]]:
        """One message to a websocket service, and what it says back until `until` or 10 seconds. Nothing in practice mode."""
        if self.dry_run:
            self.would(what)
            return []
        heard: List[List[Any]] = []
        try:
            with connect(url, open_timeout=10, close_timeout=2, max_size=2_000_000) as link:
                link.send(json.dumps(message, ensure_ascii=False))
                ends = time.monotonic() + 10
                while time.monotonic() < ends:
                    got = json.loads(link.recv(timeout=max(0.1, ends - time.monotonic())))
                    if isinstance(got, list) and got:
                        heard.append(got)
                        if got[0] == until:
                            break
        except (OSError, ValueError, WebSocketException) as exc:
            logger.info("%s: %s did not work (%s)", what, httpx.URL(url).host, type(exc).__name__)
        return heard

    def ask(self, what: str, method: str, url: str, **kwargs: Any) -> Optional[Any]:
        """One request to the shop or another service. None in practice mode; raises Refused when it does not work."""
        if self.dry_run:
            self.would(what)
            return None
        host = httpx.URL(url).host  # never the whole address in an error: it can hold a key
        try:
            with httpx.Client(timeout=60, transport=self.transport) as client:
                resp = client.request(method, url, **kwargs)
        except httpx.HTTPError as exc:
            raise Refused(f"{what}: {host} could not be reached ({type(exc).__name__})") from None
        if resp.is_error:
            raise Refused(f"{what}: {host} answered {resp.status_code}: {_reason(resp)}")
        try:
            return resp.json()
        except ValueError:
            return {"_headers": dict(resp.headers)}


def _reason(resp: httpx.Response) -> str:
    try:
        data = resp.json()
        detail = data.get("detail") or data.get("error") or data.get("message") or "" if isinstance(data, dict) else ""
    except ValueError:
        return "no reason given"
    if isinstance(detail, list):
        detail = "; ".join(f"{'.'.join(map(str, d.get('loc') or []))}: {d.get('msg')}" for d in detail if isinstance(d, dict))
    return str(detail)[:400] or "no reason given"
