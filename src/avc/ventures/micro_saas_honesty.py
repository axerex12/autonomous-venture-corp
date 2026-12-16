"""Batch 5 (plan 11.1): micro-SaaS delivery honesty + billing-interval rules.

AVC has no safe real-deployment path today: the only Cloudflare credential in
config (CLOUDFLARE_API_TOKEN/ACCOUNT_ID) is wired to Workers AI LLM calls in
avc.llm, there is no wrangler/deploy code, and no VPS host/SSH target is
configured. So the default, fail-closed delivery model is a *source-code
starter kit*: generated source + docs + deployment instructions, never a
claim that a hosted service is live.

An *operational hosted service* may only be claimed when a complete
operational record is present (actually deployed URL, environment configured,
health + functional checks passed, auth/storage verified where needed,
payment + billing verified, operational status recorded). Anything missing
downgrades the venture to the starter kit and records why the hosted claim
was rejected -- it never upgrades on partial evidence.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

STARTER_KIT = "source_code_starter_kit"
HOSTED_SERVICE = "operational_hosted_service"

STARTER_KIT_LABEL = "Source-code starter kit (not a hosted service)"
HOSTED_LABEL = "Operational hosted service"

_BILLING_ALIASES = {
    "month": "month", "monthly": "month", "per_month": "month", "mo": "month",
    "year": "year", "yearly": "year", "annual": "year", "annually": "year",
    "per_year": "year", "yr": "year",
    "one_time": "one_time", "one-time": "one_time", "onetime": "one_time",
    "once": "one_time", "single": "one_time",
}


class BillingMismatchError(ValueError):
    """Billing interval cannot be honoured / does not match checkout. Blocks publish."""


def normalize_billing_interval(raw: Any) -> str:
    """Canonical 'month' | 'year' | 'one_time'; raises BillingMismatchError otherwise."""
    key = str(raw or "").strip().lower().replace(" ", "_")
    if key in _BILLING_ALIASES:
        return _BILLING_ALIASES[key]
    raise BillingMismatchError(
        f"Unknown/missing billing_interval {raw!r}; expected month, year or one_time. "
        "Refusing to guess checkout billing.")


def billing_suffix(interval: str) -> str:
    return {"month": "/month", "year": "/year", "one_time": " one-time"}[
        normalize_billing_interval(interval)]


def billing_label(interval: str) -> str:
    return {"month": "Monthly recurring", "year": "Yearly recurring",
            "one_time": "One-time"}[normalize_billing_interval(interval)]


def polar_recurring_fields(interval: str) -> Dict[str, Any]:
    """Polar product fields: recurring_interval month/year (+count 1), nulls = one-time."""
    iv = normalize_billing_interval(interval)
    if iv == "one_time":
        return {"recurring_interval": None, "recurring_interval_count": None}
    return {"recurring_interval": iv, "recurring_interval_count": 1}


def stripe_recurring_fields(interval: str) -> Dict[str, Any]:
    """Stripe price fields: recurring[interval] month/year; empty = one-time price."""
    iv = normalize_billing_interval(interval)
    if iv == "one_time":
        return {}
    return {"recurring[interval]": iv, "recurring[interval_count]": "1"}


def _payload_interval(provider: str, payload: Dict[str, Any]) -> Optional[str]:
    """Billing interval a provider payload actually encodes (None = unreadable)."""
    if provider == "polar":
        product_raw = payload.get("product")
        product = product_raw if isinstance(product_raw, dict) else payload
        if "recurring_interval" not in product:
            return None  # implicit one-time in old payloads is NOT proof for micro-SaaS
        raw = product.get("recurring_interval")
        return "one_time" if raw is None else _BILLING_ALIASES.get(str(raw).lower())
    if provider == "stripe":
        price_raw = payload.get("price")
        price = price_raw if isinstance(price_raw, dict) else payload
        if "recurring[interval]" in price:
            raw = price.get("recurring[interval]")
        elif "recurring" in price:
            rec = price.get("recurring")
            raw = rec.get("interval") if isinstance(rec, dict) else None
            if rec is not None and not isinstance(rec, dict):
                return None
        else:
            return None  # no explicit recurring evidence (live response must carry it)
        return "one_time" if raw is None else _BILLING_ALIASES.get(str(raw).lower())
    return None


def _payload_interval_count(provider: str, payload: Dict[str, Any]) -> Any:
    """Interval count a payload encodes ('missing' when not stated)."""
    if provider == "polar":
        product_raw = payload.get("product")
        product = product_raw if isinstance(product_raw, dict) else payload
        return product.get("recurring_interval_count", "missing")
    if provider == "stripe":
        price_raw = payload.get("price")
        price = price_raw if isinstance(price_raw, dict) else payload
        if "recurring[interval_count]" in price:
            return price.get("recurring[interval_count]")
        rec = price.get("recurring")
        if isinstance(rec, dict):
            return rec.get("interval_count", "missing")
        return None if rec is None and "recurring" in price else "missing"
    return "missing"


def clear_checkout_billing_stamp(metadata: Dict[str, Any]) -> None:
    """Drop any prior verified stamp: a new publish attempt is unverified
    until its dry-run audit / live provider response passes verification."""
    metadata.pop("checkout_billing_verified", None)


def stamp_checkout_billing(metadata: Dict[str, Any], provider: str,
                           interval: str) -> None:
    """Record verified checkout billing. Call ONLY after the dry-run audit
    payload or the live provider response passed verify_billing_payload."""
    metadata["checkout_billing_interval"] = normalize_billing_interval(interval)
    metadata["checkout_billing_provider"] = provider
    metadata["checkout_billing_verified"] = True


def verify_billing_payload(provider: str, interval: str,
                           payload: Dict[str, Any]) -> List[str]:
    """[] when the checkout payload honours `interval`, else blocking errors."""
    iv = normalize_billing_interval(interval)
    if provider == "lemonsqueezy":
        if iv != "one_time":
            return [f"Lemon Squeezy publisher cannot create {iv} recurring billing; "
                    "refusing to sell a recurring plan through a one-time checkout."]
        return []
    actual = _payload_interval(provider, payload or {})
    if actual is None:
        return [f"{provider} checkout payload does not explicitly encode billing "
                f"interval; cannot verify it honours {iv!r}."]
    if actual != iv:
        return [f"Billing mismatch: venture billing_interval is {iv!r} but "
                f"{provider} checkout payload encodes {actual!r}."]
    count = _payload_interval_count(provider, payload or {})
    if iv == "one_time":
        if count not in (None, "missing"):
            return [f"Billing mismatch: one-time {provider} checkout carries "
                    f"recurring interval count {count!r}."]
    elif str(count) != "1":
        return [f"Billing mismatch: {provider} checkout interval count is "
                f"{count!r}, expected 1 for {iv!r} billing."]
    return []


def publisher_billing_blockers(provider: str, interval: str) -> List[str]:
    """Can this publisher honour the interval at all? (pre-flight, before any call)"""
    iv = normalize_billing_interval(interval)
    if provider == "lemonsqueezy" and iv != "one_time":
        return verify_billing_payload(provider, iv, {})
    if provider not in ("polar", "stripe", "lemonsqueezy"):
        return [f"Unknown checkout publisher {provider!r}; cannot verify billing."]
    return []


# ------------------------------------------------------- operational hosted

def _check_passed(record: Dict[str, Any], key: str) -> bool:
    val = record.get(key)
    if isinstance(val, dict):
        return str(val.get("status") or "").lower() in ("passed", "pass", "ok", "healthy") \
            and bool(val.get("checked_at"))
    return val is True


def operational_hosted_gaps(record: Any, *, billing_interval: str = "") -> List[str]:
    """Every reason `record` does not prove an operational hosted service."""
    if not isinstance(record, dict) or not record:
        return ["no operational deployment record"]
    gaps: List[str] = []
    url = str(record.get("deployed_url") or record.get("service_url") or "").strip()
    if not url.startswith("https://"):
        gaps.append("no https deployed_url recorded")
    if not record.get("deployed_at"):
        gaps.append("no deployed_at recorded")
    if record.get("environment_configured") is not True:
        gaps.append("environment configuration not verified")
    if not _check_passed(record, "health_check"):
        gaps.append("health check not passed/recorded")
    if not _check_passed(record, "functional_check"):
        gaps.append("functional check not passed/recorded")
    # Auth/storage: must be explicitly assessed, and verified when needed.
    for need, verified in (("auth_required", "auth_verified"),
                           ("storage_required", "storage_verified")):
        if not isinstance(record.get(need), bool):
            gaps.append(f"{need} not assessed")
        elif record[need] and record.get(verified) is not True:
            gaps.append(f"{verified} is not true though {need}")
    if record.get("payment_verified") is not True:
        gaps.append("payment integration not verified")
    if billing_interval:
        try:
            want = normalize_billing_interval(billing_interval)
            got = normalize_billing_interval(record.get("checkout_billing_interval"))
            if got != want:
                gaps.append(f"checkout billing {got!r} != billing_interval {want!r}")
        except BillingMismatchError:
            gaps.append("checkout billing interval not recorded/valid")
    status = str(record.get("operational_status") or "").strip().lower()
    if status not in ("operational", "healthy"):
        gaps.append(f"operational_status {status or '(missing)'!r} is not operational/healthy")
    if not record.get("status_checked_at"):
        gaps.append("operational status check time not recorded")
    return gaps


def classify_delivery(metadata: Dict[str, Any]) -> Dict[str, Any]:
    """Delivery classification from venture metadata; fail-closed to starter kit."""
    meta = metadata or {}
    try:
        interval: Optional[str] = normalize_billing_interval(meta.get("billing_interval"))
    except BillingMismatchError:
        interval = None
    record = meta.get("operational_deployment") or meta.get("hosted_service")
    gaps = operational_hosted_gaps(record, billing_interval=interval or "")
    if interval is None and record:
        gaps.append("billing_interval missing/invalid; hosted billing unverified")
    claimed_hosted = bool(record) or str(meta.get("delivery_model") or "") == HOSTED_SERVICE \
        or meta.get("is_deployed") is True
    if not gaps and isinstance(record, dict):
        return {
            "delivery_model": HOSTED_SERVICE, "delivery_label": HOSTED_LABEL,
            "is_deployed": True, "deployment_state": "deployed_operational",
            "operational_status": str(record.get("operational_status")).lower(),
            "service_url": str(record.get("deployed_url") or record.get("service_url")),
            "billing_interval": interval, "hosted_claim_gaps": [],
        }
    return {
        "delivery_model": STARTER_KIT, "delivery_label": STARTER_KIT_LABEL,
        "is_deployed": False, "deployment_state": "not_deployed_starter_kit",
        "operational_status": "not_deployed", "service_url": "",
        "billing_interval": interval,
        # Only surface gaps as a rejected claim when something claimed hosted.
        "hosted_claim_gaps": gaps if claimed_hosted else [],
    }


def offer_disclosure(classification: Dict[str, Any], price_cents: int = 0) -> str:
    iv = classification.get("billing_interval")
    price = f"${price_cents / 100:.2f}" if price_cents else ""
    billing = ""
    if iv and price:
        if iv == "one_time":
            billing = f" Billing: {price} one-time."
        elif classification["delivery_model"] == HOSTED_SERVICE:
            billing = (f" Billing: {price}{billing_suffix(iv)}, recurring until "
                       "cancelled for the hosted service.")
        else:
            billing = (f" Billing: {price}{billing_suffix(iv)}, recurring until cancelled; "
                       "the charge is for the starter-kit download/updates, not hosting.")
    if classification["delivery_model"] == HOSTED_SERVICE:
        return (f"{HOSTED_LABEL}: deployed at {classification['service_url']} "
                f"(operational status: {classification['operational_status']}).{billing}")
    return ("Source-code starter kit: you receive the generated application source code, "
            "documentation and deployment instructions to deploy it yourself. "
            "Nothing is hosted or deployed for you." + billing)


# Phrases that claim a live/managed service; scrubbed from starter-kit copy.
_LIVE_CLAIMS = [
    (r"\blive hosted service\b", "source-code starter kit"),
    (r"\bhosted service is live\b", "starter kit is ready to deploy yourself"),
    (r"\bfully managed\b", "self-deployed"),
    (r"\bwe host (?:it|this|the service) for you\b", "you deploy it yourself"),
    (r"\bhosted for you\b", "deployed by you"),
    (r"\bno deployment (?:needed|required)\b", "deployment instructions included"),
    (r"\bsign up and start using\b", "deploy it and start using"),
    (r"\bready to use online\b", "ready to deploy"),
    (r"\bdeployed service\b", "deployable starter kit"),
    (r"\blive service\b", "starter kit"),
    (r"\bour servers\b", "your own deployment"),
    (r"\bhosted micro-?saas\b", "micro-SaaS starter kit"),
    (r"\bhosted app\b", "starter-kit app"),
]


def scrub_live_claims(text: str, classification: Dict[str, Any]) -> str:
    """Remove live-service claims from starter-kit copy (hosted copy untouched)."""
    out = str(text or "")
    if classification["delivery_model"] == HOSTED_SERVICE:
        return out
    for pattern, replacement in _LIVE_CLAIMS:
        out = re.sub(pattern, replacement, out, flags=re.IGNORECASE)
    return out


def honest_copy(text: str, classification: Dict[str, Any],
                price_cents: int = 0) -> str:
    """Sales/checkout copy with the delivery disclosure up front, claims scrubbed."""
    disclosure = offer_disclosure(classification, price_cents)
    body = scrub_live_claims(text, classification).strip()
    if disclosure.lower() in body.lower():
        return body
    return f"{disclosure}\n\n{body}" if body else disclosure


def apply_honesty_metadata(metadata: Dict[str, Any],
                           price_cents: int = 0) -> Dict[str, Any]:
    """Stamp delivery/billing honesty fields onto venture metadata in place."""
    classification = classify_delivery(metadata)
    metadata["delivery_model"] = classification["delivery_model"]
    metadata["delivery_label"] = classification["delivery_label"]
    metadata["deployment_state"] = classification["deployment_state"]
    metadata["is_deployed"] = classification["is_deployed"]
    metadata["operational_status"] = classification["operational_status"]
    metadata["service_url"] = classification["service_url"]
    metadata["offer_disclosure"] = offer_disclosure(classification, price_cents)
    if classification["billing_interval"]:
        metadata["billing_interval"] = classification["billing_interval"]
        metadata["billing_label"] = billing_label(classification["billing_interval"])
    if classification["hosted_claim_gaps"]:
        metadata["hosted_claim_rejected"] = classification["hosted_claim_gaps"]
    else:
        metadata.pop("hosted_claim_rejected", None)
    return classification


def deployment_instructions(deploy_target: str, billing_interval: str = "") -> str:
    """DEPLOYMENT.md shipped in the starter-kit bundle."""
    target = (deploy_target or "cloudflare_worker").strip().lower()
    if target == "vps_docker":
        steps = (
            "1. Copy this folder to your VPS and set the environment variables listed in "
            "`README.md`/`guide.md` (secrets belong in the host environment, never in source).\n"
            "2. Build and run: `docker build -t starter-kit . && docker run -d --env-file .env -p 8000:8000 starter-kit`\n"
            "3. Put it behind your HTTPS reverse proxy, then verify the health/root endpoint "
            "and the core workflow end to end.\n"
            "4. Configure authentication and persistent storage for your deployment if the "
            "app needs them; the kit does not provision accounts or a database for you.\n")
    else:
        steps = (
            "1. Install Wrangler (`npm i -g wrangler`) and log in to your own Cloudflare account.\n"
            "2. Set the environment variables/secrets listed in `README.md`/`guide.md` "
            "(`wrangler secret put <NAME>`); never commit secrets to source.\n"
            "3. Deploy: `wrangler deploy`.\n"
            "4. Verify the deployed URL: health/root endpoint plus the core workflow end to end.\n"
            "5. Configure authentication and storage bindings (e.g. KV/D1) for your deployment "
            "if the app needs them; the kit does not provision them for you.\n")
    billing = ""
    if billing_interval:
        try:
            iv = normalize_billing_interval(billing_interval)
            billing = (f"\nBilling for this kit is {billing_label(iv).lower()}"
                       f"{billing_suffix(iv)}; it pays for the source-code kit, not hosting.\n")
        except BillingMismatchError:
            billing = ""
    return (
        "# Deployment\n\n"
        "**Source-code starter kit — not a hosted service.** Nothing has been deployed "
        "for you and no live service is included. You deploy and operate this code "
        "yourself:\n\n" + steps + billing)


HONESTY_MARKER = "Source-code starter kit"


def ensure_honest_docs(readme: str, guide: str, deploy_target: str,
                       billing_interval: str = "") -> Tuple[str, str, str]:
    """(readme, guide, deployment_md) each carrying the starter-kit label + deploy path."""
    deployment = deployment_instructions(deploy_target, billing_interval)
    label = ("\n\n## What you are buying\n\n**Source-code starter kit — not a hosted "
             "service.** No live service has been deployed for you; see `DEPLOYMENT.md` "
             "for deployment instructions.\n")

    def _ensure(text: str) -> str:
        text = str(text or "")
        return text if HONESTY_MARKER.lower() in text.lower() else text.rstrip() + label

    return _ensure(readme), _ensure(guide), deployment
