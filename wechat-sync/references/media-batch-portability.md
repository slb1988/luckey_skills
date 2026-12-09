# 媒体批次恢复、性能与迁移

本页记录流程经验，不是生产完成证明；下列历史观察来自主会话给定范围，技能维护没有连接生产 DB 或重跑 HTTP。任何进行中任务须由主会话检查持久结果与 PID 终态。统计不应被用于授权未来范围。

## 必须保持的运行协议

- 写入串行：采集停止后再发布/媒体导入；锁顺序严格 `runtime/update.lock -> HOME worker.lock`。Data 挂载缺失立即停止，不创建假挂载路径、不回退内盘。HOME worker/witness 是跨设备例外，须单独检查真实路径、owner、权限、硬链接及符号链接，不把 Data 设备检查机械用于 HOME。
- 长任务保留 receipt、PID/进程身份、阶段 flush、终态与 recover 入口。会话超时、session 丢失、终端退出或锁存在不证明未提交；先核对持久状态，不重新发起整批。
- DB 短读，避免 HTTP/验收代理在生产 batch 期间长事务扫描。`database is locked` 不构成删锁、切 WAL、换 runtime、停未知进程的理由。
- media 已 COMMIT 而 target receipt 落后、pending PREPARE 时，按原不可变 package SHA 和 `--recover` 协议续跑。先确认原 writer 终态；不得重新 freeze、重放已完成 upgrade、刷新 pins、回滚覆盖已提交资产。不要将“新媒体使旧基线失效，应重建基线”的一般建议用于正在恢复的已冻结 saga。
- 正常增量只验证 receipt/checkpoint、实际变化范围与未漂移输入；禁止每轮全库 hash、genesis、备份、重复解码和全媒体扫描。首次基线/受审修复与日常成本分开报告。最新同步和历史补读需独立队列与权限边界，目前未完全实现，不能宣称已自动分离。
- 553 个 receipt、552039 个事件仅扫描一次仍不够快；目标直取/索引化验证仍待优化。缓存只在同一持锁 session 内有效，检查 inode/size/time，外部漂移 fail closed。

## 媒体身份与 HTTP 语义

- packed 图片 3.4 / 视频 4.8 只是 locator，不是内容 identity。身份必须精确绑定 canonical/native、snapshot、receipt 与资产 SHA。文件用 appmsg/md5 的真实证据；不能用 filekey 猜拼文件路径。
- 可显示不是原图。JPEG/PNG 保留真实 thumbnail 或 decoded_variant_unproven_original 角色；所有变体可下载但不虚报原图。wxgf/密文隔离保留，不冒充可显示图片。
- 内容地址文件落盘路径不等于 HTTP URL。已观察到带扩展名 URL 全 404，而 `/media/<sha>` HEAD 成功；先核实路由，不为此升级/重启服务。
- PDF、ZIP、BIN 的 `application/octet-stream` + `Content-Disposition: attachment` 是正常下载契约，不强求 inline/PDF MIME。
- HEAD 成功不能替代完整 GET SHA。验收依次分开报告 DB 映射、全部目标资产 SHA/字节、HEAD/MIME/Range、真实 UI 播放/下载。HTTP 工具不打开消息 API，不读取 DB，不触发恢复/重启。
- kvcomm 等敏感索引仅当次、限定清单授权；技能不保存材料，不读取 Keychain 内容，不把一次批准变成永久允许。迁移到新机器应由用户通过系统 Keychain/安全存储重新绑定凭据引用；不得复制密钥、token、凭据数据库或授权文件。

## 本轮事实快照（不是后续状态）

