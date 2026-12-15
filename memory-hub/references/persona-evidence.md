# 画像提示、证据引用与创建权限

Dashboard `#review-prompts` 管 6 个 prompt，改「什么样的人信息进画像」只动其中两个，其余无关：

| prompt | 职责 | 与人物画像的关系 |
|---|---|---|
| `intake-filter` | 关卡 1 入库拦截 | 无关 |
| `extraction-preview` | 关卡 2 抽图谱实体 | 只产图谱 Person 实体（检索可见），不进画像 |
| `decision-mining` / `profile-synth` | 画像提案 | **画像内容的唯一来源** |
| `quote-synth` / `memory-evolution` | 语录归纳 / 记忆演化 | 无关 |

画像链路：insight run 把「daily input + 本账号全部 user_id 的记忆」喂给这两个 prompt → 产出**提案** → 人审通过才写入画像 facet。

- **facet 强制 EvidenceRef 校验**：画像事实不能手工空写，必须走「记忆 → 该人物的 insight run → 提案 → 审批」证据链。
- **创建 person 是 admin-only**（dashboard 人物中心，agent token 无权）：`kind=child` 自动启用 minor_strict；需锚定账号、设 `hub_user_id`，并先把该 id 绑进账号 user_ids——否则它的记忆不会进入自己 insight run 的输入。
