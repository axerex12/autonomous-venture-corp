"""Pictures and Colab jobs with a pretend `colab` program: no sign-in, no units, no internet."""
import base64
import io
import json
import sys
import zipfile

import httpx
import pytest

from avc import machines
from avc.actions import Action
from avc.book import Book
from avc.desk import Desk
from avc.machines import MARK, Machines, _unzip
from avc.protected import Outside, Refused
from avc.shop import Shop

FAKE = '''
import json, os, pathlib, sys, time, zipfile
here = pathlib.Path(__file__).parent
args = sys.argv[1:]
with open(here / "calls.jsonl", "a") as f: f.write(json.dumps({"args": args, "env": sorted(os.environ)}) + "\\n")
assert args[:2] == ["--auth", "adc"]
cmd, rest = args[2], args[3:]
mode = (here / "mode").read_text() if (here / "mode").exists() else ""
units = here / "units"
if cmd == "usage": print("Current balance: " + units.read_text() + " compute units\\nUsage rate: 1.7/hr\\nActive assignments: 0")
if cmd == "new":
    if mode == "full": sys.exit("503 no GPU")
    (here / rest[1]).write_text("on")
if cmd == "exec":
    units.write_text(str(float(units.read_text()) - 1.5))
    if mode == "slow": time.sleep(30)
    if mode == "crash": print("Traceback: boom"); sys.exit(1)
    print("made it"); print("AVC DONE")
if cmd == "download":
    with zipfile.ZipFile(rest[3], "w") as z: z.writestr("song.wav", b"RIFF"); z.writestr("../evil.txt", b"x"); z.writestr("a/b.png", b"P")
if cmd == "sessions": print("\\n".join(p.name for p in here.glob("*") if p.is_file() and p.read_text() == "on"))
if cmd == "stop":
    if mode == "stuck": sys.exit("cannot stop")
    if not (here / rest[1]).exists(): sys.exit("Session does not exist")
    (here / rest[1]).unlink()
'''


def hub(licences):
    def answer(request):
        model = request.url.path.removeprefix("/api/models/")
        return httpx.Response(200, json={"tags": ["x", f"license:{licences[model]}"]}) if model in licences else httpx.Response(404)
    return httpx.MockTransport(answer)


@pytest.fixture
def lab(tmp_path, monkeypatch, settings):
    folder = tmp_path / "fake"
    folder.mkdir()
    (folder / "colab.py").write_text(FAKE)
    (folder / "units").write_text("20.0")
    monkeypatch.setattr(machines, "COLAB", [sys.executable, str(folder / "colab.py")])
    monkeypatch.setattr(machines.time, "sleep", lambda s: None)
    monkeypatch.setenv("POLAR_ACCESS_TOKEN", "KEY-polar")
    settings.colab_credentials, settings.polar_access_token = str(folder / "adc.json"), "KEY-polar-1234"
    m = Machines(settings, Outside(dry_run=False), Book(settings.state), hub({"good/one": "apache-2.0", "bad/one": "cc-by-nc-4.0"}))
    m.calls = lambda: [json.loads(line) for line in (folder / "calls.jsonl").read_text().splitlines()]
    m.on = lambda: [p.name for p in folder.glob(MARK + "*")]
    m.folder = folder
    return m


def test_a_script_goes_out_and_files_come_back(lab, settings):
    book = lab.book
    desk = Desk(book, Shop(settings, lab.out), None, settings.docs, "Jules", public_url="", have_checked=None, tell_owner=None, machines=lab)
    desk.do(Action("project", "Song"))
    said = desk.do(Action("colab", "print('la')", {"to": "product", "gpu": "t4", "minutes": "5"}))
    assert "BUT a/b.png is not a real PNG" in said  # what cost units is kept, also when it is not right
    assert "Done." in said and "1.5 units used, 18.5 left" in said and "made it" in said
    assert sorted(f.name for f in book.files(book.projects[0])) == ["b.png", "song.wav"] and not list(settings.state.rglob("evil.txt"))
    commands = [c["args"][2] for c in lab.calls()]
    assert commands == ["usage", "new", "exec", "download", "stop", "usage"] and lab.on() == []
    assert all("--keep" not in c["args"] and "POLAR_ACCESS_TOKEN" not in c["env"] for c in lab.calls())
    assert "18.5" in lab.how() and "1.5 units" in lab.how()


