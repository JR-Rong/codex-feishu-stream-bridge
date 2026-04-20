from __future__ import annotations

import json
import os
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock
from unittest.mock import patch

from dataclasses import replace
from datetime import datetime, timedelta, timezone

from app.bridge import CodexFeishuBridge, IncomingMessage
from app.codex_exec_stream import CodexExecStreamer, ToolEvent, TurnSnapshot, Usage, watch_rollout_transcript
from app.config import Settings, load_settings
from app.feishu import PatchStreamingSession, build_card_content


def make_settings() -> Settings:
    return Settings(
        feishu_app_id="cli_test_app",
        feishu_app_secret="sec_test_secret",
        feishu_domain="feishu",
        feishu_stream_mode="patch",
        feishu_reply_in_thread=True,
        feishu_require_mention=False,
        feishu_ack_reaction="OK",
        codex_model="gpt-5.4",
        codex_bin="codex",
        codex_workdir="/tmp",
        codex_profile=None,
        codex_home=None,
        codex_exec_extra_args=[],
        codex_thread_store_file="/tmp/test-thread-store.json",
        update_interval_sec=0.1,
        request_timeout_sec=60.0,
        log_level="INFO",
    )


def make_message(text: str, *, message_id: str = "om_test_msg") -> IncomingMessage:
    return IncomingMessage(
        message_id=message_id,
        chat_id="oc_test_chat",
        chat_type="p2p",
        message_type="text",
        text=text,
        sender_open_id="ou_test_user",
        sender_type="user",
        mentioned=False,
        root_id=None,
    )


class _FakeStdStream:
    def __init__(self, lines: list[str]) -> None:
        self._lines = lines

    def __iter__(self):
        for line in self._lines:
            yield line


class _ScheduledFakeStdStream:
    def __init__(self, events: list[tuple[str, float, callable | None]]) -> None:
        self._events = events

    def __iter__(self):
        for line, delay_sec, callback in self._events:
            yield f"{line}\n"
            if callback is not None:
                callback()
            if delay_sec > 0:
                time.sleep(delay_sec)


class _FakeProcess:
    def __init__(self, lines: list[str]) -> None:
        self.stdout = _FakeStdStream([f"{line}\n" for line in lines])
        self.stderr = _FakeStdStream([])

    def wait(self, timeout: float | None = None) -> int:
        return 0

    def poll(self) -> int:
        return 0

    def kill(self) -> None:
        return None


class _ScheduledFakeProcess:
    def __init__(self, events: list[tuple[str, float, callable | None]]) -> None:
        self.stdout = _ScheduledFakeStdStream(events)
        self.stderr = _FakeStdStream([])

    def wait(self, timeout: float | None = None) -> int:
        return 0

    def poll(self) -> int:
        return 0

    def kill(self) -> None:
        return None


