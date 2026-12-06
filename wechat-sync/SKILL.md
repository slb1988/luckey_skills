---
name: wechat-sync
description: "在 macOS 上同步、搜索、查询及限定导出用户本地微信消息，建立 SQLite 离线网页、精确媒体导入与增量归档；支持本机 API、JSONL、图片 V2 与授权音视频安全适配器。不发送消息、不自动全量媒体同步。"
---

# 微信同步、限定导出与离线网页

## 何时使用

查询本机微信消息、按授权会话导出 SQLite、构建可搜索的离线网页，或补充已精确关联的媒体时使用。本技能不发送消息、不上传、不自动读取所有会话。原采集 CLI 只同步消息，不等于全量媒体同步。

## 本机正式成品：固定目录优先

本机现有正式档案与发布页面统一在 `~/.violoop/workspace/wechat-sync/`。用户要求后续同步、导出和显示更新同一份正式成品，不再创建带日期的生产目录。先读该目录的 `README.md`、`AGENTS.md`；旧日期目录仅为历史回退，不作为当前数据源。

- 全量消息主库：`data/all-current-messages.sqlite3`；已有关联档案：`data/chat.sqlite`；媒体：`media/`；页面资源在正式根目录。不可误用双会话库作为全量网页数据源。
- 后续用户授权同步/更新时，采集与发布是两个步骤：原采集器成功后，确认已授权来源、账号及 schema，再执行正式目录的 `update.sh --source "$SOURCE" --dry-run`，核查后执行 `update.sh --source "$SOURCE"`。只启动原采集器不等于网页数据已更新。来源必须使用绝对路径，不得猜测或擅自扩大账号范围。
- `update.sh` 是全会话事务 upsert，保留来源缺失消息、修订与已有媒体。禁止以复制新库覆盖正式主库，禁止运行旧双会话 incremental 或 bootstrap 覆盖成品。代际变化被拒绝时停下审查，不能绕过防护。
- 服务入口为正式目录 `start.sh`，端口 8876；更新提交后刷新网页即可，无需例行重启。先核对现有服务，避免重复启动。当前启动器监听 0.0.0.0、无鉴权；启动或重启前遵守下文局域网风险确认要求，历史批准不代替新授权。
- 正式成品与通用 viewer.py 的目录结构不同：**不得直接把正式根目录传给通用 `bootstrap/incremental/media/serve --output`**。新媒体只按精确身份和已批准清单适配进正式 `data/`、`media/`，使用锁和事务，保留原件；消息同步不代表媒体恢复，不擅自读取媒体索引密钥或全量扫描。
- 验收包括：全量会话/群聊与消息计数、重复更新幂等、已有媒体保留、网页能读取更新、聊天顶部唯一会话 ID；不要只验两个测试会话。具体命令和限制以正式目录 README 为准。
- 这不是定时任务或自动发布守护进程；未获用户要求不新增计划任务。原采集数据仍位于其 Application Support 路径，正式展示成品在上述固定目录，两者不可混淆。

## 通用离线归档与网页步骤（仅新建独立档案时）

1. 明确来源消息库、自身 ID、目标会话允许列表和全新输出目录。仅支持现有采集器的 16 字段 messages / sources / contacts 格式；不把任意微信原库冒充兼容来源。
2. 使用 `scripts/viewer.py bootstrap` 从零建立 SQLite 并复制本地网页资源。以相同参数运行 `incremental` 重扫 upsert；不是 changes 流式消费。保留修订、消失记录、媒体原件，优先显示像素更高的验证图片。
3. `serve` 默认仅 127.0.0.1。如需 `--host 0.0.0.0`，每次先向用户说明局域网无鉴权暴露风险并取得明确确认；过去一次开放不构成未来授权。绝不改动已有服务或覆盖已有归档。
4. 媒体是独立可选步骤：审查精确清单后导入，或按显式授权目录扫描图片。音频必须按目标会话+server_id 与 BLOB SHA 关联，不按时长猜配。视频保留原件和兼容副本；封面不是本体。
5. 验证计数、16/18 字段、重复导入、媒体 SHA、HTTP 边界及浏览器表现后再交付；不能只根据命令退出码宣称媒体完整。

