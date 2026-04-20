from __future__ import annotations

import copy
import glob
import json
import os
import subprocess
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from .config import Settings


@dataclass
class Usage:
    input_tokens: int | None = None
    output_tokens: int | None = None
    total_tokens: int | None = None
    cached_input_tokens: int | None = None
    model: str | None = None
    context_window: int | None = None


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


def _coerce_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return None
        try:
            return int(stripped)
        except ValueError:
            try:
                return int(float(stripped))
            except ValueError:
                return None
    return None


def _coerce_model(value: Any) -> str | None:
    text = str(value or "").strip()
    return text or None


def _parse_int_from_dict(payload: Any, keys: tuple[str, ...]) -> int | None:
    if not isinstance(payload, dict):
        return None
    for key in keys:
        value = _coerce_int(payload.get(key))
        if value is not None:
            return value
    return None


def _parse_model_from_dict(payload: Any, keys: tuple[str, ...]) -> str | None:
    if not isinstance(payload, dict):
        return None
    for key in keys:
        value = _coerce_model(payload.get(key))
        if value is not None:
            return value
    return None


def _merge_usage(current: Usage, update: Usage) -> Usage:
    merged = copy.copy(current)
    for key, value in (
        ("input_tokens", update.input_tokens),
        ("output_tokens", update.output_tokens),
        ("total_tokens", update.total_tokens),
        ("cached_input_tokens", update.cached_input_tokens),
        ("model", update.model),
        ("context_window", update.context_window),
    ):
        if value is not None:
            setattr(merged, key, value)
    if merged.total_tokens is None and merged.input_tokens is not None and merged.output_tokens is not None:
        merged.total_tokens = merged.input_tokens + merged.output_tokens
    return merged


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
        if isinstance(value, str):
            stripped = value.strip()
            if stripped.startswith("{") and stripped.endswith("}"):
                try:
                    parsed_value = json.loads(stripped)
                except json.JSONDecodeError:
                    parsed_value = None
                if isinstance(parsed_value, dict):
                    value = parsed_value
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


def _tool_status_is_error(status: str | None, *, exit_code: int | None = None) -> bool:
    normalized = (status or "").strip().lower()
    if exit_code is not None:
        return exit_code != 0
    return normalized in {"failed", "error", "cancelled", "canceled"}


def _extract_legacy_tool_name(item: dict[str, Any]) -> str:
    item_type = str(item.get("type") or "").strip()
    if item_type == "command_execution":
        return "exec_command"
    if item_type == "function_call":
        return _get_tool_name(item)
    if item_type == "web_search":
        action = item.get("action") if isinstance(item.get("action"), dict) else {}
        action_type = str(action.get("type") or "search").strip() or "search"
        if action_type in {"search", "other"}:
            return "web_search"
        return action_type
    return item_type or _get_tool_name(item)


def _extract_legacy_tool_input(item: dict[str, Any], tool_name: str) -> str:
    if tool_name == "exec_command":
        return _stringify_content(item.get("command"))
    action = item.get("action") if isinstance(item.get("action"), dict) else {}
    if tool_name in {"web_search", "open_page", "find_in_page"}:
        queries = action.get("queries")
        if isinstance(queries, list) and queries:
            rendered = _stringify_content(queries[0])
            if rendered:
                return rendered
        for key in ("query", "url", "pattern"):
            rendered = _stringify_content(action.get(key))
            if rendered:
                return rendered
    return _get_tool_arguments(item)


def _legacy_tool_item_id(item: dict[str, Any], tool_name: str, tool_input: str) -> str:
    return str(item.get("id") or item.get("call_id") or "").strip()


def _find_tool_event(snapshot: TurnSnapshot, item_id: str) -> ToolEvent | None:
    for event in snapshot.tool_events:
        if event.item_id == item_id:
            return event
    return None


def _find_tool_event_by_identity(snapshot: TurnSnapshot, tool_name: str, arguments: str) -> ToolEvent | None:
    if not tool_name or not arguments:
        return None
    expected_summary = _summarize_text(arguments)
    for event in snapshot.tool_events:
        if event.tool_name != tool_name:
            continue
        if event.input_detail == arguments or event.input_summary == expected_summary:
            return event
    return None


def _upsert_tool_call(snapshot: TurnSnapshot, item: dict[str, Any], *, status: str) -> None:
    item_id = str(item.get("id") or item.get("call_id") or "").strip()
    if not item_id:
        return
    arguments = _get_tool_arguments(item)
    existing = _find_tool_event(snapshot, item_id)
    if existing is None:
        existing = _find_tool_event_by_identity(snapshot, _get_tool_name(item), arguments)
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


