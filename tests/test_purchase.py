"""A sale from start to finish, against a pretend Polar that enforces the official rules (API 2026-10, read 2026-12-22)."""

from __future__ import annotations

import importlib.util
import io
import json
import uuid
import zipfile
from pathlib import Path

import httpx
import pytest

from avc.checkout_integrity import CheckoutRefusedError
from avc.config import Settings
from avc.boardroom import BoardroomOrchestrator
from avc.llm import MockLLMClient
from avc.models import HumanRequestStatus, VenturePhase, VentureRecord, VentureStatus, VentureType
from avc.state import StateStore
from avc.telegram_bot import TelegramController
from avc.treasury import TreasuryManager
from avc.ventures import PolarPublisher


class PretendPolar:
    """Keeps what is uploaded, sells it, and gives a buyer only what their product holds."""

    def __init__(self, currency: str = "usd") -> None:
        self.currency = currency
        self.files, self.benefits, self.products, self.links, self.orders = {}, {}, {}, {}, []
        self.transport = httpx.MockTransport(self.answer)

    def pay(self, url: str, *, discount: int = 0) -> None:
        product_id = self.links[url]["products"][0]
        price = self.products[product_id]["prices"][0]
        self.orders.append({
            "id": str(uuid.uuid4()), "status": "paid", "product_id": product_id, "customer_id": str(uuid.uuid4()),
            "subtotal_amount": price["price_amount"], "net_amount": price["price_amount"] - discount,
            "total_amount": price["price_amount"] - discount, "currency": price["price_currency"], "metadata": {}})

    def refuse(self, body: dict) -> str:
        """Why the official rules turn this product down, or ''."""
        if not 3 <= len(body["name"]) <= 64:
            return "name: String should have at most 64 characters"
        if any(value == "" or len(str(value)) > 500 for value in body["metadata"].values()):
            return "metadata: String should have at least 1 character"
        if self.currency not in [p["price_currency"] for p in body["prices"]]:
            return f"prices: A price in the organization's default currency ({self.currency}) is required"
        return ""

    def answer(self, request: httpx.Request) -> httpx.Response:
        method, path = request.method, request.url.path.removeprefix("/v1")
        if request.url.host == "storage.test":
            file = self.files[path.strip("/")]
            if method == "PUT":
                file["content"] = request.content
                return httpx.Response(200, headers={"ETag": '"tag"'})
            return httpx.Response(200, content=file["content"])
        new_id, body = str(uuid.uuid4()), json.loads(request.content or b"{}")
        if (method, path) == ("POST", "/files/"):
            self.files[new_id] = {"name": body["name"], "ready": False}
            parts = [{"number": 1, "chunk_start": 0, "chunk_end": body["size"], "url": f"https://storage.test/{new_id}"}]
            return httpx.Response(201, json={"id": new_id, "upload": {"id": "up", "path": "p", "parts": parts}})
        if path.startswith("/files/") and path.endswith("/uploaded"):
            self.files[path.split("/")[2]]["ready"] = body["parts"][0]["checksum_etag"] == "tag"
            return httpx.Response(200, json={"id": path.split("/")[2]})
        if (method, path) == ("POST", "/benefits/"):
            assert 3 <= len(body["description"]) <= 42 and all(self.files[f]["ready"] for f in body["properties"]["files"])
            self.benefits[new_id] = body["properties"]["files"]
            return httpx.Response(201, json={"id": new_id})
        if (method, path) == ("POST", "/products/"):
            if why := self.refuse(body):
                loc, _, msg = why.partition(": ")
                return httpx.Response(422, json={"detail": [{"loc": ["body", loc], "msg": msg, "type": "value_error"}]})
            self.products[new_id] = {**body, "id": new_id, "benefits": []}
            return httpx.Response(201, json=self.products[new_id])
        if path.startswith("/products/") and path.endswith("/benefits"):
            self.products[path.split("/")[2]]["benefits"] = body["benefits"]
            return httpx.Response(200, json=self.products[path.split("/")[2]])
        if path == "/products/":
            return httpx.Response(200, json={"items": list(self.products.values()), "pagination": {"max_page": 1}})
        if path.startswith("/products/"):
            return httpx.Response(200, json=self.products[path.split("/")[2]])
        if (method, path) == ("POST", "/checkout-links/"):
            assert body["payment_processor"] == "stripe" and body["products"][0] in self.products
            self.links[url := f"https://buy.polar.sh/{new_id}"] = body
            return httpx.Response(201, json={"id": new_id, "url": url})
        if (method, path) == ("GET", "/orders/"):
            return httpx.Response(200, json={"items": self.orders, "pagination": {"total_count": 1, "max_page": 1}})
        if (method, path) == ("POST", "/customer-sessions/"):
            return httpx.Response(201, json={"token": f"buyer:{body['customer_id']}"})
        if (method, path) == ("GET", "/customer-portal/downloadables/"):
            buyer = request.headers["Authorization"].removeprefix("Bearer buyer:")
            bought = [f for o in self.orders if o["customer_id"] == buyer
                      for b in self.products[o["product_id"]]["benefits"] for f in self.benefits[b]]
            return httpx.Response(200, json={"items": [{"file": {
                "name": self.files[f]["name"], "download": {"url": f"https://storage.test/{f}"}}} for f in bought]})
        return httpx.Response(404, json={"detail": "Not Found"})


