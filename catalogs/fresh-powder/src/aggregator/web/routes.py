"""API and page routes for the aggregator web UI."""

from __future__ import annotations

import json
import os
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated
from urllib.parse import urlencode
from xml.sax.saxutils import escape

import aiosqlite
from deal_common.feeds import resolve_static_feed_file
from deal_common.security import render_robots_txt
from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    PlainTextResponse,
    Response,
)
from pydantic import BeforeValidator

from aggregator import db as db_module
from aggregator.auth import is_public_mode, require_invite
from aggregator.comparisons import INDEXABLE_BRANDS, PRODUCTS
from aggregator.config import CATEGORY_RULES, EQUIPMENT_CATEGORIES, STORES
from aggregator.db import (
    count_with_length,
    get_available_sizes,
    get_brands,
    get_category_counts,
    query_deals,
    refresh_status,
    store_status,
)
from aggregator.web.invite_routes import CAD_STORES, _landing_context
from aggregator.web.seo import CATEGORIES, site_url, templates

__all__ = ["router", "templates"]

router = APIRouter()

TAX_FREE_STORES = {s.name for s in STORES if s.tax_free}
STORE_DOMAINS = {s.name: s.domain for s in STORES}
_REPO_ROOT = Path(__file__).resolve().parents[5]


def _feeds_root(request: Request | None = None) -> Path | None:
    if request is not None:
        state_dir = getattr(request.app.state, "feeds_dir", None)
        if state_dir is not None:
            candidate = Path(state_dir)
            return candidate if candidate.is_dir() else None
    configured = os.environ.get("CLEARCUT_FEEDS_DIR", "").strip()
    if configured:
        candidate = Path(configured)
        return candidate if candidate.is_dir() else None
    for candidate in (
        db_module.DB_PATH.parent / "feeds" / "fresh-powder",
        db_module.DB_PATH.parent / "feeds",
        _REPO_ROOT / "public" / "feeds",
    ):
        if candidate.is_dir():
            return candidate
    return None


async def _build_store_statuses() -> list[dict]:
    statuses = await store_status()
    now = datetime.now(UTC).replace(tzinfo=None)
    for st in statuses:
        last = datetime.fromisoformat(st["last_scraped"])
        age = now - last
        st["age_hours"] = age.total_seconds() / 3600
        if timedelta(0) <= age <= timedelta(hours=36):
            st["freshness"] = "fresh"
        elif timedelta(hours=36) < age < timedelta(hours=72):
            st["freshness"] = "stale"
        else:
            st["freshness"] = "old"
        st["last_scraped_fmt"] = last.strftime("%b %d, %H:%M")
        st["domain"] = STORE_DOMAINS.get(st["store"], "")
        st["tax_free"] = st["store"] in TAX_FREE_STORES
    stores_with_data = {s["store"] for s in statuses}
    for s in STORES:
        if s.name not in stores_with_data:
            statuses.append({
                "store": s.name,
                "deal_count": 0,
                "discount_count": 0,
                "last_scraped": None,
                "age_hours": None,
                "freshness": "offline",
                "last_scraped_fmt": "never",
                "domain": s.domain,
                "tax_free": s.tax_free,
            })
    runs = {row["store"]: row for row in await refresh_status()}
    for st in statuses:
        run = runs.get(st["store"], {})
        st["scrape_status"] = run.get("status", "unknown")
        st["errors"] = run.get("errors", 0)
        st["checked_at"] = run.get("checked_at")
    statuses.sort(key=lambda s: s["store"])
    return statuses


PAGE_SIZE = 60


def pagination_context(request: Request, offset: int) -> dict:
    allowed = {
        "category", "store", "brand", "min_discount", "min_price", "max_price",
        "sort", "tax_free", "q", "size_min", "size_max", "reviewed", "currency",
        "include_clothing", "size", "min_reference", "year_from",
    }
    params = {key: value for key, value in request.query_params.items() if key in allowed}
    params["offset"] = offset + PAGE_SIZE
    query = urlencode({key: value for key, value in params.items() if value != ""})
    previous = None
    if offset:
        params["offset"] = max(0, offset - PAGE_SIZE)
        previous = "/?" + urlencode(params) + "#catalog-heading"
    return {
        "next_page_url": "/?" + query + "#catalog-heading",
        "next_fragment_url": "/deals?" + query,
        "previous_page_url": previous,
    }


