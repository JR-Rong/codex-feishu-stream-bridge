from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Callable, Iterable

import requests

from .config import Settings


@dataclass
class Usage:
    input_tokens: int | None = None
    output_tokens: int | None = None
    total_tokens: int | None = None


def _iter_sse_data_lines(resp: requests.Response) -> Iterable[str]:
    data_lines: list[str] = []
    for raw_line in resp.iter_lines(decode_unicode=True):
        if raw_line is None:
            continue
        line = raw_line.strip()
        if not line:
            if data_lines:
                yield "\n".join(data_lines)
                data_lines.clear()
            continue
        if line.startswith("data:"):
            data_lines.append(line[5:].strip())
    if data_lines:
        yield "\n".join(data_lines)


def _extract_text_from_response_obj(response_obj: dict[str, Any]) -> str:
    parts: list[str] = []
    for out_item in response_obj.get("output", []) or []:
        for content in out_item.get("content", []) or []:
            if content.get("type") == "output_text" and content.get("text"):
                parts.append(content["text"])
    return "".join(parts).strip()


def _extract_usage(response_obj: dict[str, Any]) -> Usage:
    usage = response_obj.get("usage") or {}
    return Usage(
        input_tokens=usage.get("input_tokens"),
        output_tokens=usage.get("output_tokens"),
        total_tokens=usage.get("total_tokens"),
    )


class OpenAIResponsesStreamer:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.responses_url = f"{settings.openai_base_url}/responses"

    def stream_text(
        self,
        *,
        prompt: str,
        on_snapshot: Callable[[str], None],
    ) -> tuple[str, Usage]:
        headers = {
            "Authorization": f"Bearer {self.settings.openai_api_key}",
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
        }
        payload = {
            "model": self.settings.codex_model,
            "input": prompt,
            "stream": True,
        }
        text = ""
        completed_response: dict[str, Any] | None = None

        with requests.post(
            self.responses_url,
            headers=headers,
            json=payload,
            stream=True,
            timeout=(self.settings.request_timeout_sec, 600),
        ) as resp:
            resp.raise_for_status()
            for sse_data in _iter_sse_data_lines(resp):
                if not sse_data or sse_data == "[DONE]":
                    continue
                try:
                    event = json.loads(sse_data)
                except json.JSONDecodeError:
                    continue

                event_type = str(event.get("type", ""))
                if event_type == "response.output_text.delta":
                    delta = event.get("delta", "")
                    if delta:
                        text += delta
                        on_snapshot(text)
                elif event_type == "response.completed":
                    completed_response = event.get("response") or {}
                elif event_type == "response.failed":
                    error_obj = (event.get("response") or {}).get("error") or {}
                    raise RuntimeError(f"OpenAI response failed: {error_obj}")
                elif event_type == "error":
                    raise RuntimeError(f"OpenAI stream error: {event}")

        if not text and completed_response:
            text = _extract_text_from_response_obj(completed_response)
            if text:
                on_snapshot(text)

        usage = _extract_usage(completed_response or {})
        return text, usage
