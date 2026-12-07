import asyncio
import json
from pathlib import Path

import click
import uvicorn

from deal_common.catalog.definition import Catalog
from deal_common.catalog.feeds import build_catalog_feeds
from deal_common.catalog.refresh import refresh
from deal_common.catalog.storage import read_sources
from deal_common.catalog.web import create_app


def catalog_cli(catalog: Catalog):
    @click.group()
    def cli():
        """Refresh a catalog snapshot or serve its storefront."""

    @cli.command("refresh")
    @click.option("--database", type=click.Path(path_type=Path), required=True)
    @click.option("--max-pages", type=click.IntRange(1, 30), default=30, show_default=True)
    @click.option("--delay", type=click.FloatRange(min=0.0, max=30.0), default=1.5, show_default=True)
    def refresh_command(database, max_pages, delay):
        """Fetch configured public sources. Incomplete sources retain previous data."""
        reports = asyncio.run(refresh(catalog, database, max_pages=max_pages, delay=delay))
        click.echo(json.dumps(reports, indent=2))
        complete = sum(row["status"] == "complete" for row in reports)
        required = max(1, int(len(catalog.sources) * 0.6))
        if complete < required:
            raise click.ClickException(f"Only {complete}/{len(catalog.sources)} sources completed; refresh aborted.")

    @cli.command("build-feeds")
    @click.option("--database", type=click.Path(path_type=Path), required=True)
    @click.option("--output", type=click.Path(path_type=Path), required=True)
    @click.option("--public-url", default=None)
    def build_feeds_command(database, output, public_url):
        """Generate static size/platform-filtered RSS and JSON price-drop feeds."""
        manifest = build_catalog_feeds(catalog, read_sources(database, catalog.slug), output, public_url=public_url)
        click.echo(json.dumps(manifest, indent=2))

    @cli.command()
    @click.option("--database", type=click.Path(path_type=Path), required=True)
    @click.option("--feeds-dir", type=click.Path(path_type=Path), default=None)
    @click.option("--host", default="127.0.0.1")
    @click.option("--port", type=click.IntRange(1, 65535), default=8000)
    def serve(database, feeds_dir, host, port):
        """Serve this catalog read-only. A missing snapshot shows an honest empty state."""
        uvicorn.run(create_app(catalog, database, feeds_dir=feeds_dir), host=host, port=port)

    return cli
