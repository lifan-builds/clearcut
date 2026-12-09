"""Exercise shared HTTP ingestion and parser helpers without live network calls."""

import asyncio

import httpx
import pytest
from deal_common.config import RetailerConfig
from deal_common.http import (
    SHOPIFY_USER_AGENT,
    ShopifyPacer,
    fetch_listing,
    fetch_products,
)
from deal_common.parsers.common import clean_product_name, parse_price
from deal_common.parsers.shopify import ShopifyParser


@pytest.mark.parametrize(("raw", "expected"), [
    ("$269.99", 269.99),
    ("$1,250.00", 1250.00),
    ("C$485.99", 485.99),
    ("579.99", 579.99),
    ("Was: $299.99", 299.99),
    ("  $89.50  ", 89.50),
    ("", None),
    ("Call for price", None),
])
def test_parse_price(raw, expected):
    assert parse_price(raw) == expected


def test_clean_product_name_recovers_placeholder_labels():
    assert clean_product_name("  Atomic   Bent 100 ") == "Atomic Bent 100"
    assert clean_product_name("Product Image", "https://shop.test/products/atomic-bent-100.html") == "Atomic Bent 100"
    assert clean_product_name("Image", "") == ""


def test_shopify_pagination_retains_available_products_and_metadata():
    requests = []

    def handle(request):
        requests.append(str(request.url))
        page = request.url.params["page"]
        if page == "1":
            return httpx.Response(200, json={"products": [{
                "title": "Carbon Gravel Frameset", "handle": "carbon-gravel-frame",
                "product_type": "Framesets", "images": [{"src": "https://example.com/frame.jpg"}],
                "variants": [
                    {"price": "999", "compare_at_price": "2999", "available": False, "option1": "S"},
                    {"price": "1200", "compare_at_price": "3000", "available": True, "option1": "M"},
                ],
            }]})
        return httpx.Response(200, json={"products": []})

    async def run():
        store = RetailerConfig("Example", "example.com", ["https://example.com/collections/sale"],
                               shopify_products_limit=1)
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            return await fetch_products(store, ShopifyParser(), client, semaphore=asyncio.Semaphore(2), delay=0)

    products = asyncio.run(run())
    assert len(requests) == 2
    assert "/collections/sale/products.json?limit=1&page=1" in requests[0]
    assert products[0].current_price == 1200
    assert products[0].discount_pct == 60
    assert products[0].sizes == ["M"]
    assert products[0].image_url == "https://example.com/frame.jpg"
    assert products[0].product_type == "Framesets"


def test_page_cap_and_failed_collection_do_not_discard_other_results():
    requests = []

    def handle(request):
        requests.append(request.url.path)
        if "broken" in request.url.path:
            return httpx.Response(503, headers={"Retry-After": "0"})
        return httpx.Response(200, json={"products": [{
            "title": "Example", "handle": "example",
            "variants": [{"price": "500", "compare_at_price": "1000", "available": True}],
        }]})

    async def run():
        store = RetailerConfig("Example", "example.com", [
            "https://example.com/collections/broken", "https://example.com/collections/sale",
        ], shopify_products_limit=1)
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            return await fetch_products(store, ShopifyParser(), client,
                                        semaphore=asyncio.Semaphore(1), delay=0, max_pages=1)

    assert len(asyncio.run(run())) == 1
    assert len(requests) == 5


