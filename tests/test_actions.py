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
                         'hello into "a phrase, a word..."': ("a phrase, a word...", "hello"),
                         'text box "Your name" = Ann': ("Your name", "Ann"), '"Hello" into Name': ("Name", "Hello"),
                         "input[type=text]: hi": ("input[type=text]", "hi"), "Hello world": ("", "Hello world"), "Hi! in the textarea": ("", "Hi!"), "A cat in the hat": ("", "A cat in the hat")}.items():
        assert field_and_value(line) == wanted
    (tmp_path / "a.html").write_text('<textarea id="theBox" placeholder="anything"></textarea><p id=o></p><script>'
                                     'theBox.oninput = () => o.textContent = "got " + theBox.value</script>')
    for step in ("fill anything with one", "type one", "fill #theBox: one", 'fill textarea with "one"'):
        assert "got one" in use_page(tmp_path, "a.html", step)[0], step


def test_stray_tags_do_not_end_up_in_a_plan():
    assert parse_talk("<propose>Jules makes it</studio>Name</studio>")[1][0].body == "Jules makes itName"


def test_a_blind_agent_hears_what_looks_wrong(tmp_path):
    from avc.browser import use_page
    (tmp_path / "bad.html").write_text('<body style="background:#111"><p style="color:#222">secret</p><p style="color:#eee;font-size:8px">small print</p>'
                                       '<div style="position:relative;color:#fff;height:80px"><b style="position:absolute">One word</b><i style="position:absolute">Two word</i></div>')
    said = use_page(tmp_path, "bad.html", "")[0]
    assert 'hard to read, contrast 1.2: "secret"' in said and 'tiny letters (8px): "small print"' in said and 'lies over "One word": "Two word"' in said
    (tmp_path / "good.html").write_text('<body style="background:#fff"><h1>Hello</h1><p>Some words <a href="#">a link</a></p><label>Name <input></label><button>Go</button>')
    assert "How it looks" not in use_page(tmp_path, "good.html", "")[0]


def test_a_page_that_wants_a_file_can_be_tried(tmp_path):
    from avc.browser import use_page
    (tmp_path / "a.html").write_text('<input type=file hidden id=f><p id=o></p><script>f.onchange = async () => o.textContent = f.files[0].name + " " '
                                     '+ (f.files[0].type == "image/png" ? (await createImageBitmap(f.files[0])).width : (await f.files[0].text()).slice(0, 4))</script>')
    assert "test.png 1200" in use_page(tmp_path, "a.html", "upload png")[0]
    assert "test.csv name" in use_page(tmp_path, "a.html", "upload a csv")[0]
    (tmp_path / "b.html").write_text("Hi")
    assert "FAILED, the page has no file field" in use_page(tmp_path, "b.html", "upload png")[0]


def test_a_control_can_be_clicked_with_the_name_from_the_list(tmp_path):
    from avc.browser import use_page
    (tmp_path / "p").mkdir()
    (tmp_path / "p" / "index.html").write_text("<p>arrived</p>")
    (tmp_path / "a.html").write_text('<a href="p/"><b>Patternpress</b><p>Type a phrase, get a visual pattern. Shapes, rotations and colors.</p></a>'
                                     '<button onclick="o.textContent=1+ +o.textContent">Add one</button><p id=o>0</p>')
    for step in ('click link "Patternpress Type a phrase, get a visual pattern. Shapes, ro"', 'click "Patternpress" link', "click on the link 'Patternpress'", "click Patternpress"):
        assert "arrived" in use_page(tmp_path, "a.html", step)[0], step
    for step in ('click button "Add one" x3', 'click "Add one" x3', "click Add one x3"):
        assert "3" in use_page(tmp_path, "a.html", step)[0].split("Things to press")[0].splitlines(), step


