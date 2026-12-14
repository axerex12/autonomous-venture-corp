"""Conformance tests for standardized AVC integration protocols."""

from __future__ import annotations

from avc.config import Settings
from avc.interfaces import (
    GPUWorkerProtocol,
    LLMProviderProtocol,
    PublishingProviderProtocol,
    ResearchSourceProtocol,
    RevenueSyncProtocol,
    SandboxProviderProtocol,
)
from avc.llm import (
    LocalLMStudioProvider,
    LocalOllamaProvider,
    MockLLMClient,
    MultiProviderLLMClient,
    OpenAICompatibleProvider,
)
from avc.modal_client import ModalMediaClient
from avc.research import MarketResearchScraper, MockMarketResearchScraper
from avc.sandbox import build_sandbox
from avc.ventures.digital_product import LemonSqueezyPublisher, StripePublisher
from avc.ventures.polar import PolarPublisher


class _IncompleteStub:
    pass


def test_llm_providers_conform_to_protocol() -> None:
    mock = MockLLMClient()
    openai_compat = OpenAICompatibleProvider(
        name="stub",
        endpoint_url="https://example.invalid/v1/chat/completions",
        api_key="stub-key",
        smart_model="m1",
        fast_model="m2",
    )
    ollama = LocalOllamaProvider(
        base_url="http://127.0.0.1:11434/v1",
        model="qwen2.5:14b",
        timeout_seconds=60.0,
        context_tokens=32768,
        max_output_tokens=4096,
    )
    lmstudio = LocalLMStudioProvider(
        base_url="http://127.0.0.1:1234/v1",
        model="qwen2.5:14b",
        timeout_seconds=60.0,
        context_tokens=32768,
        max_output_tokens=4096,
    )
    multi = MultiProviderLLMClient([mock])

    for client in (mock, openai_compat, ollama, lmstudio, multi):
        assert isinstance(client, LLMProviderProtocol)

    assert not isinstance(_IncompleteStub(), LLMProviderProtocol)


def test_research_sources_conform_to_protocol() -> None:
    assert isinstance(MarketResearchScraper(), ResearchSourceProtocol)
    assert isinstance(MockMarketResearchScraper(), ResearchSourceProtocol)
    assert not isinstance(_IncompleteStub(), ResearchSourceProtocol)


def test_publishing_and_revenue_providers_conform_to_protocols() -> None:
    polar = PolarPublisher(access_token="", dry_run=True)
    stripe = StripePublisher(secret_key="", dry_run=True)
    lemon = LemonSqueezyPublisher(api_key="", store_id="", dry_run=True)

    for pub in (polar, stripe, lemon):
        assert isinstance(pub, PublishingProviderProtocol)
        assert isinstance(pub, RevenueSyncProtocol)

    assert not isinstance(_IncompleteStub(), PublishingProviderProtocol)
    assert not isinstance(_IncompleteStub(), RevenueSyncProtocol)


def test_sandbox_and_gpu_worker_conform_to_protocols() -> None:
    settings = Settings(_env_file=None, dry_run=True, sandbox_backend="docker")
    sandbox = build_sandbox(settings)
    modal = ModalMediaClient(dry_run=True)

    assert sandbox is not None
    assert isinstance(sandbox, SandboxProviderProtocol)
    assert isinstance(modal, GPUWorkerProtocol)
    assert not isinstance(_IncompleteStub(), SandboxProviderProtocol)
    assert not isinstance(_IncompleteStub(), GPUWorkerProtocol)
