# HSReplay 收藏、单卡使用率与尘价

## 什么时候需要账号

只查公开卡牌或 Firestone 环境不需要 HSReplay 登录。优先使用用户已同步的本地收藏。只有确认需要刷新私人收藏或有权限的分段时，才在技能的 `scripts/` 下执行：

```bash
python3 hs_fetch.py login
python3 hs_fetch.py fetch --source hsreplay --formats standard
```

- 脚本需要 Python Playwright 与本机 Chrome。启动登录前告知用户，由用户在独立窗口完成登录，默认等待 600 秒。不要索取口令或在会话中粘贴 cookies。
- 数据根默认为 `~/.hs-advisor/`，可由 `HS_ADVISOR_HOME` 指定。浏览器目录 `chrome-profile/`、会话 `storage_state.json`、账号配置和收藏只保存在本机，勿进共享技能、战报或对话。无需另建仓库内的会话文件。
- `GET /api/v1/account/` 返回已绑定的 `blizzard_accounts`，用对应的 region 和 account_lo 查询。脚本仅在无可用绑定时回退本机 `config.json`。不写死账号。请求使用浏览器已有会话和相对路径，按实际权限处理。
- 检查 `data/latest/manifest.json` 的登录状态、目标请求状态与收藏更新时间。仅抓 Firestone、显式 `--no-collection`、没有绑定或会话过期均可能没有新收藏，不能据此一律要求重登。开包后先确认 HDT 已上传变更。

## 收藏字段

```text
GET /api/v1/collection/?region={region}&account_lo={account_lo}&type=CONSTRUCTED
```

快照文件为 `data/latest/collection__{region}_{account_lo}.json`，顶层有 `collection`、`dust`、`lastModified` 等。多账号时先选择目标文件；`Collection` 默认只取文件名排序后的第一份。文件存在不等于本次获取成功。

```python
from hs_advisor import Collection
from hs_common import LATEST_DIR, load_json

# selected 为已核实的本地收藏文件，dbf_id 是整数。
raw = load_json(selected)
assert isinstance(raw.get("collection"), dict)
coll = Collection(LATEST_DIR, str(selected))
usable = coll.count(dbf_id)
copies = coll.owned.get(dbf_id, [0] * 8)
normal, golden = copies[:2]
```

原始键是数字字符串；`Collection` 转为整数，并将前四个计数求和作为可用副本数。普通版、金色版分别位于第 0、1 项。其余外观不自动当作可分解金卡；`spare_dust` 是估计，以游戏内实际可分解值为准。

## 单卡流行度

```text
GET /analytics/query/single_card_stats_over_time_v2/?GameType=RANKED_STANDARD&card_id={dbfId}&LeagueRankRange=BRONZE_THROUGH_GOLD
```

这是按需查询的时序接口，不是 `hs_fetch.py fetch` 必然生成的文件。通过已授权的页面会话低频串行查询，遇限流或权限不足停止。核对返回的 card_id 与 `series[].name == "popularity_over_time"`，取 `data` 中按日期排序的最近三个有效每日 y 值均值；单位是百分比。列出覆盖日期，少于三天注明实际天数。狂野改用 `RANKED_WILD`；高分段如 `DIAMOND_THROUGH_LEGEND` 按订阅权限，不拿其他分段冒充。

| 使用率（仅供购买筛选） | 参考含义 |
|---|---|
| > 8% | 高频 |
| 3% 至 8% | 主流 |
| 1% 至不足 3% | 有一定使用 |
| 0.2% 至不足 1% | 小众 |
| 不足 0.2% | 极少使用 |

## 常规尘价

| 稀有度 | 普通合成 | 普通分解 | 金卡合成 | 金卡分解 |
|---|---:|---:|---:|---:|
| 普通 | 40 | 5 | 400 | 50 |
| 稀有 | 100 | 20 | 800 | 100 |
| 史诗 | 400 | 100 | 1600 | 400 |
| 传说 | 1600 | 400 | 3200 | 1600 |

不适用于不可分解或不可合成版本。平衡调整后的限时全额返尘，按当期官方公告及客户端可领取状态另算。
