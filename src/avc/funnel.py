"""Growth funnel & traffic distribution: SEO product landing pages and multi-platform promo."""

from __future__ import annotations

import html
import json
import re
import shutil
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx

_EXCLUDED_ARTIFACT_JSON = frozenset(
    {
        "growth_kit.json",
        "spec.json",
        "promo_posts.json",
        "promo_render_spec.json",
    }
)


def _utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _format_srt_timestamp(seconds: int) -> str:
    hrs = seconds // 3600
    mins = (seconds % 3600) // 60
    secs = seconds % 60
    return f"{hrs:02d}:{mins:02d}:{secs:02d},000"


def _compute_demo_url(github_repo_slug: str, venture_id: str) -> str:
    slug = github_repo_slug.strip().strip("/")
    if "/" in slug:
        owner, repo = slug.split("/", 1)
        owner = owner.strip()
        repo = repo.strip()
        if owner and repo:
            return f"https://{owner}.github.io/{repo}/products/{venture_id}/"
    return f"./products/{venture_id}/"


def _copy_demo_assets(artifact_dir: Path, demo_dir: Path) -> List[str]:
    demo_dir.mkdir(parents=True, exist_ok=True)
    copied: List[str] = []
    if not artifact_dir.exists():
        return copied

    for item in sorted(artifact_dir.iterdir()):
        if not item.is_file():
            continue
        name = item.name
        suffix = item.suffix.lower()
        if name == "index.html" or suffix in {".css", ".js"}:
            shutil.copy2(item, demo_dir / name)
            copied.append(name)
        elif suffix == ".json":
            if name in _EXCLUDED_ARTIFACT_JSON or name.endswith("_dryrun.json"):
                continue
            shutil.copy2(item, demo_dir / name)
            copied.append(name)
    return copied


def _render_product_landing_html(
    *,
    venture_id: str,
    title: str,
    tagline: str,
    sales_copy: str,
    seo_title: str,
    keywords: List[str],
    price_cents: int,
    checkout_url: str,
    features: List[str],
) -> str:
    esc_title = html.escape(title, quote=True)
    esc_seo_title = html.escape(seo_title or title, quote=True)
    esc_tagline = html.escape(tagline, quote=True)
    esc_keywords = html.escape(", ".join(keywords), quote=True)
    esc_checkout = html.escape(checkout_url or "#", quote=True)
    esc_venture_id = html.escape(venture_id, quote=True)
    price_str = f"${price_cents / 100:.2f}"

    paragraphs = [p.strip() for p in sales_copy.splitlines() if p.strip()]
    sales_html = "\n          ".join(f"<p>{html.escape(p)}</p>" for p in paragraphs)
    if not sales_html:
        sales_html = f"<p>{esc_tagline}</p>"

    feature_items = "".join(
        f'          <li class="feature-item"><span class="check">&#10003;</span> {html.escape(feat)}</li>\n'
        for feat in features
        if feat.strip()
    )
    features_block = ""
    if feature_items:
        features_block = (
            '      <section class="card features-card">\n'
            "        <h2>What's Included</h2>\n"
            '        <ul class="feature-list">\n'
            f"{feature_items}"
            "        </ul>\n"
            "      </section>\n"
        )

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>{esc_seo_title}</title>
  <meta name="description" content="{esc_tagline}" />
  <meta name="keywords" content="{esc_keywords}" />
  <meta property="og:title" content="{esc_seo_title}" />
  <meta property="og:description" content="{esc_tagline}" />
  <meta property="og:type" content="product" />
  <style>
    :root {{
      --bg: #0b0f19;
      --surface: #111827;
      --surface-2: #1e293b;
      --border: #263248;
      --text: #f8fafc;
      --muted: #94a3b8;
      --accent: #38bdf8;
      --accent-2: #6366f1;
      --success: #34d399;
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      font-family: Inter, -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      background: radial-gradient(circle at top, #131c31 0%, var(--bg) 55%);
      color: var(--text);
      line-height: 1.6;
    }}
    .container {{
      max-width: 1080px;
      margin: 0 auto;
      padding: 24px 20px 64px;
    }}
    .topbar {{
      display: flex;
      flex-wrap: wrap;
      justify-content: space-between;
      align-items: center;
      gap: 12px;
      margin-bottom: 32px;
      font-size: 0.9rem;
    }}
    .nav-links {{
      display: flex;
      gap: 16px;
      flex-wrap: wrap;
    }}
    .nav-links a {{
      color: var(--muted);
      text-decoration: none;
    }}
    .nav-links a:hover {{ color: var(--accent); }}
    .hero {{
      background: linear-gradient(145deg, rgba(30, 41, 59, 0.8), rgba(17, 24, 39, 0.95));
      border: 1px solid var(--border);
      border-radius: 20px;
      padding: 40px 32px;
      margin-bottom: 28px;
      box-shadow: 0 20px 50px rgba(0, 0, 0, 0.35);
    }}
    .pill-row {{
      display: flex;
      flex-wrap: wrap;
      gap: 10px;
      align-items: center;
      margin-bottom: 16px;
    }}
    .price-pill {{
      display: inline-block;
      background: rgba(52, 211, 153, 0.14);
      color: var(--success);
      border: 1px solid rgba(52, 211, 153, 0.35);
      padding: 5px 14px;
      border-radius: 999px;
      font-weight: 700;
      font-size: 0.95rem;
    }}
    .id-pill {{
      color: var(--muted);
      font-size: 0.85rem;
      background: rgba(148, 163, 184, 0.1);
      padding: 4px 10px;
      border-radius: 999px;
    }}
    h1 {{
      margin: 0 0 12px;
      font-size: clamp(1.9rem, 4vw, 2.8rem);
      line-height: 1.15;
    }}
    .tagline {{
      color: var(--muted);
      font-size: 1.15rem;
      margin: 0 0 26px;
      max-width: 720px;
    }}
    .cta-row {{
      display: flex;
      flex-wrap: wrap;
      gap: 14px;
    }}
    .btn {{
      display: inline-flex;
      align-items: center;
      justify-content: center;
      padding: 13px 24px;
      border-radius: 12px;
      font-weight: 600;
      text-decoration: none;
      transition: transform 0.15s ease, opacity 0.15s ease;
    }}
    .btn:hover {{ transform: translateY(-1px); opacity: 0.95; }}
    .btn-primary {{
      background: linear-gradient(135deg, var(--accent), var(--accent-2));
      color: #0b0f19;
    }}
    .btn-secondary {{
      background: var(--surface-2);
      color: var(--text);
      border: 1px solid var(--border);
    }}
    .demo-section {{
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 18px;
      padding: 20px;
      margin-bottom: 28px;
    }}
    .demo-header {{
      display: flex;
      justify-content: space-between;
      align-items: center;
      flex-wrap: wrap;
      gap: 12px;
      margin-bottom: 14px;
    }}
    .demo-header h2 {{ margin: 0; font-size: 1.2rem; }}
    iframe.demo-frame {{
      width: 100%;
      height: 620px;
      border: 1px solid var(--border);
      border-radius: 12px;
      background: #0f172a;
    }}
    .grid {{
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(290px, 1fr));
      gap: 20px;
    }}
    .card {{
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 16px;
      padding: 24px;
    }}
    .card h2 {{
      margin-top: 0;
      font-size: 1.25rem;
    }}
    .feature-list {{
      list-style: none;
      padding: 0;
      margin: 0;
      display: grid;
      gap: 10px;
    }}
    .feature-item {{
      display: flex;
      gap: 10px;
      align-items: flex-start;
      color: #e2e8f0;
    }}
    .check {{
      color: var(--success);
      font-weight: 700;
    }}
    @media (max-width: 640px) {{
      .hero {{ padding: 28px 20px; }}
      iframe.demo-frame {{ height: 480px; }}
    }}
  </style>
