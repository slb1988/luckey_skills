# 手动批量上传历史 session（upload_sessions.py）

> 从 SKILL.md 移出的批量归档细节。live hook 归档机制见 [agent-integration.md](agent-integration.md)；Codex 格式解析等排障见 [troubleshooting.md](troubleshooting.md)；误归档后的清理见 [cleanup-misscoped-sessions.md](cleanup-misscoped-sessions.md)。

`scripts/upload_sessions.py`（仅标准库）把任意机器/目录下的历史 session 记录（`.jsonl`）批量上传到
Hub，每个文件成为独立 session（`{source}:{原始session_id}`），并附一条可检索的 `session_summary`
记忆。适用于 hook 上线前的历史归档、其他电脑导出的 session 等（`memory_hook.py` 没有 backfill 子命令，
capture 只处理当前 live transcript）。

配套脚本 `scripts/backfill_missed_pi_sessions.py` 回答「有没有漏传」并一键补传（本机专用，2026-08-22 加入）。
检测原理：Hub `sessions` 表是全部已归档 session 的 ground truth（id 形如 `pi:<project>:<uuid>`），本地
pi session 文件名 `<ts>_<uuid>.jsonl` 的 uuid 即 session id，两边按 UUID 求 diff（local − hub）=
全量漏传清单——比查 spool/pi-trace 更直接，且能覆盖 hook 上线前的历史 session。脚本再按首条 user 消息
签名排除 auto-skill extraction 等 LLM 分析子 session，最后以 `--hook-namespace` 调 upload_sessions.py
幂等回填（可中断重跑）。**该脚本需直接读 Hub SQLite（sessions 表），只能在能访问 Hub 数据目录的机器上跑
（NAS 本机）；普通工作站跑不了全量 diff**，跨端漏传检测只能用下面的 HTTP 逐个探测或 sweep 深扫。

跨客户端（pi + claude + codex）漏传检测没有现成一键脚本（backfill 脚本只覆盖 pi）：Hub 客户端 API
无 list sessions 端点，只能本地枚举各端 session 文件 → 排除 spool 已完成/在途 job → 按三段式
session_id `{source}:{project}:{uuid}`（uuid 即文件名，project 按别名映射推导）用
`GET /v1/sessions/{id}` 逐个探测，404 = 确认漏传。判定时须先排除三类非漏传：spool 在途（queued 会
自己传完，别急着补）、当前存活会话（hook 尚未收尾）、明确无归档价值的临时会话（如冒烟测试 cwd 的
builder 产物）。

## 两条铁律（2026-08-20 用户定版，违反被明确纠正过）

1. **默认必须双资产一起传（`--hook-namespace`）**：快照 + 完整 session 文件一次到位，禁止先用普通
   模式传单资产、再 `--backfill-full` 补——那是返工。普通单资产模式只用于确实没有完整 jsonl 源的场景。
2. **project 归属必须先经用户 review**：任何批量上传实际执行前，先 `--dry-run` 生成每个 session 的
   归属 project 清单交给用户确认，用户点头后才去掉 dry-run 执行；不得自作主张选定 `--project-id`
   （包括"按 skill 文档默认 agent-history"也不行——文档默认值也要用户确认）。

## 历史 session 文件位置（Windows）