def _apply_legacy_tool_event(snapshot: TurnSnapshot, item: dict[str, Any], *, event_type: str) -> bool:
    tool_name = _extract_legacy_tool_name(item)
    tool_input = _extract_legacy_tool_input(item, tool_name)
    item_id = _legacy_tool_item_id(item, tool_name, tool_input)
    if not item_id:
        return False

    synthetic_call = {
        "call_id": item_id,
        "name": tool_name,
        "arguments": {"query": tool_input} if tool_input else {},
    }
    if event_type != "item.completed":
        _upsert_tool_call(snapshot, synthetic_call, status="running")
        return True

    exit_code_raw = item.get("exit_code")
    exit_code = int(exit_code_raw) if isinstance(exit_code_raw, (int, float)) else None
    status = str(item.get("status") or "").strip() or "completed"
    _upsert_tool_call(snapshot, synthetic_call, status="failed" if _tool_status_is_error(status, exit_code=exit_code) else "completed")
    _apply_tool_result(
        snapshot,
        {
            "tool_call_id": item_id,
            "name": tool_name,
            "output": _get_tool_output(item),
            "is_error": _tool_status_is_error(status, exit_code=exit_code),
        },
    )
    return True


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
    if item_type in {"command_execution", "function_call", "web_search", "open_page", "find_in_page"}:
        return _apply_legacy_tool_event(snapshot, item, event_type=event_type)
    return False


def _merge_snapshot_text(snapshot: TurnSnapshot, *, text: str, phase: str) -> bool:
    cleaned = (text or "").strip()
    if not cleaned:
        return False
    if phase == "commentary":
        snapshot.reasoning_text = _merge_streaming_text(snapshot.reasoning_text, cleaned)
        return True
    if phase == "final_answer":
        snapshot.answer_text = _merge_streaming_text(snapshot.answer_text, cleaned)
        return True
    return False


def _extract_output_text_blocks(content: Any) -> str:
    if not isinstance(content, list):
        return ""
    parts: list[str] = []
    for block in content:
        if not isinstance(block, dict):
            continue
        if str(block.get("type") or "") not in {"output_text", "input_text"}:
            continue
        text = str(block.get("text") or "").strip()
        if text:
            parts.append(text)
    return "\n".join(parts).strip()


def _update_snapshot_from_event(snapshot: TurnSnapshot, event: dict[str, Any]) -> bool:
    event_type = str(event.get("type") or "")

    if event_type == "event_msg":
        payload = event.get("payload") or {}
        if str(payload.get("type") or "") == "agent_message":
            return _merge_snapshot_text(
                snapshot,
                text=str(payload.get("message") or ""),
                phase=str(payload.get("phase") or ""),
            )
        return False

    if event_type != "response_item":
        return False

    payload = event.get("payload") or {}
    payload_type = str(payload.get("type") or "")
    if payload_type == "message":
        return _merge_snapshot_text(
            snapshot,
            text=_extract_output_text_blocks(payload.get("content")),
            phase=str(payload.get("phase") or ""),
        )
    if payload_type == "web_search_call":
        action = payload.get("action") if isinstance(payload.get("action"), dict) else {}
        action_type = str(action.get("type") or "search").strip() or "search"
        summary = _stringify_content(action.get("query"))
        if not summary:
            queries = action.get("queries")
            if isinstance(queries, list) and queries:
                summary = _stringify_content(queries[0])
        if not summary:
            summary = _stringify_content(action.get("url"))
        tool_name = "web_search" if action_type == "search" else action_type
        _upsert_tool_call(
            snapshot,
            {
                "call_id": str(payload.get("id") or payload.get("call_id") or f"{tool_name}:{summary}"),
                "name": tool_name,
                "arguments": {"query": summary} if summary else {},
            },
            status=str(payload.get("status") or "running"),
        )
        return True
    if payload_type == "function_call":
        _upsert_tool_call(snapshot, payload, status="running")
        return True
    if payload_type == "function_call_output":
        _apply_tool_result(snapshot, payload)
        return True
    return False


