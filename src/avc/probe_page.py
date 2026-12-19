"""Probe landing-page stage: a validation waitlist page for "probing" opportunities.

The probe gate (orchestration/demand_gate.probe_evaluation) only marks an opportunity
"probing"; this module is the machinery behind that label. For each probing opportunity
without a page yet, a sprint generates one static page under docs/probes/<slug>/ whose
copy is grounded only in the opportunity's own evidence: its title and the verbatim
pain quotes already stored on the record, each attributed to its author with a link to
the source. No invented claims, testimonials, features or pricing: the page says
plainly that nothing is built or for sale yet and asks interested people to join a
waitlist. Email capture reuses the existing AVC_EMAIL_CAPTURE_ENDPOINT form mechanism
(the same endpoint product landing pages use, e.g. a Formspree form); without a valid
https endpoint no page is generated, because a waitlist page that cannot collect
emails would also block regeneration once the endpoint is configured (pages are
idempotent: an existing page is never overwritten).

Signup counts are manual by default: the owner records the count in
evidence["probe_page"]["waitlist_signups"] in state/opportunities.json (unqualified by
definition). A manual count therefore only sets ``manual_waitlist_target_reached``;
``waitlist_target_reached`` is reserved for the QUALIFIED target (qualified signup
events), so the two can never contradict the lifecycle. The capture form asks a
required qualification question (``has_this_problem``) plus an optional purchase-
commitment checkbox (``commitment``) — the exact field names probe_readback parses
back into qualified/commitment events, which is what makes the qualified target
reachable at all. The GoatCounter script is rendered only when a code is
configured. The optional, owner-enabled read-back adapter (avc.probe_readback,
AVC_PROBE_READBACK_ENABLED, default off) can instead convert provider aggregates into
probe events. Reaching the target never launches anything by itself; only the full
build gate can launch a venture.
"""

from __future__ import annotations

import html
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import urlsplit

from avc.funnel import goatcounter_script_tag, rebuild_seo_sitemap, slugify_title
from avc.models import OpportunityRecord
from avc.probe_lifecycle import (
    FORM_FIELD_COMMITMENT,
    FORM_FIELD_COMMITMENT_DETAIL,
    FORM_FIELD_EMAIL,
    FORM_FIELD_OPPORTUNITY_ID,
    FORM_FIELD_QUALIFICATION,
    FORM_FIELD_QUALIFICATION_FREQUENCY,
    probe_metrics,
)

MAX_QUOTES_ON_PAGE = 5
PROBE_PAGE_REQUEST = "probe_page_publish"  # human-request dedupe prefix; only the live page stage creates these


def _utc_iso(now: Optional[datetime] = None) -> str:
    return (now or datetime.now(timezone.utc)).isoformat()


def valid_capture_endpoint(endpoint: str) -> str:
    """The endpoint if it is a plain https URL usable as a form action, else ''.

    Owner-configured, but a javascript:/data: or credentialed URL must never end up
    as a form action on a public page.
    """
    value = (endpoint or "").strip()
    if not value or any(ch.isspace() for ch in value):
        return ""
    parts = urlsplit(value)
    if parts.scheme != "https" or not parts.netloc or parts.username or parts.password:
        return ""
    return value


def probe_slug(opp: OpportunityRecord) -> str:
    """Stable, collision-safe page slug: title slug plus the opportunity id suffix."""
    base = slugify_title(opp.title, fallback="probe")
    suffix = "".join(ch for ch in opp.opportunity_id.lower() if ch.isalnum())[-8:]
    return f"{base}-{suffix}" if suffix else base


def probe_page_url(slug: str, *, github_repo_slug: str = "", storefront_base_url: str = "") -> str:
    base = (storefront_base_url or "").strip().rstrip("/")
    if base:
        return f"{base}/probes/{slug}/"
    repo_slug = (github_repo_slug or "").strip().strip("/")
    if "/" in repo_slug:
        owner, repo = repo_slug.split("/", 1)
        if owner.strip() and repo.strip():
            return f"https://{owner.strip()}.github.io/{repo.strip()}/probes/{slug}/"
    return f"./probes/{slug}/"


