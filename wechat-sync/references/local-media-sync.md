# 本地媒体同步：图片与大图、附件、语音、视频

用户要求同步消息“和各种图片、视频、附件”时，用这条流程把本机已经落盘的媒体自动关联进正式归档。不要让用户在微信里逐张“另存为”。源码和可复用工具都在技能的 `scripts/image_v2_sync/`。`/Volumes/Data/wechat-sync/validation/` 只存每次运行的证据，不放会被复用的脚本。

## 一条命令

```sh
PY='/Users/sun/Library/Application Support/violoop/pc/runtime/python/venv/bin/python3'
"$PY" scripts/image_v2_sync/sync_all.py --media-scope pending --check <会话ID>
```

`sync_all.py` 按顺序串行执行以下步骤：

1. 采集：默认 `latest`，从已采集的最新记录向前增量，不等待历史。连续两次新轮询均无错误且 `catching_up=false` 才结束；有积压就重置连续次数。45 分钟是无新轮询的停滞保护，不是整次采集时限。
2. 确认采集器已停止，然后用 `sync_once.sh --execute --mode auto` 发布消息，再空跑一次确认幂等。
3. 媒体：调用生产根目录下已钉住版本的 `image_v2_sync.py`，依次执行 plan、publish、verify。
4. 检查：对 `--check` 指定的会话做数据层和真实浏览器两层检查。

参数说明：

- `--media-scope` 的取值：
  - `pending`：所有待处理的图片、语音、附件、视频任务。
  - `conversation:<id>`：指定会话的全部历史图片、附件、语音和视频。
  - `none`：不处理媒体。
- `--include-history`：仅适用于接入受管事务的后台采集器。Violoop 0.4.3 的后台 worker 未接入，显式历史和分段历史都会在同步前被拒绝，不要改走原生 `start`。兼容版本仅在明确要求回补历史时使用，按采集器原有的连续游标追平。只传 `--max-polls N`（N≥2）也选择原采集器，表示显式分段历史，和分段工具 `catch_up.py` 兼容。不要用两轮历史采集冒充最新模式。
- `--no-collect`：只发布已有采集结果，不启动采集。

“同步到最新”以本次停写时可识别、在归档范围内的本机消息为准。默认路径在前台使用已登记的 `worker_engine`、原锁和受管事务，不启动常驻采集 API。每个分片、代次、会话表按采集库中已提交的最大 `local_id` 续读；不是全局时间戳，也不取微信此刻的最大 ID 当起点。新表从头读。按正序分批，不能跳到末尾漏掉中间批次。复核尾部只处理已知记录；不改历史 `high_id` / `scan_id`，低 ID 回填及更早修订留给显式历史模式。换代、分片变动和身份异常拒绝，不能只凭新旧库行数相近就抬高游标。

`published_latest` 不是旧历史完整性证明，媒体 `pending` 仍按已登记规则处理。核对最后轮询与停写时的序号、追平状态，以及发布检查点；再确认幂等、媒体和网页验收结果。`caught_up=false` 或未采集不是追平；若有身份待解析的源表，单独报告。采集报错或停滞时不将部分结果当作成功，不接管其他实例。

任何一步被拒绝都会停在当前阶段，并在 `validation/sync-*/stages.jsonl` 里写明原因。遇到 `reconcile_required` 时按 [fast 同步操作](fast-sync-operations.md) 处理，不绕过保护。

## 缺件台账与清理前提醒

默认 `pending` 每次都从正式待办队列重读仍在等待的任务，即使本轮消息新增为零。文件以后落到本机，需要**再执行一次同步**才会重试，不是后台监听、云端下载或删除拦截。没有匹配到文件、内容证明失败时不消耗任务；不能用时长、文件名相似或缩略图替代原件。

媒体处理通过后，`sync_all.py` 在原锁和只读快照下自动刷新 `collector/work/media-watch/`。只检查已登记的 `production_outbox` 任务，不枚举微信聊天或扫描媒体目录。台账不参与匹配和生产写入。首次盘点只建基线；以后用任务身份（复合主键、消息版本和类型）追踪，按会话与十进制消息 ID 防串。旧缺口必须有同一任务的正式回执、匹配的归档记录和文件 SHA/大小回读才能算补回，单纯不再出现在跳过清单或待办中不算。不是每轮都重验已归档的全部文件。

