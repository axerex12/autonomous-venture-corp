"""Opt-in LM Studio local backend: loopback only, its own pre-flight (REST load config + the model's GGUF vocabulary),
JSON-object mode through json_schema, hidden reasoning never parsed, every reply's prompt size checked, never cloud."""

import json
import struct
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx
import pytest
from pydantic import ValidationError

from avc import llm as llm_mod
from avc.agents import judge_shared_problem
from avc.config import Settings
from avc.llm import (
    LMSTUDIO_JSON_OBJECT,
    LocalLLMInvalidOutput,
    LocalLLMUnavailable,
    LocalLMStudioProvider,
    LocalOllamaProvider,
    OpenAICompatibleProvider,
    build_free_llm_pool,
    build_local_llm,
    read_gguf_metadata,
)
from avc.models import ProblemMatchJudgement
from _fit import judgement  # noqa: E402

MODEL = "google/gemma-4-26b-a4b-qat"
CLOUD_KEY_VARS = (
    "GEMINI_API_KEY", "GROQ_API_KEY", "OPENROUTER_API_KEY", "CEREBRAS_API_KEY", "NVIDIA_API_KEY",
    "MISTRAL_API_KEY", "HF_API_TOKEN", "CLOUDFLARE_API_TOKEN", "CLOUDFLARE_ACCOUNT_ID",
    "SELF_HOSTED_LLM_URL", "SELF_HOSTED_LLM_API_KEY", "CF_ACCESS_CLIENT_ID", "CF_ACCESS_CLIENT_SECRET",
)
# shaped like Gemma 4's vocabulary: normal, control (3), user-defined (4) and byte (6) tokens
VOCAB = ["a", "<pad>", "<bos>", "<|turn>", "<turn|>", "<|channel>", "<channel|>", "<|\"|>", "<0x0A>"]
VOCAB_TYPES = [1, 3, 3, 4, 4, 4, 4, 4, 6]
GGUF_META = {
    "general.architecture": "gemma4",
    "gemma4.context_length": 262144,
    "tokenizer.ggml.model": "gemma4",
    "tokenizer.ggml.tokens": VOCAB,
    "tokenizer.ggml.scores": [0.0] * len(VOCAB),  # skipped float array
    "tokenizer.ggml.token_type": VOCAB_TYPES,
    "tokenizer.ggml.merges": ["a a", "b b"],  # skipped string array
    "tokenizer.ggml.add_bos_token": True,
}


def write_gguf(path: Path, meta: dict) -> Path:
    def s(text: str) -> bytes:
        raw = text.encode()
        return struct.pack("<Q", len(raw)) + raw

    out = b"GGUF" + struct.pack("<IQQ", 3, 0, len(meta))
    for key, value in meta.items():
        out += s(key)
        if isinstance(value, bool):
            out += struct.pack("<I?", 7, value)
        elif isinstance(value, str):
            out += struct.pack("<I", 8) + s(value)
        elif isinstance(value, int):
            out += struct.pack("<II", 4, value)
        elif isinstance(value, list) and all(isinstance(v, str) for v in value):
            out += struct.pack("<IIQ", 9, 8, len(value)) + b"".join(s(v) for v in value)
        elif isinstance(value, list) and all(isinstance(v, float) for v in value):
            out += struct.pack("<IIQ", 9, 6, len(value)) + b"".join(struct.pack("<f", v) for v in value)
        else:
            out += struct.pack("<IIQ", 9, 5, len(value)) + b"".join(struct.pack("<i", v) for v in value)
    path.write_bytes(out)
    return path


def reply(content: str = "OK", *, prompt_tokens=10, reasoning_tokens=0, reasoning_content="", finish="stop", usage=True):
    body = {"choices": [{"message": {"content": content, "reasoning_content": reasoning_content}, "finish_reason": finish}]}
    if usage:
        body["usage"] = {"prompt_tokens": prompt_tokens, "completion_tokens": 3,
                         "completion_tokens_details": {"reasoning_tokens": reasoning_tokens}}
    return 200, json.dumps(body).encode()


