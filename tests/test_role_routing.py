"""Tests for role-based cross-family routing, judge reasoning, CompetitorVerifier JS fallback, and Reddit OAuth."""

from __future__ import annotations

import json
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Type, TypeVar

import httpx
import pytest
from pydantic import BaseModel

from avc.agents import judge_product_fit, judge_shared_problem, judge_source_qualification
from avc.config import Settings
from avc.llm import (
    GeminiInteractionsClient,
    LocalLMStudioProvider,
    MultiProviderLLMClient,
    OpenAICompatibleProvider,
    ProviderResponseError,
    build_free_llm_pool,
    llm_task_role,
)
from avc.models import (
    CompanyConfig,
    CompetitorClaim,
    ProblemMatchJudgement,
    ProductFitVerdict,
    SourceQualification,
)
from avc.research import CompetitorVerifier, MarketResearchScraper
from avc.state import StateStore

T = TypeVar("T", bound=BaseModel)


class _NamedStubLLM:
    def __init__(self, name: str, calls: list[tuple[str, bool]]) -> None:
        self.name = name
        self.calls = calls
        self.calls_made_in_run = 0
        self.model_usage: dict[str, int] = {}

    def generate_structured(
        self,
        *,
        system_instruction: str,
        prompt: str,
        response_model: Type[T],
        fast: bool = False,
    ) -> T:
        self.calls.append((self.name, fast))
        self.calls_made_in_run += 1
        self.model_usage[self.name] = self.model_usage.get(self.name, 0) + 1
        if response_model is SourceQualification:
            return response_model.model_validate(
                {
                    "source_id": "hn-1",
                    "built_or_offers_evidence": "",
                    "solved_evidence": "",
                    "affected": "the_author",
                    "specificity": "concrete_task_blocked",
                    "kind": "own_unresolved_problem",
                    "experience_evidence": "I spend hours matching invoices",
                    "actor": "freelancer",
                    "task": "match invoices",
                    "obstacle": "manual work",
                    "desired_outcome": "fast matching",
                }
            )
        if response_model is ProblemMatchJudgement:
            return response_model.model_validate(
                {
                    "authors": [],
                    "manifestation_differences": "none",
                    "differences_explanation": "same",
                    "same_task": "yes",
                    "same_desired_outcome": "yes",
                    "same_obstacle": "yes",
                    "relation": "same_specific_need",
                    "shared_problem": "matching invoices by hand",
                    "authors_with_shared_need": ["hn-1#s1", "hn-2#s1"],
                }
            )
        if response_model is ProductFitVerdict:
            return response_model.model_validate(
                {
                    "source_id": "hn-1",
                    "sentence_evidence": "I spend hours matching invoices",
                    "author_problem": "matching invoices",
                    "verdict": "directly_solves",
                    "citations": [{"number": 1, "how_it_solves": "Matches invoices automatically."}],
                    "explanation": "Solves it.",
                }
            )
        raise ValueError(f"Unsupported model: {response_model}")

    def generate_grounded_text(
        self,
        *,
        system_instruction: str,
        prompt: str,
        use_search: bool = True,
        fast: bool = False,
    ) -> str:
        self.calls.append((self.name, fast))
        return "ok"


def test_multiprovider_routes_qa_adversarial_to_different_family() -> None:
    calls: list[tuple[str, bool]] = []
    p1 = _NamedStubLLM("gemini", calls)
    p2 = _NamedStubLLM("cerebras", calls)
    client = MultiProviderLLMClient([p1, p2])

    with llm_task_role(client, "builder"):
        client.generate_grounded_text(system_instruction="sys", prompt="build")
    assert client._last_builder_provider == "gemini"

    with llm_task_role(client, "qa_adversarial"):
        client.generate_grounded_text(system_instruction="sys", prompt="audit")

    assert [name for name, _ in calls] == ["gemini", "cerebras"]


