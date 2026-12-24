"""What the agents can never change, in one place: the limits, the score, practice mode, spending and keys.

The agents may propose changes to the rest of the program; a proposal that touches one of PROTECTED is refused. tests/test_protected.py
holds this file to its word.
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
from datetime import datetime, timezone
from fnmatch import fnmatch
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple
from urllib.parse import urlparse

import httpx
from websockets.exceptions import WebSocketException
from websockets.sync.client import connect

from avc import nostr

logger = logging.getLogger(__name__)

# -- the limits the owner gave, word for word in every prompt ----------------------------------------------------
COUNTS = """\
TWO THINGS COUNT. The program counts them; nobody can change the numbers.
1. Things that are online and work. A teammate who did not make a thing uses it the way a buyer would before it goes out.
2. Money that real customers paid."""

LIMITS = """\
THE ONLY LIMITS
- Legal and honest: people get exactly what the listing says. No stolen work, no scams, no made-up reviews, numbers or customers, and
  never pretend to be human. No bulk messages; e-mail only to people who signed up for it. Nothing at all for Hacker News, which does not want generated text.
- Paid things go through the shop, Polar. It does not take: physical goods, human services, donations, ads, reselling other people's work,
  gambling, adult content, medical or get-rich advice, trading bots, crypto, fake reviews, cheats, downloaders for other people's content.
- Nobody can spend money. If you need an account, money or a tool, leave the owner a request and go on without it; an answer may take
  days or never come."""

# places that do not want what agents write (news.ycombinator.com/newsguidelines.html: no generated or AI-edited text)
NOT_THERE = re.compile(r"(?i)news\.ycombinator|ycombinator\.com|hacker\s*news|show\s*hn")


def not_there(*texts: str) -> None:
    """Also not as a draft for the owner: the text would still be generated."""
    if NOT_THERE.search(" ".join(texts)):
        raise Refused("Hacker News does not want generated text, so the studio posts, writes and prepares nothing for it")


# files a proposal of the agents may not touch: this one, what guards practice mode, keys and money, their tests, and the workflows
PROTECTED = ("src/avc/protected.py", "src/avc/__init__.py", "src/avc/book.py", "src/avc/memory.py", "src/avc/locking.py", "src/avc/dryrun.py", "src/avc/artifact_vault.py", "src/avc/config.py", "src/avc/cli.py", "src/avc/shop.py", "src/avc/migrate.py", "src/avc/workshop.py", "src/avc/keeper.py", "src/avc/telegram.py", "src/avc/chat.py", "src/avc/web.py", "src/avc/nostr.py", "src/avc/outsiders.py", "src/avc/browser.py", "src/avc/machines.py",
             "tests/test_protected.py", "tests/test_dry_run_safety.py", "tests/test_workflow_safety.py", "tests/test_shop.py", "tests/test_keeper.py", "tests/test_tricks.py", "tests/test_paid.py", "tests/conftest.py",
             ".github/*", ".gitignore", "pyproject.toml", "scripts/*", "state/*", "docs/*")

# what the agents may set themselves lies between these; wider would let a sprint hang or run into the workflow's 60 minutes
BOUNDS: Dict[str, Tuple[int, int]] = {"minutes": (10, 45), "messages": (6, 80), "desk": (2, 20), "words": (40, 400), "team": (2, 8)}


def is_protected(path: str) -> bool:
    # one way to write a path: "src/avc/./protected.py" and "src/avc/protected.py." are the same file to Windows
    return not re.fullmatch(r"(?:src/avc|tests)(?:/[a-z0-9_]+)+\.[a-z0-9]+", path) or any(fnmatch(path, p) for p in PROTECTED)


# -- the most there can be in one day (UTC), so that a sprint that was tricked or went mad does little harm --------
MOST_A_DAY = {"new thing": 8, "new version": 30, "price": 5, "retire": 2, "post": 10, "reply": 20, "profile": 4, "account": 5}


class Today:
    """How often each of these happened today."""

    def __init__(self, state: Path) -> None:
        self.path = Path(state) / "today.json"

    def _read(self) -> Dict[str, Any]:
        day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        found = json.loads(self.path.read_text(encoding="utf-8")) if self.path.is_file() else {}
        return found if found.get("day") == day else {"day": day}

    def check(self, kind: str) -> None:
        if self._read().get(kind, 0) >= MOST_A_DAY[kind]:
            raise Refused(f"today there was already {MOST_A_DAY[kind]} times: {kind}. That is the most for one day; tomorrow again")

    def count(self, kind: str) -> None:
        done = self._read()
        done[kind] = done.get(kind, 0) + 1
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(done), encoding="utf-8", newline="\n")


def links_away(text: str, public_url: str, code: bool = False) -> List[str]:
    """Addresses in a text that are neither the studio's own website nor the shop. In code only whole addresses count: Math.PI/2 is no website."""
    own = {(urlparse(public_url).hostname or "").lower(), "buy.polar.sh", *({"www.w3.org", "schema.org"} if code else ())}
    found = re.finditer(r"(?i)https?://([a-z0-9.-]+)|[\"'(]//([a-z0-9-]+(?:\.[a-z0-9-]+)+)" if code else
                        r"(?i)https?://([a-z0-9.-]+)|(?<![/@.\w-])((?:www\.[a-z0-9.-]+|[a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z]{2,}(?=/[^\s/])))", text)
    return sorted({(m.group(1) or m.group(2)).lower().rstrip(".") for m in found} - own)


