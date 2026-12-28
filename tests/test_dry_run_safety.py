"""Practice mode must never publish, sell, send or spend, and never touch the real files."""
import ast
import hashlib
from pathlib import Path

import httpx
import pytest

from avc import cli
from avc.book import Book, Project
from avc.config import Settings
from avc.dryrun import practice_copy
from avc.protected import Outside, Refused
from avc.places import Places
from avc.shop import Shop
from avc.telegram import Telegram

SRC = Path(cli.__file__).parent
KEYS = dict(polar_access_token="k", telegram_bot_token="1:t", telegram_chat_id="5", bluesky_handle="h", bluesky_app_password="p", devto_api_key="d",
            goatcounter_code="code", goatcounter_api_token="g", github_repo_slug="o/r")


def _forbidden(request):
    raise AssertionError(f"practice mode reached {request.method} {request.url}")


def fingerprint(folder):
    return {p.relative_to(folder).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest() for p in folder.rglob("*") if p.is_file()}


def test_every_way_out_is_shut(settings):
    s = settings.model_copy(update=KEYS)
    out = Outside(dry_run=True, transport=httpx.MockTransport(_forbidden))
    shop, book, p = Shop(s, out), Book(s.state), Project(slug="x", title="X", price_cents=500, shop={"product": "p1"})
    assert "practice" in shop.put_on_sale(p, b"zip", "https://x", lambda: None)
    shop.take_off_sale(p)
    places = Places(s, out, book)
    for place in ("bluesky", "dev.to"):
        assert places.post("Mira", place, "text", title="t", url="https://x") == place
    places.news()
    shop.count_visits(book)
    assert shop.book_sales(book) == 0 and book.sales == []
    Telegram(s, out).send("hello")
    assert Telegram(s, out).read(book) == [] and book.studio.telegram_offset == 0
    assert len(out.would_have) >= 5


def test_a_whole_practice_sprint_changes_nothing_real(settings, monkeypatch):
    s = settings.model_copy(update={**KEYS, "sprint_seconds": 700})
    book = Book(s.state)
    book.projects.append(Project(slug="old", title="Old", price_cents=500, status="listed", shop={"product": "p1"}))
    book.save()
    book.add_sale("o1", "old", 500, "usd")
    s.docs.mkdir()
    (s.docs / "index.html").write_text("real", encoding="utf-8")
    before = fingerprint(s.state), fingerprint(s.docs)
    real_state, real_docs = s.state, s.docs
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", lambda self, request: _forbidden(request) if request.method != "GET" or "polar" in str(request.url)
                        or "telegram" in str(request.url) else httpx.Response(404))
    assert cli.sprint(s, mock=True) == 0
    assert (fingerprint(real_state), fingerprint(real_docs)) == before or set(fingerprint(real_state)) - set(before[0]) <= {".sprint.lock"}
    assert s.dry_run and s.state != real_state


def test_live_needs_an_explicit_false():
    assert Settings().dry_run is True
    with pytest.raises(ValueError):
        Settings(dry_run="maybe")


@pytest.mark.parametrize("why", ["mock", "local"])
def test_a_pretend_or_local_model_only_practises(settings, monkeypatch, why):
    s = settings.model_copy(update={"dry_run": False, "llm_backend": "local" if why == "local" else "cloud"})
    monkeypatch.setattr(cli, "practice_copy", lambda x: (_ for _ in ()).throw(RuntimeError("practice")))
    with pytest.raises(RuntimeError, match="practice"):
        cli.sprint(s, mock=why == "mock")
    assert s.dry_run


def test_only_the_door_and_the_readers_use_the_network():
    """A new module that talks to the internet by itself would get around practice mode."""
    users = {p.name for p in SRC.glob("*.py") for n in ast.walk(ast.parse(p.read_text(encoding="utf-8")))
             if isinstance(n, (ast.Import, ast.ImportFrom)) for name in ([a.name for a in n.names] if isinstance(n, ast.Import) else [n.module or ""])
             if name.split(".")[0] in ("httpx", "requests", "urllib3", "aiohttp", "smtplib") or name == "urllib.request"}
    assert users == {"chat.py", "web.py", "protected.py", "shop.py", "machines.py", "keeper.py"}
    shop = (SRC / "shop.py").read_text(encoding="utf-8")
    assert shop.count("httpx.get(") == 1 and "httpx.post" not in shop and "httpx.Client" not in shop
    web = (SRC / "web.py").read_text(encoding="utf-8")
    assert '"POST"' not in web and ".post(" not in web


def test_there_is_no_way_to_spend_or_push():
    code = "\n".join(p.read_text(encoding="utf-8") for p in SRC.glob("*.py") if p.name != "keeper.py")  # only `avc live` pushes, after the sprint (test_keeper.py)
    for call in ("git push", '"push"', "gh pr", "payouts", "os.system", "shell=True"):
        assert call not in code
    assert sorted(p.name for p in SRC.glob("*.py") if "subprocess" in p.read_text(encoding="utf-8")) == ["browser.py", "gaming.py", "keeper.py", "machines.py"]  # git and the sprint itself, the closed browser, Google's colab program, which protected.py limits, and two fixed questions to ClipForge
    asks = [ast.unparse(n.args[0]) for p in SRC.glob("*.py") for n in ast.walk(ast.parse(p.read_text(encoding="utf-8"))) if isinstance(n, ast.Call) and ast.unparse(n.func) in ("ask", "gaming.ask")]
    assert set(asks) == {"GAME", "FREE"}  # nothing an agent writes ever reaches it


def test_the_practice_folder_may_not_be_inside_the_real_one(tmp_path):
    with pytest.raises(ValueError):
        practice_copy(Settings(root_dir=tmp_path, dry_run_dir=tmp_path / "state" / "x"))


def test_a_refusal_never_shows_a_key():
    out = Outside(dry_run=False, transport=httpx.MockTransport(lambda r: httpx.Response(403, json={"detail": "no"})))
    with pytest.raises(Refused) as exc:
        out.ask("send", "POST", "https://api.telegram.org/botSECRET/sendMessage")
    assert "SECRET" not in str(exc.value) and "403: no" in str(exc.value)
