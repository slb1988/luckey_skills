# 限定 SQLite 归档和本地网页

## 输入与初始化

新增入口 `scripts/viewer.py`；不依赖任何历史 workspace。通过 `--help` 和子命令 `--help` 查看参数。所有路径参数由调用者提供；不把个人账户配置打包。不要将 skill 目录作为输出目录。

来源只支持原采集器的 messages.sqlite3：messages 依次为 source,generation,table_name,local_id,server_id,conversation,sender,create_time,message_type,content,decode_status,raw_json,fingerprint,deleted,first_seen,updated_at（16列）；sources 为 source,generation；contacts 为 username,display_name,nickname,remark。其他格式必须先明确审查适配，不能复制 schema SQL 冒充兼容。归档 current_messages 保留16列并附 sender_name、conversation_name（18列）。

bootstrap 必须新目录；默认不读取媒体、不访问钥匙串。首次失败可留下未完成新目录，应检查后用另一个新目录重试，不能盲删已有归档。用同一解释器操作 WAL。后续增量参数须与 viewer-config.json 的 self_id/peers 完全一致；源路径变更应建立新归档。任意非空会话列表均可，包括仅一会话、两会话或更多；名称仅展示，不影响匹配。

增量采用一致性读快照和全量重扫 upsert，changes 序号仅记录，不是跳过游标。复合身份为 source/generation/table_name/local_id；冲突和换代另存，保留旧修订、来源消失/删除记录。单写者 flock，SQLite 事务，原子 SHA 文件发布；失败可留下无引用文件，但不会覆盖旧媒体。首次 schema 迁移前有 SQLite backup；不要把备份当上传对象。媒体精确 SHA 去重，图片像素优先，低清到达不降低已有高清；视频兼容版本单独固定播放，原件保留。

## 图片（可执行适配器）

```sh
python3 "$SKILL/scripts/viewer.py" incremental --source "$SOURCE" --output "$OUTPUT" --self-id "$SELF" --peers "$PEERS" --account-root "$ACCOUNT_ROOT" --authorized-kvcomm "$KVCOMM"
```

仅在取得本次目录授权后传 `--authorized-kvcomm`。不传它仍可扫描明文/XOR 图片，不读取任何密钥目录。只扫描显式 account-root 下 msg/attach/MD5(允许会话ID)，仅以消息 content/packed_info_data 中完整32位 hash 与文件名 token 精确匹配；拒绝逃逸链接。不扫描全账号其他会话，不保证新媒体完整覆盖：无 hash、其他路径/库/版本、云端未下载均不自动发现。

V2 实现 `scripts/viewer/wxv2.py`：AES ciphertext 为 aes_size+16，完整 PKCS7 去填充后必须精确为 aes_size；明文中段和尾 XOR 拼接，JPEG/PNG校验后才展示。候选由授权 kvcomm 文件名 code 与 self_id/account-root末段派生，仅存内存，不打印或落盘。Python 内存无法保证完全清零，处理完退出。wxgf 保留为不可显示，不伪造图片成功；不含 WxAM 解码器。GIF/WebP 没有严格验证器，默认不宣称恢复成功。PyCryptodome 是可选已有依赖，缺少时 V2 不可恢复；不得自动 pip 安装。

## 精确媒体清单

`media --output "$OUTPUT" --manifest "$MANIFEST"`；JSON `{ "schema":1,"items":[...] }`。每项含：

- `message`：完整 source,generation,table_name,local_id,conversation,server_id（字符串）,fingerprint；必须与归档精确相等，不猜测模糊对应。
- `path`：清单所在目录内相对路径；`sha256`：该文件 SHA256；`format`：jpeg/png/wav/iso_bmff/wxgf/silk/wechat_v2_encrypted；`role`：如 thumbnail、hd_variant、video_original、video_compatible、voice_exact。
- 非音频 `evidence.method="exact_message_identity_sha256"`：这是用户已审查精确映射的声明，不是工具能从任意文件证明语义关联。视频兼容项同时列出原视频项，且 `original_sha256` 指向原件。封面仅以图片导入，不能记为视频已恢复。
- WAV 另含 `original_path`（SILK原件相对路径）、`source_sha256`。evidence 必须有 method=`VoiceInfo_chat_name_id_svr_id_and_silk_sha256`, conversation, svr_id（字符串）, source_sha256, wav_sha256, chat_name_id（正整数）。所有值须来自窄范围读取证据；绝不能以时长或时间、大小猜配。

