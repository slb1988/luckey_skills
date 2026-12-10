---
name: memory-hub
title: Memory Hub（Agent 中心记忆网关）
description: Memory Hub（agent 中心记忆网关）使用与运维指南。覆盖 HTTP API 写入/检索、检索 eval、session 不可变版本、scope/group_id、幂等与错误码，以及为 Claude Code、Codex、Pi、Antigravity 自动安装、检查、召回、持久化和补传 hooks。当用户提到 memory-hub、memory hub、记忆网关、agent 记忆、memory eval/记忆评估/检索评估、session 归档/版本、记忆检索/写入、服务排障，或在 Memory Hub 语境输入 install、安装、配置、检查、补传 Agent hooks 时触发。提到 SQL 锁/sql锁、SQLite 锁、数据库写锁、database is locked、SQLITE_BUSY、SQLITE_LOCKED、持锁进程定位或审核队列卡住时也触发，加载 SQLite 跨进程锁诊断上下文；明确属于其他数据库的任务仍按对应项目处理。注意与 memory-center 区分：memory-center 覆盖后端 Graphiti/Neo4j，memory-hub 覆盖面向 Agent 的 HTTP 网关与 SQLite 控制面。
tags: [memory-hub, sqlite, SQL锁, 写锁, 锁诊断, database-is-locked, worker]
argument-hint: "[setup | deploy | upload-sessions]"
argument-options: |
  setup — 四端 hook 安装/check/身份配置（references/agent-integration.md）
  deploy — 服务端更新发布/重启/备份（references/deploy.md）
  upload-sessions — 批量归档历史 session（references/upload-sessions.md）
---

# Memory Hub（Agent 中心记忆网关）

Memory Hub 是 Agent 访问中心记忆服务的唯一入口。它通过 HTTP 对接部署在 `10.77.77.6` 的 Graphiti（Graphiti 用 Neo4j 持久化），自身只维护控制面元数据（SQLite）和 session 文件存储（本地文件系统），**不直接读写 Neo4j**。

```text
User ── Agent ── MCP / HTTP ──> Memory Hub ── HTTP ──> Graphiti ──> Neo4j
                           │
                           ├── SQLite metadata（files/sessions/versions/memories/outbox）
                           └── 本地 session 文件存储（不可变、按 SHA-256 去重）
```

核心边界（务必记住）：
- 完整 session JSON 只能通过独立文件上传通道保存；普通 memory 请求和 Graphiti episode 中**不得内嵌**大块 session/content。
- 每条记忆必须绑定唯一 `session_id` 和一个确定的 `session_version`；同一 session 多次更新逻辑覆盖 `latest`、物理保留全部不可变版本。
- Memory 写入先落 SQLite outbox（可靠），再异步投递 Graphiti；Graphiti 暂不可用时写入仍可保存。
- 本项目**没有 Neo4j 凭证也不需要**；任何"连不上 memory"先确认走的是 Hub HTTP 而非直连 Neo4j。
- Memory Hub 同时服务多个用户；`user_id` 是逐请求业务身份，不是 Hub 服务端固定配置。

## 快速信息

| 项目 | 值 |
|------|-----|
| 项目目录（NAS） | `/share/Container/memory-hub` |
| Hub API（客户端默认） | `https://luckeyhome.site/memory-hub/agent-api` |
| Dashboard（公网面板） | `https://luckeyhome.site/memory-hub/` |
| Hub / Dashboard 内网调试 | `http://10.77.77.6:9287` / `http://10.77.77.6:9288/` |
| Hub LAN 转发（经 auto-server） | `http://192.168.2.13:9287` 或 `http://10.77.77.4:9287`，见 [references/auto-server-forward.md](references/auto-server-forward.md) |
| 上游 Graphiti | `http://10.77.77.6:8005` |

其余路径（venv/data/日志/脚本）见 [deploy.md](references/deploy.md) 与各场景文档。

