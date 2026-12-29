"""Opens a product the way a customer would, in a headless browser that cannot reach the internet.

It talks to any installed Chromium, Chrome or Edge over its debugging port, so nothing has to be installed for it.
"""

from __future__ import annotations

import base64
import contextlib
import functools
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from websockets.exceptions import ConnectionClosed
from websockets.sync.client import connect

logger = logging.getLogger(__name__)

KEYS = {"enter": ("Enter", 13, "\r"), "space": (" ", 32, " "), "tab": ("Tab", 9, ""), "escape": ("Escape", 27, ""),
        "backspace": ("Backspace", 8, ""), "delete": ("Delete", 46, ""), "left": ("ArrowLeft", 37, ""),
        "up": ("ArrowUp", 38, ""), "right": ("ArrowRight", 39, ""), "down": ("ArrowDown", 40, ""), "shift": ("Shift", 16, "")}

# Everything a person could press or fill in, with the words they would use for it. Kept on window for the clicks.
_LOOK_JS = r"""
(() => {
  const seen = e => { const r = e.getBoundingClientRect(), s = getComputedStyle(e);
    return r.width > 1 && r.height > 1 && s.visibility !== 'hidden' && s.display !== 'none' && +s.opacity > 0.02; };
  const name = e => (e.getAttribute('aria-label') || (((e.labels && e.labels[0]) || (e.matches('input,select,textarea') && e.previousElementSibling && e.previousElementSibling.matches('label:not([for])') && !e.previousElementSibling.querySelector('input,select,textarea') && e.previousElementSibling) || {}).innerText) ||
    (e.matches('input,textarea,select') ? '' : e.innerText) || e.placeholder || e.title || e.value || e.name || e.id || e.alt || (e.querySelector('img[alt]') || {}).alt || '')
    .trim().replace(/\s+/g, ' ').slice(0, 60);
  const all = [...document.querySelectorAll('button,a[href],input,select,textarea,summary,canvas,audio,video,[role=button],[onclick],[tabindex],[contenteditable=true]')]
    .filter(e => seen(e) && e.type !== 'hidden');
  const label = e => { const n = name(e), tag = e.tagName.toLowerCase();
    if (tag === 'input') return `${e.type} field "${n}"` + (['checkbox','radio'].includes(e.type) ? (e.checked ? ' (on)' : ' (off)') : (e.value ? ` = "${e.value.slice(0,40)}"` : ''));
    if (tag === 'select') return `choice "${n}" of ${[...e.options].slice(0,8).map(o => o.text.trim()).join(' / ')} = "${e.selectedOptions[0] ? e.selectedOptions[0].text.trim() : ''}"`;
    if (tag === 'textarea') return `text box "${n}"` + (e.value ? ` = "${e.value.slice(0,60)}"` : '');
    if (tag === 'canvas') { const r = e.getBoundingClientRect(); return `canvas ${Math.round(r.width)}x${Math.round(r.height)} at ${Math.round(r.left)},${Math.round(r.top)}`; }
    if (tag === 'a' && !n) return `link without a name to ${e.getAttribute('href').slice(0, 60)}`;
    return `${tag === 'a' ? 'link' : tag === 'button' || e.getAttribute('role') === 'button' ? 'button' : tag} "${n}"` + (e.disabled ? ' (disabled)' : ''); };
  const broken = [...document.images].filter(i => i.getAttribute('src') && i.complete && !i.naturalWidth).map(i => i.getAttribute('src'));
  return { title: document.title, text: document.body ? document.body.innerText.replace(/\n{3,}/g, '\n\n') : '',
    controls: [...new Set(all.map(label))].slice(0, 60), broken,
    wide: document.documentElement.scrollWidth > (screen.width < 500 ? screen.width : innerWidth) + 4, height: document.documentElement.scrollHeight };
})()
"""

# What somebody with eyes would notice at once, for agents that cannot see pictures.
# a clipboard of its own: pages can copy as they would for a visitor, and the clipboard of this PC is left alone
_CLIPBOARD_JS = """(() => {
  let kept = ''; window.__copied = [];
  const keep = t => { kept = String(t); window.__copied.push(kept.slice(0, 200)); };
  const clip = {writeText: async t => keep(t), readText: async () => kept, read: async () => [],
    write: async items => { for (const i of items) { const text = i.types.find(t => t.startsWith('text/plain')); keep(text ? await (await i.getType(text)).text() : '[' + i.types.join(', ') + ']'); } }};
  Object.defineProperty(navigator, 'clipboard', {value: clip, configurable: true});
  const old = document.execCommand.bind(document);
  Document.prototype.execCommand = (name, ...rest) => {
    if (!/^(copy|cut)$/i.test(name)) return old(name, ...rest);
    const e = document.activeElement;
    keep(e && 'selectionStart' in e && e.selectionEnd > e.selectionStart ? e.value.slice(e.selectionStart, e.selectionEnd) : String(getSelection()));
    return true;
  };
})()"""
# the test browser is muted, so a music box that makes no sound looked fine; one went online (2026-12-24)
# shortcut: a sound counts when it starts, also at volume 0; measure the output when a silent thing still gets through
_SOUND_JS = """(() => {
  window.__sounds = 0;
  for (const kind of [window.AudioScheduledSourceNode, window.AudioBufferSourceNode]) {
    if (!kind || !Object.hasOwn(kind.prototype, 'start')) continue;
    const start = kind.prototype.start;
    kind.prototype.start = function (...when) { start.apply(this, when); window.__sounds++; };
  }
  const play = HTMLMediaElement.prototype.play;
  HTMLMediaElement.prototype.play = function () { return play.call(this).then(() => { if (!this.isConnected) window.__sounds++; }); };
  document.addEventListener('playing', () => window.__sounds++, true);
})()"""
_FOUND_JS = """[["a title", document.title], ["a description (meta name=description)", document.querySelector("meta[name=description]")?.content],
 ].filter(x => !x[1]).map(x => x[0])"""
