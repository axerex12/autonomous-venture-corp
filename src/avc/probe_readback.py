"""AVC vNext Part 2: probe event read-back adapter + deployed-page HTTP verification.

Read-back turns provider signup/visit aggregates (Formspree-style form
submissions, GoatCounter-style visit stats, or a generic aggregate JSON
endpoint) into canonical probe events via ``record_probe_event`` idempotency.

Safety contract:
- Config-gated, default OFF (``AVC_PROBE_READBACK_ENABLED``). Enabling live
  read-back is an OWNER action: it reads real signup/visit data with a provider
  token. Nothing here enables itself, and dry-runs never call the network
  (the boardroom enforces that; tests inject ``httpx.MockTransport``).
- The token is read from the environment variable NAMED by
  ``AVC_PROBE_READBACK_TOKEN_ENV`` at call time; it is never stored in state,
  evidence, notes or logs.
- Qualified vs unqualified stays separate: provider signups with no
  qualification data are UNQUALIFIED (they never meet the qualified target);
  visits become page-view aggregates, and qualified visits are only recorded
  when the source actually distinguishes them. The probe page's
  ``has_this_problem`` / ``commitment`` form fields (probe_lifecycle
  PROBE_FORM_FIELDS) are parsed here, so a qualified signup is reachable.
- Signups and visits may come from SEPARATE providers (e.g. Formspree signups
  + GoatCounter visits): ``probe_readback_signups_provider`` /
  ``probe_readback_visits_provider`` settings (with per-role endpoint/form-id/
  token-env overrides) fall back to the legacy single
  ``probe_readback_provider``. One role failing never discards the other.
- Aggregate signup identities are namespaced by qualification
  (``signup:qualified:<i>`` vs ``signup:unqualified:<i>``) so qualified
  signups are not lost when totals grow; legacy ``signup:<i>`` events are
  recognised and never double-counted. A measured visits=0 stores 0 and
  emits NO page-view event (it must not falsify real_events).
- Failures (HTTP error, bad shape, missing config) leave prior events/visits
  intact and are recorded at ``evidence['probe_readback']``. Error text is
  sanitised: provider tokens are never echoed into evidence or notes.
- Raw emails are never stored: a signup's visitor identity is a SHA-256 hash.

Verification is a read-only GET of the deployed probe page checking HTTP 200,
an expected marker (title/slug) and the capture form; the result is recorded
at ``evidence['probe_verification']``. A freshly generated page inside the
deployment grace window that 404s/errors is ``pending_deployment`` (unknown),
not ``failed`` — static-host propagation lag must not revoke the live claim.
Also config-gated, default OFF (``AVC_PROBE_VERIFY_ENABLED``).
"""
from __future__ import annotations

import hashlib
import html as html_lib
import os
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Mapping, Optional, Tuple
from urllib.parse import urlsplit

import httpx

from avc.contracts import FunnelEvent, FunnelStage
from avc.models import utc_now
from avc.probe_lifecycle import (
    FORM_FIELD_COMMITMENT,
    FORM_FIELD_QUALIFICATION,
    FORM_FIELD_QUALIFICATION_FREQUENCY,
    record_probe_event,
)

PROVIDERS = ("formspree", "goatcounter", "generic_json")
SIGNUP_PROVIDERS = ("formspree", "generic_json")   # goatcounter has no signups
VISIT_PROVIDERS = ("goatcounter", "generic_json")  # formspree has no visits
DEFAULT_VERIFY_GRACE_MINUTES = 60
# Per-index event caps: aggregates beyond this are recorded as truncated, never
# silently dropped, and state cannot bloat unboundedly from one provider reply.
MAX_SIGNUP_EVENTS = 5000
MAX_VISIT_EVENTS = 2000
_TIMEOUT = 15.0
_UA = "autonomous-venture-corp/probe-readback (+https://github.com/autonomous-venture-corp)"


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()[:32]


def _truthy(value: Any) -> bool:
    return value is True or (isinstance(value, str)
                             and value.strip().lower() in ("true", "yes", "1", "on")) \
        or (isinstance(value, (int, float)) and not isinstance(value, bool) and value == 1)


def _answer_bool(value: Any) -> Optional[bool]:
    """yes/no form answer -> True/False; anything else/absent -> None (unknown)."""
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        answer = value.strip().lower()
        if answer in ("yes", "true", "1", "on"):
            return True
        if answer in ("no", "false", "0", "off"):
            return False
    if isinstance(value, (int, float)) and value in (0, 1):
        return bool(value)
    return None


