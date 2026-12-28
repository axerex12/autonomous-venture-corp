"""Whole sprints and conversations with pretend models."""
import re

from avc.actions import Action
from avc.book import Book, Project
from avc.chat import OutOfTime
from avc.cli import report
from avc.desk import FILES, Desk
from avc.protected import Outside
from avc.shop import Shop
from avc.studio import TALK, WHO_WE_ARE, Sprint


class Script:
    """Answers with what `play` returns for each prompt."""

    sees, can_look, used, providers, last = False, False, {}, [], ""

    def __init__(self, play, seconds=2700):
        self.play, self.left, self.prompts = play, seconds, []

    def seconds_left(self):
        return self.left

    def limit(self, seconds):
        pass

    def calls_left(self):
        return 1000

    def say(self, messages, **kw):
        self.left -= 10
        self.prompts.append(messages)
        return self.play(messages[1]["content"], messages[-1]["content"])


class NoWeb:
    def search(self, words):
        return f"1. About {words}\n   https://a.example/\n   A FACT"

    def read(self, url):
        return "page"


def sprint(settings, play, **kw):
    book = Book(settings.state)
    return Sprint(book, Script(play, **kw), Shop(settings, Outside(dry_run=True)), NoWeb(), settings.docs, public_url="https://s.example", seed=1)


def me(prompt):
    return re.findall(r"You are (\w+)\. How", prompt)[-1]


def test_talk_goes_on_until_everybody_agrees(settings):
    """Two change their mind only after a better plan; there is no fixed number or order of messages."""
    def play(first, last):
        who = me(first)
        if "What is on your mind" in first:
            return f"{who} thinks alone."
        if "no plan on the table" in first and "off the table" in first:
            return "Smaller! <propose>A small thing\nTove: make it\nOkko: write about it</propose>" if who == "Tove" else "Hm."
        if "no plan on the table" in first:
            return "Let us. <propose>A big thing\nMira: all of it</propose>"
        if "A big thing" in first.split("----")[1] and "For it" in first:
            return "Smaller! <propose>A small thing\nTove: make it\nOkko: write about it</propose>" if who == "Tove" else "No, too big. <disagree/>"
        return "Yes, because it is small. <agree/>"

    s = sprint(settings, play)
    s._first_thoughts()
    plan, jobs = s._converse()
    assert plan.startswith("A small thing") and [(a.name, job) for a, job in jobs] == [("Tove", "make it"), ("Okko", "write about it")]
    assert s.talk[-1]["text"] == "Everybody agreed to Tove's plan."


def test_first_thoughts_add_to_what_was_said_instead_of_repeating_it(settings):
    s = sprint(settings, lambda first, last: f"UNIQUE-{me(first)}")
    s._first_thoughts()
    assert len(s.talk) == 4 and [m[1]["content"].count("UNIQUE") for m in s.chat.prompts] == [0, 1, 2, 3]
    assert "Say something else that is on your mind" in s.chat.prompts[1][1]["content"]


def test_what_was_looked_up_is_there_before_the_agent_speaks(settings):
    s = sprint(settings, lambda first, last: "<search>boxes</search>" if "A FACT" not in last else "I read A FACT about boxes.")
    text, _, looked = s._speak(s.team[0], "Talk.")
    assert text == "I read A FACT about boxes." and looked == ["search: boxes"]


def test_who_is_spoken_to_answers_next(settings):
    s = sprint(settings, lambda f, l: "")
    s._add("Mira", "Okko, is that true?")
    assert s._next(None, {"Mira": 0}).name == "Okko"
    s._add("Okko", "Yes, Mira.")
    assert s._next(None, {"Mira": 0, "Okko": 1}).name in ("Tove", "Jules")  # not the same two for ever


def test_an_agent_does_not_speak_for_others(settings):
    s = sprint(settings, lambda f, l: "")
    assert s._own_words(s.team[0], "Mira: I like it.\n\nTove: Me too!\nJules: And me.") == "I like it."


def test_a_plan_can_change_the_team_and_the_name(settings):
    s = sprint(settings, lambda f, l: "")
    s._settle('<studio>Night Shift</studio><invite name="Bo">I draw.</invite><goodbye name="Tove"/>\nBo: draw', "Mira")
    assert s.book.studio.name == "Night Shift" and [a.name for a in s.team] == ["Mira", "Jules", "Okko", "Bo"]


