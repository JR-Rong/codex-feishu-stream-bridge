from __future__ import annotations

import json
import logging
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from .config import Settings
from .feishu import CardKitStreamingSession, FeishuAPI, PatchStreamingSession
from .openai_stream import OpenAIResponsesStreamer, Usage


@dataclass
class IncomingMessage:
    message_id: str
    chat_id: str
    chat_type: str
    message_type: str
    text: str
    sender_open_id: str
    sender_type: str
    mentioned: bool


class CodexFeishuBridge:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.log = logging.getLogger("codex_feishu_bridge")
        self.feishu = FeishuAPI(settings)
        self.streamer = OpenAIResponsesStreamer(settings)
        self._recent_message_ids: dict[str, float] = {}
        self._recent_lock = threading.Lock()

    def _is_duplicate(self, message_id: str) -> bool:
        now = time.time()
        with self._recent_lock:
            # Keep only recent entries (10 min)
            expire_before = now - 600
            stale = [mid for mid, ts in self._recent_message_ids.items() if ts < expire_before]
            for mid in stale:
                self._recent_message_ids.pop(mid, None)
            if message_id in self._recent_message_ids:
                return True
            self._recent_message_ids[message_id] = now
            return False

    def handle_event(self, event_payload: dict[str, Any]) -> None:
        incoming = self._parse_incoming(event_payload)
        if incoming is None:
            return
        if self._is_duplicate(incoming.message_id):
            self.log.info("skip duplicate message: %s", incoming.message_id)
            return

        if self.settings.feishu_require_mention and incoming.chat_type != "p2p" and not incoming.mentioned:
            self.log.info("skip group message without mention: %s", incoming.message_id)
            return

        self._process_message(incoming)

    def _parse_incoming(self, payload: dict[str, Any]) -> IncomingMessage | None:
        event = payload.get("event") or {}
        sender = event.get("sender") or {}
        message = event.get("message") or {}
        sender_id = sender.get("sender_id") or {}

        message_id = str(message.get("message_id") or "")
        chat_id = str(message.get("chat_id") or "")
        chat_type = str(message.get("chat_type") or "")
        message_type = str(message.get("message_type") or "")
        sender_open_id = str(sender_id.get("open_id") or "")
        sender_type = str(sender.get("sender_type") or "")

        if not message_id or not chat_id or not message_type:
            return None
        if sender_type == "bot":
            return None
        if message_type not in {"text", "post"}:
            self.log.info("skip unsupported message_type=%s message_id=%s", message_type, message_id)
            return None

        raw_content = message.get("content")
        parsed_text = ""
        if isinstance(raw_content, str) and raw_content.strip():
            try:
                content_obj = json.loads(raw_content)
                if message_type == "text":
                    parsed_text = str(content_obj.get("text") or "").strip()
                elif message_type == "post":
                    parsed_text = self._extract_post_text(content_obj).strip()
            except json.JSONDecodeError:
                parsed_text = raw_content.strip()
        if not parsed_text:
            return None

        mentioned = bool(message.get("mentions"))
        return IncomingMessage(
            message_id=message_id,
            chat_id=chat_id,
            chat_type=chat_type,
            message_type=message_type,
            text=parsed_text,
            sender_open_id=sender_open_id,
            sender_type=sender_type,
            mentioned=mentioned,
        )

    @staticmethod
    def _extract_post_text(content_obj: dict[str, Any]) -> str:
        # post content structure may be language-keyed.
        text_parts: list[str] = []
        for value in content_obj.values():
            if not isinstance(value, dict):
                continue
            content = value.get("content")
            if not isinstance(content, list):
                continue
            for line in content:
                if not isinstance(line, list):
                    continue
                for item in line:
                    if isinstance(item, dict) and "text" in item:
                        text_parts.append(str(item.get("text") or ""))
        return "\n".join([p for p in text_parts if p])

    def _format_footer(self, *, usage: Usage | None, elapsed_sec: float, ok: bool) -> str:
        now_text = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
        parts = [
            "Agent: Codex Bridge",
            f"Model: {self.settings.codex_model}",
            "Provider: OpenAI",
            f"Latency: {elapsed_sec:.1f}s",
        ]
        if usage and usage.total_tokens is not None:
            parts.append(
                f"Tokens: in={usage.input_tokens or 0}, out={usage.output_tokens or 0}, total={usage.total_tokens}"
            )
        parts.append(f"Status: {'done' if ok else 'failed'}")
        parts.append(now_text)
        return " | ".join(parts)

    def _process_message(self, msg: IncomingMessage) -> None:
        started = time.monotonic()
        initial_footer = self._format_footer(usage=None, elapsed_sec=0.0, ok=True)

        session: PatchStreamingSession | CardKitStreamingSession
        if self.settings.feishu_stream_mode == "cardkit":
            session = CardKitStreamingSession(
                api=self.feishu,
                chat_id=msg.chat_id,
                reply_to_message_id=msg.message_id,
                reply_in_thread=self.settings.feishu_reply_in_thread,
                header_title="Codex Stream",
                footer_note=initial_footer,
            )
            try:
                session.start()
            except Exception:
                self.log.exception("cardkit start failed, fallback to patch mode")
                session = PatchStreamingSession(
                    api=self.feishu,
                    chat_id=msg.chat_id,
                    reply_to_message_id=msg.message_id,
                    reply_in_thread=self.settings.feishu_reply_in_thread,
                    header_title="Codex Stream",
                    footer_note=initial_footer,
                )
                session.start()
        else:
            session = PatchStreamingSession(
                api=self.feishu,
                chat_id=msg.chat_id,
                reply_to_message_id=msg.message_id,
                reply_in_thread=self.settings.feishu_reply_in_thread,
                header_title="Codex Stream",
                footer_note=initial_footer,
            )
            session.start()

        last_update = 0.0
        latest_text = ""

        def on_snapshot(snapshot_text: str) -> None:
            nonlocal last_update, latest_text
            latest_text = snapshot_text
            now = time.monotonic()
            if now - last_update < self.settings.update_interval_sec:
                return
            last_update = now
            try:
                session.update(snapshot_text)
            except Exception:
                self.log.exception("stream update failed")

        usage: Usage | None = None
        ok = True
        try:
            final_text, usage = self.streamer.stream_text(prompt=msg.text, on_snapshot=on_snapshot)
            if final_text:
                latest_text = final_text
        except Exception as exc:
            ok = False
            self.log.exception("stream failed for message_id=%s", msg.message_id)
            latest_text = f"❌ Error while generating response:\n\n```\n{exc}\n```"

        elapsed = time.monotonic() - started
        final_footer = self._format_footer(usage=usage, elapsed_sec=elapsed, ok=ok)
        try:
            session.close(final_text=latest_text, footer_note=final_footer, ok=ok)
        except Exception:
            self.log.exception("stream close failed")