class FakeLMStudio:
    """A real HTTP server on 127.0.0.1 answering like LM Studio 0.4 (OpenAI endpoint + REST /api/v1/models)."""

    def __init__(self) -> None:
        self.requests: list[tuple[str, str, object]] = []
        self.listed = [MODEL]
        self.instances = [{"id": MODEL, "config": {"context_length": 32768, "parallel": 1}}]
        self.entry = {"key": MODEL, "architecture": "gemma4", "quantization": {"name": "Q4_0", "bits_per_weight": 4},
                      "max_context_length": 262144}
        self.rest_reply: tuple | None = None
        self.after_warmup = None  # called once the warm-up chat request arrives
        self.chat: list = []
        self.base_url = ""

    def chat_bodies(self) -> list:
        return [body for method, path, body in self.requests if path == "/v1/chat/completions"]


@pytest.fixture
def fake():
    server_state = FakeLMStudio()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args) -> None:
            pass

        def _reply(self, status, body=b"", headers=None):
            self.send_response(status)
            for key, value in (headers or {}).items():
                self.send_header(key, value)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            server_state.requests.append(("GET", self.path, None))
            if self.path == "/v1/models":
                data = {"object": "list", "data": [{"id": m, "object": "model"} for m in server_state.listed]}
                return self._reply(200, json.dumps(data).encode())
            if self.path == "/api/v1/models":
                if server_state.rest_reply:
                    return self._reply(*server_state.rest_reply)
                models = [{**server_state.entry, "loaded_instances": server_state.instances}]
                return self._reply(200, json.dumps({"models": models}).encode())
            self._reply(404, b"{}")

        def do_POST(self):
            raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            server_state.requests.append(("POST", self.path, json.loads(raw) if raw else None))
            if self.path == "/v1/chat/completions":
                item = server_state.chat.pop(0) if server_state.chat else reply()
                if server_state.after_warmup:
                    server_state.after_warmup(server_state)
                    server_state.after_warmup = None
                return self._reply(*item)
            self._reply(404, b"{}")

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    server_state.base_url = f"http://127.0.0.1:{server.server_address[1]}/v1"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server_state
    server.shutdown()
    server.server_close()


@pytest.fixture
def loopback_only(monkeypatch):
    outside: list[str] = []
    real_send = httpx.Client.send

    def guarded(self, request, *args, **kwargs):
        if request.url.host != "127.0.0.1":
            outside.append(str(request.url))
            raise AssertionError(f"non-loopback request: {request.url}")
        return real_send(self, request, *args, **kwargs)

    monkeypatch.setattr(httpx.Client, "send", guarded)
    return outside


def _settings(tmp_path: Path, fake: FakeLMStudio, *, gguf: Path | None = None, **extra) -> Settings:
    path = gguf if gguf is not None else write_gguf(tmp_path / "model.gguf", GGUF_META)
    settings = Settings(
        AVC_LLM_BACKEND="local", AVC_LOCAL_LLM_SERVER="lmstudio", AVC_LOCAL_LLM_BASE_URL=fake.base_url,
        AVC_LOCAL_LLM_MODEL=MODEL, AVC_LOCAL_LLM_GGUF_PATH=str(path), AVC_ROOT_DIR=tmp_path,
        AVC_DRY_RUN=True, AVC_ENABLE_PLAYWRIGHT_CHECK=False, **extra,
    )
    settings.dry_run_sandbox = tmp_path
    return settings


def _built(tmp_path, fake, **extra) -> LocalLMStudioProvider:
    provider = build_local_llm(_settings(tmp_path, fake, **extra))
    fake.requests.clear()
    return provider


QUOTES = [
    {"source_id": "hn-1", "sentence_id": "hn-1#s1", "title": "Ask HN", "quote": "I reconcile bank payments by hand.",
     "context": "Every month."},
    {"source_id": "hn-2", "sentence_id": "hn-2#s1", "title": "Ask HN", "quote": "Matching payments to invoices eats my week.",
     "context": "Small agency."},
]


# --- the default stays Ollama with the Qwen baseline ---------------------------------------------------------------

