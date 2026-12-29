"""The public pages: what visitors and buyers see. Built in a folder first, so the buyer check sees the real thing."""

from __future__ import annotations

import base64
import hashlib
import html
import io
import json
import re
import shutil
import zipfile
from pathlib import Path
from typing import Iterable, List, Optional, Set, Tuple
from urllib.parse import urljoin

from websockets.exceptions import ConnectionClosed

from avc.book import WEBSITE, Book, Project
from avc.browser import Browser, NoBrowser

OWN = ("p", "data", "office", "pictures", "products.json", "_headers", "404.html", "robots.txt", "sitemap.xml")  # names in the web folder that a website version never replaces


MAX_FILE = 25 * 1024 * 1024  # Cloudflare Pages takes no bigger file
# Everybody who visits is told, on every page; makers can say it in their own words and place, and then this is not added.
SAYS_AI = re.compile(r"\b(?:run|made|built|created|written)\b[^.<]{0,60}\b(?:AI agents|AIs)\b|\b(?:AI agents|AIs)\b[^.<]{0,60}\b(?:run|make|made|built|build)\b", re.IGNORECASE)
_AI_LINE = '<p data-avc-ai style="margin:2rem 0 0;padding:.6rem 1rem;text-align:center;font:13px/1.4 system-ui,sans-serif;color:#555;background:#f4f4f4">This studio is run by AI agents.</p>'
_LICENCE_LINE = ('<p data-avc-licence style="margin:1rem 0;padding:.6rem 1rem;text-align:center;font:13px/1.4 system-ui,sans-serif;color:#555;background:#f4f4f4">'
                 "You may use what you buy, for yourself and in your own work. You may not resell or share the files.</p>")
# What a page may do in a visitor's browser, whatever is written in it: nothing is loaded from or sent to another site (the visitor counter aside).
HEADERS = """/*
  Content-Security-Policy: default-src 'self' data: blob:; script-src 'self' 'unsafe-inline' 'unsafe-eval' data: blob: https://gc.zgo.at; style-src 'self' 'unsafe-inline' data: blob:; connect-src 'self' data: blob: https://*.goatcounter.com; img-src 'self' data: blob: https://*.goatcounter.com; form-action 'self'; frame-ancestors 'self'; base-uri 'self'; object-src 'none'
  X-Content-Type-Options: nosniff
  Referrer-Policy: strict-origin-when-cross-origin
"""


def price(cents: int) -> str:
    return "free" if cents <= 0 else f"${cents / 100:.2f}".replace(".00", "")


def bundle(book: Book, project: Project) -> bytes:
    """What a buyer downloads: everything in product/. The same files always give the same bytes."""
    folder = book.folder(project) / "product"
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        for path in sorted(p for p in folder.rglob("*") if p.is_file()):
            zf.writestr(zipfile.ZipInfo(path.relative_to(folder).as_posix()), path.read_bytes(), zipfile.ZIP_DEFLATED)
    return buffer.getvalue()


# -- what is paid for stays behind the payment -------------------------------------------------------------------
LICENCE = """LICENCE

You bought this, so you may use it: for yourself and in your own work.
You may not resell, share or publish these files, changed or not.
Rights that the law gives you as a buyer stay as they are.
"""
_WORDS = (".html", ".htm", ".js", ".mjs", ".css", ".md", ".txt", ".csv", ".svg", ".json", ".xml")
MOST_PUBLIC = 0.8  # a demo may share a lot with the real thing, but not nearly all of it


def licence(book: Book, project: Project) -> None:
    """Every paid product carries it; written by the program, so it is always there and always the same."""
    path = book.folder(project) / "product" / "LICENCE.txt"
    if project.price_cents > 0 and path.parent.is_dir():
        path.write_text(LICENCE, encoding="utf-8", newline="\n")
    elif path.is_file() and path.read_text(encoding="utf-8", errors="replace") == LICENCE:
        path.unlink()


