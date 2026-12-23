"""What costs money is only for buyers, and they know what they may do with it."""
import base64
import io
import zipfile

import pytest

from avc import pages
from avc.actions import Action
from avc.book import Book
from avc.desk import Desk
from avc.protected import Outside
from avc.shop import Shop

TOOL = "<!doctype html><meta name=viewport content=width=device-width><title>Planner</title><h1>Planner</h1><button onclick=\"plan()\">Plan my week</button><p id=o></p><script>\n" + "\n".join(
    f"function step{i}(day) {{ const hours = day * {i * 7 % 23} + {i}; return hours > {i * 3} ? 'late shift {i}' : 'early shift {i}'; }}" for i in range(60)) + "\nfunction plan() { o.textContent = step1(2); }</script>"
SALES = '<!doctype html><meta name=viewport content=width=device-width><title>Planner</title><h1>Planner</h1><p>Plans your week in one press.</p><a href="{{buy}}">Buy for {{price}}</a>'
PART = SALES + "<script>" + "\n".join(TOOL.splitlines()[1:31]) + "</script>"  # a demo with half of it
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==")


@pytest.fixture(autouse=True)
def no_browser(monkeypatch, request):
    """These tests are about files; only the one with the demo opens the pages for real."""
    if "demo_goes_out" not in request.node.name:
        monkeypatch.setattr("avc.desk.quick_check", lambda folder, page: ([], b"", ""))


@pytest.fixture
def desk(settings):
    d = Desk(Book(settings.state), Shop(settings, Outside(dry_run=True)), None, settings.docs, "Mira", public_url="https://noll.pages.dev",
             have_checked=lambda p, who: {"by": "Tove", "passed": True, "works": True, "honest": True, "allowed": True, "says": "Good."}, tell_owner=None)
    make(d, "Planner", 900, {"product/index.html": TOOL})
    return d


def make(desk, title, cents, files):
    desk.do(Action("project", title))
    desk.do(Action("listing", "Plans your week in one press.", {"title": title, "price": str(cents / 100)}))
    for name, data in files.items():
        path = desk.book.folder(desk.project) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data if isinstance(data, bytes) else data.encode())


def zipped(files):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, text in files.items():
            zf.writestr(name, text)
    return buffer.getvalue()


@pytest.mark.parametrize("page", [
    {"page/index.html": SALES + TOOL}, {"page/index.html": SALES, "page/demo.html": TOOL.replace("Plan my week", "Demo: plan my week")},
    {"page/index.html": SALES, "page/files.zip": zipped({"index.html": TOOL})}, {"page/index.html": SALES, "page/thing.bin": zipped({"a.zip": zipped({"index.html": TOOL})})},
    {"page/index.html": SALES + "<script>document.write(atob('" + base64.b64encode(TOOL.encode()).decode() + "'))</script>"},
    {"page/index.html": SALES + "<pre>" + TOOL.replace("&", "&amp;").replace("<", "&lt;") + "</pre>"}])
def test_the_full_paid_thing_never_goes_on_its_own_page(desk, page):
    make(desk, "Planner", 900, page)
    assert "everybody could take it without paying" in desk.do(Action("ready")) and desk.project.status == "making"
    desk.project.check = {"passed": True, "by": "Tove", "says": "", "digest": desk.book.digest(desk.project)}  # even when a teammate let it through
    assert "Not published" in desk.do(Action("publish")) and desk.project.status != "listed"
    assert not (desk.docs / "p").exists() and not list(desk.book.dir.glob("artifacts/.*-public"))


def test_a_sales_page_with_half_of_it_as_a_demo_goes_out(desk):
    make(desk, "Planner", 900, {"page/index.html": PART})
    assert "PASSED" in desk.do(Action("ready")) and "is out" in desk.do(Action("publish"))
    public = "".join(p.read_text(encoding="utf-8") for p in desk.docs.rglob("*.html"))
    assert "late shift 20" in public and "late shift 50" not in public


def test_no_other_project_gives_it_away_either(desk):
    desk.do(Action("ready"))
    assert "is out" in desk.do(Action("publish"))
    make(desk, "Planner demo", 0, {"product/index.html": TOOL})
    assert '"Planner", which costs $9' in desk.do(Action("ready"))
    make(desk, "Our website", 0, {"product/index.html": "<!doctype html><meta name=viewport content=width=device-width><title>noll</title><p>Things by AI agents.</p>", "product/extra/planner.html": TOOL})
    assert '"Planner", which costs $9' in desk.do(Action("ready"))
    desk.book.workshop = None
    (desk.book.dir / "tools.json").write_text(__import__("json").dumps({"plan": {"code": TOOL}}))
    make(desk, "Lamp", 0, {"product/index.html": "<!doctype html><meta name=viewport content=width=device-width><title>Lamp</title><p>A lamp that glows.</p>"})
    assert "with your kept tools" in desk.do(Action("ready"))


def test_a_pack_of_pictures_may_show_some_but_not_all(desk):
    pictures = {f"product/{i}.png": PNG + bytes([i]) * 40 for i in range(10)}
    make(desk, "Pictures", 500, {**pictures, "page/index.html": SALES, "page/one.png": pictures["product/1.png"], "page/two.png": pictures["product/2.png"]})
    assert desk._given_away() == []
    make(desk, "Pictures", 500, {f"page/{i}.png": pictures[f"product/{i}.png"] for i in range(9)})
    assert "90%" in desk._given_away()[0]


def test_every_paid_product_has_the_licence_and_the_page_says_so(desk):
    assert "PASSED" in desk.do(Action("ready"))
    (desk.book.folder(desk.project) / "product" / "LICENCE.txt").write_text("Do what you want, also resell.")
    assert "is out" in desk.do(Action("publish"))  # the program's own text is back, so it is still the checked version
    with zipfile.ZipFile(io.BytesIO(pages.bundle(desk.book, desk.project))) as zf:
        text = zf.read("LICENCE.txt").decode()
    assert "you may use it" in text and "may not resell, share or publish" in text
    assert "You may not resell or share the files" in (desk.docs / "p/planner/index.html").read_text(encoding="utf-8")
    desk.do(Action("listing", "Free now.", {"price": "0"}))
    desk.do(Action("ready"))
    assert not (desk.book.folder(desk.project) / "product" / "LICENCE.txt").exists()  # only for what is bought


def test_the_agents_know_that_free_is_for_ever(desk, settings):
    from tests.test_studio import sprint

    assert "free stays public for ever" in sprint(settings, lambda f, l: "")._system()
    asked = []
    desk.agreed = lambda what: asked.append(what) or ""
    make(desk, "Lamp", 0, {"product/index.html": "<!doctype html><meta name=viewport content=width=device-width><title>Lamp</title><p>A lamp that glows.</p>"})
    desk.do(Action("ready"))
    assert "is out" in desk.do(Action("publish")) and "stays public for ever" in asked[0]
    assert "that one stays public" in desk.do(Action("listing", "A lamp.", {"price": "3"}))


def test_a_post_does_not_give_it_away(desk):
    guide = " ".join(f"On day {i} you water plant number {i * 3} with {i * 7} drops." for i in range(1, 40))
    make(desk, "Plant guide", 400, {"product/guide.md": guide})
    assert "Not posted" in desk.do(Action("post", guide, {"where": "dev.to", "title": "Plants"})) and desk.places.data["posts"] == []
    assert "Posted" in desk.do(Action("post", guide[:400], {"where": "dev.to", "title": "Plants"}))
