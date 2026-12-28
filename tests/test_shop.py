"""The real shop path against a pretend Polar that keeps books like the real one."""
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import httpx
import pytest

from avc.artifact_vault import lock, unlock
from avc.book import Book, Project
from avc.protected import Outside, Refused
from avc.shop import Shop, online


class Polar:
    def __init__(self):
        self.products, self.benefits, self.files, self.orders, self.calls, self.fail_on = {}, {}, 0, [], [], ""

    def __call__(self, r):
        path, body = r.url.path.replace("/v1", ""), json.loads(r.content) if r.headers.get("content-type", "").startswith("application/json") else {}
        self.calls.append(f"{r.method} {path}")
        if self.fail_on and self.fail_on in f"{r.method} {path}":
            return httpx.Response(500)
        if path == "/files/":
            self.files += 1
            return httpx.Response(201, json={"id": f"f{self.files}", "upload": {"id": "u", "path": "p", "parts": [{"number": 1, "url": "https://store.example/put", "chunk_start": 0, "chunk_end": body["size"], "headers": {}}]}})
        if r.url.host == "store.example":
            return httpx.Response(200, headers={"ETag": '"tag"'})
        if path.endswith("/uploaded"):
            assert body["parts"][0]["checksum_etag"] == "tag"
            return httpx.Response(200, json={})
        if path == "/benefits/":
            self.benefits["b1"] = body["properties"]["files"]
            return httpx.Response(201, json={"id": "b1"})
        if path == "/benefits/b1":
            self.benefits["b1"] = body["properties"]["files"]
            return httpx.Response(200, json={})
        if path == "/products/" and r.method == "POST":
            self.products["p1"] = {**body, "id": "p1"}
            return httpx.Response(201, json=self.products["p1"])
        if path == "/products/":
            return httpx.Response(200, json={"items": list(self.products.values()), "pagination": {"max_page": 1}})
        if path == "/products/p1":
            self.products["p1"].update(body)
            return httpx.Response(200, json=self.products["p1"])
        if path == "/products/p1/benefits":
            self.products["p1"]["benefits"] = [{"id": b} for b in body["benefits"]]
            return httpx.Response(200, json={})
        if path == "/checkout-links/":
            return httpx.Response(201, json={"url": "https://buy.polar.sh/x"})
        if path == "/orders/":
            return httpx.Response(200, json={"items": self.orders, "pagination": {"max_page": 1}})
        return httpx.Response(404)


@pytest.fixture
def live(settings):
    polar = Polar()
    s = settings.model_copy(update={"polar_access_token": "k", "vault_ready": True, "site_url": "https://noll.pages.dev"})
    return polar, Shop(s, Outside(dry_run=False, transport=httpx.MockTransport(polar))), Project(slug="x", title="X", text="An x.", price_cents=700)


def test_sell_then_update_keeps_old_files_for_buyers(live):
    polar, shop, p = live
    assert shop.put_on_sale(p, b"one", "https://s.example/p/x/", lambda: None) == "https://buy.polar.sh/x"
    p.price_cents = 900
    shop.put_on_sale(p, b"two", "https://s.example/p/x/", lambda: None)
    assert polar.benefits["b1"] == ["f2", "f1"] and polar.products["p1"]["prices"][0]["price_amount"] == 900
    assert polar.calls.count("POST /products/") == 1 and polar.calls.count("POST /checkout-links/") == 1


def test_a_product_of_the_version_before_keeps_its_download_and_gets_the_new_one(live):
    polar, shop, p = live
    polar.products["p1"] = {"id": "p1", "benefits": [{"id": "from-before"}]}
    p.shop = {"product": "p1", "attached": True, "old_venture": "ven_1"}  # as migrate leaves it
    shop.put_on_sale(p, b"new", "https://s.example/p/x/", lambda: None)
    assert [b["id"] for b in polar.products["p1"]["benefits"]] == ["from-before", "b1"]
    shop.put_on_sale(p, b"newer", "https://s.example/p/x/", lambda: None)
    assert polar.calls.count("POST /products/p1/benefits") == 1 and polar.benefits["b1"] == ["f2", "f1"]


def test_a_try_that_broke_halfway_goes_on_without_a_second_product(live):
    polar, shop, p = live
    polar.fail_on = "POST /checkout-links/"
    with pytest.raises(Refused):
        shop.put_on_sale(p, b"one", "https://s.example/", lambda: None)
    polar.fail_on = ""
    shop.put_on_sale(p, b"one", "https://s.example/", lambda: None)
    assert polar.calls.count("POST /products/") == 1 and polar.calls.count("POST /files/") == 1


def test_a_wrong_price_in_the_shop_is_never_sold(live):
    polar, shop, p = live
    shop.put_on_sale(p, b"one", "https://s.example/", lambda: None)
    polar.products["p1"]["prices"] = [{"price_amount": 100}, {"price_amount": 900}]
    p.price_cents, wrong = 900, dict(polar.products["p1"])
    polar.__class__ = type("Stuck", (Polar,), {"__call__": lambda self, r: httpx.Response(200, json=wrong) if r.method == "PATCH" else Polar.__call__(self, r)})
    with pytest.raises(Refused, match="would charge"):
        shop.put_on_sale(p, b"one", "https://s.example/", lambda: None)


def test_taking_it_off_sale_deletes_nothing(live):
    polar, shop, p = live
    shop.put_on_sale(p, b"one", "https://s.example/", lambda: None)
    shop.take_off_sale(p)
    assert polar.products["p1"]["is_archived"] is True and not [c for c in polar.calls if c.startswith("DELETE")]


