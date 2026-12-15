# 评审暂停、旁路方案与 Publish 约束

TaskAiReview 的"停用"实为占位放行（2026-09 核实）：`paused=false`、6 步全 enabled，但 `Pi_Agent_Review` 的 18 行脚本不启动 Pi，固定写 `verdict=approve, risk_score=0`（摘要自称 temporarily disabled）；前一版还带 300 秒超时放行。绿色构建（如 #18820）只证明占位链跑通，**不证明 AI 评审过**——验收以 `Saved/ai_review/sessions/*.jsonl` 出现真实会话为准，不看构建颜色。恢复真实评审必须同时删掉占位脚本与超时放行，不能裸回退到带超时放行的旧 CL。

TaskAiReview 旁路/开关设计依赖的 Publish 契约（2026-10 读码核实）：Publish 步脚本 `DevOps/AiReview/AiReviewResultPublish.py`（DevOps depot）只校验 `pi_out.txt` 里 JSON 的 verdict ∈ {approve, reject, needs_discussion}，并强制覆盖 cl/stream/url 元数据——占位 verdict=approve 的 pi_out.txt 与真实评审输出走完全相同的已验证解析发布路径。因此加 review/bypass 模式开关只需在 Pi_Agent_Review 步内分支（bypass 写占位 pi_out.txt 后 exit 0），Publish/Collect/Cleanup 零改动；开关做成 select 参数时，TC UI 改参数值（patches 模式）或 Run Custom Build 覆盖即时生效，回滚不需要紧急 P4 提交。