- Claude Code：`%USERPROFILE%\.claude\projects\<slug>\*.jsonl`（文件名即 session UUID）
- Pi：`%USERPROFILE%\.pi\agent\sessions\<slug>\*.jsonl`（文件名 `<UTC时间戳>_<uuid>.jsonl`，单项目可积累上千个）
- Codex：`%USERPROFILE%\.codex\sessions\`（递归子目录，单机可积累数百个、上百 MB）
- Antigravity：`~/.gemini/{antigravity,antigravity-cli,antigravity-ide}/brain/<uuid>/.system_generated/logs/transcript_full.jsonl`（Windows 为 `%USERPROFILE%\.gemini\...`；扫描自动跳过 `chunks/` 分片、已有 `transcript_full.jsonl` 时的 `transcript.jsonl`，并从只读 `conversation_summaries.db` 提取 `cwd`/标题及排除子代理会话）

slug 方案各家不同：`E:\sununity` 在 Claude 是 `E--sununity`，在 Pi 是 `--E--sununity--`——定位时按
`sessions/` 实际列表匹配，不要自行推算。

## 定时兜底 sweep（sweep_missed_sessions.py）

`scripts/sweep_missed_sessions.py` 是本机（Windows / macOS，走 Hub API，不依赖 NAS SQLite）的漏传兜底：
扫描四端（`pi,claude,codex,antigravity`）session 目录近 N 天文件（默认 10 天），按「本地文件 − spool completed − Hub 探测」
三层比对定位缺口，逐个调 upload_sessions.py（`--hook-namespace` + `MEMORY_HUB_TITLE_LLM=0`）
幂等补传。复用 memory_hook 的 project 派生口径；30 分钟内仍在写入的文件视为 live 跳过；
spool 中 queued/retry 的本轮不碰（等 hook flush 自己完成）。

已处理标识：state dir 的 `sweep-state.json` 按 uuid 记录 `{status,size,mtime,project,sid,ts}`，
终态（uploaded/on-hub/spool-completed/skipped-*/ignored）且文件未变的直接跳过，内容增长后
下一轮按新版本重传；`--ignore <uuid>...` 把人工确认不归档的 session 永久排除。典型触发场景：
Orca worker 被 release 秒杀（run 中途杀进程，agent_end/SessionEnd 都不触发，见
troubleshooting.md「Orca worker 会话零 capture」）。本机由 Orca automation `memory-hub-sweep`
每日 05:30 执行（ObsidianVault workspace，provider pi）。

**宽窗口深扫必须放后台跑**：Hub 探测是单线程串行 HTTP（逐个 `GET /v1/sessions/{id}`），60 天窗口约
314 个待探测对象跑满 10 分钟交互超时仍未完成；探测本身只读无副作用，中断可直接重跑（终态才写入
sweep-state.json）。

输出解读（回报/告警时按此判断，勿把 exit 1 当脚本崩溃）：
- 退出码：`return 1 if failed else 0`——**exit 1 仅表示 failed>0**，脚本本身正常跑完；SUMMARY 行才是结果本体。
- `probe HTTP <code> <sid> — 本轮跳过`：Hub 探测失败（HTTP -1 = 网络层连不上 Hub），**不计入 failed**，下轮自动重试；一批 probe 失败集中出现时说明当时 Hub 连通性异常。
- `failed <sid>` 行**不带错误文本**（upload_sessions.py 的 stderr 不外传）；要查真实原因需对该 sid 单独手跑 upload_sessions.py。
- failed/probe 跳过均非终态，不污染 sweep-state.json 终态标记，下轮 sweep 自动重试，无需人工清理 state。

## 幂等保证

对包装后的归档文档（`agent-session-archive/1`，服务端要求 session 文件必须是合法 JSON，
原始 jsonl 不行）计算 SHA-256；上传前比对远端 latest 版本，一致则 `skipped`；所有写操作带确定性
`Idempotency-Key`，中断可直接重跑。内容变化时自动 append 新版本。

**幂等只覆盖「同一归档文档重传」，不覆盖「不同 session 蒸出相同内容」**（2026-09-01 审计）：
`manual-upload-v2:*` source 曾占全量 memory 70.6%（3036/4302），是库内 exact 重复与审核队列
洪峰的最大来源。写前 exact 查重已上线（db0da36，同 tenant/user/group/正文 → 202 复用不再
重复入库，存量冗余用 `scripts/dedup_exact_memories.py` 回收），但审核队列也同时改为严格
串行（每 tick 强制等待）——大批量归档仍应分批限速、避开 hook 归档高峰，否则队列消化
明显变慢（设计行为，不是 worker 卡死）。

## project 归属与本机映射

本机 project 归属是**机器级映射（字典）**，写在 state dir 的 `project-aliases.local.json`（
`install_hooks.py install --project <id>` 写入 `{"aliases":{"*":"<id>"}}`，不进 git、不随 skill
模板扩散，其他机器/用户不受影响）。优先级：`--project`/`--project-id` 显式参数 > 本机 local 映射 >
共享模板（`assets/project-aliases.json` 部署）> cwd 派生兜底；映射里 `"*"` 是 catch-all（如
`{"*":"nas"}` = 本机全部归 `nas`，具体条目如 `{"memory-hub":"memory-hub"}` 优先于 `*`）。本机映射
一旦设置，capture/search/批量归档默认按它归 project，与其他机器的项目完全隔离。只有显式
`install --project <id>` 才会新建或修改 catch-all；普通 install 不询问、不根据主机名猜测，只保留
已有配置。**多 workspace 工作站不应设置 `"*"`，而应依赖 cwd 派生或具体目录映射**。**本机映射只能写系统目录
（state dir），绝不允许改 skill 模板 `assets/project-aliases.json` 来映射本机名**（那会污染共享模板、
影响其他用户）。

本机 local 映射（`project-aliases.local.json`）未设置时，不传 `--project-id` 会按**每个 session 的 cwd 文件夹名**逐个派生
project——全机批量归档会散落到 `admin`、`sununity`、`MainDev`、`ObsidianVault` 等十几个 project
（实测 3 个 pi session 落进 2 个 project）。检索按 project 隔离，散落后必须逐 project 切换才能搜全。
批量归档历史 session 可考虑 `--project-id agent-history`（hook 归档主库）集中存放，**但选定前必须先给
用户 review 归属方案，确认后才执行**。

归档命令定版与别名映射一览见 [projects.md](projects.md)「Project 别名定版」一节。

## 用法

```bash
SKILL_DIR="<本 SKILL.md 所在目录的绝对路径>"
# 指定 project，自动识别 claude/pi/codex，agent 按来源分类（claude-code/pi/codex）
python3 "$SKILL_DIR/scripts/upload_sessions.py" --project-id unity2018 <session文件或目录>...
# 干跑只看扫描结果，不碰服务器
python3 "$SKILL_DIR/scripts/upload_sessions.py" --project-id unity2018 --dry-run <目录>
```

- `--user-id` 默认取 hook 的 client-profile；`--source/--agent-id` 可强制来源与身份。
- 目录会递归扫描 `*.jsonl`；`--limit N` 可先小批量验证。
- 大量上传后 memory 经 outbox 异步投递 Graphiti，`indexed` 状态用 `GET /v1/memories/{id}` 跟踪（索引状态定义见 [api-notes](api-notes.md)）。
- 低价值过滤（启发式 + 可选 LLM）与归档摘要三段式 distilled 的规则与 hook 侧共用，见 [agent-integration.md](agent-integration.md)「会话标题与低价值过滤判定」。
- **补传前注意执行环境的 `MEMORY_HUB_TITLE_LLM`**（2026-09-01 实例）：从 Orca 拉起的 shell 会继承 `MEMORY_HUB_TITLE_LLM=1`，LLM 分类器对 Orca worker session（首条用户消息是派遣模板，300 字截断后只剩样板）会误判低价值——49 个真实工作 session 被拦。显式确认过的批量补传应带 `MEMORY_HUB_TITLE_LLM=0` 退到启发式（仍有全噪声会话兜底过滤）。分类结果按内容 SHA 缓存在 state dir `title-cache.jsonl`，误判后需先删其中 `meaningful=false` 条目再重跑，否则缓存命中不会重判。