def evidence_quotes(opp: OpportunityRecord, *, allow_synthetic: bool = False) -> List[Dict[str, str]]:
    """Verbatim pain quotes stored on the opportunity (verified + banked), deduped.

    Only quotes the gate already stored are used, so page copy cannot invent demand, and only from people whose
    problem the product-fit check says this product solves: on 2026-12-17 a GitHub Actions page quoted Obsidian
    users, and a list-editing page quoted a stranger's health disclosure from an unrelated thread.
    Synthetic (mock) quotes are excluded unless the caller is a mock run.
    """
    evidence = opp.evidence if isinstance(opp.evidence, dict) else {}
    fit = evidence.get("product_fit")
    verdicts = fit.get("verdicts") if isinstance(fit, dict) else None
    on_topic = {str(v.get("source_id") or "").strip().strip("[]") for v in (verdicts if isinstance(verdicts, list) else [])
                if isinstance(v, dict) and v.get("verdict") == "directly_solves"} - {""}
    pools: List[Any] = [evidence.get("banked_pain_quotes")]
    verified = evidence.get("verified")
    pools.append(verified.get("pain_quotes") if isinstance(verified, dict) else None)
    quotes: List[Dict[str, str]] = []
    seen: set[str] = set()
    for pool in pools:
        if not isinstance(pool, list):
            continue
        for item in pool:
            if not isinstance(item, dict):
                continue
            text = str(item.get("quote") or "").strip()
            if not text or text in seen:
                continue
            if item.get("synthetic") is True and not allow_synthetic:
                continue
            if str(item.get("source_id") or "") not in on_topic:
                continue
            seen.add(text)
            url = str(item.get("url") or "").strip()
            quotes.append({
                "quote": text,
                "author": str(item.get("author") or "").strip(),
                "url": url if urlsplit(url).scheme == "https" else "",
            })
            if len(quotes) >= MAX_QUOTES_ON_PAGE:
                return quotes
    return quotes


