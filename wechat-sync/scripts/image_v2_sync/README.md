# image_v2_sync：同步消息并关联本机媒体

完整规则、证明方式和排障记录见 [../../references/local-media-sync.md](../../references/local-media-sync.md)。

| 文件 | 用途 |
|---|---|
| `sync_all.py` | 一次同步的入口：默认收最新，`--include-history` 才补历史 → 确认停写 → 发布 → 幂等 → 媒体 → 检查 |
| `export_published.py` / `published_export/` | [独立限定导出](../../references/published-export.md)：预检 → Markdown、JSONL、静态 HTML 和可选已关联媒体 → 核验，不触发同步 |
| `export_collections.py` / `collection_export/` | [独立备份导出](../../references/collection-export.md)：收藏逐条 Markdown、表情分类、本人朋友圈，先检查结构，媒体仅限已审核清单 |
| `prepare_stickers.py` / `test_prepare_stickers.py` | [离线表情原件](../../references/collection-export.md#离线表情原件)：按已选分类核对散图或完整明文专辑，生成增量清单和新选区，不发布 |
| `collection_site.py` / `check_collection_site.cjs` | [汇总资料页](../../references/collection-export.md#本机汇总资料页)：只读私有离线包、127.0.0.1:8877 及浏览器逐页核验 |
| `test_export_published.py` / `test_export_collections.py` / `test_export_page.cjs` | 合成档案、备份、只读适配器及断网 Chrome 测试 |
| `media_watch.py` | 同步后自动登记缺件、缩略图和原画风险，按任务与回执核验补回；`sync_all.py --watch-only` 只盘点，不采集或补文件 |
| `test_media_watch.py` | 离线测试迟到文件、跨会话隔离、错误映射、失败留单和无消息更新时的重试 |
| `latest_messages.py` | 用原采集器的受管事务按各表已提交的尾部增量读取，不推进历史游标；跳过无 server_id 的行；良性换代后沿用同一文件旧 generation 的尾部作游标 |
| `regenerate.py` | 重启导致的良性来源换代：证明同一文件 → 只登记新 generation → 调用钉住的 `reattach-generation` |
| `test_sync_all.py` | 模拟采集器和时钟，验证追平、显式分段、停滞和停写校验 |
| `image_v2_sync.py` | 生产媒体模块的源码，覆盖图片/大图（V2 内存解密）、附件、语音和视频。生产执行的是 `/Volumes/Data/wechat-sync/` 下的钉住副本 |
| `release.py` | 普通媒体升级只允许 `image_v2_sync.py` 变化；独立的 `build-reader` 用于已审核的 [Violoop 读取器升级](../../references/local-media-sync.md#violoop-更新后的依赖漂移)（format 5 → 6） |
| `test_reader_successor.py` | 用合成目录验证新旧版本、依赖、见证、文件清单和普通媒体升级边界 |
| `test_image_v2_sync.py` | 合成测试，覆盖接受和拒绝两类用例；改模块后必须跑 |
| `dry_plan.py` | 对真实数据做只读 plan 演练，只在进程内伪造登记 |
| `check_conversation.py` | 数据层检查：源 vs 正式库 vs API，并逐个文件校验 HTTP SHA 和解码 |
| `unresolved_report.py` | 把本轮 media plan 仍未关联的消息导出成 CSV（逐条 + 按会话汇总），供用户在微信里手动下载 |
| `check_page.cjs` | 页面检查：用 headless Chrome 真实渲染并对照 API |
| `unread_media.py` / `unread_groups_ax.swift` | 单次群聊未读媒体缺口检查、冻结后跟踪；可选仅精确匹配的一个群聊导航，见[使用边界](../../references/local-media-sync.md#群聊未读媒体检查) |
| `release_support/` | 发布用的 `witnessed_transition.py`、`install_primitives.py` |

固定 Python：`/Users/sun/Library/Application Support/violoop/pc/runtime/python/venv/bin/python3`。
