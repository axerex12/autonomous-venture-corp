from avc.actions import file_body, parse, parse_talk


def test_speech_and_actions_are_told_apart():
    said, actions = parse('I looked. <search>music boxes</search> Then <agree/> it is')
    assert said == "I looked.  Then  it is"
    assert [(a.name, a.body) for a in actions] == [("search", "music boxes"), ("agree", "")]


def test_a_file_may_contain_things_that_look_like_actions():
    _, (a, b) = parse('<write file="product/a.html"><search><try>1</try></search></write><ready/>')
    assert (a.name, a.args["file"], a.body, b.name) == ("write", "product/a.html", "<search><try>1</try></search>", "ready")


def test_a_message_that_was_cut_off_is_marked():
    _, (a,) = parse('<write file=product/a.js>let a = 1; <done>')
    assert not a.whole and a.body == "let a = 1; <done>"
    _, actions = parse("<propose>a plan <agree/>")
    assert [x.name for x in actions] == ["propose", "agree"]


def test_code_fence_around_a_file_is_removed():
    assert file_body("\n```html\n<p>hi</p>\n```\n") == "<p>hi</p>\n"
    assert file_body("a ``` b") == "a ``` b\n"


def test_votes_written_the_way_the_room_shows_them():
    said, (a,) = parse_talk("Good point.\n\n[agree]")
    assert said == "Good point." and a.name == "agree"
    assert parse_talk("[is against the plan] No.")[1][0].name == "disagree"
    said, (a,) = parse_talk("Like this:\n[proposes] A lamp\nMira: make it")
    assert (said, a.name, a.body) == ("Like this:", "propose", "A lamp\nMira: make it")
    assert parse_talk("I saw [agreement] and [1]")[1] == []


def test_talking_about_an_action_does_not_use_it():
    said, actions = parse_talk("I will use `<ask title=\"x\">` when needed, not now.")
    assert said == "I will use ask when needed, not now." and actions == []


def test_a_field_can_be_filled_in_the_ways_people_write_it(tmp_path):
    from avc.browser import field_and_value, use_page

    for line, wanted in {'Email: a@b.c': ("Email", "a@b.c"), '"feeling: x" with Hello world': ("feeling: x", "Hello world"),
                         'text box "Your name" = Ann': ("Your name", "Ann"), '"Hello" into Name': ("Name", "Hello"),
                         "input[type=text]: hi": ("input[type=text]", "hi"), "Hello world": ("", "Hello world")}.items():
        assert field_and_value(line) == wanted
    (tmp_path / "a.html").write_text('<textarea id="theBox" placeholder="anything"></textarea><p id=o></p><script>'
                                     'theBox.oninput = () => o.textContent = "got " + theBox.value</script>')
    for step in ("fill anything with one", "type one", "fill #theBox: one", 'fill textarea with "one"'):
        assert "got one" in use_page(tmp_path, "a.html", step)[0], step