- 每轮报告看 `result.json → media_watch`，网页检查失败时也检查先前的 `media_watch` 阶段；没有该阶段不引用旧台账冒充本次结果。`new`、`changed`、`recovered` 分别表示首次发现、未结项状态变化、核验补回。`recent_7d_issues` 按消息时间统计近七天风险，不是发现时间。`missing` 是未见有效关联，`thumbnail` 仅缩略图级，`raw_video` 是已有可播版但原件大小与声明原画不符；分开报告。
- `retry` 是下轮常规重试的候选数，不保证一定成功。`outside_retry` 需单列：已结案的缩略图、已有可播版但缺原画、身份或声明异常等不能承诺自动补回。已经有可播版的消息，现有发布器会跳过，不会自动升级原画。没有待办的历史消息也不在本统计内；补历史需另按授权范围处理。
- 私有目录的 `待补明细.csv`、`本轮变化.csv`、`摘要.json` 按次更新。首次标记时间和精确身份在 `state.json`，不要清理或手改。每次有变化另留本轮证据 `media-changes.csv`。清单含私人标识，不上传、不进仓库。单独运行 `"$PY" sync_all.py --watch-only` 只盘点已发布的待办及关联，不启动采集、读取微信密钥或执行补档。首次建账如需带入上一轮的跳过原因，在 `--watch-only` 后附该轮 `media.evidence` 的目录名（不含路径）。校验当前水位与计划回执，过期拒绝；跳过原因仅作提示，不作为补回凭据。
- 清理前先保留源头并完成一次默认同步，核对拟清理的会话和时间范围、历史覆盖、实物和独立备份。报告只会是 `blocked`（存在风险）或 `not_certified`（无全量删除保证）；**没有报警不等于可以删源**。限定会话模式和 `none` 不刷新全局台账。

## 证明规则（只有这些能写入正式库）

| 类型 | 本机来源 | 证明 |
|---|---|---|
| 缩略图 | 消息 stem 对应的 `_t.dat` / `_t_M.dat` | 解码后像素等于消息声明的 `cdnthumbwidth/height`；若声明了 `cdnthumblength`，字节数也要相等 |
| 缩略图（`thumbnail_length`） | 同上 | 像素与声明不同时：字节数必须精确等于非零的 `cdnthumblength`，且宽高比与声明一致（`|w·H−h·W| ≤ max(W,H,w,h)`，即较大那张图 1 像素内的取整误差）。声明 0×0 没有形状可比，拒绝；宽高互换（旋转）也拒绝 |
| 大图 | `.dat`、`_h.dat`、`_M.dat`、`_h_M.dat` | MD5 和字节数等于消息声明的某一组字段（`md5+length/hdlength`、`hdmd5+hdlength`、`origmd5+…`）；或者文件位于精确 locator 且字节数等于声明的 `length`（hd 用 `hdlength`） |
| wxgf 大图 | 解密后为 `wxgf` | 先满足上一行的同一组规则，再用钉住的 ffmpeg 把每路 HEVC 单帧转成 PNG。容器内若同时有彩色和 8 位 alpha 两路，合成为 RGBA；alpha 全不透明时直接输出彩色图 |
| 附件 | `msg/file/<月份>/<标题 或 md5.ext>` | MD5 和 `totallen` 等于 appmsg 声明；ZIP 要通过 CRC 校验和解压上限。登记为不可显示的 `attachment_original` |
| 视频 | `msg/video/<月份>/<stem>.mp4`、`<stem>_raw.mp4`；stem 取 packed_info 字段 4→8 | `.mp4` 的 MD5 和字节数等于 videomsg 的 `md5`+`length`，`_raw.mp4` 等于 `rawmd5`+`rawlength`；两者都证明时取 raw。ffprobe 须为单视频轨 MP4。H.264（yuv420p/yuvj420p）+AAC 直接作为可播放的 `video_original`；其他编码（多为 HEVC）的原件登记为不可播放，再用钉住的 ffmpeg 单线程 bitexact 转成 H.264/AAC 两次，字节一致且时长相符才作为 `video_compatible` 首选播放 |
| 视频（`videomsg_locator_length`） | 同上精确路径 | 声明 `length`/`rawlength` 与文件字节数精确相等，但 MD5 不匹配或缺失（微信手动下载时重封装，字节数不变）：MD5 精确证明优先，同层内 raw 优先；probe/转码规则同上 |
| 语音 | 各 `media_N.db` 的 VoiceInfo | 按 `(Name2Id → chat_name_id, svr_id)` 走索引查询，必须恰好命中一行；SILK 包结构合法；用钉住的 `tools/silk-decoder` 解码两次，PCM 必须一致；生成 24 kHz 单声道 16 位 WAV。写入的行与 `importer.py` 的 kind 34 相同 |

