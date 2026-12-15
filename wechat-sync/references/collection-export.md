# 从指定备份导出收藏、表情和本人朋友圈

这是独立的本机只读工具。只接受用户逐次指定的、已可读取且停写的本人 SQLite 备份，不连接微信，不解密、不扫账号或缓存、不联网、不改变正式库、8876 或同步流程。聊天记录用[正式库限定导出](published-export.md)。已核对本机指定副本的实际结构；每份新备份仍需独立检查，不能把本地朋友圈缓存当完整历史。

## 先确认来源和范围

- 核对 Data 挂载和正式目录的 README、AGENTS。备份根必须是 `/Volumes/Data/` 下、正式目录**之外**的私有目录（0700、本人所有）。不接收微信原库、`db_storage`、链接或任意路径重定向。只打开下面明确选择的一个库；WAL 库要有一致的 DB、WAL、SHM，缺件时改用已核实的完整逻辑快照，不删 WAL。
- **先获指定库结构检查许可**，运行 `inspect`，不查任何业务行。不匹配就停，不自动搜索别的文件。检查通过不代表有权读取正文。实际计划和导出另需明确本次授权的账号、日期或 ID、媒体范围。本人 UID 必须匹配正式阅读器绑定；收藏和表情表不能自行证明备份归属，仍须由本人确认。
- 只在技能目录运行以下示例。先把占位符换成已确认的参数，输出中的摘要不作为后续其他任务的授权。

```sh
PY='/Users/sun/Library/Application Support/violoop/pc/runtime/python/venv/bin/python3'
ENTRY=scripts/image_v2_sync/export_collections.py
set -- --backup '/Volumes/Data/<备份根>' --kind favorites
"$PY" -IB "$ENTRY" inspect "$@"

# 确认结构和授权后，选择一段时间（含开始，不含结束，默认本机时区）。
set -- "$@" --schema '<schema_sha256>' --owner '<本人UID>' --since 2026-01-01 --until 2026-02-01
"$PY" -IB "$ENTRY" plan "$@"

# 检查数量、解析提示、媒体状态和空间预算后，原样复用选区。
"$PY" -IB "$ENTRY" export "$@" --expect '<plan_sha256>'
"$PY" -IB "$ENTRY" verify --job '<job>' --expect '<manifest_sha256>'
```

| 类别 | 检查时的参数和库 | 内容范围 |
|---|---|---|
| 收藏 | `--kind favorites` → `favorite/favorite.db`，`fav_db_item` | 按更新时间段或重复 `--id <local_id>` 选择，可叠加 `--type`。排除删除标记。文本、笔记、链接、聊天合集等逐条写 `item-N.md`。链接只保留地址主体，不抓文章。 |
| 表情 | `--kind stickers --group favorites` → `emoticon/emoticon.db` | 也可选 `custom` 或 `package:<专辑ID>`。检查和导出使用同一分类，不加时间、条目 ID 或类型。按收藏/自定义顺序表或未移除专辑的排序字段导出，不把用过的表情算收藏。 |
| 本人朋友圈 | `--kind moments` → `sns/sns.db`，`SnsTimeLine` | 按发布时间段或重复 `--id <无符号动态ID>`。日期在 XML 内：若只给时间段，需获准检查本人缓存行来判断日期；仅授权离散 ID 时务必传 ID。要求数据库作者、XML 作者及动态 ID 一致；不读其他作者的动态，不导出评论、点赞和精确位置。 |

`--query` 是可选的数据库可读文本匹配，不查附件正文。单批上限 10,000 项、约 32 MiB 索引正文；超限须缩小范围。预检、导出都会按条件读取同一选区；任何摘要变化重新确认。零命中或校验失败不交付空包。结果为 `/Volumes/Data/wechat-sync/exports/<job>/` 下的**明文私有包**。保留整个目录：双击 `index.html` 进入离线检索页，`index.json` 保存选中条目与来源 ID，`resource-report.jsonl` 对应附件位置。不要上传或直接写入 Vault。单独保存清单 SHA 用于核验。

## 有已授权的本地附件时

默认只导出记录和资源状态，不读附件。可以先导出无附件版本，从私有索引核对 `source_id` 和 `media.slots`。如已有明确的文件映射和本次批准，在备份根准备私有 `export-media.json`（0600），资源是其 `resources/` 下直接普通文件。汇总多个分类时，每个分类各用一份 `export-media-<该清单的SHA256>.json`，在各自选区指定对应摘要。优先读取精确摘要文件；仅在它不存在时兼容单清单，仍严格校验整份摘要和所属分类。保留原始备份，不覆盖旧清单。以下是格式示意，不能直接使用：