class BridgeAckTests(unittest.TestCase):
    def test_send_ack_reply_uses_message_reaction(self) -> None:
        bridge = CodexFeishuBridge(make_settings())
        bridge.feishu = Mock()
        msg = make_message("hello")

        bridge._send_ack_reply(msg)

        bridge.feishu.add_message_reaction.assert_called_once_with(
            message_id="om_test_msg",
            emoji_type="OK",
        )

    def test_private_chat_does_not_reply_in_thread(self) -> None:
        bridge = CodexFeishuBridge(make_settings())
        msg = make_message("hello")

        self.assertFalse(bridge._should_reply_in_thread(msg))
        self.assertEqual(bridge._reply_target_message_id(msg), "om_test_msg")

    def test_format_footer_matches_requested_template(self) -> None:
        bridge = CodexFeishuBridge(make_settings())
        usage = Usage(
            input_tokens=241000,
            output_tokens=5000,
            total_tokens=246000,
            cached_input_tokens=0,
        )

        with patch("app.bridge.datetime") as mocked_datetime:
            mocked_datetime.now.return_value = datetime(
                2026, 4, 19, 18, 0, 0, tzinfo=timezone(timedelta(hours=8))
            )
            footer = bridge._format_footer(usage=usage, elapsed_sec=98.0, status="completed")

        self.assertEqual(
            footer,
            "已完成 · 耗时 1m 38s · gpt5.4 · 2026-04-19 18:00:00\n"
            "↑ 241.0k ↓ 5.0k · 缓存 0/241.0k (0%) · 上下文 241.0k/1.0m (24%)",
        )

    def test_format_footer_uses_running_status_during_stream(self) -> None:
        bridge = CodexFeishuBridge(make_settings())

        with patch("app.bridge.datetime") as mocked_datetime:
            mocked_datetime.now.return_value = datetime(
                2026, 4, 19, 18, 0, 0, tzinfo=timezone(timedelta(hours=8))
            )
            footer = bridge._format_footer(usage=None, elapsed_sec=3.0, status="running")

        self.assertEqual(
            footer,
            "未完成 · 耗时 3s · gpt5.4 · 2026-04-19 18:00:00\n"
            "↑ 0 ↓ 0 · 缓存 0/0 (0%) · 上下文 0/1.0m (0%)",
        )

    def test_format_footer_uses_model_and_context_from_usage(self) -> None:
        bridge = CodexFeishuBridge(make_settings())
        usage = Usage(
            input_tokens=180000,
            output_tokens=500,
            total_tokens=180500,
            cached_input_tokens=0,
            model="gpt-5.3-codex",
            context_window=258400,
        )

        with patch("app.bridge.datetime") as mocked_datetime:
            mocked_datetime.now.return_value = datetime(
                2026, 4, 19, 18, 0, 0, tzinfo=timezone(timedelta(hours=8))
            )
            footer = bridge._format_footer(usage=usage, elapsed_sec=98.0, status="completed")

        self.assertEqual(
            footer,
            "已完成 · 耗时 1m 38s · gpt5.3codex · 2026-04-19 18:00:00\n"
            "↑ 180.0k ↓ 500 · 缓存 0/180.0k (0%) · 上下文 180.0k/258.4k (70%)",
        )

    def test_format_footer_context_does_not_exceed_max_percent(self) -> None:
        bridge = CodexFeishuBridge(make_settings())
        usage = Usage(
            input_tokens=1_600_000,
            output_tokens=5000,
            total_tokens=1_605_000,
            cached_input_tokens=1_400_000,
            model="gpt5.4",
            context_window=1_000_000,
        )

        with patch("app.bridge.datetime") as mocked_datetime:
            mocked_datetime.now.return_value = datetime(
                2026, 4, 19, 23, 25, 19, tzinfo=timezone(timedelta(hours=8))
            )
            footer = bridge._format_footer(usage=usage, elapsed_sec=100.0, status="completed")

        self.assertIn("上下文 1.6m/1.6m (100%)", footer)


class ConfigTests(unittest.TestCase):
    def test_load_settings_defaults_to_100ms_stream_updates(self) -> None:
        env = {
            "FEISHU_APP_ID": "cli_test_app",
            "FEISHU_APP_SECRET": "sec_test_secret",
        }

        with patch.dict("os.environ", env, clear=True):
            settings = load_settings()

        self.assertEqual(settings.update_interval_sec, 0.1)