def test_jobs_are_found_also_when_a_plan_is_one_paragraph(settings):
    s = sprint(settings, lambda f, l: "")
    _, jobs = s._settle("Put the lamp out. Tove: finish the page. Mira: check the text, then rest.", "Okko")
    assert [(a.name, job) for a, job in jobs] == [("Tove", "finish the page."), ("Mira", "check the text, then rest.")]


def test_no_agreement_ends_when_time_does(settings):
    s = sprint(settings, lambda f, l: "I am not sure." if "For it" not in f else "<disagree/>", seconds=700)
    assert s.run() == "done" and s.decisions == 0
    assert "conversation ends here" in " ".join(m["text"] for m in s.talk)


def test_prompts_do_not_say_what_to_make():
    """The rule of this version: prompts say what agents can do, never what to make."""
    text = (WHO_WE_ARE + TALK).lower()
    for steer in ("boring", "target", "for example, a", "you should make", "profitable niche", "$19", "demand evidence", "the owner wants", "the owner likes"):
        assert steer not in text


def test_the_program_not_the_agent_counts(settings):
    book = Book(settings.state)
    desk = Desk(book, Shop(settings, Outside(dry_run=True)), NoWeb(), settings.docs, "Mira", public_url="https://s.example",
                have_checked=lambda p, w: {"by": "Tove", "passed": False, "says": "It does nothing."}, tell_owner=lambda *a: "")
    desk.do(Action("project", "Thing"))
    desk.do(Action("write", "<title>T</title><meta name=viewport content='width=device-width'><p>hello there</p>", {"file": "product/index.html"}))
    desk.do(Action("listing", "It says hello.", {"title": "Thing", "price": "4"}))
    assert "has not passed" in desk.do(Action("publish"))
    assert "NOT PASSED" in desk.do(Action("ready")) and "has not passed" in desk.do(Action("publish"))
    assert book.score() == {"working": 0, "earned_cents": 0}


def test_a_change_after_the_check_needs_a_new_check(settings):
    book = Book(settings.state)
    desk = Desk(book, Shop(settings, Outside(dry_run=True)), NoWeb(), settings.docs, "Mira", public_url="https://s.example",
                have_checked=lambda p, w: {"by": "Tove", "passed": True, "says": "Good."}, tell_owner=lambda *a: "")
    for a in (Action("project", "Thing"), Action("write", "<title>T</title><meta name=viewport content='width=device-width'><p>hello there</p>", {"file": "index.html"}),
              Action("listing", "It says hello.", {"price": "4"}), Action("ready")):
        desk.do(a)
    desk.do(Action("edit", "<find>hello</find><with>goodbye</with>", {"file": "product/index.html"}))
    assert "has not passed" in desk.do(Action("publish"))
    desk.do(Action("ready"))
    assert "is out" in desk.do(Action("publish")) and book.projects[0].status == "listed"
    assert "Buy for $4" in (settings.docs / "p/thing/index.html").read_text(encoding="utf-8")
    assert not (settings.docs / "p/thing/app").exists() and "hello" not in "".join(f.read_text(encoding="utf-8") for f in settings.docs.rglob("*.html") if "goodbye" in f.read_text(encoding="utf-8"))


def test_files_stay_inside_the_project(settings):
    desk = Desk(Book(settings.state), Shop(settings, Outside(dry_run=True)), NoWeb(), settings.docs, "Mira", public_url="", have_checked=None, tell_owner=None)
    desk.do(Action("project", "Thing"))
    for name in ("../../../x.txt", "product/../../x.txt", "C:/x.txt", "product/a:b", ""):
        assert "did not work" in desk.do(Action("write", "x", {"file": name})), name


def test_the_website_is_tried_with_the_other_pages_around_it(settings):
    book = Book(settings.state)
    book.projects.append(Project(slug="lamp", title="Lamp", text="Light.", status="listed"))
    (settings.docs / "p/lamp").mkdir(parents=True)
    (settings.docs / "p/lamp/index.html").write_text("<p>the lamp page</p>", encoding="utf-8")
    desk = Desk(book, Shop(settings, Outside(dry_run=True)), NoWeb(), settings.docs, "Mira", public_url="https://s.example",
                have_checked=lambda p, w: {"by": "Tove", "passed": True, "says": "Good."}, tell_owner=lambda *a: "")
    assert "Lamp" in desk.do(Action("project", "our website"))
    page = ("<title>S</title><meta name=viewport content='width=device-width'><p id=n>?</p><a href='p/lamp/'>Go</a>"
            "<script>fetch('products.json').then(r => r.json()).then(l => n.textContent = l[0].title)</script>")
    desk.do(Action("write", page, {"file": "product/index.html"}))
    desk.do(Action("write", "[]", {"file": "product/products.json"}))
    said = desk.do(Action("try", "check Lamp\nclick Go\ncheck the lamp page", {"file": "product/index.html"}))
    assert said.count(": ok") == 3, said
    desk.do(Action("ready"))
    assert "is out" in desk.do(Action("publish"))
    assert "Lamp" in (settings.docs / "products.json").read_text(encoding="utf-8") and (settings.docs / "p/lamp/index.html").is_file()


