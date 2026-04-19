from __future__ import annotations

import json
import logging
import threading
import time
import uuid
from dataclasses import dataclass
from typing import Any

import requests

from .codex_exec_stream import ToolEvent, TurnSnapshot
from .config import Settings


def _resolve_api_base(domain: str) -> str:
    normalized = (domain or "").strip().lower()
    if normalized == "lark":
        return "https://open.larksuite.com/open-apis"
    if normalized.startswith("http://") or normalized.startswith("https://"):
        return normalized.rstrip("/") + "/open-apis"
    return "https://open.feishu.cn/open-apis"


def _truncate_summary(text: str, max_len: int = 50) -> str:
    cleaned = text.replace("\n", " ").strip()
    if len(cleaned) <= max_len:
        return cleaned
    return cleaned[: max_len - 3] + "..."


def _format_tool_event(tool_event: ToolEvent) -> str:
    status_map = {
        "running": "运行中",
        "completed": "已完成",
        "failed": "失败",
    }
    pieces = [f"- `{tool_event.tool_name}` · {status_map.get(tool_event.status, tool_event.status)}"]
    if tool_event.input_summary:
        pieces.append(f"输入: {tool_event.input_summary}")
    if tool_event.output_summary:
        pieces.append(f"输出: {tool_event.output_summary}")
    if tool_event.status == "failed":
        if tool_event.input_detail and tool_event.input_detail != tool_event.input_summary:
            pieces.append(f"参数: `{tool_event.input_detail}`")
        if tool_event.error_text:
            pieces.append(f"错误: `{tool_event.error_text}`")
    return " · ".join(pieces)


def _build_reasoning_panel(snapshot: TurnSnapshot, *, done: bool = False) -> dict[str, Any]:
    reasoning_text = snapshot.reasoning_text or "_暂未输出思考内容。_"
    tool_lines = "\n".join(_format_tool_event(item) for item in snapshot.tool_events) or "_暂未调用工具。_"
    return {
        "tag": "collapsible_panel",
        "expanded": False,
        "header": {
            "title": {"tag": "plain_text", "content": "💭思考完了" if done else "💭思考中"},
        },
        "border": {"color": "grey", "corner_radius": "5px"},
        "elements": [
            {"tag": "markdown", "content": f"**Reasoning**\n{reasoning_text}"},
            {"tag": "markdown", "content": f"**Tools**\n{tool_lines}"},
        ],
    }


def build_card_content(
    snapshot: TurnSnapshot,
    *,
    header_title: str,
    header_template: str = "blue",
    footer_note: str | None = None,
    ok: bool | None = None,
) -> dict[str, Any]:
    reasoning_element = _build_reasoning_panel(snapshot, done=ok is not None)
    elements: list[dict[str, Any]] = [
        reasoning_element,
        {"tag": "markdown", "content": snapshot.answer_text or "⏳ Thinking..."},
    ]
    if footer_note:
        elements.append({"tag": "hr"})
        elements.append({"tag": "markdown", "content": f"<font color='grey'>{footer_note}</font>"})
    return {
        "schema": "2.0",
        "config": {"width_mode": "fill"},
        "header": {
            "title": {"tag": "plain_text", "content": header_title},
            "template": header_template or "blue",
        },
        "body": {"elements": elements},
    }


@dataclass
class FeishuToken:
    value: str
    expires_at: float