@pytest.mark.parametrize(("verify_currency", "first_status"), [
    (False, "http_error"), (True, "currency_check_failed"),
])
def test_persistent_429_aborts_remaining_collections_on_same_store(verify_currency, first_status):
    requests = []
    semaphore = asyncio.Semaphore(1)

    def handle(request):
        assert semaphore.locked()
        requests.append(request.url.path)
        return httpx.Response(429, headers={"Retry-After": "0"})

    async def run():
        outcome = {"errors": 0, "pages": 0}
        store = RetailerConfig(
            "Throttled",
            "example.com",
            [
                "https://example.com/collections/skis",
                "https://example.com/collections/snowboards",
                "https://example.com/collections/boots",
            ],
            shopify_products_limit=1,
            verify_shopify_currency=verify_currency,
        )
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            products = await fetch_products(
                store, ShopifyParser(), client, semaphore=semaphore, delay=0, outcome=outcome
            )
        return products, outcome

    products, outcome = asyncio.run(run())

    assert products == []
    assert len(requests) == 4
    assert [c["status"] for c in outcome["collections"]] == [first_status, "rate_limited", "rate_limited"]
    assert outcome["errors"] == 3


def test_shopify_session_warmup_and_honest_headers_when_delay_positive(monkeypatch):
    import deal_common.http as http_mod

    async def no_sleep(_):
        pass

    monkeypatch.setattr(http_mod.asyncio, "sleep", no_sleep)
    seen = []

    def handle(request):
        seen.append((request.url.path, dict(request.headers)))
        if request.url.path.endswith("/products.json"):
            return httpx.Response(200, json={"products": []})
        return httpx.Response(200, text="<html>storefront</html>", headers={"Set-Cookie": "_shopify_essential=ok; Path=/"})

    async def run():
        store = RetailerConfig(
            "Shop",
            "example.com",
            ["https://example.com/collections/skis", "https://example.com/collections/boots"],
        )
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            await fetch_products(store, ShopifyParser(), client, semaphore=asyncio.Semaphore(1), delay=1.0)

    asyncio.run(run())
    assert [path for path, _ in seen] == [
        "/collections/skis",
        "/collections/skis/products.json",
        "/collections/boots/products.json",
    ]
    assert seen[0][1]["user-agent"] == SHOPIFY_USER_AGENT
    assert seen[1][1]["user-agent"] == SHOPIFY_USER_AGENT
    assert "application/json" in seen[1][1]["accept"]
    assert seen[1][1]["referer"] == "https://example.com/collections/skis"
    assert "sec-fetch-mode" not in seen[1][1]
    assert "x-requested-with" not in seen[1][1]


def test_shopify_warmup_429_does_not_retry_or_abort_json_collections(monkeypatch):
    import deal_common.http as http_mod

    async def no_sleep(_):
        pass

    monkeypatch.setattr(http_mod.asyncio, "sleep", no_sleep)
    seen = []

    def handle(request):
        seen.append(request.url.path)
        if not request.url.path.endswith("/products.json"):
            return httpx.Response(429, headers={"Retry-After": "60"})
        return httpx.Response(200, json={"products": [{
            "title": "Ultralight Tent", "handle": "ultralight-tent",
            "variants": [{"id": 1, "price": "200", "compare_at_price": "400", "available": True}],
        }]})

    async def run():
        outcome = {"errors": 0, "pages": 0}
        store = RetailerConfig(
            "Camp Shop",
            "example.com",
            ["https://example.com/collections/tents", "https://example.com/collections/packs"],
        )
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            products = await fetch_products(
                store, ShopifyParser(), client, semaphore=asyncio.Semaphore(1), delay=1.0, outcome=outcome
            )
        return products, outcome

    products, outcome = asyncio.run(run())
    assert len(products) == 2
    assert outcome["errors"] == 0
    assert [c["status"] for c in outcome["collections"]] == ["complete", "complete"]
    assert seen == [
        "/collections/tents",
        "/collections/tents/products.json",
        "/collections/packs/products.json",
    ]