def test_later_sprints_remember(settings):
    s = sprint(settings, lambda f, l: "We made the lighthouse." if "diary entry" in f else "Hello.", seconds=500)
    s.run()
    later = sprint(settings, lambda f, l: "")
    later.book.studio.sprints += 1
    assert "We made the lighthouse." in later._board()
    assert "Hello." in later.book.recall("hello everyone")


def test_a_stopped_sprint_does_not_report_an_older_diary(settings):
    """2026-12-28: a sprint the owner stopped sent the summary of the one before it."""
    def stopped(f, l):
        raise OutOfTime("the owner paused the studio or started a game")
    s = sprint(settings, lambda f, l: "We made the lighthouse." if "diary entry" in f else "Hello.", seconds=500)
    assert "We made the lighthouse." in report(s.book, s, s.run(), "")
    later = sprint(settings, stopped)
    said = report(later.book, later, later.run(), "")
    assert later.book.studio.diary and "lighthouse" not in said and "It ended early: the owner paused the studio or started a game" in said


def test_everybody_named_in_a_loose_plan_gets_work(settings):
    s = sprint(settings, lambda f, l: "")
    _, jobs = s._settle("One tool (Jules builds it), a page around it (Mira), tested before it goes out (Tove). Jules decides the name.", "Okko")
    assert [a.name for a, _ in jobs] == ["Jules", "Mira", "Tove"]
    _, jobs = s._settle("I just make it.", "Okko")
    assert [(a.name, job) for a, job in jobs] == [("Okko", "I just make it.")]


def test_a_buyer_without_a_verdict_blocks_nothing(settings):
    book = Book(settings.state)
    answers = [{"by": "Tove", "passed": False, "says": ""}, {"by": "Okko", "passed": True, "works": True, "honest": True, "allowed": True, "says": "It works."}]
    desk = Desk(book, Shop(settings, Outside(dry_run=True)), NoWeb(), settings.docs, "Mira", public_url="https://s.example",
                have_checked=lambda p, who: answers.pop(0), tell_owner=lambda *a: "")
    for a in (Action("project", "Lamp"), Action("write", '<!doctype html><meta name="viewport" content="width=device-width"><p>Light</p>', {"file": "product/index.html"}), Action("listing", "A lamp.", {"price": "0"})):
        desk.do(a)
    assert "no verdict" in desk.do(Action("ready")) and not book.projects[0].check
    assert "PASSED" in desk.do(Action("ready")) and "is out" in desk.do(Action("publish"))


def test_a_buyer_that_keeps_trying_is_asked_for_its_verdict(settings):
    """It used to hear that only when nothing had happened, and so never came to one."""
    def play(first, last):
        return '<verdict works="yes" honest="yes" allowed="yes">It lights up.</verdict>' if "That was the last look" in last else '<try file="index.html">look</try>'

    s = sprint(settings, play)
    p = s.book.start("Lamp", "Mira")
    p.text = "A lamp."
    (s.book.folder(p) / "product").mkdir(parents=True)
    (s.book.folder(p) / "product" / "index.html").write_text("<p>Light</p>")
    assert s._buyer(p, "Mira")["passed"]


def test_a_yes_has_to_be_shown_once_and_can_still_become_a_no(settings):
    """On 2026-12-23 a buyer passed four text styles, and one of them did nothing."""
    def play(first, last):
        if "You say yes to all three" in last:
            return '<try file="index.html">click Glitch</try>'
        if "Glitch did nothing" in last:
            return '<verdict works="yes" honest="no" allowed="yes">Glitch gives the text back unchanged.</verdict>'
        return '<verdict works="yes" honest="yes" allowed="yes">All styles work.</verdict>' if "A style page" in last else '<try file="index.html">look</try>'

    s = sprint(settings, play)
    p = s.book.start("Styles", "Mira")
    p.text = "Two styles: Banner and Glitch."
    (s.book.folder(p) / "product").mkdir(parents=True)
    (s.book.folder(p) / "product" / "index.html").write_text("<p id=o>A style page</p><button onclick=\"o.textContent='Glitch did nothing'\">Glitch</button>")
    check = s._buyer(p, "Mira")
    assert not check["passed"] and check["works"] and "unchanged" in check["says"]