</head>
<body>
  <div class="container">
    <nav class="topbar">
      <div class="nav-links">
        <a href="../index.html">&larr; All Products</a>
        <a href="../../index.html">Company Dashboard</a>
      </div>
      <span class="id-pill">{esc_venture_id}</span>
    </nav>

    <header class="hero">
      <div class="pill-row">
        <span class="price-pill">{price_str}</span>
      </div>
      <h1>{esc_title}</h1>
      <p class="tagline">{esc_tagline}</p>
      <div class="cta-row">
        <a class="btn btn-primary" href="{esc_checkout}" target="_blank" rel="noopener noreferrer" data-goatcounter-click="checkout-{esc_venture_id}">Buy Full Kit ({price_str})</a>
        <a class="btn btn-secondary" href="./demo/index.html" target="_blank" rel="noopener noreferrer">Open Full-Screen Demo</a>
      </div>
    </header>

    <section class="demo-section">
      <div class="demo-header">
        <h2>Interactive Live Demo</h2>
        <a class="btn btn-secondary" href="./demo/index.html" target="_blank" rel="noopener noreferrer">Open Full-Screen Demo</a>
      </div>
      <iframe class="demo-frame" src="./demo/index.html" title="{esc_title} Interactive Demo" loading="lazy"></iframe>
    </section>

    <div class="grid">
{features_block}      <section class="card sales-card">
        <h2>About This Toolkit</h2>
        {sales_html}
      </section>
    </div>
  </div>