```json
{"version":1,"kind":"favorites","group":"","owner":"<本人UID>","items":[
  {"id":"<source_id>","slot":1,"path":"resources/example.png","size":123,"sha256":"<文件SHA256>"}
]}
```

- `group` 仅表情填写本次分类；其他类别填空串。`id` 始终是字符串（收藏本地 ID、表情 MD5 或动态 ID）。`slot` 是从 1 开始的资源位置：收藏按子项深度优先、表情只有一个、动态按媒体列表顺序。
- 将审核过的清单 SHA-256 用 `--media-sha256 <摘要>` 同时传给 `plan` 和 `export`，不要只给后者。拒绝范围外条目、重复槽位、链接、跨卷、无内容摘要或不匹配的文件。每项核对源声明的 MD5、清单字节数与 SHA-256，单文件最多 512 MiB；文件按 SHA 去重。没有内容摘要的项只列缺口，不能用文件名、URL 哈希或缩略图代替原件。
- 图片使用固定运行时现有 Pillow，逐帧验证 GIF/WebP 等并保留原字节。MP4 用已安装的本地 ffprobe 核验视频轨，H.264 兼容版可在页内播放；其余仅下载，不转码。普通附件、音频仅保存原件，未验证语音播放。已证明的 UTF-8 笔记 HTML 仅提取正文（单份 1 MiB 内），不把原 HTML、脚本和外部图片写入包。未提供原始资源的记录不代表已恢复。
- 结构和媒体检查均不需要提供密码或密钥，不自动安装依赖。不要根据本说明自行批量寻找媒体或导出全账号备份。
- 若已批准从现有聊天归档补收藏原件，先以本次选区冻结收藏 ID、槽位、源会话 ID、消息 ID、内容 MD5 和非零长度，按清单摘要限定查找。仅复用已发布、身份唯一、消息快照及关联均吻合的原件；复核角色、字节数、MD5、归档 SHA-256 和复制回读结果。不要读无关会话、拿封面或转码派生文件替代原件。表情文件名、专辑偏移量只提供定位线索，未解码或未核实正文摘要的缓存不放入网页。

## 离线表情原件

已有微信等正常导出的**可读文件**时，用 `prepare_stickers.py` 批量接入。它不访问微信目录、进程、钥匙串或网络。定位到原始缓存不等于取得可读原件；不可识别的缓存、缩略图、截图、重编码图片或摘要不符的文件不能充当原图。保留密文时只在当次明确授权、逐项冻结并核对 SHA 后隔离留存，不放入网页。

1. 确认当前账号、指定备份和本次批准的表情分类。沿用下节的私有 `collection-request.json` 格式，保留已有媒体摘要。选择独立的 Data 私有目录，将本次授权文件及 `sticker-files.json` 放在同一层；不接受目录递归、链接或外部路径。下例文件名、专辑 ID 仅作示意：

```json
{"version":1,"groups":[
  {"group":"favorites","images":["a.gif","b.webp"]},
  {"group":"package:album_id","album":"album.pack"}
]}
```

2. 每类只出现一次，`images` 是精确列出的 GIF、WebP、PNG、JPEG 原件，按文件内容而非文件名匹配。`album` 只用于无关键词过滤的完整明文专辑，按备份成员偏移和长度切分，要求连续、无重叠、无尾字节且所有成员均能验证。每批输入合计不超过 128 MiB。检查每个原件的 MD5、全帧解码和 SHA-256；整组不符即停止，不能跳过错误成员。
3. 在技能目录使用已绑定的 Python。先检查 `added`、`already_present` 和字节预算。获得本次写入许可后按同一选区和摘要准备；不会改旧文件或切换当前资料页。

```sh
STICKERS=scripts/image_v2_sync/prepare_stickers.py
"$PY" -IB "$STICKERS" plan --request "$REQUEST" --inputs "$INPUTS"
"$PY" -IB "$STICKERS" prepare --request "$REQUEST" --inputs "$INPUTS" --expect "$PLAN_SHA"
```

`prepared_not_published` 仅表示已将可读原件和分组清单追加到备份，返回新选区路径。用新选区单独执行下节的资料页预检、生成和核验，确认原有内容与媒体保留、真实图片可解码才切换。合成测试：沿用末节目录变量，执行 `CHECK_OFFLINE_BROWSER=1 "$PY" -IB scripts/image_v2_sync/test_prepare_stickers.py -v`。

## 本机汇总资料页