# without this, three agents who read their own sales page were sure that it had no picture (2026-12-24)
_PICTURES_JS = r"""[...document.images].map(e => [e, e.getBoundingClientRect()]).filter(([e, r]) => e.naturalWidth && r.width > 15 && r.height > 15)
  .map(([e, r]) => `"${(e.alt || (e.src.startsWith('data:') ? 'no description' : e.src.split('/').pop())).trim().slice(0, 80)}" ${Math.round(r.width)}x${Math.round(r.height)} at ${Math.round(r.left)},${Math.round(r.top + scrollY)}`)"""
_EYES_JS = r"""
(() => {
  const out = [], say = (what, e) => out.push(`${what}: "${(e.innerText || e.value || e.placeholder || e.tagName).trim().replace(/\s+/g, ' ').slice(0, 40)}"`);
  const ctx = document.createElement('canvas').getContext('2d', {willReadFrequently: true});
  const rgba = c => { ctx.clearRect(0, 0, 1, 1); ctx.fillStyle = '#000'; ctx.fillStyle = c; ctx.fillRect(0, 0, 1, 1); const d = ctx.getImageData(0, 0, 1, 1).data; return [d[0], d[1], d[2], d[3] / 255]; };
  const over = (a, b) => [0, 1, 2].map(i => a[i] * a[3] + b[i] * (1 - a[3])).concat(1);
  const light = c => { const [r, g, b] = c.map(v => (v /= 255) <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4); return 0.2126 * r + 0.7152 * g + 0.0722 * b; };
  // the colour behind an element; null when a picture, gradient or canvas makes it impossible to say
  const behind = e => { const layers = []; for (let n = e; n; n = n.parentElement) { const s = getComputedStyle(n);
      if (s.backgroundImage !== 'none') return null; const c = rgba(s.backgroundColor); if (c[3] > 0) layers.push(c); if (c[3] === 1) break; }
    return layers.reverse().reduce((under, c) => over(c, under), [255, 255, 255, 1]); };
  const texts = [...document.querySelectorAll('body *')].filter(e => { const r = e.getBoundingClientRect(), s = getComputedStyle(e);
    return r.width > 1 && r.height > 1 && s.visibility !== 'hidden' && +s.opacity > 0.1 && !e.closest('[aria-hidden=true],svg,script,style,noscript') && !e.disabled
      && ([...e.childNodes].some(n => n.nodeType === 3 && n.data.trim()) || e.matches('input,textarea,select')); }).slice(0, 400);
  for (const e of texts) {
    const s = getComputedStyle(e), bg = behind(e), size = parseFloat(s.fontSize), r = e.getBoundingClientRect();
    if (bg) { const a = light(over(rgba(s.color), bg)), b = light(bg), ratio = (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05);
      if (ratio < 3) say(`hard to read, contrast ${ratio.toFixed(1)}`, e); }
    if (size < 11) say(`tiny letters (${Math.round(size)}px)`, e);
    if (!e.matches('input,textarea,select') && s.overflowX === 'hidden' && s.textOverflow !== 'ellipsis' && e.scrollWidth > e.clientWidth + 3) say('text is cut off', e);
    else if (r.right > innerWidth + 3 && r.left < innerWidth && ![...function* (n) { while (n = n.parentElement) yield n; }(e)].some(n => /auto|scroll|hidden/.test(getComputedStyle(n).overflowX))) say('sticks out of the screen', e);
  }
  const box = e => { const g = document.createRange(); g.selectNodeContents(e); return e.matches('input,textarea,select') ? e.getBoundingClientRect() : g.getBoundingClientRect(); };
  const flat = texts.filter(e => getComputedStyle(e).position !== 'fixed').map(e => [e, box(e)]);
  for (let i = 0; i < flat.length; i++) for (let j = i + 1; j < flat.length && out.length < 40; j++) {
    const [a, p] = flat[i], [b, q] = flat[j]; if (a.contains(b) || b.contains(a)) continue;
    const w = Math.min(p.right, q.right) - Math.max(p.left, q.left), h = Math.min(p.bottom, q.bottom) - Math.max(p.top, q.top);
    if (w > 4 && h > 4 && w * h > 0.25 * Math.min(p.width * p.height, q.width * q.height)) say(`lies over "${(a.innerText || a.tagName).trim().slice(0, 25)}"`, b);
  }
  return [...new Set(out)];
})()
"""

_ONE_FIELD_JS = """(all => all.length === 1 && !/^(checkbox|radio|file|button|submit|range|color)$/.test(all[0].type))(
  [...document.querySelectorAll('input:not([type=checkbox],[type=radio],[type=file],[type=button],[type=submit],[type=range],[type=color]),textarea,[contenteditable=true]')].filter(e => { const r = e.getBoundingClientRect(); return r.width > 1 && r.height > 1 && getComputedStyle(e).visibility !== 'hidden'; }))"""
