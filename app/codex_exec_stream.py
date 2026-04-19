from __future__ import annotations

import copy
import json
import os
import subprocess
import threading
from dataclasses import dataclass, field
from typing import Any, Callable

from .config import Settings


@dataclass
class Usage:
    input_tokens: int | None = None
    output_tokens: int | None = None
    total_tokens: int | None = None
    cached_input_tokens: int | None = None


@dataclass
class ToolEvent:
    item_id: str
    tool_name: str
    status: str
    input_summary: str | None = None
    output_summary: str | None = None
    input_detail: str | None = None
    output_detail: str | None = None
    error_text: str | None = None


@dataclass
class TurnSnapshot:
    answer_text: str = ""
    reasoning_text: str = ""
    tool_events: list[ToolEvent] = field(default_factory=list)
    usage: Usage = field(default_factory=Usage)
    thread_id: str | None = None


@dataclass
class StreamResult(TurnSnapshot):
    @property
    def text(self) -> str:
        return self.answer_text


def _merge_streaming_text(previous_text: str | None, next_text: str | None) -> str:
    previous = previous_text or ""
    nxt = next_text or ""
    if not nxt:
        return previous
    if not previous or nxt == previous:
        return nxt
    if nxt.startswith(previous):
        return nxt
    if previous.startswith(nxt):
        return previous
    if nxt in previous:
        return previous
    if previous in nxt:
        return nxt

    max_overlap = min(len(previous), len(nxt))
    for overlap in range(max_overlap, 0, -1):
        if previous[-overlap:] == nxt[:overlap]:
            return previous + nxt[overlap:]
    return previous + nxt


def _extract_text_from_item(item: dict[str, Any]) -> str:
    item_type = str(item.get("type", ""))
    if item_type in {"agent_message", "reasoning"}:
        return str(item.get("text") or "").strip()
    return ""


def _stringify_content(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, (int, float, bool)):
        return str(value)
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    except TypeError:
        return str(value)


def _summarize_text(text: str, limit: int = 80) -> str:
    cleaned = " ".join((text or "").split())
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: limit - 3] + "..."


def _get_tool_name(item: dict[str, Any]) -> str:
    for key in ("tool_name", "name", "tool", "call_name"):
        value = str(item.get(key) or "").strip()
        if value:
            return value
    return "unknown_tool"


def _get_tool_arguments(item: dict[str, Any]) -> str:
    for key in ("arguments", "args", "input", "payload"):
        value = item.get(key)
        if isinstance(value, dict):
            for candidate_key in ("cmd", "command", "query", "path", "url"):
                candidate = _stringify_content(value.get(candidate_key))
                if candidate:
                    return candidate
        rendered = _stringify_content(value)
        if rendered:
            return rendered
    return ""


def _get_tool_output(item: dict[str, Any]) -> str:
    for key in ("output", "content", "result", "text"):
        rendered = _stringify_content(item.get(key))
        if rendered:
            return rendered
    return ""


def _find_tool_event(snapshot: TurnSnapshot, item_id: str) -> ToolEvent | None:
    for event in snapshot.tool_events:
        if event.item_id == item_id:
            return event
    return None


def _upsert_tool_call(snapshot: TurnSnapshot, item: dict[str, Any], *, status: str) -> None:
    item_id = str(item.get("id") or "").strip()
    if not item_id:
        return
    arguments = _get_tool_arguments(item)
    existing = _find_tool_event(snapshot, item_id)
    if existing is None:
        snapshot.tool_events.append(
            ToolEvent(
                item_id=item_id,
                tool_name=_get_tool_name(item),
                status=status,
                input_summary=_summarize_text(arguments) if arguments else None,
                input_detail=arguments or None,
            )
        )
        return
    existing.tool_name = existing.tool_name or _get_tool_name(item)
    existing.status = status
    if arguments:
        existing.input_summary = _summarize_text(arguments)
        existing.input_detail = arguments


def _apply_tool_result(snapshot: TurnSnapshot, item: dict[str, Any]) -> None:
    tool_call_id = str(item.get("tool_call_id") or item.get("call_id") or item.get("id") or "").strip()
    if not tool_call_id:
        return
    existing = _find_tool_event(snapshot, tool_call_id)
    if existing is None:
        existing = ToolEvent(item_id=tool_call_id, tool_name=_get_tool_name(item), status="completed")
        snapshot.tool_events.append(existing)
    output = _get_tool_output(item)
    existing.output_summary = _summarize_text(output) if output else existing.output_summary
    existing.output_detail = output or existing.output_detail
    is_error = bool(item.get("is_error") or item.get("error"))
    existing.status = "failed" if is_error else "completed"
    if is_error:
        existing.error_text = output or existing.error_text


