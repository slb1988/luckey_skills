# env-guard

## 目标状态

找到用户指定或能确证的**源仓库**，而不是 Skill 子模块自身：它含有 `.claude/hooks/env_read_guard/install.py`。以下命令在该仓库根目录执行，Windows 把 `python3` 换成 `python`。

安装后，这台电脑上任何项目里的 Claude Code、Codex、Pi 都拦截三类会把密钥值带进模型上下文的操作：读真实 dotenv 文件、读其他凭据文件、打印环境变量。规则本身见源仓库的 `.claude/AutomationDocs/Hook/ENV_READ_GUARD.md`，这里只管装。

| 名称 | 目标 | 内容 |
|---|---|---|
| guard | `~/.agent-hooks/env-read-guard/guard.py` | 与源仓库的 `guard.py` 逐字节相同 |
| claude | `~/.claude/settings.json` | `PreToolUse` 里有且只有一条本工具的条目 |
| codex | `~/.codex/hooks.json` | 同上 |
| pi | `~/.pi/agent/extensions/env-read-guard.ts` | 源仓库的 Pi 扩展，提示里的命令换成本机实际路径 |

## 检查

```sh
python3 .claude/hooks/env_read_guard/install.py check
```

只读，输出一行 `ENV_READ_GUARD_CHECK guard=… claude=… codex=… pi=…`，逐项看状态而不是只看退出码：

- `ok`：与现在安装会写入的内容一致。
- `no-host`：对应客户端的配置目录不存在，跳过。
- `missing`：没装。
- `outdated`：装过，但内容与源仓库不一致，通常是规则更新了。

全部是 `ok` 或 `no-host` 即结束，不执行安装。

## 安装

有 `missing` 或 `outdated` 时执行：

```sh
python3 .claude/hooks/env_read_guard/install.py install
```

输出一行 `ENV_READ_GUARD_INSTALLED …`，每项是 `updated`、`unchanged` 或 `no-host`。

- 先用解释器对源仓库的 `guard.py` 自检，失败返回 `GUARD_SELF_TEST_FAILED`，此时什么都不写。
- 内容相同的目标不写；不存在的客户端目录不创建。
- 不传 `--python` 时沿用已装条目里的解释器，没装过才用运行安装器的那个。要换解释器时显式传 `--python <路径>`，例如 macOS 上不随版本管理器变动的 `/usr/bin/python3`。
- 已有的本工具条目原位替换，其他 Hook 的内容和位置不变。

这些配置文件里可能有凭据。不要读取或打印它们的内容，只转述安装器自己的输出；状态不是预期时照实报告，不手改配置去凑。

## 验证

- 再跑一次 `check`，应全部为 `ok` 或 `no-host`；再跑一次 `install`，应全部为 `unchanged` 或 `no-host`。
- 隔离验证用 `--home <临时目录>`，不要为了测试重装真实配置。
- 客户端是否真的生效要分别实测，文件到位不等于生效：
  - Claude Code：新开会话，读一个不存在的受保护路径，应返回 `CREDENTIAL_READ_BLOCKED`。
  - Codex：先在 `/hooks` 里审核并信任新增条目，再新开任务。
  - Pi：`/reload` 或重启。

## 卸载

```sh
python3 .claude/hooks/env_read_guard/install.py uninstall
```

只删两份配置里本工具的条目和两个安装文件，其他 Hook 保留。源仓库的项目级保护不受影响。再次卸载不写任何文件。

## 已知限制

- 需要 Python 3.9 以上和源仓库。已在 macOS 上实测安装、检查、重复安装零写入；Windows 路径只有单元测试覆盖。
- 自定义 `CODEX_HOME` 等非默认配置根不会自动识别，用 `--home` 指向其上级目录。
- 其他工具整体重写 `~/.claude/settings.json` 时可能丢掉这条 Hook，`check` 会报 `missing`，重装即可。
- 这是防误读，不是隔离边界，覆盖范围和绕过方式见规则文档的「安全边界」。
