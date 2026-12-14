"""High-intent SEO guide generator and technical tutorial formatter."""

from __future__ import annotations

import html
import json
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

from avc.agents import GrowthKit, ProductSpec


def build_technical_tutorial_markdown(
    *,
    title: str,
    thesis: str,
    landing_url: str,
    demo_url: str,
    checkout_url: str,
    spec: ProductSpec | None = None,
    growth_kit: GrowthKit | None = None,
) -> str:
    """Build a structured technical tutorial in Markdown for Dev.to / Hashnode."""
    keywords = ", ".join(growth_kit.keywords[:5]) if growth_kit and growth_kit.keywords else "workflow, automation"
    capabilities = list(spec.promised_capabilities[:6]) if spec and spec.promised_capabilities else [thesis]
    limits = list(spec.demo_limits[:4]) if spec and spec.demo_limits else ["Interactive sample dataset in browser"]
    target_user = spec.target_audience if spec and spec.target_audience else "builders and operators"

    cap_lines = "\n".join(f"- **{cap}**" for cap in capabilities)
    limit_lines = "\n".join(f"- {lim}" for lim in limits)
    demo_link = demo_url or landing_url
    buy_link = checkout_url or landing_url

    return (
        f"# {title}: Practical Guide for {target_user.title()}\n\n"
        f"{thesis}\n\n"
        f"**Keywords:** {keywords}\n\n"
        f"## Why This Matters\n\n"
        f"Most teams waste hours stitching together brittle spreadsheets or paying recurring SaaS fees for a focused job. "
        f"{title} packages the core workflow into a zero-lock-in toolkit you can test immediately in your browser.\n\n"
        f"## Core Capabilities\n\n"
        f"{cap_lines}\n\n"
        f"## Quick Start (Free Browser Demo)\n\n"
        f"1. Open the interactive demo: [{demo_link}]({demo_link})\n"
        f"2. Test the workflow with your own inputs or the built-in sample data.\n"
        f"3. Export your results or inspect the structured output.\n\n"
        f"### Free Demo vs. Full Offline Kit\n\n"
        f"The free browser demo includes:\n{limit_lines}\n\n"
        f"Need unlimited exports, full source/templates, and offline usage? "
        f"Get the complete kit here: [{buy_link}]({buy_link}) or view full details on [{landing_url}]({landing_url}).\n"
    )


def _render_guide_html(
    *,
    page_title: str,
    meta_description: str,
    canonical_url: str,
    heading: str,
    intro: str,
    sections: list[tuple[str, list[str]]],
    landing_url: str,
    demo_url: str,
    checkout_url: str,
    goatcounter_code: str = "",
) -> str:
    esc = html.escape
    section_blocks = []
    for sec_title, items in sections:
        li_html = "\n".join(f"        <li>{esc(item)}</li>" for item in items)
        section_blocks.append(
            f"      <section class=\"card\">\n"
            f"        <h2>{esc(sec_title)}</h2>\n"
            f"        <ul>\n{li_html}\n        </ul>\n"
            f"      </section>"
        )
    sections_html = "\n".join(section_blocks)
    analytics_html = (
        f'  <script data-goatcounter="https://{esc(goatcounter_code)}.goatcounter.com/count" async src="//gc.zgo.at/count.js"></script>\n'
        if goatcounter_code
        else ""
    )
    buy_cta = (
        f'<a class="btn btn-primary" href="{esc(checkout_url)}">Get Full Kit</a>'
        if checkout_url
        else ""
    )
    return (
        "<!doctype html>\n"
        "<html lang=\"en\">\n"
        "<head>\n"
        "  <meta charset=\"utf-8\">\n"
        "  <meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">\n"
        f"  <title>{esc(page_title)}</title>\n"
        f"  <meta name=\"description\" content=\"{esc(meta_description)}\">\n"
        f"  <link rel=\"canonical\" href=\"{esc(canonical_url)}\">\n"
        "  <style>\n"
        "    body{margin:0;font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;background:#0b1020;color:#e8eefc;line-height:1.6}\n"
        "    .wrap{max-width:860px;margin:0 auto;padding:2.5rem 1.25rem}\n"
        "    .eyebrow{font-size:.8rem;text-transform:uppercase;letter-spacing:.08em;color:#7dd3fc}\n"
        "    h1{font-size:2rem;line-height:1.2;margin:.4rem 0 1rem}\n"
        "    .lead{font-size:1.1rem;color:#cbd5e1;margin-bottom:1.75rem}\n"
        "    .card{background:#121933;border:1px solid #243056;border-radius:12px;padding:1.25rem 1.5rem;margin-bottom:1.25rem}\n"
        "    h2{font-size:1.2rem;margin:0 0 .75rem;color:#f8fafc}\n"
        "    ul{margin:0;padding-left:1.25rem;color:#cbd5e1}\n"
        "    li{margin-bottom:.45rem}\n"
        "    .actions{display:flex;flex-wrap:wrap;gap:.75rem;margin-top:1.75rem}\n"
        "    .btn{display:inline-block;padding:.75rem 1.2rem;border-radius:8px;text-decoration:none;font-weight:600}\n"
        "    .btn-primary{background:#38bdf8;color:#082f49}\n"
        "    .btn-secondary{background:#1e293b;color:#e2e8f0;border:1px solid #334155}\n"
        "  </style>\n"
        f"{analytics_html}"
        "</head>\n"
        "<body>\n"
        "  <main class=\"wrap\">\n"
        "    <div class=\"eyebrow\">Product Guide</div>\n"
        f"    <h1>{esc(heading)}</h1>\n"
        f"    <p class=\"lead\">{esc(intro)}</p>\n"
        f"{sections_html}\n"
        "    <div class=\"actions\">\n"
        f"      <a class=\"btn btn-secondary\" href=\"{esc(demo_url or landing_url)}\">Try Free Browser Demo</a>\n"
        f"      {buy_cta}\n"
        f"      <a class=\"btn btn-secondary\" href=\"{esc(landing_url)}\">Back to Product Overview</a>\n"
        "    </div>\n"
        "  </main>\n"
        "</body>\n"
        "</html>\n"
    )


