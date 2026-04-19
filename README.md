# codex-feishu-stream-bridge

一个面向 `Codex <-> 飞书/Lark` 的桥接服务，实现：

- 飞书长连接收消息
- 收到消息立即对原消息添加 reaction
- 流式输出（增量更新）
- 飞书消息卡片回复
- `reasoning` 折叠区流式展示
- 卡片 footer（模型、耗时、token、状态、时间）

当前默认使用 `message.patch` 模式整卡更新，以支持正文、`reasoning` 折叠区和 footer 同步流式刷新。

项目定位：它本质上是一个轻量的应用层 AI gateway，负责协议适配、会话编排、流式渲染与消息回传。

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

- 长连接：通过飞书长连接接收 `im.message.receive_v1`
- 立即确认：收到消息先对原消息添加 reaction（默认 `OK`）
- 模型调用：本机 `codex exec --json`（复用 `codex login` 登录态）
- 上下文续接：按会话维度持久化 `session_key -> thread_id`，后续消息使用 `codex exec resume <thread_id> ...`
- 流式：
  - 使用 `patch` 模式整卡更新
  - 回答正文与 `reasoning` 折叠区同步刷新
- Footer：结束时写入 `Model/Latency/Tokens/Status/Time`

## 3) 目录结构

```text
app/
  longconn_main.py # Feishu long connection entry
  bridge.py        # 事件解析 + 编排 + 节流更新
  feishu.py        # Feishu API 与流式卡片会话
  codex_exec_stream.py # Codex CLI JSONL 事件流解析
  thread_store.py  # session_key -> thread_id 持久化
  config.py        # 环境变量配置
```

## 4) 快速启动

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

### 4.1 一键本地测试（推荐）

```bash
bash scripts/local-test.sh
```

脚本会自动：

- 创建 `.venv`（如果不存在）
- 安装依赖（可用 `NO_INSTALL=1` 跳过）
- 准备本地 `CODEX_HOME`
- 校验 `codex login`
- 运行单元测试与语法检查
- 启动飞书长连接监听

常用参数：

```bash
# 跳过依赖安装（依赖已装好时）
NO_INSTALL=1 bash scripts/local-test.sh

# 仅做本机预检，不启动长连接
CHECK_ONLY=1 bash scripts/local-test.sh

# 后台运行长连接监听
RUN_IN_BACKGROUND=1 bash scripts/local-test.sh
```

说明：长连接模式不需要公网 webhook；监听跑起来后，直接去飞书给机器人发消息即可。

## 5) 关键配置

见 `.env.example`，重点：

- `FEISHU_STREAM_MODE=patch`（当前 reasoning 折叠区走 patch 更新）
- `FEISHU_ACK_REACTION=OK`
- `CODEX_MODEL`（可选；不填时使用 Codex 默认模型）
- `CODEX_HOME`（可显式指定 Codex 登录态与 sessions 存储目录）
- `CODEX_THREAD_STORE_FILE`（默认 `${CODEX_WORKDIR}/.codex-feishu-thread-store.json`）
- `STREAM_UPDATE_INTERVAL_SEC=0.1`

## 6) 说明

- 当前项目只支持飞书长连接，不再依赖 webhook 回调。
- 回复卡片会以“回复原消息”的形式发送，私聊不会新开话题。
- `reasoning` 折叠区默认收起，展开后显示当前轮的 reasoning 文本与工具调用摘要。
- footer 使用更轻的脚注样式展示，不与正文抢视觉权重。
- `resume` 会话丢失时会自动清理映射并回退到新会话，避免整条消息失败。
- 目前只处理文本类消息（`text/post`），媒体消息可后续扩展。

## 7) launchd

功能稳定后，可以把长连接运行时安装成用户级 `LaunchAgent`：

```bash
bash scripts/install-launchd.sh
```

常用命令：

```bash
launchctl unload ~/Library/LaunchAgents/com.codex.feishu.stream.bridge.plist
launchctl load ~/Library/LaunchAgents/com.codex.feishu.stream.bridge.plist
launchctl kickstart -k gui/$(id -u)/com.codex.feishu.stream.bridge
```

日志路径：

- `~/Library/Logs/codex-feishu-stream-bridge/stdout.log`
- `~/Library/Logs/codex-feishu-stream-bridge/stderr.log`
