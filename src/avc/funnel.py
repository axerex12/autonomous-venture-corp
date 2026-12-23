"""Growth funnel & traffic distribution: SEO product landing pages and multi-platform promo."""

from __future__ import annotations

import base64
import html
import json
import mimetypes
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
        "launch_kit.json",
        "promo_posts.json",
        "promo_render_spec.json",
        "polar_dryrun.json",
        "stripe_dryrun.json",
        "lemonsqueezy_dryrun.json",
        "modal_dryrun.json",
        "hashnode_dryrun.json",
        "indexnow_dryrun.json",
    }
)
# Files a browser app may load, besides its pages and data; the demo and the buyer's bundle carry the same set.
PAGE_ASSET_SUFFIXES = frozenset({".css", ".js", ".mjs", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".ico", ".woff",
                                 ".woff2", ".csv", ".txt", ".wasm", ".mp3", ".wav", ".ogg"})


def slugify_title(title: str, fallback: str = "") -> str:
    """Return a clean lowercase kebab-case URL slug (max 48 chars)."""
    cleaned = re.sub(r"[^a-z0-9]+", "-", (title or "").lower()).strip("-")
    if len(cleaned) > 48:
        cleaned = cleaned[:48].rstrip("-")
    return cleaned or (fallback or "product")


def _js_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False).replace("</", "<\\/")


def _inject_demo_mode_shim(
    html_text: str,
    *,
    checkout_url: str,
    demo_limits: List[str],
) -> str:
    """Inject demo-mode flags, preview ribbon, and export gating into demo/index.html only."""
    safe_checkout = checkout_url or "#"
    limits_list = [str(x).strip() for x in (demo_limits or []) if str(x).strip()]
    shim = (
        "<script>\n"
        f"window.AVC_DEMO_MODE = true;\n"
        f"window.AVC_CHECKOUT_URL = {_js_json(safe_checkout)};\n"
        f"window.AVC_DEMO_LIMITS = {_js_json(limits_list)};\n"
        "(function () {\n"
        "  if (window.__avcDemoShimLoaded) return;\n"
        "  window.__avcDemoShimLoaded = true;\n"
        "  function showUpgradePrompt() {\n"
        "    if (document.getElementById('avc-demo-modal')) return;\n"
        "    var overlay = document.createElement('div');\n"
        "    overlay.id = 'avc-demo-modal';\n"
        "    overlay.style.cssText = 'position:fixed;inset:0;background:rgba(2,6,23,0.78);display:flex;align-items:center;justify-content:center;z-index:99999;padding:16px;';\n"
        "    var box = document.createElement('div');\n"
        "    box.style.cssText = 'max-width:420px;width:100%;background:#111827;border:1px solid #334155;border-radius:14px;padding:22px;color:#f8fafc;font-family:system-ui,sans-serif;box-shadow:0 20px 45px rgba(0,0,0,0.45);';\n"
        "    var h = document.createElement('h3');\n"
        "    h.textContent = 'Full Export Unlocked in Paid Kit';\n"
        "    h.style.cssText = 'margin:0 0 8px;font-size:1.1rem;';\n"
        "    var p = document.createElement('p');\n"
        "    p.textContent = 'You are using the free interactive preview. Unlock full exports, all presets, and the offline bundle.';\n"
        "    p.style.cssText = 'margin:0 0 16px;color:#cbd5e1;font-size:0.92rem;line-height:1.5;';\n"
        "    var row = document.createElement('div');\n"
        "    row.style.cssText = 'display:flex;gap:10px;flex-wrap:wrap;';\n"
        "    var buy = document.createElement('a');\n"
        "    buy.href = window.AVC_CHECKOUT_URL || '#';\n"
        "    buy.target = '_blank';\n"
        "    buy.rel = 'noopener noreferrer';\n"
        "    buy.textContent = 'Unlock Full Kit';\n"
        "    buy.style.cssText = 'background:#38bdf8;color:#0b0f19;padding:9px 16px;border-radius:8px;font-weight:700;text-decoration:none;font-size:0.9rem;';\n"
        "    var close = document.createElement('button');\n"
        "    close.type = 'button';\n"
        "    close.textContent = 'Continue Preview';\n"
        "    close.style.cssText = 'background:#1e293b;color:#f8fafc;border:1px solid #334155;padding:9px 14px;border-radius:8px;cursor:pointer;font-size:0.9rem;';\n"
        "    close.addEventListener('click', function () { overlay.remove(); });\n"
        "    row.appendChild(buy); row.appendChild(close);\n"
        "    box.appendChild(h); box.appendChild(p); box.appendChild(row);\n"
        "    overlay.appendChild(box);\n"
        "    document.body.appendChild(overlay);\n"
        "  }\n"
        "  var origClick = HTMLAnchorElement.prototype.click;\n"
        "  HTMLAnchorElement.prototype.click = function () {\n"
        "    if (window.AVC_DEMO_MODE && this && this.hasAttribute && this.hasAttribute('download')) {\n"
        "      showUpgradePrompt();\n"
        "      return;\n"
        "    }\n"
        "    return origClick.apply(this, arguments);\n"
        "  };\n"
        "  document.addEventListener('DOMContentLoaded', function () {\n"
        "    if (!document.body || document.getElementById('avc-preview-ribbon')) return;\n"
        "    var bar = document.createElement('div');\n"
        "    bar.id = 'avc-preview-ribbon';\n"
        "    bar.style.cssText = 'background:#0f172a;border-bottom:1px solid #334155;color:#e2e8f0;padding:8px 14px;font-family:system-ui,sans-serif;font-size:0.84rem;display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap;';\n"
        "    var txt = document.createElement('span');\n"
        "    txt.textContent = 'Interactive Preview Mode — Exports & full presets unlocked in Full Kit';\n"
        "    var link = document.createElement('a');\n"
        "    link.href = window.AVC_CHECKOUT_URL || '#';\n"
        "    link.target = '_blank';\n"
        "    link.rel = 'noopener noreferrer';\n"
        "    link.textContent = 'Get Full Kit';\n"
        "    link.style.cssText = 'background:#38bdf8;color:#0b0f19;padding:4px 10px;border-radius:6px;font-weight:700;text-decoration:none;';\n"
        "    bar.appendChild(txt); bar.appendChild(link);\n"
        "    document.body.insertBefore(bar, document.body.firstChild);\n"
        "  });\n"
        "})();\n"
        "</script>\n"
    )
    if "</head>" in html_text:
        return html_text.replace("</head>", shim + "</head>", 1)
    if "<body" in html_text:
        return shim + html_text
    return shim + html_text


