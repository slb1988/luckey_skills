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

## 环境职能与更新发布

- 先判断机器角色：`.env` 的 `MEMORY_HUB_ENV` = `release`（服务端：部署/重启/迁移）或 `dev`（开发/测试/hook 安装与检索）。**标识不存在时先提醒用户创建添加，不要瞎猜环境**。
- 「更新发布前后端」= 完整流程（不是单纯重启）：① `git pull` → ② 修冲突 → ③ 本地改动及时 commit → ④ `cd frontend && npm run build` → ⑤ `stop_all.sh && start_all.sh && status.sh` 验证；纯「重启」只做 ⑤。细节与验证见 [deploy.md](references/deploy.md)。
- Hub(:9287)=后端、dashboard(:9288)=前端。不要误跳 auto-server-deploy——那是 py_automation 平台（192.168.2.13）的部署，与 memory-hub 无关。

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
| 公网反代路径、移动端布局、用户参数报 422 | [入口问题](references/endpoint-cases.md) |
| 关系写入 503、出站队列反复延期 | [关系投递](references/outbox-relations.md) |
| 演化回填、审核批准引起的写锁竞争 | [写锁案例](references/sqlite-writers.md) |
| 图谱健康、同义实体合并、存在性口径 | [图谱维护](references/graph-health.md) |
| 画像提示、EvidenceRef 和创建人员权限 | [画像证据](references/persona-evidence.md) |
| 项目映射、预热取消、召回阶段与证据质量 | [Hook 诊断](references/hook-diagnostics.md) |
| 本次返回中有流程卡或原始日志回源入口，且需要取证 | [会话证据](references/session-evidence.md) |

服务端仓库文档（NAS 项目 `docs/`）：`USAGE.md`、`API_CONTRACT.md`、`IMPLEMENTATION.md`、`DASHBOARD.md`、`REVIEW_PIPELINE.md`、`MULTI_USER_AUTH.md`、`GRAPH_CURATION.md`（图谱修订/实体合并）。

关卡 2（抽取审核）队列的批量/自动处置走独立 skill：**memory-review**（`.claude/skills/memory-review/`，含 scan/apply 脚本与审核准则）。
每日人物洞察走独立 skill：**insight-daily**（`.claude/skills/insight-daily/`）；它在 `daily-report` 生成日记后只上传相关分节，触发/轮询 insight run，并用本地 manifest 做逐字复核，不修改 `daily-report`。

用户在 Memory Hub 语境提到 `eval`、记忆评估或检索效果验证时，立即按 [retrieval-eval.md](references/retrieval-eval.md) 执行；先做只读 baseline 和"存错还是取错"分层，不把非空结果等同于有效召回。

重提任何默认关闭的 retrieval 开关或候选池/判分输入侧的去重机制前，必须先查 [retrieval-eval.md](references/retrieval-eval.md) 的历史 A/B 结论，不得凭代码读感推断「写好没开过」。`RETRIEVAL_CARD_SELECT` 已于 2026-10-14 被 31 条回放 A/B 否决（judge token 9.9K→10.2K 未降、held-out h02/h09 判分 3→0）。这类机制的失败模式在 judge 判分层（裁短丢上下文），`scripts/probe_candidates.py` 无 LLM 判分、对该回退天然失明，不能当放行门禁；重验必须走带 judge 的回放。同 session 多版本摘要重复注入（2026-10-28 实例：一轮注入同事实 ×3、4 条来源全属同一 session）属已知现状，定版决策：不做 session 折叠、不开卡片开关；若仍需消重复，只许在 Stage B 渲染后的注入文本做行级近似去重（不碰 judge 池与判分输入）。

## 身份、Scope 与检索

除健康检查外，请求需三个身份头 `X-Agent-Id` / `X-Project-Id` / `X-User-Id`（生产另需 `Authorization: Bearer <MEMORY_HUB_API_KEY>`）；group_id 由服务端按身份计算（`global` / `user:{uid}` / `project:{pid}` / `agent:{aid}`），搜索自动覆盖可读的四个 group，客户端不传 `group_ids`。写 global 需 `X-Role: trusted_service/admin`，普通 agent 不要设。

**检索** 先核对当前项目和 [项目映射](references/projects.md)。按需用 `python3 scripts/memory_hook.py search "<关键词>" --agent`（从本技能目录运行）。只有确实无匹配时才换词或核对相关项目。用户取消、审核抑制或服务异常时不自动重试，不向模型回填候选原文。诊断字段按需用 `--json`，不把整包结果注入上下文。检索使用 `/v1/memories/search-v2`，不能绕过 Hub 直查 Graphiti。只有 `GRAPHITI_UNAVAILABLE` 才指示该后端故障。v1 全文搜索结果不可直接比较，错误码和请求协议见 [API](references/api-notes.md)。

## SQL 锁 / SQLite 与后台队列

提到 **SQL 锁、SQLite 锁、database is locked、SQLITE_BUSY/SQLITE_LOCKED、持锁者或审核队列卡住**，先读 [SQLite 锁诊断机制与入口](references/sqlite-lock-diagnostics.md)。共享连接层的慢事务/等待快照与 Linux 内核写锁证据可关联跨进程锁主；诊断独立于业务 SQLite。

- Hub API / Dashboard / Graphiti / LLM 健康不代表后台处理正常。hub-worker 承载 review/evolution/insight/outbox；review worker 是 `generate_pending_previews` 的执行者。
- worker 的 SQLite 异常隔离与退避只维持处理循环，不等于消除写锁竞争，也不是进程退出后的 supervisor。队列调度与单条预览失败见 [memory-review](../memory-review/SKILL.md)。
- **预览 LLM 调用在写事务外**；锁等待日志标识的是等待方，锁主须以事务与内核证据另行确认。

维护图谱前先核对 [账本与投影](references/graph-health.md)。合并涉及不可自动撤销的修改，先预览、确认授权和适用范围。创建人员需要管理员权限，画像事实必须有可验证证据。

## Hook 集成与批量归档

四端（Claude Code / Codex / Pi / Antigravity）共用 `scripts/memory_hook.py`（仅标准库）：capture 先落本地 spool（fail-open 不丢）再上传；首轮自动召回 + 按需检索（Pi 用 `memory_search`，Claude/Codex/Antigravity 用 `search` CLI）。人物卡可手工运行 `memory_hook.py persona-card [--person-id ID]`（默认输出 Hub canonical Markdown，`--json` 输出原始结构）；Pi 另提供 `memory_persona_card` 工具，人物卡的人工查看和修改在 Web 端完成。安装、check、身份、环境变量、Antigravity 与 Pi 机制 → [agent-integration.md](references/agent-integration.md)。**改 `assets/` 下的安装副本（如 pi 扩展模板）必须递增版本号并重跑 install**。

会话卡和日志仅作历史证据。没有回源入口时不尝试读取原始日志。需要原始命令或报错且本轮有回源提示时，先按 [会话证据](references/session-evidence.md) 查证。

批量归档历史 session 用 `scripts/upload_sessions.py`（漏传检测用 `backfill_missed_pi_sessions.py`），**执行前必须先读 [upload-sessions.md](references/upload-sessions.md)**。两条铁律（用户定版，违反被纠正过）：① 默认 `--hook-namespace` 双资产一起传；② project 归属先 `--dry-run` 出清单给用户 review，确认后才执行。

更多坑位：深度排障（spool FIFO 阻塞、401 积压、过期 upload 重放、feedback 判死等）→ [troubleshooting.md](references/troubleshooting.md)；运维坑（venv 重建、.env 相对路径、备份）→ [deploy.md](references/deploy.md)。
