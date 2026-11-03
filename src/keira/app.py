import json
import logging
import secrets
from contextlib import asynccontextmanager
from datetime import date, datetime, timezone
from typing import Callable

from fastapi import BackgroundTasks, Depends, FastAPI, Header, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, PlainTextResponse

from keira import approval, jobs
from keira.config import Settings
from keira.publisher import media_path
from keira.whatsapp import parse_webhook, verify_signature

log = logging.getLogger(__name__)


def create_app(
    settings: Settings,
    *,
    wa,
    run_regen: Callable[[date], None],
    ig=None,
    run_day: Callable[[date], object] | None = None,
    scheduler=None,
) -> FastAPI:
    """scheduler (a started-in-lifespan APScheduler) is optional; tests leave it out."""

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if scheduler is not None:
            scheduler.start()
        try:
            yield
        finally:
            if scheduler is not None:
                scheduler.shutdown(wait=False)

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.state.scheduler = scheduler
    deps = jobs.Deps(wa=wa, ig=ig, run_day=run_day, run_regen=run_regen)

    def require_admin(authorization: str | None = Header(None)) -> None:
        expected = settings.admin_token
        scheme, _, given = (authorization or "").partition(" ")
        if not expected or scheme.lower() != "bearer" or not secrets.compare_digest(given, expected):
            raise HTTPException(status_code=403)

    @app.get("/health")
    def health() -> dict:
        return {"ok": True}

    @app.get("/webhook")
    def verify(
        mode: str = Query("", alias="hub.mode"),
        token: str = Query("", alias="hub.verify_token"),
        challenge: str = Query("", alias="hub.challenge"),
    ) -> Response:
        if mode == "subscribe" and settings.wa_verify_token and token == settings.wa_verify_token:
            return PlainTextResponse(challenge)
        raise HTTPException(status_code=403)

    async def raw_body(request: Request) -> bytes:
        return await request.body()

    @app.post("/webhook")
    def webhook(
        background: BackgroundTasks,
        raw: bytes = Depends(raw_body),
        signature: str | None = Header(None, alias="X-Hub-Signature-256"),
    ) -> dict:
        if not verify_signature(settings.meta_app_secret, raw, signature):
            raise HTTPException(status_code=403)
        try:
            for regen_day in approval.flush_expired(settings.data_dir):
                background.add_task(run_regen, regen_day)
        except Exception:
            log.exception("expired regeneration flush failed")
        try:
            messages = parse_webhook(json.loads(raw))
        except Exception:
            log.exception("webhook parsing failed")
            return {"ok": True}
        for msg in messages:
            if not settings.wa_to or msg.from_number != settings.wa_to:
                continue
            try:
                regen_day = approval.handle_incoming(settings.data_dir, wa, msg.kind, msg.value)
            except Exception:
                log.exception("webhook message handling failed")
                continue
            if regen_day is not None:
                background.add_task(run_regen, regen_day)
        return {"ok": True}

    @app.get("/media/{token}")
    def media(token: str) -> FileResponse:
        path = media_path(settings.data_dir, token)
        if path is None:
            raise HTTPException(status_code=404)
        return FileResponse(path, media_type="image/png")

    @app.post("/admin/run/{job}", dependencies=[Depends(require_admin)])
    def admin_run(job: str, background: BackgroundTasks) -> dict:
        if job not in jobs.JOB_NAMES:
            raise HTTPException(status_code=404)
        needs = {"produce": deps.run_day, "publish": deps.ig, "refresh_ig_token": deps.ig}
        if job in needs and needs[job] is None:
            raise HTTPException(status_code=503, detail="job not configured")
        background.add_task(jobs.run_job, job, settings, deps, datetime.now(timezone.utc))
        return {"ok": True, "job": job}

    return app
