"""Summarize Clearcut catalog scraper health and optionally post zero-PII op_events."""

from __future__ import annotations

import argparse
from contextlib import closing
from datetime import UTC, datetime, timedelta
import json
import os
from pathlib import Path
import sqlite3
import urllib.request

STATS_OP_URL = os.environ.get("METRICS_COLLECTOR_URL", "https://stats.clifan.com").rstrip("/") + "/api/op"


def _product_count(raw: object) -> int:
    if raw is None or isinstance(raw, bool):
        return 0
    if isinstance(raw, (int, float)):
        return int(raw)
    if isinstance(raw, (list, dict)):
        return len(raw)
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return 0
        try:
            return int(text)
        except ValueError:
            pass
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            return 0
        if isinstance(parsed, (list, dict)):
            return len(parsed)
        if isinstance(parsed, (int, float)) and not isinstance(parsed, bool):
            return int(parsed)
    return 0


def summarize_catalog_db(db_path: Path, catalog: str, stale_hours: int = 36) -> dict[str, object]:
    """Read source freshness and completion counts from a Clearcut SQLite catalog DB."""
    cutoff = (datetime.now(UTC) - timedelta(hours=stale_hours)).replace(tzinfo=None).isoformat()
    with closing(sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        if "sources" in tables:
            rows = conn.execute(
                "SELECT name, status, products, successful_at FROM sources"
            ).fetchall()
            total = len(rows)
            counts = [_product_count(r["products"]) for r in rows]
            complete = sum(1 for r, cnt in zip(rows, counts) if r["status"] == "complete" and cnt > 0)
            failed = [
                str(r["name"])
                for r, cnt in zip(rows, counts)
                if r["status"] != "complete" or cnt <= 0 or (r["successful_at"] or "") < cutoff
            ]
            products = sum(counts)
        elif "deals" in tables:
            rows = conn.execute(
                "SELECT store, COUNT(*) AS cnt, MAX(scraped_at) AS latest FROM deals GROUP BY store"
            ).fetchall()
            total = len(rows)
            failed = [str(r["store"]) for r in rows if (r["cnt"] or 0) <= 0 or (r["latest"] or "") < cutoff]
            complete = total - len(failed)
            products = sum(int(r["cnt"] or 0) for r in rows)
        else:
            raise ValueError(f"Unsupported Clearcut DB schema in {db_path}")

    ok = total > 0 and len(failed) == 0
    return {
        "project": "clearcut",
        "surface": "scraper",
        "action": f"{catalog}_refresh",
        "clientName": "clearcut-scraper",
        "ok": ok,
        "statusCode": 200 if ok else 500,
        "errorCode": None if ok else "sources_degraded",
        "meta": {
            "catalog": catalog,
            "totalSources": total,
            "completeSources": complete,
            "failedSources": len(failed),
            "totalProducts": products,
            **({"unresolvedSample": ",".join(failed[:5])} if failed else {}),
        },
    }


def post_op_event(record: dict[str, object], token: str, url: str = STATS_OP_URL) -> int:
    req = urllib.request.Request(
        url,
        data=json.dumps(record).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "User-Agent": "clearcut-scraper-health/1.0",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        return int(resp.status)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog", choices=("snow", "cycling", "tools", "camp", "watersports"), required=True)
    parser.add_argument("--database", type=Path, required=True)
    parser.add_argument("--stale-hours", type=int, default=36)
    parser.add_argument("--post", action="store_true", help="Send summary to stats.clifan.com/api/op when token is set")
    args = parser.parse_args()

    record = summarize_catalog_db(args.database, args.catalog, stale_hours=args.stale_hours)
    print(json.dumps(record, indent=2))
    if args.post:
        token = os.environ.get("METRICS_INGEST_TOKEN", "").strip()
        if token:
            status = post_op_event(record, token)
            print(f"Posted op_event (HTTP {status})")
    return 0 if record["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