class SlashCommandTests(unittest.TestCase):
    def test_parse_slash_command_normalizes_aliases(self) -> None:
        bridge = CodexFeishuBridge(make_settings())

        command = bridge._parse_slash_command("/plan high")

        self.assertIsNotNone(command)
        assert command is not None
        self.assertEqual(command.raw_name, "plan")
        self.assertEqual(command.name, "plan-mode")
        self.assertEqual(command.arguments, "high")

    def test_slash_command_catalog_matches_supported_routes(self) -> None:
        bridge = CodexFeishuBridge(make_settings())

        catalog = bridge._slash_command_catalog()

        self.assertEqual(set(catalog["1"]), {"/new"})
        self.assertEqual(
            set(catalog["2"]),
            {
                "/compact",
                "/control",
                "/feedback",
                "/fork",
                "/ide-context",
                "/mcp",
                "/memories",
                "/model",
                "/personality",
                "/plan",
                "/plan-mode",
                "/prompts:<id>",
                "/reasoning",
                "/speed",
                "/fast",
                "/status",
            },
        )
        self.assertEqual(
            set(catalog["A"]),
            {
                "/help",
                "/review",
                "/hotkey-window-new",
                "/hotkey-window-resume",
                "/hotkey-window-select-project",
                "/<unknown>",
            },
        )

    def test_process_message_handles_new_without_starting_card_session(self) -> None:
        bridge = CodexFeishuBridge(make_settings())
        bridge.thread_store.set("p2p:oc_test_chat", "thread_old")
        bridge.feishu = Mock()
        bridge.streamer = Mock()

        with patch("app.bridge.PatchStreamingSession") as session_cls:
            bridge._process_message(make_message("/new"))

        self.assertIsNone(bridge.thread_store.get("p2p:oc_test_chat"))
        bridge.feishu.send_text_reply.assert_called_once()
        bridge.streamer.stream_text.assert_not_called()
        session_cls.assert_not_called()

    def test_new_command_clears_stored_thread_for_next_normal_message(self) -> None:
        bridge = CodexFeishuBridge(make_settings())
        bridge.thread_store.set("p2p:oc_test_chat", "thread_old")
        bridge.feishu = Mock()
        bridge.streamer = Mock()
        bridge.streamer.stream_text.return_value = TurnSnapshot(
            answer_text="fresh session",
            thread_id="thread_new",
            usage=Usage(input_tokens=10, output_tokens=2, total_tokens=12),
        )

        with patch("app.bridge.PatchStreamingSession") as session_cls:
            bridge._process_message(make_message("/new"))
            bridge._process_message(make_message("hello", message_id="om_test_msg_2"))

        bridge.streamer.stream_text.assert_called_once_with(
            prompt="hello",
            on_snapshot=unittest.mock.ANY,
            thread_id=None,
        )
        session_cls.assert_called_once()

    def test_model_command_replies_with_plain_text_not_card(self) -> None:
        bridge = CodexFeishuBridge(make_settings())
        bridge.feishu = Mock()
        bridge.streamer = Mock()

        with patch("app.bridge.PatchStreamingSession") as session_cls:
            bridge._process_message(make_message("/model"))

        bridge.feishu.send_text_reply.assert_called_once()
        bridge.streamer.stream_text.assert_not_called()
        session_cls.assert_not_called()

    def test_unknown_slash_command_replies_with_plain_text_error(self) -> None:
        bridge = CodexFeishuBridge(make_settings())
        bridge.feishu = Mock()
        bridge.streamer = Mock()

        with patch("app.bridge.PatchStreamingSession") as session_cls:
            bridge._process_message(make_message("/does-not-exist"))

        bridge.feishu.send_text_reply.assert_called_once()
        bridge.streamer.stream_text.assert_not_called()
        session_cls.assert_not_called()

    def test_normal_message_still_uses_streaming_card_path(self) -> None:
        bridge = CodexFeishuBridge(make_settings())
        bridge.feishu = Mock()
        bridge.streamer = Mock()
        bridge.streamer.stream_text.return_value = TurnSnapshot(
            answer_text="ok",
            usage=Usage(input_tokens=4, output_tokens=2, total_tokens=6),
        )

        with patch("app.bridge.PatchStreamingSession") as session_cls:
            session_instance = session_cls.return_value
            bridge._process_message(make_message("hello"))

        session_cls.assert_called_once()
        session_instance.start.assert_called_once_with()
        bridge.feishu.send_text_reply.assert_not_called()

    def test_process_message_refreshes_footer_periodically_while_stream_runs(self) -> None:
        bridge = CodexFeishuBridge(make_settings())
        bridge.feishu = Mock()
        bridge.footer_refresh_sec = 0.01
        update_calls: list[str | None] = []

        class _FakeSession:
            def __init__(self, **kwargs) -> None:
                self.kwargs = kwargs

            def start(self) -> None:
                return None

            def update(self, snapshot: TurnSnapshot, *, footer_note: str | None = None) -> None:
                update_calls.append(footer_note)

            def close(self, *, final_snapshot: TurnSnapshot, footer_note: str, ok: bool) -> None:
                return None

        def fake_stream_text(*, prompt: str, on_snapshot, thread_id: str | None = None) -> TurnSnapshot:
            on_snapshot(TurnSnapshot(answer_text="partial"))
            time.sleep(0.03)
            return TurnSnapshot(
                answer_text="done",
                usage=Usage(input_tokens=10, output_tokens=2, total_tokens=12),
                thread_id="thread_new",
            )

        bridge.streamer = Mock()
        bridge.streamer.stream_text.side_effect = fake_stream_text

        with patch("app.bridge.PatchStreamingSession", _FakeSession):
            bridge._process_message(make_message("hello"))

        self.assertGreaterEqual(len(update_calls), 2)


