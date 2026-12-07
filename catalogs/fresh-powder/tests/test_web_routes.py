"""Web route integration tests for auth, SEO, and rate limiting."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from functools import partial
from pathlib import Path

import aggregator.auth_db as auth_db_module
import aggregator.db as db_module
import aggregator.web.app as app_module
import aggregator.web.routes as routes_module
import pytest
from aggregator.models import AggregatedDeal
from aggregator.web import admin_routes, event_routes, invite_routes
from bs4 import BeautifulSoup
from deal_common.offers import VariantOffer
from fastapi.testclient import TestClient


def _make_deal(name: str = "Atomic Bent 100", store: str = "Evo") -> AggregatedDeal:
    return AggregatedDeal(
        id=None,
        store=store,
        name=name,
        url=f"https://example.com/{name.replace(' ', '-').lower()}",
        current_price=499.99,
        original_price=599.99,
        discount_pct=16.5,
        category="skis",
        sizes=None,
        length_min=None,
        length_max=None,
        scraped_at=datetime.now(UTC).replace(tzinfo=None),
    )


@pytest.fixture
def isolated_app(tmp_path, monkeypatch):
    deals_db = tmp_path / "deals.db"
    auth_db_path = tmp_path / "auth.db"

    monkeypatch.setenv("AUTH_DB_PATH", str(auth_db_path))
    monkeypatch.delenv("TURSO_URL", raising=False)
    monkeypatch.delenv("TURSO_AUTH_TOKEN", raising=False)

    async def _init_test_db():
        await db_module.init_db(deals_db)

    monkeypatch.setattr(db_module, "DB_PATH", deals_db)
    monkeypatch.setattr(app_module, "init_db", _init_test_db)
    monkeypatch.setattr(routes_module, "query_deals", partial(db_module.query_deals, db_path=deals_db))
    monkeypatch.setattr(routes_module, "get_brands", partial(db_module.get_brands, db_path=deals_db))
    monkeypatch.setattr(routes_module, "get_category_counts", partial(db_module.get_category_counts, db_path=deals_db))
    monkeypatch.setattr(routes_module, "count_with_length", partial(db_module.count_with_length, db_path=deals_db))
    monkeypatch.setattr(routes_module, "store_status", partial(db_module.store_status, db_path=deals_db))
    monkeypatch.setattr(routes_module, "refresh_status", partial(db_module.refresh_status, db_path=deals_db))

    auth_db_module._conn = None
    auth_db_module.TURSO_URL = ""
    auth_db_module.TURSO_AUTH_TOKEN = ""
    invite_routes.invite_submit_limiter.clear()
    admin_routes.admin_create_codes_limiter.clear()
    event_routes.event_post_limiter.clear()

    yield deals_db

    auth_db_module._conn = None


def test_private_mode_serves_public_landing_without_session(isolated_app, monkeypatch):
    monkeypatch.setenv("PUBLIC_MODE", "0")
    monkeypatch.setenv("SECRET_KEY", "test-secret-key-at-least-32-characters")
    monkeypatch.setattr(invite_routes, "query_deals", partial(db_module.query_deals, db_path=isolated_app))
    sample = _make_deal("Atomic Maverick 100")
    sample.current_price = 299.99
    sample.discount_pct = 50.0

    with TestClient(app_module.create_app()) as client:
        asyncio.run(db_module.upsert_deals([sample], isolated_app))
        home = client.get("/", follow_redirects=False)
        invite = client.get("/invite", follow_redirects=False)
        protected = client.get("/deals", follow_redirects=False)

    assert home.status_code == 200
    assert invite.status_code == 200
    assert "Atomic Maverick 100" in invite.text
    assert "FreshPowder" in home.text
    assert "affiliate_app_confirm.php" not in home.text
    assert protected.status_code == 302
    assert protected.headers["location"] == "/invite"


def test_private_mode_requires_secret_key(isolated_app, monkeypatch):
    monkeypatch.setenv("PUBLIC_MODE", "0")
    monkeypatch.delenv("SECRET_KEY", raising=False)

    with pytest.raises(RuntimeError, match="SECRET_KEY must be set"), TestClient(app_module.create_app()):
        pass


def test_public_mode_serves_homepage_and_public_robots(isolated_app, monkeypatch):
    monkeypatch.setenv("PUBLIC_MODE", "1")
    monkeypatch.delenv("SECRET_KEY", raising=False)
    asyncio.run(db_module.init_db(isolated_app))
    asyncio.run(db_module.upsert_deals([_make_deal()], isolated_app))

    with TestClient(app_module.create_app()) as client:
        home = client.get("/")
        robots = client.get("/robots.txt")
        terms = client.get("/terms")
        static_css = client.get("/static/field-guide.css")
        og_img = client.get("/static/img/snow-banner.jpg")
        admin = client.get("/admin/codes", follow_redirects=False)

    assert home.status_code == 200
    assert "FreshPowder" in home.text
    assert 'property="og:title"' in home.text
    assert 'href="/terms"' in home.text
    assert home.headers["X-Frame-Options"] == "DENY"
    assert home.headers["X-Robots-Tag"] == "noai, noimageai"
    assert home.headers["Permissions-Policy"] == "camera=(), microphone=(), geolocation=()"
    assert static_css.status_code == 200
    assert static_css.headers["Cross-Origin-Resource-Policy"] == "same-origin"
    assert og_img.status_code == 200
    assert "Cross-Origin-Resource-Policy" not in og_img.headers
    assert terms.status_code == 200
    assert "lifan-builds" in terms.text
    assert "automated scraping" in terms.text.lower()
    assert robots.status_code == 200
    assert "Allow: /" in robots.text
    assert "Disallow: /admin" in robots.text
    for bot in ("GPTBot", "ClaudeBot", "CCBot", "Bytespider", "FirecrawlAgent", "JinaBot", "Diffbot", "Google-Extended", "PerplexityBot", "omgili"):
        assert f"User-agent: {bot}\nDisallow: /" in robots.text
    assert admin.status_code == 302
    assert admin.headers["location"] == "/"


def test_vercel_runtime_validates_deals_db_without_migrations(isolated_app, monkeypatch):
    monkeypatch.setenv("PUBLIC_MODE", "1")
    monkeypatch.setenv("VERCEL", "1")
    monkeypatch.delenv("SECRET_KEY", raising=False)
    asyncio.run(db_module.init_db(isolated_app))

    called = {"ensure": False}

    async def _unexpected_init_db():
        raise AssertionError("init_db should not run in read-only Vercel runtime")

    async def _ensure_deals_db_ready():
        called["ensure"] = True

    monkeypatch.setattr(app_module, "init_db", _unexpected_init_db)
    monkeypatch.setattr(app_module, "ensure_deals_db_ready", _ensure_deals_db_ready)

    with TestClient(app_module.create_app()) as client:
        response = client.get("/robots.txt")

    assert response.status_code == 200
    assert called["ensure"] is True


def test_invite_submission_sets_session_cookie(isolated_app, monkeypatch):
    monkeypatch.setenv("PUBLIC_MODE", "0")
    monkeypatch.setenv("SECRET_KEY", "test-secret-key-at-least-32-characters")

    async def _redeem_code(code: str) -> bool:
        return code == "FRESH123"

    monkeypatch.setattr(invite_routes, "redeem_invite_code", _redeem_code)

    with TestClient(app_module.create_app()) as client:
        response = client.post("/invite", data={"code": "fresh123"}, follow_redirects=False)

    assert response.status_code == 302
    assert response.headers["location"] == "/"
    assert "snow_deals_session=" in response.headers["set-cookie"]


def test_mutating_routes_are_rate_limited(isolated_app, monkeypatch):
    monkeypatch.setenv("PUBLIC_MODE", "0")
    monkeypatch.setenv("SECRET_KEY", "test-secret-key-at-least-32-characters")
    monkeypatch.setattr(invite_routes, "INVITE_SUBMIT_LIMIT", 1)
    monkeypatch.setattr(event_routes, "EVENT_POST_LIMIT", 1)
    invite_routes.invite_submit_limiter.clear()
    event_routes.event_post_limiter.clear()

    with TestClient(app_module.create_app()) as client:
        first_invite = client.post("/invite", data={"code": "badcode"})
        second_invite = client.post("/invite", data={"code": "badcode"})
        first_event = client.post("/api/event", json={"event_type": "page_view"})
        second_event = client.post("/api/event", json={"event_type": "page_view"})

    assert first_invite.status_code == 200
    assert second_invite.status_code == 429
    assert "Too many invite attempts" in second_invite.text
    assert first_event.status_code == 200
    assert second_event.status_code == 429
    assert second_event.json()["error"] == "rate_limited"


def test_blank_numeric_filters_and_currency(isolated_app, monkeypatch):
    monkeypatch.setenv("PUBLIC_MODE", "1")
    asyncio.run(db_module.init_db(isolated_app))
    asyncio.run(db_module.upsert_deals([_make_deal()], isolated_app))
    with TestClient(app_module.create_app()) as client:
        response = client.get('/?min_price=&max_price=&size_min=&size_max=&currency=USD')
        assert response.status_code == 200
        assert 'Atomic Bent 100' in response.text
        assert client.get('/deals?currency=EUR').status_code == 422
        assert client.get('/deals?offset=-1').status_code == 422


def test_public_health_and_store_report_use_isolated_snapshot(isolated_app, monkeypatch):
    monkeypatch.setenv("PUBLIC_MODE", "0")
    monkeypatch.setenv("SECRET_KEY", "test-health-secret-at-least-32-characters")
    monkeypatch.setattr(routes_module, "refresh_status", partial(db_module.refresh_status, db_path=isolated_app))
    with TestClient(app_module.create_app()) as client:
        response = client.get('/healthz')
        assert response.status_code == 200
        assert response.json()['status'] == 'stale'
        assert response.headers['cache-control'] == 'no-store'
        assert client.get('/status').status_code == 200
        assert client.get('/deals', follow_redirects=False).status_code == 302


def test_waitlist_failure_is_not_reported_as_success(isolated_app, monkeypatch):
    async def broken_waitlist(email):
        raise RuntimeError('simulated outage')
    monkeypatch.setenv("PUBLIC_MODE", "1")
    monkeypatch.setattr(invite_routes, "add_to_waitlist", broken_waitlist)
    with TestClient(app_module.create_app()) as client:
        assert client.post('/waitlist', data={'email':'invalid'}).status_code == 422
        response = client.post('/waitlist', data={'email':'test@example.com'})
        assert response.status_code == 503
        assert response.json()['ok'] is False


def test_failed_snow_refresh_cannot_make_health_look_current(isolated_app, monkeypatch):
    from datetime import datetime, timedelta
    now = datetime.now(UTC).replace(tzinfo=None)
    old = (now - timedelta(hours=37)).isoformat()
    async def statuses():
        return [{"checked_at": old, "status": "ok", "deals": 10},
                {"checked_at": now.isoformat(), "status": "unavailable", "deals": 0}]
    monkeypatch.setattr(routes_module, "refresh_status", statuses)
    with TestClient(app_module.create_app()) as client:
        result = client.get('/healthz').json()
        assert result['status'] == 'stale'
        assert result['checked_at'] == old
        assert result['last_attempt_at'] == now.isoformat()


def test_public_category_seo_and_pagination(isolated_app, monkeypatch):
    monkeypatch.setenv('PUBLIC_MODE', '1')
    monkeypatch.setenv('SITE_URL', 'https://freshpowder.clifan.com')
    with TestClient(app_module.create_app()) as client:
        asyncio.run(db_module.upsert_deals([_make_deal()], db_path=isolated_app))
        home = client.get('/')
        category = client.get('/gear/skis')
        filtered = client.get('/?q=Atomic')
        assert home.status_code == category.status_code == 200
        assert 'No invite or account needed' in home.text
        assert 'Ski deals — Compare Prices &amp; Sizes' in category.text
        assert 'https://freshpowder.clifan.com/gear/skis' in category.text
        assert 'application/ld+json' in category.text
        assert 'Atomic Bent 100' in category.text
        assert 'noindex,follow' not in category.text
        assert 'noindex,follow' in filtered.text
        assert client.get('/gear/not-a-category').status_code == 404
        assert client.get('/gear/skis?page=1000').status_code == 404
        assert client.get('/admin/codes', follow_redirects=False).status_code == 302
        assert 'https://freshpowder.clifan.com/sitemap.xml' in client.get('/robots.txt').text
        assert '/gear/snowboards' in client.get('/sitemap.xml').text


def test_catalog_clothing_preference_counts_and_pagination(isolated_app, monkeypatch):
    from bs4 import BeautifulSoup
    monkeypatch.setenv('PUBLIC_MODE', '1')
    now = datetime.now(UTC).replace(tzinfo=None)
    deals = [_make_deal(f'Ski {i}') for i in range(61)]
    for category in ('jackets', 'pants', 'layers', 'helmets', 'goggles', 'accessories', 'gloves', 'boots', None):
        deal = _make_deal(f'Item {category}')
        deal.category = category
        deal.discount_pct = 80
        deal.current_price = deal.original_price * 0.2
        deals.append(deal)
    for deal in deals:
        deal.scraped_at = now
    def cards(response):
        assert response.status_code == 200
        return BeautifulSoup(response.text, 'html.parser').select('.deal-card')
    with TestClient(app_module.create_app()) as client:
        asyncio.run(db_module.upsert_deals(deals, db_path=isolated_app))
        for path in ('/', '/deals'):
            default = client.get(path)
            assert {c['data-category'] for c in cards(default)} <= {'skis', 'helmets', 'goggles'}
            assert {'helmets', 'goggles'} <= {c['data-category'] for c in cards(default)}
            assert '63 deals found' in default.text
            included = client.get(path + '?include_clothing=1')
            assert {'jackets', 'pants', 'layers', 'accessories', 'gloves', 'boots', ''} <= {c['data-category'] for c in cards(included)}
            assert '70 deals found' in included.text
            assert 'include_clothing=1&amp;offset=60' in included.text
            assert len(cards(client.get(path + '?include_clothing=1&offset=60'))) == 10
            assert len(cards(client.get(path + '?offset=60'))) == 3
            assert {c['data-category'] for c in cards(client.get(path + '?category=jackets'))} == {'jackets'}
            assert {c['data-category'] for c in cards(client.get(path + '?category=accessories'))} == {'accessories'}
        checkbox = BeautifulSoup(client.get('/?category=jackets').text, 'html.parser').select_one('[name=include_clothing]')
        assert checkbox.has_attr('checked')
        assert not BeautifulSoup(client.get('/').text, 'html.parser').select_one('[name=include_clothing]').has_attr('checked')
        # Other query consumers retain the full catalog by default.
        assert asyncio.run(db_module.query_deals(count_only=True, db_path=isolated_app)) == 70


def test_prelaunch_signup_persistence_dedup_and_removal(isolated_app, monkeypatch):
    from aggregator.web.signup_routes import signup_limiter
    signup_limiter.clear()
    monkeypatch.setenv('PUBLIC_MODE', '1')
    with TestClient(app_module.create_app()) as client:
        response = client.post('/alerts/signup', data={'email':'  TEST@example.com  '}, headers={'accept':'application/json'})
        assert response.status_code == 200
        data = response.json()
        assert 'coming soon' in data['message']
        assert response.headers['cache-control'] == 'no-store'
        token = data['removal_token']
        duplicate = client.post('/alerts/signup', data={'email':'test@example.com'}, headers={'accept':'application/json'})
        assert duplicate.json()['removal_token'] is None
        import os
        import sqlite3
        conn = sqlite3.connect(os.environ['AUTH_DB_PATH'])
        row = conn.execute('SELECT email, consent_version, removal_hash FROM deal_alert_signups').fetchone()
        assert row[0] == 'test@example.com'
        assert row[1] == 'rare-deals-prelaunch-v1'
        assert row[2] != token
        assert conn.execute('SELECT count(*) FROM waitlist').fetchone()[0] == 0
        assert client.post('/alerts/remove', data={'token':token}).status_code == 200
        assert conn.execute('SELECT count(*) FROM deal_alert_signups').fetchone()[0] == 0
        conn.close()


def test_signup_validation_storage_failure_and_no_js(isolated_app, monkeypatch):
    from aggregator.web import signup_routes
    signup_routes.signup_limiter.clear()
    monkeypatch.setenv('PUBLIC_MODE', '1')
    with TestClient(app_module.create_app()) as client:
        assert client.post('/alerts/signup', data={'email':'bad'}).status_code == 422
        assert client.post('/alerts/signup', data={'email':'test@example.com','website':'spam'}).status_code == 200
        response = client.post('/alerts/signup', data={'email':'test@example.com'})
        assert response.status_code == 200
        assert 'Your private removal link' in response.text
        def fail():
            raise RuntimeError('test database failure')
        monkeypatch.setattr(signup_routes, 'signup_db', fail)
        assert client.post('/alerts/signup', data={'email':'new@example.com'}).status_code == 503


def test_full_page_pagination_and_currency_match_results(isolated_app, monkeypatch):
    from urllib.parse import parse_qs, urlsplit

    from bs4 import BeautifulSoup
    monkeypatch.setenv('PUBLIC_MODE', '1')
    observed = []
    asyncio.run(db_module.init_db(isolated_app))

    async def fake_query(**kwargs):
        observed.append(kwargs)
        if kwargs.get('count_by_store'):
            return {'Evo': 125}
        if kwargs.get('count_only'):
            return 125
        start = kwargs.get('offset', 0)
        return [_make_deal(f'Ski {i}') for i in range(start, min(start + kwargs.get('limit', 61), 125))]

    monkeypatch.setattr(routes_module, 'query_deals', fake_query)
    with TestClient(app_module.create_app(enable_lifespan=False)) as client:
        first = BeautifulSoup(client.get('/?q=ski&max_price=99.95&sort=price_low&unrelated=private-value').text, 'html.parser')
        assert first.select_one('input[name=max_price]')['value'] == '99.95'
        assert first.select_one('select[name=currency] option[selected]')['value'] == 'USD'
        link = first.select_one('.load-more-wrap a')
        assert 'private-value' not in link['href']
        assert parse_qs(urlsplit(link['href']).query)['offset'] == ['60']
        second = BeautifulSoup(client.get(link['href']).text, 'html.parser')
        assert len(second.select('.deal-card')) == 60
        assert 'Ski 60' in second.select_one('.deal-card').text
        assert 'Previous results' in second.text
        assert any(row.get('offset') == 60 and row.get('currency') == 'USD' for row in observed)
        fragment = BeautifulSoup(client.get(link['hx-get']).text, 'html.parser')
        assert 'offset=120' in fragment.select_one('.load-more-wrap a')['href']


def test_browser_errors_are_pages_and_api_errors_remain_json(isolated_app, monkeypatch):
    monkeypatch.setenv('PUBLIC_MODE', '1')
    with TestClient(app_module.create_app(enable_lifespan=False)) as client:
        missing = client.get('/not-a-page', headers={'Accept': 'text/html'})
        assert missing.status_code == 404
        assert 'Browse all deals' in missing.text
        invalid = client.get('/?min_price=invalid', headers={'Accept': 'text/html'})
        assert invalid.status_code == 422
        assert 'Check your filters' in invalid.text
        assert client.get('/?min_price=200&max_price=100').status_code == 422
        assert client.get('/?size_min=180&size_max=160').status_code == 422
        assert client.get('/api/not-a-route').headers['content-type'].startswith('application/json')


def test_signup_html_errors_and_removal_failure_are_recoverable(isolated_app, monkeypatch):
    from aggregator.web import signup_routes
    monkeypatch.setenv('PUBLIC_MODE', '1')
    with TestClient(app_module.create_app(enable_lifespan=False)) as client:
        invalid = client.post('/alerts/signup', data={'email': 'invalid'}, headers={'Accept': 'text/html'})
        assert invalid.status_code == 422
        assert 'Please enter a valid email address.' in invalid.text
        assert 'Try again' in invalid.text
        assert invalid.headers['cache-control'] == 'no-store'
        invalid_code = client.post('/alerts/remove', data={'token': 'invalid'}, headers={'Accept': 'text/html'})
        assert invalid_code.status_code == 422
        assert 'complete private code' in invalid_code.text

        def unavailable():
            raise RuntimeError('test storage failure')

        monkeypatch.setattr(signup_routes, 'signup_db', unavailable)
        failed = client.post('/alerts/remove', data={'token': 'a' * 43}, headers={'Accept': 'text/html'})
        assert failed.status_code == 503
        assert 'We could not remove your signup' in failed.text
        assert failed.headers['cache-control'] == 'no-store'


def test_retailer_counts_follow_filters_and_refresh_with_htmx(isolated_app, monkeypatch):
    monkeypatch.setenv('PUBLIC_MODE', '1')
    monkeypatch.setenv('ADMIN_KEY', 'offline-only-test-admin')
    now = datetime.now(UTC).replace(tzinfo=None)
    evo = _make_deal('Atomic Evo Skis', 'Evo')
    competing = _make_deal('Atomic Competing Skis', 'Backcountry')
    jacket = _make_deal('Atomic Shell Jacket', 'Evo')
    jacket.category = 'jackets'
    children = _make_deal('Atomic Kids Skis', 'Evo')
    for deal in [evo, competing, jacket, children]:
        deal.scraped_at = now
    evo.offers = [
        VariantOffer(variant_key='m', size='M', options='M', current_price=200,
                     original_price=1000, availability='in_stock', url=evo.url + '?variant=m'),
        VariantOffer(variant_key='s', size='S', options='S', current_price=800,
                     original_price=1000, availability='in_stock', url=evo.url + '?variant=s'),
    ]
    competing.offers = [
        VariantOffer(variant_key='s', size='S', options='S', current_price=300,
                     original_price=1000, availability='in_stock', url=competing.url + '?variant=s'),
    ]

    def options(response):
        soup = BeautifulSoup(response.text, 'html.parser')
        select = soup.select_one('select[name=store]')
        assert select is not None
        return select, {o['value']: o.get_text() for o in select.select('option[value]')}

    with TestClient(app_module.create_app()) as client:
        asyncio.run(db_module.upsert_deals([evo, competing, jacket, children], isolated_app))
        response = client.get('/?store=Evo')
        assert response.status_code == 200
        select, labels = options(response)
        assert select.get('id') == 'store-filter'
        assert labels['Evo'] == 'Evo (1)'
        assert labels['Backcountry'] == 'Backcountry (1)'
        assert select.select_one('option[selected]')['value'] == 'Evo'
        _, labels = options(client.get('/?store=Evo&include_clothing=1'))
        assert labels['Evo'] == 'Evo (2)'

        filters = {'store': 'Evo', 'size': 'S', 'min_discount': 40}
        for route in ['/', '/deals']:
            response = client.get(route, params=filters, headers={'HX-Request': 'true'})
            select, labels = options(response)
            assert labels['Evo'] == 'Evo (0)'
            assert labels['Backcountry'] == 'Backcountry (1)'
            assert select.select_one('option[selected]')['value'] == 'Evo'
            if route == '/deals':
                # Rebuild the select as a whole: inserting selected options one
                # by one can leave the browser's live selection on another store.
                assert select['hx-swap-oob'] == 'outerHTML:#store-filter'
                assert select['id'] == 'store-filter'
                assert 'hidden' not in select.attrs
        more = client.get('/deals', params={**filters, 'offset': 48})
        assert BeautifulSoup(more.text, 'html.parser').select_one('select[name=store]') is None
        assert 'outerHTML:#store-filter' not in more.text

        unknown = '<img src=x onerror=alert(1)>'
        response = client.get('/', params={'store': unknown})
        select, labels = options(response)
        assert labels[unknown] == unknown + ' (0)'
        assert select.select_one('option[selected]')['value'] == unknown
        assert select.select_one('img') is None
        fragment = client.get('/deals', params={'store': unknown})
        select, labels = options(fragment)
        assert labels[unknown] == unknown + ' (0)'
        assert select.select_one('option[selected]')['value'] == unknown
        assert select['hx-swap-oob'] == 'outerHTML:#store-filter'
        assert select.select_one('img') is None


def test_dropped_sort_and_new_low_badge_render(isolated_app, monkeypatch):
    from datetime import timedelta

    monkeypatch.setenv("PUBLIC_MODE", "1")
    monkeypatch.delenv("SECRET_KEY", raising=False)
    asyncio.run(db_module.init_db(isolated_app))
    now = datetime.now(UTC).replace(tzinfo=None)
    for age, price in [(10, 560.0), (1, 540.0), (0, 499.99)]:
        deal = _make_deal()
        deal.current_price, deal.scraped_at = price, now - timedelta(days=age)
        asyncio.run(db_module.upsert_deals([deal], isolated_app))
    other = _make_deal("Völkl Mantra 102")
    other.scraped_at = now
    asyncio.run(db_module.upsert_deals([other], isolated_app))

    with TestClient(app_module.create_app()) as client:
        page = BeautifulSoup(client.get("/", params={"sort": "dropped"}).text, "html.parser")

    assert page.select_one("select[name=sort] option[selected]")["value"] == "dropped"
    first = page.select_one("#deal-grid article")
    assert "Atomic Bent 100" in first.get_text()
    assert first.select_one(".price-drop").get_text(" ", strip=True) == "New low Down $40.01 since last check"
    assert len(page.select(".price-drop")) == 1


def test_cdn_cache_headers_on_public_html_htmx_and_excluded_routes(isolated_app, monkeypatch):
    monkeypatch.setenv("PUBLIC_MODE", "1")
    monkeypatch.setenv("ADMIN_KEY", "test-admin-secret")
    monkeypatch.delenv("SECRET_KEY", raising=False)
    asyncio.run(db_module.init_db(isolated_app))
    asyncio.run(db_module.upsert_deals([_make_deal()], isolated_app))

    expected = "public, s-maxage=86400, stale-while-revalidate=3600"
    with TestClient(app_module.create_app()) as client:
        for path in ("/", "/deals", "/alerts", "/guides", "/products", "/status", "/privacy"):
            resp = client.get(path)
            assert resp.status_code == 200
            assert resp.headers.get("CDN-Cache-Control") == expected, path

        for excluded in ("/healthz", "/alerts/remove", "/alerts/unsubscribe?email=a@b.com&sig=bad"):
            resp = client.get(excluded)
            assert "CDN-Cache-Control" not in resp.headers, excluded

        admin_redirect = client.get("/admin/codes", follow_redirects=False)
        assert "CDN-Cache-Control" not in admin_redirect.headers
        admin_login = client.post("/admin/login", data={"admin_key": "test-admin-secret"}, follow_redirects=False)
        assert admin_login.status_code == 303
        admin_ok = client.get("/admin/codes")
        assert admin_ok.status_code == 200
        assert "CDN-Cache-Control" not in admin_ok.headers
        admin_home = client.get("/")
        assert "CDN-Cache-Control" not in admin_home.headers

    monkeypatch.setenv("PUBLIC_MODE", "0")
    monkeypatch.setenv("SECRET_KEY", "test-secret-key-at-least-32-characters")
    with TestClient(app_module.create_app()) as private_client:
        assert "CDN-Cache-Control" not in private_client.get("/").headers
        assert "CDN-Cache-Control" not in private_client.get("/invite").headers


def test_stale_empty_unfiltered_and_empty_load_more_are_never_edge_cached(isolated_app, monkeypatch):
    monkeypatch.setenv("PUBLIC_MODE", "1")
    monkeypatch.delenv("SECRET_KEY", raising=False)
    asyncio.run(db_module.init_db(isolated_app))

    with TestClient(app_module.create_app()) as client:
        stale_home = client.get("/")
        assert stale_home.status_code == 200
        assert stale_home.headers.get("Cache-Control") == "no-store"
        assert "CDN-Cache-Control" not in stale_home.headers

        stale_deals = client.get("/deals", headers={"HX-Request": "true"})
        assert stale_deals.status_code == 200
        assert stale_deals.headers.get("Cache-Control") == "no-store"
        assert "CDN-Cache-Control" not in stale_deals.headers

        empty_more = client.get("/deals?offset=60", headers={"HX-Request": "true"})
        assert empty_more.status_code == 200
        assert empty_more.headers.get("Cache-Control") == "no-store"
        assert "CDN-Cache-Control" not in empty_more.headers

    # With >60 fresh deals, /deals?offset=60 returns the next batch and IS edge-cacheable.
    now = datetime.now(UTC).replace(tzinfo=None)
    deals = []
    for i in range(65):
        deal = _make_deal(f"Test Ski {i}")
        deal.scraped_at = now
        deals.append(deal)
    asyncio.run(db_module.upsert_deals(deals, isolated_app))
    with TestClient(app_module.create_app()) as client:
        page2 = client.get("/deals?offset=60", headers={"HX-Request": "true"})
        assert page2.status_code == 200
        assert len(BeautifulSoup(page2.text, "html.parser").select("article.deal-card")) == 5
        assert page2.headers.get("CDN-Cache-Control") == "public, s-maxage=86400, stale-while-revalidate=3600"

        # /deals applies the same default USD currency rule as / for price sorting.
        price_sorted = client.get("/deals?sort=price_low", headers={"HX-Request": "true"})
        assert price_sorted.status_code == 200
        assert "65 deals found" in price_sorted.text


def test_freshpowder_desktop_header_wraps_world_dock_before_1280px():
    css_path = Path(__file__).resolve().parents[1] / "src/aggregator/web/static/field-guide.css"
    css = css_path.read_text()
    assert "@media (max-width: 1420px)" in css
    assert "white-space: nowrap;" in css



def test_homepage_has_no_focusable_link_inside_visually_hidden_heading(isolated_app, monkeypatch):
    monkeypatch.setenv("PUBLIC_MODE", "1")
    monkeypatch.delenv("SECRET_KEY", raising=False)
    asyncio.run(db_module.init_db(isolated_app))
    asyncio.run(db_module.upsert_deals([_make_deal()], isolated_app))

    with TestClient(app_module.create_app()) as client:
        soup = BeautifulSoup(client.get("/").text, "html.parser")

    hidden_heading = soup.select_one("#catalog-heading.visually-hidden")
    assert hidden_heading is not None
    assert hidden_heading.select("a, button, input, select, textarea") == []
    assert soup.select_one('footer a[href="/status"]') is not None
