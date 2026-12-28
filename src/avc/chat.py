"""Talking to the language models: one call, `Chat.say`, over the local model or the free cloud pool."""

from __future__ import annotations

import base64
import json
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional
from urllib.parse import urlparse

import httpx

from avc.config import Settings
from avc.protected import hide_keys, is_free

logger = logging.getLogger(__name__)

Message = Dict[str, Any]
EMPTY = [{"role": "user", "content": "Your message was empty. Write it again, with the words or the action in it."}]
_THINKING = re.compile(r"<think>.*?(?:</think>|\Z)\s*", re.DOTALL)
_SPECIAL = re.compile(r"<\|(?=[a-z_]+\|>)")
CONTINUE = ("Your message was cut off by its length. Go on from exactly the character where it stopped. Do not repeat "
            "anything, do not comment, do not start again.")


class OutOfTime(RuntimeError):
    """The sprint has no time or calls left."""


class Empty(ValueError):
    """The model is there, but wrote nothing."""


class NoModel(RuntimeError):
    """No model could answer."""


@dataclass
class Provider:
    name: str
    url: str  # .../chat/completions
    model: str
    key: str = ""
    headers: Dict[str, str] = field(default_factory=dict)
    body: Dict[str, Any] = field(default_factory=dict)  # extra request fields
    piece: int = 6000  # tokens asked for at once; a longer reply is fetched in pieces
    max_prompt_chars: int = 200_000
    timeout: float = 60.0  # of silence
    sees: bool = False  # takes images
    local: bool = False
    resumes: bool = False  # goes on by itself from a reply that ends in the middle
    down_until: float = 0.0
    failures: int = 0
    room: int = 0  # extra tokens for a model that thinks unseen; found out by a reply that ran out of tokens after few words or none
    slow: bool = False  # took over a minute for an answer in this sprint: only asked when no other can


def clean_text(text: str) -> str:
    """Text from outside, unable to pass for the model's own control tokens."""
    return _SPECIAL.sub("< |", text)


def join_pieces(first: str, second: str) -> str:
    """Glue a continued reply on, without the bit a model likes to repeat."""
    for size in range(min(400, len(first), len(second)), 11, -1):
        if first.endswith(second[:size]):
            return first + second[size:]
    return first + second