def _sanitize_error(detail: str, secrets: Any = ()) -> str:
    """Error text safe to store/return: never echo a provider token.

    Strips the exact secret values, Bearer credentials, and token-like URL
    query parameters (an owner endpoint with ?token=... must not leak via an
    httpx error message into evidence/notes/logs).
    """
    text = str(detail or "")
    for secret in secrets or ():
        secret = str(secret or "").strip()
        if secret:
            text = text.replace(secret, "<redacted>")
    text = re.sub(r"(?i)\bBearer\s+[A-Za-z0-9._\-+/=]+", "Bearer <redacted>", text)
    text = re.sub(r"(?i)([?&](?:token|api[_-]?key|key|secret|password|auth)=)[^&\s'\"]+",
                  r"\1<redacted>", text)
    return text


def _count(value: Any) -> Optional[int]:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return max(0, value)
    if isinstance(value, float) and value.is_integer():
        return max(0, int(value))
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def _parse_dt(value: Any) -> Optional[datetime]:
    if isinstance(value, datetime):
        return value
    if isinstance(value, str) and value.strip():
        try:
            parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    return None


class ProbeReadbackError(RuntimeError):
    """Config/provider failure; recorded, never raised into the sprint."""


def _setting(settings: Any, name: str) -> str:
    return str(getattr(settings, name, "") or "").strip()


def readback_config(settings: Any) -> Dict[str, Any]:
    """Normalised read-back config from Settings (token values NOT included).

    Legacy single-provider keys keep working. Optional per-role settings let
    signups and visits come from different providers (config.py keys for the
    parent to add, all defaulting to the legacy values):
    ``probe_readback_signups_provider`` / ``probe_readback_visits_provider``,
    ``probe_readback_signups_endpoint`` / ``probe_readback_visits_endpoint``,
    ``probe_readback_signups_form_id``,
    ``probe_readback_signups_token_env`` / ``probe_readback_visits_token_env``.
    """
    provider = _setting(settings, "probe_readback_provider").lower()
    endpoint = _setting(settings, "probe_readback_endpoint")
    form_id = _setting(settings, "probe_readback_form_id")
    token_env = _setting(settings, "probe_readback_token_env") or "AVC_PROBE_READBACK_TOKEN"
    signups_provider = _setting(settings, "probe_readback_signups_provider").lower() or \
        (provider if provider in SIGNUP_PROVIDERS else "")
    visits_provider = _setting(settings, "probe_readback_visits_provider").lower() or \
        (provider if provider in VISIT_PROVIDERS else "")
    return {
        "enabled": bool(getattr(settings, "probe_readback_enabled", False)),
        "provider": provider,
        "endpoint": endpoint,
        "form_id": form_id,
        "token_env": token_env,
        "signups_provider": signups_provider,
        "visits_provider": visits_provider,
        "signups_endpoint": _setting(settings, "probe_readback_signups_endpoint") or endpoint,
        "visits_endpoint": _setting(settings, "probe_readback_visits_endpoint") or endpoint,
        "signups_form_id": _setting(settings, "probe_readback_signups_form_id") or form_id,
        "signups_token_env": _setting(settings, "probe_readback_signups_token_env") or token_env,
        "visits_token_env": _setting(settings, "probe_readback_visits_token_env") or token_env,
        "goatcounter_code": _setting(settings, "goatcounter_code"),
        "goatcounter_verified": bool(getattr(settings, "goatcounter_verified", False)),
    }


def _role_cfg(cfg: Mapping[str, Any], role: str) -> Dict[str, Any]:
    """Effective single-provider cfg for one role (signups|visits)."""
    return {
        "provider": cfg[f"{role}_provider"],
        "endpoint": cfg[f"{role}_endpoint"],
        "form_id": cfg.get("signups_form_id", "") if role == "signups" else cfg.get("form_id", ""),
        "token_env": cfg[f"{role}_token_env"],
        "goatcounter_code": cfg["goatcounter_code"],
        "goatcounter_verified": cfg["goatcounter_verified"],
    }


