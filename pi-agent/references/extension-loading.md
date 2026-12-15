# 技能未命中、扩展来源、版本对比与 pi-btw 同步

skill-gateway「skill 未命中/未匹配到」且耗时显示 (0.0s)：先查项目根有没有 `SKILL.index.json`。`serverSelect()` 第一步就是读 `<项目根>/SKILL.index.json`，文件缺失时直接 return null，**根本不发网络请求**，所以耗时恒为 0。判据看审计日志 `.pi/extensions/skill-gateway/.audit/skill-gateway.jsonl` 里是否每轮都是 `index_missing` 事件。索引由生成器产出（MainDev 用 `.claude/build-index-unreal.js` + `skill_index_gen.bat`，v3.0.0 格式；ObsidianVault 长期没有生成器，gateway 从启用起一直空转）。另外两项目的 `.pi/extensions/` 会漂移：同名扩展（skill-gateway、dynamic-workflows、auto-skill、a2a-mentions、plan-mode、team-profile）ObsidianVault 曾落后 MainDev 一个多月；从 MainDev 覆盖同步时**保留 ObsidianVault 独有的 `workspace-routing`**。

跨仓库 `.pi/extensions/` 对比方法论与漂移现状（2026-09 全量比对，报告见 `.claude/plans/pi-extensions-sync-review-2026-09.md`）：
(1) **先归一化再 diff**——MainDev（P4）侧全为 CRLF 行尾，裸 diff 会全文假报，须 `--strip-trailing-cr` 归一化；
dynamic-workflows 还要再归一化 import 后缀（`.js`↔`.ts`），否则假装有差异。
(2) 漂移方向已反转：本仓库对所有同名扩展持平或领先，不存在应从 MainDev 拉取的项；禁止整目录覆盖，须逐扩展判断。
(3) 有意分叉勿“修齐”：skill-gateway（本仓库已 config.json 配置化 env>config>兜底 + resume/fork reset；MainDev 仍硬编码；
地址 10.77.77.4 vs 192.168.2.13 分叉属有意）、a2a-mentions（本仓库领先一代：协议 v2、附件上传、事件日志）、
dynamic-workflows（显式 .ts 导入启动优化仅本仓库有，见其 SKILL.md 本地 delta 第 9 条——从 MainDev 覆盖即回退）。
(4) 本仓库独有扩展全量清单：chat-hub、workspace-routing、pi-btw、extension-deps-doctor。

把 npm 发布的 pi 扩展（或 narumiruna/pi-extensions monorepo 里的包）vendor 进项目 `.pi/extensions/`：构建后只需拷 `dist/ + package.json`——pi loader 靠子目录 package.json 里的 `pi.extensions` 字段（如 `["./dist/index.ts"]`）自动发现并加载。在扩展目录内装依赖必须 `npm install --omit=dev --legacy-peer-deps`：`@earendil-works/pi-ai|pi-tui|pi-coding-agent|pi-agent-core` 由 pi 运行时 virtualModules/jiti alias 提供，**不能落进扩展自己的 node_modules**（不加 --legacy-peer-deps 时 npm 会把 peerDeps 自动装进扩展目录，多余且可能冲突）。加载失败信号是 `Failed to load extension "<path>"` diagnostic；冒烟：`pi -p "reply with just: ok" --no-session` 无该错误即成功（TUI-only 命令如 /btw 需进 TUI 实测）。完整迁移 runbook 见 `.team/sunlaibing/mods/pi-agent/pi-agent-extensions-migration.md`。

pi-btw 扩展同步基线：从 narumiruna/pi-extensions 的 commit `0eb67035f39790033c42be200999847cf620ce0d` 迁移 + 二次修改而来；上游本地 clone 在 `/Users/sun/Documents/GitHub/pi-extensions`。**项目内入口固定为源码优先**：`package.json` 的 `pi.extensions` 指向 `./src/index.ts`（`src/` 下 10 个原始源文件是本地权威源码，pi loader 直接加载 TS 源码），`dist/index.ts` 只作上游构建产物保留、必须保持未修改——本地修复一律改 `src/`（如 UI 修复在 `src/fullscreen-ui.ts`），禁止把修复落在 dist bundle。**同步官方更新的流程**：上游 clone `git fetch` → `git diff 0eb67035..<新基线> -- packages/pi-btw/` 找出官方 diff → 按迁移 runbook 落地（保留本地二次修改）→ **修改前必须先给用户 review diff**（硬性规则）→ 同步完更新基线 commit 记录。
