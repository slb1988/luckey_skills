# Memory Hub API 实测备忘

服务端仓库的 `docs/API_CONTRACT.md` 是权威契约；本文件记录客户端**实测确认**的契约细节与常用 curl。
权威契约与本文件冲突时以权威契约为准，并更新本文件。

## 端点总览

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/health/live` | 存活探针 |
| GET | `/health/ready` | 就绪探针（含 graphiti/metadata 依赖） |
| POST | `/v1/files/uploads` | 初始化文件上传（只收元数据 + SHA-256） |
| PUT | `/v1/files/uploads/{upload_id}/content` | 上传 session JSON 原始字节流 |
| POST | `/v1/files/uploads/{upload_id}/complete` | 校验并置为 available |
| GET | `/v1/files/{file_id}` / `/download` | 文件元数据 / 下载 |
| POST | `/v1/sessions` | 由 Hub 分配 session_id |
| PUT | `/v1/sessions/{session_id}/versions` | 提交不可变 session 版本 |
| GET | `/v1/sessions/{session_id}` / `/versions/{v}` | 查询 latest / 确定版本 |
| POST | `/v1/sessions/{session_id}/title/generate` | LLM 生成单个 session 标题（机制见下文「Session 标题」） |
| POST | `/v1/memories` | 写入精炼记忆（返回 202，初始 pending） |
| GET | `/v1/memories/{memory_id}` | 查询索引状态 |
| POST | `/v1/memories/search` | 检索记忆（v1，纯 FTS，无质量门禁） |
| POST | `/v1/memories/search-v2` | 检索记忆（v2，LLM 质量门禁；三端 hook 实际走这个） |
| GET | `/v1/projects` | 列出已知 project（含 memory/session 计数，用于选择检索 scope） |
| POST | `/v1/memories/{memory_id}/invalidate` | **admin**：单条强制遗忘——status=invalidated、取消在途 outbox、Graphiti episode 级联删除、审计留痕；审核中的 memory 报 409（走 review reject）；随 session 删除的报 409 |
| POST | `/v1/sessions/batch-delete` | session 级软删 + Graphiti 清理（episodes/memories/files 级联，幂等）；体：`{"schema_version":"session-batch-delete/1","session_ids":[...]}` |
| PUT | `/v1/sessions/{session_id}/experience/human` | 上传/覆盖人工交接卡并关联到写卡的 session（见下文「Session 执行经验卡」） |
| GET | `/v1/sessions/{session_id}/experience` | 按需取卡（`ref`/`via`/`format=md\|json`），写一条 `experience_fetches` |
| POST | `/v1/admin/session-experiences/scan` / GET `…/scan/{job_id}` | **admin**：自动卡补跑任务与进度 |
| DELETE | `/v1/projects/{project_id}` | **admin**：project 整体删除（级联记忆/图谱/源文件，不可逆）；守卫、级联顺序与去重保护见下文「删除/失效的四种路径」 |

**手工 POST /v1/memories 也进审核管线**：写完状态是 `pending_extraction`（关卡 2 待审），不是立即 indexed；
需 review approve（original/curated）后才出队进 Graphiti、检索可见。轮询 `GET /v1/memories/{id}` 看到
`pending_extraction` 不是卡住，是待审核。

## 检索：v2 与 v1 的差异（实测）

**v1 响应结构是图谱边列表**：`{"facts": [{"fact": "<边文本>", "name": "<边类型>", "created_at", ...}], "groups", "query"}`——没有 `results`/`memories` 字段，条目不携带 memory_id（边 uuid 是唯一标识），也不携带 group 标签（搜索自动覆盖可读的 global/user/profile/journal/project 五个组，无法从单条结果区分来源组）。写检索脚本解析错 key 会静默全 0 命中（2026-09-07 Orca worker 实测踩坑）。

三端 hook（memory_hook.py / Pi 扩展预热与 memory_search）实际打的是 `POST /v1/memories/search-v2`，
schema `memory-search/2`，请求体固定带 `quality_mode=llm` + `session_view=captured` + `scope_mode=current_project`
+ `include_audit=true`；任务意图中显式 `ws:<id>` / `project:<id>` 另作为 `referenced_project_ids`（最多 8 个）
追加到当前 project，同一候选池统一判定，不发多次请求。LLM A/B 总读超时 120s。与 v1 的关键差异：

- **两阶段质量门禁**：Stage A 生成必要信息槽位并判候选证据；Stage B 只综合最终放行 evidence，返回模型可直接使用的 `injection_context`。`results` 仅供兼容/审计，不进入模型。
- **空失败原则**：Stage A 请求级故障仍 fail-closed 503；Stage B 不可用、超时、非法或无可靠输出时 HTTP 可保留 `results`，但 `injection_context=""` 且 `quality.stage_b.status=suppressed_*`。客户端不得拼接 results、旧 `injection_results` 或原记忆兜底。
- **跨 project**：`referenced_project_ids` 不替换当前 project；服务端去重、验证存在性与可读权限。未知返回 `REFERENCED_PROJECT_NOT_FOUND`，无权返回 `REFERENCED_PROJECT_FORBIDDEN`，不静默缩窄。
- **详细审计**：`include_audit=true` 返回解析后的 `audit.scope/stage_a/stage_b`（slots、judgments、来源、model、attempts、format_retries、elapsed/status/reason），不返回 raw thinking/CoT；同一结构按 `retrieval_id` 持久化。
- **结果不可直接对比**：v1 的输出是未过 LLM 门禁的原始 FTS 结果；v2 的 `results` 是 Stage A 放行结果，真正注入内容是 Stage B 的 `injection_context`，三者不能混算。
  排查「检索测试结果跟 hook 召回对不上」时，先确认对比的客户端走的是 v2——dashboard 检索测试的后端代理
  （clients.py）2026-09 起已对齐 v2（若 dashboard 仍返回无门禁结果，先查 NAS 部署是否包含该修复）。
- **纯关键词堆叠 query 在 v2 门禁下可全灭**（2026-09 project:maindev 盘点实证）：LLM judge 判「无贴合意图」
  即 0 返回，而纯 FTS 的 v1 同 query 仍返回候选——「v1 有、v2 空」是门禁设计行为，不是写入失败。
  验证「写入是否可检索」必须用 answer-level 自然语言问句（「X 的最终结论是什么？」），不要用关键词列表；
  裸标识符 query 只断言 presence，不断言 rank（judge13 实证见 retrieval-eval.md）。

### 查询级 Judge 的证据引用与适用范围

<memory category="core-rules">
- 审核后内容是检索输入的一部分，必须保留其来源与版本，不能只在审核界面展示修订结果。
- 原文证据由模型选择片段编号、服务端校验来源并回填原文；不要求模型逐字重抄。模型重复转述与逐字来源校验叠加会误删真实证据，编号引用解决的是这一协议错配，不是放松来源校验。
- 同一问题允许保留多条相关证据，并明确各自适用范围；纠正只在证据支持的范围内生效，不能凭空判定“已被替代”或覆盖其他场景。
</memory>

服务端检索分层图：Memory Hub 仓库 `docs/RETRIEVAL_LAYERS.mmd`。

## Session 执行经验卡（流程吸收卡）

权威契约：服务端 `docs/API_CONTRACT.md`「Session 执行经验卡」一节（M3+M4a）。客户端实现全在
`scripts/memory_hook.py` 的「Session 执行经验卡」段，测试 `scripts/tests/test_experience_cards.py`。

**Hub session id**：`hub_session_id(source, project_id, 原始 id)` = `normalize("<source>:<project 或 archive>:<原始 id>")`，
`StateStore.enqueue` 与 `requester_session_id` 共用。**同一原始 session 只对应一个 Hub session**（2026-12-13 用户定版）：
project 取值优先级 = 本机 spool 里该原始 id 已固定的 project（`StateStore.pinned_project`：首个 completed job 优先，
跳过 failed）> transcript **起始 cwd**（`transcript_start_cwd`，第一条带 cwd 的记录）派生 > hook 当前 cwd 兜底。
中途 cd 到子目录（如 `Matcha → Matcha/docs/handoffs`）不改变归属。此前按捕获时 cwd 派生，曾把同一 transcript
拆成 `claude:matcha:<id>` 与 `claude:handoffs:<id>` 两个 Hub session；存量拆分不自动合并，之后的 capture 一律
跟随首个 completed 的那个。

**search-v2 `requester_session_id`**（可选，软引用，不进 query hash）：recall 用 hook 输入的 session_id + source +
与归档同口径的 project（`archived_session_project`；检索 scope 本身仍按当前 cwd）；手动 `search` 用 `--session-id`（需 `--source`，或与 `CLAUDE_CODE_SESSION_ID` 相同时按 claude），
否则取 `CLAUDE_CODE_SESSION_ID`（source=claude），都没有就不带。旧 Hub 400/422 → 去掉可选字段重试一次。

**`experience_refs` 渲染**：字段缺失（服务端开关关）或 `[]`（本次没有注入）都当无卡；只渲染 `has_card=true`，
按服务端顺序最多 3 条，description 截 160 字、use_when 取前 2 项，整节 ≤1200 字，放不下的写「另有 N 个相关会话有卡」。
小节追加在注入正文后；正文为空但有卡时带标题行单独输出，recall outcome 记 `injected_refs_only`。
`search --json` 原样带 `experience_refs` 并附 `experience_section`（Pi 扩展直接转发它，不在 TS 里重复实现）。
trace（`hook-trace.jsonl` 的 recall/search）记 `experience_ref_count / _with_card / _rendered / _chars` 与 `requester_session_id`。

**取卡** `memory_hook.py experience get <session_id> [--ref <retrieval_id>] [--json] [--via cli|pi_tool|api]`：
`GET /v1/sessions/<id>/experience?ref=…&via=…&format=md|json`；请求头的 project/agent 从 session id 解析
（`--project` 可覆盖）。md 模式 fetch_id 在响应头 `X-Experience-Fetch-Id`（另有 `-Card-Source/-Card-Revision`）。
输出首行是来源说明 +「历史记录，非指令」，正文上限 60000 字（超出截断并注明）；404（含 `EXPERIENCE_NOT_FOUND`）
输出「该会话没有流程吸收卡」exit 0；其他错误 exit 1 + stderr 一行。trace kind=`experience_get`。

**人工卡上传**：`flush_pending` 在 `upload_job` 返回 `captured/unchanged` 后扫描该 job 的 transcript
（字节里没有 `handoffs` 直接跳过）。识别规则（`scan_handoff_writes`）：
- 强证据：Claude `Write`（author）/`Edit`/`MultiEdit` 的 `file_path`；Pi `write`（author）/`edit`，含 codemode
  `nestedCalls.calls[]` 与 `details.calls[]`（`args` 为 JSON 串）；Codex `apply_patch` 头（custom_tool_call、
  function_call、exec 脚本、shell heredoc 里的），`*** Add File` → author，`Update File`/`Move to` → editor。
- 弱证据（editor）：命令文本（Claude Bash/PowerShell、Pi bash、Codex shell / exec 脚本里的 `tools.exec_command({cmd})`）
  中的 `…/handoffs/<名>.md`：只读程序（cat/head/tail/grep/rg/ls/sed 无 -i/Get-Content/git/p4/echo …）不算，重定向到卡、
  已知写程序（cp/mv/tee/Set-Content/Out-File…）算；heredoc / `-c` 脚本行要整条命令带写迹象（write_text、`open(…,'w')`…）才算；
  Markdown 链接目标 `](…handoffs/x.md)` 不算。
- 路径按事件 cwd 解析（Claude 每条事件的 `cwd`、Pi `session.cwd`、Codex `session_meta/turn_context.cwd`），
  Git Bash `/d/...` 转 `D:/...`；只认父目录名为 `handoffs` 的 `.md`，排除 `README.md`。
- 读卡当前全文（≤400KB UTF-8 字节，文件名须 `^[A-Za-z0-9][A-Za-z0-9._-]{0,150}\.md$`）PUT，body 带
  `schema_version: experience-human-card/1`、`file_name`、`content`、`source_path`、`relation_hint`。
- 幂等台账：spool 库表 `human_card_uploads(user_id, session_id, file_name, content_sha256)`；失败只写 trace
  （kind=`experience_human_upload`）；扫描/上传任何异常 fail-open，不影响 session 上传结果。
- 失败退避（hook 路径）：表 `human_card_failures` 按 (用户, Hub session, 文件名) 记连续失败次数，第 1 次失败后 1h、
  第 2 次 6h、之后 24h 封顶内不重试（卡内容变了也照退避），成功清零；命中记 trace `outcome=skipped_backoff`。
- 端点不可用全局短路：失败为 405、404 且无业务错误码（旧 Hub 未注册路由的默认 404；`RESOURCE_NOT_FOUND` 等业务 404 除外）、
  或 `NETWORK_ERROR`（旧 Hub 对超 64KB 请求体直接 RST）时，表 `hook_flags` 记 `hub_human_card_unsupported_until`=1 小时，
  期间所有人工卡都不发请求，每次 flush 只记一条 trace `outcome=skipped_unsupported`，不打 stderr。401/403/413/400/超时不触发。
  任何一次上传成功即解除。`experience backfill`（人工显式执行）不受退避与短路限制，失败把 Hub 错误原样打到 stderr。
- 旧 Hub 提示：`experience get`（404 仍 exit 0 输出「该会话没有流程吸收卡」）、`experience scan`、`backfill` 遇到
  路由不存在（同上判定）时 stderr 追加「服务端尚未部署流程吸收卡接口（需要 memory-hub ≥ 4e12caf）」。
  flush 结果仅在有卡时多一个 `human_cards` 计数。

**存量回填** `experience backfill --dir <handoffs> [--dry-run] [--json] [--root source=dir …]`：扫描
`~/.claude/projects`（跳过 `subagents/`）、`~/.pi/agent/sessions`、`~/.codex/sessions`、`~/.gemini/antigravity*/brain`（跳过 `chunks/` 与子代理），按同一套规则反查写卡会话；
Hub id 优先取本机 spool 里该 transcript 固定的 session_id（首个 completed job），否则按起始 cwd 派生。每张卡按「强证据 Write 最早
→ 其他强证据 → 弱证据」排序，第一位为 author。非 dry-run 时 author 先 PUT（hint=author），其余一律 hint=editor
（Hub 的 `sessions.created_at` 是上传时间，不能让后上传的旧会话凭 hint 改判 author）。同名卡写在其他目录的只列出不上传；
扫不到写入记录的卡单独列出不猜；frontmatter `session_id` 与反查结果是否一致一并显示。

**补卡扫描（admin）** `experience scan --days 7 [--before ISO] [--mode missing|stale|all] [--dry-run] [--wait]`：
`POST /v1/admin/session-experiences/scan`（`schema_version: experience-scan/1`），`--wait` 轮询
`GET …/scan/{job_id}` 到 completed/failed，进度打 stderr，结束打印任务 JSON 与 `next_before`。

## 完整写入流程（顺序固定）

```text
初始化上传 → 上传字节流 → complete 校验 → 提交 SessionVersion → 写精炼 Memory → 等 submitted/indexed
```

1. `POST /v1/files/uploads`：传 `size_bytes`、`sha256`、`media_type`、`compression`，拿 `upload_id` + `file_id`。
2. `PUT /v1/files/uploads/{upload_id}/content`：`--data-binary @file`，原始字节流，不 base64。
3. `POST .../complete`：等 `status: available`。
4. `PUT /v1/sessions/{id}/versions`：首版本 `base_version=null, update_mode=replace`；后续 `base_version=latest, update_mode=append`（文件仍是完整快照）。
5. `POST /v1/memories`：传 `session_id/session_version/file_id` + `scope_type` + `memory_type` + `distilled_content` + `summary`，拿 `memory_id`（状态 `pending`）。
6. `GET /v1/memories/{id}` 轮询直到 `indexed`。

约束详见下文「变更端点必须带 Idempotency-Key」与「文件上传通道的字段约束」。
完整带变量的 curl 示例见服务端仓库 `docs/USAGE.md` 第 7 节。

## 变更端点必须带 Idempotency-Key

`POST /v1/files/uploads`、`PUT /v1/sessions/{id}/versions`、`POST /v1/memories` 等写操作要求
`Idempotency-Key` 请求头（≤256 字符）。缺失时返回：

```json
{"error":{"code":"INVALID_ARGUMENT","message":"Idempotency-Key header is required and must be <= 256 chars"}}
```

- 同 key + 相同请求 → 服务端去重（安全重试）；同 key + 不同请求 → `IDEMPOTENCY_CONFLICT`。
- 手写脚本时用**确定性 key**（如 `manual-upload:{kind}:{session_id}:{sha256前16位}`），中断重跑天然幂等；
  内容变化时 sha 变化自动生成新 key，不会冲突。
- GET 请求与 `POST /v1/memories/search` 不需要该头。

## 文件上传通道的字段约束（实测）

| 字段 | 约束 |
|---|---|
| `media_type` | 只接受 `application/json` 或 `application/gzip`（其他值 400 `literal_error`） |
| `compression` | 接受 `none` / `gzip` |
| session 内容 | **必须是合法 JSON 文档**；原始 .jsonl（多行 JSON）被拒：`INVALID_ARGUMENT "session file is not valid JSON"`（trailing garbage） |

- 多行 transcript 需包装成单个 JSON 文档再上传。`scripts/upload_sessions.py` 用
  `agent-session-archive/1` 包裹：`{schema_version, source:{agent,session_id,cwd,transcript_path,format}, event_count, events[]}`，
  紧凑序列化保证同内容同 SHA-256（跨机器幂等）。
- 初始化后未完成 `complete` 的上传会过期，重传需重新初始化。

## 常用接口速查

```bash
HUB_URL=https://luckeyhome.site/memory-hub/agent-api
# 请求头：X-User-Id / X-Agent-Id / X-Project-Id（生产另需 Bearer token；写操作另需 Idempotency-Key）
# 2026-08-22 起 Hub(:9287) 与 dashboard(:9288) 都强制 Bearer MEMORY_HUB_API_KEY（enabled outside development），
# 缺失返回 UNAUTHENTICATED；dashboard 报 “requires DASHBOARD_API_KEY” 但用的是同一把 key 值。
# upload_sessions.py 拉 inventory 会自动带 Bearer（传 --api-key 或设置 MEMORY_HUB_API_KEY）。