</body>
</html>
"""


def _rebuild_products_catalog(products_dir: Path) -> Path:
    products: List[Dict[str, Any]] = []
    if products_dir.exists():
        for entry in sorted(products_dir.iterdir()):
            meta_file = entry / "meta.json"
            if entry.is_dir() and meta_file.is_file():
                try:
                    data = json.loads(meta_file.read_text(encoding="utf-8"))
                    if isinstance(data, dict):
                        products.append(data)
                except (OSError, json.JSONDecodeError):
                    continue

    products.sort(key=lambda p: str(p.get("updated_at", "")), reverse=True)

    cards_html = []
    for prod in products:
        vid = html.escape(str(prod.get("venture_id", "")), quote=True)
        title = html.escape(str(prod.get("title", vid)), quote=True)
        tagline = html.escape(str(prod.get("tagline", "")), quote=True)
        price_cents = int(prod.get("price_cents", 0) or 0)
        price_str = f"${price_cents / 100:.2f}"
        checkout = html.escape(str(prod.get("checkout_url", "#") or "#"), quote=True)
        cards_html.append(
            f"""      <article class="card">
        <div class="card-top">
          <span class="price-pill">{price_str}</span>
          <span class="vid">{vid}</span>
        </div>
        <h2>{title}</h2>
        <p>{tagline}</p>
        <div class="actions">
          <a class="btn btn-primary" href="./{vid}/index.html">View Product &amp; Demo</a>
          <a class="btn btn-secondary" href="{checkout}" target="_blank" rel="noopener noreferrer" data-goatcounter-click="checkout-{vid}">Buy Full Kit</a>
        </div>
      </article>"""
        )

    grid_content = "\n".join(cards_html) if cards_html else '      <p class="empty">No products deployed yet.</p>'
    catalog_html = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Product Catalog — Autonomous Venture Corp</title>
  <style>
    :root {{
      --bg: #0b0f19;
      --surface: #111827;
      --surface-2: #1e293b;
      --border: #263248;
      --text: #f8fafc;
      --muted: #94a3b8;
      --accent: #38bdf8;
      --accent-2: #6366f1;
      --success: #34d399;
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      font-family: Inter, -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      background: var(--bg);
      color: var(--text);
      line-height: 1.55;
    }}
    .container {{
      max-width: 1100px;
      margin: 0 auto;
      padding: 28px 20px 64px;
    }}
    .back-link {{
      color: var(--muted);
      text-decoration: none;
      font-size: 0.95rem;
    }}
    .back-link:hover {{ color: var(--accent); }}
    h1 {{ margin: 16px 0 8px; font-size: 2rem; }}
    .subtitle {{ color: var(--muted); margin: 0 0 28px; }}
    .grid {{
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(300px, 1fr));
      gap: 20px;
    }}
    .card {{
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 16px;
      padding: 22px;
      display: flex;
      flex-direction: column;
      gap: 12px;
    }}
    .card-top {{
      display: flex;
      justify-content: space-between;
      align-items: center;
    }}
    .price-pill {{
      background: rgba(52, 211, 153, 0.14);
      color: var(--success);
      border: 1px solid rgba(52, 211, 153, 0.35);
      padding: 4px 12px;
      border-radius: 999px;
      font-weight: 700;
      font-size: 0.88rem;
    }}
    .vid {{ color: var(--muted); font-size: 0.8rem; }}
    .card h2 {{ margin: 0; font-size: 1.25rem; }}
    .card p {{ margin: 0; color: var(--muted); flex: 1; }}
    .actions {{ display: flex; gap: 10px; flex-wrap: wrap; margin-top: 6px; }}
    .btn {{
      display: inline-block;
      padding: 10px 16px;
      border-radius: 10px;
      text-decoration: none;
      font-weight: 600;
      font-size: 0.9rem;
    }}
    .btn-primary {{
      background: linear-gradient(135deg, var(--accent), var(--accent-2));
      color: #0b0f19;
    }}
    .btn-secondary {{
      background: var(--surface-2);
      color: var(--text);
      border: 1px solid var(--border);
    }}
  </style>
</head>
<body>
  <div class="container">
    <a class="back-link" href="../index.html">&larr; Company Dashboard</a>
    <h1>Deployed Products</h1>
    <p class="subtitle">Interactive toolkits and digital products built by Autonomous Venture Corp.</p>
    <div class="grid">
{grid_content}
    </div>
  </div>
</body>
</html>
"""
    catalog_path = products_dir / "index.html"
    catalog_path.write_text(catalog_html, encoding="utf-8")
    return catalog_path


def deploy_product_landing_page(
    *,
    docs_dir: Path,
    venture_id: str,
    title: str,
    tagline: str,
    sales_copy: str,
    seo_title: str,
    keywords: List[str],
    price_cents: int,
    checkout_url: str,
    artifact_dir: Path,
    github_repo_slug: str = "",
    features: List[str] | None = None,
) -> tuple[Path, str]:
    """Deploy a product's interactive demo + SEO landing page under docs/products/<venture_id>/."""
    docs_root = Path(docs_dir)
    artifact_root = Path(artifact_dir)
    products_dir = docs_root / "products"
    product_dir = products_dir / venture_id
    demo_dir = product_dir / "demo"

    _copy_demo_assets(artifact_root, demo_dir)

    meta = {
        "venture_id": venture_id,
        "title": title,
        "tagline": tagline,
        "price_cents": price_cents,
        "checkout_url": checkout_url,
        "demo_path": "./demo/index.html",
        "updated_at": _utc_iso(),
    }
    meta_path = product_dir / "meta.json"
    meta_path.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")

    landing_html = _render_product_landing_html(
        venture_id=venture_id,
        title=title,
        tagline=tagline,
        sales_copy=sales_copy,
        seo_title=seo_title,
        keywords=keywords,
        price_cents=price_cents,
        checkout_url=checkout_url,
        features=features or [],
    )
    landing_page_path = product_dir / "index.html"
    landing_page_path.write_text(landing_html, encoding="utf-8")

    _rebuild_products_catalog(products_dir)
    rebuild_seo_sitemap(docs_dir, github_repo_slug)
    demo_url = _compute_demo_url(github_repo_slug, venture_id)
    return landing_page_path, demo_url


_GOATCOUNTER_CODE_RE = re.compile(r"^[a-z0-9-]{2,50}$")


def inject_analytics(docs_dir: Path, goatcounter_code: str) -> int:
    """Add the free GoatCounter tracking script to every docs/ page missing it; returns pages changed."""
    code = goatcounter_code.strip().lower()
    if not _GOATCOUNTER_CODE_RE.match(code):
        return 0
    snippet = (
        f'<script data-goatcounter="https://{code}.goatcounter.com/count" '
        'async src="//gc.zgo.at/count.js"></script>\n'
    )
    changed = 0
    for page in Path(docs_dir).rglob("*.html"):
        text = page.read_text(encoding="utf-8", errors="ignore")
        if "data-goatcounter=" in text or "</head>" not in text:
            continue
        page.write_text(text.replace("</head>", snippet + "</head>", 1), encoding="utf-8")
        changed += 1
    return changed


