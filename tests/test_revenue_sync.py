"""Pagination, deduplication, currency, and dry-run isolation tests for revenue synchronization."""

from __future__ import annotations

from pathlib import Path

import httpx

from avc.models import VentureRecord, VentureType
from avc.ventures.digital_product import LemonSqueezyPublisher, StripePublisher
from avc.ventures.polar import PolarPublisher


def _venture(vid: str = "ven_1", ext_id: str = "prod_1") -> VentureRecord:
    return VentureRecord(
        venture_id=vid,
        title="Test Kit",
        venture_type=VentureType.DIGITAL_PRODUCT,
        external_id=ext_id,
    )


def test_polar_sync_revenue_paginates_deduplicates_and_tracks_currency(tmp_path: Path) -> None:
    v = _venture("ven_p", "prod_p")

    def handler(request: httpx.Request) -> httpx.Response:
        page = int(request.url.params.get("page", "1"))
        if page == 1:
            items = [
                {"id": f"ord_{i}", "status": "paid", "product_id": "prod_p", "net_amount": 1000, "currency": "usd"}
                for i in range(50)
            ]
            return httpx.Response(200, json={"items": items, "pagination": {"max_page": 3}})
        if page == 2:
            items = [
                {"id": f"ord_{i}", "status": "paid", "product_id": "prod_p", "net_amount": 1000, "currency": "usd"}
                for i in range(50, 99)
            ]
            # Cross-page duplicate of ord_0 + simulated order
            items.append({"id": "ord_0", "status": "paid", "product_id": "prod_p", "net_amount": 1000})
            items.append(
                {
                    "id": "ord_sim",
                    "status": "paid",
                    "product_id": "prod_p",
                    "net_amount": 5000,
                    "metadata": {"simulated": True},
                }
            )
            return httpx.Response(200, json={"items": items, "pagination": {"max_page": 3}})
        return httpx.Response(
            200,
            json={
                "items": [
                    {"id": "ord_100", "status": "paid", "product_id": "prod_p", "net_amount": 2500, "currency": "eur"}
                ],
                "pagination": {"max_page": 3},
            },
        )

    pub = PolarPublisher(access_token="polar_tok", dry_run=False, transport=httpx.MockTransport(handler))
    results, report = pub.sync_revenue_with_report([v])

    assert len(results) == 100
    assert report.pages_fetched == 3
    assert report.matched_orders == 100
    assert report.duplicate_orders_skipped == 1
    assert report.simulated_orders_skipped == 1
    assert report.total_amount_by_currency == {"usd": 99000, "eur": 2500}
    assert report.truncated is False


def test_polar_sync_respects_max_pages_truncation_flag() -> None:
    v = _venture("ven_trunc", "prod_trunc")

    def handler(request: httpx.Request) -> httpx.Response:
        page = int(request.url.params.get("page", "1"))
        return httpx.Response(
            200,
            json={
                "items": [{"id": f"ord_{page}", "status": "paid", "product_id": "prod_trunc", "net_amount": 500}],
                "pagination": {"max_page": 10},
            },
        )

    pub = PolarPublisher(access_token="polar_tok", dry_run=False, transport=httpx.MockTransport(handler))
    results, report = pub.sync_revenue_with_report([v], max_pages=2)
    assert len(results) == 2
    assert report.pages_fetched == 2
    assert report.truncated is True


def test_stripe_sync_revenue_cursor_pagination() -> None:
    v = _venture("ven_s", "prod_s")
    seen_cursors: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        cursor = request.url.params.get("starting_after")
        seen_cursors.append(cursor)
        if cursor is None:
            data = [
                {
                    "id": f"cs_{i}",
                    "status": "complete",
                    "payment_status": "paid",
                    "amount_total": 1500,
                    "currency": "usd",
                    "metadata": {"venture_id": "ven_s"},
                }
                for i in range(50)
            ]
            return httpx.Response(200, json={"data": data, "has_more": True})
        if cursor == "cs_49":
            data = [
                {
                    "id": f"cs_{i}",
                    "status": "complete",
                    "payment_status": "paid",
                    "amount_total": 1500,
                    "currency": "usd",
                    "metadata": {"venture_id": "ven_s"},
                }
                for i in range(50, 100)
            ]
            return httpx.Response(200, json={"data": data, "has_more": True})
        return httpx.Response(
            200,
            json={
                "data": [
                    {
                        "id": "cs_100",
                        "status": "complete",
                        "payment_status": "paid",
                        "amount_total": 2000,
                        "currency": "eur",
                        "metadata": {"venture_id": "ven_s"},
                    }
                ],
                "has_more": False,
            },
        )

    pub = StripePublisher(secret_key="sk_test_1", dry_run=False, transport=httpx.MockTransport(handler))
    results, report = pub.sync_revenue_with_report([v])

    assert len(results) == 101
    assert seen_cursors == [None, "cs_49", "cs_99"]
    assert report.pages_fetched == 3
    assert report.total_amount_by_currency == {"usd": 150000, "eur": 2000}


