# Feishu Reasoning Card Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a streamed `reasoning` foldout with tool activity, smaller footer styling, and keep the long-connection reply path stable so the feature can later be packaged as a `launchd` service.

**Architecture:** Refactor the Codex stream parser to emit structured turn snapshots instead of one flattened text string, then render the full Feishu card from that state with patch-based updates. Keep the bridge responsible for throttling and footer generation, and defer `launchd` packaging until the functional card path is stable and verified.

**Tech Stack:** Python 3, unittest, Feishu/Lark message card JSON, existing long-connection runtime, Codex CLI JSON stream

---

### Task 1: Add failing parser tests for structured turn snapshots

**Files:**
- Modify: `tests/test_longconn_bridge.py`
- Test: `tests/test_longconn_bridge.py`

- [ ] **Step 1: Write failing tests for reasoning separation and tool event capture**

```python
class StreamParserTests(unittest.TestCase):
    def test_stream_text_separates_answer_reasoning_and_tools(self) -> None:
        settings = make_settings()
        streamer = CodexExecStreamer(settings)
        lines = [
            json.dumps({"type": "thread.started", "thread_id": "thread_123"}),
            json.dumps({"type": "item.completed", "item": {"id": "rs_1", "type": "reasoning", "text": "Inspecting repo"}}),
            json.dumps({"type": "item.completed", "item": {"id": "call_1", "type": "tool_call", "tool_name": "exec_command", "arguments": "{\"cmd\":\"pwd\"}"}}),
            json.dumps({"type": "item.completed", "item": {"id": "out_1", "type": "tool_result", "tool_call_id": "call_1", "output": "/tmp"}}),
            json.dumps({"type": "item.completed", "item": {"id": "msg_1", "type": "agent_message", "text": "final answer"}}),
            json.dumps({"type": "turn.completed", "usage": {"input_tokens": 10, "output_tokens": 5}}),
        ]
        result = _run_stream_for_test(streamer, lines)

        self.assertEqual(result.answer_text, "final answer")
        self.assertEqual(result.reasoning_text, "Inspecting repo")
        self.assertEqual(result.thread_id, "thread_123")
        self.assertEqual(len(result.tool_events), 1)
        self.assertEqual(result.tool_events[0].tool_name, "exec_command")
        self.assertEqual(result.tool_events[0].status, "completed")

    def test_stream_text_keeps_failure_details_for_failed_tool(self) -> None:
        settings = make_settings()
        streamer = CodexExecStreamer(settings)
        lines = [
            json.dumps({"type": "item.completed", "item": {"id": "call_1", "type": "tool_call", "tool_name": "exec_command", "arguments": "{\"cmd\":\"bad\"}"}}),
            json.dumps({"type": "item.completed", "item": {"id": "out_1", "type": "tool_result", "tool_call_id": "call_1", "is_error": True, "output": "permission denied"}}),
            json.dumps({"type": "turn.completed", "usage": {"input_tokens": 1, "output_tokens": 1}}),
        ]
        result = _run_stream_for_test(streamer, lines)

        self.assertEqual(result.tool_events[0].status, "failed")
        self.assertIn("permission denied", result.tool_events[0].error_text or "")
        self.assertIn("bad", result.tool_events[0].input_detail or "")
```

- [ ] **Step 2: Run the targeted tests to verify they fail for the missing structures**

Run: `cd /Volumes/SystemDisk/Workspace/codex-feishu-stream-bridge && python -m unittest tests.test_longconn_bridge.StreamParserTests -v`

Expected: FAIL because `CodexExecStreamer` does not yet expose structured answer/reasoning/tool state helpers.

- [ ] **Step 3: Commit the red test**

```bash
cd /Volumes/SystemDisk/Workspace/codex-feishu-stream-bridge
git add tests/test_longconn_bridge.py
git commit -m "test: cover structured codex stream snapshots"
```

### Task 2: Implement structured stream state in `codex_exec_stream.py`

**Files:**
- Modify: `app/codex_exec_stream.py`
- Test: `tests/test_longconn_bridge.py`

- [ ] **Step 1: Add dataclasses for turn snapshots and tool events**

```python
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
```

- [ ] **Step 2: Implement conservative event extraction helpers**

```python
def _update_snapshot_from_item(snapshot: TurnSnapshot, item: dict[str, Any]) -> bool:
    item_type = str(item.get("type", ""))
    if item_type == "agent_message":
        snapshot.answer_text = _merge_streaming_text(snapshot.answer_text, str(item.get("text") or "").strip())
        return True
    if item_type == "reasoning":
        snapshot.reasoning_text = _merge_streaming_text(snapshot.reasoning_text, str(item.get("text") or "").strip())
        return True
    if item_type == "tool_call":
        _upsert_tool_call(snapshot, item)
        return True
    if item_type in {"tool_result", "tool_output"}:
        _apply_tool_result(snapshot, item)
        return True
    return False
```

