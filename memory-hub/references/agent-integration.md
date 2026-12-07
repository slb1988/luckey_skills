# Agent 自动记忆集成（Hooks）

Claude Code / Codex / Pi / Antigravity 四端共用独立应用 `scripts/memory_hook.py`。它不 import、调用或依赖
Memory Hub 项目及其 venv，只使用 Python 标准库访问远端 HTTP API。

> **本机（NAS）解释器路径**：这台机器没有 `/usr/bin/python3`，解释器在
> `/share/homes/slb1988/.local/bin/python3`（`which python3` 即此路径）。下文所有示例里的
> `/usr/bin/python3` 在本机都要写成 `python3`，否则 exit 127「No such file or directory」。
> hook 内部 spawn 路径由 install 注入、不受影响；只有手工在 shell 跑脚本
> （install / check / configure / search / status / flush）时才需要注意。

每次 capture 先生成确定性 gzip 快照并写入本机 SQLite spool，然后才访问服务器。服务器不可用时
job 永久保留为 `queued`；后续 Stop、SessionEnd、agent_end 或手工 flush 会自动补传。因此 hook
仍可 fail-open，不会阻止 Agent，也不会因短期网络故障丢失 session。

快照格式为 `agent-session/3`，保存最近 10 条 user/assistant 消息，并通过 `full_session` 指针关联
`agent-session-full/1` 全量事件资产。窗口快照不含工具事件和无法解析事件；Markdown 标题、列表、
链接、解释正文和 fenced code 原样保留（早期快照曾剥离 fenced code 并以
`window.fenced_code_removed=true` 标记，新快照恒为 false，前端按旗标兼容「已去除代码块」提示）。
sanitize 的唯一体积保护是逐条截断（hook 32KB / upload_sessions 4000 字符）。
**sanitize 逻辑有三处副本，改策略必须三处同步**：上游 `src/memory_hub/agent_integration.py`
（memory-hub 服务仓）、本 skill vendored `scripts/memory_hook.py`（三端 hook 实际运行副本）、
`scripts/upload_sessions.py`（批量归档）。Spool 每个 job 固化 `user_id`，所以稍后 flush 时不会
因进程环境变化而补传到错误用户。

## 首轮自动召回（recall / bootstrap）

**四端都有首轮自动召回**（2026-08-29 起，Antigravity 原生支持 2026-12 起）：Pi 走扩展 `before_agent_start`；Claude/Codex 走
`UserPromptSubmit` hook → `memory_hook.py recall --source <agent>`；Antigravity 走 `PreInvocation` hook →
`memory_hook.py recall --source antigravity`（输出 `injectSteps` `systemMessage`，无结果/重复时输出 `{}`）。同一语义：首个有效用户任务 +
project hint 做一次 focused recall（limit=6、默认最多 4000 字符、120 秒故障上限）。纯寒暄/单独测试词
在客户端本地跳过，不请求 Hub，也不消耗该 session 的召回机会；之后首个有效任务仍会召回。有效任务
无论长短都保留原意，不再按字符数改写成通用项目背景。完成请求后每个 session 只查一次——recall 用
`recall-markers/` 落盘标记（含失败/空结果），Pi 用 `pi-bootstrap-done/` 持久标记（进程内集合仅作
同进程快路径）；超时/空结果/服务故障都不在后续 prompt 重试。结果经 stdout 注入上下文；`MEMORY_HOOK_RECALL=0` 关闭
Claude/Codex 侧，Pi 侧用 `MEMORY_HOOK_PI_BOOTSTRAP_RECALL=0`。后续深挖用 `memory_search`（Pi）/
`memory_hook.py search` CLI（Claude/Codex）；首次预算可用 `MEMORY_HOOK_PI_BOOTSTRAP_LIMIT` 与
`MEMORY_HOOK_PI_BOOTSTRAP_MAX_CHARS` 调整（Pi），避免每个 session 固定注入大段历史。
Pi 的 persona card 自动注入是独立能力：只有 `MEMORY_HOOK_PI_PERSONA_CARD=1` 才在首轮读取并把 Hub canonical Markdown 放在 recall 前，默认不请求、不注入；`memory_persona_card` 工具不受该开关影响，人工查看和修改人物卡在 Web 端完成。
行为契约写在 vault `AGENTS.md`「Memory Hub 按需检索」一节。

search 输出不包含用户身份与概要（2026-08-20 起，format_context 已移除）：多身份场景下静态
概要是先验知识、会影响模型判断；user_id 仅用于服务端检索 scoping，不作为文本输出。检索无结果时不输出任何内容。
该约束同时适用于 Pi 首轮 `project_bootstrap` 与按需 search 的输出。

## 首次用户身份配置

Hook 客户端没有内置固定用户，也不得用 `agent_id` 代替用户身份。身份在 install 时通过
`--user-id` 持久化（推荐），或用 `configure` 写本机 profile。配置前必须先向用户确认以下
三项信息，不得自行猜测：

- 长期稳定的内部 `user_id`（仅字母、数字、`.`、`_`、`:`、`-`，最长 128 字符）；
- 显示名称；
- 简短概要，例如身份、偏好或长期目标，不得包含密码、API Key 等秘密。

若环境变量未指定用户，客户端会从 hook 工作目录向上查找最近的 `.team/settings.local.json`，读取字符串
字段 `currentMember` 作为候选 `user_id`，优先于本机 profile。文件缺失、JSON 无效或 `currentMember`
不是合法字符串时，安全回退到本机 profile 或未配置状态。

确认后执行：

```bash
/usr/bin/python3 "$SKILL_DIR/scripts/memory_hook.py" configure \
  --user-id 'internal-user-id' \
  --display-name 'Display Name' \
  --summary '身份、偏好或长期目标的简短概要'
```

> 更推荐的做法是直接运行 `install_hooks.py install --user-id ...`：
> 它会把 user-id 持久化到用户级环境变量（见「install 关键字」一节），全局所有进程统一从环境变量取值；
> `configure` 写入的本机 `client-profile.json` 仅作为环境变量缺失时的 fallback。

配置以 `0600` 权限保存到
`${MEMORY_HOOK_STATE_DIR:-~/.local/state/memory-hub-hook}/client-profile.json`。配置完成前，capture
仍会把最近会话安全暂存到本机，但这些 job 使用隔离占位身份，不会进入上传队列；配置成功后会归属到
确认的用户并尝试补传。search 在配置完成前不会调用 Hub（打印配置提醒并退出码 2）。

## install 关键字

用户在 Memory Hub 语境输入 `install` 或要求安装 hooks 时，直接执行：

```bash
SKILL_DIR="<本 SKILL.md 所在目录的绝对路径>"
/usr/bin/python3 "$SKILL_DIR/scripts/install_hooks.py" install --agents auto \
  --user-id 'internal-user-id' \
  --project 'nas'   # 可选：本机级 project，见下
```

必须将占位符替换为加载本 Skill 时获得的实际目录，不得相对当前工作目录猜测。`auto` 配置本机检测到的
Claude Code、Codex、Pi、Antigravity；用户明确要求全部安装时改用 `--agents all`。需要为跨机器同步或工作区 `.agent/hooks.json`
生成相对于 `hooks.json` 所在目录的相对脚本路径时，可额外传 `--relative`（及可选 `--antigravity-hooks-path`）。不得手工拼装 Hook JSON。
install 同时会把 `MEMORY_HUB_API_KEY` 与解析后的 `MEMORY_HUB_URL` 一并持久化（保留已有值），所以生产环境应先 export key 再跑 install；要切换已有入口，先显式 export 新 URL。重装不会从身份标记块中抹掉 URL。

> 全新机器无法自助生成 token：dashboard 的 `POST /api/v1/auth/tokens` 本身也要求
> `DASHBOARD_API_KEY`，首次接入必须有人在面板 UI 手工生成 agent token（mhu_...）。

### Windows pty 下 install 的历史交互坑（2026-08 实测，project prompt 已移除）

旧版 install 有两处交互输入：

1. 未给 `--project` 且本机无映射时，曾用 `sys.stdin.readline()` 询问本机 project；agent 的伪终端可能
   把空输入当成确认，按主机名建议值静默写入 `{"*": "<建议值>"}`。该分支现已删除：**只有显式
   `--project` 才能新建或修改 catch-all**；普通 install 只报告并保留已有映射，无映射时只输出建议，
   不读 stdin、不落盘。
