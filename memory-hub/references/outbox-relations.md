# 关系投递、组边界与延后重试

outbox `graphiti.add_memory_relation` 的 HTTP 503 ≠ Graphiti 故障：`POST /memory-relations`（graphiti-0.22.0 overlay）要求 source/target episode 都在 payload 的**同一个 group_id**，MATCH 不到也返回 503。已知端点不匹配原因包括跨 project 建关系、归属回填后 payload 旧组与 episode 实际组不一致、强制忘记删除 episode；不是穷尽列表，不能据 503 推定缺失原因。
历史无限 defer 的独立根因：`_defer_memory_relation_until_indexed` 终态集漏 `invalidated`，每 5s defer 并清空 `last_error`；强制忘记按 memory_id 删除 outbox，但 relation 事件的 aggregate_id 是 relation_id，导致漏取消。只读定位入口仍是服务仓库 `scripts/diagnose_relation_outbox.py`。
`faaf5dc` 起镜像重试取 `min(OUTBOX_MAX_ATTEMPTS, OUTBOX_RELATION_MAX_ATTEMPTS)`（后者默认 12），不再继承 episode 的超大重试额度。失败探测区分 `RELATION_EPISODE_MISSING`（物理组与缺失 UUID）、端点可见但镜像失败、探测不可用（未知而非缺失）；耗尽为 `failed / RELATION_RETRY_EXHAUSTED`。
**关系权威账本在 Hub SQLite，Graphiti 只是可视化/审计镜像**，镜像失败不应改坏 memory/关系账本。跨组或已失效、按设计不应镜像的事件可跳过结算；仍应同组落图却缺 episode 的事件不得置 `completed` 冒充恢复，也不自动重投正文。恢复验收须核对真实端点及图谱事实，不能只看重试消失。