Price = Annotated[float, Query(ge=0), BeforeValidator(lambda value: 0 if value == "" else value)]
Year = Annotated[int | None, Query(ge=1900, le=2099), BeforeValidator(lambda value: None if value == "" else value)]
Length = Annotated[int | None, Query(ge=100, le=220), BeforeValidator(lambda value: None if value == "" else value)]


async def _fetch_deals(
    *,
    category: str | None,
    store: str | None,
    brand: str | None,
    min_discount: float,
    min_price: float = 0,
    min_reference: float = 0,
    year_from: int | None = None,
    size: str = "",
    max_price: float = 0,
    sort: str,
    tax_free: str,
    q: str,
    size_min: int | None,
    size_max: int | None,
    reviewed: str,
    offset: int = 0,
    count: bool = True,
    currency: str = "",
    include_clothing: bool = False,
) -> tuple[list, bool, int | None]:
    """Fetch a page of deals. Reviews are pre-joined via deal_reviews table."""
    if max_price > 0 and min_price > max_price:
        raise HTTPException(422, "The maximum price must be at least the minimum price.")
    if size_min is not None and size_max is not None and size_min > size_max:
        raise HTTPException(422, "The maximum length must be at least the minimum length.")
    tax_free_only = tax_free == "1"
    reviewed_only = reviewed == "1"

    deals = await query_deals(
        category=category, store=store, brand=brand, min_discount=min_discount,
        min_price=min_price, max_price=max_price, min_reference=min_reference, size=size, year_from=year_from,
        sort_by=sort, limit=PAGE_SIZE + 1, offset=offset,
        tax_free_only=tax_free_only, tax_free_stores=TAX_FREE_STORES,
        q=q, size_min=size_min, size_max=size_max,
        reviewed_only=reviewed_only, currency=currency, include_clothing=include_clothing,
    )
    has_more = len(deals) > PAGE_SIZE
    deals = deals[:PAGE_SIZE]

    deal_count = None
    if count:
        deal_count = await query_deals(
            category=category, store=store, brand=brand, min_discount=min_discount,
            min_price=min_price, max_price=max_price, min_reference=min_reference, size=size, year_from=year_from, sort_by=sort,
            tax_free_only=tax_free_only, tax_free_stores=TAX_FREE_STORES,
            q=q, size_min=size_min, size_max=size_max,
            reviewed_only=reviewed_only, currency=currency, include_clothing=include_clothing, count_only=True,
        )

    return deals, has_more, deal_count


async def _store_filter_context(*, store: str | None, **filters) -> dict:
    counts = await query_deals(store=store, count_by_store=True, **filters)
    stores = [s.name for s in STORES]
    if store and store not in stores:
        stores.append(store)
    return {"stores": stores, "store_counts": counts, "current_store": store}


def _has_active_filters(
    *,
    category: str | None,
    store: str | None,
    brand: str | None,
    min_discount: float,
    min_price: float,
    min_reference: float,
    year_from: int | None,
    size: str,
    max_price: float,
    tax_free: str,
    q: str,
    size_min: int | None,
    size_max: int | None,
    reviewed: str,
    currency: str,
    include_clothing: bool,
) -> bool:
    return any((
        category, store, brand, min_discount > 0, min_price > 0, min_reference > 0,
        year_from is not None, size, max_price > 0, tax_free == "1", q,
        size_min is not None, size_max is not None, reviewed == "1", currency, include_clothing,
    ))


