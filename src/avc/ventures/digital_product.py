"""Digital Product vertical: builds packaged toolkits and publishes via Lemon Squeezy."""

from __future__ import annotations

import json
import shutil
import uuid
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import httpx

from avc.agents import BuilderAgent, GrowthAgent, GrowthKit, ProductSpec, _capability_matches
from avc.checkout_integrity import (
    is_free_choice,
    is_free_tool,
    CheckoutPriceMismatchError,
    assert_no_recorded_price_mismatch,
    extract_provider_price_cents,
    recorded_checkout_price,
    stamp_checkout_offer,
)
from avc.funnel import (
    PAGE_ASSET_SUFFIXES,
    PromoPublisher,
    _compute_demo_url,
    deploy_free_tool_page,
    deploy_product_landing_page,
    rebuild_seo_sitemap,
    slugify_title,
)
from avc.marketing import (
    build_channel_strategy,
    build_launch_kit,
    marketing_status_for,
    build_technical_tutorial_markdown,
    deploy_seo_guides,
    ping_indexnow,
    strategy_from_metadata,
    strategy_to_metadata,
)
from avc.models import (
    GPUJob,
    GPUJobStatus,
    PublishState,
    RevenueSyncReport,
    VenturePhase,
    VentureRecord,
    VentureStatus,
    VentureType,
    utc_now,
)
from avc.publishing import PublishStateStore
from avc.state import StateStore
from avc.validator import (
    EXCLUDED_METADATA_JSONS,
    validate_artifact_dir,
    validate_bundle_zip,
)
from avc.ventures.base import (
    VenturePlugin,
    build_price,
    core_failures,
    enforce_spec_gate,
    evidence_ids_of,
    final_price,
    keep_if_no_worse,
    prepare_gated_spec,
    record_spec_gaps,
    spec_review_guidance,
)
from avc.ventures.micro_saas_honesty import (
    BillingMismatchError,
    clear_checkout_billing_stamp,
    normalize_billing_interval,
    stamp_checkout_billing,
    publisher_billing_blockers,
    stripe_recurring_fields,
    verify_billing_payload,
)
from avc.ventures.polar import PolarPublisher


