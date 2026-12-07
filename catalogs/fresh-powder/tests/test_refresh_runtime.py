"""Offline checks for optional browser setup in targeted snow refreshes."""

import importlib.util
from pathlib import Path

import pytest
from aggregator.config import STORES, StoreConfig

ROOT = Path(__file__).resolve().parents[3]
SPEC = importlib.util.spec_from_file_location('snow_refresh_runtime', ROOT / 'scripts/snow_refresh_runtime.py')
runtime = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(runtime)


@pytest.mark.parametrize(('selection', 'expected'), [
    ('The Circle Whistler', False),
    ('Aspen Ski and Board', False),
    ('The Circle Whistler,Aspen Ski and Board', False),
    ('Evo', False),
    ('Backcountry', True),
    ('The Circle Whistler,Backcountry', True),
    ('', True),
    ('Unknown retailer', True),
    ('The Circle Whistler,Unknown retailer', True),
    ('The Circle Whistler,', True),
    (',The Circle Whistler', True),
    ('The Circle Whistler,,Aspen Ski and Board', True),
    (',', True),
    (' ', True),
    (' The Circle Whistler', True),
    ('The Circle Whistler\nBackcountry', True),
])
def test_browser_requirement_uses_actual_configured_selection(selection, expected):
    assert runtime.browser_required(selection, STORES) is expected


@pytest.mark.parametrize('store', STORES, ids=lambda store: store.name)
def test_each_configured_retailer_uses_its_browser_flag(store):
    assert runtime.browser_required(store.name, STORES) is store.use_browser


def test_browser_requirement_follows_registry_changes():
    store = StoreConfig('Changing retailer', 'example.test', use_browser=False)
    assert runtime.browser_required(store.name, [store]) is False
    store.use_browser = True
    assert runtime.browser_required(store.name, [store]) is True


def test_runtime_appends_boolean_workflow_output(monkeypatch, tmp_path, capsys):
    output = tmp_path / 'github-output'
    output.write_text('existing=value\n')
    monkeypatch.setenv('GITHUB_OUTPUT', str(output))
    monkeypatch.setenv('REFRESH_STORES', 'The Circle Whistler')

    runtime.main()

    assert output.read_text() == 'existing=value\nbrowser_required=false\n'
    assert capsys.readouterr().out == ''


def test_runtime_without_selection_keeps_browser_setup(monkeypatch, tmp_path):
    output = tmp_path / 'github-output'
    monkeypatch.setenv('GITHUB_OUTPUT', str(output))
    monkeypatch.delenv('REFRESH_STORES', raising=False)

    runtime.main()

    assert output.read_text() == 'browser_required=true\n'


def test_runtime_prints_boolean_when_workflow_output_is_absent(monkeypatch, capsys):
    monkeypatch.delenv('GITHUB_OUTPUT', raising=False)
    monkeypatch.setenv('REFRESH_STORES', 'The Circle Whistler')

    runtime.main()

    assert capsys.readouterr().out == 'browser_required=false\n'


def test_workflow_consumes_runtime_output_without_interpolating_shell_input():
    workflow = (ROOT / '.github/workflows/scrape.yml').read_text()
    decision = workflow.split('      - name: Determine scraper runtime\n')[1].split('      - name: Install Playwright Chromium\n')[0]
    install = workflow.split('      - name: Install Playwright Chromium\n')[1].split('      - name: Run scraper\n')[0]

    assert '        id: scraper-runtime\n' in decision
    assert '          REFRESH_STORES: ${{ inputs.stores }}\n' in decision
    assert '        run: python scripts/snow_refresh_runtime.py\n' in decision
    assert "        if: steps.scraper-runtime.outputs.browser_required == 'true'\n" in install
    assert '        run: playwright install chromium --with-deps\n' in install


def test_store_shards_partition_registry_and_bound_shopify_load():
    from aggregator.scraper import (
        SHOPIFY_CONCURRENCY,
        select_shard_stores,
        store_shards,
    )
    from deal_common.catalog.refresh import DEFAULT_CONCURRENCY

    shards = store_shards(STORES)
    assert list(shards) == ['non-shopify', 'shopify-1', 'shopify-2', 'shopify-3', 'shopify-4']
    assert all(s.parser_type != 'shopify' for s in shards['non-shopify'])
    for name in ('shopify-1', 'shopify-2', 'shopify-3', 'shopify-4'):
        assert all(s.parser_type == 'shopify' for s in shards[name])
        assert sum(len(s.scrape_urls) for s in shards[name]) <= 25
    all_names = [s.name for group in shards.values() for s in group]
    assert len(all_names) == len(STORES)
    assert set(all_names) == {s.name for s in STORES}
    assert select_shard_stores('shopify-1') == shards['shopify-1']
    with pytest.raises(ValueError, match='Unknown shard'):
        select_shard_stores('shopify-99')
    # Bounded concurrency prevents 16+ Shopify stores from starving STORE_TIMEOUT_SECONDS behind ShopifyPacer.
    assert 1 <= SHOPIFY_CONCURRENCY <= 8
    assert 1 <= DEFAULT_CONCURRENCY <= 8


