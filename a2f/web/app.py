"""FastAPI application factory. Run: uvicorn a2f.web.app:app"""
from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware

from a2f.config import APP_VERSION, get_settings
from a2f.governance.workflow import Forbidden, WorkflowError
from a2f.web.core import LoginRequired, flash, render


def create_app() -> FastAPI:
    s = get_settings()
    app = FastAPI(title="AMI A2F Intelligence & Matching Platform", version=APP_VERSION,
                  docs_url="/api/docs", openapi_url="/api/v1/openapi.json", redoc_url=None)
    app.add_middleware(SessionMiddleware, secret_key=s.secret_key, session_cookie="a2f_session", same_site="lax",
                       https_only=s.secure_cookies, max_age=8 * 3600)
    app.mount("/static", StaticFiles(directory=str(Path(__file__).parent / "static")), name="static")

    from a2f.api.v1 import router as api
    from a2f.web.routes_admin import router as admin
    from a2f.web.routes_catalogue import router as catalogue
    from a2f.web.routes_editor import router as editor_routes
    from a2f.web.routes_changes import router as changes_routes
    from a2f.web.routes_work import router as work
    app.include_router(work)
    app.include_router(catalogue)
    app.include_router(admin)
    app.include_router(editor_routes)
    app.include_router(changes_routes)
    app.include_router(api)

    def is_api(request: Request) -> bool:
        return request.url.path.startswith("/api/")

    @app.exception_handler(LoginRequired)
    async def _login(request: Request, exc):
        if is_api(request):
            return JSONResponse({"detail": "authentication required"}, 401)
        from urllib.parse import quote
        nxt = request.url.path + (f"?{request.url.query}" if request.url.query else "")
        return RedirectResponse(f"/login?next={quote(nxt, safe='')}", 303)

    @app.exception_handler(Forbidden)
    async def _forbidden(request: Request, exc):
        if is_api(request):
            return JSONResponse({"detail": str(exc)}, 403)
        return render(request, "error.html", {"code": 403, "message": str(exc)}, 403)

    @app.exception_handler(WorkflowError)
    async def _workflow(request: Request, exc):
        if is_api(request):
            return JSONResponse({"detail": str(exc)}, 409)
        flash(request, f"Not done: {exc}", "err")
        return RedirectResponse(request.headers.get("referer") or "/", 303)

    @app.exception_handler(HTTPException)
    async def _http(request: Request, exc: HTTPException):
        if is_api(request):
            return JSONResponse({"detail": exc.detail}, exc.status_code)
        return render(request, "error.html", {"code": exc.status_code, "message": exc.detail}, exc.status_code)

    @app.get("/healthz", include_in_schema=False)
    def healthz():
        from a2f.bootstrap import STATE
        from a2f.db import system_session
        boot = {k: v for k, v in STATE.items() if k in ("status", "error")}
        try:
            with system_session() as db:
                q = db.one("SELECT count(*) FILTER (WHERE status = 'queued' AND run_after < now() - interval '15 minutes') AS late, "
                           "max(finished_at) AS last_job FROM job")
        except Exception as e:  # noqa: BLE001
            return JSONResponse({"status": "db_unavailable", "version": APP_VERSION, "bootstrap": boot,
                                 "error": e.__class__.__name__}, 503)
        return {"status": "ok", "version": APP_VERSION, "bootstrap": boot, "late_jobs": q["late"],
                "last_job_finished": str(q["last_job"])}

    @app.get("/internal/cron/tick", include_in_schema=False)
    def cron_tick(request: Request):
        """Called by Vercel Cron (Authorization: Bearer $CRON_SECRET). Replaces the long-running worker on serverless hosts:
        schedules due source checks and sweeps, then runs queued jobs within a time budget."""
        import hmac
        import os
        import time
        secret = os.environ.get("CRON_SECRET", "")
        sent = request.headers.get("authorization", "")
        if len(secret) < 16 or not hmac.compare_digest(sent, f"Bearer {secret}"):
            return JSONResponse({"detail": "unauthorized"}, 401)
        from a2f.db import system_session
        from a2f.jobs import queue
        from a2f.jobs.worker import run_pending
        start = time.monotonic()
        with system_session() as db:
            scheduled = queue.schedule_due(db)
        done = run_pending(f"vercel-cron:{os.environ.get('VERCEL_REGION', 'local')}", time_budget_seconds=240)
        return {"scheduled": scheduled, "ran": len(done), "statuses": [d["status"] for d in done],
                "seconds": round(time.monotonic() - start, 1)}

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        if s.auto_bootstrap:
            from a2f.bootstrap import ensure_bootstrapped, needs_bootstrap
            if needs_bootstrap():
                from starlette.concurrency import run_in_threadpool
                await run_in_threadpool(ensure_bootstrapped)
        resp = await call_next(request)
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("X-Frame-Options", "DENY")
        resp.headers.setdefault("Referrer-Policy", "same-origin")
        if not request.url.path.startswith("/api/docs"):
            resp.headers.setdefault("Content-Security-Policy", "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; script-src 'self'")
        return resp

    return app


app = create_app()