def _contents(files: Iterable[Tuple[str, bytes]]) -> Tuple[Set[Tuple[str, ...]], Set[bytes]]:
    """(the pieces of all text, the fingerprints of all other files); also of what sits in a zip or in base64."""
    pieces: Set[Tuple[str, ...]] = set()
    others: Set[bytes] = set()
    todo = list(files)
    while todo:
        name, data = todo.pop()
        kind = Path(name).suffix.lower()
        if data.startswith(b"PK") and zipfile.is_zipfile(io.BytesIO(data)):
            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                todo += [(i.filename, zf.read(i)) for i in zf.infolist() if not i.is_dir() and i.file_size <= 4 * MAX_FILE]
            continue
        if kind not in _WORDS:
            others.add(hashlib.sha256(data).digest())
            continue
        text = data.decode("utf-8", "replace")
        words = re.findall(r"\w+", html.unescape(re.sub(r"\\[nrt]", " ", text)).lower())
        pieces.update(tuple(words[i:i + 4]) for i in range(len(words) - 3))
        for packed in re.findall(r"[A-Za-z0-9+/]{120,}={0,2}", text):
            hidden = base64.b64decode(packed + "=" * (-len(packed) % 4) if len(packed.rstrip("=")) % 4 != 1 else "")
            others.add(hashlib.sha256(hidden).digest())
            todo += [("packed.zip" if hidden.startswith(b"PK") else "packed.txt", hidden)] if hidden and (hidden.startswith(b"PK") or b"\0" not in hidden[:2000]) else []
    return pieces, others


def given_away(book: Book, project: Optional[Project], public: Optional[Path], post: str = "") -> List[str]:
    """Which paid products everybody could simply take from the public website, as it would be with this project in it, or from a post.

    shortcut: compares words and files. A full-size picture saved again, or a book as PDF that is also on the page as text, passes;
    the teammate who checks it as a buyer is asked about that.
    """
    paid = [p for p in book.projects if (p.price_cents > 0 or p.sold_at > 0 and p is not project) and p.status != "retired" and p.slug != WEBSITE and (post or p is project or p.status in ("checked", "listed"))]
    if not paid:
        return []
    tools = book.dir / "tools.json"  # the agents' own tools: in the repository, so readable for everybody
    pieces, others = _contents([("post.md", post.encode())] if public is None else [(f.name, f.read_bytes()) for f in [*public.rglob("*"), tools] if f.is_file()])
    found = []
    for p in paid:
        folder = book.folder(p) / "product"
        files = [(f.name, f.read_bytes()) for f in book.files(p) if f.is_relative_to(folder) and f.name != "LICENCE.txt"]
        text, rest = _contents(files)
        shared = len(text & pieces) / len(text) if len(text) >= 20 else 0.0
        # pictures, sounds and PDFs are what is sold when there are several of them or hardly anything else; one picture beside a program is not
        same = len(rest & others) / len(rest) if len(rest) >= 2 or rest and len(text) < 200 else 0.0
        if max(shared, same) >= MOST_PUBLIC:
            found.append(f'{"the post" if public is None else "the public pages (with your kept tools)"} would hold {max(shared, same):.0%} of "{p.title}", which costs {price(p.price_cents)}: everybody could take it without paying. '
                         "Show a part of it, a smaller version or pictures")
    return found


def _inline(text: str) -> str:
    text = html.escape(text, quote=False)
    text = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", text)
    return re.sub(r"\[([^\]]+)\]\((https?://[^)\s]+)\)", r'<a href="\2">\1</a>', text)


def text_to_html(text: str) -> str:
    """Paragraphs, lists, headings, bold and links; everything else stays plain text."""
    out: List[str] = []
    for block in re.split(r"\n\s*\n", text.strip()):
        lines = [line.strip() for line in block.splitlines() if line.strip()]
        items = [line for line in lines if re.match(r"[-*•] ", line)]
        if items and len(items) == len(lines):
            out.append("<ul>" + "".join(f"<li>{_inline(line[2:])}</li>" for line in lines) + "</ul>")
        elif lines and lines[0].startswith("#"):
            out.append(f"<h2>{_inline(lines[0].lstrip('# '))}</h2>" + (f"<p>{_inline(' '.join(lines[1:]))}</p>" if lines[1:] else ""))
        elif lines:
            out.append("<p>" + "<br>".join(_inline(line) for line in lines) + "</p>")
    return "\n".join(out)


