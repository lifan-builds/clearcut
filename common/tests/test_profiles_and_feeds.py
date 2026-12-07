"""Tests for #324: My Size / My Platform profiles, New Lowest Price badges, and static RSS/JSON feeds."""

from __future__ import annotations

import importlib.util
import json
import xml.etree.ElementTree as ET
from datetime import UTC, datetime, timedelta
from pathlib import Path

from bs4 import BeautifulSoup
from cycling_deals.catalog import CATALOG as CYCLING
from deal_common.catalog.feeds import build_catalog_feeds
from deal_common.catalog.query import query
from deal_common.catalog.storage import read_sources, save_source
from deal_common.catalog.web import create_app
from deal_common.feeds import feed_slug, resolve_static_feed_file
from deal_common.offers import parse_size_list, parse_token_list, price_signal
from fastapi.testclient import TestClient
from tool_deals.catalog import CATALOG as TOOLS

ROOT = Path(__file__).resolve().parents[2]


def _bike(name: str, offers: list[dict], *, brand: str = "Cervelo", category: str = "Road bikes") -> dict:
    slug = name.lower().replace(" ", "-")
    return {
        "name": name,
        "url": f"https://bikesonline.com/products/{slug}",
        "brand": brand,
        "category": category,
        "format": "",
        "platform": "",
        "offers": offers,
    }


def _offer(
    key: str,
    price: float,
    reference: float = 2000.0,
    size: str | None = "54cm",
    availability: str = "in_stock",
) -> dict:
    return {
        "variant_key": key,
        "url": f"https://bikesonline.com/products/bike?variant={key}",
        "current_price": price,
        "original_price": reference,
        "size": size,
        "options": size or "Standard",
        "availability": availability,
        "image_url": None,
        "reference_basis": "retailer_compare_at",
    }


def _tool(name: str, platform: str, fmt: str, price: float, reference: float = 400.0) -> dict:
    slug = name.lower().replace(" ", "-")
    return {
        "name": name,
        "url": f"https://www.toolnut.com/products/{slug}",
        "brand": platform.split()[0] if platform else "ToolCo",
        "category": "Power tools",
        "format": fmt,
        "platform": platform,
        "offers": [{
            "variant_key": "1",
            "url": f"https://www.toolnut.com/products/{slug}?variant=1",
            "current_price": price,
            "original_price": reference,
            "size": None,
            "options": fmt,
            "availability": "in_stock",
            "image_url": None,
            "reference_basis": "retailer_compare_at",
        }],
    }


def test_parse_lists_feed_slug_and_price_signal_edge_cases():
    assert parse_size_list("178cm, 178, 27.5 Mondo | 27.5, L, Large") == ("178cm", "27.5 Mondo", "L")
    assert parse_size_list("  , |  ") == ()
    assert parse_token_list("Milwaukee M18, milwaukee m18 | DeWalt 20V MAX") == ("Milwaukee M18", "DeWalt 20V MAX")

    assert feed_slug("54cm") == "54"
    assert feed_slug("27.5 Mondo") == "27-5"
    assert feed_slug("Large") == "l"
    assert feed_slug("Milwaukee M18", is_size=False) == "milwaukee-m18"
    assert feed_slug("../../etc/passwd") == "etc-passwd"
    assert feed_slug("!!!") == ""

    now = datetime(2026, 12, 6, 12, tzinfo=UTC)
    assert price_signal(19.99, 20.00, (now - timedelta(hours=12)).isoformat(), None, None, now.isoformat()) == "dropped"
    assert price_signal(19.99, 20.00, None, 20.00, (now - timedelta(days=10)).isoformat(), now.isoformat()) is None
    assert price_signal(
        19.99,
        20.00,
        (now - timedelta(hours=12)).isoformat(),
        20.00,
        (now - timedelta(days=8)).isoformat(),
        now.isoformat(),
    ) == "new_low"