class StreamParserTests(unittest.TestCase):
    def test_stream_text_separates_answer_reasoning_and_tools(self) -> None:
        streamer = CodexExecStreamer(make_settings())
        lines = [
            json.dumps({"type": "thread.started", "thread_id": "thread_123"}),
            json.dumps({"type": "item.completed", "item": {"id": "rs_1", "type": "reasoning", "text": "Inspecting repo"}}),
            json.dumps(
                {
                    "type": "item.completed",
                    "item": {
                        "id": "call_1",
                        "type": "tool_call",
                        "tool_name": "exec_command",
                        "arguments": {"cmd": "pwd"},
                    },
                }
            ),
            json.dumps(
                {
                    "type": "item.completed",
                    "item": {
                        "id": "out_1",
                        "type": "tool_result",
                        "tool_call_id": "call_1",
                        "output": "/tmp/workspace",
                    },
                }
            ),
            json.dumps({"type": "item.completed", "item": {"id": "msg_1", "type": "agent_message", "text": "final answer"}}),
            json.dumps({"type": "turn.completed", "usage": {"input_tokens": 10, "output_tokens": 5}}),
        ]
        snapshots: list[object] = []

        with patch("app.codex_exec_stream.subprocess.Popen", return_value=_FakeProcess(lines)):
            result = streamer.stream_text(
                prompt="hello",
                thread_id=None,
                on_snapshot=lambda snapshot: snapshots.append(snapshot),
            )

        self.assertEqual(result.answer_text, "final answer")
        self.assertEqual(result.reasoning_text, "Inspecting repo")
        self.assertEqual(result.thread_id, "thread_123")
        self.assertEqual(len(result.tool_events), 1)
        self.assertEqual(result.tool_events[0].tool_name, "exec_command")
        self.assertEqual(result.tool_events[0].status, "completed")
        self.assertEqual(result.tool_events[0].input_summary, "pwd")
        self.assertEqual(result.tool_events[0].output_summary, "/tmp/workspace")
        self.assertGreaterEqual(len(snapshots), 3)

    def test_stream_text_keeps_failure_details_for_failed_tool(self) -> None:
        streamer = CodexExecStreamer(make_settings())
        lines = [
            json.dumps(
                {
                    "type": "item.completed",
                    "item": {
                        "id": "call_1",
                        "type": "tool_call",
                        "tool_name": "exec_command",
                        "arguments": {"cmd": "bad"},
                    },
                }
            ),
            json.dumps(
                {
                    "type": "item.completed",
                    "item": {
                        "id": "out_1",
                        "type": "tool_result",
                        "tool_call_id": "call_1",
                        "is_error": True,
                        "output": "permission denied",
                    },
                }
            ),
            json.dumps({"type": "turn.completed", "usage": {"input_tokens": 1, "output_tokens": 1}}),
        ]

        with patch("app.codex_exec_stream.subprocess.Popen", return_value=_FakeProcess(lines)):
            result = streamer.stream_text(
                prompt="hello",
                thread_id=None,
                on_snapshot=lambda snapshot: None,
            )

        self.assertEqual(len(result.tool_events), 1)
        self.assertEqual(result.tool_events[0].status, "failed")
        self.assertIn("permission denied", result.tool_events[0].error_text or "")
        self.assertIn("bad", result.tool_events[0].input_detail or "")

    def test_stream_text_uses_commentary_and_response_items_for_reasoning_and_tools(self) -> None:
        streamer = CodexExecStreamer(make_settings())
        lines = [
            json.dumps({"type": "thread.started", "thread_id": "thread_123"}),
            json.dumps(
                {
                    "type": "event_msg",
                    "payload": {
                        "type": "agent_message",
                        "message": "Inspecting repo structure",
                        "phase": "commentary",
                    },
                }
            ),
            json.dumps(
                {
                    "type": "response_item",
                    "payload": {
                        "type": "function_call",
                        "call_id": "call_1",
                        "name": "exec_command",
                        "arguments": "{\"cmd\":\"pwd\"}",
                    },
                }
            ),
            json.dumps(
                {
                    "type": "response_item",
                    "payload": {
                        "type": "function_call_output",
                        "call_id": "call_1",
                        "output": "/tmp/workspace",
                    },
                }
            ),
            json.dumps(
                {
                    "type": "event_msg",
                    "payload": {
                        "type": "agent_message",
                        "message": "final answer",
                        "phase": "final_answer",
                    },
                }
            ),
            json.dumps({"type": "turn.completed", "usage": {"input_tokens": 10, "output_tokens": 5}}),
        ]

        with patch("app.codex_exec_stream.subprocess.Popen", return_value=_FakeProcess(lines)):
            result = streamer.stream_text(
                prompt="hello",
                thread_id=None,
                on_snapshot=lambda snapshot: None,
            )

        self.assertEqual(result.answer_text, "final answer")
        self.assertEqual(result.reasoning_text, "Inspecting repo structure")
        self.assertEqual(result.thread_id, "thread_123")
        self.assertEqual(len(result.tool_events), 1)
        self.assertEqual(result.tool_events[0].tool_name, "exec_command")
        self.assertEqual(result.tool_events[0].status, "completed")
        self.assertEqual(result.tool_events[0].input_summary, "pwd")
        self.assertEqual(result.tool_events[0].output_summary, "/tmp/workspace")

    def test_stream_text_captures_web_search_calls_as_tool_events(self) -> None:
        streamer = CodexExecStreamer(make_settings())
        lines = [
            json.dumps(
                {
                    "type": "response_item",
                    "payload": {
                        "type": "web_search_call",
                        "status": "completed",
                        "action": {
                            "type": "search",
                            "query": "weather: Beijing, China",
                            "queries": ["weather: Beijing, China"],
                        },
                    },
                }
            ),
            json.dumps({"type": "turn.completed", "usage": {"input_tokens": 3, "output_tokens": 1}}),
        ]

        with patch("app.codex_exec_stream.subprocess.Popen", return_value=_FakeProcess(lines)):
            result = streamer.stream_text(
                prompt="hello",
                thread_id=None,
                on_snapshot=lambda snapshot: None,
            )

        self.assertEqual(len(result.tool_events), 1)
        self.assertEqual(result.tool_events[0].tool_name, "web_search")
        self.assertEqual(result.tool_events[0].status, "completed")
        self.assertEqual(result.tool_events[0].input_summary, "weather: Beijing, China")

    def test_stream_text_captures_legacy_stdout_web_search_items(self) -> None:
        streamer = CodexExecStreamer(make_settings())
        lines = [
            json.dumps(
                {
                    "type": "item.started",
                    "item": {
                        "id": "item_0",
                        "type": "web_search",
                        "query": "",
                        "action": {"type": "other"},
                    },
                }
            ),
            json.dumps(
                {
                    "type": "item.completed",
                    "item": {
                        "id": "item_0",
                        "type": "web_search",
                        "query": "weather: Beijing, China",
                        "action": {
                            "type": "search",
                            "query": "weather: Beijing, China",
                            "queries": ["weather: Beijing, China"],
                        },
                    },
                }
            ),
            json.dumps({"type": "turn.completed", "usage": {"input_tokens": 3, "output_tokens": 1}}),
        ]

        with patch("app.codex_exec_stream.subprocess.Popen", return_value=_FakeProcess(lines)):
            result = streamer.stream_text(
                prompt="hello",
                thread_id=None,
                on_snapshot=lambda snapshot: None,
            )

        self.assertEqual(len(result.tool_events), 1)
        self.assertEqual(result.tool_events[0].tool_name, "web_search")
        self.assertEqual(result.tool_events[0].status, "completed")
        self.assertEqual(result.tool_events[0].input_summary, "weather: Beijing, China")

    def test_stream_text_captures_web_search_open_page_calls(self) -> None:
        streamer = CodexExecStreamer(make_settings())
        lines = [
            json.dumps(
                {
                    "type": "response_item",
                    "payload": {
                        "type": "web_search_call",
                        "status": "completed",
                        "action": {
                            "type": "search",
                            "query": "weather: Beijing",
                        },
                    },
                }
            ),
            json.dumps(
                {
                    "type": "response_item",
                    "payload": {
                        "type": "web_search_call",
                        "status": "completed",
                        "action": {
                            "type": "open_page",
                            "url": "https://www.timeanddate.com/weather/%402034754/ext",
                        },
                    },
                }
            ),
            json.dumps({"type": "turn.completed", "usage": {"input_tokens": 3, "output_tokens": 1}}),
        ]

        with patch("app.codex_exec_stream.subprocess.Popen", return_value=_FakeProcess(lines)):
            result = streamer.stream_text(
                prompt="hello",
                thread_id=None,
                on_snapshot=lambda snapshot: None,
            )

        self.assertEqual(len(result.tool_events), 2)
        self.assertEqual(result.tool_events[0].tool_name, "web_search")
        self.assertEqual(result.tool_events[0].input_summary, "weather: Beijing")
        self.assertEqual(result.tool_events[1].tool_name, "open_page")
        self.assertEqual(
            result.tool_events[1].input_summary,
            "https://www.timeanddate.com/weather/%402034754/ext",
        )

    def test_stream_text_updates_usage_from_token_count_events(self) -> None:
        streamer = CodexExecStreamer(make_settings())
        lines = [
            json.dumps(
                {
                    "type": "event_msg",
                    "payload": {
                        "type": "token_count",
                        "info": {
                            "total_token_usage": {
                                "input_tokens": 22559,
                                "cached_input_tokens": 18816,
                                "output_tokens": 346,
                                "total_tokens": 22905,
                            }
                        },
                    },
                }
            ),
            json.dumps({"type": "event_msg", "payload": {"type": "agent_message", "message": "done", "phase": "final_answer"}}),
        ]

        snapshots: list[TurnSnapshot] = []
        with patch("app.codex_exec_stream.subprocess.Popen", return_value=_FakeProcess(lines)):
            result = streamer.stream_text(
                prompt="hello",
                thread_id=None,
                on_snapshot=lambda snapshot: snapshots.append(snapshot),
            )

        self.assertEqual(result.usage.input_tokens, 22559)
        self.assertEqual(result.usage.cached_input_tokens, 18816)
        self.assertEqual(result.usage.output_tokens, 346)
        self.assertEqual(result.usage.total_tokens, 22905)
        self.assertTrue(any(snapshot.usage.total_tokens == 22905 for snapshot in snapshots))

    def test_stream_text_infers_model_and_context_window_from_events(self) -> None:
        streamer = CodexExecStreamer(make_settings())
        lines = [
            json.dumps({"type": "turn_context", "payload": {"model": "gpt-5.3-codex", "model_context_window": 258400}}),
            json.dumps(
                {
                    "type": "event_msg",
                    "payload": {
                        "type": "token_count",
                        "info": {
                            "last_token_usage": {
                                "input_tokens": 180000,
                                "cached_input_tokens": 120000,
                                "output_tokens": 500,
                                "total_tokens": 180500,
                            },
                            "total_token_usage": {
                                "input_tokens": 300,
                                "cached_input_tokens": 200,
                                "output_tokens": 5,
                                "total_tokens": 305,
                            },
                            "model_context_window": 258400,
                            "model": "gpt-5.3-codex",
                        },
                    },
                }
            ),
            json.dumps({"type": "event_msg", "payload": {"type": "agent_message", "message": "done", "phase": "final_answer"}}),
            json.dumps({"type": "turn.completed", "usage": {"input_tokens": 300, "output_tokens": 5}}),
        ]

        with patch("app.codex_exec_stream.subprocess.Popen", return_value=_FakeProcess(lines)):
            result = streamer.stream_text(
                prompt="hello",
                thread_id=None,
                on_snapshot=lambda snapshot: None,
            )

        self.assertEqual(result.usage.model, "gpt-5.3-codex")
        self.assertEqual(result.usage.context_window, 258400)
        self.assertEqual(result.usage.input_tokens, 300)

    def test_stream_text_reads_commentary_from_rollout_transcript(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            sessions_dir = os.path.join(tmpdir, "sessions", "2026", "04", "19")
            os.makedirs(sessions_dir, exist_ok=True)
            rollout_path = os.path.join(
                sessions_dir,
                "rollout-2026-04-19T14-22-32-thread_123.jsonl",
            )
            with open(rollout_path, "w", encoding="utf-8") as handle:
                handle.write(
                    json.dumps(
                        {
                            "type": "session_meta",
                            "payload": {"id": "thread_123", "cwd": "/tmp"},
                        },
                        ensure_ascii=False,
                    )
                    + "\n"
                )

            settings = replace(make_settings(), codex_home=tmpdir)
            streamer = CodexExecStreamer(settings)

            def append_transcript() -> None:
                with open(rollout_path, "a", encoding="utf-8") as handle:
                    handle.write(
                        json.dumps(
                            {
                                "type": "event_msg",
                                "payload": {
                                    "type": "agent_message",
                                    "phase": "commentary",
                                    "message": "Inspecting weather sources",
                                },
                            },
                            ensure_ascii=False,
                        )
                        + "\n"
                    )

            events = [
                (json.dumps({"type": "thread.started", "thread_id": "thread_123"}), 0.2, append_transcript),
                (json.dumps({"type": "item.completed", "item": {"id": "item_0", "type": "agent_message", "text": "final"}}), 0.0, None),
                (json.dumps({"type": "turn.completed", "usage": {"input_tokens": 1, "output_tokens": 1}}), 0.0, None),
            ]

            with patch("app.codex_exec_stream.subprocess.Popen", return_value=_ScheduledFakeProcess(events)):
                result = streamer.stream_text(
                    prompt="hello",
                    thread_id=None,
                    on_snapshot=lambda snapshot: None,
                )

        self.assertEqual(result.reasoning_text, "Inspecting weather sources")
        self.assertEqual(result.answer_text, "final")


class CardRendererTests(unittest.TestCase):
    def test_build_card_content_keeps_collapsible_reasoning_panel_while_running(self) -> None:
        snapshot = TurnSnapshot(
            answer_text="final answer",
            reasoning_text="Inspecting files",
            tool_events=[
                ToolEvent(
                    item_id="tool_1",
                    tool_name="exec_command",
                    status="completed",
                    input_summary="pwd",
                    output_summary="/tmp",
                )
            ],
        )

        card = build_card_content(
            snapshot=snapshot,
            header_title="Codex Stream",
            footer_note="line 1\nline 2",
        )

        elements = card["body"]["elements"]
        self.assertEqual(elements[0]["tag"], "collapsible_panel")
        self.assertEqual(elements[1]["tag"], "markdown")
        self.assertEqual(elements[0]["header"]["title"]["content"], "💭思考中")
        self.assertIn("Reasoning", elements[0]["elements"][0]["content"])
        self.assertIn("Tools", elements[0]["elements"][1]["content"])

    def test_build_card_content_marks_reasoning_done_in_final_card(self) -> None:
        snapshot = TurnSnapshot(answer_text="final answer", reasoning_text="done")

        card = build_card_content(
            snapshot=snapshot,
            header_title="Codex Stream",
            footer_note="line 1\nline 2",
            ok=True,
        )

        elements = card["body"]["elements"]
        self.assertEqual(elements[0]["header"]["title"]["content"], "💭思考完了")

    def test_footer_uses_markdown_component_without_note_tag(self) -> None:
        snapshot = TurnSnapshot(answer_text="ok")

        card = build_card_content(
            snapshot=snapshot,
            header_title="Codex Stream",
            footer_note="line 1\nline 2",
            ok=True,
        )

        footer = card["body"]["elements"][-1]
        self.assertEqual(footer["tag"], "markdown")
        self.assertIn("grey", footer["content"])
        self.assertNotIn("note", [element["tag"] for element in card["body"]["elements"]])


class PatchStreamingSessionTests(unittest.TestCase):
    def test_close_marks_reasoning_done_in_final_card(self) -> None:
        api = Mock()
        session = PatchStreamingSession(
            api=api,
            chat_id="oc_test_chat",
            reply_to_message_id="om_test_msg",
            reply_in_thread=False,
            header_title="Codex Stream",
            footer_note="footer",
        )
        session.message_id = "om_reply"

        session.close(
            final_snapshot=TurnSnapshot(answer_text="answer", reasoning_text="reasoning"),
            footer_note="footer",
            ok=True,
        )

        card = api.patch_card_message.call_args.kwargs["card"]
        self.assertEqual(card["body"]["elements"][0]["tag"], "collapsible_panel")
        self.assertEqual(card["body"]["elements"][0]["header"]["title"]["content"], "💭思考完了")


class RolloutTranscriptWatcherTests(unittest.TestCase):
    def test_watch_rollout_transcript_emits_commentary_tool_and_usage(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            sessions_dir = os.path.join(tmpdir, "sessions", "2026", "04", "19")
            os.makedirs(sessions_dir, exist_ok=True)
            rollout_path = os.path.join(
                sessions_dir,
                "rollout-2026-04-19T14-22-32-thread_watch.jsonl",
            )
            with open(rollout_path, "w", encoding="utf-8") as handle:
                handle.write(
                    json.dumps(
                        {
                            "type": "session_meta",
                            "payload": {"id": "thread_watch", "cwd": "/tmp"},
                        },
                        ensure_ascii=False,
                    )
                    + "\n"
                )

            snapshot = TurnSnapshot(thread_id="thread_watch")
            lock = threading.Lock()
            stop_event = threading.Event()
            snapshots: list[TurnSnapshot] = []

            watcher = threading.Thread(
                target=watch_rollout_transcript,
                kwargs={
                    "codex_home": tmpdir,
                    "thread_id": "thread_watch",
                    "snapshot": snapshot,
                    "snapshot_lock": lock,
                    "on_snapshot": lambda next_snapshot: snapshots.append(next_snapshot),
                    "stop_event": stop_event,
                    "start_from_end": False,
                    "poll_interval_sec": 0.01,
                },
                daemon=True,
            )
            watcher.start()
            time.sleep(0.05)

            with open(rollout_path, "a", encoding="utf-8") as handle:
                handle.write(
                    json.dumps(
                        {
                            "type": "event_msg",
                            "payload": {
                                "type": "agent_message",
                                "phase": "commentary",
                                "message": "Inspecting sources",
                            },
                        },
                        ensure_ascii=False,
                    )
                    + "\n"
                )
                handle.write(
                    json.dumps(
                        {
                            "type": "response_item",
                            "payload": {
                                "type": "web_search_call",
                                "status": "completed",
                                "action": {
                                    "type": "open_page",
                                    "url": "https://example.com/weather",
                                },
                            },
                        },
                        ensure_ascii=False,
                    )
                    + "\n"
                )
                handle.write(
                    json.dumps(
                        {
                            "type": "event_msg",
                            "payload": {
                                "type": "token_count",
                                "info": {
                                    "total_token_usage": {
                                        "input_tokens": 10,
                                        "cached_input_tokens": 3,
                                        "output_tokens": 2,
                                        "total_tokens": 12,
                                    }
                                },
                            },
                        },
                        ensure_ascii=False,
                    )
                    + "\n"
                )
                handle.flush()

            deadline = time.time() + 1.0
            while time.time() < deadline and not snapshots:
                time.sleep(0.02)

            stop_event.set()
            watcher.join(timeout=1.0)

        self.assertTrue(snapshots)
        self.assertEqual(snapshots[-1].reasoning_text, "Inspecting sources")
        self.assertEqual(snapshots[-1].tool_events[0].tool_name, "open_page")
        self.assertEqual(snapshots[-1].usage.total_tokens, 12)


class LongConnHelpersTests(unittest.TestCase):
    def test_build_event_handler_registers_noop_handlers_for_noise_events(self) -> None:
        from unittest.mock import Mock, patch

        from app.longconn_main import build_event_handler

        builder = Mock()
        builder.register_p2_im_message_receive_v1.return_value = builder
        builder.register_p2_im_chat_access_event_bot_p2p_chat_entered_v1.return_value = builder
        builder.register_p2_im_message_reaction_created_v1.return_value = builder
        builder.build.return_value = "handler"

        with patch("app.longconn_main.lark.EventDispatcherHandler.builder", return_value=builder):
            result = build_event_handler(Mock(), make_settings())

        self.assertEqual(result, "handler")
        builder.register_p2_im_message_receive_v1.assert_called_once()
        builder.register_p2_im_chat_access_event_bot_p2p_chat_entered_v1.assert_called_once()
        builder.register_p2_im_message_reaction_created_v1.assert_called_once()

    def test_event_to_payload_preserves_message_receive_shape(self) -> None:
        from app.longconn_main import event_to_payload
        from lark_oapi.api.im.v1 import P2ImMessageReceiveV1

        event = P2ImMessageReceiveV1(
            {
                "schema": "2.0",
                "header": {"event_type": "im.message.receive_v1", "token": "token"},
                "event": {
                    "sender": {
                        "sender_id": {"open_id": "ou_test_user"},
                        "sender_type": "user",
                    },
                    "message": {
                        "message_id": "om_test_msg",
                        "chat_id": "oc_test_chat",
                        "chat_type": "p2p",
                        "message_type": "text",
                        "content": "{\"text\":\"hello\"}",
                        "mentions": [],
                    },
                },
            }
        )

        payload = event_to_payload(event)

        self.assertEqual(payload["header"]["event_type"], "im.message.receive_v1")
        self.assertEqual(payload["event"]["message"]["message_id"], "om_test_msg")
        self.assertEqual(payload["event"]["sender"]["sender_type"], "user")

    def test_build_message_handler_dispatches_bridge_work_async(self) -> None:
        from unittest.mock import patch

        from app.longconn_main import build_message_handler
        from lark_oapi.api.im.v1 import P2ImMessageReceiveV1

        bridge = Mock()
        event = P2ImMessageReceiveV1(
            {
                "schema": "2.0",
                "header": {"event_type": "im.message.receive_v1", "token": "token"},
                "event": {
                    "sender": {
                        "sender_id": {"open_id": "ou_test_user"},
                        "sender_type": "user",
                    },
                    "message": {
                        "message_id": "om_test_msg",
                        "chat_id": "oc_test_chat",
                        "chat_type": "p2p",
                        "message_type": "text",
                        "content": "{\"text\":\"hello\"}",
                        "mentions": [],
                    },
                },
            }
        )

        with patch("app.longconn_main.threading.Thread") as thread_cls:
            handler = build_message_handler(bridge)
            handler(event)

        thread_cls.assert_called_once()
        thread_cls.return_value.start.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
