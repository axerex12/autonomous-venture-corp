"""Live sprints on the owner's PC, with the keys in a process of their own.

`avc live` reads the keys, starts the sprint as a second process without them, and lends each key only to the service it belongs to: the
sprint sends a request with a stand-in like AVCKEY_POLAR_ACCESS_TOKEN_YEK, the keeper checks address, path and today's number, puts the real
key in and sends it. So neither a model nor anything the agents make can ever see a key. The keys are encrypted for this Windows account.
"""

from __future__ import annotations

import base64
import contextlib
import getpass
import json
import logging
import os
import re
import subprocess
import sys
import threading
import time
from multiprocessing.connection import Client, Connection, Listener
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

import httpx

from avc import artifact_vault, nostr
from avc.locking import SprintProcessLock
from avc.protected import clean_env

logger = logging.getLogger(__name__)
MARK = re.compile(r"AVCKEY_([A-Z0-9_]+)_YEK")
# secret -> (the only addresses it may go to, how many writes a day at most; 0 = a model or a counter, no limit)
WHERE: Dict[str, Tuple[str, int]] = {
    "GEMINI_API_KEY": (r"generativelanguage\.googleapis\.com/v1beta/openai/chat/completions", 0), "GROQ_API_KEY": (r"api\.groq\.com/openai/v1/chat/completions", 0),
    "OPENROUTER_API_KEY": (r"openrouter\.ai/api/v1/chat/completions", 0), "CEREBRAS_API_KEY": (r"api\.cerebras\.ai/v1/chat/completions", 0),
    "NVIDIA_API_KEY": (r"integrate\.api\.nvidia\.com/v1/chat/completions", 0), "MISTRAL_API_KEY": (r"api\.mistral\.ai/v1/chat/completions", 0),
    "HF_API_TOKEN": (r"router\.huggingface\.co/v1/chat/completions", 0), "CLOUDFLARE_API_TOKEN": (r"api\.cloudflare\.com/client/v4/accounts/\w+/ai/.+", 0),
    "GOATCOUNTER_API_TOKEN": (r"[a-z0-9-]+\.goatcounter\.com/api/v0/stats/\w+", 0),
    # no payouts, no refunds, no customers: only what putting something on sale and counting the sales needs
    "POLAR_ACCESS_TOKEN": (r"api\.polar\.sh/v1/(?:files|benefits|products|checkout-links|orders|disputes)/.*", 250),
    "TELEGRAM_BOT_TOKEN": (r"api\.telegram\.org/bot[^/]+/(?:getUpdates|sendMessage|sendPhoto)", 60),
    "BLUESKY_APP_PASSWORD": (r"bsky\.social/xrpc/com\.atproto\.server\.createSession", 20), "DEVTO_API_KEY": (r"dev\.to/api/articles", 3),
    "MASTODON_ACCESS_TOKEN": ("", 40),  # its address is MASTODON_URL
    **{f"AVC_PLACE_{i}_KEY": ("", 5) for i in range(1, 6)},  # the owner says which site when saving the key
}
NEVER = ("AVC_ARTIFACT_KEY",)  # used by the keeper itself, lent to nobody
PLAIN = ("CLOUDFLARE_ACCOUNT_ID", "BLUESKY_HANDLE", "MASTODON_URL", "TELEGRAM_CHAT_ID", "TELEGRAM_CHANNEL", "AVC_GOATCOUNTER_CODE", "AVC_STOREFRONT_BASE_URL", "GITHUB_REPO_SLUG")
NAMES = (*WHERE, *NEVER, *PLAIN)


def stand_in(name: str) -> str:
    return f"AVCKEY_{name}_YEK"


# -- where the keys are kept -------------------------------------------------------------------------------------
def _windows(data: bytes, lock: bool) -> bytes:
    """Windows' own encryption for this user account (DPAPI)."""
    import ctypes
    from ctypes import wintypes

    class Blob(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_char))]

    given, made = Blob(len(data), ctypes.cast(ctypes.create_string_buffer(data, len(data)), ctypes.POINTER(ctypes.c_char))), Blob()
    call = ctypes.windll.crypt32.CryptProtectData if lock else ctypes.windll.crypt32.CryptUnprotectData
    if not call(ctypes.byref(given), None, None, None, None, 1, ctypes.byref(made)):
        raise OSError("Windows could not open the keys; they only open for the account that saved them")
    try:
        return ctypes.string_at(made.data, made.size)
    finally:
        ctypes.windll.kernel32.LocalFree(ctypes.cast(made.data, ctypes.c_void_p))


