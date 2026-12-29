"""What the agents are told about money and visitors, what counts, and lessons that need something to show for them."""
import httpx
import pytest

from avc.actions import Action
from avc.book import Book
from avc.desk import Desk
from avc.memory import MAX_LESSONS
from avc.places import Places
from avc.protected import Outside, Refused, alike, fee
from avc.shop import Shop
from tests.test_studio import sprint


def test_what_is_left_of_a_sale(settings):
    s = settings.model_copy(update={"polar_access_token": "k", "vault_ready": True, "site_url": "https://noll.pages.dev"})
    orders = [{"id": "o1", "status": "paid", "product_id": "p1", "net_amount": 1000, "total_amount": 1200, "currency": "usd", "platform_fee_amount": 128, "billing_address": {"country": "DE"}},
              {"id": "o2", "status": "refunded", "product_id": "p1", "net_amount": 1000, "total_amount": 1000, "refunded_amount": 1000, "currency": "usd", "billing_address": {"country": "US"}}]

    def polar(r):
        return httpx.Response(200, json={"items": [{"id": "d1", "order_id": "o1"}] if "disputes" in r.url.path else orders, "pagination": {"max_page": 1}})

    book = Book(settings.state)
    p = book.start("Lamp", "Mira")
    p.shop, p.price_cents, p.status, p.works, p.visits = {"product": "p1"}, 1000, "listed", True, 320
    for _ in range(2):  # reading them twice changes nothing
        Shop(s, Outside(dry_run=False, transport=httpx.MockTransport(polar))).book_sales(book)
    assert fee(1000, "US") == 100 and fee(1000, "DE") == 115 and fee(-500) == 0
    assert book.earned() == 1000 and book.left("lamp") == 1000 - 128 - 100 - 1500
    book.save()
    board = sprint(settings, lambda f, l: "")._board()
    assert "320 visitors; 2 sold, 1 refunded, 1 disputes, $-7.28 left" in board and "0 after 300 real visitors says a lot" in board and "$15 for a dispute" in board


PAGE = "<!doctype html><title>{0}</title><h1>{0}</h1>" + " ".join(f"<p>line {i} of the {{0}} page tells about number {i * 7}</p>" for i in range(30))


def test_near_copies_and_broken_things_do_not_count(settings):
    book = Book(settings.state)
    for title, text, page in (("Lamp", "A lamp for the evening that glows in the colours you choose, on any screen you have at home.", PAGE.format("lamp")),
                              ("Lamp Two", "Another text entirely.", PAGE.format("lamp").replace("number 7", "number 8")),
                              ("Song", "A song that never ends.", "<!doctype html><script>" + " ".join(f"play({i * 13 % 97}, {i});" for i in range(60)) + "</script>")):
        p = book.start(title, "Mira")
        p.text, p.status, p.works = text, "listed", True
        (book.folder(p) / "product").mkdir(parents=True)
        (book.folder(p) / "product" / "index.html").write_text(page)
    book.find_copies()
    assert [p.copy_of for p in book.projects] == ["", "Lamp", ""] and book.score()["working"] == 2
    book.projects[2].works = False
    assert book.score()["working"] == 1
    assert not alike(("A lamp.", "short"), ("A lamp.", "short"))  # too little to say anything about


def test_a_lesson_needs_something_that_shows_it(settings):
    s = sprint(settings, lambda f, l: "")
    p = s.book.start("Lamp", "Mira")
    p.status, p.works, p.visits, p.check = "listed", True, 5, {"passed": True, "by": "Tove"}
    learn = lambda text, because, **more: s._small_things(s.team[0], [Action("lesson", text, {"because": because, **more})])  # noqa: E731
    for nothing in ("", "I feel it", "Song"):
        learn("People love lamps.", nothing)
    assert s.book.memory.lessons == [] and "needs something that shows it" in s.talk[-1]["text"]
    learn("A lamp page works on a phone.", "Tove's check of Lamp went well on a phone")
    assert 'L1 lesson: A lamp page works on a phone. (because of "Lamp": listed, works, no visitors, 0 sold, last check passed)' in s._board()
    assert s.book.memory.shaky(s._facts) == []
    p.visits = 12  # nothing new
    assert s.book.memory.shaky(s._facts) == []
    p.works = False
    assert "now: " in s.book.memory.shaky(s._facts)[0]
    s.book.save()
    memory = Book(settings.state).memory
    assert memory.age(s._facts) == [] and memory.age(s._facts) == [] and memory.age(s._facts) == ["A lamp page works on a phone."] and memory.lessons == []


