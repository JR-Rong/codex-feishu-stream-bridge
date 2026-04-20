# codex-feishu-stream-bridge

一个轻量级的 Codex ↔ 飞书/Lark 网关服务。

核心目标：把本机 Codex（已登录）作为后端模型能力，通过飞书长连接收发消息，实现流式回复、`reasoning` 折叠区、工具调用展示和带状态的 Footer。

---

## 功能

- 仅长连接模式（不依赖 webhook）
- 接收文本/帖子消息（`text` / `post`）
- 私聊直接回复到原消息；群聊按 `FEISHU_REPLY_IN_THREAD` 决定是否分支
- 消息到达即 reaction（默认 `OK`）
- 流式卡片：
  - 正文 `stream` 更新
  - `reasoning` 折叠区域同步更新
  - `Tools` 折叠列表同步更新
- Footer 自动更新：
  - 状态（未完成/已完成/失败）
  - 用时
  - 模型
  - token（↑ input, ↓ output, 缓存）
  - 上下文占用（按窗口动态展示）
  - 时间（北京时间）
- 支持会话续写：按 `chat_id / p2p chat` 维持 `thread_id`
- `/new` 重建会话，其它命令走文本回显（如 `/model`, `/status`）

---

## 项目结构

```text
app/
  bridge.py                # 事件解析、分发、stream 会话控制
  codex_exec_stream.py     # codex exec 流式解析、token/model/context 元数据聚合
  feishu.py                # 飞书 API 封装（消息/卡片）
  thread_store.py           # 会话 thread_id 持久化
  longconn_main.py          # 长连接入口
  config.py                # 环境变量配置
scripts/
  local-test.sh             # 本地环境校验 + 启动入口
  run-longconn.sh           # 长连启动脚本
  install-launchd.sh         # macOS LaunchAgent 一键安装
  install-systemd.sh         # Linux systemd user service 一键安装
  install-startup-service.sh # 自动识别平台并执行启动脚本
launchd/
  com.codex.feishu.stream.bridge.plist
systemd/
  codex-feishu-stream-bridge.service
```

---

## 先决条件

1. 已安装 `Codex CLI`，可在终端执行 `codex login status` 通过身份校验。
2. 已有飞书/Lark 机器人的 `AppID` 与 `AppSecret`。
3. Python 3.9+ 与 `pip`。
4. 网络可访问飞书 WebSocket 与 Codex API/SDK 所需通道。

---

## 安装与配置

```bash
git clone <your-repo>
cd codex-feishu-stream-bridge
cp .env.example .env
```

编辑 `.env`（最少需要）：

```bash
FEISHU_APP_ID=your_feishu_app_id
FEISHU_APP_SECRET=your_feishu_app_secret
FEISHU_DOMAIN=feishu
FEISHU_STREAM_MODE=patch
FEISHU_REPLY_IN_THREAD=true
FEISHU_REQUIRE_MENTION=false
FEISHU_ACK_REACTION=OK
CODEX_BIN=codex
# CODEX_HOME=/path/to/.codex  # 可选，推荐显式指定
# CODEX_MODEL=你的模型名      # 可选
```

建议把 `CODEX_HOME` 指向你现在可用的 Codex home（包含 `auth.json`）：

```bash
export CODEX_HOME=/Users/xxx/.codex
```

如有自定义参数可继续设置：

```bash
CODEX_WORKDIR=/path/to/your/repo
CODEX_PROFILE=default
CODEX_EXEC_EXTRA_ARGS=--full-auto
STREAM_UPDATE_INTERVAL_SEC=0.1
REQUEST_TIMEOUT_SEC=60
LOG_LEVEL=INFO
```

---

## 本地快速验证

```bash
bash scripts/local-test.sh
```

内置行为：

- 创建/复用虚拟环境
- 安装依赖
- 载入 `.env`
- 检查 `codex login status`
- 跑单测 + 语法检查
- 启动长连接服务

常用变体：