def _utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _format_srt_timestamp(seconds: int) -> str:
    hrs = seconds // 3600
    mins = (seconds % 3600) // 60
    secs = seconds % 60
    return f"{hrs:02d}:{mins:02d}:{secs:02d},000"


def _compute_demo_url(
    github_repo_slug: str,
    page_key: str,
    *,
    storefront_base_url: str = "",
) -> str:
    base = (storefront_base_url or "").strip().rstrip("/")
    if base:
        return f"{base}/products/{page_key}/"
    slug = github_repo_slug.strip().strip("/")
    if "/" in slug:
        owner, repo = slug.split("/", 1)
        owner = owner.strip()
        repo = repo.strip()
        if owner and repo:
            return f"https://{owner}.github.io/{repo}/products/{page_key}/"
    return f"./products/{page_key}/"


def _has_demo(delivery_model: str) -> bool:
    """Only a browser app can be tried on the page. The files of a plugin or source kit ARE the paid product."""
    return (delivery_model or "") in ("", "free_tool")


def _copy_demo_assets(
    artifact_dir: Path,
    demo_dir: Path,
    *,
    checkout_url: str = "",
    demo_limits: List[str] | None = None,
    inject_demo_gate: bool = True,
) -> List[str]:
    demo_dir.mkdir(parents=True, exist_ok=True)
    copied: List[str] = []
    if not artifact_dir.exists():
        return copied

    for item in sorted(artifact_dir.rglob("*")):  # the same files, in the same folders, that QA tested
        name = item.relative_to(artifact_dir).as_posix()
        if not item.is_file() or name.startswith("."):
            continue
        suffix = item.suffix.lower()
        (demo_dir / name).parent.mkdir(parents=True, exist_ok=True)
        if suffix in {".html", ".htm"}:
            if inject_demo_gate:
                raw_html = item.read_text(encoding="utf-8", errors="ignore")
                gated_html = _inject_demo_mode_shim(
                    raw_html,
                    checkout_url=checkout_url,
                    demo_limits=list(demo_limits or []),
                )
                (demo_dir / name).write_text(gated_html, encoding="utf-8")
            else:
                shutil.copy2(item, demo_dir / name)
            copied.append(name)
        elif suffix in PAGE_ASSET_SUFFIXES:
            shutil.copy2(item, demo_dir / name)
            copied.append(name)
        elif suffix == ".json":
            if item.name in _EXCLUDED_ARTIFACT_JSON or name.endswith("_dryrun.json"):
                continue
            shutil.copy2(item, demo_dir / name)
            copied.append(name)
    return copied