def _extract_usage_from_event(event: dict[str, Any]) -> Usage | None:
    model: str | None = None
    context_window: int | None = None
    usage_obj: dict[str, Any] = {}
    model_context_keys = ("model_context_window", "context_window", "max_context_tokens", "max_tokens", "model_max_tokens")
    model_keys = ("model", "model_name", "provider_model")

    top_level_payload = event.get("payload") if isinstance(event.get("payload"), dict) else None
    event_type = str(event.get("type") or "")
    event_turn = event.get("turn") if isinstance(event.get("turn"), dict) else None
    if top_level_payload is not None:
        model = _parse_model_from_dict(top_level_payload, model_keys) or model
        context_window = (
            _parse_int_from_dict(top_level_payload, model_context_keys)
            or context_window
        )
        payload_type = str(top_level_payload.get("type") or "")
        if payload_type == "task_started":
            context_window = _parse_int_from_dict(top_level_payload, model_context_keys) or context_window
        if payload_type == "token_count":
            info = top_level_payload.get("info") if isinstance(top_level_payload.get("info"), dict) else {}
            candidate = info.get("last_token_usage") if isinstance(info.get("last_token_usage"), dict) else None
            if isinstance(candidate, dict):
                usage_obj = candidate
            elif isinstance(info.get("total_token_usage"), dict):
                usage_obj = info.get("total_token_usage") or {}
            context_window = _parse_int_from_dict(info, model_context_keys) or context_window
            model = _parse_model_from_dict(info, model_keys) or model

    if event_type == "turn_context":
        if top_level_payload is not None:
            model = _parse_model_from_dict(top_level_payload, model_keys) or model
            context_window = _parse_int_from_dict(top_level_payload, model_context_keys) or context_window

    if not usage_obj and event_turn and isinstance(event_turn.get("usage"), dict):
        usage_obj = event_turn.get("usage") or {}
    if not usage_obj and isinstance(event.get("usage"), dict):
        usage_obj = event.get("usage") or {}
    if not usage_obj and top_level_payload and isinstance(top_level_payload.get("usage"), dict):
        usage_obj = top_level_payload.get("usage") or {}

    if not usage_obj and event_type == "token_count":
        # support token_count as top-level event type
        direct_payload = top_level_payload if isinstance(top_level_payload, dict) else {}
        direct_info = direct_payload.get("info") if isinstance(direct_payload.get("info"), dict) else {}
        if isinstance(direct_info.get("last_token_usage"), dict):
            usage_obj = direct_info.get("last_token_usage") or {}
        elif isinstance(direct_info.get("total_token_usage"), dict):
            usage_obj = direct_info.get("total_token_usage") or {}
        context_window = _parse_int_from_dict(direct_info, model_context_keys) or context_window
        model = _parse_model_from_dict(direct_info, model_keys) or model

    if not usage_obj:
        model = model or _parse_model_from_dict(event, model_keys)
        context_window = (
            context_window
            or _parse_int_from_dict(event, model_context_keys)
            or _parse_int_from_dict(top_level_payload, model_context_keys)
        )
        if model is None and context_window is None:
            return None
        return Usage(model=model, context_window=context_window)

    input_tokens = _coerce_int(usage_obj.get("input_tokens"))
    output_tokens = _coerce_int(usage_obj.get("output_tokens"))
    total_tokens = _coerce_int(usage_obj.get("total_tokens"))
    cached_input_tokens = _coerce_int(usage_obj.get("cached_input_tokens"))

    if total_tokens is None and input_tokens is not None and output_tokens is not None:
        total_tokens = input_tokens + output_tokens

    return Usage(
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        total_tokens=total_tokens,
        cached_input_tokens=cached_input_tokens,
        model=model,
        context_window=context_window,
    )


def _find_rollout_transcript(codex_home: str, thread_id: str) -> str | None:
    if not codex_home or not thread_id:
        return None
    pattern = os.path.join(codex_home, "sessions", "*", "*", "*", f"rollout-*{thread_id}.jsonl")
    matches = glob.glob(pattern)
    if not matches:
        return None
    matches.sort(key=lambda path: os.path.getmtime(path), reverse=True)
    return matches[0]