def _config_problem(cfg: Mapping[str, Any], token: str, *, role: str = "") -> str:
    provider = cfg["provider"]
    allowed = SIGNUP_PROVIDERS if role == "signups" else \
        VISIT_PROVIDERS if role == "visits" else PROVIDERS
    if provider not in allowed:
        key = f"AVC_PROBE_READBACK_{role.upper()}_PROVIDER" if role else \
            "AVC_PROBE_READBACK_PROVIDER"
        return f"{key} must be one of {allowed}, got {provider!r}"
    if provider == "formspree" and not cfg["form_id"]:
        return "AVC_PROBE_READBACK_FORM_ID is required for the formspree provider"
    if provider == "generic_json" and not cfg["endpoint"]:
        return "AVC_PROBE_READBACK_ENDPOINT is required for the generic_json provider"
    if provider == "goatcounter":
        if not cfg["goatcounter_code"]:
            return "AVC_GOATCOUNTER_CODE is required for the goatcounter provider"
        if not cfg["goatcounter_verified"]:
            return ("AVC_GOATCOUNTER_VERIFIED must be true (owner confirmed one live "
                    "GoatCounter response) before probe visits are read back")
    if provider in ("formspree", "generic_json") and cfg["endpoint"]:
        parts = urlsplit(cfg["endpoint"])
        if parts.scheme != "https" or not parts.netloc or parts.username or parts.password:
            return "AVC_PROBE_READBACK_ENDPOINT must be a plain https URL without credentials"
    if not token:
        return f"provider token env var {cfg['token_env']} is not set"
    return ""


# --- provider fetches: each returns an aggregate dict, raises ProbeReadbackError ---

def _fetch_formspree(client: httpx.Client, cfg: Mapping[str, Any], token: str,
                     opportunity_id: str) -> Dict[str, Any]:
    """Formspree-style submissions list. Per-submission records (not just a
    count) so qualification/commitment fields and hashed identity survive."""
    base = (cfg["endpoint"] or "https://formspree.io/api/0").rstrip("/")
    url = f"{base}/forms/{cfg['form_id']}/submissions"
    resp = client.get(url, headers={"Authorization": f"Bearer {token}"})
    resp.raise_for_status()
    payload = resp.json()
    rows = payload.get("submissions") if isinstance(payload, dict) else payload
    if not isinstance(rows, list):
        raise ProbeReadbackError("formspree submissions response has no submissions list")
    submissions: List[Dict[str, Any]] = []
    any_attributed = False
    for row in rows:
        if not isinstance(row, dict):
            continue
        data = row.get("data") if isinstance(row.get("data"), dict) else row
        if not isinstance(data, dict):
            continue
        opp = str(data.get("opportunity_id") or "").strip()
        any_attributed = any_attributed or bool(opp)
        # Qualification precedence: explicit flag, then the probe page's
        # required has_this_problem yes/no question. Frequency alone never
        # qualifies (it is context, recorded nowhere raw).
        if "qualified" in data:
            qualified = _answer_bool(data.get("qualified"))
        elif FORM_FIELD_QUALIFICATION in data:
            qualified = _answer_bool(data.get(FORM_FIELD_QUALIFICATION))
        elif str(data.get(FORM_FIELD_QUALIFICATION_FREQUENCY) or "").strip().lower() \
                in ("daily", "weekly", "monthly"):
            qualified = None  # frequency without the yes/no answer stays unknown
        else:
            qualified = None
        submissions.append({
            "opportunity_id": opp,
            "email": str(data.get("email") or "").strip().lower(),
            "qualified": qualified,
            "commitment": _truthy(data.get(FORM_FIELD_COMMITMENT)
                                  or data.get("purchase_commitment")
                                  or data.get("willing_to_pay")),
            "at": _parse_dt(row.get("created_at") or data.get("created_at")),
            "provider_id": str(row.get("id") or data.get("id") or ""),
        })
    if any_attributed:
        submissions = [s for s in submissions if s["opportunity_id"] == opportunity_id]
        attribution = "opportunity_id"
    else:
        # No submission carries our hidden field: counting the whole form is
        # only honest if the owner dedicated the form to this probe; say so.
        attribution = "unfiltered_form_no_opportunity_id"
    return {"submissions": submissions, "attribution": attribution,
            "signups": None, "qualified_signups": None, "commitments": None,
            "visits": None, "qualified_visits": None, "cta_clicks": None}


