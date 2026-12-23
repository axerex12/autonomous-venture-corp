"""The handbook, the notes and the settings, all in the agents' own hands."""
import pytest

from avc.actions import Action, parse_talk
from avc.book import Agent, Book
from avc.memory import HANDBOOK_SIZE, Memory
from avc.protected import BOUNDS
from tests.test_studio import sprint


def test_notes_stay_and_are_found_by_what_is_rare(settings):
    book = Book(settings.state)
    for i in range(30):
        book.memory.add("Tove", f"The lamp page number {i} works.", "lamps")
    book.memory.add("Okko", "Polar takes 5% and 50 cents of a sale.", "Selling")
    p = book.start("Old game", "Mira")
    p.log("dropped because the sound was bad")
    book.save()
    book = Book(settings.state)
    assert len(book.memory.notes) == 31 and book.memory.subjects() == "lamps (30), selling (1)"
    assert book.recall("what does polar take of the lamp page").splitlines()[0].endswith("50 cents of a sale.")
    assert "sound was bad" in book.recall("sound") and book.recall("", "selling").count("\n") == 0
    assert "Nothing" in book.recall("zebra")


def test_old_notes_move_into_the_memory(settings):
    book = Book(settings.state)
    book.studio.team = [Agent(name="Mira", notes=["Buttons were too small."])]
    book.save()
    assert Book(settings.state).memory.of("Mira") == ["Buttons were too small."]


def test_notes_can_be_changed_moved_and_forgotten(tmp_path):
    m = Memory(tmp_path)
    ident = m.add("Mira", "Blue sells.", "colour")
    assert m.add("Mira", "Blue sells.") == ""
    m.change(ident, about="Selling")
    assert m.subjects() == "selling (1)"
    m.change(ident, forget=True)
    assert m.notes == []
    with pytest.raises(LookupError):
        m.change("n7", text="x")


def test_the_handbook_belongs_to_them(settings):
    s = sprint(settings, lambda f, l: "")
    said, actions = parse_talk('Let us change this. <handbook part="How we talk">Only in questions.</handbook><handbook part="How we work"></handbook><handbook part="Plans">Rest.</handbook>')
    s._small_things(s.team[0], actions)
    assert s.book.memory.handbook == {"How we talk": "Only in questions.", "Plans": "Rest."}
    assert "How we talk: Only in questions." in s._board() and "How we work:" not in s._board()
    assert sum(m["who"] == "program" for m in s.talk) == 3  # the others hear about it
    s._small_things(s.team[0], [Action("handbook", "x" * HANDBOOK_SIZE, {"part": "Too long"})])
    assert "Too long" not in s.book.memory.handbook and "make something shorter" in s.talk[-1]["text"]


def test_a_plan_can_change_the_settings_inside_the_bounds(settings):
    s = sprint(settings, lambda f, l: "")
    limited = []
    s.chat.limit = limited.append
    s._settle('<settings minutes="999" messages="12" words="200" team="50" score="9"/><next>selling the lamp</next>\nMira: rest', "Mira")
    kept = s.book.studio.settings
    assert kept == {"minutes": BOUNDS["minutes"][1], "messages": 12, "desk": 10, "words": 200} and limited == [BOUNDS["minutes"][1] * 60]
    s.run()
    again = Book(settings.state)
    assert again.studio.purpose == "selling the lamp" and again.studio.settings["words"] == 200
    assert "What it took lately: thinking alone first" in s._board()


def test_a_sprint_never_gets_longer_than_the_program_allows():
    from avc.chat import Chat, Provider

    chat = Chat([Provider("a", "http://127.0.0.1/x", "m")], seconds=600, clock=lambda: 0.0)
    chat.limit(45 * 60)
    assert chat.seconds_left() == 600
    chat.limit(300)
    assert chat.seconds_left() == 300