@pytest.fixture
def shop(monkeypatch):
    """The pretend shop; every other address refuses, so a live test can reach nobody."""
    def offline(self, request):
        raise httpx.ConnectError(f"offline test: {request.url}")
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", offline)
    return PretendPolar()


def _live_avc(tmp_path: Path, shop: PretendPolar) -> BoardroomOrchestrator:
    settings = Settings(AVC_DRY_RUN=False, POLAR_ACCESS_TOKEN="test-token", AVC_ROOT_DIR=tmp_path,
                        AVC_STOREFRONT_BASE_URL="https://tools.example.com", AVC_STATE_DIR=tmp_path / "state", AVC_DOCS_DIR=tmp_path / "docs")
    store = StateStore(settings.resolved_state_dir, settings.resolved_docs_dir)
    treasury = TreasuryManager(store, settings.allowed_vendors)
    orch = BoardroomOrchestrator(
        settings=settings, state_store=store, llm=MockLLMClient(), treasury=treasury,
        telegram=TelegramController(bot_token="", chat_id="", state_store=store, treasury=treasury))
    orch.registry.get(VentureType.DIGITAL_PRODUCT).publisher.transport = shop.transport
    return orch


TITLE = "Invoice Matcher: find every unpaid invoice in your bank export, without a spreadsheet"


def _product(orch: BoardroomOrchestrator) -> VentureRecord:
    """A finished product on disk, as the builder leaves it."""
    venture = VentureRecord(venture_id="ven_sale", title=TITLE, thesis="Finds unpaid invoices.", price_cents=1900,
                            venture_type=VentureType.DIGITAL_PRODUCT, status=VentureStatus.QA_REVIEW,
                            phase=VenturePhase.LAUNCH_PAGE)
    folder = orch.state_store.venture_artifact_dir(venture.venture_id)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "index.html").write_text("<html><body><h1>Invoice Matcher</h1></body></html>", encoding="utf-8")
    (folder / "app.js").write_text("const paidVersion = true;", encoding="utf-8")
    venture.artifact_dir = str(folder)
    venture.bundle_path = str(orch.registry.get(VentureType.DIGITAL_PRODUCT)._package_bundle(folder))
    orch.state_store.upsert_venture(venture)
    return venture


