"""Tests for FreshPowder #324: My Size multi-size profile, New Lowest Price badge, strict CSP, and static feeds."""

from __future__ import annotations

import asyncio
import json
import xml.etree.ElementTree as ET
from datetime import UTC, datetime, timedelta
from functools import partial

from aggregator import auth_db
from aggregator import db as db_module
from aggregator.feeds import build_freshpowder_feeds
from aggregator.models import AggregatedDeal
from aggregator.web import app as app_module
from aggregator.web import routes as routes_module
from bs4 import BeautifulSoup
from deal_common.offers import VariantOffer
from fastapi.testclient import TestClient


def _snow_deal(
    name: str,
    url: str,
    offers: list[VariantOffer],
    scraped_at: datetime,
    *,
    store: str = "Evo",
    category: str = "skis",
) -> AggregatedDeal:
    best = offers[0]
    return AggregatedDeal(
        id=None,
        store=store,
        name=name,
        url=url,
        current_price=best.current_price,
        original_price=best.original_price,
        discount_pct=best.discount_pct,
        category=category,
        sizes=", ".join(o.size for o in offers if o.size),
        length_min=None,
        length_max=None,
        scraped_at=scraped_at,
        image_url="https://img.example/ski.jpg",
        brand=name.split()[0],
        currency="USD",
        offers=offers,
    )