class Keys:
    """~/.avc/keys: outside the repository, encrypted on Windows, readable for this user only elsewhere."""

    def __init__(self, folder: Optional[Path] = None) -> None:
        self.folder = folder or Path.home() / ".avc"
        self.path = self.folder / "keys"
        self.all: Dict[str, str] = {}
        if self.path.is_file():
            data = self.path.read_bytes()
            self.all = json.loads(_windows(data, False) if sys.platform == "win32" else data)

    def save(self) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        data = json.dumps(self.all).encode()
        self.path.touch(mode=0o600)
        self.path.write_bytes(_windows(data, True) if sys.platform == "win32" else data)

    def put(self, name: str, value: str, site: str = "") -> None:
        name = name.strip().upper()
        if name not in NAMES:
            raise ValueError(f"{name} is not one of: {', '.join(NAMES)}")
        if name.startswith("AVC_PLACE_"):
            if not re.fullmatch(r"[a-z0-9-]+(\.[a-z0-9-]+)+", site):
                raise ValueError("say which address this key may go to, like api.example.com (it is in the sign-up sheet)")
            self.all[f"{name}_SITE"] = site
        self.all[name] = value.strip()
        self.save()


def _signs_in(url: str) -> bool:
    """The one request whose key belongs in the body."""
    return url == "https://bsky.social/xrpc/com.atproto.server.createSession"


