# 项目映射、预热、Judge 证据与中断处理

新增/修改「目录 → project」归并映射：直接改 state dir 的 `project-aliases.json`（Windows 本机 `C:\Users\admin\.local\state\memory-hub-hook\project-aliases.json`，POSIX `~/.local/state/memory-hub-hook/project-aliases.json`）——它就是本机实际生效的文件，hook 与 upload_sessions 运行时直读、改完即生效、无需 install；保持 `version` 与模板一致 check 即绿（check 只比对 version，不看 aliases 内容差异）。

Hook 链路有三个独立验收层级：① installer/check 只证明配置就绪；② trace/SQLite spool 持久记录证明本机已捕获并入队；③ Hub session version + full-session 文件证明远端上传完成。不得把 `check ok` 当作端到端收集成功；memory 尚在审核态不等于上传失败，只要 file/session 已入 Hub 即表示收集链路完成。

MainDev `Tools/AiReview` 内的 Memory Hub 客户端是 CI 专用分支，只做受控召回并关闭普通 capture；地址、超时、重定向和凭证策略也为 CI 特化。它与本 skill 的通用 Claude/Codex/Pi 会话采集客户端是两个兼容面，不可互相覆盖或拿 AIReview 副本作为开发者安装源，尤其不得把 CI 凭证策略带到用户机器。

Pi v30 与 Claude/Codex recall 对纯寒暄/单独测试词做客户端快速跳过：不请求 Hub、不写完成 marker，同 session 后续首个有效任务仍会召回。有效短任务保留原意，不再因字符数过短而替换为宽泛项目背景；排查旧副本仍把 `hi` 改写成「项目概况/架构/决策」时，先看 trace 的 `ext_version` 并重跑 install。

查询级 Judge 重实现契约（已定版；实现/部署状态须另验，旧 Pi v31 / Judge v15 客户端降级链已否决）：
- prompt 中的 `ws:<id>` / `project:<id>` 是当前 project 的**追加 scope**；Pi v32/共享 Python 客户端只从任务意图段提取（不扫粘贴日志），应用既有 project alias、按出现顺序去重、排除当前项，最多 8 个，通过一次请求交给服务端统一鉴权/合并候选/Judge；领先 `project:` 也不再替换当前 scope。手工工具的 `project` 参数仍可显式选择主 scope。
- 服务端独占 A/B 两阶段：A 产出需求槽位与证据判定，B 只基于 A 的结构化结果综合最终可注入证据。
- 任一阶段失败或 B 结果不可靠都返回空上下文；客户端不得降级注入 `injection_results` 或原记忆，宁可不注入。Pi 将该状态显示为 suppressed，并明确禁止 agent 自动重试。
- Hook 固定请求 `include_audit=true`：同一响应下发 scope、A/B 结构化结果、来源映射、模型/耗时/尝试/状态，不新增 LLM 调用；不下发思维过程。客户端详情文件原样保留这些字段、Hub 完整响应、全部 facts/provenance 与最终实际上下文，但只有 `injection_context` 进入模型。

证据协议补充 → [查询级 Judge 的证据引用与适用范围](api-notes.md#查询级-judge-的证据引用与适用范围)。

查询级 Judge 的证据审计不能只看 `completed` / `outcome=injected`：这些状态不证明线索适用于当前问题。
`status=unknown` 且 `source_ids=[]` 表示缺证据槽位；“本次召回无可验证证据，需核对当前代码”
是审核诊断，不是“待核对线索”，不应进入最终上下文。
来源记忆真实存在也不等于相关：相同 C2039/C4996 错误码不能把动画 API/include 的修法认作 Niagara/RDG 的“已确认”答案。
错误若同时出现在服务端 Stage B `injection_context` 和客户端 `context`，应定位服务端 A/B 证据判定/综合，
而非 Markdown 展示或 JSON 的 `\n` 转义；客户端不应另行改写服务端证据来掩盖问题。

Pi 扩展 v22+：用户用 `/skill:name` 显式指定 skill 的首轮 prompt **跳过自动预热检索**——pi 会把 skill 展开为 `<skill name="…" location="…">` 块注入 prompt 开头（裸 `/skill:` 未展开命令作兜底匹配），扩展检测到即跳过，trace outcome 记 `skipped_skill_invocation` 并照常写 bootstrap-done 标记（同 session 后续不补检索）。排查「首轮预热没跑」先认这个 outcome，是设计行为不是故障；`memory_search` 工具不受影响，skill 内仍可主动检索。

Pi 扩展 v25+：首轮预热（“正在检索并审核历史记忆…” widget）与 `memory_search` 检索**可按 Esc/Ctrl+C 中断**——取消即杀检索子进程、本轮不注入、agent 立即开始；trace outcome 记 `cancelled`，本会话不重试。Ctrl+C 只取消检索并照常透传给 pi（连按两次仍退出 pi）。

Pi 的 `memory_persona_card` 工具可按需读取 Hub canonical card，不提供人物卡 slash 命令；人工查看和修改在 Web 端完成。首轮自动 card 注入只有 `MEMORY_HOOK_PI_PERSONA_CARD=1` 才启用，默认关闭。启用后 card（客户端防御上限 2500 字符）排在 project recall 前；任一请求失败都独立 fail-open 并写 `memory_persona_card` trace，不替代 `memory_search`，也不改变未 opt-in 的默认首轮行为。
