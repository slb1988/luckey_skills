# 新卡与图片同步

## 先分清数据

| 更新目标 | 入口 | 不包含 |
|---|---|---|
| 全卡中英文、版本、原画 | `python3 hs_cards.py sync` | 胜率、私人收藏、已有静态战报 |
| 构筑环境、账号收藏 | [构筑抓取](constructed.md) | 战棋统计、全卡历史、离线图库 |
| 战棋流派与英雄 | [战棋数据](battlegrounds.md) | 构筑天梯、账号收藏 |

在技能的 `scripts/` 运行。字典工具依赖 Python 3.10+、POSIX 文件锁与 `/usr/bin/curl`，补图需要 requests、带 WebP 的 Pillow。已有独立安装的 `hs-cards` 与脚本使用同一数据根时二选一，更新前确认目标库，勿并行触发两个调度器。

## 日常与历史

```bash
python3 hs_cards.py versions              # 已建库时查本地
python3 hs_cards.py sync                  # 初始化或检查新 build，顺带补图
python3 hs_cards.py sync --force          # 同 build 也重拉双语牌表，捕获热修
python3 hs_cards.py sync --no-art         # 仅卡表；可与 --force 组合
python3 hs_cards.py sync --build 258741   # 示例：按上游可用 build 回填
python3 hs_cards.py art-status
```

- 上游 [HearthstoneJSON](https://api.hearthstonejson.com/v1/) 的 latest 只用来确定 build；两种语言都读同一数字目录的 `cards.json`，不能拿 `cards.collectible.json` 代替。按卡牌 ID 和 dbfId 核对齐全后，事务写入。只在有可靠映射时传 `--patch`。
- `--force` 指重拉牌表，不表示覆盖原画。内容相同只更新 `checks.checked_utc`；有变化才新增版本。检查 `versions` 的核验时间，不能要求每次都增加卡数。牌表和图片分步提交，补图失败先核实牌表是否已成功。
- 数据库在数据根的 `data/cards.sqlite3`，不要放进会被构筑抓取重建的 `data/latest/`。本地备份应使用 SQLite backup，避免只复制还有 WAL 未落盘的主文件。

## 图片离线与补齐

```bash
python3 hs_cards.py sync-art                # 按缺口补图，可中断后继续
python3 hs_cards.py sync-art --limit 50     # 小批量验证
python3 hs_cards.py art-status --verify     # 不联网，逐张解码
python3 hs_cards.py import-client           # macOS 从已安装的炉石客户端离线补图
```

- 图片直接存入 `art.image`。常规补图跳过已缓存项，区分未检查、未找到原画、临时错误。上游无图有冷却期，确认需要提前重试时用 `sync-art --force`；单卡 `art ID --force --out 新文件.png` 会重新联网取原画。
- 可选的客户端导入器依赖 UnityPy（已验证 1.24.2）。只读本机客户端，在卡牌定义中由 cardId 找到标准肖像的资源标识，再关联纹理。冲突标识不猜测；不会覆盖已有图片，也不读取玩家收藏。只适用于已有卡表的 Mac。
- 成功标准分别看可收藏、普通战棋池、全库三种覆盖率。附魔、内部按钮等可能没有独立原画；不以占位图凑满计数。静态战报必须内嵌所需图片。

## 定时运行

只在用户要求时设置调度。先查同机已有 Orca、launchd 等任务，沿用约定时区和时间，使用现有 workspace 与确认过的解释器/脚本/数据库绝对路径。定时执行 `sync --force` 即可发现新卡、热修和图片缺口，不调用 `hs_fetch.py`，无需账号。

Orca 的 precheck 只对定时触发生效。若把同步放在 precheck，成功返回非零可静默跳过 agent，失败返回 0 才进入诊断。此时 `skipped_precheck` 也可能是超时，必须对照同步结束记录、退出码和 `versions`；手动 Run 会绕过 precheck。迁移调度先验证实际运行，再停旧任务，永远不要把用户的任务 ID、机器路径或账号写入共享技能。