def test_stray_line_breaks_are_no_message(settings):
    s = sprint(settings, lambda f, l: "")
    assert s._own_words(s.team[0], "<br>") == "" and s._own_words(s.team[0], "One.<br/>Two.") == "One.\nTwo."
    assert s._own_words(s.team[0], "**Mira:**\n\nEight minutes.") == "Eight minutes."


def test_a_plan_that_says_name_before_each_name(settings):
    s = sprint(settings, lambda f, l: "")
    _, jobs = s._settle("Make a lamp.\nName: Tove \u2014 finds out what lamps do\nName: Jules - draws it", "Mira")
    assert [(a.name, job) for a, job in jobs] == [("Tove", "finds out what lamps do"), ("Jules", "draws it")]
    assert "Mira: what Mira does" in s._how_to_talk() and "{lines}" not in s._how_to_talk()


def test_silence_is_not_put_in_the_conversation_and_ends(settings):
    s = sprint(settings, lambda f, l: "<br>")
    s.book.studio.settings["messages"] = 6
    s.board = s._board()
    assert s._converse() is None and [m["who"] for m in s.talk] == ["program"]


def lamp(s, page="<!doctype html><meta name=viewport content=width=device-width><title>Lamp</title><p id=o>A lamp</p><script>if (new URLSearchParams(location.search).get('on')) o.textContent = 'It glows'</script>"):
    p = s.book.start("Lamp", "Mira")
    p.text = "A lamp that glows."
    (s.book.folder(p) / "product").mkdir(parents=True)
    (s.book.folder(p) / "product" / "index.html").write_text(page)
    return p


def test_a_wrong_no_gets_one_second_opinion_from_somebody_else(settings):
    """2026-12-23: a buyer said no to a feature that worked, and that version could never be checked again."""
    heard, says = [], ["no", "yes", "yes"]

    def play(first, last):
        if "THE LISTING" in last:
            heard.append(last)
            return '<try file="index.html?on=1">look</try>'
        return f'<verdict works="{says[len(heard) - 1]}" honest="yes" allowed="yes">It does not glow.</verdict>'

    from avc.actions import Action
    from avc.desk import Desk
    s = sprint(settings, play)
    p = lamp(s)
    desk = Desk(s.book, s.shop, None, s.docs, "Mira", public_url="", have_checked=s._buyer, tell_owner=None)
    desk.project = p
    said = desk.do(Action("ready"))
    first = p.check["by"]
    assert "NOT PASSED" in said and "one second opinion" in said and "against it" not in heard[0]
    assert any("It glows" in m["content"] for m in s.chat.prompts[1])  # an address with something after the ? can be tried
    assert "PASSED" in desk.do(Action("ready")) and p.check["by"] not in (first, "Mira") and p.check["passed"] and "It does not glow" in heard[1]
    p.check["passed"] = False
    assert "already checked twice" in desk.do(Action("ready")) and len(heard) == 2


def test_whoever_changes_three_things_hears_which_are_not_online(settings):
    replies = iter(["<project>Lamp</project><edit file=\"product/index.html\"><find>A lamp</find><with>A good lamp</with></edit>", "<project>Song</project>", "<done>All fixed.</done>", "<done>Really.</done>"])
    s = sprint(settings, lambda f, l: next(replies))
    p = lamp(s)
    p.status, p.digest = "listed", s.book.digest(p)
    s._at_desk(s.team[0], "Fix the lamp.", "fix it", s.chat.seconds_left() - 900)
    told = next(m["content"] for m in s.chat.prompts[-1] if "Visitors do not get" in m["content"])
    assert '"Lamp": the changes are not online' in told and "Song" not in told


def test_votes_in_other_clothes_count():
    """2026-12-23: the room said **agree/** twelve times and nothing started."""
    from avc.actions import parse_talk
    for text, vote in {"**agree/**": "agree", "**agree/** \u2014 but only because I trust you.": "agree", "**disagree/**": "disagree", "`<agree/>`": "agree", "agree/ and go": "agree", "**<agree/>**": "agree",
                       "**disagree**\n\nOkko raised a real point.": "disagree", "**Agree.** Go.": "agree"}.items():
        assert [a.name for a in parse_talk(text)[1]] == [vote], text
    for text in ("I could write `<agree/>` but I will not.", "We agree/disagree a lot.", "They agree with that."):
        assert parse_talk(text)[1] == [], text


