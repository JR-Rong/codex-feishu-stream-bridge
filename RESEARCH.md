# Research Notes

## A. cc-connect: Codex + Feishu 通信机制

结论：

1. 通信入口是飞书事件订阅（WebSocket / webhook），平台适配在 `platform/feishu/feishu.go`。
2. 流式输出通过“预览卡片 + 原位更新”实现：
   - `SendPreviewStart(...)` 发送初始 interactive card
   - `UpdateMessage(...)` 调用 `Im.Message.Patch` 刷新内容
3. 卡片渲染支持结构化 progress payload，footer 可作为 note/div 元素拼接到卡片底部。

关键文件：

- https://github.com/chenhg5/cc-connect/blob/main/platform/feishu/feishu.go
- https://github.com/chenhg5/cc-connect/blob/main/platform/feishu/card.go

## B. openclaw: 飞书流式输出 + footer

结论：

1. openclaw 采用 CardKit 原生流式，而不是单纯 patch 消息。
2. 流程：
   - 创建流式卡片（`/cardkit/v1/cards`）
   - 按 sequence 增量刷 content element
   - 结束时更新 note element（footer）
   - 关闭 streaming mode 并写 summary
3. footer 信息在调度层组装（Agent / Model / Provider），结束时回写。

关键文件：

- https://github.com/openclaw/openclaw/blob/main/extensions/feishu/src/streaming-card.ts
- https://github.com/openclaw/openclaw/blob/main/extensions/feishu/src/reply-dispatcher.ts
- https://github.com/openclaw/openclaw/blob/main/extensions/feishu/src/send.ts

## C. 其他可参考仓库（支持 Codex + 飞书）

- https://github.com/HOOLC/codex-feishu-bot
- https://github.com/Colorfu1/feishu-codex
- https://github.com/BaronCyrus/feishu-codex-bridge
- https://github.com/shiz81463/Codex-Lark-bot
