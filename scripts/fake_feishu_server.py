#!/usr/bin/env python3
from __future__ import annotations

import json
import re
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse


STATE: dict[str, object] = {
    "token_requests": 0,
    "create_cards": [],
    "reply_messages": [],
    "send_messages": [],
    "content_updates": [],
    "note_updates": [],
    "close_updates": [],
    "patch_updates": [],
}


def _json_response(handler: BaseHTTPRequestHandler, status: int, payload: dict[str, object]) -> None:
    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(raw)))
    handler.end_headers()
    handler.wfile.write(raw)


class Handler(BaseHTTPRequestHandler):
    server_version = "fake-feishu/0.1"

    def log_message(self, _format: str, *_args: object) -> None:
        return

    def _read_json_body(self) -> dict[str, object]:
        content_length = int(self.headers.get("Content-Length", "0") or "0")
        if content_length <= 0:
            return {}
        body = self.rfile.read(content_length).decode("utf-8", errors="replace")
        try:
            obj = json.loads(body)
        except json.JSONDecodeError:
            return {}
        if isinstance(obj, dict):
            return obj
        return {}

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        if parsed.path == "/__health":
            _json_response(self, 200, {"ok": True})
            return
        if parsed.path == "/__state":
            _json_response(self, 200, {"ok": True, "state": STATE})
            return
        _json_response(self, 404, {"code": 404, "msg": "not found"})

    def do_POST(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path
        body = self._read_json_body()

        if path == "/open-apis/auth/v3/tenant_access_token/internal":
            STATE["token_requests"] = int(STATE.get("token_requests", 0)) + 1
            _json_response(
                self,
                200,
                {"code": 0, "msg": "ok", "tenant_access_token": "fake_token", "expire": 7200},
            )
            return

        if path == "/open-apis/cardkit/v1/cards":
            create_cards = STATE.setdefault("create_cards", [])
            assert isinstance(create_cards, list)
            create_cards.append(body)
            card_id = f"card_fake_{len(create_cards)}"
            _json_response(self, 200, {"code": 0, "msg": "ok", "data": {"card_id": card_id}})
            return

        match_reply = re.match(r"^/open-apis/im/v1/messages/([^/]+)/reply$", path)
        if match_reply:
            reply_messages = STATE.setdefault("reply_messages", [])
            assert isinstance(reply_messages, list)
            reply_messages.append({"reply_to": match_reply.group(1), "body": body})
            message_id = f"om_reply_{len(reply_messages)}"
            _json_response(self, 200, {"code": 0, "msg": "ok", "data": {"message_id": message_id}})
            return

        if path == "/open-apis/im/v1/messages":
            send_messages = STATE.setdefault("send_messages", [])
            assert isinstance(send_messages, list)
            send_messages.append(body)
            message_id = f"om_send_{len(send_messages)}"
            _json_response(self, 200, {"code": 0, "msg": "ok", "data": {"message_id": message_id}})
            return

        _json_response(self, 404, {"code": 404, "msg": f"unknown path: {path}"})

    def do_PUT(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path
        body = self._read_json_body()

        match_content = re.match(
            r"^/open-apis/cardkit/v1/cards/([^/]+)/elements/content/content$",
            path,
        )
        if match_content:
            updates = STATE.setdefault("content_updates", [])
            assert isinstance(updates, list)
            updates.append({"card_id": match_content.group(1), "body": body})
            _json_response(self, 200, {"code": 0, "msg": "ok", "data": {}})
            return

        match_note = re.match(r"^/open-apis/cardkit/v1/cards/([^/]+)/elements/note/content$", path)
        if match_note:
            notes = STATE.setdefault("note_updates", [])
            assert isinstance(notes, list)
            notes.append({"card_id": match_note.group(1), "body": body})
            _json_response(self, 200, {"code": 0, "msg": "ok", "data": {}})
            return

        _json_response(self, 404, {"code": 404, "msg": f"unknown path: {path}"})

    def do_PATCH(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path
        body = self._read_json_body()

        match_close = re.match(r"^/open-apis/cardkit/v1/cards/([^/]+)/settings$", path)
        if match_close:
            closes = STATE.setdefault("close_updates", [])
            assert isinstance(closes, list)
            closes.append({"card_id": match_close.group(1), "body": body})
            _json_response(self, 200, {"code": 0, "msg": "ok", "data": {}})
            return

        match_patch = re.match(r"^/open-apis/im/v1/messages/([^/]+)$", path)
        if match_patch:
            patches = STATE.setdefault("patch_updates", [])
            assert isinstance(patches, list)
            patches.append({"message_id": match_patch.group(1), "body": body})
            _json_response(self, 200, {"code": 0, "msg": "ok", "data": {}})
            return

        _json_response(self, 404, {"code": 404, "msg": f"unknown path: {path}"})


def main() -> None:
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 19090
    host = "127.0.0.1"
    server = ThreadingHTTPServer((host, port), Handler)
    print(f"fake feishu server listening on http://{host}:{port}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