```bash
NO_INSTALL=1 bash scripts/local-test.sh       # 不重复装依赖
CHECK_ONLY=1 bash scripts/local-test.sh       # 只跑预检，不启动服务
RUN_IN_BACKGROUND=1 bash scripts/local-test.sh # 后台启动
SERVER_LOG=/tmp/cfeishu.log RUN_IN_BACKGROUND=1 bash scripts/local-test.sh
```

---

## 一键部署

### 1) macOS（LaunchAgent）

```bash
bash scripts/install-launchd.sh
```

服务管理：

```bash
launchctl unload ~/Library/LaunchAgents/com.codex.feishu.stream.bridge.plist
launchctl load ~/Library/LaunchAgents/com.codex.feishu.stream.bridge.plist
launchctl kickstart -k gui/$(id -u)/com.codex.feishu.stream.bridge
```

日志位置：

- `~/Library/Logs/codex-feishu-stream-bridge/stdout.log`
- `~/Library/Logs/codex-feishu-stream-bridge/stderr.log`

### 2) Linux（systemd user service）

```bash
bash scripts/install-systemd.sh
```

服务控制：

```bash
systemctl --user status codex-feishu-stream-bridge.service
systemctl --user restart codex-feishu-stream-bridge.service
systemctl --user stop codex-feishu-stream-bridge.service
systemctl --user disable codex-feishu-stream-bridge.service
journalctl --user -u codex-feishu-stream-bridge.service -f
```

开机自启（仅需一次）：

```bash
sudo loginctl enable-linger $USER
systemctl --user enable codex-feishu-stream-bridge.service
```

### 3) 自动判断平台

```bash
bash scripts/install-startup-service.sh
# 或
bash scripts/install-startup-service.sh launchd
bash scripts/install-startup-service.sh systemd
```

---

## 推荐运维实践

- 生产/常驻建议将 `CODEX_HOME` 固定到独立目录，避免被脚本自动修改：

```bash
export CODEX_HOME=/path/to/project/.codex-home
```
- 如果你希望更稳，先在 `.env` 放完整变量后，用 `CHECK_ONLY=1` 做预检。
- `.env` 含敏感配置，不要提交到仓库。

---

## 故障排查（常见）

- **启动报缺少 `auth.json`**：检查 `CODEX_HOME` 是否包含有效 `auth.json`，或 `~/.codex/auth.json` 可复制。  
- **卡片更新无变化**：确认 `FEISHU_STREAM_MODE=patch` 且 `FEISHU_DOMAIN` 正确。
- **日志太少**：临时加 `LOG_LEVEL=DEBUG` 观察原始事件和流式更新。
- **消息不响应**：确认 `FEISHU_APP_ID/SECRET` 配对、工作机器能访问飞书长连接域名。
- **模型 footer 不更新**：当前会按事件里的 `model / context window / token` 动态更新；没有上报则显示配置值兜底。

---

## 如何上传到 GitHub

这部分我可以不代替你点按钮，但给你一条可直接执行的“最短链路”。

1. 在 GitHub 上建库（空库，建议不要初始化 README）。
2. 在本项目配置远端：

```bash
git remote add origin git@github.com:<your-org-or-user>/<repo>.git
# 或 HTTPS:
# git remote add origin https://github.com/<your-org-or-user>/<repo>.git
```

3. 切到你要发布的主分支并推送：

```bash
git branch -M main
git push -u origin main
```

4. 如果你的主分支不是 `main`，按实际分支名执行：

```bash
git push -u origin <your-branch>
```

5. 把默认分支、描述、标签（如 `feat/feishu-streaming-card-footer`）设置好即可开源发布。

可选强化项（后续我可以继续补）：

- 加 `.github/workflows/` 做 lint/test/发布检查
- 加 `CODE_OF_CONDUCT` / `LICENSE`
- 加 `SECURITY.md`

---

## 许可证

项目当前未附带许可证。若对外发布，建议先补充 `LICENSE`（如 `Apache-2.0` / `MIT`）后再推送。