<memory category="troubleshooting">
公网反代 `https://luckeyhome.site/memory-hub/`（经 sub2api 那台 VPS 的 nginx 中转）的 Hub API 已打通（2026-09-08 起）：**Agent API base = `https://luckeyhome.site/memory-hub/agent-api`**（nginx 剥前缀转发到 `10.77.77.6:9287/`；健康检查与带凭证 `/v1/projects` 均 200、匿名 401，原前端不受影响）。不能用 `/memory-hub/api`——那是 dashboard 前端既有 BFF 路由，抢占会冲突。访问者**无需 WireGuard**（仅 VPS→NAS 段走隧道）；客户端默认使用该 base，`MEMORY_HUB_URL` 仍可显式覆盖；API Key 与三个身份头不变（`memory_hook.py` 用 `hub_url + path` 拼接，兼容带前缀 base）。历史教训仍成立：「公网面板能打开」不能当作 API 可用的判据（该反代曾长期只通面板静态页、API 全 404）。
</memory>

## 环境职能与更新发布

- 先判断机器角色：`.env` 的 `MEMORY_HUB_ENV` = `release`（服务端：部署/重启/迁移）或 `dev`（开发/测试/hook 安装与检索）。**标识不存在时先提醒用户创建添加，不要瞎猜环境**。
- 「更新发布前后端」= 完整流程（不是单纯重启）：① `git pull` → ② 修冲突 → ③ 本地改动及时 commit → ④ `cd frontend && npm run build` → ⑤ `stop_all.sh && start_all.sh && status.sh` 验证；纯「重启」只做 ⑤。细节与验证见 [deploy.md](references/deploy.md)。
- Hub(:9287)=后端、dashboard(:9288)=前端。不要误跳 auto-server-deploy——那是 py_automation 平台（192.168.2.13）的部署，与 memory-hub 无关。

<memory category="common-patterns">
Dashboard 抽取审核在手机竖屏上以信息完整性优先：实体、边、摘要、存在性和审核操作必须全部保留并改用纵向卡片，不能隐藏字段或继续压缩桌面多列表格。桌面表格留在 390px 抽屉内会把摘要列压到约 30px，造成中文逐字竖排；这是布局模型不适合窄容器，不是文案换行问题。
</memory>

## 按场景导航（references/）
| 场景 | 文件 |
|------|------|
| 服务端部署/启动/重启/备份/自启/身份迁移/内容清洗与图谱重建 | [references/deploy.md](references/deploy.md) |
| Dashboard 开发/部署/排障、session token/费用统计、Dream 语义消费停滞与关系依赖等待 | [references/dashboard.md](references/dashboard.md) |
| SQL 锁 / SQLite 写锁、长事务、持锁者与等待者归因、锁诊断埋点、Dream 终态空转 | [references/sqlite-lock-diagnostics.md](references/sqlite-lock-diagnostics.md) |
| API 端点、写入流程、Idempotency-Key、关系时间契约、session 标题生成（session_titles）、错误码、常用 curl | [references/api-notes.md](references/api-notes.md) |
| Hook 安装/check/身份配置/环境变量/首轮召回/Pi 扩展机制与留痕/低价值过滤 | [references/agent-integration.md](references/agent-integration.md) |
| 手动批量归档历史 session（upload_sessions.py、漏传回填、project 归属） | [references/upload-sessions.md](references/upload-sessions.md) |
| 排障：NETWORK_ERROR/TLS/TUN、检索 0 命中、长 prompt 主题遮蔽与规划证据误过滤/hook 验证/spool 积压/feedback 判死/triage 解析/catch-all 误归/Orca worker 会话误拒与零 capture 漏传根因/chat-hub 信封淹没归档与人物归档身份/测试平台坑 | [references/troubleshooting.md](references/troubleshooting.md) |
| 误归档/垃圾 session 定点清理 runbook（含 Hub 删除后的本地回填防护） | [references/cleanup-misscoped-sessions.md](references/cleanup-misscoped-sessions.md) |
| 检索 eval（黄金集/存错取错诊断/指标门禁/部署验收 smoke 向量） | [references/retrieval-eval.md](references/retrieval-eval.md) |
| 检索 scope 选择、已知 project 一览、别名映射 | [references/projects.md](references/projects.md) |
| 全链路总览（拓扑/写入/检索/观测/隐患） | [references/system-overview.md](references/system-overview.md) |
| auto-server 上的 Hub LAN 转发（:9287→10.77.77.6:9287）、无 sudo 时用 docker 特权容器代办 root 操作 | [references/auto-server-forward.md](references/auto-server-forward.md) |
| outbox 精确确认/组与投递版本隔离/抽取验收边界/大批量 retry 判读 | [memory-center/references/ingest-performance.md](../memory-center/references/ingest-performance.md) |

