# 标准更新流程：同步与网页发布

先按[调用参数](../SKILL.md#调用参数)确定范围。无参数或 `sync-web` 执行全流程；`sync-only` 跳过第 2 节和第 3 节的启停操作；`web-only` 跳过第 1 节，不运行 `sync_all.py`（即使加 `--no-collect` 也会发布数据）。同步门槛见[本地媒体同步](local-media-sync.md)和 [fast 同步操作](fast-sync-operations.md)。

```sh
ROOT=/Volumes/Data/wechat-sync
PY='/Users/sun/Library/Application Support/violoop/pc/runtime/python/venv/bin/python3'
SYNC="${SKILL:?请先指定 wechat-sync 技能的绝对目录}/scripts/image_v2_sync"
```

## 0. 前置检查（只读，1 分钟内）

- 用 `mount | grep -F ' on /Volumes/Data ('` 确认 Data 卷已挂载，`$ROOT/collector/work/` 已存在且位于该卷。缺失就停止，不创建目录或回退内盘。同步和服务日志都在此工作目录用 `mktemp` 创建。
- 用 `lsof -nP -iTCP:8876 -sTCP:LISTEN` 记下监听 PID，用 `ps -p <PID> -o command=` 核实是 `$ROOT/backend/serve.py`。端口被其他进程占用时停止，不发信号或请求。
- `web-only` 确认无同步或媒体发布在运行后直接到第 2 节。其余模式看最近一轮 `validation/sync-*/stages.jsonl` 的最后几行：
  - `stage: complete`：直接开始新一轮。
  - `stage: blocked`：先看 `error_type` 和 `reason`。`reason: FullRequired` 只表示某项检查失败，不能据此判断是保护规则拒绝还是人为中断。若上一阶段有 `rc`，对照同目录下 `<该阶段>.log` 的结尾；`rc=-2` 且日志以 `KeyboardInterrupt` 结束表示该子进程被中断。
  - `media_plan` 中断后，`validation/sync-<id>-media-*/` 可能留有候选文件和清单，但规划不提交正式媒体，下轮需重新规划。`media_publish` 中断后，若有未完成的 `media-saga.json`，下一轮的 `resume_media` 必须唯一匹配原计划才能续跑，否则停止。
  - `stop.request` 残留的处理见 local-media-sync“已遇到并修复的边界”一节。
  - preflight 刚过就 blocked、没有 `collector_started`，且最近重启过（`sysctl -n kern.boottime`）：多半是微信卷换了设备号，导致来源换代。按 [fast 同步操作](fast-sync-operations.md#重启后来源换代latest-source-generation-changed) 诊断，再执行 `regenerate.py`，之后重跑本流程。
- 不另外运行 `status`、全库 hash、副本演练或全媒体扫描。

## 1. 启动同步（一次后台命令）

以下命令适用于 8876 已在线。若未监听，去掉两组 `--check`，先完成数据同步。`sync-web` 经确认启动后按第 3 节补验；`sync-only` 不启动或等待服务，报告网页未验收。空的 `checks` 不代表验收通过。

```sh
(
  cd "$SYNC" || exit 1
  log=$(mktemp "$ROOT/collector/work/sync-run.XXXXXX") || exit 1
  printf 'log=%s\n' "$log"
  rc=0
  "$PY" -B sync_all.py --media-scope pending \
    --check "${GROUP_A:?需指定群 A}" --check "${GROUP_B:?需指定群 B}" > "$log" 2>&1 || rc=$?
  printf 'EXIT=%s\n' "$rc" >> "$log"
  exit "$rc"
)
```

- 将 `GROUP_A`、`GROUP_B` 设为两个已获准检查、近期活跃、各约 1–2 千条消息的群 ID，可沿用上一轮 result 的 `checks`。用 `run_in_background` 运行，不要放在会被短超时打断的前台。
- 监视方法：对本轮 `validation/sync-<id>/stages.jsonl` 执行 `tail -F` 并 `grep --line-buffered -v '"stage":"poll"'`，只看阶段变化。macOS 的 `cut` 没有 `--line-buffered`，不要放进管道。
- **媒体规划没有逐项进度日志。** `sync_all.py` 等 `image_v2_sync.py plan` 子进程返回后，才把 `media_plan` 结果写入 `stages.jsonl`。规划期间，最后一条记录可能一直是 `idempotence`，`media_plan.log` 也可能为空。此时可核对本轮规划子进程是否仍在运行，不要仅凭日志静默中断或重复启动同步。
- 同步进程退出码为 0（日志末尾 `EXIT=0`），且此前最后一条 JSON 为 `stage: complete`，才算完成。仅有 `result.json` 不代表会话检查通过。

`media_plan` 子进程的超时是 7,200 秒（2 小时），不是整轮同步的时限。若等待规划子进程超时，`sync_all.py` 会直接记录 `blocked`（`error_type: TimeoutExpired`），没有 `media_plan` 返回码。下表是单轮耗时样本（2026-12-13，438 个事件），不作为超时判据：

| 阶段 | 耗时 | 说明 |
|---|---|---|
| preflight → collector_started | 约 3 s | |
| 采集（latest，2 次新轮询） | 约 3.5 min | `collector_stopped` 要求 `caught_up=true` 且 `errors=0` |
| publish + idempotence | 约 3 s | 第二次发布 `events=0` 才证明幂等 |
| **media_plan（pending）** | **约 18 min** | 逐项复核所有待处理媒体（该轮约 8.5 万项），耗时不只取决于本轮新增消息数。规划中断后需重新规划 |
| media_publish + verify | 约 15 s | |
| 两个会话的 data/page 检查 | 约 20 s | 依赖 8876 服务在线 |

检查报 problems 时，发布和媒体都已提交；修好后用 `--no-collect` 重跑即可，不要重新采集。

## 2. 前端构建（可在采集阶段并行）

- `sync-web` 和 `web-only` 均执行 `(cd "$ROOT/frontend" && pnpm build)`，发布当前源码的构建产物。构建失败不重启后端；如同步仍在运行，等它结束，分别报告结果。
- 构建只写 `frontend/dist/`，不碰数据库，可以和采集并行。vite 会先清空 dist；旧 hash 的资源失效，已打开的页面刷新即可。
- `frontend_route.py` 每次请求都从磁盘读取 dist，构建后不重启也立即生效；重启是为了加载后端代码。

## 3. 后端发布与网页验收

### 启停服务（仅 `sync-web` 和 `web-only`）

`start.sh` 监听 `0.0.0.0:8876`，同一局域网的设备无需登录即可访问聊天记录。**每次启动或重启前都要说明风险并取得当次明确确认**，历史批准不沿用（见[操作教训与验收清单](operations-lessons.md)）。未确认时保持现有进程，用它验收，注明后端未重新发布；若服务未运行，单独报告网页未验收。

`sync-web` 等同步成功退出且构建成功，`web-only` 等构建成功。已获确认后，再核实没有 `sync_all` / `image_v2_sync` 进程在运行。主库使用 rollback journal，写连接 `timeout=0`，重启时的读流量可能让提交失败。重新核对监听 PID 确属 `$ROOT/backend/serve.py`，只向该进程发送 `TERM`，等端口释放。无监听时直接启动，加载正式目录的后端代码：

```sh
(
  cd "$ROOT" || exit 1
  log=$(mktemp "$ROOT/collector/work/serve-8876.XXXXXX") || exit 1
  nohup ./start.sh </dev/null > "$log" 2>&1 &
  printf 'pid=%s log=%s\n' "$!" "$log"
)
```

- 启动后核对日志出现 `Read-only full-export viewer on 0.0.0.0:8876; conversations=…`。

### 只读验收（所有模式，仅服务在线时）

- 只用 `http://127.0.0.1:8876`：`/`、首页实际引用的 `/app/assets/` 下的 JS 和 CSS、`/api/conversations?limit=1` 都须返回 200。本轮构建过前端时，还要核对资源名与新 `dist/index.html` 一致。
- Host 校验规则：`server.py guard()` 要求 `Host` 等于这次连接实际到达的本机地址加端口（`getsockname()[0]:port`）。所以 `localhost:8876` 会 403；用 127.0.0.1 连接却带局域网 IP 作 Host 头也会 403。本机 IP 会变，给用户的地址和验收都用 `127.0.0.1:8876`，不用局域网 IP。
- `sync-only` 使用第 1 节的会话检查结果，不重复跑。所有模式均要求检查退出码为 0、`problems=[]`，页面还须 `rendered` 等于 `api_messages`。没有获准会话或服务离线时如实报告未验收的部分。
- `sync-web` 将 `EVIDENCE` 设为本轮 `result.json` 的 `evidence` 相对路径。若第 1 节已验收，重启后再运行一次 `node "$SYNC/check_page.cjs" "$GROUP_A" "$ROOT/$EVIDENCE/check-page-post-restart.json"`。
- 若第 1 节因离线跳过检查，启动后对两个群分别补验，不重跑同步。依次将 `GROUP` 设为对应群 ID、`TAG` 设为 `A` 或 `B`，运行 `"$PY" -B "$SYNC/check_conversation.py" "$GROUP" --out "$ROOT/$EVIDENCE/check-data-$TAG.json"` 和 `node "$SYNC/check_page.cjs" "$GROUP" "$ROOT/$EVIDENCE/check-page-$TAG.json"`。补验不改写 `result.json`。
- `web-only` 将 `GROUP_A` 设为一个已获准检查的会话 ID，运行 `node "$SYNC/check_page.cjs" "$GROUP_A"`，不借用旧同步结果。

## 4. 汇报（只读本轮结果和阶段记录，不另行扫描）

只汇报所选范围：`web-only` 只报第 5 项；`sync-only` 的第 5 项只说明现有服务和验收状态。补验结果单列。

1. 采集：`collection_mode`、`polls`、`caught_up`、`collector_stopped`、`from_high → to_high`。
2. 消息：`counts.add/preserve/revise`、`before → after`（消息数、会话数、群数）、`no_op_verified`。
3. 媒体：按下表区分任务、变体和文件。另列 `media.skipped` 中含 `reconcile_required` 的各项及 `no_proven_variant`。**每次主动提醒缺件**：先报 `media_watch` 的新增缺口、核验补回、最近七天未关联与仅缩略图等风险，再报未解决总数及其中不能按常规重试的数量。缺件不是丢失证明；有缺口、跳过、未完成或没有本轮报告时，不建议删除源头。见[缺件台账](local-media-sync.md#缺件台账与清理前提醒)。
4. 检查：逐会话报告 `checks` 中的 `data_ok`、`page_ok`，对照 `check-page-*.json` 的 `api_messages` 与 `rendered`。另列 `check-data-*.json` 的 `media.without_usable_media`，按类型报告缺口。`problems=[]` 表示所检查的内容一致，不代表所有媒体都已恢复，也不能从抽查会话推断全库。
5. 前后端：构建结果、复用的 PID 或重启前后 PID、HTTP 与页面检查结果，以及访问地址 `http://127.0.0.1:8876/`。
6. 上一轮如有 blocked，说明按第 0 步查到的真实原因。

| 来源 | 统计口径 |
|---|---|
| `result.json` → `media.items` | 有新增变体的消息级计划项数。实际提交项数看 `stages.jsonl` 中 `stage=media_verify` 行的 `committed`。 |
| `result.json` → `media.adds_by_proof` | 按证明类型统计新增变体，可归并为大图、缩略图、视频原件与转码、语音、附件。一条消息可同时新增多个变体。 |
| `stage=media_publish` → `files_placed` | 本次实际新写入的文件数。相同 SHA 的文件可复用，不重复落盘。 |
| `stage=media_verify` → `files_verified` | 按已提交项逐个变体回读并核验 SHA 的次数。同一文件被多条消息引用时可计多次。 |
| `result.json` → `outbox` | 仅统计本轮消息发布涉及的任务，取值在媒体处理**之前**。`waiting_authorization` 是当时的待办数，不是处理后余量。`pending` 还会处理往期待办，不能用两者相减推算余量。 |
