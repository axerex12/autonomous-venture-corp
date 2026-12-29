"""Selling: the Polar shop, and the numbers that come back. Everything goes through `Outside`."""

from __future__ import annotations

import base64
import hashlib
import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, Optional

import httpx

from avc.book import WEBSITE, Book, Project
from avc.config import Settings
from avc.protected import DISPUTE_CENTS, Outside, Refused, fee

logger = logging.getLogger(__name__)


class Shop:
    def __init__(self, settings: Settings, outside: Outside) -> None:
        self.s, self.out = settings, outside
        self.base = settings.polar_api_base_url.rstrip("/")

    @property
    def can_sell(self) -> bool:
        """Not from GitHub Pages: its rules do not allow a shop there."""
        return self.out.dry_run or bool(self.s.polar_access_token and self.s.vault_ready and (self.s.moved or "sandbox" in self.base))

    def _polar(self, what: str, method: str, path: str, **kwargs: Any) -> Dict[str, Any]:
        headers = {"Authorization": f"Bearer {self.s.polar_access_token}", "Polar-Version": self.s.polar_api_version}
        return self.out.ask(what, method, self.base + path, headers=headers, **kwargs) or {}

    def _upload(self, name: str, data: bytes) -> str:
        checksum = base64.b64encode(hashlib.sha256(data).digest()).decode()
        part = {"number": 1, "chunk_start": 0, "chunk_end": len(data), "checksum_sha256_base64": checksum}
        made = self._polar("upload the product file", "POST", "/files/", json={
            "name": name, "mime_type": "application/zip", "size": len(data), "service": "downloadable",
            "checksum_sha256_base64": checksum, "upload": {"parts": [part]}})
        done = []
        for p in made["upload"]["parts"]:
            chunk = data[int(p.get("chunk_start", 0)):int(p.get("chunk_end", len(data)))]
            put = self.out.ask("store the product file", "PUT", p["url"], headers=dict(p.get("headers") or {}), content=chunk) or {}
            head = {k.lower(): v for k, v in (put.get("_headers") or {}).items()}
            done.append({"number": p.get("number", 1), "checksum_etag": str(head.get("etag", "")).strip('"'),
                         "checksum_sha256_base64": base64.b64encode(hashlib.sha256(chunk).digest()).decode()})
        self._polar("finish the upload", "POST", f"/files/{made['id']}/uploaded",
                    json={"id": made["upload"]["id"], "path": made["upload"]["path"], "parts": done})
        return str(made["id"])

    def put_on_sale(self, project: Project, zipped: bytes, page_url: str, save: Callable[[], None]) -> str:
        """Create or update the product in the shop and return its buy link. Each finished step is saved at once, so a
        try that stops halfway goes on from there and never makes a second product."""
        shop, cents = project.shop, project.price_cents
        if self.out.dry_run:
            self.out.would_have.append(f'put "{project.title}" on sale for ${cents / 100:.2f} ({len(zipped) // 1024} KB zip)')
            return f"https://buy.polar.sh/practice/{project.slug}"
        if not self.can_sell:
            raise Refused("The shop is not connected (POLAR_ACCESS_TOKEN or AVC_ARTIFACT_KEY is missing, or the website is still on GitHub Pages, where no shop is allowed).")

        def keep(**found: Any) -> None:
            shop.update(found)
            save()

        digest = hashlib.sha256(zipped).hexdigest()
        if shop.get("zip") != digest:
            keep(files=[self._upload(f"{project.slug}.zip", zipped), *shop.get("files", [])], zip=digest)
        if not shop.get("benefit"):
            made = self._polar("make the download", "POST", "/benefits/", json={
                "type": "downloadables", "description": f"{project.title} (download)"[:42], "properties": {"files": shop["files"]}})
            keep(benefit=made["id"], benefit_files=len(shop["files"]), attached=False)
        elif shop.get("benefit_files") != len(shop["files"]):  # the old files stay too: nobody loses what they paid for
            self._polar("add the new version to the download", "PATCH", f"/benefits/{shop['benefit']}",
                        json={"type": "downloadables", "properties": {"files": shop["files"]}})
            keep(benefit_files=len(shop["files"]))
        details = {"name": _shop_name(project.title), "description": project.text[:2000]}
        prices = [{"amount_type": "fixed", "price_amount": cents, "price_currency": self.s.polar_currency}]
        if not shop.get("product"):
            found = self._find_product(project.slug)
            made = found or self._polar("make the product", "POST", "/products/",
                                        json={**details, "metadata": {"project": project.slug}, "prices": prices})
            keep(product=made["id"])
        product = self._polar("read the product", "GET", f"/products/{shop['product']}")
        change: Dict[str, Any] = {**details, "is_archived": False}
        if _fixed_price(product) != cents:
            change["prices"] = prices
        product = self._polar("update the product", "PATCH", f"/products/{shop['product']}", json=change)
        if _fixed_price(product) != cents:
            raise Refused(f"The shop would charge {_fixed_price(product)} cents instead of {cents}; not listed.")
        if not shop.get("attached"):
            # the list replaces the one that is there: downloads from before this version of the program stay in it
            there = [str(b["id"]) for b in product.get("benefits") or []]
            self._polar("attach the download", "POST", f"/products/{shop['product']}/benefits", json={"benefits": list(dict.fromkeys([*there, shop["benefit"]]))})
            keep(attached=True)
        if not shop.get("buy"):
            made = self._polar("make the buy link", "POST", "/checkout-links/", json={
                "payment_processor": "stripe", "label": f"Buy {project.title}"[:100], "products": [shop["product"]],
                **({"return_url": page_url} if page_url.startswith("https://") else {})})
            keep(buy=made["url"])
        return str(shop["buy"])

    def _find_product(self, slug: str) -> Optional[Dict[str, Any]]:
        for page in range(1, 21):
            got = self._polar("look for the product", "GET", "/products/", params={"limit": "50", "page": str(page)})
            for item in got.get("items", []):
                if (item.get("metadata") or {}).get("project") == slug:
                    return dict(item)
            if page >= int((got.get("pagination") or {}).get("max_page", 1)):
                break
        return None

    def take_off_sale(self, project: Project) -> None:
        """Archive it. People who bought it keep their download; nothing is deleted."""
        if project.shop.get("product") or self.out.dry_run and project.price_cents > 0:
            self._polar(f'take "{project.title}" off sale', "PATCH", f"/products/{project.shop.get('product')}", json={"is_archived": True})

    def book_sales(self, book: Book) -> int:
        """Write new payments and refunds of real customers into the sales record. Returns how many are new."""
        if self.out.dry_run or not self.s.polar_access_token:
            return 0
        owner = {p.shop["product"]: p.slug for p in book.projects if p.shop.get("product")}
        new = 0
        for page in range(1, 201):
            got = self._polar("read the orders", "GET", "/orders/", params={"limit": "100", "page": str(page), "sorting": "-created_at"})
            for order in got.get("items", []):
                if str(order.get("status")) not in ("paid", "refunded", "partially_refunded"):
                    continue
                key, product = str(order["id"]), str(order.get("product_id") or (order.get("product") or {}).get("id") or "")
                cents = int(next((order[k] for k in ("net_amount", "subtotal_amount", "total_amount", "amount") if order.get(k) is not None), 0))
                slug, currency = owner.get(product, ""), str(order.get("currency") or "usd").lower()
                source = re.sub(r"[^\w. -]", "", str((order.get("metadata") or {}).get("utm_source") or ""))[:40]  # which place the buyer came from
                kept = order.get("platform_fee_amount")
                took = int(kept) if kept else fee(int(order.get("total_amount") or cents), str((order.get("billing_address") or {}).get("country") or ""))
                new += book.add_sale(key, slug, cents, currency, str(order.get("created_at") or ""), source, took if cents > 0 else 0)
                back = int(order.get("refunded_amount") or 0)
                before = -sum(s["cents"] for s in book.sales if s["key"].startswith(f"{key}:refund:"))
                if back > before:
                    book.add_sale(f"{key}:refund:{back}", slug, before - back, currency, source=source)
            if page >= int((got.get("pagination") or {}).get("max_page", 1)):
                break
        try:
            for dispute in self._polar("read the disputes", "GET", "/disputes/", params={"limit": "100"}).get("items", []):
                sold = next((s for s in book.sales if s["key"] == str(dispute.get("order_id"))), {})
                book.add_sale(f"dispute:{dispute['id']}", sold.get("project", ""), 0, "usd", str(dispute.get("created_at") or ""), fee=DISPUTE_CENTS)
        except Refused as exc:  # the key may not have the right disputes:read
            logger.info("disputes: %s", exc)
        return new

    # -- what came of it ----------------------------------------------------------------------------------------
    @property
    def counter(self) -> str:
        """The code of the visitor counter in every public page; none in practice."""
        return "" if self.out.dry_run else self.s.goatcounter_code.strip().lower()

    @property
    def counts_visitors(self) -> bool:
        return self.out.dry_run or bool(re.fullmatch(r"[a-z0-9-]{2,50}", self.s.goatcounter_code.strip().lower()) and self.s.goatcounter_api_token)

    def count_visits(self, book: Book) -> None:
        """Visitors of each product page in the last year, when the counter is set up."""
        code = self.s.goatcounter_code.strip().lower()
        if self.out.dry_run or not self.counts_visitors:
            return
        start = (datetime.now(timezone.utc) - timedelta(days=365)).strftime("%Y-%m-%dT%H:00:00Z")
        got = self.out.ask("read the visitor counts", "GET", f"https://{code}.goatcounter.com/api/v0/stats/hits",
                           params={"start": start, "limit": "100"}, headers={"Authorization": f"Bearer {self.s.goatcounter_api_token.strip()}"}) or {}
        for project in book.projects:
            project.visits = sum(int(h.get("count") or 0) for h in got.get("hits", []) if (f"/p/{project.slug}/" in str(h.get("path")) if project.slug != WEBSITE else "/p/" not in str(h.get("path"))))


def online(url: str) -> bool:
    try:
        return httpx.get(url, timeout=20, follow_redirects=True).status_code == 200
    except httpx.HTTPError:
        return False


def _shop_name(title: str) -> str:
    """The shop takes 64 characters."""
    return title if len(title) <= 64 else title[:65].rsplit(" ", 1)[0][:64].rstrip(" ,:;-–—|&(")


def _fixed_price(product: Dict[str, Any]) -> Optional[int]:
    amounts = {p.get("price_amount") for p in product.get("prices", []) if not p.get("is_archived")}
    return amounts.pop() if len(amounts) == 1 else None
