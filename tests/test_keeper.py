"""Live sprints on this PC: the keys stay with the keeper, and a whole sprint goes from a git repository back into it."""
import json
import os
import subprocess
import sys
import threading
from multiprocessing.connection import Listener

import httpx
import pytest

from avc import keeper
from avc.keeper import Borrow, Keeper, Keys, live, sprint_env, stand_in
from avc.protected import Outside, Refused

KEYS = {"POLAR_ACCESS_TOKEN": "polar_real_1234567", "TELEGRAM_BOT_TOKEN": "99:telegram_real", "TELEGRAM_CHAT_ID": "5", "BLUESKY_APP_PASSWORD": "blue-real-pass", "CLOUDFLARE_API_TOKEN": "cf_real_123456",
        "AVC_ARTIFACT_KEY": "a-real-vault-key-of-more-than-32-letters", "AVC_PLACE_1_KEY": "place_real_12345", "AVC_PLACE_1_KEY_SITE": "api.example.com", "GEMINI_API_KEY": "gem_real_1234567"}


@pytest.fixture
def kept(tmp_path):
    seen = []

    def server(request):
        seen.append(request)
        if "createSession" in request.url.path:
            return httpx.Response(200, json={"did": "did:x", "accessJwt": "jwt-real-access", "refreshJwt": "jwt-real-refresh"})
        return httpx.Response(200, json={"echo": request.headers.get("authorization", ""), "body": request.content.decode("utf-8", "replace")})

    k = Keeper(KEYS, root=tmp_path, folder=tmp_path, practice=False, transport=httpx.MockTransport(server))
    listener = Listener(authkey=b"x" * 32)
    threading.Thread(target=k.serve, args=(listener,), daemon=True).start()
    k.net = Borrow(listener.address, (b"x" * 32).hex())
    k.seen = seen
    yield k
    listener.avc_closed = True
    listener.close()


def auth(name):
    return {"Authorization": f"Bearer {stand_in(name)}"}


def test_the_service_gets_the_key_and_the_sprint_never_does(kept):
    out = Outside(dry_run=False, transport=kept.net)
    got = out.ask("x", "POST", "https://api.polar.sh/v1/products/", headers=auth("POLAR_ACCESS_TOKEN"), json={"name": "Lamp"})
    assert kept.seen[0].headers["authorization"] == "Bearer polar_real_1234567" and got["echo"] == "Bearer AVCKEY_POLAR_ACCESS_TOKEN_YEK" and "Lamp" in got["body"]
    session = out.ask("x", "POST", "https://bsky.social/xrpc/com.atproto.server.createSession", json={"password": stand_in("BLUESKY_APP_PASSWORD")})
    assert "blue-real-pass" in kept.seen[1].content.decode() and "real" not in json.dumps(session)
    out.ask("x", "POST", "https://bsky.social/xrpc/com.atproto.repo.createRecord", headers={"Authorization": f"Bearer {session['accessJwt']}"}, json={})
    assert kept.seen[2].headers["authorization"] == "Bearer jwt-real-access"


@pytest.mark.parametrize("name, method, url", [
    ("POLAR_ACCESS_TOKEN", "POST", "https://evil.example/v1/products/"), ("POLAR_ACCESS_TOKEN", "POST", "https://api.polar.sh.evil.example/v1/products/"),
    ("POLAR_ACCESS_TOKEN", "POST", "https://api.polar.sh/v1/payouts/"), ("POLAR_ACCESS_TOKEN", "POST", "https://api.polar.sh/v1/refunds/"), ("POLAR_ACCESS_TOKEN", "DELETE", "https://api.polar.sh/v1/files/1"),
    ("POLAR_ACCESS_TOKEN", "GET", "https://api.polar.sh/v1/files/../payouts/"), ("POLAR_ACCESS_TOKEN", "GET", "http://api.polar.sh/v1/orders/"), ("GEMINI_API_KEY", "POST", "https://api.polar.sh/v1/files/"),
    ("CLOUDFLARE_API_TOKEN", "POST", "https://api.cloudflare.com/client/v4/zones/1/dns_records"), ("AVC_PLACE_1_KEY", "POST", "https://api.other.example/x"),
    ("AVC_ARTIFACT_KEY", "POST", "https://api.polar.sh/v1/files/"), ("BLUESKY_APP_PASSWORD", "POST", "https://bsky.social/xrpc/com.atproto.server.deleteAccount")])