def test_freshpowder_multi_size_filter_new_lowest_badge_csp_and_static_feeds(tmp_path, monkeypatch):
    deals_db = tmp_path / "deals.db"
    auth_path = tmp_path / "auth.db"
    monkeypatch.setenv("PUBLIC_MODE", "1")
    monkeypatch.setenv("DISABLE_APP_LIFESPAN", "1")
    monkeypatch.setenv("AUTH_DB_PATH", str(auth_path))
    monkeypatch.setattr(auth_db, "_conn", None)
    monkeypatch.setattr(db_module, "DB_PATH", deals_db)
    for name in ("query_deals", "get_brands", "get_available_sizes", "get_category_counts", "count_with_length", "store_status"):
        monkeypatch.setattr(routes_module, name, partial(getattr(db_module, name), db_path=deals_db))

    asyncio.run(db_module.init_db(deals_db))
    now = datetime.now(UTC).replace(tzinfo=None)

    # 10-day history on Atomic Bent 100: 178cm drops to a true 10-day new low ($600 -> $520 -> $420).
    # 184cm holds steady ($520) -> must NOT show up as a drop in sizes/184 feed!
    # Tecnica Mach1 27.5 boots have a 1-day drop only ($500 -> $450, tracked 2 days -> "dropped", not "new_low").
    # Salomon QST 172 has unknown stock -> must NEVER satisfy exact-size filter.
    for age, p178, boot_price in ((10, 600.0, None), (2, 520.0, 500.0), (1, 520.0, 500.0), (0, 420.0, 450.0)):
        ts = now - timedelta(days=age)
        batch = [
            _snow_deal(
                "Atomic Bent 100 Skis 2026",
                "https://www.evo.com/skis/atomic-bent-100",
                [
                    VariantOffer("178", "https://www.evo.com/skis/atomic-bent-100?v=178", p178, 800.0, size="178", options="178cm", availability="in_stock"),
                    VariantOffer("184", "https://www.evo.com/skis/atomic-bent-100?v=184", 520.0, 800.0, size="184", options="184cm", availability="in_stock"),
                ],
                ts,
            ),
            _snow_deal(
                "Salomon QST 98 Skis 2026",
                "https://www.evo.com/skis/salomon-qst-98",
                [
                    VariantOffer("172", "https://www.evo.com/skis/salomon-qst-98?v=172", 399.0, 800.0, size="172", options="172cm", availability="unknown"),
                ],
                ts,
            ),
        ]
        if boot_price is not None:
            batch.append(
                _snow_deal(
                    "Tecnica Mach1 130 Ski Boots 2026",
                    "https://www.evo.com/ski-boots/tecnica-mach1-130",
                    [
                        VariantOffer("275", "https://www.evo.com/ski-boots/tecnica-mach1-130?v=275", boot_price, 800.0, size="27.5", options="27.5 Mondo", availability="in_stock"),
                    ],
                    ts,
                    category="ski boots",
                )
            )
        asyncio.run(db_module.upsert_deals(batch, deals_db))

    feeds_dir = tmp_path / "feeds" / "fresh-powder"
    manifest = build_freshpowder_feeds(deals_db, feeds_dir, public_url="https://freshpowder.clifan.com", now=now.replace(tzinfo=UTC))
    assert manifest["all_drops"]["count"] == 2
    assert manifest["new_lows"]["count"] == 1
    by_slug = {entry["slug"]: entry for entry in manifest["profiles"]}
    assert set(by_slug) == {"178", "184", "27-5"}
    assert by_slug["178"]["drop_count"] == 1 and by_slug["178"]["new_low_count"] == 1
    assert by_slug["184"]["drop_count"] == 0 and by_slug["184"]["active_deals"] == 1
    assert by_slug["27-5"]["drop_count"] == 1 and by_slug["27-5"]["new_low_count"] == 0

    # Verify static XML and JSON feed contents for 178cm.
    rss_root = ET.fromstring((feeds_dir / "sizes" / "178.xml").read_text(encoding="utf-8"))
    rss_items = rss_root.findall("./channel/item")
    assert len(rss_items) == 1
    assert "[New Lowest Price]" in rss_items[0].findtext("title")
    assert "Atomic Bent 100" in rss_items[0].findtext("title")

    json_178 = json.loads((feeds_dir / "sizes" / "178.json").read_text(encoding="utf-8"))
    assert json_178["version"] == "https://jsonfeed.org/version/1.1"
    assert json_178["items"][0]["_clearcut"]["is_new_lowest_price"] is True
    assert json_178["items"][0]["_clearcut"]["price_drop"] == 100.0
    assert json_178["items"][0]["_clearcut"]["prior_low"] == 520.0

    # Verify multi-size profile filter across full page + HTMX partial + strict CSP + zero inline handlers.
    with TestClient(app_module.create_app(enable_lifespan=False, feeds_dir=feeds_dir)) as client:
        for route in ("/", "/deals"):
            resp = client.get(route, params={"size": "178,27.5", "sort": "dropped"})
            assert resp.status_code == 200
            assert "default-src 'self'" in resp.headers["Content-Security-Policy"]
            assert "unsafe-inline" not in resp.headers["Content-Security-Policy"]
            soup = BeautifulSoup(resp.text, "html.parser")
            titles = [h.get_text(strip=True) for h in soup.select("article.deal-card h3")]
            assert titles == ["Atomic Bent 100 Skis 2026", "Tecnica Mach1 130 Ski Boots 2026"]
            assert len(soup.select(".lowest-price-badge")) == 1
            assert "New Lowest Price" in soup.select_one(".lowest-price-badge").get_text(" ", strip=True)
            for tag in soup.find_all(True):
                assert not any(attr.lower().startswith("on") for attr in tag.attrs), f"Inline handler on {tag.name}"
            if route == "/":
                assert soup.select_one("#my-size-trigger") is not None
                assert soup.select_one("#my-size-dialog") is not None

        # Unknown stock never satisfies exact-size filter.
        unknown_resp = client.get("/deals", params={"size": "172"})
        assert "No deals match" in unknown_resp.text

        # Static feeds directory & feed files served with CDN cache headers.
        assert client.get("/feeds").status_code == 200
        rss_resp = client.get("/feeds/sizes/178.xml")
        assert rss_resp.status_code == 200
        assert "application/rss+xml" in rss_resp.headers["content-type"]
        assert "s-maxage=86400" in rss_resp.headers["CDN-Cache-Control"]
        json_resp = client.get("/feeds/sizes/27-5.json")
        assert json_resp.status_code == 200
        assert "application/feed+json" in json_resp.headers["content-type"]
        assert client.get("/feeds/index.json").json()["catalog"] == "snow"
        assert client.get("/feeds/sizes/missing.xml").status_code == 404