@router.get("/", response_class=HTMLResponse)
async def index(
    request: Request,
    category: str | None = None,
    store: str | None = None,
    brand: str | None = None,
    min_discount: float = Query(0, alias="min_discount"),
    min_price: Price = 0,
    min_reference: Price = 0,
    year_from: Year = None,
    size: str = Query("", max_length=120),
    max_price: Price = 0,
    sort: str = Query("discount_pct", alias="sort"),
    tax_free: str = Query("", alias="tax_free"),
    q: str = Query("", alias="q"),
    size_min: Length = None,
    size_max: Length = None,
    reviewed: str = Query("", alias="reviewed"),
    currency: str = Query("", pattern="^(USD|CAD)?$"),
    include_clothing: bool = False,
    offset: int = Query(0, ge=0, le=100000),
):
    if not currency and (min_price > 0 or max_price > 0 or min_reference > 0 or sort in {"price_low", "price_high"}):
        currency = "USD"
    if not is_public_mode() and not await require_invite(request):
        ctx = await _landing_context()
        return templates.TemplateResponse(
            request=request, name="invite.html", context=ctx,
        )

    deals, has_more, _ = await _fetch_deals(
        category=category, store=store, brand=brand, min_discount=min_discount,
        min_price=min_price, max_price=max_price, min_reference=min_reference, size=size, year_from=year_from,
        sort=sort, tax_free=tax_free, q=q, size_min=size_min, size_max=size_max,
        reviewed=reviewed, currency=currency, include_clothing=include_clothing, offset=offset, count=False,
    )
    brands = await get_brands()
    available_sizes = await get_available_sizes(limit=48)
    length_count = await count_with_length()
    category_counts = await get_category_counts()
    store_context = await _store_filter_context(
        category=category, store=store, brand=brand, min_discount=min_discount,
        min_price=min_price, max_price=max_price, min_reference=min_reference,
        size=size, year_from=year_from, sort_by=sort,
        tax_free_only=tax_free == "1", tax_free_stores=TAX_FREE_STORES,
        q=q, size_min=size_min, size_max=size_max, reviewed_only=reviewed == "1",
        currency=currency, include_clothing=include_clothing,
    )
    store_counts = store_context["store_counts"]
    deal_count = store_counts.get(store, 0) if store else sum(store_counts.values())

    response = templates.TemplateResponse(
        request=request, name="index.html",
        context={
            "deals": deals,
            "deal_count": deal_count,
            "categories": list(dict.fromkeys(cat for cat, _ in CATEGORY_RULES if cat != "boots")),
            **store_context,
            "brands": brands,
            "available_sizes": available_sizes,
            "tax_free_stores": TAX_FREE_STORES,
            "cad_stores": CAD_STORES,
            "category_counts": category_counts,
            "current_currency": currency,
            "current_include_clothing": include_clothing or bool(category and category not in EQUIPMENT_CATEGORIES),
            "equipment_categories": EQUIPMENT_CATEGORIES,
            "current_category": category,
            "current_brand": brand,
            "current_min_discount": min_discount,
            "current_min_price": min_price,
            "current_min_reference": min_reference,
            "current_year_from": year_from,
            "current_size": size,
            "current_max_price": max_price,
            "current_sort": sort,
            "current_tax_free": tax_free,
            "current_reviewed": reviewed,
            "current_q": q,
            "current_size_min": size_min,
            "current_size_max": size_max,
            "length_count": length_count,
            "has_more": has_more,
            **pagination_context(request, offset),
        },
    )
    if deal_count == 0 and not _has_active_filters(
        category=category, store=store, brand=brand, min_discount=min_discount,
        min_price=min_price, min_reference=min_reference, year_from=year_from, size=size,
        max_price=max_price, tax_free=tax_free, q=q, size_min=size_min, size_max=size_max,
        reviewed=reviewed, currency=currency, include_clothing=include_clothing,
    ):
        response.headers["Cache-Control"] = "no-store"
    return response


@router.get("/robots.txt", response_class=PlainTextResponse)
async def robots_txt():
    """Serve search-engine crawl rules."""
    if is_public_mode():
        return PlainTextResponse(
            render_robots_txt(
                "User-agent: *\n"
                "Allow: /\n"
                "Disallow: /*?\n"
                "Disallow: /admin\n"
                "Disallow: /invite\n"
                "Disallow: /api/\n"
                "Disallow: /deals\n"
                "Disallow: /alerts/remove",
                sitemap_url=f"{site_url()}/sitemap.xml",
            )
        )
    return PlainTextResponse(
        render_robots_txt(
            "User-agent: *\n"
            "Allow: /$\n"
            "Allow: /invite\n"
            "Disallow: /deals\n"
            "Disallow: /status\n"
            "Disallow: /admin\n"
            "Disallow: /api/"
        )
    )