def test_the_tool_format_a_model_was_trained_on_is_understood():
    """Seen with the local model on 2026-12-23."""
    for text, wanted in {'Let me look.<tool_call>\n<function=recall about="svg"/>': ("recall", "", {"about": "svg"}), '<tool_call>\n<function=recall about="svg"/>\n</s>': ("recall", "", {"about": "svg"}),
                         '<tool_call>\n<function=read for="the state">noll.pages.dev</read>': ("read", "noll.pages.dev", {"for": "the state"}),
                         '<tool_call>\n<function=read>\n<parameter=for="all projects">https://a.example/</read>\n</tool_call>': ("read", "https://a.example/", {"for": "all projects"}),
                         "<tool_call>\n<function=read>\n<parameter=url>\na.example\n</parameter>\n<parameter=for>\nprices\n</parameter>\n</function>\n</tool_call>": ("read", "a.example", {"for": "prices"}),
                         '<tool_call>\n<function=recall about="sprint-62-end">\n</recall>': ("recall", "", {"about": "sprint-62-end"}),
                         '<!-- note about="sprint-62">Three tools live.</note> -->': ("note", "Three tools live.", {"about": "sprint-62"}), '<!-- note about="s">Okko looks. -->': ("note", "Okko looks. ", {"about": "s"}),
                         "<tool_call>\n<function=search>\n<parameter=query>\nlamp prices\n</parameter>\n</function>\n</tool_call>": ("search", "lamp prices", {})}.items():
        said, actions = parse_talk(text)
        assert [(a.name, a.body, a.args) for a in actions] == [wanted] and "tool_call" not in said and "function" not in said, text
    assert parse_talk("I will look.<tool_call>") == ("I will look.", [])


def test_a_link_that_is_only_a_picture_has_a_name(tmp_path):
    from avc.browser import use_page
    png = "data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7"
    (tmp_path / "a.html").write_text(f'<a href="b.html"><img src="{png}" alt="Lamp" width=50 height=50></a> <a href="c.html"><img src="{png}" width=50 height=50></a>')
    (tmp_path / "b.html").write_text("<p>arrived</p>")
    seen = use_page(tmp_path, "a.html", "")[0]
    assert 'link "Lamp"; link without a name to c.html' in seen and "arrived" in use_page(tmp_path, "a.html", "click Lamp")[0]


def test_a_file_is_what_its_name_says(settings):
    """2026-12-23: a studio shared its website with a picture that was SVG text called og-image.png."""
    from avc.book import Book
    from avc.desk import Desk
    from avc.protected import Outside
    from avc.shop import Shop

    desk = Desk(Book(settings.state), Shop(settings, Outside(dry_run=True)), None, settings.docs, "Mira", public_url="", have_checked=lambda *a: 1 / 0, tell_owner=None)
    for a in ('<project>Lamp</project>', '<write file="product/index.html"><!doctype html><title>Lamp</title><p>A lamp for your desk.</p></write>', '<listing title="Lamp" price="0">A lamp.</listing>'):
        desk.do(parse(a)[1][0])
    assert "call it .svg" in desk.do(parse('<write file="product/og.png"><svg xmlns="http://www.w3.org/2000/svg"></svg></write>')[1][0])
    assert "saved" in desk.do(parse('<write file="product/og.svg"><svg xmlns="http://www.w3.org/2000/svg"></svg></write>')[1][0])
    (desk.book.folder(desk.project) / "product" / "old.wav").write_text("beep")  # from before this rule
    assert "old.wav is not a real WAV file" in desk.do(parse("<ready/>")[1][0])


def test_the_only_field_is_found_under_a_wrong_name_and_that_is_said(tmp_path):
    from avc.browser import use_page
    """2026-12-23: buyers wrote "type hello world: Hello World", and called a tool that worked broken."""
    (tmp_path / "one.html").write_text("<input placeholder='a phrase' oninput='o.textContent = `got ${value}`'><p id=o></p>")
    (tmp_path / "two.html").write_text("<input placeholder='a phrase'><input placeholder='a name'>")
    said = use_page(tmp_path, "one.html", "type hello world: Ann")[0]
    assert "got Ann" in said and 'the only field there is; it is not called "hello world"' in said
    assert 'FAILED, there is no field called "hello world"' in use_page(tmp_path, "two.html", "type hello world: Ann")[0]


