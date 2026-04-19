# Feishu Slash Command Routing Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Route native-style Codex slash commands away from the Feishu card streaming path, make `/new` actually clear the stored Codex thread, and return plain-text command responses instead of cards.

**Architecture:** Add a dedicated slash-command parser and classifier in the bridge entry path before any patch-streaming session is created. Keep `/new` as a true session-control command that deletes the stored thread mapping, and implement a local plain-text compatibility layer for the other verified desktop commands because `codex exec` slash passthrough is not reliable in this environment.

**Tech Stack:** Python 3, unittest, existing Feishu reply API, Codex CLI thread store, long-connection bridge

---

### Task 1: Add failing tests for slash-command routing

**Files:**
- Modify: `tests/test_longconn_bridge.py`
- Test: `tests/test_longconn_bridge.py`

- [ ] **Step 1: Write failing tests for parsing and classifying slash commands**

```python
class SlashCommandTests(unittest.TestCase):
    def test_parse_slash_command_normalizes_aliases(self) -> None:
        bridge = CodexFeishuBridge(make_settings())

        command = bridge._parse_slash_command("/plan high")

        self.assertEqual(command.name, "plan-mode")
        self.assertEqual(command.arguments, "high")

    def test_classify_slash_command_routes_new_to_session_control(self) -> None:
        bridge = CodexFeishuBridge(make_settings())
        command = bridge._parse_slash_command("/new")

        self.assertEqual(bridge._classify_slash_command(command), "session_control")
```

- [ ] **Step 2: Write failing tests for `/new` thread reset and direct text reply**

```python
    def test_process_message_handles_new_without_starting_card_session(self) -> None:
        bridge = CodexFeishuBridge(make_settings())
        bridge.thread_store.set("p2p:oc_test_chat", "thread_old")
        bridge.feishu = Mock()
        bridge.streamer = Mock()

        bridge._process_message(_make_message("/new"))

        bridge.thread_store.get("p2p:oc_test_chat")
        bridge.feishu.send_text_reply.assert_called()
        bridge.streamer.stream_text.assert_not_called()
```

- [ ] **Step 3: Write failing tests for route-2 plain-text commands**

```python
    def test_model_command_replies_with_plain_text_not_card(self) -> None:
        bridge = CodexFeishuBridge(make_settings())
        bridge.feishu = Mock()
        bridge.streamer = Mock()

        bridge._process_message(_make_message("/model"))

        bridge.feishu.send_text_reply.assert_called_once()
        bridge.streamer.stream_text.assert_not_called()
```

- [ ] **Step 4: Run the targeted tests and verify they fail for missing routing**

Run: `cd /Volumes/SystemDisk/Workspace/codex-feishu-stream-bridge && python -m unittest tests.test_longconn_bridge.SlashCommandTests -v`

Expected: FAIL because the bridge does not yet parse or intercept slash commands.

### Task 2: Implement slash-command parsing and compatibility replies

**Files:**
- Modify: `app/bridge.py`
- Test: `tests/test_longconn_bridge.py`

- [ ] **Step 1: Add a small slash-command model and fixed command catalog**

```python
@dataclass(frozen=True)
class SlashCommand:
    raw_name: str
    name: str
    arguments: str = ""
```

```python
_COMMAND_ALIASES = {
    "plan": "plan-mode",
    "fast": "speed",
}
_SESSION_CONTROL_COMMANDS = {"new"}
_PLAIN_TEXT_COMMANDS = {
    "compact",
    "control",
    "feedback",
    "fork",
    "ide-context",
    "mcp",
    "memories",
    "model",
    "personality",
    "plan-mode",
    "prompts",
    "reasoning",
    "speed",
    "status",
}
```

- [ ] **Step 2: Parse slash commands before any card session is created**

```python
command = self._parse_slash_command(msg.text)
if command is not None:
    self._handle_slash_command(msg, command, session_key=session_key)
    return
```

- [ ] **Step 3: Implement `/new` as real session reset**

```python
if route == "session_control":
    self.thread_store.delete(session_key)
    self.feishu.send_text_reply(
        reply_to_message_id=msg.message_id,
        text="已创建新会话。下一条普通消息会从空上下文开始。",
        reply_in_thread=self._should_reply_in_thread(msg),
    )
    return
```

- [ ] **Step 4: Implement route-2 plain-text compatibility replies**

```python
def _render_slash_command_reply(self, command: SlashCommand, *, session_key: str) -> str:
    if command.name == "model":
        return f"/model\\n当前模型: {self._format_model_name(self.settings.codex_model)}"
    if command.name == "status":
        thread_id = self.thread_store.get(session_key) or "none"
        return f"/status\\n会话: {session_key}\\nthread_id: {thread_id}"
```

- [ ] **Step 5: Return unsupported text for unknown slash commands**

```python
return f"不支持的命令: /{command.raw_name}"
```

- [ ] **Step 6: Run the targeted slash-command tests until green**

Run: `cd /Volumes/SystemDisk/Workspace/codex-feishu-stream-bridge && python -m unittest tests.test_longconn_bridge.SlashCommandTests -v`

Expected: PASS.

### Task 3: Regression coverage for the normal streaming path

**Files:**
- Modify: `tests/test_longconn_bridge.py`
- Test: `tests/test_longconn_bridge.py`

- [ ] **Step 1: Add a regression test proving normal messages still create a patch session**

```python
    def test_normal_message_still_uses_streaming_card_path(self) -> None:
        bridge = CodexFeishuBridge(make_settings())
        bridge.feishu = Mock()
        bridge.streamer = Mock()
        bridge.streamer.stream_text.return_value = TurnSnapshot(answer_text="ok")

        with patch("app.bridge.PatchStreamingSession") as session_cls:
            bridge._process_message(_make_message("hello"))

        session_cls.assert_called_once()
```

- [ ] **Step 2: Run the full test module**

Run: `cd /Volumes/SystemDisk/Workspace/codex-feishu-stream-bridge && python -m unittest tests.test_longconn_bridge -v`

Expected: PASS with the new slash-command coverage plus the existing card and long-connection tests.

### Task 4: Final verification and commit

**Files:**
- Modify: `app/bridge.py`
- Modify: `tests/test_longconn_bridge.py`
- Create: `docs/superpowers/plans/2026-04-19-feishu-slash-command-routing.md`

- [ ] **Step 1: Run full project verification**

Run: `cd /Volumes/SystemDisk/Workspace/codex-feishu-stream-bridge && python -m unittest discover -s tests -v`

Expected: PASS with zero failures.

- [ ] **Step 2: Run syntax verification**

Run: `cd /Volumes/SystemDisk/Workspace/codex-feishu-stream-bridge && PYTHONPYCACHEPREFIX=/tmp/codex-feishu-pyc .venv/bin/python -m py_compile app/*.py tests/*.py`

Expected: PASS with no syntax errors.

- [ ] **Step 3: Commit the routing change**

```bash
cd /Volumes/SystemDisk/Workspace/codex-feishu-stream-bridge
git add app/bridge.py tests/test_longconn_bridge.py docs/superpowers/plans/2026-04-19-feishu-slash-command-routing.md
git commit -m "feat: route slash commands outside feishu cards"
```
