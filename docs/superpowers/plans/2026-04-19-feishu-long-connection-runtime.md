# Feishu Long Connection Runtime Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the webhook-only Feishu transport with a long-connection-only runtime that immediately acknowledges inbound messages with `react:[在做了]` and then continues the existing Codex streaming card flow.

**Architecture:** Keep `app.bridge` as the business orchestration layer and add a dedicated long-connection transport entrypoint that receives Feishu events and forwards them into the bridge. Add a lightweight immediate text reply path in the Feishu API client so transport/business code can acknowledge receipt before Codex generation begins. Remove webhook-first docs and scripts so local running matches the actual transport mode.

**Tech Stack:** Python 3, Feishu/Lark Python SDK for long connection, FastAPI removal from runtime path, requests, Codex CLI

---

### Task 1: Define long-connection runtime boundary

**Files:**
- Create: `app/longconn_main.py`
- Modify: `app/config.py`
- Modify: `requirements.txt`

- [ ] **Step 1: Add a failing smoke command for the missing long-connection entrypoint**

```bash
.venv/bin/python -m app.longconn_main
```

Expected: module import failure or missing dependency failure before implementation.

- [ ] **Step 2: Add configuration fields for long-connection runtime**

```python
@dataclass(frozen=True)
class Settings:
    feishu_app_id: str
    feishu_app_secret: str
    feishu_domain: str
    feishu_stream_mode: str
    feishu_reply_in_thread: bool
    feishu_require_mention: bool
    feishu_ack_text: str
    codex_model: str | None
```

- [ ] **Step 3: Add minimal long-connection dependency**

```text
lark-oapi==1.4.18
```

- [ ] **Step 4: Verify imports resolve**

Run: `PYTHONPYCACHEPREFIX=/tmp/pycache python3 -m py_compile app/*.py`
Expected: no syntax errors after adding the new config/entrypoint module skeleton.

- [ ] **Step 5: Commit**

```bash
git add requirements.txt app/config.py app/longconn_main.py
git commit -m "feat: scaffold feishu long connection runtime"
```

### Task 2: Add immediate acknowledgment reply

**Files:**
- Modify: `app/feishu.py`
- Modify: `app/bridge.py`

- [ ] **Step 1: Add a failing test harness assertion for immediate ack reply**

```bash
python3 - <<'PY'
from app.bridge import CodexFeishuBridge
print(hasattr(CodexFeishuBridge, "_send_ack_reply"))
PY
```

Expected: `False` before implementation.

- [ ] **Step 2: Add a plain text reply API helper**

```python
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
```

- [ ] **Step 3: Add immediate ack hook in bridge before Codex streaming starts**

```python
def _send_ack_reply(self, msg: IncomingMessage) -> None:
    self.feishu.send_text_reply(
        reply_to_message_id=msg.message_id,
        text=self.settings.feishu_ack_text,
        reply_in_thread=self.settings.feishu_reply_in_thread,
    )
```

- [ ] **Step 4: Verify bridge still compiles**

Run: `PYTHONPYCACHEPREFIX=/tmp/pycache python3 -m py_compile app/*.py`
Expected: no syntax errors.

- [ ] **Step 5: Commit**

```bash
git add app/feishu.py app/bridge.py
git commit -m "feat: send immediate ack reply before codex streaming"
```

### Task 3: Implement long-connection event loop

**Files:**
- Create: `app/longconn_main.py`
- Modify: `scripts/local-test.sh`
- Modify: `scripts/fake_feishu_server.py`

- [ ] **Step 1: Add a failing local runner command**

```bash
NO_INSTALL=1 bash scripts/local-test.sh
```

Expected: fails because the script still targets webhook runtime.

- [ ] **Step 2: Implement long-connection startup using Feishu SDK event dispatcher**

```python
event_handler = (
    EventDispatcherHandler.builder("", "")
    .register_p2_im_message_receive_v1(handle_message)
    .build()
)
ws.Client(
    app_id=settings.feishu_app_id,
    app_secret=settings.feishu_app_secret,
    event_handler=event_handler,
    log_level=settings.log_level,
).start()
```

- [ ] **Step 3: Forward raw event payload into existing bridge**

```python
def handle_message(data: P2ImMessageReceiveV1) -> None:
    payload = json.loads(JSON.marshal(data, indent=0))
    bridge.handle_event(payload)
```

- [ ] **Step 4: Update fake server or smoke harness as needed for reply assertions**

```python
if path.endswith("/reply"):
    reply_messages.append(...)
```

- [ ] **Step 5: Verify local test script exercises the new entrypoint**

Run: `NO_INSTALL=1 bash scripts/local-test.sh`
Expected: script reaches ack/card flow checks using the long-connection runner or a transport-level smoke equivalent.

- [ ] **Step 6: Commit**

```bash
git add app/longconn_main.py scripts/local-test.sh scripts/fake_feishu_server.py
git commit -m "feat: run feishu bridge over long connection"
```

### Task 4: Remove webhook-first docs and startup path

**Files:**
- Delete: `app/main.py`
- Modify: `README.md`
- Modify: `.env.example`

- [ ] **Step 1: Remove webhook-centric runtime references**

```markdown
- Webhook: 接收飞书 `im.message.receive_v1`
+ Long connection: 通过飞书长连接接收 `im.message.receive_v1`
```

- [ ] **Step 2: Document long-connection startup**

```bash
.venv/bin/python -m app.longconn_main
```

- [ ] **Step 3: Remove obsolete env guidance**

```dotenv
# Optional: message text sent immediately after receipt
FEISHU_ACK_TEXT=react:[在做了]
```

- [ ] **Step 4: Verify docs reference only the supported runtime**

Run: `rg -n "webhook|url_verification|uvicorn app.main|/health" README.md .env.example scripts app`
Expected: only intentional code comments remain, no stale runtime instructions.

- [ ] **Step 5: Commit**

```bash
git add README.md .env.example app/main.py
git commit -m "docs: switch project runtime docs to feishu long connection"
```

### Task 5: End-to-end verification and final commit

**Files:**
- Modify: any files required by verification fixes

- [ ] **Step 1: Run syntax verification**

Run: `PYTHONPYCACHEPREFIX=/tmp/pycache python3 -m py_compile app/*.py scripts/*.py`
Expected: exit 0

- [ ] **Step 2: Run startup verification**

Run: `.venv/bin/python -m app.longconn_main`
Expected: long-connection client starts without import/config errors

- [ ] **Step 3: Run local bridge test**

Run: `NO_INSTALL=1 bash scripts/local-test.sh`
Expected: startup succeeds and ack/card flow assertions pass

- [ ] **Step 4: Review working tree**

Run: `git status --short`
Expected: only intended long-connection changes remain

- [ ] **Step 5: Commit**

```bash
git add .
git commit -m "feat: switch feishu bridge to long connection runtime"
```