class StripePublisher:
    """Stripe Products + Prices + Payment Links client with safe dry-run simulation."""

    BASE_URL = "https://api.stripe.com/v1"

    def __init__(
        self,
        *,
        secret_key: str,
        dry_run: bool = True,
        currency: str = "usd",
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.secret_key = secret_key.strip()
        self.dry_run = dry_run
        self.currency = (currency or "usd").strip().lower()
        self.transport = transport
        self.last_sync_report: Optional[RevenueSyncReport] = None

    def _client(self, *, timeout: float = 30.0) -> httpx.Client:
        if self.transport is not None:
            return httpx.Client(timeout=timeout, transport=self.transport)
        return httpx.Client(timeout=timeout)

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.secret_key}",
        }

    def _detect_existing_product(self, client: httpx.Client, venture_id: str, *, max_pages: int = 20) -> str:
        """Look up an already-created Stripe product matching metadata.venture_id on recovery."""
        try:
            starting_after: Optional[str] = None
            for _ in range(max_pages):
                params: Dict[str, str] = {"limit": "50"}
                if starting_after:
                    params["starting_after"] = starting_after
                resp = client.get(f"{self.BASE_URL}/products", headers=self._headers(), params=params)
                if resp.status_code != 200:
                    return ""
                payload = resp.json()
                items = payload.get("data") or []
                if not items:
                    break
                for item in items:
                    if isinstance(item, dict) and str((item.get("metadata") or {}).get("venture_id") or "") == venture_id:
                        if item.get("id"):
                            return str(item["id"])
                if not (isinstance(payload, dict) and payload.get("has_more") is True):
                    break
                last_id = str(items[-1].get("id") or "") if isinstance(items[-1], dict) else ""
                if not last_id or last_id == starting_after:
                    break
                starting_after = last_id
        except Exception:
            return ""
        return ""

    def create_product(
        self,
        venture: VentureRecord,
        sales_copy: str,
        *,
        redirect_url: str = "",
    ) -> Tuple[str, str]:
        """Create Stripe product, price, and hosted Payment Link (or simulate in dry_run)."""
        unit_amount = max(50, int(venture.price_cents or 1200))
        # Batch 6: existing checkout price is immutable from here.
        assert_no_recorded_price_mismatch(
            venture.metadata, unit_amount_cents=unit_amount, provider="stripe")
        # Batch 5: honour billing_interval (micro-SaaS / metadata opt-in).
        billing_interval = ""
        if venture.venture_type == VentureType.MICRO_SAAS or venture.metadata.get("billing_interval"):
            billing_interval = normalize_billing_interval(venture.metadata.get("billing_interval"))
            recorded = venture.metadata.get("checkout_billing_interval")
            if recorded and normalize_billing_interval(recorded) != billing_interval:
                raise BillingMismatchError(
                    f"Recorded checkout billing {recorded!r} != billing_interval {billing_interval!r}.")
        payment_link_payload: dict[str, Any] = {
            "line_items[0][quantity]": 1,
            "metadata[venture_id]": venture.venture_id,
        }
        clean_redirect = (redirect_url or "").strip()
        if clean_redirect.startswith("https://"):
            payment_link_payload["after_completion[type]"] = "redirect"
            payment_link_payload["after_completion[redirect][url]"] = clean_redirect

        payload_audit = {
            "product": {
                "name": venture.title,
                "description": sales_copy[:500],
                "metadata[venture_id]": venture.venture_id,
            },
            "price": {
                "unit_amount": unit_amount,
                "currency": self.currency,
                **(stripe_recurring_fields(billing_interval) if billing_interval else {}),
                # Explicit one-time evidence in the audit (live Stripe price
                # responses carry recurring: null); absence is unverified.
                **({"recurring": None} if billing_interval == "one_time" else {}),
            },
            "payment_link": payment_link_payload,
        }

        if billing_interval:
            clear_checkout_billing_stamp(venture.metadata)
            errors = verify_billing_payload("stripe", billing_interval, payload_audit)
            if errors:
                raise BillingMismatchError("; ".join(errors))
        artifact_dir = Path(venture.artifact_dir)
        if self.dry_run:
            audit_path = artifact_dir / "stripe_dryrun.json"
            audit_path.write_text(json.dumps(payload_audit, indent=2) + "\n", encoding="utf-8")
            if billing_interval:
                errors = verify_billing_payload("stripe", billing_interval, payload_audit)
                if errors:
                    raise BillingMismatchError("; ".join(errors))
                stamp_checkout_billing(venture.metadata, "stripe", billing_interval)
            ext_id = f"stripe_dry_{venture.venture_id}"
            url = f"https://buy.stripe.com/test_dry_{venture.venture_id}"
            stamp_checkout_offer(
                venture.metadata, provider="stripe", product_id=ext_id,
                checkout_url=url, price_cents=unit_amount,
                currency=self.currency, verified=True, source="dry_run_audit")
            return ext_id, url

        if not self.secret_key:
            raise ValueError("STRIPE_SECRET_KEY is required when dry_run=False.")

        state_store = PublishStateStore(venture.artifact_dir, venture.venture_id, "stripe")
        checkpoint = state_store.load(dry_run=False)

        def _verify_live_price(client: httpx.Client, price_id: str) -> None:
            """Fail closed: live/resumed/existing/published unit_amount AND
            billing verified against the actual Stripe price (GET), never
            assumed from a prior stamp or request payload."""
            if not price_id:
                raise CheckoutPriceMismatchError(
                    "Stripe checkpoint has no price_id; checkout price unverified.")
            got = client.get(f"{self.BASE_URL}/prices/{price_id}",
                             headers=self._headers())
            if got.status_code != 200:
                raise CheckoutPriceMismatchError(
                    f"Stripe price {price_id} lookup returned {got.status_code}; "
                    "checkout price unverified, refusing.")
            payload = got.json()
            live_price = extract_provider_price_cents("stripe", payload)
            if live_price is None:
                raise CheckoutPriceMismatchError(
                    f"Stripe price {price_id} response carries no verifiable "
                    "unit_amount; refusing to stamp verified.")
            if live_price != unit_amount:
                raise CheckoutPriceMismatchError(
                    f"Stripe checkout price {live_price}c != displayed "
                    f"price {unit_amount}c; refusing to publish.")
            if billing_interval:
                errors = verify_billing_payload("stripe", billing_interval, payload)
                if errors:
                    raise BillingMismatchError("; ".join(errors))
                stamp_checkout_billing(venture.metadata, "stripe", billing_interval)
            venture.metadata["_checkout_price_response_verified"] = True

        if (
            checkpoint.state == PublishState.PUBLISHED
            and not checkpoint.dry_run
            and checkpoint.product_id
            and checkpoint.checkout_url
        ):
            with self._client(timeout=30.0) as client:
                _verify_live_price(client, checkpoint.price_id)
            _verified = venture.metadata.pop(
                "_checkout_price_response_verified", None)
            stamp_checkout_offer(
                venture.metadata, provider="stripe",
                product_id=checkpoint.product_id,
                checkout_url=checkpoint.checkout_url,
                price_cents=unit_amount, currency=self.currency,
                verified=bool(_verified), source="live_lookup")
            return checkpoint.product_id, checkpoint.checkout_url

        is_recovery = checkpoint.attempts > 0
        _price_preexisting = bool(checkpoint.price_id)
        checkpoint.attempts += 1
        checkpoint.dry_run = False
        state_store.save(checkpoint)

        try:
            with self._client(timeout=30.0) as client:
                if not checkpoint.product_id:
                    existing_prod_id = (
                        self._detect_existing_product(client, venture.venture_id) if is_recovery else ""
                    )
                    if existing_prod_id:
                        product_id = existing_prod_id
                    else:
                        prod_resp = client.post(
                            f"{self.BASE_URL}/products",
                            headers=self._headers(),
                            data={
                                "name": venture.title,
                                "description": sales_copy[:500],
                                "metadata[venture_id]": venture.venture_id,
                            },
                        )
                        prod_resp.raise_for_status()
                        product_id = str(prod_resp.json()["id"])
                    state_store.transition(checkpoint, PublishState.PRODUCT_CREATED, product_id=product_id)

                if not checkpoint.price_id:
                    price_resp = client.post(
                        f"{self.BASE_URL}/prices",
                        headers=self._headers(),
                        data={
                            "product": checkpoint.product_id,
                            "unit_amount": str(unit_amount),
                            "currency": self.currency,
                            **(stripe_recurring_fields(billing_interval)
                               if billing_interval else {}),
                        },
                    )
                    price_resp.raise_for_status()
                    created_price = price_resp.json()
                    _resp_price = extract_provider_price_cents("stripe", created_price)
                    if _resp_price is not None and _resp_price != unit_amount:
                        raise CheckoutPriceMismatchError(
                            f"Stripe checkout price {_resp_price}c != displayed "
                            f"price {unit_amount}c; refusing to publish.")
                    venture.metadata["_checkout_price_response_verified"] = \
                        _resp_price == unit_amount
                    if billing_interval:
                        errors = verify_billing_payload(
                            "stripe", billing_interval, created_price)
                        if errors:
                            raise BillingMismatchError("; ".join(errors))
                        stamp_checkout_billing(
                            venture.metadata, "stripe", billing_interval)
                    price_id = str(created_price["id"])
                    state_store.transition(checkpoint, PublishState.PRODUCT_CREATED, price_id=price_id)

                if _price_preexisting and checkpoint.price_id and \
                        venture.metadata.get(
                            "_checkout_price_response_verified") is not True:
                    _verify_live_price(client, checkpoint.price_id)

                if not checkpoint.checkout_url:
                    link_data = {
                        "line_items[0][price]": checkpoint.price_id,
                        "line_items[0][quantity]": "1",
                        "metadata[venture_id]": venture.venture_id,
                    }
                    if clean_redirect.startswith("https://"):
                        link_data["after_completion[type]"] = "redirect"
                        link_data["after_completion[redirect][url]"] = clean_redirect

                    link_resp = client.post(
                        f"{self.BASE_URL}/payment_links",
                        headers=self._headers(),
                        data=link_data,
                    )
                    link_resp.raise_for_status()
                    link_json = link_resp.json()
                    checkout_id = str(link_json.get("id") or "")
                    payment_link_url = str(link_json["url"])
                    state_store.transition(
                        checkpoint,
                        PublishState.CHECKOUT_CREATED,
                        checkout_id=checkout_id,
                        checkout_url=payment_link_url,
                    )

                state_store.transition(checkpoint, PublishState.PUBLISHED)
                _verified = venture.metadata.pop(
                    "_checkout_price_response_verified", None)
                stamp_checkout_offer(
                    venture.metadata, provider="stripe",
                    product_id=checkpoint.product_id,
                    checkout_url=checkpoint.checkout_url,
                    price_cents=unit_amount, currency=self.currency,
                    verified=bool(_verified),
                    source="live_response" if _verified else "request_payload")
                return checkpoint.product_id, checkpoint.checkout_url
        except Exception as exc:
            venture.metadata.pop("_checkout_price_response_verified", None)
            state_store.mark_failure(checkpoint, exc)
            raise

    def cleanup_partial_publish(self, venture: VentureRecord) -> Dict[str, Any]:
        """Safely deactivate an unpublished orphaned Stripe product and reset checkpoint."""
        state_store = PublishStateStore(venture.artifact_dir, venture.venture_id, "stripe")
        checkpoint = state_store.load(dry_run=self.dry_run)
        if checkpoint.state == PublishState.PUBLISHED:
            return {"action": "none", "reason": "Venture is already published."}
        if self.dry_run:
            return {
                "action": "dry_run_plan",
                "would_deactivate_product_id": checkpoint.product_id or None,
                "state": checkpoint.state.value,
            }
        deactivated = False
        if checkpoint.product_id and self.secret_key:
            with self._client(timeout=30.0) as client:
                resp = client.post(
                    f"{self.BASE_URL}/products/{checkpoint.product_id}",
                    headers=self._headers(),
                    data={"active": "false"},
                )
                resp.raise_for_status()
                deactivated = True
        state_store.transition(
            checkpoint,
            PublishState.NOT_STARTED,
            product_id="",
            price_id="",
            checkout_id="",
            checkout_url="",
        )
        return {"action": "cleaned", "deactivated_product": deactivated}

    def sync_revenue_with_report(
        self,
        ventures: List[VentureRecord],
        *,
        max_pages: int = 200,
    ) -> Tuple[List[tuple[str, int, str, str]], RevenueSyncReport]:
        """Poll paid Stripe Checkout Sessions with cursor pagination and reconciliation."""
        report = RevenueSyncReport(provider="stripe")
        if self.dry_run or not self.secret_key:
            self.last_sync_report = report
            return [], report

        by_id = {v.venture_id: v for v in ventures}
        seen_sessions: set[str] = set()
        results: List[tuple[str, int, str, str]] = []
        starting_after: Optional[str] = None

        with self._client(timeout=30.0) as client:
            for page in range(1, max(1, max_pages) + 1):
                params: Dict[str, str] = {"limit": "50"}
                if starting_after:
                    params["starting_after"] = starting_after
                resp = client.get(
                    f"{self.BASE_URL}/checkout/sessions",
                    headers=self._headers(),
                    params=params,
                )
                resp.raise_for_status()
                report.pages_fetched += 1
                payload = resp.json()
                sessions = payload.get("data", []) if isinstance(payload, dict) else []
                if not sessions:
                    break

                for sess in sessions:
                    if not isinstance(sess, dict):
                        continue
                    report.orders_scanned += 1
                    if sess.get("status") != "complete" or sess.get("payment_status") != "paid":
                        continue
                    session_id = str(sess.get("id") or "")
                    if not session_id:
                        continue
                    if session_id in seen_sessions:
                        report.duplicate_orders_skipped += 1
                        continue
                    seen_sessions.add(session_id)

                    metadata = sess.get("metadata") or {}
                    if (
                        session_id.startswith(("dry_", "sim_"))
                        or metadata.get("simulated") is True
                        or sess.get("livemode") is False
                    ):
                        report.simulated_orders_skipped += 1
                        continue

                    amount_total = int(sess.get("amount_total") or 0)
                    venture_id = str(metadata.get("venture_id", ""))
                    venture = by_id.get(venture_id)
                    if venture and amount_total > 0:
                        currency = str(sess.get("currency") or self.currency or "usd").strip().lower()
                        report.total_amount_by_currency[currency] = (
                            report.total_amount_by_currency.get(currency, 0) + amount_total
                        )
                        report.matched_orders += 1
                        results.append(
                            (
                                venture.venture_id,
                                amount_total,
                                f"Stripe checkout {session_id} for {venture.title}",
                                f"stripe_cs_{session_id}",
                            )
                        )
                    else:
                        report.unmatched_orders += 1

                if not (isinstance(payload, dict) and payload.get("has_more") is True):
                    break
                last_id = str(sessions[-1].get("id") or "") if isinstance(sessions[-1], dict) else ""
                if not last_id or last_id == starting_after:
                    break
                if page == max_pages:
                    report.truncated = True
                    break
                starting_after = last_id

        self.last_sync_report = report
        return results, report

    def sync_revenue(self, ventures: List[VentureRecord]) -> List[tuple[str, int, str, str]]:
        """Poll paid Stripe Checkout Sessions for revenue syncing."""
        results, _ = self.sync_revenue_with_report(ventures)
        return results