def _fetch_goatcounter(cfg: Mapping[str, Any], token: str, *, slug: str,
                       page_created_at: Optional[datetime],
                       transport: Optional[httpx.BaseTransport],
                       now: datetime) -> Dict[str, Any]:
    """GoatCounter-style visits for /probes/<slug>/ only. Visits are page
    views; qualified visits only if a probe-qualified event path exists."""
    from avc.funnel import fetch_goatcounter_visits

    days = 30
    if page_created_at is not None:
        days = max(1, min(365, (now - page_created_at).days + 2))
    visits_by_path = fetch_goatcounter_visits(
        cfg["goatcounter_code"], token, days=days, transport=transport)
    if visits_by_path is None:
        raise ProbeReadbackError("goatcounter visits unavailable (code/token rejected)")
    page_path = f"/probes/{slug}/"
    visits = visits_by_path.get(page_path)
    if visits is None:  # GoatCounter may store the path without trailing slash
        visits = visits_by_path.get(page_path.rstrip("/"))
    qualified = visits_by_path.get(f"probe-qualified-{slug}")
    cta = visits_by_path.get(f"probe-cta-{slug}")
    return {"submissions": None, "attribution": "page_path",
            "signups": None, "qualified_signups": None, "commitments": None,
            "visits": visits, "qualified_visits": qualified, "cta_clicks": cta}


def _fetch_generic_json(client: httpx.Client, cfg: Mapping[str, Any], token: str,
                        opportunity_id: str, slug: str) -> Dict[str, Any]:
    """Owner-run aggregate endpoint: {signups, qualified_signups, commitments,
    visits, qualified_visits, cta_clicks}; missing keys stay unknown (None)."""
    url = cfg["endpoint"].replace("{opportunity_id}", opportunity_id).replace("{slug}", slug)
    resp = client.get(url, headers={"Authorization": f"Bearer {token}"})
    resp.raise_for_status()
    payload = resp.json()
    if not isinstance(payload, dict):
        raise ProbeReadbackError("generic_json response is not a JSON object")
    return {"submissions": None, "attribution": "endpoint",
            "signups": _count(payload.get("signups")),
            "qualified_signups": _count(payload.get("qualified_signups")),
            "commitments": _count(payload.get("commitments", payload.get("purchase_commitments"))),
            "visits": _count(payload.get("visits")),
            "qualified_visits": _count(payload.get("qualified_visits")),
            "cta_clicks": _count(payload.get("cta_clicks"))}


# --- aggregate -> probe events (idempotent) ---