def test_verify_shopify_currency_caches_per_market():
    seen = []

    def handle(request):
        seen.append(str(request.url))
        if request.url.path.endswith("/products.json"):
            return httpx.Response(200, json={"products": []})
        return httpx.Response(200, text='Shopify.currency = {"active":"USD"};')

    async def run():
        outcome = {"errors": 0, "pages": 0}
        store = RetailerConfig(
            "Shop",
            "example.com",
            [
                "https://example.com/collections/skis?currency=USD",
                "https://example.com/collections/boots?currency=USD",
                "https://example.com/en-us/collections/poles?currency=USD",
            ],
            verify_shopify_currency=True,
        )
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            await fetch_products(store, ShopifyParser(), client, semaphore=asyncio.Semaphore(1), delay=0, outcome=outcome)
        return outcome

    outcome = asyncio.run(run())
    assert outcome["errors"] == 0
    assert [c["observed_currency"] for c in outcome["collections"]] == ["USD", "USD", "USD"]
    # Two HTML checks (default prefix + /en-us prefix), three JSON fetches.
    assert seen == [
        "https://example.com/collections/skis?currency=USD",
        "https://example.com/collections/skis/products.json?limit=250&page=1&currency=USD",
        "https://example.com/collections/boots/products.json?limit=250&page=1&currency=USD",
        "https://example.com/en-us/collections/poles?currency=USD",
        "https://example.com/en-us/collections/poles/products.json?limit=250&page=1&currency=USD",
    ]


def test_retry_after_60_caps_total_retry_wait_budget(monkeypatch):
    import deal_common.http as http_mod

    sleeps = []

    async def record_sleep(seconds):
        sleeps.append(seconds)

    monkeypatch.setattr(http_mod.asyncio, "sleep", record_sleep)
    attempts = 0

    def handle(_request):
        nonlocal attempts
        attempts += 1
        return httpx.Response(429, headers={"Retry-After": "60"})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            with pytest.raises(httpx.HTTPStatusError):
                await fetch_listing(client, "https://example.com/products.json", 0)

    asyncio.run(run())
    assert attempts == 2
    retry_sleeps = [s for s in sleeps if s > 0]
    assert len(retry_sleeps) == 1
    assert 60 <= retry_sleeps[0] <= 65


def test_shopify_pacer_enforces_domain_gap_without_blocking_other_domains():
    import time

    async def run():
        pacer = ShopifyPacer(global_gap=0.01, domain_json_gap=0.08)
        events = []
        t0 = time.monotonic()

        async def fetch_two(domain):
            await pacer.wait_turn(domain, is_json_feed=True)
            events.append((domain, 1, time.monotonic() - t0))
            await pacer.wait_turn(domain, is_json_feed=True)
            events.append((domain, 2, time.monotonic() - t0))

        await asyncio.gather(fetch_two("a.example"), fetch_two("b.example"))
        return events

    events = asyncio.run(run())
    # Both domains complete page 1 before either waits out its domain cooldown.
    assert {e[:2] for e in events[:2]} == {("a.example", 1), ("b.example", 1)}
    a_times = [t for d, _, t in events if d == "a.example"]
    b_times = [t for d, _, t in events if d == "b.example"]
    assert a_times[1] - a_times[0] >= 0.075
    assert b_times[1] - b_times[0] >= 0.075