def test_a_plan_nobody_is_against_starts_after_two_rounds(settings):
    said = []

    def play(first, last):
        me = last.rsplit("You are ", 1)[1].split(".")[0].split(",")[0]
        said.append(me)
        if len(said) == 1:
            return "Let us. <propose>Make a lamp.\nMira: makes it</propose>"
        return "Sure. <agree/>" if me in ("Mira", "Tove", "Jules") else "I am still thinking."

    s = sprint(settings, play)
    s.board = s._board()
    plan, jobs = s._converse()
    assert "Make a lamp." in plan and [a.name for a, _ in jobs] == ["Mira"]
    assert "nobody is against it" in s.talk[-1]["text"] or "Everybody agreed" in s.talk[-1]["text"]


def test_the_right_project_lies_open(settings):
    """2026-12-23: a project called Title was opened for every plan with the word title in it."""
    s = sprint(settings, lambda f, l: "")
    for title in ("Title", "Palette", "Palette Pattern", "Our website"):
        s.book.start(title, "Mira")
    assert s.book.named("fixes the og:titles on the homepage and links Palette Pattern")[0].slug == "website"
    assert s.book.named("tries Palette Pattern on a phone")[0].title == "Palette Pattern" and not s.book.named("makes something new")
    from avc.actions import Action
    from avc.desk import Desk
    desk = Desk(Book(settings.state.parent / "other"), s.shop, None, s.docs, "Mira", public_url="", have_checked=None, tell_owner=None)
    assert "needs a name of its own" in desk.do(Action("project", "Title")) and desk.book.projects == []


def test_a_talk_in_circles_starts_anew_once_and_then_ends(settings):
    """2026-12-23: twenty-five messages about whether to stop talking."""
    seen = []

    def play(first, last):
        seen.append(last)
        return "<read>https://a.example/</read>" if len(seen) % 2 and "What you found" not in last else "We go round and round."

    s = sprint(settings, play)
    s.board = s._board()
    s._add("Mira", "OLD TALK", looked=["read: https://a.example/"])
    assert s._converse() is None
    facts = [m["text"] for m in s.talk if m["kind"] == "fact"]
    assert len(facts) == 2 and "walk alone" in facts[0] and "ends here" in facts[1]
    assert "OLD TALK" in seen[0] and "OLD TALK" not in seen[-1] and "OLD TALK" in s._transcript(400, whole=True)
    assert len(s.talk) < 45


def test_thinking_aloud_is_no_message():
    from avc.actions import parse_talk
    assert parse_talk("**Thinking Process:**\n\nThe user wants me to write as Okko.") == ("", [])
    said, actions = parse_talk("Thinking Process: hm, a lamp. <propose>Make a lamp.</propose>")
    assert said == "" and actions[0].body == "Make a lamp."
    assert parse_talk("My thinking process: slow.")[0] == "My thinking process: slow."


def test_a_no_has_to_be_shown_once_and_stays_when_it_is_right(settings):
    """2026-12-23: five of six buyers said no because of something they had not tested or that nobody had promised."""
    asked = []

    def play(right):
        def answer(first, last):
            if "You say no to honest" in last:
                asked.append(last)
                return f'<verdict works="yes" honest="{"no" if right else "yes"}" allowed="yes">I tried it now.</verdict>'
            if "Show it before it goes out" in last:
                return '<verdict works="yes" honest="yes" allowed="yes">Shown.</verdict>'
            return '<verdict works="yes" honest="no" allowed="yes">I did not test the glow.</verdict>' if "A lamp" in last and "THE LISTING" not in last else '<try file="index.html">look</try>'
        return answer

    for right in (True, False):
        s = sprint(settings, play(right))
        s.book = Book(settings.state.parent / f"right-{right}")
        assert s._buyer(lamp(s), "Mira")["passed"] is not right
    assert len(asked) == 2 and "not tested is not the same as not true" in asked[0]


def test_the_diary_is_words_and_finds_the_name_everybody_uses(settings):
    """2026-12-23: a studio that called itself Murmur had no name in the program, and a diary in JSON."""
    replies = iter(['{"studio": {"name": "Murmur"}, "diary": "We made a lamp."} <studio>Murmur</studio>', "We slept. <studio>Lampking</studio>"])
    s = sprint(settings, lambda f, l: next(replies))
    s.board = s._board()
    s._add("Mira", "What are we?")
    s._add("Okko", "Murmur, quiet tools.")
    s._remember()
    assert s.book.studio.name == "Murmur" and s.book.studio.diary[-1].endswith("): We made a lamp.")
    s.book.studio.name = ""
    s._remember()
    assert s.book.studio.name == ""  # nobody has said that one