def apply_readback_aggregate(evidence: Dict[str, Any], aggregate: Mapping[str, Any], *,
                             opportunity_id: str, provider: str,
                             signup_provider: str = "", visit_provider: str = "",
                             now: Optional[datetime] = None) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """Convert one provider aggregate into probe_events + visit aggregate.

    Idempotent across sprints: per-submission identities are stable, and
    aggregate signup identities are namespaced by qualification
    (``signup:qualified:<i>`` / ``signup:unqualified:<i>``) so a growing
    qualified count is never swallowed by earlier unqualified index events.
    Legacy ``signup:<i>`` events (qualified slots first) are recognised so
    upgrading never double-counts. An existing signup event is upgraded in
    place when the provider later reports it qualified/committed (never
    downgraded). Counts that shrink never delete recorded events (warning).
    """
    now = now or utc_now()
    signup_provider = signup_provider or provider
    visit_provider = visit_provider or provider
    added = 0
    updated = 0
    truncated: Dict[str, int] = {}
    warnings: List[str] = []

    def record(event: FunnelEvent) -> None:
        nonlocal evidence, added, updated
        existing = evidence.get("probe_events") or []
        for idx, raw in enumerate(existing):
            if not isinstance(raw, dict):
                continue
            same = raw.get("event_id") == event.event_id or (
                event.visitor_hash and raw.get("visitor_hash") == event.visitor_hash
                and raw.get("stage") == event.stage.value
                and bool(raw.get("commitment")) == event.commitment)
            if not same:
                continue
            # Upgrade-only upsert: qualification/commitment learned later must
            # not be lost to idempotency, and must never be downgraded.
            upgraded = dict(raw)
            if event.qualified is True and raw.get("qualified") is not True:
                upgraded["qualified"] = True
            if event.commitment and not raw.get("commitment"):
                upgraded["commitment"] = True
                upgraded["qualified"] = True
            if upgraded != raw:
                events = list(existing)
                events[idx] = upgraded
                evidence = {**evidence, "probe_events": events}
                updated += 1
            return
        before = len(existing)
        evidence = record_probe_event(evidence, event)
        added += len(evidence.get("probe_events") or []) - before

    def legacy_signup_event(index: int) -> Optional[Dict[str, Any]]:
        legacy_id = f"rb-{_hash(f'{signup_provider}:{opportunity_id}:signup:{index}')}"
        for raw in evidence.get("probe_events") or []:
            if isinstance(raw, dict) and raw.get("event_id") == legacy_id:
                return raw
        return None

    submissions = aggregate.get("submissions")
    if isinstance(submissions, list):
        anonymous_seen: Dict[str, int] = {}
        for sub in submissions[:MAX_SIGNUP_EVENTS]:
            identity = sub.get("provider_id") or sub.get("email")
            if not identity:
                # No provider id/email: identity from submission content, not
                # list index (growth/prepending must not re-identify people).
                at = sub.get("at")
                # Mutable fields (qualified/commitment) are excluded so a
                # later upgrade updates the same event instead of duplicating.
                content = at.isoformat() if at else ""
                ordinal = anonymous_seen.get(content, 0)
                anonymous_seen[content] = ordinal + 1
                identity = f"anonymous:{content}:{ordinal}"
            visitor = _hash(f"{signup_provider}:{opportunity_id}:signup:{identity}")
            qualified = sub.get("qualified")
            record(FunnelEvent(
                event_id=f"rb-{_hash(f'{signup_provider}:{opportunity_id}:signup:{identity}')}",
                opportunity_id=opportunity_id, stage=FunnelStage.SIGNUP_OR_LEAD,
                at=sub.get("at") or now, visitor_hash=visitor,
                # no qualification data from the provider = unqualified, explicitly
                qualified=bool(qualified) if qualified is not None else False,
                commitment=bool(sub.get("commitment")),
                source=f"readback:{signup_provider}"))
        if len(submissions) > MAX_SIGNUP_EVENTS:
            truncated["signups"] = len(submissions) - MAX_SIGNUP_EVENTS
    else:
        signups = aggregate.get("signups")
        if signups is not None:
            qualified_n = aggregate.get("qualified_signups")
            if qualified_n is not None and qualified_n > signups:
                warnings.append("qualified_signups exceeded signups; capped")
                qualified_n = signups
            qualified_total = qualified_n or 0
            unqualified_total = signups - qualified_total
            # Separate namespaces: qualified slot i and unqualified slot j are
            # different stable identities, so growth in either count appends
            # instead of colliding with the other count's earlier events.
            for kind, total, qualified_flag in (
                    ("qualified", qualified_total, True),
                    ("unqualified", unqualified_total, False)):
                for i in range(min(total, MAX_SIGNUP_EVENTS)):
                    # Legacy scheme put qualified first: qualified slot i was
                    # signup:<i>, unqualified slot j was signup:<qualified_n+j>.
                    legacy_index = i if kind == "qualified" else qualified_total + i
                    legacy = legacy_signup_event(legacy_index)
                    if legacy is not None and bool(legacy.get("qualified")) == qualified_flag:
                        continue  # already recorded under the legacy identity
                    identity = f"signup:{kind}:{i}"
                    record(FunnelEvent(
                        event_id=f"rb-{_hash(f'{signup_provider}:{opportunity_id}:{identity}')}",
                        opportunity_id=opportunity_id, stage=FunnelStage.SIGNUP_OR_LEAD,
                        at=now,
                        visitor_hash=_hash(f"{signup_provider}:{opportunity_id}:{identity}"),
                        qualified=qualified_flag,
                        source=f"readback:{signup_provider}"))
            if signups > MAX_SIGNUP_EVENTS:
                truncated["signups"] = signups - MAX_SIGNUP_EVENTS
        commitments = aggregate.get("commitments")
        if commitments is not None:
            for i in range(min(commitments, MAX_SIGNUP_EVENTS)):
                record(FunnelEvent(
                    event_id=f"rb-{_hash(f'{signup_provider}:{opportunity_id}:commitment:{i}')}",
                    opportunity_id=opportunity_id, stage=FunnelStage.SIGNUP_OR_LEAD,
                    at=now,
                    visitor_hash=_hash(f"{signup_provider}:{opportunity_id}:commitment:{i}"),
                    qualified=True, commitment=True,
                    source=f"readback:{signup_provider}"))
            if commitments > MAX_SIGNUP_EVENTS:
                truncated["commitments"] = commitments - MAX_SIGNUP_EVENTS

    page = dict(evidence.get("probe_page") or {})
    visits = aggregate.get("visits")
    if visits is not None:
        prior_raw = page.get("visits")
        prior = prior_raw if isinstance(prior_raw, int) \
            and not isinstance(prior_raw, bool) else None
        if prior is not None and visits < prior:
            warnings.append(f"provider visits shrank {prior} -> {visits}; keeping recorded maximum")
            visits = prior
        page["visits"] = visits
        page["visits_source"] = f"readback:{visit_provider}"
        evidence = {**evidence, "probe_page": page}
        if visits > 0:
            # One aggregate page-view marker per distinct positive visit total
            # (provenance + real-data signal). visits=0 is a measured zero: it
            # stores 0 above and emits NO event, so real_events stays honest.
            record(FunnelEvent(
                event_id=f"rb-{_hash(f'{visit_provider}:{opportunity_id}:visits:{visits}')}",
                opportunity_id=opportunity_id, stage=FunnelStage.PAGE_VIEW, at=now,
                visitor_hash=None, source=f"readback:{visit_provider}"))
    for key, stage in (("qualified_visits", FunnelStage.QUALIFIED_VISIT),
                       ("cta_clicks", FunnelStage.CTA_CLICK)):
        total = aggregate.get(key)
        if total is None:
            continue  # source does not distinguish these: unknown, never invented
        for i in range(min(total, MAX_VISIT_EVENTS)):
            record(FunnelEvent(
                event_id=f"rb-{_hash(f'{visit_provider}:{opportunity_id}:{key}:{i}')}",
                opportunity_id=opportunity_id, stage=stage, at=now,
                visitor_hash=_hash(f"{visit_provider}:{opportunity_id}:{key}:{i}"),
                source=f"readback:{visit_provider}"))
        if total > MAX_VISIT_EVENTS:
            truncated[key] = total - MAX_VISIT_EVENTS

    summary = {
        "provider": provider,
        "signup_provider": signup_provider,
        "visit_provider": visit_provider,
        "attribution": aggregate.get("attribution") or "",
        "signups": (len(submissions) if isinstance(submissions, list)
                    else aggregate.get("signups")),
        "qualified_signups": (
            sum(1 for s in submissions if s.get("qualified") is True
                and not s.get("commitment"))
            if isinstance(submissions, list) else aggregate.get("qualified_signups")),
        "commitments": (
            sum(1 for s in submissions if s.get("commitment"))
            if isinstance(submissions, list) else aggregate.get("commitments")),
        "visits": aggregate.get("visits"),
        "qualified_visits": aggregate.get("qualified_visits"),
        "cta_clicks": aggregate.get("cta_clicks"),
        "events_added": added,
        "events_updated": updated,
        "truncated": truncated,
        "warnings": warnings,
    }
    return evidence, summary


