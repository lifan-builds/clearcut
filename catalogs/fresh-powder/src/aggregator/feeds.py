"""Generate static size-filtered RSS & JSON price-drop feeds for FreshPowder."""

from __future__ import annotations

import sqlite3
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import quote

from deal_common.feeds import FeedDeal, write_static_feeds
from deal_common.offers import (
    HISTORY_DAYS,
    discount,
    plausible_offer,
    price_signal,
    size_key,
)

SIGNAL_ORDER = {"new_low": 0, "dropped": 1}


def _ro_uri(db_path: Path) -> str:
    return f"file:{quote(Path(db_path).resolve().as_posix(), safe='/')}?mode=ro"


def _offer_rank(offer: dict) -> tuple:
    pct = offer["discount_pct"]
    savings = offer["original_price"] - offer["current_price"]
    return (-pct, -savings, offer["current_price"], offer["variant_key"])


def _feed_sort_key(item: FeedDeal) -> tuple:
    return (
        SIGNAL_ORDER.get(item.price_signal, 2),
        -item.discount_pct,
        0 if item.currency == "USD" else 1,
        -(item.original_price - item.current_price),
        item.current_price,
        item.name,
        item.store,
    )


def _load_snapshot_drops(
    db_path: Path,
    *,
    now: datetime,
    max_sizes: int,
) -> tuple[list[FeedDeal], list[tuple[str, str, int, list[FeedDeal]]]]:
    anchor = now.astimezone(UTC).replace(tzinfo=None)
    fresh_cutoff = (anchor - timedelta(hours=36)).isoformat()
    anchor_iso = anchor.isoformat()

    conn = sqlite3.connect(_ro_uri(db_path), uri=True)
    conn.row_factory = sqlite3.Row
    try:
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not {"deals", "deal_offers", "offer_observations", "price_history"} <= tables:
            return [], []

        deal_rows = conn.execute(
            """
            SELECT d.id, d.store, d.name, d.url, d.current_price, d.original_price,
                   d.category, d.sizes, d.scraped_at, d.image_url, d.brand, d.currency
            FROM deals d
            INNER JOIN (SELECT store, MAX(scraped_at) AS max_s FROM deals GROUP BY store) d2
              ON d.store = d2.store AND d.scraped_at = d2.max_s
            WHERE d.exclusion_reason IS NULL
              AND datetime(d.scraped_at) <= datetime(?)
              AND datetime(d.scraped_at) >= datetime(?)
            """,
            (anchor_iso, fresh_cutoff),
        ).fetchall()
        if not deal_rows:
            return [], []

        deals_by_url = {row["url"]: dict(row) for row in deal_rows}

        offers_by_url: dict[str, list[dict]] = defaultdict(list)
        for row in conn.execute(
            """
            SELECT o.product_url, o.variant_key, o.url, o.size, o.size_key, o.options,
                   o.current_price, o.original_price, o.availability, o.image_url
            FROM deal_offers o
            INNER JOIN deals d ON d.url = o.product_url
            INNER JOIN (SELECT store, MAX(scraped_at) AS max_s FROM deals GROUP BY store) d2
              ON d.store = d2.store AND d.scraped_at = d2.max_s
            WHERE d.exclusion_reason IS NULL
              AND datetime(d.scraped_at) <= datetime(?)
              AND datetime(d.scraped_at) >= datetime(?)
            """,
            (anchor_iso, fresh_cutoff),
        ):
            pct = discount(row["current_price"], row["original_price"])
            if not plausible_offer(row["current_price"], row["original_price"], max_discount=95):
                continue
            offers_by_url[row["product_url"]].append({
                "variant_key": row["variant_key"],
                "url": row["url"],
                "size": row["size"],
                "size_key": row["size_key"] or size_key(row["size"]),
                "options": row["options"] or "",
                "current_price": float(row["current_price"]),
                "original_price": float(row["original_price"]),
                "discount_pct": pct,
                "availability": row["availability"] or "unknown",
                "image_url": row["image_url"],
            })

        variant_history: dict[tuple[str, str], tuple[float, str, float, str]] = {}
        for row in conn.execute(
            """
            WITH active AS (
                SELECT d.url, d.currency, d.name, d.scraped_at
                FROM deals d
                INNER JOIN (SELECT store, MAX(scraped_at) AS max_s FROM deals GROUP BY store) d2
                  ON d.store = d2.store AND d.scraped_at = d2.max_s
                WHERE d.exclusion_reason IS NULL
                  AND datetime(d.scraped_at) <= datetime(?)
                  AND datetime(d.scraped_at) >= datetime(?)
            ),
            prior AS (
                SELECT obs.product_url, obs.variant_key, obs.price, obs.observed_at,
                       ROW_NUMBER() OVER (
                           PARTITION BY obs.product_url, obs.variant_key
                           ORDER BY obs.observed_at DESC
                       ) AS rn,
                       MIN(obs.price) OVER (PARTITION BY obs.product_url, obs.variant_key) AS prior_low,
                       MIN(obs.observed_at) OVER (PARTITION BY obs.product_url, obs.variant_key) AS tracked_since
                FROM offer_observations obs
                INNER JOIN active a
                  ON obs.product_url = a.url
                 AND obs.currency = a.currency
                 AND obs.product_name = a.name
                 AND obs.observed_at < a.scraped_at
            )
            SELECT product_url, variant_key, price, observed_at, prior_low, tracked_since
            FROM prior
            WHERE rn = 1
            """,
            (anchor_iso, fresh_cutoff),
        ):
            variant_history[(row["product_url"], row["variant_key"])] = (
                float(row["price"]),
                row["observed_at"],
                float(row["prior_low"]),
                row["tracked_since"],
            )

        url_history: dict[str, tuple[float, str, float, str]] = {}
        for row in conn.execute(
            f"""
            WITH active AS (
                SELECT d.url, d.scraped_at
                FROM deals d
                INNER JOIN (SELECT store, MAX(scraped_at) AS max_s FROM deals GROUP BY store) d2
                  ON d.store = d2.store AND d.scraped_at = d2.max_s
                WHERE d.exclusion_reason IS NULL
                  AND datetime(d.scraped_at) <= datetime(?)
                  AND datetime(d.scraped_at) >= datetime(?)
                  AND NOT EXISTS (SELECT 1 FROM deal_offers o WHERE o.product_url = d.url)
            ),
            prior AS (
                SELECT ph.url, ph.price, ph.observed_at,
                       ROW_NUMBER() OVER (PARTITION BY ph.url ORDER BY ph.observed_at DESC) AS rn,
                       MIN(CASE WHEN datetime(ph.observed_at) >= datetime(a.scraped_at, '-{HISTORY_DAYS} days')
                                THEN ph.price END) OVER (PARTITION BY ph.url) AS prior_low,
                       MIN(ph.observed_at) OVER (PARTITION BY ph.url) AS tracked_since
                FROM price_history ph
                INNER JOIN active a
                  ON ph.url = a.url AND ph.observed_at < a.scraped_at
            )
            SELECT url, price, observed_at, prior_low, tracked_since
            FROM prior
            WHERE rn = 1
            """,
            (anchor_iso, fresh_cutoff),
        ):
            prior_low = row["prior_low"] if row["prior_low"] is not None else row["price"]
            url_history[row["url"]] = (
                float(row["price"]),
                row["observed_at"],
                float(prior_low),
                row["tracked_since"],
            )
    finally:
        conn.close()

    def build_deal(deal: dict, offer: dict | None, hist: tuple[float, str, float, str] | None) -> FeedDeal | None:
        if hist is None:
            return None
        prev_price, prev_at, prior_low, tracked_since = hist
        current_price = offer["current_price"] if offer else float(deal["current_price"])
        original_price = offer["original_price"] if offer else float(deal["original_price"] or 0)
        sig = price_signal(current_price, prev_price, prev_at, prior_low, tracked_since, deal["scraped_at"])
        if not sig:
            return None
        raw_size = offer["size"] if offer else deal.get("sizes")
        return FeedDeal(
            name=deal["name"],
            url=deal["url"],
            offer_url=offer["url"] if offer else deal["url"],
            store=deal["store"],
            brand=deal.get("brand") or "",
            category=deal.get("category") or "",
            current_price=current_price,
            original_price=original_price,
            previous_price=prev_price,
            prior_low=prior_low,
            price_drop=round(prev_price - current_price, 2),
            discount_pct=offer["discount_pct"] if offer else discount(current_price, original_price),
            currency=deal.get("currency") or "USD",
            size=raw_size,
            size_key=offer["size_key"] if offer else size_key(raw_size),
            platform="",
            format="",
            options=offer["options"] if offer else "",
            availability=offer["availability"] if offer else "unknown",
            price_signal=sig,
            observed_at=deal["scraped_at"],
            variant_key=offer["variant_key"] if offer else "",
            image_url=(offer["image_url"] if offer and offer["image_url"] else deal.get("image_url")),
            tracked_since=tracked_since,
        )

    all_drops: list[FeedDeal] = []
    size_active_counts: dict[str, int] = defaultdict(int)
    size_labels: dict[str, str] = {}
    size_drops: dict[str, list[FeedDeal]] = defaultdict(list)

    for url, deal in deals_by_url.items():
        offers = offers_by_url.get(url)
        if offers:
            best = min(offers, key=_offer_rank)
            overall_item = build_deal(deal, best, variant_history.get((url, best["variant_key"])))
            if overall_item is not None:
                all_drops.append(overall_item)

            by_skey: dict[str, list[dict]] = defaultdict(list)
            for offer in offers:
                if offer["availability"] == "in_stock" and offer["size"] and offer["size_key"]:
                    by_skey[offer["size_key"]].append(offer)
            for skey, matching in by_skey.items():
                size_active_counts[skey] += 1
                best_for_size = min(matching, key=_offer_rank)
                candidate_label = best_for_size["size"].strip()
                existing_label = size_labels.get(skey)
                if existing_label is None or (len(candidate_label), candidate_label.casefold()) < (
                    len(existing_label),
                    existing_label.casefold(),
                ):
                    size_labels[skey] = candidate_label
                sized_item = build_deal(deal, best_for_size, variant_history.get((url, best_for_size["variant_key"])))
                if sized_item is not None:
                    size_drops[skey].append(sized_item)
        else:
            if not plausible_offer(deal["current_price"], deal["original_price"], max_discount=95):
                continue
            overall_item = build_deal(deal, None, url_history.get(url))
            if overall_item is not None:
                all_drops.append(overall_item)

    all_drops.sort(key=_feed_sort_key)

    profile_entries: list[tuple[str, str, int, list[FeedDeal]]] = []
    for skey, active_count in size_active_counts.items():
        label = size_labels[skey]
        items = sorted(size_drops.get(skey, ()), key=_feed_sort_key)
        profile_entries.append((label, skey, active_count, items))

    profile_entries.sort(key=lambda entry: (-len(entry[3]), -entry[2], entry[0].casefold()))
    profile_entries = profile_entries[:max_sizes]
    profile_entries.sort(key=lambda entry: (len(entry[0]), entry[0].casefold(), entry[0]))
    return all_drops, profile_entries


def build_freshpowder_feeds(
    db_path: Path,
    output_dir: Path,
    *,
    public_url: str | None = None,
    now: datetime | None = None,
    max_sizes: int = 120,
) -> dict:
    """Build static RSS & JSON price-drop feeds from a FreshPowder SQLite snapshot."""
    anchor = (now or datetime.now(UTC)).astimezone(UTC)
    all_drops, profile_entries = _load_snapshot_drops(db_path, now=anchor, max_sizes=max_sizes)
    return write_static_feeds(
        output_dir,
        catalog_slug="snow",
        catalog_name="FreshPowder",
        public_url=public_url,
        description="Verified ski and snowboard variant price drops across North American specialist shops.",
        profile_param="size",
        profile_label="Size",
        all_drops=all_drops,
        profile_entries=profile_entries,
        generated_at=anchor,
    )
