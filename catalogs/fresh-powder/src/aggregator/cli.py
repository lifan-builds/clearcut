"""Click CLI for the deal aggregator."""

from __future__ import annotations

import asyncio
import json
import logging
import os
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from pathlib import Path

import click
from deal_common.offers import VariantOffer
from rich.console import Console
from rich.table import Table

from aggregator.auth_db import create_invite_codes, init_auth_db, list_invite_codes
from aggregator.config import STORES, StoreConfig
from aggregator.db import (
    init_db,
    query_deals,
    save_scrape_run,
    store_status,
    upsert_deals,
    upsert_reviews,
)
from aggregator.models import AggregatedDeal
from aggregator.scraper import (
    build_scrape_report,
    protect_partial_snapshots,
    scrape_all,
    select_shard_stores,
    store_shards,
)
from aggregator.wordlist import generate_readable_code

console = Console()


def _print_scrape_report(deals: list, stores=None) -> None:
    """Render a compact scrape quality report for CI logs."""
    report = build_scrape_report(deals, stores)
    table = Table(title="Scrape Quality", show_lines=False)
    table.add_column("Store", style="cyan")
    table.add_column("Deals", justify="right")
    table.add_column("No Cat", justify="right")
    table.add_column("No Img", justify="right")
    table.add_column("No Sizes", justify="right")
    table.add_column("No Length", justify="right")

    for summary in sorted(report.store_summaries, key=lambda s: (s.deals == 0, s.deals, s.store)):
        style = "red" if summary.deals == 0 else None
        table.add_row(
            summary.store,
            str(summary.deals),
            str(summary.missing_category),
            str(summary.missing_image),
            str(summary.missing_sizes),
            str(summary.missing_lengths),
            style=style,
        )

    console.print(table)
    console.print(
        "[bold]Totals:[/bold] "
        f"{report.total_deals} deals across {report.stores_with_deals}/{report.configured_stores} stores; "
        f"missing category={report.missing_category}, image={report.missing_image}, "
        f"sizes={report.missing_sizes}, lengths={report.missing_lengths}."
    )
    console.print(
        f"Variant evidence: {report.variant_offers} offers on {report.deals_with_variants} products; "
        f"{report.confirmed_size_deals}/{report.total_deals} products have a size reported in stock. "
        "This measures feed coverage, not merchant checkout accuracy."
    )
    if report.zero_count_stores:
        console.print("[red]Zero-count stores:[/red] " + ", ".join(report.zero_count_stores))


def _append_step_summary(deals: list, quality, outcomes: dict, withheld: list[str]) -> None:
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not summary_path:
        return
    partial = [name for name, result in outcomes.items() if result.get("errors")]
    with Path(summary_path).open("a", encoding="utf-8") as summary:
        summary.write(
            f"## Scrape quality\n{len(deals)} unique deals across {quality.stores_with_deals}/{quality.configured_stores} stores.\n\n"
            f"Unavailable: {', '.join(quality.zero_count_stores) or 'none'}.\n\n"
            f"Incomplete collections: {', '.join(partial) or 'none'}.\n\n"
            f"Retained previous snapshot without changing its age: {', '.join(withheld) or 'none'}.\n"
        )
    if partial or quality.zero_count_stores:
        console.print("::warning::Some retailer collections are incomplete; see scrape quality report.")


@click.group()
@click.option("--verbose", "-v", is_flag=True, help="Enable verbose logging.")
def cli(verbose: bool) -> None:
    """snow-deals aggregator — scrape and rank ski/snowboard deals."""
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.WARNING,
        format="%(levelname)s %(name)s: %(message)s",
    )


def _serialize_deal(deal: AggregatedDeal) -> dict:
    data = asdict(deal)
    data["scraped_at"] = deal.scraped_at.isoformat()
    return data


def _deserialize_deal(data: dict) -> AggregatedDeal:
    payload = dict(data)
    payload["scraped_at"] = datetime.fromisoformat(payload["scraped_at"])
    payload["offers"] = [VariantOffer(**offer) for offer in payload.get("offers", ())]
    return AggregatedDeal(**payload)


