"""The agents' own tools run in the closed browser; their changes to the program are only written down."""
import json

import pytest

from avc import workshop
from avc.actions import parse
from avc.book import Book
from avc.desk import Desk
from avc.protected import Outside
from avc.shop import Shop
from avc.workshop import Workshop, is_merged, result

PNG = "const c = document.querySelector('canvas'); c.getContext('2d').fillRect(0, 0, 9, 9); return c.toDataURL('image/png');"


@pytest.fixture
def desk(settings):
    book = Book(settings.state)
    return Desk(book, Shop(settings, Outside(dry_run=True)), None, settings.docs, "Jules", public_url="", have_checked=None, tell_owner=None)


@pytest.fixture
def program(tmp_path, monkeypatch):
    (tmp_path / "src" / "avc").mkdir(parents=True), (tmp_path / "tests").mkdir()
    (tmp_path / "src/avc/desk.py").write_text("A = 1\nB = 2\n"), (tmp_path / "src/avc/protected.py").write_text("X = 1\n")
    monkeypatch.setattr(workshop, "ROOT", tmp_path)
    return tmp_path


def do(desk, text):
    return [desk.do(a) for a in parse(text)[1]]


def test_a_tool_is_kept_shared_and_makes_real_files(desk, settings):
    do(desk, f'<project>Badge</project><tool name="Square" about="a black square">{PNG}</tool><tool name="up">return input.toUpperCase() + (1 < 2 ? "<note>" : "")</tool>')
    assert "bytes" in do(desk, '<use tool="square" to="product/a.png">x</use>')[0]
    assert (desk.book.folder(desk.project) / "product/a.png").read_bytes().startswith(b"\x89PNG")
    assert do(desk, '<use tool="up">abc</use>') == ["It returned:\nABC<note>"]
    again = Workshop(Book(settings.state))
    assert set(again.tools) == {"square", "up"} and "square: a black square (used 1 times)" in again.told()
    assert "gone" in do(desk, '<tool name="up"></tool>')[0]


def test_a_tool_has_no_internet_and_its_errors_come_back(desk):
    do(desk, '<project>P</project><tool name="net">return await fetch("https://example.com").then(r => "in", e => "shut")</tool><tool name="bad">return nothing.at.all</tool>')
    assert do(desk, '<use tool="net"></use><use tool="bad"></use><use tool="none"></use>') == [
        "It returned:\nshut", "The tool stopped with an error: ReferenceError: nothing is not defined", "<use> did not work: there is no tool none. There are: net, bad"]


def test_a_change_is_only_written_down(desk, program, monkeypatch):
    said = do(desk, '<change title="Bigger A" file="src/avc/desk.py" why="more"><find>A = 1</find><with>A = 5</with></change>')[0]
    assert "still needs a test" in said and (program / "src/avc/desk.py").read_text() == "A = 1\nB = 2\n" and "needs a test first" in desk.workshop.told()
    assert "goes to the owner" in do(desk, '<change title="Bigger A" file="tests/test_a.py">def test_a():\n    assert 5 < 6\n</change>')[0]
    p = desk.workshop.proposals()[0]
    assert result(program, p) == {"src/avc/desk.py": "A = 5\nB = 2\n", "tests/test_a.py": "def test_a():\n    assert 5 < 6\n"} and p["why"] == "more"
    monkeypatch.setenv("AVC_PROPOSALS", f"bigger-a|{workshop._version(p)}|passed\n")
    assert "is with the owner; the tests passed" in desk.workshop.told()
    for name, text in result(program, p).items():
        (program / name).write_text(text)
    assert is_merged(program, p) and "the owner merged it" in desk.workshop.told()


@pytest.mark.parametrize("change, why", [
    ('file="src/avc/protected.py"><find>X = 1</find><with>X = 2</with>', "cannot be changed"), ('file=".github/workflows/sprint.yml">x', "cannot be changed"),
    ('file="src/avc/../avc/protected.py">x = 1', "cannot be changed"), ('file="state/sales.jsonl">x', "cannot be changed"),
    ('file="src/avc/desk.py"><find>C = 1</find><with>x</with>', "0 times"), ('file="src/avc/desk.py"><find>A = 1</find><with>A = (</with>', "would not be Python")])
def test_what_a_change_may_not_do(desk, program, change, why):
    assert why in do(desk, f'<change title="T" {change}</change>')[0] and desk.workshop.proposals() == []


def test_the_workflow_does_not_trust_the_file_either(program):
    for name in ("src/avc/protected.py", "../x.py", ".github/x.py"):
        with pytest.raises(ValueError, match="protected"):
            result(program, {"edits": [{"file": name, "text": "x"}]})


def test_they_can_read_the_program(desk, program):
    assert "src/avc/protected.py (1 lines, cannot be changed)" in do(desk, "<source/>")[0]
    assert do(desk, '<source file="src/avc/desk.py" lines="2-2"/>') == ["2 B = 2"]
    assert "not one of" in do(desk, '<source file="../../.env"/>')[0] and "not one of" in do(desk, '<source file=".env"/>')[0]
    assert json.dumps(desk.workshop.tools) == "{}"


def test_an_empty_preview_picture_is_not_a_broken_one(tmp_path):
    from avc.browser import quick_check

    page = '<!doctype html><title>x</title><p>Drop a picture here and see its colours in the page.</p><img id="preview" alt="">'
    (tmp_path / "index.html").write_text(page)
    assert not [p for p in quick_check(tmp_path, "index.html")[0] if "picture" in p]
    (tmp_path / "index.html").write_text(page + '<img src="gone.png" alt="">')
    assert [p for p in quick_check(tmp_path, "index.html")[0] if "broken picture: gone.png" in p]


def test_copy_buttons_work_without_touching_the_real_clipboard(tmp_path):
    from avc.browser import use_page

    (tmp_path / "index.html").write_text("""<!doctype html><title>x</title><textarea id="t">old way</textarea>
<button onclick="navigator.clipboard.writeText('new way').then(() => this.textContent = 'Copied')">A</button>
<button onclick="t.select(); document.execCommand('copy')">B</button>""")
    report, _, errors = use_page(tmp_path, "index.html", "click A\nclick B")
    assert "Copied to the clipboard: 'new way' | 'old way'" in report and 'button "Copied"' in report and not errors


def test_one_action_that_goes_wrong_does_not_end_the_sprint(desk, monkeypatch):
    do(desk, '<tool name="up">return input.toUpperCase()</tool>')
    assert "no project is open" in do(desk, '<use tool="up" to="product/a.txt">x</use>')[0]  # ended practice sprint b5 on 2026-12-23
    monkeypatch.setattr(desk.book, "recall", lambda *a: 1 / 0)
    assert "an error in the program (ZeroDivisionError)" in do(desk, "<recall>x</recall>")[0]
