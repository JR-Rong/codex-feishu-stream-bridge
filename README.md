# codex-feishu-stream-bridge

一个面向 `Codex <-> 飞书/Lark` 的桥接服务，实现：

- 流式输出（增量更新）
- 飞书消息卡片回复
- 卡片 footer（模型、耗时、token、状态、时间）

默认使用 OpenClaw 同款的 `CardKit` 流式卡片接口；失败时自动回退到 `message.patch` 模式。

## 1) 调研结论（摘要）

### 1.1 cc-connect 如何做 Codex + 飞书通信

关键实现点（源码）：

- 飞书平台实现位于 `platform/feishu/feishu.go`，使用 SDK 统一处理事件接收、消息发送、卡片更新。
- 通过 `SendPreviewStart -> UpdateMessage` 进行“先发预览卡片、再原位 patch”的流式体验。
- 卡片更新使用 `im.message.patch`，并支持进度卡片 payload 与 footer 渲染。

参考：

- https://github.com/chenhg5/cc-connect/blob/main/platform/feishu/feishu.go
- https://github.com/chenhg5/cc-connect/blob/main/platform/feishu/card.go
- https://github.com/chenhg5/cc-connect/blob/main/docs/feishu.md

### 1.2 openclaw 如何做飞书流式 + footer

关键实现点（源码）：

- `extensions/feishu/src/streaming-card.ts` 直接调用 CardKit：
  - `POST /cardkit/v1/cards` 创建流式卡片
  - `PUT /cardkit/v1/cards/{card_id}/elements/content/content` 增量刷正文
  - `PUT /cardkit/v1/cards/{card_id}/elements/note/content` 更新 footer note
  - `PATCH /cardkit/v1/cards/{card_id}/settings` 关闭 streaming 并写 summary
- `extensions/feishu/src/reply-dispatcher.ts` 中构造 footer：`Agent | Model | Provider`，并在结束时回写最终 note。

参考：

- https://github.com/openclaw/openclaw/blob/main/extensions/feishu/src/streaming-card.ts
- https://github.com/openclaw/openclaw/blob/main/extensions/feishu/src/reply-dispatcher.ts
- https://github.com/openclaw/openclaw/blob/main/extensions/feishu/src/send.ts
- https://github.com/openclaw/openclaw/blob/main/docs/channels/feishu.md

### 1.3 其他支持 Codex + 飞书通信的开源项目（抽样）

- `HOOLC/codex-feishu-bot`
  - 面向 `codex app-server` 与飞书长连接事件。
  - https://github.com/HOOLC/codex-feishu-bot
- `Colorfu1/feishu-codex`
  - 明确支持流式卡片、命令控制与本地 Codex 工作目录映射。
  - https://github.com/Colorfu1/feishu-codex
- `BaronCyrus/feishu-codex-bridge`
  - `lark-cli + Codex CLI` 长驻桥接，侧重本地会话接管能力。
  - https://github.com/BaronCyrus/feishu-codex-bridge
- `shiz81463/Codex-Lark-bot`（来源于 Claude-to-IM skill 项目）
  - 多 IM 平台，支持 Codex runtime。
  - https://github.com/shiz81463/Codex-Lark-bot

## 2) 本项目实现方案

- Webhook：接收飞书 `im.message.receive_v1`
- 模型调用：OpenAI Responses API（默认 `gpt-5.2-codex`）
- 流式：
  - 默认 `cardkit` 模式（OpenClaw 风格）
  - 可选 `patch` 模式（cc-connect 风格）
- Footer：结束时写入 `Agent/Model/Provider/Latency/Tokens/Status/Time`

## 3) 目录结构

```text
app/
  main.py          # FastAPI entry
  bridge.py        # 事件解析 + 编排 + 节流更新
  feishu.py        # Feishu API 与流式卡片会话
  openai_stream.py # Responses SSE 解析
  config.py        # 环境变量配置
```

## 4) 快速启动

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

运行：

```bash
uvicorn app.main:app --host 0.0.0.0 --port 8080
```

健康检查：

```bash
curl http://127.0.0.1:8080/health
```

飞书事件回调地址：

```text
https://<your-domain>/webhook/feishu/events
```

## 5) 关键配置

见 `.env.example`，重点：

- `FEISHU_STREAM_MODE=cardkit|patch`
- `CODEX_MODEL=gpt-5.2-codex`
- `STREAM_UPDATE_INTERVAL_SEC=0.4`

## 6) 说明

- `cardkit` 模式下，如果 CardKit 创建失败，会自动回退到 `patch` 模式。
- 目前只处理文本类消息（`text/post`），媒体消息可后续扩展。
