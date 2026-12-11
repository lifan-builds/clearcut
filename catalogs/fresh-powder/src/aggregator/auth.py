"""Authentication helpers and middleware for public/invite-gated access."""

from __future__ import annotations

import os
import secrets
import time

import jwt
from fastapi import Request, Response
from fastapi.responses import RedirectResponse

from aggregator.config import env_flag

SESSION_COOKIE = "snow_deals_session"
SESSION_MAX_AGE_SECONDS = 365 * 86_400

PUBLIC_PATHS = {"/healthz", "/status", "/invite", "/waitlist", "/static", "/admin", "/api/event", "/robots.txt", "/terms"}


def is_public_mode() -> bool:
    return env_flag("PUBLIC_MODE", default=True)


def get_admin_key() -> str:
    return os.environ.get("ADMIN_KEY", "")


def get_secret_key(required: bool = True) -> str:
    secret = os.environ.get("SECRET_KEY", "").strip()
    if secret:
        return secret
    if required and not is_public_mode():
        raise RuntimeError(
            "SECRET_KEY must be set when PUBLIC_MODE is disabled."
        )
    return ""


def auth_redirect_path() -> str:
    return "/" if is_public_mode() else "/invite"


def ensure_auth_config() -> None:
    get_secret_key(required=not is_public_mode())


def _is_public(path: str) -> bool:
    if path == "/":
        return True
    return any(path.startswith(p) for p in PUBLIC_PATHS)


def create_session_token(invite_code: str) -> str:
    secret_key = get_secret_key()
    issued_at = int(time.time())
    payload = {
        "sub": invite_code,
        "iat": issued_at,
        "exp": issued_at + SESSION_MAX_AGE_SECONDS,
    }
    return jwt.encode(payload, secret_key, algorithm="HS256")


def verify_session_token(token: str) -> str | None:
    try:
        payload = jwt.decode(token, get_secret_key(), algorithms=["HS256"], options={"require": ["exp"]})
        return payload.get("sub")
    except (RuntimeError, jwt.InvalidTokenError):
        return None


async def require_invite(request: Request) -> str | None:
    """Check if the request has a valid session.

    Returns "admin" for admin users, the invite code for JWT sessions, or None.
    """
    admin_key = get_admin_key()
    cookie_key = request.cookies.get("admin_key") or ""
    if admin_key and secrets.compare_digest(cookie_key.encode("utf-8"), admin_key.encode("utf-8")):
        return "admin"

    token = request.cookies.get(SESSION_COOKIE)
    if token:
        invite_code = verify_session_token(token)
        if invite_code:
            return invite_code
    return None


def set_session_cookie(request: Request, response: Response, name: str, value: str) -> None:
    forwarded_proto = request.headers.get("x-forwarded-proto", "").split(",")[0].strip().lower()
    response.set_cookie(
        name, value, max_age=SESSION_MAX_AGE_SECONDS, httponly=True,
        secure=request.url.scheme == "https" or forwarded_proto == "https",
        samesite="lax",
    )


async def auth_middleware(request: Request, call_next):
    if is_public_mode() or _is_public(request.url.path) or await require_invite(request):
        return await call_next(request)
    return RedirectResponse(url=auth_redirect_path(), status_code=302)
