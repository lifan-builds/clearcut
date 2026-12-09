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
    @click.option("--allow-incomplete", is_flag=True, help="Write the report even below the completion threshold.")
    @click.option("--retry-from", type=click.Path(path_type=Path, exists=True), help="Retry incomplete or missing sources from a prior JSON report.")
    def refresh_command(database, max_pages, delay, allow_incomplete, retry_from):
        """Fetch configured public sources. Incomplete sources retain previous data."""
        max_429_domains = 3 if allow_incomplete else None
        if retry_from is None:
            reports = asyncio.run(refresh(catalog, database, max_pages=max_pages, delay=delay,
                                          max_rate_limited_domains=max_429_domains))
        else:
            prior = json.loads(retry_from.read_text(encoding="utf-8"))
            by_name = {row["source"]: row for row in prior if row["status"] == "complete"}
            incomplete_names = {source.name for source in catalog.sources} - by_name.keys()
            if incomplete_names:
                retried = asyncio.run(refresh(catalog, database, max_pages=max_pages, delay=delay,
                                              source_names=incomplete_names,
                                              max_rate_limited_domains=max_429_domains))
                by_name.update((row["source"], row) for row in retried)
            reports = [by_name[source.name] for source in catalog.sources]
        click.echo(json.dumps(reports, indent=2))
        complete = sum(row["status"] == "complete" for row in reports)
        required = max(1, int(len(catalog.sources) * 0.6))
        if not allow_incomplete and complete < required:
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
