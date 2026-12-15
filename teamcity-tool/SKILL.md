---
name: teamcity-tool
description: >
  TeamCity server operations: lifecycle, config, LDAP/auth, health, logs, REST API,
  agent matching and build chains. Use for TeamCity/TC server, teamcity-server,
  "restart TeamCity", "check TeamCity logs", "TeamCity config", "LDAP TeamCity",
  "build agent", "teamcity data directory", "build chain", "build queue",
  "no compatible agents", "No agent", "override.dep", "reverse.dep",
  "snapshot dependency", unresolved parameters, or TeamCity UI/login/build/agent issues.
  Covers PL_BuildProjectWindows/PL_BuildUgsBinaries (UAT cook, MinIO),
  DirectoryMap cleaner/192h checkout expiry, PLN_FlowAiReview
  (Sync/Unshelve/BuildUE_Windows; historical BuildUE_Linux; Pi_Agent_Review),
  parameter ownership/resolution, same-agent routing, queue bottlenecks,
  and PLN_TaskAiReview failure notifications (TeamCityLogParserInformer/feishu).
compatibility: linux, bash, ps, grep, find, curl
---

# TeamCity Administration Skill

For pyAutomation integrations, consult [pyauto-shared](../pyauto-shared/SKILL.md) for shared evidence, ownership, configuration and safety boundaries. TeamCity is an external execution system, not the authority for the application's business state.

This skill knows how to operate and troubleshoot TeamCity installations across multiple machines. It uses a host fingerprint system to identify which machine it's running on and loads the appropriate configuration reference.

## Step 0 — Identify the machine

Before doing anything else, determine which host you're on:

```bash
hostname
```

Then read `references/host-fingerprint.md` and match the output to the correct section. This prevents operating on the wrong machine when this skill is deployed to multiple servers.

If the hostname is not found in the fingerprint file, treat it as an unknown machine and discover TeamCity:
```bash
find / -name "teamcity-server.sh" 2>/dev/null
find / -name "teamcity-startup.properties" 2>/dev/null
```

Then read the startup properties to find the data directory (`teamcity.data.path`). Use what you discover — don't assume `/data/TeamCity` is the install or data path.

## Reference files

Before acting, read the matching host reference and any relevant topic references:

| Machine | Reference file |
|---|---|
| `auto-server` | `references/auto-server.md` |

Always read the reference file before acting — it contains the actual paths, ports, and credentials for that specific machine. Do not hardcode paths from the fingerprint table; the reference file is the source of truth.

| Topic | Reference file |
|---|---|
| LDAP setup / auth | `references/ldap-config.md` |
| REST API (queries, parameters, queue, buildType settings/并发上限 `maximumNumberOfBuilds`) | `references/rest-api.md` |
| Build chain 参数所有权、override/reverse 解析、隐式 Agent 要求、工作区、安全重排与验证（chain 问题先读） | `references/build-chain-parameters.md` |
| Kotlin DSL、versioned settings 同步模式（PL allowUIEditing 可直改 vs PLN PREFER_VCS 必须改 DSL）、VCS/checkout 与链配置补充 | `references/build-chain-lessons.md` |
| Agent 名称正则、白名单与 Pool | `references/agent-pinning.md` |
| Non-obvious traps（含构建日志清理范围与 ZFS 空间口径、executionTimeout 链级语义/无「无输出超时」） | [references/gotchas.md](references/gotchas.md) |
| 打包管线 (PL_BuildProjectWindows / PL_BuildUgsBinaries / UAT cook) | `references/package-pipeline.md` |
| Checkout 目录自动清理事故 (DirectoryMap cleaner, 192h expiry) | `references/checkout-dir-auto-clean.md` |
| 构建失败排障（Copy Cook Logs / PowerShell 插值、Sync 固定基线校验、UBT mutex；PL_SmokeTest 仅兼容 WinTest1 + GPU 掉卡失败签名）与重编归因（Linux/Windows 链全量重编、增量缓存健康判定） | `references/troubleshooting.md` |
| FlowAiReview 管线耗时画像与瓶颈、编译失败归因（sync HEAD 语义 / adaptive unity 盲区 / workspace reset 机制）、后端 busy 门（设计根因 TC 无链级互斥/取单公平性）与降级放行缺陷、unshelve 独占锁、unshelve 吞他人提交（have 回退 + `resolve -am` 空跑/假成功，须 `resolve -N` 复查）、队列停摆诊断 | `references/flow-aireview-pipeline.md` |
| TaskAiReview 失败通知链路（TeamCityLogParserInformer 归因/路由语义、latestCL vs unshelve CL 身份陷阱） | `references/task-aireview-notification.md` |
| AiReview 工具链本地模拟测试（Collect/Runner/Publish 分工、Runner cwd 硬性前置、copyfile SameFileError 根因） | `references/aireview-local-test.md` |

