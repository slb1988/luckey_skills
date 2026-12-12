# fast active：常规同步、故障与恢复

本文件是操作门槛，不是生产执行授权，也不替代当前 README/AGENTS、receipt、marker 和当轮证据。来源及范围沿用用户当次授权；不保存账号、私密 ID、冻结 SHA 或永久敏感读取许可。

## 正常路径与成本边界

1. 核实 Data 真挂载、当前已授权来源/profile、receipt 与 `runtime/fast-active.json` marker、schema/独立 witness 账本和 guard 状态。仅有 marker 或补丁文件不足以证明各阶段完成；冲突先停写诊断。
2. fast 首次初始化基线需一次全量对账；正常增量复用未漂移的基线/实库演练证据，检查 receipt/checkpoint、输入变化和提交事务，验证受影响集合与幂等。不例行全库 hash、全库副本演练或全媒体扫描。初始化、改造、故障恢复的正常一次性成本不等于每次同步成本。
3. 采集与发布串行；明确采集终态并确认 writer 已停止后，已有采集结果使用 `/Volumes/Data/wechat-sync/sync_once.sh --execute --mode auto` 发布。`--collect` 仍不自动可用，不能宣传成完整自动采集闭环。
4. fast active 后原 update/full 不能绕 guard。`reconcile_required` 不自动切 full、不删除 marker、不重置 receipt；先诊断身份、代际、schema、checkpoint 与事务，再决定经审查且另获许可的全量 reconciliation。
5. 新增附件独立验收：消息已提交、旧媒体仍在、outbox 已生成，都不证明新附件可用。outbox 只是持久待办，prepare 不是导入；原生音视频的索引/获取/解码/映射/播放中未实现或未授权部分仍未完成，不擅自启用或扩读敏感索引。

## inode 漂移：重启/重挂载后的 reconcile_required

- checkpoint 在 `initialize_baseline` 时记录源库与目标库的 `[st_dev, st_ino]`；`publish_delta` 每次开始逐字节比对且**只读不写**：成功提交只更新 source/last/anchor/page_round，无事件时提前返回，两条路径都不刷新 inode。因此任何系统重启或 Data 卷重挂载（st_dev 变、st_ino 不变）都会让下一次消息发布报 `target/source inode drift`，且 noop 发布不能自愈。
- 良性漂移的诊断组合：两库 st_ino 与 checkpoint 一致、卷 UUID 不变（`diskutil info`）、`kern.boottime` 显示新近启动、witness 账本首尾衔接。若 st_ino 变了则是文件被替换，必须停写排查，不能按良性处理。
- 现行已发布代码**没有重挂基线的维护通道**：`--mode full` 被 `legacy_guard` 拒绝（fast 生命周期激活），删 marker/重置 receipt 均禁止；需按 witnessed upgrade 补维护入口。补齐前，重启后的消息发布会一直拒绝，应作为已知开放项交接，不要尝试自动降级。
- 媒体发布通道（`media_lifecycle.assert_current`）不校验 inode，只核对 source state、schema digest 与 media token；重启后媒体 plan/publish/verify 及网页读取均不受影响。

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