def test_a_buyer_knows_what_only_buyers_get(settings):
    """2026-12-23: two buyers thought the files in the zip were public, and the studio dropped its first paid product."""
    def play(first, last):
        if "THE LISTING" in last:
            return '<try file="index.html">look</try><try file="page:index.html">look</try><view file="index.html"/>'
        return '<verdict works="yes" honest="yes" allowed="yes">It is a lamp.</verdict>'

    s = sprint(settings, play)
    p = lamp(s)
    p.price_cents = 500
    s._buyer(p, "Mira")
    asked = heard = "\n".join(m["content"] for m in s.chat.prompts[0])
    assert "Only who has paid gets the files in the zip" in asked and "never on\nthe website" in FILES
    assert heard.count("[from the zip, which only buyers have]") == 2 and heard.count("[the public page, which everybody can see]") == 1
    assert "A lamp" in heard


def test_the_picture_shows_the_thing_in_use(settings):
    """2026-12-23: a drawing tool had a picture of its empty canvas on the studio's website."""
    s = sprint(settings, lambda f, l: "")
    p = lamp(s, "<!doctype html><meta name=viewport content=width=device-width><title>Lamp</title><p>A lamp</p><button onclick=\"document.body.style.background='#fc0'\">Light</button>")
    desk = Desk(s.book, s.shop, None, s.docs, "Mira", public_url="", have_checked=None, tell_owner=None)
    desk.project, picture = p, s.book.folder(p) / "picture.png"
    assert desk.problems() == []
    dark = picture.read_bytes()
    for steps in ("click Light", "phone"):  # the small screen after it does not count
        desk.do(Action("try", steps, {"file": "product/index.html"}))
    desk.problems()
    assert picture.read_bytes() == desk.covers[p.slug] != dark


def test_a_plan_most_are_against_is_off_the_table(settings):
    """2026-12-23: a plan its own maker had taken back stayed on the table, and all four said why eight times."""
    said, tables = [], []

    def play(first, last):
        tables.append(last.split("----")[-1])
        said.append(1)
        if len(said) == 1:
            return "Let us. <propose>Sell the moon.\nMira: sells it</propose>"
        if "Sell the moon" in tables[-1]:
            return "Nobody owns it. <disagree/>"
        return "Then a lamp. <propose>Make a lamp.\nMira: makes it</propose>" if "There is no plan" in tables[-1] else "Yes. <agree/>"

    s = sprint(settings, play)
    s.board = s._board()
    plan, _ = s._converse()
    facts = [m["text"] for m in s.talk if m["kind"] == "fact"]
    assert "off the table" in facts[0] and "Make a lamp" in plan and len(said) <= 8


def test_who_judges_does_not_use_old_notes(settings):
    seen = []
    s = sprint(settings, lambda f, l: seen.append(l) or "<agree/>")
    for a in s.team:
        s.book.memory.add(a.name, f"OLD NOTE of {a.name}: the lamp is broken.")
    p = lamp(s)
    p.check = {"passed": True, "by": "Tove", "says": "The lamp glows now."}
    assert "OLD NOTE" in s._me(s.team[1])
    assert s._agreed(s.team[0], "Tell people.", "posts", "post: the lamp glows", p) == "" and "OLD NOTE" not in seen[0] and "The lamp glows now." in seen[0]


def test_leftover_tags_and_the_same_words_again_are_silence():
    from avc.actions import parse_talk
    assert parse_talk("</parameter>") == ("", []) and parse_talk("Yes.</function>")[0] == "Yes."


def test_the_agents_can_end_a_sprint_themselves(settings):
    """2026-12-24: four agents told each other "close clean" for ten minutes, because only a plan or the clock could end a talk."""
    s = sprint(settings, lambda f, l: "That was it for me. <done/>")
    s.board = s._board()
    assert s._converse() is None and [m["who"] for m in s.talk].count("program") == 1 and "Everybody is done" in s.talk[-1]["text"] and len(s.talk) == len(s.team) + 1


def test_a_new_plan_goes_before_going_home(settings):
    said = []

    def play(first, last):
        said.append(1)
        return "Wait! <propose>Make a lamp.\nMira: makes it</propose>" if len(said) == 4 else "Fine. <agree/> <done/>" if len(said) > 4 else "Enough. <done/>"

    s = sprint(settings, play)
    s.board = s._board()
    plan, _ = s._converse()
    assert "Make a lamp" in plan


