"""Shared HTTP security headers and crawler-policy helpers for Clearcut apps."""

from __future__ import annotations

from pathlib import PurePosixPath

from fastapi import Request, Response

PERMISSIONS_POLICY = "camera=(), microphone=(), geolocation=()"
AI_ROBOTS_DIRECTIVE = "noai, noimageai"

BLOCKED_SCRAPER_USER_AGENTS: tuple[str, ...] = (
    "GPTBot",
    "ClaudeBot",
    "CCBot",
    "Bytespider",
    "FirecrawlAgent",
    "JinaBot",
    "Diffbot",
    "Google-Extended",
    "PerplexityBot",
    "omgili",
)

_SOCIAL_PREVIEW_PATHS = frozenset({"/static/img/snow-banner.jpg"})
_STATIC_CORP_PREFIXES = ("/static/", "/portal-static/")


def is_social_preview_image(path: str) -> bool:
    """Return True when path is an OG/social preview image that must remain cross-origin."""
    if path in _SOCIAL_PREVIEW_PATHS:
        return True
    name = PurePosixPath(path).name.lower()
    return name.startswith(("og-", "og.", "social-preview"))


def apply_security_headers(
    request: Request,
    response: Response,
    *,
    csp: str | None = None,
    noindex: bool = False,
) -> None:
    """Apply baseline response-hardening headers across Clearcut web apps."""
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Permissions-Policy"] = PERMISSIONS_POLICY
    if csp is not None:
        response.headers.setdefault("Content-Security-Policy", csp)

    if noindex:
        response.headers["X-Robots-Tag"] = f"noindex, nofollow, {AI_ROBOTS_DIRECTIVE}"
    else:
        existing = response.headers.get("X-Robots-Tag", "").strip()
        if not existing:
            response.headers["X-Robots-Tag"] = AI_ROBOTS_DIRECTIVE
        elif "noai" not in existing.lower():
            response.headers["X-Robots-Tag"] = f"{existing}, {AI_ROBOTS_DIRECTIVE}"

    path = request.url.path
    if path.startswith(_STATIC_CORP_PREFIXES) and not is_social_preview_image(path):
        response.headers["Cross-Origin-Resource-Policy"] = "same-origin"


def render_robots_txt(default_rules: str, *, sitemap_url: str | None = None) -> str:
    """Render robots.txt with explicit Disallow blocks for AI training and clone scrapers."""
    sections = [default_rules.strip()]
    sections.extend(f"User-agent: {agent}\nDisallow: /" for agent in BLOCKED_SCRAPER_USER_AGENTS)
    if sitemap_url:
        sections.append(f"Sitemap: {sitemap_url}")
    return "\n\n".join(sections) + "\n"