def test_big_ring_multi_size_profile_new_lowest_badge_and_static_feeds(tmp_path):
    now = datetime.now(UTC)
    db = tmp_path / "cycling.db"
    # Build 10-day variant price history:
    # - Caledonia 54cm drops to a true 10-day new low ($1000 -> $900 -> $750)
    # - Caledonia 58cm has unknown stock (must never match size filter)
    # - Stumpjumper L has a recent 2-day drop only ($1200 -> $1100 -> $1000, not >=7d so "dropped")
    # - Diverge S holds steady at $900 (quiet-day size feed still generated with 0 drops)
    snapshots = [
        (timedelta(days=10), [
            _bike("Cervelo Caledonia", [_offer("54", 1000, 2200, "54cm"), _offer("58", 950, 2200, "58cm", "unknown")]),
            _bike("Specialized Diverge", [_offer("s", 900, 2000, "S")]),
        ]),
        (timedelta(days=2), [
            _bike("Cervelo Caledonia", [_offer("54", 900, 2200, "54cm"), _offer("58", 900, 2200, "58cm", "unknown")]),
            _bike("Specialized Stumpjumper", [_offer("l", 1100, 2200, "L")]),
            _bike("Specialized Diverge", [_offer("s", 900, 2000, "S")]),
        ]),
        (timedelta(days=1), [
            _bike("Cervelo Caledonia", [_offer("54", 900, 2200, "54cm"), _offer("58", 850, 2200, "58cm", "unknown")]),
            _bike("Specialized Stumpjumper", [_offer("l", 1100, 2200, "L")]),
            _bike("Specialized Diverge", [_offer("s", 900, 2000, "S")]),
        ]),
        (timedelta(0), [
            _bike("Cervelo Caledonia", [_offer("54", 750, 2200, "54cm"), _offer("58", 700, 2200, "58cm", "unknown")]),
            _bike("Specialized Stumpjumper", [_offer("l", 1000, 2200, "L")]),
            _bike("Specialized Diverge", [_offer("s", 900, 2000, "S")]),
        ]),
    ]
    for age, products in snapshots:
        save_source(db, "cycling", "BikesOnline", (now - age).isoformat(), products, "complete", {})

    sources = read_sources(db, "cycling")
    multi = query(sources, {"size": "54cm,L", "min_reference": 1000, "max_price": 0, "min_discount": 0, "page": 1}, now=now)
    assert {c["name"] for c in multi["cards"]} == {"Cervelo Caledonia", "Specialized Stumpjumper"}
    assert multi["new_low"] == 1
    assert multi["dropped"] == 2
    by_name = {c["name"]: c for c in multi["cards"]}
    assert by_name["Cervelo Caledonia"]["offer"]["size"] == "54cm"
    assert by_name["Cervelo Caledonia"]["price_signal"] == "new_low"
    assert by_name["Cervelo Caledonia"]["prior_low"] == 900
    assert by_name["Specialized Stumpjumper"]["price_signal"] == "dropped"

    # Unknown stock never matches exact-size profile.
    unknown_only = query(sources, {"size": "58cm", "min_reference": 1000, "max_price": 0, "min_discount": 0, "page": 1}, now=now)
    assert unknown_only["total"] == 0

    feeds_dir = tmp_path / "feeds" / "cycling"
    manifest = build_catalog_feeds(CYCLING, sources, feeds_dir, public_url="https://bigring.clifan.com", now=now)
    assert manifest["all_drops"]["count"] == 2
    assert manifest["new_lows"]["count"] == 1
    slugs = {entry["slug"]: entry for entry in manifest["profiles"]}
    assert set(slugs) == {"54", "l", "s"}
    assert slugs["54"]["drop_count"] == 1 and slugs["54"]["new_low_count"] == 1
    assert slugs["l"]["drop_count"] == 1 and slugs["l"]["new_low_count"] == 0
    assert slugs["s"]["drop_count"] == 0 and slugs["s"]["active_deals"] == 1

    # Verify static RSS 2.0 and JSON Feed 1.1 schemas directly on disk.
    rss_root = ET.fromstring((feeds_dir / "sizes" / "54.xml").read_text(encoding="utf-8"))
    assert rss_root.tag == "rss"
    items = rss_root.findall("./channel/item")
    assert len(items) == 1
    assert "[New Lowest Price]" in items[0].findtext("title")
    assert "Cervelo Caledonia" in items[0].findtext("title")

    json_feed = json.loads((feeds_dir / "sizes" / "54.json").read_text(encoding="utf-8"))
    assert json_feed["version"] == "https://jsonfeed.org/version/1.1"
    assert len(json_feed["items"]) == 1
    assert json_feed["items"][0]["_clearcut"]["is_new_lowest_price"] is True
    assert json_feed["items"][0]["_clearcut"]["price_drop"] == 150.0
    assert json_feed["items"][0]["_clearcut"]["prior_low"] == 900.0

    # Quiet-day size feed is valid empty RSS/JSON (no 404).
    quiet_json = json.loads((feeds_dir / "sizes" / "s.json").read_text(encoding="utf-8"))
    assert quiet_json["items"] == []
    assert quiet_json["_clearcut"]["active_deals"] == 1

    # Verify rendered web storefront + strict CSP + static feed routes.
    client = TestClient(create_app(CYCLING, db, public_url="https://bigring.clifan.com", feeds_dir=feeds_dir))
    home = client.get("/", params={"size": "54cm,L"})
    assert home.status_code == 200
    assert "default-src 'self'" in home.headers["Content-Security-Policy"]
    soup = BeautifulSoup(home.text, "html.parser")
    assert soup.select_one("#my-size-trigger") is not None
    assert soup.select_one("#my-size-dialog") is not None
    assert len(soup.select(".lowest-price-badge")) == 1
    assert "New Lowest Price" in soup.select_one(".lowest-price-badge").get_text(" ", strip=True)
    # Zero inline event handlers in rendered HTML.
    for tag in soup.find_all(True):
        assert not any(attr.lower().startswith("on") for attr in tag.attrs), f"Inline handler on {tag.name}"

    feeds_html = client.get("/feeds")
    assert feeds_html.status_code == 200
    assert "/feeds/drops.xml" in feeds_html.text and "/feeds/sizes/54.json" in feeds_html.text

    rss_resp = client.get("/feeds/sizes/54.xml")
    assert rss_resp.status_code == 200
    assert "application/rss+xml" in rss_resp.headers["content-type"]
    assert "s-maxage=86400" in rss_resp.headers["CDN-Cache-Control"]

    json_resp = client.get("/feeds/sizes/54.json")
    assert json_resp.status_code == 200
    assert "application/feed+json" in json_resp.headers["content-type"]
    assert "s-maxage=86400" in json_resp.headers["CDN-Cache-Control"]

    index_resp = client.get("/feeds/index.json")
    assert index_resp.status_code == 200
    assert index_resp.json()["catalog"] == "cycling"
    assert "s-maxage=86400" in index_resp.headers["CDN-Cache-Control"]

    assert client.get("/feeds/sizes/missing.xml").status_code == 404
    assert resolve_static_feed_file(feeds_dir, "../cycling.db") is None
    assert resolve_static_feed_file(feeds_dir, "sizes/../../secret.xml") is None


