# 工作区路由、A2A 凭证位置与服务诊断

`ws:` 路由（`.pi/extensions/workspace-routing` → `.claude/scripts/agent_control/agentctl.py`）先从共享 catalog `.claude/agent-control/workspaces.json` 与本机 `workspaces.json` 匹配 workspace 名称，再解析本地绑定/远程路由；机器路径绑定不共享。
已确认的漏发现根因：`list_workspaces()` 只合并 catalog 与本机 bindings；`resolve_workspace()` 对二者之外的新名称先报 `unknown workspace`，到不了后面的只读 Orca fallback。**Orca repo/worktree 已登记，不代表 workspace 可发现**。
Orca fallback 只补已知 workspace 的本地绑定，不发现新名称；`/workspace-reload` 只重读同一列表，不能补齐仅在 Orca 登记的仓库。
支持 Orca 新仓库发现时，**列表与名称解析必须同时接入只读发现**（不隐式写 catalog/本机绑定）；仅刷新或扩展路径 fallback 均不足以修复此缺口。

a2a-mentions 扩展的平台 token 存在全局文件 `~/.pi/agent/a2a-mentions.json`（格式 `{baseUrl, token, expiresAt?}`），不是按项目存的——ObsidianVault 与 MainDev 共用一份，写一次两边生效。`loadTokenStore` 两条非显然语义：(1) 只在 `expiresAt` 为 number 时判过期，**省略该字段即永久 token**（平台已支持签发永久 token，用户规则：本地一律按永久存，不写 expiresAt）；(2) 故意不校验 baseUrl 匹配（两个项目默认 baseUrl 不同：10.77.77.4:5000 vs 192.168.2.13:5000，严格匹配会互相踢登录）；同一 token 两个入口都认。改 token 后当前 session 需 `/a2a-reload` 或重开才生效；真过期会暴露为 HTTP 401 / status.code=101。

a2a 平台存活探测（无需 token）：未认证 GET `<baseUrl>/agent_platform/a2a/agents/mentions`，返回 HTTP 401 且 body `code=101 missing_token` 即平台活着；TCP 建连不上 = 服务未起。端口消歧：a2a agent platform 固定 **5000**（192.168.2.13 LAN / 10.77.77.4 WireGuard，同机两入口）；**9287 是 memory-hub 的端口**：权威实例在 10.77.77.6:9287，auto-server 另有 LAN 转发 192.168.2.13:9287→10.77.77.6:9287（2026-11-10 实测 /v1/projects 匿名 401 UNAUTHENTICATED 即转发活着；无 /health 路由，勿拿 404 当死信）。a2a 的 DEFAULT_BASE_URL 仍不能配 :9287。

a2a-mentions 的对外发布文档是飞书《pi A2A Agent 扩展使用与安装说明》（https://cyancook.feishu.cn/docx/DnESdVZ7ioEg8txfY6ycjolXn5S），权威源为本仓库 `.pi/extensions/a2a-mentions/SKILL.md`——改完扩展文档需手动同步飞书。同步用 lark-doc 的 block 级局部更新：正文嵌有一块 mermaid 画板 block（端口类内容仍准确），全量重写会丢画板，只替换变的内容 block；block 替换幂等，网络 EOF/中断后直接重试安全，不会产生重复块。2026-10 已同步至「平台均已上线、默认入口 WireGuard 10.77.77.4（LAN 192.168.2.13 同机两入口、token 通用）、附件上传、不限时长轮询、无状态 JWT」版本。
