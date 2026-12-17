# 标准更新流程：同步与网页发布

用户说“同步”“更新”或“同步 & 重启 web 前后端”时，按本流程执行。消息提交和前端构建后，现有服务即可提供新内容；后端按第 3 节判断是否重启。整轮只需一次后台命令加一次阶段监视。各阶段的门槛和理由见 [本地媒体同步](local-media-sync.md) 和 [fast 同步操作](fast-sync-operations.md)；本文只规定顺序和验收点，避免重复检查。

```sh
ROOT=/Volumes/Data/wechat-sync
PY='/Users/sun/Library/Application Support/violoop/pc/runtime/python/venv/bin/python3'
SYNC="${SKILL:?请先指定 wechat-sync 技能的绝对目录}/scripts/image_v2_sync"
```

## 0. 前置检查（只读，1 分钟内）

- 用 `mount | grep -F ' on /Volumes/Data ('` 确认 Data 卷已挂载，`$ROOT/collector/work/` 已存在且位于该卷。缺失就停止，不创建目录或回退内盘。同步和服务日志都在此工作目录用 `mktemp` 创建。
- 用 `lsof -nP -iTCP:8876 -sTCP:LISTEN` 记下现有 `serve.py` 的 PID。
- 看最近一轮 `validation/sync-*/stages.jsonl` 的最后几行：
  - `stage: complete`：直接开始新一轮。
  - `stage: blocked`：先看 `error_type` 和 `reason`。`reason: FullRequired` 只表示某项检查失败，不能据此判断是保护规则拒绝还是人为中断。若上一阶段有 `rc`，对照同目录下 `<该阶段>.log` 的结尾；`rc=-2` 且日志以 `KeyboardInterrupt` 结束表示该子进程被中断。
  - `media_plan` 中断后，`validation/sync-<id>-media-*/` 可能留有候选文件和清单，但规划不提交正式媒体，下轮需重新规划。`media_publish` 中断后，若有未完成的 `media-saga.json`，下一轮的 `resume_media` 必须唯一匹配原计划才能续跑，否则停止。
  - `stop.request` 残留的处理见 local-media-sync“已遇到并修复的边界”一节。
  - preflight 刚过就 blocked、没有 `collector_started`，且最近重启过（`sysctl -n kern.boottime`）：多半是微信卷换了设备号，导致来源换代。按 [fast 同步操作](fast-sync-operations.md#重启后来源换代latest-source-generation-changed) 诊断，再执行 `regenerate.py`，之后重跑本流程。
- 不另外运行 `status`、全库 hash、副本演练或全媒体扫描。

## 1. 启动同步（一次后台命令）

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

- 先将 `GROUP_A`、`GROUP_B` 设为两个近期活跃、各约 1–2 千条消息的群 ID，可沿用上一轮 result 的 `checks`。用 `run_in_background` 运行，不要放在会被短超时打断的前台。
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

- `cd $ROOT/frontend && find src -newer dist/index.html -type f`：没有输出说明 dist 已是最新。用户要求“重启前端”时仍执行 `pnpm build`（vue-tsc 加 vite，约 1 秒）。
- 构建只写 `frontend/dist/`，不碰数据库，可以和采集并行。vite 会先清空 dist；旧 hash 的资源失效，已打开的页面刷新即可。
- `frontend_route.py` 每次请求都从磁盘读取 dist，构建后不重启也立即生效；重启是为了加载后端代码。

## 3. 后端按需重启与网页验收

`start.sh` 监听 `0.0.0.0:8876`，同一局域网的设备无需登录即可访问聊天记录。**每次启动或重启前都要说明风险并取得当次明确确认**，历史批准不沿用（见[操作教训与验收清单](operations-lessons.md)）。未确认时保持现有进程，用它验收；若服务未运行，单独报告网页未验收。

需要重启且已获确认时，等 `sync_all` 退出，确认没有 `sync_all` / `image_v2_sync` 进程在运行。主库使用 rollback journal，写连接 `timeout=0`，重启时的读流量可能让提交失败。核对监听 PID 确属 `$ROOT/backend/serve.py`，再向该进程发送 `TERM`，等端口释放后启动：

```sh
(
  cd "$ROOT" || exit 1
  log=$(mktemp "$ROOT/collector/work/serve-8876.XXXXXX") || exit 1
  nohup ./start.sh </dev/null > "$log" 2>&1 &
  printf 'pid=%s log=%s\n' "$!" "$log"
)
```

- 启动后核对日志出现 `Read-only full-export viewer on 0.0.0.0:8876; conversations=…`。
- 验收只用 `http://127.0.0.1:8876`：`/`、`/app/assets/<新 hash>.js|.css`、`/api/conversations?limit=1` 都返回 200。
- Host 校验规则：`server.py guard()` 要求 `Host` 等于这次连接实际到达的本机地址加端口（`getsockname()[0]:port`）。所以 `localhost:8876` 会 403；用 127.0.0.1 连接却带局域网 IP 作 Host 头也会 403。本机 IP 会变，给用户的地址和验收都用 `127.0.0.1:8876`，不用局域网 IP。
- 仅在重启后额外检查一次页面。将 `EVIDENCE` 设为本轮 `result.json` 的 `evidence` 相对路径，运行 `node "$SYNC/check_page.cjs" "$GROUP_A" "$ROOT/$EVIDENCE/check-page-post-restart.json"`，要求 `problems=[]` 且 `rendered` 等于 `api_messages`。

## 4. 汇报（只读本轮结果和阶段记录，不另行扫描）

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
