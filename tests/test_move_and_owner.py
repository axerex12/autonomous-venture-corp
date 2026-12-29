"""Moving from the old version, the owner's commands, and the browser."""
import json

from avc.book import Book
from avc.browser import quick_check, use_page
from avc.migrate import migrate
from avc.telegram import command


def test_the_old_state_moves_once_and_no_customer_is_lost(settings):
    state = settings.state
    (state / "sprints").mkdir(parents=True)
    (state / "artifacts/ven_1").mkdir(parents=True)
    (state / "artifacts/ven_1/index.html").write_text("<p>old</p>", encoding="utf-8")
    (state / "artifacts/ven_1.zip.enc").write_text("x", encoding="utf-8")
    (state / "company_state.json").write_text(json.dumps({"sprint_count": 59, "telegram_update_offset": 77, "paused": False}), encoding="utf-8")
    (state / "ventures.json").write_text(json.dumps([
        {"venture_id": "ven_1", "title": "Echoes", "slug": "echoes", "status": "qa_rejected", "price_cents": 0, "thesis": "Music", "external_id": ""},
        {"venture_id": "ven_2", "title": "Sold", "slug": "sold", "status": "published", "price_cents": 900, "external_id": "prod_9", "published_url": "https://s/x"}]), encoding="utf-8")
    (state / "ledger.json").write_text(json.dumps([
        {"entry_id": "e1", "entry_type": "revenue", "amount_cents": 900, "venture_id": "ven_2", "external_ref": "polar_order_o1"},
        {"entry_id": "e2", "entry_type": "revenue", "amount_cents": 900, "venture_id": "ven_2", "simulated": True}]), encoding="utf-8")
    assert migrate(state, settings.docs) and not migrate(state, settings.docs)
    book = Book(state)
    assert book.studio.sprints == 59 and book.studio.telegram_offset == 77 and book.earned("sold") == 900
    assert book.find("Sold").shop["product"] == "prod_9" and book.sales[0]["key"] == "o1"
    assert (state / "artifacts/echoes/product/index.html").is_file() and (state / "ledger.json").is_file()
    assert not (state / "sprints").exists() and not (state / "ventures.json").exists()


def test_owner_commands(settings):
    from avc.book import Request
    book = Book(settings.state)
    book.requests.append(Request(id="r1", who="Mira", title="An account", text="For posting"))
    assert "An account" in command(book, "/requests")
    assert "sees your answer from now on" in command(book, "/yes", "r1", "done, key is ghp_abcdefghijklmnopqrstuvwx")
    assert book.requests[0].status == "yes" and "ghp_" not in book.requests[0].answer
    command(book, "/pause")
    assert book.studio.paused and "Paused" in command(book, "/status")


def test_a_buyer_can_use_a_page(tmp_path):
    (tmp_path / "index.html").write_text("""<title>T</title><meta name=viewport content="width=device-width"><button onclick="n.textContent=+n.textContent+1">Add</button><p id=n>0</p>
        <label>Name <input id=nm oninput="who.textContent='Hi '+nm.value"></label><b id=who></b><canvas width=50 height=50></canvas>""", encoding="utf-8")
    report, picture, errors = use_page(tmp_path, "index.html", "click Add x3\ncheck 3\ntype Name: Bo\ncheck Hi Bo\nclick Missing")
    assert report.count(": ok") == 4 and 'no thing called "Missing"' in report and not errors and picture[:4] == b"\x89PNG"


def test_what_is_wrong_with_a_page_is_found(tmp_path):
    (tmp_path / "index.html").write_text("<meta name=viewport content='width=device-width'><p>x</p><img src=gone.png><script src='https://cdn.example/lib.js'></script><script>nope()</script><div style='width:900px'>w</div>", encoding="utf-8")
    problems = " ".join(quick_check(tmp_path, "index.html")[0])
    for part in ("nope is not defined", "gone.png", "needs the internet for https://cdn.example/lib.js", "wider than the screen"):
        assert part in problems
    (tmp_path / "small.html").write_text("<p>no viewport</p>", encoding="utf-8")
    assert "tiny" in quick_check(tmp_path, "small.html")[0][0]


def test_a_command_beside_a_running_sprint_never_writes_over_it(tmp_path, monkeypatch, capsys):
    from avc import cli
    from avc.locking import SprintProcessLock
    from avc.protected import pause_file
    state = tmp_path / "state"
    state.mkdir()
    monkeypatch.setenv("AVC_STATE_DIR", str(state)), monkeypatch.setenv("AVC_KEEPER", "x")
    Book(state).save()
    before, lock = (state / "studio.json").read_bytes(), SprintProcessLock(state)
    assert lock.acquire(blocking=False)
    try:
        assert cli.main(["yes", "r1", "ok"]) == 3 and "is running" in capsys.readouterr().out and cli.main(["status"]) == 0
        assert cli.main(["pause"]) == 0 and pause_file(state).exists() and (state / "studio.json").read_bytes() == before
    finally:
        lock.release()
    assert cli.main(["resume"]) == 0 and not pause_file(state).exists()


def test_the_owner_hears_about_each_thing_once():
    """2026-12-29: five lines for two products, and the first price ever was only the last of them."""
    from avc.cli import news
    brief, plan = '"Brief — "Pro" for you"', '"Plan"'
    assert news([f"PUBLISHED a new version of {plan} for free", f"PUBLISHED a new version of {brief} for free", f"PUBLISHED a new version of {plan} for free",
                 f"PUBLISHED a new version of {brief} for $5 (it was free)", 'PUBLISHED "Lamp" for free', 'PUBLISHED a new version of "Lamp" for $4.50 (it was free)']) \
        == 'Updated: Plan, free\nUpdated: Brief — "Pro" for you, now $5 (was free)\nNew: Lamp, $4.50'
    assert news([]) == ""