def test_only_real_payments_count_and_only_once(live, settings):
    polar, shop, p = live
    book = Book(settings.state)
    p.shop["product"] = "p1"
    book.projects.append(p)
    polar.orders = [{"id": "a", "status": "paid", "product_id": "p1", "net_amount": 700, "metadata": {"utm_source": "bluesky"}}, {"id": "b", "status": "pending", "product_id": "p1", "net_amount": 700},
                    {"id": "c", "status": "paid", "product_id": "p1", "net_amount": 0}]
    assert shop.book_sales(book) == 1 and shop.book_sales(book) == 0
    assert book.sales[0]["from"] == "bluesky"
    assert book.score()["earned_cents"] == 700 == Book(settings.state).earned("x")
    polar.orders[0].update(status="refunded", refunded_amount=700)
    shop.book_sales(book), shop.book_sales(book)
    assert book.earned() == 0 and len(book.sales) == 2


def test_without_the_vault_key_nothing_paid_goes_out(settings):
    assert not Shop(settings.model_copy(update={"polar_access_token": "k", "vault_ready": False}), Outside(dry_run=False)).can_sell


def test_the_vault_keeps_paid_files_unreadable_and_gives_them_back(settings):
    book, key = Book(settings.state), "k" * 40
    for slug, status, cents in (("paid", "listed", 500), ("free", "listed", 0), ("unfinished", "making", 0)):
        book.projects.append(Project(slug=slug, title=slug, status=status, price_cents=cents))
        (settings.state / "artifacts" / slug / "product").mkdir(parents=True)
        (settings.state / "artifacts" / slug / "product" / "index.html").write_text("SECRET " + slug, encoding="utf-8")
        book.projects[-1].digest = book.digest(book.projects[-1])
    book.save()
    assert sorted(lock(settings.state, "")) == ["paid", "unfinished"]
    vault = settings.state / "artifacts"
    assert [p.name for p in vault.glob("*.zip*")] == ["free.zip"]  # exactly what everybody can download already
    (vault / "free.zip").unlink(), (vault / "free/product/index.html").write_text("SECRET the paid version it becomes", encoding="utf-8")
    assert sorted(lock(settings.state, "")) == ["free", "paid", "unfinished"] and not list(vault.glob("*.zip*"))
    assert lock(settings.state, "x" * 40) == [] and lock(settings.state, key) == []  # a new key: what is here is stored again with it
    assert sorted(p.name for p in vault.glob("*.zip*")) == ["free.zip.enc", "paid.zip.enc", "unfinished.zip.enc"]
    (vault / "paid/product/index.html").unlink(), (vault / "paid/product").rmdir()
    assert unlock(settings.state, key) == 1 and (vault / "paid/product/index.html").read_text(encoding="utf-8") == "SECRET paid"
    with pytest.raises(SystemExit):
        (vault / "paid/product/index.html").unlink(), (vault / "paid/product").rmdir()
        unlock(settings.state, "x" * 40)


def test_the_purchase_test_script(tmp_path):
    """The owner's sandbox script, against the pretend shop with one paying customer."""
    from purchase_test import purchase_test

    from avc.shop import Shop as RealShop

    polar, sold = Polar(), {}

    def shop(r):
        path = r.url.path.replace("/v1", "")
        if r.url.host == "store.example" and r.method == "PUT":
            sold["zip"] = r.content
        if path == "/checkout-links/":
            polar.orders = [{"id": "o", "status": "paid", "product_id": "p1", "net_amount": 900, "customer_id": "c"}]
        if path == "/customer-sessions/":
            return httpx.Response(200, json={"token": "buyer"})
        if path == "/customer-portal/downloadables/":
            return httpx.Response(200, json={"items": [{"file": {"name": "x.zip", "download": {"url": "https://store.example/get"}}}]})
        return httpx.Response(200, content=sold["zip"]) if path == "/get" else polar(r)

    said = []
    assert RealShop and purchase_test("t", tmp_path, transport=httpx.MockTransport(shop), wait=lambda s: None, say=said.append), said


def test_visits_are_counted_once_however_often_the_website_changes(tmp_path):
    from avc import pages

    book, web = Book(tmp_path / "state"), tmp_path / "docs"
    game, site = book.start("Game", "Mira"), book.start("Our website", "Mira")
    for p in (game, site):
        (book.folder(p) / "product").mkdir(parents=True)
        (book.folder(p) / "product" / "index.html").write_text("<body>Hi</body>")
    for p in (game, site, site):
        pages.build(book, p, web, counter="studio")
    for page in ("index.html", "p/game/index.html"):
        assert (web / page).read_text().count("gc.zgo.at") == 1, page


def test_no_shop_on_github_pages(settings):
    keys = {"polar_access_token": "k", "vault_ready": True}
    assert Shop(settings.model_copy(update={**keys, "site_url": "https://noll.pages.dev"}), Outside(dry_run=False)).can_sell
    for home in ({"github_repo_slug": "me/studio"}, {"site_url": "https://me.github.io/studio"}, {}):
        assert not Shop(settings.model_copy(update={**keys, **home}), Outside(dry_run=False)).can_sell


def test_online_asks_the_real_address():
    """2026-12-29: the first sprint with a product online crashed here, because no test had ever called it."""
    class Site(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response({"/moved": 301, "/here": 200}.get(self.path, 404))
            self.send_header("location", "/here")
            self.end_headers()

        def log_message(self, *a):
            pass
    with HTTPServer(("127.0.0.1", 0), Site) as site:
        threading.Thread(target=site.serve_forever, daemon=True).start()
        home = f"http://127.0.0.1:{site.server_port}"
        assert [online(home + path) for path in ("/here", "/moved", "/gone")] == [True, True, False]
        site.shutdown()
    assert not online(home + "/here")  # nobody answers any more