# "resolution 1200x900" fits "1200 \u00d7 900 px": the last words of the line are the first words of an option
_CHOICE_JS = r"""(line => { const plain = w => w.toLowerCase().replace(/\u00d7/g, 'x').replace(/[^a-z0-9]/g, ''), said = line.trim().split(/\s+/);
  for (let i = 0; i < said.length; i++) for (const e of document.querySelectorAll('select')) for (const o of e.options) {
    const words = o.text.trim().split(/\s+/), want = plain(said.slice(i).join(''));
    if (want && words.some((_, k) => plain(words.slice(0, k + 1).join('')) === want)) { e.id = e.id || 'choice-' + i; return ['#' + CSS.escape(e.id), o.text.trim()]; } }
  return null; })"""
_FIND_JS = r"""
((want, field) => {
  const norm = s => (s || '').trim().replace(/\s+/g, ' ').toLowerCase(), raw = want.trim(); want = norm(want);
  const seen = e => { const r = e.getBoundingClientRect(), s = getComputedStyle(e); return r.width > 1 && r.height > 1 && s.visibility !== 'hidden'; };
  const names = e => [e.getAttribute('aria-label'), ((e.labels && e.labels[0]) || (e.matches('input,select,textarea') && e.previousElementSibling && e.previousElementSibling.matches('label:not([for])') && !e.previousElementSibling.querySelector('input,select,textarea') && e.previousElementSibling) || {}).innerText, e.innerText, e.placeholder,
    e.title, e.matches('input[type=button],input[type=submit]') ? e.value : '', e.name, e.id, e.alt, (e.querySelector('img[alt]') || {}).alt, e.getAttribute('data-name'), field ? e.tagName : ''].map(norm).filter(Boolean);
  const sel = field ? 'input,textarea,select,[contenteditable=true]'
    : 'button,a,input,select,textarea,summary,label,[role],[onclick],[tabindex],canvas,svg,img,li,td,div,span,p,h1,h2,h3';
  let found;
  try { if (/^[a-z]*[#.\[]/i.test(raw)) found = document.querySelector(raw); } catch (e) {}
  const all = [...document.querySelectorAll(sel)].filter(seen);
  if (field && !want) {  // the one to type in, also with choices and boxes to tick around it; never just any field
    const text = all.filter(e => !e.matches('select,[type=checkbox],[type=radio],[type=file],[type=button],[type=submit],[type=range],[type=color]'));
    found = text.length === 1 ? text[0] : all.length === 1 ? all[0] : null;
    if (!found) return null;
  }
  for (const test of [n => n === want, n => n.startsWith(want), n => n.includes(want)]) {
    if (found) break;
    const hits = all.filter(e => names(e).some(test));
    // the smallest one: a wrapper's text contains its button's text
    found = hits.sort((a, b) => (a.innerText || '').length - (b.innerText || '').length ||
      a.getBoundingClientRect().width * a.getBoundingClientRect().height - b.getBoundingClientRect().width * b.getBoundingClientRect().height)[0];
  }
  if (!found) return null;
  found.scrollIntoView({block: 'center', inline: 'center'});
  const middle = r => [r.left + r.width / 2, r.top + r.height / 2], on = ([x, y]) => found.contains(document.elementFromPoint(x, y));
  // the middle of a link around several blocks can be the empty space between them; people aim at what is there
  const spots = [found, ...found.querySelectorAll('*')].slice(0, 40).map(e => middle(e.getBoundingClientRect()));
  const [x, y] = spots.find(on) || spots[0], top = document.elementFromPoint(x, y);
  window.__found = found;
  return { x, y, tag: found.tagName.toLowerCase(), type: found.type || '', disabled: !!found.disabled,
    covered: top && top !== found && !found.contains(top) && !top.contains(found) ? (top.id || top.className || top.tagName).toString().slice(0, 60) : '' };
})
"""


_PLAIN_ENV = {"PATH", "HOME", "LANG", "TMPDIR", "TEMP", "TMP", "SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "LOCALAPPDATA", "APPDATA", "USERPROFILE",
              "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMDATA", "DISPLAY", "XDG_RUNTIME_DIR"}


class NoBrowser(RuntimeError):
    """No usable browser on this computer."""


