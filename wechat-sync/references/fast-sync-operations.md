# fast active：常规同步、故障与恢复

本文件是操作门槛，不是生产执行授权，也不替代当前 README/AGENTS、receipt、marker 和当轮证据。来源及范围沿用用户当次授权；不保存账号、私密 ID、冻结 SHA 或永久敏感读取许可。

## 正常路径与成本边界

1. 核实 Data 真挂载、当前已授权来源/profile、receipt 与 `runtime/fast-active.json` marker、schema/独立 witness 账本和 guard 状态。仅有 marker 或补丁文件不足以证明各阶段完成；冲突先停写诊断。
2. fast 首次初始化基线需一次全量对账；正常增量复用未漂移的基线/实库演练证据，检查 receipt/checkpoint、输入变化和提交事务，验证受影响集合与幂等。不例行全库 hash、全库副本演练或全媒体扫描。初始化、改造、故障恢复的正常一次性成本不等于每次同步成本。
3. 采集与发布串行；明确采集终态并确认 writer 已停止后，已有采集结果使用 `/Volumes/Data/wechat-sync/sync_once.sh --execute --mode auto` 发布。`--collect` 仍不自动可用，不能宣传成完整自动采集闭环。
4. fast active 后原 update/full 不能绕 guard。`reconcile_required` 不自动切 full、不删除 marker、不重置 receipt；先诊断身份、代际、schema、checkpoint 与事务，再决定经审查且另获许可的全量 reconciliation。
5. 新增附件独立验收：消息已提交、旧媒体仍在、outbox 已生成，都不证明新附件可用。outbox 只是持久待办，prepare 不是导入；原生音视频的索引/获取/解码/映射/播放中未实现或未授权部分仍未完成，不擅自启用或扩读敏感索引。

## 安装依赖漂移