def test_a_key_goes_nowhere_else(kept, name, method, url):
    with pytest.raises(Refused, match="keeper"):
        Outside(dry_run=False, transport=kept.net).ask("x", method, url, headers=auth(name))
    assert kept.seen == []


def test_there_is_a_most_for_each_day_and_pause_shuts_the_door(kept, tmp_path):
    out = Outside(dry_run=False, transport=kept.net)
    for _ in range(5):
        out.ask("x", "POST", "https://api.example.com/posts", headers=auth("AVC_PLACE_1_KEY"))
    with pytest.raises(Refused, match="most there can be"):
        out.ask("x", "POST", "https://api.example.com/posts", headers=auth("AVC_PLACE_1_KEY"))
    (tmp_path / "PAUSED").touch()
    with pytest.raises(Refused, match="paused"):
        out.ask("x", "POST", "https://api.polar.sh/v1/products/", headers=auth("POLAR_ACCESS_TOKEN"))
    chat = f"https://api.telegram.org/bot{stand_in('TELEGRAM_BOT_TOKEN')}/sendMessage"
    out.ask("x", "POST", chat, json={"chat_id": "5", "text": "Paused."})
    with pytest.raises(Refused, match="paused"):
        out.ask("x", "POST", chat, json={"chat_id": "@channel", "text": "Buy!"})
    out.ask("x", "GET", "https://api.polar.sh/v1/orders/", headers=auth("POLAR_ACCESS_TOKEN"))
    with pytest.raises(Refused):
        out.signed(stand_in("NOSTR"), 1, "hi", [])


def test_the_keeper_signs_for_nostr(kept):
    from avc import nostr

    event = Outside(dry_run=False, transport=kept.net).signed(stand_in("NOSTR"), 1, "hello", [])
    assert event["content"] == "hello" and event["pubkey"] == nostr.public_key(bytes.fromhex(nostr.key_from(KEYS["AVC_ARTIFACT_KEY"])))


def test_the_sprint_starts_without_any_key(monkeypatch):
    monkeypatch.setenv("POLAR_ACCESS_TOKEN", "from-the-outside"), monkeypatch.setenv("GH_TOKEN", "gh-secret"), monkeypatch.setenv("AVC_LLM_BACKEND", "pc")
    env = sprint_env(KEYS, "a", "b")
    assert not [k for k, v in env.items() if "real" in v or v in ("from-the-outside", "gh-secret")]
    assert env["POLAR_ACCESS_TOKEN"] == stand_in("POLAR_ACCESS_TOKEN") and env["TELEGRAM_CHAT_ID"] == "5" and env["AVC_LLM_BACKEND"] == "pc" and env["AVC_ARTIFACT_VAULT_READY"] == "true"
    assert "AVC_ARTIFACT_KEY" not in env and "GROQ_API_KEY" not in env


def test_keys_are_kept_unreadable_and_outside_the_repository(tmp_path):
    keys = Keys(tmp_path / "k")
    keys.put("polar_access_token", " polar_real_1 ")
    with pytest.raises(ValueError):
        keys.put("SOMETHING", "x")
    with pytest.raises(ValueError, match="address"):
        keys.put("AVC_PLACE_1_KEY", "x")
    keys.put("AVC_PLACE_1_KEY", "x", "api.example.com")
    assert Keys(tmp_path / "k").all["POLAR_ACCESS_TOKEN"] == "polar_real_1"
    if sys.platform == "win32":
        assert b"polar" not in keys.path.read_bytes()
    assert not Keys().path.is_relative_to(keeper.Path(__file__).resolve().parents[1])


SPRINT = """
import os, pathlib, sys
from avc import keeper
net = keeper.borrow()
root = pathlib.Path.cwd()
got = net.ask({"method": "GET", "url": "https://api.polar.sh/v1/orders/", "headers": [["Authorization", "Bearer " + os.environ["POLAR_ACCESS_TOKEN"]]], "body": ""})
(root / "state" / "seen.txt").write_text(str(sorted(os.environ.items())) + str(got))
(root / "docs").mkdir(exist_ok=True); (root / "docs" / "index.html").write_text("new")
sys.exit(1 if "--practice" in sys.argv else 0)
"""


