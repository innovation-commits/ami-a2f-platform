"""Shared web plumbing: templates, current user, per-request DB session with role, CSRF, flash messages."""
from __future__ import annotations

import secrets
from datetime import date, datetime
from pathlib import Path
from typing import Iterator

from fastapi import Depends, HTTPException, Request
from fastapi.templating import Jinja2Templates

from a2f.auth import PERMISSIONS, can, hash_api_key
from a2f.config import APP_VERSION, get_settings
from a2f.db import DB, session, system_session

templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))


class LoginRequired(Exception):
    pass


def current_user(request: Request) -> dict | None:
    if hasattr(request.state, "user"):
        return request.state.user
    user = None
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        with system_session() as db:
            k = db.one("SELECT key_id, role FROM api_key WHERE key_hash = :h AND revoked_at IS NULL", h=hash_api_key(auth[7:].strip()))
        if k:
            user = {"user_id": k["key_id"], "role": k["role"], "display_name": f"API key {k['key_id']}", "email": None, "api": True}
    elif request.session.get("uid"):
        with system_session() as db:
            u = db.one("SELECT user_id, email, display_name, role, active, is_demo FROM app_user WHERE user_id = :u", u=request.session["uid"])
        if u and u["active"]:
            user = u
    request.state.user = user
    return user


def require_user(request: Request) -> dict:
    u = current_user(request)
    if not u:
        raise LoginRequired()
    return u


def require(cap: str):
    def dep(request: Request, user: dict = Depends(require_user)) -> dict:
        if not can(user["role"], cap):
            raise HTTPException(403, f"Your role ({user['role']}) does not allow this ({cap}).")
        return user
    return dep


def get_db(request: Request) -> Iterator[DB]:
    u = current_user(request)
    role, uid = (u["role"], u["user_id"]) if u else ("anonymous", "anonymous")
    with session(role, uid) as db:
        yield db


def csrf_token(request: Request) -> str:
    tok = request.session.get("csrf")
    if not tok:
        tok = secrets.token_urlsafe(24)
        request.session["csrf"] = tok
    return tok


async def check_csrf(request: Request) -> None:
    if request.method in ("POST", "PUT", "PATCH", "DELETE"):
        if request.headers.get("authorization", "").lower().startswith("bearer "):
            return
        form = await request.form()
        sent = form.get("csrf") or request.headers.get("x-csrf-token")
        if not sent or sent != request.session.get("csrf"):
            raise HTTPException(400, "Form expired or invalid (CSRF check). Reload the page and try again.")


def flash(request: Request, msg: str, kind: str = "ok") -> None:
    request.session.setdefault("flash", []).append({"m": msg, "k": kind})


def render(request: Request, name: str, ctx: dict | None = None, status: int = 200):
    u = current_user(request)
    flashes = request.session.pop("flash", []) if "flash" in request.session else []
    unread = 0
    if u and not u.get("api"):
        with system_session() as db:
            unread = db.scalar("SELECT count(*) FROM notification WHERE read_at IS NULL AND recipient_role IN (:r, 'all') AND created_at > now() - interval '30 days'",
                               r=u["role"]) or 0
    base = {"request": request, "user": u, "can": lambda cap: can(u["role"], cap) if u else False,
            "csrf": csrf_token(request), "flashes": flashes, "path": request.url.path, "unread": unread,
            "app_version": APP_VERSION, "env": get_settings().env, "perms": PERMISSIONS}
    base.update(ctx or {})
    return templates.TemplateResponse(request, name, base, status_code=status)


# ---------------- template filters
def money(v, cur=None):
    if v is None:
        return "…"
    v = float(v)
    s = f"{v:,.0f}"
    return f"{s} {cur}" if cur else s


def fdate(v):
    if not v:
        return "—"
    if isinstance(v, str):
        return v[:10]
    if isinstance(v, datetime):
        return v.strftime("%Y-%m-%d")
    if isinstance(v, date):
        return v.isoformat()
    return str(v)


BADGES = {
    "verified": "b-ok", "needs_verification": "b-warn", "discovered": "b-info",
    "published": "b-ok", "draft": "b-muted", "in_review": "b-info", "suspended": "b-warn", "retired": "b-muted", "superseded": "b-muted",
    "open": "b-ok", "rolling": "b-ok", "upcoming": "b-info", "closed": "b-muted", "presumed_expired": "b-warn",
    "source_unavailable": "b-bad", "unknown": "b-warn",
    "approved": "b-ok", "rejected": "b-bad", "triaged": "b-info", "duplicate": "b-muted",
    "healthy": "b-ok", "degraded": "b-warn", "failing": "b-bad", "blocked": "b-bad", "parser_drift": "b-bad", "never_run": "b-muted",
    "published_basis": "b-ok", "interpreted": "b-warn", "assumed": "b-bad",
    "info": "b-info", "warning": "b-warn", "critical": "b-bad",
    "succeeded": "b-ok", "no_change": "b-muted", "failed": "b-bad", "running": "b-info", "queued": "b-info", "dead": "b-bad",
}
LABELS = {"needs_verification": "Needs verification", "presumed_expired": "Presumed expired (verify)", "unknown": "Availability unknown",
          "source_unavailable": "Source unavailable", "rolling": "Open (rolling)", "parser_drift": "Parser drift"}


def badge(v, kind=None):
    if v is None:
        return ""
    cls = BADGES.get(f"{v}_basis" if kind == "basis" and v == "published" else v, "b-muted")
    label = LABELS.get(v, str(v).replace("_", " ").capitalize())
    from markupsafe import Markup, escape
    return Markup(f'<span class="badge {cls}">{escape(label)}</span>')


templates.env.filters.update(money=money, fdate=fdate, badge=badge)
templates.env.globals.update(LABELS=LABELS)