def test_bench_drop_multi_platform_profile_and_static_platform_feeds(tmp_path):
    now = datetime.now(UTC)
    db = tmp_path / "tools.db"
    for age, m18_price, d20_price in ((timedelta(days=9), 260, 240), (timedelta(days=1), 240, 220), (timedelta(0), 199, 189)):
        save_source(db, "tools", "Tool Nut", (now - age).isoformat(), [
            _tool("Milwaukee M18 Track Saw", "Milwaukee M18", "Bare tool", m18_price, 420),
            _tool("DeWalt 20V MAX Router", "DeWalt 20V MAX", "Kit", d20_price, 390),
            _tool("Makita LXT Jig Saw", "Makita LXT", "Bare tool", 160, 320),
        ], "complete", {})

    sources = read_sources(db, "tools")
    multi = query(
        sources,
        {"platform": "Milwaukee M18,DeWalt 20V MAX", "min_reference": 200, "max_price": 0, "min_discount": 0, "page": 1},
        now=now,
    )
    assert {c["name"] for c in multi["cards"]} == {"Milwaukee M18 Track Saw", "DeWalt 20V MAX Router"}
    assert multi["new_low"] == 2

    feeds_dir = tmp_path / "feeds" / "tools"
    manifest = build_catalog_feeds(TOOLS, sources, feeds_dir, public_url="https://benchdrop.clifan.com", now=now)
    assert manifest["bucket"] == "platforms"
    assert manifest["profile_param"] == "platform"
    slugs = {entry["slug"]: entry for entry in manifest["profiles"]}
    assert {"milwaukee-m18", "dewalt-20v-max", "makita-lxt"} <= set(slugs)
    assert slugs["milwaukee-m18"]["new_low_count"] == 1
    assert slugs["makita-lxt"]["drop_count"] == 0

    client = TestClient(create_app(TOOLS, db, public_url="https://benchdrop.clifan.com", feeds_dir=feeds_dir))
    home = client.get("/", params={"platform": "Milwaukee M18,DeWalt 20V MAX"})
    assert home.status_code == 200
    soup = BeautifulSoup(home.text, "html.parser")
    assert soup.select_one("#my-size-trigger-label").get_text(strip=True) == "My Platform"
    assert len(soup.select(".lowest-price-badge")) == 2
    assert client.get("/feeds/platforms/milwaukee-m18.xml").status_code == 200
    assert client.get("/feeds/platforms/dewalt-20v-max.json").status_code == 200


def test_package_catalog_generates_and_serves_static_feeds(tmp_path):
    spec = importlib.util.spec_from_file_location("package_catalog_feeds_test", ROOT / "scripts/package_catalog.py")
    packager = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(packager)

    now = datetime.now(UTC)
    db = tmp_path / "tools.db"
    for age, price in ((timedelta(days=8), 260), (timedelta(days=1), 240), (timedelta(0), 199)):
        save_source(db, "tools", "Tool Nut", (now - age).isoformat(), [
            _tool("Milwaukee M18 Track Saw", "Milwaukee M18", "Bare tool", price, 420),
        ], "complete", {})
        for src in TOOLS.sources:
            if src.name != "Tool Nut":
                save_source(db, "tools", src.name, (now - age).isoformat(), [], "complete", {})

    output = tmp_path / "bundle"
    receipt = packager.package("tools", db, output, "https://benchdrop.example.com")
    assert receipt["feeds"]["drops"] == 1
    assert receipt["feeds"]["new_lows"] == 1
    assert (output / "public/feeds/index.json").is_file()
    assert (output / "public/feeds/drops.xml").is_file()
    assert (output / "public/feeds/platforms/milwaukee-m18.json").is_file()