服务端仓库文档（NAS 项目 `docs/`）：`USAGE.md`、`API_CONTRACT.md`、`IMPLEMENTATION.md`、`DASHBOARD.md`、`REVIEW_PIPELINE.md`、`MULTI_USER_AUTH.md`、`GRAPH_CURATION.md`（图谱修订/实体合并）。

关卡 2（抽取审核）队列的批量/自动处置走独立 skill：**memory-review**（`.claude/skills/memory-review/`，含 scan/apply 脚本与审核准则）。
每日人物洞察走独立 skill：**insight-daily**（`.claude/skills/insight-daily/`）；它在 `daily-report` 生成日记后只上传相关分节，触发/轮询 insight run，并用本地 manifest 做逐字复核，不修改 `daily-report`。

用户在 Memory Hub 语境提到 `eval`、记忆评估或检索效果验证时，立即按 [retrieval-eval.md](references/retrieval-eval.md) 执行；先做只读 baseline 和"存错还是取错"分层，不把非空结果等同于有效召回。

<memory category="common-patterns">
重提任何默认关闭的 retrieval 开关或候选池/判分输入侧的去重机制前，必须先查 [retrieval-eval.md](references/retrieval-eval.md) 的历史 A/B 结论，不得凭代码读感推断「写好没开过」。`RETRIEVAL_CARD_SELECT` 已于 2026-10-14 被 31 条回放 A/B 否决（judge token 9.9K→10.2K 未降、held-out h02/h09 判分 3→0）。这类机制的失败模式在 judge 判分层（裁短丢上下文），`scripts/probe_candidates.py` 无 LLM 判分、对该回退天然失明，不能当放行门禁；重验必须走带 judge 的回放。同 session 多版本摘要重复注入（2026-10-28 实例：一轮注入同事实 ×3、4 条来源全属同一 session）属已知现状，定版决策：不做 session 折叠、不开卡片开关；若仍需消重复，只许在 Stage B 渲染后的注入文本做行级近似去重（不碰 judge 池与判分输入）。
</memory>

## 身份、Scope 与检索

除健康检查外，请求需三个身份头 `X-Agent-Id` / `X-Project-Id` / `X-User-Id`（生产另需 `Authorization: Bearer <MEMORY_HUB_API_KEY>`）；group_id 由服务端按身份计算（`global` / `user:{uid}` / `project:{pid}` / `agent:{aid}`），搜索自动覆盖可读的四个 group，客户端不传 `group_ids`。写 global 需 `X-Role: trusted_service/admin`，普通 agent 不要设。

**检索先选对 project**（`GET /v1/projects` 或 [projects.md](references/projects.md)）；空结果先换其他 project 重试，都不命中再认为"没有这条记忆"（scope 隔离是设计行为，不是 bug）；不要绕过 Hub 直查 Graphiti；`GRAPHITI_UNAVAILABLE` 才是后端故障。hook 实际走 `/v1/memories/search-v2`（LLM 质量门禁、fail-closed），v1 纯 FTS 结果与 hook 召回不可直接对比。写入流程、索引状态、错误码、curl → [api-notes.md](references/api-notes.md)。

<memory category="troubleshooting">
Dashboard 创建/修改用户报 422（非 400）= Pydantic 请求模型在域逻辑之前拒绝，先查 role 的 `Literal[...]`。role 定义重复散落在四处，新增 role 必须全部同步改：`src/memory_hub/api/schemas.py`（Hub 数据面）、`backend/dashboard_backend/routers.py` 的 `AdminCreateUserBody/AdminUpdateUserBody`（管理面 `:9288/api/v1/admin/users`）、`application/accounts.py` 域校验（`role not in {...}`）、frontend `api/types.ts`——漏 dashboard_backend 那处就是 422。guest=只读角色：禁写数据面、不能签发 agent token。
</memory>

