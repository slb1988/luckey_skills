---
name: pi-agent
description: Pi agent（pi，@earendil-works 的 coding agent）使用与排障指南，覆盖扩展加载冲突、插件卸载、配置、npm 包、启动错误，以及项目内 chat-hub 微信桥的配置与应答事务。当用户提到 pi 报错、pi 扩展冲突、pi-subagents、Tool conflicts、Failed to load extension、chat-hub、微信客户端“处理失败”、应答超时，或成功返回后又收到失败消息时触发。
---

# Pi Agent 使用排障指南

记录使用 `pi`（Pi coding agent）过程中遇到的小问题与解法。本技能只记录**使用与排障**；扩展**开发**（写扩展、注册 provider、hook API）见项目内 `.pi/extensions/SKILL.md`（pi-extensions 技能）。

## 关键路径速查

| 项目 | 路径 |
|------|------|
| 全局配置 | `~/.pi/agent/settings.json` |
| 全局模型/提供商配置 | `~/.pi/agent/models.json`（`modelOverrides` 覆盖内置模型参数；`models-store.json` 是缓存勿改） |
| 全局 MCP servers | `~/.pi/agent/mcp.json`（严格 JSON：注释/尾逗号/BOM/空文件均非法） |
| 全局扩展（单文件 .ts） | `~/.pi/agent/extensions/` |
| 全局 npm 包 | `~/.pi/agent/npm/node_modules/` |
| 系统全局 npm 包 | `/opt/homebrew/lib/node_modules/` |
| 调试日志 | `~/.pi/agent/pi-debug.log` |
| 会话历史 | `~/.pi/agent/sessions/` |
| 项目配置 | `<project>/.pi/settings.json` |
| 项目 MCP servers | `<project>/.pi/mcp.json`（同名条目可覆盖/禁用全局注册） |
| 项目扩展 | `<project>/.pi/extensions/` |

## 参考文档

| 主题 | 文件 |
|------|------|
| 已知问题与解法（扩展冲突、插件卸载、配置与扩展加载源） | [references/troubleshooting.md](references/troubleshooting.md) |
| 模型目录、上下文窗口、Fast 模式与 Anthropic 计费错误 | [models](references/models.md) |
| 工作区路由、A2A 凭证位置与服务诊断 | [workspace-a2a](references/workspace-a2a.md) |
| 技能未命中、扩展来源、版本对比与 pi-btw 同步 | [extension-loading](references/extension-loading.md) |
| 会话扫描与恢复、切换后 ctx 失效、技能命令 | [sessions](references/sessions.md) |
| 微信桥应答、超时、失败文案与实例部署 | [chat-hub-delivery](references/chat-hub-delivery.md) |
| 说话人判定、身份隔离与可信消息 | [chat-hub-identity](references/chat-hub-identity.md) |
| REA 安装、命令丢失与 Windows 注册 | [rea](references/rea.md) |

仅在对应场景读取表中资料。涉及微信桥时，先区分网关确认的身份与普通消息。外发必须有授权，排查重复应答先查持久化交付记录，不重发做验证。

## 快速排查

- 扩展加载错误先用 `pi -ne` 隔离，错误细节见 `~/.pi/agent/pi-debug.log`。
- 配置冲突、工作区缺失、workflow 秒回 null、Windows 更新失败，按症状查 [troubleshooting](references/troubleshooting.md)。
- `/new` 或 `/reload` 后上下文失效，查 [会话恢复](references/sessions.md) 和项目 `.pi/extensions/SKILL.md`。
- auto-server 上更新 `.pi/skills` 必须先 `cd /home/dev/.pi/skills`：更新脚本按 cwd 定位仓库根，在 `/home/dev` 下运行会静默失败（exit 128，无输出）。