def deploy_seo_guides(
    *,
    docs_dir: Path,
    slug: str,
    title: str,
    thesis: str,
    landing_url: str,
    demo_url: str,
    checkout_url: str,
    spec: ProductSpec | None = None,
    growth_kit: GrowthKit | None = None,
    goatcounter_code: str = "",
) -> list[Path]:
    """Write 2 high-intent SEO guide HTML pages under ``docs/products/<slug>/guides/``."""
    guides_dir = docs_dir / "products" / slug / "guides"
    guides_dir.mkdir(parents=True, exist_ok=True)
    capabilities = list(spec.promised_capabilities[:5]) if spec and spec.promised_capabilities else [thesis]
    limits = list(spec.demo_limits[:4]) if spec and spec.demo_limits else ["Free browser demo with sample data"]
    target_user = spec.target_audience if spec and spec.target_audience else "teams and solo builders"
    keywords = ", ".join(growth_kit.keywords[:4]) if growth_kit and growth_kit.keywords else title
    base = landing_url.rstrip("/")

    pages = [
        (
            "how-to-guide.html",
            f"How to Use {title} | Step-by-Step Workflow Guide",
            f"Practical workflow guide for {title}. Designed for {target_user}: {thesis[:110]}",
            f"{base}/guides/how-to-guide.html",
            f"How to Use {title} Effectively",
            thesis,
            [
                ("Who This Is Built For", [f"Primary audience: {target_user}", f"Key focus areas: {keywords}"]),
                ("Core Workflow Capabilities", capabilities),
                ("Quick Start Steps", [
                    "Launch the interactive browser demo with zero signup.",
                    "Enter your own values or load the sample template.",
                    "Review generated outputs and upgrade to the full kit for unlimited offline exports.",
                ]),
            ],
        ),
        (
            "free-vs-full-kit.html",
            f"{title}: Free Browser Demo vs. Full Offline Kit",
            f"Compare what is included in the free {title} browser demo versus the full downloadable kit.",
            f"{base}/guides/free-vs-full-kit.html",
            f"{title}: Free Demo vs. Full Kit Comparison",
            f"See exactly what you can test free in the browser and what unlocks with the complete {title} bundle.",
            [
                ("Included in Free Browser Demo", limits),
                ("Unlocked in the Full Offline Kit", [
                    "Unlimited local runs with zero demo caps or banners",
                    "Complete source files, templates, and documentation bundle (.zip)",
                    "Commercial-ready outputs you can customize for your own workflow",
                ]),
            ],
        ),
    ]

    written: list[Path] = []
    for filename, page_title, meta_desc, canonical, heading, intro, sections in pages:
        path = guides_dir / filename
        path.write_text(
            _render_guide_html(
                page_title=page_title,
                meta_description=meta_desc,
                canonical_url=canonical,
                heading=heading,
                intro=intro,
                sections=sections,
                landing_url=landing_url,
                demo_url=demo_url,
                checkout_url=checkout_url,
                goatcounter_code=goatcounter_code,
            ),
            encoding="utf-8",
        )
        written.append(path)
    return written


def ping_indexnow(
    *,
    urls: list[str],
    artifact_dir: Path,
    dry_run: bool = True,
    key: str = "avcindexnowkey",
    transport: httpx.BaseTransport | None = None,
) -> dict[str, Any]:
    """Notify IndexNow (Bing/DuckDuckGo/Yandex) of new or updated HTTPS product & guide URLs."""
    clean_urls = [u.strip() for u in urls if isinstance(u, str) and u.strip().startswith("https://")]
    if not clean_urls:
        return {"status": "skipped", "reason": "no_https_urls"}

    host = urlparse(clean_urls[0]).netloc
    payload = {
        "host": host,
        "key": key,
        "urlList": clean_urls,
    }
    artifact_root = Path(artifact_dir)
    artifact_root.mkdir(parents=True, exist_ok=True)

    if dry_run:
        audit_path = artifact_root / "indexnow_dryrun.json"
        audit_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        return {
            "status": "dry_run",
            "host": host,
            "url_count": len(clean_urls),
            "audit_path": str(audit_path),
        }

    try:
        with httpx.Client(timeout=15.0, transport=transport) as client:
            resp = client.post("https://api.indexnow.org/indexnow", json=payload)
            return {
                "status": "submitted" if resp.status_code in (200, 202) else "error",
                "http_status": resp.status_code,
                "host": host,
                "url_count": len(clean_urls),
            }
    except Exception as exc:
        return {"status": "error", "error": str(exc), "host": host, "url_count": len(clean_urls)}
