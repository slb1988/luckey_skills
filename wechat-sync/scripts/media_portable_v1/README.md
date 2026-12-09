# Media portable v1：可运行工具 + 不可重放的代码参考

本目录为全新独立副本，不改变当前生产进程依赖。没有生产写入入口，不支持把迁移包直接用于恢复旧 batch。完整流程约束见 `../../references/media-batch-portability.md`。

## 可直接运行（Python 3.10+，标准库）

使用已审核绑定的解释器，不在生产活跃期间改 runtime。所有路径由用户显式指定；变量是占位符，不是已配置状态。

```sh
export PYTHONDONTWRITEBYTECODE=1
# TOOL 指向本 README 所在目录；PYTHON 为审核过的绝对解释器路径。
"$PYTHON" -B "$TOOL/verify_bundle.py"
# 离线合成测试，无 DB/网络；临时合成文件只在 TOOL 下并自动清理。
(cd "$TOOL" && "$PYTHON" -B -m unittest -v test_offline)

# 默认只读；仅 stat/路径/挂载/runtime 绑定检查，不打开 SQLite、不取锁、不联网。
"$PYTHON" -B "$TOOL/preflight.py" \
  --root "$ROOT" --mount "$MOUNT" --python "$PYTHON" --account "$ACCOUNT" \
  --runtime "$RUNTIME" --worker-lock "$HOME_WORKER_LOCK" --witness "$HOME_WITNESS"

# 默认离线：仅读取显式清单，校验清单 SHA/结构并去重；不接触本地媒体或数据库。
"$PYTHON" -B "$TOOL/http_verify.py" --manifest "$MANIFEST" --manifest-sha "$MANIFEST_SHA"
```

HTTP 工具由实际 `verify_http_v3.py` 的 HEAD/GET-SHA/Range 契约提炼，不调用原硬编码脚本。输入 JSONL 每行 `{"assets":[{"sha256":"<64位小写SHA>","bytes":123,"format":"attachment"}]}`；仅需要资产元数据，不需要任何聊天正文、账号、授权材料或密钥。format 支持 iso_bmff/pdf/zip_container/attachment；这是视频/文件验收工具，不冒称覆盖图片/语音。相同 SHA 的格式/长度冲突拒绝。

只有当次用户批准 HTTP 读取、主会话独立核实 image writer 等生产 writer 终态后，才能在上条 HTTP 命令后添加：

```sh
--execute-authorized-http --writer-terminal-confirmed \
  --base-url "$LOOPBACK_ORIGIN" --output "$NEW_EVIDENCE_DIRECTORY"
```

origin 必须是明确端口的 loopback HTTP 地址；禁代理、重定向与自动重试。串行读取完整资产，结果只记录 hash/bytes/format/phase，不记录正文或消息 API；输出为新建目录，绝不覆盖。完整 GET 可能耗时很长，主会话须保留 PID、持久日志和终态；工具没有断点续验实现，不因 session 丢失而重复启动。CLI 的确认旗标只是防误触，不替代真实用户许可，也不自动验证进程终态。缺任何条件停止。

## 冻结参考代码（禁止直接执行）

`frozen/` 只保存 `.py.txt` / `.js.txt` 脱敏源码：

| 组 | 文件数 | 含义 |
|---|---:|---|
| images | 28 | 实际 CODE-SEAL 的全部代码成员，包括 finish_images、image_batch、release/lifecycle/saga、UI 代码。28 项原 SHA 与源 seal 一致。 |
| voice-prep | 1 | 语音导出到批次输入的准备算法，不带原清单。 |
| voice-fixed | 17 | 修正后的 voice_batch/receipt_inventory 及静态同目录 import 闭包。 |
| video | 2 | batch_entry_v2 和 source_guard_v2；当时 installed 依赖不伪造。 |
| http | 1 | 原纯 HTTP v3 算法，作为通用实现来源。 |

`source-closure.json` 共 49 项：原代码 SHA 与脱敏后 SHA 分列，记录静态 local/external imports。图片 seal 中 3 个非代码成员（image-inputs.jsonl、old-release.json、prepared-inputs.json）没有复制或记录其业务内容/业务 SHA。没有把整个 validation 目录打包。源码中的 HOME/account/业务 SHA 已脱敏，所有原生产绑定必须重新审核；故不可重命名 `.txt` 为 `.py` 或宣称原 seal 仍可执行。

`archive_sources.py` 为维护者显式归档工具：默认不复制，只有 `--validation <授权代码目录> --write-reference-copy` 才读取白名单代码、验证代码 seal 并写入本目录，已存在 frozen 时拒绝覆盖。不在日常同步调用，也不读取任何 DB/媒体/密钥。它是可审查的生成流程，不是通用敏感数据清洗器；换一套来源前必须重新检查源代码中是否嵌入私人内容。

## 依赖闭包边界

- 图片 28 项与语音 17 项的同目录静态 import 均有副本。外部 `cipher_reader`、`sync_engine` 已存在于原技能 `../`，它们再依赖原采集/native runtime；没有在本包复制原生二进制。Pillow/PIL 是外部依赖，未安装、未联网验证。
- 视频当前快照静态 external 为 candidate/importer/media_lifecycle/voice_batch；images、voice-fixed 有相应算法，但不能证明等于视频当时 installed 版本。部署前必须在目标机验证实际 release pins，不使用跨版本混搭。
- 动态加载、字符串定义的 release 文件、配置/manifest、witness/genesis、用户 grant、源库 schema、decoder 工具及本机账号安全存储均不由静态 import 检查保证。
- 新工具全部参数化；冻结参考仍保留生产 root、固定数量、旧任务相对名及工具路径，仅供理解协议。没有用 wrapper/环境变量 monkeypatch 冒充 portable 发布器。
- 源目录原代码仍保留且未修改、移动或删除；原进程 pins/依赖不变。新机器需重新绑定系统 Keychain/安全存储引用，不能复制密钥/token、私人账本/manifest 或旧授权。

## 校验与测试

`SHA256SUMS.txt` 是本新目录的本地完整性清单，不是上游签名或生产授权。`verify_bundle.py` 只检查归档副本、静态 local imports 和清单，不回读生产原路径。15 个离线合成测试涵盖 SHA 漂移、重复 key、bool 字节、重复资产冲突、符号/硬链接、挂载缺失、路径逃逸、默认零网络、缺授权闸门、HTTP SHA/下载 disposition/Range 与无后缀 route。HTTP 响应全部为内存 mock，不启动服务器，不连接 DB；不将它称为生产验收。

新目录每文件 <256KB，SKILL <64KB。原技能的 libwechat_reader.dylib 大于 256KB，未更改以保留原功能；整个旧技能依赖仍非完全自包含/跨平台，不能谎称已满足所有迁移约束。