2. API key 既不在进程环境也不在持久化位置：`getpass.getpass()` 隐藏输入 token。

agent 的 pty shell（pi bash tool 等）里仍需注意 API key prompt：Windows 的 getpass 实现是
`win_getpass`（msvcrt 直读控制台），**完全无视 stdin 重定向**，没人敲键盘就会一直阻塞
（install 自身无超时）。

非交互正确姿势：

- 首选：预先把 `MEMORY_HUB_API_KEY` 持久化（或写进进程环境）；仅在确定整台机器只服务一个
  project 时才显式加 `--project <id>`；
- 备选：monkeypatch 包住 main——
  ```bash
  python -c "import getpass,sys; getpass.getpass=lambda prompt='':''; \
    sys.argv=['install_hooks.py','install','--agents','auto','--user-id','<id>']; \
    sys.path.insert(0, r'<SKILL_DIR>\scripts'); import install_hooks; raise SystemExit(install_hooks.main())"
  ```
- 已卡住时定位：`python -X faulthandler` 并在调 main 前
  `faulthandler.dump_traceback_later(25, exit=True)`，栈直接指到阻塞行。

误落盘的本机映射在 state dir `project-aliases.local.json`，删文件即恢复 cwd 派生归属；它与用户身份
（`MEMORY_HUB_CLIENT_USER_ID` / `client-profile.json`）是两套独立配置，删映射不影响身份。

**只有单一 project 的专用机器才建议指定 `--project`**：它写入 state dir 的
`project-aliases.local.json`（机器级字典映射 `{"aliases":{"*":"<id>"}}`，不进 git、不随 skill
模板扩散），本机所有 capture/search/批量归档默认都落该 project。多 workspace 工作站不应设置
`"*"` catch-all；需要例外时使用具体条目（如 `{"memory-hub":"memory-hub"}`）。未提供 `--project`
时，install 不再交互询问或自动持久化主机名，只保留已有配置；没有本机映射时按 cwd 派生
（含 `assets/project-aliases.json` 部署的共享别名）。

**install 必须指定用户身份**：`--user-id` 必填（或已预设 `MEMORY_HUB_CLIENT_USER_ID`）。
安装器会把它**持久化到用户级环境变量**：
Windows 写入注册表 `HKCU\Environment` 并广播 `WM_SETTINGCHANGE`；POSIX 写入 `~/.profile`
标记块（macOS 同时写 `~/.zprofile`）。之后本机所有新启动的 agent / hook 进程都默认从环境变量取身份，
优先级高于 `.team/settings.local.json` 与 `client-profile.json`；已在运行的进程需重启才能看到。
环境身份只携带 user_id；display_name / summary 仅来自本机 `client-profile.json`（`configure` 写入）。

安装成功必须同时满足：

- Claude Code/Codex 各有且仅有 3 个 Memory Hub handlers：UserPromptSubmit（首轮自动召回，
  `recall` 子命令，2026-08-29 恢复：每 session 一次、fail-open、恒 exit 0）、Stop、SessionEnd。
- Stop 每轮直接执行 `capture`，不得带 `--flush-limit 0`；SessionEnd 再提交最终幂等快照。
- Codex 必须通过 app-server `hooks/list` 确认 3 个 handlers 均为 `trusted`，且没有 Memory Hub 相关 warning/error。
- Antigravity（`~/.gemini/config/hooks.json` 顶层 `"memory-hub"` 具名组）必须包含扁平 `PreInvocation`（`recall --source antigravity`）与 `Stop`（`capture --source antigravity`）两个 handlers，保留 `"orca-status"` 等非托管组，并自动清理遗留 `hooks/antigravity/adapter.py` handler。`capture --source antigravity` 自动将紧凑版 `transcript.jsonl` 升级为同目录完整未截断版 `transcript_full.jsonl`（`source.format="antigravity-jsonl"`，`object_name="antigravity/<conversationId>.jsonl"`），并在 `terminationReason=="USER_CANCELED"` 或子代理会话时跳过归档。
- Pi 全局扩展必须包含 `before_agent_start`、`agent_end`、`session_shutdown`；`before_agent_start` 在每个
  session 的首个有效任务按 cwd/project 阻塞执行一次精炼背景检索（默认 limit=6、最多 4000 字符、120 秒超时）；
  纯寒暄本地跳过且不消耗召回机会。无结果、报错或超时均 fail-open，且完成请求后本 session 不重试；`agent_end`
  走 AFK 防抖上传（默认空闲 5 分钟才归档，新 prompt 取消重计），`session_shutdown` 立即归档。
  Pi 保留 `memory_persona_card` 工具与默认关闭的 `MEMORY_HOOK_PI_PERSONA_CARD=1` opt-in 路径，不注册人物卡 slash 命令；card 客户端上限 2500 字符并独立 fail-open/trace。
- 安装器返回的各 agent `ok=true`。服务健康检查失败可保留 durable spool，但必须明确报告"已安装、尚未端到端验证"，不得宣称上传链路正常。

安装或升级后执行只读复检：

```bash
/usr/bin/python3 "$SKILL_DIR/scripts/install_hooks.py" check --agents auto
```

check 的复检项除 hook 安装副本外还包括：

- **auth（2026-08 起）**：探测服务端是否强制认证（匿名请求 `/v1/projects` 返 401 即为生产模式）。
  强制认证时校验 `MEMORY_HUB_API_KEY`：进程环境缺失会回退解析 `~/.profile`/`~/.zprofile`
  （Windows 读注册表）区分「完全没配」与「已持久化但本进程未加载」，探测身份也按同一回退链解析
  （避免占位用户被 scope 拦截误判 token 无效）；两者皆无 → check 失败并按平台给出持久化指引；
  已配置还会实测 token 是否被服务端接受（401 → 失败提醒重新生成）。服务端不可达时 auth 项降级为
  warning 不影响总结果。补配 key 后，认证失败期积压的 queued job 用 `memory_hook.py flush --limit 100`
  重放（重复跑到 queued=0）；job 入队时已固化 user/project，事后改本机映射不回写已入队 job。
- **Pi 扩展 EXTENSION_VERSION**：已安装副本的版本号与模板
（`assets/pi-memory-hub.ts`）不一致时报 `extension version X is outdated (managed Y); rerun install`，
重新执行 install 即可重新发布。修改模板后必须递增模板里的版本号，否则 check 无法感知升级。

## Pi 扩展机制与全链路留痕

Pi 扩展带 EXTENSION_VERSION（模板在 `assets/pi-memory-hub.ts`，改模板必须递增版本号）；check 报
`extension version X is outdated` 时重新 install 发布即可。**v5 起改为回合级持久化（enqueue/flush 拆分）**：
agent_end ① 原子写 write-ahead marker（`pi-pending-enqueues/<sessionId>.json`）→ ② **await**
`capture --no-flush --json`（enqueue 进本地 spool 即 durable，不依赖内存计时器）→ ③ 确认
durable 才删 marker → ④ 排程防抖 flush（`MEMORY_HOOK_PI_CAPTURE_DELAY_MS` 默认 5 分钟，
before_agent_start 取消，hub 版本只在 flush 时产生、无 churn）。session_shutdown 收敛在途
enqueue 后做最终 capture；session_start 有界 catch-up 补传遗留 marker（进程被杀的尾部）。
v4 是纯 AFK 防抖（agent_end 只排程计时器，到期才 capture）——防抖窗口内进程被杀即丢尾部
（v4→v5 的设计定版依据与丢失窗口分析见 [troubleshooting.md](troubleshooting.md)）。
行为有 Node e2e 值守（`scripts/tests/test_pi_extension_e2e.py`，需 node，无 node 机器跳过）。

### Pi 流程吸收卡索引与取卡（v42+）