V2 解密规则：

- 密钥只在内存中派生：取 `kvcomm` 目录中 `key_<code>_…` 文件的文件名（不读文件内容），与账号名计算 `md5(code+账号)[:16]`，再与 `code&255` 组合。
- AES-ECB 用系统 `libcommonCrypto`，不安装 PyCryptodome。
- 语音只复用采集器已有的钥匙串凭据，不捕获新密钥。

写入时只追加：

- 只添加像素更高、或此前缺失的版本；旧边、旧 preferred、父回执都不改。
- 已有 outbox 任务的消息按三种父状态处理（absent / waiting / parent），没有任务的历史消息也能补。
- publish 在锁内用精确的本机文件重新证明一遍，然后逐项提交媒体回执、目标回执和见证。
- 中断后用同一份 plan 加 `--recover` 续跑；不要重新 plan 去覆盖。

## 改代码怎么发布（让方法能积累）

1. 只修改技能里的 `scripts/image_v2_sync/image_v2_sync.py`，同步补 `test_image_v2_sync.py`（要包含拒绝用例），然后运行测试。
2. 用 `dry_plan.py <新 validation 目录> conversation:<id>` 对真实数据做只读演练。它只在进程内伪造“已登记”，不会写生产。
3. 发布，执行 `release.py build → freeze → preflight → upgrade --user-approved`。生产的 format-5 规则只允许 `image_v2_sync.py` 一个文件变化，其余钉住的文件必须逐字节不变。每次升级会走一次 `witnessed_transition`，并留下目标回执和代码备份。
4. 用户每次要求同步都会带上这个流程；修好的边界情况要写进测试和本文件，不要只留在某个 validation 目录里。

模块结构要点：

- 证明集中在 `prove()`（图片）及 `observe_*`（附件、视频、语音）。publish 在锁内对同一本机文件重跑同一个 `prove()`，要求内容 SHA 和 proof `kind` 都与 plan 一致。所以新增一种证明只需改 `prove()`、模块 docstring 和测试，再走 release；plan 输出的 `adds_by_proof` 会按新 kind 计数。
- plan、`dry_plan.py` 和 `release.py build` 的 evidence 目录必须直接位于 `validation/` 下，权限不能有 group/other 位（用 `mkdir -m 700` 建）。plan 要求目录里还没有 `plan.json`，build 要求目录为空。每次都新建，不复用旧目录。
- `message_type` 的低 32 位才是基础类型（49 appmsg、43 视频），高位带子类型，例如文件消息存为 `(6<<32)|49`。判断类型和做统计时都先 `& 0xFFFFFFFF`。

## Violoop 更新后的依赖漂移

`pending_publish_refused` 时先读本轮 `pending_publish.log`。遇到 `installed dependency drift` 不重试发布、不重置账本、不改旧 pins。正式入口依赖 Violoop 安装目录，不是技能仓库中的同名文件。核对安装版本和签名、调用链、消息和游标语义、原始受管写入入口与事务测试。新版兼容性不能由文件名相同或 CLI 能启动推断。

仅针对已审查的 macOS 0.4.3、原 format 5 升到 format 6：在双锁下把正式代码、原发布标记、两份哈希匹配的旧依赖和已审查的新依赖备份到 Data 卷独立私有目录。只备份代码，不复制凭据。备份目录的 `production/`、`pinned/`、`incoming/`、`media-release.json` 及按相对路径记录字节数与 SHA-256 的 `backup.json` 见 `release_support/reader_successor.py`。审核并核验备份后，用固定解释器在 `scripts/image_v2_sync/` 执行：

