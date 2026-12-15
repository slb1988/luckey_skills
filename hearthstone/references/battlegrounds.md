# 酒馆战棋：环境、阵容与离线战报

## 先锁定对局条件

1. 区分单人和双打、当前赛季和历史版本。用户只问“最新酒馆”时可默认单人并说明。先看[国服补丁说明](https://hs.blizzard.cn/news/patchnotes/)及后续热修、临时禁用，再用[本地卡牌库](card-library.md)核对等级、牌文和普通/金色版本。卡表只描述构建，不保证当前对局可出现。
2. 机制有固定回合或特殊商店时，按当季规则写明可用资源和转型节点。不要把上季饰品、扭曲、伙伴或特殊种族当成永久规则。特别区分永久成长、战斗内加成、临时关键词、进击和亡语。
3. 使用战棋专用统计。构筑 `hs_advisor.py` 的卡组胜率、收藏或职业对阵不能推导战棋流派强度。统计窗口跨补丁时缩短窗口或明确标出混合数据。

## Firestone 单人统计

以下是已验证过的公开数据形态，使用前确认返回仍为预期 JSON、更新时间与字段含义。不要把网页不可访问误判成没有统计。

| 用途 | `https://static.zerotoheroes.com/api/bgs/` 下的路径 |
|---|---|
| 流派与终局样例 | `comp-stats/{window}/overview-from-hourly.gz.json` |
| 分位对应的分数线 | `hero-stats/{window}/mmr-percentiles.gz.json` |
| 英雄表现 | `hero-stats/mmr-{percentile}/{window}/overview-from-hourly.gz.json` |

- `window` 可用 `past-three`、`past-seven`、`last-patch`，不要把“近三天”说成“整个版本”。按 `lastUpdateDate` 换算时区。分位如 100、25、10 表示全部、前 25%、前 10%，对应的实际分数线每期重查。
- 使用客户端自动解压 HTTP 后，只有内容仍以 gzip 魔数开头才再解一次。一次取回所需窗口，统计和出图复用同一快照。若路径变化，核对 Firestone 开源客户端的 `bgs-comps.service.ts`、`bgs-meta-hero-stats-access.service.ts`。
- 流派用 `compStats[].averagePlacementAtMmr[]` 中匹配 `mmr` 的 `placement`、`dataPoints`；英雄用对应分段响应中的 `heroStats[].averagePosition`、`dataPoints`。不要把全分段平均和高分段样本拼在一起。

```python
# payload 是流派响应，percentile 是分位标签，不是分数线。
def standings(payload, percentile):
    rows = [(comp["archetype"], row["placement"], row["dataPoints"])
            for comp in payload["compStats"]
            for row in comp["averagePlacementAtMmr"]
            if row["mmr"] == percentile and row.get("dataPoints") and row.get("placement") is not None]
    total = sum(n for _, _, n in rows)
    if not total:
        raise ValueError("该分段没有可用样本")
    return [(key, avg, n, n / total) for key, avg, n in sorted(rows, key=lambda x: x[1])]
```

样本占比先用分段内全部已识别流派作分母，再做界面筛选或小样本过滤。平均排名越低越好，但属于已识别阵容的条件统计，不等于开局硬玩能获得的名次。不要把样本占比写成全服出场率、把均排名写成吃鸡率或用极小样本宣布最强。标注来源、日期、分段、样本量、跨地区局限，区分统计数值和主观推荐。

## 从终局样例还原打法

- 样例来自每个流派的 `heroStats[].finalBoards[]`。这里的 `mmr` 是实际分数，用上面的分数线筛选。阵容在 `finalComp.board[].cardID`，保留原顺序、重复随从和金色状态。
- 按 cardID 对照同版本字典。金卡可用原始字段 `battlegroundsNormalDbfId` 对应普通版 dbfId；不要只删除 `_G`，旧 ID 也可能是金卡。未知 ID 原样标明。统计一张卡的样例携带率时，同一战队去重，分母是实际样例数，不是流派总样本。
- 从多份样例判断核心与可替换位置，再按当前牌文验证触发链。终局已卖掉的经济组件、手中保留的法术或战斗过程不能从最终七张牌直接断定。策略重建须注明是建议。
- 每套优先说明：什么牌来了才转、前中期如何保血和升本、哪张牌决定成长、从左到右的站位理由、缺件替代与决赛反制。多种族组合先说明同局开放条件。给数值例子时注明普通/金色、触发次数及存活假设。

## 交互战报

只在用户要求网页或战报时使用。本地数据根若已有 `reports/<报告名>/assemble.py`，先核对其绑定的 build、修订、卡池、统计和文案，再决定能否复用。原有模板不是动态排行榜；不能只改日期或切换卡表就声称更新了环境。

1. 首屏同一分段展示平均排名、样本量、占比和推荐站位。切换分段需重算排序、分母和小样本提示。
2. 点击流派进入运营、站位和反制详情；卡牌支持点击放大、上一张/下一张、关闭和手机操作。比较旧版时两个快照都按 ID 精确取值。
3. 用 `art.image` 与 MIME 内嵌原画，转义外部文本，禁止依赖远程字体、图片或 API。链接只作来源说明。没有原画仍保留卡名与实际牌文。PNG 用于分享，不能替代交互 HTML。
4. 断网以本地文件打开，在桌面和窄屏验证图片解码、筛选、进出详情、看卡、翻版和导出；核对导出图片尺寸和真实内容，不只看脚本退出码。