class FeishuAPI:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.base_url = _resolve_api_base(settings.feishu_domain)
        self.log = logging.getLogger("codex_feishu_bridge.feishu")
        self._token: FeishuToken | None = None
        self._token_lock = threading.Lock()

    def _request(self, method: str, path: str, *, json_body: dict[str, Any] | None = None) -> dict[str, Any]:
        url = f"{self.base_url}{path}"
        resp = requests.request(
            method=method,
            url=url,
            headers={
                "Authorization": f"Bearer {self.get_tenant_access_token()}",
                "Content-Type": "application/json; charset=utf-8",
                "User-Agent": "codex-feishu-stream-bridge/0.1.0",
            },
            json=json_body,
            timeout=self.settings.request_timeout_sec,
        )
        if not resp.ok:
            body_preview = (resp.text or "")[:1000]
            self.log.error(
                "feishu http error: method=%s path=%s status=%s body=%s",
                method,
                path,
                resp.status_code,
                body_preview,
            )
            resp.raise_for_status()
        payload = resp.json()
        if payload.get("code", 0) != 0:
            self.log.error(
                "feishu api error: method=%s path=%s code=%s msg=%s payload=%s",
                method,
                path,
                payload.get("code"),
                payload.get("msg"),
                json.dumps(payload, ensure_ascii=False)[:1000],
            )
            raise RuntimeError(f"Feishu API failed {path}: code={payload.get('code')} msg={payload.get('msg')}")
        return payload

    def get_tenant_access_token(self) -> str:
        with self._token_lock:
            now = time.time()
            if self._token and self._token.expires_at - now > 60:
                return self._token.value

            url = f"{self.base_url}/auth/v3/tenant_access_token/internal"
            resp = requests.post(
                url,
                headers={"Content-Type": "application/json; charset=utf-8"},
                json={"app_id": self.settings.feishu_app_id, "app_secret": self.settings.feishu_app_secret},
                timeout=self.settings.request_timeout_sec,
            )
            resp.raise_for_status()
            payload = resp.json()
            if payload.get("code", 0) != 0:
                raise RuntimeError(
                    f"Feishu auth failed: code={payload.get('code')} msg={payload.get('msg')}"
                )
            token = payload.get("tenant_access_token")
            if not token:
                raise RuntimeError("Feishu auth failed: empty token")
            expires = int(payload.get("expire", 7200))
            self._token = FeishuToken(value=token, expires_at=now + expires)
            return token

    def send_reply_card_reference(
        self,
        *,
        reply_to_message_id: str,
        card_id: str,
        reply_in_thread: bool = True,
    ) -> str:
        content = json.dumps({"type": "card", "data": {"card_id": card_id}}, ensure_ascii=False)
        payload = self._request(
            "POST",
            f"/im/v1/messages/{reply_to_message_id}/reply",
            json_body={
                "msg_type": "interactive",
                "content": content,
                "reply_in_thread": reply_in_thread,
            },
        )
        return payload["data"]["message_id"]

    def send_text_reply(
        self,
        *,
        reply_to_message_id: str,
        text: str,
        reply_in_thread: bool = True,
    ) -> str:
        payload = self._request(
            "POST",
            f"/im/v1/messages/{reply_to_message_id}/reply",
            json_body={
                "msg_type": "text",
                "content": json.dumps({"text": text}, ensure_ascii=False),
                "reply_in_thread": reply_in_thread,
            },
        )
        return payload["data"]["message_id"]

    def add_message_reaction(self, *, message_id: str, emoji_type: str) -> dict[str, Any]:
        return self._request(
            "POST",
            f"/im/v1/messages/{message_id}/reactions",
            json_body={"reaction_type": {"emoji_type": emoji_type}},
        )

    def send_or_reply_card(
        self,
        *,
        chat_id: str,
        card: dict[str, Any],
        reply_to_message_id: str | None,
        reply_in_thread: bool,
    ) -> str:
        content = json.dumps(card, ensure_ascii=False)
        if reply_to_message_id:
            payload = self._request(
                "POST",
                f"/im/v1/messages/{reply_to_message_id}/reply",
                json_body={
                    "msg_type": "interactive",
                    "content": content,
                    "reply_in_thread": reply_in_thread,
                },
            )
            return payload["data"]["message_id"]

        payload = self._request(
            "POST",
            "/im/v1/messages?receive_id_type=chat_id",
            json_body={"receive_id": chat_id, "msg_type": "interactive", "content": content},
        )
        return payload["data"]["message_id"]

    def patch_card_message(self, *, message_id: str, card: dict[str, Any]) -> None:
        content = json.dumps(card, ensure_ascii=False)
        self._request(
            "PATCH",
            f"/im/v1/messages/{message_id}",
            json_body={"content": content},
        )

    def cardkit_create_stream_card(
        self,
        *,
        header_title: str,
        header_template: str,
        note: str,
    ) -> str:
        card = {
            "schema": "2.0",
            "config": {
                "streaming_mode": True,
                "summary": {"content": "[Generating...]"},
                "streaming_config": {"print_frequency_ms": {"default": 50}, "print_step": {"default": 1}},
            },
            "header": {
                "title": {"tag": "plain_text", "content": header_title},
                "template": header_template or "blue",
            },
            "body": {
                "elements": [
                    {"tag": "markdown", "content": "⏳ Thinking...", "element_id": "content"},
                    {"tag": "hr"},
                    {"tag": "markdown", "content": f"<font color='grey'>{note}</font>", "element_id": "note"},
                ]
            },
        }
        payload = self._request(
            "POST",
            "/cardkit/v1/cards",
            json_body={"type": "card_json", "data": json.dumps(card, ensure_ascii=False)},
        )
        return payload["data"]["card_id"]

    def cardkit_update_content(self, *, card_id: str, content_markdown: str, sequence: int) -> None:
        self._request(
            "PUT",
            f"/cardkit/v1/cards/{card_id}/elements/content/content",
            json_body={
                "content": content_markdown,
                "sequence": sequence,
                "uuid": f"c_{card_id}_{sequence}_{uuid.uuid4().hex[:8]}",
            },
        )

    def cardkit_update_note(self, *, card_id: str, note_text: str, sequence: int) -> None:
        self._request(
            "PUT",
            f"/cardkit/v1/cards/{card_id}/elements/note/content",
            json_body={
                "content": f"<font color='grey'>{note_text}</font>",
                "sequence": sequence,
                "uuid": f"n_{card_id}_{sequence}_{uuid.uuid4().hex[:8]}",
            },
        )

    def cardkit_close_stream(self, *, card_id: str, final_text: str, sequence: int) -> None:
        self._request(
            "PATCH",
            f"/cardkit/v1/cards/{card_id}/settings",
            json_body={
                "settings": json.dumps(
                    {"config": {"streaming_mode": False, "summary": {"content": _truncate_summary(final_text)}}},
                    ensure_ascii=False,
                ),
                "sequence": sequence,
                "uuid": f"s_{card_id}_{sequence}_{uuid.uuid4().hex[:8]}",
            },
        )


