"""Who answers what: the agents' choice, a second pair of eyes, slow thinking, and the trial every model gets."""
import json

import httpx

from avc import trials
from avc.book import Book
from avc.chat import Chat, Provider
from tests.test_chat import reply
from tests.test_studio import sprint

GOOD = """<!doctype html><html><head><meta name="viewport" content="width=device-width, initial-scale=1"></head><body><input id="bill" type="number"><input id="tip" type="number">
<input id="people" type="number"><button id="go">Go</button><p id="out"></p><script>go.onclick = () => { const p = +people.value;
out.textContent = p > 0 ? (bill.value * (1 + tip.value / 100) / p).toFixed(2) : "How many people are you?"; };</script></body></html>"""


def room(asked, answers=None):
    def handler(request):
        body = json.loads(request.content)
        asked.append((request.url.host, body))
        return (answers or {}).get(request.url.host, lambda b: reply("ok"))(body)
    chat = Chat([Provider(n, f"http://{n}/x", f"model-{n}", body={"reasoning_effort": "none"} if n == "b" else {}) for n in "abc"], transport=httpx.MockTransport(handler))
    return chat


def test_a_job_goes_to_the_model_they_chose_and_a_check_to_another():
    asked = []
    chat = room(asked)
    chat.prefer = {"build": "b", "check": "b"}
    say = lambda **kw: (chat.say([{"role": "user", "content": "x"}], **kw), chat.last)[1]  # noqa: E731
    assert (say(), say(job="build"), say(job="check", avoid="b"), say(job="check", avoid="a")) == ("a", "b", "a", "b")
    only = Chat([Provider("a", "http://a/x", "m")], transport=httpx.MockTransport(lambda r: reply("ok")))
    assert only.say([{"role": "user", "content": "x"}], job="check", avoid="a") == "ok"


def test_slow_thinking_gets_room_and_a_way_back():
    asked = []
    chat = room(asked, {"b": lambda body: reply("", "length") if "reasoning_effort" not in body else reply("Do it.")})
    chat.prefer = {"think": "b"}
    assert chat.say([{"role": "user", "content": "x"}], think=True, job="think", max_tokens=8000) == "Do it."
    assert [("reasoning_effort" in b, b["max_tokens"]) for _, b in asked] == [(False, 8000), (True, 2000)] and chat.providers[1].failures == 0


def test_every_model_gets_the_same_trial_once(settings):
    def able(body):
        text = str(body["messages"])
        if "Tilla" in text:
            return reply("1. 6 euros\n2. 4\n3. Weeks start on Monday\n4. Not in the text")
        if "tester" in text:
            return reply("- 20 people: at most 12.\n- Saves your last bill: the fields are empty.")
        return reply(GOOD) if "bill, tip" in text else reply("A lamp.")

    asked = []
    chat = room(asked, {"a": able, "b": lambda body: reply("I do not know.")})
    book = Book(settings.state)
    trials.try_models(book, chat.providers[:2], 200, chat.transport)
    a, b = book.models["a"], book.models["b"]
    assert (a["reading"][0], a["finding faults"][0], a["building"][0], a["an idea"][0]) == (4, 4, 4, "A lamp.")
    assert b["reading"][0] == 0 and b["finding faults"][0] <= 2 and b["building"][0] <= 1
    count = len(asked)
    trials.try_models(Book(settings.state), chat.providers[:2], 200, chat.transport)
    assert len(asked) == count
    shown = trials.told(book, chat.providers)
    assert "building 4 of 4" in shown and "- c (model-c): not tried yet" in shown


def test_a_plan_chooses_the_models(settings):
    s = sprint(settings, lambda f, l: "")
    s.chat.providers = [Provider("a", "http://a/x", "m"), Provider("b", "http://b/x", "m")]
    s._settle('<models build="b" check="paid" hack="a"/>\nMira: rest', "Mira")
    assert s.book.studio.models == {"build": "b"} and "build=b" in s._board() and "MODELS you can choose from" in s._board()


def test_thinking_works_in_the_room(settings):
    seen = []

    def play(first, last):
        seen.append(last)
        return "It is worth it, because it is small." if "think this through" in last else "We do it." if "What you found" in last else "<think>Is it worth it?</think>"

    s = sprint(settings, play)
    text, _, looked = s._speak(s.team[0], "Say something.")
    assert text == "We do it." and looked == ["think: Is it worth it?"] and "because it is small" in seen[-1]


def test_a_model_that_was_busy_gets_another_trial_the_next_day(settings, monkeypatch):
    """2026-12-28: Google was busy during the trials, and "no answer" would have stayed for good."""
    asked, busy = [], ["a"]
    chat = room(asked, {"a": lambda body: httpx.Response(401) if busy else reply("6 euros")})
    book = Book(settings.state)
    trials.try_models(book, chat.providers[:1], 200, chat.transport)
    assert book.models["a"]["reading"][0] is None and len(asked) == 1
    trials.try_models(book, chat.providers[:1], 200, chat.transport)
    assert len(asked) == 1  # not again on the same day
    busy.clear()
    monkeypatch.setattr(trials, "day", lambda: "2100-01-01")
    trials.try_models(book, chat.providers[:2], 200, chat.transport)
    assert asked[1][0] == "b" and book.models["a"]["reading"][0] is not None  # the one that never had a turn goes first