class LemonSqueezyPublisher:
    """Lemon Squeezy JSON:API client with safe dry-run simulation."""

    BASE_URL = "https://api.lemonsqueezy.com/v1"

    def __init__(
        self,
        *,
        api_key: str,
        store_id: str,
        dry_run: bool = True,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.api_key = api_key
        self.store_id = store_id
        self.dry_run = dry_run
        self.transport = transport
        self.last_sync_report: Optional[RevenueSyncReport] = None

    def _client(self, *, timeout: float = 30.0) -> httpx.Client:
        if self.transport is not None:
            return httpx.Client(timeout=timeout, transport=self.transport)
        return httpx.Client(timeout=timeout)

    def _headers(self) -> dict[str, str]:
        return {
            "Accept": "application/vnd.api+json",
            "Content-Type": "application/vnd.api+json",
            "Authorization": f"Bearer {self.api_key}",
        }

    def create_product(self, venture: VentureRecord, sales_copy: str) -> Tuple[str, str]:
        """Create product on Lemon Squeezy (or simulate in dry_run). Returns (external_id, url)."""
        assert_no_recorded_price_mismatch(
            venture.metadata, unit_amount_cents=int(venture.price_cents or 0),
            provider="lemonsqueezy")
        # Batch 5: this publisher only creates one-time products; a recurring
        # billing_interval blocks publish instead of silently selling one-time.
        interval = ""
        if venture.venture_type == VentureType.MICRO_SAAS or venture.metadata.get("billing_interval"):
            interval = normalize_billing_interval(venture.metadata.get("billing_interval"))
            blockers = publisher_billing_blockers("lemonsqueezy", interval)
            clear_checkout_billing_stamp(venture.metadata)
            if blockers:
                raise BillingMismatchError("; ".join(blockers))
        payload = {
            "data": {
                "type": "products",
                "attributes": {
                    "name": venture.title,
                    "description": sales_copy,
                    "price": venture.price_cents,
                    "status": "published",
                },
                "relationships": {
                    "store": {
                        "data": {"type": "stores", "id": str(self.store_id or "dry_run_store")}
                    }
                },
            }
        }

        artifact_dir = Path(venture.artifact_dir)
        if self.dry_run:
            audit_path = artifact_dir / "lemonsqueezy_dryrun.json"
            audit_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
            if interval:
                stamp_checkout_billing(venture.metadata, "lemonsqueezy", interval)
            ext_id = f"ls_dry_{venture.venture_id}"
            url = f"https://lemonsqueezy.com/dry-run/products/{venture.venture_id}"
            stamp_checkout_offer(
                venture.metadata, provider="lemonsqueezy", product_id=ext_id,
                checkout_url=url, price_cents=int(venture.price_cents or 0),
                verified=True, source="dry_run_audit")
            return ext_id, url

        if not self.api_key or not self.store_id:
            raise ValueError("LEMONSQUEEZY_API_KEY and LEMONSQUEEZY_STORE_ID are required when dry_run=False.")

        state_store = PublishStateStore(venture.artifact_dir, venture.venture_id, "lemonsqueezy")
        checkpoint = state_store.load(dry_run=False)
        if (
            checkpoint.state == PublishState.PUBLISHED
            and not checkpoint.dry_run
            and checkpoint.product_id
            and checkpoint.checkout_url
        ):
            if interval:
                stamp_checkout_billing(venture.metadata, "lemonsqueezy", interval)
            return checkpoint.product_id, checkpoint.checkout_url

        checkpoint.attempts += 1
        checkpoint.dry_run = False
        state_store.save(checkpoint)

        try:
            with self._client(timeout=30.0) as client:
                resp = client.post(f"{self.BASE_URL}/products", headers=self._headers(), json=payload)
                resp.raise_for_status()
                if interval:
                    stamp_checkout_billing(venture.metadata, "lemonsqueezy", interval)
                data = resp.json().get("data", {})
                ext_id = str(data.get("id", ""))
                attrs = data.get("attributes", {})
                _resp_price = extract_provider_price_cents("lemonsqueezy", data)
                if _resp_price is not None and _resp_price != int(venture.price_cents or 0):
                    raise CheckoutPriceMismatchError(
                        f"Lemon Squeezy checkout price {_resp_price}c != displayed "
                        f"price {int(venture.price_cents or 0)}c; refusing to publish.")
                url = str(attrs.get("buy_now_url") or f"https://app.lemonsqueezy.com/products/{ext_id}")
                stamp_checkout_offer(
                    venture.metadata, provider="lemonsqueezy", product_id=ext_id,
                    checkout_url=url, price_cents=int(venture.price_cents or 0),
                    verified=_resp_price == int(venture.price_cents or 0),
                    source="live_response" if _resp_price is not None
                    else "request_payload")
                state_store.transition(
                    checkpoint,
                    PublishState.PUBLISHED,
                    product_id=ext_id,
                    checkout_url=url,
                )
                return ext_id, url
        except Exception as exc:
            state_store.mark_failure(checkpoint, exc)
            raise

    def fetch_paid_orders(self, *, max_pages: int = 200) -> Tuple[List[dict], int, bool]:
        """Fetch all paid orders from Lemon Squeezy across pages."""
        if self.dry_run or not self.api_key or not self.store_id:
            return [], 0, False

        all_orders: List[dict] = []
        pages_fetched = 0
        truncated = False
        next_url: Optional[str] = f"{self.BASE_URL}/orders"
        params: Optional[Dict[str, str]] = {
            "filter[store_id]": self.store_id,
            "filter[status]": "paid",
            "page[size]": "50",
            "page[number]": "1",
        }
        page_num = 1

        with self._client(timeout=30.0) as client:
            while next_url and pages_fetched < max(1, max_pages):
                resp = client.get(next_url, headers=self._headers(), params=params)
                resp.raise_for_status()
                pages_fetched += 1
                payload = resp.json()
                data = payload.get("data", []) if isinstance(payload, dict) else []
                if not data:
                    break
                all_orders.extend(data)

                links = payload.get("links") if isinstance(payload, dict) else None
                meta_page = ((payload.get("meta") or {}).get("page") or {}) if isinstance(payload, dict) else {}
                link_next = links.get("next") if isinstance(links, dict) else None

                if isinstance(link_next, str) and link_next.strip():
                    if pages_fetched >= max_pages:
                        truncated = True
                        break
                    next_url = link_next
                    params = None
                elif (
                    isinstance(meta_page, dict)
                    and meta_page.get("currentPage") is not None
                    and meta_page.get("lastPage") is not None
                    and int(meta_page["currentPage"]) < int(meta_page["lastPage"])
                ):
                    if pages_fetched >= max_pages:
                        truncated = True
                        break
                    page_num = int(meta_page["currentPage"]) + 1
                    next_url = f"{self.BASE_URL}/orders"
                    params = {
                        "filter[store_id]": self.store_id,
                        "filter[status]": "paid",
                        "page[size]": "50",
                        "page[number]": str(page_num),
                    }
                else:
                    break

        return all_orders, pages_fetched, truncated

    def sync_revenue_with_report(
        self,
        ventures: List[VentureRecord],
        *,
        max_pages: int = 200,
    ) -> Tuple[List[tuple[str, int, str, str]], RevenueSyncReport]:
        report = RevenueSyncReport(provider="lemonsqueezy")
        orders, pages_fetched, truncated = self.fetch_paid_orders(max_pages=max_pages)
        report.pages_fetched = pages_fetched
        report.truncated = truncated
        if not orders:
            self.last_sync_report = report
            return [], report

        by_ext = {v.external_id: v for v in ventures if v.external_id}
        seen_orders: set[str] = set()
        results: List[tuple[str, int, str, str]] = []
        for order in orders:
            if not isinstance(order, dict):
                continue
            report.orders_scanned += 1
            order_id = str(order.get("id", ""))
            if not order_id:
                continue
            if order_id in seen_orders:
                report.duplicate_orders_skipped += 1
                continue
            seen_orders.add(order_id)

            attrs = order.get("attributes", {})
            if order_id.startswith(("dry_", "sim_")) or attrs.get("test_mode") is True:
                report.simulated_orders_skipped += 1
                continue

            total_cents = int(attrs.get("total", 0))
            first_item = attrs.get("first_order_item") or {}
            prod_id = str(first_item.get("product_id", ""))
            venture = by_ext.get(prod_id)
            if venture and total_cents > 0:
                currency = str(attrs.get("currency") or "usd").strip().lower()
                report.total_amount_by_currency[currency] = (
                    report.total_amount_by_currency.get(currency, 0) + total_cents
                )
                report.matched_orders += 1
                results.append(
                    (
                        venture.venture_id,
                        total_cents,
                        f"Lemon Squeezy order #{order_id} for {venture.title}",
                        f"ls_order_{order_id}",
                    )
                )
            else:
                report.unmatched_orders += 1
        self.last_sync_report = report
        return results, report

    def sync_revenue(self, ventures: List[VentureRecord]) -> List[tuple[str, int, str, str]]:
        results, _ = self.sync_revenue_with_report(ventures)
        return results


def _safe_artifact_path(artifact_dir: Path, raw_name: str) -> Optional[Path]:
    """Resolve raw_name safely inside artifact_dir, rejecting path traversal."""
    clean = raw_name.strip().lstrip("/\\")
    if not clean:
        return None
    root = artifact_dir.resolve()
    target = (root / clean).resolve()
    try:
        target.relative_to(root)
    except ValueError:
        return None
    if target == root:
        return None
    return target


class DigitalProductPlugin(VenturePlugin):
    """Builds interactive HTML/JS/Markdown toolkits and publishes to Lemon Squeezy."""

    venture_type = VentureType.DIGITAL_PRODUCT

    def __init__(
        self,
        *,
        state_store: StateStore,
        builder: BuilderAgent,
        growth: GrowthAgent,
        publisher: PolarPublisher | StripePublisher | LemonSqueezyPublisher,
        enable_playwright: bool = True,
        require_playwright: Optional[bool] = None,
        github_repo_slug: str = "",
        promo_publisher: Optional[PromoPublisher] = None,
        storefront_base_url: str = "",
        hide_internal_nav: bool = True,
        sandbox: Optional[Any] = None,
        enable_iterative_builder: bool = False,
        builder_max_steps: int = 8,
        builder_context_budget_tokens: int = 24000,
        modal_client: Optional[Any] = None,
        youtube_publisher: Optional[Any] = None,
        email_capture_endpoint: str = "",
    ) -> None:
        self.state_store = state_store
        self.builder = builder
        self.growth = growth
        self.publisher = publisher
        self.enable_playwright = enable_playwright
        self.require_playwright = require_playwright
        self.github_repo_slug = github_repo_slug
        self.promo_publisher = promo_publisher or PromoPublisher(dry_run=publisher.dry_run)
        self.storefront_base_url = storefront_base_url.strip().rstrip("/")
        self.hide_internal_nav = hide_internal_nav
        self.sandbox = sandbox
        self.enable_iterative_builder = enable_iterative_builder
        self.builder_max_steps = builder_max_steps
        # Settings.context_budget_builder_tokens, local-clamped by boardroom.
        self.builder_context_budget_tokens = max(1000, int(builder_context_budget_tokens))
        self.modal_client = modal_client
        self.youtube_publisher = youtube_publisher
        self.email_capture_endpoint = email_capture_endpoint.strip()

    @staticmethod
    def _write_files_safely(artifact_dir: Path, files: Dict[str, str]) -> None:
        for raw_name, content in files.items():
            target = _safe_artifact_path(artifact_dir, raw_name)
            if target is None:
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")

    @staticmethod
    def _load_artifact_files(artifact_dir: Path) -> Dict[str, str]:
        files: Dict[str, str] = {}
        if not artifact_dir.exists():
            return files
        for item in sorted(artifact_dir.rglob("*")):
            if not item.is_file():
                continue
            rel = item.relative_to(artifact_dir).as_posix()
            if rel.startswith(".avc_previews/"):
                continue
            name = item.name
            suffix = item.suffix.lower()
            if suffix in {".html", ".css", ".js", ".md"}:
                files[rel] = item.read_text(encoding="utf-8", errors="ignore")
            elif suffix == ".json" and name not in EXCLUDED_METADATA_JSONS and not name.endswith("_dryrun.json"):
                files[rel] = item.read_text(encoding="utf-8", errors="ignore")
        return files

    @staticmethod
    def _package_bundle(artifact_dir: Path) -> Path:
        bundle_path = artifact_dir / "bundle.zip"
        with zipfile.ZipFile(bundle_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for item in sorted(artifact_dir.rglob("*")):
                if not item.is_file():
                    continue
                if item == bundle_path:
                    continue
                rel = item.relative_to(artifact_dir).as_posix()
                if rel.startswith(".avc_previews/"):
                    continue
                name = item.name
                suffix = item.suffix.lower()
                if suffix in PAGE_ASSET_SUFFIXES or suffix in {".html", ".htm", ".md"} or (
                    suffix == ".json"
                    and name not in EXCLUDED_METADATA_JSONS
                    and not name.endswith("_dryrun.json")
                ):
                    zf.write(item, arcname=item.relative_to(artifact_dir).as_posix())
        return bundle_path

    @staticmethod
    def _load_spec(venture: VentureRecord, artifact_dir: Path) -> ProductSpec:
        if venture.spec:
            return ProductSpec.model_validate(venture.spec)
        spec_path = artifact_dir / "spec.json"
        if spec_path.exists():
            return ProductSpec.model_validate_json(spec_path.read_text(encoding="utf-8"))
        return ProductSpec(
            product_name=venture.title,
            tagline=str(venture.metadata.get("tagline") or venture.thesis or venture.title),
            price_cents=venture.price_cents or 1200,
            # No fabricated buyer/audience/acceptance filler: a missing spec
            # stays explicitly unknown so the Batch 3 gate blocks building.
            target_audience="",
            features=list(venture.metadata.get("features") or []),
            file_layout=["index.html", "styles.css", "app.js", "data.js", "guide.md", "README.md"],
            acceptance_criteria=[],
            architecture_notes="",
        )

    def build(self, venture: VentureRecord, playbook_text: str = "") -> VentureRecord:
        venture.status = VentureStatus.BUILDING
        artifact_dir = self.state_store.venture_artifact_dir(venture.venture_id)
        venture.artifact_dir = str(artifact_dir)

        spec = prepare_gated_spec(venture, self.builder, artifact_dir, playbook_text=playbook_text)
        blueprint = self.builder.build_digital_product(
            title=venture.title,
            thesis=venture.thesis,
            price_cents=build_price(venture, 1200),
            playbook_text=playbook_text + spec_review_guidance(venture),
            spec=spec,
        )
        growth_kit = self.growth.create_growth_kit(
            title=blueprint.product_name,
            thesis=venture.thesis,
            venture_type=self.venture_type,
        )

        index_path = artifact_dir / "index.html"
        guide_path = artifact_dir / "guide.md"
        readme_path = artifact_dir / "README.md"
        growth_path = artifact_dir / "growth_kit.json"

        index_path.write_text(blueprint.html_tool, encoding="utf-8")
        guide_path.write_text(blueprint.guide_markdown, encoding="utf-8")
        readme_path.write_text(blueprint.readme_markdown, encoding="utf-8")
        growth_path.write_text(growth_kit.model_dump_json(indent=2) + "\n", encoding="utf-8")

        bundle_path = self._package_bundle(artifact_dir)

        venture.title = blueprint.product_name
        venture.price_cents = final_price(venture, blueprint.price_cents)
        venture.bundle_path = str(bundle_path)
        venture.status = VentureStatus.QA_REVIEW
        venture.metadata["tagline"] = blueprint.tagline
        venture.metadata["sales_copy"] = growth_kit.sales_copy
        venture.metadata["seo_title"] = growth_kit.seo_title
        venture.metadata["keywords"] = growth_kit.keywords
        venture.metadata["social_posts"] = growth_kit.social_posts
        venture.updated_at = utc_now()
        return venture

    def run_spec_phase(self, venture: VentureRecord, playbook_text: str = "") -> VentureRecord:
        artifact_dir = self.state_store.venture_artifact_dir(venture.venture_id)
        venture.artifact_dir = str(artifact_dir)

        promised_caps = list(
            ((venture.metadata.get("demand_evidence") or {}).get("product_fit") or {}).get("capabilities") or []
        )
        spec = self.builder.create_product_spec(
            title=venture.title,
            thesis=venture.thesis,
            price_cents=build_price(venture, 1200),
            playbook_text=playbook_text,
            # the "toolkit" instructions would turn every free choice into an office tool
            venture_type=VentureType.WILDCARD_EXPERIMENT if is_free_choice(venture.metadata) else self.venture_type,
            promised_capabilities=promised_caps,
            supporting_evidence_ids=evidence_ids_of(venture),
            target_audience=str(venture.metadata.get("target_audience") or ""),
        )
        if promised_caps:
            spec.promised_capabilities = promised_caps
        spec.price_cents = final_price(venture, spec.price_cents)
        if is_free_choice(venture.metadata):  # the pick already says who it is for and what it does
            spec.buyer = spec.buyer or str(venture.metadata.get("target_audience") or "")
            spec.features += [c for c in promised_caps if not any(_capability_matches(c, f) for f in spec.features)]
            spec.acceptance_criteria = spec.acceptance_criteria or [
                t.expected_result for t in spec.capability_acceptance_tests]
        (artifact_dir / "spec.json").write_text(spec.model_dump_json(indent=2) + "\n", encoding="utf-8")

        venture.spec = spec.model_dump(mode="json")
        record_spec_gaps(venture, spec)
        venture.title = spec.product_name
        if not venture.slug:
            venture.slug = slugify_title(spec.product_name, venture.venture_id)
        venture.price_cents = spec.price_cents
        venture.metadata["tagline"] = spec.tagline
        venture.metadata["features"] = list(spec.features)
        venture.metadata["demo_limits"] = list(spec.demo_limits)
        venture.status = VentureStatus.BUILDING
        venture.phase = VenturePhase.BUILD_CORE
        venture.phase_sprint_count += 1
        venture.updated_at = utc_now()
        return venture

    def validate_core(self, artifact_dir: Path) -> Any:
        return validate_artifact_dir(
            artifact_dir,
            require_docs=False,
            enable_playwright=self.enable_playwright,
            sandbox=self.sandbox,
        )

    def run_build_core_phase(self, venture: VentureRecord, playbook_text: str = "") -> VentureRecord:
        artifact_dir = self.state_store.venture_artifact_dir(venture.venture_id)
        venture.artifact_dir = str(artifact_dir)
        spec = enforce_spec_gate(venture, self._load_spec(venture, artifact_dir))

        if self.enable_iterative_builder:
            from avc.builder_loop import IterativeBuilderLoop

            loop_res = IterativeBuilderLoop(
                llm=self.builder.llm,
                max_steps=self.builder_max_steps,
                enable_playwright=self.enable_playwright,
                sandbox=self.sandbox,
                venture_type=self.venture_type.value,
                require_playwright=self.require_playwright,
                context_budget_tokens=self.builder_context_budget_tokens,
            ).run(
                artifact_dir=artifact_dir,
                spec=spec,
                thesis=venture.thesis,
                playbook_text=playbook_text,
                require_persistence=True,
                require_export=True,
            )
            venture.metadata["builder_loop"] = loop_res

        if not (artifact_dir / "index.html").is_file():
            code = self.builder.build_core_files(
                spec=spec,
                thesis=venture.thesis,
                playbook_text=playbook_text,
            )
            self._write_files_safely(artifact_dir, code.files)

        validation = self.validate_core(artifact_dir)
        venture.metadata["validation_metrics"] = validation.metrics
        venture.metadata["core_validation_errors"] = validation.errors

        venture.status = VentureStatus.BUILDING
        venture.phase = VenturePhase.BUILD_POLISH
        venture.phase_sprint_count += 1
        venture.updated_at = utc_now()
        return venture

    def run_build_polish_phase(self, venture: VentureRecord) -> VentureRecord:
        artifact_dir = self.state_store.venture_artifact_dir(venture.venture_id)
        venture.artifact_dir = str(artifact_dir)
        spec = enforce_spec_gate(venture, self._load_spec(venture, artifact_dir))
        existing_files = self._load_artifact_files(artifact_dir)
        failures = core_failures(self, artifact_dir, spec)
        validation_summary = json.dumps({"metrics": venture.metadata.get("validation_metrics", {}), "errors": failures})

        polish = self.builder.polish_and_package(
            spec=spec,
            existing_files=existing_files,
            validation_summary=validation_summary,
        )
        if polish.updated_files:
            venture.metadata["polish_undone"] = keep_if_no_worse(
                artifact_dir, lambda: self._write_files_safely(artifact_dir, polish.updated_files),
                lambda: core_failures(self, artifact_dir, spec), failures)
        (artifact_dir / "guide.md").write_text(polish.guide_markdown, encoding="utf-8")
        (artifact_dir / "README.md").write_text(polish.readme_markdown, encoding="utf-8")

        bundle_path = self._package_bundle(artifact_dir)
        venture.bundle_path = str(bundle_path)
        venture.status = VentureStatus.BUILDING
        venture.phase = VenturePhase.LAUNCH_PAGE
        venture.phase_sprint_count += 1
        venture.updated_at = utc_now()
        return venture

    def run_launch_prep_phase(self, venture: VentureRecord) -> VentureRecord:
        artifact_dir = self.state_store.venture_artifact_dir(venture.venture_id)
        venture.artifact_dir = str(artifact_dir)

        growth_kit = self.growth.create_growth_kit(
            title=venture.title,
            thesis=venture.thesis,
            venture_type=self.venture_type,
        )
        (artifact_dir / "growth_kit.json").write_text(
            growth_kit.model_dump_json(indent=2) + "\n",
            encoding="utf-8",
        )

        bundle_path = self._package_bundle(artifact_dir)
        venture.bundle_path = str(bundle_path)
        venture.metadata["sales_copy"] = growth_kit.sales_copy
        venture.metadata["seo_title"] = growth_kit.seo_title
        venture.metadata["keywords"] = growth_kit.keywords
        venture.metadata["social_posts"] = growth_kit.social_posts
        venture.status = VentureStatus.QA_REVIEW
        venture.phase_sprint_count += 1
        venture.updated_at = utc_now()
        return venture

    def repair(
        self,
        venture: VentureRecord,
        *,
        static_errors: List[str],
        qa_feedback: str,
        blocking_issues: List[str],
    ) -> VentureRecord:
        artifact_dir = self.state_store.venture_artifact_dir(venture.venture_id)
        venture.artifact_dir = str(artifact_dir)
        existing_files = self._load_artifact_files(artifact_dir)

        patch = self.builder.repair_digital_product(
            title=venture.title,
            thesis=venture.thesis,
            existing_files=existing_files,
            static_errors=static_errors,
            qa_feedback=qa_feedback,
            blocking_issues=blocking_issues,
            spec=venture.spec if isinstance(venture.spec, dict) else None,
        )
        if patch.updated_files:
            self._write_files_safely(artifact_dir, patch.updated_files)
        if patch.guide_markdown:
            (artifact_dir / "guide.md").write_text(patch.guide_markdown, encoding="utf-8")
        if patch.readme_markdown:
            (artifact_dir / "README.md").write_text(patch.readme_markdown, encoding="utf-8")

        bundle_exists = bool(venture.bundle_path and Path(venture.bundle_path).exists())
        if (
            bundle_exists
            or venture.phase in (VenturePhase.LAUNCH_PAGE, VenturePhase.POST_LAUNCH)
            or venture.status == VentureStatus.QA_REVIEW
        ):
            bundle_path = self._package_bundle(artifact_dir)
            venture.bundle_path = str(bundle_path)

        history = list(venture.metadata.get("repair_history") or [])
        history.append(
            {
                "summary": patch.summary,
                "static_errors": list(static_errors),
                "qa_feedback": qa_feedback,
                "blocking_issues": list(blocking_issues),
                "timestamp": utc_now().isoformat(),
            }
        )
        venture.metadata["repair_history"] = history
        venture.updated_at = utc_now()
        return venture

    def static_validate(self, venture: VentureRecord) -> Tuple[bool, List[str]]:
        if venture.bundle_path and Path(venture.bundle_path).exists():
            result = validate_bundle_zip(
                Path(venture.bundle_path),
                enable_playwright=self.enable_playwright,
                require_playwright=self.require_playwright,
                sandbox=self.sandbox,
            )
            venture.metadata["validation_metrics"] = result.metrics
            venture.metadata["validation_summary"] = {
                "outcome": result.outcome.value,
                "mandatory_passed": result.mandatory_passed,
                "checks": [c.model_dump(mode="json") for c in result.checks],
            }
            return result.passed, result.errors

        if venture.artifact_dir and Path(venture.artifact_dir).exists():
            require_docs = venture.status == VentureStatus.QA_REVIEW or venture.phase in (
                VenturePhase.LAUNCH_PAGE,
                VenturePhase.POST_LAUNCH,
            )
            result = validate_artifact_dir(
                Path(venture.artifact_dir),
                require_docs=require_docs,
                enable_playwright=self.enable_playwright,
                require_playwright=self.require_playwright,
                sandbox=self.sandbox,
            )
            venture.metadata["validation_metrics"] = result.metrics
            venture.metadata["validation_summary"] = {
                "outcome": result.outcome.value,
                "mandatory_passed": result.mandatory_passed,
                "checks": [c.model_dump(mode="json") for c in result.checks],
            }
            return result.passed, result.errors

        return False, ["Missing bundle_path and artifact_dir."]

    def publish(self, venture: VentureRecord) -> VentureRecord:
        artifact_dir = self.state_store.venture_artifact_dir(venture.venture_id)
        venture.artifact_dir = str(artifact_dir)

        page_key = venture.slug or slugify_title(venture.title, venture.venture_id)
        venture.slug = page_key
        if is_free_tool(venture.metadata):  # no checkout, no paid-offer copy, no promo posts
            venture.demo_url = venture.published_url = deploy_free_tool_page(
                docs_dir=self.state_store.docs_dir,
                venture_id=venture.venture_id,
                title=venture.title,
                tagline=str(venture.metadata.get("tagline") or venture.thesis or venture.title),
                features=list(venture.metadata.get("features") or []),
                artifact_dir=artifact_dir,
                bundle_path=self._package_bundle(artifact_dir),
                slug=page_key,
                github_repo_slug=self.github_repo_slug,
                storefront_base_url=self.storefront_base_url,
                hide_internal_nav=self.hide_internal_nav,
            )
            venture.dry_run = self.publisher.dry_run
            venture.phase, venture.status = VenturePhase.POST_LAUNCH, VentureStatus.PUBLISHED
            venture.updated_at = utc_now()
            return venture
        expected_landing_url = _compute_demo_url(
            self.github_repo_slug,
            page_key,
            storefront_base_url=self.storefront_base_url,
        )

        sales_copy = str(venture.metadata.get("sales_copy") or venture.thesis)
        if isinstance(self.publisher, (PolarPublisher, StripePublisher)):
            ext_id, url = self.publisher.create_product(
                venture,
                sales_copy=sales_copy,
                redirect_url=expected_landing_url,
            )
        else:
            ext_id, url = self.publisher.create_product(venture, sales_copy=sales_copy)
        venture.external_id = ext_id
        venture.published_url = url
        venture.dry_run = self.publisher.dry_run
        # Batch 6: unset displayed price adopts the actual checkout price;
        # a landing must never display $0 against a paid checkout.
        _recorded = recorded_checkout_price(venture.metadata)
        if venture.price_cents <= 0 and _recorded:
            venture.price_cents = _recorded

        tagline = str(venture.metadata.get("tagline") or venture.thesis or venture.title)
        seo_title = str(venture.metadata.get("seo_title") or venture.title)
        keywords = list(venture.metadata.get("keywords") or [])
        features = list(
            venture.metadata.get("features")
            or (venture.spec.get("features") if isinstance(venture.spec, dict) else [])
            or []
        )
        demo_limits = list(
            venture.metadata.get("demo_limits")
            or (venture.spec.get("demo_limits") if isinstance(venture.spec, dict) else [])
            or []
        )

        preview_image = ""
        preview_src = artifact_dir / ".avc_previews" / "preview_desktop.png"
        if preview_src.is_file():
            dest_dir = self.state_store.docs_dir / "products" / page_key
            dest_dir.mkdir(parents=True, exist_ok=True)
            shutil.copy2(preview_src, dest_dir / "preview_desktop.png")
            preview_image = "./preview_desktop.png"

        _, demo_url = deploy_product_landing_page(
            docs_dir=self.state_store.docs_dir,
            venture_id=venture.venture_id,
            title=venture.title,
            tagline=tagline,
            sales_copy=sales_copy,
            seo_title=seo_title,
            keywords=keywords,
            price_cents=venture.price_cents,
            checkout_url=url,
            artifact_dir=artifact_dir,
            github_repo_slug=self.github_repo_slug,
            features=features,
            slug=page_key,
            storefront_base_url=self.storefront_base_url,
            demo_limits=demo_limits,
            hide_internal_nav=self.hide_internal_nav,
            preview_image=preview_image,
            email_capture_endpoint=self.email_capture_endpoint,
            checkout_price_cents=recorded_checkout_price(venture.metadata),
        )
        venture.demo_url = demo_url

        spec_obj = ProductSpec.model_validate(venture.spec) if isinstance(venture.spec, dict) and venture.spec else None
        growth_obj = GrowthKit(
            seo_title=seo_title,
            sales_copy=sales_copy,
            social_posts=[],
            keywords=keywords,
        )
        launch_kit_path = build_launch_kit(
            artifact_dir,
            title=venture.title,
            thesis=venture.thesis,
            checkout_url=url,
            landing_url=demo_url,
            growth_kit=growth_obj,
            spec=spec_obj,
            demo_limits=demo_limits,
            venture_id=venture.venture_id,
        )
        guide_paths = deploy_seo_guides(
            docs_dir=self.state_store.docs_dir,
            slug=page_key,
            title=venture.title,
            thesis=venture.thesis,
            landing_url=demo_url,
            demo_url=f"{demo_url.rstrip('/')}/demo/" if demo_url else "",
            checkout_url=url,
            spec=spec_obj,
            growth_kit=growth_obj,
        )
        rebuild_seo_sitemap(
            self.state_store.docs_dir,
            self.github_repo_slug,
            storefront_base_url=self.storefront_base_url,
        )
        venture.metadata["launch_kit_path"] = str(launch_kit_path)
        venture.metadata["seo_guides"] = [str(p) for p in guide_paths]
        indexnow_urls = [demo_url] + [
            f"{demo_url.rstrip('/')}/guides/{p.name}" for p in guide_paths
        ] if demo_url else []
        venture.metadata["indexnow"] = ping_indexnow(
            urls=indexnow_urls,
            artifact_dir=artifact_dir,
            dry_run=self.publisher.dry_run,
        )

        tutorial_markdown = build_technical_tutorial_markdown(
            title=venture.title,
            thesis=venture.thesis,
            landing_url=demo_url,
            demo_url=f"{demo_url.rstrip('/')}/demo/" if demo_url else "",
            checkout_url=url,
            spec=spec_obj,
            growth_kit=growth_obj,
        )
        promo_summary = self.promo_publisher.run_promo_campaign(
            venture_id=venture.venture_id,
            title=venture.title,
            tagline=tagline,
            sales_copy=sales_copy,
            keywords=keywords,
            demo_url=demo_url,
            checkout_url=url,
            artifact_dir=artifact_dir,
            body_markdown=tutorial_markdown,
        )
        venture.metadata["promo_posts"] = promo_summary
        # Batch 6 channel strategy: generated kit/guides/promo drafts are
        # not published campaigns; performance stays unverified until
        # funnel events attribute qualified traffic/purchases/revenue.
        venture.metadata["channel_strategy"] = strategy_to_metadata(
            build_channel_strategy(
                venture_id=venture.venture_id, title=venture.title,
                thesis=venture.thesis, landing_url=demo_url,
                checkout_url=url,
                buyer=(spec_obj.buyer or spec_obj.target_audience) if spec_obj else "",
                distribution_channel=spec_obj.distribution_channel if spec_obj else "",
                keywords=keywords, promo_summary=promo_summary,
                seo_guide_paths=[str(p) for p in guide_paths],
                muse_channel_signals=list(
                    venture.metadata.get("muse_channel_signals") or []),
            ))
        venture.metadata["marketing_status"] = marketing_status_for(
            strategy_from_metadata(venture.metadata.get("channel_strategy")))

        promo_short_info = promo_summary.get("promo_short") or {}
        spec_path = str(promo_short_info.get("spec_path") or "")
        rendered_via_modal = False
        if (
            spec_path
            and self.modal_client is not None
            and getattr(self.modal_client, "is_configured", False)
            and not self.publisher.dry_run
        ):
            out_mp4 = Path(str(promo_short_info.get("output_mp4") or (artifact_dir / "promo_short.mp4")))
            demo_webm = artifact_dir / ".avc_previews" / "demo.webm"
            try:
                mres = self.modal_client.render_promo_video(
                    venture_id=venture.venture_id,
                    spec_path=Path(spec_path),
                    output_mp4=out_mp4,
                    demo_video_path=demo_webm if demo_webm.is_file() else None,
                )
                venture.metadata["modal_promo_render"] = mres
                if out_mp4.is_file() and out_mp4.stat().st_size > 0:
                    rendered_via_modal = True
                    if (
                        self.youtube_publisher is not None
                        and not getattr(self.youtube_publisher, "dry_run", True)
                        and bool(getattr(self.youtube_publisher, "refresh_token", ""))
                    ):
                        _, yt_url = self.youtube_publisher.upload_video(venture, out_mp4)
                        venture.metadata["promo_youtube_url"] = yt_url
            except Exception as exc:  # noqa: BLE001
                venture.metadata["modal_promo_error"] = str(exc)[:300]

        if spec_path and not rendered_via_modal:
            existing_jobs = self.state_store.load_gpu_queue()
            already_queued = any(
                j.venture_id == venture.venture_id and j.spec_path == spec_path
                for j in existing_jobs
            )
            if not already_queued:
                job = GPUJob(
                    job_id=f"gpu_{uuid.uuid4().hex[:8]}",
                    venture_id=venture.venture_id,
                    job_type="short_video_render",
                    status=GPUJobStatus.QUEUED,
                    spec_path=spec_path,
                    output_path=str(promo_short_info.get("output_mp4") or ""),
                    estimated_cu=float(promo_short_info.get("estimated_cu") or 0.25),
                )
                self.state_store.upsert_gpu_job(job)
                venture.metadata["promo_short_job_id"] = job.job_id

        venture.phase = VenturePhase.POST_LAUNCH
        venture.status = VentureStatus.PUBLISHED
        venture.updated_at = utc_now()
        return venture

    def sync_metrics(self, ventures: List[VentureRecord]) -> List[tuple[str, int, str, str]]:
        return self.publisher.sync_revenue(ventures)