async def _finalize_refresh(
    selected: list[StoreConfig],
    deals: list[AggregatedDeal],
    outcomes: dict,
    *,
    min_stores: int,
    report: str | None,
) -> None:
    await init_db()
    selected_names = {s.name for s in selected}
    cutoff = datetime.now(UTC).replace(tzinfo=None) - timedelta(hours=72)
    previous_counts = {
        row["store"]: row["deal_count"] for row in await store_status()
        if row["store"] in selected_names and
        (not row.get("last_scraped") or datetime.fromisoformat(row["last_scraped"]) >= cutoff)
    }
    previous = sum(previous_counts.values())
    console.print(f"[dim]Scraped {len(deals)} deals total.[/dim]")
    _print_scrape_report(deals, selected)

    quality = build_scrape_report(deals, selected)
    publish_deals, withheld = protect_partial_snapshots(deals, previous_counts, outcomes)
    checked_at = datetime.now(UTC).replace(tzinfo=None).isoformat()
    payload = {**asdict(quality), "checked_at": checked_at, "outcomes": outcomes,
               "withheld_stores": withheld, "published_deals": len(publish_deals),
               "publish_candidate_quality": asdict(build_scrape_report(publish_deals, selected))}
    if report:
        Path(report).write_text(json.dumps(payload, indent=2))
    if quality.stores_with_deals < min_stores or not deals:
        raise click.ClickException(f"Only {quality.stores_with_deals} stores returned deals; snapshot not published.")
    if previous and len(deals) < previous * 0.5:
        raise click.ClickException("Deal count fell by more than 50%; snapshot not published.")
    if quality.missing_category / len(deals) > 0.10:
        raise click.ClickException("More than 10% of deals are uncategorized; snapshot not published.")
    if len({d.store for d in publish_deals}) < min_stores:
        raise click.ClickException("Too few reliable store snapshots after partial-source checks; snapshot not published.")
    count = await upsert_deals(publish_deals)
    await save_scrape_run(quality, outcomes, checked_at)
    from aggregator.reviews import compute_and_store_deal_reviews
    await compute_and_store_deal_reviews()
    _append_step_summary(deals, quality, outcomes, withheld)
    console.print(f"[green]Saved {count} deals to database.[/green]")


@cli.command()
@click.option("--delay", "-d", type=float, default=1.0, help="Delay between requests.")
@click.option("--max-pages", type=int, default=25, help="Max pages per store.")
@click.option("--min-stores", type=int, default=1, help="Minimum stores with deals before publishing.")
@click.option("--report", type=click.Path(), default=None, help="Write machine-readable quality report.")
@click.option("--store", "store_names", multiple=True, type=click.Choice([s.name for s in STORES]), help="Refresh only these retailers; repeat for multiple stores.")
def refresh(delay: float, max_pages: int, min_stores: int, report: str | None, store_names: tuple[str, ...]) -> None:
    """Scrape all stores and update the database."""
    async def _run() -> None:
        selected = [s for s in STORES if not store_names or s.name in store_names]
        outcomes: dict = {}
        with console.status("[bold cyan]Scraping all stores...", spinner="dots"):
            deals = await scrape_all(stores=selected, delay=delay, max_pages=max_pages, outcomes=outcomes)
        await _finalize_refresh(selected, deals, outcomes, min_stores=min_stores, report=report)

    asyncio.run(_run())