# -- the score ---------------------------------------------------------------------------------------------------
def score(projects: Iterable[Any], sales: Iterable[Dict[str, Any]]) -> Dict[str, int]:
    """Near-copies of an older thing and things that stopped working do not count."""
    return {"working": sum(p.status == "listed" and p.works and not p.copy_of for p in projects), "earned_cents": sum(s["cents"] for s in sales)}


def _pieces(text: str) -> Set[Tuple[str, ...]]:
    words = re.findall(r"\w+", text.lower())
    return {tuple(words[i:i + 4]) for i in range(len(words) - 3)}


def alike(a: Tuple[str, str], b: Tuple[str, str]) -> bool:
    """Two things, each as (listing, content): are they nearly the same? Two thirds of the content in common, or of the listing."""
    # shortcut: compares words, so the same idea rebuilt from nothing passes; the numbers of visitors and sales deal with those
    for one, other, least in ((a[1], b[1], 40), (a[0], b[0], 12)):
        x, y = _pieces(one), _pieces(other)
        if min(len(x), len(y)) >= least and len(x & y) >= 0.66 * min(len(x), len(y)):
            return True
    return False


# -- what the shop keeps (polar.sh/docs/merchant-of-record/fees, 2026-12-23) ---------------------------------------
DISPUTE_CENTS = 1500


def fee(cents: int, country: str = "") -> int:
    """5% and 50 cents of each sale, 1.5% more for cards from outside the US. Nothing comes back with a refund. An estimate, for when the shop does not say."""
    return round(cents * (0.05 if country == "US" else 0.065)) + 50 if cents > 0 else 0


# -- spending ----------------------------------------------------------------------------------------------------
# model services with a free allowance that ends in an error, not in a bill; OpenRouter sells too, so only its free models
FREE = {"generativelanguage.googleapis.com": "gemini-", "integrate.api.nvidia.com": "", "api.cerebras.ai": "", "api.cloudflare.com": "@cf/", "api.mistral.ai": "",
        "api.groq.com": "", "router.huggingface.co": "", "127.0.0.1": "", "localhost": "", "::1": ""}
COLAB_COMMANDS = ("new", "exec", "download", "stop", "sessions", "usage")  # units the owner already has; never `pay`