<memory category="troubleshooting">
outbox `graphiti.add_memory_relation` 的 HTTP 503 ≠ Graphiti 故障：`POST /memory-relations`（graphiti-0.22.0 overlay）要求 source/target episode 都在 payload 的**同一个 group_id**，MATCH 不到也返回 503。已知端点不匹配原因包括跨 project 建关系、归属回填后 payload 旧组与 episode 实际组不一致、强制忘记删除 episode；不是穷尽列表，不能据 503 推定缺失原因。
历史无限 defer 的独立根因：`_defer_memory_relation_until_indexed` 终态集漏 `invalidated`，每 5s defer 并清空 `last_error`；强制忘记按 memory_id 删除 outbox，但 relation 事件的 aggregate_id 是 relation_id，导致漏取消。只读定位入口仍是服务仓库 `scripts/diagnose_relation_outbox.py`。
`faaf5dc` 起镜像重试取 `min(OUTBOX_MAX_ATTEMPTS, OUTBOX_RELATION_MAX_ATTEMPTS)`（后者默认 12），不再继承 episode 的超大重试额度。失败探测区分 `RELATION_EPISODE_MISSING`（物理组与缺失 UUID）、端点可见但镜像失败、探测不可用（未知而非缺失）；耗尽为 `failed / RELATION_RETRY_EXHAUSTED`。
**关系权威账本在 Hub SQLite，Graphiti 只是可视化/审计镜像**，镜像失败不应改坏 memory/关系账本。跨组或已失效、按设计不应镜像的事件可跳过结算；仍应同组落图却缺 episode 的事件不得置 `completed` 冒充恢复，也不自动重投正文。恢复验收须核对真实端点及图谱事实，不能只看重试消失。
</memory>

## SQL 锁 / SQLite 与后台队列

提到 **SQL 锁、SQLite 锁、database is locked、SQLITE_BUSY/SQLITE_LOCKED、持锁者或审核队列卡住**，先读 [SQLite 锁诊断机制与入口](references/sqlite-lock-diagnostics.md)。共享连接层的慢事务/等待快照与 Linux 内核写锁证据可关联跨进程锁主；诊断独立于业务 SQLite。

- Hub API / Dashboard / Graphiti / LLM 健康不代表后台处理正常。hub-worker 承载 review/evolution/insight/outbox；review worker 是 `generate_pending_previews` 的执行者。
- worker 的 SQLite 异常隔离与退避只维持处理循环，不等于消除写锁竞争，也不是进程退出后的 supervisor。队列调度与单条预览失败见 [memory-review](../memory-review/SKILL.md)。
- **预览 LLM 调用在写事务外**；锁等待日志标识的是等待方，锁主须以事务与内核证据另行确认。

<memory category="troubleshooting">
evolution 的缺行回填扫描是另一已确认写锁源：在 `BEGIN IMMEDIATE` 内查找尚无分析记录的记忆，会让慢 SELECT 占住唯一 writer；即使没有可补队项，也仍可能扫描，不能只排查 LLM/网络等待。
该路径的事务边界是“写事务外发现候选 → 逐主键短事务复查并补队”；复查当前状态、物理组和既有分析，避免并发拒绝、搬组或补队后写回过期候选。
发现查询由 `idx_memories_evolution_backfill` 部分覆盖索引支撑（`faaf5dc` 起）；索引控制扫描成本，事务拆分控制持锁窗口，两者不能互相替代。
</memory>

<memory category="core-rules">
审核批准链的写锁边界：`apply_extraction_actions` 在 `BEGIN IMMEDIATE` 后调用 Graphiti
`/resolve-entities`，网络等待因此占住 SQLite 唯一 writer；`_retry_locked` / `run_supervised`
只能重试等待方或保活循环，不能缩短该持锁窗口。`/v1/auth/me` 也会写 `last_used_at`，
所以它会作为旁路 writer 被拖成 `database is locked` / 500，即使 Hub / Graphiti 均 ready。
外部解析必须在事务外；短事务内以 review/proposed/group/novelty 版本 CAS 后原子写结果和 outbox；
CAS 冲突应退出事务后重新计算，禁止在事务重试中重复外部调用；认证时间戳应为 best-effort 写。
</memory>