def test_default_local_server_is_still_ollama_with_qwen(monkeypatch) -> None:
    for var in ("AVC_LOCAL_LLM_SERVER", "AVC_LOCAL_LLM_MODEL", "AVC_LOCAL_LLM_BASE_URL", "AVC_LOCAL_LLM_REASONING"):
        monkeypatch.delenv(var, raising=False)
    settings = Settings(AVC_LLM_BACKEND="local")
    assert (settings.local_llm_server, settings.local_llm_model) == ("ollama", "qwen2.5:14b")
    assert settings.local_llm_base_url == "http://127.0.0.1:11434/v1"
    assert settings.local_llm_reasoning == "off"


# --- pre-flight -----------------------------------------------------------------------------------------------------

def test_preflight_reads_the_load_config_and_gguf_then_warms_up_and_rechecks(fake, tmp_path) -> None:
    settings = _settings(tmp_path, fake)
    provider = build_local_llm(settings)
    assert isinstance(provider, LocalLMStudioProvider) and provider.name == "lmstudio"
    assert [(m, p) for m, p, _ in fake.requests] == [
        ("GET", "/v1/models"), ("GET", "/api/v1/models"), ("POST", "/v1/chat/completions"), ("GET", "/api/v1/models"),
    ]
    warmup = fake.chat_bodies()[0]
    assert warmup["reasoning_effort"] == "none" and "response_format" not in warmup
    record = provider.preflight
    assert {k: record[k] for k in ("server", "tokenizer", "quantization", "architecture", "parallel", "reasoning")} == {
        "server": "lmstudio", "tokenizer": "gemma4", "quantization": "Q4_0", "architecture": "gemma4",
        "parallel": 1, "reasoning": "off"}
    assert record["served_context_tokens"] == record["configured_context_tokens"] == 32768
    assert record["trained_context_tokens"] == 262144
    assert record["model_special_tokens_escaped"] == 7
    assert provider.calls_made_in_run == 0


def _not_listed(f, p):
    f.listed = ["other-model"]


def _no_instance(f, p):
    f.instances = []


def _two_instances(f, p):
    f.instances = f.instances * 2


def _other_context(f, p):
    f.instances[0]["config"]["context_length"] = 16384


def _parallel(f, p):
    f.instances[0]["config"]["parallel"] = 4


def _redirect(f, p):
    f.rest_reply = (302, b"", {"Location": "/elsewhere"})


def _gguf(**changes):
    return lambda f, p: write_gguf(p, {**GGUF_META, **changes})


def _gguf_drop(key):
    return lambda f, p: write_gguf(p, {k: v for k, v in GGUF_META.items() if k != key})


@pytest.mark.parametrize(
    "breakage, message",
    [
        (_not_listed, "not served by lmstudio"),
        (_no_instance, "0 loaded instances"),
        (_two_instances, "2 loaded instances"),
        (_other_context, "context_length=16384"),
        (_parallel, "parallel=4"),
        (_redirect, "HTTP 302"),
        (lambda f, p: p.write_bytes(b"GGUF\x03\x00"), "truncated"),
        (lambda f, p: p.write_bytes(b"not a model at all"), "not a GGUF"),
        (lambda f, p: p.unlink(), "cannot read the GGUF"),
        (_gguf(**{"general.architecture": "qwen2"}), "architecture"),
        (_gguf(**{"tokenizer.ggml.model": "llama"}), "tokenizer is 'llama'"),
        (_gguf(**{"gemma4.context_length": 8192}), "trained context 8192"),
        (_gguf_drop("tokenizer.ggml.token_type"), "vocabulary"),
    ],
)
def test_preflight_refuses_before_any_chat_request(fake, tmp_path, breakage, message) -> None:
    settings = _settings(tmp_path, fake)
    breakage(fake, Path(settings.local_llm_gguf_path))
    with pytest.raises(LocalLLMUnavailable, match=message):
        build_local_llm(settings)
    assert fake.chat_bodies() == []
    assert all(path != "/elsewhere" for _, path, _ in fake.requests)