def test_scrape_workflow_shards_shopify_sequentially():
    workflow = (ROOT / '.github/workflows/scrape.yml').read_text()
    shopify_block = workflow.split('  scrape-shopify:\n')[1].split('  retry-shopify:\n')[0]
    retry_block = workflow.split('  retry-shopify:\n')[1].split('  publish:\n')[0]
    assert 'max-parallel: 1' in shopify_block
    assert 'shard: [shopify-1, shopify-2, shopify-3, shopify-4]' in shopify_block
    assert 'playwright install' not in shopify_block
    assert 'max-parallel: 1' in retry_block
    assert 'snow-deals-agg scrape-retry' in retry_block


def test_scrape_shard_retry_and_publish_shards_roundtrip(monkeypatch, tmp_path):
    import json
    from datetime import UTC, datetime
    from functools import partial

    from aggregator import cli as cli_mod
    from aggregator import db as db_mod
    from aggregator.models import AggregatedDeal
    from aggregator.reviews import compute_and_store_deal_reviews
    from click.testing import CliRunner
    from deal_common.offers import VariantOffer

    db_path = tmp_path / 'deals.db'
    monkeypatch.setattr(cli_mod, 'init_db', partial(db_mod.init_db, db_path))
    monkeypatch.setattr(cli_mod, 'store_status', partial(db_mod.store_status, db_path))
    monkeypatch.setattr(cli_mod, 'upsert_deals', partial(db_mod.upsert_deals, db_path=db_path))
    monkeypatch.setattr(cli_mod, 'save_scrape_run', partial(db_mod.save_scrape_run, db_path=db_path))
    monkeypatch.setattr('aggregator.reviews.compute_and_store_deal_reviews', partial(compute_and_store_deal_reviews, db_path))

    now = datetime.now(UTC).replace(tzinfo=None)
    failed_once = {s.name for s in cli_mod.select_shard_stores('shopify-2')}
    retried_seen: list[str] = []

    async def fake_scrape_all(*, stores=None, delay=1.0, max_pages=10, outcomes=None):
        deals = []
        for idx, store in enumerate(stores or ()):
            if store.name in failed_once:
                failed_once.remove(store.name)
                if outcomes is not None:
                    outcomes[store.name] = {
                        'errors': 1,
                        'pages': 1,
                        'collections': [{'url': store.scrape_urls[0], 'pages': 1, 'products': 1, 'status': 'http_error', 'http_status': 429}],
                    }
                deals.append(AggregatedDeal(
                    id=None, store=store.name, name=f'Partial Ski {idx}',
                    url=f'https://{store.domain}/products/partial-{idx}',
                    current_price=500.0, original_price=800.0, discount_pct=37.5,
                    category='skis', sizes='180cm', length_min=180, length_max=180,
                    scraped_at=now, currency=store.currency,
                ))
                continue
            retried_seen.append(store.name)
            if outcomes is not None:
                outcomes[store.name] = {
                    'errors': 0,
                    'pages': 1,
                    'collections': [{'url': store.scrape_urls[0], 'pages': 1, 'products': 1, 'status': 'complete'}],
                }
            deals.append(AggregatedDeal(
                id=None,
                store=store.name,
                name=f'Atomic Bent 100 {idx}',
                url=f'https://{store.domain}/products/bent-{idx}',
                current_price=400.0,
                original_price=800.0,
                discount_pct=50.0,
                category='skis',
                sizes='180cm',
                length_min=180,
                length_max=180,
                scraped_at=now,
                currency=store.currency,
                offers=[VariantOffer(
                    variant_key=f'v-{idx}',
                    url=f'https://{store.domain}/products/bent-{idx}?variant=v-{idx}',
                    current_price=400.0,
                    original_price=800.0,
                    size='180cm',
                    options='180cm',
                    availability='in_stock',
                )],
            ))
        return deals

    monkeypatch.setattr(cli_mod, 'scrape_all', fake_scrape_all)

    runner = CliRunner()
    shard_paths = []
    shopify_paths = []
    for shard_name in ('non-shopify', 'shopify-1', 'shopify-2', 'shopify-3', 'shopify-4'):
        out = tmp_path / f'shard-{shard_name}.json'
        res = runner.invoke(cli_mod.cli, ['scrape-shard', '--shard', shard_name, '--output', str(out)])
        assert res.exit_code == 0, res.output
        shard_paths.append(str(out))
        if shard_name.startswith('shopify-'):
            shopify_paths.append(str(out))

    # Retry only recovers the failed shopify-2 stores split deterministically across 2 slots.
    retried_seen.clear()
    retry_paths = []
    for slot in (1, 2):
        retry_out = tmp_path / f'shard-shopify-retry-{slot}.json'
        res = runner.invoke(cli_mod.cli, [
            'scrape-retry', '--slot', str(slot), '--slots', '2', '--output', str(retry_out), *shopify_paths,
        ])
        assert res.exit_code == 0, res.output
        retry_paths.append(str(retry_out))
    expected_retried = {s.name for s in cli_mod.select_shard_stores('shopify-2')}
    assert set(retried_seen) == expected_retried

    # Clean retry outcomes replace failed shopify-2 partial deals cleanly.
    report_path = tmp_path / 'scrape-report.json'
    res = runner.invoke(cli_mod.cli, [
        'publish-shards', '--min-stores', '20', '--report', str(report_path), *shard_paths, *retry_paths,
    ])
    assert res.exit_code == 0, res.output
    report = json.loads(report_path.read_text())
    assert report['configured_stores'] == len(STORES)
    assert report['stores_with_deals'] == len(STORES)
    assert report['withheld_stores'] == []
    assert report['published_deals'] == len(STORES)
