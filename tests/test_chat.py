import json

import httpx
import pytest

from avc.chat import Chat, NoModel, OutOfTime, Provider, build_providers, clean_text, join_pieces
from avc.config import Settings


def reply(text, finish="stop"):
    lines = [{"choices": [{"delta": {"content": c}}]} for c in text] + [{"choices": [{"delta": {}, "finish_reason": finish}]}]
    return httpx.Response(200, text="".join(f"data: {json.dumps(line)}\n\n" for line in lines) + "data: [DONE]\n\n")


def chat(handler, *providers, **kw):
    clock = {"t": 0.0}
    c = Chat(list(providers) or [Provider("one", "http://one/x", "m", resumes=True)], transport=httpx.MockTransport(handler),
             clock=lambda: clock["t"], sleep=lambda s: clock.__setitem__("t", clock["t"] + s), **kw)
    c.test_clock = clock
    return c


def test_a_long_reply_is_fetched_in_pieces():
    seen = []

    def handler(request):
        messages = json.loads(request.content)["messages"]
        seen.append(messages)
        return reply("first half, ", "length") if len(messages) == 1 else reply("second half")

    assert chat(handler).say([{"role": "user", "content": "go"}], max_tokens=9000) == "first half, second half"
    assert seen[1][-1] == {"role": "assistant", "content": "first half, "}


def test_a_repeated_bit_is_not_doubled():
    assert join_pieces("const total = a + b;", "total = a + b; done") == "const total = a + b; done"
    assert join_pieces("abc", "def") == "abcdef"


def test_the_next_provider_takes_over_and_the_broken_one_rests():
    asked = []

    def handler(request):
        asked.append(request.url.host)
        return httpx.Response(429) if request.url.host == "one" else reply("ok")

    c = chat(handler, Provider("one", "http://one/x", "m"), Provider("two", "http://two/x", "m"))
    assert [c.say([{"role": "user", "content": "go"}]) for _ in range(2)] == ["ok", "ok"]
    assert asked == ["one", "two", "two"]


def test_errors_never_show_a_key():
    c = chat(lambda r: httpx.Response(401, text="bad key s3cret"), Provider("one", "http://one/x?key=s3cret", "m", key="s3cret"))
    with pytest.raises(NoModel) as exc:
        c.say([{"role": "user", "content": "go"}])
    assert "s3cret" not in str(exc.value) + str(c.errors)


def test_time_and_calls_run_out():
    c = chat(lambda r: reply("ok"), seconds=100, max_calls=1)
    c.say([{"role": "user", "content": "go"}])
    with pytest.raises(OutOfTime):
        c.say([{"role": "user", "content": "go"}])


def test_thinking_and_control_tokens_are_cleaned():
    assert chat(lambda r: reply("<think>hm</think>yes")).say([{"role": "user", "content": "go"}]) == "yes"
    assert "<|im_end|>" not in clean_text("x <|im_end|> y")


def test_only_keys_that_are_there_are_used_and_local_stays_on_this_pc():
    assert [p.name for p in build_providers(Settings(groq_api_key="k", gemini_api_key="g"))] == ["gemini", "gemini_backup", "groq", "gemini_fast"]
    assert build_providers(Settings(self_hosted_llm_url="http://pc.example/v1", self_hosted_llm_api_key="k")) == []
    with pytest.raises(NoModel):
        build_providers(Settings(llm_backend="local", local_llm_base_url="http://example.com/v1"))


def test_only_a_model_that_can_see_is_shown_a_picture():
    asked = []

    def answer(request):
        asked.append(json.loads(request.content))
        return httpx.Response(200, text='data: {"choices": [{"delta": {"content": "A red button."}, "finish_reason": "stop"}]}\n\n')

    blind = Provider("local", "http://127.0.0.1:1/v1/chat/completions", "blind", local=True)
    eyes = Provider("local_eyes", "http://127.0.0.1:1/v1/chat/completions", "seer", local=True, sees=True)
    assert Chat([blind]).look(b"png", "?") == "" and not Chat([blind]).can_look
    chat = Chat([blind], eyes=eyes, transport=httpx.MockTransport(answer))
    assert chat.can_look and not chat.sees and chat.look(b"png", "What is there?") == "A red button."
    assert asked[0]["model"] == "seer" and asked[0]["messages"][0]["content"][1]["type"] == "image_url"
    chat.say([{"role": "user", "content": "hi"}])
    assert asked[1]["model"] == "blind"