def test_the_picture_is_taken_after_the_page_has_drawn(tmp_path):
    """2026-12-23: the screen was caught before a tool drew, three teammates saw "faint dots", and the studio wanted to stop."""
    from avc.browser import use_page
    (tmp_path / "a.html").write_text("<body style='margin:0'><input oninput=\"setTimeout(() => { document.body.style.background = '#c00'; o.textContent = 'drawn' }, 400)\"><p id=o>empty</p>")
    run = "run const i = document.querySelector('input'); i.value = 'x'; i.dispatchEvent(new Event('input'))"
    said, picture, _ = use_page(tmp_path, "a.html", run)
    blank = use_page(tmp_path, "a.html", "look")[1]
    assert "drawn" in said and picture != blank


def test_type_and_press_enter_in_one_step(tmp_path):
    from avc.browser import use_page
    (tmp_path / "a.html").write_text("<input placeholder='a word' onkeydown=\"if (event.key === 'Enter') o.textContent = `[${value}]`\"><p id=o></p>")
    assert "[ocean]" in use_page(tmp_path, "a.html", "type ocean in the text field and press Enter")[0]


def test_a_label_next_to_a_field_is_its_name(tmp_path):
    """2026-12-23: a buyer could not type in a guide with five fields, because their labels only stood next to them."""
    from avc.browser import use_page
    (tmp_path / "a.html").write_text("<label>Seed: </label><input id=x1 value=1><label>Type a word: </label><input id=x2 oninput='o.textContent = `[${value}]`'><p id=o></p>")
    said = use_page(tmp_path, "a.html", "type word: ocean")[0]
    assert "[ocean]" in said and "Type a word" in said.split("Things to press")[1]


def test_steps_the_way_agents_really_write_them(tmp_path):
    """2026-12-24: a tool for lists of words looked broken, because \\n was typed as two characters."""
    from avc.browser import use_page
    (tmp_path / "a.html").write_text("<textarea placeholder=words oninput='o.textContent = `${value.split(String.fromCharCode(10)).length} lines [${value}]`'></textarea>"
                                     "<a href='#x' onclick='o.textContent = \"went\"'>Palette Pattern</a><p id=o></p>")
    for steps, seen in {"type words: ocean\\nember\\nmoss": "3 lines", 'type "ocean blue" in the text field': "[ocean blue]", "type words: a\nclear the words": "1 lines []",
                        "click the Palette Pattern link": "went", "run some javascript (document.title = 'x'; document.querySelector('#o').textContent = 'ran')": "ran"}.items():
        said = use_page(tmp_path, "a.html", steps)[0]
        assert seen in said and "FAILED" not in said, (steps, said)


def test_more_steps_from_real_sprints(tmp_path):
    from avc.browser import use_page
    (tmp_path / "a.html").write_text("<meta charset=utf-8><label>Words (one per line)<textarea oninput='o.textContent = value'></textarea></label><label>Resolution<select onchange='o.textContent = value'><option value=1>3000 \u00d7 2250 px"
                                     "<option value=12>1200 \u00d7 900 px</select></label><label>Frames<select onchange='o.textContent = value'><option value=600>600 (rich)<option value=300>300 (balanced)</select></label><p id=o></p>", encoding="utf-8")
    (tmp_path / "b.html").write_text("<input placeholder='Hex colors' oninput='o.textContent = value'><p id=o></p>")
    for page, step, seen in (("a", "choose resolution 1200\u00d7900", "12"), ("a", "choose frames 300", "300"), ("a", "choose Frames: 300 (balanced)", "300"), ("a", "type ocean in the text box Words (one per line)", "ocean"),
                             ("a", "type words (all of them): moss", "moss"), ("b", "type #E63946, #F1FAEE:", "#E63946, #F1FAEE"), ("a", "run javascript in the page: o.textContent = 'ran'", "ran"),
                             ("a", "clear the words and type: ocean (then press Enter) ember", "ocean ember"), ("a", "run this javascript in the console: o.textContent = 'ran2'", "ran2"),
                             ("a", "type words: ocean\nember\nclick at 5,5", "ocean ember"), ("a", "type in words: ocean, ember", "ocean, ember"), ("a", "run const t = 'two lines';\no.textContent = t", "two lines")):
        said = use_page(tmp_path, f"{page}.html", step)[0]
        assert "FAILED" not in said and seen in said.split("Text on the page:")[1].split("Things to press")[0].splitlines(), (step, said)


