# 依赖短路、首次投递与容量等待

- `PLN_FlowAiReview` 中，Unshelve 失败可使编译节点根本未启动、未分配 Agent；若 TaskAiReview 仍要求与该编译节点同机，即使前置均已结束、允许编译失败后继续，评审仍可永久排队，Flow 无法收口。这是同机锚点缺失，不是 Agent 忙碌。
- 同机约束与失败策略须配对：TaskAiReview 应锚定 Unshelve 同机，Unshelve 失败直接终止链；对编译节点保留顺序依赖及失败后继续评审的行为，不再以可能未启动的编译节点作为同机锚点。
- 配置入口：`ws:autoserver-deveops` 的 `Teamcity_PLN/.teamcity/patches/buildTypes/TaskAiReview.kts`；生产与测试配置须保持上述依赖语义一致。

- 首次评审优先用配置允许的通用兼容候选投递，由 TeamCity 在实际可运行时择机；`get_agents()` 是瞬时状态快照，不是槽位预留或整链兼容性证明，不应据此提前钉死单机。
- 已绑定原生 Pi 会话的 shelf 更新续评有跨轮 Agent 亲和性：`pyAutomation/backend/server/applications/ai_review/ai_worker.py::_trigger_extra_properties()` 读取 `pi_session_agent`，将 `DefaultAgent` 与 `override.dep.*.DefaultAgent` 同设为原 Agent 的精确正则，并携带 `AI_REVIEW_PI_SESSION_AGENT`；不按忙闲改选机器。
- 根因是 `DevOps/AiReview/AiReviewRunner.py` 依赖构建机本地原生 session 文件；未恢复原会话就跨机续接会报 `SESSION_INVALID`。单删机器限制不能保住续接语义，清空会话换机也不是原会话续评。
- 因此其他 WinBuilder 空闲仍可能不兼容：链首 Sync 等被绑定机器，下游等依赖。排查时核 Flow 与 Sync 的有效 Agent 参数及 Review 会话绑定，区分此约束与“同机锚点从未获得 Agent”。
- 已确认的正常容量等待应持续 tick，不因机器全忙耗尽执行预算、误降级或重复投递；无兼容候选/查询失败与容量等待分开。具体查询、轮询版本边界和验收要求独立记录在 [TeamCity 交互](teamcity-interaction.md)。
