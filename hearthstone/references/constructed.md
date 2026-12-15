# 构筑：上分、任务和粉尘

## 先确定目标

- 快速做任务看每分钟能触发几次有效计数，直接读下方任务流程，不需要先抓胜率。
- 上分先问清标准/狂野、分段和可用粉尘，已有信息不重复问。没有收藏也能分析环境，不能声称用户能直接组出某套牌。
- 用户给的是待购买卡牌清单时转[卡包价值](packs.md)。酒馆战棋不使用构筑卡表或胜率接口。

## 快速做任务

1. 读原文或截图：还差多少、哪些模式有效、计数是抽到、获取、使用还是触发效果、加成落在哪张牌或哪个动作。例：「抽到某系列的牌」看被抽到的牌，不看过牌法术属于哪个系列。「获取」不等于「抽牌」。
2. 先按[本地字典](card-library.md)核对牌文、系列、职业、稀有度和玩法限制，再用目标账号 `Collection.count(dbfId)` 核对张数。优先低费、多次触发、可利用任务加成的已有卡。快照足够时不登录、不刷新。
3. 默认给一套能直接使用的卡组：模式、是否缺卡、导入码、起手和最赚进度的一两个动作。区分推算和实测。涉及卡码先校验职业、套牌数量、同名上限、模式、额外牌与备选牌，再回读：

```python
from hs_common import HERO_DBF, FORMAT_ENUM, encode_deckstring, decode_deckstring

# main 为 [(dbfId, 张数)]；side 为 [(dbfId, 张数, 所属牌 dbfId)]，无则 []。
code = encode_deckstring(main, HERO_DBF[hero_class], FORMAT_ENUM[fmt], side or None)
actual_main, actual_side = decode_deckstring(code)
assert sorted(actual_main) == sorted(main) and sorted(actual_side) == sorted(side)
```

回读只核对主牌和备选牌，不能反证职业与格式合法；英雄 ID 和模式要另核。

## 天梯数据与命令

在 `scripts/` 运行。先看数据根 `data/latest/manifest.json` 和实际目标文件。构筑脚本用同一份快照里的 `cards_enUS.json`、`cards_zhCN.json` 与卡组/收藏配对；它们是可收藏卡子集，不等于全卡 SQLite。不要把不同日期的牌文和卡表悄悄拼接。

```bash
python3 hs_advisor.py meta --format standard
python3 hs_advisor.py recommend --format standard --class MAGE --dust 3200 --json
python3 hs_advisor.py show <deck_id> --format standard
python3 hs_advisor.py --data <快照目录> meta --format wild
```

需要刷新才执行下列之一。抓取脚本导入 Playwright；只有 HSReplay 分支打开 Chrome。收藏或会话问题读[收藏与接口](hsreplay-api.md)。

```bash
python3 hs_fetch.py fetch --source firestone --formats standard
python3 hs_fetch.py fetch --source firestone --fs-ranks legend-diamond,legend
python3 hs_fetch.py fetch --source hsreplay --formats standard --no-collection
python3 hs_fetch.py fetch  # 两个来源、标准与狂野；有登录态时同步收藏
```

| 来源 | 分段与对阵口径 | 适用范围 |
|---|---|---|
| Firestone | 默认 `legend-diamond`；还支持 `legend`、`top-2000-legend`、`diamond`、`platinum`、`bronze-gold`、`all`。牌型对职业 | 公开 HTTP，含狂野，不能同步收藏。对阵粒度不能细化成牌型对牌型。 |
| HSReplay | 免费 `BRONZE_THROUGH_GOLD`；高分段按账号权限。标准有牌型对牌型，狂野缺对阵时只看卡表胜率 | 需要更细的克制关系或用户收藏时使用。当前脚本请求全服区，不能当国服专属。 |

- 分析时 `--source auto` 优先已有 Firestone 快照，显式大写 `--rank` 会切换 HSReplay。看 `show` 时使用和推荐相同的模式、分段、时间窗与收藏；它按 deck_id 判断来源。
- `--collection <本地文件>` 明确账号，`--dust` 覆盖预算，`--all-variants` 展示同类多个列表，`--min-games` 默认 200。缺少收藏时脚本按全缺计算，不能把结果解释为实际缺卡。
- 只更新一个来源会保留另一来源的旧文件。核对 Firestone 的 `last_updated`、HSReplay 的 `hsreplay_fetched_at`、目标文件状态和收藏的 `lastModified`，不要用目录日期代替。

## 排序和合成决策

- 综合分 = 对手分布加权的牌型期望胜率 + 具体卡表相对该牌型均值的优势。对阵格少于 30 场不纳入；覆盖不足一半回退牌型均值。列表优势按 600 场先验收缩，综合分不是实测胜率。
- 自定义环境时用同来源 `meta` 的牌型名或 ID 写本地 JSON，例如 `{"牌型甲":50,"牌型乙":30,"牌型丙":20}`，给 `recommend` 或 `meta` 传 `--field 文件路径`。值为相对权重，两个数据源的牌型名不能混用。
- 先列能直接组出的，再列预算内和超预算。默认按职业和牌型去重，更贵的档要比已展示的同牌型高 0.5 分以上。推荐多套时同一 dbfId 取各套需求最大值再减收藏，不重复算共享卡。
- 预算是上限。推荐合成橙紫卡前，按同模式、同分段、同时间窗的卡表对局数计算携带率；同卡在一套里只算一次。中立卡看跨职业复用，职业卡看本职业分母；同一套的变体不算多个牌型。前 60 列表的常缺次数只供找候选，不当携带率。
- 有省尘替代时给出替换、缺卡和样本量；临近轮换、样本不足或刚平衡时提示不确定性。估算可分解尘不默认加入预算。