@router.get("/status", response_class=HTMLResponse)
async def status_page(request: Request):
    """Dedicated store status dashboard."""
    statuses = await _build_store_statuses()
    total_deals = sum(s["deal_count"] for s in statuses)
    total_discounts = sum(s["discount_count"] for s in statuses)
    online = sum(1 for s in statuses if s["freshness"] == "fresh" and s["scrape_status"] == "ok")
    return templates.TemplateResponse(
        request=request, name="status.html",
        context={
            "page_title": "Store Report — Retailer Coverage | FreshPowder",
            "page_description": "See which stores were checked, partial results and the freshness of FreshPowder listings.",
            "store_statuses": statuses,
            "total_deals": total_deals,
            "total_discounts": total_discounts,
            "online_count": online,
            "total_count": len(statuses),
        },
    )


@router.get("/deals", response_class=HTMLResponse)
async def deals_fragment(
    request: Request,
    category: str | None = None,
    store: str | None = None,
    brand: str | None = None,
    min_discount: float = Query(0, alias="min_discount"),
    min_price: Price = 0,
    min_reference: Price = 0,
    year_from: Year = None,
    size: str = Query("", max_length=120),
    max_price: Price = 0,
    sort: str = Query("discount_pct", alias="sort"),
    tax_free: str = Query("", alias="tax_free"),
    q: str = Query("", alias="q"),
    size_min: Length = None,
    size_max: Length = None,
    reviewed: str = Query("", alias="reviewed"),
    currency: str = Query("", pattern="^(USD|CAD)?$"),
    include_clothing: bool = False,
    offset: int = Query(0, alias="offset", ge=0),
):
    """htmx partial — returns deal cards for dynamic filtering."""
    if not currency and (min_price > 0 or max_price > 0 or min_reference > 0 or sort in {"price_low", "price_high"}):
        currency = "USD"
    is_load_more = offset > 0
    deals, has_more, _ = await _fetch_deals(
        category=category, store=store, brand=brand, min_discount=min_discount,
        min_price=min_price, max_price=max_price, min_reference=min_reference, size=size, year_from=year_from,
        sort=sort, tax_free=tax_free, q=q, size_min=size_min, size_max=size_max,
        reviewed=reviewed, currency=currency, include_clothing=include_clothing, offset=offset, count=False,
    )

    template = "partials/more_cards.html" if is_load_more else "partials/deal_cards.html"
    store_context = {} if is_load_more else await _store_filter_context(
        category=category, store=store, brand=brand, min_discount=min_discount,
        min_price=min_price, max_price=max_price, min_reference=min_reference,
        size=size, year_from=year_from, sort_by=sort,
        tax_free_only=tax_free == "1", tax_free_stores=TAX_FREE_STORES,
        q=q, size_min=size_min, size_max=size_max, reviewed_only=reviewed == "1",
        currency=currency, include_clothing=include_clothing,
    )
    if is_load_more:
        deal_count = None
    else:
        store_counts = store_context["store_counts"]
        deal_count = store_counts.get(store, 0) if store else sum(store_counts.values())
    response = templates.TemplateResponse(
        request=request, name=template,
        context={
            "deals": deals, "deal_count": deal_count,
            **store_context, "store_counts_oob": not is_load_more,
            "tax_free_stores": TAX_FREE_STORES, "cad_stores": CAD_STORES,
            "has_more": has_more, **pagination_context(request, offset),
            "current_currency": currency, "current_q": q, "current_min_discount": min_discount,
            "current_max_price": max_price, "current_category": category,
        },
    )
    if (is_load_more and not deals) or (
        not is_load_more and deal_count == 0 and not _has_active_filters(
            category=category, store=store, brand=brand, min_discount=min_discount,
            min_price=min_price, min_reference=min_reference, year_from=year_from, size=size,
            max_price=max_price, tax_free=tax_free, q=q, size_min=size_min, size_max=size_max,
            reviewed=reviewed, currency=currency, include_clothing=include_clothing,
        )
    ):
        response.headers["Cache-Control"] = "no-store"
    return response


@router.get("/healthz")
async def healthz():
    """Public, non-sensitive snapshot identity for deployment verification."""
    try:
        rows = await refresh_status()
        checked_at = max((row["checked_at"] for row in rows if row["status"] == "ok" and row["deals"] > 0), default=None)
        age = (datetime.now(UTC).replace(tzinfo=None) - datetime.fromisoformat(checked_at)).total_seconds() / 3600 if checked_at else None
        return JSONResponse(
            {
                "status": "ok" if age is not None and 0 <= age <= 24 else "stale",
                "last_attempt_at": max((row["checked_at"] for row in rows), default=None),
                "checked_at": checked_at,
                "stores_with_deals": sum(row["deals"] > 0 for row in rows),
            },
            headers={"Cache-Control": "no-store"},
        )
    except (sqlite3.Error, aiosqlite.Error, OSError, RuntimeError, ValueError):
        return JSONResponse(
            {"status": "unavailable", "checked_at": None},
            status_code=503,
            headers={"Cache-Control": "no-store"},
        )