@pytest.mark.parametrize("mode", ["crash", "slow", "full"])
def test_the_machine_is_always_released(lab, mode, monkeypatch):
    (lab.folder / "mode").write_text(mode)
    if mode == "slow":
        real = lab._colab
        monkeypatch.setattr(lab, "_colab", lambda *a, seconds=120: real(*a, seconds=5 if a[0] == "exec" else seconds))
    if mode == "full":
        with pytest.raises(Refused, match="no machine was free"):
            lab.job("Jules", "x")
    else:
        said, files = lab.job("Jules", "x")
        assert "failed" in said and not files
    assert lab.on() == [] and lab.data["jobs"][-1]["released"]


def test_a_machine_that_will_not_stop_is_reported_and_stopped_later(lab):
    (lab.folder / "mode").write_text("stuck")
    lab.job("Jules", "x")
    assert lab.data["jobs"][-1]["released"] is False and lab.release_all() == lab.on() != []
    (lab.folder / "mode").write_text("")
    (lab.folder / "my-own-notebook").write_text("on")
    assert lab.release_all() == [] and lab.on() == [] and (lab.folder / "my-own-notebook").exists()


def test_it_can_never_buy_or_keep(lab):
    for args in (("pay",), ("logout",), ("ssh",), ("run", "x.py"), ("new", "--keep"), ("auth",)):
        with pytest.raises(Refused, match="not allowed"):
            lab._colab(*args)


def test_no_units_means_no_colab(lab):
    (lab.folder / "units").write_text("0.0")
    with pytest.raises(Refused, match="used up"):
        lab.job("Jules", "x")
    assert not lab.ready and "colab" not in lab.how() and [c["args"][2] for c in lab.calls()] == ["usage"]


def test_keys_and_models_that_may_not_be_sold_stay_out(lab):
    with pytest.raises(Refused, match="keys never go"):
        lab.job("Jules", "x = 'KEY-polar-1234'")
    for script, models in (("pipe = X.from_pretrained('bad/one')", ""), ("x", "bad/one"), ("y = 1", "good/one, who/knows")):
        with pytest.raises(Refused, match="licence"):
            lab.job("Jules", script, models=models)
    assert "new" not in [c["args"][2] for c in lab.calls()]
    assert "Done." in lab.job("Jules", "pipe = X.from_pretrained('good/one')")[0]


def test_practice_never_starts_a_machine(lab):
    lab.out.dry_run = True
    with pytest.raises(Refused, match="practice"):
        lab.job("Jules", "x")
    assert lab.balance() is None and lab.release_all() == [] and not (lab.folder / "calls.jsonl").exists() and "<colab" not in lab.how()


def test_free_pictures(settings):
    asked = []

    def answer(request):
        asked.append(request)
        return httpx.Response(200, json={"result": {"image": base64.b64encode(b"JPEG").decode()}, "success": True})

    m = Machines(settings, Outside(dry_run=True), Book(settings.state), httpx.MockTransport(answer))
    assert m.how() == ""
    settings.cloudflare_api_token, settings.cloudflare_account_id = "KEY-cf", "acc"
    assert m.picture("a red lamp") == b"JPEG" and asked[0].url.path.endswith("/accounts/acc/ai/run/@cf/black-forest-labs/flux-1-schnell")
    assert "59 left" in m.how() and "KEY" not in (settings.state / "machines.json").read_text()
    m.data["pictures"] = {next(iter(m.data["pictures"])): machines.PICTURES_A_DAY}
    with pytest.raises(Refused, match="tomorrow"):
        m.picture("another")


def test_too_many_files_are_refused(tmp_path):
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as z:
        for i in range(machines.MAX_FILES + 1):
            z.writestr(f"{i}.txt", b"x")
    (tmp_path / "x.zip").write_bytes(data.getvalue())
    with pytest.raises(Refused):
        _unzip(tmp_path / "x.zip")