_LOADED_FILE_RE = re.compile(r"""(<(?!a\b)[a-z]+\b[^>]*?\b(?:src|href)\s*=\s*["'])([^"':?#]+)[^"']*""", re.IGNORECASE)


def single_file_page(artifact_dir: Path) -> str:
    """index.html with the files it loads packed inside, so a whole product opens from one attachment.
    shortcut: a file named only inside the CSS or JavaScript stays out; send a zip once a product needs one."""
    root = Path(artifact_dir).resolve()

    def pack(match: re.Match[str]) -> str:
        path = (root / match[2].strip()).resolve()
        if not path.is_relative_to(root) or not path.is_file():  # the name was written by a model
            return match[0]
        kind = {".js": "text/javascript", ".mjs": "text/javascript"}.get(
            path.suffix.lower()) or mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        return f"{match[1]}data:{kind};base64,{base64.b64encode(path.read_bytes()).decode()}"

    return _LOADED_FILE_RE.sub(pack, (root / "index.html").read_text(encoding="utf-8", errors="replace"))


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
    demo_limits: List[str] | None = None,
    hide_internal_nav: bool = False,
    preview_image: str = "",
    email_capture_endpoint: str = "",
    billing_interval: str = "",
    offer_label: str = "",
    offer_disclosure: str = "",
    delivery_model: str = "",
) -> str:
    esc_title = html.escape(title, quote=True)
    esc_seo_title = html.escape(seo_title or title, quote=True)
    esc_tagline = html.escape(tagline, quote=True)
    esc_keywords = html.escape(", ".join(keywords), quote=True)
    esc_checkout = html.escape(checkout_url or "#", quote=True)
    esc_venture_id = html.escape(venture_id, quote=True)
    price_str = f"${price_cents / 100:.2f}"
    # Batch 5: billing/offer honesty (micro-SaaS starter kit). Defaults keep
    # the legacy one-time offline-bundle copy for other venture types.
    _billing = (billing_interval or "").strip().lower()
    price_suffix = {"month": "/month", "year": "/year"}.get(_billing, "")
    price_pill = (f"{price_str}{price_suffix} &middot; Recurring" if price_suffix
                  else f"{price_str} &middot; One-Time")
    esc_offer_label = html.escape(offer_label.strip(), quote=True)
    esc_disclosure = html.escape(offer_disclosure.strip())
    buy_label = (f"Buy {esc_offer_label} ({price_str}{price_suffix})" if esc_offer_label
                 else f"Buy Full Kit ({price_str})")

    paragraphs = [p.strip() for p in sales_copy.splitlines() if p.strip()]
    sales_html = "\n          ".join(f"<p>{html.escape(p)}</p>" for p in paragraphs)
    if not sales_html:
        sales_html = f"<p>{esc_tagline}</p>"

    feature_items = "".join(
        f'          <li class="feature-item"><span class="check">&#10003;</span> {html.escape(feat)}</li>\n'
        for feat in features
        if feat.strip()
    )
    # Heading extracted first: inline ternary here previously bound to the
    # whole concatenation, deleting the feature list (offer_label set) or
    # the opening <section> (offer_label empty).
    features_heading = (f"What's Included in the {esc_offer_label}" if esc_offer_label
                        else "What's Included in Full Kit")
    features_block = ""
    if feature_items:
        features_block = (
            '      <section class="card features-card">\n'
            f"        <h2>{features_heading}</h2>\n"
            '        <ul class="feature-list">\n'
            f"{feature_items}"
            "        </ul>\n"
            "      </section>\n"
        )

    limits_clean = [html.escape(x.strip()) for x in (demo_limits or []) if x and x.strip()]
    limits_items = "".join(f"          <li>{item}</li>\n" for item in limits_clean) or (
        "          <li>Interactive browser preview with sample presets</li>\n"
        "          <li>Full CSV/JSON export &amp; complete offline bundle unlocked on purchase</li>\n"
    )

    nav_links = '<a href="../index.html">&larr; All Products</a>'
    if not hide_internal_nav:
        nav_links += '\n        <a href="../../index.html">Company Dashboard</a>'
    nav_badge = (
        f'<span class="id-pill">{esc_offer_label}</span>'
        if hide_internal_nav and esc_offer_label
        else '<span class="id-pill">Instant ZIP Download &middot; Offline Full Version</span>'
        if hide_internal_nav
        else f'<span class="id-pill">{esc_venture_id}</span>'
    )
    preview_btn_label = "Try Interactive Preview" if hide_internal_nav else "Open Full-Screen Demo"
    og_image_meta = (
        f'\n  <meta property="og:image" content="{html.escape(preview_image, quote=True)}" />'
        if preview_image
        else ""
    )
    esc_email_endpoint = html.escape(email_capture_endpoint.strip(), quote=True)
    email_capture_block = ""
    feedback_faq_note = ""
    if esc_email_endpoint:
        feedback_faq_note = (
            '\n        <p><strong>Feedback:</strong> Have a feature request or bug report? '
            '<a href="#updates-feedback" style="color: var(--accent);">Send a note below</a>.</p>'
        )
        email_capture_block = (
            '\n    <section id="updates-feedback" class="card" style="margin-top: 24px;">\n'
            "      <h2>Updates, Free Templates &amp; Feature Requests</h2>\n"
            '      <p style="color: var(--muted); margin-top: 0;">Leave your email for release notes, companion templates, or feature requests.</p>\n'
            f'      <form action="{esc_email_endpoint}" method="post" style="display:flex;flex-wrap:wrap;gap:10px;align-items:center;">\n'
            f'        <input type="hidden" name="venture_id" value="{esc_venture_id}" />\n'
            f'        <input type="hidden" name="product_title" value="{esc_title}" />\n'
            '        <input type="email" name="email" required placeholder="you@example.com" aria-label="Email address" '
            'style="flex:1 1 240px;padding:12px 14px;border-radius:10px;border:1px solid var(--border);background:var(--surface-2);color:var(--text);" />\n'
            '        <button type="submit" class="btn btn-primary">Send Updates</button>\n'
            "      </form>\n"
            "    </section>"
        )

    disclosure_block = (
        f'      <section class="card"><h2>What You Are Buying</h2><p>{esc_disclosure}</p></section>\n'
        if esc_disclosure else "")
    # Starter-kit wording gated on delivery_model, not label presence: a
    # hosted/ecosystem offer_label must not inherit source-bundle copy.
    # Empty delivery_model = legacy caller; infer from the label then.
    _delivery = (delivery_model or "").strip().lower()
    is_starter_kit = (_delivery == "source_code_starter_kit"
                      or (not _delivery and "starter kit" in offer_label.lower()))
    if esc_offer_label:
        full_kit_line = (f"<strong>{esc_offer_label} ({price_str}{price_suffix}):</strong> "
                         + ("complete source-code bundle with documentation and deployment instructions."
                            if is_starter_kit else
                            "the complete offer exactly as described on this page."))
        delivery_faq = (
            f"<p><strong>Delivery:</strong> {esc_disclosure}</p>"
            + (f"<p><strong>Billing:</strong> {price_str}{price_suffix}, recurring until cancelled.</p>"
               if price_suffix else "<p><strong>Billing:</strong> one-time payment.</p>"))
        about_heading = "About This Starter Kit" if is_starter_kit else "About This Product"
    else:
        full_kit_line = (f"<strong>Full Kit ({price_str}):</strong> Complete offline HTML/JS/CSS bundle, "
                         "all presets &amp; templates, unlimited CSV/JSON exports, and <code>guide.md</code> playbook.")
        delivery_faq = ("<p><strong>Instant delivery:</strong> Immediately after checkout you receive the "
                        "complete offline <code>bundle.zip</code> download.</p>\n        "
                        "<p><strong>Zero subscriptions:</strong> Pay once, run locally offline forever "
                        "with no account or recurring fees.</p>")
        about_heading = "About This Toolkit"
    demo_button = demo_section = ""
    if _has_demo(delivery_model):
        demo_link = ('<a class="btn btn-secondary" href="./demo/index.html" target="_blank" '
                     f'rel="noopener noreferrer">{preview_btn_label}</a>')
        demo_button = f"        {demo_link}\n"
        demo_section = f"""    <section class="demo-section">
      <div class="demo-header">
        <h2>Interactive Preview</h2>
        {demo_link}
      </div>
      <iframe class="demo-frame" src="./demo/index.html" title="{esc_title} Interactive Demo" loading="lazy"></iframe>
    </section>

"""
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
  <meta property="og:type" content="product" />{og_image_meta}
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
        {nav_links}
      </div>
      {nav_badge}
    </nav>

    <header class="hero">
      <div class="pill-row">
        <span class="price-pill">{price_pill}</span>
      </div>
      <h1>{esc_title}</h1>
      <p class="tagline">{esc_tagline}</p>
      <div class="cta-row">
        <a class="btn btn-primary" href="{esc_checkout}" target="_blank" rel="noopener noreferrer" data-goatcounter-click="checkout-{esc_venture_id}">{buy_label}</a>
{demo_button}      </div>
    </header>