@cli.command("scrape-shard")
@click.option("--shard", type=click.Choice(list(store_shards())), required=True, help="Shard name to scrape.")
@click.option("--delay", "-d", type=float, default=2.0, help="Delay between requests.")
@click.option("--max-pages", type=int, default=50, help="Max pages per store.")
@click.option("--output", type=click.Path(path_type=Path), required=True, help="JSON path for shard deals and outcomes.")
def scrape_shard(shard: str, delay: float, max_pages: int, output: Path) -> None:
    """Scrape one store shard into a JSON artifact for later merged publication."""
    async def _run() -> None:
        selected = select_shard_stores(shard)
        outcomes: dict = {}
        with console.status(f"[bold cyan]Scraping shard {shard}...", spinner="dots"):
            deals = await scrape_all(stores=selected, delay=delay, max_pages=max_pages, outcomes=outcomes)
        _print_scrape_report(deals, selected)
        output.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "shard": shard,
            "stores": [s.name for s in selected],
            "deals": [_serialize_deal(d) for d in deals],
            "outcomes": outcomes,
        }
        output.write_text(json.dumps(payload), encoding="utf-8")

    asyncio.run(_run())


def _is_clean_outcome(result: dict | None) -> bool:
    if not result or result.get("errors"):
        return False
    collections = result.get("collections")
    return bool(collections) and all(c.get("status") == "complete" for c in collections)


def _incomplete_shopify_stores(shard_files: tuple[Path, ...]) -> list[str]:
    shopify_names = [s.name for s in STORES if s.parser_type == "shopify"]
    best: dict[str, dict] = {}
    for path in shard_files:
        payload = json.loads(path.read_text(encoding="utf-8"))
        for store_name, result in (payload.get("outcomes") or {}).items():
            if store_name not in best or _is_clean_outcome(result):
                best[store_name] = result
    return [name for name in shopify_names if not _is_clean_outcome(best.get(name))]


@cli.command("scrape-retry")
@click.argument("shard_files", nargs=-1, type=click.Path(path_type=Path, exists=True))
@click.option("--slot", type=click.IntRange(1, 4), default=1, help="1-based retry slice index.")
@click.option("--slots", type=click.IntRange(1, 4), default=2, help="Total retry slices.")
@click.option("--delay", "-d", type=float, default=2.0, help="Delay between requests.")
@click.option("--max-pages", type=int, default=50, help="Max pages per store.")
@click.option("--output", type=click.Path(path_type=Path), required=True, help="JSON path for retry shard deals and outcomes.")
def scrape_retry(
    shard_files: tuple[Path, ...],
    slot: int,
    slots: int,
    delay: float,
    max_pages: int,
    output: Path,
) -> None:
    """Retry incomplete Shopify stores from prior shards on a fresh runner."""
    failed_names = _incomplete_shopify_stores(shard_files)
    selected_names = {name for idx, name in enumerate(failed_names) if idx % slots == slot - 1}
    selected = [s for s in STORES if s.name in selected_names]

    async def _run() -> None:
        outcomes: dict = {}
        deals: list[AggregatedDeal] = []
        if selected:
            with console.status(f"[bold cyan]Retrying {len(selected)} Shopify stores (slot {slot}/{slots})...", spinner="dots"):
                deals = await scrape_all(stores=selected, delay=delay, max_pages=max_pages, outcomes=outcomes)
            _print_scrape_report(deals, selected)
        else:
            console.print(f"[green]No incomplete Shopify stores to retry in slot {slot}/{slots}.[/green]")
        output.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "shard": f"shopify-retry-{slot}",
            "stores": [s.name for s in selected],
            "deals": [_serialize_deal(d) for d in deals],
            "outcomes": outcomes,
        }
        output.write_text(json.dumps(payload), encoding="utf-8")

    asyncio.run(_run())