def test_a_whole_live_sprint_from_git_to_git(tmp_path, monkeypatch):
    git = lambda where, *a: subprocess.run(["git", "-C", str(where), "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false", *a], check=True, capture_output=True, text=True).stdout  # noqa: E731
    away, first, here = tmp_path / "away.git", tmp_path / "first", tmp_path / "here"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(away)], check=True), subprocess.run(["git", "clone", "-q", str(away), str(first)], check=True, capture_output=True)
    (first / "state").mkdir(), (first / "state" / "a.txt").write_text("1"), (first / "sprint.py").write_text(SPRINT), (first / ".gitignore").write_text("PAUSED\n")
    git(first, "add", "-A"), git(first, "commit", "-q", "-m", "1"), git(first, "push", "-q", "origin", "HEAD:main")
    subprocess.run(["git", "clone", "-q", str(away), str(here)], check=True, capture_output=True)
    (first / "state" / "a.txt").write_text("2"), git(first, "commit", "-qam", "2"), git(first, "push", "-q", "origin", "HEAD:main")  # newer than what is here
    keys = Keys(tmp_path / "k")
    keys.all = dict(KEYS)
    monkeypatch.setenv("PYTHONPATH", str(keeper.Path(keeper.__file__).parents[1])), monkeypatch.setenv("GH_TOKEN", "gh-secret")
    run = dict(seconds=60, keys=keys, transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"items": [r.headers["authorization"]]})), command=[sys.executable, str(here / "sprint.py")])
    assert live(here, here / "state", **run) == 0
    git(first, "pull", "-q", "origin", "main")
    seen = (first / "state" / "seen.txt").read_text()
    assert (first / "docs" / "index.html").read_text() == "new" and (first / "state" / "a.txt").read_text() == "2"
    assert "real" not in seen and "gh-secret" not in seen and '"200' not in seen and "'status': 200" in seen
    # a crash, or the owner's `avc yes`, leaves changed records: they are stored and the next sprint goes on
    (here / "state" / "a.txt").write_text("a sale from before the crash")
    (first / "other.txt").write_text("x"), git(first, "add", "-A"), git(first, "commit", "-qm", "3"), git(first, "push", "-q", "origin", "HEAD:main")
    assert live(here, here / "state", **run) == 0
    git(first, "pull", "-q", "origin", "main")
    assert (first / "state" / "a.txt").read_text() == "a sale from before the crash"
    # paused: stored, but the website does not go online; after /resume it does
    before = git(away, "rev-parse", "main")
    (here / "PAUSED").touch(), (here / "docs" / "index.html").write_text("bad page")
    assert live(here, here / "state", **{**run, "command": [sys.executable, "-c", ""]}) == 0 and git(away, "rev-parse", "main") == before
    (here / "PAUSED").unlink()
    assert live(here, here / "state", **{**run, "command": [sys.executable, "-c", ""]}) == 0 and git(away, "show", "main:docs/index.html") == "bad page"
    # another sprint at work: nothing of it is stored
    before = git(away, "rev-parse", "main")
    busy = [sys.executable, "-c", "import pathlib, sys; pathlib.Path('state/half.txt').write_text('half'); sys.exit(3)"]
    assert live(here, here / "state", **{**run, "command": busy}) == 3 and "half" in git(here, "status", "--porcelain") and git(away, "rev-parse", "main") == before
    lock = keeper.SprintProcessLock(keys.folder, lock_filename=".live.lock")
    assert lock.acquire(blocking=False) and live(here, here / "state", **run) == 3
    lock.release()
    # the program's own files are somebody's work: not touched, and the owner hears about it
    told, sprint = [], (here / "sprint.py").read_text()
    (here / "sprint.py").write_text("by hand")
    keys.all["TELEGRAM_CHAT_ID"] = "7"
    assert live(here, here / "state", **{**run, "transport": httpx.MockTransport(lambda r: told.append(r) or httpx.Response(200, json={}))}) == 4
    assert len(told) == 1 and "clean folder" in told[0].content.decode()
    (here / "sprint.py").write_text(sprint)
    # the same record changed on both sides: nothing is lost, nothing is half merged, and the owner hears about it
    git(first, "fetch", "-q", "origin"), git(first, "reset", "-q", "--hard", "origin/main")
    (first / "state" / "a.txt").write_text("there"), git(first, "commit", "-qam", "4"), git(first, "push", "-q", "origin", "HEAD:main")
    (here / "state" / "a.txt").write_text("here")
    assert live(here, here / "state", **{**run, "transport": httpx.MockTransport(lambda r: told.append(r) or httpx.Response(200, json={}))}) == 6 and len(told) == 2 and (here / "state" / "a.txt").read_text() == "here" and not (here / ".git" / "rebase-merge").exists()
    before = git(away, "rev-parse", "main")
    (here / "docs" / "index.html").write_text("x")
    assert live(here, here / "state", practice=True, **run) == 0 and git(away, "rev-parse", "main") == before