<memory category="core-rules">
Memory Hub“做梦/图谱健康审计”必须按“SQLite 权威账本 → Graphiti 异步投影”语义判定，不能做朴素全量差集：
- `GraphitiClient.recent_episode_uuids()` 只有最近 N 条；`search/search_v2` 是语义 Top-K，`resolve_entities/get_entity_edge` 也不能证明任意 memory episode 不存在。`indexed` 缺 episode 规则必须先有按 `group_id + uuids[]` 的存在性或完整快照接口。
- Graphiti 同 group FIFO 串行抽取；只有 group 无 `pending/retry/processing` outbox 且对象早于稳定余量时才可产生缺失/空图 finding，否则会撞上 episode 已建但实体/边未完成的中间态。
- 预期无 episode 的状态是 `pending_intake`、`pending_extraction`、`rejected`、`hub_only`、`dry_run`、`invalidated`、`deleted`；确定性异常口径限于 `indexed` 确认缺失、`submitted` 超期且无在途 outbox、`failed + GRAPHITI_PERMANENT_ERROR`。
- 跨组关系本就不镜像，不能把“Hub 有关系而图中无边”作为通用一致性异常。
</memory>

<memory category="common-patterns">
图谱治理扩展点：深扫描是维护负载，SQLite WAL 只有一个 writer，应复用 Insight 的独立进程形态、`review_queue_leases` 全局单槽和短事务，而不是塞进 Hub Web/共享 worker 线程。Quarantine 必须在 `MemoryService.search_memories_v2` 的候选收口、fusion/judge 之前同时过滤 Graphiti edge UUID/episode provenance 与 FTS memory ID；只在 UI 或最终输出层过滤会漏路径。当前仅显式实体 merge 具备 `dry_run → expected_snapshot_hash` 的完整 CAS；边更新/删除、实体 rename 尚无同等快照契约，不能自动执行可能已过期的提案。
</memory>

<memory category="common-patterns">
同义实体碎片（`memory-hub`/`memory_hub`/`Memory Hub` 多变体并存、事实边分散在各节点）的定点合并走服务端图谱修订管线。推荐 `POST /api/v1/graph/edits` 显式指定 `merge_into_uuid`：先 `dry_run` 获取 `snapshot_hash`，确认执行时以 `expected_snapshot_hash` 锁定完整图状态。
合并会把源节点事实边迁移到 canonical（同名同端点边合并、episodes 去重）、迁移 episode MENTIONS，并丢弃源↔目标合并形成的自环；全程不调 LLM。**节点摘要不会自动拼接或重总结**：默认保留目标 summary、源 summary 随源节点删除，选 canonical 时须同时核对摘要，必要时在 merge 请求中显式提供目标 summary。
合并不可自动撤销，但全部落 `graph_edits` 审计（before 快照支持人工回滚）；合法子实体（文件/环境变量/专题节点）不要合并，跨物理 group 也不能合并。权威文档 `docs/GRAPH_CURATION.md`。合并只是时点修复——归一化缺陷不除变体会再生（根因见 memory-review 记录的 `_normalize_extraction`）。
执行侧三条行为契约（2026-09-18 实证）：① **preview 实体名 ≠ 图谱实际节点**——curated 预览的变体名经 Graphiti 写入侧 LLM 解析多数不落图（被归并进既有 canonical），规划 merge 前必须用 BFF `?q=<精确名>` 钉入逐个核实实际节点与连接面，禁止照 preview 清单执行。② `expected_source` 逐字段字面比对：BFF `exclude_none` 会剥掉 None 字段，服务端按「该字段应为 null」比对，实际非空即必撞 STALE_PRECONDITION；要么传完整 verbatim，要么整个省略（snapshot_hash 已是主守卫）。③ family 聚合视图的节点 payload 不含 group_id，同名 canonical 可能每物理组各一个，跨组判定只能用 dry_run 的 409 GROUP_MISMATCH 探测。
</memory>