def _trim(messages: List[Message], limit: int) -> List[Message]:
    """Fit a small model: keep the first and the newest messages, shorten the middle ones, oldest first."""
    messages = [dict(m) for m in messages]
    size = sum(len(str(m["content"])) for m in messages)
    for m in messages[1:-1]:
        if size <= limit:
            break
        text = str(m["content"])
        if len(text) > 600:
            m["content"] = text[:300] + "\n[...]\n" + text[-200:]
            size -= len(text) - len(m["content"])
    last = messages[-1]
    if size > limit and isinstance(last["content"], str):
        keep = max(2000, len(last["content"]) - (size - limit))
        if keep < len(last["content"]):
            last["content"] = last["content"][:keep // 3] + "\n[...]\n" + last["content"][-(keep * 2 // 3):]
    return messages


class Chat:
    """`say` tries the providers in order. One that fails rests for a while, and the next one takes over."""

    def __init__(self, providers: List[Provider], *, seconds: float = 1500, max_calls: int = 300,
                 transport: Optional[httpx.BaseTransport] = None, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep, eyes: Optional[Provider] = None) -> None:
        if not providers:
            raise NoModel("no model is set up (see the provider keys in config.py)")
        self.providers = providers
        self.prefer: Dict[str, str] = {}  # job -> provider, as the agents chose
        self.last = ""  # who answered last
        self.stopped: Callable[[], bool] = lambda: False  # asked before every message: did the owner press pause, or start a game?
        self.eyes = eyes  # a second model on this PC, only asked to look at pictures
        self.clock, self.sleep = clock, sleep
        self.began, self.most = clock(), seconds
        self.ends_at = self.began + seconds
        self.max_calls = max_calls
        self.calls = 0
        self.tokens = 0
        self.used: Dict[str, int] = {}
        self.errors: List[str] = []
        self.transport = transport
        self.http = httpx.Client(transport=transport, trust_env=not all(p.local for p in providers))

    def limit(self, seconds: float) -> None:
        """The whole sprint takes this long at most, and never longer than the program allowed at the start."""
        self.ends_at = self.began + min(seconds, self.most)

    # -- time ---------------------------------------------------------------------------------------------------
    def seconds_left(self) -> float:
        return self.ends_at - self.clock()

    def calls_left(self) -> int:
        return self.max_calls - self.calls

    @property
    def sees(self) -> bool:
        return any(p.sees and p.down_until <= self.clock() for p in self.providers)

    @property
    def can_look(self) -> bool:
        return self.sees or bool(self.eyes and self.eyes.failures < 2)

    def look(self, picture: bytes, question: str) -> str:
        """What a model that can see says about a picture; "" when none can."""
        ask = [{"role": "user", "content": "This is a screenshot of a page as a visitor sees it. Say exactly what is there; if something is not visible, say so. "
                "Name what looks unfinished, ugly, cramped, empty or wrong, and where.\n\n" + question.strip()}]
        for p in [p for p in self.providers if p.sees and p.down_until <= self.clock()] + ([self.eyes] if self.eyes and self.eyes.failures < 2 else []):
            if self.seconds_left() < 60 or self.calls_left() <= 0:
                break
            try:
                return self._call(p, ask, 700, 0.3, False, [picture])[0].strip()
            except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError) as exc:
                self._failed(p, exc)
        return ""

    # -- one reply ----------------------------------------------------------------------------------------------
    def say(self, messages: List[Message], *, max_tokens: int = 1500, temperature: float = 0.8, think: bool = False,
            images: Optional[List[bytes]] = None, job: str = "talk", avoid: str = "") -> str:
        """The model's whole reply as text. `images` (PNG) go with the last message when a model can see. `job` is asked of the
        model the agents chose for it; `avoid` is the one that made what is being checked, used only when there is no other."""
        order = {"job": self.prefer.get(job, ""), "avoid": avoid}
        if self.stopped():
            raise OutOfTime("the owner paused the studio or started a game")
        text, wanted, tries = "", max_tokens, 0
        while True:
            turn = list(messages)
            if text:
                turn += [{"role": "assistant", "content": text}]
            piece, cut = self._ask(turn, wanted, temperature, think and not text, images if not text else None, order)
            text = join_pieces(text, piece) if text else piece
            wanted -= max(1, len(piece) // 4)
            tries += 1
            if not cut or wanted < 200 or tries >= 8:
                return text.strip()

    def _ask(self, messages: List[Message], max_tokens: int, temperature: float, think: bool,
             images: Optional[List[bytes]], order: Dict[str, str]) -> tuple[str, bool]:
        last, empty = "", 0
        for attempt in range(2):
            ready = [p for p in self.providers if p.down_until <= self.clock()]
            for provider in sorted(ready, key=lambda p: (p.slow, p.name == order["avoid"], bool(images) and not p.sees, p.name != order["job"])):
                if self.seconds_left() <= 5 or self.calls_left() <= 0:
                    raise OutOfTime("the sprint's time or number of calls is used up")
                started = self.clock()
                try:
                    while True:
                        try:
                            return self._call(provider, messages + EMPTY if empty else messages, max_tokens, temperature, think, images if not empty else None)
                        except Empty:  # the model works, so no rest and no other model: ask again, and then let it be silent
                            empty += 1
                            if empty >= 3 or messages[-1]["role"] == "assistant" or self.seconds_left() <= 5 or self.calls_left() <= 0:
                                return "", False
                except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError) as exc:
                    last = self._failed(provider, exc, self.clock() - started)
            wait = min((p.down_until for p in self.providers), default=0) - self.clock()
            if attempt or wait > min(90, self.seconds_left() - 30):
                break
            self.sleep(max(1.0, wait))
        raise NoModel(f"no model answered: {last or 'all are resting after errors'}")

    def _failed(self, provider: Provider, exc: Exception, took: float) -> str:
        status = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else 0
        provider.failures += 1
        # a used-up quota or a bad key will not get better during this sprint; the rest may
        rest = 3600.0 if status in (401, 402, 403, 404) else 60.0 * provider.failures if status == 429 else 20.0 * provider.failures
        if isinstance(exc, httpx.TransportError) and not provider.local:  # 2026-12-24: seven waits of 2 minutes for a model that never answered
            rest = max(rest, 10.0 * took * provider.failures)
        provider.down_until = self.clock() + rest
        note = f"{provider.name}: {type(exc).__name__} {status or ''}".strip()  # never the exception text: it can hold a key
        self.errors.append(note)
        logger.warning("%s; resting %.0f s", note, rest)
        return note

    def _call(self, p: Provider, messages: List[Message], max_tokens: int, temperature: float, think: bool,
              images: Optional[List[bytes]]) -> tuple[str, bool]:
        messages = [{**m, "content": hide_keys(str(m["content"])) or "(nothing)"} for m in _trim(messages, p.max_prompt_chars)]  # whatever happened before this: no key goes to a model
        if messages[-1]["role"] == "assistant" and not p.resumes:
            messages.append({"role": "user", "content": CONTINUE})
        if images and p.sees and messages[-1]["role"] == "user":
            parts: List[Dict[str, Any]] = [{"type": "text", "text": messages[-1]["content"]}]
            parts += [{"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(i).decode()}}
                      for i in images]
            messages[-1] = {**messages[-1], "content": parts}
        if think:  # what it thinks counts as tokens too
            max_tokens = 8000
        body = {"model": p.model, "messages": messages, "temperature": temperature,
                "max_tokens": (max_tokens if think else min(max_tokens, p.piece)) + p.room, "stream": True, **p.body}
        if think:
            body.pop("reasoning_effort", None)
        elif p.local:
            body["reasoning_effort"] = "none"
        self.calls += 1
        started = self.clock()
        text, finish, thought = "", None, 0
        timeout = httpx.Timeout(min(p.timeout, max(10.0, self.seconds_left())), connect=15.0)
        headers = {**({"Authorization": f"Bearer {p.key}"} if p.key else {}), **p.headers}
        with self.http.stream("POST", p.url, json=body, headers=headers, timeout=timeout) as resp:
            if resp.status_code >= 400:
                resp.read()
                logger.info("%s said: %s", p.name, resp.text[:300])
            resp.raise_for_status()
            for line in resp.iter_lines():
                if not line.startswith("data:") or line.strip() == "data: [DONE]":
                    continue
                for choice in json.loads(line[5:]).get("choices") or []:
                    delta = choice.get("delta") or {}
                    text += delta.get("content") or ""
                    thought += len(delta.get("reasoning_content") or delta.get("reasoning") or "")
                    finish = choice.get("finish_reason") or finish
        text = _THINKING.sub("", text)
        if finish == "length" and not think and not p.local and len(text) // 4 < min(max_tokens, p.piece) // 2:
            p.room = 4000
        p.slow = p.slow or not p.local and self.clock() - started > 60  # 2026-12-28: one check by a slow model took 10 of the 40 minutes
        if not text.strip():
            if think:  # it thought until its tokens were used up
                return self._call(p, messages, 2000, temperature, False, images)
            logger.info("%s wrote nothing in %.0f s (%d characters of thinking, %s)", p.name, self.clock() - started, thought, finish)
            raise Empty("empty reply")
        p.failures = 0
        self.tokens += len(text) // 4
        self.last = p.name
        self.used[p.name] = self.used.get(p.name, 0) + 1
        logger.info("%s answered: %d characters in %.0f s%s", p.name, len(text), self.clock() - started,
                    " (cut)" if finish == "length" else "")
        return text, finish == "length"


def _can_see(s: Settings, model: str) -> bool:
    """A model on this PC takes pictures when the owner named it as the one that sees, or gave it a name like qwen4-35b-a3b-eyes."""
    return model.endswith("-eyes") or model == s.local_eyes_model


def _self_hosted(s: Settings) -> Optional[Provider]:
    """The owner's PC through its tunnel: https only, and only with a login."""
    url = urlparse(s.self_hosted_llm_url.strip())
    access = bool(s.cf_access_client_id and s.cf_access_client_secret)
    if url.scheme != "https" or not url.hostname or not (access or s.self_hosted_llm_api_key):
        if s.self_hosted_llm_url:
            logger.warning("SELF_HOSTED_LLM_URL is not used: it needs https and a login")
        return None
    base = s.self_hosted_llm_url.strip().rstrip("/")
    if not base.endswith("/chat/completions"):
        base += "/chat/completions" if base.endswith("/v1") else "/v1/chat/completions"
    headers = {"CF-Access-Client-Id": s.cf_access_client_id, "CF-Access-Client-Secret": s.cf_access_client_secret} if access else {}
    # the tunnel drops an answer that takes over 100 s to start, and the PC's guard sends it in one go: small pieces
    return Provider("self_hosted", base, s.self_hosted_llm_model, s.self_hosted_llm_api_key, headers,
                    body={"reasoning_effort": "none"}, piece=5000, timeout=120, max_prompt_chars=160_000, resumes=True,
                    sees=_can_see(s, s.self_hosted_llm_model))


def _on_this_pc(s: Settings) -> Provider:
    base = s.local_llm_base_url.rstrip("/")
    if urlparse(base).hostname not in ("127.0.0.1", "localhost", "::1"):
        raise NoModel("AVC_LOCAL_LLM_BASE_URL must be on this PC")
    return Provider("local", base + "/chat/completions", s.local_llm_model, piece=6000, timeout=600,
                    max_prompt_chars=int(s.local_llm_context_tokens * 2.6), local=True, resumes=True, sees=_can_see(s, s.local_llm_model))


def build_providers(s: Settings) -> List[Provider]:
    """The local model alone, or every free cloud model whose key is there, best first, the owner's PC in between."""
    here = _on_this_pc(s) if s.llm_backend in ("local", "pc") else None
    if s.llm_backend == "local":
        return [here]  # type: ignore[list-item]
    pool: List[Optional[Provider]] = []
    if s.gemini_api_key:
        google = "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
        pool += [Provider("gemini", google, s.model, s.gemini_api_key, piece=16000, sees=True, max_prompt_chars=400_000)]
        if s.fallback_model:
            pool += [Provider("gemini_backup", google, s.fallback_model, s.gemini_api_key, piece=16000, sees=True,
                              max_prompt_chars=400_000)]
    if s.nvidia_api_key:
        pool += [Provider("nvidia", "https://integrate.api.nvidia.com/v1/chat/completions", s.nvidia_smart_model,
                          s.nvidia_api_key, piece=8000)]
    if s.cerebras_api_key:
        pool += [Provider("cerebras", "https://api.cerebras.ai/v1/chat/completions", "gpt-oss-120b", s.cerebras_api_key,
                          piece=8000, max_prompt_chars=150_000)]
    if s.cloudflare_api_token and s.cloudflare_account_id:
        pool += [Provider("cloudflare", "https://api.cloudflare.com/client/v4/accounts/"
                          f"{s.cloudflare_account_id.strip()}/ai/v1/chat/completions", "@cf/openai/gpt-oss-120b",
                          s.cloudflare_api_token, piece=8000, max_prompt_chars=150_000)]
    pool += [here or _self_hosted(s)]
    if s.openrouter_api_key:
        pool += [Provider("openrouter", "https://openrouter.ai/api/v1/chat/completions", "openrouter/free",
                          s.openrouter_api_key, piece=8000)]
    if s.mistral_api_key:
        pool += [Provider("mistral", "https://api.mistral.ai/v1/chat/completions", "mistral-small-latest",
                          s.mistral_api_key, piece=8000, max_prompt_chars=90_000)]
    if s.groq_api_key:
        pool += [Provider("groq", "https://api.groq.com/openai/v1/chat/completions", "openai/gpt-oss-120b", s.groq_api_key,
                          piece=4000, max_prompt_chars=18_000)]
    if s.gemini_api_key:
        pool += [Provider("gemini_fast", google, s.fast_model, s.gemini_api_key, piece=8000, sees=True)]
    if s.hf_api_token:
        pool += [Provider("huggingface", "https://router.huggingface.co/v1/chat/completions",
                          "meta-llama/Llama-3.3-70B-Instruct", s.hf_api_token, piece=8000, max_prompt_chars=90_000)]
    own = urlparse(s.self_hosted_llm_url).hostname or ""
    return [p for p in pool if p and is_free(p.url, p.model, own)]


def build_eyes(s: Settings) -> Optional[Provider]:
    """Only for a local model that cannot see: another model in the same LM Studio, which swaps the two (about a minute)."""
    if s.llm_backend == "cloud" or not s.local_eyes_model or _can_see(s, s.local_llm_model):
        return None
    return Provider("local_eyes", s.local_llm_base_url.rstrip("/") + "/chat/completions", s.local_eyes_model, timeout=240, piece=1000, local=True, sees=True)