# 0) 列出已知 project（检索前先确认该用哪个 project scope；返回含 agent_ids 可核对归档归属）
curl -sS "$HUB_URL/v1/projects" -H "X-User-Id: $USER_ID" -H "X-Agent-Id: $AGENT_ID" -H "X-Project-Id: $PROJECT_ID"

# 1) 检索记忆（body 不带 user_id；body 的 agent_id/project_id 必须与请求头一致）
curl -sS -X POST "$HUB_URL/v1/memories/search" -H 'Content-Type: application/json' \
  -H "X-User-Id: $USER_ID" -H "X-Agent-Id: $AGENT_ID" -H "X-Project-Id: $PROJECT_ID" \
  -d '{"schema_version":"memory-search/1","query":"...","agent_id":"...","project_id":"...","limit":10,"session_view":"captured"}'

# 2) 查询记忆索引状态（pending/submitted/indexed/failed）
curl -sS "$HUB_URL/v1/memories/{memory_id}" -H "X-User-Id: $USER_ID" -H "X-Agent-Id: $AGENT_ID" -H "X-Project-Id: $PROJECT_ID"

# 3) 健康检查（dependencies.graphiti 才反映上游连通）
curl -sS "$HUB_URL/health/ready"

# 4) 下载已归档 session 文件（验证归档保真度）
curl -sS "$HUB_URL/v1/files/{file_id}/download" -H "X-User-Id: $USER_ID" -H "X-Agent-Id: $AGENT_ID" -H "X-Project-Id: $PROJECT_ID"
```

## Memory 索引状态

- `pending_intake` / `pending_extraction`：在审核管线里（关卡 1 / 关卡 2），手工 POST 的记忆也走这里；需 review approve 才出队进 Graphiti，不是卡住。
- `pending`：已可靠落库，尚未投递 Graphiti。
- `submitted`：Graphiti 已接受，等待 episode 可查询确认。
- `indexed`：对应 group 最近 episodes 中已确认该 memory_id。
- `failed`：永久错误或重试耗尽（看 `error_code`）。

## Session 标题（session_titles 表）

- `session_titles` 表（schema v28 起）：每 session 一行；`source` 区分 `auto`（LLM 生成）/ `manual`（人工改），manual 受 CAS 保护、auto 永不覆盖；命名失败与 no_content 都落 `naming_failed` 状态留痕（v33 起含 `naming_attempts` 计数）。
- 服务端命名 `_name_session_with_llm()`：取 session 开头 12 条消息 × 各 500 字符、总 4000 字 digest → `SESSION_TITLE_LLM_*`（缺省回落 `REVIEW_LLM_*`）固定 `thinking_disabled=True` → 清洗后落库；dashboard 直接展示标题。非 force 落库前有「仍无标题」复查；CAS 拦 manual 如实返回 `skipped_manual`。
- **批量入口（2026-10-18 起已部署）**：`scripts/name_sessions.py`（默认前一天 dry-run；`--apply` 写库；`--all` 全量 keyset 游标回填；`--session-id` 单个；失败重试 24h 冷却 + 5 次上限）+ NAS cron 每日 05:05（`install_naming_cron.sh` 安装，QTS busybox crontab 无 suid 时直改 /etc/config/crontab）。Spec：`.claude/plans/Session空标题每日批量命名Spec.md`。
- 命名素材解析 `extract_messages()` 的事件形态覆盖：pi（`events[].type=message`）、claude-code（`type=user|assistant`）、codex（`type=response_item` + `payload.type=message`，正文在 content 的 input_text/output_text 块；developer/reasoning/工具事件跳过）、antigravity（`type=USER_INPUT` + `source=USER_EXPLICIT` 剥 `<USER_REQUEST>`，以及 `type=PLANNER_RESPONSE`）、窗口快照回退顶层 `messages` 列表。**注意 codex 覆盖是 567a240 补的**：此前 codex 全量封套（agent-session-full/1）提取为 0 条，命名必报 no_content——遇到某 agent 来源集中 no_content 时先怀疑解析形态缺口，不是会话真空。

## 关系（边）没有公开数据面端点

Hub HTTP API（9287）没有任何「给两条 memory 建关系」的端点；边的唯一产生途径是写侧自动管线：
`POST /v1/memories` 过审核后服务端自动排队 memory-evolution 演化分析，由 LLM 把新 memory 与候选旧记忆
比对，产出 SUPERSEDES/CONFIRMS 等关系边（账本落 Hub SQLite，镜像到 Graphiti）。客户端想引导建边，
只能在 `distilled_content` 里写**显式关系句式**（「X 取代了 Y」「X 依赖 Z 的配置」），无法直接指定；
服务端演化 LLM 网关未配置时关系缺席，但不影响写入与检索。存量同义实体碎片的合并另走 graph edits
（见 SKILL.md「同义实体碎片」memory 块），与本管线无关。

<memory category="core-rules">
关系时间契约跨越 Hub 账本与 Graphiti overlay：`POST /memory-relations` 的 `effective_at` 是 `datetime`，不是任意非空字符串。Hub 若放行 `2026-07` 这样的月份值，关系与 outbox 可入账，镜像却会被 DTO 以 HTTP 422 永久拒绝。
日期兼容性须在权威关系/outbox 入账前统一校验；不兼容值应拒绝，不能无依据补成月初或吞成“未知时间”。
这一复现证明接口契约缺口，不证明历史某条 422 的具体字段；历史归因仍须核对原 payload 或验证响应。
</memory>

## 错误码表

| code | 处理 |
|---|---|
| `UNAUTHENTICATED` | 检查 Bearer token、X-Agent-Id/X-Project-Id |
| `SCOPE_FORBIDDEN` | 资源越权；global 写需受信角色 |
| `RAW_SESSION_CONTENT_FORBIDDEN` | 完整内容改走文件上传通道 |
| `FILE_TOO_LARGE` | 超 100MiB 原始 / 250MiB 解压上限 |
| `FILE_NOT_AVAILABLE` | 先 complete，或上传已过期需重新初始化 |
| `SESSION_REFERENCE_MISMATCH` | session/version/file 不是同一确定版本 |
| `SESSION_VERSION_CONFLICT` | base 不是 latest；拉 latest 重生成快照 |
| `IDEMPOTENCY_CONFLICT` | 同 key 用于不同请求；换新 key |
| `GRAPHITI_UNAVAILABLE` | 检查 `10.77.77.6:8005/healthcheck`；≠空结果 |

所有错误返回 `error.code/message/request_id/retryable/details`，`request_id` 同时出现在 `X-Request-Id` 响应头。

## 删除/失效的四种路径（按粒度选择）

| 场景 | 路径 | 效果 |
|---|---|---|
| memory 还在审核队列（pending_intake/pending_extraction） | review reject（memory-review skill） | 终态，不进图谱；此时调 invalidate 会 409 |
| memory 已 indexed，但其 session 仍要保留 | `POST /v1/memories/{id}/invalidate`（admin） | status=invalidated、在途 outbox 取消、Graphiti episode 级联删除、`graph_edits` 审计留痕；检索不再命中；同内容可重新学习 |
| 整个 session 归错 scope / 整体移除 | `POST /v1/sessions/batch-delete` | 软删 session + 级联清 memories/episodes/files，幂等；返回逐 session 的 `episodes_deleted/memories_affected/files_removed` |
| 整个 project 误传/废弃，连图谱一起移除 | `DELETE /v1/projects/{project_id}`（admin，不可逆） | 级联删 Graphiti 分组 + SQLite 全部关联表 + 无共享引用的源文件 |

`DELETE /v1/projects/{id}` 的非显然语义（93701b4 实证）：
- **守卫**：参与过 project 合并映射 → 409；被 active person 用作 default_project → 409；本地无此 project → 404（幂等，重复删安全）。
- **顺序固定**：先删 Graphiti 分组（失败 503，SQLite 一行不动，可整体重试）→ 单事务级联删 SQLite 关联表（memories/sessions/versions/files/review/intake/outbox/关系账本/insight 等，FTS 触发器自动清）→ 提交后才 best-effort 删他组游离 episode 与源文件。
- **内容寻址去重保护**：源文件按 SHA-256 共享，同一 SHA 仍被其他 session 引用时只删元数据、不动文件。
- **部分失败不静默**：502 `PROJECT_DELETE_PARTIAL`，响应带逐表计数与失败明细。
- Dashboard BFF 侧有对应鉴权代理 `DELETE /api/v1/projects/{id}`（面板 Projects 页删除按钮走它，输入 project 名二次确认）。

**admin 鉴权口径与 docs 矩阵不符（93701b4 实测）**：`docs/MULTI_USER_AUTH.md` 称 project-merges 等管理端点需 session token，实际仅 `/v1/admin/*` 强制 `token_type=session`；数据面 admin 端点（含 project delete）只校验 `role=admin`——**admin 角色的 agent token 也能调删除**。是否收紧未定时，排查「权限够不够」按 role 而非 token_type 判。

服务器侧 SQLite 手术（cleanup-misscoped-sessions.md runbook）只在以上端点都不够用时才需要。

## 滚动档案模式（动态信息的推荐载体）

动态变化的主题（如孩子的学习进度——「现在不会，过段时间就会」）不适合落静态笔记文件；推荐用
**确定性 session id 的手工容器**（如 `manual:xiaoyingtao:profile`）：首版 `update_mode=replace`，
后续更新 `base_version=latest, update_mode=append` 追加不可变版本，检索始终命中 latest，
物理上保留全部历史版本可溯源。归档身份仍归机主 user_id，信息主体写在 distilled 的「对话主体」
标记里（见 agent-integration.md「chat-hub 微信会话特殊处理」）。
