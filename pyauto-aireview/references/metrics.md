# 评审统计口径与复刻手册位置

- 收益/打回量化统计的生产库口径边界（2026-09 只读实测）：`ai_review_activities` 有历史状态/决策/编译/AI 活动，但无 round_id，不能可靠关联逐事件轮次；生产库 2026-10-06 实测已部署 round_manifests/result_versions/removal_confirmations（共 12 表，见 backend 参考），此前“9 表/模型未部署”结论过期，但存量历史事件仍无轮次关联。
- `ai_reviews`/participants/`ai_findings`/`round_token` 都是当前态：findings 刷新会清理替换不能还原历史，`ai_review_jobs`/submit jobs 按 review 单行复用不是尝试历史，当前值不能倒填先前拒绝时的真值；DB 时间为 UTC。
- rejected 状态 ≠ AI 拦截缺陷：作者自拒、代提交失败、合并冲突也产生打回事件；而 AI reject、编译 failed 只阻塞审批轴，不一定产生 rejected 状态。作者自拒也可能由有效 AI 意见触发。
- 打回原因跨 `decision_made` 与 `status_changed.payload.reason` 两个来源，汇总必须按唯一活动 ID 互斥归类且合计=总事件数，关联不上保留 unknown；分类计数不闭合的占比表不得发布。
- Pi/TC 主路径模型 usage 未完整回写，token 为 0 或无值可能是缺失而非零消耗。完整量化方案与基线见 ObsidianVault 仓 `.claude/plans/AIReview-Value-Metrics.md`。
- P0 只读报表已固化（2026-10-09）：`auto-server:/home/dev/aireview_metrics/p0_report.py`（凭据从 prod.py 解析不落脚本，READ ONLY 事务兜底）；首报（9/9–10/9 队列 N=890）打回分类首次闭合（139 事件 unknown=0）：作者自拒 94 / auto-merge 25 / reviewer 15 / 冲突 4 / admin 1。
- 两个数据坑：activities 与 reviews 的 P4 用户名大小写不一致（如 shenshuo vs ShenShuo），跨表比较必须大小写不敏感；判作者自拒优先用 decision_made payload 的 `self_reject`/`role` 可核实字段。`compile_finished` 存在 `refresh_superseded` 变体（payload 无 result 键），不计入 passed/failed 任一结果。

- ASD-STE100 中文复刻手册（2026-10-06 交付）：`luckey/02_notes/toolchain/pyautomation-ai-review-manual.md`——27 项 feature 及验收、12 表与全部配置键的生产生效值、TC buildType 依赖、8 步验收清单；带 文件:行号 的事实底稿在 `.local/aireview-manual/source-facts-report.md`。