# -- lending them ------------------------------------------------------------------------------------------------
class Keeper:
    def __init__(self, keys: Dict[str, str], *, root: Path, folder: Path, practice: bool, transport: Optional[httpx.BaseTransport] = None) -> None:
        self.keys = {k: v for k, v in keys.items() if v}
        self.root, self.folder, self.practice, self.transport = root, folder, practice, transport
        self.sessions: Dict[str, str] = {}
        self.turn = threading.Lock()

    def _allowed(self, name: str) -> Tuple[str, int]:
        if name in self.sessions:
            return r"bsky\.social/xrpc/(?:com\.atproto\.(?:repo\.(?:createRecord|putRecord|getRecord|uploadBlob)|server\.getSession)|app\.bsky\.(?:notification\.listNotifications|feed\.getPosts))", 60
        where, most = WHERE.get(name, ("", 0))
        site = urlparse(self.keys.get("MASTODON_URL", "")).hostname if name == "MASTODON_ACCESS_TOKEN" else self.keys.get(f"{name}_SITE", "") if name.startswith("AVC_PLACE_") else ""
        return (re.escape(site) + "/.+" if site else where), most

    def _count(self, name: str, most: int) -> None:
        path, today = self.folder / "writes.json", time.strftime("%Y-%m-%d")
        done = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
        done = done if done.get("day") == today else {"day": today}
        if done.get(name, 0) >= most:
            raise PermissionError(f"{name} already did {most} writes today, the most there can be")
        done[name] = done.get(name, 0) + 1
        path.write_text(json.dumps(done), encoding="utf-8")

    def _to_owner(self, url: str, body: bytes) -> bool:
        """A message to the owner also goes out while the studio is paused."""
        try:
            return url.endswith("/sendMessage") and str(json.loads(body)["chat_id"]) == self.keys.get("TELEGRAM_CHAT_ID")
        except (ValueError, KeyError, TypeError):
            return False

    def lend(self, url: str, method: str, body: bytes, headers: List[bytes]) -> Dict[bytes, bytes]:
        """Which stand-ins become which keys in this request; raises PermissionError when one may not go there.
        A stand-in in the text of a post stays what it is: its name is no secret, and filling it in there would publish the key."""
        names = sorted({m.decode() for b in [url.encode(), *headers, *([body] if _signs_in(url) else [])] for m in re.findall(rb"AVCKEY_([A-Z0-9_]+)_YEK", b)})
        target = urlparse(url)
        if MARK.search(url) and target.hostname != "api.telegram.org":
            raise PermissionError("a key does not go into an address")
        out: Dict[bytes, bytes] = {}
        for name in names:
            value = self.sessions.get(name) or ("" if name in NEVER else self.keys.get(name, ""))
            where, most = self._allowed(name)
            if not value or not where:
                raise PermissionError(f"there is no key {name}")
            if target.scheme != "https" or target.username or target.port not in (None, 443) or ".." in target.path or not re.fullmatch(where, f"{target.hostname}{target.path}"):
                raise PermissionError(f"{name} does not go to {target.hostname}{MARK.sub('...', target.path)}")
            if method not in ("GET", "POST", "PATCH", "PUT"):
                raise PermissionError(f"{method} is not allowed")
            writes = method != "GET" and most > 0
            if writes and (self.practice or paused(self.root) and not self._to_owner(url, body)):
                raise PermissionError("practice: nothing goes out" if self.practice else "the owner paused the studio")
            if writes:
                self._count("BLUESKY_APP_PASSWORD" if name in self.sessions else name, most)
            out[stand_in(name).encode()] = value.encode()
        return out

    def _hide(self, data: bytes) -> bytes:
        for name, value in {**self.keys, **self.sessions}.items():
            if (name in WHERE or name in NEVER or name in self.sessions) and len(value) >= 8:
                data = data.replace(value.encode(), stand_in(name).encode())
        return data

    def answer(self, ask: Dict[str, Any]) -> Dict[str, Any]:
        try:
            if "nostr" in ask:
                kind, content, tags = ask["nostr"]
                secret = nostr.key_from(self.keys.get("AVC_ARTIFACT_KEY", ""))
                if not secret or kind not in (0, 1) or kind == 1 and (self.practice or paused(self.root)):
                    raise PermissionError("no Nostr signature for this")
                return {"event": nostr.event(bytes.fromhex(secret), kind, content, tags)}
            body = base64.b64decode(ask["body"])
            headers = [(k.encode(), v.encode()) for k, v in ask["headers"]]
            with self.turn:
                swap = self.lend(ask["url"], ask["method"], body, [v for _, v in headers])

            def real(data: bytes) -> bytes:
                for stand, key in swap.items():
                    data = data.replace(stand, key)
                return data

            body = real(body) if _signs_in(ask["url"]) else body
            skip = (b"content-length", b"host", b"accept-encoding", b"transfer-encoding")
            with httpx.Client(timeout=min(float(ask.get("timeout") or 60), 600), transport=self.transport) as client:  # redirects are not followed: a key goes nowhere else
                resp = client.request(ask["method"], real(ask["url"].encode()).decode(), headers=[(k, real(v)) for k, v in headers if k.lower() not in skip], content=body)
            data = resp.content
            if "createSession" in ask["url"] and resp.is_success:
                session = resp.json()
                for part in ("accessJwt", "refreshJwt"):
                    if session.get(part):
                        name = f"SESSION_{len(self.sessions) + 1}"
                        self.sessions[name], session[part] = session[part], stand_in(name)
                data = json.dumps(session).encode()
            kept = [(k, v) for k, v in resp.headers.items() if k.lower() not in ("content-length", "content-encoding", "transfer-encoding", "set-cookie")]
            return {"status": resp.status_code, "headers": [[k, self._hide(v.encode()).decode("latin-1")] for k, v in kept], "body": base64.b64encode(self._hide(data)).decode()}
        except PermissionError as exc:
            logger.warning("the keeper said no: %s", exc)
            return {"error": str(exc)}
        except httpx.HTTPError as exc:
            return {"broken": type(exc).__name__}
        except (KeyError, ValueError, TypeError) as exc:
            return {"error": f"a request that makes no sense ({type(exc).__name__})"}

    def serve(self, listener: Listener) -> None:
        def one(link: Connection) -> None:
            try:
                while True:  # JSON, not pickle: what comes from the sprint is only ever data
                    link.send_bytes(json.dumps(self.answer(json.loads(link.recv_bytes()))).encode())
            except (EOFError, OSError):
                pass

        while True:
            try:
                threading.Thread(target=one, args=(listener.accept(),), daemon=True).start()
            except Exception as exc:  # noqa: BLE001 - a wrong knock on the door never stops the keeper
                if isinstance(exc, OSError) and getattr(listener, "avc_closed", False):
                    return
                time.sleep(0.05)


class Borrow(httpx.BaseTransport):
    """In the sprint's process: a request with a stand-in in it goes to the keeper, every other one straight out."""

    def __init__(self, address: str, secret: str) -> None:
        self.link, self.turn, self.direct = Client(address, authkey=bytes.fromhex(secret)), threading.Lock(), httpx.HTTPTransport()

    def ask(self, what: Dict[str, Any]) -> Dict[str, Any]:
        with self.turn:
            self.link.send_bytes(json.dumps(what).encode())
            return dict(json.loads(self.link.recv_bytes()))

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        body = request.read()
        headers = [[k.decode("latin-1"), v.decode("latin-1")] for k, v in request.headers.raw]
        if not (MARK.search(str(request.url)) or any(MARK.search(v) for _, v in headers) or _signs_in(str(request.url)) and b"AVCKEY_" in body):
            return self.direct.handle_request(request)
        got = self.ask({"method": request.method, "url": str(request.url), "headers": headers, "body": base64.b64encode(body).decode(),
                        "timeout": (request.extensions.get("timeout") or {}).get("read")})
        if "broken" in got:
            raise httpx.ConnectError(got["broken"], request=request)
        if "error" in got:
            return httpx.Response(403, json={"error": f"the key keeper: {got['error']}"}, request=request)
        return httpx.Response(got["status"], headers=got["headers"], content=base64.b64decode(got["body"]), request=request)