Read the relevant reference before acting on that topic.

## Common workflows

### Service management

Always use `runAll.sh` (from the installation `bin/` directory) to start/stop, as it handles both server and agent:

```bash
# Stop
cd <install-dir> && bash bin/runAll.sh stop

# Start (background)
cd <install-dir> && nohup bash bin/runAll.sh start > /tmp/teamcity-startup.log 2>&1 &
```

Verify with `ps aux | grep -E "teamcity|TeamCity" | grep -v grep`. Expect at least the restarter, server JVM, and agent JVM processes.

### Config inspection

All runtime config lives under `<data-dir>/config/`. The data directory is NOT necessarily the same as the install directory — always check `teamcity-startup.properties` for `teamcity.data.path`.

Key files:
- `main-config.xml` — server identity (UUID, root URL)
- `database.properties` — database connection
- `ldap-config.properties` — LDAP integration
- `auth-config.xml` — authentication module registration
- `_auth/` directory — individual auth module XMLs

### LDAP activation

If `ldap-config.properties` does not exist in `<data-dir>/config/`, LDAP login is inactive even though the `ldap` plugin loads. See `references/ldap-config.md` for the full guide.

Quick start:
```bash
cp <data-dir>/config/ldap-config.properties.dist <data-dir>/config/ldap-config.properties
```

TeamCity picks up changes to this file automatically — restart is only needed if the file didn't exist before.

### Log inspection

Primary log location: `<data-dir>/logs/teamcity-server.log`
Secondary (may be symlinked): `<install-dir>/logs/teamcity-server.log`

Search patterns:
```bash
grep -i "ldap\|error\|exception\|warning" <log-file> | tail -50
grep -i "plugin" <log-file> | grep -i "load\|init\|fail"
```

### Agent management

Agent config: `<data-dir-adjacent>/buildAgent/conf/buildAgent.properties`
Check `serverUrl` is correct and agent is connected.

Agent-level environment variables: any `env.X=value` line in `buildAgent.properties`
is exported as env var `X` to all build processes on that agent. The agent watches the
file and hot-reloads it; after reload it pushes updated parameters to the server
(`Updating agent parameters on the server` in teamcity-agent.log). A manual restart is
the deterministic path for picking up changes: `bin/agent.sh stop` (graceful, exits
when idle) then `nohup bin/agent.sh start`.

### Build chains

先读 [Build chain 参数与验证](references/build-chain-parameters.md)，再修改配置：

1. 从具体 Flow build ID 递归展开依赖，区分单节点兼容性、同机组交集和 Agent 空闲状态。
2. 为每个参数确定唯一业务入口与解析上下文；Flow 下发分支/CL，目标 Agent 解析本机路径。
3. 先用 echo-only 链断言实际值，再验证真实 Sync/Unshelve；不拿生产 CL 反复试参数。
4. 回报实际 Agent、stream/CL/Root、配置 revision 和各阶段状态；匹配成功不等于全链成功。

Composite Flow 不占 Agent；其 Agent 栏为空不是故障结论。显式 requirements 之外，
还要查看 runner/参数引用的隐式要求。已入队快照与当前配置、业务侧 build ID 关联分别核实。

### 相关故障

| 排查场景 | 参考 |
|---|---|
| 允许多台 Agent、Windows 路由与构建机前置条件 | [agent-requirements](references/agent-requirements.md) |
| 评审工具位置、编译日志、warning 漏采与参数遗漏 | [review-collection](references/review-collection.md) |
| 评审暂停、旁路方案与 Publish 约束 | [review-bypass](references/review-bypass.md) |
| Python 编码、P4 参数优先级与构建取消 | [runner-cases](references/runner-cases.md) |

## Troubleshooting build failures

构建失败排障条目（UE 构建 UBT mutex 冲突等）见 [references/troubleshooting.md](references/troubleshooting.md)。

## Important principles

- **Data dir ≠ install dir.** This is the most common pitfall. Always read `teamcity-startup.properties` to find the real config location.
- **The .dist files are templates.** They get overwritten on restart. Always copy to the non-dist version to make changes permanent.
- **Check hostname first.** When this skill is used on multiple machines, the first thing to verify is which machine you're on.
- **Use nohup for starts.** TeamCity server takes time to initialize. Don't block the terminal.
