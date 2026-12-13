# 标准更新流程：同步 + 重启网页前后端

用户说“同步”“更新”或“同步 & 重启 web 前后端”时，按本流程执行。一轮约 22 分钟，整个过程只需一次后台命令加一次阶段监视。各阶段的门槛和理由见 [本地媒体同步](local-media-sync.md) 和 [fast 同步操作](fast-sync-operations.md)；本文只规定顺序和验收点，避免重复检查。

```sh
ROOT=/Volumes/Data/wechat-sync
PY='/Users/sun/Library/Application Support/violoop/pc/runtime/python/venv/bin/python3'
SYNC=<技能目录>/scripts/image_v2_sync
```

## 0. 前置检查（只读，1 分钟内）

- `mount | grep /Volumes/Data` 有输出；`lsof -nP -iTCP:8876 -sTCP:LISTEN` 记下现有 `serve.py` 的 pid。
- 看最近一轮 `validation/sync-*/stages.jsonl` 的最后几行：
  - `stage: complete`：直接开始新一轮。
  - `stage: blocked`：其中的 `reason` 不说明原因。`sync_all` 的每个 `require` 失败都抛 `FullRequired('reconcile_required: …')`，消息超过 160 字符时 `safe_error` 只保留类名，所以 `reason: FullRequired` 只表示“某项检查失败”。要看 blocked 前最后一个阶段的 `rc`，以及同目录下 `<该阶段>.log` 的结尾：`rc=-2` 且日志结尾是 `KeyboardInterrupt`，说明是手动中断，不是被保护规则拒绝，直接开新一轮即可。被中断的 media publish 会由下一轮的 `resume_media` 按同一 plan 自动续跑；被中断的 media plan 没有写任何东西。
  - `stop.request` 残留的处理见 local-media-sync“已遇到并修复的边界”一节。
- 不另外运行 `status`、全库 hash、副本演练或全媒体扫描。

## 1. 启动同步（一次后台命令）

```sh
cd "$SYNC" && "$PY" -B sync_all.py --media-scope pending \
  --check <群A> --check <群B> > /tmp/wechat-sync-run.log 2>&1; echo "EXIT=$?" >> /tmp/wechat-sync-run.log
```

- 用 `run_in_background` 运行，不要放在会被短超时打断的前台。`--check` 选 2 个近期活跃、各约 1–2 千条消息的群；上一轮 result 的 `checks` 里的会话可以直接沿用。
- 监视方法：对本轮 `validation/sync-<id>/stages.jsonl` 执行 `tail -F` 并 `grep --line-buffered -v '"stage":"poll"'`，只看阶段变化。macOS 的 `cut` 没有 `--line-buffered`，不要放进管道。
- 退出码 0、stdout 最后一行是 `stage: complete` 的 result JSON，才算完成。

各阶段耗时参考（2026-12-13 实测，一轮 438 个事件）：

| 阶段 | 耗时 | 说明 |
|---|---|---|
| preflight → collector_started | 约 3 s | |
| 采集（latest，2 次新轮询） | 约 3.5 min | `collector_stopped` 要求 `caught_up=true` 且 `errors=0` |
| publish + idempotence | 约 3 s | 第二次发布 `events=0` 才证明幂等 |
| **media_plan（pending）** | **约 18 min** | 主要耗时：要逐项复核所有待处理媒体（约 8.5 万项）。不要中断，中断后本轮停在 blocked，只能重跑 |
| media_publish + verify | 约 15 s | |
| 两个会话的 data/page 检查 | 约 20 s | 依赖 8876 服务在线 |

检查报 problems 时，发布和媒体都已提交；修好后用 `--no-collect` 重跑即可，不要重新采集。

## 2. 前端构建（可在采集阶段并行）

- `cd $ROOT/frontend && find src -newer dist/index.html -type f`：没有输出说明 dist 已是最新。用户要求“重启前端”时仍执行 `pnpm build`（vue-tsc 加 vite，约 1 秒）。
- 构建只写 `frontend/dist/`，不碰数据库，可以和采集并行。vite 会先清空 dist；旧 hash 的资源失效，已打开的页面刷新即可。
- `frontend_route.py` 每次请求都从磁盘读取 dist，构建后不重启也立即生效；重启是为了加载后端代码。

## 3. 重启后端（必须等 sync_all 退出）

- 采集、发布和媒体 publish 期间不要重启。主库是 rollback journal 模式，写连接 timeout=0，重启时的读流量可能让 commit 失败。用户已长期授权重启，不用每次询问，但要在汇报中说明。
- 步骤：确认没有 `sync_all` / `image_v2_sync` 进程在运行 → `kill <旧pid>` → 等端口释放 → `cd $ROOT && nohup ./start.sh > /tmp/wechat-serve-8876.log 2>&1 &`。日志出现 `Read-only full-export viewer on 0.0.0.0:8876; conversations=…` 即启动成功。
- 验收只用 `http://127.0.0.1:8876`：`/`、`/app/assets/<新 hash>.js|.css`、`/api/conversations?limit=1` 都返回 200。
- Host 校验规则：`server.py guard()` 要求 `Host` 等于这次连接实际到达的本机地址加端口（`getsockname()[0]:port`）。所以 `localhost:8876` 会 403；用 127.0.0.1 连接却带局域网 IP 作 Host 头也会 403。本机 IP 会变，给用户的地址和验收都用 `127.0.0.1:8876`，不用局域网 IP。
- 重启后运行一次 `node "$SYNC/check_page.cjs" <群A> $ROOT/validation/sync-<id>/check-page-post-restart.json`（约 10 秒），要求 `problems=[]` 且 rendered 等于 api_messages，证明新进程和新 dist 能正常渲染。

## 4. 汇报（按 result JSON 填写，不另行统计）

1. 采集：`collection_mode`、`polls`、`caught_up`、`collector_stopped`、`from_high → to_high`。
2. 消息：`counts.add/preserve/revise`、`before → after`（消息数、会话数、群数）、`no_op_verified`。
3. 媒体：`items` 和 `adds_by_proof` 按类型归并（图片大图、缩略图、视频及转码、语音）；`skipped` 中的 `reconcile_required`、`no_proven_variant` 计数；`outbox` 中 `waiting_authorization` 的数量。
4. 检查：每个会话的 `data_ok/page_ok`、消息数、`without_usable_media`。
5. 前后端：构建结果、新旧 pid、重启后 HTTP 与页面检查结果，以及访问地址 `http://127.0.0.1:8876/`。
6. 上一轮如有 blocked，说明按第 0 步查到的真实原因。