图片重新校验，WAV解析，视频用已有 ffprobe/ffmpeg 完整解码并检查 H264/yuv420p/AAC 兼容；无这些离线依赖应停止。清单错误会回滚数据库；新无引用文件可保留供审查。无需将私人清单复制进技能。

## 音视频离线适配器

```sh
python3 "$SKILL/scripts/viewer/media_adapter.py" voice-read --authorized --account-root "$ACCOUNT_ROOT" --keychain-identity "$SAVED_IDENTITY" --conversation "$PEER" --server-id "$SERVER_ID" --output "$NEW_MEDIA_DIR"
python3 "$SKILL/scripts/viewer/media_adapter.py" silk --input "$SILK" --decoder "$EXISTING_DECODER" --output "$NEW_WAV_DIR"
python3 "$SKILL/scripts/viewer/media_adapter.py" video --input "$ORIGINAL_VIDEO" --output "$NEW_VIDEO_DIR"
```

voice-read 是安全敏感动作，必须用户显式授权该 account-root/已存钥匙串身份/会话/server_id 列表后才调用。可重复 `--server-id`，不接受隐式全部。只使用原 cipher_reader/keychain_store，不初始化、不启动同步、不遍历所有会话、不处理 SIP、不重新捕获密钥；不支持的 schema 或身份立即停止。仅支持 message/media_0.db 的 Name2Id.user_name 与 VoiceInfo(chat_name_id,svr_id,voice_data)，其他分片不会自动尝试。报告只写授权目标的映射及SHA，不写密钥。包装验证期间禁止调用此动作。

SILK 要求用户已有可信离线 SILK SDK decoder（支持 `input output -Fs_API 24000 -quiet`），绝不下载/安装。24kHz mono s16le PCM 包装成 WAV，原 SILK 保留；转换报告本身不建立消息映射。video 用已有 ffmpeg 生成 H264/yuv420p + AAC兼容副本并再校验，原 MP4 保留。适配器不打印工具 stderr 或未知异常正文。请选择空输出目录，避免覆盖旧报告。

## 服务/UI与安全检查

`serve` 默认127.0.0.1:8890，可选择隔离端口。0.0.0.0只允许显式参数且需每次风险确认；无HTTP身份认证，不应暴露互联网。Host 必须是连接本地地址:端口（使用IP，不是localhost别名），Origin 仅缺省或相同 http origin；Sec-Fetch-Site 限同源。只开放白名单网页/API和 SHA媒体路由，安全路径、Range/HEAD/MIME、CSP、no-store。不提供数据库/配置下载，不加载外部脚本字体图片，XML远程URL只显示文本不访问。

单音频气泡绑定精确后才能播放；共享一个隐藏音频引擎，点击播放/暂停/继续，range与横拖跳转，切换会话/搜索/其他播放器互斥。无精确映射只显示不可播放提示。富消息解析实际XML、引用、转发层级和详情；解析失败不编造卡片内容。

## 验证

合成测试不能读取真实库、密钥或媒体。设置 `PYTHONDONTWRITEBYTECODE=1`，`PYTHONPATH="$SKILL/scripts/viewer"`，`TEST_OUTPUT="$ISOLATED_TEST_DIR"`，`TMPDIR="$ISOLATED_TEST_DIR"`，运行 tests/test_incremental.py（23场景）、tests/test_rich_messages.py（24项），tests/test_packaging.py（全新bootstrap/HTTP/清单），有Node时运行 tests/test_ui.js。V2合成测试需要已有Crypto。测试产物仅写指定隔离目录。测试真实通过范围和缺失依赖必须如实报告，不能用过去真实媒体成功替代本次验证。