def test_shopify_pacer_adapts_on_429_and_survives_three_60s_windows(monkeypatch):
    import deal_common.http as http_mod

    now = [1000.0]

    async def fake_sleep(seconds):
        now[0] += max(0.0, seconds)

    monkeypatch.setattr(http_mod.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(http_mod.time, "monotonic", lambda: now[0])

    json_attempts = 0

    def handle(request):
        nonlocal json_attempts
        if not request.url.path.endswith("/products.json"):
            return httpx.Response(200, text="<html>ok</html>")
        json_attempts += 1
        if json_attempts <= 3:
            return httpx.Response(429, headers={"Retry-After": "60"})
        return httpx.Response(200, json={"products": [{
            "title": "Cordless Saw", "handle": "cordless-saw",
            "variants": [{"id": 1, "price": "150", "compare_at_price": "300", "available": True}],
        }]})

    async def run():
        pacer = ShopifyPacer(global_gap=1.5, domain_json_gap=35.0)
        # Simulate another domain already finishing page 1 at t=1000 before the 429 hits.
        await pacer.wait_turn("other.example", is_json_feed=True)
        outcome = {"errors": 0, "pages": 0}
        store = RetailerConfig(
            "Tool Shop",
            "tools.example",
            ["https://tools.example/collections/saws"],
        )
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            products = await fetch_products(
                store, ShopifyParser(), client, semaphore=asyncio.Semaphore(1),
                delay=1.5, outcome=outcome, pacer=pacer,
            )
        return products, outcome, pacer

    products, outcome, pacer = asyncio.run(run())
    assert len(products) == 1
    assert outcome["errors"] == 0
    assert json_attempts == 4
    assert pacer.domain_json_gap >= 65.0
    assert pacer.global_json_gap == 8.0
    assert not pacer._consecutive_ip_429_domains
    # Other domain's next ready time retroactively extended by the escalated domain gap.
    assert pacer._domain_ready_at("other.example") >= 1065.0


@pytest.mark.parametrize(("global_gap", "expected"), [(0.01, 0.01), (1.0, 4.0), (2.0, 4.0), (5.0, 5.0)])
def test_shopify_pacer_default_global_json_gap(global_gap, expected):
    assert ShopifyPacer(global_gap=global_gap).global_json_gap == expected
    assert ShopifyPacer(global_gap=global_gap, global_json_gap=6.0).global_json_gap == 6.0


@pytest.mark.parametrize("is_json_feed", [False, True])
def test_shopify_ip_cooldown_deduplicates_inflight_429s(monkeypatch, is_json_feed):
    import deal_common.http as http_mod

    now = [2000.0]

    async def fake_sleep(seconds):
        now[0] += seconds

    monkeypatch.setattr(http_mod.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(http_mod.time, "monotonic", lambda: now[0])
    pacer = ShopifyPacer()
    pacer.note_rate_limit("a.example", 60.0, is_json_feed=True)
    pacer.note_rate_limit("a.example", 60.0, is_json_feed=True)
    assert pacer._global_json_next == 2008.0
    pacer.note_rate_limit("b.example", 60.0, is_json_feed=True)
    now[0] += 64
    pacer.note_rate_limit("c.example", 60.0, is_json_feed=True)
    assert pacer._global_json_next == 2065.0
    assert pacer._ip_cooldown_waves == 1
    asyncio.run(pacer.wait_turn("healthy.example", is_json_feed=is_json_feed))
    assert now[0] == 2065.0


def test_shopify_ip_cooldown_waves_reset_after_success(monkeypatch):
    import deal_common.http as http_mod

    now = 2000.0
    monkeypatch.setattr(http_mod.time, "monotonic", lambda: now)
    pacer = ShopifyPacer()
    pacer.note_rate_limit("a.example", 60.0, is_json_feed=True)
    for wave in range(1, 4):
        pacer.note_rate_limit("b.example", 60.0, is_json_feed=True)
        assert pacer._ip_cooldown_waves == wave
        assert pacer._global_json_next == now + 65.0
        now += 65.0

    pacer.note_success("healthy.example", is_json_feed=False)
    pacer.note_rate_limit("c.example", 60.0, is_json_feed=True)
    assert pacer._global_json_next == now + 8.0
    pacer.note_success("healthy.example", is_json_feed=True)
    pacer.note_rate_limit("c.example", 60.0, is_json_feed=True)
    assert pacer._global_json_next == now + 8.0
    pacer.note_rate_limit("d.example", 60.0, is_json_feed=True)
    assert pacer._global_json_next == now + 65.0
    assert pacer._ip_cooldown_waves == 1


@pytest.mark.parametrize(("retry_after", "attempts", "budget", "expected"), [
    ("90", 4, 200, 65.0),
    ("5", 4, 4, 5.0),
    ("5", 1, 200, 5.0),
])
def test_terminal_429_notifies_pacer(retry_after, attempts, budget, expected):
    waits = []

    def handle(_request):
        return httpx.Response(429, headers={"Retry-After": retry_after})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            with pytest.raises(httpx.HTTPStatusError):
                await fetch_listing(client, "https://example.com/products.json", 0, max_attempts=attempts,
                                    max_retry_wait=budget, on_rate_limit=waits.append)

    asyncio.run(run())
    assert waits == [expected]


def test_shopify_pacer_trips_ip_circuit_breaker_and_skips_queued_stores(monkeypatch):
    import deal_common.http as http_mod

    now = [3000.0]

    async def fake_sleep(seconds):
        now[0] += max(0.0, seconds)

    monkeypatch.setattr(http_mod.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(http_mod.time, "monotonic", lambda: now[0])

    requested_hosts = []

    def handle(request):
        requested_hosts.append(request.url.host)
        if not request.url.path.endswith("/products.json"):
            return httpx.Response(200, text="<html>ok</html>")
        return httpx.Response(429, headers={"Retry-After": "60"})

    async def run():
        pacer = ShopifyPacer(global_gap=1.5, domain_json_gap=35.0, max_rate_limited_domains=2)
        stores = [
            RetailerConfig(f"Shop {i}", f"shop{i}.example", [f"https://shop{i}.example/collections/sale"])
            for i in range(1, 5)
        ]
        outcomes = {}
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            for store in stores:
                outcome = {"errors": 0, "pages": 0}
                await fetch_products(
                    store, ShopifyParser(), client, semaphore=asyncio.Semaphore(1),
                    delay=1.5, outcome=outcome, pacer=pacer,
                )
                outcomes[store.domain] = outcome
        return outcomes, pacer

    outcomes, pacer = asyncio.run(run())
    assert pacer.is_ip_throttled is True
    assert outcomes["shop1.example"]["collections"][0]["http_status"] == 429
    assert outcomes["shop2.example"]["collections"][0]["http_status"] == 429
    # Once 2 distinct Shopify domains exhaust retries with 429, queued stores short-circuit with zero HTTP requests.
    assert outcomes["shop3.example"]["collections"][0]["status"] == "rate_limited"
    assert outcomes["shop3.example"]["collections"][0]["http_status"] == 429
    assert outcomes["shop4.example"]["collections"][0]["status"] == "rate_limited"
    assert "shop3.example" not in requested_hosts
    assert "shop4.example" not in requested_hosts


def test_shopify_pacer_circuit_breaker_does_not_trip_below_threshold(monkeypatch):
    import deal_common.http as http_mod

    now = [4000.0]

    async def fake_sleep(seconds):
        now[0] += max(0.0, seconds)

    monkeypatch.setattr(http_mod.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(http_mod.time, "monotonic", lambda: now[0])

    def handle(request):
        if request.url.host == "throttled.example" and request.url.path.endswith("/products.json"):
            return httpx.Response(429, headers={"Retry-After": "60"})
        if request.url.path.endswith("/products.json"):
            return httpx.Response(200, json={"products": []})
        return httpx.Response(200, text="<html>ok</html>")

    async def run():
        pacer = ShopifyPacer(global_gap=1.5, domain_json_gap=35.0, max_rate_limited_domains=3)
        stores = [
            RetailerConfig("Throttled", "throttled.example", ["https://throttled.example/collections/sale"]),
            RetailerConfig("Healthy", "healthy.example", ["https://healthy.example/collections/sale"]),
        ]
        outcomes = {}
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            for store in stores:
                outcome = {"errors": 0, "pages": 0}
                await fetch_products(
                    store, ShopifyParser(), client, semaphore=asyncio.Semaphore(1),
                    delay=1.5, outcome=outcome, pacer=pacer,
                )
                outcomes[store.domain] = outcome
        return outcomes, pacer

    outcomes, pacer = asyncio.run(run())
    assert pacer.is_ip_throttled is False
    assert outcomes["throttled.example"]["errors"] == 1
    assert outcomes["healthy.example"]["errors"] == 0
    assert outcomes["healthy.example"]["collections"][0]["status"] == "complete"
