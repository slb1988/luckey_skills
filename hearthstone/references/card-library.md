# 卡牌字典：版本、检索与原画

只读查询不访问网络。已安装 `hs-cards` 时可直接使用；否则在技能的 `scripts/` 下将它替换成 `python3 hs_cards.py`。这套 CLI 使用 POSIX 文件锁，同步用系统 curl，图片处理需要 Pillow 和 requests。未安装依赖或尚未建库时见[同步与维护](sync.md)。

## 查询路径

```bash
hs-cards versions
hs-cards get 火球术 --collectible --json
hs-cards get "Land Upheaver" --pool --raw
hs-cards get --tier 6 --keyword 亡语 --pool
hs-cards get --cost 3 --attack 2 --health 4 --collectible
hs-cards history BG37_014
hs-cards get BG37_014 -v 260263:1
hs-cards art BG37_014 --offline --out /tmp/card-preview.png
```

- 上面的版本号只示范格式。先用 `versions` 确定可用快照，`-v` 接受已登记补丁名、数字 build 或 `build:revision`；省略取最新。历史只覆盖实际归档版本。版本缺失要明确提示，不偷偷回退。
- 名称默认精确匹配，`--contains` 模糊匹配；数字按 dbfId 查。用 `--keyword` 查中英文牌文或机制名；稀有度、种族数组、金色关联等看 `--raw` 的原始简中字段。缺失属性为 NULL，不能读成 0。
- `--collectible` 代表可收藏，不代表当前标准可用。战棋用 `--bg` 查宽范围（含衍生、金卡和历史记录），`--pool` 只看该构建带普通酒馆池标记的随从和法术，不等于热修后的实际可选池。时空扭曲、任务奖励等特殊牌按 ID 查。
- 同名时先看模式、类型、系列、原版/金色关系，再锁定 ID。战棋随从看 `tech_level`，不能把 0 法力值说成免费；扭曲牌的标记价与发动花费分属 cost 和牌文。

## 为什么不能用卡名或最新牌表回放历史

| 数据层 | 键与读法 |
|---|---|
| `snapshots` | 每个 build 下按 revision 保存被发现的不同内容；同构建热修也会产生修订。补丁名可空。 |
| `members` → `records` | 每份快照有自己的成员集，未变化的定义跨快照复用；移出的牌不能从旧记录补进新版本。 |
| `cards` / `current_cards` | 前者是按版本展开的视图，后者按最大 build 和 revision 取当前集合。补录历史不会替换当前集合。 |
| `art` | 按 card_id 共享的 PNG/WebP 二进制，不是随版本冻结的历史原画。url 只记来源，取图读 image。 |

批量生成报告时用 SQLite 只读连接打开数据根的 `data/cards.sqlite3`，明示版本并绑定参数：

```sql
SELECT c.card_id, c.dbf_id, c.name, c.cost, c.attack, c.health, c.tech_level,
       c.text, c.mechanics, c.raw, a.mime, a.image
FROM cards AS c LEFT JOIN art AS a ON a.card_id = c.card_id
WHERE c.build = ? AND c.revision = ? AND c.card_id = ?;
```

对比两个快照时按 card_id 对齐，分别报告新增、移出和属性/词条变化，不把重印当同卡热修。单卡导出为新 PNG 文件，不覆盖已有文件。查询的 `has_local_art` 表示有没有图片，不表示原画是否独占。无图可显示文字与属性，不能找同名图冒充。
