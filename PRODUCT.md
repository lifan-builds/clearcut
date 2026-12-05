# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Users

Enthusiast and specialist gear shoppers hunting genuine deep clearance on high-ticket equipment in their exact size or spec—skiers/snowboarders, road/gravel/mountain cyclists, woodworkers/tradespeople, campers, and watersports athletes.

## Product Purpose

Clearcut is the multi-catalog specialist deal engine and front door powering five vertical equipment indexes: **FreshPowder** (snow), **Big Ring** (cycling), **Bench Drop** (tools), **Highline** (camp), and **Tideline** (watersports). Visitors choose their vertical from the front-door gallery and browse deep markdowns without fake MSRPs, out-of-stock bait sizes, or low-ticket accessory clutter.

## Positioning

Unlike generic coupon sites or retailer sale grids that rank by commission or advertise "60% off" on a single XXS or spare part, Clearcut binds sale price, compare-at reference, size/package, stock status, and purchase URL to the exact same purchasable variant before filtering, counting, or ranking strictly by unrounded percentage off.

## Operating Context

Shoppers move from the Clearcut front door (`clearcut.clifan.com` / `clifan.com/clearcut/`)—where search is intentionally omitted in favor of tactile visual destination cards—into their chosen vertical storefront (`freshpowder`, `bigring`, `benchdrop`, `highline`, `tideline` on `*.clifan.com`), all sharing one visual architecture adapted per terrain.

## Capabilities and Constraints

- Read-only FastAPI + Jinja2/HTMX serving backed by validated SQLite snapshots via Render Docker + Cloudflare Worker edge cache; zero runtime scraping or database mutation.
- Staggered daily refresh workflows with a 36-hour freshness window; stale sources leave browsing automatically.
- Strict self-hosted CSP (`default-src 'self'`; all fonts, styles, scripts, and bespoke visual plates self-hosted).

## Brand Commitments

- Umbrella identity **Clearcut** across all five vertical storefronts (`FreshPowder`, `Big Ring`, `Bench Drop`, `Highline`, `Tideline`), sharing one architectural rhythm while tuning palette and bespoke text-free plates per terrain.

## Evidence on Hand

- Configured specialist retailer feeds across `catalogs/*`, offline verification suite (`scripts/check.py`), public store-health/source-coverage pages (`/status`, `/sources`), and 45-day observed variant price history.

## Product Principles

1. **Discount truth before persuasion:** Unrounded percentage off leads every ranking; commissions, reviews, and imagery never reorder deals.
2. **One variant, one truth:** Price, reference, size, stock status, and outbound link always belong to the exact same purchasable variant.
3. **Choose the world first, filter inside:** Keep the front door uncluttered so visitors choose a gear world before filtering.
4. **One architecture, terrain atmospheres:** Share structural grammar across storefronts while adapting palette and bespoke art to each vertical.
