from __future__ import annotations

import json
import logging
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from .codex_exec_stream import CodexExecStreamer, TurnSnapshot, Usage
from .config import Settings
from .feishu import FeishuAPI, PatchStreamingSession
from .thread_store import ThreadStore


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
    root_id: str | None


class CodexFeishuBridge:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.log = logging.getLogger("codex_feishu_bridge")
        self.feishu = FeishuAPI(settings)
        self.streamer = CodexExecStreamer(settings)
        self.thread_store = ThreadStore(settings.codex_thread_store_file)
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
        header = event_payload.get("header") or {}
        self.log.info("event received: event_type=%s", header.get("event_type"))
        incoming = self._parse_incoming(event_payload)
        if incoming is None:
            self.log.info("event ignored: unable to parse incoming message")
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
        root_id_raw = str(message.get("root_id") or "").strip()
        root_id = root_id_raw or None
        return IncomingMessage(
            message_id=message_id,
            chat_id=chat_id,
            chat_type=chat_type,
            message_type=message_type,
            text=parsed_text,
            sender_open_id=sender_open_id,
            sender_type=sender_type,
            mentioned=mentioned,
            root_id=root_id,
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

    @staticmethod
    def _format_duration(elapsed_sec: float) -> str:
        total_sec = max(0, int(round(elapsed_sec)))
        minutes, seconds = divmod(total_sec, 60)
        hours, minutes = divmod(minutes, 60)
        if hours > 0:
            return f"{hours}h {minutes}m {seconds}s"
        if minutes > 0:
            return f"{minutes}m {seconds}s"
        return f"{seconds}s"

    @staticmethod
    def _format_token_count(value: int | None) -> str:
        if value is None:
            return "0"
        number = float(value)
        if number >= 1_000_000:
            return f"{number / 1_000_000:.1f}m"
        if number >= 1_000:
            return f"{number / 1_000:.1f}k"
        return str(int(number))

    @staticmethod
    def _format_percent(numerator: int | None, denominator: int | None) -> str:
        if numerator is None or denominator is None or denominator <= 0:
            return "0%"
        return f"{round((numerator / denominator) * 100):.0f}%"

    @staticmethod
    def _format_model_name(model: str | None) -> str:
        if not model:
            return "default"
        normalized = model.replace("-", "")
        return normalized

    def _format_footer(self, *, usage: Usage | None, elapsed_sec: float, status: str) -> str:
        beijing_tz = timezone(timedelta(hours=8))
        now_text = datetime.now(beijing_tz).strftime("%Y-%m-%d %H:%M:%S")
        status_map = {
            "running": "未完成",
            "completed": "已完成",
            "failed": "失败",
        }
        status_text = status_map.get(status, "未完成")
        model_name = self._format_model_name(self.settings.codex_model)

        input_tokens = usage.input_tokens if usage else None
        output_tokens = usage.output_tokens if usage else None
        cached_input_tokens = usage.cached_input_tokens if usage else None
        context_window = 1_000_000

        first_line = f"{status_text} · 耗时 {self._format_duration(elapsed_sec)} · {model_name} · {now_text}"
        second_line = (
            f"↑ {self._format_token_count(input_tokens)} ↓ {self._format_token_count(output_tokens)}"
            f" · 缓存 {self._format_token_count(cached_input_tokens)}/{self._format_token_count(input_tokens)}"
            f" ({self._format_percent(cached_input_tokens, input_tokens)})"
            f" · 上下文 {self._format_token_count(input_tokens)}/{self._format_token_count(context_window)}"
            f" ({self._format_percent(input_tokens, context_window)})"
        )
        return f"{first_line}\n{second_line}"

    @staticmethod
    def _session_key_for_message(msg: IncomingMessage) -> str:
        if msg.chat_type == "p2p":
            return f"p2p:{msg.chat_id}"
        if msg.root_id:
            return f"group-thread:{msg.chat_id}:{msg.root_id}"
        return f"group-chat:{msg.chat_id}"

    @staticmethod
    def _is_resume_session_missing_error(exc: Exception) -> bool:
        text = str(exc).lower()
        markers = [
            "session not found",
            "no session found",
            "could not find session",
            "unknown session",
        ]
        return any(marker in text for marker in markers)

    def _should_reply_in_thread(self, msg: IncomingMessage) -> bool:
        if msg.chat_type == "p2p":
            return False
        return self.settings.feishu_reply_in_thread

    def _reply_target_message_id(self, msg: IncomingMessage) -> str | None:
        return msg.message_id

    def _send_ack_reply(self, msg: IncomingMessage) -> None:
        self.feishu.add_message_reaction(
            message_id=msg.message_id,
            emoji_type=self.settings.feishu_ack_reaction,
        )

    def _process_message(self, msg: IncomingMessage) -> None:
        started = time.monotonic()
        initial_footer = self._format_footer(usage=None, elapsed_sec=0.0, status="running")
        session_key = self._session_key_for_message(msg)
        previous_thread_id = self.thread_store.get(session_key)
        self.log.info(
            "processing message: message_id=%s chat_id=%s chat_type=%s session_key=%s",
            msg.message_id,
            msg.chat_id,
            msg.chat_type,
            session_key,
        )

        try:
            self._send_ack_reply(msg)
            self.log.info("ack reply sent: message_id=%s", msg.message_id)
        except Exception:
            self.log.exception("ack reply failed for message_id=%s", msg.message_id)

        reply_to_message_id = self._reply_target_message_id(msg)
        reply_in_thread = self._should_reply_in_thread(msg)
        session = PatchStreamingSession(
            api=self.feishu,
            chat_id=msg.chat_id,
            reply_to_message_id=reply_to_message_id,
            reply_in_thread=reply_in_thread,
            header_title="Codex Stream",
            footer_note=initial_footer,
        )
        try:
            session.start()
        except Exception:
            self.log.exception(
                "session start failed: message_id=%s chat_id=%s chat_type=%s",
                msg.message_id,
                msg.chat_id,
                msg.chat_type,
            )
            return

        last_update = 0.0
        latest_snapshot = TurnSnapshot()

        def on_snapshot(snapshot: TurnSnapshot) -> None:
            nonlocal last_update, latest_snapshot
            latest_snapshot = snapshot
            now = time.monotonic()
            if now - last_update < self.settings.update_interval_sec:
                return
            last_update = now
            try:
                running_footer = self._format_footer(
                    usage=snapshot.usage if snapshot.usage.total_tokens is not None else None,
                    elapsed_sec=now - started,
                    status="running",
                )
                session.update(snapshot, footer_note=running_footer)
            except Exception:
                self.log.exception("stream update failed")

        usage: Usage | None = None
        ok = True
        try:
            try:
                result = self.streamer.stream_text(
                    prompt=msg.text,
                    on_snapshot=on_snapshot,
                    thread_id=previous_thread_id,
                )
            except Exception as exc:
                if previous_thread_id and self._is_resume_session_missing_error(exc):
                    self.log.warning(
                        "stale codex session, fallback to new session: session_key=%s thread_id=%s",
                        session_key,
                        previous_thread_id,
                    )
                    self.thread_store.delete(session_key)
                    result = self.streamer.stream_text(
                        prompt=msg.text,
                        on_snapshot=on_snapshot,
                        thread_id=None,
                    )
                else:
                    raise
            usage = result.usage
            if result.answer_text or result.reasoning_text or result.tool_events:
                latest_snapshot = TurnSnapshot(
                    answer_text=result.answer_text,
                    reasoning_text=result.reasoning_text,
                    tool_events=result.tool_events,
                    usage=result.usage,
                    thread_id=result.thread_id,
                )
            if result.thread_id and result.thread_id != previous_thread_id:
                self.thread_store.set(session_key, result.thread_id)
            self.log.info(
                "stream completed: message_id=%s thread_id=%s text_len=%s",
                msg.message_id,
                result.thread_id,
                len(result.answer_text or ""),
            )
        except Exception as exc:
            ok = False
            self.log.exception("stream failed for message_id=%s", msg.message_id)
            latest_snapshot = TurnSnapshot(
                answer_text=f"❌ Error while generating response:\n\n```\n{exc}\n```"
            )

        elapsed = time.monotonic() - started
        final_footer = self._format_footer(
            usage=usage,
            elapsed_sec=elapsed,
            status="completed" if ok else "failed",
        )
        try:
            session.close(final_snapshot=latest_snapshot, footer_note=final_footer, ok=ok)
            self.log.info("session closed: message_id=%s ok=%s", msg.message_id, ok)
        except Exception:
            self.log.exception("stream close failed")
