# 技能索引漏检、不可用与遗漏映射

- SKILL 索引类漏检根因（Review 834 / MainDev CL 134117 查明）：pl-review 规则虽有 SKILL.index.json 专项（hash 比对、手改打回），但对 `.GUI/data` 三个行号拆分文件零条款；Collect/MergeGate/Runner/Publish 与后端 evaluate_ai_policy 全无任何索引一致性确定性检查（grep 零命中），唯一防线是 LLM 自觉。
- 规则只链接未内联的契约文件（references/skill-index-format.md）时，低思考档位模型（kimi-k3 thinking=low）实测从未 read 该契约、也未取索引文件 diff，仅 wc -l 查行数即放行——关键契约必须内联进规则正文，或由确定性检查兑底。
- 续评轮会短路：声明「manifest 一致，沿用首轮结论」即不再重新核对，首轮漏检在续评中必然延续。修复方案见 ObsidianVault 仓 `.claude/plans/AiReview-SKILL索引一致性确定性检查.md`。

- SKILL_INDEX_CHECK=unavailable 降级根因（Review 1097 查明）：DevOps 侧确定性检查自 CL 1851（2026-09-22）在线，但 Collect `_run_builder_probe`（`AiReviewContextCollect.py:995-1001`）用 #head 生成器跑 `--out-dir` 探测，而 MainDev head 生成器无 argv/--out-dir 处理 → 探测 fixture 被就地写入 `.GUI/data` → fail-closed 判 `builder_unsupported`。根因是生成器 --out-dir 能力（原 CL134180）pending 被删、从未入库；修复 = 重建生成器 CL（--out-dir rootDir 零写 + --strict），落地后 unavailable 降级直接消失。
- 五态契约无闸门（现行规则自 CL 134397 入库）：`unavailable`/`skipped` 态只规定人工四点核对义务，无 severity floor、无「未验证→不得 approve」条款；检查点 1 失败无 severity/verdict 映射（四点中仅检查点 4 手改痕迹写了直接打回）。模型在 unavailable 下披露「未核对」后给 low 严格符合规则字面——压低 verdict 须在 Publish 做确定性兜底（unavailable+触索引 → 强制 high+reject/risk100），只改规则文本不够。
- 幽灵条目事故实证（检查点 1 描述的事故真实发生）：audio-grill、audio-qc-workbench、yue2-workbench 三个 SKILL.md 从未在 depot（p4 fstat 实证），系脏工作区扫描进索引；下一班重生成（SKILL.index.json#564 / CL 136104）全部静默消失。凡是「新增条目但 file 本体不在本 CL」必须 p4 fstat 核 depot 存在，确认不在 = 至少 high+reject。
- 修复计划已更新于 `.claude/plans/AiReview-SKILL索引一致性确定性检查.md`（MainDev 生成器重建、pl-review 规则 6 处修订、Publish 确定性兜底、2026-09-22 起触索引且 approve 的窗口审计）。

- SKILL.index.json 漏映射「评审未发现」根因（Review 1345 / MainDev CL 137630 查明）：提交入库的索引本身干净（p4 print @CL 实证新模块条目齐全）；脏索引产自作者本机 pending CL——MainDev `.codex/skills` 是指向 `.claude/skills` 的 junction，sync 中针对 `.codex` depot 路径的删除操作会物理删掉共享文件，而 `p4 have` 仍记旧 rev，普通 sync 拉不回（`p4 diff -sd` 查 missing、`p4 sync -f` 恢复）；build-index-unreal.js 按盘扫描对缺文件零告警、静默漏条目，据此重建的本地索引一旦提交即把映射真正从 depot 删掉。
- file→index 方向无任何确定性检查：`detect_ghost_entries`（`AiReviewContextCollect.py` L1013）只查 index→file（条目指向不存在文件）；「CL 新增 SKILL.md 但索引缺条目」完全无覆盖。叠加 unavailable 降级（根因见 Review 1097 条）时，LLM 按规则抽查的恰是已覆盖的 index→file 方向，漏检必然放行。
- 闸门透传链：`apply_skill_index_gate`（`AiReviewResultPublish.py` L351）只对 ghost_entries 强制 reject，unavailable/drift/missing 纯透传；后端零引用该字段、不落库、未接入 `_auto_approve_check`，risk ≤ 15 自动放行全程无人工。修复优先级：Collect 补 file→index 覆盖断言 → 后端持久化并接入自动放行闸 → Publish 对 unavailable 强制 needs_discussion → 生成器补 `--out-dir` 根治降级。