def test_a_sale_from_publishing_to_the_buyers_download_and_the_ledger(tmp_path: Path, shop: PretendPolar) -> None:
    orch = _live_avc(tmp_path, shop)
    venture = orch.registry.get(VentureType.DIGITAL_PRODUCT).publish(_product(orch))
    orch.state_store.upsert_venture(venture)
    (link, checkout), = shop.links.items()

    # the page sells at the price and currency the checkout charges
    page = (orch.state_store.docs_dir / "products" / venture.slug / "index.html").read_text(encoding="utf-8")
    assert link in page and "$19.00" in page
    sold = shop.products[venture.external_id]
    assert sold["prices"] == [{"amount_type": "fixed", "price_amount": 1900, "price_currency": "usd"}]
    assert sold["name"] == "Invoice Matcher: find every unpaid invoice in your bank export"
    assert checkout["return_url"] == f"https://tools.example.com/products/{venture.slug}/"
    assert "success_url" not in checkout  # the buyer stays on Polar's page with the download

    assert orch._sync_all_revenue() == 0
    shop.pay(link)
    buyer = httpx.Client(transport=shop.transport, headers={"Authorization": f"Bearer buyer:{shop.orders[0]['customer_id']}"})
    (item,) = buyer.get("https://api.polar.sh/v1/customer-portal/downloadables/").json()["items"]
    with zipfile.ZipFile(io.BytesIO(buyer.get(item["file"]["download"]["url"]).content)) as bought:
        assert bought.testzip() is None and bought.read("app.js") == b"const paidVersion = true;"

    assert (orch._sync_all_revenue(), orch._sync_all_revenue()) == (1900, 0)  # booked once, however often it is read
    assert orch.treasury.balance_cents() == 1900 and orch.state_store.load_ventures()[0].revenue_cents == 1900


def test_a_sale_with_a_full_discount_is_not_booked_as_money(tmp_path: Path, shop: PretendPolar) -> None:
    orch = _live_avc(tmp_path, shop)
    orch.state_store.upsert_venture(orch.registry.get(VentureType.DIGITAL_PRODUCT).publish(_product(orch)))
    shop.pay(next(iter(shop.links)), discount=1900)
    assert orch._sync_all_revenue() == 0


def test_what_the_shop_refuses_reaches_the_owner_and_is_tried_again_once_resolved(tmp_path: Path) -> None:
    shop = PretendPolar(currency="eur")
    orch = _live_avc(tmp_path, shop)
    for gap in ("_prediction_gap", "_approval_gap", "_spec_gate_gap", "_qa_approval_gap"):
        setattr(orch, gap, lambda venture: "")
    plugin, venture = orch.registry.get(VentureType.DIGITAL_PRODUCT), _product(orch)
    venture.metadata["qa_approval"] = {"score": 95}

    def try_and_park() -> VentureRecord:
        assert "parked" in orch._publish_or_request_secrets(plugin, orch.state_store.load_ventures()[0])
        parked = orch.state_store.load_ventures()[0]
        assert orch._find_ready_human_venture() is None  # it does not come back every sprint
        return parked

    orch.state_store.upsert_venture(venture)
    parked = try_and_park()
    (request,) = orch.state_store.load_human_requests()
    assert "default currency (eur) is required" in request.why_needed and "polar.sh" in request.instructions

    def resolve() -> None:
        requests = orch.state_store.load_human_requests()
        requests[-1].status = HumanRequestStatus.RESOLVED
        orch.state_store.save_human_requests(requests)

    assert parked.status == VentureStatus.AWAITING_HUMAN and orch._find_in_progress_venture() is None
    resolve()
    back = orch._find_in_progress_venture()  # the next sprint takes it up again by itself
    assert back.venture_id == parked.venture_id and back.status == VentureStatus.BUILDING
    try_and_park()  # not really fixed: parked again, with a new request
    assert len(orch.state_store.load_human_requests()) == 2
    shop.currency = "usd"
    resolve()
    venture = orch._find_in_progress_venture()
    (Path(venture.artifact_dir) / "app.js").write_text("const paidVersion = 'repaired';", encoding="utf-8")
    plugin._package_bundle(Path(venture.artifact_dir))
    plugin.publish(venture)
    benefits = shop.products[venture.external_id]["benefits"]
    (sold,) = [shop.files[f] for b in benefits for f in shop.benefits[b]]
    with zipfile.ZipFile(io.BytesIO(sold["content"])) as bought:  # the repaired file, not the one of the first try
        assert bought.read("app.js") == b"const paidVersion = 'repaired';"
    with zipfile.ZipFile(plugin._package_bundle(Path(venture.artifact_dir))) as repacked:
        assert set(repacked.namelist()) == {"index.html", "app.js"}  # AVC's own notes are not part of the product