def fetch_goatcounter_visits(
    goatcounter_code: str,
    api_token: str,
    *,
    days: int = 30,
    transport: httpx.BaseTransport | None = None,
    page_delay: float = 0.3,
    max_pages: int = 20,
) -> Optional[Dict[str, int]]:
    """Path -> visitors over the last `days` from GET /api/v0/stats/hits (api.json, checked 2026-12-10).

    None when credentials are missing: analytics unavailable, never "zero visits".
    Raises on HTTP/API errors so callers can treat the data as unavailable.
    Event names (e.g. checkout-<venture_id> clicks) come back as paths too.
    """
    code = goatcounter_code.strip().lower()
    if not _GOATCOUNTER_CODE_RE.match(code) or not api_token.strip():
        return None
    # spec: date-time, "should be rounded to the hour"
    start = (datetime.now(timezone.utc) - timedelta(days=days)).replace(minute=0, second=0, microsecond=0)
    params: Dict[str, Any] = {"start": start.strftime("%Y-%m-%dT%H:%M:%SZ"), "limit": 100}
    visits: Dict[str, int] = {}
    seen_path_ids: List[str] = []
    with httpx.Client(timeout=20.0, transport=transport) as client:
        for page in range(max_pages):
            if page:
                time.sleep(page_delay)  # documented limit: 4 requests/second
                # pagination: exclude the path IDs already returned
                # Comma-separated on purpose: the server decodes this into goatcounter.Strings, whose
                # UnmarshalText splits on "," (types.go); repeated keys would keep only the first value.
                # It fetches limit+1 rows and sets more=true when there are extra (hit_list.go HitLists.List).
                params["exclude_paths"] = ",".join(seen_path_ids)
            resp = client.get(
                f"https://{code}.goatcounter.com/api/v0/stats/hits",
                params=params,
                headers={"Authorization": f"Bearer {api_token.strip()}"},
            )
            resp.raise_for_status()
            payload = resp.json()
            if not isinstance(payload, dict) or not isinstance(payload.get("hits", []), list):
                raise ValueError("GoatCounter stats/hits returned an unexpected shape")
            for hit in payload.get("hits") or []:
                if not isinstance(hit, dict) or not hit.get("path"):
                    continue
                visits[str(hit["path"])] = visits.get(str(hit["path"]), 0) + int(hit.get("count") or 0)
                if hit.get("path_id") is not None:
                    seen_path_ids.append(str(hit["path_id"]))
            if not payload.get("more"):
                return visits
    raise RuntimeError(f"GoatCounter pagination exceeded {max_pages} pages; refusing partial data")


def rebuild_seo_sitemap(docs_dir: Path, github_repo_slug: str) -> Optional[Path]:
    """Generate docs/sitemap.xml and docs/robots.txt for free Google/Bing indexing."""
    slug = github_repo_slug.strip().strip("/")
    if "/" not in slug:
        return None
    owner, repo = slug.split("/", 1)
    owner = owner.strip()
    repo = repo.strip()
    if not owner or not repo:
        return None

    base_url = f"https://{owner}.github.io/{repo}"
    urls: List[str] = [
        f"{base_url}/",
        f"{base_url}/products/",
        f"{base_url}/experiments/",
    ]
    for sub, folder in (("products", docs_dir / "products"), ("experiments", docs_dir / "experiments")):
        if folder.exists():
            for entry in sorted(folder.iterdir()):
                if entry.is_dir() and (entry / "index.html").is_file():
                    urls.append(f"{base_url}/{sub}/{entry.name}/")

    xml_entries = "\n".join(f"  <url><loc>{html.escape(u, quote=True)}</loc></url>" for u in urls)
    sitemap_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        f"{xml_entries}\n"
        "</urlset>\n"
    )
    sitemap_path = docs_dir / "sitemap.xml"
    sitemap_path.write_text(sitemap_xml, encoding="utf-8")

    robots_path = docs_dir / "robots.txt"
    robots_path.write_text(
        f"User-agent: *\nAllow: /\nSitemap: {base_url}/sitemap.xml\n",
        encoding="utf-8",
    )
    return sitemap_path


def _compute_experiment_url(github_repo_slug: str, venture_id: str) -> str:
    slug = github_repo_slug.strip().strip("/")
    if "/" in slug:
        owner, repo = slug.split("/", 1)
        owner = owner.strip()
        repo = repo.strip()
        if owner and repo:
            return f"https://{owner}.github.io/{repo}/experiments/{venture_id}/"
    return f"./experiments/{venture_id}/"


def _copy_experiment_assets(artifact_dir: Path, app_dir: Path) -> List[str]:
    app_dir.mkdir(parents=True, exist_ok=True)
    copied: List[str] = []
    if not artifact_dir.exists():
        return copied

    for item in sorted(artifact_dir.rglob("*")):
        if not item.is_file():
            continue
        name = item.name
        suffix = item.suffix.lower()
        include = False
        if name == "index.html" or suffix in {".css", ".js", ".svg", ".txt", ".md"}:
            include = True
        elif suffix == ".json":
            if name not in _EXCLUDED_ARTIFACT_JSON and not name.endswith("_dryrun.json"):
                include = True
        if not include:
            continue
        rel = item.relative_to(artifact_dir)
        dest = app_dir / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(item, dest)
        copied.append(rel.as_posix())
    return copied


