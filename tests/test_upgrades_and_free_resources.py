from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx
from pydantic import BaseModel

from avc.boardroom import BoardroomOrchestrator
from avc.config import Settings
from avc.funnel import rebuild_seo_sitemap
from avc.llm import GeminiInteractionsClient, MockLLMClient
from avc.models import VentureRecord, VentureType
from avc.research import MarketResearchScraper
from avc.state import StateStore
from avc.telegram_bot import TelegramController
from avc.treasury import TreasuryManager
from avc.ventures.digital_product import StripePublisher


class _DummyOut(BaseModel):
    answer: str


def test_build_qa_payload_includes_source_files(tmp_path: Path) -> None:
    settings = Settings(
        AVC_DRY_RUN=True,
        AVC_ROOT_DIR=tmp_path,
        AVC_STATE_DIR=tmp_path / "state",
        AVC_DOCS_DIR=tmp_path / "docs",
    )
    store = StateStore(settings.resolved_state_dir, settings.resolved_docs_dir)
    treasury = TreasuryManager(store, settings.allowed_vendors)
    tg = TelegramController(bot_token="", chat_id="", state_store=store, treasury=treasury)
    orch = BoardroomOrchestrator(
        settings=settings,
        state_store=store,
        llm=MockLLMClient(),
        treasury=treasury,
        telegram=tg,
    )

    art_dir = store.venture_artifact_dir("ven_qa_prev")
    (art_dir / "index.html").write_text("<!DOCTYPE html><html><body><h1>App</h1></body></html>", encoding="utf-8")
    (art_dir / "app.js").write_text("console.log('hello');", encoding="utf-8")
    (art_dir / "spec.json").write_text('{"product_name": "X"}', encoding="utf-8")

    venture = VentureRecord(
        venture_id="ven_qa_prev",
        title="App",
        venture_type=VentureType.WILDCARD_EXPERIMENT,
        artifact_dir=str(art_dir),
    )
    payload = json.loads(orch._build_qa_payload(venture))
    # Round-4: source_files is the single complete copy (no file_previews
    # duplication of the same content).
    assert "file_previews" not in payload
    assert "index.html" in payload["source_files"]
    assert "<h1>App</h1>" in "".join(
        s["text"] for s in payload["source_files"]["index.html"])
    assert "app.js" in payload["source_files"]


def test_three_tier_gemini_fallback_cascade(tmp_path: Path) -> None:
    models_called: list[str] = []

    def _handler(kw):
        models_called.append(kw["model"])
        if kw["model"] == "gemini-4-hydrogen":
            raise RuntimeError("429 RESOURCE_EXHAUSTED")
        if kw["model"] == "gemini-3.6-flash":
            raise RuntimeError("429 RESOURCE_EXHAUSTED")
        return '{"answer": "tier3-ok"}'

    store = StateStore(tmp_path / "state", tmp_path / "docs")
    client = GeminiInteractionsClient(
        api_key="test-key",
        model="gemini-4-hydrogen",
        fallback_model="gemini-3.6-flash",
        fast_model="gemini-3.1-flash-lite",
        rpm_limit=1000,
        daily_call_budget=300,
        smart_model_daily_cap=60,
        state_store=store,
    )
    client._client = SimpleNamespace(
        interactions=SimpleNamespace(create=lambda **kw: SimpleNamespace(output_text=_handler(kw)))
    )

    res = client.generate_structured(
        system_instruction="sys",
        prompt="p",
        response_model=_DummyOut,
        fast=False,
    )
    assert res.answer == "tier3-ok"
    assert models_called == ["gemini-4-hydrogen", "gemini-3.6-flash", "gemini-3.1-flash-lite"]
    assert client.model_usage == {"gemini-3.1-flash-lite": 1}


def test_stripe_publisher_sets_after_completion_redirect_url(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "state", tmp_path / "docs")
    art_dir = store.venture_artifact_dir("ven_redir")
    venture = VentureRecord(
        venture_id="ven_redir",
        title="Pro Tool",
        venture_type=VentureType.WILDCARD_EXPERIMENT,
        price_cents=1999,
        artifact_dir=str(art_dir),
        dry_run=False,
    )

    captured_link_data: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/products":
            return httpx.Response(200, json={"id": "prod_r1"})
        if request.url.path == "/v1/prices":
            return httpx.Response(200, json={"id": "price_r1"})
        if request.url.path == "/v1/payment_links":
            from urllib.parse import parse_qs

            parsed = parse_qs(request.content.decode("utf-8"))
            for k, v in parsed.items():
                captured_link_data[k] = v[0]
            return httpx.Response(200, json={"id": "plink_r1", "url": "https://buy.stripe.com/r1"})
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    real_client = httpx.Client

    def mock_client_factory(*args, **kwargs):
        kwargs["transport"] = transport
        return real_client(*args, **kwargs)

    pub = StripePublisher(secret_key="sk_test_fake", dry_run=False, currency="eur")
    with patch("avc.ventures.digital_product.httpx.Client", side_effect=mock_client_factory):
        _, url = pub.create_product(
            venture,
            "Desc",
            redirect_url="https://acme.github.io/avc/experiments/ven_redir/",
        )
    assert url == "https://buy.stripe.com/r1"
    assert captured_link_data["after_completion[type]"] == "redirect"
    assert (
        captured_link_data["after_completion[redirect][url]"]
        == "https://acme.github.io/avc/experiments/ven_redir/"
    )


def test_rebuild_seo_sitemap_and_robots(tmp_path: Path) -> None:
    docs_dir = tmp_path / "docs"
    (docs_dir / "products" / "ven_p1").mkdir(parents=True)
    (docs_dir / "products" / "ven_p1" / "index.html").write_text("<h1>P1</h1>", encoding="utf-8")
    (docs_dir / "experiments" / "ven_e1").mkdir(parents=True)
    (docs_dir / "experiments" / "ven_e1" / "index.html").write_text("<h1>E1</h1>", encoding="utf-8")

    sitemap_path = rebuild_seo_sitemap(docs_dir, "axerex12/autonomous-venture-corp")
    assert sitemap_path is not None and sitemap_path.is_file()
    xml = sitemap_path.read_text(encoding="utf-8")
    assert "https://axerex12.github.io/autonomous-venture-corp/products/ven_p1/" in xml
    assert "https://axerex12.github.io/autonomous-venture-corp/experiments/ven_e1/" in xml

    robots = (docs_dir / "robots.txt").read_text(encoding="utf-8")
    assert "Sitemap: https://axerex12.github.io/autonomous-venture-corp/sitemap.xml" in robots


def test_fetch_hacker_news_queries_upvoted_posts() -> None:
    seen_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_urls.append(str(request.url))
        return httpx.Response(200, json={"hits": []})

    transport = httpx.MockTransport(handler)
    scraper = MarketResearchScraper(transport=transport)
    with httpx.Client(transport=transport) as client:
        scraper.fetch_hacker_news(client)

    assert len(seen_urls) == 1
    assert "hn.algolia.com/api/v1/search?" in seen_urls[0]
    assert "points%3E15" in seen_urls[0] or "points>15" in seen_urls[0]
