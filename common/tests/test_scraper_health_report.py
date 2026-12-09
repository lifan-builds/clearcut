"""Tests for Clearcut scraper health op_event reporting."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
import sqlite3
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
import report_scraper_health as rsh  # noqa: E402


def test_summarize_catalog_db_sources_flags_stale_and_failed(tmp_path: Path):
    db = tmp_path / "cycling.db"
    now = datetime.now(UTC).replace(tzinfo=None)
    fresh = (now - timedelta(hours=2)).isoformat()
    stale = (now - timedelta(hours=48)).isoformat()
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE sources (name TEXT, status TEXT, products INT, successful_at TEXT)")
        conn.executemany(
            "INSERT INTO sources VALUES (?, ?, ?, ?)",
            [
                ("jensonusa", "complete", 420, fresh),
                ("competitor", "http_error", 0, fresh),
                ("stale-shop", "complete", 10, stale),
            ],
        )

    rec = rsh.summarize_catalog_db(db, "cycling")
    assert rec["project"] == "clearcut"
    assert rec["surface"] == "scraper"
    assert rec["action"] == "cycling_refresh"
    assert rec["ok"] is False
    assert rec["errorCode"] == "sources_degraded"
    assert rec["meta"]["totalSources"] == 3
    assert rec["meta"]["failedSources"] == 2
    assert "competitor" in rec["meta"]["unresolvedSample"]


def test_summarize_catalog_db_deals_healthy(tmp_path: Path):
    db = tmp_path / "snow.db"
    fresh = datetime.now(UTC).replace(tzinfo=None).isoformat()
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE deals (store TEXT, scraped_at TEXT)")
        conn.executemany("INSERT INTO deals VALUES (?, ?)", [("evo", fresh), ("backcountry", fresh)])

    rec = rsh.summarize_catalog_db(db, "snow")
    assert rec["ok"] is True
    assert rec["meta"]["totalSources"] == 2
    assert rec["meta"]["failedSources"] == 0


def test_summarize_catalog_db_sources_json_string_products(tmp_path: Path):
    db = tmp_path / "tools.db"
    fresh = datetime.now(UTC).replace(tzinfo=None).isoformat()
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE sources (name TEXT, status TEXT, products TEXT, successful_at TEXT)")
        conn.executemany(
            "INSERT INTO sources VALUES (?, ?, ?, ?)",
            [
                ("acme", "complete", '[{"sku": "a"}, {"sku": "b"}]', fresh),
                ("empty-json", "complete", "[]", fresh),
                ("numeric-str", "complete", "12", fresh),
            ],
        )

    rec = rsh.summarize_catalog_db(db, "tools")
    assert rec["ok"] is False
    assert rec["meta"]["totalSources"] == 3
    assert rec["meta"]["completeSources"] == 2
    assert rec["meta"]["failedSources"] == 1
    assert rec["meta"]["totalProducts"] == 14
    assert rec["meta"]["unresolvedSample"] == "empty-json"
