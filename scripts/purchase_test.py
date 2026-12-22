"""Buy one test product from start to finish in Polar's sandbox: a separate copy of Polar where no real money moves.

It makes a product with AVC's own shop code, waits until you pay with the test card, then checks that AVC books the sale
and that the buyer's download is exactly the file AVC sold. It touches nothing in state/ or docs/ and keeps no token.

    .venv\\Scripts\\python scripts\\purchase_test.py
"""

from __future__ import annotations

import getpass
import hashlib
import sys
import tempfile
import time
import zipfile
from pathlib import Path
from typing import Callable, Optional

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import httpx  # noqa: E402

from avc.checkout_integrity import CheckoutRefusedError  # noqa: E402
from avc.models import VentureRecord, VentureType  # noqa: E402
from avc.state import StateStore  # noqa: E402
from avc.treasury import TreasuryManager  # noqa: E402
from avc.ventures.polar import PolarPublisher  # noqa: E402

SANDBOX = "https://sandbox-api.polar.sh/v1"  # never the real shop: this script must not be able to sell anything
PRICE_CENTS = 900


def _until(check: Callable[[], object], minutes: float, wait: Callable[[float], None]) -> object:
    """The first true answer, asked every 5 seconds."""
    for _ in range(int(minutes * 12)):
        if found := check():
            return found
        wait(5)
    return None


def purchase_test(token: str, folder: Path, *, transport: Optional[httpx.BaseTransport] = None,
                  wait: Callable[[float], None] = time.sleep, say: Callable[[str], None] = print) -> bool:
    bundle = folder / "bundle.zip"
    with zipfile.ZipFile(bundle, "w") as zf:
        zf.writestr("index.html", f"<h1>AVC test product</h1><p>Made at {time.time()}</p>")
    venture = VentureRecord(
        venture_id=f"ven_purchase_test_{int(time.time())}", venture_type=VentureType.DIGITAL_PRODUCT,
        title="AVC test product with a name that is longer than the 64 characters Polar takes",
        price_cents=PRICE_CENTS, artifact_dir=str(folder), bundle_path=str(bundle))
    shop = PolarPublisher(access_token=token, dry_run=False, base_url=SANDBOX, transport=transport)

    venture.external_id, link = shop.create_product(
        venture, "A test product. It is not for sale.", redirect_url="https://example.com/")
    say(f"1 of 4 OK: product made, ${PRICE_CENTS / 100:.2f}.\n\nNow buy it:\n  1. Open {link}\n"
        "  2. Card 4242 4242 4242 4242, any future date, any CVC. Use the email you signed up to the sandbox with.\n"
        "  3. Look at the page you get after paying: it should offer the download.\n\nWaiting for the payment (15 min)...")

    sales = _until(lambda: shop.sync_revenue([venture]), 15, wait)
    if not sales:
        say("STOPPED: no payment arrived within 15 minutes.")
        return False
    treasury = TreasuryManager(StateStore(folder / "state", folder / "docs"), [])
    for venture_id, cents, description, ref in [*sales, *sales]:  # twice: every sprint reads the same sale again
        treasury.record_revenue(amount_cents=cents, vendor="digital_product", venture_id=venture_id,
                                description=description, external_ref=ref)
    if treasury.balance_cents() != sum(cents for _, cents, _, _ in sales):
        say(f"FAILED: AVC booked {treasury.balance_cents()} cents, the sale was {sales}.")
        return False
    say(f"2 of 4 OK: AVC sees the sale and books ${treasury.balance_cents() / 100:.2f} once.")

    with httpx.Client(timeout=30.0, transport=transport) as client:
        def ask(method: str, path: str, bearer: str = token, **kwargs) -> dict:
            headers = {**shop._headers(), "Authorization": f"Bearer {bearer}"}
            return client.request(method, f"{SANDBOX}{path}", headers=headers, **kwargs).raise_for_status().json()

        order = next(o for o in ask("GET", "/orders/", params={"product_id": venture.external_id})["items"])
        buyer = ask("POST", "/customer-sessions/", json={"customer_id": order["customer_id"]})["token"]
        files = _until(lambda: ask("GET", "/customer-portal/downloadables/", buyer)["items"], 2, wait)
        if not files:
            say("FAILED: the buyer paid but got no download within 2 minutes.")
            return False
        say(f"3 of 4 OK: the buyer can download {files[0]['file']['name']}.")
        download = files[0]["file"]["download"]
        got = client.get(download["url"], headers=download.get("headers") or {}, follow_redirects=True)
        got.raise_for_status()
    if hashlib.sha256(got.content).digest() != hashlib.sha256(bundle.read_bytes()).digest():
        say("FAILED: the buyer's file is not the file AVC sold.")
        return False
    say("4 of 4 OK: it is exactly the file AVC sold.\n\nPASSED: build, payment, booking and delivery all work.")
    return True


def main() -> int:
    print("1. Sign up at https://sandbox.polar.sh/start and make a shop (separate from your real one).\n"
          "2. There: Settings > Access Tokens > new token, all scopes, 1 day.\n"
          "3. Paste it here. It stays invisible and is not saved.\n")
    token = getpass.getpass("Sandbox token: ").strip()
    if not token:
        return 1
    with tempfile.TemporaryDirectory() as folder:
        try:
            return 0 if purchase_test(token, Path(folder)) else 1
        except CheckoutRefusedError as exc:
            print(f"FAILED: {exc}")
        except httpx.HTTPStatusError as exc:  # its address can hold a signed download key
            print(f"FAILED: Polar answered {exc.response.status_code} to {exc.request.url.path}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
