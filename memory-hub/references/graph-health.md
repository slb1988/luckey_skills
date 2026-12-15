# 图谱健康检查、同义实体合并与存在性核对

Memory Hub“做梦/图谱健康审计”必须按“SQLite 权威账本 → Graphiti 异步投影”语义判定，不能做朴素全量差集：
- `GraphitiClient.recent_episode_uuids()` 只有最近 N 条；`search/search_v2` 是语义 Top-K，`resolve_entities/get_entity_edge` 也不能证明任意 memory episode 不存在。`indexed` 缺 episode 规则必须先有按 `group_id + uuids[]` 的存在性或完整快照接口。
- Graphiti 同 group FIFO 串行抽取；只有 group 无 `pending/retry/processing` outbox 且对象早于稳定余量时才可产生缺失/空图 finding，否则会撞上 episode 已建但实体/边未完成的中间态。
- 预期无 episode 的状态是 `pending_intake`、`pending_extraction`、`rejected`、`hub_only`、`dry_run`、`invalidated`、`deleted`；确定性异常口径限于 `indexed` 确认缺失、`submitted` 超期且无在途 outbox、`failed + GRAPHITI_PERMANENT_ERROR`。
- 跨组关系本就不镜像，不能把“Hub 有关系而图中无边”作为通用一致性异常。

图谱治理扩展点：深扫描是维护负载，SQLite WAL 只有一个 writer，应复用 Insight 的独立进程形态、`review_queue_leases` 全局单槽和短事务，而不是塞进 Hub Web/共享 worker 线程。Quarantine 必须在 `MemoryService.search_memories_v2` 的候选收口、fusion/judge 之前同时过滤 Graphiti edge UUID/episode provenance 与 FTS memory ID；只在 UI 或最终输出层过滤会漏路径。当前仅显式实体 merge 具备 `dry_run → expected_snapshot_hash` 的完整 CAS；边更新/删除、实体 rename 尚无同等快照契约，不能自动执行可能已过期的提案。

同义实体碎片（`memory-hub`/`memory_hub`/`Memory Hub` 多变体并存、事实边分散在各节点）的定点合并走服务端图谱修订管线。推荐 `POST /api/v1/graph/edits` 显式指定 `merge_into_uuid`：先 `dry_run` 获取 `snapshot_hash`，确认执行时以 `expected_snapshot_hash` 锁定完整图状态。
合并会把源节点事实边迁移到 canonical（同名同端点边合并、episodes 去重）、迁移 episode MENTIONS，并丢弃源↔目标合并形成的自环；全程不调 LLM。**节点摘要不会自动拼接或重总结**：默认保留目标 summary、源 summary 随源节点删除，选 canonical 时须同时核对摘要，必要时在 merge 请求中显式提供目标 summary。
合并不可自动撤销，但全部落 `graph_edits` 审计（before 快照支持人工回滚）；合法子实体（文件/环境变量/专题节点）不要合并，跨物理 group 也不能合并。权威文档 `docs/GRAPH_CURATION.md`。合并只是时点修复——归一化缺陷不除变体会再生（根因见 memory-review 记录的 `_normalize_extraction`）。
执行侧三条行为契约（2026-09-18 实证）：① **preview 实体名 ≠ 图谱实际节点**——curated 预览的变体名经 Graphiti 写入侧 LLM 解析多数不落图（被归并进既有 canonical），规划 merge 前必须用 BFF `?q=<精确名>` 钉入逐个核实实际节点与连接面，禁止照 preview 清单执行。② `expected_source` 逐字段字面比对：BFF `exclude_none` 会剥掉 None 字段，服务端按「该字段应为 null」比对，实际非空即必撞 STALE_PRECONDITION；要么传完整 verbatim，要么整个省略（snapshot_hash 已是主守卫）。③ family 聚合视图的节点 payload 不含 group_id，同名 canonical 可能每物理组各一个，跨组判定只能用 dry_run 的 409 GROUP_MISMATCH 探测。

关卡 2 抽取审核存在性标注是 **group 内口径**：`_entity_existence()` → `Neo4jClient.resolve_entities(group_id, names)` 只按 review 所属 group（继承 memory 的 `project:<pid>`）做三级匹配（exact→casefold→normalized=NFKC+空白折叠，`backend/dashboard_backend/clients.py:907`）；LLM 二次修正后前端重拉 detail 重算，但仍限本组——「新」只表示本组首次出现，不代表全图没有。判读「新」先看该 memory 归属 project 是否碎片组（判据：全组实体同一毫秒诞生 = 一次 approved 写入的产物），再决定是真新实体还是归因碎片。project 派生规则见 references/projects.md。
