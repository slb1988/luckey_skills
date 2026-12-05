# prompt-templates

## 目标状态

找到用户指定或能确证的**模板源仓库**，而不是 Skill 子模块自身。以下路径相对该仓库：四个通用模板 `absorb.md`、`restate-first.md`、`verify-first.md`、`book-to-audio.md` 在 `.pi/global-prompts/`，不重复出现在 `.pi/prompts/`；项目专用的 `opsx-*.md` 只在后者。

| 名称 | 链接 | 目标 |
|---|---|---|
| project | 源仓库的 `.claude/commands/pi` | 仓库的 `.pi/prompts` |
| pi-user | `~/.pi/agent/prompts` | 仓库的 `.pi/global-prompts` |
| claude-user | `~/.claude/commands/pi` | 仓库的 `.pi/global-prompts` |

## 检查

在已确认的根目录核对模板分布，并读取 `.claude/AutomationDocs/Hook/PI_PROMPTS_AS_CLAUDE_COMMANDS.md` 和实际的 `.claude/hooks/ensure-pi-commands-link.mjs`。根、实现或目标不确定就停。脚本针对上表默认用户目录；若客户端实际使用自定义根且与脚本目标不符，不写默认位置来冒充成功。

运行 `node .claude/hooks/ensure-pi-commands-link.mjs --check`，逐行看三个状态而非只看退出码。全部 `ok` 或 `no-host`（未装，跳过）即结束。只要出现 `foreign`、`conflict`、`no-target`、项目与通用模板混放或输出不完整，就报告路径，不执行整组安装。特别是项目链接：底层脚本在写入模式可能重建指向别处的项目链接，不能跳过预检。

## 安装

确有 `missing` / `dangling`、其余目标安全且用户授权时，临写前复查三行；状态与计划一致才运行 `node .claude/hooks/ensure-pi-commands-link.mjs --user`。此命令会触及项目链接和两个用户链接。Windows 目录联接和 macOS 符号链接都由这一个实现维护。不手工建链、复制模板、移动仓库文件或修改 `~/.claude/settings.json`。失败时报告已完成和未完成的路径。

## 验证

- 复查三个目标。用隔离样本重复应用时应为 `ok none` 或 `no-host skipped`，链接身份不变。
- Pi：用安装包的 `loadPromptTemplates`（`dist/core/prompt-templates.js`；`cwd` 分别取源仓库和仓库外的临时目录，`agentDir` 指选定的 Pi 用户目录，`promptPaths: []`、`includeDefaults: true`）。四个通用模板里外各一次；项目模板仅在仓库内各一次。
- Claude Code：新会话中，仓库外用 `/pi:restate-first` 检查模板确实展开；仓库内确认通用 `/pi:absorb` 与项目 `/pi:opsx-*` 同时可见。只检查文件或链接不能声称客户端验收通过。

## 卸载

明确要求单项卸载时先 `--check`。只在能确定是本仓库管理的用户链接时运行 `node .claude/hooks/ensure-pi-commands-link.mjs --remove-user`。脚本会一起处理两个用户链接，包括失效链接；若不能确认某个失效链接的归属，就不要运行。复查用户链接不再存在，项目链接和模板文件仍在。再次卸载无须写入，不递归删除链接目录。

## 已知限制

需要 Node 和源仓库。仓库移动会使用户链接失效；从源仓库启动 Claude Code 的 SessionStart hook 可能修复它们。链接刚建立时命令发现可能滞后一轮，应在新会话验证。不要为了验证而在其他项目执行会写交接卡的 `absorb`。平台运行、模板加载、GUI 命令实际展开分别报告，不互相替代。