可运行示例（先将变量替换为用户授权的绝对路径和身份；PEERS 为 JSON 对象字符串，任意非空会话列表）：

```sh
python3 "$SKILL/scripts/viewer.py" bootstrap --source "$SOURCE" --output "$OUTPUT" --self-id "$SELF" --peers "$PEERS"
python3 "$SKILL/scripts/viewer.py" incremental --source "$SOURCE" --output "$OUTPUT" --self-id "$SELF" --peers "$PEERS"
python3 "$SKILL/scripts/viewer.py" media --output "$OUTPUT" --manifest "$MANIFEST"
python3 "$SKILL/scripts/viewer.py" serve --output "$OUTPUT" --port 8890
```

运行环境：新增网页工具要求 Python 3.9+；图片 V2 需已安装 PyCryptodome，音视频转换需用户已有离线解码器/ffmpeg，不得擅自安装。统一使用同一 Python/SQLite runtime 访问 WAL，避免混用不同 SQLite 构建。

详细格式、图片和音视频安全适配器、依赖、失败检查见 [归档与媒体](references/viewer.md)。网页资源位于 `templates/viewer/`；实现位于 `scripts/viewer/`，合成测试位于 `scripts/viewer/tests/`。新增文件校验记录为 `references/viewer-SHA256SUMS.txt`，不是上游签名；根目录原 `SHA256SUMS.txt` 的含义不变。

## 原同步与查询（保留）

使用随包脚本，无需 Violoop、pip 或 Homebrew。要求 macOS 11+、Python 3.9+、Apple Command Line Tools。下文 `<skill>` 是本文件所在目录。

统一入口：`/usr/bin/python3 "<skill>/scripts/wechat_sync.py" <命令>`。查询返回 JSON，读取已有结果即可，无需启动微信、读取钥匙串或重新初始化。

| 意图 | 命令 |
| --- | --- |
| 搜索正文 | `search "关键词" --limit 20` |
| 按时间、会话或发送者查询 | `messages --since 2026-10-01 --until 2026-11-01 --conversation <id> --sender <id>` |
| 查联系人 / 会话 | `contacts "名字"` / `conversations "名字"` |
| 消息详情 / 后续变更 | `message <id>` / `changes --after <序号>` |
| 同步及接口状态 | `status --json` / `api-info` |
| 开始 / 停止 / 重启 | `start` / `stop` / `restart`；无参数即开始 |
| 导出 JSONL | `export-jsonl`，可加 `--output /绝对路径/messages.jsonl` |
| 移除当前账号密钥 | `forget-key`；停止服务并保留结果 |

查询先根据用户问题确定范围；按人名找消息时，先查联系人或会话，使用返回的 `username` 筛选。时间按用户时区解释；消息默认从新到旧，继续读取时传回 `next_cursor`。完整参数、HTTP 鉴权和增量消费见 [接口说明](references/api.md)。

## 启动与初始化

先执行 `status --json`。已初始化时直接 `start`，同步与 HTTP API 一起启动；重复启动不会增加实例。默认 `http://127.0.0.1:8765`，用 `restart --port 8766` 换端口。命令行查询在服务停止后仍可用。

首次使用，在 Terminal 中打开 `scripts/开始持续同步.command`：用户选择本人账号，等待“捕获已就绪”后，在临时微信中扫码登录一次，按 macOS 提示授权开发者工具。解密材料存入登录钥匙串。不要索取密码或密钥，不需要退出账号再重登。成功后独立启动窗口自动关闭；错误保留提示。重启电脑后再次开始即可，无需重新初始化。

密钥失效或换账号时才打开 `scripts/初始化持续同步.command`。一轮失败后先排错，不自动反复退出、重签微信。启动后核对 `last_poll`、`messages`、`errors`；不能仅凭命令成功就宣称收到了新消息。

## 数据与排错

数据位于 `~/Library/Application Support/WeChat-Export/`，默认约每 3 秒检查一次。仅包含这台 Mac 已落盘的消息；不含图片、语音、视频附件。查询范围之外的聊天、HTTP token、数据库密钥不写入日志或回复，不上传结果。

用户需要一次性原库导出时，先停止同步，再打开 `scripts/开始导出.command`。同步异常、字段含义和来源格式见 [数据与排错](references/data.md)。