若 `pending_publish.log` 指向 `installed dependency drift`，按[读取器升级门槛](local-media-sync.md#violoop-更新后的依赖漂移)核对上游更新和发布链。此类拒绝不是 inode 漂移或来源换代，不运行重挂、全量对账或重采来消除代码漂移。

## inode 漂移：重启/重挂载后的 reconcile_required

- checkpoint 在 `initialize_baseline` 时记录源库与目标库的 `[st_dev, st_ino]`；`publish_delta` 每次开始逐字节比对且**只读不写**：成功提交只更新 source/last/anchor/page_round，无事件时提前返回，两条路径都不刷新 inode。因此任何系统重启或 Data 卷重挂载（st_dev 变、st_ino 不变）都会让下一次消息发布报 `target/source inode drift`，且 noop 发布不能自愈。
- 良性漂移的诊断组合：两库 st_ino 与 checkpoint 一致、卷 UUID 不变（`diskutil info`）、`kern.boottime` 显示新近启动、witness 账本首尾衔接。若 st_ino 变了则是文件被替换，必须停写排查，不能按良性处理。
- 维护通道是正式目录 `fast_maintenance.py reattach`：在同一独占会话内核验后，以见证回执重挂 checkpoint 的 inode；inode 已一致时为 no-op（`already_current`）。`--mode full` 仍被 `legacy_guard` 拒绝，删 marker/重置 receipt 仍禁止。
- 媒体发布通道（`media_lifecycle.assert_current`）不校验 inode，只核对 source state、schema digest 与 media token；重启后媒体 plan/publish/verify 及网页读取均不受影响。

## 重启后来源换代：latest source generation changed

- 微信分片的 generation 是 `sha256(st_dev:st_ino:前16字节)`。重启可能让微信所在卷换设备号（2026-12-16 实例：16777229→16777234），15 个分片同时“换代”，`sync_all` 在 preflight 后 blocked。`reason: FullRequired` 不含原因；用 `latest_messages.check_files` 的逐分片比对可复现，看到 `latest source generation changed` 即属此类。
- 诊断：逐分片用当前 inode 与文件头、在设备号范围内重算旧 generation。全部命中且只有 st_dev 不同，就是良性换代；任一分片 inode 或文件头变了，说明库被重建，停写排查，不走下面的流程。
- 处理：先 `fast_maintenance.py reattach`（Data 卷 inode，通常 no-op），再运行技能内 `scripts/image_v2_sync/regenerate.py`。它会逐分片证明是同一文件，只在采集库 sources 登记新 generation、不读消息行（普通见证事务），然后调用钉住的 `fast_maintenance.py reattach-generation`。后者以 `(conversation, server_id)` 做全量只读对账，有任何冲突就拒绝；通过后推进 checkpoint。此时新 generation 几乎为空，所以对账要在重读之前做：跨分片重复的 `(conversation, server_id)` 会让对账拒绝。
- 然后运行 `regenerate.py --rescan`（默认每 10 分钟一段）。它交替“发布 → preflight → 用原引擎 `read_batch` 按各表 checkpoint 游标逐表读到底”，在新 generation 下重读全部在范围内的表。2026-12-16 实测约 325 行/秒，180 万行约 1.5 小时；中断后重跑会从游标续读。**必须重读**：媒体 plan 和 `check_conversation` 只在当前 generation 里查来源行。不重读时，媒体 `identity: semantic identity missing/ambiguous` 从约 2.4 千涨到 8.5 万，check-data 的 `source_live` 变成 0，检查失去意义。
- 重读完成前，latest 对新 generation 中还没有行的表，沿用已证明同一文件的旧 generation 尾部作游标，不漏新消息；已发布的行始终保留。全部完成后照常运行 `sync_all`。
- **重读完成前不要运行带媒体的 `sync_all`**（需要时可用 `--media-scope none`）。2026-12-16 这样做过一次：media_watch 把约 8.5 万条已关联的媒体记成 identity 缺口。重读之后，这些条目虽已无问题，却没有 outbox `mapping_committed` 回执来证明“补回”，于是卡成 `unverified`（29,505 条），未解决总数从 9.8 万虚增到 14.3 万。`state.json` 按规定不能手改，这部分虚增只能如实报告；它让删除保持 blocked，偏向安全一侧。
- 不要用 `--include-history` 或 `--max-polls` 让原 worker 来换代。原 worker 会从头重读每张表，遇到无 server_id 的行时整批违反行契约（`message identity/tombstone`），worker 只报 `后台异常：FullRequired`，并留下悬空 PREPARE。悬空 PREPARE 用正式目录 `production_deploy.py recover` 做回执补全（不重放业务）；数据库已回滚时补 ABORT。
- 无 server_id 的行（如 local_type 10000 的本地系统提示）无法按 `(conversation, server_id)` 归档。latest 采集会跳过这类行，不再因此拒绝整批；钉住的 worker 引擎未改，history 模式仍会被它挡住。

## 会话范围与进度

正式归档按**消息所属会话 ID**决定是否入档，不看昵称、发送者或正文。采集、发布和迁移共用正式目录 `archive_scope.py` 的判定；网页参数 `exclude_official` 只筛列表，不改变归档范围。

| 分支 | 进度与写入 |
|---|---|
| 已确认排除，事件已在采集结果中 | 发布端校验事件身份，推进事件序号和锚点，但不写主消息、别名或媒体待办。排除的是入档写入，不是变更流中的序号。 |
| 源表尚未解析出会话 ID | 采集端不读该表消息，不推进该表的消息或复核游标，只延后重试；同分片的已识别会话继续处理。暂缓不等于已排除。 |

变更范围时，用“排除事件与普通事件混排”和“未识别表在正常表之前”验证这两种进度。上线以 `production_deploy.py` 的 `check_scope` 为准：检查点中的范围摘要要与运行代码一致，最新发布回执也要与该检查点的摘要一致。仅安装代码或看到网页条数减少，都不能证明策略已生效。

对比采集库与发布库计数时：同一会话的消息表按分片拆在 `message_0..N.db`，同一 `(conversation, server_id)` 可在多个分片源中重复出现（跨分片重复行字节相同）；必须先按 server_id 去重再比。采集库总条数减发布库总条数**不是**未发布积压（含跨分片重复与已排除官方号事件）；判断积压以 checkpoint `last` 与采集 `change_sequence` 为准。

## 长任务与中断：先认定阶段，不盲重试

- 主会话持久 session 承接，显式设足够 timeout；日志及时 flush，阶段结果/计数/终态落盘。避免短工具默认时限终止真实工作，后台派发不能代替跟进。
- SIGTERM、session 消失、FileExistsError 只证明进程或路径现象，不能推出“未执行”。先查 receipt/marker/schema、持久 result/log、锁/进程、备份清单及迁移阶段。已提交仅续验；未明则保留现场、不重放。
- 部分 before 备份不具备完整 pristine 恢复依据，不能 rollback，也不能直接重试。只有证实尚未进入迁移、无 writer 且保护状态可解释，才保留原 evidence，用新的唯一 evidence 目录重试；不能覆盖原目录、靠删目录解除 FileExistsError。
- 已进入受限恢复且有 journal 时，依当前恢复协议用同一 evidence 续跑；不能运行 initialize、删除 marker/journal 或改用 receipt recover 假装完成。任何新 source/publish 事务或不明漂移都应拒绝未经审查的 pristine 回滚。

## 回滚证据的最低认证

- 所有 before 备份必须绑定同一生命周期、角色、绝对路径、大小及 SHA，并持久锚定清单摘要；不能只凭 quick_check=ok 或可编辑的单份清单。
- 第一次覆盖前认证全部角色，不先认证 source 就覆盖；固定实际读取对象（防路径替换/链接/认证后重开竞态），从已认证对象恢复。
- 使用受支持 SQLite backup/一致快照覆盖已提交 WAL；不靠裸复制或 immutable。恢复中间阶段、journal 与锁必须能明确追踪。三库逐库事务恢复不是跨文件原子提交。
- 独立测试包含拒绝、故障和中断续跑，报告测试方法次数与独立场景数，不累加继承结果冒称新覆盖。分别报告合成夹具、真实副本、正式提交、HTTP 和 UI；边界未测就注明。

## 本轮证据索引（历史，不是永久当前状态）

以下路径均相对 `/Volumes/Data/wechat-sync/`，只引用证据，不搬私密内容或冻结 SHA：

- `validation/fast-production-init-20261208-2053-retry/final-result.json`、`initialize.log`、`noop-1.json`、`noop-2.json`：记录 baseline_committed、collection_started=false；两次 no-op 无事件、无全扫且 receipt 不变。实测约 2.178196 / 0.184474 秒仅属于这两次 no-op，不能外推新采集、附件或整轮同步。worker 补丁已装不代表新采集验收。该结果 HTTP connection refused，未启动服务；不能把初始化完成写成网页验收完成。
- `validation/rollback-independent-20261208-0917/REVIEW.md`：独立认证与拒绝/故障测试、WAL 恢复边界及未漂移实库证据复用；技术 GO 不是用户生产授权，不要求重跑未漂移的百万演练。
- `validation/voice-media1-readonly-20261208-0740/REPORT.md`：此前仅查 media_0 漏 media_1；命中项尚未导出/解码/播放，历史未命中项位置仍未知。具体数量、身份和 BLOB SHA 留在本轮证据，不固化到技能。

本轮后续正式服务启动已获确认，只是该轮历史许可；不回写为上述初始化结果已有 HTTP/UI 验收，也不形成未来 LAN 常驻授权。每次启动/重启无鉴权局域网服务均需当次确认；服务启动与采集/发布分别报告。
