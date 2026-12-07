"""Generate static size/platform-filtered RSS & JSON price-drop feeds for shared catalogs."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from deal_common.catalog.definition import Catalog
from deal_common.catalog.query import query
from deal_common.feeds import FeedDeal, write_static_feeds
from deal_common.offers import size_key


def _card_to_feed_deal(card: dict) -> FeedDeal:
    offer = card["offer"]
    raw_size = offer.get("size")
    return FeedDeal(
        name=card["name"],
        url=card["url"],
        offer_url=offer.get("url") or card["url"],
        store=card["store"],
        brand=card.get("brand") or "",
        category=card.get("category") or "",
        current_price=float(offer["current_price"]),
        original_price=float(offer["original_price"]),
        previous_price=float(card["previous_price"]) if card.get("previous_price") is not None else None,
        prior_low=float(card["prior_low"]) if card.get("prior_low") is not None else None,
        price_drop=float(card.get("price_drop") or 0),
        discount_pct=float(offer["discount"]),
        currency="USD",
        size=raw_size,
        size_key=size_key(raw_size),
        platform=card.get("platform") or "",
        format=card.get("format") or "",
        options=offer.get("options") or "",
        availability=offer.get("availability") or "unknown",
        price_signal=card["price_signal"],
        observed_at=card["observed_at"],
        variant_key=str(offer.get("variant_key") or ""),
        image_url=offer.get("image_url"),
        tracked_since=card.get("tracked_since"),
    )


def build_catalog_feeds(
    catalog: Catalog,
    sources: list[dict],
    output_dir: Path,
    *,
    public_url: str | None = None,
    now: datetime | None = None,
    max_profiles: int = 120,
) -> dict:
    """Build static RSS & JSON price-drop feeds for a shared catalog snapshot."""
    anchor = (now or datetime.now(UTC)).astimezone(UTC)
    profile_param = "platform" if catalog.formats else "size"
    profile_label = "Battery platform" if catalog.formats else catalog.size_label
    base_filters = {
        "min_reference": catalog.default_reference,
        "max_price": 0,
        "min_discount": 0,
        "sort": "dropped",
        "page": 1,
    }
    query_kwargs = {
        "now": anchor,
        "brand_aliases": catalog.brand_aliases,
        "opt_in_categories": catalog.opt_in_categories,
        "size_value_pattern": catalog.size_value_pattern,
        "collapse_duplicates": catalog.collapse_duplicates,
        "reconcile_product": catalog.reconcile_product,
        "exact_offer_key": catalog.exact_offer_key,
        "paginate": False,
    }
    overall = query(sources, base_filters, **query_kwargs)
    all_drops = [_card_to_feed_deal(card) for card in overall["cards"] if card.get("price_signal")]

    facet_values = overall["facets"]["platform"] if profile_param == "platform" else overall["facets"]["size"]
    profile_entries: list[tuple[str, str, int, list[FeedDeal]]] = []
    for label in facet_values:
        scoped = query(sources, {**base_filters, profile_param: label}, **query_kwargs)
        if scoped["total"] == 0:
            continue
        key = label.casefold() if profile_param == "platform" else size_key(label)
        drops = [_card_to_feed_deal(card) for card in scoped["cards"] if card.get("price_signal")]
        profile_entries.append((label, key, scoped["total"], drops))

    # Keep the most useful sizes/platforms first if a catalog has many distinct labels.
    profile_entries.sort(key=lambda entry: (-len(entry[3]), -entry[2], entry[0].casefold()))
    profile_entries = profile_entries[:max_profiles]
    profile_entries.sort(key=lambda entry: (len(entry[0]), entry[0].casefold(), entry[0]))

    return write_static_feeds(
        output_dir,
        catalog_slug=catalog.slug,
        catalog_name=catalog.name,
        public_url=public_url,
        description=catalog.description,
        profile_param=profile_param,
        profile_label=profile_label,
        all_drops=all_drops,
        profile_entries=profile_entries,
        generated_at=anchor,
    )