def test_gguf_path_is_required(fake, tmp_path) -> None:
    settings = _settings(tmp_path, fake)
    settings.local_llm_gguf_path = ""
    with pytest.raises(LocalLLMUnavailable, match="AVC_LOCAL_LLM_GGUF_PATH"):
        build_local_llm(settings)
    assert fake.chat_bodies() == []


def test_configured_context_over_the_trained_context_is_refused(fake, tmp_path) -> None:
    fake.entry["max_context_length"] = 16384
    fake.instances[0]["config"]["context_length"] = 32768
    gguf = write_gguf(tmp_path / "small.gguf", {**GGUF_META, "gemma4.context_length": 16384})
    with pytest.raises(LocalLLMUnavailable, match="exceeds the model's trained context"):
        build_local_llm(_settings(tmp_path, fake, gguf=gguf))


def test_a_different_load_after_the_warmup_is_refused(fake, tmp_path) -> None:
    fake.after_warmup = lambda f: f.instances[0]["config"].update(context_length=8192)
    with pytest.raises(LocalLLMUnavailable, match="context_length=8192"):
        build_local_llm(_settings(tmp_path, fake))
    assert len(fake.chat_bodies()) == 1


def test_gguf_reader_keeps_the_vocabulary_and_skips_other_arrays(tmp_path) -> None:
    meta = read_gguf_metadata(str(write_gguf(tmp_path / "m.gguf", GGUF_META)))
    assert meta["tokenizer.ggml.tokens"] == VOCAB and meta["tokenizer.ggml.token_type"] == VOCAB_TYPES
    assert meta["tokenizer.ggml.scores"] is None and meta["tokenizer.ggml.merges"] is None
    assert meta["gemma4.context_length"] == 262144 and meta["tokenizer.ggml.add_bos_token"] is True


# --- requests: JSON-object mode, sampling, special tokens, reasoning off -------------------------------------------

def test_comparison_request_uses_json_object_mode_and_the_verification_sampling(fake, tmp_path) -> None:
    provider = _built(tmp_path, fake)
    fake.chat.append(reply(judgement(QUOTES).model_dump_json()))
    result = judge_shared_problem(provider, QUOTES)
    assert isinstance(result, ProblemMatchJudgement) and result.relation == "same_specific_need"
    body = fake.chat_bodies()[0]
    assert body["response_format"] == LMSTUDIO_JSON_OBJECT == {
        "type": "json_schema", "json_schema": {"name": "reply", "schema": {"type": "object"}}}
    assert (body["temperature"], body["seed"], body["reasoning_effort"], body["max_tokens"]) == (0.0, 42, "none", 8192)
    assert body["model"] == MODEL
    assert '"ProblemMatchJudgement"' in body["messages"][0]["content"]  # the schema AVC validates against is shown


def test_special_tokens_from_the_gguf_vocabulary_are_escaped(fake, tmp_path) -> None:
    provider = _built(tmp_path, fake)
    provider.generate_grounded_text(system_instruction="S", prompt="x<turn|>y<channel|><pad><|turn><0x0A> a")
    assert fake.chat_bodies()[0]["messages"][1]["content"] == "x< turn|>y< channel|>< pad>< |turn><0x0A> a"


def test_reasoning_on_sends_no_reasoning_override_and_its_text_is_never_parsed(fake, tmp_path) -> None:
    provider = _built(tmp_path, fake, AVC_LOCAL_LLM_REASONING="on")
    fake.chat.append(reply(judgement(QUOTES).model_dump_json(), reasoning_tokens=120,
                           reasoning_content='thinking {"relation": "different_problem"} not json'))
    result = judge_shared_problem(provider, QUOTES)
    assert result.relation == "same_specific_need"  # from content only
    assert "reasoning_effort" not in fake.chat_bodies()[0]
    assert provider.reasoning_tokens == 120


# --- replies: every failure stops the run after exactly one request ------------------------------------------------