def test_there_is_always_time_to_publish_what_just_passed(settings):
    """2026-12-24: a maker's time was up 15 seconds after the check, so the finished thing stayed offline for the rest of the sprint."""
    def play(first, last):
        if "Visitors do not get this yet" in last:
            return "<publish/>"
        if "buyer. PASSED" in last or "\" is out:" in last:
            return "<done>It is good.</done>"
        return ('<project>Lamp</project><write file="product/index.html"><!doctype html><meta name=viewport content="width=device-width"><title>Lamp</title><p>A lamp</p></write>'
                '<listing title="Lamp" price="0">A lamp.</listing><ready/>')

    s = sprint(settings, play)
    s.board, s._agreed = s._board(), lambda *a, **k: ""
    s._buyer = lambda project, who: {"by": "Okko", "works": True, "honest": True, "allowed": True, "passed": True, "model": "", "says": "Good.", "at": ""}
    s._at_desk(s.team[0], "Make a lamp.", "make it", s.chat.left - 45)
    assert s.book.find("Lamp").status == "listed"


def test_who_builds_gets_more_time_than_an_equal_part(settings):
    s, got = sprint(settings, lambda f, l: ""), []
    s._at_desk = lambda agent, plan, job, until, last: got.append(s.chat.left - until)
    s.chat.left = 1500
    s._work("plan", [(a, "job") for a in s.team])
    assert got[0] == s.book.studio.settings["desk"] * 60 and min(got) >= 150


def test_the_time_is_told_in_measured_facts(settings):
    s = sprint(settings, lambda f, l: "")
    assert s._pace() == ""
    s.book.studio.took.update({"one visit to a desk": 88.2, "one check": 130.0})
    assert s._pace() == "Lately one visit to a desk took about 1.5 minutes and one check by a buyer took about 2 minutes. "


def test_the_board_says_when_visitors_still_get_the_older_version(settings):
    """2026-12-24: a new front page had passed its check, nobody put it online, and the agents wrote seven notes about broken publishing."""
    s = sprint(settings, lambda f, l: "")
    p = lamp(s)
    p.status, p.digest = "listed", s.book.digest(p)
    assert "OLDER VERSION" not in s._board()
    p.text = "A lamp that glows and hums."
    assert "OLDER VERSION: the new one needs <ready/>" in s._board()
    p.check = {"passed": True, "by": "Tove", "says": "Good.", "digest": s.book.digest(p)}
    assert "OLDER VERSION: the new one passed its check and only needs <publish/>" in s._board()


def test_after_a_plan_the_way_to_end_the_sprint_is_told(settings):
    asked = []
    s = sprint(settings, lambda f, l: asked.append(f.split("----")[-1]) or "I am done. <done/>")
    s.board, s.decisions = s._board(), 1
    assert s._converse() is None and "So far: nobody" in asked[0] and f"So far: {s.talk[0]['who']}." in asked[1]


def test_whoever_works_first_knows_that_the_others_did_not_start(settings):
    """2026-12-24: Tove checked Jules's change before Jules had made it, and the studio stopped trusting its own publishing."""
    asked = []
    s = sprint(settings, lambda f, l: asked.append(f) or "<done>ok</done>")
    s.board = s._board()
    s._work("plan", [(a, "job") for a in s.team[:2]])
    assert f"{s.team[1].name} did not start yet" in asked[0] and not any("did not start yet" in a for a in asked[1:])


def test_whoever_makes_the_website_sees_every_product_with_its_price(settings):
    """2026-12-24: the paid ones fell off the end of the list, and the homepage said $$5."""
    book = Book(settings.state)
    for i in range(12):
        p = book.start(f"Lamp {i}", "Mira")
        p.status, p.text, p.price_cents, p.url = "listed", "A lamp that glows. " * 40, 500 if i == 11 else 0, f"https://s.example/p/lamp-{i}/"
    desk = Desk(book, Shop(settings, Outside(dry_run=True)), NoWeb(), settings.docs, "Mira", public_url="https://s.example", have_checked=None, tell_owner=None)
    assert '"title": "Lamp 11"' in (seen := desk.do(Action("project", "Our website"))) and '"price": "$5"' in seen


def test_a_title_written_the_html_way_is_the_same_title(settings):
    book = Book(settings.state)
    desk = Desk(book, Shop(settings, Outside(dry_run=True)), NoWeb(), settings.docs, "Mira", public_url="https://s.example", have_checked=None, tell_owner=None)
    desk.do(Action("project", "Seeds &amp; Flow")), desk.do(Action("listing", "A guide.", {"title": "Seeds &amp; Flow", "price": "0"}))
    assert [p.title for p in book.projects] == ["Seeds & Flow"]