def test_an_address_inside_the_read_tag_is_understood():
    for text in ('Look.<read for="the price" https://a.example/x>\nThen on.', 'Look.<read for="the price" url="https://a.example/x"/>\nThen on.', 'Look.<read https://a.example/x for="the price"></read>\nThen on.'):
        said, (a,) = parse(text)
        assert (a.name, a.body, a.args) == ("read", "https://a.example/x", {"for": "the price"}) and said == "Look.\nThen on."


def test_who_cannot_see_hears_which_pictures_there_are(tmp_path):
    from avc.browser import use_page
    (tmp_path / "a.html").write_text("<p>x</p><img alt='Three prints on a wall' src='a.svg'><img src='gone.png'>")
    (tmp_path / "a.svg").write_text('<svg xmlns="http://www.w3.org/2000/svg" width="300" height="200"><rect width="9" height="9"/></svg>')
    said = use_page(tmp_path, "a.html", "")[0]
    assert '"Three prints on a wall" 300x200' in said and '"gone.png"' not in said


def test_the_only_text_field_beside_a_choice_is_found(tmp_path):
    from avc.browser import use_page
    (tmp_path / "a.html").write_text("<textarea placeholder='warm autumn leaves' oninput='o.textContent = value'></textarea><select><option>5<option>6</select><input type=checkbox><p id=o></p>")
    assert "in the only field there is" in (said := use_page(tmp_path, "a.html", "type words: dawn")[0]) and "dawn" in said.split("Text on the page:")[1].split("Things to press")[0]


def test_press_works_for_keys_and_for_buttons(tmp_path):
    from avc.browser import use_page
    (tmp_path / "a.html").write_text("<button onclick='o.textContent += ` made`'>Generate</button><p id=o></p><script>onkeydown = e => { o.textContent += ` ${e.key}` }</script>")
    said = use_page(tmp_path, "a.html", "press Generate\npress ArrowUp\npress the left arrow key\npress a\npress Esc")[0]
    assert "made ArrowUp ArrowLeft a Escape" in said and "FAILED" not in said


def test_a_silent_music_box_is_told_apart_from_one_that_plays(tmp_path):
    from avc.browser import use_page
    page = "<title>Box</title><button onclick=\"{}; document.body.append('Playing')\">Play</button>"
    context = "const c = new AudioContext()"
    quiet = "UklGRiwAAABXQVZFZm10IBAAAAABAAEAQB8AAEAfAAABAAgAZGF0YQgAAACAgICAgICAgA=="
    for name, code in {"silent": context, "tone": f"{context}, o = c.createOscillator(); o.connect(c.destination); o.start()",
                       "buffer": f"{context}, s = c.createBufferSource(); s.buffer = c.createBuffer(1, 9, 8000); s.connect(c.destination); s.start()",
                       "file": f"new Audio('data:audio/wav;base64,{quiet}').play()"}.items():
        (tmp_path / f"{name}.html").write_text(page.format(code), encoding="utf-8")
        said = use_page(tmp_path, f"{name}.html", "click Play")[0]
        assert "Playing" in said and f"Sounds it has started since it was opened: {'none' if name == 'silent' else '1'}" in said, said