- [ ] **Step 3: Change `stream_text` to emit `TurnSnapshot` updates and return final structured result**

```python
def stream_text(
    self,
    *,
    prompt: str,
    on_snapshot: Callable[[TurnSnapshot], None],
    thread_id: str | None = None,
) -> StreamResult:
    snapshot = TurnSnapshot(thread_id=thread_id)
    ...
    if event_type == "thread.started":
        snapshot.thread_id = started_thread
        continue
    if event_type in {"item.started", "item.updated", "item.completed"} and _update_snapshot_from_item(snapshot, item):
        on_snapshot(copy.deepcopy(snapshot))
        continue
    if event_type == "turn.completed":
        snapshot.usage = _extract_usage_from_event(event)
```

- [ ] **Step 4: Run parser tests and the full test module to verify green**

Run: `cd /Volumes/SystemDisk/Workspace/codex-feishu-stream-bridge && python -m unittest tests.test_longconn_bridge -v`

Expected: PASS for the new stream parser tests and existing bridge tests.

- [ ] **Step 5: Commit the parser implementation**

```bash
cd /Volumes/SystemDisk/Workspace/codex-feishu-stream-bridge
git add app/codex_exec_stream.py tests/test_longconn_bridge.py
git commit -m "feat: structure codex stream reasoning and tool events"
```

### Task 3: Add failing card-renderer tests for reasoning foldout and smaller footer

**Files:**
- Modify: `tests/test_longconn_bridge.py`
- Test: `tests/test_longconn_bridge.py`

- [ ] **Step 1: Write failing tests for the card JSON shape**

```python
class CardRendererTests(unittest.TestCase):
    def test_build_card_content_renders_reasoning_foldout(self) -> None:
        snapshot = TurnSnapshot(
            answer_text="final answer",
            reasoning_text="Inspecting files",
            tool_events=[ToolEvent(item_id="1", tool_name="exec_command", status="completed", input_summary="pwd", output_summary="/tmp")],
        )

        card = build_card_content(
            snapshot=snapshot,
            header_title="Codex Stream",
            footer_note="footer line 1\\nfooter line 2",
            ok=True,
        )

        body = card["body"]["elements"]
        self.assertEqual(body[0]["tag"], "markdown")
        self.assertEqual(body[1]["tag"], "collapsible_panel")
        self.assertEqual(body[1]["header"]["title"]["content"], "reasoning")

    def test_footer_is_wrapped_in_small_text_container(self) -> None:
        snapshot = TurnSnapshot(answer_text="ok")
        card = build_card_content(snapshot=snapshot, header_title="Codex Stream", footer_note="f1\\nf2", ok=True)
        footer = card["body"]["elements"][-1]
        self.assertEqual(footer["tag"], "div")
        self.assertEqual(footer["text"]["tag"], "lark_md")
```

- [ ] **Step 2: Run targeted renderer tests to verify they fail**

Run: `cd /Volumes/SystemDisk/Workspace/codex-feishu-stream-bridge && python -m unittest tests.test_longconn_bridge.CardRendererTests -v`

Expected: FAIL because `build_card_content` still only accepts plain markdown text and renders a flat body.

- [ ] **Step 3: Commit the red renderer tests**

```bash
cd /Volumes/SystemDisk/Workspace/codex-feishu-stream-bridge
git add tests/test_longconn_bridge.py
git commit -m "test: cover reasoning foldout card rendering"
```

### Task 4: Implement card rendering and bridge integration

**Files:**
- Modify: `app/feishu.py`
- Modify: `app/bridge.py`
- Test: `tests/test_longconn_bridge.py`

- [ ] **Step 1: Refactor card rendering to accept structured state**

```python
def build_card_content(
    snapshot: TurnSnapshot,
    *,
    header_title: str,
    header_template: str = "blue",
    footer_note: str | None = None,
) -> dict[str, Any]:
    elements = [
        {"tag": "markdown", "content": snapshot.answer_text or "⏳ Thinking..."},
        _build_reasoning_panel(snapshot),
    ]
    if footer_note:
        elements.append({"tag": "hr"})
        elements.append(
            {
                "tag": "div",
                "text": {"tag": "lark_md", "content": f"<font color='grey'>{footer_note}</font>"},
            }
        )
```

- [ ] **Step 2: Add renderer helpers for reasoning and tools**

```python
def _build_reasoning_panel(snapshot: TurnSnapshot) -> dict[str, Any]:
    reasoning_text = snapshot.reasoning_text or "_No reasoning emitted yet._"
    tool_lines = _format_tool_lines(snapshot.tool_events)
    return {
        "tag": "collapsible_panel",
        "expanded": False,
        "header": {"title": {"tag": "plain_text", "content": "reasoning"}},
        "elements": [
            {"tag": "markdown", "content": f"**Reasoning**\\n{reasoning_text}"},
            {"tag": "markdown", "content": f"**Tools**\\n{tool_lines}"},
        ],
    }
```