def borrow() -> Optional[Borrow]:
    """The way to the keeper, when this process was started by one."""
    address, secret = os.environ.pop("AVC_KEEPER", ""), os.environ.pop("AVC_KEEPER_KNOCK", "")
    return Borrow(address, secret) if address and secret else None


# -- a whole live sprint -----------------------------------------------------------------------------------------
def paused(root: Path) -> bool:
    return (root / "PAUSED").exists()


def _git(root: Path, *args: str) -> str:
    done = subprocess.run(["git", "-C", str(root), "-c", "commit.gpgsign=false", "-c", "user.name=avc-bot", "-c", "user.email=avc-bot@users.noreply.github.com", *args],
                          capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300, env={**clean_env(), "GIT_TERMINAL_PROMPT": "0"})
    if done.returncode:
        raise RuntimeError(f"git {args[0]} did not work: {done.stderr.strip()[-300:]}")
    return done.stdout.strip()


def _proposals(root: Path) -> str:
    try:
        _git(root, "fetch", "-q", "origin", "+refs/heads/proposal/*:refs/remotes/origin/proposal/*")
        return _git(root, "for-each-ref", "refs/remotes/origin/proposal", "--format=%(refname:lstrip=4)|%(contents:trailers:key=Proposal-Version,valueonly,separator=%2C)"
                    "|%(contents:trailers:key=Proposal-Tests,valueonly,separator=%2C)")
    except RuntimeError:
        return ""


def sprint_env(keys: Dict[str, str], address: str, knock: str) -> Dict[str, str]:
    """What the sprint's process gets: stand-ins for the keys, the settings that are no secret, and the way to the keeper."""
    env = {**clean_env(), **{n: stand_in(n) for n in WHERE if keys.get(n)}, **{n: keys[n] for n in PLAIN if keys.get(n)}}
    if keys.get("AVC_ARTIFACT_KEY"):
        env["AVC_NOSTR_KEY"] = stand_in("NOSTR")
    return {**env, "AVC_ARTIFACT_VAULT_READY": "true" if keys.get("AVC_ARTIFACT_KEY") else "false", "AVC_KEEPER": address, "AVC_KEEPER_KNOCK": knock}


RECORDS = ("state", "docs", "site")  # what a sprint makes; everything else in the folder is the program


def _store(root: Path) -> None:
    """Commit what sprints made here, also what a crash or a command of the owner left behind."""
    _git(root, "add", "-A", *(n for n in RECORDS if (root / n).is_dir()))
    if _git(root, "diff", "--cached", "--name-only"):
        _git(root, "commit", "-q", "-m", "chore(sprint): update the studio")


def _pull(root: Path) -> None:
    try:
        _git(root, "pull", "-q", "--rebase")
    except RuntimeError:
        with contextlib.suppress(RuntimeError):  # both sides changed the same file: put this side back as it was
            _git(root, "rebase", "--abort")
        raise


def _tell(keys: Dict[str, str], text: str, transport: Optional[httpx.BaseTransport]) -> None:
    """The sprint itself could not start or be stored, so it cannot tell the owner; a log file nobody reads is not enough."""
    print(text, file=sys.stderr)
    token, chat = keys.get("TELEGRAM_BOT_TOKEN", ""), keys.get("TELEGRAM_CHAT_ID", "")
    if token and chat:
        with contextlib.suppress(httpx.HTTPError), httpx.Client(transport=transport, timeout=20) as net:
            net.post(f"https://api.telegram.org/bot{token}/sendMessage", json={"chat_id": chat, "text": f"The live sprint needs you: {text}"[:4096]})


