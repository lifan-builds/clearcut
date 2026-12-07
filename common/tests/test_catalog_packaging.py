import importlib.util
import json
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from deal_common.catalog.storage import read_sources, save_source
from tool_deals.catalog import CATALOG

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("package_catalog", ROOT / "scripts/package_catalog.py")
packager = importlib.util.module_from_spec(spec)
spec.loader.exec_module(packager)


def snapshot(path, *, catalog="tools", timestamp=None):
    timestamp = timestamp or datetime.now(UTC).isoformat()
    product = {"name": "Fixture Table Saw", "url": "https://www.woodcraft.com/products/fixture", "brand": "Fixture",
               "category": "Workshop equipment", "format": "Not specified", "platform": "", "offers": [{
                   "variant_key": "1", "url": "https://www.woodcraft.com/products/fixture?variant=1",
                   "current_price": 500, "original_price": 1000, "size": None, "options": "", "availability": "in_stock",
                   "image_url": None, "reference_basis": "retailer_compare_at"}]}
    save_source(path, catalog, "Woodcraft", timestamp, [product], "complete", {})
    for source in CATALOG.sources:
        if source.name != "Woodcraft":
            save_source(path, catalog, source.name, timestamp, [], "complete", {})


def test_standalone_bundle_contains_only_selected_catalog_and_serves(tmp_path):
    db = tmp_path / "tools.db"
    snapshot(db, timestamp=(datetime.now(UTC) - timedelta(days=2)).isoformat())
    snapshot(db)
    output = tmp_path / "bundle"
    receipt = packager.package("tools", db, output, "https://benchdrop.example.com")
    assert receipt["matching_deals"] == 1
    bundled = {row["name"]: row for row in read_sources(output / "data/catalog.db", "tools")}
    original = {row["name"]: row for row in read_sources(db, "tools")}
    assert bundled["Woodcraft"]["products"] == original["Woodcraft"]["products"]
    assert bundled["Woodcraft"]["products"][0]["offers"][0]["history"]["previous_price"] == 500
    assert (output / "src/tool_deals/catalog.py").exists()
    assert not (output / "src/cycling_deals").exists()
    assert not list(output.rglob(".env*"))
    assert (output / "public/static/catalog.css").is_file()
    assert (output / "public/static/catalog.js").is_file()
    assert (output / "public/brand/brand.css").is_file()
    assert (output / "public/brand/img/tools-banner.jpg").is_file()
    packaged_vercel = json.loads((output / "vercel.json").read_text())
    assert packaged_vercel["rewrites"][0]["destination"] == "/api/index.py"
    assert packaged_vercel["headers"][0]["source"] == "/(static|brand)/(.*)"
    result = subprocess.run([sys.executable, "-c", """
from api.index import app
from fastapi.testclient import TestClient
client = TestClient(app)
assert 'Fixture Table Saw' in client.get('/').text
assert 'https://benchdrop.example.com/' in client.get('/sitemap.xml').text
robots_text = client.get('/robots.txt').text
assert 'User-agent: *\\nDisallow: /\\n' not in robots_text
assert 'User-agent: GPTBot\\nDisallow: /' in robots_text
home = client.get('/')
assert home.headers['X-Robots-Tag'] == 'noai, noimageai'
assert home.headers['X-Frame-Options'] == 'DENY'
assert home.headers['Permissions-Policy'] == 'camera=(), microphone=(), geolocation=()'
assert 'noindex' in client.get('/?q=Fixture').headers['X-Robots-Tag']
assert 'noai' in client.get('/?q=Fixture').headers['X-Robots-Tag']
css = client.get('/static/catalog.css')
assert css.status_code == 200
assert css.headers['Cross-Origin-Resource-Policy'] == 'same-origin'
terms = client.get('/terms')
assert terms.status_code == 200 and 'lifan-builds' in terms.text
assert client.get('/healthz').json()['catalog'] == 'tools'
import json
from pathlib import Path
assert client.get('/healthz').json()['snapshot_sha256'] == json.loads(Path('BUILD-RECEIPT.json').read_text())['snapshot_sha256']
history = client.get('/history', params={'source':'Woodcraft','product':'https://www.woodcraft.com/products/fixture','variant':'1'})
assert history.status_code == 200 and '2 observed days' in history.text
"""], cwd=output, capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("reason", ["stale", "wrong_catalog", "missing", "empty"])
def test_package_rejects_bad_snapshot_before_writing(tmp_path, reason):
    db = tmp_path / "tools.db"
    if reason != "missing":
        snapshot(db, catalog="cycling" if reason == "wrong_catalog" else "tools",
                 timestamp=(datetime.now(UTC) - timedelta(days=4)).isoformat() if reason == "stale" else None)
    if reason == "empty":
        save_source(db, "tools", "Woodcraft", datetime.now(UTC).isoformat(), [], "complete", {})
    output = tmp_path / "bundle"
    with pytest.raises(ValueError):
        packager.package("tools", db, output)
    assert not output.exists()