def test_trying_it_out_tells_that_the_vault_key_is_wrong(tmp_path, capsys):
    from avc.artifact_vault import lock
    (tmp_path / "state/artifacts/lamp").mkdir(parents=True), (tmp_path / "state/artifacts/lamp/a.txt").write_text("a")
    lock(tmp_path / "state", "o" * 40)
    keys = Keys(tmp_path / "k")
    for key, code in (("", 6), ("n" * 40, 6), ("o" * 40, 0)):
        keys.all = {"AVC_ARTIFACT_KEY": key}
        assert live(tmp_path, tmp_path / "state", seconds=60, practice=True, keys=keys, command=[sys.executable, "-c", "open('ran', 'a').write('x')"]) == code
        assert ("lamp.zip.enc" in capsys.readouterr().out) is (code == 6)
    assert (tmp_path / "ran").read_text() == "xxx"  # practising goes on without the key


def test_a_sprint_that_hangs_is_ended(tmp_path, monkeypatch):
    keys = Keys(tmp_path / "k")
    monkeypatch.setattr(keeper.time, "sleep", keeper.time.sleep)
    assert live(tmp_path, tmp_path / "state", seconds=-897, practice=True, keys=keys, command=[sys.executable, "-c", "import time; time.sleep(60)"]) == 124
    assert os.path.exists(tmp_path)


def test_a_stand_in_written_in_a_post_never_becomes_the_key(kept):
    """The names of the stand-ins are public, so a web page can ask an agent to write one down. It has to stay a harmless word."""
    out = Outside(dry_run=False, transport=kept.net)
    words = " ".join(stand_in(n) for n in KEYS)
    out.ask("x", "POST", "https://api.example.com/posts", headers=auth("AVC_PLACE_1_KEY"), json={"text": f"Look: {words}"})
    out.ask("x", "POST", f"https://api.telegram.org/bot{stand_in('TELEGRAM_BOT_TOKEN')}/sendMessage", json={"chat_id": "@channel", "text": words})
    out.ask("x", "POST", "https://api.polar.sh/v1/products/", headers=auth("POLAR_ACCESS_TOKEN"), json={"description": words})
    assert len(kept.seen) == 3 and "99:telegram_real" in str(kept.seen[1].url) and kept.seen[0].headers["authorization"] == "Bearer place_real_12345"
    for request in kept.seen:
        assert words in request.content.decode() and not any(v in request.content.decode() for k, v in KEYS.items() if len(v) > 8 and "SITE" not in k)
    with pytest.raises(Refused):  # nor in an address, where a site could show it
        out.ask("x", "POST", f"https://api.example.com/posts?text={stand_in('AVC_PLACE_1_KEY')}", json={})


def test_git_never_changes_what_the_agents_made(tmp_path):
    """Windows turns line endings around on a fresh clone; then a checked product would look changed."""
    from pathlib import Path

    git = lambda *a, at=tmp_path / "a": subprocess.run(["git", "-C", str(at), "-c", "core.autocrlf=true", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false", *a], check=True, capture_output=True)  # noqa: E731
    (tmp_path / "a/state/artifacts/lamp").mkdir(parents=True)
    (tmp_path / "a/state/artifacts/lamp/index.html").write_bytes(b"<p>\none\r\ntwo\n</p>")
    (tmp_path / "a/.gitattributes").write_bytes((Path(__file__).parents[1] / ".gitattributes").read_bytes())
    git("init", "-q"), git("add", "-A"), git("commit", "-qm", "x")
    git("clone", "-q", str(tmp_path / "a"), str(tmp_path / "b"), at=tmp_path)
    assert (tmp_path / "b/state/artifacts/lamp/index.html").read_bytes() == b"<p>\none\r\ntwo\n</p>"


def test_everything_that_runs_beside_the_keys_is_protected():
    from avc.protected import is_protected
    code = "import sys, avc.keeper; print(' '.join(m for m in sys.modules if m.split('.')[0] == 'avc'))"
    beside = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True, env={**os.environ, "PYTHONPATH": str(keeper.Path(keeper.__file__).parents[1])}).stdout.split()
    assert "avc.artifact_vault" in beside
    assert [m for m in beside if not is_protected("src/avc/__init__.py" if m == "avc" else f"src/{m.replace('.', '/')}.py")] == []
