from __future__ import annotations

import json
import logging
import threading
from typing import Any, Callable

import lark_oapi as lark
from lark_oapi.api.im.v1 import P2ImMessageReceiveV1

from .bridge import CodexFeishuBridge
from .config import Settings, load_settings


def _resolve_ws_domain(domain: str) -> str:
    normalized = (domain or "").strip().lower()
    if normalized == "lark":
        return "https://open.larksuite.com"
    if normalized == "feishu" or not normalized:
        return "https://open.feishu.cn"
    if normalized.startswith("http://") or normalized.startswith("https://"):
        return normalized.rstrip("/").removesuffix("/open-apis")
    return "https://open.feishu.cn"


def event_to_payload(event: P2ImMessageReceiveV1) -> dict[str, Any]:
    return json.loads(lark.JSON.marshal(event))


def build_message_handler(bridge: CodexFeishuBridge) -> Callable[[P2ImMessageReceiveV1], None]:
    def _handle_message(data: P2ImMessageReceiveV1) -> None:
        payload = event_to_payload(data)
        logging.getLogger("codex_feishu_bridge").info(
            "longconn dispatch: event_type=%s message_id=%s",
            ((payload.get("header") or {}).get("event_type")),
            (((payload.get("event") or {}).get("message") or {}).get("message_id")),
        )
        worker = threading.Thread(target=bridge.handle_event, args=(payload,), daemon=True)
        worker.start()

    return _handle_message


def build_ignored_event_handler(event_name: str) -> Callable[[Any], None]:
    def _handle_ignored_event(_: Any) -> None:
        logging.getLogger("codex_feishu_bridge").debug("ignored longconn event: %s", event_name)

    return _handle_ignored_event


def build_event_handler(bridge: CodexFeishuBridge, settings: Settings) -> lark.EventDispatcherHandler:
    return (
        lark.EventDispatcherHandler.builder("", "", level=lark.LogLevel[settings.log_level])
        .register_p2_im_message_receive_v1(build_message_handler(bridge))
        .register_p2_im_chat_access_event_bot_p2p_chat_entered_v1(
            build_ignored_event_handler("im.chat.access_event.bot_p2p_chat_entered_v1")
        )
        .register_p2_im_message_reaction_created_v1(
            build_ignored_event_handler("im.message.reaction.created_v1")
        )
        .build()
    )


def run() -> None:
    settings = load_settings()
    logging.basicConfig(
        level=getattr(logging, settings.log_level, logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    bridge = CodexFeishuBridge(settings)
    client = lark.ws.Client(
        app_id=settings.feishu_app_id,
        app_secret=settings.feishu_app_secret,
        log_level=lark.LogLevel[settings.log_level],
        event_handler=build_event_handler(bridge, settings),
        domain=_resolve_ws_domain(settings.feishu_domain),
    )
    logging.getLogger("codex_feishu_bridge").info("starting Feishu long-connection client")
    client.start()


if __name__ == "__main__":
    run()
