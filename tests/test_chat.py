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