- 语音已提交 6604；真实 603.968 秒，首资产约 339 秒，不能称性能达标。
- 图片目标 34175 可显示，其中 27809 为 thumbnail，不能称原图恢复。生产进度1000后发生 database locked；当时 media 已提交 1041、target 1040，pending PREPARE。主会话于 2026-12-09 核实原 SHA recover 后 batch exit0、34175 committed/conflicts0，accept exit0、38683 unique_files、missing0、http_verified=true；真实 UI 未验证。恢复 batch 约1736秒，自动验收约571秒，不能承诺日常增量已足够快。
- 视频/文件 1070 mapping committed、1795 assets；原带扩展名 URL 404，实际无后缀路由 1795 HEAD 200。主会话于 2026-12-09 运行 HTTP-only v3，1795/1795 完整 GET SHA/大小/MIME/HEAD/Range 全通过，合计5198265984字节、failed0；未连接数据库、未写生产，真实浏览器播放未验证。
- 这些计数只解释故障与验收差异，不是通用脚本的硬编码输入。私人清单及原业务 SHA 不进入技能。

## 实际代码归档与迁移步骤

1. 新代码包为 `scripts/media_portable_v1/`。`source-closure.json` 记录每份原代码 SHA、脱敏后 SHA、来源相对路径和静态 import 依赖。图片实际 CODE-SEAL 的代码成员已逐项核对后复制；数据成员全部排除。不是只把硬编码生产入口套一层 wrapper。
2. `frozen/images/` 保存 finish_images/image_batch 及其真实 release 代码闭包；`voice-prep/` 保存准备算法；`voice-fixed/` 保存修正后的 Batch/SessionLedger/inventory 闭包；`video/` 保存 v2 orchestration/source guard；`http/` 保存 v3 HTTP-only 原算法。`.py.txt` / `.js.txt` 明确是不可执行参考，账号/HOME/业务 SHA 已替换，原 seal 对脱敏结果不再有效。
3. 可直接通用运行的只有 README 列出的 preflight、HTTP 工具与离线测试/完整性检查。生产移植必须独立代码审查、参数化剩余路径与数量、目标环境合成测试、账号/schema/代际审核、新授权与新 release 绑定；正在恢复的旧生产批次绝不能用迁移后的代码。
4. root、mount、Python、account、runtime、worker/witness 与 HTTP origin 由显式参数提供；参数化不等于可安全跳过挂载/锁/身份/权限验证。preflight 只检查文件系统绑定，不打开 DB，不读取密钥，不授予生产执行权。
5. 保持原生产路径不变。此次没有移动/删除旧脚本、改生产 pins、修改 DB、重启服务或改变当前进程依赖。生产旧路径尚未删除，待所有 writer 终态、引用盘点与独立迁移验收后再另行审批。

### 有意缺失与残余绑定

- 不打包 validation 私人 manifest、CODE-SEAL 业务数据成员、package/old-release/prepared-inputs、grant、ledger、receipt 实例、数据库、媒体、缓存或 Keychain 内容。源代码 SHA 索引不是业务授权。
- 图片闭包的静态外部模块包括 PIL，以及既有技能的 cipher_reader/sync_engine；视频 v2 依赖当时安装的 production candidate/importer/voice_batch/media_lifecycle。图片/语音参考副本提供相应算法，但不能冒称与视频当时 installed pins 一致。动态 import/字符串文件列表还须独立审查；静态闭包不证明部署闭包或业务可运行。
- 旧代码仍有 `/Volumes/Data`、冻结目录、固定计数、release filenames、decoder/ffmpeg/ffprobe 路径与 schema 约定。均只存在不可直接执行的参考快照中；不会用环境变量 monkeypatch 绕过其 guard。
- 原技能 Python/SQLite、Apple CLT、原生 reader、PyCryptodome、Pillow、SILK decoder/ffmpeg 等依赖不随新目录安装；迁移需按平台重新核实。新通用工具仅 Python 3.10+ 标准库。
- 既有 `scripts/native/libwechat_reader.dylib` 超过单文件 256KB，属于原功能遗留，不是此次打包新增；为不破坏正在运行的依赖未改/拆/删除。因而整个旧技能不能宣称已满足每文件 256KB 或跨平台自包含；新目录全部文件满足限制。