def test_a_price_with_two_dollar_signs_is_seen_before_visitors_see_it(settings):
    book = Book(settings.state)
    paid = book.start("Lamp Pro", "Mira")
    paid.status, paid.price_cents, paid.text, paid.url = "listed", 500, "A lamp.", "https://s.example/p/lamp-pro/"
    desk = Desk(book, Shop(settings, Outside(dry_run=True)), NoWeb(), settings.docs, "Mira", public_url="https://s.example", tell_owner=None,
                have_checked=lambda p, who: {"by": "Tove", "passed": True, "works": True, "honest": True, "allowed": True, "says": "ok"})
    page = '<!doctype html><meta name="viewport" content="width=device-width"><p>Lamp Pro</p><b id=n></b><script>n.textContent = "$" + "%s"</script>'
    desk.do(Action("project", "Our website")), desk.do(Action("listing", "Our things.", {"price": "0"}))
    desk.do(Action("write", page % "$5", {"file": "product/index.html"}))
    assert "$$5, with two dollar signs" in desk.do(Action("ready"))
    desk.do(Action("write", page % "5", {"file": "product/index.html"}))
    assert "PASSED" in desk.do(Action("ready"))


def test_after_work_everybody_sees_what_changed(settings):
    s = sprint(settings, lambda f, l: "")
    p = s.book.start("Ghost lamp", s.team[0].name)
    s.board = s._board()
    seen = []

    def at_desk(agent, *rest):
        seen.append(s.board.split("Ghost lamp")[0].rsplit("\n\n", 1)[-1])
        p.status = "retired"

    s._at_desk = at_desk
    s._work("plan", [(a, "job") for a in s.team[:2]])
    assert "NOT OUT YET" in seen[0] and "DROPPED OR TAKEN OFFLINE" in seen[1] and "NOT OUT YET" not in s.board


def test_a_project_opens_however_its_name_is_written(settings):
    """2026-12-28, the first live sprint: Tove wrote a whole page six times with no project open, and later could not open the one there was."""
    from avc.actions import parse
    from avc.desk import Desk
    s = sprint(settings, lambda f, l: "")
    s.book.start("markdown-table-editor", "Mira")
    assert s.book.named("fixes the Markdown Table Editor")[0].slug == "markdown-table-editor"
    assert not s.book.named("fixes the markdown editor")

    def do(text):
        desk = Desk(s.book, s.shop, None, s.docs, "Tove", public_url="", have_checked=None, tell_owner=None)
        return desk.do(parse(text)[1][0])

    for text in ('<project name="Markdown Table Editor"/>', '<project title="Markdown Table Editor" />', '<project name="Markdown Table Editor"></project>', "<project>Markdown Table Editor</project>"):
        assert do(text).startswith("Opened."), text
    # what Tove really wrote in the second live sprint; the words after it are no name
    for text in ('<open project="markdown-table-editor"/>\n\nI build it now.', '<open project="markdown-table-editor">\n\nI build it now.', "<open>Markdown Table Editor</open>", '<project name="Markdown Table Editor">I build it now.</project>'):
        assert do(text).startswith("Opened."), text
    assert parse('<open file="product/index.html"/>')[1][0].name == "view"
    assert parse('<write file="a.html"><open project="x"/></write>')[1][0].body == '<open project="x"/>'
    assert "<project>markdown-table-editor</project>" in do("<project/>") and "<project>markdown-table-editor</project>" in do('<view file="product/index.html"/>')
    assert len(s.book.projects) == 1


def test_the_next_desk_gets_the_project_the_last_one_started(settings, caplog):
    replies = iter(["<project>Lamp</project>", "<done>Started.</done>", '<write file="product/index.html"><!doctype html><title>Lamp</title><p>Light</p></write>', "I open it now.", "<done>Built.</done>"])
    s = sprint(settings, lambda f, l: next(replies))
    s.board = s._board()
    with caplog.at_level("INFO"):
        s._work("Make something small.", [(s.team[0], "writes down what it does"), (s.team[1], "builds the file")])
    assert (s.book.folder(s.book.find("Lamp")) / "product" / "index.html").is_file()
    assert "I open it now." in caplog.text  # a message without an action says in the log what it was
    replies = iter(["<done>Nothing.</done>"])
    s._work("Make something else.", [(s.team[0], "starts it")])
    assert "This project is open" not in s.chat.prompts[-1][1]["content"]  # a new plan never lies on top of the old thing