- [ ] **Step 3: Update `PatchStreamingSession` and bridge callbacks to use `TurnSnapshot`**

```python
latest_snapshot = TurnSnapshot()

def on_snapshot(snapshot: TurnSnapshot) -> None:
    nonlocal latest_snapshot, last_update
    latest_snapshot = snapshot
    if now - last_update < self.settings.update_interval_sec:
        return
    session.update(snapshot)

...
session.close(final_snapshot=latest_snapshot, footer_note=final_footer, ok=ok)
```

- [ ] **Step 4: Force the reasoning-card path onto patch updates**

```python
session = PatchStreamingSession(
    api=self.feishu,
    chat_id=msg.chat_id,
    reply_to_message_id=reply_to_message_id,
    reply_in_thread=reply_in_thread,
    header_title="Codex Stream",
    footer_note=initial_footer,
)
```

- [ ] **Step 5: Run the full unit test module**

Run: `cd /Volumes/SystemDisk/Workspace/codex-feishu-stream-bridge && python -m unittest tests.test_longconn_bridge -v`

Expected: PASS, including card renderer and bridge behavior coverage.

- [ ] **Step 6: Commit the card integration**

```bash
cd /Volumes/SystemDisk/Workspace/codex-feishu-stream-bridge
git add app/bridge.py app/feishu.py tests/test_longconn_bridge.py
git commit -m "feat: stream reasoning foldout in feishu cards"
```

### Task 5: Add launchd packaging and docs after functional verification

**Files:**
- Modify: `README.md`
- Create: `scripts/install-launchd.sh`
- Create: `launchd/com.codex.feishu.stream.bridge.plist`

- [ ] **Step 1: Write failing docs/assertion test only if a repo convention exists; otherwise document and implement directly**

```text
No automated test exists for launchd packaging in this repo. Keep this task documentation-first and verify with file existence plus syntax inspection.
```

- [ ] **Step 2: Add a user-level LaunchAgent plist and install helper**

```bash
#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="/Volumes/SystemDisk/Workspace/codex-feishu-stream-bridge"
TARGET="$HOME/Library/LaunchAgents/com.codex.feishu.stream.bridge.plist"
cp "$PROJECT_DIR/launchd/com.codex.feishu.stream.bridge.plist" "$TARGET"
launchctl unload "$TARGET" >/dev/null 2>&1 || true
launchctl load "$TARGET"
launchctl kickstart -k "gui/$(id -u)/com.codex.feishu.stream.bridge"
```
```

- [ ] **Step 3: Document install, unload, restart, and log paths in `README.md`**

```markdown
## launchd

Install:

```bash
bash scripts/install-launchd.sh
```

Logs:

- `~/Library/Logs/codex-feishu-stream-bridge/stdout.log`
- `~/Library/Logs/codex-feishu-stream-bridge/stderr.log`
```

- [ ] **Step 4: Verify plist syntax and script shell syntax**

Run: `cd /Volumes/SystemDisk/Workspace/codex-feishu-stream-bridge && plutil -lint launchd/com.codex.feishu.stream.bridge.plist && bash -n scripts/install-launchd.sh`

Expected: `OK` from `plutil` and zero exit status from `bash -n`.

- [ ] **Step 5: Commit the service packaging**

```bash
cd /Volumes/SystemDisk/Workspace/codex-feishu-stream-bridge
git add README.md scripts/install-launchd.sh launchd/com.codex.feishu.stream.bridge.plist
git commit -m "feat: add launchd service packaging"
```

### Task 6: End-to-end verification for the completed feature

**Files:**
- Modify: `README.md` if manual-test notes are missing

- [ ] **Step 1: Run the full unit suite**

Run: `cd /Volumes/SystemDisk/Workspace/codex-feishu-stream-bridge && python -m unittest -v`

Expected: PASS with zero failures.

- [ ] **Step 2: Run Python syntax validation**

Run: `cd /Volumes/SystemDisk/Workspace/codex-feishu-stream-bridge && python -m py_compile app/*.py tests/*.py`

Expected: zero exit status and no syntax errors.

- [ ] **Step 3: Restart the long-connection process and perform one manual Feishu test**

Run:

```bash
cd /Volumes/SystemDisk/Workspace/codex-feishu-stream-bridge
bash scripts/run-longconn.sh
```

Expected manual result:

- reaction appears on the user message
- a reply card is attached to the original message
- answer body streams
- `reasoning` panel remains collapsed by default
- expanding the panel shows streamed reasoning and tool entries
- footer appears lighter than the answer body

- [ ] **Step 4: Commit any final README or test-note touchups**

```bash
cd /Volumes/SystemDisk/Workspace/codex-feishu-stream-bridge
git add README.md tests/test_longconn_bridge.py
git commit -m "chore: finalize reasoning card verification notes"
```