首轮预热与 `memory_search` 在注入正文之后追加 `memory_hook.py search --json` 渲染好的 `experience_section`
（规则见 [api-notes.md](api-notes.md#session-执行经验卡流程吸收卡)，扩展不重复实现，只做 1500 字防御上限）；
正文为空但有卡时同样带标题交付。新增 `memory_experience` 工具（参数 `session_id`、可选 `ref`）调用
`memory_hook.py experience get … --json --via pi_tool`，返回带来源说明的 Markdown；没有卡返回「该会话没有流程吸收卡」，
其他失败抛工具错误。trace：`project_bootstrap` / `search` 多 `experience_section_chars`，取卡记 kind=`experience`。
e2e：`test_pi_extension_e2e.py::test_experience_index_injected_and_memory_experience_tool`。

### Pi 首轮召回的持久交付（v41+）

首轮已放行的 `context` 以 `before_agent_start` 返回的 `message` 交付，不再返回整段 `systemPrompt` 覆盖。Pi 将其写为 `custom_message`，`customType=memory-hub-recall-v1`，provider 收到 user-role 的历史背景消息。`display:false` 只隐藏 TUI，正文仍进入上下文并保留在原始 JSONL/导出中。来源、scope、hash、结果文件引用保存在 `details`，不发给模型；候选池、打分理由和完整审计文件不进入消息正文。

- 同分支后续请求、reload、resume 复用已存消息，不重检索、不重复追加。opt-in persona card 与已缓存的 project 目录摘要一并采用持久消息，不再留下另一条临时 system 覆盖路径。
- 原文被压缩出可见范围时，`session_compact` / 下次 `before_agent_start` 只补回同一份正文；原始 JSONL 会多一条交付记录，但有效上下文仅保留一份。显式 `context_edit` 删除或修改的原文不补回。
- 恢复只使用当前分支，cwd、用户与 Chat Hub 说话人绑定必须一致；请求级 `context` 过滤防止已存消息在身份或 workspace 变化后被继续带入。
- `pi-bootstrap-done` 只表示检索已尝试。新 marker 同时保存已批准交付的恢复副本，供“检索完成但 Pi 尚未落盘”的窗口恢复；原始 JSONL 里的持久消息优先，不能从 marker 恢复已被放弃的分支。Pi 仍按原生时机落盘，`recall_delivery outcome=prepared` 不等于磁盘确认。
- v40 及以前的旧会话恢复：只在本机 trace 与召回审计的 session、原 session 文件、cwd、project、用户、说话人及 completed 状态严格匹配时，提取最终 `context` 追加为消息；不改写旧 JSONL、不访问远端、不回放审计全文。不足以验证或已失败/取消的结果不回填。旧 persona/project 摘要不凭空重建。

验证命令：常规 `test_pi_extension_e2e.py` 覆盖原检索/取消/归档语义；设置 `PI_CODING_AGENT_PACKAGE_DIR` 为已安装 Pi 包目录后运行 `test_pi_recall_persistence_sdk.py`，使用真实 SDK、临时磁盘会话及假 hook/provider 验证持久化边界，不调用真实模型。

**v18 起首轮与手工 `memory_search` 都由 Hub 做同步 LLM 质量门禁**：客户端请求
`search-v2 quality_mode=llm`，服务端也是该默认值；Hub 先检索候选，再用一次批量 LLM 调用逐条判
0-3 分，只返回 2/3 分。审核不可用、超时或响应不完整时返回 503，客户端不得回退 v1 绕过。
Pi 的 `before_agent_start` 会等待该在线请求，但不再弹出玩家逐条评分 UI；只把服务端放行结果交付给
主模型（Pi v41+ 使用上节的持久 custom message）。被拒候选、理由、证据、冲突和错误只写服务端 `retrieval_judgments`，不会污染玩家或
agent 上下文。单次候选上限 10，首轮仍取 6 条/最多 4000 字符，客户端等待预算 120 秒，服务端
审核调用预算 110 秒。

**v29 检索诊断**：手工 `memory_search` 的 empty 明确表示成功零结果（含候选/保留数）；
error/timeout 抛真正的 Pi 工具错误，取消保持独立。CLI `search --json` 失败同时输出非零退出码
与安全结构化 error（code/http_status/retryable/request_id/retrieval_id）；这些字段进入 hook/Pi trace，
不回显原始响应体/HTML/凭据。

**v40 同 session 去重 + 平台标注**：`memory_hook.py search/recall` 把实际渲染进 context 的来源
memory_id 记到 `<state_dir>/recall-injected/<source>-<session>.json`（≤64 条，14 天 GC），同一
`--session-id` 的后续 search 以 `exclude_memory_ids` 发给 search-v2，服务端先剔除这些候选再判分。
起因（2026-10-24 rea 安装）：预热刚注入一条记忆，agent 抄注入内容的关键词再搜，14s 后拿回同一条。
请求还带 `client_platform`，服务端给只含另一桌面平台（macOS/Windows）路径/命令特征的线索追加
「记录来自 X 环境，当前为 Y」。两字段对旧 Hub 是未知字段（400），客户端去掉后重试一次；
审计 `context_stats.excluded_memory_ids` 是本次排除数。

**v37 定时任务跳过召回**：首轮 prompt 任意位置含 `memory-hub:no-recall`（约定写成首行
`<!-- memory-hub:no-recall -->`）时 Pi 跳过首轮预热（recall 与 persona），trace outcome=
`skipped_no_recall_marker` 并写完成 marker；session 照常归档。已标记：Orca automations「RagFlow 全量同步」
「memory-hub-sweep」「PL Daily Report」「daily-report 工作日报」，以及 Windows 计划任务
`\DailyReport-ObsidianVault` 读取的 `daily-report/scripts/scheduled_prompt.txt`。新增定时任务照此加标记。
服务端（memory-hub `c180461` 起）同样识别：search-v2 任务文本含该标记直接返回空、不检索不调 LLM
（`suppression_reason=no_recall_marker`），因此 Claude/Codex hook、旧版扩展带标记也生效；Pi v37 只是省掉一次请求。

**v38 起首轮召回与 skill-gateway 等其他扩展并行**：pi 的 `before_agent_start` 按扩展注册顺序
**串行 await**（项目扩展先于全局扩展，`dist/core/extensions/runner.js` emitBeforeAgentStart），
skill-gateway 的服务器 SKILL 选择（通常 3-10s）会排在 recall 前，首轮延迟曾是两者之和。
v38 把召回判定抽成无副作用的 `planBootstrap`（input 预热与 before_agent_start 权威判定共用），
在 `input` 事件（skill/template 展开前、先于一切 before_agent_start handler）即 spawn 检索/人物卡
子进程；before_agent_start 按 rawPrompt+query 双匹配收养在途进程，prompt 被改写（/template 展开等）
则 abort 预热、按原串行路径重跑，语义不变。排障看 trace `recall_prewarm`：`started`（input 已 spawn）
→ `reused`（收养成功，`prewarm_ms` = 与其他扩展重叠的窗口）为正常；`prompt_mismatch`（改写后串行重跑）、
`decision_skip`/`session_start`/`session_shutdown`/`stale`（预热被丢弃的各原因）都会出现；低信号、
skip、已 bootstrap 的 prompt 不预热。session_start/session_shutdown 会终止无人收养的残留预热进程。

**v38 首轮召回与其他扩展并行（input 预热 spawn）**：pi 的 `input` 事件在 skill/template 展开**之前**触发、
且先于一切 `before_agent_start` handler；多个扩展的 `before_agent_start` 按注册顺序**串行 await**
（skill-gateway 的 SKILL.md 匹配/服务器选择可占数秒），在 `before_agent_start` 里才启动的 recall 被迫排在
其后。v38 把召回判定抽成纯函数 `planBootstrap`（input 预热与 before_agent_start 权威判定共用，保证两轮一致），
在 `input` 时即 spawn recall/persona 子进程，与前述串行窗口在 wall-clock 上重叠；`before_agent_start` 按
**rawPrompt+query 双匹配**收养在途进程，prompt 在 input 后被改写（模板展开等）则 abort（SIGTERM）丢弃、
按原串行路径重跑，语义不变。预热是纯优化：任何异常、早退（skip/低信号/仅 persona）或 session 切换都丢弃
残留预热并由串行路径兜底。升级需递增版本并 `install --agents pi`，新进程或 `/reload` 才加载。

**v30 首问与计数语义**：Pi、Claude、Codex 在客户端识别纯寒暄/单独测试词并静默跳过，不写完成 marker；
同 session 后续首个有效任务仍会召回。有效短任务直接进入 query，不再退回「项目概况/架构/决策」宽泛
查询。`search --json` 增加 `context_stats`（返回条数、实际注入条数、字符数与预算）；Pi TUI、trace 和
本地结果文件据此区分「候选 / LLM 放行 / 实际注入」。旧扩展必须重跑 `install --agents pi` 部署模板；
已有 Pi 会话需 `/reload` 或新进程，chat-hub 长驻 RPC 同样需要在空闲时重载/重启才使用新实现。

**v33 输入预算与持续反馈**：输入 query 与输出 context 各自最多 4000 字符，`--max-chars` /
`MEMORY_HOOK_PI_BOOTSTRAP_MAX_CHARS` 只控制输出，不再把输入切成 1200 字前缀。Pi 与共享 Python
recall 保留首行任务、标识、关键失败/traceback 完整行；超长日志显式标记省略，预算统计进入 trace。
Hub 也须升级 nav1（取消内部 1024 前缀），否则仅升级客户端仍会丢检索尾部。最终正文不强行填满，
不再按 240 字硬切单项；已证实事实与历史关联导航分栏，路径/ws 按既有 approved/distilled 权威层
引用证据，不能虚构当前存在性或根因；自动反馈记录仍单独要求 approved。`context_stats.clue_items` 为实际注入条数，unknown 单列；来源数只计算实际采用来源。

显式效果反馈可运行（参数使用本轮真实值，禁止填写凭据）：

```bash
python "$SKILL_DIR/scripts/memory_hook.py" recall-feedback \
  --project obsidianvault --retrieval-id <本轮ID> --query '<任务关键词>' \
  --actor agent --outcome unverified --note '<观察到的丢信号/核验情况，非根因推测>' \
  --expected-signal '<必须保留的错误/标识>' \
  --expected-navigation '<已见来源中的完整路径>'
```

记录 fsync 到 state dir `recall-feedback.jsonl`；新记录为 `recall-feedback/2`，绑定当前配置的 user_id，
未绑定用户的旧 v1 条目仍只作审计，不能自动归给下一位登录用户。`unverified` 是默认，不把未访问/未点击
当无用；`helpful/unhelpful` 只能显式报告，最新显式结果只影响同类任务的定位提示，不全局否定记忆。

**task-grounded-hints/2 消费通路（共享 Python；服务端需 nav1-task1）**：
- 发请求前，从当前用户/同 project 的相似任务反馈选择最多两条、合计最多 400 字符的完整路径/ws。
  提示放在独立 `retrieval_hints`，不再追加 query；任务与提示总输入≤4000，无余量就跳过提示，不缩短任务。
  来源 project 必须在 current + 显式 referenced 内；不扩 scope/改 aliases。服务端限定补查最多 2 个候选，
  仍经权威内容/ACL/A/B 门；提示不得用于证明相关性、改 intent/槽位或 query_hash。
- 实际渲染的 approved 证据若获 A/B `task_relevance.kind=task_detail`，两侧任务/证据引用都能核验，才
  自动保存 `origin=task_navigation_observed/outcome=unverified`。不要求共有字面词，不把方法标签一刀切排除；
  但通用排障原则不是具体任务知识，method_request 不自动学习。历史目录入口可以 related，不能升为脚本位置/根因。
  distilled 导航保留原召回契约，但不自动写反馈；去重、approved/provenance/实际呈现门不变。
- 旧 `approved_navigation_observed` 及缺少 A/B 任务关系的 agent 手工观察只留审计，query/expected_signals
  相似不能证明其导航相关；具体相关的新自动观察及用户显式导航反馈仍可在下一相似任务消费。
  人工 task-specific `unhelpful` 优先于 agent 重复观察；可用 `recall-feedback --actor human --outcome unhelpful
  --invalidates-feedback <ID>` 追加拥有者纠正（可重复参数），旧条目保留并显示 invalidated_by，不删除 ledger/个人方法。
  这不是全局文件黑名单；显式用户直接询问该方法仍可正常召回。
- 后置验收仍复核 query 信号与实际 context 导航，结果写 `context_stats.feedback_checks`；新增
  `feedback_hints`（实际采用ID/定位符/是否改变query）与 `feedback_capture`（自动记录ID/失败）供审计。
  本地扫描最多尾部1 MiB/8条匹配，持久化失败不阻断有效召回；状态文件不自动同步其他机器。

这是**检索提示复用，不是模型训练或事实学习**：反馈正文不直接进入最终 context、不绕过人工批准，未批准/
新发现的导航仍须正常归档审核；旧观察只能显式归属当前用户后作低信任查询提示。逐记忆人工评分仍复用
`feedback --rating` / Hub feedback/2，自动观察不产生负面评分。
`memory-hub/tests/fixtures/recall_prepare_package.json` + `test_recall_navigation.py` 固化本次回归信号与
导航来源；它是离线协议样本，不是线上排名/根因 baseline。真实首问可设置 `RECALL_SAMPLE_PROMPT` 指向
本地提取的 prompt 后运行客户端 `scripts/tests/test_recall_navigation.py`，同时验证 Pi/共享 Python。
安装模板升级到 v33 后新进程或 `/reload` 才加载；已尝试召回的旧 session 标记不清除、不自动重试。
Python hook 直接引用仓库文件，下一次子进程即使用新版；不要重启仍在工作的协调者。

**v32 跨 project + A/B 上下文契约**：客户端只扫描 query 的任务段（不扫描 `上下文:` 日志）提取
`ws:<id>` / `project:<id>`，应用已安装 project aliases、保持出现顺序、去重并排除当前 project，作为
`referenced_project_ids` 随同当前 project 一次请求发送（最多 8 个）；领先 `project:` 指令也改为追加范围，
不再替换当前 scope。请求固定 `include_audit=true`。客户端只接受服务端 Stage B 的最终
`injection_context`；`suppressed_*`、字段缺失、审计缺失、元数据污染或超预算都保持空上下文，禁止回退
`injection_results`/原记忆。手工 `memory_search(project=...)` 的 project 参数仍表示调用者明确选择主 scope，
query 中额外出现的 ws/project 引用继续追加。v32 修改安装副本，升级后须 install 并 reload/restart。

**v19 起 Pi TUI 对召回结果可感知**：首轮 bootstrap 和手工 `memory_search` 都改用结构化 JSON
响应。阻塞等待期间顶部 widget 显示“正在检索并审核”与累计耗时；完成后清理 widget，状态栏和
notification 显示 `候选 · LLM 放行 · 精炼线索 · 来源记忆 · 字符数 · project · 耗时`，预览取最终
`injection_context` 的前两条线索，不再展示低信息量记忆标题。空结果、超时和错误也会明确提示“本轮未注入”。
前端只看 Hub 聚合 `quality`、客户端 `context_stats` 与最终上下文，不展示 LLM 理由、冲突字段或被拒候选；
提示失败不影响 agent。新 session 会清理上一 session 的残留状态。Claude/Codex 暂无同等扩展 UI，
`UserPromptSubmit` 注入头部同样区分候选、放行、线索和来源数。

**v34 原始输入审计**：Pi `input` 事件在 skill/template 展开前捕获文本（interactive/rpc），仅经 stdin
`search --audit-prompt-stdin` 送本机 Python，绝不使用 systemPrompt、profile、skills 或工具 query 冒充原文。
首轮与同回合手工 search 都可留原 prompt；重载后没有输入事件的调用明确标为未记录，不从摘要复原。
Claude/Codex 使用 `UserPromptSubmit.prompt`，成功完成 recall 同样落本地回执。独立分节显示：最终注入正文、
原始用户 prompt、实际 query/独立提示；原 prompt 不受 4000 预算截断、不进入额外 context/trace/HTTP 请求或 spool。
原始文本与存储文本各记字符数/UTF-8 SHA-256、输入源/会话/时间；保留原换行/代码围栏，Markdown 动态围栏防串段。
若剥已知 Orca/skill 封套或脱敏配置 API key/凭据赋值，明确记 transformations，不声称逐字未变。回执不替代
密钥管理：秘密仍只放 `~/.env`。无输入的旧记录不全量改写；指定 Pi entry 可用 `scripts/restore_recall_prompt.py`
定点补回，须 session + 原 query/hash 完全核对，保留备份/来源哈希，绝不重跑检索替换旧结果。
模板需正规 `install --agents pi` 发布 v34；新进程或用户自行 `/reload` 才加载输入捕获，Python 改动则下一次
spawn 已热生效（未 install 不代表完全未生效），不要重启协调者。旧服务不支持独立 hints 会正常失败封闭，不能
兼容降级把提示混回任务；先部署 Hub task1 后才能使用新 hints。

**v20 起每次 Pi 成功完成的首轮/手工召回都会原子写一份本地 Markdown**，路径为
`${MEMORY_HOOK_STATE_DIR:-~/.local/state/memory-hub-hook}/recall-results/pi/<project>/`。文件首节以文本代码块
逐字展示客户端最终采用的完整记忆正文 `context`，保留真实换行，不用预览或 JSON 转义字符串代替；
空注入明确标注，不以服务端被拒正文填充。正文不含调用端固定提示外壳；Pi 自动预热另加历史背景标题与核验提示。
摘要、计数、客户端 JSON 记录及服务端审计排在正文之后。客户端须原样持久化 Hub 在审计模式
随同主响应返回的完整载荷与最终实际注入上下文，不得另调 LLM、重建阶段结果或把兼容字段当降级注入源；
详情文件单列 scope、Stage A/B 完整解析审计、Stage B 原始最终上下文、客户端 validation/suppression 状态，
并保留 Hub 完整响应与全部 facts/provenance。遗留 `injection_brief` / `injection_results` 只作兼容诊断，
绝不成为模型上下文。Pi notification
末尾显示绝对路径；状态栏保持短格式。**路径、审计元数据和思维过程不进入 systemPrompt，也不进入
`memory_search` tool content**，只有 TUI、本地详情文件与服务端审计可见。文件目前不自动清理。

**v21 起召回进行中不再同时写底部 status**，避免顶部 widget 与底部“记忆识别中”重复；完成后的
短状态和结果 notification 保持不变。

v12-v17 的玩家评分 UI、`pi-recall-scores.jsonl` 和 feedback 上报路径现为历史兼容代码，不再由 v18
首轮触发；旧环境变量 `MEMORY_HOOK_PI_BOOTSTRAP_SCORE` 也不再恢复该 UI。跨进程 session 去重和
后端门禁行为都有 Node e2e 值守。

**v13-v17 的评分 widget 已在 v18 停用**。首个用户问题仍会被提炼为检索 query，但问题与内部候选
不再通过 widget/select 暴露；需要复盘时按 retrieval_id 查询服务端 judgment 日志。

**v14 起 Orca worker 的首问会先提取最后一个 `=== TASK ===` 之后的真实任务**（v14-v32 曾再截 1200 字，v33 已修复）；
旧逻辑先截断整段 prompt，8KB 编排说明会把 TASK 完全挤掉，导致 query 与评分界面只显示 Orca
操作样板。review/trace 增加 `prompt_source=orca_task|user_prompt`，便于后续区分入口质量与排序质量。

**v23 起首轮检索 query 结构化**：首个非空行作为「任务:」意图，其余行保留换行作为「上下文:」。
此前整段压平成一行，粘贴的报错回显（报错信息里引用的源码/配置原文）会与任务句无缝拼接，
关键词密度压过真实意图，把检索与 server judge 一起带偏（2026-08-31 ObsidianVault skill YAML
报错案）。server judge v11 起按该结构先复述 intent 再逐条判分，并对「evidence 非候选原文引用」
和「自承不直接支撑 intent 却给高分」两类高分失真做确定性降级。

**v24 起预热进度 widget 不再重复显示 project 名**：首轮预热 query 在构造时**故意**以 projectHint
开头（服务端按 project 硬隔离，但 query 文本里带项目名能提升相关性）——这是检索语义，不是 bug，
不要从检索调用里删掉；v23 及之前展示层原样打出，widget 出现「project: X · query: X 任务: …」的
重复。v24 起 `startRecallIndicator` 只在展示前剥掉 query 开头的 `${project} ` 前缀；`memory_search`
的 query 通常不带该前缀，`startsWith` 判断对它是安全 no-op。纯展示层改动，检索行为不变。

**v25 起首轮预热与 `memory_search` 检索可手动中断**。before_agent_start 等待期间 pi 内建 Esc 不生效
（agent 尚未 streaming，内建 handler 只在 `isStreaming` 时 abort），扩展挂临时 `onTerminalInput` 监听：
**Esc 吞键并取消**（避免误触发空编辑器的 double-esc 树选择器）；**Ctrl+C 只取消检索、按键照常放行**
（保留 pi 的 clear/双击退出语义，连按两次仍会退出 pi）。取消即 SIGTERM 杀检索子进程、
`outcome=cancelled` 立即放行 agent 启动，且写入 bootstrap-done 标记（本会话不再重试）。
`memory_search` 工具改接 pi 的 abort signal：agent 回合内按 Esc 中断回合时同步杀子进程，不再挂到
120s 超时。取消键识别是 `recallCancelKey()` 的轻量实现（legacy 裸 `\x1b`/`\x03` + Kitty CSI-u +
modifyOtherKeys），与 pi-tui `matchesKey` 对齐但不引入运行时依赖。**v26 起取消功能静默生效，进度
widget 不再显示 Esc/Ctrl+C 提示文案**（用户反馈碍眼），不要重新加回。

**Persona card 读取入口**：`memory_hook.py persona-card`、Pi `memory_persona_card` 工具；人工查看和修改在 Web 端完成，不提供 Pi slash 命令。CLI 默认先从 `GET /v1/persons` 找 owner 唯一 active self，再取 `/v1/persons/{id}/card`；`--person-id` 可绕过发现。默认打印 canonical Markdown，`--json` 原样输出 card 对象；401/404/多 active self/坏响应只给稳定错误，不回显 token 或服务端细节。Pi 首轮自动注入必须显式设 `MEMORY_HOOK_PI_PERSONA_CARD=1`，card 与 recall 独立 fail-open、组合时 card 在前，模型可见 card 最多 2500 字符；每次尝试只把状态/长度写 `memory_persona_card` trace，不把 card 正文写 trace。

**v15 起 search-v2 会把 Hub 返回的 `retrieval_id/query_hash/policy_version` 透传给 Pi**；v18 又透传
聚合 `quality` 元数据。当前评分由服务端在返回前完成并直接写 `retrieval_judgments`，不再依赖玩家
fire-and-forget feedback 才形成评估样本。只有 v2 明确 404（旧服务完全没有端点）时允许兼容回退 v1；
审核 503、坏响应或其他错误都必须 fail-open 到“本轮不注入”，不能用 v1 返回未审核候选。

**v16 起清理两类真实体验缺口**：① auto-skill extraction prompt（以及加载时已明确
`MEMORY_HUB_SKIP_CAPTURE=1` 的 opt-out session）跳过自动 bootstrap，记录
`project_bootstrap.outcome=skipped_extraction|skipped_capture_env` 并写完成 marker；手工
`memory_search` 工具仍可用。这样 extraction 不再被旧 extraction 记忆递归污染，也不浪费检索和注入
预算。② `memory_search` 新增可选 `project` 参数；任务实际属于其他 project、但 Pi 从当前仓库启动时，
可显式切换 scope（如 `project="maindev"`），不必换工作目录或绕到 shell CLI。首轮所有候选被用户
打 0 时，候选本身仍全部剔除，只给 agent 注入一条很短的跨 project 重试提示，避免模型不知道召回已
失败而继续猜测。三项均不增加服务端请求次数、LLM 或 embedding 成本。

**v17 起把“检索留痕”与“注入模型”拆开**：无 UI session 没有玩家评分能力，候选只进入
`pi-recall-reviews.jsonl`，不再像 v12-v16 那样把 `score=null` 的候选当作可注入候选。这样仍可在后续
集体 review 中评估 headless/worker 的召回准确度，同时避免未验证信息污染子任务和浪费最多 4000 字符
上下文。v17 的首问 `project:<id>` 单 scope override 只是历史兼容行为，不能沿用为重实现语义；定版的
新 scope 契约详见父级 `SKILL.md`。

**Pi 的 session memory 写入带本地可读审计稿**：`memory_hook.py` 从 full-session spool 提取出
首个用户目标、最近用户目标和最终助手结果并生成 `distilled_content` 后，必须先把两者原子写入
`${MEMORY_HOOK_STATE_DIR:-~/.local/state/memory-hub-hook}/memory-drafts/pi/<project>/`
下的 Markdown 文件，才允许调用 `POST /v1/memories`。文件名由 source session id 加 snapshot SHA
组成，相同内容幂等覆盖，不同内容版本分别保留；不同 project 不冲突。草稿保留每条
最多 32 KiB 的提取源文本以及实际受 700/700/1400 字符预算约束的提交文本，适合直接比较定位
“存前抽取不完整”还是“提交预算截断”。本地落盘失败时远端 memory 写入也失败，durable spool job
保持 queued 等待下次 flush，不能绕过审计前置条件。草稿在 job 完成后仍保留；完整原始事件仍以
full-session 资产为准。该改动只在直接引用的 Python script 中，不需要升级 Pi 扩展版本或重装。

分析检索质量优先查以下留痕文件：

- `${MEMORY_HOOK_STATE_DIR:-~/.local/state/memory-hub-hook}/pi-trace.jsonl`——Pi 扩展侧视角，
  每次与 Memory Hub 的交互追加为 JSONL。当前事件名（v5+ 互斥）：

| kind | 时机 | 关键字段 |
|---|---|---|
| `session_start` | 会话开始 | session_id、cwd |
| `project_bootstrap` | session 首个有效任务的项目背景预热 | query、limit、project_override/referenced_projects、outcome（含 suppressed）、exit_code、duration_ms、quality、context_stats（stage/status/suppression/scope/clue/source/chars/validation）、injected_count、result_file、result_chars；纯寒暄另记 skipped_low_signal_prompt 且不写完成 marker |
| `project_bootstrap_skip` | 已有持久完成标记，恢复旧 session 不重复回溯（v12） | session_id、outcome=already_completed |
| `recall_prewarm` | v38+ input 事件预热 spawn 与 before_agent_start 收养/丢弃 | session_id、cwd、outcome=started（含 query_chars）/reused（含 prewarm_ms）/prompt_mismatch/decision_skip/stale/session_start/session_shutdown |
| `recall_cancel` | v25+ 用户在预热/检索等待期间按 Esc/Ctrl+C 手动中断 | session_id、cwd、key=escape\|ctrl_c |
| `recall_score` / `recall_score_wait` | v12-v17 历史玩家评分事件；v18 不再产生 | total、scored、dropped、kept / rank、outcome |
| `search` | memory_search 工具调用 | query、limit、referenced_projects/scope、exit_code、duration_ms、quality、stage_a/stage_b status/suppression/item/source、context_source/error、injected_count、result_file、result（只含模型可见最终线索或简短 suppressed 状态，不含审计正文） |
| `marker_write` / `marker_delete` / `marker_quarantine` | write-ahead marker 生命周期（v5） | sessionId 等 |
| `enqueue_done` | `capture --no-flush` 入队完成（v5） | outcome、job_id、sha256、transcript_bytes |
| `flush_schedule` / `flush_cancel` / `flush_done` | 防抖 flush 排程 / 取消 / 完成（v5） | outcome=completed/busy/failed |
| `catchup_scan` / `catchup_done` | session_start 有界 catch-up 补传遗留 marker（v5） | — |
| `final_capture` | session_shutdown 收敛在途 enqueue 后的最终 capture（v5） | — |

  v4 及更早的事件名（`capture_schedule`/`capture_cancel`/`capture`）已随 v5 废弃，只会在老 trace 里出现。
- 同目录 `hook-trace.jsonl`——脚本侧 ground truth（memory_hook.py 的 search，三端 agent 共用，
  含完整输出、query、project_id、facts_count），claude/codex 无 pi-trace 时只能查这个。
- 同目录 `pi-recall-reviews.jsonl` / `pi-recall-scores.jsonl`——v12 起的 session 级完整首轮回溯包与
  候选级真实用户标注；集体 review 时先按 `session_id` 与 Pi transcript 关联。
- 同目录 `memory-drafts/pi/<project>/*.md`——Pi 向 Hub 写 session memory 前的可读提取稿；同时包含
  较完整源字段与实际 outbound `distilled_content`，不受 trace 单字段 20k 字符截断影响。
- 同目录 `recall-results/pi/<project>/*.md`——Pi 召回的完整本地审计包：跨 project scope、Stage A/B 解析结果与模型/尝试/耗时/来源、服务端与客户端最终上下文、suppression/validation、Hub 原始响应和全部 facts/provenance；文件路径只显示给 TUI，不注入 agent context。「线索来源索引」小节（摘要之后）把每条注入线索映射到来源 session/memory/内容层，并单列未覆盖槽位与门禁降级候选（含 result_id 与降级原因）——注入正文有意不带溯源元数据，溯源调研用这个索引。

每轮检索测试/分析前用 `python3 scripts/rotate_pi_trace.py`（可加 `--include-hook-trace`）把旧
trace 轮转到 `trace-backups/`，保证当轮数据干净；扩展按事件 append 写 trace、无持久句柄，
会话运行中轮转也安全。

单字段超 20k 字符截断；写日志失败不阻断 agent。Claude/Codex 端的留痕在 spool
（`memory_hook.py status` 可查 job 状态），不在此文件。

安装器仅替换命令路径包含 `memory-hub/scripts/memory_hook.py` 的 handlers，保留其他 Hook，并在修改配置前生成
`*.memory-hub.bak` 备份。运行中的 Agent 可能缓存配置；完成后提示重启对应 Agent 或执行其 reload 命令。

## 版本号升级判定规则（2026-08 定版）

**被 hook 直接按路径引用的 script 改动不需要升版本号**——Claude/Codex settings 和 Pi 扩展都是直接
spawn 仓库里的 `scripts/memory_hook.py`，repo pull 后逻辑即生效。
**只有「安装副本」类产物才必须升版本号**：① Pi 扩展模板 `assets/pi-memory-hub.ts`（安装时渲染拷贝到
`~/.pi/agent/extensions/`，改模板必须递增 EXTENSION_VERSION 并重跑 install）；② 别名定版
`assets/project-aliases.json`（递增 version 并重跑 install 部署到 state dir）。判断依据：产物是否被
install 复制/渲染到仓库外；复制出去的就必须让 check 能感知版本差。

## Pi 扩展 e2e 测试铁律

`test_pi_extension_e2e.py`（Node 驱动 .mjs + fake hook .mjs）可行的前提是 **Node ≥24 原生 type-stripping 直接跑渲染后的 TS 扩展**，无构建步骤。写这类驱动/断言的铁律：capture 完成的权威信号是 **pi-trace.jsonl 落盘**，不是 hub 子进程退出、也不是 fake hook 日志——fake hook 在 stdin `end` 时写日志，而扩展在子进程 `close` 事件后才写 trace，两者之间存在窗口期；按错误信号等待会导致断言失败点逐次漂移（实测同一用例失败位置随机）。驱动失败时保留/打印 tmpdir 现场 artifact 再清理，否则竞态无法事后诊断。

## 环境变量

**State dir 路径约定**：本文所有 `${MEMORY_HOOK_STATE_DIR:-~/.local/state/memory-hub-hook}` 中的 `~`
= 进程用户目录。Windows 即 `%USERPROFILE%`（本机 `C:\Users\admin`，完整 state dir =
`C:\Users\admin\.local\state\memory-hub-hook`）——cmd 不展开 `~`，PowerShell 的 `~` 语义也不同，
在 Windows 上复制/引用路径时一律用 `%USERPROFILE%` 或展开后的实际路径，不要只写 `~/...`；
POSIX 即 `$HOME`。Python 端 `Path.home()` 在 Windows 读 `USERPROFILE`。

客户端默认入口为 `https://luckeyhome.site/memory-hub/agent-api`，不要求客户端加入 WireGuard；NAS 内部监听/服务间通信端口不变。
Hook、安装器 health/auth check 与 insight-daily 的地址解析优先级为：**进程环境 > 用户持久化配置 > HTTPS 默认值**（insight 另兼容 `BASE_URL`）。因此父 agent 尚未加载新 profile、且未显式设置旧 URL 时，下一次 hook 子进程即可切换，无需重装扩展。父进程若显式持有旧 URL，需修改该环境并重启父进程；不覆盖用户显式指定的私网/测试服务。
历史归档与漏传工具按 **`--hub-url` > `MEMORY_HUB_URL` > HTTPS 默认值**；Dashboard 基址从公共 `/agent-api` 的父路径推导，不能把 BFF 调到 Hub 数据面。`--dashboard-url` / `MEMORY_HUB_DASHBOARD_URL` 可显式覆盖。

```bash
export MEMORY_HUB_URL=https://luckeyhome.site/memory-hub/agent-api
export MEMORY_HUB_AGENT_ID=claude-code-mac
export MEMORY_HUB_ARCHIVE_PROJECT_ID=agent-history
#   ↑ 仅空 cwd 时的兜底；真正的本机级 project 是 state dir 的 project-aliases.local.json
#     （install --project 写入 {"aliases":{"*":"<id>"}} 字典映射，支持 "*" catch-all），
#     设置后覆盖 cwd 派生，本机所有写入/检索默认都落该 project
# 可用环境变量指定全局用户身份
# （install_hooks.py install 会把它持久化到用户级环境变量，全局生效）：
# MEMORY_HUB_CLIENT_USER_ID=internal-user-id
# MEMORY_HUB_API_KEY=...          # 生产必填（mhu_ agent token，面板 https://luckeyhome.site/memory-hub/ 生成）；
#                                  # 可手工写进 profile 标记块；install 没有 --api-key 参数
#                                  # （install_hooks.py 全部参数只有 --agents/--home/--codex-bin/--cwd/
#                                  # --user-id/--project），而是自动沿用进程环境/profile 里已有的 key
#                                  # 并持久化（升级重装不丢）；check 的 auth 项会校验它是否设置且被服务端接受
# MEMORY_HOOK_TIMEOUT_SECONDS=8  # capture/upload 等普通 Hub 请求；在线 search 固定 120 秒以容纳 LLM 审核
# MEMORY_HOOK_STATE_DIR=~/.local/state/memory-hub-hook
# MEMORY_HOOK_DEBUG=1             # 调试失败原因
# MEMORY_HOOK_PI_CAPTURE_DELAY_MS=300000  # Pi agent_end AFK 防抖归档延时；默认 5 分钟，置 0 逐轮立即上传
# MEMORY_HOOK_PI_BOOTSTRAP_RECALL=0        # 可选：关闭 Pi 每 session 首轮 project 背景预热
# MEMORY_HOOK_PI_PERSONA_CARD=1             # 可选：首轮注入 canonical persona card；默认关闭
# MEMORY_HOOK_PI_BOOTSTRAP_TIMEOUT_MS=120000 # 首轮预热超时；失败后当前 session 不重试
# MEMORY_HOOK_PI_BOOTSTRAP_SCORE=0         # v18 起已废弃；在线评分固定由 Hub LLM 完成，
                                           # 不再弹出玩家评分 UI，也不能用此变量绕过服务端门禁。
# 会话标题 / 低价值过滤（内网 vLLM，hook 与 upload_sessions.py 共用，默认关）：
# MEMORY_HUB_TITLE_LLM=1          # 默认 0 关闭；置 1 开启，关闭时退化为启发式标题
#                                  # （启发式低价值过滤始终生效，见「会话标题与低价值过滤判定」）
# MEMORY_HUB_TITLE_LLM_BASE_URL=http://192.168.2.76:8000/v1
# MEMORY_HUB_TITLE_LLM_MODEL=qwen3-30b
# MEMORY_HUB_TITLE_LLM_API_KEY=vllm
# MEMORY_HUB_TITLE_LLM_TIMEOUT=15
# MEMORY_HUB_PROJECT_ALIASES=sununity=unity2018,foo=bar   # project 名归并，内置默认 sununity=unity2018
#   ↑ 优先级低于 install 部署的别名 JSON（见下），仅作无安装环境的 fallback
# MEMORY_HUB_SKIP_CAPTURE=1     # 程序化子 session 专用 opt-out：变量为 "1" 且
#                               # transcript 命中可跳过签名时才跳过（双重命中）。签名两类：
#                               # ① 首条 user 消息以 extraction 前缀开头（auto-skill）；
#                               # ② 首个 user 事件 entrypoint 以 sdk 开头（claude -p headless，
#                               #    如 skill-creator run_eval.py 的批量评估子会话）。
#                               # （2026-08-25 起必须双重命中——变量是进程级共享状态，
#                               # 子 session 运行期间持有，同进程主 session 的 hook 也会继承，
#                               # 仅凭变量曾误杀主 session 归档；交互 session 是 entrypoint=cli，
#                               # 不命中签名②，保护依然有效）
# MEMORY_HUB_API_KEY 回退：进程环境缺失时 memory_hook.py 自动读用户级持久化位置
# （Windows 注册表 / ~/.profile 系列），持久化之前启动的 agent 无需重启即可 401 自愈
```

Project 别名生效文件是 state dir 的 `project-aliases.json`
（Windows 本机 `C:\Users\admin\.local\state\memory-hub-hook\project-aliases.json`，POSIX
`~/.local/state/memory-hub-hook/project-aliases.json`，`MEMORY_HOOK_STATE_DIR` 可覆盖）：本机实际生效的
归并映射，`memory_hook.py`（三端 hook capture）与 `upload_sessions.py`（批量归档）运行时直读。
**新增/修改「目录 → project」映射直接改这个文件**：改完即生效、无需 install；保持 `version`
与模板一致 check 即绿（check 只比对 version，不看 aliases 内容差异）。
优先级（代码语义）：内置默认 < 环境变量 < state dir 安装副本 < local JSON < CLI `--project-alias`。
已知映射一览见 [projects.md](projects.md)。

标题与低价值判断按内容 SHA-256 缓存在 `MEMORY_HOOK_STATE_DIR/title-cache.jsonl`（追加式），
重跑不重复调 LLM。判定为低价值（无信息量，如只发了 hi 测模型）的会话不上传：
hook 侧 job 直接 `completed/skipped_meaningless`，批传侧计 `skipped`。
批量归档的 session 文件内嵌标题（`agent-session-archive/2` 的 `archive.title` 字段）。

User ID 解析优先级为命令行 `--user-id`、hook 输入的 `user_id`、
`MEMORY_HUB_CLIENT_USER_ID`、当前项目最近的 `.team/settings.local.json.currentMember`，最后为本机
`client-profile.json`；不再回退到
`MEMORY_HUB_AGENT_ID`。

安装器持久化身份的方式是 **shell-profile backend**：以标记块
（`# >>> memory-hub identity >>>`）把 `export MEMORY_HUB_CLIENT_USER_ID=<id>` 写入
`~/.profile`（macOS 加写 `~/.zprofile`）。注意 `install_hooks.py check` 的 identity
探测**只读进程环境变量**，不读 client-profile.json——在未 source `.profile` 的 shell
里会误报 `"source": "missing"`；确认真实身份解析结果用 `memory_hook.py status`
（输出 `identity_source` 与 `default_user_id`）。命令行或 hook 输入覆盖默认用户时，还必须同时提供该用户的显示名称和概要
（命令行用 `--display-name` / `--summary`，hook 输入用 `user_display_name` / `user_summary`），否则视为
未完成身份配置。多用户调用方应在每次 hook 输入中显式提供这三项；Hub 进程本身不得配置固定用户。

## 会话标题与低价值过滤判定

**过滤只在上传侧，dashboard 纯展示不过滤**（2026-10-20 定版记录）：session 是否入库由 hook /
upload_sessions.py 决定（启发式 + 可选 LLM + 来源签名），dashboard 是只读 BFF、不做任何拦截；
「前端为什么没过滤掉」类问题一律到上传侧找原因。批量 harness 的 `claude -p` headless spawn 会话
（transcript 首个 user 事件 `entrypoint` 以 `sdk` 开头，如 skill-creator run_eval.py 触发率评估）
内容是仿真真实提问，内容级判定（启发式/LLM）识别不了、也不该依赖 LLM 拦——只能按来源拦
（`MEMORY_HUB_SKIP_CAPTURE=1` 双闸门，见上环境变量表），spawn 方必须显式设该变量。cwd 隔离只
隔离文件视野：hook 捕获与 cwd 无关，cwd 仅决定 Hub 上的 project 归属名（2026-10-20 实证：eval
harness 把 cwd 隔离到 `C:\tmp\dwa-iso-run`，304 条会话仍全部被捕获并归到 `dwa-iso-run` project）。

### Live hook 排障结构（troubleshooting-v1）

`memory_hook.py` 沿用一次 `llm_classify_session` 标题/价值请求，附加可选 `troubleshooting`：
症状（symptom）、组件或脚本（component_or_script）、已验证路径（verified_paths）、根因
（root_cause，可 unknown）、修复状态（fix_status，含具体修法及待验证限定）、验证点
（verification_points）。`session_distill.py` 校验结构/长度与原文摘录；非法或虚构片段只丢该块，
不阻断原归档。末助手输入窗口从 200 到 1400 字符，输出预算 1200 tokens，不增加模型调用。

结构随 title-cache 的 snapshot hash 保存，在既有 `ensure_memory` 中附到三段式 distilled_content，
Pi 本地提取稿也包含该块；既有 intake/extraction 审核详情的正文区直接显示六字段，无新 API/UI。
仍必须通过原审核链，verified_paths 不代表生产验证，待新构建验证不能写成已完成。
仅对启用 `MEMORY_HUB_TITLE_LLM=1` 且本次分类成功的新快照生效；默认关闭、超时、无字段、旧缓存、
跳过 capture/低价值会话都可无结构，不补跑历史或覆盖回执。只见首尾样本而缺失中段排障结论时不得补造。
批量 `upload_sessions.py` 的独立历史导入路径保持原状；本次只扩展 live hook。
23084 的最小任务事实 fixture 在 `scripts/tests/fixtures/troubleshooting_copy_cook_logs.json`：
脚本 BuildProjectWindows.kts、`${dst}:` 修法、待新构建验证、根因 unknown，不声称新构建已通过。


`MEMORY_HUB_TITLE_LLM` 代码默认 `0`（关闭时用启发式标题、不走 LLM 判定），置 `1` 才走内网 vLLM（要开启的机器自行设该环境变量，不改代码默认值）。注意「关闭」只关掉 LLM 判定，**启发式低价值过滤始终生效**（`heuristic_meaningful`）：当一个会话的**全部** user 消息都是噪声时判低价值不上传——`is_noise_user_text` 把以 `<`/`/` 开头的消息（pi 的 skill 注入包装、slash 命令）和纯寒暄都视为噪声，且作用于**未剥 skill 包装的原始文本**，所以一个只有 skill 调用、没有任何口语化追问的会话（典型：单次 `git-tool update & commit`）即使 LLM 关闭也会被过滤（2026-08-22 实测）。低价值判定标准含**纯执行类例行运维**（git-tool update/sync/commit、任意项目的部署/发布/构建上传（前后端 build、dist 同步、服务重启）、skill 更新提交、memory-hub check/install、批量上传归档等按既定流程执行、只有命令执行结果的会话）——这类会话不上传；但运维中含真实故障排查/bug 修复/技术决策的仍有价值（2026-08-20 用户要求加入；2026-08-29 放宽到任意项目的部署发布类，prompt 见 memory_hook.py 与 upload_sessions.py 的 llm_classify_session，两处保持同步）。

cmd caret 转义还原：自动化任务 prompt 经 Windows cmd 传入时特殊字符被 caret 转义（`<!--` → `^<^!--`，首字符变 `^`），`is_noise_user_text` 判定前先用 `CMD_ESCAPE_RE` 还原再做噪声检查，转义不会放行包装/标记类消息（2026-10-17 PL 日报 automation 会话曾因此穿透启发式，已修）。低价值判定同时覆盖**定时/自动化无人值守触发、按固定模板跑批产出例行报告的会话**（每日代码变更日报、每日复盘、定时巡检汇总等，即使产出含真实数据汇总）——这类会话不上传（同实例曾因 prompt 未列跑批报告被 LLM 判 meaningful，prompt 已补，memory_hook.py 与 upload_sessions.py 两处同步）。归档抑制没有内容级开关：`memory-hub:no-recall` 只跳首轮召回，不影响上传。

**判定材料必须是整个会话，用户目标必须保留**（2026-08-21 用户定版，曾因此误过滤）：① LLM 分类与标题的输入是整会话的非噪声用户消息（`session_user_texts`，条数 >8 时 `head_tail_sample` 首尾各 4 抽样），绝不能只喂窗口尾部——否则实质会话会被结尾的「commit」误杀（当日 job 125/149 实例）；② 归档摘要 distilled 为三段式「首个用户目标/最近用户目标/会话结果」，目标取**首个非噪声用户消息**且先剥 `<skill>...</skill>` 注入包装（`strip_skill_wrapper`——pi 用户消息常是整份 SKILL.md + 末尾一句真实问题，不剥会把目标污染成模板文本），空目标兜底链 first→last→title；③ live hook 上传时经 `load_session_texts` 从 spool full 包重取全量事件提取文本，不依赖 job 行的尾部快照列。

**chat-hub 微信会话特殊处理**（2026-09-06 用户定版，实现在共享模块 `session_messages.py`，hook 与 upload_sessions 同效）：微信消息带三层信封——`[weixin dm from …]` 传输行、`[chat-hub 可信逻辑说话人]…[/…]` 身份封套、`[入站微信语音/图片 …]` 媒体信封。不剥离时 700/700/1400 字符预算全被信封占满、标题也是信封（当日小樱桃数学测评会话事故：测评结论所在的会话被归档成纯信封文本）。`strip_chat_hub_envelope` 剥信封并**保留语音转写文本作为正文**（无转写的语音消息剥后为空，交由噪声过滤）；同时按身份封套统计说话人（`chat_hub_speakers_from_pairs`，按消息数降序、首位为对话主体），归档时在 distilled 开头写「对话主体：xxx（chat-hub 微信会话）。」标记、summary/标题加 `[主体] ` 前缀（多人如 `[孙来兵+小樱桃]`）——满足「会话要分析对话的人的主体是谁并做标记记录」的要求。已知边界：遗留无身份封套的旧会话只有传输行可剥（speaker 为空）；裸 `[图片]` 标记不算噪声，纯图片会话标题仍可能退化为「[图片]」。

**chat-hub 会话按人归 project**（2026-09-06 用户定版）：capture 时用 `chat_hub_project_for_speakers`（session_messages.py）判定——**单一非机主说话人（身份封套 profile_id ≠ 归档 user_id）的会话归其 profile_id 同名 project**（如 `xiaoyingtao`），机主/多人混合/legacy 无封套会话维持 cwd 派生。`MEMORY_HUB_CHAT_HUB_PROJECT_ROUTING=0` 关闭；upload_sessions 批量回填同规则生效（显式 `--project-id` 与「已在库 session 沿用原 project」优先于该路由）。Pi 扩展 v28 起 bootstrap 召回同规则：首轮 prompt 的身份封套命中非机主时检索 project 自动切到说话人（query 用剥信封后的干净正文构造），trace 记 `project_override_source=chat_hub_identity`。注意 chat-hub 是单 RPC 进程多逻辑用户（switch_session），**进程级环境变量无法按人区分**，所以路由做在 capture/召回的 transcript/prompt 解析层。收益：非机主语料（如孩子的对话）在小 project 池里做 novelty/实体分析，不与机主项目大池混评。

## 独立应用命令

```bash
APP=/Users/sun/Documents/ObsidianVault/.claude/skills/memory-hub/scripts/memory_hook.py
/usr/bin/python3 "$APP" configure --user-id user-123 --display-name 'Jane' --summary '偏好简洁、技术性的回答'
/usr/bin/python3 "$APP" search '项目的历史决策和未完成事项' --limit 10
/usr/bin/python3 "$APP" search '用户偏好' --user-id user-456 --display-name 'Alex' --summary '用户概要' --limit 10
/usr/bin/python3 "$APP" persona-card                 # owner 的唯一 active self，打印 canonical Markdown
/usr/bin/python3 "$APP" persona-card --person-id person-id --json
/usr/bin/python3 "$APP" status
/usr/bin/python3 "$APP" flush --limit 100
```

每日人物洞察的分节提取、input/run 轮询与本地 locator/hash 复核请使用相邻的 `insight-daily` skill；不要在本 hook 客户端里复制该工作流，也不要改 `daily-report`。

检索以按需发起为主：Pi 额外在每个 session 首轮自动预热一次当前 project 的概况、架构、历史决策、
进展、待办与约定，后续深挖仍用 `memory_search`；Claude/Codex 用上面的 `search` CLI 按需检索。
行为契约（何时检索、query 怎么写、scope 怎么切）写在 vault `AGENTS.md`「Memory Hub 按需检索」。
Stop/agent_end 将当前最新完整快照写入
本地 spool 并立即尝试上传；SessionEnd/session_shutdown 再上传最终幂等快照。服务器不可用时保留 queued job，
下一次 capture 或手工 flush 自动补传。

Esc 中断保护（2026-08 起）：capture 由 **Stop** 事件触发且 transcript 尾部最新一条 user/assistant 消息是
中断标记（`[Request interrupted by user…]`）时直接跳过，不入队不上传——避免把被用户放弃的半成品轮次
立刻归档。SessionEnd/session_shutdown 触发的最终快照不受影响、始终归档；Esc 后继续对话，下一个正常
Stop 会照常上传。pi 扩展 capture 固定传 `hook_event_name=SessionEnd`，不受此分支影响。
重复事件安全：以
`{source_agent}:{session_id}` 作为归档 ID，对确定性快照计算 SHA-256；相同内容命中本地与远端
幂等，不重复创建，内容变化时创建同一 session 的下一不可变版本。