{demo_section}    <div class="grid">
{disclosure_block}{features_block}      <section class="card">
        <h2>{"Free Preview vs. Full Kit" if demo_section else "What You Get"}</h2>
        <ul class="feature-list">
          <li class="feature-item"><span class="check">&#10003;</span> {full_kit_line}</li>
{limits_items}        </ul>
      </section>
      <section class="card sales-card">
        <h2>{about_heading}</h2>
        {sales_html}
      </section>
      <section class="card">
        <h2>Delivery &amp; FAQ</h2>
        {delivery_faq}{feedback_faq_note}
      </section>
    </div>{email_capture_block}
  </div>
</body>
</html>
"""


def _rebuild_products_catalog(products_dir: Path, *, hide_internal_nav: bool = False) -> Path:
    products: List[Dict[str, Any]] = []
    if products_dir.exists():
        for entry in sorted(products_dir.iterdir()):
            meta_file = entry / "meta.json"
            if entry.is_dir() and meta_file.is_file():
                try:
                    data = json.loads(meta_file.read_text(encoding="utf-8"))
                    if isinstance(data, dict):
                        data.setdefault("_dir_name", entry.name)
                        products.append(data)
                except (OSError, json.JSONDecodeError):
                    continue

    products.sort(key=lambda p: str(p.get("updated_at", "")), reverse=True)

    cards_html = []
    for prod in products:
        vid = html.escape(str(prod.get("venture_id", "")), quote=True)
        page_key = html.escape(str(prod.get("slug") or prod.get("_dir_name") or vid), quote=True)
        title = html.escape(str(prod.get("title", vid)), quote=True)
        tagline = html.escape(str(prod.get("tagline", "")), quote=True)
        price_cents = int(prod.get("price_cents", 0) or 0)
        free = prod.get("delivery_model") == "free_tool"
        price_str = "Free" if free else f"${price_cents / 100:.2f}"
        checkout = html.escape(str(prod.get("checkout_url", "#") or "#"), quote=True)
        raw_thumb = str(prod.get("preview_image") or "").strip().lstrip("./")
        thumb_html = (
            f'        <img class="card-thumb" src="./{page_key}/{html.escape(raw_thumb, quote=True)}" alt="{title} preview" loading="lazy" />\n'
            if raw_thumb
            else ""
        )
        _offer = html.escape(str(prod.get("offer_label") or ""), quote=True)
        _suffix = {"month": "/month", "year": "/year"}.get(
            str(prod.get("billing_interval") or "").lower(), "")
        badge_html = (f'<span class="vid">{_offer}</span>' if _offer
                      else '<span class="vid">Instant Download</span>' if hide_internal_nav
                      else f'<span class="vid">{vid}</span>')
        buy_link = "" if free else (
            f'\n          <a class="btn btn-secondary" href="{checkout}" target="_blank" rel="noopener noreferrer" '
            f'data-goatcounter-click="checkout-{vid}">Buy {_offer or "Full Kit"}</a>')
        cards_html.append(
            f"""      <article class="card">
{thumb_html}        <div class="card-top">
          <span class="price-pill">{price_str}{_suffix}</span>
          {badge_html}
        </div>
        <h2>{title}</h2>
        <p>{tagline}</p>
        <div class="actions">
          <a class="btn btn-primary" href="./{page_key}/index.html">View Product &amp; Preview</a>{buy_link}
        </div>
      </article>"""
        )

    grid_content = "\n".join(cards_html) if cards_html else '      <p class="empty">No products deployed yet.</p>'
    catalog_back_link = "" if hide_internal_nav else '<a class="back-link" href="../index.html">&larr; Company Dashboard</a>'
    catalog_html = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Benchcraft Tools — Offline Software &amp; Toolkits</title>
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
    .card-thumb {{
      width: 100%;
      aspect-ratio: 16 / 9;
      object-fit: cover;
      border-radius: 10px;
      border: 1px solid var(--border);
      background: var(--surface-2);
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
    {catalog_back_link}
    <h1>Benchcraft Tools</h1>
    <p class="subtitle">Offline-first utilities, browser extensions, and workflow toolkits with instant ZIP downloads.</p>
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
    slug: str = "",
    storefront_base_url: str = "",
    demo_limits: List[str] | None = None,
    hide_internal_nav: bool = False,
    preview_image: str = "",
    email_capture_endpoint: str = "",
    billing_interval: str = "",
    offer_label: str = "",
    offer_disclosure: str = "",
    delivery_model: str = "",
    checkout_price_cents: int | None = None,
) -> tuple[Path, str]:
    """Deploy a product's gated interactive preview + SEO landing page under docs/products/<slug_or_id>/.

    Batch 6: when the checkout's recorded price is known it must equal the
    displayed price; a mismatch refuses the deploy instead of publishing a
    landing page that charges a different price at checkout.
    """
    if checkout_price_cents is not None and int(checkout_price_cents) != int(price_cents):
        raise ValueError(
            f"Refusing landing deploy for {venture_id}: displayed price "
            f"{int(price_cents)}c != checkout price {int(checkout_price_cents)}c. "
            "Provision a checkout at the displayed price first.")
    docs_root = Path(docs_dir)
    artifact_root = Path(artifact_dir)
    page_key = (slug or venture_id).strip() or venture_id
    products_dir = docs_root / "products"
    product_dir = products_dir / page_key
    demo_dir = product_dir / "demo"

    has_demo = _has_demo(delivery_model)
    if has_demo:
        _copy_demo_assets(
            artifact_root,
            demo_dir,
            checkout_url=checkout_url,
            demo_limits=demo_limits,
            inject_demo_gate=True,
        )
    else:
        shutil.rmtree(demo_dir, ignore_errors=True)  # an earlier version published the product's source here
        product_dir.mkdir(parents=True, exist_ok=True)

    meta = {
        "venture_id": venture_id,
        "slug": page_key,
        "title": title,
        "tagline": tagline,
        "price_cents": price_cents,
        "checkout_price_cents": checkout_price_cents,
        "checkout_url": checkout_url,
        "demo_path": "./demo/index.html" if has_demo else "",
        "preview_image": preview_image,
        "billing_interval": billing_interval,
        "offer_label": offer_label,
        "offer_disclosure": offer_disclosure,
        "delivery_model": delivery_model,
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
        demo_limits=demo_limits,
        hide_internal_nav=hide_internal_nav,
        preview_image=preview_image,
        email_capture_endpoint=email_capture_endpoint,
        billing_interval=billing_interval,
        offer_label=offer_label,
        offer_disclosure=offer_disclosure,
        delivery_model=delivery_model,
    )
    landing_page_path = product_dir / "index.html"
    landing_page_path.write_text(landing_html, encoding="utf-8")

    _rebuild_products_catalog(products_dir, hide_internal_nav=hide_internal_nav)
    rebuild_seo_sitemap(docs_dir, github_repo_slug, storefront_base_url=storefront_base_url)
    demo_url = _compute_demo_url(github_repo_slug, page_key, storefront_base_url=storefront_base_url)
    return landing_page_path, demo_url


def deploy_free_tool_page(
    *,
    docs_dir: Path,
    venture_id: str,
    title: str,
    tagline: str,
    features: List[str],
    artifact_dir: Path,
    bundle_path: Path,
    slug: str,
    github_repo_slug: str = "",
    storefront_base_url: str = "",
    hide_internal_nav: bool = False,
) -> str:
    """Publish the complete tool under docs/products/<slug>/ with a plain page: use it online or download it. Nothing
    is for sale, so there is no checkout link, preview limit or price."""
    products_dir = Path(docs_dir) / "products"
    product_dir = products_dir / slug
    _copy_demo_assets(Path(artifact_dir), product_dir / "demo", inject_demo_gate=False)
    shutil.copy2(bundle_path, product_dir / "bundle.zip")
    (product_dir / "meta.json").write_text(json.dumps({
        "venture_id": venture_id, "slug": slug, "title": title, "tagline": tagline, "price_cents": 0,
        "offer_label": "Free tool", "delivery_model": "free_tool", "updated_at": _utc_iso(),
    }, indent=2) + "\n", encoding="utf-8")
    items = "\n".join(f"      <li>{html.escape(x.strip())}</li>" for x in features if x.strip())
    (product_dir / "index.html").write_text(f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>{html.escape(title)} (free tool)</title>
  <meta name="description" content="{html.escape(tagline, quote=True)}" />
  <style>
    body {{ margin: 0; background: #0b0f19; color: #f8fafc; font-family: system-ui, sans-serif; line-height: 1.6; }}
    main {{ max-width: 720px; margin: 0 auto; padding: 48px 20px 64px; }}
    a {{ color: #38bdf8; }}
  </style>
</head>
<body>
  <main>
    <h1>{html.escape(title)}</h1>
    <p>{html.escape(tagline)}</p>
    <p>Free to use. Nothing to buy and no account needed.</p>
    <p><a href="./demo/index.html">Open the tool</a> or <a href="./bundle.zip" download>download it</a>.</p>
    <ul>
{items}
    </ul>
  </main>
</body>
</html>
""", encoding="utf-8")
    _rebuild_products_catalog(products_dir, hide_internal_nav=hide_internal_nav)
    rebuild_seo_sitemap(docs_dir, github_repo_slug, storefront_base_url=storefront_base_url)
    return _compute_demo_url(github_repo_slug, slug, storefront_base_url=storefront_base_url)