资料页与聊天页分离。只在这台 Mac 从 `http://127.0.0.1:8876/` 的侧栏进入，或访问 `http://127.0.0.1:8877/`（`#favorites`、`#stickers`、`#moments`）。离线可直接双击对应 `exports/<job>/index.html`，须保留同目录资源。聊天页的局域网入口不提供资料文件。不要把 `entries.js`、选区文件、数据库或媒体放入前端 dist、版本库或日志。

汇总工具只处理明确指定的同一备份。先按上文逐组 inspect；每组的 `schema_sha256` 与分类、专辑 ID 有关。选区存放于本次 Data 正式根 `validation/<本次任务>/collection-request.json`，目录 0700、文件 0600。示意如下，每个分类需一份实际确认的选区；不能将历史选区当作新的授权。

```json
{"backup":"/Volumes/Data/<独立备份>","selections":[
  {"scope":{"kind":"favorites","owner":"<本人UID>","since":100,"until":200},"schema_sha256":"<收藏结构摘要>"},
  {"scope":{"kind":"stickers","owner":"<本人UID>","group":"favorites"},"schema_sha256":"<收藏表情结构摘要>"},
  {"scope":{"kind":"moments","owner":"<本人UID>","ids":["<动态ID>"]},"schema_sha256":"<朋友圈结构摘要>"}
]}
```

`since`、`until` 是 Unix 秒。表情分类可增加自定义、逐个已选专辑，零成员分类仍保留分类名。仅授权范围内的附件可按上文传 `media_sha256`。未附图片的表情展示名称、序号及短标识，不把占位卡片计作恢复。分词器不可用时仍可直接搜索投影出来的可读文本，搜索不依赖收藏全文索引。

在技能目录用同一固定 Python 运行：

```sh
SITE=scripts/image_v2_sync/collection_site.py
"$PY" -IB "$SITE" plan --request "$REQUEST"
"$PY" -IB "$SITE" build --request "$REQUEST" --expect "$PLAN_SHA"
"$PY" -IB "$SITE" verify --job "$JOB" --expect "$MANIFEST_SHA"
"$PY" -IB "$SITE" serve --job "$JOB" --expect "$MANIFEST_SHA"
```

`serve` 仅监听本机回环地址，前台运行，Ctrl-C 停止，不安装自启。先确认端口未被占用。可手动用 `serve-current` 启动已验收的资料包：它只接受私有 `runtime/collection-site.json` 中的 `job`、`manifest_sha256` 两个字段，先核验文件再启动，不会选取最新目录或自动更新。切换包时保留原包和指针备份，独立验收后再更换。聊天页的启动/重启授权不因此改变。

聊天页与资料页是两份数据。类型 47 / 11000 的消息入库，不表示已附表情图片。本机聊天卡片可以通过 `#stickers/item/<完整引用>[/<专辑引用>]` 定位；引用由完整内容标识生成，专辑标识单独核对，不能用显示的 12 位短码猜配。只有目录说明但没有可验证文件时如实显示缺图。聊天后端加载本机表情适配器后，仅回环请求可用资料包中内容摘要、长度、SHA-256 都一致的原件；不写聊天归档、不用封面替代、不从消息发起远端请求。换资料包只需重新验证指针；更新聊天后端仍需另行批准重启 8876。

用“本地媒体筛选”查看已附原件、可看图片、可播放视频、可下载附件或缺件。可直接访问 `http://127.0.0.1:8877/#favorites/media`，统计按条目而非文件；部分恢复的条目仍提示缺少哪些原件。媒体支持单段字节范围读取，未核验内容不提供下载。

真实浏览器验收：`node scripts/image_v2_sync/check_collection_site.cjs "$JOB" "$MANIFEST_SHA"`，要求现有两个服务都在运行。使用 Data 上临时 Chrome 配置，拦截聊天 API 和聊天媒体请求，核对入口、全部分页、筛选、搜索、窄屏及离线打开。逐个核对图片解码、视频静音播放时钟和附件下载 SHA-256；下载仅用于临时验收，不打开附件，结束后清理。输出计数不输出正文，另核对选区与副本、HTTP 全文件 SHA、MIME、HEAD、206 和 416。

## 离线测试

从技能目录，沿用上面的固定 Python。在已挂载的 Data 私有临时目录中只用合成夹具。浏览器项使用已有 Node、Chrome 和 ffmpeg：

```sh
export TEST_OUTPUT=/Volumes/Data/wechat-sync/collector/work/tmp
export TMPDIR="$TEST_OUTPUT" SQLITE_TMPDIR="$TEST_OUTPUT"
CHECK_OFFLINE_BROWSER=1 "$PY" -IB scripts/image_v2_sync/test_export_collections.py -v
```

共享了聊天归档的静态阅读器和交付校验；修改时也跑[聊天导出回归](published-export.md#合成回归)。