def test_the_seeing_model_on_the_pc_gets_the_pictures_itself(settings):
    from avc.chat import build_eyes, build_providers

    settings.llm_backend, settings.local_llm_model, settings.local_eyes_model = "local", "q-eyes", "q-eyes"
    assert build_providers(settings)[0].sees and build_eyes(settings) is None
    settings.local_llm_model = "q"
    assert not build_providers(settings)[0].sees and build_eyes(settings).model == "q-eyes"


def test_an_empty_reply_is_asked_again_and_never_ends_a_sprint():
    """2026-12-23: two empty replies in a row ended a sprint after 11 of its 40 minutes."""
    said, asked = ["", "", "here"], []

    def handler(request):
        asked.append(json.loads(request.content)["messages"][-1]["content"])
        return reply(said.pop(0) if said else "")

    c = chat(handler)
    assert c.say([{"role": "user", "content": "go"}]) == "here"
    assert asked[0] == "go" and "was empty" in asked[1] and c.test_clock["t"] == 0  # no rest: nothing is broken
    assert c.say([{"role": "user", "content": "go"}, {"role": "assistant", "content": ""}, {"role": "user", "content": "on"}]) == "" and len(asked) == 6


def test_nothing_after_a_cut_reply_is_its_end():
    pieces = [reply("all of it", "length"), reply("")]
    assert chat(lambda r: pieces.pop(0)).say([{"role": "user", "content": "go"}], max_tokens=9000) == "all of it"


def test_a_model_that_never_answers_costs_little_of_the_sprint():
    """2026-12-24: seven waits of 2 minutes took 14 of a sprint's 36 minutes."""
    asked = []

    def handler(request):
        asked.append(request.url.host)
        if request.url.host == "slow":
            c.test_clock["t"] += 120
            raise httpx.ReadTimeout("no answer", request=request)
        if request.url.host == "gone":
            raise httpx.ConnectError("no network", request=request)
        c.test_clock["t"] += 60
        return reply("ok")

    c = chat(handler, Provider("slow", "http://slow/x", "m"), Provider("gone", "http://gone/x", "m"), Provider("here", "http://here/x", "m", local=True), seconds=9000)
    for _ in range(40):
        c.say([{"role": "user", "content": "go"}])
    assert asked.count("slow") == 2 and asked.count("gone") > 2  # a short break in the network is over soon


def test_a_model_that_thinks_unseen_gets_room_for_it():
    asked = []

    def handler(request):
        asked.append(json.loads(request.content)["max_tokens"])
        return reply("", "length") if asked[-1] < 3000 else reply("Hello")

    c = chat(handler)
    assert [c.say([{"role": "user", "content": "go"}], max_tokens=500) for _ in range(2)] == ["Hello", "Hello"]
    assert asked == [500, 4500, 4500]


def test_a_reply_cut_after_a_few_words_gives_room_too():
    asked = []

    def handler(request):
        asked.append(json.loads(request.content)["max_tokens"])
        return reply("Well, ", "length") if len(asked) == 1 else reply("hello")

    c = chat(handler)
    assert c.say([{"role": "user", "content": "go"}], max_tokens=500) == "Well, hello" and asked[1] > 4000


def test_a_slow_model_is_only_asked_when_no_other_can():
    """2026-12-28: a check went to a slow model again and again, because it was not the one that made the thing."""
    asked, shut = [], []

    def handler(request):
        asked.append(request.url.host)
        c.test_clock["t"] += 100 if request.url.host == "slow" else 1
        return httpx.Response(503) if request.url.host in shut else reply("ok")

    c = chat(handler, Provider("slow", "http://slow/x", "m"), Provider("here", "http://here/x", "m", local=True))
    for _ in range(3):
        c.say([{"role": "user", "content": "go"}], job="check", avoid="here")
    shut.append("here")
    c.say([{"role": "user", "content": "go"}], job="check", avoid="here")
    assert asked == ["slow", "here", "here", "here", "slow"]