def render_probe_page_html(
    opp: OpportunityRecord,
    *,
    email_capture_endpoint: str,
    waitlist_target: int,
    allow_synthetic: bool = False,
    goatcounter_code: str = "",
    slug: str = "",
) -> str:
    """Static validation page: problem quotes + waitlist form, nothing for sale.

    The form carries the qualification question + commitment checkbox whose
    field names probe_readback understands (see probe_lifecycle.PROBE_FORM_FIELDS);
    without them every signup would read back unqualified and the qualified
    target would be unreachable. The GoatCounter script (and its qualified/CTA
    click events, which read-back looks up as ``probe-qualified-<slug>`` /
    ``probe-cta-<slug>``) is emitted only when ``goatcounter_code`` is a valid
    configured code.
    """
    esc = lambda value: html.escape(str(value), quote=True)  # noqa: E731
    title = esc(opp.title)
    quotes = evidence_quotes(opp, allow_synthetic=allow_synthetic)
    quote_blocks = []
    for quote in quotes:
        attribution = esc(quote["author"]) if quote["author"] else "a person who hit this problem"
        if quote["url"]:
            attribution = (
                f'<a href="{esc(quote["url"])}" rel="noopener noreferrer" '
                f'style="color: var(--accent);">{attribution}</a>'
            )
        quote_blocks.append(
            '      <blockquote style="margin: 0 0 16px; padding: 16px 20px; '
            'border-left: 3px solid var(--accent); background: var(--surface); '
            'border-radius: 0 12px 12px 0;">\n'
            f'        <p style="margin: 0 0 8px; line-height: 1.6;">&ldquo;{esc(quote["quote"])}&rdquo;</p>\n'
            f'        <footer style="color: var(--muted); font-size: 0.9rem;">&mdash; {attribution}</footer>\n'
            "      </blockquote>"
        )
    quotes_html = "\n".join(quote_blocks) or (
        '      <p style="color: var(--muted);">People have described this problem in public '
        "threads; we are checking how many others have it too.</p>"
    )
    endpoint = valid_capture_endpoint(email_capture_endpoint)
    analytics_script = goatcounter_script_tag(goatcounter_code)
    slug = slug or probe_slug(opp)
    qualified_event = f' data-goatcounter-click="probe-qualified-{esc(slug)}"' \
        if analytics_script else ""
    cta_event = f' data-goatcounter-click="probe-cta-{esc(slug)}"' if analytics_script else ""
    input_style = ('padding:12px 14px;border-radius:10px;border:1px solid var(--border);'
                   'background:var(--surface);color:var(--text);')
    form_html = ""
    if endpoint:
        form_html = (
            f'      <form action="{esc(endpoint)}" method="post" '
            'style="display:flex;flex-direction:column;gap:14px;">\n'
            f'        <input type="hidden" name="{FORM_FIELD_OPPORTUNITY_ID}" '
            f'value="{esc(opp.opportunity_id)}" />\n'
            f'        <input type="hidden" name="probe_title" value="{title}" />\n'
            '        <fieldset style="border:1px solid var(--border);border-radius:10px;'
            'padding:12px 14px;margin:0;">\n'
            '          <legend style="padding:0 6px;">Do you currently have this problem?'
            "</legend>\n"
            f'          <label style="display:block;margin:6px 0;"><input type="radio" '
            f'name="{FORM_FIELD_QUALIFICATION}" value="yes" required{qualified_event} /> '
            "Yes, this affects me now</label>\n"
            f'          <label style="display:block;margin:6px 0;"><input type="radio" '
            f'name="{FORM_FIELD_QUALIFICATION}" value="no" required /> '
            "No, just curious</label>\n"
            f'          <label style="display:block;margin:10px 0 2px;">How often does it '
            f'hit you? <select name="{FORM_FIELD_QUALIFICATION_FREQUENCY}" '
            f'style="{input_style}">'
            '<option value="">Prefer not to say</option>'
            '<option value="daily">Daily</option>'
            '<option value="weekly">Weekly</option>'
            '<option value="monthly">Monthly</option>'
            '<option value="rarely">Rarely</option></select></label>\n'
            "        </fieldset>\n"
            f'        <label style="display:block;"><input type="checkbox" '
            f'name="{FORM_FIELD_COMMITMENT}" value="true" /> '
            "I would pay for a fix for this &mdash; contact me about a paid pilot "
            "or pre-order (no charge today)</label>\n"
            f'        <input type="text" name="{FORM_FIELD_COMMITMENT_DETAIL}" '
            'placeholder="Optional: what would a fix need to do for you?" '
            f'aria-label="What would a fix need to do for you" style="{input_style}" />\n'
            '        <div style="display:flex;flex-wrap:wrap;gap:10px;align-items:center;">\n'
            f'          <input type="email" name="{FORM_FIELD_EMAIL}" required '
            'placeholder="you@example.com" aria-label="Email address" '
            f'style="flex:1 1 240px;{input_style}" />\n'
            f'          <button type="submit"{cta_event} style="background:var(--accent);'
            'color:#0b0f19;padding:12px 18px;border:0;border-radius:10px;font-weight:700;'
            'cursor:pointer;">Join the waitlist</button>\n'
            "        </div>\n"
            "      </form>\n"
            '      <p style="color: var(--muted); font-size: 0.9rem;">One email if this gets '
            "built. No spam, no charge, nothing to buy today.</p>"
        )
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>{title} — waitlist</title>
  <meta name="description" content="We are checking whether enough people have this problem to build a fix. Join the waitlist." />
  <meta property="og:title" content="{title} — waitlist" />
  <meta property="og:type" content="website" />
{analytics_script}  <style>
    :root {{ --bg: #0b0f19; --surface: #111827; --border: #334155; --text: #f8fafc; --muted: #cbd5e1; --accent: #38bdf8; }}
    body {{ margin: 0; background: var(--bg); color: var(--text); font-family: system-ui, sans-serif; }}
    main {{ max-width: 720px; margin: 0 auto; padding: 48px 20px 64px; }}
    h1 {{ font-size: 2rem; line-height: 1.2; margin: 0 0 16px; }}
    h2 {{ font-size: 1.25rem; margin: 36px 0 16px; }}
    p {{ line-height: 1.6; }}
  </style>
</head>
<body>
  <main>
    <h1>{title}</h1>
    <p>We keep seeing people run into this problem, so we are checking whether enough
    people have it to justify building a fix. Nothing is built yet and nothing is for
    sale: this page is the demand test. If at least {int(waitlist_target)} people who
    currently have this problem join the waitlist, we will take that as a signal to
    build it.</p>
    <h2>What people have said</h2>
{quotes_html}
    <h2>Have this problem too?</h2>
{form_html}
  </main>
</body>
</html>
"""


def _existing_record(opp: OpportunityRecord) -> Dict[str, Any]:
    evidence = opp.evidence if isinstance(opp.evidence, dict) else {}
    record = evidence.get("probe_page")
    return dict(record) if isinstance(record, dict) else {}


def ensure_probe_pages(
    opportunities: List[OpportunityRecord],
    *,
    enabled: bool,
    docs_dir: Path,
    email_capture_endpoint: str = "",
    waitlist_target: int = 5,
    github_repo_slug: str = "",
    storefront_base_url: str = "",
    allow_synthetic: bool = False,
    goatcounter_code: str = "",
    now: Optional[datetime] = None,
    may_publish: Optional[Callable[[OpportunityRecord], bool]] = None,
) -> List[Tuple[OpportunityRecord, str]]:
    """Generate missing probe pages; returns (opportunity, note) for each change.

    may_publish is asked before a new page is written (live sprints: the owner's OK). False writes nothing.

    Mutates opp.evidence["probe_page"] for changed opportunities; the caller persists
    them. Idempotent: an opportunity whose page file already exists is left untouched
    (its record, including a manually entered signup count, is preserved), apart from
    target flagging and injecting the GoatCounter script when a code is configured
    after the page was generated. A manual (unqualified) count only sets
    ``manual_waitlist_target_reached``; ``waitlist_target_reached`` means the
    qualified-signup target, matching the lifecycle.
    """
    if not enabled:
        return []
    endpoint = valid_capture_endpoint(email_capture_endpoint)
    docs_root = Path(docs_dir)
    changes: List[Tuple[OpportunityRecord, str]] = []
    for opp in opportunities:
        if opp.status != "probing":
            continue
        record = _existing_record(opp)
        slug = str(record.get("slug") or probe_slug(opp))
        page_path = docs_root / "probes" / slug / "index.html"
        if page_path.is_file():
            signups = record.get("waitlist_signups")
            target = int(record.get("waitlist_target") or waitlist_target)
            manual_reached = (isinstance(signups, int) and not isinstance(signups, bool)
                              and signups >= target)
            qualified_reached = probe_metrics(opp.evidence or {})["qualified_signups"] >= target
            updated = dict(record)
            notes: List[str] = []
            if manual_reached and not updated.get("manual_waitlist_target_reached"):
                updated["manual_waitlist_target_reached"] = True
                updated["manual_waitlist_target_reached_at"] = _utc_iso(now)
                notes.append(
                    f"probe manual waitlist count reached numeric target for {opp.title!r} "
                    f"({signups}/{target}, counted manually = unqualified; qualified "
                    "target not established)")
            if qualified_reached and not updated.get("waitlist_target_reached"):
                updated["waitlist_target_reached"] = True
                updated["waitlist_target_reached_at"] = _utc_iso(now)
                notes.append(f"probe qualified waitlist target reached for {opp.title!r}")
            elif not qualified_reached and updated.get("waitlist_target_reached"):
                # Legacy contradiction: the flag was set from a manual count.
                updated["waitlist_target_reached"] = False
                updated.pop("waitlist_target_reached_at", None)
                if not notes:
                    notes.append(
                        f"probe waitlist_target_reached cleared for {opp.title!r}: "
                        "manual count is unqualified, qualified target not met")
            # Retrofit analytics when the code was configured after generation
            # (form fields cannot be retrofitted safely; new pages carry them).
            script = goatcounter_script_tag(goatcounter_code)
            if script:
                text = page_path.read_text(encoding="utf-8", errors="ignore")
                if "data-goatcounter=" not in text and "</head>" in text:
                    page_path.write_text(text.replace("</head>", script + "</head>", 1),
                                         encoding="utf-8")
                    updated["goatcounter_enabled"] = True
                    notes.append(f"probe page analytics injected for {opp.title!r}")
            if updated != record:
                opp.evidence = {**(opp.evidence or {}), "probe_page": updated}
                changes.append((opp, "; ".join(notes)))
            continue
        if not endpoint:
            # No capture, no page: a formless page could never collect the waitlist,
            # and idempotence would keep it formless after the endpoint is set.
            if record.get("status") != "waiting_for_capture_endpoint":
                record = {**record, "status": "waiting_for_capture_endpoint",
                          "waitlist_target": int(waitlist_target),
                          "waitlist_signups": record.get("waitlist_signups"),
                          "signups_source": "manual"}
                opp.evidence = {**(opp.evidence or {}), "probe_page": record}
                changes.append((opp, f"probe page for {opp.title!r} waiting for "
                                     "AVC_EMAIL_CAPTURE_ENDPOINT (no waitlist capture configured)"))
            continue
        if may_publish is not None and not may_publish(opp):
            if record.get("status") != "waiting_for_owner":
                opp.evidence = {**(opp.evidence or {}), "probe_page": {**record, "status": "waiting_for_owner"}}
                changes.append((opp, f"probe page for {opp.title!r} waits for the owner's OK"))
            continue
        page_path.parent.mkdir(parents=True, exist_ok=True)
        page_path.write_text(
            render_probe_page_html(opp, email_capture_endpoint=endpoint,
                                   waitlist_target=waitlist_target,
                                   allow_synthetic=allow_synthetic,
                                   goatcounter_code=goatcounter_code, slug=slug),
            encoding="utf-8",
        )
        url = probe_page_url(slug, github_repo_slug=github_repo_slug,
                             storefront_base_url=storefront_base_url)
        record = {
            "status": "live",
            "slug": slug,
            "path": f"docs/probes/{slug}/index.html",
            "url": url,
            "created_at": record.get("created_at") or _utc_iso(now),
            "waitlist_target": int(waitlist_target),
            # Manual count (owner-entered) and any read-back visit aggregate are
            # preserved, never overwritten by page (re)generation.
            "waitlist_signups": record.get("waitlist_signups"),
            "signups_source": "manual",
            "visits": record.get("visits"),
            "visits_source": record.get("visits_source"),
            # qualified-target flag only; manual count has its own flag
            "waitlist_target_reached": bool(record.get("waitlist_target_reached"))
            and probe_metrics(opp.evidence or {})["qualified_signups"] >= int(waitlist_target),
            "manual_waitlist_target_reached": bool(
                record.get("manual_waitlist_target_reached"))
            or (isinstance(record.get("waitlist_signups"), int)
                and not isinstance(record.get("waitlist_signups"), bool)
                and record["waitlist_signups"] >= int(waitlist_target)),
            "goatcounter_enabled": bool(goatcounter_script_tag(goatcounter_code)),
            "capture": "AVC_EMAIL_CAPTURE_ENDPOINT",
        }
        (page_path.parent / "meta.json").write_text(
            json.dumps({"opportunity_id": opp.opportunity_id, "title": opp.title, **record},
                       indent=2) + "\n",
            encoding="utf-8",
        )
        rebuild_seo_sitemap(docs_root, github_repo_slug, storefront_base_url=storefront_base_url)
        opp.evidence = {**(opp.evidence or {}), "probe_page": record}
        changes.append((opp, f"probe waitlist page published for {opp.title!r} -> {url} "
                             f"(target {int(waitlist_target)} signups)"))
    return changes