def watch_rollout_transcript(
    *,
    codex_home: str,
    thread_id: str,
    snapshot: TurnSnapshot,
    snapshot_lock: threading.Lock,
    on_snapshot: Callable[[TurnSnapshot], None],
    stop_event: threading.Event,
    start_from_end: bool,
    poll_interval_sec: float = 0.05,
) -> None:
    rollout_path: str | None = None
    offset = 0
    initialized = False

    while not stop_event.is_set():
        if not rollout_path:
            rollout_path = _find_rollout_transcript(codex_home, thread_id)
            if not rollout_path:
                stop_event.wait(poll_interval_sec)
                continue

        try:
            with open(rollout_path, "r", encoding="utf-8", errors="replace") as handle:
                if not initialized:
                    if start_from_end:
                        handle.seek(0, os.SEEK_END)
                        offset = handle.tell()
                    initialized = True
                else:
                    handle.seek(offset)

                while not stop_event.is_set():
                    line = handle.readline()
                    if not line:
                        offset = handle.tell()
                        break
                    offset = handle.tell()
                    try:
                        event = json.loads(line)
                    except json.JSONDecodeError:
                        continue

                    changed = False
                    next_snapshot: TurnSnapshot | None = None
                    with snapshot_lock:
                        if _update_snapshot_from_event(snapshot, event):
                            changed = True
                        usage_update = _extract_usage_from_event(event)
                        if usage_update is not None:
                            snapshot.usage = _merge_usage(snapshot.usage, usage_update)
                            changed = True
                        if changed:
                            next_snapshot = copy.deepcopy(snapshot)
                    if next_snapshot is not None:
                        on_snapshot(next_snapshot)
        except FileNotFoundError:
            rollout_path = None
            initialized = False
            offset = 0
        except OSError:
            stop_event.wait(poll_interval_sec)
            continue

        stop_event.wait(poll_interval_sec)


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
        snapshot_lock = threading.Lock()
        rollout_stop = threading.Event()
        rollout_thread: threading.Thread | None = None

        def _emit_snapshot() -> None:
            on_snapshot(copy.deepcopy(snapshot))

        def _start_rollout_watcher(*, active_thread_id: str, start_from_end: bool) -> None:
            nonlocal rollout_thread
            if rollout_thread is not None or not self.settings.codex_home or not active_thread_id:
                return
            rollout_thread = threading.Thread(
                target=watch_rollout_transcript,
                kwargs={
                    "codex_home": self.settings.codex_home,
                    "thread_id": active_thread_id,
                    "snapshot": snapshot,
                    "snapshot_lock": snapshot_lock,
                    "on_snapshot": on_snapshot,
                    "stop_event": rollout_stop,
                    "start_from_end": start_from_end,
                },
                daemon=True,
            )
            rollout_thread.start()

        if thread_id:
            _start_rollout_watcher(active_thread_id=thread_id, start_from_end=True)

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
                        with snapshot_lock:
                            snapshot.thread_id = started_thread
                        _start_rollout_watcher(active_thread_id=started_thread, start_from_end=False)
                    continue

                if event_type in {"item.started", "item.updated", "item.completed"}:
                    item = event.get("item") or {}
                    with snapshot_lock:
                        changed = _update_snapshot_from_item(snapshot, item, event_type=event_type)
                        if changed:
                            next_snapshot = copy.deepcopy(snapshot)
                        else:
                            next_snapshot = None
                    if next_snapshot is not None:
                        on_snapshot(next_snapshot)
                    continue

                with snapshot_lock:
                    changed = _update_snapshot_from_event(snapshot, event)
                    if changed:
                        next_snapshot = copy.deepcopy(snapshot)
                    else:
                        next_snapshot = None
                if next_snapshot is not None:
                    on_snapshot(next_snapshot)
                    continue

                usage_update = _extract_usage_from_event(event)
                if usage_update is not None:
                    with snapshot_lock:
                        snapshot.usage = _merge_usage(snapshot.usage, usage_update)
                        next_snapshot = copy.deepcopy(snapshot)
                    on_snapshot(next_snapshot)
                    continue

                if event_type == "turn.completed":
                    continue

                if event_type in {"error", "turn.failed"}:
                    raise RuntimeError(f"codex exec stream error: {event}")

            rc = proc.wait(timeout=self.settings.request_timeout_sec * 10)
            stderr_thread.join(timeout=2)
            if rc != 0:
                stderr_preview = "\n".join(stderr_lines[-20:])
                raise RuntimeError(f"codex exec failed (rc={rc})\n{stderr_preview}")

            with snapshot_lock:
                result = StreamResult(
                    answer_text=snapshot.answer_text,
                    reasoning_text=snapshot.reasoning_text,
                    tool_events=copy.deepcopy(snapshot.tool_events),
                    usage=copy.deepcopy(snapshot.usage),
                    thread_id=snapshot.thread_id,
                )

            return result
        finally:
            rollout_stop.set()
            if rollout_thread is not None:
                rollout_thread.join(timeout=1.0)
            if proc.poll() is None:
                proc.kill()
