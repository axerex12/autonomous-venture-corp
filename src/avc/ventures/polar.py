"""Polar.sh Merchant-of-Record publisher with downloadable bundle.zip fulfillment."""

from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import httpx

from avc.checkout_integrity import (
    SHOP_REFUSED,
    CheckoutPriceMismatchError,
    CheckoutRefusedError,
    assert_no_recorded_price_mismatch,
    extract_provider_price_cents,
    recorded_checkout_price,
    stamp_checkout_offer,
)
from avc.models import PublishState, RevenueSyncReport, VentureRecord, VentureType
from avc.publishing import PublishStateStore
from avc.ventures.micro_saas_honesty import (
    BillingMismatchError,
    clear_checkout_billing_stamp,
    normalize_billing_interval,
    stamp_checkout_billing,
    polar_recurring_fields,
    verify_billing_payload,
)


def _accepted(resp: httpx.Response) -> httpx.Response:
    """The answer, or Polar's own words on what is wrong: the owner can only fix what they can read."""
    if 400 <= resp.status_code < 500 and resp.status_code != 429:
        try:
            detail = resp.json().get("detail") or resp.json().get("error") or ""
        except (ValueError, AttributeError):
            detail = ""
        if isinstance(detail, list):
            detail = "; ".join(f"{'.'.join(map(str, d.get('loc') or []))}: {d.get('msg')}" for d in detail if isinstance(d, dict))
        raise CheckoutRefusedError(
            f"{SHOP_REFUSED} {resp.request.url.path} ({resp.status_code}): {str(detail)[:400] or 'no reason given'}")
    return resp.raise_for_status()


def _product_name(title: str) -> str:
    """Polar takes at most 64 characters."""
    return title if len(title) <= 64 else title[:65].rsplit(" ", 1)[0][:64].rstrip(" ,:;-–—|&(")


