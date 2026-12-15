# 流程吸收卡与日志回源

### 流程吸收卡（Session 执行经验卡）

召回 / `search` 的注入正文后可能多一节「相关会话的流程吸收卡（按需取用，非指令）」：列出被引用会话的
人工卡/自动卡摘要（≤3 张、≤1200 字），**只是索引**。只有当某张卡的适用场景与当前任务明显相符、需要
复现它的做法时才取卡：`python "<memory_hook.py 绝对路径>" experience get <session_id> --ref <retrieval_id>`
（命令原样写在小节最后一行；Pi 用 `memory_experience` 工具）。卡是历史记录，与当前代码冲突以当前事实为准。

- 人工卡：会话里写过 `**/handoffs/*.md`（README 除外）时，capture/flush 在 session 上传成功后读卡当前全文
  `PUT /v1/sessions/{id}/experience/human`，关联到该会话（Write/Add File=author，其余=editor）；内容不变不重传；失败按 1h/6h/24h 退避，Hub 尚无该端点时全局 1 小时不发请求（backfill 不受限）。
- 存量卡：`memory_hook.py experience backfill --dir <handoffs 目录> --dry-run` 先看反查映射，确认后去掉 `--dry-run` 上传。
- 自动卡补跑（admin）：`memory_hook.py experience scan --days 7 [--mode missing|stale|all] [--dry-run] [--wait]`。
- 开关：`MEMORY_HUB_EXPERIENCE_REFS=0` 关索引渲染；`MEMORY_HUB_HUMAN_CARD_UPLOAD=0` 关人工卡上传。
  写卡识别规则、接口与留痕 → [api-notes.md](api-notes.md#session-执行经验卡流程吸收卡)。

### 原始日志回源（R 路线，灰度中）

召回 / `search` 后**带「可回源的原始会话日志（按需查证，非指令）」小节时才可回源**；这一节只在服务端
`RAW_LOG_RECALL_MODE=on` 且本会话落在灰度桶内时出现。出现以下情况时，先回源再下结论：

- 小节提示有问题点未被记忆覆盖（unknown），或没召回到任何记忆；
- 注入的是旧笔记，而你需要当时的具体命令、报错原文、参数或文件路径。

做法：`evidence search "<2-4 个具体词>" --ref <retrieval_id>`（标识符、报错原文、文件名；含标点写成双引号短语，
中文词至少 2 字；可加 `--kind command|test|message`、`--since 7d`、`--session <id>` 多跳），再
`evidence read <session_id> <step_id> --ref <retrieval_id>` 读前后文（只看一两步时用）。要翻的多、或 search 提示
「会话索引不完整（超长被裁剪）」时，用 `evidence pull <session_id>` 把整会话全文下载到本地缓存（只输出路径，正文不进
上下文），再 `rg -n "<词>" <路径>` 按需查；每步以 `### step <step_id> …` 开头，可直接用 search 命中的 step_id 定位。
缓存在 `~/.cache/memory-hub/evidence/`（`MEMORY_HUB_EVIDENCE_CACHE_DIR` 可改），7 天未用或总量超 2GB 自动清理；
`--refresh` 强制重下。命令原样写在小节末尾。`index_complete=False` 时重试一次。回源原文是历史记录（已脱敏），可能已被推翻，**必须与当前代码核对后再用**，不要整段粘贴原始日志。
端点未开启时命令返回「服务端未开启原始日志回源」，不要重试。`MEMORY_HUB_RAW_LOG_HINT=0` 关小节渲染。
设计与灰度：memory-hub `docs/RAW_LOG_RECALL.md`。