def test_stripe_sync_excludes_livemode_false_test_sessions() -> None:
    v = _venture("ven_s_test", "prod_s_test")

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "data": [
                    {
                        "id": "cs_test_mode",
                        "status": "complete",
                        "payment_status": "paid",
                        "livemode": False,
                        "amount_total": 9900,
                        "currency": "usd",
                        "metadata": {"venture_id": "ven_s_test"},
                    },
                    {
                        "id": "cs_live_1",
                        "status": "complete",
                        "payment_status": "paid",
                        "livemode": True,
                        "amount_total": 1900,
                        "currency": "usd",
                        "metadata": {"venture_id": "ven_s_test"},
                    },
                ],
                "has_more": False,
            },
        )

    pub = StripePublisher(secret_key="sk_live_1", dry_run=False, transport=httpx.MockTransport(handler))
    results, report = pub.sync_revenue_with_report([v])
    assert len(results) == 1
    assert results[0][3] == "stripe_cs_cs_live_1"
    assert report.simulated_orders_skipped == 1
    assert report.total_amount_by_currency == {"usd": 1900}


def test_lemonsqueezy_sync_revenue_paginates_links_and_meta() -> None:
    v = _venture("ven_ls", "ls_prod_1")

    def handler(request: httpx.Request) -> httpx.Response:
        page = request.url.params.get("page[number]", "1")
        if page == "1":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "id": f"ls_{i}",
                            "attributes": {"total": 1000, "currency": "USD", "first_order_item": {"product_id": "ls_prod_1"}},
                        }
                        for i in range(50)
                    ],
                    "links": {"next": "https://api.lemonsqueezy.com/v1/orders?page[number]=2"},
                },
            )
        if page == "2":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "id": f"ls_{i}",
                            "attributes": {"total": 1000, "currency": "USD", "first_order_item": {"product_id": "ls_prod_1"}},
                        }
                        for i in range(50, 100)
                    ],
                    "meta": {"page": {"currentPage": 2, "lastPage": 3}},
                },
            )
        return httpx.Response(
            200,
            json={
                "data": [
                    {
                        "id": "ls_100",
                        "attributes": {"total": 1200, "currency": "EUR", "first_order_item": {"product_id": "ls_prod_1"}},
                    },
                    {
                        "id": "ls_test",
                        "attributes": {
                            "total": 9999,
                            "test_mode": True,
                            "first_order_item": {"product_id": "ls_prod_1"},
                        },
                    },
                ],
                "meta": {"page": {"currentPage": 3, "lastPage": 3}},
            },
        )

    pub = LemonSqueezyPublisher(
        api_key="ls_tok", store_id="1", dry_run=False, transport=httpx.MockTransport(handler)
    )
    results, report = pub.sync_revenue_with_report([v])

    assert len(results) == 101
    assert report.pages_fetched == 3
    assert report.simulated_orders_skipped == 1
    assert report.total_amount_by_currency == {"usd": 100000, "eur": 1200}


def test_dry_run_publishers_sync_revenue_make_zero_network_calls() -> None:
    def fail(req: httpx.Request) -> httpx.Response:
        raise AssertionError(f"Dry-run made network call: {req.url}")

    transport = httpx.MockTransport(fail)
    v = _venture()
    assert PolarPublisher(access_token="t", dry_run=True, transport=transport).sync_revenue([v]) == []
    assert StripePublisher(secret_key="t", dry_run=True, transport=transport).sync_revenue([v]) == []
    assert LemonSqueezyPublisher(api_key="t", store_id="1", dry_run=True, transport=transport).sync_revenue([v]) == []


def test_boardroom_sync_all_revenue_polls_shared_publisher_once(tmp_path: Path) -> None:
    from avc.boardroom import BoardroomOrchestrator
    from avc.config import Settings
    from avc.llm import MockLLMClient
    from avc.state import StateStore
    from avc.telegram_bot import TelegramController
    from avc.treasury import TreasuryManager

    settings = Settings(
        AVC_DRY_RUN=False,
        POLAR_ACCESS_TOKEN="polar_live_tok",
        AVC_ROOT_DIR=tmp_path,
        AVC_STATE_DIR=tmp_path / "state",
        AVC_DOCS_DIR=tmp_path / "docs",
    )
    store = StateStore(settings.resolved_state_dir, settings.resolved_docs_dir)
    store.save_ventures(
        [
            VentureRecord(
                venture_id="ven_shared_1",
                title="Shared Kit",
                venture_type=VentureType.DIGITAL_PRODUCT,
                external_id="prod_shared_1",
            )
        ]
    )
    treasury = TreasuryManager(store, settings.allowed_vendors)
    tg = TelegramController(bot_token="", chat_id="", state_store=store, treasury=treasury)
    orch = BoardroomOrchestrator(
        settings=settings,
        state_store=store,
        llm=MockLLMClient(),
        treasury=treasury,
        telegram=tg,
    )

    order_calls = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/orders/":
            order_calls["count"] += 1
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "id": "ord_shared_1",
                            "status": "paid",
                            "product_id": "prod_shared_1",
                            "net_amount": 1900,
                            "currency": "usd",
                        }
                    ]
                },
            )
        return httpx.Response(404)

    orch.registry.get(VentureType.DIGITAL_PRODUCT).publisher.transport = httpx.MockTransport(handler)
    synced = orch._sync_all_revenue()

    assert synced == 1900
    assert order_calls["count"] == 1
    assert treasury.balance_cents() == 1900
    assert store.load_ventures()[0].revenue_cents == 1900
