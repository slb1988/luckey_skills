# 快照恢复、MergeGate、续评丢文件与重复发起

- 普通网页 diff 来自建评审时落库的 `ai_review_files.diff_content` 文本快照，不是作者或构建机的实时 diff；删除 shelf 不会使已存 diff 同步消失。
- “整文件对比”则实时读取 P4 shelf；shelf 已空时该接口可失败，即使同一页的普通 diff 仍能显示。
- 快照不是完整文件备份：文本仅在差异未截断且基线匹配时可尝试重建，不能据此保证恢复；它不提供二进制内容备份。存储上限与 API 见 [backend-module](backend-module.md)。

- MergeGate `MERGE_EVIDENCE_INVALID`（opened action ≠ shelved action）中的 add→edit 漂移是**作者基线过期**的真实冲突（Review 1349 查明）：shelf 中文件 action=add，但他人 CL 已先把同 depot 路径提交入库，`p4 unshelve` 只能 open 成 `edit`——应 fail-closed 打回，作者 sync 后重新 shelve 再发起评审，不做豁免放行。
- 报错分类契约（DevOps CL 1941）：`AiReviewMergeGate.py::_exists_at_baseline` 用 `p4 files -m1 path@baseline` 探测仅用于报错分类——实锤基线已存在同路径文件时报专门的 `SHELF_BASE_STALE`（含漂移文件、基线 CL、sync+重新 shelve 指引）；探测失败/基线不存在/基线为 delete/其余 action 漂移仍报原 `MERGE_EVIDENCE_INVALID`，exit 6 不变。
- CL 1941 已上线（Review 1492 的 collect 日志/活动 payload 均见 SHELF_BASE_STALE 原文），但链尾语义仍是降级：Collect exit 6 → Publish `--as-warning-gate-collect-failed` 统一合成 verdict=error/risk0，后端 tc_callback 对 error 不定案转 §12.6 backend_degraded 最小降级——dashboard 只见通用降级文案、无风险分，原文只留在 `ai_analysis_done` 活动 payload（截断 300 字符）。
- DevOps pending CL 1955：Publish 读本轮 collect_failure.json，reason 以 `SHELF_BASE_STALE` 前缀开头时按 AS warning 门禁同族语义合成 **reject/risk100**（阻断策略值非模型评分，指引原文进 summary/compile_log_analysis，后端零改动——reject 是定案 verdict 直接落库）；其余采集失败维持 error→degraded 不变。CL 1955 提交并随 TC devops bootstrap 同步前线上仍是 degraded 行为。

- 续评文件流失放行根因（Review 892 查明）：续评续接前轮原生 Pi session，且本轮 `review_input.md` 明文允许"此前轮次的 findings 与代码分析结论可复用"；但输入只含当前 shelf 文件清单，无结构化跨轮 added/removed 对账，文件减少全靠模型自行发现。
- 已确认的误判模式：模型为文件减少编造解释，把本轮 `baseline_cl` 当作"被移除文件已随该 CL 提交出库"的证据（892 中声称 CL 134463，实为无关关卡资源），随后围绕"上轮唯一 high 已修复"收口 approve 并自动提交。`baseline_cl` 只是本轮评审基线，不构成任何文件去向证明；"已在其他 CL 提交"类声称必须回查 P4 文件级内容核实。
- 排查锚点：后端 refresh 日志记录 `kept:N removed:M`，是文件数变化的权威证据；代提交 CL 与提交时 shelf 一致即可排除"代提交漏交"；TC artifact 的 `runner_manifest.json` 可证是否续接前轮 session（该轮 transcript 未留存，模型实际验证命令无法复核）。
- 跨轮完整性门禁设计方向见 [known-gaps-roadmap](known-gaps-roadmap.md) 2.9。

- RequestReview 二次发起 shelve -r 覆盖丢文件根因（Review 1167 / CL 136406 查明）：首次 launch shelve 成功后 `revert -w` 把文件还原出工作区（评审期 shelf 是唯一内容副本）；评审中往 CL 补拖文件再点 Request Review，`ensure_shelved` 的 `p4 shelve -r -c <cl> -Af` 以当前 open 集合整体替换 shelf——open 只剩新拖入文件，原 shelved 副本全部销毁。逻辑 bug 非时序竞态；修复并重新分发前，「评审中补文件再点 Request Review」是 team-wide 数据丢失风险。
- 漏洞形状：shelf-only 复用路径只覆盖零 open 文件；「上轮 shelf 留存 + 本轮新 open」的混合状态落 replace 路径即丢数据。launcher 二次发起不查后端同 CL 非终态 review、不走 refresh 通道（refresh 已有 shelf_fingerprint + removal_confirmations 门禁，可强制导入复用）。
- 诊断锚点：launcher 逐 launch 时序在 `%LOCALAPPDATA%\Epic Games\RequestReview\watch.log`；本地「字节快照」只是 SHA-256 摘要、不作内容备份，内容级恢复只剩后端 `ai_review_files.diff_content` 快照（截断/基线限制见前述快照条）。
- 修复方案见 ObsidianVault 仓 `.claude/plans/RequestReview二次发起shelf覆盖丢文件.md`（shelve -r 守卫 + launcher in-flight 检查 + watcher restore 对账）；修复经 dist 自更新链重新分发到各机 P4VUtils 才生效。

- RequestReview 占用中止后「再点无反应」死锁根因（CL 136952 查明；前科 CL 136637 同死法，系统性缺陷非偶发）：首次发起 shelve 用 `p4 shelve -Af -c <cl>`，`-Af` 只是「只 shelve 文件」选择符、不是 force（源码注释误称「追加刷新」）；一旦 CL 上留有 shelf，之后每次发起都被服务器拒 `already shelved, use -f to update`（rc=1）→ 脚本判死 exit 1。
- 死锁闭环：首次点击 shelve 成功后检测到文件被 UE 占用 → 弹框中止，但 shelf 完整留在 CL 上（设计如此）→ 第二次起永远死在 shelve 步，走不到占用检查/开网页，关掉 UE 解除占用也不自愈；只有手动 `p4 shelve -d -c <cl>` 删残留 shelf（或 revert）才能恢复。
- 静默放大器：该 rc=1 失败路径只 print 不调 `notify_user` 弹框，而 P4V「Request Review」自定义工具不开控制台窗口 → 用户观感是「点了毫无反应」（watch.log 有 `launcher abort: shelve failed` 但无 POPUP 行）。修复方向 = shelve 加真 `-f`、already-shelved 走 coverage 校验视为成功、发起前中止路径补弹框。