def test_the_diary_writer_looks_after_shaky_lessons(settings):
    def play(first, last):
        return 'We made a lamp. <lesson id="L1">Lamps break on phones.</lesson> <forget id="L2"/>' if "the facts behind these lessons have changed" in last else "Hm."

    s = sprint(settings, play)
    p = s.book.start("Lamp", "Mira")
    p.status, p.works, p.check = "listed", True, {"passed": True, "by": "Tove"}
    s._small_things(s.team[0], [Action("lesson", t, {"because": "Lamp"}) for t in ("Lamps work.", "Lamps sell.")])
    p.works = False
    s.talk, s.board = [{"at": "", "who": "Mira", "kind": "talk", "text": "a"}] * 2, s._board()
    calls = len(s.chat.prompts)
    s._remember()
    assert [n["text"] for n in s.book.memory.lessons] == ["Lamps break on phones."] and s.book.studio.diary[-1].endswith("We made a lamp.")
    assert len(s.chat.prompts) == calls + 1  # nobody is asked to note things down any more


def test_there_are_never_too_many_lessons(settings):
    s = sprint(settings, lambda f, l: "")
    s.book.start("Lamp", "Mira").check = {"passed": True, "by": "Tove"}
    for i in range(MAX_LESSONS):
        s.book.memory.learn("Mira", f"Lesson {i}.", "Lamp", s._facts)
    with pytest.raises(ValueError, match="helps least"):
        s.book.memory.learn("Mira", "One more.", "Lamp", s._facts)


def test_nothing_for_hacker_news(settings):
    s = sprint(settings, lambda f, l: "")
    desk = Desk(s.book, s.shop, None, settings.docs, "Mira", public_url="", have_checked=None, tell_owner=s._to_owner)
    for a in (Action("account", "x", {"site": "news.ycombinator.com", "link": "https://a.example", "rules": "https://a.example"}), Action("ask", "Please post this as a Show HN for us.", {"title": "Launch"}),
              Action("post", "We are on Hacker News!", {"where": "bluesky"}), Action("ask", "Post it.", {"title": "Hacker  News"})):
        assert "does not want generated text" in desk.do(a)
    assert s.book.requests == [] and s.shop.out.would_have == []


def test_itch_io_is_a_sheet_for_the_owner(settings):
    places = Places(settings, Outside(dry_run=True), Book(settings.state))
    heard, sheet = places.want("Mira", "https://itch.io/register", "Small things for the browser.", name="noll")
    assert "AI Disclosure" in sheet and "never the same thing twice" in sheet and "https://itch.io/register" in sheet and "keys add" not in sheet and "<ask>" in heard
    assert not places.works("itch.io") and "itch.io" not in places.open and "AI has to be disclosed" in places.rules()
    with pytest.raises(Refused):
        places.post("Mira", "itch.io", "hello")


def test_a_sheet_says_where_the_key_goes(settings):
    places = Places(settings, Outside(dry_run=True), Book(settings.state))
    _, sheet = places.want("Mira", "example.com", "x", link="https://example.com/join", rules="https://example.com/bots",
                           connect='<connect url="https://api.example.com/posts" header="Authorization: Bearer {key}">{"text": "{{text}}"}</connect>')
    assert "avc keys add AVC_PLACE_1_KEY --site api.example.com" in sheet and "GitHub" not in sheet