```sh
"$PY" -B release.py build-reader --evidence "$E" --backup "$BACKUP" --backup-sha "$REVIEWED_BACKUP_SHA"
"$PY" -B release.py freeze --evidence "$E"
"$PY" -B release.py preflight --evidence "$E" --package-sha "$PACKAGE_SHA"
```

仅在新包内容、实库只读绑定、测试、备份和本次授权均通过后，才可用同一包 `upgrade --user-approved`。升级只变更三份受管适配代码、发布标记及一次见证回执，不改 Violoop 安装目录或 HOME 初始引擎见证。核验结束记录、回执、代码和检查点后再按标准流程同步。后续普通媒体发布仍只允许 `image_v2_sync.py` 变化；再次上游换版需另行审核，不能重放本次过渡。

## 检查网页是否与源一致

两个检查都经过 8876 服务（`/api/messages`、文件 URL 和页面），所以检查前要确认服务在运行。检查是 `sync_all.py` 的最后一步：检查报 problems 时，前面的发布和媒体已经提交（见 `stages.jsonl`），修好后用 `--no-collect` 重跑即可，不用重新采集。

- `check_conversation.py <id>`：对比采集源（当前代次）、正式库和 `/api/messages` 的全部分页。核对每条消息的 server_id、类型、时间和正文；逐个文件 HTTP 取回，校验 SHA 和大小，图片做完整解码。列出没有可用媒体的图片、语音和附件。
- `check_page.cjs <id>`：用一次性 headless Chrome 打开 `http://127.0.0.1:8876/#/c/<id>`（只允许访问 127.0.0.1）。逐项检查：
  - 加载全部历史，每条消息都要渲染且只渲染一次；
  - 文本气泡与 API 内容一致；
  - 气泡图片是期望的预览版本，并按其像素解码；
  - HD 标记；
  - 灯箱加载最大版本；
  - 语音：通过 hook `HTMLMediaElement.play` 确认时钟前进（播放器是不在 DOM 中的 `new Audio()`）；
  - 附件有下载链接。
- 发现不一致时先定位层级（源 / 正式库 / API / 渲染），修代码和测试，再重新发布、重新检查，直到两层检查都没有 problems。

## 已遇到并修复的边界

- WeChat 会把 `.dat` 和 `_h.dat` 硬链接到同一份文件（同 stem 变体间硬链接始终允许）。微信还会把**相同内容跨会话去重成同一 inode**（另一会话目录下出现不同 stem 的链接）：2026-12-11 起按证明等级区分——解密后全文 MD5 绑定消息自身声明的证明（`declared` / `declared_container`）收编并在 proof 里记 `shared_inode`，内容相同的消息共享同一份 SHA 寻址资产（即硬链接所表达的关联）；`locator_length`、`thumbnail*` 这类不含全文 MD5 的证明对跨链接 inode 仍然拒绝（ skipped 里可见 `foreign_hardlink_<kind>`）。publish 仍在锁内重证同一文件的 cipher SHA，跨侧改动会响铃失败而不是污染档案。
- `_M.dat` / `_t_M.dat` 是明文 JPEG，不是 V2。
- 有些 wxgf 的 MD5 与声明不符，但精确 locator 下的字节数与声明一致，按 `locator_length` 处理。
- 灰度 HEVC 实际是彩色加 alpha 两路，需要分开解码再合成。
- 附件和语音是旧消息，没有 outbox 任务，所以原来的 media-links 流程处理不到它们。
- 网页里的语音播放器不在 DOM 中，检查时要 hook play。
- 视频原来不在这条流程里，网页一直显示“归档未关联视频本体”。视频文件名不是内容 MD5，要从 packed_info 字段 4 的子字段 8 取 stem。本机常见 HEVC，浏览器不能稳定播放，需要转码副本；已有可播放 MP4 的消息不再追加。
- 视频检查：`check_conversation.py` 只把“首选且可显示的 MP4”算作视频可用；`check_page.cjs` 要求气泡使用该 MP4，并实际播放最近一个视频（静音），要求时钟前进且有画面尺寸。

