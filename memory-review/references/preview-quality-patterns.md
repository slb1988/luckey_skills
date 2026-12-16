# 常见预览质量模式

| 模式 | 处置 |
|------|------|
| 自环边（`user -HAS_PREFERENCE-> user`、`x.vue -FIXES-> x.vue`） | remove 该边后 approve |
| Orca 派发模板污染：`orca(Project)` 被当作评审对象项目的属主 | remove 实体（级联清边） |
| Memory Hub 服务端自身实现事实错挂 `graphiti` 实体（实证 01a12ca5：`extraction_approval_queue` SQLite 表、批准排队/drain 是 Hub 服务端改动，预览抽成 `graphiti -IMPLEMENTS-> extraction-approval-queue`） | 组件边界归属错误——`graphiti` 是 Hub 使用的图谱库，不是 Hub 服务层改动的属主；remove 该实体级联清边，重拉新快照核对后再批 |
| 预览 0 边 | 边数只是厚度提示，不是模式门禁；按下文核对实体摘要承载的事实与正文增量 |
| novelty=evolution（演进链 SUPERSEDES/REFINES 旧记忆） | 演进有保留价值，但仍须核对当前正文及预览；它不认证事实真伪或完成状态 |
| 个人偏好类记忆（硬件选型、购物兴趣） | 可批；这类画像是设计内的记忆类型 |
| `DECIDED` 边错挂 Person（`项目 -DECIDED-> 女儿/家长`，target 应是决策实体而非人） | 按三元组 remove（一个三元组可覆盖多条同三元组重复边），保留其余预览 approve curated |
| 整个预览只有 Orca 派发模板实体（`orca` + 派发约定），正文实际内容零抽取 | curated/original 都会灌噪音（original 正文大半是模板原文，Graphiti 重抽同样撞上）；建议 reject 或升级人工 |
| `orca` 实体不一定是污染：正文真实主题就是 orca 本身（如 Orca Arguments 配置机制）时合法 | 看正文主题而非实体名，勿误删 |
| 同一编码规则在多个 Linear 工单上被重复验证（换工单重述同一事实）、或正文只含单张工单的完成状态 | novelty 不保证覆盖同队列条目，须跨条目横向比对：通用规则只留最佳一份主记录，其余 reject；单工单完成状态按短期状态 reject |
| 正文/预览含事实性错误（校验条件写反、结论已被线上最终版本证伪或取代） | reject；需要留存时以修正版重投，勿批带病版本——错误事实入图谱比丢记忆危害大 |
| project/user 归属错误（worker 误标对话主体、记忆落错 project） | 不能原地带病批准：先向目标**物理 group** 重投干净摘要并验证 memory/episode 的 `group_id`；原条仍待审则 reject，已 indexed 则走 admin invalidate |
| 演进链兄弟条目对同一对象的归属事实矛盾（同批 c85 记备份任务建在 HBS 3，c94 实体写成 AList 托管且 `alist -RUNS-> 任务`） | novelty 演进分析（SUPERSEDES/REFINES）不标矛盾，须横向核对链条内事实一致性；删带病条目的错误归属实体（级联清边）后 approve，保留该条核心增量事实——两条都带病批会同时制造矛盾事实 + 同对象双节点 |
| preview 从正文提及的前身/参考链接脑补派生关系（正文是“替换/不更新了”，却抽成 `songloft -BASED_ON-> xiaomusic`） | 删幻觉源实体级联清边（或按三元组 remove）；顺带避免与同批同名异型实体（如 xiaomusic Project vs Service）被合并 |
| 同一对象的实体名变体横跨同批多条目（`project-lungfish`/`projectlungfish`/`ProjectLungfish`），且变体是预览的主实体 | 不要用 removals 删主实体（会掏空预览）；正常 approve。待 memory `indexed` 后重查目标物理 group，只有实际仍存在的独立节点才列为 `/graph/edits` merge 候选；preview 名称可能在批准重验或 Graphiti 写入时归入 canonical，不能凭审核包假定图上已生成同名节点 |
| 同一 session 的逐字重复蒸馏（scan 元数据中 memory/session ID 相同，相隔分钟级产出两条正文近乎逐字相同的待审记忆，非演进关系） | 扫完 packet 后按 session 元数据聚簇核对；逐字重复不适用「演进链自行去重」，应二选一——保留预览完整的那份，预览失败的那份 reject（实证：01a1261e/01a12628 同为 pi:maindev:01a1257f… 相隔 10 分钟） |
| novelty=duplicate 撞红线（禁止自动 approve），判断是否可 reject | 先 memory_search 逐条验证正文事实是否已在图谱逐字覆盖：已覆盖 → reject 零知识损失，rationale 写明验证证据；检索不到确认记录、且所称约定无书面源头（对应仓库无 SKILL.md/AGENTS.md）→ 不拒不批，留队列升级人工。duplicate 比对候选含更早的同队列在途条目，那份若被拒知识就真丢，故判定为 duplicate 本身不证明图谱已持久化（实证 2026-10-19：5 条 duplicate 中 4 条验证覆盖后安全 reject；1 条「助手不执行提交」约定图谱无记录、仓库无出处，升级人工） |
| 非 canonical 实体写法成对出现（`Memory Hub`/`memory-hub`、`xiaoyingtao`/`小樱桃`、`Chat Hub`） | 机制已接管大部分：preview 落库前机械规范化（NFKC+空白折叠+重名合并），casefold/normalized 唯一候选自动进别名管理页待审（approved 后批准重验自动改写）；漏网的仍按外科清理统一改到图谱 canonical 写法后再 approve |

## 实体摘要也是事实载体