def _render_experiment_showcase_html(
    *,
    venture_id: str,
    title: str,
    tagline: str,
    experiment_kind: str,
    sales_copy: str,
    seo_title: str,
    keywords: List[str],
    monetization_hook: str,
    checkout_url: str,
    features: List[str],
) -> str:
    esc_title = html.escape(title, quote=True)
    esc_seo = html.escape(seo_title or title, quote=True)
    esc_tagline = html.escape(tagline, quote=True)
    esc_kind = html.escape(experiment_kind or "interactive_web_app", quote=True)
    esc_copy = html.escape(sales_copy, quote=True)
    esc_hook = html.escape(monetization_hook, quote=True)
    esc_keywords = html.escape(", ".join(keywords), quote=True)
    esc_vid = html.escape(venture_id, quote=True)
    esc_checkout = html.escape(checkout_url, quote=True) if checkout_url else ""

    features_html = ""
    if features:
        items = "\n".join(f"          <li>{html.escape(str(f), quote=True)}</li>" for f in features)
        features_html = f"""      <section class="panel">
        <h2>Highlights &amp; Mechanics</h2>
        <ul class="features">
{items}
        </ul>
      </section>"""

    cta_html = ""
    if esc_checkout:
        cta_html = (
            f'<a class="btn btn-secondary" href="{esc_checkout}" data-goatcounter-click="checkout-{esc_vid}" '
            f'target="_blank" rel="noopener noreferrer">Support / Unlock Pro</a>'
        )

    hook_html = ""
    if esc_hook:
        hook_html = f'<p class="hook"><strong>Monetization &amp; Growth Hook:</strong> {esc_hook}</p>'

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>{esc_seo}</title>
  <meta name="description" content="{esc_tagline}" />
  <meta name="keywords" content="{esc_keywords}" />
  <meta property="og:title" content="{esc_seo}" />
  <meta property="og:description" content="{esc_tagline}" />
  <meta property="og:type" content="website" />
  <style>
    :root {{
      --bg: #0b0f19;
      --surface: #111827;
      --surface-2: #1e293b;
      --border: #263248;
      --text: #f8fafc;
      --muted: #94a3b8;
      --accent: #38bdf8;
      --accent-2: #a855f7;
      --success: #34d399;
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      font-family: Inter, -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      background: var(--bg);
      color: var(--text);
      line-height: 1.6;
    }}
    .container {{
      max-width: 1120px;
      margin: 0 auto;
      padding: 28px 20px 64px;
    }}
    .nav {{
      display: flex;
      gap: 16px;
      flex-wrap: wrap;
      margin-bottom: 22px;
      font-size: 0.92rem;
    }}
    .nav a {{
      color: var(--muted);
      text-decoration: none;
    }}
    .nav a:hover {{ color: var(--accent); }}
    .hero {{
      background: linear-gradient(145deg, var(--surface), var(--surface-2));
      border: 1px solid var(--border);
      border-radius: 18px;
      padding: 28px;
      margin-bottom: 24px;
    }}
    .badges {{
      display: flex;
      gap: 10px;
      align-items: center;
      flex-wrap: wrap;
      margin-bottom: 12px;
    }}
    .badge {{
      background: rgba(168, 85, 247, 0.16);
      color: #e9d5ff;
      border: 1px solid rgba(168, 85, 247, 0.4);
      padding: 4px 12px;
      border-radius: 999px;
      font-size: 0.82rem;
      font-weight: 700;
      text-transform: uppercase;
      letter-spacing: 0.04em;
    }}
    .vid {{ color: var(--muted); font-size: 0.82rem; }}
    h1 {{ margin: 0 0 10px; font-size: 2.1rem; line-height: 1.2; }}
    .tagline {{ margin: 0 0 14px; font-size: 1.1rem; color: var(--muted); }}
    .copy {{ margin: 0 0 18px; color: var(--text); }}
    .hook {{
      background: rgba(52, 211, 153, 0.1);
      border: 1px solid rgba(52, 211, 153, 0.3);
      color: #d1fae5;
      padding: 10px 14px;
      border-radius: 10px;
      margin: 0 0 18px;
      font-size: 0.94rem;
    }}
    .actions {{ display: flex; gap: 12px; flex-wrap: wrap; }}
    .btn {{
      display: inline-block;
      padding: 11px 18px;
      border-radius: 10px;
      text-decoration: none;
      font-weight: 600;
      font-size: 0.95rem;
    }}
    .btn-primary {{
      background: linear-gradient(135deg, var(--accent), var(--accent-2));
      color: #0b0f19;
    }}
    .btn-secondary {{
      background: var(--surface-2);
      color: var(--text);
      border: 1px solid var(--border);
    }}
    .stage {{
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 18px;
      overflow: hidden;
      margin-bottom: 24px;
    }}
    .stage-bar {{
      display: flex;
      justify-content: space-between;
      align-items: center;
      padding: 12px 18px;
      background: var(--surface-2);
      border-bottom: 1px solid var(--border);
      font-size: 0.88rem;
      color: var(--muted);
    }}
    iframe {{
      display: block;
      width: 100%;
      height: 620px;
      border: 0;
      background: #090d16;
    }}
    .panel {{
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 16px;
      padding: 22px;
    }}
    .panel h2 {{ margin: 0 0 12px; font-size: 1.2rem; }}
    .features {{ margin: 0; padding-left: 20px; color: var(--muted); }}
    .features li {{ margin-bottom: 6px; }}
    @media (max-width: 720px) {{
      h1 {{ font-size: 1.6rem; }}
      iframe {{ height: 480px; }}
    }}
  </style>
</head>
<body>
  <div class="container">
    <nav class="nav">
      <a href="../index.html">&larr; Experiments Lab</a>
      <a href="../../index.html">AVC Command Center</a>
    </nav>
    <header class="hero">
      <div class="badges">
        <span class="badge">{esc_kind}</span>
        <span class="vid">{esc_vid}</span>
      </div>
      <h1>{esc_title}</h1>
      <p class="tagline">{esc_tagline}</p>
      <p class="copy">{esc_copy}</p>
      {hook_html}
      <div class="actions">
        <a class="btn btn-primary" href="./app/index.html" target="_blank" rel="noopener noreferrer">Launch Full-Screen Experiment</a>
        {cta_html}
      </div>
    </header>
    <section class="stage">
      <div class="stage-bar">
        <span>Live Interactive Sandbox</span>
        <a href="./app/index.html" style="color: var(--accent); text-decoration: none;">Open ./app/index.html &nearr;</a>
      </div>
      <iframe src="./app/index.html" title="{esc_title}" loading="lazy"></iframe>
    </section>
{features_html}
  </div>