def live(root: Path, state: Path, *, seconds: int, practice: bool = False, keys: Optional[Keys] = None, command: Optional[List[str]] = None,
         transport: Optional[httpx.BaseTransport] = None) -> int:
    """Fetch the newest state, run one sprint without keys, store and publish what came of it."""
    keys = keys or Keys()
    if practice:
        code = _run(root, seconds, True, keys, command, transport)
        if shut := artifact_vault.closed(state, keys.all.get("AVC_ARTIFACT_KEY", "")):  # last, on the screen: that is what the owner reads
            print(f"NOT READY FOR LIVE: AVC_ARTIFACT_KEY is missing or is not the old one. These files cannot be opened, and a live sprint would stop there: {', '.join(shut)}")
            return code or 6
        return code
    keys.folder.mkdir(parents=True, exist_ok=True)
    lock = SprintProcessLock(keys.folder, lock_filename=".live.lock")  # around everything: a second one would store the first one's half-finished work
    if not lock.acquire(blocking=False):
        print("Another live sprint is running.", file=sys.stderr)
        return 3
    vault_key = keys.all.get("AVC_ARTIFACT_KEY", "")
    try:
        if _git(root, "status", "--porcelain", "--untracked-files=no", "--", ".", *(f":(exclude){n}" for n in RECORDS)):
            _tell(keys.all, "there are changes in the program's own files that are not committed; a live sprint needs a clean folder.", transport)
            return 4
        _store(root)
        _pull(root)
        artifact_vault.unlock(state, vault_key)
        code = _run(root, seconds, False, keys, command, transport)
        if code == 3:  # another sprint is at work in this folder
            return code
        # also after a failed sprint: something may have gone on sale before it failed
        if unsaved := artifact_vault.lock(state, vault_key):
            _tell(keys.all, f"not stored, because AVC_ARTIFACT_KEY is missing: {', '.join(unsaved)}", transport)
            code = code or 1
        _store(root)
        if paused(root):  # nothing goes out, the website included; the first sprint after /resume sends it
            print("The studio is paused: everything is stored here and nothing was put online.")
            return code
        try:
            _git(root, "push", "-q")
        except RuntimeError:  # somebody else pushed meanwhile
            _pull(root)
            _git(root, "push", "-q")
        return code
    except (RuntimeError, SystemExit, subprocess.TimeoutExpired) as exc:
        _tell(keys.all, str(exc), transport)
        return 6
    finally:
        lock.release()


def _run(root: Path, seconds: int, practice: bool, keys: Keys, command: Optional[List[str]], transport: Optional[httpx.BaseTransport]) -> int:
    """The sprint in a process of its own that never has a key."""
    keeper = Keeper(keys.all, root=root, folder=keys.folder, practice=practice, transport=transport)
    keys.folder.mkdir(parents=True, exist_ok=True)
    knock = os.urandom(32).hex()
    listener = Listener(authkey=bytes.fromhex(knock))
    threading.Thread(target=keeper.serve, args=(listener,), daemon=True).start()
    env = {**sprint_env(keys.all, str(listener.address), knock), "AVC_DRY_RUN": "true" if practice else "false", "AVC_PROPOSALS": "" if practice else _proposals(root)}
    child = subprocess.Popen(command or [sys.executable, "-m", "avc.cli", "sprint", "--dry-run" if practice else "--live"], cwd=root, env=env)
    try:
        return child.wait(timeout=seconds + 900)
    except subprocess.TimeoutExpired:
        _end(child)
        return 124
    finally:
        listener.avc_closed = True  # type: ignore[attr-defined]
        listener.close()


def _end(child: subprocess.Popen) -> None:
    """A sprint that hangs is ended together with its browser."""
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/PID", str(child.pid), "/T", "/F"], capture_output=True)
    else:
        child.kill()


# -- the owner's side --------------------------------------------------------------------------------------------
def manage(what: str, name: str = "", site: str = "") -> str:
    """`avc keys`: which there are, add one (typed unseen), or take over the ones in a file like .env."""
    keys = Keys()
    if what == "add":
        keys.put(name, getpass.getpass(f"{name} (you do not see what you type): "), site)
    elif what == "import":
        found = dict(re.findall(r"(?m)^\s*(?:export\s+)?([A-Z][A-Z0-9_]+)\s*=\s*[\"']?([^\"'\r\n]*)", Path(name).read_text(encoding="utf-8")))
        for n in NAMES:
            if found.get(n, "").strip() and not n.startswith("AVC_PLACE_"):
                keys.put(n, found[n])
    elif what == "remove":
        keys.all.pop(name.upper(), None)
        keys.save()
    return "\n".join(f"{'yes' if keys.all.get(n) else ' - '}  {n}" for n in NAMES) + f"\nKept in {keys.path}, encrypted for this Windows account. Values are never shown."
