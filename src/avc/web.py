"""Looking things up: search the web and read pages. Only reads, never logs in, keeps to robots.txt."""

from __future__ import annotations

import ipaddress
import logging
import re
import socket
import time
from html import unescape
from html.parser import HTMLParser
from typing import Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urljoin, urlparse
from urllib.robotparser import RobotFileParser

import httpx

from avc.chat import clean_text

logger = logging.getLogger(__name__)

AGENT = "Mozilla/5.0 (compatible; avc-studio/2.0)"
MAX_BYTES = 1_500_000


class _Text(HTMLParser):
    """The readable text of a page, with its links' addresses left out."""

    SKIP = {"script", "style", "noscript", "svg", "nav", "footer", "form", "iframe", "template", "head"}
    BREAK = {"p", "br", "div", "li", "tr", "h1", "h2", "h3", "h4", "section", "article", "pre", "blockquote"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: List[str] = []
        self.title = ""
        self._skip: List[str] = []
        self._in_title = False

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        if tag == "title":
            self._in_title = True
        elif tag in self.SKIP:
            self._skip.append(tag)
        elif tag in self.BREAK:
            self.parts.append("\n" + ("- " if tag == "li" else "# " if tag in ("h1", "h2", "h3") else ""))

    def handle_endtag(self, tag: str) -> None:
        if tag == "title":
            self._in_title = False
        elif tag in self._skip:
            del self._skip[self._skip.index(tag):]

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title += data
        elif not self._skip:
            self.parts.append(data)


def html_to_text(html: str) -> Tuple[str, str]:
    parser = _Text()
    parser.feed(html)
    text = re.sub(r"[ \t\r\f\v]+", " ", "".join(parser.parts))
    return parser.title.strip(), re.sub(r"\n\s*\n+", "\n", text).strip()


def _strip(html: str) -> str:
    return re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", "", html or ""))).strip()


def public_address(url: str) -> bool:
    """Only the open web: not this computer, not the home network."""
    parts = urlparse(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return False
    try:
        found = {info[4][0] for info in socket.getaddrinfo(parts.hostname, parts.port or 443)}
    except (OSError, UnicodeError):
        return False
    return bool(found) and all(ipaddress.ip_address(str(a).split("%")[0]).is_global for a in found)


PAUSE, BREAK = 3.0, 300.0  # seconds between two searches, and after the search did not want to answer


class Web:
    def __init__(self, transport: Optional[httpx.BaseTransport] = None) -> None:
        self.http = httpx.Client(timeout=20, headers={"User-Agent": AGENT, "Accept-Language": "en"}, transport=transport)
        self._robots: Dict[str, Optional[RobotFileParser]] = {}
        self._seen: Dict[str, str] = {}
        self._next = 0.0  # when the search may be asked again

    def _allowed(self, url: str) -> bool:
        root = "{0.scheme}://{0.netloc}".format(urlparse(url))
        if root not in self._robots:
            rules: Optional[RobotFileParser] = None
            try:
                got = self.http.get(root + "/robots.txt", follow_redirects=True)
                if got.status_code == 200:
                    rules = RobotFileParser()
                    rules.parse(got.text.splitlines())
            except httpx.HTTPError:
                pass
            self._robots[root] = rules
        rules = self._robots[root]
        return rules is None or rules.can_fetch(AGENT, url)

    def search(self, words: str) -> str:
        """The first results as text: title, address, a line about each."""
        words = " ".join(words.split())[:200]
        if not words:
            return "Nothing to search for."
        if words in self._seen:
            return self._seen[words]
        found: List[Dict[str, str]] = []
        answered = False
        for source in (self._duckduckgo, self._hacker_news):
            try:
                found = source(words)
                answered = answered or source == self._duckduckgo
            except (httpx.HTTPError, ValueError, KeyError) as exc:
                logger.info("search %s failed: %s", source.__name__, type(exc).__name__)
            if found:
                break  # the second one only knows technical news, so it is a stand-in
        if not found and answered:
            return f'The search works, but found no page for "{words}". Fewer or plainer words may find more.'
        if not found:
            return (f'THE SEARCH IS NOT WORKING just now, so "{words}" was not looked up. That says nothing about what exists or what people want. '
                    "It may work again in some minutes; <read> on an address you know still works.")
        lines = [f"{i}. {r['title']}\n   {r['url']}\n   {r['text']}" for i, r in enumerate(found, 1)]
        said = clean_text("\n".join(lines))
        if not answered:
            return "The search is not working just now; this is only from Hacker News, which knows technical news and little else.\n" + said
        self._seen[words] = said
        return said

    def _duckduckgo(self, words: str) -> List[Dict[str, str]]:
        if (wait := self._next - time.monotonic()) > PAUSE:
            raise ValueError("it asked for a break")
        time.sleep(max(0.0, wait))
        self._next = time.monotonic() + BREAK  # until it has answered properly
        page = self.http.get("https://html.duckduckgo.com/html/", params={"q": words}, follow_redirects=True).raise_for_status().text
        if "result__a" not in page and "no-results" not in page.lower() and "no results" not in page.lower():
            raise ValueError("no answer, but a question whether we are a robot")  # we are, so leave it alone for a while
        self._next = time.monotonic() + PAUSE
        out = []
        for block in re.split(r'<div class="[^"]*\bresult\b', page)[1:]:
            link = re.search(r'class="result__a"[^>]*href="([^"]+)"[^>]*>(.*?)</a>', block, re.DOTALL)
            about = re.search(r'class="result__snippet"[^>]*>(.*?)</a>', block, re.DOTALL)
            if not link or "result--ad" in block[:200]:
                continue
            url = unescape(link.group(1))
            url = parse_qs(urlparse(url).query).get("uddg", [url])[0]
            if url.startswith("http") and "duckduckgo.com/y.js" not in url:
                out.append({"title": _strip(link.group(2))[:120], "url": url, "text": _strip(about.group(1))[:260] if about else ""})
        return out[:8]

    def _hacker_news(self, words: str) -> List[Dict[str, str]]:
        hits = self.http.get("https://hn.algolia.com/api/v1/search", params={"query": words, "tags": "story", "hitsPerPage": "8"}
                             ).raise_for_status().json()["hits"]
        return [{"title": f"Hacker News: {h['title']}"[:120], "url": f"https://news.ycombinator.com/item?id={h['objectID']}",
                 "text": f"{h.get('points') or 0} points, {h.get('num_comments') or 0} comments, {str(h.get('created_at'))[:10]}"}
                for h in hits if h.get("title")]

    def read(self, url: str, *, chars: int = 6000) -> str:
        """The text of one page."""
        url = url.strip().strip("<>\"'")
        url = url if "://" in url else "https://" + url
        try:
            for _ in range(5):
                if not public_address(url):
                    return f"{url} is not an address on the open web."
                if not self._allowed(url):
                    return f"{url} does not allow programs to read it."
                with self.http.stream("GET", url) as resp:
                    if resp.is_redirect:
                        url = urljoin(url, resp.headers.get("location", ""))
                        continue
                    kind = resp.headers.get("content-type", "")
                    if resp.status_code != 200:
                        return f"{url} answered {resp.status_code}."
                    if not re.search(r"text|json|xml", kind):
                        return f"{url} is not a text page ({kind})."
                    body = b""
                    for part in resp.iter_bytes():
                        body += part
                        if len(body) > MAX_BYTES:
                            break
                    html = body.decode(resp.encoding or "utf-8", "replace")
                    break
            else:
                return f"{url} redirects too often."
        except (httpx.HTTPError, ValueError) as exc:
            return f"{url} could not be read ({type(exc).__name__})."
        title, text = html_to_text(html) if "html" in kind else ("", html)
        if len(text) < 80:
            return f"{url} shows almost no text without a login or scripts: {title} {text}"
        return clean_text(f"{title}\n{url}\n{text[:chars]}" + ("\n[the page goes on]" if len(text) > chars else ""))
