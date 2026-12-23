"""Batch 6 checkout-price integrity: displayed price == checkout price, always.

A venture's live checkout is created once by a payment publisher at
``venture.price_cents``. Nothing in the publishers reprices an existing
checkout: a published checkpoint returns the original product/checkout URL
whatever ``price_cents`` says now. So any later price change that only
rewrites the landing page (the old CRO path) displays one price and charges
another. This module is the single place that records what the checkout
actually charges (the stamp) and refuses mismatches.

Stamp semantics (venture.metadata):
- ``checkout_price_cents``: price the recorded checkout charges.
- ``checkout_price_verified``: True only when a provider response (or a
  dry-run audit payload, labelled as such) confirmed that price. A stamp
  from the request payload alone is recorded unverified.
- ``checkout_price_source``: live_response | live_lookup | dry_run_audit |
  request_payload | owner_verified.
- ``checkout_provider`` / ``checkout_product_id`` / ``checkout_url`` /
  ``checkout_currency`` / ``checkout_price_recorded_at``.

Legacy ventures have no stamp: their checkout price is unknown, never
assumed equal to the current displayed price. Pricing experiments and
price changes fail closed until a verified stamp exists.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from avc.models import utc_now


SHOP_REFUSED = "The shop refused"


class CheckoutRefusedError(RuntimeError):
    """The shop said no to a request, with its reason: trying again changes nothing until the owner fixes the shop."""


class CheckoutPriceMismatchError(RuntimeError):
    """Displayed/proposed price disagrees with the recorded checkout price."""


_STAMP_KEYS = (
    "checkout_price_cents", "checkout_price_verified", "checkout_price_source",
    "checkout_provider", "checkout_product_id", "checkout_url",
    "checkout_currency", "checkout_price_recorded_at",
)


def is_free_tool(metadata: Any) -> bool:
    """True for a venture approved on one person's evidence: always free, so it never gets a price or a checkout."""
    evidence = metadata.get("demand_evidence") if isinstance(metadata, dict) else None
    return isinstance(evidence, dict) and evidence.get("free_tool") is not None


def is_free_choice(metadata: Any) -> bool:
    """True for a product the agents picked themselves (owner's decision, 2026-12-23): no demand evidence, at most $19,
    and public only after the owner tried it and said yes."""
    evidence = metadata.get("demand_evidence") if isinstance(metadata, dict) else None
    return isinstance(evidence, dict) and evidence.get("free_choice") is not None


def clear_checkout_price_stamp(metadata: Dict[str, Any]) -> None:
    for key in _STAMP_KEYS:
        metadata.pop(key, None)


def stamp_checkout_offer(
    metadata: Dict[str, Any],
    *,
    provider: str,
    product_id: str = "",
    checkout_url: str = "",
    price_cents: int,
    currency: str = "usd",
    verified: bool,
    source: str,
) -> None:
    metadata["checkout_price_cents"] = int(price_cents)
    metadata["checkout_price_verified"] = bool(verified)
    metadata["checkout_price_source"] = source
    metadata["checkout_provider"] = provider
    if product_id:
        metadata["checkout_product_id"] = product_id
    if checkout_url:
        metadata["checkout_url"] = checkout_url
    metadata["checkout_currency"] = (currency or "usd").strip().lower()
    metadata["checkout_price_recorded_at"] = utc_now().isoformat()


def recorded_checkout_price(metadata: Dict[str, Any]) -> Optional[int]:
    value = (metadata or {}).get("checkout_price_cents")
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def checkout_offer_gaps(
    metadata: Dict[str, Any],
    *,
    displayed_price_cents: int,
    checkout_url: str = "",
    require_verified: bool = True,
) -> List[str]:
    """Why the displayed offer cannot be proven to match checkout ([] = ok)."""
    meta = metadata or {}
    gaps: List[str] = []
    recorded = recorded_checkout_price(meta)
    if recorded is None:
        gaps.append("checkout price unknown (no recorded checkout offer; "
                    "legacy checkout price is never assumed)")
    elif recorded != int(displayed_price_cents):
        gaps.append(
            f"displayed price {int(displayed_price_cents)}c != recorded "
            f"checkout price {recorded}c")
    if require_verified and meta.get("checkout_price_verified") is not True:
        gaps.append("checkout price not verified against a provider response")
    if require_verified and str(meta.get("checkout_price_source") or "") == "dry_run_audit":
        gaps.append("checkout price verified only against a dry-run audit payload")
    if checkout_url and not checkout_url.startswith("https://"):
        gaps.append("checkout URL must be https")
    stamped_url = str(meta.get("checkout_url") or "")
    if checkout_url and stamped_url and stamped_url != checkout_url:
        gaps.append("checkout URL does not match the recorded checkout offer")
    return gaps


def assert_no_recorded_price_mismatch(
    metadata: Dict[str, Any], *, unit_amount_cents: int, provider: str,
) -> None:
    """Publisher guard: repricing an existing checkout by editing
    ``venture.price_cents`` is refused. The recorded checkout keeps charging
    the stamped price, so publishing at a different displayed price would
    mislead buyers. Provision a new checkout product instead."""
    if is_free_tool(metadata):  # every payment publisher starts here
        raise CheckoutPriceMismatchError(f"a free tool never gets a {provider} checkout")
    recorded = recorded_checkout_price(metadata or {})
    if recorded is not None and recorded != int(unit_amount_cents):
        raise CheckoutPriceMismatchError(
            f"{provider} checkout already charges {recorded}c; refusing to "
            f"publish displayed price {int(unit_amount_cents)}c against it. "
            "Provision a new checkout product at the new price (and record "
            "it as a verified variant checkout) instead of editing the "
            "displayed price.")


def extract_provider_price_cents(provider: str, payload: Any) -> Optional[int]:
    """Price a provider payload encodes, or None when it carries no price
    evidence (absence is unverified, never assumed to match)."""
    if not isinstance(payload, dict):
        return None
    provider = (provider or "").strip().lower()
    if provider == "polar":
        prices = payload.get("prices")
        if isinstance(prices, list):
            amounts = [
                p.get("price_amount") for p in prices
                if isinstance(p, dict) and isinstance(p.get("price_amount"), int)
                and not isinstance(p.get("price_amount"), bool)
            ]
            if amounts:
                # Multiple distinct prices = ambiguous offer; refuse to pick.
                return amounts[0] if len(set(amounts)) == 1 else None
        return None
    if provider == "stripe":
        value = payload.get("unit_amount")
        if isinstance(value, int) and not isinstance(value, bool):
            return value
        price = payload.get("price")
        if isinstance(price, dict):
            return extract_provider_price_cents("stripe", price)
        return None
    if provider in ("lemonsqueezy", "lemon_squeezy", "ls"):
        attrs_raw = payload.get("attributes")
        attrs = attrs_raw if isinstance(attrs_raw, dict) else {}
        value = attrs.get("price", payload.get("price"))
        if isinstance(value, int) and not isinstance(value, bool):
            return value
        return None
    return None


def verify_checkout_price_payload(
    provider: str, expected_cents: int, payload: Any,
) -> List[str]:
    """Errors when a provider payload's price is missing or mismatched."""
    actual = extract_provider_price_cents(provider, payload)
    if actual is None:
        return [f"{provider} response carries no verifiable checkout price; "
                "checkout price unverified"]
    if actual != int(expected_cents):
        return [f"{provider} checkout price {actual}c != displayed price "
                f"{int(expected_cents)}c"]
    return []