- 微信本机保存的 CDN 缩略图常与 `cdnthumbwidth/height` 声明的像素不同（例如声明 488×469，实际 218×210；或声明 120×45，实际 240×92），但字节数与 `cdnthumblength` 完全一致。原规则把它们全拒了，网页显示“未关联”。现在按 `thumbnail_length` 证明（字节精确 + 宽高比一致）。2026-12-11 首次放行时 pending 范围补了 582 张。
- 用户在微信里手动补下载老视频后：pending 只扫 outbox 等待任务，历史消息要用 `conversation:<id>` 范围重证。手动下载的 mp4 常是重封装文件（字节数与声明一致、MD5 不同）或声明缺 MD5，`videomsg_locator_length` 收编；字节数不符的仍是压缩版/不完整，拒绝。2026-12-11 首次放行收编 102 条。
- `production_outbox` 不覆盖的历史媒体比预想多：一个大群 conversation 范围一次补了 17,407 项。排查“网页里少了媒体”时先跑该会话的 conversation 范围 plan，不要只看 pending。
- plan 对「已有可播视频链接」的消息不再做无效双转码：disp 批量修正后这类消息可达数百条，旧逻辑会逐条转码再按 no_gain 丢弃（18k 消息的群 plan 超 40 分钟跑不完）。现在先用与 adds 判定相同的 `playable_video(base)` 谓词提前跳过（产出与旧逻辑一致，2026-12-12 release）；该群 plan 降到约 17 分钟。
- 已注册资产的 `displayable` 可能是历史保守判定（同 SHA、同尺寸，ffprobe 实测 H.264/AAC 可播却登记 0）。plan 撞 `registered asset conflict` 时先诊断元数据哪一项漂移；仅 disp 0→1 且实测兼容的，用生产 writable 通道在锁内修正并留证，不要放宽 require。2026-12-11 已按此批量修正：全库 1,083 个 disp=0 视频资产中 747 个实测 H.264/yuv420p+AAC 可播并修正（证据 `validation/asset-disp-fix-20261211-4/`），336 个 HEVC/mpeg4 实测不可播维持 disp=0。token 只读 receipts，该修正不影响 checkpoint。
- 发布期间禁止并行重读流量：`all-current-messages.sqlite3` 是 rollback journal（非 WAL），写连接 timeout=0，check_conversation 的长读事务或 check_page 的高并发 API 拉取都会让 publish 的 commit 立刻 `database is locked`。中断后 sync_all 的 media_resume 会用同一 plan --recover 自动完成，不要重 plan。
- sync_all 的 collect 前置会拒绝存在 `stop.request` 的状态。采集器正常停止后该文件会残留（`start()` 自己会 unlink 它）：先用 status 佐证进程已停、无错误、锁空闲、文件 mtime 与 stopped_at 一致，确认是已兑现的停止请求后删除再跑；不是绕 guard，是清除已消费的指令。
- check_page 对群聊的文本对比要剥 `sender:\n` 前缀；超大群（约 1.7 万条以上）全量渲染需要比 400 次更多的滚动轮次；偶发图片加载失败（两次运行失败消息不同、文件 HTTP 完好）是并发噪声，页面内复验后降级为 transient，不算 problem。
- check_page 的图片像素对比必须感知 EXIF orientation：Chrome 默认按 EXIF 旋转显示，`naturalWidth/Height` 会报告交换后的宽高（orientation 5–8）；数据层（PIL，不旋转）与文件本身是对的。修复为：像素不符时抓取同一份 `/media/<sha>` 解析 JPEG EXIF，仅当 orientation ∈ 5–8 且宽高互换匹配才接受（单独计 `exif_rotated`），其余仍报 problem。lightbox 大图比较同理。
- check_page 在长会话渲染时气泡可能被时间线卸载：快照里见过的元素在后续 evaluate 时可能已不在 DOM（`scrollIntoView` 报 null）。修复为 evaluate 内先判空返回 null：图片走既有 `_recheck` 复验通道，语音/视频记 `skipped_detached` 后跳过，不让一次性竞态中断整轮检查。
- check_page 对 40 万条级超大群不可行（数据层需逐文件 HTTP 取回、页面层滚动轮次远超上限）；`--check` 选近期活跃、数千条级的会话即可覆盖两层，不代表全库逐会话复验。
- 同步后要把仍未关联的媒体列给用户手动处理时，用 `unresolved_report.py <本轮 media 目录>/skipped.jsonl <本轮 sync 目录>`，生成逐条和按会话汇总两份 CSV（UTF-8 BOM，Excel 可直接打开）。CSV 含私人会话名，只放在 validation 下。