def test_no_counter_is_not_the_same_as_no_visitors(settings):
    s = sprint(settings, lambda f, l: "")
    s.book.start("Lamp", "Mira").status = "listed"
    s.shop = Shop(settings, Outside(dry_run=False))
    assert "nobody counts the visitors yet" in s._board() and "0 visitors)" not in s._board() and "uncounted" in s._facts("Lamp")
    s.shop = Shop(settings.model_copy(update={"goatcounter_code": "noll", "goatcounter_api_token": "x"}), Outside(dry_run=False))
    assert "0 visitors;" in s._board() or "0 visitors)" in s._board()
    s.shop = Shop(settings, Outside(dry_run=True))  # in practice nobody can come, and that is no verdict
    assert "nobody counts the visitors yet" in s._board() and "SELLING: the shop is connected" in s._board()


def test_the_agents_know_whose_the_visitor_counter_is(settings):
    """2026-12-29: half a sprint went on taking the counter out of files it was never in, while three pages said "no data collected"."""
    from avc.browser import use_page
    from avc.pages import stage

    s = sprint(settings, lambda f, l: "")
    assert "GoatCounter" not in s._board()  # none is set up, or it is practice
    s.shop = Shop(settings.model_copy(update={"goatcounter_code": "noll", "goatcounter_api_token": "x"}), Outside(dry_run=False))
    assert "It is in none of your files" in s._board()
    lamp = s.book.start("Lamp", "Mira")
    (s.book.folder(lamp) / "product").mkdir(parents=True)
    (s.book.folder(lamp) / "product" / "index.html").write_text("<body>No data collected<script src='https://cdn.example/lib.js'></script></body>")
    web = settings.docs.parent / "web"
    said = use_page(web, stage(s.book, lamp, settings.docs, web, counter=s.shop.counter), "")[0]
    assert "is not true of a public page" in said  # the buyer check reads this
    assert "blocked in this test: https://cdn.example/lib.js" in said.splitlines()[-1] and "count.js" not in said.splitlines()[-1]


def test_the_programs_own_counter_does_not_stop_the_website(settings):
    """2026-12-29: the check refused the counter that the program puts in itself, eight times in sprint 72, so the front page kept its false text."""
    s = sprint(settings, lambda f, l: "")
    shop = Shop(settings.model_copy(update={"goatcounter_code": "noll", "goatcounter_api_token": "x"}), Outside(dry_run=False))
    desk = Desk(s.book, shop, None, settings.docs, "Mira", public_url="", have_checked=None, tell_owner=None)
    desk.project = s.book.start("Our website", "Mira")
    page = s.book.folder(desk.project) / "product" / "index.html"
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_text('<meta name="viewport" content="width=device-width">Things we made')
    assert desk.problems() == []
    page.write_text(page.read_text() + "<script src='https://cdn.example/lib.js'></script>")
    assert desk.problems() == ["product/index.html: needs the internet for https://cdn.example/lib.js"]


def test_the_board_says_how_long_something_is_out(settings):
    from datetime import timedelta

    from avc.book import ago, now

    s = sprint(settings, lambda f, l: "")
    p = s.book.start("Lamp", "Mira")
    p.status, p.listed = "listed", (now() - timedelta(minutes=5)).isoformat()
    assert "online for less than an hour" in s._board() and "0 visitors only says that nobody has seen it yet" in s._board()
    assert ago((now() - timedelta(hours=5)).isoformat()) == "5 hours" and ago((now() - timedelta(days=9)).strftime("%Y%m%d")).endswith(" days") and ago("") == ""


def test_a_title_is_only_the_name(settings):
    desk = Desk(Book(settings.state), Shop(settings, Outside(dry_run=True)), None, settings.docs, "Jules", public_url="", have_checked=None, tell_owner=None)
    desk.do(Action("project", '<title>Handwriting Tracer</title>\n<listing title="Handwriting Tracer" price="0">'))
    assert desk.project.title == "Handwriting Tracer"