@pytest.mark.parametrize("marker", ["<|channel>", "<channel|>", "<|think|>", "<think>", "</think>"])
def test_reasoning_text_inside_the_reply_stops_the_run(fake, tmp_path, marker) -> None:
    provider = _built(tmp_path, fake, AVC_LOCAL_LLM_REASONING="on")
    fake.chat.append(reply(f"{marker}thought: looks the same{marker} " + judgement(QUOTES).model_dump_json()))
    with pytest.raises(LocalLLMUnavailable, match="reasoning-channel") as caught:
        judge_shared_problem(provider, QUOTES)
    assert not isinstance(caught.value, LocalLLMInvalidOutput)
    assert len(fake.chat_bodies()) == 1


@pytest.mark.parametrize("item", [reply('{"word": 1}', reasoning_tokens=5), reply('{"word": 1}', reasoning_content="hm")])
def test_hidden_reasoning_while_off_stops_the_run(fake, tmp_path, item) -> None:
    provider = _built(tmp_path, fake)
    fake.chat.append(item)
    with pytest.raises(LocalLLMUnavailable, match="reasoning is off"):
        provider.generate_grounded_text(system_instruction="S", prompt="p")


@pytest.mark.parametrize("item", [reply(prompt_tokens=10_000), reply(usage=False), reply(prompt_tokens="10")])
def test_prompt_tokens_over_the_byte_bound_or_unreported_stop_the_run(fake, tmp_path, item) -> None:
    provider = _built(tmp_path, fake)
    fake.chat.append(item)
    with pytest.raises(LocalLLMUnavailable, match="byte bound"):
        provider.generate_grounded_text(system_instruction="S", prompt="p")
    assert len(fake.chat_bodies()) == 1


def test_prompt_tokens_exactly_at_the_bound_pass(fake, tmp_path) -> None:
    provider = _built(tmp_path, fake)
    fake.chat.append(reply(prompt_tokens=len("S") + len("p") + llm_mod.CHAT_TEMPLATE_RESERVE_TOKENS))
    assert provider.generate_grounded_text(system_instruction="S", prompt="p") == "OK"


def test_off_schema_reply_is_invalid_output_after_one_request(fake, tmp_path) -> None:
    provider = _built(tmp_path, fake)
    fake.chat.append(reply('{"authors": "not a list"}'))
    with pytest.raises(LocalLLMInvalidOutput):
        judge_shared_problem(provider, QUOTES)
    assert len(fake.chat_bodies()) == 1


@pytest.mark.parametrize("item", [
    (400, b'{"error":"bad"}'), (500, b'{"error":"boom"}'), reply(finish="length"), reply(""),
    (302, b"", ),
])
def test_http_errors_cut_off_and_empty_replies_stop_after_one_request(fake, tmp_path, item) -> None:
    provider = _built(tmp_path, fake)
    fake.chat.append(item)
    with pytest.raises(LocalLLMUnavailable):
        judge_shared_problem(provider, QUOTES)
    assert len(fake.chat_bodies()) == 1


# --- local only ----------------------------------------------------------------------------------------------------

def test_lmstudio_builds_only_itself_and_never_touches_cloud(fake, tmp_path, monkeypatch, loopback_only) -> None:
    for var in CLOUD_KEY_VARS:
        monkeypatch.setenv(var, "fake-cloud-credential")
    for var in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        monkeypatch.setenv(var, "http://203.0.113.9:3128")  # would break every request if it were used
    built: list[str] = []
    real_init = OpenAICompatibleProvider.__init__

    def spy(self, *args, **kwargs):
        built.append(kwargs["name"])
        real_init(self, *args, **kwargs)

    clients: list[bool] = []
    real_client = httpx.Client.__init__

    def client_spy(self, *args, **kwargs):
        clients.append(kwargs.get("trust_env", True))
        real_client(self, *args, **kwargs)

    monkeypatch.setattr(OpenAICompatibleProvider, "__init__", spy)
    monkeypatch.setattr(httpx.Client, "__init__", client_spy)
    monkeypatch.setattr(llm_mod, "GeminiInteractionsClient", lambda *a, **k: pytest.fail("Gemini built in local mode"))

    llm = build_free_llm_pool(_settings(tmp_path, fake), {}, None)

    assert isinstance(llm, LocalLMStudioProvider) and built == ["lmstudio"]
    assert clients and not any(clients)  # every client ignores proxy settings
    assert loopback_only == []


