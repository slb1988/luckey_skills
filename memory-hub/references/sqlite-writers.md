# 演化回填与审核批准的写锁边界

evolution 的缺行回填扫描是另一已确认写锁源：在 `BEGIN IMMEDIATE` 内查找尚无分析记录的记忆，会让慢 SELECT 占住唯一 writer；即使没有可补队项，也仍可能扫描，不能只排查 LLM/网络等待。
该路径的事务边界是“写事务外发现候选 → 逐主键短事务复查并补队”；复查当前状态、物理组和既有分析，避免并发拒绝、搬组或补队后写回过期候选。
发现查询由 `idx_memories_evolution_backfill` 部分覆盖索引支撑（`faaf5dc` 起）；索引控制扫描成本，事务拆分控制持锁窗口，两者不能互相替代。

审核批准链的写锁边界：`apply_extraction_actions` 在 `BEGIN IMMEDIATE` 后调用 Graphiti
`/resolve-entities`，网络等待因此占住 SQLite 唯一 writer；`_retry_locked` / `run_supervised`
只能重试等待方或保活循环，不能缩短该持锁窗口。`/v1/auth/me` 也会写 `last_used_at`，
所以它会作为旁路 writer 被拖成 `database is locked` / 500，即使 Hub / Graphiti 均 ready。
外部解析必须在事务外；短事务内以 review/proposed/group/novelty 版本 CAS 后原子写结果和 outbox；
CAS 冲突应退出事务后重新计算，禁止在事务重试中重复外部调用；认证时间戳应为 best-effort 写。