## 图片质量层级与“缩略图级”口径

归档 role 的质量语义：`hd_variant` = 已证明的原图/高清；`decoded_variant_unproven_original`、`image_variant_original_not_asserted` = 可显示且常大于缩略图、但未证明为原图；`thumbnail` = 缩略图；`v2_encrypted_original`/`v2_wxgf_container` 不可显示。判断一条图片“只有缩略图”必须按像素比较（最大可显示变体的像素是否等于缩略图），**不能按“没有 hd_variant”统计**——那会把有更大可显示变体的图片误报成缩略图级（某 1.5k 图的会话曾因此误报 1,516 张，按像素口径实际 801 张）。`check_conversation.py` 输出的 `images_with_large` / `images_thumbnail_only` 就是像素口径，直接引用它，不自造指标。

## 群聊未读媒体检查

这是独立观察器，不是同步或下载服务。每次先取得当前账号的未读媒体元数据读取授权，使用本机已核准的固定 `$PY`，从技能目录执行：

```sh
"$PY" -I -B scripts/image_v2_sync/unread_media.py --read-unread --probe-ui
"$PY" -I -B scripts/image_v2_sync/unread_media.py --read-unread --watch 300 --local-list
```

只处理可核对的数字 ID 群聊，不查公众号、通知和个人聊天。依赖正式目录已验证的发布版本与原采集器的凭据引用。会话、原生消息查询均为只读；只按本轮冻结的离散 ID 查已登记普通消息库，不读取正文。未读数与逐条清单不一致、来源身份冲突或没有精确定位的项目单独计数。文件只查元数据，不解密、不证明画质或可播性。没有新建服务、输出文件或守护进程。运行结束不保留清单。

读取凭据前先确认唯一微信进程实际打开目标账号的会话数据库，观察期间复核进程和会话库代次。进程退出、账号绑定失效或库重建返回 4，停止而不重连；安全提示由用户本人处理。不要在登录界面拿旧数据库判定实时未读。

默认只输出汇总。`unread` 只跟踪本轮冻结时有缺件的群：`remaining_ids`、`removed_ids`、`new_ids`、`unknown_ids` 分别代表仍在、已离开、新进入以及无法确认的未读记录。新增可能抵消未读计数下降；只有可核实的零计数、空首条标识和空清单才计入 `cleared_groups`，群消失或明细冲突不算清零。未读清零不代表本机实际打开，更不代表媒体已下载。

`--local-list` 仅限交互式本机终端显示采集库的群名和最近缺件时间，名称可能滞后，不得用作导航凭据。先启动观察再打开群聊，这样清除未读后仍能跟踪已冻结的文件。`--watch` 最长 900 秒，每两秒查看文件变化，新增稳定候选不等于原件。不能用此工具代替生产同步。

`--probe-ui` 只检测控件，不切换。只有用户允许打开目标群、可能清除其未读时才用 `--try-one` 替代该参数：先观察 20 秒，再验证本机微信进程和未读记录，最多按一次唯一匹配完整群 ID 的可见 AX 行，不点菜单“下一个未读”、不搜索输入、不发消息、不按坐标。找不到可验证的列表或行就停止；有动作时至少再观察 20 秒。退出码 2 表示导航不可用，3 表示动作结果未确认或失败，不自动重试。没有单条验证结果时不启用批量导航。修订时用 `"$PY" -I -B scripts/image_v2_sync/test_unread_media.py` 跑合成测试。

## 无法从本机恢复的情况

本机只有缩略图（微信没下载过大图）、`msg/video` 下没有该视频（微信没下载过），或者 VoiceInfo 中没有对应行时，如实报告“本机没有”，不要放大缩略图冒充原图，也不要按时长去猜配。