def test_demand_judges_never_use_fast_flag() -> None:
    calls: list[tuple[str, bool]] = []
    stub = _NamedStubLLM("gemini", calls)

    judge_source_qualification(
        stub,
        {"source_id": "hn-1", "title": "t", "quote": "I spend hours matching invoices.", "context": "ctx"},
    )
    judge_shared_problem(
        stub,
        [
            {"sentence_id": "hn-1#s1", "title": "t1", "quote": "I spend hours matching invoices.", "context": "c1"},
            {"sentence_id": "hn-2#s1", "title": "t2", "quote": "Matching invoices takes forever.", "context": "c2"},
        ],
    )
    judge_product_fit(
        stub,
        "Invoice Matcher",
        "Matches invoices",
        ["Automatically matches bank lines to invoices"],
        [{"source_id": "hn-1", "title": "t", "quote": "I spend hours matching invoices.", "context": "ctx"}],
    )

    assert len(calls) == 3
    assert all(fast is False for _, fast in calls)


def test_lmstudio_judge_reasoning_allows_judge_only_and_still_blocks_content_markers() -> None:
    provider = LocalLMStudioProvider(
        base_url="http://127.0.0.1:1234/v1",
        model="qwen4-35b-a3b",
        timeout_seconds=30,
        context_tokens=32768,
        max_output_tokens=2048,
        reasoning="off",
        judge_reasoning="on",
    )
    provider._prompt_bound = 100

    body_with_reasoning = json.dumps(
        {
            "choices": [{"message": {"content": '{"ok": true}', "reasoning_content": "step by step"}}],
            "usage": {"prompt_tokens": 10, "completion_tokens_details": {"reasoning_tokens": 5}},
        }
    ).encode("utf-8")
    resp = httpx.Response(200, content=body_with_reasoning)

    # Non-judge call must still reject reasoning
    with pytest.raises(ProviderResponseError, match="reasoning is off"):
        provider._check_reply(resp)

    # Judge call allows reasoning_content
    with llm_task_role(provider, "judge"):
        provider._check_reply(resp)

    # Even during judge call, leaked <think> marker in content is still rejected
    leaked = httpx.Response(
        200,
        content=json.dumps(
            {
                "choices": [{"message": {"content": "<think>secret</think>{}", "reasoning_content": "ok"}}],
                "usage": {"prompt_tokens": 10},
            }
        ).encode("utf-8"),
    )
    with llm_task_role(provider, "judge"):
        with pytest.raises(ProviderResponseError, match="reasoning-channel text"):
            provider._check_reply(leaked)


def test_competitor_verifier_js_fallback_recovers_rendered_prices() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<html><body><h1>Acme Pricing</h1><div id='app'></div></body></html>")

    verifier = CompetitorVerifier(
        transport=httpx.MockTransport(handler),
        js_fetcher=lambda url: "Acme Pro Plan $29/month or $290/year",
    )
    res = verifier.verify([CompetitorClaim(name="Acme", url="https://acme.example.com/pricing",
                                       claimed_price="$29", job_terms=["pro plan"])])
    assert len(res) == 1
    assert res[0].status == "verified"
    assert "js-rendered" in res[0].detail
    assert "$29" in res[0].price_evidence


def test_market_research_scraper_reddit_oauth_parses_pain_posts() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "www.reddit.com" and request.url.path == "/api/v1/access_token":
            return httpx.Response(200, json={"access_token": "tok_abc"})
        if request.url.host == "oauth.reddit.com":
            assert request.headers.get("authorization") == "Bearer tok_abc"
            return httpx.Response(
                200,
                json={
                    "data": {
                        "children": [
                            {
                                "data": {
                                    "author": "alice_dev",
                                    "subreddit": "ObsidianMD",
                                    "title": "Is there a tool to clean messy CSV imports?",
                                    "selftext": "I spend hours fixing CSV columns manually.",
                                    "permalink": "/r/ObsidianMD/comments/xyz/csv_tool/",
                                    "score": 14,
                                }
                            },
                            {
                                "data": {
                                    "author": "[deleted]",
                                    "subreddit": "ObsidianMD",
                                    "title": "Deleted",
                                    "selftext": "ignored",
                                    "permalink": "/r/ObsidianMD/comments/del/x/",
                                }
                            },
                        ]
                    }
                },
            )
        return httpx.Response(404)

    scraper = MarketResearchScraper(
        transport=httpx.MockTransport(handler),
        reddit_client_id="cid",
        reddit_client_secret="csec",
    )
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        items = scraper.fetch_reddit_oauth(client)

    assert len(items) == 1
    assert items[0].source == "pain_search"
    assert items[0].author == "alice_dev"
    assert items[0].url == "https://www.reddit.com/r/ObsidianMD/comments/xyz/csv_tool/"
    assert "reddit_oauth" in items[0].tags