def _update_snapshot_from_item(snapshot: TurnSnapshot, item: dict[str, Any], *, event_type: str) -> bool:
    item_type = str(item.get("type", ""))
    if item_type == "agent_message":
        item_text = _extract_text_from_item(item)
        if item_text:
            snapshot.answer_text = _merge_streaming_text(snapshot.answer_text, item_text)
            return True
        return False
    if item_type == "reasoning":
        item_text = _extract_text_from_item(item)
        if item_text:
            snapshot.reasoning_text = _merge_streaming_text(snapshot.reasoning_text, item_text)
            return True
        return False
    if item_type == "tool_call":
        status = "running" if event_type != "item.completed" else "completed"
        _upsert_tool_call(snapshot, item, status=status)
        return True
    if item_type in {"tool_result", "tool_output"}:
        _apply_tool_result(snapshot, item)
        return True
    return False


def _extract_usage_from_event(event: dict[str, Any]) -> Usage:
    usage_obj = event.get("usage") or (event.get("turn") or {}).get("usage") or {}
    input_tokens = usage_obj.get("input_tokens")
    output_tokens = usage_obj.get("output_tokens")
    total_tokens = usage_obj.get("total_tokens")
    cached_input_tokens = usage_obj.get("cached_input_tokens")
    if total_tokens is None and input_tokens is not None and output_tokens is not None:
        total_tokens = int(input_tokens) + int(output_tokens)
    return Usage(
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        total_tokens=total_tokens,
        cached_input_tokens=cached_input_tokens,
    )


class CodexExecStreamer:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def _build_command(self, prompt: str, thread_id: str | None) -> list[str]:
        if thread_id:
            cmd = [
                self.settings.codex_bin,
                "exec",
                "resume",
                "--json",
                "--skip-git-repo-check",
            ]
            # resume subcommand does not support -C/-p; cwd is controlled by Popen(cwd=...).
            if self.settings.codex_model:
                cmd.extend(["-m", self.settings.codex_model])
            if self.settings.codex_exec_extra_args:
                cmd.extend(self.settings.codex_exec_extra_args)
            cmd.extend([thread_id, prompt])
            return cmd

        cmd = [
            self.settings.codex_bin,
            "exec",
            "--json",
            "--skip-git-repo-check",
            "-C",
            self.settings.codex_workdir,
        ]
        if self.settings.codex_profile:
            cmd.extend(["-p", self.settings.codex_profile])
        if self.settings.codex_model:
            cmd.extend(["-m", self.settings.codex_model])
        if self.settings.codex_exec_extra_args:
            cmd.extend(self.settings.codex_exec_extra_args)
        cmd.append(prompt)
        return cmd

    def stream_text(
        self,
        *,
        prompt: str,
        on_snapshot: Callable[[Any], None],
        thread_id: str | None = None,
    ) -> StreamResult:
        cmd = self._build_command(prompt, thread_id)
        env = os.environ.copy()
        if self.settings.codex_home:
            env["CODEX_HOME"] = self.settings.codex_home

        proc = subprocess.Popen(
            cmd,
            cwd=self.settings.codex_workdir,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
        )

        stderr_lines: list[str] = []

        def _drain_stderr() -> None:
            if proc.stderr is None:
                return
            for line in proc.stderr:
                stderr_lines.append(line.rstrip("\n"))

        stderr_thread = threading.Thread(target=_drain_stderr, daemon=True)
        stderr_thread.start()

        snapshot = TurnSnapshot(thread_id=thread_id)

        try:
            if proc.stdout is None:
                raise RuntimeError("codex stdout unavailable")

            for raw_line in proc.stdout:
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    continue

                event_type = str(event.get("type", ""))

                if event_type == "thread.started":
                    started_thread = str(event.get("thread_id") or "").strip()
                    if started_thread:
                        snapshot.thread_id = started_thread
                    continue

                if event_type in {"item.started", "item.updated", "item.completed"}:
                    item = event.get("item") or {}
                    if _update_snapshot_from_item(snapshot, item, event_type=event_type):
                        on_snapshot(copy.deepcopy(snapshot))
                    continue

                if event_type == "turn.completed":
                    snapshot.usage = _extract_usage_from_event(event)
                    continue

                if event_type in {"error", "turn.failed"}:
                    raise RuntimeError(f"codex exec stream error: {event}")

            rc = proc.wait(timeout=self.settings.request_timeout_sec * 10)
            stderr_thread.join(timeout=2)
            if rc != 0:
                stderr_preview = "\n".join(stderr_lines[-20:])
                raise RuntimeError(f"codex exec failed (rc={rc})\n{stderr_preview}")

            return StreamResult(
                answer_text=snapshot.answer_text,
                reasoning_text=snapshot.reasoning_text,
                tool_events=snapshot.tool_events,
                usage=snapshot.usage,
                thread_id=snapshot.thread_id,
            )
        finally:
            if proc.poll() is None:
                proc.kill()
