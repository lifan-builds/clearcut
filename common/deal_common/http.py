"""Bounded HTTP pagination shared by category-specific scrape pipelines."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import random
import re
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from urllib.parse import parse_qsl, urlsplit

import httpx

from deal_common.config import RetailerConfig
from deal_common.models import Product
from deal_common.parsers.base import BaseParser

log = logging.getLogger(__name__)

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}

# Shopify's Cloudflare edge flags Python OpenSSL clients that spoof a Chrome UA
# with immediate 429s; use an honest non-browser client header for Shopify feeds.
SHOPIFY_USER_AGENT = "Clearcut/1.0 (+https://clifan.com)"
SHOPIFY_HTML_HEADERS = {
    "User-Agent": SHOPIFY_USER_AGENT,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}

SHOPIFY_DOMAIN_JSON_GAP = 35.0
SHOPIFY_ADAPTIVE_DOMAIN_JSON_GAP = 65.0
SHOPIFY_DEFAULT_GLOBAL_JSON_GAP = 4.0
SHOPIFY_ADAPTIVE_GLOBAL_JSON_GAP = 8.0
SHOPIFY_IP_COOLDOWN_SECONDS = 65.0
SHOPIFY_MAX_IP_COOLDOWN_WAVES = 3
MAX_RETRY_WAIT_SECONDS = 75.0
SHOPIFY_JSON_RETRY_WAIT_SECONDS = 200.0


class ShopifyPacer:
    """Coordinate cross-store pacing and per-domain /products.json cooldowns."""

    def __init__(self, *, global_gap: float = 1.5, domain_json_gap: float = SHOPIFY_DOMAIN_JSON_GAP,
                 global_json_gap: float | None = None,
                 max_rate_limited_domains: int | None = None):
        self.global_gap = max(0.0, global_gap)
        if global_json_gap is None:
            global_json_gap = self.global_gap
            if self.global_gap >= 1.0:
                global_json_gap = max(self.global_gap, SHOPIFY_DEFAULT_GLOBAL_JSON_GAP)
        self.global_json_gap = max(0.0, global_json_gap)
        self.domain_json_gap = max(0.0, domain_json_gap)
        self.max_rate_limited_domains = max_rate_limited_domains
        self._global_lock = asyncio.Lock()
        self._global_next = 0.0
        self._global_json_next = 0.0
        self._domain_next: dict[str, float] = {}
        self._domain_last_json: dict[str, float] = {}
        self._consecutive_ip_429_domains: set[str] = set()
        self._terminal_429_domains: set[str] = set()
        self._ip_cooldown_waves = 0
        self._ip_cooldown_until = 0.0

    @property
    def is_ip_throttled(self) -> bool:
        return (
            self.max_rate_limited_domains is not None
            and len(self._terminal_429_domains) >= self.max_rate_limited_domains
        )

    def note_terminal_rate_limit(self, domain: str) -> None:
        self._terminal_429_domains.add(domain)

    def _domain_ready_at(self, domain: str) -> float:
        ready = self._domain_next.get(domain, 0.0)
        last = self._domain_last_json.get(domain)
        if last is not None and self.domain_json_gap > 0:
            ready = max(ready, last + self.domain_json_gap)
        return ready

    async def wait_turn(self, domain: str, *, is_json_feed: bool) -> None:
        while True:
            if self.is_ip_throttled:
                return
            if is_json_feed:
                remaining = max(self._domain_ready_at(domain), self._global_json_next) - time.monotonic()
                if remaining > 0:
                    await asyncio.sleep(remaining)
                    continue
            async with self._global_lock:
                if self.is_ip_throttled:
                    return
                if is_json_feed:
                    remaining = max(self._domain_ready_at(domain), self._global_json_next) - time.monotonic()
                    if remaining > 0:
                        pass
                    else:
                        global_wait = self._global_next - time.monotonic()
                        if global_wait > 0:
                            await asyncio.sleep(global_wait)
                        remaining = max(self._domain_ready_at(domain), self._global_json_next) - time.monotonic()
                        if remaining > 0:
                            pass
                        else:
                            now = time.monotonic()
                            self._global_next = now + self.global_gap
                            self._global_json_next = now + self.global_json_gap
                            self._domain_last_json[domain] = now
                            self._domain_next[domain] = max(
                                self._domain_next.get(domain, 0.0), now + self.domain_json_gap
                            )
                            return
                else:
                    global_wait = self._global_next - time.monotonic()
                    if global_wait > 0:
                        await asyncio.sleep(global_wait)
                    now = time.monotonic()
                    remaining = self._ip_cooldown_until - now
                    if remaining <= 0:
                        self._global_next = now + self.global_gap
                        return
            await asyncio.sleep(remaining)

    def backoff_domain(self, domain: str, seconds: float) -> None:
        if seconds > 0:
            until = time.monotonic() + seconds
            if until > self._domain_next.get(domain, 0.0):
                self._domain_next[domain] = until

    def note_success(self, domain: str, *, is_json_feed: bool) -> None:
        if is_json_feed:
            self._consecutive_ip_429_domains.clear()
            self._ip_cooldown_waves = 0

    def note_rate_limit(self, domain: str, seconds: float, *, is_json_feed: bool) -> None:
        now = time.monotonic()
        if is_json_feed:
            self._consecutive_ip_429_domains.add(domain)
            if self.domain_json_gap > 0:
                self.domain_json_gap = max(self.domain_json_gap, SHOPIFY_ADAPTIVE_DOMAIN_JSON_GAP)
            if self.global_json_gap > 0:
                self.global_json_gap = max(self.global_json_gap, SHOPIFY_ADAPTIVE_GLOBAL_JSON_GAP)
            wait = max(seconds, self.domain_json_gap)
            if now >= self._ip_cooldown_until:
                if (len(self._consecutive_ip_429_domains) >= 2
                        and self._ip_cooldown_waves < SHOPIFY_MAX_IP_COOLDOWN_WAVES):
                    self._ip_cooldown_waves += 1
                    self._ip_cooldown_until = now + max(seconds, SHOPIFY_IP_COOLDOWN_SECONDS)
                    self._global_json_next = max(self._global_json_next, self._ip_cooldown_until)
                else:
                    self._global_json_next = max(self._global_json_next, now + self.global_json_gap)
        else:
            wait = seconds
        self.backoff_domain(domain, wait)


def _shopify_json_headers(referer: str) -> dict[str, str]:
    return {
        "User-Agent": SHOPIFY_USER_AGENT,
        "Accept": "application/json, text/javascript, */*; q=0.01",
        "Accept-Language": "en-US,en;q=0.9",
        "Referer": referer,
    }


def _shopify_market_key(url: str) -> tuple[str, str, str]:
    parts = urlsplit(url)
    prefix = parts.path.split("/collections/", 1)[0] if "/collections/" in parts.path else ""
    currency = dict(parse_qsl(parts.query)).get("currency", "")
    return (parts.hostname or "", prefix, currency)


async def fetch_listing(client: httpx.AsyncClient, url: str, delay: float,
                        *, follow_redirects: bool | None = None,
                        headers: dict[str, str] | None = None,
                        max_retry_wait: float = MAX_RETRY_WAIT_SECONDS,
                        max_attempts: int = 4,
                        on_rate_limit: Callable[[float], None] | None = None,
                        before_retry: Callable[[], Awaitable[None]] | None = None,
                        should_abort_retry: Callable[[], bool] | None = None) -> httpx.Response:
    """Pace every request, including collection boundaries; retry temporary failures."""
    options: dict = {}
    if follow_redirects is not None:
        options["follow_redirects"] = follow_redirects
    if headers is not None:
        options["headers"] = headers
    total_retry_wait = 0.0
    attempts = max(1, max_attempts)
    for attempt in range(attempts):
        await asyncio.sleep(max(delay, 0))
        try:
            response = await client.get(url, **options)
            if response.status_code not in {429, 500, 502, 503, 504}:
                response.raise_for_status()
                return response
            retry_after = response.headers.get("Retry-After", "")
            try:
                seconds = float(retry_after)
            except ValueError:
                try:
                    seconds = (parsedate_to_datetime(retry_after) - datetime.now(UTC)).total_seconds()
                except (ValueError, TypeError):
                    seconds = 8 * (2 ** attempt) + random.random()
            exceeds_retry_after = seconds > 65
            if attempt >= 1 and seconds > 0:
                seconds = min(65.0, max(seconds, 8 * (2 ** attempt) + random.random()))
            if response.status_code == 429 and seconds >= 10:
                seconds = min(65.0, seconds + 2.0 + random.random())
            wait_seconds = max(0.0, seconds)
            if response.status_code == 429 and on_rate_limit is not None:
                on_rate_limit(min(wait_seconds, 65.0))
            if (exceeds_retry_after or attempt == attempts - 1 or total_retry_wait + wait_seconds > max_retry_wait
                    or (response.status_code == 429 and should_abort_retry is not None and should_abort_retry())):
                response.raise_for_status()
            total_retry_wait += wait_seconds
            if before_retry is not None:
                if response.status_code != 429:
                    await asyncio.sleep(wait_seconds)
                await before_retry()
                if response.status_code == 429 and should_abort_retry is not None and should_abort_retry():
                    response.raise_for_status()
            else:
                await asyncio.sleep(wait_seconds)
        except httpx.TransportError:
            if attempt == attempts - 1:
                raise
            await asyncio.sleep(2 ** (attempt + 2))
    raise RuntimeError("Unreachable retry state")


async def _fetch_verified(client: httpx.AsyncClient, url: str, domain: str, delay: float,
                          *, semaphore: asyncio.Semaphore, label: str,
                          follow_redirects: bool | None = None,
                          headers: dict[str, str] | None = None,
                          pacer: ShopifyPacer | None = None) -> httpx.Response:
    target = urlsplit(url)
    if (target.scheme != "https" or target.hostname != domain
            or target.username or target.password or target.port not in (None, 443)):
        raise ValueError(f"Unsafe product {label} destination")
    async with semaphore:
        if pacer is not None and delay > 0:
            await pacer.wait_turn(domain, is_json_feed=False)
            resp = await fetch_listing(client, url, 0.0, follow_redirects=follow_redirects, headers=headers)
        else:
            resp = await fetch_listing(client, url, delay, follow_redirects=follow_redirects, headers=headers)
    if urlsplit(str(resp.url)).hostname != domain:
        raise ValueError(f"Product {label} redirected off source")
    return resp


async def fetch_products(store: RetailerConfig, parser: BaseParser, client: httpx.AsyncClient,
                         *, semaphore: asyncio.Semaphore, delay: float = 1.0,
                         max_pages: int = 10, outcome: dict | None = None,
                         include_product: Callable[[Product], bool] | None = None,
                         max_product_pages: int = 500,
                         pacer: ShopifyPacer | None = None) -> list[Product]:
    """Read bounded collections, preserving coverage and failure evidence."""
    if outcome is None:
        outcome = {"errors": 0, "pages": 0}
    products: list[Product] = []
    details_seen: set[str] = set()
    domain_rate_limited = False
    json_pages = 0
    verified_currencies: dict[tuple[str, str, str], str] = {}
    session_warmed = False
    active_pacer = pacer if (pacer is not None and delay > 0 and store.parser_type == "shopify") else None

    for url in store.scrape_urls:
        page = 0
        seen_pages: set[str] = set()
        collection = {"url": url, "pages": 0, "products": 0, "status": "complete"}
        outcome.setdefault("collections", []).append(collection)
        if domain_rate_limited or (active_pacer is not None and active_pacer.is_ip_throttled):
            outcome["errors"] += 1
            collection.update(status="rate_limited", http_status=429)
            continue
        if store.parser_type == "shopify" and store.verify_shopify_currency:
            market_key = _shopify_market_key(url)
            if market_key in verified_currencies:
                collection["observed_currency"] = verified_currencies[market_key]
            else:
                try:
                    async with semaphore:
                        if active_pacer is not None:
                            await active_pacer.wait_turn(store.domain, is_json_feed=False)
                            if active_pacer.is_ip_throttled:
                                collection.update(status="rate_limited", http_status=429)
                                outcome["errors"] += 1
                                domain_rate_limited = True
                                continue
                            storefront = await fetch_listing(
                                client,
                                url,
                                0.0,
                                headers=SHOPIFY_HTML_HEADERS,
                                should_abort_retry=lambda p=active_pacer: p.is_ip_throttled,
                            )
                        else:
                            storefront = await fetch_listing(client, url, delay, headers=SHOPIFY_HTML_HEADERS)
                    session_warmed = True
                    match = re.search(r"Shopify\.currency\s*=\s*(\{[^;]+?\})\s*;", storefront.text)
                    observed = json.loads(match.group(1)).get("active") if match else None
                    collection["observed_currency"] = observed
                    if observed != store.currency:
                        collection["status"] = "currency_mismatch" if observed else "currency_unknown"
                        outcome["errors"] += 1
                        continue
                    verified_currencies[market_key] = observed
                except (httpx.HTTPError, ValueError, TypeError, AttributeError) as exc:
                    collection["status"] = "currency_check_failed"
                    if isinstance(exc, httpx.HTTPStatusError):
                        collection["http_status"] = exc.response.status_code
                        if exc.response.status_code == 429:
                            domain_rate_limited = True
                            if active_pacer is not None:
                                active_pacer.note_terminal_rate_limit(store.domain)
                                active_pacer.backoff_domain(store.domain, 65.0)
                    outcome["errors"] += 1
                    continue
        elif store.parser_type == "shopify" and not session_warmed and delay > 0:
            session_warmed = True
            try:
                async with semaphore:
                    if active_pacer is not None:
                        await active_pacer.wait_turn(store.domain, is_json_feed=False)
                        if not active_pacer.is_ip_throttled:
                            await fetch_listing(client, url, 0.0, headers=SHOPIFY_HTML_HEADERS, max_attempts=1)
                    else:
                        await fetch_listing(client, url, delay, headers=SHOPIFY_HTML_HEADERS, max_attempts=1)
            except httpx.HTTPError as exc:
                log.warning("[%s] Skipping Shopify session warmup: %s", store.name, exc)

        if store.parser_type == "shopify" and hasattr(parser, "get_api_url"):
            current_url: str | None = parser.get_api_url(url, limit=store.shopify_products_limit)
            if not current_url:
                outcome["errors"] += 1
                collection["status"] = "invalid_url"
                log.warning("Could not get API URL for %s", url)
                continue
        else:
            current_url = url

        while current_url and page < max_pages:
            page += 1
            async with semaphore:
                log.info("[%s] Fetching page %d: %s", store.name, page, current_url)
                try:
                    is_json_feed = "/products.json" in current_url
                    req_headers = _shopify_json_headers(url) if is_json_feed else None
                    if active_pacer is not None:
                        await active_pacer.wait_turn(store.domain, is_json_feed=is_json_feed)
                        if active_pacer.is_ip_throttled:
                            outcome["errors"] += 1
                            collection.update(status="rate_limited", http_status=429)
                            domain_rate_limited = True
                            break
                        resp = await fetch_listing(
                            client,
                            current_url,
                            0.0,
                            headers=req_headers,
                            max_retry_wait=SHOPIFY_JSON_RETRY_WAIT_SECONDS if is_json_feed else MAX_RETRY_WAIT_SECONDS,
                            on_rate_limit=lambda wait, d=store.domain, jf=is_json_feed: active_pacer.note_rate_limit(
                                d, wait, is_json_feed=jf
                            ),
                            before_retry=lambda d=store.domain, jf=is_json_feed: active_pacer.wait_turn(
                                d, is_json_feed=jf
                            ),
                            should_abort_retry=lambda p=active_pacer: p.is_ip_throttled,
                        )
                        active_pacer.note_success(store.domain, is_json_feed=is_json_feed)
                    else:
                        listing_delay = max(delay, 6.0) if (is_json_feed and json_pages >= 1 and delay > 0) else delay
                        resp = await fetch_listing(client, current_url, listing_delay, headers=req_headers)
                    if is_json_feed:
                        json_pages += 1
                    outcome["pages"] += 1
                    collection["pages"] += 1
                except httpx.HTTPError as exc:
                    outcome["errors"] += 1
                    collection["status"] = "http_error"
                    if isinstance(exc, httpx.HTTPStatusError):
                        collection["http_status"] = exc.response.status_code
                        if exc.response.status_code == 429:
                            domain_rate_limited = True
                            if active_pacer is not None:
                                active_pacer.note_terminal_rate_limit(store.domain)
                                active_pacer.backoff_domain(store.domain, 65.0)
                    log.error("[%s] HTTP error: %s", store.name, exc)
                    break

            fingerprint = hashlib.sha256(resp.content).hexdigest()
            if fingerprint in seen_pages:
                outcome["errors"] += 1
                collection["status"] = "repeated_page"
                break
            seen_pages.add(fingerprint)
            try:
                parser.validate_listing_response(resp.text, current_url, dict(resp.headers))
                page_products = parser.parse_listing_page(resp.text, current_url)
                next_url = parser.get_next_page_url(resp.text, current_url)
                if parser.requires_product_pages:
                    resolved = []
                    for product in page_products:
                        if product.url in details_seen or (include_product and not include_product(product)):
                            continue
                        if len(details_seen) >= max_product_pages:
                            raise ValueError("Product detail page budget exhausted")
                        detail_headers = SHOPIFY_HTML_HEADERS if store.parser_type == "shopify" else None
                        detail = await _fetch_verified(client, product.url, store.domain, delay,
                                                       semaphore=semaphore, label="detail",
                                                       headers=detail_headers, pacer=active_pacer)
                        details_seen.add(product.url)
                        outcome["product_pages"] = outcome.get("product_pages", 0) + 1
                        evidence_url = parser.get_product_evidence_url(detail.text, product.url)
                        if evidence_url:
                            evidence_headers = (
                                _shopify_json_headers(product.url)
                                if store.parser_type == "shopify"
                                else None
                            )
                            evidence = await _fetch_verified(client, evidence_url, store.domain, delay,
                                                             semaphore=semaphore, label="evidence",
                                                             follow_redirects=False,
                                                             headers=evidence_headers, pacer=active_pacer)
                            outcome["evidence_requests"] = outcome.get("evidence_requests", 0) + 1
                            resolved.extend(parser.parse_product_evidence(detail.text, product.url, evidence.text))
                        else:
                            resolved.extend(parser.parse_product_page(detail.text, product.url))
                    page_products = resolved
                products.extend(page_products)
                collection["products"] += len(page_products)
                current_url = next_url
            except httpx.HTTPError as exc:
                outcome["errors"] += 1
                collection["status"] = "product_http_error"
                if isinstance(exc, httpx.HTTPStatusError):
                    collection["http_status"] = exc.response.status_code
                    if exc.response.status_code == 429:
                        domain_rate_limited = True
                        if active_pacer is not None:
                            active_pacer.note_terminal_rate_limit(store.domain)
                            active_pacer.backoff_domain(store.domain, 65.0)
                break
            except (ValueError, TypeError, KeyError, AttributeError) as exc:
                outcome["errors"] += 1
                collection["status"] = "parse_error"
                log.error("[%s] Invalid listing at %s: %s", store.name, current_url, type(exc).__name__)
                break
            if current_url and page >= max_pages:
                outcome["errors"] += 1
                collection["status"] = "page_limit"
            if current_url and page < max_pages and active_pacer is None:
                await asyncio.sleep(delay)

    return products