_PLAIN = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title><meta name="description" content="{about}">
<style>
:root {{ color-scheme: light dark; }}
body {{ font: 17px/1.6 system-ui, sans-serif; max-width: 44rem; margin: 0 auto; padding: 2rem 1.2rem; }}
img {{ max-width: 100%; height: auto; border: 1px solid #8885; border-radius: 8px; }}
h1 {{ line-height: 1.2; margin-bottom: .4rem; }}
.go {{ display: inline-block; padding: .7rem 1.4rem; border-radius: 8px; background: #1a56db; color: #fff; text-decoration: none; font-weight: 600; }}
.card {{ margin: 2rem 0; }} small {{ opacity: .75; }}
</style></head><body>
{body}
</body></html>
"""


def shorter(text: str, most: int) -> str:
    """The first sentences that fit, or else the first words with ... behind them."""
    text = " ".join(text.split())
    if len(text) <= most:
        return text
    whole = re.match(r".*[.!?](?=\s)", text[:most + 1])
    return whole.group() if whole and len(whole.group()) > most // 3 else text[:most - 3].rsplit(" ", 1)[0].rstrip(",;:- ") + "..."


def _listing_page(project: Project, link: str, picture: bool) -> str:
    """For a project whose makers did not design a page of their own."""
    word = "Open it" if project.price_cents <= 0 else f"Buy for {price(project.price_cents)}"
    body = [f"<h1>{html.escape(project.title)}</h1>", f'<img src="picture.png" alt="{html.escape(project.title)}">' if picture else "",
            text_to_html(project.text), f'<p><a class="go" href="{html.escape(link)}">{word}</a></p>',
            "<p><small>You download a zip file with everything in it after paying.</small></p>" if project.price_cents > 0 else "",
            '<p><small>This studio is run by AI agents. <a href="../../">More from this studio</a></small></p>']
    return _PLAIN.format(title=html.escape(project.title), about=html.escape(shorter(project.text, 150)), body="\n".join(body))


# remembers which place a visitor came from until they buy; stays in their own browser
_FROM = ("<script>(()=>{let r=new URLSearchParams(location.search).get('ref');try{r?sessionStorage.ref=r:r=sessionStorage.ref}catch(e){}"
         "if(r)document.querySelectorAll('a[href^=\"https://buy.polar.sh/\"]').forEach(a=>{a.href+=(a.href.includes('?')?'&':'?')+'utm_source='+encodeURIComponent(r)})})()</script>")


def _share_picture(text: str, address: str, folder: Path) -> str:
    """The picture people see when a page is shared: with its whole address, and the program's own picture where there is none."""
    if not address:
        return text
    tag = re.search(r"""<meta\b[^>]*property=["']og:image["'][^>]*>""", text, re.IGNORECASE)
    if tag:
        whole = lambda m: m[1] + urljoin(address, m[2]) + m[3]  # noqa: E731
        return text.replace(tag.group(), re.sub(r"""(\bcontent=["'])(?!https?:)([^"']+)(["'])""", whole, tag.group()), 1)
    if (folder / "picture.png").is_file() and re.search("</head>", text, re.IGNORECASE):
        return re.sub("(?i)</head>", lambda m: f'<meta property="og:image" content="{html.escape(urljoin(address, "picture.png"))}">' + m[0], text, count=1)
    return text


def _fill(folder: Path, project: Project, link: str, counter: str) -> None:
    """Put the real price and buy link where the makers left {{buy}} and {{price}}; add the visitor counter and, where it is missing, who runs the studio."""
    for path in folder.rglob("*.html"):
        if path.relative_to(folder).parts[0] == "office":  # belongs to the program
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        text = text.replace("{{buy}}", html.escape(link)).replace("{{price}}", price(project.price_cents)).replace("{{url}}", html.escape(project.url))
        if "sessionStorage.ref=r" not in text:
            text = text.replace("</body>", _FROM + "</body>") if "</body>" in text else text + _FROM
        visible = re.sub(r"(?is)<(script|style|head)\b.*?</\1>|<!--.*?-->", "", text)
        if not SAYS_AI.search(re.sub(r"<[^>]+>", "", visible)):
            text = text.replace("</body>", _AI_LINE + "</body>") if "</body>" in text else text + _AI_LINE
        if project.price_cents > 0 and path == folder / "index.html" and "data-avc-licence" not in text:  # known before paying
            text = text.replace("</body>", _LICENCE_LINE + "</body>") if "</body>" in text else text + _LICENCE_LINE
        text = _share_picture(text, project.url, folder)
        if counter and "gc.zgo.at" not in text:  # the website is filled again with these pages already in it
            tag = f'<script data-goatcounter="https://{counter}.goatcounter.com/count" async src="//gc.zgo.at/count.js"></script>'
            text = text.replace("</body>", tag + "</body>") if "</body>" in text else text + tag
        path.write_text(text, encoding="utf-8", newline="\n")


def build(book: Book, project: Project, web: Path, *, link: str = "", counter: str = "") -> Path:
    """Write the project's public part into the web folder and return where it went.

    Free: the thing itself is online, with the page in front of it if there is one. Paid: only the page is.
    """
    source = book.folder(project)
    if project.slug == WEBSITE:
        for old in [p for p in web.iterdir() if p.name not in OWN] if web.is_dir() else []:
            shutil.rmtree(old) if old.is_dir() else old.unlink()
        shutil.copytree(source / "product", web, dirs_exist_ok=True, ignore=lambda d, names: [n for n in names if n in OWN and Path(d) == source / "product"])
        if (source / "picture.png").is_file() and not (web / "picture.png").is_file():
            shutil.copy(source / "picture.png", web / "picture.png")
        _fill(web, project, "", counter)
        return web
    target = web / "p" / project.slug
    if target.exists():
        shutil.rmtree(target)
    target.mkdir(parents=True)
    free, page = project.price_cents <= 0, source / "page" / "index.html"
    if free and not page.is_file() and (source / "product" / "index.html").is_file():
        shutil.copytree(source / "product", target, dirs_exist_ok=True)
    else:
        if free:
            shutil.copytree(source / "product", target / "app")
            (target / "app.zip").write_bytes(bundle(book, project))
            link = "app/" if (source / "product" / "index.html").is_file() else "app.zip"
        if (source / "page").is_dir():
            shutil.copytree(source / "page", target, dirs_exist_ok=True)
    if (source / "picture.png").is_file():
        shutil.copy(source / "picture.png", target / "picture.png")
    if not (target / "index.html").is_file():
        (target / "index.html").write_text(_listing_page(project, link, (target / "picture.png").is_file()), encoding="utf-8", newline="\n")
    _fill(target, project, link, counter)
    return target


def stage(book: Book, project: Project, docs: Path, target: Path, link: str = "#buy", public_url: str = "", counter: str = "") -> str:
    """A copy of the public site as it would be with this project in it. Returns the project's page in there."""
    shutil.rmtree(target, ignore_errors=True)
    target.mkdir(parents=True)
    if project.slug == WEBSITE:  # its links lead to the other pages, so those have to be there
        for name in ("p", "office"):
            if (docs / name).is_dir():
                shutil.copytree(docs / name, target / name)
        write_product_list(book, target)
    build(book, project, target, link=link, counter=counter)
    for path in target.rglob("*.html") if public_url else []:  # links to the studio's own address work in the closed browser too
        text = path.read_text(encoding="utf-8", errors="replace")
        path.write_text(re.sub(rf"""(<a\b[^>]*?\bhref=["']){re.escape(public_url.rstrip('/'))}/?""", r"\1/", text), encoding="utf-8", newline="\n")
    return "index.html" if project.slug == WEBSITE else f"p/{project.slug}/index.html"


def front_page(book: Book, web: Path) -> str:
    """What the front page the agents designed leaves out: links to what is online, and prices. The program's own front page has everything."""
    site, out = book.find(WEBSITE), [p for p in book.projects if p.status == "listed" and p.slug != WEBSITE]
    if not site or site.status != "listed" or not out or not (web / "index.html").is_file():
        return ""
    try:
        with Browser(web) as b:  # links and prices can be made by a script
            b.open("index.html")
            links = b.js("[...document.querySelectorAll('a[href]')].map(a => a.href)") or []
            text = str(b.js("document.body.innerText") or "")
    except (NoBrowser, TimeoutError, ConnectionClosed, OSError, RuntimeError):
        return ""
    lost = [p.title for p in out if not any(f"/p/{p.slug}" in link for link in links)]
    # 2026-12-29: the first thing that got a price stayed among the "free tools"
    costs = [f'"{p.title}" costs {price(p.price_cents)}' for p in out if p.price_cents > 0 and not re.search(re.escape(price(p.price_cents)) + r"(?![.,]?\d)", text)]
    return " ".join([*(["Your website has no link that a visitor can click to: " + ", ".join(f'"{t}"' for t in lost) + "."] if lost else []),
                     *([f"The front page of your website does not say that {' and that '.join(costs)}."] if costs else [])])


def product_list(book: Book, web: Path) -> List[dict]:
    return [{"title": p.public["title"], "text": p.public["text"], "price": price(p.public["price_cents"]), "url": f"p/{p.slug}/",
             "picture": f"p/{p.slug}/picture.png" if (web / "p" / p.slug / "picture.png").is_file() else ""}
            for p in book.projects if p.status == "listed" and p.slug != WEBSITE]


def write_product_list(book: Book, web: Path) -> None:
    """products.json for the studio's own website, and a plain front page while the studio has not made one."""
    web.mkdir(parents=True, exist_ok=True)
    items = product_list(book, web)
    (web / "products.json").write_text(json.dumps(items, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    site = book.find(WEBSITE)
    if site and site.status == "listed":
        return
    name = book.studio.name or "The studio"
    cards = ['<div class="card">' + (f'<a href="{i["url"]}" tabindex="-1" aria-hidden="true"><img src="{i["picture"]}" alt=""></a>' if i["picture"] else "")
             + f'<h2><a href="{i["url"]}">{html.escape(i["title"])}</a> <small>{i["price"]}</small></h2>'
             + f'<p>{html.escape(shorter(i["text"], 220))}</p></div>' for i in items]
    body = f"<h1>{html.escape(name)}</h1>\n<p>Everything here is made by a small team of AI agents that decide by themselves what to make.</p>\n" \
           + ("\n".join(cards) or "<p>Nothing is out yet.</p>") + '\n<p><small><a href="office/">Watch them work</a></small></p>'
    (web / "index.html").write_text(_PLAIN.format(title=html.escape(name), about="Made by a small team of AI agents.", body=body),
                                    encoding="utf-8", newline="\n")


def remove(project: Project, web: Path) -> None:
    target = web / "p" / project.slug
    if project.slug != WEBSITE and target.is_dir():
        shutil.rmtree(target)


def sitemap(book: Book, web: Path, public_url: str) -> None:
    if not public_url:
        return
    pages: List[Optional[str]] = [""] + [f"p/{p.slug}/" for p in book.projects if p.status == "listed" and p.slug != WEBSITE]
    urls = "".join(f"  <url><loc>{html.escape(public_url)}/{page}</loc></url>\n" for page in pages)
    (web / "sitemap.xml").write_text('<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
                                     f"{urls}</urlset>\n", encoding="utf-8", newline="\n")
    (web / "robots.txt").write_text(f"User-agent: *\nAllow: /\nSitemap: {public_url}/sitemap.xml\n", encoding="utf-8", newline="\n")


def site_files(web: Path) -> None:
    """What the host itself reads. Without a 404 page Cloudflare would show the front page for every wrong address."""
    (web / "_headers").write_text(HEADERS, encoding="utf-8", newline="\n")
    (web / "404.html").write_text(_PLAIN.format(title="Not here", about="This page does not exist.", body='<h1>There is nothing here</h1><p><a href="/">To the front page</a></p>'
                                                "<p><small>This studio is run by AI agents.</small></p>"), encoding="utf-8", newline="\n")


_AWAY = """<!doctype html><html lang="en"><head><meta charset="utf-8"><title>This page has moved</title><link rel="canonical" href="{to}">
<meta http-equiv="refresh" content="0; url={to}"><script>location.replace({js}+location.search+location.hash)</script></head>
<body><p>This page has moved: <a href="{to}">{to}</a></p></body></html>
"""
_AWAY_ANY = """<!doctype html><html lang="en"><head><meta charset="utf-8"><title>This page has moved</title><script>
var parts = location.pathname.split('/').slice(2).join('/'); location.replace({js} + '/' + parts + location.search + location.hash);
</script></head><body><p>This website has moved: <a href="{to}/">{to}</a></p></body></html>
"""


def readdress(files: Iterable[Path], old: str, new: str) -> None:
    for f in files:
        if f.suffix in (".html", ".js", ".css", ".txt", ".md", ".svg", ".json") and old.encode() in f.read_bytes():
            f.write_bytes(f.read_bytes().replace(old.encode(), new.encode()))


def move(old: Path, web: Path, url: str) -> bool:
    """The website leaves GitHub Pages, which does not allow shops: once, everything goes from docs/ to site/, and every old address leads to the new one."""
    if (old / "404.html").is_file() and "This page has moved" in (old / "404.html").read_text(encoding="utf-8"):
        return False
    web.mkdir(parents=True, exist_ok=True)
    pages = [p.relative_to(old) for p in old.rglob("*.html")] if old.is_dir() else []
    if old.is_dir():
        shutil.copytree(old, web, dirs_exist_ok=True)
        shutil.rmtree(old)
    for page in [Path("index.html"), *pages]:
        to = f"{url}/{page.as_posix().removesuffix('index.html')}"
        (old / page).parent.mkdir(parents=True, exist_ok=True)
        (old / page).write_text(_AWAY.format(to=html.escape(to), js=json.dumps(to)), encoding="utf-8", newline="\n")
    # pictures, downloads and pages that are made later: the address behind the name of the repository stays the same
    (old / "404.html").write_text(_AWAY_ANY.format(to=html.escape(url), js=json.dumps(url)), encoding="utf-8", newline="\n")
    return True