class PolarPublisher:
    """Polar.sh Products + Downloadable File Benefits + Checkout Links client."""

    def __init__(
        self,
        *,
        access_token: str,
        dry_run: bool = True,
        currency: str = "usd",
        base_url: str = "https://api.polar.sh/v1",
        api_version: str = "2026-10",
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.access_token = access_token.strip()
        self.dry_run = dry_run
        self.currency = (currency or "usd").strip().lower()
        self.base_url = (base_url or "https://api.polar.sh/v1").rstrip("/")
        self.api_version = (api_version or "2026-10").strip()
        self.transport = transport
        self.last_sync_report: Optional[RevenueSyncReport] = None

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.access_token}",
            "Content-Type": "application/json",
            "Polar-Version": self.api_version,
        }

    @staticmethod
    def _resolve_deliverable(venture: VentureRecord) -> Optional[Path]:
        if venture.bundle_path:
            bp = Path(venture.bundle_path)
            if bp.is_file() and bp.stat().st_size > 0:
                return bp
        if venture.artifact_dir:
            fallback = Path(venture.artifact_dir) / "bundle.zip"
            if fallback.is_file() and fallback.stat().st_size > 0:
                return fallback
        return None

    def _upload_file(
        self,
        client: httpx.Client,
        file_path: Path,
    ) -> str:
        data = file_path.read_bytes()
        size = len(data)
        sha256_b64 = base64.b64encode(hashlib.sha256(data).digest()).decode("ascii")

        create_resp = client.post(
            f"{self.base_url}/files/",
            headers=self._headers(),
            json={
                "name": file_path.name,
                "mime_type": "application/zip" if file_path.suffix.lower() == ".zip" else "application/octet-stream",
                "size": size,
                "service": "downloadable",
                "checksum_sha256_base64": sha256_b64,
                "upload": {
                    "parts": [
                        {
                            "number": 1,
                            "chunk_start": 0,
                            "chunk_end": size,
                            "checksum_sha256_base64": sha256_b64,
                        }
                    ]
                },
            },
        )
        _accepted(create_resp)
        file_payload = create_resp.json()
        file_id = str(file_payload["id"])
        upload_obj = file_payload.get("upload") or {}
        parts = upload_obj.get("parts") or []

        uploaded_parts: List[Dict[str, Any]] = []
        for part in parts:
            start = int(part.get("chunk_start", 0))
            end = int(part.get("chunk_end", size))
            chunk = data[start:end]
            chunk_sha = base64.b64encode(hashlib.sha256(chunk).digest()).decode("ascii")
            put_headers = dict(part.get("headers") or {})
            put_resp = client.put(str(part["url"]), headers=put_headers, content=chunk)
            if put_resp.is_error:  # its address is a signed key: keep it out of error texts, which reach public records
                raise RuntimeError(f"Polar's file storage answered {put_resp.status_code}")
            etag = str(put_resp.headers.get("ETag") or put_resp.headers.get("etag") or "").strip('"')
            uploaded_parts.append(
                {
                    "number": int(part.get("number", 1)),
                    "checksum_etag": etag,
                    "checksum_sha256_base64": chunk_sha,
                }
            )

        complete_body: Dict[str, Any] = {"parts": uploaded_parts}
        if upload_obj.get("id") is not None:
            complete_body["id"] = upload_obj["id"]
        if upload_obj.get("path") is not None:
            complete_body["path"] = upload_obj["path"]

        done_resp = client.post(
            f"{self.base_url}/files/{file_id}/uploaded",
            headers=self._headers(),
            json=complete_body,
        )
        _accepted(done_resp)
        return file_id

    def _create_benefit(
        self,
        client: httpx.Client,
        venture: VentureRecord,
        file_id: str,
    ) -> str:
        benefit_desc = f"Full Kit download for {venture.title}"[:42]
        benefit_resp = client.post(
            f"{self.base_url}/benefits/",
            headers=self._headers(),
            json={
                "type": "downloadables",
                "description": benefit_desc,
                "properties": {"files": [file_id]},
            },
        )
        _accepted(benefit_resp)
        return str(benefit_resp.json()["id"])

    def _detect_existing_product(self, client: httpx.Client, venture_id: str, *, max_pages: int = 20) -> str:
        """Look up an already-created Polar product matching metadata.venture_id on recovery."""
        try:
            for page in range(1, max_pages + 1):
                resp = client.get(
                    f"{self.base_url}/products/",
                    headers=self._headers(),
                    params={"limit": "50", "page": str(page)},
                )
                if resp.status_code != 200:
                    return ""
                payload = resp.json()
                items = (
                    payload.get("items")
                    if isinstance(payload, dict) and "items" in payload
                    else (payload.get("data", []) if isinstance(payload, dict) else [])
                )
                if not items:
                    break
                for item in items:
                    if not isinstance(item, dict):
                        continue
                    meta = item.get("metadata") or {}
                    if str(meta.get("venture_id") or "") == venture_id and item.get("id"):
                        return str(item["id"])
                pagination = payload.get("pagination") if isinstance(payload, dict) else None
                if isinstance(pagination, dict) and pagination.get("max_page") is not None:
                    if page >= int(pagination["max_page"]):
                        break
                elif len(items) < 50:
                    break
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
        """Create Polar product, attach downloadable bundle.zip benefit, and return (product_id, checkout_url)."""
        unit_amount = max(50, int(venture.price_cents or 1200))
        # Batch 6: an existing checkout charges its recorded price forever;
        # editing displayed price_cents against it is refused, not published.
        assert_no_recorded_price_mismatch(
            venture.metadata, unit_amount_cents=unit_amount, provider="polar")
        # Batch 5: billing_interval must be honoured by the Polar product.
        # Micro-SaaS without a valid interval blocks instead of defaulting to
        # a silent one-time product; other types only opt in via metadata.
        billing_interval = ""
        if venture.venture_type == VentureType.MICRO_SAAS or venture.metadata.get("billing_interval"):
            billing_interval = normalize_billing_interval(venture.metadata.get("billing_interval"))
            recorded = venture.metadata.get("checkout_billing_interval")
            if recorded and normalize_billing_interval(recorded) != billing_interval:
                raise BillingMismatchError(
                    f"Recorded checkout billing {recorded!r} != billing_interval "
                    f"{billing_interval!r}; refusing to publish a mismatched checkout.")
        deliverable = self._resolve_deliverable(venture)
        clean_redirect = (redirect_url or "").strip()

        checkout_payload: Dict[str, Any] = {
            "payment_processor": "stripe",
            "label": f"Buy {venture.title}"[:100],
        }
        if clean_redirect.startswith("https://"):
            # The way back before paying. No success_url: it would send the buyer from Polar's confirmation page, which
            # holds the download, to a sales page that says "Buy".
            checkout_payload["return_url"] = clean_redirect

        product_payload: Dict[str, Any] = {
            "name": _product_name(venture.title),
            "description": sales_copy[:2000],
            "metadata": {"venture_id": venture.venture_id,
                         **({"billing_interval": billing_interval,
                             **({"delivery_model": str(venture.metadata["delivery_model"])}
                                if venture.metadata.get("delivery_model") else {})}  # Polar refuses empty values
                            if billing_interval else {})},
            **(polar_recurring_fields(billing_interval) if billing_interval else {}),
            "prices": [
                {
                    "amount_type": "fixed",
                    "price_amount": unit_amount,
                    "price_currency": self.currency,
                }
            ],
        }

        if billing_interval:
            # Pre-flight payload check only: no verified stamp until the
            # dry-run audit is written or the live product response passes.
            clear_checkout_billing_stamp(venture.metadata)
            errors = verify_billing_payload("polar", billing_interval, product_payload)
            if errors:
                raise BillingMismatchError("; ".join(errors))

        if self.dry_run:
            artifact_dir = Path(venture.artifact_dir)
            artifact_dir.mkdir(parents=True, exist_ok=True)
            audit_payload: Dict[str, Any] = {
                "file": (
                    {
                        "name": deliverable.name,
                        "size": deliverable.stat().st_size,
                        "mime_type": "application/zip",
                    }
                    if deliverable is not None
                    else None
                ),
                "benefit": {
                    "type": "downloadables",
                    "description": f"Full Kit download for {venture.title}"[:42],
                },
                "product": product_payload,
                "checkout_link": checkout_payload,
            }
            audit_path = artifact_dir / "polar_dryrun.json"
            audit_path.write_text(json.dumps(audit_payload, indent=2) + "\n", encoding="utf-8")
            if billing_interval:
                errors = verify_billing_payload(
                    "polar", billing_interval, audit_payload["product"])
                if errors:
                    raise BillingMismatchError("; ".join(errors))
                stamp_checkout_billing(venture.metadata, "polar", billing_interval)
            dry_url = f"https://buy.polar.sh/dry-run/{venture.venture_id}"
            stamp_checkout_offer(
                venture.metadata, provider="polar",
                product_id=f"polar_dry_{venture.venture_id}", checkout_url=dry_url,
                price_cents=unit_amount, currency=self.currency,
                verified=True, source="dry_run_audit")
            return f"polar_dry_{venture.venture_id}", dry_url

        if not self.access_token:
            raise ValueError("POLAR_ACCESS_TOKEN is required when dry_run=False.")
        if venture.venture_type in (VentureType.DIGITAL_PRODUCT, VentureType.MICRO_SAAS) \
                and deliverable is None:
            raise ValueError(
                f"Refusing live Polar publish for {venture.venture_id}: missing non-empty bundle.zip deliverable."
            )

        state_store = PublishStateStore(venture.artifact_dir, venture.venture_id, "polar")
        checkpoint = state_store.load(dry_run=False)

        def _verify_live_product(client: httpx.Client, product_id: str) -> None:
            """Fail closed: resume/existing/published price AND billing are
            verified against the live product, never assumed from a prior
            stamp or request payload. Non-200, missing price evidence, or
            price != displayed unit_amount blocks; verified stamp only on
            live confirmation."""
            got = client.get(f"{self.base_url}/products/{product_id}",
                             headers=self._headers())
            if got.status_code != 200:
                raise CheckoutPriceMismatchError(
                    f"Polar product {product_id} lookup returned "
                    f"{got.status_code}; checkout price unverified, refusing.")
            payload = got.json()
            live_price = extract_provider_price_cents("polar", payload)
            if live_price is None:
                raise CheckoutPriceMismatchError(
                    f"Polar product {product_id} response carries no "
                    "verifiable checkout price; refusing to stamp verified.")
            if live_price != unit_amount:
                raise CheckoutPriceMismatchError(
                    f"Polar checkout price {live_price}c != displayed "
                    f"price {unit_amount}c; refusing to publish.")
            if billing_interval:
                errors = verify_billing_payload("polar", billing_interval, payload)
                if errors:
                    raise BillingMismatchError("; ".join(errors))
                stamp_checkout_billing(venture.metadata, "polar", billing_interval)
            venture.metadata["_checkout_price_response_verified"] = True

        if (
            checkpoint.state == PublishState.PUBLISHED
            and not checkpoint.dry_run
            and checkpoint.product_id
            and checkpoint.checkout_url
        ):
            with httpx.Client(timeout=60.0, transport=self.transport) as client:
                _verify_live_product(client, checkpoint.product_id)
            _verified = venture.metadata.pop(
                "_checkout_price_response_verified", None)
            stamp_checkout_offer(
                venture.metadata, provider="polar",
                product_id=checkpoint.product_id,
                checkout_url=checkpoint.checkout_url,
                price_cents=unit_amount, currency=self.currency,
                verified=bool(_verified), source="live_lookup")
            return checkpoint.product_id, checkpoint.checkout_url

        digest = hashlib.sha256(deliverable.read_bytes()).hexdigest() if deliverable is not None else ""
        if checkpoint.bundle_sha256 not in ("", digest):  # repaired since the last try: sell the file as it is now
            checkpoint.file_id = checkpoint.benefit_id = ""
            checkpoint.benefit_attached = False

        is_recovery = checkpoint.attempts > 0
        _product_preexisting = bool(checkpoint.product_id)
        checkpoint.attempts += 1
        checkpoint.dry_run = False
        state_store.save(checkpoint)

        try:
            with httpx.Client(timeout=60.0, transport=self.transport) as client:
                if deliverable is not None and not checkpoint.file_id:
                    file_id = self._upload_file(client, deliverable)
                    state_store.transition(checkpoint, PublishState.BUNDLE_UPLOADED, file_id=file_id,
                                           bundle_sha256=digest)

                if checkpoint.file_id and not checkpoint.benefit_id:
                    benefit_id = self._create_benefit(client, venture, checkpoint.file_id)
                    state_store.transition(checkpoint, PublishState.BENEFIT_CREATED, benefit_id=benefit_id)

                if not checkpoint.product_id:
                    existing_prod_id = (
                        self._detect_existing_product(client, venture.venture_id) if is_recovery else ""
                    )
                    if existing_prod_id:
                        product_id = existing_prod_id
                        _product_preexisting = True
                        _verify_live_product(client, product_id)
                    else:
                        prod_resp = client.post(
                            f"{self.base_url}/products/",
                            headers=self._headers(),
                            json=product_payload,
                        )
                        _accepted(prod_resp)
                        created = prod_resp.json()
                        _resp_price = extract_provider_price_cents("polar", created)
                        if _resp_price is not None and _resp_price != unit_amount:
                            raise CheckoutPriceMismatchError(
                                f"Polar checkout price {_resp_price}c != displayed "
                                f"price {unit_amount}c; refusing to publish.")
                        # Missing price in create response: stamp stays
                        # unverified (never live-confirmed); resume/
                        # published paths GET-verify fail-closed.
                        venture.metadata["_checkout_price_response_verified"] = \
                            _resp_price == unit_amount
                        if billing_interval:
                            # Missing recurring_interval in the live response
                            # is unverified billing, not implicit one-time.
                            errors = verify_billing_payload(
                                "polar", billing_interval, created)
                            if errors:
                                raise BillingMismatchError("; ".join(errors))
                            stamp_checkout_billing(
                                venture.metadata, "polar", billing_interval)
                        product_id = str(created["id"])
                    state_store.transition(checkpoint, PublishState.PRODUCT_CREATED, product_id=product_id)

                if _product_preexisting and checkpoint.product_id and \
                        venture.metadata.get(
                            "_checkout_price_response_verified") is not True:
                    _verify_live_product(client, checkpoint.product_id)

                if checkpoint.benefit_id and not checkpoint.benefit_attached:
                    attach_resp = client.post(
                        f"{self.base_url}/products/{checkpoint.product_id}/benefits",
                        headers=self._headers(),
                        json={"benefits": [checkpoint.benefit_id]},
                    )
                    _accepted(attach_resp)
                    state_store.transition(
                        checkpoint,
                        PublishState.BENEFIT_ATTACHED,
                        benefit_attached=True,
                    )

                if not checkpoint.checkout_url:
                    link_body = dict(checkout_payload)
                    link_body["products"] = [checkpoint.product_id]
                    link_resp = client.post(
                        f"{self.base_url}/checkout-links/",
                        headers=self._headers(),
                        json=link_body,
                    )
                    _accepted(link_resp)
                    link_data = link_resp.json()
                    checkout_id = str(link_data.get("id") or "")
                    checkout_url = str(link_data["url"])
                    state_store.transition(
                        checkpoint,
                        PublishState.CHECKOUT_CREATED,
                        checkout_id=checkout_id,
                        checkout_url=checkout_url,
                    )

                state_store.transition(checkpoint, PublishState.PUBLISHED)
                _verified = venture.metadata.pop(
                    "_checkout_price_response_verified", None)
                stamp_checkout_offer(
                    venture.metadata, provider="polar",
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
        """Safely archive an unpublished orphaned Polar product and reset its checkpoint."""
        state_store = PublishStateStore(venture.artifact_dir, venture.venture_id, "polar")
        checkpoint = state_store.load(dry_run=self.dry_run)
        if checkpoint.state == PublishState.PUBLISHED:
            return {"action": "none", "reason": "Venture is already published."}
        if self.dry_run:
            return {
                "action": "dry_run_plan",
                "would_archive_product_id": checkpoint.product_id or None,
                "state": checkpoint.state.value,
            }
        archived = False
        if checkpoint.product_id and self.access_token:
            with httpx.Client(timeout=30.0, transport=self.transport) as client:
                resp = client.patch(
                    f"{self.base_url}/products/{checkpoint.product_id}",
                    headers=self._headers(),
                    json={"is_archived": True},
                )
                resp.raise_for_status()
                archived = True
        state_store.transition(
            checkpoint,
            PublishState.NOT_STARTED,
            file_id="",
            benefit_id="",
            benefit_attached=False,
            product_id="",
            checkout_id="",
            checkout_url="",
        )
        return {"action": "cleaned", "archived_product": archived}

    def sync_revenue_with_report(
        self,
        ventures: List[VentureRecord],
        *,
        max_pages: int = 200,
    ) -> Tuple[List[tuple[str, int, str, str]], RevenueSyncReport]:
        """Poll all paid Polar orders across pages, deduplicating and excluding simulated orders."""
        report = RevenueSyncReport(provider="polar")
        if self.dry_run or not self.access_token:
            self.last_sync_report = report
            return [], report

        by_ext = {v.external_id: v for v in ventures if v.external_id}
        by_id = {v.venture_id: v for v in ventures}
        seen_order_ids: set[str] = set()
        results: List[tuple[str, int, str, str]] = []

        with httpx.Client(timeout=30.0, transport=self.transport) as client:
            for page in range(1, max(1, max_pages) + 1):
                resp = client.get(
                    f"{self.base_url}/orders/",
                    headers=self._headers(),
                    params={"status": "paid", "limit": "50", "page": str(page)},
                )
                resp.raise_for_status()
                report.pages_fetched += 1
                payload = resp.json()
                orders = (
                    payload.get("items")
                    if isinstance(payload, dict) and "items" in payload
                    else (payload.get("data", []) if isinstance(payload, dict) else [])
                )
                if not orders:
                    break

                for order in orders:
                    if not isinstance(order, dict):
                        continue
                    report.orders_scanned += 1
                    status = str(order.get("status") or "paid").lower()
                    if status not in ("paid", "completed"):
                        continue
                    order_id = str(order.get("id") or "")
                    if not order_id:
                        continue
                    if order_id in seen_order_ids:
                        report.duplicate_orders_skipped += 1
                        continue
                    seen_order_ids.add(order_id)

                    metadata = order.get("metadata") or {}
                    if order_id.startswith(("dry_", "sim_")) or metadata.get("simulated") is True:
                        report.simulated_orders_skipped += 1
                        continue

                    prod_id = str(order.get("product_id") or (order.get("product") or {}).get("id") or "")
                    venture_id = str(metadata.get("venture_id") or "")
                    venture = by_ext.get(prod_id) or by_id.get(venture_id)
                    # the first amount given, also when it is 0: a full discount brought in no money
                    amount = int(next((order[k] for k in ("net_amount", "subtotal_amount", "total_amount", "amount")
                                       if order.get(k) is not None), 0))
                    if venture and amount > 0:
                        currency = str(order.get("currency") or self.currency or "usd").strip().lower()
                        report.total_amount_by_currency[currency] = (
                            report.total_amount_by_currency.get(currency, 0) + amount
                        )
                        report.matched_orders += 1
                        results.append(
                            (
                                venture.venture_id,
                                amount,
                                f"Polar order {order_id} for {venture.title}",
                                f"polar_order_{order_id}",
                            )
                        )
                    else:
                        report.unmatched_orders += 1

                pagination = payload.get("pagination") if isinstance(payload, dict) else None
                if isinstance(pagination, dict) and pagination.get("max_page") is not None:
                    if page >= int(pagination["max_page"]):
                        break
                    if page == max_pages:
                        report.truncated = True
                elif len(orders) < 50:
                    break
                elif page == max_pages:
                    report.truncated = True

        self.last_sync_report = report
        return results, report

    def sync_revenue(self, ventures: List[VentureRecord]) -> List[tuple[str, int, str, str]]:
        """Poll paid Polar orders for revenue syncing."""
        results, _ = self.sync_revenue_with_report(ventures)
        return results