<memory category="troubleshooting">
关卡 2 抽取审核存在性标注是 **group 内口径**：`_entity_existence()` → `Neo4jClient.resolve_entities(group_id, names)` 只按 review 所属 group（继承 memory 的 `project:<pid>`）做三级匹配（exact→casefold→normalized=NFKC+空白折叠，`backend/dashboard_backend/clients.py:907`）；LLM 二次修正后前端重拉 detail 重算，但仍限本组——「新」只表示本组首次出现，不代表全图没有。判读「新」先看该 memory 归属 project 是否碎片组（判据：全组实体同一毫秒诞生 = 一次 approved 写入的产物），再决定是真新实体还是归因碎片。project 派生规则见 references/projects.md。
</memory>

## 人物画像、Insight 与 review-prompts

Dashboard `#review-prompts` 管 6 个 prompt，改「什么样的人信息进画像」只动其中两个，其余无关：

| prompt | 职责 | 与人物画像的关系 |
|---|---|---|
| `intake-filter` | 关卡 1 入库拦截 | 无关 |
| `extraction-preview` | 关卡 2 抽图谱实体 | 只产图谱 Person 实体（检索可见），不进画像 |
| `decision-mining` / `profile-synth` | 画像提案 | **画像内容的唯一来源** |
| `quote-synth` / `memory-evolution` | 语录归纳 / 记忆演化 | 无关 |

画像链路：insight run 把「daily input + 本账号全部 user_id 的记忆」喂给这两个 prompt → 产出**提案** → 人审通过才写入画像 facet。

<memory category="core-rules">
- **facet 强制 EvidenceRef 校验**：画像事实不能手工空写，必须走「记忆 → 该人物的 insight run → 提案 → 审批」证据链。
- **创建 person 是 admin-only**（dashboard 人物中心，agent token 无权）：`kind=child` 自动启用 minor_strict；需锚定账号、设 `hub_user_id`，并先把该 id 绑进账号 user_ids——否则它的记忆不会进入自己 insight run 的输入。
</memory>

## Hook 集成与批量归档

四端（Claude Code / Codex / Pi / Antigravity）共用 `scripts/memory_hook.py`（仅标准库）：capture 先落本地 spool（fail-open 不丢）再上传；首轮自动召回 + 按需检索（Pi 用 `memory_search`，Claude/Codex/Antigravity 用 `search` CLI）。人物卡可手工运行 `memory_hook.py persona-card [--person-id ID]`（默认输出 Hub canonical Markdown，`--json` 输出原始结构）；Pi 另提供 `memory_persona_card` 工具，人物卡的人工查看和修改在 Web 端完成。安装、check、身份、环境变量、Antigravity 与 Pi 机制 → [agent-integration.md](references/agent-integration.md)。**改 `assets/` 下的安装副本（如 pi 扩展模板）必须递增版本号并重跑 install**。

<memory category="core-rules">
新增/修改「目录 → project」归并映射：直接改 state dir 的 `project-aliases.json`（Windows 本机 `C:\Users\admin\.local\state\memory-hub-hook\project-aliases.json`，POSIX `~/.local/state/memory-hub-hook/project-aliases.json`）——它就是本机实际生效的文件，hook 与 upload_sessions 运行时直读、改完即生效、无需 install；保持 `version` 与模板一致 check 即绿（check 只比对 version，不看 aliases 内容差异）。
</memory>

<memory category="core-rules">
Hook 链路有三个独立验收层级：① installer/check 只证明配置就绪；② trace/SQLite spool 持久记录证明本机已捕获并入队；③ Hub session version + full-session 文件证明远端上传完成。不得把 `check ok` 当作端到端收集成功；memory 尚在审核态不等于上传失败，只要 file/session 已入 Hub 即表示收集链路完成。
</memory>

<memory category="core-rules">
MainDev `Tools/AiReview` 内的 Memory Hub 客户端是 CI 专用分支，只做受控召回并关闭普通 capture；地址、超时、重定向和凭证策略也为 CI 特化。它与本 skill 的通用 Claude/Codex/Pi 会话采集客户端是两个兼容面，不可互相覆盖或拿 AIReview 副本作为开发者安装源，尤其不得把 CI 凭证策略带到用户机器。
</memory>