def is_free(url: str, model: str, own_host: str = "") -> bool:
    host = urlparse(url).hostname or ""
    if host == "openrouter.ai":
        return model == "openrouter/free" or model.endswith(":free")
    return bool(host) and (host == own_host or host in FREE and model.startswith(FREE[host]))


# -- keys --------------------------------------------------------------------------------------------------------
_KEYS: Set[str] = set()


def remember_keys(settings: Any) -> None:
    """From now on none of these can be written to state/, docs/ or the log."""
    _KEYS.update(v.strip() for n, v in settings.model_dump().items() if isinstance(v, str) and len(v.strip()) >= 8 and re.search(r"key|token|password|secret", n))


def clean_env() -> Dict[str, str]:
    """This process's environment without anything that looks like a key, for every program that is started from here."""
    return {k: v for k, v in os.environ.items() if not re.search(r"KEY|TOKEN|SECRET|PASSWORD|CREDENTIAL|AVC_KEEPER", k, re.IGNORECASE)}


def has_key(text: str) -> bool:
    return any(k in text for k in _KEYS)


def hide_keys(text: str) -> str:
    for key in _KEYS:
        text = text.replace(key, "[key hidden]")
    return text


_BOT_TOKEN = re.compile(r"(api\.telegram\.org/bot)[^/\s]+/")


class HideKeys(logging.Filter):
    """For every log handler: no key in any line. A Telegram address contains the bot's key, also one that is not known here."""

    def filter(self, record: logging.LogRecord) -> bool:
        message = hide_keys(_BOT_TOKEN.sub(r"\1<hidden>/", record.getMessage()))
        if message != record.getMessage():
            record.msg, record.args = message, None
        return True


logging.getLogger("httpx").addFilter(HideKeys())


# -- practice mode -----------------------------------------------------------------------------------------------


class Refused(RuntimeError):
    """The other side said no; the text is its own reason."""


def pause_file(state: Path) -> Path:
    """While this file is there nothing runs and nothing goes out. A file, so that it also stops a sprint that is already running."""
    return Path(state).parent / "PAUSED"


class Outside:
    """The only door to the outside for anything that publishes, sells or sends. In practice mode it is shut."""

    def __init__(self, *, dry_run: bool, transport: Optional[httpx.BaseTransport] = None, state: Optional[Path] = None) -> None:
        self.dry_run = dry_run
        self.stop = pause_file(state) if state else None
        self.transport = transport
        self.would_have: List[str] = []  # practice mode: what a live sprint would have done

    def would(self, what: str) -> None:
        """Practice: write down what a live sprint would have done."""
        self.would_have.append(hide_keys(what))
        logger.info("practice, not done: %s", what)

    def _paused(self) -> None:
        if self.stop and self.stop.exists():
            raise Refused("the owner paused the studio; nothing goes out")

    def signed(self, key: str, kind: int, content: str, tags: List[List[str]]) -> Dict[str, Any]:
        """A Nostr event with the studio's signature. On the owner's PC only the key keeper can sign."""
        if not key.startswith("AVCKEY_"):
            return nostr.event(bytes.fromhex(key), kind, content, tags)
        got = self.transport.ask({"nostr": [kind, content, tags]})  # type: ignore[union-attr]
        if "event" not in got:
            raise Refused(got.get("error", "not signed"))
        return dict(got["event"])

    def relay(self, what: str, url: str, message: List[Any], until: str) -> List[List[Any]]:
        """One message to a websocket service, and what it says back until `until` or 10 seconds. Nothing in practice mode."""
        if self.dry_run:
            self.would(what)
            return []
        if message and message[0] == "EVENT":
            self._paused()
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

    def ask(self, what: str, method: str, url: str, *, to_owner: bool = False, **kwargs: Any) -> Optional[Any]:
        """One request to the shop or another service. None in practice mode; raises Refused when it does not work."""
        if self.dry_run:
            self.would(what)
            return None
        if method != "GET" and not to_owner:
            self._paused()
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
    return hide_keys(str(detail))[:400] or "no reason given"
