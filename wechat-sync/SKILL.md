---
name: wechat-sync
description: "在 macOS 上同步、搜索、查询及限定导出用户本地微信消息，建立 SQLite 离线网页、精确媒体导入与增量归档；一次同步可连同本机图片与大图（V2 内存解密）、附件、语音一起关联并做网页一致性检查；支持本机 API、JSONL。不发送消息。"
argument-hint: "[sync-web | sync-only | web-only] 默认：同步并更新发布 Web 前后端"
argument-options: |
  sync-web — 同步消息与媒体，并更新发布 Web 前后端（默认）
  sync-only — 只同步并发布数据，不构建前端、不启停后端
  web-only — 只更新发布 Web 前后端，不同步数据
---

# 微信同步、限定导出与离线网页

## 何时使用

查询本机微信、限定 SQLite 归档、离线网页和精确媒体关联。不发送、不上传、不自动读取全部会话。采集 CLI 只同步消息。

[选定会话导出](references/published-export.md)：Markdown、JSONL、免服务 HTML。授权独立备份的[收藏、表情专辑、本人朋友圈](references/collection-export.md)另走只读入口。

## 调用参数

`/skill:wechat-sync` 无参数时默认执行 `sync-web`。“同步”“更新”“同步并重启 Web 前后端”也走默认流程。按[标准更新流程](references/standard-update.md)执行所选步骤，不另加检查：

| 首参数 | 执行范围 |
| --- | --- |
| `sync-web`（默认） | 同步并发布消息与媒体，构建前端，待同步和构建成功后启动或重启后端，验收网页。 |
| `sync-only`（只同步） | 同步并发布消息与媒体，复用在线服务验收，不构建前端、不启停后端。 |
| `web-only`（只发布 Web） | 构建前端，启动或重启后端，验收网页。不采集、不发布消息或媒体。 |

启动或重启后端前必须说明局域网无鉴权风险并取得当次确认，选择模式不等于授权。以上参数只用于技能分流，不传给 Python 脚本。查询、状态、导出和技能维护按明确意图处理；仅加载技能不触发同步，参数不明或冲突先询问。

## 本机正式成品：固定目录优先

唯一正式档案与页面：`/Volumes/Data/wechat-sync/`。先核实 `/Volumes/Data` 挂载，缺失停止，不建假挂载、不回退内盘。先读正式目录 `README.md`、`AGENTS.md`。档案、媒体、备份与验证临时文件均用该卷；同步、导出、展示沿用同一成品，不建日期生产目录，旧 workspace 副本仅供审查。当前已授权账号的采集来源也已迁至 `collector/accounts/<账号标识>/messages.sqlite3`（以现有 config 的 output 和 `collector/generation-profile.json` 为准）；WAL/journal 随 DB 位于 Data，工作/临时目录为 `collector/work/`、`collector/work/tmp/`。Application Support 仅保留小型配置、状态、原 worker.lock、凭据引用与内盘回退原件；不搬凭据、不动其他账号或微信原库。迁移结果及当前状态须核对 `validation/collector-migration-20261206-2245/`，不能仅凭本文宣称完成。

跨代合并及 `sync_once.sh --execute --mode auto` 只处理已有采集结果；先核对正式目录 `GENERATION-MERGE.md`、receipt/marker 和当前真实验证结果。fast active 后必须遵守 [fast 同步操作](references/fast-sync-operations.md)，旧文档中的 update/full 默认建议不得覆盖当前 guard。`--collect` 当前禁用，不可宣称采集已自动串联。采集和发布必须串行，禁止采集写入期间对来源库做长事务扫描或发布。遇 generation 变化不得删除保护或直接替换 sources；需验证身份映射、保留旧 canonical 行和媒体、完整保存修订，并完成实库演练及发布验证。

