# 从指定备份导出收藏、表情和本人朋友圈

这是独立的本机只读工具。只接受用户逐次指定的、已可读取且停写的本人 SQLite 备份，不连接微信，不解密、不扫账号或缓存、不联网、不改变正式库、8876 或同步流程。聊天记录用[正式库限定导出](published-export.md)。本入口只在合成结构上验证过，不能据此推断本机存在这些备份，也不能把本地朋友圈缓存当完整历史。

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

默认只导出记录和资源状态，不读附件。可以先导出无附件版本，从私有索引核对 `source_id` 和 `media.slots`。如已有明确的文件映射和本次批准，在备份根准备私有 `export-media.json`（0600），资源是其 `resources/` 下直接普通文件。以下是格式示意，不能直接使用：

```json
{"version":1,"kind":"favorites","group":"","owner":"<本人UID>","items":[
  {"id":"<source_id>","slot":1,"path":"resources/example.png","size":123,"sha256":"<文件SHA256>"}
]}
```

- `group` 仅表情填写本次分类；其他类别填空串。`id` 始终是字符串（收藏本地 ID、表情 MD5 或动态 ID）。`slot` 是从 1 开始的资源位置：收藏按子项深度优先、表情只有一个、动态按媒体列表顺序。
- 将审核过的清单 SHA-256 用 `--media-sha256 <摘要>` 同时传给 `plan` 和 `export`，不要只给后者。拒绝范围外条目、重复槽位、链接、跨卷、无内容摘要或不匹配的文件。每项核对源声明的 MD5、清单字节数与 SHA-256，单文件最多 512 MiB；文件按 SHA 去重。没有内容摘要的项只列缺口，不能用文件名、URL 哈希或缩略图代替原件。
- 图片使用固定运行时现有 Pillow，逐帧验证 GIF/WebP 等并保留原字节。MP4 用已安装的本地 ffprobe 核验视频轨，H.264 兼容版可在页内播放；其余仅下载，不转码。普通附件、音频仅保存原件，未验证语音播放。已证明的 UTF-8 笔记 HTML 仅提取正文（单份 1 MiB 内），不把原 HTML、脚本和外部图片写入包。未提供原始资源的记录不代表已恢复。
- 结构和媒体检查均不需要提供密码或密钥，不自动安装依赖。不要根据本说明自行批量寻找媒体或导出全账号备份。

## 离线测试

从技能目录，沿用上面的固定 Python。在已挂载的 Data 私有临时目录中只用合成夹具。浏览器项使用已有 Node、Chrome 和 ffmpeg：

```sh
export TEST_OUTPUT=/Volumes/Data/wechat-sync/collector/work/tmp
export TMPDIR="$TEST_OUTPUT" SQLITE_TMPDIR="$TEST_OUTPUT"
CHECK_OFFLINE_BROWSER=1 "$PY" -IB scripts/image_v2_sync/test_export_collections.py -v
```

共享了聊天归档的静态阅读器和交付校验；修改时也跑[聊天导出回归](published-export.md#合成回归)。
