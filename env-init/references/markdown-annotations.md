# markdown-annotations

## 目标状态

一套标记服务于编辑器和模型。以下三个围栏是随附脚本读取的规范：第一段是快捷键，第二段是当前规则，第三段**仅用于精确识别旧版**。不要从某台机器完整复制配置。

```json
{
  "key": "alt+m",
  "command": "editor.action.insertSnippet",
  "when": "editorTextFocus && editorLangId == markdown && editorHasSelection",
  "args": { "snippet": "{==${TM_SELECTED_TEXT}==}{>>改：$1<<}$0" }
}
```

```markdown
## Markdown 批注

处理当前 Markdown 稿件时，以最新保存的源文件为准。`{==文字==}` 标出用户手动修改或圈定、已经确认的新变动。看到实际批注就处理，不必另等指令或再次确认，也不要用旧稿覆盖手改。

- 只有标记，或紧跟空的 `{>>改：<<}`：原样保留圈出的文字，只清理标记。
- 紧跟 `{>>改：意见<<}`：按意见修改圈出的文字，必要时整理相邻段落或格式，不动无关内容。
- 紧跟 `{>>问：问题<<}`：在对话里回答，圈出的正文不改。

每条处理完，就在同一轮去掉对应的 `{== ==}` 包裹和 `{>>…<<}` 批注，写回干净的 Markdown，不留批注存档。代码示例中的语法不当作批注；明确要求只读时不写回。
```

```markdown
## Markdown 批注

当我要求处理 Markdown 批注时，重新读取已保存的源文件。`{>>改：…<<}` 表示按批注意见修改紧邻在前的 `{==原文==}`；`{>>问：…<<}` 表示在对话中回答，不改正文。保留批注，直到我确认后再清理。
```

## 检查

从 Skill 目录运行 `python3 scripts/annotations.py check`（Windows 也可用 `py -3`）。输出逐个列出以下目标，无写入：

- VS Code Stable 默认 Profile：macOS 为 `~/Library/Application Support/Code/User/keybindings.json`，Windows 为 `%APPDATA%\Code\User\keybindings.json`。有多个候选时不要选第一个。用户确认默认 Profile 才传 `--default-profile`；指定某个 Profile、便携版或自定义 user-data-dir 时，先在该 Profile 打开 **Preferences: Open Keyboard Shortcuts (JSON)** 确定实际文件，把绝对路径传给 `--keybindings "…/keybindings.json"`。所有后续调用保持同一选择。
- Codex：`CODEX_HOME` 或当前用户的 `.codex` 下的 `AGENTS.md`；Claude Code：`CLAUDE_CONFIG_DIR` 或当前用户的 `.claude` 下的 `CLAUDE.md`；Antigravity：当前用户的 `.gemini/config/rules/markdown-annotations.md`（带 `trigger: glob`、`globs: "*.md, **/*.md"` frontmatter 的独立规则文件，按需加载、不占全局常驻规则预算）。根据实际存在的配置目录判断宿主（Antigravity 检查 `~/.gemini/config`，`rules/` 目录仅在写入时按需创建）；优先级更高的 Codex 全局 override 有内容时报告，不偷偷改 override。
- JSONC 中已有相同绑定、Markdown 中已有规范节、Antigravity 规则文件与规范一致，均视为就绪，即使并非本 Skill 安装。不能证明互不重叠的同键绑定、同名自定义节、已存在的非托管 Antigravity 规则文件、损坏的标记或无法可靠解析的文件视为冲突。

## 安装

明确应用且预检无冲突时，运行同一脚本 `apply`。它只插入一个 JSONC 对象、追加一节 Markdown、局部升级与上述旧版完全一致的节，或为 Antigravity 创建独立的带 frontmatter 规则文件（归属注释放在 frontmatter 之后，避免破坏 YAML 解析）。只给实际新增/升级的片段附上所有权注释，便于日后区别于用户原有配置；现成的相同内容不补标记。保留注释、尾逗号、换行、无关快捷键和其他标题。不要用全文件格式化或强制覆盖绕过冲突。

## 验证

重复 `check`，四个目标应为就绪或宿主不存在而跳过。实机可在一次性 Markdown 文稿选中文字按 macOS `⌥M` / Windows `Alt+M`，应展开同一片段；新模型会话中检查空意见保留手改、改意见落实、问意见只答，处理后清理实际标记，示例不变。文件检查与客户端实测分别报告。

## 卸载

明确要求后用 `scripts/annotations.py uninstall`（与安装用相同 Python 和路径参数）。只撤销仍与规范一致、有所有权标记的内容：升级的旧节恢复原文，Antigravity 托管的独立规则文件删除文件本身（保留 `rules/` 目录和其他规则）。原有等价配置不动，已手改的托管片段报冲突。保留共享文件本身和无关内容，再次卸载零写入。

## 已知限制

需要 Python 3.9+；缺少时报告，不替用户安装。默认路径不是客户端探测 API；编辑器已经安装但从未创建用户目录时先让用户初始化该客户端。可能相交但无法判定的 `when` 表达式宁可报告冲突，不猜优先级。Windows 路径样本与实际 Windows 快捷键验证不是一回事。
