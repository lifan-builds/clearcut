"""Static RSS 2.0 and JSON Feed 1.1 price-drop generator (zero runtime DB/accounts)."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import format_datetime
from pathlib import Path
from xml.sax.saxutils import escape

from deal_common.offers import size_key

_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
_NON_SLUG_RE = re.compile(r"[^a-z0-9]+")


@dataclass(frozen=True)
class FeedDeal:
    name: str
    url: str
    offer_url: str
    store: str
    brand: str
    category: str
    current_price: float
    original_price: float
    previous_price: float | None
    prior_low: float | None
    price_drop: float
    discount_pct: float
    currency: str
    size: str | None
    size_key: str
    platform: str
    format: str
    options: str
    availability: str
    price_signal: str
    observed_at: str
    variant_key: str
    image_url: str | None = None
    tracked_since: str | None = None


def feed_slug(value: str | None, *, is_size: bool = True) -> str:
    """Deterministic URL-safe slug matching JS client normalization."""
    if not value:
        return ""
    base = size_key(value) if is_size else value.casefold()
    slug = _NON_SLUG_RE.sub("-", base).strip("-")[:64]
    return slug if _SLUG_RE.fullmatch(slug) else ""


def _money(value: float, currency: str = "USD") -> str:
    prefix = "C$" if currency == "CAD" else "$"
    return f"{prefix}{value:,.2f}" if value % 1 else f"{prefix}{value:,.0f}"


def _parse_utc(timestamp: str | None, fallback: datetime) -> datetime:
    if not timestamp:
        return fallback
    try:
        dt = datetime.fromisoformat(timestamp)
        return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)
    except ValueError:
        return fallback


def _item_id(deal: FeedDeal) -> str:
    raw = "|".join((
        deal.store,
        deal.offer_url or deal.url,
        deal.variant_key,
        f"{deal.current_price:.2f}",
        deal.price_signal,
    ))
    return "urn:clearcut:drop:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:20]


def _item_title(deal: FeedDeal) -> str:
    prefix = "[New Lowest Price] " if deal.price_signal == "new_low" else ""
    pct = f"{deal.discount_pct:.0f}% off"
    price = _money(deal.current_price, deal.currency)
    drop = f" (down {_money(deal.price_drop, deal.currency)})" if deal.price_drop > 0 else ""
    return f"{prefix}{pct} · {deal.name} — {price}{drop}"


def _item_summary(deal: FeedDeal) -> str:
    parts = [
        f"{_money(deal.current_price, deal.currency)} {deal.currency}",
        f"was {_money(deal.original_price, deal.currency)} ({deal.discount_pct:.1f}% off)",
    ]
    if deal.previous_price is not None and deal.price_drop > 0:
        parts.append(
            f"dropped {_money(deal.price_drop, deal.currency)} from {_money(deal.previous_price, deal.currency)}"
        )
    if deal.price_signal == "new_low":
        if deal.prior_low is not None:
            parts.append(f"New Lowest Price (below prior tracked low {_money(deal.prior_low, deal.currency)})")
        else:
            parts.append("New Lowest Price in tracked variant history")
    if deal.size:
        parts.append(f"Size: {deal.size}")
    if deal.platform:
        parts.append(f"Platform: {deal.platform}")
    if deal.format and deal.format != "Not specified":
        parts.append(f"Package: {deal.format}")
    if deal.options and deal.options != deal.size:
        parts.append(f"Variant: {deal.options}")
    parts.append(f"Store: {deal.store}")
    parts.append("In stock" if deal.availability == "in_stock" else "Check stock at store")
    return " · ".join(parts)


def render_rss(
    *,
    title: str,
    home_url: str,
    feed_url: str,
    description: str,
    items: Sequence[FeedDeal],
    generated_at: datetime,
) -> str:
    build_date = format_datetime(generated_at.astimezone(UTC), usegmt=True)
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<rss version="2.0" xmlns:atom="http://www.w3.org/2005/Atom">',
        "  <channel>",
        f"    <title>{escape(title)}</title>",
        f"    <link>{escape(home_url)}</link>",
        f"    <description>{escape(description)}</description>",
        "    <language>en-us</language>",
        f"    <lastBuildDate>{escape(build_date)}</lastBuildDate>",
        f'    <atom:link href="{escape(feed_url)}" rel="self" type="application/rss+xml"/>',
    ]
    for deal in items:
        pub_dt = _parse_utc(deal.observed_at, generated_at)
        pub_date = format_datetime(pub_dt, usegmt=True)
        link = deal.offer_url or deal.url
        lines.extend([
            "    <item>",
            f"      <title>{escape(_item_title(deal))}</title>",
            f"      <link>{escape(link)}</link>",
            f'      <guid isPermaLink="false">{escape(_item_id(deal))}</guid>',
            f"      <pubDate>{escape(pub_date)}</pubDate>",
            f"      <description>{escape(_item_summary(deal))}</description>",
        ])
        if deal.category:
            lines.append(f"      <category>{escape(deal.category)}</category>")
        if deal.size:
            lines.append(f"      <category>{escape(deal.size)}</category>")
        if deal.platform:
            lines.append(f"      <category>{escape(deal.platform)}</category>")
        if deal.price_signal == "new_low":
            lines.append("      <category>New Lowest Price</category>")
        lines.append("    </item>")
    lines.extend(["  </channel>", "</rss>", ""])
    return "\n".join(lines)


def render_json_feed(
    *,
    title: str,
    home_url: str,
    feed_url: str,
    description: str,
    items: Sequence[FeedDeal],
    generated_at: datetime,
    meta: dict | None = None,
) -> str:
    payload: dict[str, object] = {
        "version": "https://jsonfeed.org/version/1.1",
        "title": title,
        "home_page_url": home_url,
        "feed_url": feed_url,
        "description": description,
        "_clearcut": {
            "generated_at": generated_at.astimezone(UTC).isoformat(),
            "count": len(items),
            "new_low_count": sum(1 for item in items if item.price_signal == "new_low"),
            **(meta or {}),
        },
        "items": [
            {
                "id": _item_id(deal),
                "url": deal.offer_url or deal.url,
                "title": _item_title(deal),
                "content_text": _item_summary(deal),
                "date_published": _parse_utc(deal.observed_at, generated_at).isoformat(),
                **({"image": deal.image_url} if deal.image_url else {}),
                "tags": [
                    tag for tag in (
                        deal.category,
                        deal.brand,
                        deal.store,
                        deal.size,
                        deal.platform,
                        "New Lowest Price" if deal.price_signal == "new_low" else "Price Drop",
                    )
                    if tag
                ],
                "_clearcut": {
                    "name": deal.name,
                    "store": deal.store,
                    "brand": deal.brand,
                    "category": deal.category,
                    "current_price": deal.current_price,
                    "original_price": deal.original_price,
                    "previous_price": deal.previous_price,
                    "prior_low": deal.prior_low,
                    "price_drop": deal.price_drop,
                    "discount_pct": round(deal.discount_pct, 2),
                    "currency": deal.currency,
                    "size": deal.size,
                    "size_key": deal.size_key,
                    "platform": deal.platform,
                    "format": deal.format,
                    "options": deal.options,
                    "availability": deal.availability,
                    "price_signal": deal.price_signal,
                    "is_new_lowest_price": deal.price_signal == "new_low",
                    "variant_key": deal.variant_key,
                    "tracked_since": deal.tracked_since,
                    "observed_at": deal.observed_at,
                },
            }
            for deal in items
        ],
    }
    return json.dumps(payload, indent=2, ensure_ascii=False, allow_nan=False) + "\n"


def _write_pair(
    directory: Path,
    stem: str,
    *,
    title: str,
    home_url: str,
    base_url: str,
    rel_prefix: str,
    description: str,
    items: Sequence[FeedDeal],
    generated_at: datetime,
    meta: dict | None = None,
) -> tuple[str, str]:
    rss_rel = f"/feeds/{rel_prefix}{stem}.xml"
    json_rel = f"/feeds/{rel_prefix}{stem}.json"
    rss_url = f"{base_url}{rss_rel}" if base_url else rss_rel
    json_url = f"{base_url}{json_rel}" if base_url else json_rel
    (directory / f"{stem}.xml").write_text(
        render_rss(
            title=title,
            home_url=home_url,
            feed_url=rss_url,
            description=description,
            items=items,
            generated_at=generated_at,
        ),
        encoding="utf-8",
    )
    (directory / f"{stem}.json").write_text(
        render_json_feed(
            title=title,
            home_url=home_url,
            feed_url=json_url,
            description=description,
            items=items,
            generated_at=generated_at,
            meta=meta,
        ),
        encoding="utf-8",
    )
    return rss_rel, json_rel


def write_static_feeds(
    output_dir: Path,
    *,
    catalog_slug: str,
    catalog_name: str,
    public_url: str | None,
    description: str,
    profile_param: str,
    profile_label: str,
    all_drops: Sequence[FeedDeal],
    profile_entries: Sequence[tuple[str, str, int, Sequence[FeedDeal]]],
    generated_at: datetime | None = None,
    max_items: int = 100,
) -> dict:
    """Atomically write static RSS + JSON price-drop feeds and manifest into output_dir."""
    now = (generated_at or datetime.now(UTC)).astimezone(UTC)
    base_url = (public_url or "").rstrip("/")
    home_url = f"{base_url}/" if base_url else "/"
    bucket = "platforms" if profile_param == "platform" else "sizes"
    drops_slice = list(all_drops[:max_items])
    new_lows_slice = [item for item in all_drops if item.price_signal == "new_low"][:max_items]

    output_dir.parent.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix=f".{output_dir.name}.", dir=output_dir.parent))
    try:
        bucket_dir = stage / bucket
        bucket_dir.mkdir(parents=True, exist_ok=True)

        drops_rss, drops_json = _write_pair(
            stage,
            "drops",
            title=f"{catalog_name} · 24h Price Drops",
            home_url=home_url,
            base_url=base_url,
            rel_prefix="",
            description=f"Verified variant price drops in the last 24h across {catalog_name}. {description}",
            items=drops_slice,
            generated_at=now,
            meta={"catalog": catalog_slug, "scope": "all_drops"},
        )
        lows_rss, lows_json = _write_pair(
            stage,
            "new-lows",
            title=f"{catalog_name} · New Lowest Prices",
            home_url=home_url,
            base_url=base_url,
            rel_prefix="",
            description=f"Variants hitting a New Lowest Price across tracked history on {catalog_name}.",
            items=new_lows_slice,
            generated_at=now,
            meta={"catalog": catalog_slug, "scope": "new_lows"},
        )

        seen_slugs: set[str] = set()
        profiles_manifest: list[dict[str, object]] = []
        for label, key, active_deals, items in profile_entries:
            slug = feed_slug(label, is_size=(profile_param != "platform"))
            if not slug or slug in seen_slugs:
                continue
            seen_slugs.add(slug)
            item_slice = list(items[:max_items])
            new_low_count = sum(1 for item in item_slice if item.price_signal == "new_low")
            rss_rel, json_rel = _write_pair(
                bucket_dir,
                slug,
                title=f"{catalog_name} · {profile_label} {label} Price Drops",
                home_url=home_url,
                base_url=base_url,
                rel_prefix=f"{bucket}/",
                description=(
                    f"In-stock {profile_label.lower()} {label} price drops on {catalog_name}, "
                    "ranked New Lowest Price first then deepest percentage off."
                ),
                items=item_slice,
                generated_at=now,
                meta={
                    "catalog": catalog_slug,
                    "scope": bucket,
                    "filter_param": profile_param,
                    "filter_value": label,
                    "filter_key": key,
                    "active_deals": active_deals,
                },
            )
            profiles_manifest.append({
                "label": label,
                "key": key,
                "slug": slug,
                "active_deals": active_deals,
                "drop_count": len(item_slice),
                "new_low_count": new_low_count,
                "rss": rss_rel,
                "json": json_rel,
            })

        manifest = {
            "catalog": catalog_slug,
            "name": catalog_name,
            "public_url": base_url or None,
            "generated_at": now.isoformat(),
            "profile_param": profile_param,
            "profile_label": profile_label,
            "bucket": bucket,
            "all_drops": {
                "rss": drops_rss,
                "json": drops_json,
                "count": len(drops_slice),
                "new_low_count": sum(1 for item in drops_slice if item.price_signal == "new_low"),
            },
            "new_lows": {
                "rss": lows_rss,
                "json": lows_json,
                "count": len(new_lows_slice),
            },
            "profiles": profiles_manifest,
            "feeds_generated": 4 + 2 * len(profiles_manifest),
        }
        (stage / "index.json").write_text(
            json.dumps(manifest, indent=2, ensure_ascii=False, allow_nan=False) + "\n",
            encoding="utf-8",
        )
        if output_dir.exists():
            shutil.rmtree(output_dir)
        stage.replace(output_dir)
        return manifest
    except Exception:
        shutil.rmtree(stage, ignore_errors=True)
        raise


def resolve_static_feed_file(feeds_dir: Path | None, feed_path: str) -> tuple[Path, str] | None:
    """Safely locate a pre-generated static .xml or .json feed file inside feeds_dir."""
    if feeds_dir is None or not feeds_dir.is_dir():
        return None
    rel = feed_path.lstrip("/")
    if not rel or ".." in Path(rel).parts or "\\" in rel:
        return None
    base = feeds_dir.resolve()
    candidate = (base / rel).resolve()
    try:
        candidate.relative_to(base)
    except ValueError:
        return None
    if not candidate.is_file():
        return None
    if candidate.suffix == ".xml":
        return candidate, "application/rss+xml; charset=utf-8"
    if candidate.suffix == ".json":
        media = "application/json; charset=utf-8" if candidate.name == "index.json" else "application/feed+json; charset=utf-8"
        return candidate, media
    return None
