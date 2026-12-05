# Design System — Clearcut Editions

## Visual Direction

Clearcut uses an **Expedition Monograph & Panoramic Field Portfolio** language across its front-door gallery (`common/deal_common/portal/`) and all specialist equipment storefronts (`FreshPowder`, `Big Ring`, `Bench Drop`, `Highline`, `Tideline`). One shared structural grammar—translucent top World Dock, rounded panoramic art plates, unified command consoles, and spacious gallery deal cards—adapts its palette and atmosphere to each terrain:

- **Front Door (`Clearcut`):** Ambient shifting ground with a horizontal scroll-snap gallery reel, subtle scroll parallax, and zero premature search/form clutter.
- **Snow (`FreshPowder`):** Glacier daylight (`#ecf2f8`), midnight-glacier ink (`#0b1b2b`), alpine cobalt (`#0f52b3`), ski-patrol vermilion (`#cf3619`) for `50%+` markdowns.
- **Cycling (`Big Ring`):** Limestone-tarmac (`#eff3ec`), racing-spruce ink (`#0e241b`), peloton chartreuse (`#cef255`).
- **Tools (`Bench Drop`):** Brushed shop-steel (`#eceff2`), cast-iron ink (`#17191c`), anodized machinist amber (`#ffad42`).

## Typography, Motion & Assets

- **Typography:** Self-hosted `Instrument Serif` for display/mastheads and variable `Manrope` with `tabular-nums` for prices, discount stamps, counts, and observation tables.
- **Motion:** Single spring curve (`cubic-bezier(0.22, 1, 0.36, 1)`) with full `prefers-reduced-motion: reduce` support.
- **Assets:** Repository-owned, text-free 2D hand-painted anime cel/gouache plates with embedded generation provenance (self-hosted under strict CSP).
- **Navigation:** Single top-right header pill search across all vertical storefronts, with post-search category pills and a collapsible `Filters & size` drawer directly above results.
