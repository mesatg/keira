from datetime import date
from typing import Callable

from fastapi import BackgroundTasks, FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import PlainTextResponse

from keira import approval
from keira.config import Settings
from keira.whatsapp import parse_webhook, verify_signature


def create_app(settings: Settings, *, wa, run_regen: Callable[[date], None]) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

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

    @app.post("/webhook")
    async def webhook(request: Request, background: BackgroundTasks) -> dict:
        raw = await request.body()
        if not verify_signature(settings.meta_app_secret, raw, request.headers.get("X-Hub-Signature-256")):
            raise HTTPException(status_code=403)
        try:
            payload = await request.json()
        except ValueError:
            return {"ok": True}
        for msg in parse_webhook(payload):
            if not settings.wa_to or msg.from_number != settings.wa_to:
                continue
            regen_day = approval.handle_incoming(settings.data_dir, wa, msg.kind, msg.value)
            if regen_day is not None:
                background.add_task(run_regen, regen_day)
        return {"ok": True}

    return app
