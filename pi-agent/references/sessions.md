# 会话扫描与恢复、切换后 ctx 失效、技能命令

`SessionManager.listAll()` 会**递归扫描** `~/.pi/agent/sessions/` 的所有子目录，凡是 `.jsonl` 结尾的文件都会进会话列表——所以批量清理会话时不能把裸 .jsonl 挪进 `backup/` 之类子目录（会以伪项目 `backup` 重新污染列表）。既定约定：打包成 `.tar.gz` 存 `~/.pi/agent/sessions/backup/`，先校验归档再删原件，并在该目录 `README.md` 的 Records 节登记。auto-skill extraction 子会话曾是主要污染源（累计数千个），2026-08 已修根因：extraction 子会话改用 `SessionManager.inMemory()`，不再落盘；之后再看到 extraction 会话说明扩展是旧版，从 MainDev 同步 auto-skill 即可。

编程式续接 Pi 会话（按 UUID resume）时，调用方必须自行预校验 session 文件存在且非空：文件缺失或为空会被 Pi **静默**当作全新会话启动——不报错、不警告，历史上下文直接丢失，无法靠 Pi 的错误信号发现 resume 失败。本地无网络探针 24 项断言验证（2026-09，AI Review 会话续接调研）；应用实例：DevOps AI Review Runner 的 `Review.id ↔ Pi session UUID` 一对一绑定，方案见 `.claude/plans/AIReview会话续接与MemoryHub接入.md` §10。

`/new` 或 `/reload` 后扩展报 `This extension ctx is stale after session replacement or reload`，常伴随 `<boundary>` "turn_end could not resolve the persisted assistant entry ID" 且该轮 user 消息没落盘：pi 会话替换/reload 立即使旧 runner 失效、**不等在途 handler**（`newSession` 的 teardown 会先 `abort()` 故较安全，`reload()` 直接 invalidate），慢 handler（网络选择、LLM 召回）await 后访问 `ctx`/`pi` 必抛。机制细节与扩展侧 try/catch 静默兜底模式见 `.pi/extensions/SKILL.md` 常见问题表；本仓库 skill-gateway/team-profile/audio-feedback 与全局 memory-hub v39 均已兜底（主仓库 commit 6e932ebe，skills 3ca7ea7）。两个排障技巧：(1) stack trace 里的 `chunk-*.js` 文件名与 npm 包 dist bundle 一一对应，可比对确定报错时实际运行的 pi 版本——`pi update` 后已开进程内存里仍跑旧版；(2) 竞态回归脚本在 `.local/pi-stale-ctx-repro/`（RPC 版 repro.py + SDK 版 reload-race.mjs）。

裸 `/skill`（不带参数）不是 pi 命令：TUI 把它当作用户消息发给模型，触发一整轮 run（含全部 `before_agent_start` handler）——`/new` 后紧接输入裸 `/skill` 正是 stale-ctx 报错的触发姿势。真正调技能用 `/skill:<名字>`。