@cli.command("publish-shards")
@click.argument("shard_files", nargs=-1, type=click.Path(path_type=Path, exists=True))
@click.option("--min-stores", type=int, default=20, help="Minimum stores with deals before publishing.")
@click.option("--report", type=click.Path(), default=None, help="Write machine-readable quality report.")
def publish_shards(shard_files: tuple[Path, ...], min_stores: int, report: str | None) -> None:
    """Validate and publish merged shard artifacts into the database."""
    if not shard_files:
        raise click.ClickException("No shard artifacts provided; snapshot not published.")

    best_rank: dict[str, tuple[int, int, int]] = {}
    best_deals_by_store: dict[str, list[AggregatedDeal]] = {}
    outcomes: dict = {}
    for path in shard_files:
        payload = json.loads(path.read_text(encoding="utf-8"))
        file_deals: dict[str, list[AggregatedDeal]] = {}
        for raw in payload.get("deals", ()):
            deal = _deserialize_deal(raw)
            file_deals.setdefault(deal.store, []).append(deal)
        for store_name, result in (payload.get("outcomes") or {}).items():
            store_deals = file_deals.get(store_name, [])
            rank = (1 if _is_clean_outcome(result) else 0, len(store_deals), int(result.get("pages") or 0))
            if store_name not in best_rank or rank >= best_rank[store_name]:
                best_rank[store_name] = rank
                outcomes[store_name] = result
                best_deals_by_store[store_name] = store_deals
    for store in STORES:
        outcomes.setdefault(store.name, {"errors": 1, "pages": 0, "missing_shard": True})

    deals_by_url: dict[str, AggregatedDeal] = {}
    for store in STORES:
        for deal in best_deals_by_store.get(store.name, ()):
            deals_by_url[deal.url] = deal

    asyncio.run(_finalize_refresh(STORES, list(deals_by_url.values()), outcomes, min_stores=min_stores, report=report))


def _reviews_to_rows(reviews: list) -> list[dict]:
    """Convert ReviewData list to dicts for DB upsert."""
    now = datetime.now(UTC).replace(tzinfo=None).isoformat()
    return [
        {
            "product_name": r.product_name,
            "brand": r.brand,
            "score": r.score,
            "award": r.award,
            "review_url": r.url,
            "category": r.category,
            "scraped_at": now,
        }
        for r in reviews
    ]


@cli.command()
@click.option("--delay", "-d", type=float, default=2.0, help="Delay between requests.")
@click.option("--source", type=click.Choice(["ogl", "tgr", "all"]), default="all",
              help="Review source: ogl (OutdoorGearLab), tgr (The Good Ride), or all.")
@click.option("--max-reviews", type=int, default=None,
              help="Max reviews to scrape (TGR only, for testing).")
def fetch_reviews(delay: float, source: str, max_reviews: int | None) -> None:
    """Scrape product review scores from review sites."""
    from aggregator.reviews import (
        compute_and_store_deal_reviews,
        scrape_reviews,
        scrape_tgr_reviews,
    )

    async def _run() -> None:
        await init_db()
        total = 0

        if source in ("ogl", "all"):
            with console.status("[bold cyan]Scraping OutdoorGearLab reviews...", spinner="dots"):
                reviews = await scrape_reviews(delay=delay)
            console.print(f"[dim]OGL: scraped {len(reviews)} reviews.[/dim]")
            if reviews:
                count = await upsert_reviews(_reviews_to_rows(reviews))
                total += count
                console.print(f"[green]OGL: saved {count} reviews.[/green]")

        if source in ("tgr", "all"):
            with console.status("[bold cyan]Scraping The Good Ride reviews...", spinner="dots"):
                reviews = await scrape_tgr_reviews(delay=delay, max_reviews=max_reviews)
            console.print(f"[dim]TGR: scraped {len(reviews)} reviews.[/dim]")
            if reviews:
                count = await upsert_reviews(_reviews_to_rows(reviews))
                total += count
                console.print(f"[green]TGR: saved {count} reviews.[/green]")

        console.print(f"[bold green]Total: {total} reviews saved to database.[/bold green]")

        with console.status("[bold cyan]Computing review matches...", spinner="dots"):
            matched = await compute_and_store_deal_reviews()
        console.print(f"[green]Matched {matched} deals to reviews.[/green]")

    asyncio.run(_run())