<memory category="troubleshooting">
Pi v30 与 Claude/Codex recall 对纯寒暄/单独测试词做客户端快速跳过：不请求 Hub、不写完成 marker，同 session 后续首个有效任务仍会召回。有效短任务保留原意，不再因字符数过短而替换为宽泛项目背景；排查旧副本仍把 `hi` 改写成「项目概况/架构/决策」时，先看 trace 的 `ext_version` 并重跑 install。
</memory>

<memory category="core-rules">
查询级 Judge 重实现契约（已定版；实现/部署状态须另验，旧 Pi v31 / Judge v15 客户端降级链已否决）：
- prompt 中的 `ws:<id>` / `project:<id>` 是当前 project 的**追加 scope**；Pi v32/共享 Python 客户端只从任务意图段提取（不扫粘贴日志），应用既有 project alias、按出现顺序去重、排除当前项，最多 8 个，通过一次请求交给服务端统一鉴权/合并候选/Judge；领先 `project:` 也不再替换当前 scope。手工工具的 `project` 参数仍可显式选择主 scope。
- 服务端独占 A/B 两阶段：A 产出需求槽位与证据判定，B 只基于 A 的结构化结果综合最终可注入证据。
- 任一阶段失败或 B 结果不可靠都返回空上下文；客户端不得降级注入 `injection_results` 或原记忆，宁可不注入。Pi 将该状态显示为 suppressed，并明确禁止 agent 自动重试。
- Hook 固定请求 `include_audit=true`：同一响应下发 scope、A/B 结构化结果、来源映射、模型/耗时/尝试/状态，不新增 LLM 调用；不下发思维过程。客户端详情文件原样保留这些字段、Hub 完整响应、全部 facts/provenance 与最终实际上下文，但只有 `injection_context` 进入模型。
</memory>