def run_probe_readback(evidence: Dict[str, Any], *, settings: Any, opportunity_id: str,
                       transport: Optional[httpx.BaseTransport] = None,
                       environ: Optional[Mapping[str, str]] = None,
                       now: Optional[datetime] = None) -> Tuple[Dict[str, Any], str]:
    """One read-back attempt. Returns (evidence, note); note '' when disabled.

    Never raises: failures record ``probe_readback`` status and leave prior
    events/visits untouched. Callers must not invoke this in an unsandboxed
    dry-run without an injected (mock) transport.
    """
    cfg = readback_config(settings)
    if not cfg["enabled"]:
        return evidence, ""
    now = now or utc_now()
    env = os.environ if environ is None else environ
    page = evidence.get("probe_page") if isinstance(evidence.get("probe_page"), dict) else {}
    slug = str(page.get("slug") or "")
    prior = evidence.get("probe_readback") if isinstance(evidence.get("probe_readback"), dict) else {}
    roles = [role for role in ("signups", "visits") if cfg[f"{role}_provider"]]
    # Legacy behaviour: an explicitly configured but invalid provider is a
    # config error, not a silent no-op.
    if not roles and cfg["provider"]:
        roles = ["signups"] if cfg["provider"] not in VISIT_PROVIDERS else ["visits"]
        cfg[f"{roles[0]}_provider"] = cfg["provider"]
    tokens = {role: str(env.get(cfg[f"{role}_token_env"]) or "").strip() for role in roles}
    secrets = list(tokens.values())
    provider_label = "+".join(dict.fromkeys(cfg[f"{role}_provider"] for role in roles)) \
        or cfg["provider"]

    def fail(status: str, detail: str) -> Tuple[Dict[str, Any], str]:
        detail = _sanitize_error(detail, secrets)
        record = {**prior, "status": status, "provider": provider_label,
                  "attempted_at": now.isoformat(), "error": detail[:300]}
        return {**evidence, "probe_readback": record}, \
            f"probe read-back {status} for {opportunity_id}: {detail[:160]}"

    if not roles:
        return fail("config_error",
                    "AVC_PROBE_READBACK_PROVIDER (or _SIGNUPS_PROVIDER/_VISITS_PROVIDER) "
                    f"must be one of {PROVIDERS}")
    # One fetch serves both roles only when it is literally the same generic
    # endpoint+token; otherwise each role fetches from its own provider.
    same_generic = (
        roles == ["signups", "visits"]
        and cfg["signups_provider"] == cfg["visits_provider"] == "generic_json"
        and cfg["signups_endpoint"] == cfg["visits_endpoint"]
        and tokens["signups"] == tokens["visits"])
    aggregates: Dict[str, Dict[str, Any]] = {}
    role_status: Dict[str, str] = {}
    errors: Dict[str, str] = {}
    for role in (["signups"] if same_generic else roles):
        role_cfg = _role_cfg(cfg, role)
        problem = _config_problem(role_cfg, tokens[role], role=role)
        if problem:
            role_status[role] = "config_error"
            errors[role] = _sanitize_error(problem, secrets)
            continue
        try:
            if role_cfg["provider"] == "goatcounter":
                aggregates[role] = _fetch_goatcounter(
                    role_cfg, tokens[role], slug=slug,
                    page_created_at=_parse_dt(page.get("created_at")),
                    transport=transport, now=now)
            else:
                with httpx.Client(timeout=_TIMEOUT, transport=transport,
                                  headers={"User-Agent": _UA}, follow_redirects=True,
                                  trust_env=False) as client:
                    if role_cfg["provider"] == "formspree":
                        aggregates[role] = _fetch_formspree(
                            client, role_cfg, tokens[role], opportunity_id)
                    else:
                        aggregates[role] = _fetch_generic_json(
                            client, role_cfg, tokens[role], opportunity_id, slug)
            role_status[role] = "ok"
        except Exception as exc:  # noqa: BLE001 - provider outage must not break the sprint
            role_status[role] = "error"
            errors[role] = _sanitize_error(f"{type(exc).__name__}: {exc}", secrets)
    if same_generic and "signups" in aggregates:
        aggregates["visits"] = aggregates["signups"]
        role_status["visits"] = role_status["signups"]
    if not aggregates:
        status = "config_error" if set(role_status.values()) == {"config_error"} else "error"
        return fail(status, "; ".join(f"{r}: {e}" for r, e in errors.items()))
    # Merge roles: signups fields only from the signups provider, visit fields
    # only from the visits provider (a formspree aggregate has visits=None and
    # must never overwrite goatcounter visits, and vice versa).
    merged: Dict[str, Any] = {"submissions": None, "attribution": "",
                              "signups": None, "qualified_signups": None,
                              "commitments": None, "visits": None,
                              "qualified_visits": None, "cta_clicks": None}
    if "signups" in aggregates:
        src = aggregates["signups"]
        for key in ("submissions", "signups", "qualified_signups", "commitments"):
            merged[key] = src.get(key)
        merged["attribution"] = src.get("attribution") or ""
    if "visits" in aggregates:
        src = aggregates["visits"]
        for key in ("visits", "qualified_visits", "cta_clicks"):
            merged[key] = src.get(key)
        if not merged["attribution"]:
            merged["attribution"] = src.get("attribution") or ""
    evidence, summary = apply_readback_aggregate(
        evidence, merged, opportunity_id=opportunity_id, provider=provider_label,
        signup_provider=cfg["signups_provider"], visit_provider=cfg["visits_provider"],
        now=now)
    partial = bool(errors)
    record = {"status": "partial_error" if partial else "ok",
              "fetched_at": now.isoformat(), "attempted_at": now.isoformat(),
              "error": "; ".join(f"{r}: {e}" for r, e in errors.items())[:300],
              "role_status": role_status, **summary}
    # Noisy-upsert guard: identical provider state (no new/updated events,
    # same summary) keeps the prior fetched_at/attempted_at, so evidence stops
    # churning sprint after sprint (events_added still refreshes to 0 once).
    comparable = ("status", "provider", "signup_provider", "visit_provider",
                  "attribution", "signups", "qualified_signups", "commitments",
                  "visits", "qualified_visits", "cta_clicks", "truncated",
                  "warnings", "role_status", "error")
    if (not summary["events_added"] and not summary["events_updated"]
            and prior.get("status") == record["status"]
            and all(prior.get(k) == record.get(k) for k in comparable)):
        record["fetched_at"] = prior.get("fetched_at") or record["fetched_at"]
        record["attempted_at"] = prior.get("attempted_at") or record["attempted_at"]
        if record == prior:
            return evidence, ""
        return {**evidence, "probe_readback": record}, ""
    evidence = {**evidence, "probe_readback": record}
    note = ""
    if summary["events_added"] or summary["events_updated"] or partial \
            or prior.get("status") != record["status"]:
        note = (f"probe read-back ({provider_label}) for {opportunity_id}: "
                f"signups={summary['signups']} visits={summary['visits']} "
                f"qualified_visits={summary['qualified_visits']} "
                f"(+{summary['events_added']} events"
                + (f", {summary['events_updated']} upgraded" if summary["events_updated"] else "")
                + (f"; partial error: {record['error'][:120]}" if partial else "") + ")")
    return evidence, note