def find_browser() -> str:
    """AVC_BROWSER, else a Chromium that Playwright once fetched, else an installed Chrome, Chromium or Edge."""
    if os.environ.get("AVC_BROWSER"):
        return os.environ["AVC_BROWSER"]
    cache = Path(os.environ.get("LOCALAPPDATA", "")) / "ms-playwright" if sys.platform == "win32" else Path.home() / ".cache/ms-playwright"
    names = ("chrome-headless-shell.exe", "headless_shell.exe", "chrome-headless-shell", "headless_shell", "chrome.exe", "chrome")
    for folder in sorted(cache.glob("chromium*"), key=lambda p: (int(re.sub(r"\D", "", p.name) or 0), "shell" in p.name), reverse=True):
        for name in names:
            if hit := next((p for p in folder.glob(f"*/{name}") if p.is_file()), None):
                return str(hit)
    for name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "chrome", "msedge"):
        if path := shutil.which(name):
            return path
    for path in (r"C:\Program Files\Google\Chrome\Application\chrome.exe", r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"):
        if Path(path).is_file():
            return path
    raise NoBrowser("no Chromium, Chrome or Edge found; set AVC_BROWSER to one")


class _Files(SimpleHTTPRequestHandler):
    extensions_map = {**SimpleHTTPRequestHandler.extensions_map, ".js": "text/javascript", ".mjs": "text/javascript",
                      ".md": "text/plain", ".json": "application/json", ".svg": "image/svg+xml", ".wasm": "application/wasm"}

    def log_message(self, *args: Any) -> None:
        pass

    def end_headers(self) -> None:
        self.send_header("Cache-Control", "no-store")
        super().end_headers()


class Browser:
    """`with Browser(folder) as b:` serves the folder on this computer only and opens pages from it."""

    def __init__(self, folder: Path, *, width: int = 1200, height: int = 800) -> None:
        self.folder, self.width, self.height = Path(folder), width, height
        self.errors: List[str] = []  # what went wrong on the page since it was opened
        self.outside: List[str] = []  # addresses on the internet the page wanted
        self.downloads: List[str] = []
        self.dialogs: List[str] = []
        self._id = 0
        self._events: List[Dict[str, Any]] = []

    # -- start and stop -----------------------------------------------------------------------------------------
    def __enter__(self) -> "Browser":
        handler = functools.partial(_Files, directory=str(self.folder))
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        self.origin = f"http://127.0.0.1:{self._server.server_port}"
        self._profile = tempfile.mkdtemp(prefix="avc-browser-")
        args = [find_browser(), "--headless=new", "--remote-debugging-port=0", f"--user-data-dir={self._profile}",
                "--no-first-run", "--no-default-browser-check", "--disable-extensions", "--disable-background-networking",
                "--disable-sync", "--mute-audio", "--autoplay-policy=no-user-gesture-required", "--hide-scrollbars",
                # nothing but this folder's own server can be reached
                "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1", "--proxy-server=direct://",
                "--force-webrtc-ip-handling-policy=disable_non_proxied_udp", "--force-color-profile=srgb"]
        # the pages are written by a model: their browser gets no keys from this program's environment
        env = {k: v for k, v in os.environ.items() if k.upper() in _PLAIN_ENV}
        tries = [args + ["--disable-dev-shm-usage"]] if sys.platform.startswith("linux") else [args]
        if os.environ.get("GITHUB_ACTIONS"):
            tries.append(tries[0] + ["--no-sandbox"])  # some of its machines cannot start the browser's own sandbox
        try:
            for i, command in enumerate(tries):
                self._process = subprocess.Popen(command + ["about:blank"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env)
                try:
                    self._connect()
                    break
                except NoBrowser:
                    if i == len(tries) - 1:
                        raise
        except BaseException:
            self.__exit__()
            raise
        return self

    def _connect(self) -> None:
        port_file = Path(self._profile) / "DevToolsActivePort"
        until = time.monotonic() + 30
        found: List[str] = []
        while len(found) < 2:
            with contextlib.suppress(OSError):  # not there yet, or the browser is still writing it
                found = port_file.read_text().split()
            if len(found) >= 2:
                break
            if time.monotonic() > until or self._process.poll() is not None:
                raise NoBrowser("the browser did not start")
            time.sleep(0.05)
        port, path = found[:2]
        self._link = connect(f"ws://127.0.0.1:{port}{path}", max_size=None, open_timeout=20, proxy=None)
        self._ws = self._link.__enter__()
        self._session = ""
        target = self._send("Target.createTarget", url="about:blank")["targetId"]
        self._session = self._send("Target.attachToTarget", targetId=target, flatten=True)["sessionId"]
        for domain in ("Page", "Runtime", "Log", "Network"):
            self._send(f"{domain}.enable")
        self._send("Fetch.enable", patterns=[{"urlPattern": "*"}])
        self._send("Page.setInterceptFileChooserDialog", enabled=True)
        self._send("Page.addScriptToEvaluateOnNewDocument", source=_CLIPBOARD_JS)
        self._send("Page.addScriptToEvaluateOnNewDocument", source=_SOUND_JS)
        self._send("Browser.setDownloadBehavior", behavior="deny", eventsEnabled=True)
        self.size(self.width, self.height)

    def __exit__(self, *exc: Any) -> None:
        for close in (lambda: self._link.__exit__(None, None, None), lambda: (self._process.kill(), self._process.wait(10)), lambda: self._server.shutdown(),
                      lambda: self._server.server_close(), lambda: shutil.rmtree(self._profile, ignore_errors=True)):
            try:
                close()
            except Exception:  # noqa: BLE001 - half-started browsers are closed as far as they got
                pass

    # -- the debugging protocol ---------------------------------------------------------------------------------
    def _send(self, method: str, _timeout: float = 20, **params: Any) -> Dict[str, Any]:
        self._id += 1
        wanted = self._id
        self._ws.send(json.dumps({"id": wanted, "method": method, "params": params,
                                  **({"sessionId": self._session} if self._session else {})}))
        until = time.monotonic() + _timeout
        while True:
            left = until - time.monotonic()
            if left <= 0:
                raise TimeoutError(f"{method} did not answer; the page may be stuck in an endless loop")
            data = json.loads(self._ws.recv(timeout=left))
            if data.get("id") == wanted:
                if "error" in data:
                    raise RuntimeError(f"{method}: {data['error'].get('message')}")
                return data.get("result", {})
            if "method" in data:
                self._event(data["method"], data.get("params", {}))

    def _tell(self, method: str, **params: Any) -> None:
        self._id += 1
        self._ws.send(json.dumps({"id": self._id, "method": method, "params": params, "sessionId": self._session}))

    def _event(self, name: str, p: Dict[str, Any]) -> None:
        if name == "Fetch.requestPaused":
            url = p["request"]["url"]
            if url.startswith((self.origin + "/", "data:", "blob:", "about:")):
                self._tell("Fetch.continueRequest", requestId=p["requestId"])
            else:
                self._note(self.outside, url[:200])
                self._tell("Fetch.failRequest", requestId=p["requestId"], errorReason="BlockedByClient")
        elif name == "Runtime.exceptionThrown":
            d = p["exceptionDetails"]
            text = (d.get("exception") or {}).get("description") or d.get("text", "error")
            where = f" ({Path(d['url']).name}:{d.get('lineNumber', 0) + 1})" if d.get("url") else ""
            self._note(self.errors, text.split("\n    at ")[0][:300] + where)
        elif name == "Runtime.consoleAPICalled" and p.get("type") == "error":
            self._note(self.errors, "console: " + " ".join(str(a.get("value", a.get("description", ""))) for a in p["args"])[:300])
        elif name == "Network.responseReceived" and p["response"]["status"] >= 400 and "favicon" not in p["response"]["url"]:
            self._note(self.errors, f"missing file: {p['response']['url'].replace(self.origin, '')} ({p['response']['status']})")
        elif name == "Page.javascriptDialogOpening":
            self._note(self.dialogs, f"{p.get('type')}: {p.get('message', '')[:200]}")
            self._tell("Page.handleJavaScriptDialog", accept=True, promptText=p.get("defaultPrompt") or "Test")
        elif name == "Browser.downloadWillBegin":
            self._note(self.downloads, p.get("suggestedFilename", "file"))
        self._events.append({"name": name})
        del self._events[:-50]

    @staticmethod
    def _note(to: List[str], what: str) -> None:
        if what not in to and len(to) < 20:
            to.append(what)

    def wait(self, seconds: float) -> None:
        """Let the page run, and hear what it reports."""
        until = time.monotonic() + seconds
        while (left := until - time.monotonic()) > 0:
            try:
                data = json.loads(self._ws.recv(timeout=left))
            except TimeoutError:
                return
            if "method" in data:
                self._event(data["method"], data.get("params", {}))

    def js(self, code: str) -> Any:
        r = self._send("Runtime.evaluate", expression=code, returnByValue=True, awaitPromise=True, userGesture=True)
        if "exceptionDetails" in r:
            d = r["exceptionDetails"]
            raise RuntimeError(((d.get("exception") or {}).get("description") or d.get("text", "error")).split("\n    at ")[0][:300])
        return r.get("result", {}).get("value")

    # -- what a customer does -----------------------------------------------------------------------------------
    def size(self, width: int, height: int, phone: bool = False) -> None:
        self.width, self.height = width, height
        self._send("Emulation.setDeviceMetricsOverride", width=width, height=height, deviceScaleFactor=1, mobile=phone,
                   screenWidth=width, screenHeight=height)

    def open(self, file: str) -> None:
        self.errors.clear(), self.outside.clear(), self.downloads.clear(), self.dialogs.clear()
        self._events.clear()
        r = self._send("Page.navigate", url=f"{self.origin}/{file.lstrip('/')}")
        if r.get("errorText"):
            raise RuntimeError(f"{file} did not open: {r['errorText']}")
        until = time.monotonic() + 10
        while time.monotonic() < until and not any(e["name"] == "Page.loadEventFired" for e in self._events):
            self.wait(0.1)
        self.wait(0.7)

    def look(self) -> Dict[str, Any]:
        return self.js(_LOOK_JS)

    def picture(self, full: bool = False) -> bytes:
        size = self._send("Page.getLayoutMetrics")["cssContentSize"] if full else {}
        clip = {"clip": {"x": 0, "y": 0, "width": self.width, "height": min(size["height"], 6000), "scale": 1},
                "captureBeyondViewport": True} if full else {}
        return base64.b64decode(self._send("Page.captureScreenshot", format="png", **clip)["data"])

    def pdf(self, width: float = 8.27, height: float = 11.69) -> bytes:
        return base64.b64decode(self._send("Page.printToPDF", printBackground=True, preferCSSPageSize=True, paperWidth=width,
                                           paperHeight=height, _timeout=60)["data"])

    def _find(self, what: str, field: bool = False) -> Dict[str, Any]:
        hit = self.js(f"{_FIND_JS}({json.dumps(what)}, {json.dumps(field)})")
        if not hit:
            if field and not what:
                raise LookupError("there is no field on the page, or more than one. Write it as  fill name of the field: the text")
            raise LookupError(f'there is no {"field" if field else "thing"} called "{what}" on the page')
        return hit

    def _mouse(self, kind: str, x: float, y: float, down: bool = False) -> None:
        self._send("Input.dispatchMouseEvent", type=kind, x=x, y=y, button="left" if kind != "mouseMoved" or down else "none",
                   buttons=int(down), clickCount=0 if kind == "mouseMoved" else 1)

    def click(self, x: float, y: float) -> None:
        self._mouse("mouseMoved", x, y)
        self._mouse("mousePressed", x, y, down=True)
        self._mouse("mouseReleased", x, y)

    def _key(self, name: str, seconds: float = 0.03) -> None:
        key, code, text = KEYS.get(name.lower(), (name, ord(name[0].upper()), name))
        codes = {" ": "Space"}.get(key, key if len(key) > 1 else ("Digit" if key.isdigit() else "Key") + key.upper())
        base = {"key": key, "code": codes, "windowsVirtualKeyCode": code}
        self._send("Input.dispatchKeyEvent", type="keyDown", **base, **({"text": text} if text else {}))
        self.wait(seconds)
        self._send("Input.dispatchKeyEvent", type="keyUp", **base)

    def do(self, step: str) -> str:
        """One step in plain words. Returns what happened; raises when it cannot be done."""
        step = step.strip().lstrip("-*0123456789. ").strip()
        if both := re.fullmatch(r"((?:type|fill)\s.+?)\s+(?:and|then|and then)\s+(?:press|hit)\s+(enter|return|tab)", step, re.IGNORECASE):
            said = self.do(both.group(1))
            self.do(f"press {'Tab' if both.group(2).lower() == 'tab' else 'Enter'}")
            return said
        word, _, rest = step.partition(" ")
        word, line = word.lower().rstrip(":"), rest.strip()
        rest = line.strip("\"'")
        numbers = [float(n) for n in re.findall(r"-?\d+(?:\.\d+)?", rest)]
        said = "ok"
        if word == "wait":
            self.wait(min(numbers[0] if numbers else 1, 15))
        elif word in ("click", "tap") and re.match(r"(?:at\s*)?\(?\d+\s*[, ]\s*\d+\)?$", rest):
            self.click(numbers[0], numbers[1])
        elif word in ("click", "tap"):
            times = re.search(r"\s+x\s?(\d+)$", rest)
            what = rest[:times.start()].strip("\"' ") if times else rest
            # as the list of controls says it: link "Name"; or "Name" button
            named = re.match(r"""(?:on\s+)?(?:the\s+)?[\w -]{1,20}\s["'](.+?)["']?$|(.+)["']\s+(?:link|button|tab|checkbox|image|picture|card)$""", what)
            if named and not self.js(f"!!{_FIND_JS}({json.dumps(what)}, false)"):
                what = (named.group(1) or named.group(2)).strip("\"' ")
            plain = re.fullmatch(r"(?i)(?:on\s+)?(?:the\s+)?(.+?)(?:\s+(?:link|button|tab|checkbox|image|picture|card))?", what)
            if plain and plain.group(1) != what and not self.js(f"!!{_FIND_JS}({json.dumps(what)}, false)"):
                what = plain.group(1)
            for _ in range(min(int(times.group(1)), 50) if times else 1):
                hit = self._find(what)
                if hit["disabled"]:
                    raise LookupError(f'"{what}" is disabled')
                if hit["covered"]:
                    raise LookupError(f'"{what}" cannot be clicked: "{hit["covered"]}" lies on top of it')
                self.click(hit["x"], hit["y"])
        elif word in ("type", "fill"):
            what, value = field_and_value(line)
            try:
                hit = self._find(what, field=True)
            except LookupError:
                less = re.sub(r"(?i)^(?:the )?(?:text ?area|text ?box|text ?field|input|field|box)\s+|\s*\([^)]*\)$", "", what).strip()
                if less != what and less and self.js(f"!!{_FIND_JS}({json.dumps(less)}, true)"):
                    what = less
                elif not what or not self.js(_ONE_FIELD_JS):
                    raise
                else:
                    value, less = value or what.rstrip(": "), ""
                hit = self._find(less, field=True)
                said = "ok" if less else f'ok, in the only field there is; it is not called "{what}"'
            if hit["type"] in ("range", "color", "date", "time", "datetime-local", "month", "week"):
                self.js(f"(v => {{ const e = window.__found; e.value = v; e.dispatchEvent(new Event('input', {{bubbles: true}}));"
                        f" e.dispatchEvent(new Event('change', {{bubbles: true}})); }})({json.dumps(value)})")
            else:
                self.click(hit["x"], hit["y"])
                self.js("(e => e.select ? e.select() : null)(window.__found)")
                if not value:
                    self.js("(e => { e.value = ''; e.dispatchEvent(new Event('input', {bubbles: true})); })(window.__found)")
                self._send("Input.insertText", text=value.replace("\\n", "\n") if hit["tag"] == "textarea" else value)
        elif word in ("choose", "select"):
            what, value = field_and_value(line)
            if not what and (both := self.js(f"{_CHOICE_JS}({json.dumps(line)})")):  # choose resolution 1200x900
                what, value = both
            self._find(what, field=True)
            done = self.js("(v => { const e = window.__found, o = [...(e.options || [])].find(o => o.text.trim().toLowerCase()"
                           ".includes(v) || o.value.toLowerCase() === v); if (!o) return false; e.value = o.value;"
                           " for (const t of ['input', 'change']) e.dispatchEvent(new Event(t, {bubbles: true})); return true; })"
                           f"({json.dumps(value.strip().lower())})")
            if not done:
                raise LookupError(f'"{what.strip()}" has no choice "{value.strip()}"')
        elif word in ("press", "hold"):
            name = re.split(r"\s+(?:x\s?)?\d", rest)[0].strip("\"' ")
            many = int(re.search(r"x\s?(\d+)$", rest).group(1)) if re.search(r"x\s?(\d+)$", rest) else 1  # type: ignore[union-attr]
            plain = re.sub(r"(?i)^(?:the )?(?:arrow ?)?|(?: ?arrow)?(?: key| bar)?$", "", name).lower()
            name = {"return": "enter", "esc": "escape", "del": "delete"}.get(plain, plain if plain in KEYS else name)
            if word == "press" and len(name) > 1 and name.lower() not in KEYS:  # press Generate: a button, not a key
                return self.do(f"click {line}")
            for _ in range(min(many, 100)):
                self._key(name, min(numbers[-1], 10) if word == "hold" and numbers else 0.03)
        elif word == "drag" and len(numbers) >= 4:
            x1, y1, x2, y2 = numbers[:4]
            self._mouse("mouseMoved", x1, y1)
            self._mouse("mousePressed", x1, y1, down=True)
            for i in range(1, 11):
                self._mouse("mouseMoved", x1 + (x2 - x1) * i / 10, y1 + (y2 - y1) * i / 10, down=True)
            self._mouse("mouseReleased", x2, y2)
        elif word == "drag" and " to " in rest:
            source, target = (self._find(p.strip("\"' ")) for p in rest.split(" to ", 1))
            return self.do(f"drag {source['x']},{source['y']} {target['x']},{target['y']}")
        elif word == "upload":
            kind = next((k for k in ("csv", "json", "txt", "png") if k in rest.lower()), "txt" if "text" in rest.lower() else "png")
            sample = {"csv": b"name,date,amount\nAnn,2026-01-05,12.50\nBob,2026-02-11,8\n\"Lee, Kim\",2026-02-28,-3.20\n",
                      "json": b'{"name": "Ann", "tags": ["a", "b"], "age": 41}\n', "txt": b"First line.\nSecond line, a bit longer than the first.\n\nThe end.\n"}
            path = Path(self._profile) / f"test.{kind}"
            path.write_bytes(sample.get(kind) or self.picture())  # the page itself makes a real picture
            field = self._send("Runtime.evaluate", expression="document.querySelector('input[type=file]')")["result"].get("objectId")
            if not field:
                raise LookupError("the page has no file field")
            self._send("DOM.setFileInputFiles", files=[str(path)], objectId=field)
            self.wait(1)
        elif word == "scroll":
            self.js(f"scrollBy(0, {-600 if 'up' in rest else numbers[0] if numbers else 600})")
        elif word == "reload":
            self._send("Page.reload")
            self.wait(1)
        elif word == "phone":
            self.size(390, 800, phone=True)
        elif word == "desktop":
            self.size(1200, 800)
        elif word in ("check", "see", "expect"):
            what = re.sub(r"^(?:that|for|text)\s+", "", rest).strip("\"' ")
            if what.lower() not in (self.js("document.body.innerText") or "").lower():
                raise LookupError(f'the page does not show "{what}"')
        elif word == "clear":
            what, _, value = re.sub(r"(?i)^the +", "", rest).partition(" and type")  # clear the words and type: a (then press Enter) b
            return self.do(f"fill {what}: " + re.sub(r"(?i)\s*\((?:then )?(?:press )?enter\)\s*", r"\\n", value.lstrip(" :")))
        elif word == "run":
            rest = re.sub(r"(?i)^(?:(?:some|this|the) +)*(?:javascript|js)\b(?: +code)?(?: +(?:in|on) the (?:page|console|browser))?[ :]*", "", line)
            rest = rest[1:-1] if rest.startswith("(") and rest.endswith(")") and ";" in rest and not rest.startswith("((") else rest
            said = f"= {json.dumps(self.js(rest))[:400]}"
        elif word not in ("look", "open"):
            raise ValueError(f'unknown step "{step}"')
        self.wait(0.25)
        return said


def field_and_value(line: str) -> Tuple[str, str]:
    """Which field and what to put in it, in the ways people write that. No field named: "", so the only one on the page."""
    bare = lambda s: s.strip().strip("\"'").strip()  # noqa: E731
    line = re.sub(r"(?i)^in(?:to)?\s+(?=[^:=]+[:=])", "", line)  # type in words: a, b
    if m := re.match(r"""(["'])(.+)\1\s+(?:into|in)\s+(?:the\s+)?(.+)$""", line):
        what, value = m.group(3), m.group(2)
    elif m := re.match(r"""([^"']+?)\s+(?:into|in)\s+(?:the\s+)?((?:[\w ]*\s)?(["']).+\3(?:\s+\w+)?)$""", line):  # hello into "Your name"
        what, value = m.group(2), m.group(1)
    elif m := re.match(r"(.+?)\s+(?:into|in)\s+(?:the\s+)?(?:only\s+)?(?:text ?area|text ?box|text ?field|input|field|box)(?:\s+(?:field|box))?$", line, re.IGNORECASE):
        return "", bare(m.group(1))
    elif m := re.match(r"([^:=]+?)\s+(?:into|in)\s+the\s+(?:text ?area|text ?box|text ?field|input|field|box)\s+([^:=]+)$", line, re.IGNORECASE):
        what, value = m.group(2), m.group(1)
    elif m := re.match(r"""((?:[\w ]*\s)?(["']).+?\2|(?:\[[^\]]*\]|[^:=[])+?)(?:\s*[:=]\s*|\s+(?:with|to|as)\s+)(.*)$""", line):
        what, value = m.group(1), m.group(3)
    else:
        return "", bare(line)
    named = re.search(r"""(["'])(.+)\1""", what)  # text box "Your name"
    what = bare(named.group(2) if named else what)
    return "" if re.fullmatch(r"(?i)(?:the |only )*(?:text ?area|text ?box|text ?field|text input|input|field|box)(?: field| box)?", what) else what, bare(value)


# without this the agents spent half of sprint 70 taking the script out of files it was never in, and wrote "no data collected" on three pages (2026-12-29)
COUNTER = ("The program puts a visitor counter (GoatCounter, gc.zgo.at/count.js) into every public page when it goes out. It is in none of your files, so editing does not take it out, and the "
           "visitor numbers on the board come from it. It counts the visit (page, where from, browser, system, language, screen width, country), without cookies, and gets nothing that is typed on the page. "
           'So "no data collected" or "no tracking" is not true of a public page; "what you type stays in your browser" can be.')


def describe(b: Browser, *, chars: int = 2500) -> str:
    """The page as it is now, in words."""
    page = b.look()
    text = page["text"].strip()
    lines = [f'Page title: "{page["title"]}"', "Text on the page:\n" + (text[:chars] + ("\n[more text]" if len(text) > chars else "") or "(none)"),
             "Things to press or fill in: " + ("; ".join(page["controls"]) or "none")]
    if pictures := b.js(_PICTURES_JS):
        lines.append("Pictures on the page: " + "; ".join(pictures[:8]) + (f"; and {len(pictures) - 8} more" if len(pictures) > 8 else ""))
    if page["broken"]:
        lines.append("Broken pictures: " + ", ".join(map(str, page["broken"][:5])))
    if ugly := b.js(_EYES_JS):
        lines.append("How it looks on this screen: " + "; ".join(ugly[:8]) + (f"; and {len(ugly) - 8} more" if len(ugly) > 8 else ""))
    if about := b.js("document.querySelector('meta[name=description]')?.content"):
        lines.append(f'What search engines show about it (meta description): "{about.strip()[:300]}"')
    if missing := b.js(_FOUND_JS):
        lines.append("Search engines and people who share the link do not get: " + ", ".join(missing))
    if page["wide"]:
        lines.append(f"The page is wider than the {b.width} pixel screen, so it has to be scrolled sideways.")
    lines.append(f"Sounds it has started since it was opened: {b.js('window.__sounds') or 'none'}")
    counter = [u for u in b.outside if "//gc.zgo.at/" in u]
    if counter:
        lines.append(COUNTER)
    for title, items in (("Copied to the clipboard", [repr(t) for t in b.js("window.__copied") or []]), ("Messages that popped up", b.dialogs), ("Files it offered to download", b.downloads), ("ERRORS", b.errors),
                         ("It wanted things from the internet, which were blocked in this test", [u for u in b.outside if u not in counter])):
        if items:
            lines.append(f"{title}: " + " | ".join(items[:8]))
    return "\n".join(lines)


_WORDS = "(?:click|tap|type|fill|clear|choose|select|press|hold|drag|scroll|upload|wait|phone|desktop|look|reload|check|run)"


def use_page(folder: Path, file: str, steps: str, *, phone: bool = False, chars: int = 2500) -> Tuple[str, bytes, List[str]]:
    """Open a file, do the steps (one per line), and tell what is there. Returns (report, screenshot, errors)."""
    try:
        with Browser(folder) as b:
            if phone:
                b.size(390, 800, phone=True)
            b.open(file)
            report: List[str] = []
            todo: List[str] = []
            for s in filter(None, map(str.strip, re.split(rf"\n|\s/\s(?={_WORDS}\b)", steps))):
                more = todo and re.match(r"(?i)\W*(type|fill|run)\b", todo[-1])  # the next line of a text or of a piece of code
                if more and not re.match(rf"(?i)[\W\d]*(?:(?:then|and|now)\s+)?{_WORDS}\b", s):
                    todo[-1] += ("\n" if more[1].lower() == "run" else "\\n") + s
                else:
                    todo.append(s)
            todo = todo[:40]
            for step in todo:
                try:
                    said = b.do(step)
                    if said != "ok" or not step.lower().startswith(("look", "open")):
                        report.append(f"- {step}: {said}")
                except (LookupError, ValueError, RuntimeError) as exc:
                    report.append(f"- {step}: FAILED, {exc}")
                if step.lower().startswith("look") and step is not todo[-1]:  # the end is always described
                    report.append(describe(b, chars=chars // 2))
            if todo:
                b.wait(0.6)  # many pages draw a moment after the last key; too early shows what was there before
            report.append(describe(b, chars=chars))
            return "\n".join(report), b.picture(), list(b.errors)
    except (TimeoutError, ConnectionClosed, OSError, RuntimeError) as exc:
        if isinstance(exc, NoBrowser):
            raise
        message = f"The page could not be used: {exc or type(exc).__name__}"
        return message, b"", [message]


def quick_check(folder: Path, file: str) -> Tuple[List[str], bytes, Optional[Dict[str, Any]]]:
    """Problems any visitor would hit just by opening the page, a screenshot of it, and what is on it."""
    try:
        with Browser(folder) as b:
            b.open(file)
            page, picture = b.look(), b.picture()
            problems = [f"error on the page: {e}" for e in b.errors] + [f"broken picture: {p}" for p in page["broken"]]
            problems += [f"needs the internet for {u}" for u in b.outside if not u.startswith("http://127.0.0.1")]
            if not page["text"].strip() and not any(c.startswith("canvas") for c in page["controls"]):
                problems.append("the page is empty")
            b.size(390, 800, phone=True)
            b.wait(0.3)
            if not b.js("!!document.querySelector('meta[name=viewport]')"):
                problems.append('on a phone everything is tiny: <meta name="viewport" content="width=device-width, initial-scale=1"> is missing')
            elif b.look()["wide"]:
                problems.append("on a phone the page is wider than the screen")
            return problems, picture, page
    except (TimeoutError, ConnectionClosed, OSError, RuntimeError) as exc:
        if isinstance(exc, NoBrowser):
            raise
        return [f"the page could not be used: {exc or type(exc).__name__}"], b"", None


def print_page(folder: Path, file: str, target: Path, *, width: int = 1200, height: int = 800) -> None:
    """Make a PNG or PDF from a page."""
    with Browser(folder, width=width, height=height) as b:
        b.open(file)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b.pdf() if target.suffix.lower() == ".pdf" else b.picture())