</body>
</html>
"""


def _rebuild_experiments_catalog(experiments_dir: Path) -> Path:
    experiments: List[Dict[str, Any]] = []
    if experiments_dir.exists():
        for entry in sorted(experiments_dir.iterdir()):
            meta_file = entry / "meta.json"
            if entry.is_dir() and meta_file.is_file():
                try:
                    data = json.loads(meta_file.read_text(encoding="utf-8"))
                    if isinstance(data, dict):
                        experiments.append(data)
                except (OSError, json.JSONDecodeError):
                    continue

    experiments.sort(key=lambda e: str(e.get("updated_at", "")), reverse=True)

    cards_html = []
    for exp in experiments:
        vid = html.escape(str(exp.get("venture_id", "")), quote=True)
        title = html.escape(str(exp.get("title", vid)), quote=True)
        tagline = html.escape(str(exp.get("tagline", "")), quote=True)
        kind = html.escape(str(exp.get("experiment_kind", "interactive_web_app")), quote=True)
        hook = html.escape(str(exp.get("monetization_hook", "")), quote=True)
        hook_line = f'<p class="hook">{hook}</p>' if hook else ""
        cards_html.append(
            f"""      <article class="card">
        <div class="card-top">
          <span class="kind-pill">{kind}</span>
          <span class="vid">{vid}</span>
        </div>
        <h2>{title}</h2>
        <p>{tagline}</p>
        {hook_line}
        <div class="actions">
          <a class="btn btn-primary" href="./{vid}/index.html">Open Showcase</a>
          <a class="btn btn-secondary" href="./{vid}/app/index.html" target="_blank" rel="noopener noreferrer">Full-Screen App</a>
        </div>
      </article>"""
        )

    grid_content = (
        "\n".join(cards_html) if cards_html else '      <p class="empty">No experiments deployed yet.</p>'
    )
    catalog_html = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Experiments Lab — Autonomous Venture Corp</title>
  <style>
    :root {{
      --bg: #0b0f19;
      --surface: #111827;
      --surface-2: #1e293b;
      --border: #263248;
      --text: #f8fafc;
      --muted: #94a3b8;
      --accent: #38bdf8;
      --accent-2: #a855f7;
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      font-family: Inter, -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      background: var(--bg);
      color: var(--text);
      line-height: 1.55;
    }}
    .container {{
      max-width: 1100px;
      margin: 0 auto;
      padding: 28px 20px 64px;
    }}
    .back-link {{
      color: var(--muted);
      text-decoration: none;
      font-size: 0.95rem;
    }}
    .back-link:hover {{ color: var(--accent); }}
    h1 {{ margin: 16px 0 8px; font-size: 2rem; }}
    .subtitle {{ color: var(--muted); margin: 0 0 28px; }}
    .grid {{
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(300px, 1fr));
      gap: 20px;
    }}
    .card {{
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 16px;
      padding: 22px;
      display: flex;
      flex-direction: column;
      gap: 12px;
    }}
    .card-top {{
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 8px;
    }}
    .kind-pill {{
      background: rgba(168, 85, 247, 0.16);
      color: #e9d5ff;
      border: 1px solid rgba(168, 85, 247, 0.4);
      padding: 4px 12px;
      border-radius: 999px;
      font-weight: 700;
      font-size: 0.82rem;
    }}
    .vid {{ color: var(--muted); font-size: 0.8rem; }}
    .card h2 {{ margin: 0; font-size: 1.25rem; }}
    .card p {{ margin: 0; color: var(--muted); flex: 1; }}
    .hook {{ font-size: 0.86rem; color: #cbd5e1; }}
    .actions {{ display: flex; gap: 10px; flex-wrap: wrap; margin-top: 6px; }}
    .btn {{
      display: inline-block;
      padding: 10px 16px;
      border-radius: 10px;
      text-decoration: none;
      font-weight: 600;
      font-size: 0.9rem;
    }}
    .btn-primary {{
      background: linear-gradient(135deg, var(--accent), var(--accent-2));
      color: #0b0f19;
    }}
    .btn-secondary {{
      background: var(--surface-2);
      color: var(--text);
      border: 1px solid var(--border);
    }}
  </style>
</head>
<body>
  <div class="container">
    <a class="back-link" href="../index.html">&larr; AVC Command Center</a>
    <h1>Experiments Lab</h1>
    <p class="subtitle">Moonshot games, interactive web apps, and creative experiments by Autonomous Venture Corp.</p>
    <div class="grid">
{grid_content}
    </div>
  </div>
</body>
</html>
"""
    catalog_path = experiments_dir / "index.html"
    catalog_path.write_text(catalog_html, encoding="utf-8")
    return catalog_path


def deploy_experiment_page(
    *,
    docs_dir: Path,
    venture_id: str,
    title: str,
    tagline: str,
    experiment_kind: str,
    sales_copy: str,
    seo_title: str,
    keywords: List[str],
    monetization_hook: str,
    artifact_dir: Path,
    github_repo_slug: str = "",
    features: List[str] | None = None,
    checkout_url: str = "",
) -> tuple[Path, str]:
    """Deploy a wildcard experiment's interactive app + showcase page under docs/experiments/<venture_id>/."""
    docs_root = Path(docs_dir)
    artifact_root = Path(artifact_dir)
    experiments_dir = docs_root / "experiments"
    exp_dir = experiments_dir / venture_id
    app_dir = exp_dir / "app"

    _copy_experiment_assets(artifact_root, app_dir)

    meta = {
        "venture_id": venture_id,
        "title": title,
        "tagline": tagline,
        "experiment_kind": experiment_kind,
        "monetization_hook": monetization_hook,
        "checkout_url": checkout_url,
        "app_path": "./app/index.html",
        "updated_at": _utc_iso(),
    }
    meta_path = exp_dir / "meta.json"
    meta_path.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")

    showcase_html = _render_experiment_showcase_html(
        venture_id=venture_id,
        title=title,
        tagline=tagline,
        experiment_kind=experiment_kind,
        sales_copy=sales_copy,
        seo_title=seo_title,
        keywords=keywords,
        monetization_hook=monetization_hook,
        checkout_url=checkout_url,
        features=features or [],
    )
    experiment_index_path = exp_dir / "index.html"
    experiment_index_path.write_text(showcase_html, encoding="utf-8")

    _rebuild_experiments_catalog(experiments_dir)
    rebuild_seo_sitemap(docs_dir, github_repo_slug)
    live_url = _compute_experiment_url(github_repo_slug, venture_id)
    return experiment_index_path, live_url


