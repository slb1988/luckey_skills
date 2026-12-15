# 代提交误报、重复执行、阻塞与通知

- 代提交失败通知轰炸的根因二分（Review 726 等查明）：直提失败（approve 期间 head 前进 out-of-date、作者 client 仍开着文件）是正常业务（约占 60%），按设计进 `_auto_merge_submit` 兜底；真正致灾的是兜底自身两个缺陷。
- `p4_adapter.prepare_merged_cl()` 的 sync 步用裸 `admin.run`，而 P4Python 默认 `exception_level=2`——warning 级输出 `file(s) up-to-date.` 也抛异常、炸掉整个合并（bot workspace haveRev 有历史残留时几乎必触发）。同文件 `_run_capture`（exception_level 临时置 0）就是干这个的但此处未用；正确性由 `_verify_have_revs` 兜底。
- 作者原 CL 仍持有 +l 独占文件时，bot workspace unshelve 报 `can't edit exclusive file already opened`，auto-merge 同样必败，需独立处置策略。
- `notify_submit_failed()` 收件人 = 作者 + 全部 role=1 admin + 评审群，无去重/节流，每次失败必发；用户点重试再失败会再发一轮（Review 726 曾 4 分半连败 4 次发 4 轮）。admin 收到高频 DM 是失败率 × 无节流的乘积，不是通知配置错误。

- 代提交失败误报根因（CL 136681 查明）：同一 review 可被并发重复执行 `submit_shelved_cl`（`ai_review_submit_jobs.review_id` UNIQUE 不覆盖并发执行本身）；自批后两个并发执行中，先看到 shelf 已被消费者报 `does not have shelved files` 并给全 admin 发失败 DM，另一执行 19 秒后成功 rename 为 CL 136995 入库——**收到失败通知不代表提交失败，先核 P4 回执/rename 再处置**。根治方向 = per-review 提交锁。
- 通知链锚点：`submit_worker.py:632/634` 失败 → `service.py:2473` emit('submit_failed') → `notification.py:708` 订阅器 → `notify_submit_failed()`（`notification.py:601`；`:608` role=1 全 admin、`:610` 与作者并集、`:625` 逐个私信）。无配置开关。
- `does not have shelved files` 属不可恢复错误但未分类，不走 `_reject_review_for_submit_failure`（`service.py:2458`，auto-merge 确定性冲突同款自动打回路径）；一次失败即停后，唯一放大器是人工「重试提交」（`api.py:1194` → `retry_submit` 无次数限制），每点一次重新入队再发一轮 DM。2026-10 实测 30 天 107 次 ≈ 3.5/天（out-of-date 39 / no files 33 / +l 锁 21 / no shelved files 11）。

- 生产 `AI_REVIEW_GROUP_CHAT_ID` 为空（2026-10-06 @auto-server 实测）＝群通知从未启用，全部通知只发私信卡片；“群里没收到通知”先核此键，不是卡片发送失败；`notify_submit_failed()` 收件人中的“评审群”因此实际是空操作。
- ai_review 后端存在硬编码凭证（LLM key、MySQL 密码、飞书 secret），是已确认缺陷不是样板：轮换凭证必须改源码并重启服务；复刻或改造时必须改 env 注入。

- 代提交队首阻塞根因（Review 878 堵 927 查明）：评审原 CL 在 P4 已查询不到时，submit worker 把“CL 消失”误判为临时故障，约每 30 秒无限重试并死占队首，后续全部代提交（927、930）被堵。处置 = 管理端正常业务接口结束队首该单，队列即自动放行（927→CL 134731、930→CL 134732），无需手工重提或改库。
- 重试分类契约：不可恢复错误必须明确失败并释放队列——原 CL 缺失走对账路径，确定性合并冲突（shelf 基线落后 head，如 qa-testcase-workflow/SKILL.md shelf 基于 #13 而 CL 134282 已至 #14）结束自动尝试转人工；仅临时性故障适合有限重试。源码修复由并行会话提交为 CL 1859（179 测试通过），是否已部署以线上版本核实。
- 文件存在先行提交只说明有合并风险，不构成合并冲突证据；是否冲突以实际 unshelve/merge 结果为准，不能据此提前判死该单。

- 代提交完整性门禁 blocked 死循环根因（Review 1157 / CL 136348 查明）：作者把文件撤出 shelf 时，门禁拿前轮 manifest 留存的 shelf sha256 核该文件当前 head 内容，不一致即 fail-closed 拦截（`head content differs from the removed shelf revision`）；SKILL.index.json 这类自动化高频维护文件（head 持续前进）即使撤出本身安全也必触发。
- 唯一放行通道 `POST /ai_review/reviews/<id>/confirm_removals` 要求 reviewer 确认；自批单参与者只有作者 + `__ai__`，无人有资格确认 → 永久卡住（设计缺口）。运行时解锁 = 先加一名人工 reviewer 再调 confirm_removals，确认后自动重触发代提交，无需重跑 review。
- 两个补偿缺陷使 blocked 单永续循环：`submit_retry_sweep`/`_reconcile_ghost_submit` 补入队前不查 `integrity_state==blocked`，blocked 单被当幽灵单每 10 分钟重复补入队，每次拦截新记一条 `integrity_gate_blocked` 活动并刷新 update_time 续期宽限（1157 已 130+ 条且仍在循环）；且 blocked 状态零通知，作者完全无感知。