`curated` 使用 `proposed.entities/edges`；实体的 `summary` 本身承载知识，不必借助关系边才有价值。
因此 `0 边` 不等于空预览，`thin_preview → suggest_original` 是机械建议，不是服务端模式限制。
占位边没有关系事实价值，不能用来填补边数。

| 已核验的内容形态 | 模式与依据 |
|---|---|
| 只有实体，但摘要准确、保留实质增量和证据状态 | 可用 `curated`；不为满足边数补造关系 |
| 空预览或预览遗漏正文的核心增量，正文安全且适合直接入图 | 用 `original` 保留正文价值 |
| 正文混有派发模板、引用的旧误报，预览已准确保留有价值结论及限定 | 可用 `curated` 选择干净投影；`original` 会连同原文噪音一起作为输入 |
| 正文和预览均未形成可核验的实质知识 | 保留待确认；切换模式不能补出缺失证据 |

清理预览后需用新快照重审整个剩余投影，包括实体摘要；`original` 不继承预览清理。

## 事实归属与证据状态

正文出处、语义忠实度和 novelty 回答不同问题：正文出处说明“从哪句话抽出”，语义忠实度说明
“谁在何种证据状态下说了什么”，novelty 说明“相对候选有什么增量”。有出处且 novel 的陈述，
仍可能是未经验证的外部断言；不能把它直接升格为已确认知识，存疑时留队列核实。

| 来源陈述 | 投影中应保留的知识状态 |
|---|---|
| 助手建议后续统一使用某方案 | 助手建议，不是用户已批准的固定约定 |
| 用户确认计划，但尚未实施 | 已定计划，不是已完成能力 |
| 本地实现或隔离测试通过，尚未部署 | 已验证的本地范围，不是生产上线结论 |

这些限定是事实本身的一部分，不是可删的叙述修饰；实体 `summary` 与边 `fact` 同样受此约束。
清理错误归属实体会级联删除关联边；只涉及单条关系时可按三元组移除，保留其余有效知识。

## 一次性内容

关卡 1 放行不等于有长期价值（2026-12 历史决策取证：已批准预览 8.6% 带计划/提案边且全部 indexed、
无一失效；61 条把注入的 SKILL.md 当首个用户目标）。

- 计划/提案类边（`PLANS_TO_*`、`PROPOSED_FOR`、`SUGGESTED_FOR`、`RECOMMEND*`、`CONSIDER*`）一律移除；
  加注「尚无确认」不是保留理由，方案落地后由实施会话产生事实。
- 清理后正文实质只剩以下内容且有依据时带 rationale reject，拿不准留队列：
  - 「CL xxxx 待提交 / 待部署」等短期状态；
  - 未采纳的助手建议/计划（scan `unadopted_proposal`）；
  - 一次性事件复盘（`incident_retro`：助手自我检讨、跑偏归因），事件经过不入图；
  - 注入的 SKILL.md（`skill_template`）或已写入仓库规则文件的内容：规则文件是权威来源，grep 核到
    已写入时，正文里「尚未修改」等过时状态入图只会与现状矛盾。
- 同一回合（`segment:` supersede_key）已有更完整新版本：服务端 auto-review 以
  `newer_segment_version` 转人工，旧版本通常可拒（先确认新版本未被拒）。

## ai-review 归属混淆

`ai-review` 在 pyautomation/TeamCity 语境指代码评审服务，不是 Memory Hub 的抽取/实体归并审核系统。
正文涉及“审核其他系统实体”时，preview 可能把被审核对象错抽成审核系统本身，继而将
`_normalize_extraction`、preview/novelty 改进等 Memory Hub 事实挂到 `ai-review`。
这是实体语义/归属错误，不是名称变体；已有/同名 canonical 不能证明归属正确，
须结合正文主题、实体摘要及边的实际属主核对，不能直接按别名合并。

## novelty 候选可见范围

**novelty 候选的可见范围**：比对候选 = 已入图谱记忆 + 严格更早的同队列在途条目（最多
2 个槽位，service.py `_memory_evolution_candidates`）——同批**晚到**的重复仍互不可见，同一事项
的 worker 侧 + 编排侧两个会话可能都被判 novel。判了 novel 不代表
队列内无重复；扫完 packet 后需在同批条目间横向比对 project/正文关键词，重复的二选一
（通常拒预览更差的那份，拿不准就留队列升级）。
但「二选一」只适用同组/同 scope：跨组副本（如 worker 侧落 admin_sun、编排侧落 obsidianvault）
各自索引进不同图谱，不构成同图重复；各侧正文有独有内容（编排账单、竞态根因等）时双侧均可批
（实证：01a12539/01a1253b、01a124f8/01a124f9 双侧批准并 indexed）。

## 已有实体高频出现

「preview 高频出现图谱已有实体、看似无增量」是机制性噪音而非数据 bug（2026-09-06 线上取证：
Top10 高频实体 100% 已在图谱）。根因四叠加：① preview 盲抽——LLM 只看 distilled_content，无图谱
上下文（service.py:2021-2054）；② detail/UI 无 per-entity 存在性标注（store.py:1145-1204）；
③ novelty 是事实级判定，不查实体增量；④ curated 批准无存在性检查，实体清单渲染成自然语言 episode，
合并交给 Graphiti 写入侧。审核含义：实体已存在 ≠ 图谱会产生重复，**不要仅因实体眼熟就判 duplicate
或 reject**；老实体可能是新边/新事实的合法端点。另：`_normalize_extraction` 仅 str.strip()（无
NFKC/casefold），线上已出现 `Memory Hub`/`memory-hub` 双节点——外科清理改名时优先对齐图谱 canonical
写法。已否决的方向（勿再提）：全实体名单注入 prompt（token 膨胀+注入风险）、「0 新实体+0 新边」硬判
duplicate（误杀）。完整排查：`.claude/plans/MemoryHub抽取审核重复实体排查.md`。