# --- deployed-page HTTP verification (read-only GET) ---

def verify_probe_page(evidence: Dict[str, Any], *, title: str = "",
                      transport: Optional[httpx.BaseTransport] = None,
                      deployment_grace_minutes: int = DEFAULT_VERIFY_GRACE_MINUTES,
                      now: Optional[datetime] = None) -> Tuple[Dict[str, Any], str]:
    """GET the probe page and record whether it is actually live with its
    capture form. Returns (evidence, note); note '' when nothing changed.

    Fresh-page timing: within ``deployment_grace_minutes`` of the page record's
    created_at, a failed/errored check is ``pending_deployment`` (deployment
    unknown, lifecycle keeps unverified semantics) rather than ``failed`` —
    static-host propagation lag (fresh-page 404) must not revoke the live
    claim. After the grace window the same result is ``failed``/``error``.
    Identical repeat results preserve the prior record (no noisy upserts).
    """
    now = now or utc_now()
    page = evidence.get("probe_page") if isinstance(evidence.get("probe_page"), dict) else {}
    url = str(page.get("url") or "")
    prior = evidence.get("probe_verification") if isinstance(
        evidence.get("probe_verification"), dict) else {}
    created_at = _parse_dt(page.get("created_at"))
    within_grace = bool(
        deployment_grace_minutes > 0 and created_at is not None
        and (now - created_at).total_seconds() < deployment_grace_minutes * 60)

    def finish(result: Dict[str, Any], note: str) -> Tuple[Dict[str, Any], str]:
        comparable = ("status", "url", "http_status", "checks", "detail")
        if prior and all(prior.get(k) == result.get(k) for k in comparable):
            return evidence, ""  # unchanged: keep prior checked_at, no upsert churn
        return {**evidence, "probe_verification": result}, note

    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.netloc:
        result = {"status": "not_verifiable", "checked_at": now.isoformat(), "url": url,
                  "http_status": None, "checks": {},
                  "detail": "probe page URL is not an absolute https URL; deployment unverified"}
        note = "" if prior.get("status") == "not_verifiable" else \
            f"probe page not HTTP-verifiable ({url or 'no url'}); deployment unverified"
        return finish(result, note)
    slug = str(page.get("slug") or "")
    try:
        with httpx.Client(timeout=_TIMEOUT, transport=transport,
                          headers={"User-Agent": _UA}, follow_redirects=True,
                          trust_env=False) as client:
            resp = client.get(url)
        body = resp.text or ""
        marker = bool((title and (title in body or html_lib.escape(title, quote=True) in body))
                      or (slug and slug in body))
        capture_form = bool(re.search(r"<form\b", body, re.I)
                            and re.search(r'type=["\']email["\']', body, re.I))
        checks = {"http_200": resp.status_code == 200, "expected_marker": marker,
                  "capture_form": capture_form}
        ok = all(checks.values())
        if ok:
            status, detail = "verified", "live page serves expected marker + capture form"
        elif within_grace:
            status = "pending_deployment"
            detail = ("fresh page not live yet (within deployment grace window); "
                      "check failed: "
                      + ", ".join(k for k, v in checks.items() if not v)
                      + f" (http {resp.status_code})")
        else:
            status = "failed"
            detail = ("live page check failed: "
                      + ", ".join(k for k, v in checks.items() if not v))
        result = {"status": status, "checked_at": now.isoformat(),
                  "url": url, "http_status": resp.status_code, "checks": checks,
                  "detail": detail}
    except Exception as exc:  # noqa: BLE001 - recorded, never fatal
        detail = _sanitize_error(f"{type(exc).__name__}: {exc}")[:300]
        result = {"status": "pending_deployment" if within_grace else "error",
                  "checked_at": now.isoformat(), "url": url,
                  "http_status": None, "checks": {},
                  "detail": (f"fresh page check errored within deployment grace window: {detail}"
                             if within_grace else detail)}
    note = ""
    if prior.get("status") != result["status"]:
        note = f"probe page HTTP verification {result['status']} for {url}: {result['detail']}"
    return finish(result, note)