@cli.command("generate-codes")
@click.argument("count", type=int, default=10)
def generate_codes(count: int) -> None:
    """Generate invite codes. Usage: snow-deals-agg generate-codes 10"""
    codes = [generate_readable_code() for _ in range(count)]

    async def _run() -> None:
        await init_auth_db()
        created = await create_invite_codes(codes)
        console.print(f"[green]Created {created} invite codes:[/green]")
        for code in codes:
            console.print(f"  [bold cyan]{code}[/bold cyan]")

    asyncio.run(_run())


@cli.command("add-code")
@click.argument("code", type=str)
@click.option("--max-uses", "-n", type=int, default=5, help="Max uses for this code.")
def add_code(code: str, max_uses: int) -> None:
    """Add a custom invite code. Usage: snow-deals-agg add-code FRESHPOWDER2026 -n 100"""
    async def _run() -> None:
        await init_auth_db()
        created = await create_invite_codes([code.strip().upper()], max_uses=max_uses)
        if created:
            console.print(f"[green]Created code [bold cyan]{code.upper()}[/bold cyan] with {max_uses} uses.[/green]")
        else:
            console.print(f"[yellow]Code {code.upper()} already exists.[/yellow]")

    asyncio.run(_run())


@cli.command("list-codes")
def list_codes_cmd() -> None:
    """List all invite codes and their usage."""
    async def _run() -> None:
        await init_auth_db()
        codes = await list_invite_codes()
        if not codes:
            console.print("[yellow]No invite codes found.[/yellow]")
            return
        table = Table(title="Invite Codes", show_lines=True)
        table.add_column("Code", style="bold cyan")
        table.add_column("Uses", justify="center")
        table.add_column("Max", justify="center")
        table.add_column("Created", style="dim")
        for c in codes:
            uses = f"{c['use_count']}/{c['max_uses']}"
            table.add_row(c["code"], uses, str(c["max_uses"]), c["created_at"][:16])
        console.print(table)

    asyncio.run(_run())


@cli.command()
@click.option("--category", "-c", default=None, help="Filter by category.")
@click.option("--store", "-s", default=None, help="Filter by store name.")
@click.option("--min-discount", "-m", type=float, default=0, help="Minimum discount %%.")
@click.option("--limit", "-l", type=int, default=50, help="Max results.")
def deals(category: str | None, store: str | None, min_discount: float, limit: int) -> None:
    """Query deals from the database."""
    async def _run() -> None:
        await init_db()
        results = await query_deals(
            category=category, store=store, min_discount=min_discount, limit=limit
        )

        if not results:
            console.print("[yellow]No deals found matching criteria.[/yellow]")
            return

        table = Table(title=f"Top Deals — {len(results)} results", show_lines=True)
        table.add_column("#", style="dim", width=4, justify="right")
        table.add_column("Discount", style="bold green", justify="right", width=10)
        table.add_column("Product", style="white", max_width=50)
        table.add_column("Store", style="cyan", width=20)
        table.add_column("Price", justify="right", width=10)
        table.add_column("Category", style="dim", width=12)

        for i, d in enumerate(results, 1):
            table.add_row(
                str(i),
                f"{d.discount_pct:.0f}%",
                d.name,
                d.store,
                f"${d.current_price:,.2f}",
                d.category or "—",
            )

        console.print(table)

    asyncio.run(_run())


@cli.command("build-feeds")
@click.option("--database", type=click.Path(path_type=Path), default=None, help="Deals SQLite snapshot path.")
@click.option("--output", type=click.Path(path_type=Path), required=True, help="Output directory for static feeds.")
@click.option("--public-url", default=None, help="Canonical public site URL.")
def build_feeds_cmd(database: Path | None, output: Path, public_url: str | None) -> None:
    """Generate static size-filtered RSS and JSON price-drop feeds."""
    from aggregator.db import DB_PATH
    from aggregator.feeds import build_freshpowder_feeds
    from aggregator.web.seo import site_url

    manifest = build_freshpowder_feeds(
        database or DB_PATH,
        output,
        public_url=public_url or site_url(),
    )
    click.echo(json.dumps(manifest, indent=2))
