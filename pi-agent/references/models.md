# 模型目录、上下文窗口、Fast 模式与 Anthropic 计费错误

内置模型目录给每个模型标了默认 `contextWindow`（如 `openai-codex/gpt-6-astra` = 272000，该值同时是长上下文计价分界），这是 pi 侧配置值而非服务端/硬件限制。覆盖入口：`~/.pi/agent/models.json` 的 `providers.<provider>.modelOverrides.<modelId>.contextWindow`（如设 1000000），改完 `/model` 重选或重启生效，`pi --list-models <关键字>` 验证。三个坑：(1) **不要改 `models-store.json`**——会被刷新的缓存；(2) `maxTokens` 是最大输出长度，与上下文窗口无关，别动；(3) override 只影响 pi 的上下文显示和自动压缩阈值，**不能解除服务端实际上下文上限**，超限请求照样被拒，且长上下文消耗更多额度。

给网关 provider 加**全新模型条目**（区别于上面的 modelOverrides 覆盖内置模型）：`~/.pi/agent/models.json` 的 `providers.pl-anthropic.models[]` 数组加完整条目，再把 `pl-anthropic/<id>` 加进 `~/.pi/agent/settings.json` 的 `enabledModels`；`/model` 重选或重启生效，`pi --list-models <关键字>` 验证。k3.1-pro 实测条目与 kimi-k3 全量对齐：contextWindow 1048576、maxTokens 131072、reasoning、input text+image、adaptive thinking + 同款 thinkingLevelMap。模型 id 必须填网关**真实可路由的上游 id**（k3.1 系真实 id 是 `k3.1-pro`，不是网关目录名 `kimi-k3.1-pro`——详见 build-api-proxy skill）。

**Codex Fast 模式：`/fast` 是 Pi 扩展的命令名，发给 `openai-codex` 的值是 `service_tier: "priority"`。** 不要发 `service_tier: "fast"`：即使通用 OpenAI SDK 列出这个别名，ChatGPT Codex 后端也已实际报过 `Unsupported service_tier: fast`。

- Pi 1.6.0 没有原生 `/fast`，`modelOverrides` 也不支持 `serviceTier`。先确认本机装有 `~/.pi/agent/extensions/astra-fast.ts`；它在 `before_provider_request` 中按 provider 和请求中的模型 ID 过滤，只作用于 `openai-codex` 的 `gpt-6-astra`、`gpt-6.2-astra`。默认开启，关闭时不注入该字段。
- 遇到上述报错，先用 `/fast off` 恢复普通请求，再把扩展中的档位值改为 `priority`，执行 `/reload` 或重启 Pi 后重试；重载后默认开启。
- `/fast status` 只显示本地开关，回环测试只证明 Pi 发出了预期字段。不要据此宣称线上已接受、已提速或按固定倍率扣费；实际档位与用量以上游为准。

pi 切到官方 `anthropic/claude-*` 模型即 400 `invalid_request_error`："Third-party apps now draw from your extra usage, not your plan limits"。**已确认根因：Anthropic 服务端计费政策变更**——第三方应用（pi 用 Claude 订阅 OAuth token 直连官方 anthropic provider）改扣预付 extra usage 余额、不再吃订阅 plan 额度，余额为 0 即整轮拒绝；第一方 Claude Code 客户端仍走 plan 额度。**服务端强制判定，客户端没有任何配置可绕过/拒绝**。处置二选一：claude.ai/settings/usage 充值 extra usage；或 pi 内弃用官方 anthropic provider，`/model` 改选 `pl-anthropic/kimi-k3`（本机网关 192.168.2.13:8600）或 `openai-codex/*`，并把 `anthropic/claude-*` 从 `~/.pi/agent/settings.json` 的 `enabledModels` 移除防误选。
