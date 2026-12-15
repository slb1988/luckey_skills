# 工作簿变动证据与导表快车道未收口

- **导表判定的证据边界**：MainDev `Main/RawData/dt_metadata.json` 的工作簿 `hash` 是整个 xlsx 的 MD5，`size` 是字节数；真实导表可同时改变两者，不等于 hash-only。
- 工作簿 key 集不变只证明 metadata 未新增工作簿登记，不证明既有 xlsx 无新增 sheet/业务行；`tag_defs_cache`、`tag_info_cache`、`tuple_cache` 相等也不证明全项目无 tag 注册变动，仍须核完整 CL 的注册代码等变更。
- 导表还可能包含 RawData `.xlsx` 与 `Export/DataAsset/.../*.txt` 快照；同一 CL 的快照与 `.uasset` 不保证一一配对。仅允许 hash-only 与 `.uasset/.csv` 会排除这类真实导表，不能为迎合样本而静默放宽规则。

- 快车道 Review 本地不收口根因（Review 1089 / CL 136030→136031 查明）：代提交 `submit -e` 成功后 `review.cl` 被 rename 成提交后 CL 号，而 watcher 发现逻辑 `RequestReview.py::find_review_item_in_items` 只按当前 `cl` 匹配；设计假设提交前必有轮询窗口锁定 review id。
- 后端 `ai_reviews` 表无 `original_cl` 列，`_review_brief` 只下发当前 cl；original_cl 仅存于 `cl_submitted` activity payload，rename 之后列表接口无法再关联作者的原 CL。
- script_rule 快车道（`table_export_fastpath.py`，无 AI/编译）全生命周期约 2 秒 < watcher 10 秒发现轮询间隔，窗口被整体跳过 → finalize_sync 与 cleanup_empty_cl 不执行：本地留空壳 pending CL、相关文件 have 落后 head；watcher 空转到 1 小时超时后弹误导提示「CL 长时间未在网页发起 Review」（实为已提交）。
- AI/编译路径生命周期为分钟级，rename 前必然锁定 id，故仅快车道触发；每个快车道 Review 约 80% 概率复现（2s 窗口 vs 10s 轮询）。正解是发现逻辑按 `cl` 或 `original_cl` 匹配，缩短轮询间隔治标不治本。
