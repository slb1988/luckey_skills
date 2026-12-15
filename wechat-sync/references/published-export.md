# 正式库限定导出（不触发同步）

只导出本次明确授权、已发布的会话和已关联媒体，不读微信原库、采集库、密钥或远端资源。不会回填历史、启动 8876、把包写入笔记库或更改归档。要最新消息时先按独立授权完成同步，待停写后再预检。旧 `wechat_sync.py export-jsonl` 是带原始字段的采集库全量导出，不能替代此入口。

## 预检、导出、复核

先确认 Data 挂载，读正式目录的 README、AGENTS。只使用已确认的会话 ID，不按昵称猜测。示例在技能目录执行，先把占位值换成授权范围：

```sh
PY='/Users/sun/Library/Application Support/violoop/pc/runtime/python/venv/bin/python3'
ENTRY=scripts/image_v2_sync/export_published.py
set -- --conversation '<会话ID>' --since 2026-01-01 --until 2026-02-01 --media linked
"$PY" -IB "$ENTRY" plan "$@"
# 核对返回的选区顺序、各类数量、降级、附件字节和空间预算后，沿用完全相同的参数。
"$PY" -IB "$ENTRY" export "$@" --expect '<plan_sha256>'
"$PY" -IB "$ENTRY" verify --job '<job>' --expect '<manifest_sha256>'
```

- 默认动作是 `plan`，不创建包，不输出消息正文。会话按参数顺序编号 c1、c2……；重复、被排除、未知或空会话列表拒绝。先确认一组条件，不要在计划失效后自动扩大范围。合法筛选总计 0 条不会交付空包。
- `--conversation` 可重复；`--since` 含起点、`--until` 不含终点，默认本机时区，支持带偏移量的 ISO 时间。可组合精确 `--sender`、低 32 位 `--type`、`--subtype`、可见正文 `--query` 和 `--exclude-system`。命令行参数可能进入终端历史，避免把私密关键词写进日志。
- 有时间、发送者、类型或关键词条件时，转发默认仅标题；否则展开。可指定 `--forwards summary|expand`。展开会带出所选父消息内嵌的记录，子项时间和发送者不代表符合外层条件。原消息链接只指向同一导出会话中唯一命中的正数 ID，不带出范围外的引用原文。转发单独计数；超出 XML、深度或条数限制时显示警告，不算完整。
- `--format md|jsonl|html` 可重复，默认三种。默认 `--media none` 不读媒体文件；`--media linked` 可加多次 `--skip image|voice|video|file`，可加 `--originals` 额外保留已关联的 SILK 和视频原件。选择最大可显示图、可播放视频、精确关联 WAV 和文件原件。转发子项不借父消息媒体。不处理只有旧静态 JS、没有数据库语音证明的映射。预检中的关联数不是文件可用性证明。
- 只在原锁下核对发布和媒体回执、范围、版本和只读快照。预检摘要绑定条件与快照，变化后重新确认。锁忙、待恢复事务、证据冲突、所选资产缺失或 SHA 不符、空间不足均拒绝交付；不自动重启、补采、改保护或改用其他库。暂存仅在 Data 的 `collector/work/tmp/`，原子交付至 `/Volumes/Data/wechat-sync/exports/<job>/`。保留 10 GiB 余量。

## 读取和验收

完整移动整个目录；双击 `index.html`，无需 8876。可跨分片按正文、发言人和日期（结束日含当天）查找，点击引用时回到包内原消息，打印全部命中。JSONL 每行一条顶层消息，各会话内的 m1、m2……与 Markdown、HTML 一致。查看 `resource-report.jsonl` 的跳过、未关联、仅缩略图、仅封面、不可播放和可用状态，不能把缺口当作微信原件已删除。附件按 SHA 去重保存，文档容器和通用附件可能带 .zip 或 .bin 后缀。Chrome 从本地文件下载时可能忽略建议名称；对照消息里的文件名和实际格式改名，勿直接运行来历不明的文件。

包是**明文私有档案**，不是匿名化或加密文件；人名、聊天正文和附件自身可能含隐私。不会把原始数据库字段整行打包。公开链接仅保留地址主体；支付凭据和位置坐标不作结构化导出。清单含文件大小和 SHA-256；独立保存交付时的 `manifest_sha256`，仅凭同目录清单不能证明真实性。核验只检查原任务目录，不运行包内脚本。真实交付还应逐项核对授权选区和新增附件、在断网浏览器抽验播放与下载。

## 合成回归

在已挂载的本机、固定运行时和上述技能目录执行。测试目录必须是已存在的私有 Data 临时目录。可选适配器测试只导入正式代码，使用合成数据库、锁和账本；浏览器用已有 Node、Chrome 与 ffmpeg，在独立配置中断网访问合成 `file://` 包。

```sh
export TEST_OUTPUT=/Volumes/Data/wechat-sync/collector/work/tmp
export TMPDIR="$TEST_OUTPUT" SQLITE_TMPDIR="$TEST_OUTPUT"
CHECK_ARCHIVE_ADAPTER=1 CHECK_OFFLINE_BROWSER=1 "$PY" -IB scripts/image_v2_sync/test_export_published.py -v
```

不启用这两个检查时只跑核心合成测试，相应项显示跳过。现有同步发布脚本、媒体钉住副本和正式网页不随本工具自动升级。