证据协议补充 → [查询级 Judge 的证据引用与适用范围](references/api-notes.md#查询级-judge-的证据引用与适用范围)。

<memory category="troubleshooting">
查询级 Judge 的证据审计不能只看 `completed` / `outcome=injected`：这些状态不证明线索适用于当前问题。
`status=unknown` 且 `source_ids=[]` 表示缺证据槽位；“本次召回无可验证证据，需核对当前代码”
是审核诊断，不是“待核对线索”，不应进入最终上下文。
来源记忆真实存在也不等于相关：相同 C2039/C4996 错误码不能把动画 API/include 的修法认作 Niagara/RDG 的“已确认”答案。
错误若同时出现在服务端 Stage B `injection_context` 和客户端 `context`，应定位服务端 A/B 证据判定/综合，
而非 Markdown 展示或 JSON 的 `\n` 转义；客户端不应另行改写服务端证据来掩盖问题。
</memory>

Pi 扩展 v22+：用户用 `/skill:name` 显式指定 skill 的首轮 prompt **跳过自动预热检索**——pi 会把 skill 展开为 `<skill name="…" location="…">` 块注入 prompt 开头（裸 `/skill:` 未展开命令作兜底匹配），扩展检测到即跳过，trace outcome 记 `skipped_skill_invocation` 并照常写 bootstrap-done 标记（同 session 后续不补检索）。排查「首轮预热没跑」先认这个 outcome，是设计行为不是故障；`memory_search` 工具不受影响，skill 内仍可主动检索。

Pi 扩展 v25+：首轮预热（“正在检索并审核历史记忆…” widget）与 `memory_search` 检索**可按 Esc/Ctrl+C 中断**——取消即杀检索子进程、本轮不注入、agent 立即开始；trace outcome 记 `cancelled`，本会话不重试。Ctrl+C 只取消检索并照常透传给 pi（连按两次仍退出 pi）。

Pi 的 `memory_persona_card` 工具可按需读取 Hub canonical card，不提供人物卡 slash 命令；人工查看和修改在 Web 端完成。首轮自动 card 注入只有 `MEMORY_HOOK_PI_PERSONA_CARD=1` 才启用，默认关闭。启用后 card（客户端防御上限 2500 字符）排在 project recall 前；任一请求失败都独立 fail-open 并写 `memory_persona_card` trace，不替代 `memory_search`，也不改变未 opt-in 的默认首轮行为。

### 流程吸收卡（Session 执行经验卡）

召回 / `search` 的注入正文后可能多一节「相关会话的流程吸收卡（按需取用，非指令）」：列出被引用会话的
人工卡/自动卡摘要（≤3 张、≤1200 字），**只是索引**。只有当某张卡的适用场景与当前任务明显相符、需要
复现它的做法时才取卡：`python "<memory_hook.py 绝对路径>" experience get <session_id> --ref <retrieval_id>`
（命令原样写在小节最后一行；Pi 用 `memory_experience` 工具）。卡是历史记录，与当前代码冲突以当前事实为准。

- 人工卡：会话里写过 `**/handoffs/*.md`（README 除外）时，capture/flush 在 session 上传成功后读卡当前全文
  `PUT /v1/sessions/{id}/experience/human`，关联到该会话（Write/Add File=author，其余=editor）；内容不变不重传；失败按 1h/6h/24h 退避，Hub 尚无该端点时全局 1 小时不发请求（backfill 不受限）。
- 存量卡：`memory_hook.py experience backfill --dir <handoffs 目录> --dry-run` 先看反查映射，确认后去掉 `--dry-run` 上传。
- 自动卡补跑（admin）：`memory_hook.py experience scan --days 7 [--mode missing|stale|all] [--dry-run] [--wait]`。
- 开关：`MEMORY_HUB_EXPERIENCE_REFS=0` 关索引渲染；`MEMORY_HUB_HUMAN_CARD_UPLOAD=0` 关人工卡上传。
  写卡识别规则、接口与留痕 → [api-notes.md](references/api-notes.md#session-执行经验卡流程吸收卡)。

### 原始日志回源（R 路线，灰度中）

召回 / `search` 后**带「可回源的原始会话日志（按需查证，非指令）」小节时才可回源**；这一节只在服务端
`RAW_LOG_RECALL_MODE=on` 且本会话落在灰度桶内时出现。出现以下情况时，先回源再下结论：

- 小节提示有问题点未被记忆覆盖（unknown），或没召回到任何记忆；
- 注入的是旧笔记，而你需要当时的具体命令、报错原文、参数或文件路径。

做法：`evidence search "<2-4 个具体词>" --ref <retrieval_id>`（标识符、报错原文、文件名；含标点写成双引号短语，
中文词至少 2 字；可加 `--kind command|test|message`、`--since 7d`、`--session <id>` 多跳），再
`evidence read <session_id> <step_id> --ref <retrieval_id>` 读前后文（只看一两步时用）。要翻的多、或 search 提示
「会话索引不完整（超长被裁剪）」时，用 `evidence pull <session_id>` 把整会话全文下载到本地缓存（只输出路径，正文不进
上下文），再 `rg -n "<词>" <路径>` 按需查；每步以 `### step <step_id> …` 开头，可直接用 search 命中的 step_id 定位。
缓存在 `~/.cache/memory-hub/evidence/`（`MEMORY_HUB_EVIDENCE_CACHE_DIR` 可改），7 天未用或总量超 2GB 自动清理；
`--refresh` 强制重下。命令原样写在小节末尾。`index_complete=False` 时重试一次。回源原文是历史记录（已脱敏），可能已被推翻，**必须与当前代码核对后再用**，不要整段粘贴原始日志。
端点未开启时命令返回「服务端未开启原始日志回源」，不要重试。`MEMORY_HUB_RAW_LOG_HINT=0` 关小节渲染。
设计与灰度：memory-hub `docs/RAW_LOG_RECALL.md`。

批量归档历史 session 用 `scripts/upload_sessions.py`（漏传检测用 `backfill_missed_pi_sessions.py`），**执行前必须先读 [upload-sessions.md](references/upload-sessions.md)**。两条铁律（用户定版，违反被纠正过）：① 默认 `--hook-namespace` 双资产一起传；② project 归属先 `--dry-run` 出清单给用户 review，确认后才执行。

更多坑位：深度排障（spool FIFO 阻塞、401 积压、过期 upload 重放、feedback 判死等）→ [troubleshooting.md](references/troubleshooting.md)；运维坑（venv 重建、.env 相对路径、备份）→ [deploy.md](references/deploy.md)。
