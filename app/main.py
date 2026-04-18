from __future__ import annotations

import asyncio
import logging
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from .bridge import CodexFeishuBridge
from .config import load_settings


settings = load_settings()
logging.basicConfig(
    level=getattr(logging, settings.log_level, logging.INFO),
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
log = logging.getLogger("codex_feishu_bridge")

bridge = CodexFeishuBridge(settings)
app = FastAPI(title="Codex Feishu Stream Bridge", version="0.1.0")


@app.get("/health")
async def health() -> dict[str, Any]:
    return {"ok": True, "service": "codex-feishu-stream-bridge"}


@app.post("/webhook/feishu/events")
async def feishu_events(request: Request) -> JSONResponse:
    body = await request.json()

    # Feishu challenge handshake.
    if body.get("type") == "url_verification" and body.get("challenge"):
        return JSONResponse({"challenge": body["challenge"]})

    header = body.get("header") or {}
    event_type = header.get("event_type")
    if event_type != "im.message.receive_v1":
        return JSONResponse({"code": 0})

    # Process asynchronously to return quickly and avoid callback timeout.
    asyncio.create_task(asyncio.to_thread(bridge.handle_event, body))
    return JSONResponse({"code": 0})


@app.exception_handler(Exception)
async def unhandled_exception_handler(_: Request, exc: Exception) -> JSONResponse:
    log.exception("unhandled error: %s", exc)
    return JSONResponse({"code": 500, "msg": "internal error"}, status_code=500)