class PatchStreamingSession:
    def __init__(
        self,
        *,
        api: FeishuAPI,
        chat_id: str,
        reply_to_message_id: str | None,
        reply_in_thread: bool,
        header_title: str,
        footer_note: str,
    ) -> None:
        self.api = api
        self.chat_id = chat_id
        self.reply_to_message_id = reply_to_message_id
        self.reply_in_thread = reply_in_thread
        self.header_title = header_title
        self.footer_note = footer_note
        self.message_id: str | None = None

    def start(self) -> None:
        card = build_card_content(
            TurnSnapshot(answer_text=""),
            header_title=self.header_title,
            header_template="blue",
            footer_note=self.footer_note,
        )
        self.api.log.info(
            "patch session start: reply_to_message_id=%s reply_in_thread=%s element_tags=%s",
            self.reply_to_message_id,
            self.reply_in_thread,
            [element.get("tag") for element in (card.get("body") or {}).get("elements", [])],
        )
        self.message_id = self.api.send_or_reply_card(
            chat_id=self.chat_id,
            card=card,
            reply_to_message_id=self.reply_to_message_id,
            reply_in_thread=self.reply_in_thread,
        )
        self.api.log.info("patch session started: message_id=%s", self.message_id)

    def update(self, snapshot: TurnSnapshot, *, footer_note: str | None = None) -> None:
        if not self.message_id:
            return
        if footer_note is not None:
            self.footer_note = footer_note
        card = build_card_content(
            snapshot,
            header_title=self.header_title,
            header_template="blue",
            footer_note=self.footer_note,
        )
        self.api.log.info(
            "patch session update: message_id=%s answer_len=%s reasoning_len=%s tool_count=%s",
            self.message_id,
            len(snapshot.answer_text or ""),
            len(snapshot.reasoning_text or ""),
            len(snapshot.tool_events),
        )
        self.api.patch_card_message(message_id=self.message_id, card=card)

    def close(self, *, final_snapshot: TurnSnapshot, footer_note: str, ok: bool) -> None:
        if not self.message_id:
            return
        card = build_card_content(
            TurnSnapshot(
                answer_text=final_snapshot.answer_text or ("⚠️ Empty response" if ok else "❌ Failed to generate response."),
                reasoning_text=final_snapshot.reasoning_text,
                tool_events=final_snapshot.tool_events,
                usage=final_snapshot.usage,
                thread_id=final_snapshot.thread_id,
            ),
            header_title=self.header_title,
            header_template="green" if ok else "red",
            footer_note=footer_note,
            ok=ok,
        )
        self.api.log.info(
            "patch session close: message_id=%s ok=%s answer_len=%s reasoning_len=%s tool_count=%s",
            self.message_id,
            ok,
            len(final_snapshot.answer_text or ""),
            len(final_snapshot.reasoning_text or ""),
            len(final_snapshot.tool_events),
        )
        self.api.patch_card_message(message_id=self.message_id, card=card)


class CardKitStreamingSession:
    def __init__(
        self,
        *,
        api: FeishuAPI,
        chat_id: str,
        reply_to_message_id: str | None,
        reply_in_thread: bool,
        header_title: str,
        footer_note: str,
    ) -> None:
        self.api = api
        self.chat_id = chat_id
        self.reply_to_message_id = reply_to_message_id
        self.reply_in_thread = reply_in_thread
        self.header_title = header_title
        self.footer_note = footer_note
        self.card_id: str | None = None
        self.sequence = 1

    def start(self) -> None:
        self.card_id = self.api.cardkit_create_stream_card(
            header_title=self.header_title,
            header_template="blue",
            note=self.footer_note,
        )
        if self.reply_to_message_id:
            self.api.send_reply_card_reference(
                reply_to_message_id=self.reply_to_message_id,
                card_id=self.card_id,
                reply_in_thread=self.reply_in_thread,
            )
        else:
            reference_card = {"type": "card", "data": {"card_id": self.card_id}}
            self.api.send_or_reply_card(
                chat_id=self.chat_id,
                card=reference_card,
                reply_to_message_id=None,
                reply_in_thread=self.reply_in_thread,
            )

    def update(self, text: str) -> None:
        if not self.card_id:
            return
        self.sequence += 1
        self.api.cardkit_update_content(card_id=self.card_id, content_markdown=text or "⏳ Thinking...", sequence=self.sequence)

    def close(self, *, final_text: str, footer_note: str, ok: bool) -> None:
        if not self.card_id:
            return
        self.sequence += 1
        self.api.cardkit_update_note(card_id=self.card_id, note_text=footer_note, sequence=self.sequence)
        self.sequence += 1
        self.api.cardkit_close_stream(card_id=self.card_id, final_text=final_text, sequence=self.sequence)