@router.get("/gear/{slug}", response_class=HTMLResponse)
async def category_page(request: Request, slug: str, page: int = Query(1, ge=1, le=1000)):
    if slug not in CATEGORIES:
        raise HTTPException(404)
    title, category, intro = CATEGORIES[slug]
    deals = await query_deals(category=category, limit=61, offset=(page - 1) * 60)
    count = await query_deals(category=category, count_only=True)
    if page > 1 and not deals:
        raise HTTPException(404)
    canonical = site_url() + "/gear/" + slug + (f"?page={page}" if page > 1 else "")
    return templates.TemplateResponse(
        request=request,
        name="category.html",
        context={
            "category_title": title, "category_intro": intro, "category": category,
            "slug": slug, "page": page, "deals": deals[:60], "has_more": len(deals) > 60,
            "deal_count": count, "cad_stores": CAD_STORES, "tax_free_stores": TAX_FREE_STORES,
            "page_title": title + " — Compare Prices & Sizes | FreshPowder",
            "page_description": intro, "canonical_url": canonical,
            "noindex": any(key != "page" for key in request.query_params),
            "structured_data": {
                "@context": "https://schema.org", "@type": "CollectionPage",
                "name": title, "description": intro, "url": canonical,
            },
        },
    )


@router.get("/sitemap.xml")
async def sitemap():
    if not is_public_mode():
        raise HTTPException(404)
    from aggregator.web.guides import GUIDES
    paths = ["/", "/alerts", "/feeds", "/status", "/privacy", "/terms", "/products", "/how-it-works", "/guides", "/about"]
    paths += ["/guides/" + slug for slug in GUIDES]
    paths += ["/gear/" + slug for slug in CATEGORIES]
    paths += ["/products/" + slug for slug in PRODUCTS]
    paths += ["/brands/" + slug for slug in INDEXABLE_BRANDS]
    body = '<?xml version="1.0" encoding="UTF-8"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
    body += "".join("<url><loc>" + escape(site_url() + path) + "</loc></url>" for path in paths)
    return Response(body + "</urlset>", media_type="application/xml")


@router.get("/feeds", response_class=HTMLResponse)
async def feeds_page(request: Request):
    root = _feeds_root(request)
    manifest = None
    if root is not None and (root / "index.json").is_file():
        try:
            manifest = json.loads((root / "index.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            manifest = None
    return templates.TemplateResponse(
        request=request,
        name="feeds.html",
        context={
            "page_title": "Static Price-Drop Feeds (RSS & JSON) | FreshPowder",
            "page_description": "Zero-login size-filtered RSS and JSON price-drop feeds rebuilt daily from verified ski and snowboard snapshots.",
            "manifest": manifest,
        },
    )


@router.get("/feeds/{feed_path:path}")
async def static_feed(request: Request, feed_path: str):
    resolved = resolve_static_feed_file(_feeds_root(request), feed_path)
    if resolved is None:
        raise HTTPException(404, "Feed not found")
    file_path, media_type = resolved
    return FileResponse(
        file_path,
        media_type=media_type,
        headers={"Cache-Control": "public, max-age=3600, stale-while-revalidate=3600"},
    )


@router.get("/privacy", response_class=HTMLResponse)
async def privacy_page(request: Request):
    return templates.TemplateResponse(
        request=request,
        name="privacy.html",
        context={
            "page_title": "Email Signup & Privacy | FreshPowder",
            "page_description": "How FreshPowder handles optional email signups, withdrawal and browsing information.",
        },
    )


@router.get("/terms", response_class=HTMLResponse)
async def terms_page(request: Request):
    return templates.TemplateResponse(
        request=request,
        name="terms.html",
        context={
            "page_title": "Terms of Use | FreshPowder",
            "page_description": "Terms of use and intellectual property notice for FreshPowder and the Clearcut gear network.",
        },
    )
