"""Tests for role-based cross-family routing, judge reasoning, CompetitorVerifier JS fallback, and Reddit OAuth."""

from __future__ import annotations

import json
from typing import Type, TypeVar

import httpx
import pytest
from pydantic import BaseModel

from avc.agents import judge_product_fit, judge_shared_problem, judge_source_qualification
from avc.llm import (
    LocalLMStudioProvider,
    MultiProviderLLMClient,
    ProviderResponseError,
    llm_task_role,
)
from avc.models import (
    CompetitorClaim,
    ProblemMatchJudgement,
    ProductFitVerdict,
    SourceQualification,
)
from avc.research import CompetitorVerifier, MarketResearchScraper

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
    res = verifier.verify([CompetitorClaim(name="Acme", url="https://acme.example.com/pricing", claimed_price="$29")])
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