def test_a_product_with_billing_terms_but_no_delivery_model_is_accepted(tmp_path: Path, shop: PretendPolar) -> None:
    venture = _product(_live_avc(tmp_path, shop))
    venture.metadata["billing_interval"] = "one_time"
    pub = PolarPublisher(access_token="t", dry_run=False, transport=shop.transport)
    assert pub.create_product(venture, "copy")[0] in shop.products


def test_a_server_fault_is_not_a_refusal(tmp_path: Path, shop: PretendPolar) -> None:
    venture = _product(_live_avc(tmp_path, shop))
    for status, error in ((503, httpx.HTTPStatusError), (429, httpx.HTTPStatusError), (401, CheckoutRefusedError)):
        pub = PolarPublisher(access_token="t", dry_run=False,
                             transport=httpx.MockTransport(lambda request, status=status: httpx.Response(status)))
        with pytest.raises(error):
            pub.create_product(venture, "copy")


@pytest.mark.parametrize("venture_type", [VentureType.WILDCARD_EXPERIMENT, VentureType.SHORT_VIDEO])
def test_no_product_goes_out_without_the_checkout_the_shop_refused(tmp_path: Path, monkeypatch, shop, venture_type) -> None:
    orch = _live_avc(tmp_path, shop)
    plugin = orch.registry.get(venture_type)
    plugin.dry_run = False
    monkeypatch.setattr(plugin.checkout_publisher, "create_product",
                        lambda *args, **kwargs: (_ for _ in ()).throw(CheckoutRefusedError("The shop refused")))
    venture = _product(orch)
    venture.venture_type = venture_type
    with pytest.raises(CheckoutRefusedError):
        plugin.publish(venture)
    assert venture.status != VentureStatus.PUBLISHED


def test_a_failed_upload_does_not_reveal_its_signed_address(tmp_path: Path, shop: PretendPolar) -> None:
    venture = _product(_live_avc(tmp_path, shop))

    def storage_down(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403) if request.url.host == "storage.test" else shop.answer(request)

    with pytest.raises(RuntimeError) as error:
        PolarPublisher(access_token="t", dry_run=False, transport=httpx.MockTransport(storage_down)).create_product(venture, "copy")
    assert "403" in str(error.value) and "storage.test" not in str(error.value)
    assert "storage.test" not in (Path(venture.artifact_dir) / "publish_state_polar.json").read_text(encoding="utf-8")


def _script():
    spec = importlib.util.spec_from_file_location(
        "purchase_test_script", Path(__file__).parents[1] / "scripts" / "purchase_test.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("damage, passed, last_line", [
    (None, True, "PASSED"), ("file", False, "not the file AVC sold"), ("benefit", False, "got no download"),
    ("payment", False, "no payment arrived"),
])
def test_the_sandbox_purchase_test_notices_what_goes_wrong(tmp_path: Path, shop: PretendPolar, damage, passed, last_line) -> None:
    script, said, hosts = _script(), [], set()

    def answer(request: httpx.Request) -> httpx.Response:
        hosts.add(request.url.host)
        return shop.answer(request)

    def wait(seconds: float) -> None:  # the buyer pays during the first wait
        if not shop.orders and damage != "payment":
            shop.pay(next(iter(shop.links)))
        if damage == "file":
            next(iter(shop.files.values()))["content"] = b"other"
        if damage == "benefit":
            next(iter(shop.products.values()))["benefits"] = []

    assert script.purchase_test("t", tmp_path, transport=httpx.MockTransport(answer), wait=wait, say=said.append) is passed
    assert last_line in said[-1] and next(iter(shop.links)) in said[0]
    assert hosts <= {"sandbox-api.polar.sh", "storage.test"}  # never the real shop
