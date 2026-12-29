"""The agents choose their names and looks, and can see themselves and each other."""
import json
import re
import shutil
from pathlib import Path

import pytest

from avc import avatar
from avc.actions import Action, parse
from avc.book import Book
from avc.browser import NoBrowser, find_browser
from avc.office import write_office
from test_studio import sprint

SITE = Path(__file__).parents[1] / "site"


def test_a_look_is_chosen_from_what_the_office_can_draw():
    mira = avatar.first_look("Mira")
    new = avatar.choose(mira, {"hair": "Hot-Pink", "eyes": "#0F0", "style": "Mohawk", "wears": "cap and scarf, cap", "extra": "grey"} | {"clothes": "navy"})
    assert new == {**mira, "hair": "#e23d8f", "eyes": "#00ff00", "hairStyle": "mohawk", "accessory": "cap scarf", "accent": "#8a8a99", "outfit": "#24305e"}
    assert avatar.words(new) == "peach skin, hot pink mohawk hair, green eyes, navy clothes, wears cap, scarf (gray)"
    assert avatar.choose(new, {"wears": "none"})["accessory"] == "" and mira == avatar.first_look("Mira")
    for wrong in ({"hair": "red;}"}, {"skin": "url(x)"}, {"style": "wig"}, {"wears": "sword"}, {"wears": ", ".join(avatar.WEAR[:6])}, {"onclick": "x"}):
        with pytest.raises(ValueError):
            avatar.choose(mira, wrong)
    assert avatar.first_look("Noor") == avatar.first_look("Noor") and set(avatar.first_look("Noor")) == set(mira)


def test_the_drawing_knows_every_choice():
    art = (SITE / "office" / "office_canvas.js").read_text(encoding="utf-8")
    assert all(re.search(rf"^    {style}: \[", art, re.M) for style in avatar.HAIR)
    assert all(f'wears(look, "{thing}")' in art for thing in avatar.WEAR)


def test_new_looks_and_names_reach_the_office(settings):
    s = sprint(settings, lambda f, l: "Hello.", seconds=500)
    mira, tove = s.team[0], s.team[1]
    note = s.book.memory.add("Mira", "Lamps glow.")
    p = s.book.start("Lamp", "Mira")
    p.check = {"by": "Mira", "passed": True}
    for text in ('<avatar hair="red" style="bob"/> <rename>Wren</rename>', '<avatar hair="plaid"/>'):
        s._small_things(mira, parse(text)[1])
    s._small_things(tove, [Action("rename", "wren"), Action("rename", "Program"), Action("rename", "7")])
    assert mira.look["hairStyle"] == "bob" and mira.name == "Mira" and not tove.next_name  # a running plan goes by the old name
    told = " ".join(m["text"] for m in s.talk)
    assert "Mira is called Wren after this sprint" in told and '"plaid" is no color here' in told and told.count("cannot be called") == 3
    s._add("Mira", "I like it here.")
    s.run()
    book = Book(settings.state)
    wren = book.studio.team[0]
    assert (wren.name, wren.names, wren.next_name, wren.look["hairStyle"]) == ("Wren", ["Mira"], "", "bob")
    assert book.memory.of("Wren") == ["Lamps glow."] and note and book.projects[0].made_by == ["Wren"] and book.projects[0].check["by"] == "Wren"
    write_office(book, settings.docs)
    office = json.loads((settings.docs / "office" / "data.json").read_text(encoding="utf-8"))
    assert office["team"][0]["look"]["hairStyle"] == "bob" and office["team"][0]["names"] == ["Mira"]
    assert {m["who"] for m in office["sprints"][-1]["talk"]} >= {"Wren", "Tove"} and "Mira" not in {m["who"] for m in office["sprints"][-1]["talk"]}
    later = sprint(settings, lambda f, l: "")
    assert "- Wren (before: Mira): peach skin, red bob hair" in later._board() and later._agent("mira") is later.team[0] and later._agent("") is None


def test_an_agent_sees_itself_and_the_others_before_it_speaks(settings, monkeypatch):
    seen = []

    def play(first, last):
        seen.append(last)
        return '<mirror hair="blue" wears="crown"/>' if len(seen) == 1 else 'Blue it is. <avatar hair="blue" wears="crown"/>'
    s = sprint(settings, play)
    monkeypatch.setattr(avatar, "picture", lambda web, people: b"PNG")
    pictures = []
    say = s.chat.say
    s.chat.say = lambda messages, **kw: pictures.append(kw.get("images")) or say(messages, **kw)
    s.chat.sees = True
    text, actions, looked = s._speak(s.team[0], "Hi")
    assert text == "Blue it is." and [a.name for a in actions] == ["avatar"] and looked == ["mirror: a new look"] and pictures == [None, [b"PNG"]]
    assert "- Mira, trying this on: peach skin, blue ponytail hair" in seen[1] and "- Okko: brown skin" in seen[1] and "Nothing has changed yet" in seen[1]
    assert s.team[0].look["accessory"] == "glasses"
    assert "that did not work" in s._mirror(s.team[0], {"style": "wig"})[0]


def test_the_mirror_shows_what_the_office_draws(tmp_path):
    try:
        find_browser()
    except NoBrowser:
        pytest.skip("no browser here")
    shutil.copytree(SITE / "office", tmp_path / "office")
    plain, red = ([("Mira", {**avatar.first_look("Mira"), **change})] for change in ({}, {"hair": "#ff0000"}))
    first, second = avatar.picture(tmp_path, plain), avatar.picture(tmp_path, red)
    assert first[:4] == second[:4] == b"\x89PNG" and first != second
    assert avatar.picture(tmp_path / "none", plain) == b""