def test_the_ceo_turns_gemini_on_and_the_local_model_stays_the_fallback(fake, tmp_path, monkeypatch) -> None:
    from avc.boardroom import local_model_note
    from avc.models import BoardroomDecision
    from avc.scaling import CompanyScaler
    from avc.state import StateStore
    store = StateStore(tmp_path / "state", tmp_path / "docs")
    overrides = {"model": "g-smart", "fast_model": "g-fast", "daily_call_budget": 100, "smart_model_daily_cap": 10}
    settings = _settings(tmp_path, fake, GEMINI_API_KEY="owner-key")
    off_note = local_model_note(settings, store.load_company_config())
    assert MODEL in off_note and "Gemini is OFF" in off_note
    assert isinstance(build_free_llm_pool(settings, overrides, store), LocalLMStudioProvider)  # off by default

    _, notes = CompanyScaler(store).apply_inline_roster_changes(
        BoardroomDecision(action="hold_and_monitor", new_use_gemini_free=True))
    assert notes == ["LLM choice: Gemini free tier on from the next sprint"]
    assert "Gemini is ON" in local_model_note(settings, store.load_company_config())
    pool = build_free_llm_pool(settings, overrides, store)
    assert pool.providers[0].name == "gemini" and isinstance(pool.providers[1], LocalLMStudioProvider)

    no_key = _settings(tmp_path, fake, GEMINI_API_KEY="")
    assert isinstance(build_free_llm_pool(no_key, overrides, store), LocalLMStudioProvider)  # no key: local only
    assert "do not ask the owner for one" in local_model_note(no_key, store.load_company_config())


@pytest.mark.parametrize("url", ["http://localhost:1234/v1", "http://192.168.1.5:1234/v1", "http://127.0.0.1/v1",
                                 "https://127.0.0.1:1234/v1", "http://127.0.0.1:1234/api/v1"])
def test_non_loopback_or_odd_lmstudio_urls_are_rejected(monkeypatch, url) -> None:
    monkeypatch.setenv("AVC_LLM_BACKEND", "local")
    monkeypatch.setenv("AVC_LOCAL_LLM_SERVER", "lmstudio")
    monkeypatch.setenv("AVC_LOCAL_LLM_BASE_URL", url)
    with pytest.raises(ValidationError):
        Settings()


@pytest.mark.parametrize("var, value", [("AVC_LOCAL_LLM_SERVER", "vllm"), ("AVC_LOCAL_LLM_REASONING", "high")])
def test_unknown_server_or_reasoning_values_are_rejected_only_in_local_mode(monkeypatch, var, value) -> None:
    monkeypatch.setenv(var, value)
    monkeypatch.setenv("AVC_LLM_BACKEND", "cloud")
    assert getattr(Settings(), var[4:].lower()) in ("ollama", "off")  # cloud mode keeps the default
    monkeypatch.setenv("AVC_LLM_BACKEND", "local")
    with pytest.raises(ValidationError):
        Settings()


@pytest.mark.parametrize("unsafe", [
    lambda s: setattr(s, "dry_run", False),
    lambda s: setattr(s, "dry_run_sandbox", None),
    lambda s: setattr(s, "enable_playwright_check", True),
])
def test_lmstudio_is_refused_outside_a_sandboxed_dry_run(fake, tmp_path, unsafe) -> None:
    settings = _settings(tmp_path, fake)
    unsafe(settings)
    with pytest.raises(LocalLLMUnavailable, match="refused"):
        build_local_llm(settings)
    assert fake.requests == []


def test_ollama_selection_never_builds_the_lmstudio_provider(fake, tmp_path) -> None:
    settings = _settings(tmp_path, fake)
    settings.local_llm_server = "ollama"
    with pytest.raises(LocalLLMUnavailable):  # the fake is not Ollama: /api/show is missing
        build_local_llm(settings)
    assert ("POST", "/api/show") in [(m, p) for m, p, _ in fake.requests]
    assert ("GET", "/api/v1/models") not in [(m, p) for m, p, _ in fake.requests]
    assert LocalLMStudioProvider is not LocalOllamaProvider
