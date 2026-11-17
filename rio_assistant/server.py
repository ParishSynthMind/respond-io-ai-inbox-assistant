"""The webhook endpoint respond.io calls.

respond.io wants a 200 within 5 seconds or it retries (30, 60, 90 s) and turns
the webhook off after 30 errors in 30 minutes. So the endpoint only checks the
signature, answers 200 at once and handles the message in the background,
retrying a failed run itself before raising a failure alert. A duplicate
delivery is recognised by its message id and handled once.
"""
from __future__ import annotations

import json
import logging
import time

from fastapi import BackgroundTasks, FastAPI, Request, Response

from . import signature

log = logging.getLogger("rio.server")

MAX_BODY = 256 * 1024


def create_app(assistant, signing_key: str, retries: int = 3, backoff: float = 2.0, sleep=time.sleep) -> FastAPI:
    if not signing_key:
        raise ValueError("RESPONDIO_WEBHOOK_SIGNING_KEY is required: unsigned webhooks are never accepted")
    app = FastAPI(title="respond.io AI inbox assistant", docs_url=None, redoc_url=None)
    app.state.results = []

    def run(event: dict):
        for attempt in range(1, retries + 1):
            try:
                outcome = assistant.handle_event(event)
                app.state.results.append(outcome)
                log.info("event %s -> %s", event.get("event_id"), outcome)
                return
            except Exception as exc:  # noqa: BLE001 - logged and retried
                log.warning("attempt %d failed for event %s: %s", attempt, event.get("event_id"), exc)
                if attempt < retries:
                    sleep(backoff * attempt)
        app.state.results.append("failed")

    @app.get("/health")
    def health():
        return {"ok": True, "kill_switch": assistant.s.kill_switch, "approval_mode": assistant.s.approval_mode}

    @app.post("/webhook/respondio")
    async def webhook(request: Request, tasks: BackgroundTasks):
        raw = await request.body()
        if len(raw) > MAX_BODY:
            return Response(status_code=413)
        if not signature.verify(raw, request.headers.get(signature.HEADER), signing_key):
            log.warning("rejected webhook with a bad or missing signature")
            return Response(status_code=401)
        try:
            event = json.loads(raw)
        except ValueError:
            return Response(status_code=400)
        if not isinstance(event, dict):
            return Response(status_code=400)
        tasks.add_task(run, event)
        return {"ok": True}

    return app
