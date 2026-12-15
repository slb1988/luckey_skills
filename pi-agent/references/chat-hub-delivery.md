# 微信桥应答、超时、失败文案与实例部署

## chat-hub 微信桥事务与外发契约

`TransactionRunner` 以全局 FIFO 串行处理入站消息；`responder.timeoutSeconds` 是 Agent 从 `agent_start` 起的单轮执行硬上限，不包含前方消息的排队时间，默认 1800 秒。实例配置在 `.local/chat-hub/config.json`（`0600`），由 `config.example.json` 生成；`timeoutSeconds` 属于 `HOT_PATHS`，可热加载。数值解析只接受大于 0 的有限数，0/负数会回退默认值，不能表示“关闭”。

同一入站事务有两条独立输出路径，新增路径必须遵守同一持久化契约：

| 输出路径 | 成功后的标记责任 |
|---|---|
| 最终应答分段 | `TransactionRunner.sendSegments()` 在每段发送成功后，与 `sent` 进度一起持久化 `QueueRecord.externalReplyDelivered` |
| `chat_hub_send` 或控制面直接外发 | 控制处理器在渠道确认成功后调用 `TransactionRunner.markExternalDelivery(channel, chatId)` |

`Router.applyOutcome()` 是失败文案的唯一终态闸门：未外发过结果时按 `failed` 落盘并发送 `failText`；已有 `externalReplyDelivered` 时保留内部失败原因、按 `handled` 收口且不再发送通用失败文案。该标记必须写入 durable queue，而不能只放内存，才能让 daemon 重启恢复后仍保持同一裁决。

chat-hub daemon 测试套件（`node --test .pi/extensions/chat-hub/daemon/test/*.test.ts`，Node 24 原生跑 TS）在 Windows 上有 ~10 项**平台性预存失败，非回归**：POSIX 0600 权限位断言（Windows 无意义）、macOS plist 断言、weixin `saveAccount` 的 fsync EPERM（2026-09 双速路由改造时基线确认）。根因规律：**Windows 上 `fsyncSync` 对只读 fd（`openSync(p,"r")`）必抛 EPERM，durable-write 必须先以 `"r+"` 打开再 fsync**——batches.ts 一直用 `"r+"` 故批次测试从来全绿；queue.ts/sessions.ts 已据此修复（12 项预存失败转绿），weixin `saveAccount` 属同类未修文件。新增落盘模块沿用 `"r+"` 模式；在 Windows 跑这套件先把这些平台项当基线，勿当回归追。

chat-hub 常驻实例只部署在 Mac：launchd `site.luckey.chat-hub` 托管（plist `~/Library/LaunchAgents/site.luckey.chat-hub.plist`，RunAtLoad+KeepAlive，唤醒后应自愈），微信凭证与 `.local/chat-hub/` 只在 Mac（vault 在 `~/Documents/ObsidianVault/`），Windows 本机无实例、无 daemon。Mac 在另一物理网段（192.168.50.x），只能走 WireGuard 10.77.77.5 到达；Windows→Mac 从未配过 SSH、无 A2A agent、无 WOL 通道——Mac 睡眠/WG 掉线时**无法从 Windows 远程恢复监听**，只能现场唤醒。Mac 上手动拉起：`launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/site.luckey.chat-hub.plist`；日志 `.local/chat-hub/logs/daemon.log`，健康信号 `pi rpc ready / canary ok / weixin connected`。迁到 Windows 常驻需搬凭证目录 + 修 piBin 路径 + 替代 launchd 的常驻方案，且必须 Mac 在线才能取凭证。
