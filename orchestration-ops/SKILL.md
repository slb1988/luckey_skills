---
name: orchestration-ops
description: "用户明确要求「用 Orca 编排」「通过 Orca 派发到目标目录执行」，或需要协调 Orca worker、监督 DAG、收尾派发、核算编排 token 与成本时使用。即使主营任务是用其他工具分析、开发或优化，指定 Orca 为执行方式就与业务技能并选。本技能补充 orca-coordinator 的 dispatch/wait/ack/settle/usage 纪律；命令语法以 `orca skills get orchestration` 和 `orca COMMAND --help` 为准。仅有 ws: 工作区名不触发。"
---

# Orchestration Ops（overlay，不克隆官方指南）

官方编排指南是版本匹配二进制分发的：**命令语法、flags、恢复流程一律实时查
`orca skills get orchestration` / `orca <cmd> --help`**，不要凭记忆或本文件猜。
本文件只装官方指南之外的增量纪律与外挂工具。

<memory category="core-rules">
stablyai/orca 的全局 skills（orchestration / orca-linear / computer-use）已是「发现 stub」分发：`~/.agents/skills/<name>/SKILL.md` 只剩 stub，完整指南由 `orca skills get <name>` 在运行时按本机 Orca 版本加载（旧版全量本地 SKILL.md 已被上游移除）。推论：(1) 不要把本地 stub 当文档真源引用其细节；(2) 不要在 `~/.agents/skills/` 内写本地注解——更新/重装即被上游覆盖；增量纪律一律落本仓库 skill。
</memory>

## 编排纪律（五条，2026-09-20 定版）

1. 调查类 worker 的 spec 直接授权「用仓库内凭据做只读实测探针」，探针不进协调者会话。
2. 用户连续迭代期 `worker-retain` 实施 worker，增量任务用 `--terminal <handle>` 复用原终端；
   确认不再迭代才 release。
3. 编辑 worker 写过的文件前必先 re-read 目标行，不靠记忆猜 oldText。
4. spec 长文一律 write 落文件 + 读文件传入（env-read-guard 拦命令串里的字面 dotenv 文件名）。
5. worker_done 后处理整批 Delivery 的每条消息再 ack；question 必回，release 前校验
   taskId+dispatchId。

<memory category="core-rules">
- `worker-start --spec` 可不建 task 直接派发，但前提是发起终端已绑定 Run；未绑定时派发失败、
  不建 run（事后表现为 run 列表没有新 run）。直派顺序固定为：建 Run → 绑定终端 → worker-start。
  排障时看派发输出的头部报错，tail 截断会漏掉。
</memory>

<memory category="troubleshooting">
`npx skills` 更新器报「没有有效记录 / 技能已是最新，不做更改」但内容明显过期时，根因通常是 `~/.agents/.skill-lock.json` 缺该 skill 的 source 记录——更新器按锁文件比对，无记录即跳过。修复：`npx skills add https://github.com/stablyai/orca --skill <name> --global` 重装，重写锁记录（source/hash/updatedAt），用 `skills list --global` 验证。安装输出尾部 `"PromptScript does not support global skill installation"` 为无害报错：18 个 agent 安装目标中仅此一个不支持全局安装，主目录、锁文件及其余目标均正常。
</memory>

<memory category="troubleshooting">
Orca automation（app 定时任务）以交互式 TUI 拉起 pi 的机制是把 prompt **内联拼进 cmd 命令行**
`pi "<prompt>"`：prompt 含换行时 cmd 在第一个换行处切断——首行被当作完整命令执行（行尾自动
闭引号）成为 pi 的唯一首问，其余行只被敲进已启动的 pi TUI 编辑器、从不提交（terminal-history
原始日志可实证，`<>` 显示为 cmd 转义 `^<^>`）。**automation prompt 必须写成单行**；排查
「自动化只回复没有任务 / 任务文本躺在 pi 输入框未提交」先查 prompt 换行，pi 侧没有可兼容的余地。
memory-hub 的 `no-recall` 标记是全文正则、任意位置生效（agent-integration.md v37），并进同一行
即可，`^<^>` 转义不影响匹配。另一独立已知坑：无人值守时段 pi TUI exit 1 被 Orca 误记
`dispatch_failed`（假失败，任务实际已成功），见 daily-report/references/scheduled-automation.md。
</memory>

## orca-coordinator 外挂

脚本：`<skill 目录>/orca_coordinator.py`（Python 单文件，stdlib）。

```bash
python <skill目录>/orca_coordinator.py dispatch --worktree "path:D:\work\..." --spec-file <spec.txt> [--agent pi|codex|claude] [--model <id> [--effort <level>]] [--terminal term_x | --task task_x --retry-of ctx_x] [--run run_x]
python <skill目录>/orca_coordinator.py wait [--timeout-ms 900000]   # 滤心跳、整批原文、不自动 ack
python <skill目录>/orca_coordinator.py ack <deliveryId>              # 整批处理完后显式 ack
python <skill目录>/orca_coordinator.py settle <ctx_x> --mode reuse|retain|release [--force]
python <skill目录>/orca_coordinator.py usage <run_id> [--objective "..."] [--coordinator-session <path>]
```

- `--model` / `--effort` 只在新起 agent 终端时生效（如 `--agent claude --model claude-opus-5-5`），复用 `--terminal` 时 Orca 会拒绝；用户点名模型才传。
- `dispatch` 只启动不阻塞（扇出：先全部 dispatch 再统一 wait）；receipt 与 spec 存
  `~/.orca-coordinator/runs/<run_id>/`。
- `wait` 输出整批 Delivery 原文；批次里每条消息处理完才 `ack`。
- `settle` 先查 worker-list 确认非 in_progress；迭代期默认 `--mode retain`。
- `usage` 只认 worker 会话中 Orca 派发头里的 **task + dispatch**，不拿正文提及、相同 task 或相同金额配对。复用终端按派发切段；实际发起了模型调用的失败尝试照计，未找到派发头或匹配到多份会话则标 `unknown`、不计入合计。协调者须有本 run 标记与 worker 时间上界，否则不计。
  产出 Markdown 账单、`~/.orca-coordinator/bills/<run_id>.json` 和按 run 更新的 `bills.jsonl`；金额仅为 Pi 记录值，Codex 金额未计。Codex 命中率 = cached/input（input 含 cached）。
- 日志：每次调用追加 `~/.orca-coordinator/logs/YYYYMMDD.log`（命令、耗时、rc、心跳计数）。

## 汇报约定

每次编排收尾向用户汇报时附 `usage` 账单（workers + coordinator + 合计），让用户对成本可见、
可迭代。