- 全量消息主库：`data/all-current-messages.sqlite3`；已有关联档案：`data/chat.sqlite`；媒体：`media/`；页面资源在正式根目录。不可误用双会话库作为全量网页数据源。
- 后续用户授权同步/更新时，采集与发布是两个步骤：核对 fast receipt/marker、已授权来源、账号及 schema；采集成功并确认停写后，已有采集来源的发布入口为正式目录 `sync_once.sh --execute --mode auto`。worker 补丁已安装不等于新采集已验收，只启动采集器也不等于网页数据已更新。来源使用绝对路径，不猜测或扩大账号范围。
- 变更会话筛选或排查“网页里少了消息”时，先区分展示过滤、已排除的事件和身份未明的源表；三者的进度含义见[会话范围与进度](references/fast-sync-operations.md#会话范围与进度)。
- fast active 后，原 `update.sh` / full 不是常规入口，不能绕过 guard、删 marker 或替换库。遇 `reconcile_required` 先停写诊断，仅在原因、影响与许可明确后走受审全量流程，不能自动 fallback full。保留来源缺失消息、修订与已有媒体；禁止复制新库覆盖正式主库或用旧双会话 incremental/bootstrap 覆盖成品。
- 服务入口为正式目录 `start.sh`，端口 8876；仅更新数据时刷新网页即可，无需重启。先核对现有服务，避免重复启动。当前启动器监听 0.0.0.0、无鉴权；启动或重启前遵守下文局域网风险确认要求，历史批准不代替新授权。
- 正式成品与通用 viewer.py 的目录结构不同：**不得直接把正式根目录传给通用 `bootstrap/incremental/media/serve --output`**。新媒体只按精确身份和已批准清单适配进正式 `data/`、`media/`，使用锁和事务，保留原件；消息同步不代表媒体恢复，不擅自读取媒体索引密钥或全量扫描。
- 首次基线需一次全量对账；正常增量按 receipt/checkpoint、当轮事务和变化范围验证，复用未漂移证据，不每次全库 hash、复制演练或全媒体扫描。验收覆盖会话/群聊与消息计数、幂等、旧媒体保留及新增附件可用性、网页读取与唯一会话 ID；不以少数测试会话代表全库。新增附件是同步重点，消息入库/旧媒体保留不证明新增附件可用。
- 按次运行，未获要求不加定时任务或守护进程。`collector/` 是采集库，`data/` 是展示库。旧内盘副本仅供回退，未经确认不得删除、写入或接回生产。

## 同步消息连同图片、大图、附件、语音（默认流程）

`sync-web` 和 `sync-only` 的数据阶段默认用 `sync_all.py --media-scope pending`：按当前代次各消息表已采到的最后一条往后收新消息，复核已知尾部修订，不等待旧记录回填。连续两次新轮询没有新增方向的积压、无错误后，停写、发布、验收。`published_latest` 只表示本机可识别表的增量已发布，不代表历史补齐。只有明确要求补历史时才用 `--include-history`，分段历史才加 `--max-polls`。换代或身份冲突时停止诊断，不自动切回全量、不把历史游标改到末尾。

用户要求同步消息和图片、视频、附件时，先读 [本地媒体同步](references/local-media-sync.md)，用 `scripts/image_v2_sync/sync_all.py` 串行完成采集、发布、媒体和检查；`--check <会话ID>` 会对比源、正式库、API 和真实浏览器页面，有 problems 就继续定位、修复，直到两层检查都通过。不要让用户逐张“另存为”。图片大图会在内存中解密 V2，需要先证明再写入；附件按 appmsg 的 MD5 和 totallen 证明；语音取 VoiceInfo 精确行并解码两次比对；视频按 videomsg 的 MD5 和字节数证明，HEVC 再确定性转码成 H.264 两次比对。这条流程只追加，不改旧边或旧回执。

可复用脚本只放在 `scripts/image_v2_sync/` 并持续更新；validation 目录只存运行证据。生产执行的是 `/Volumes/Data/wechat-sync/image_v2_sync.py` 的钉住副本，修改后必须用同目录 `release.py` 走 witnessed upgrade（format 5 只允许这一个文件变化）。上文“新媒体只按已批准清单”的限制，对这条已登记流程指的是它的证明规则和发布路径。

## 可迁移工具与冻结代码归档（新增）

本轮流程规则见 [媒体批次恢复与迁移](references/media-batch-portability.md)。新工具及依赖闭包在 `scripts/media_portable_v1/`；先读其 `README.md`。通用 preflight 默认只做文件系统/配置检查，不打开 DB、不联网、不执行发布；HTTP 工具默认离线校验，联网必须显式授权。root、mount、Python、account、runtime、HOME worker/witness 均须由目标机器明确绑定，不从旧路径猜测。

`frozen/` 中的 `.py.txt` 是脱敏后的实际代码依赖快照，只供审查，不是生产可执行发布包；禁止改后缀重放、改旧 pins 或从技能升级生产。缺少私人 manifest、ledger、release binding、授权和运行依赖是有意的安全边界。原生产代码及旧路径仍保留，当前进程依赖完全不变。迁移先重新绑定系统 Keychain/安全存储引用，绝不导出密钥或复用旧授权。通用可运行工具与冻结参考代码不能混为一谈。

## 同步交付强约束（操作前必读）

执行同步、跨代发布、迁移或媒体修复前，必须读取 [操作教训与验收清单](references/operations-lessons.md)；fast active、异常初始化及受限回滚另读 [fast 同步操作](references/fast-sync-operations.md)。它们是操作规范与验证门槛，不代表全部防护已由代码实现。

- 用户“一次同步”须在授权范围内连续完成：采集 → 确认停止 → 身份/代际审计 → 发布 → 已获许可的 HTTP/网页验收；服务未启动则独立报告展示未验收，不以启动服务冒充同步。`--collect` 当前禁用，必须显式串行衔接，不能只 dispatch 后等待用户催办。生产授权与检查齐备后连续执行，不无限重复全量验证或审查。
- 跨 generation 必须按唯一 `(conversation, serverid)` 对账，保全 canonical 全字段、fingerprint、旧修订和版本重建；快照 A→B→A 复用须严格验证，不能 `INSERT IGNORE` 掩盖冲突。锁竞争以证据归因，采集期间不长读来源库。
- 先测真实磁盘与字节预算；迁移须校验、切换再确认删除，不能整删含 decoder 或独有原件的旧目录。WAL 非空不等于损坏；只读验证须包含一致的 DB/WAL 或逻辑快照，不用 `immutable` 绕过。
- 新媒体写入使旧冻结基线失效；最终 manifest 与伴随 baseline 必须同锁生成/校验，不以旧基线覆盖新媒体。敏感索引仅限当次授权的逐会话离散 ID 与冻结 SHA，不扩展分片、密钥读取或将一次授权永久化。
- 长任务由主会话持久 session 承接，显式设置足够 timeout、阶段 flush、计数进度和明确终态；SIGTERM、session 消失或 FileExistsError 均不证明未执行，须查 receipt/marker/schema、锁/进程及备份阶段，已提交只验不重放。生产 apply 期间冻结执行代码，文档更新不能触碰 scripts/native/templates 或生产目录。
- outbox 仅为持久待办；原生语音/视频恢复未实现或未授权的环节不称完成。音频按身份与 BLOB SHA 对账，不能把旧 archive 全量当未关联集合，不能凭 `0:00` 判损坏；严格 JSON、fingerprint、SILK 结构及分层播放验收按详细规范执行，不放宽测试迁就错误。
- 报告分别列明代码、合成测试、实库验证、提交、HTTP、真实 UI 状态。数据提交无需例行重启；LAN 启动/重启须当次明确授权。未确认终态只报告进行中，不把后台派发当业务完成。

## 通用离线归档与网页步骤（仅新建独立档案时）

1. 明确来源消息库、自身 ID、目标会话允许列表和全新输出目录。仅支持现有采集器的 16 字段 messages / sources / contacts 格式；不把任意微信原库冒充兼容来源。
2. 使用 `scripts/viewer.py bootstrap` 从零建立 SQLite 并复制本地网页资源。以相同参数运行 `incremental` 重扫 upsert；不是 changes 流式消费。保留修订、消失记录、媒体原件，优先显示像素更高的验证图片。
3. `serve` 默认仅 127.0.0.1。如需 `--host 0.0.0.0`，每次先向用户说明局域网无鉴权暴露风险并取得明确确认；过去一次开放不构成未来授权。绝不改动已有服务或覆盖已有归档。
4. 媒体是独立可选步骤：审查精确清单后导入，或按显式授权目录扫描图片。音频必须按目标会话+server_id 与 BLOB SHA 关联，不按时长猜配。视频保留原件和兼容副本；封面不是本体。
5. 验证计数、16/18 字段、重复导入、媒体 SHA、HTTP 边界及浏览器表现后再交付；不能只根据命令退出码宣称媒体完整。

可运行示例（先将变量替换为用户授权的绝对路径和身份；PEERS 为 JSON 对象字符串，任意非空会话列表）：

```sh
python3 "$SKILL/scripts/viewer.py" bootstrap --source "$SOURCE" --output "$OUTPUT" --self-id "$SELF" --peers "$PEERS"
python3 "$SKILL/scripts/viewer.py" incremental --source "$SOURCE" --output "$OUTPUT" --self-id "$SELF" --peers "$PEERS"
python3 "$SKILL/scripts/viewer.py" media --output "$OUTPUT" --manifest "$MANIFEST"
python3 "$SKILL/scripts/viewer.py" serve --output "$OUTPUT" --port 8890
```

运行环境：新增网页工具要求 Python 3.9+；图片 V2 需已安装 PyCryptodome，音视频转换需用户已有离线解码器/ffmpeg，不得擅自安装。统一使用同一 Python/SQLite runtime 访问 WAL，避免混用不同 SQLite 构建。

详细格式、图片和音视频安全适配器、依赖、失败检查见 [归档与媒体](references/viewer.md)。网页资源位于 `templates/viewer/`；实现位于 `scripts/viewer/`，合成测试位于 `scripts/viewer/tests/`。新增文件校验记录为 `references/viewer-SHA256SUMS.txt`，不是上游签名；根目录原 `SHA256SUMS.txt` 的含义不变。

## 原同步与查询（保留）

使用随包脚本，无需 Violoop、pip 或 Homebrew。要求 macOS 11+、Python 3.9+、Apple Command Line Tools。下文 `<skill>` 是本文件所在目录。

入口：`"$PYTHON" "$SKILL/scripts/wechat_sync.py" <命令>`。`SKILL` 用技能真实绝对路径，`PYTHON` 用审核绑定的绝对路径。生产固定 Violoop Python/SQLite，不猜系统 Python，不在活跃批次换解释器。新机按迁移参考重新绑定并验收。查询已有结果返回 JSON，不启动微信、读取钥匙串或重新初始化。

| 意图 | 命令 |
| --- | --- |
| 搜索正文 | `search "关键词" --limit 20` |
| 按时间、会话或发送者查询 | `messages --since 2026-10-01 --until 2026-11-01 --conversation <id> --sender <id>` |
| 查联系人 / 会话 | `contacts "名字"` / `conversations "名字"` |
| 消息详情 / 后续变更 | `message <id>` / `changes --after <序号>` |
| 同步及接口状态 | `status --json` / `api-info` |
| 开始 / 停止 / 重启 | `start` / `stop` / `restart`；原采集 CLI 不带参数等同于 `start`，不代表技能默认行为 |
| 采集库全量 JSONL（含原始字段） | `export-jsonl`，可加 `--output /绝对路径/messages.jsonl` |
| 移除当前账号密钥 | `forget-key`；停止服务并保留结果 |

查询先根据用户问题确定范围；按人名找消息时，先查联系人或会话，使用返回的 `username` 筛选。时间按用户时区解释；消息默认从新到旧，继续读取时传回 `next_cursor`。完整参数、HTTP 鉴权和增量消费见 [接口说明](references/api.md)。

## 启动与初始化

此节仅适用原采集/API，不发布网页。fast active 先验 receipt/marker/guard，不用 legacy start 绕过保护。先执行 `status --json`。在当次采集授权与 guard 允许下，已初始化时才 `start`，采集与本机 HTTP API 一起启动；重复启动不会增加实例。默认 `http://127.0.0.1:8765`，用 `restart --port 8766` 换端口。命令行查询在服务停止后仍可用。

首次使用，在 Terminal 中打开 `scripts/开始持续同步.command`：用户选择本人账号，等待“捕获已就绪”后，在临时微信中扫码登录一次，按 macOS 提示授权开发者工具。解密材料存入登录钥匙串。不要索取密码或密钥，不需要退出账号再重登。成功后独立启动窗口自动关闭；错误保留提示。重启电脑后再次开始即可，无需重新初始化。

密钥失效或换账号时才打开 `scripts/初始化持续同步.command`。一轮失败后先排错，不自动反复退出、重签微信。启动后核对 `last_poll`、`messages`、`errors`；不能仅凭命令成功就宣称收到了新消息。

## 数据与排错

当前迁移账号的采集 DB 在 `/Volumes/Data/wechat-sync/collector/`；持久 config.output 已切换，查询与 worker 均依赖同一路径。`~/Library/Application Support/WeChat-Export/` 保留小型配置/状态/锁、凭据与旧回退副本。Data 未挂载、路径缺失/符号链接/跨设备、固定 runtime 不可用时必须停止，不创建假挂载路径、不回退内盘。工作日志使用 `collector/work/`；默认约每 3 秒检查一次。仅包含这台 Mac 已落盘的消息；不含图片、语音、视频附件。查询范围之外的聊天、HTTP token、数据库密钥不写入日志或回复，不上传结果。

用户需要一次性原库导出时，先停止同步，再打开 `scripts/开始导出.command`。同步异常、字段含义和来源格式见 [数据与排错](references/data.md)。