class _AnswerModel(BaseModel):
    answer: str


def test_local_plus_gemini_routes_smart_timeout_to_local_before_flash_lite(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(time, "sleep", lambda *_: None)
    settings = Settings(
        AVC_ROOT_DIR=tmp_path,
        AVC_STATE_DIR=tmp_path / "state",
        AVC_DOCS_DIR=tmp_path / "docs",
        AVC_LLM_BACKEND="local",
        GEMINI_API_KEY="gem-test",
        AVC_FALLBACK_MODEL="gemini-3.6-flash",
    )
    store = StateStore(settings.resolved_state_dir, settings.resolved_docs_dir)
    store.ensure_dirs()
    store.save_company_config(CompanyConfig(use_gemini_free=True))

    local_calls: list[tuple[str, bool]] = []
    local_stub = _NamedStubLLM("lmstudio", local_calls)
    monkeypatch.setattr("avc.llm.build_local_llm", lambda _s: local_stub)

    overrides = {
        "model": "gemini-4-hydrogen",
        "fast_model": "gemini-3.1-flash-lite",
        "daily_call_budget": 300,
        "smart_model_daily_cap": 18,
    }
    pool = build_free_llm_pool(settings, overrides, store)
    assert isinstance(pool, MultiProviderLLMClient)
    assert [p.name for p in pool.providers] == ["gemini", "lmstudio", "gemini_fast"]
    assert [p.name for p in pool.fast_providers] == ["gemini_fast", "lmstudio"]

    gem_calls: list[str] = []

    def _timeout_create(**kw):
        gem_calls.append(kw["model"])
        raise httpx.ReadTimeout("timed out")

    pool.providers[0]._client = SimpleNamespace(interactions=SimpleNamespace(create=_timeout_create))

    qual = judge_source_qualification(
        pool,
        {"source_id": "hn-1", "title": "InvoiceFlow", "quote": "I spend hours matching invoices.", "context": "ctx"},
    )
    assert qual.kind == "own_unresolved_problem"
    assert local_calls == [("lmstudio", False)]
    assert "gemini-3.1-flash-lite" not in gem_calls


def test_smart_transient_retry_and_two_strike_exhaustion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(time, "sleep", lambda *_: None)
    store = StateStore(tmp_path / "state", tmp_path / "docs")
    store.ensure_dirs()
    client = GeminiInteractionsClient(
        api_key="gem-test",
        model="gemini-4-hydrogen",
        fast_model="gemini-3.1-flash-lite",
        rpm_limit=1000,
        daily_call_budget=100,
        state_store=store,
        smart_model_daily_cap=18,
        allow_fast_fallback=False,
        retry_smart_transient=True,
    )

    attempts = {"count": 0}

    def _flaky_then_ok(**kw):
        attempts["count"] += 1
        if attempts["count"] == 1:
            raise httpx.ReadTimeout("")
        return SimpleNamespace(output_text='{"answer": "ok"}')

    client._client = SimpleNamespace(interactions=SimpleNamespace(create=_flaky_then_ok))
    res = client.generate_structured(
        system_instruction="sys", prompt="p", response_model=_AnswerModel, fast=False
    )
    assert res.answer == "ok"
    assert attempts["count"] == 2
    assert client._smart_exhausted is False

    # 1st failed call (after retry) does NOT permanently exhaust smart model; 2nd failed call does.
    client._client = SimpleNamespace(
        interactions=SimpleNamespace(create=lambda **kw: (_ for _ in ()).throw(httpx.ReadTimeout("")))
    )
    with pytest.raises(httpx.ReadTimeout):
        client.generate_structured(system_instruction="sys", prompt="p", response_model=_AnswerModel, fast=False)
    assert client._smart_exhausted is False

    with pytest.raises(httpx.ReadTimeout):
        client.generate_structured(system_instruction="sys", prompt="p", response_model=_AnswerModel, fast=False)
    assert client._smart_exhausted is True

    # Hard quota error (429) exhausts immediately with 1 attempt.
    client2 = GeminiInteractionsClient(
        api_key="gem-test",
        model="gemini-4-hydrogen",
        fast_model="gemini-3.1-flash-lite",
        rpm_limit=1000,
        daily_call_budget=100,
        state_store=store,
        smart_model_daily_cap=18,
        allow_fast_fallback=False,
        retry_smart_transient=True,
    )
    q_calls = 0

    def _quota_err(**kw):
        nonlocal q_calls
        q_calls += 1
        raise RuntimeError("429 RESOURCE_EXHAUSTED")

    client2._client = SimpleNamespace(interactions=SimpleNamespace(create=_quota_err))
    with pytest.raises(RuntimeError, match="429"):
        client2.generate_structured(system_instruction="sys", prompt="p", response_model=_AnswerModel, fast=False)
    assert q_calls == 1
    assert client2._smart_exhausted is True


def test_fetch_discourse_threads_logs_deadline_and_exception_type() -> None:
    scraper = MarketResearchScraper()
    with httpx.Client() as client:
        with pytest.raises(RuntimeError, match="deadline"):
            scraper.fetch_discourse_threads(client, deadline=time.monotonic() - 1.0)

    def _timeout_handler(_request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("")

    with httpx.Client(transport=httpx.MockTransport(_timeout_handler)) as client:
        with pytest.raises(RuntimeError, match="ReadTimeout"):
            scraper.fetch_discourse_threads(client)


def test_a_badly_formed_answer_is_repaired_with_the_task_and_the_whole_answer_in_view() -> None:
    prompts: list[str] = []
    broken = json.dumps({"wrong": "start " + "x" * 5000 + " end"})

    def handler(request: httpx.Request) -> httpx.Response:
        prompts.append(json.loads(request.content)["messages"][1]["content"])
        return httpx.Response(200, json={"choices": [{"message": {
            "content": broken if len(prompts) == 1 else '{"answer": "repaired"}'}}]})

    provider = OpenAICompatibleProvider(
        name="cerebras", endpoint_url="https://api.cerebras.ai/v1/chat/completions", api_key="test-key",
        smart_model="m", fast_model="m", rpm_limit=1000, schema_repair_retries=1, transport=httpx.MockTransport(handler))
    assert provider.generate_structured(system_instruction="s", prompt="Build the tax table.",
                                        response_model=_AnswerModel).answer == "repaired"
    assert "Build the tax table." in prompts[1] and broken in prompts[1] and "answer\n  Field required" in prompts[1]


def test_openai_compatible_prompt_trimming_and_schema_repair(tmp_path: Path) -> None:
    seen_prompts: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        seen_prompts.append(body["messages"][1]["content"])
        if len(seen_prompts) == 1:
            return httpx.Response(200, json={"choices": [{"message": {"content": '{"wrong": "field"}'}}]})
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"answer": "repaired"}'}}]})

    provider = OpenAICompatibleProvider(
        name="groq",
        endpoint_url="https://api.groq.com/openai/v1/chat/completions",
        api_key="test-key",
        smart_model="openai/gpt-oss-120b",
        fast_model="openai/gpt-oss-20b",
        rpm_limit=1000,
        max_prompt_chars=500,
        schema_repair_retries=1,
        transport=httpx.MockTransport(handler),
    )
    res = provider.generate_structured(
        system_instruction="sys",
        prompt="HEAD " + ("x" * 1000) + " TAIL",
        response_model=_AnswerModel,
        fast=False,
    )
    assert res.answer == "repaired"
    assert len(seen_prompts) == 2
    assert len(seen_prompts[0]) <= 500
    assert "trimmed to fit provider request limit" in seen_prompts[0]
    assert "TAIL" in seen_prompts[0]

    # Verify build_free_llm_pool configures Groq cap and OpenRouter 35s timeout
    settings = Settings(
        AVC_ROOT_DIR=tmp_path,
        AVC_STATE_DIR=tmp_path / "state",
        AVC_DOCS_DIR=tmp_path / "docs",
        GROQ_API_KEY="g-key",
        OPENROUTER_API_KEY="or-key",
    )
    store = StateStore(settings.resolved_state_dir, settings.resolved_docs_dir)
    store.ensure_dirs()
    pool = build_free_llm_pool(settings, {"model": "gemini-4-hydrogen", "fast_model": "gemini-3.1-flash-lite", "daily_call_budget": 100, "smart_model_daily_cap": 18}, store)
    by_name = {p.name: p for p in pool.providers}
    assert by_name["groq"].max_prompt_chars == 18000
    assert by_name["groq"].schema_repair_retries == 1
    assert by_name["openrouter"].timeout_seconds == 35.0
    assert by_name["openrouter"].schema_repair_retries == 1
