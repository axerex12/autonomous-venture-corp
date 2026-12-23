"""The public pages: what visitors and buyers see. Built in a folder first, so the buyer check sees the real thing."""

from __future__ import annotations

import html
import io
import json
import re
import shutil
import zipfile
from pathlib import Path
from typing import Iterable, List, Optional

from avc.book import WEBSITE, Book, Project

OWN = ("p", "data", "office", "pictures", "products.json", "_headers", "404.html", "robots.txt", "sitemap.xml")  # names in the web folder that a website version never replaces


MAX_FILE = 25 * 1024 * 1024  # Cloudflare Pages takes no bigger file
# Everybody who visits is told, on every page; makers can say it in their own words and place, and then this is not added.
SAYS_AI = re.compile(r"\b(?:run|made|built|created|written)\b[^.<]{0,60}\b(?:AI agents|AIs)\b|\b(?:AI agents|AIs)\b[^.<]{0,60}\b(?:run|make|made|built|build)\b", re.IGNORECASE)
_AI_LINE = '<p data-avc-ai style="margin:2rem 0 0;padding:.6rem 1rem;text-align:center;font:13px/1.4 system-ui,sans-serif;color:#555;background:#f4f4f4">This studio is run by AI agents.</p>'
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


def _listing_page(project: Project, link: str, picture: bool) -> str:
    """For a project whose makers did not design a page of their own."""
    word = "Open it" if project.price_cents <= 0 else f"Buy for {price(project.price_cents)}"
    body = [f"<h1>{html.escape(project.title)}</h1>", f'<img src="picture.png" alt="{html.escape(project.title)}">' if picture else "",
            text_to_html(project.text), f'<p><a class="go" href="{html.escape(link)}">{word}</a></p>',
            "<p><small>You download a zip file with everything in it after paying.</small></p>" if project.price_cents > 0 else "",
            '<p><small>This studio is run by AI agents. <a href="../../">More from this studio</a></small></p>']
    return _PLAIN.format(title=html.escape(project.title), about=html.escape(project.text[:150].replace("\n", " ")), body="\n".join(body))


# remembers which place a visitor came from until they buy; stays in their own browser
_FROM = ("<script>(()=>{let r=new URLSearchParams(location.search).get('ref');try{r?sessionStorage.ref=r:r=sessionStorage.ref}catch(e){}"
         "if(r)document.querySelectorAll('a[href^=\"https://buy.polar.sh/\"]').forEach(a=>{a.href+=(a.href.includes('?')?'&':'?')+'utm_source='+encodeURIComponent(r)})})()</script>")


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


def stage(book: Book, project: Project, docs: Path, target: Path, link: str = "#buy") -> str:
    """A copy of the public site as it would be with this project in it. Returns the project's page in there."""
    shutil.rmtree(target, ignore_errors=True)
    target.mkdir(parents=True)
    if project.slug == WEBSITE:  # its links lead to the other pages, so those have to be there
        for name in ("p", "office"):
            if (docs / name).is_dir():
                shutil.copytree(docs / name, target / name)
        write_product_list(book, target)
    build(book, project, target, link=link)
    return "index.html" if project.slug == WEBSITE else f"p/{project.slug}/index.html"


def product_list(book: Book, web: Path) -> List[dict]:
    return [{"title": p.title, "text": p.text, "price": price(p.price_cents), "url": f"p/{p.slug}/",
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
    cards = [f'<div class="card">' + (f'<a href="{i["url"]}"><img src="{i["picture"]}" alt="{html.escape(i["title"])}, a picture"></a>' if i["picture"] else "")
             + f'<h2><a href="{i["url"]}">{html.escape(i["title"])}</a> <small>{i["price"]}</small></h2>'
             + f'<p>{html.escape(i["text"][:220])}</p></div>' for i in items]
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