class PromoPublisher:
    """Multi-platform promotional publisher (Dev.to, Bluesky, and Colab Shorts specs)."""

    DEVTO_API_URL = "https://dev.to/api/articles"
    BLUESKY_BASE_URL = "https://bsky.social"

    def __init__(
        self,
        *,
        dry_run: bool = True,
        devto_api_key: str = "",
        bluesky_handle: str = "",
        bluesky_app_password: str = "",
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.dry_run = dry_run
        self.devto_api_key = devto_api_key
        self.bluesky_handle = bluesky_handle
        self.bluesky_app_password = bluesky_app_password
        self.transport = transport

    def _client(self, timeout: float = 30.0) -> httpx.Client:
        return httpx.Client(timeout=timeout, transport=self.transport)

    @staticmethod
    def _sanitize_devto_tags(tags: List[str]) -> List[str]:
        cleaned: List[str] = []
        for tag in tags:
            norm = re.sub(r"[^a-z0-9]", "", tag.lower())
            if norm and norm not in cleaned:
                cleaned.append(norm)
            if len(cleaned) >= 4:
                break
        return cleaned

    def publish_devto(
        self,
        *,
        title: str,
        body_markdown: str,
        tags: List[str],
        canonical_url: str,
        artifact_dir: Path,
    ) -> dict:
        """Publish an article to Dev.to or write devto_dryrun.json when dry_run=True."""
        artifact_root = Path(artifact_dir)
        artifact_root.mkdir(parents=True, exist_ok=True)

        article_payload: Dict[str, Any] = {
            "title": title,
            "published": True,
            "body_markdown": body_markdown,
            "tags": self._sanitize_devto_tags(tags),
        }
        if canonical_url:
            article_payload["canonical_url"] = canonical_url
        payload = {"article": article_payload}

        if self.dry_run:
            audit_path = artifact_root / "devto_dryrun.json"
            audit_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
            slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-") or "post"
            return {
                "platform": "devto",
                "status": "dry_run",
                "dry_run": True,
                "url": f"https://dev.to/dry-run/{slug}",
                "audit_path": str(audit_path),
            }

        if not self.devto_api_key:
            raise ValueError("DEVTO_API_KEY is required when dry_run=False.")

        with self._client() as client:
            resp = client.post(
                self.DEVTO_API_URL,
                headers={
                    "api-key": self.devto_api_key,
                    "Content-Type": "application/json",
                    "Accept": "application/vnd.forem.api-v1+json",
                },
                json=payload,
            )
            resp.raise_for_status()
            data = resp.json()

        return {
            "platform": "devto",
            "status": "published",
            "dry_run": False,
            "id": data.get("id"),
            "url": str(data.get("url", "")),
            "response": data,
        }

    @staticmethod
    def _build_bluesky_post_record(text: str, link_url: str) -> Dict[str, Any]:
        clean_text = text.strip()
        clean_link = link_url.strip()

        if clean_link and clean_link not in clean_text:
            suffix = f"\n\n{clean_link}"
            max_body = max(0, 300 - len(suffix))
            if len(clean_text) > max_body:
                clean_text = clean_text[: max(0, max_body - 3)].rstrip() + "..."
            post_text = f"{clean_text}{suffix}".strip()
        else:
            post_text = clean_text[:300]

        record: Dict[str, Any] = {
            "$type": "app.bsky.feed.post",
            "text": post_text,
            "createdAt": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }

        if clean_link.startswith(("http://", "https://")) and clean_link in post_text:
            start_char = post_text.index(clean_link)
            byte_start = len(post_text[:start_char].encode("utf-8"))
            byte_end = byte_start + len(clean_link.encode("utf-8"))
            record["facets"] = [
                {
                    "index": {"byteStart": byte_start, "byteEnd": byte_end},
                    "features": [{"$type": "app.bsky.richtext.facet#link", "uri": clean_link}],
                }
            ]
        return record

    def publish_bluesky(
        self,
        *,
        text: str,
        link_url: str,
        artifact_dir: Path,
    ) -> dict:
        """Publish a post to Bluesky via ATProto or write bluesky_dryrun.json when dry_run=True."""
        artifact_root = Path(artifact_dir)
        artifact_root.mkdir(parents=True, exist_ok=True)
        record = self._build_bluesky_post_record(text, link_url)

        if self.dry_run:
            audit_path = artifact_root / "bluesky_dryrun.json"
            dry_payload = {
                "repo": self.bluesky_handle or "dry-run.bsky.social",
                "collection": "app.bsky.feed.post",
                "record": record,
            }
            audit_path.write_text(json.dumps(dry_payload, indent=2) + "\n", encoding="utf-8")
            return {
                "platform": "bluesky",
                "status": "dry_run",
                "dry_run": True,
                "uri": "at://did:plc:dryrun/app.bsky.feed.post/dry",
                "audit_path": str(audit_path),
            }

        if not (self.bluesky_handle and self.bluesky_app_password):
            raise ValueError("BLUESKY_HANDLE and BLUESKY_APP_PASSWORD are required when dry_run=False.")

        with self._client() as client:
            sess_resp = client.post(
                f"{self.BLUESKY_BASE_URL}/xrpc/com.atproto.server.createSession",
                json={"identifier": self.bluesky_handle, "password": self.bluesky_app_password},
            )
            sess_resp.raise_for_status()
            session = sess_resp.json()
            access_jwt = str(session["accessJwt"])
            did = str(session["did"])

            post_resp = client.post(
                f"{self.BLUESKY_BASE_URL}/xrpc/com.atproto.repo.createRecord",
                headers={"Authorization": f"Bearer {access_jwt}"},
                json={
                    "repo": did,
                    "collection": "app.bsky.feed.post",
                    "record": record,
                },
            )
            post_resp.raise_for_status()
            data = post_resp.json()

        return {
            "platform": "bluesky",
            "status": "published",
            "dry_run": False,
            "uri": str(data.get("uri", "")),
            "cid": str(data.get("cid", "")),
            "response": data,
        }

    def build_promo_short_spec(
        self,
        *,
        venture_id: str,
        title: str,
        tagline: str,
        demo_url: str,
        checkout_url: str,
        artifact_dir: Path,
    ) -> dict:
        """Write promo_captions.srt and promo_render_spec.json for Colab GPU rendering."""
        artifact_root = Path(artifact_dir)
        artifact_root.mkdir(parents=True, exist_ok=True)

        srt_path = artifact_root / "promo_captions.srt"
        spec_path = artifact_root / "promo_render_spec.json"
        output_mp4 = artifact_root / "promo_short.mp4"

        segments = [
            {
                "start_sec": 0,
                "end_sec": 5,
                "narration": f"Meet {title}. {tagline}",
                "on_screen_text": title,
            },
            {
                "start_sec": 5,
                "end_sec": 10,
                "narration": f"Try the interactive live demo in your browser at {demo_url or 'our product page'}.",
                "on_screen_text": "Try Live Demo",
            },
            {
                "start_sec": 10,
                "end_sec": 15,
                "narration": f"Unlock the complete toolkit today via {checkout_url or 'the link in bio'}.",
                "on_screen_text": "Buy Full Kit",
            },
        ]

        srt_blocks = [
            (
                f"{idx}\n"
                f"{_format_srt_timestamp(seg['start_sec'])} --> {_format_srt_timestamp(seg['end_sec'])}\n"
                f"{seg['narration']}\n"
            )
            for idx, seg in enumerate(segments, start=1)
        ]
        srt_path.write_text("\n".join(srt_blocks), encoding="utf-8")

        render_spec = {
            "venture_id": venture_id,
            "title": title,
            "aspect_ratio": "9:16",
            "resolution": "1080x1920",
            "fps": 30,
            "segments": segments,
            "captions_srt": str(srt_path),
            "output_mp4": str(output_mp4),
        }
        spec_path.write_text(json.dumps(render_spec, indent=2) + "\n", encoding="utf-8")

        return {
            "spec_path": str(spec_path),
            "output_mp4": str(output_mp4),
            "estimated_cu": 0.25,
        }

    def run_promo_campaign(
        self,
        *,
        venture_id: str,
        title: str,
        tagline: str,
        sales_copy: str,
        keywords: List[str],
        demo_url: str,
        checkout_url: str,
        artifact_dir: Path,
    ) -> dict:
        """Run Dev.to, Bluesky, and promo Shorts spec generation, capturing per-platform errors."""
        artifact_root = Path(artifact_dir)
        artifact_root.mkdir(parents=True, exist_ok=True)
        errors: Dict[str, str] = {}

        body_markdown = (
            f"# {title}\n\n"
            f"> {tagline}\n\n"
            f"{sales_copy.strip()}\n\n"
            f"## Links\n\n"
            f"- **Interactive Demo**: {demo_url}\n"
            f"- **Get the Full Kit**: {checkout_url}\n"
        )

        try:
            devto_res = self.publish_devto(
                title=title,
                body_markdown=body_markdown,
                tags=keywords,
                canonical_url=demo_url if demo_url.startswith("http") else "",
                artifact_dir=artifact_root,
            )
        except Exception as exc:
            errors["devto"] = str(exc)
            devto_res = {"platform": "devto", "status": "error", "error": str(exc)}

        try:
            bluesky_res = self.publish_bluesky(
                text=f"{title} — {tagline}",
                link_url=demo_url or checkout_url,
                artifact_dir=artifact_root,
            )
        except Exception as exc:
            errors["bluesky"] = str(exc)
            bluesky_res = {"platform": "bluesky", "status": "error", "error": str(exc)}

        try:
            short_res = self.build_promo_short_spec(
                venture_id=venture_id,
                title=title,
                tagline=tagline,
                demo_url=demo_url,
                checkout_url=checkout_url,
                artifact_dir=artifact_root,
            )
        except Exception as exc:
            errors["promo_short"] = str(exc)
            short_res = {"platform": "promo_short", "status": "error", "error": str(exc)}

        summary = {
            "venture_id": venture_id,
            "dry_run": self.dry_run,
            "demo_url": demo_url,
            "checkout_url": checkout_url,
            "devto": devto_res,
            "bluesky": bluesky_res,
            "promo_short": short_res,
            "errors": errors,
            "updated_at": _utc_iso(),
        }
        promo_posts_path = artifact_root / "promo_posts.json"
        promo_posts_path.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
        return summary
