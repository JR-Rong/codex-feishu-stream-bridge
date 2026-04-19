from __future__ import annotations

import json
import os
import subprocess
import threading
from dataclasses import dataclass
from typing import Any, Callable

from .config import Settings


@dataclass
class Usage:
    input_tokens: int | None = None
    output_tokens: int | None = None
    total_tokens: int | None = None


@dataclass
class StreamResult:
    text: str
    usage: Usage
    thread_id: str | None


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


def _extract_usage_from_event(event: dict[str, Any]) -> Usage:
    usage_obj = event.get("usage") or (event.get("turn") or {}).get("usage") or {}
    input_tokens = usage_obj.get("input_tokens")
    output_tokens = usage_obj.get("output_tokens")
    total_tokens = usage_obj.get("total_tokens")
    if total_tokens is None and input_tokens is not None and output_tokens is not None:
        total_tokens = int(input_tokens) + int(output_tokens)
    return Usage(input_tokens=input_tokens, output_tokens=output_tokens, total_tokens=total_tokens)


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
        on_snapshot: Callable[[str], None],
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

        text = ""
        usage = Usage()
        resulting_thread_id = thread_id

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
                        resulting_thread_id = started_thread
                    continue

                if event_type in {"item.started", "item.updated", "item.completed"}:
                    item = event.get("item") or {}
                    item_text = _extract_text_from_item(item)
                    if item_text:
                        text = _merge_streaming_text(text, item_text)
                        on_snapshot(text)
                    continue

                if event_type == "turn.completed":
                    usage = _extract_usage_from_event(event)
                    continue

                if event_type in {"error", "turn.failed"}:
                    raise RuntimeError(f"codex exec stream error: {event}")

            rc = proc.wait(timeout=self.settings.request_timeout_sec * 10)
            stderr_thread.join(timeout=2)
            if rc != 0:
                stderr_preview = "\n".join(stderr_lines[-20:])
                raise RuntimeError(f"codex exec failed (rc={rc})\n{stderr_preview}")

            return StreamResult(text=text, usage=usage, thread_id=resulting_thread_id)
        finally:
            if proc.poll() is None:
                proc.kill()