_GOATCOUNTER_CODE_RE = re.compile(r"^[a-z0-9-]{2,50}$")


def goatcounter_script_tag(goatcounter_code: str) -> str:
    """GoatCounter tracking script tag, or '' when no valid code is configured.

    Config-gated by construction: callers pass the configured code (possibly
    empty) and only a syntactically valid code ever reaches a public page.
    """
    code = (goatcounter_code or "").strip().lower()
    if not _GOATCOUNTER_CODE_RE.match(code):
        return ""
    return (
        f'<script data-goatcounter="https://{code}.goatcounter.com/count" '
        'async src="//gc.zgo.at/count.js"></script>\n'
    )


def inject_analytics(docs_dir: Path, goatcounter_code: str) -> int:
    """Add the free GoatCounter tracking script to every docs/ page missing it; returns pages changed."""
    snippet = goatcounter_script_tag(goatcounter_code)
    if not snippet:
        return 0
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
    # trust_env=False: the bearer token must never route through an ambient
    # proxy from the environment.
    with httpx.Client(timeout=20.0, transport=transport, trust_env=False) as client:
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


def rebuild_seo_sitemap(
    docs_dir: Path,
    github_repo_slug: str,
    *,
    storefront_base_url: str = "",
) -> Optional[Path]:
    """Generate docs/sitemap.xml and docs/robots.txt for free Google/Bing indexing."""
    custom_base = (storefront_base_url or "").strip().rstrip("/")
    if custom_base:
        base_url = custom_base
    else:
        slug = github_repo_slug.strip().strip("/")
        if "/" not in slug:
            return None
        owner, repo = slug.split("/", 1)
        owner = owner.strip()
        repo = repo.strip()
        if not owner or not repo:
            return None
        base_url = f"https://{owner}.github.io/{repo}"
    urls: List[str] = [f"{base_url}/"]
    urls += [f"{base_url}/{sub}/" for sub in ("products", "experiments") if (docs_dir / sub / "index.html").is_file()]
    for sub, folder in (("products", docs_dir / "products"), ("experiments", docs_dir / "experiments"),
                        ("probes", docs_dir / "probes")):
        if folder.exists():
            for entry in sorted(folder.iterdir()):
                if entry.is_dir() and (entry / "index.html").is_file():
                    urls.append(f"{base_url}/{sub}/{entry.name}/")
                    if sub == "products" and (entry / "guides").is_dir():
                        for guide_file in sorted((entry / "guides").glob("*.html")):
                            urls.append(f"{base_url}/products/{entry.name}/guides/{guide_file.name}")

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
        if item.relative_to(artifact_dir).as_posix().startswith("."):
            continue
        if suffix in PAGE_ASSET_SUFFIXES or suffix in {".html", ".htm", ".md"}:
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
            f'target="_blank" rel="noopener noreferrer">Support this project</a>'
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
    .card-thumb {{
      width: 100%;
      aspect-ratio: 16 / 9;
      object-fit: cover;
      border-radius: 10px;
      border: 1px solid var(--border);
      background: var(--surface-2);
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
    """Multi-platform promotional publisher (Dev.to, Hashnode, Bluesky, and Colab Shorts specs)."""

    DEVTO_API_URL = "https://dev.to/api/articles"
    HASHNODE_API_URL = "https://gql.hashnode.com/"
    BLUESKY_BASE_URL = "https://bsky.social"

    def __init__(
        self,
        *,
        dry_run: bool = True,
        devto_api_key: str = "",
        hashnode_api_token: str = "",
        hashnode_publication_id: str = "",
        bluesky_handle: str = "",
        bluesky_app_password: str = "",
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.dry_run = dry_run
        self.devto_api_key = devto_api_key
        self.hashnode_api_token = hashnode_api_token
        self.hashnode_publication_id = hashnode_publication_id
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

    def publish_hashnode(
        self,
        *,
        title: str,
        body_markdown: str,
        tags: List[str],
        canonical_url: str,
        artifact_dir: Path,
    ) -> dict:
        """Publish an article to Hashnode via GraphQL or write hashnode_dryrun.json when dry_run=True."""
        artifact_root = Path(artifact_dir)
        artifact_root.mkdir(parents=True, exist_ok=True)
        clean_tags = [{"slug": t, "name": t} for t in self._sanitize_devto_tags(tags)]
        input_payload: Dict[str, Any] = {
            "title": title,
            "contentMarkdown": body_markdown,
            "publicationId": self.hashnode_publication_id,
            "tags": clean_tags,
        }
        if canonical_url:
            input_payload["originalArticleURL"] = canonical_url

        if self.dry_run:
            audit_path = artifact_root / "hashnode_dryrun.json"
            audit_path.write_text(json.dumps({"input": input_payload}, indent=2) + "\n", encoding="utf-8")
            slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-") or "post"
            return {
                "platform": "hashnode",
                "status": "dry_run",
                "dry_run": True,
                "url": f"https://hashnode.com/dry-run/{slug}",
                "audit_path": str(audit_path),
            }

        if not self.hashnode_api_token or not self.hashnode_publication_id:
            raise ValueError("HASHNODE_API_TOKEN and HASHNODE_PUBLICATION_ID are required when dry_run=False.")

        mutation = (
            "mutation PublishPost($input: PublishPostInput!) { "
            "publishPost(input: $input) { post { id url slug } } }"
        )
        with self._client() as client:
            resp = client.post(
                self.HASHNODE_API_URL,
                headers={
                    "Authorization": self.hashnode_api_token,
                    "Content-Type": "application/json",
                },
                json={"query": mutation, "variables": {"input": input_payload}},
            )
            resp.raise_for_status()
            data = resp.json()

        post = ((data.get("data") or {}).get("publishPost") or {}).get("post") or {}
        return {
            "platform": "hashnode",
            "status": "published",
            "dry_run": False,
            "id": post.get("id"),
            "url": str(post.get("url", "")),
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

        segments: List[Dict[str, Any]] = [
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
        body_markdown: str = "",
    ) -> dict:
        """Run Dev.to, optional Hashnode, Bluesky, and promo Shorts spec generation."""
        artifact_root = Path(artifact_dir)
        artifact_root.mkdir(parents=True, exist_ok=True)
        errors: Dict[str, str] = {}

        resolved_markdown = (body_markdown or "").strip() or (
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
                body_markdown=resolved_markdown,
                tags=keywords,
                canonical_url=demo_url if demo_url.startswith("http") else "",
                artifact_dir=artifact_root,
            )
        except Exception as exc:
            errors["devto"] = str(exc)
            devto_res = {"platform": "devto", "status": "error", "error": str(exc)}

        hashnode_res: dict | None = None
        if self.dry_run or (self.hashnode_api_token and self.hashnode_publication_id):
            try:
                hashnode_res = self.publish_hashnode(
                    title=title,
                    body_markdown=resolved_markdown,
                    tags=keywords,
                    canonical_url=demo_url if demo_url.startswith("http") else "",
                    artifact_dir=artifact_root,
                )
            except Exception as exc:
                errors["hashnode"] = str(exc)
                hashnode_res = {"platform": "hashnode", "status": "error", "error": str(exc)}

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
            "hashnode": hashnode_res,
            "bluesky": bluesky_res,
            "promo_short": short_res,
            "errors": errors,
            "updated_at": _utc_iso(),
        }
        promo_posts_path = artifact_root / "promo_posts.json"
        promo_posts_path.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
        return summary
