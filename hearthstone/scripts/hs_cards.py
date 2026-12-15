#!/usr/bin/env python3
"""炉石全卡离线字典。sync 更新卡表及缺图；art 默认不联网，导出为 PNG。"""
from __future__ import annotations

import argparse
import concurrent.futures
import datetime as dt
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys

import hs_art

ROOT = Path(os.environ.get("HS_ADVISOR_HOME", Path.home() / ".hs-advisor"))
DB = ROOT / "data" / "cards.sqlite3"
BASE = "https://api.hearthstonejson.com/v1"
PATCHES = {260263: "37.2.2"}
SCHEMA = """
CREATE TABLE IF NOT EXISTS snapshots(
 sid INTEGER PRIMARY KEY, build INTEGER NOT NULL, revision INTEGER NOT NULL,
 patch TEXT, synced_utc TEXT NOT NULL, source TEXT NOT NULL, digest TEXT NOT NULL,
 total INTEGER NOT NULL, collectible INTEGER NOT NULL, bg_pool INTEGER NOT NULL,
 UNIQUE(build,revision)
);
CREATE INDEX IF NOT EXISTS patch_lookup ON snapshots(patch,build DESC,revision DESC);
CREATE TABLE IF NOT EXISTS records(
 rid INTEGER PRIMARY KEY, fingerprint BLOB NOT NULL UNIQUE, card_id TEXT NOT NULL,
 dbf_id INTEGER NOT NULL, name TEXT NOT NULL, name_en TEXT NOT NULL, kind TEXT,
 card_set TEXT, class TEXT, race TEXT, cost INTEGER, attack INTEGER, health INTEGER,
 durability INTEGER, tech_level INTEGER, text TEXT, text_en TEXT, mechanics TEXT NOT NULL,
 collectible INTEGER NOT NULL, battlegrounds INTEGER NOT NULL, bg_pool INTEGER NOT NULL,
 raw TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS lookup_id ON records(card_id);
CREATE INDEX IF NOT EXISTS lookup_dbf ON records(dbf_id);
CREATE INDEX IF NOT EXISTS lookup_zh ON records(name,card_id);
CREATE INDEX IF NOT EXISTS lookup_en ON records(name_en COLLATE NOCASE);
CREATE INDEX IF NOT EXISTS lookup_stats ON records(cost,attack,health);
CREATE INDEX IF NOT EXISTS lookup_tavern ON records(bg_pool,tech_level);
CREATE TABLE IF NOT EXISTS members(
 sid INTEGER REFERENCES snapshots(sid), card_id TEXT, dbf_id INTEGER NOT NULL,
 rid INTEGER NOT NULL REFERENCES records(rid), PRIMARY KEY(sid,card_id), UNIQUE(sid,dbf_id)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS by_card_version ON members(card_id,sid);
CREATE INDEX IF NOT EXISTS by_dbf_version ON members(dbf_id,sid);
CREATE INDEX IF NOT EXISTS by_definition ON members(rid,sid);
CREATE VIEW IF NOT EXISTS cards AS
 SELECT s.build,s.revision,s.patch,s.synced_utc,m.sid,r.* FROM members m
 JOIN snapshots s ON s.sid=m.sid JOIN records r ON r.rid=m.rid;
CREATE VIEW IF NOT EXISTS current_cards AS
 SELECT * FROM cards WHERE sid=(SELECT sid FROM snapshots ORDER BY build DESC,revision DESC LIMIT 1);
CREATE TABLE IF NOT EXISTS art(
 card_id TEXT PRIMARY KEY, url TEXT NOT NULL, fetched_utc TEXT NOT NULL,
 mime TEXT NOT NULL, image BLOB NOT NULL
);
CREATE TABLE IF NOT EXISTS checks(
 build INTEGER PRIMARY KEY, checked_utc TEXT NOT NULL, sid INTEGER REFERENCES snapshots(sid)
);
"""
FIELDS = ("build","revision","patch","card_id","dbf_id","name","name_en","kind","card_set",
          "class","race","cost","attack","health","durability","tech_level","text","text_en",
          "mechanics","collectible","battlegrounds","bg_pool")


def now():
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def connect(path=DB, *, write=False):
    path = Path(path).expanduser().resolve()
    if write:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    elif not path.is_file():
        raise ValueError("未初始化，先运行 hs-cards sync")
    db = sqlite3.connect(path.as_uri() + ("?mode=rwc" if write else "?mode=ro"),
                         uri=True, timeout=30)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    if write:
        db.execute("PRAGMA journal_mode=WAL")
        db.executescript(SCHEMA)
    return db


def resolve(db, version=None):
    sql, params = "SELECT * FROM snapshots", ()
    if version and version != "latest":
        if re.fullmatch(r"\d+:\d+", version):
            sql += " WHERE build=? AND revision=?"
            params = tuple(map(int, version.split(":")))
        elif version.isdecimal():
            sql += " WHERE build=?"
            params = (int(version),)
        else:
            sql += " WHERE patch=?"
            params = (version,)
    row = db.execute(sql + " ORDER BY build DESC, revision DESC LIMIT 1", params).fetchone()
    if not row:
        raise ValueError("本地没有此版本，请运行 hs-cards versions 查看已同步版本")
    return row


def fetch(url, force=False):
    cmd = ["/usr/bin/curl","--fail","--silent","--show-error","--location","--compressed",
           "--proto","=https","--connect-timeout","20","--max-time","660","--retry","1",
           "--speed-time","90","--speed-limit","30","--max-filesize","67108864"]
    if force:
        cmd += ["-H","Cache-Control: no-cache"]
    return subprocess.run(cmd + [url], stdout=subprocess.PIPE, check=True).stdout


def upstream_build(force=False):
    listing = fetch(BASE + "/latest/", force).decode()
    builds = set(re.findall(r'href="/v1/(\d+)(?:/|")', listing))
    if len(builds) != 1:
        raise ValueError("无法确定上游唯一 build，未改动本地库")
    return int(builds.pop())


def validate(rows):
    if not isinstance(rows,list) or len(rows)<20000:
        raise ValueError("不是完整 cards.json，拒绝用可收藏卡子集覆盖全卡")
    ids, nums = set(), set()
    for c in rows:
        if not isinstance(c,dict) or not isinstance(c.get("id"),str) or not c["id"] or not isinstance(c.get("dbfId"),int) or not isinstance(c.get("name"),str):
            raise ValueError("卡牌身份字段异常")
        ids.add(c["id"])
        nums.add(c["dbfId"])
    if len(rows)!=len(ids) or len(rows)!=len(nums):
        raise ValueError("cardId 或 dbfId 存在重复")
    if sum(bool(c.get("collectible")) for c in rows)<5000 or sum(bool(c.get("isBattlegroundsPoolMinion")) for c in rows)<100:
        raise ValueError("卡表缺少构筑或战棋内容")
    return {c["id"]:c for c in rows}


def definition(c, en):
    canonical = json.dumps(c, sort_keys=True, ensure_ascii=False, separators=(",",":"))
    eng = (en['name'], en.get('text'))
    digest = hashlib.sha256((canonical+'\0'+json.dumps(eng,ensure_ascii=False)).encode()).digest()
    flag = bool(c.get("isBattlegroundsPoolMinion") or c.get("isBattlegroundsPoolSpell"))
    bg = flag or c.get("set")=="BATTLEGROUNDS" or c["id"].startswith(("BG","TB_Bacon")) or bool(c.get("battlegroundsTimewarpCard"))
    return (digest,c['id'],c['dbfId'],c['name'],en['name'],c.get("type"),c.get("set"),c.get("cardClass"),
            c.get("race"),c.get("cost"),c.get("attack"),c.get("health"),c.get("durability"),
            c.get("techLevel"),c.get("text"),en.get("text"),json.dumps(c.get("mechanics",[]),separators=(",",":")),
            int(bool(c.get("collectible"))),int(bg),int(flag),canonical)


def ingest(db, build, zh, en, patch=None):
    zh, en = validate(zh), validate(en)
    if zh.keys()!=en.keys() or any(c['dbfId']!=en[k]['dbfId'] for k,c in zh.items()):
        raise ValueError("两个语言版本的卡片 ID 不一致")
    values = [definition(zh[k],en[k]) for k in sorted(zh)]
    digest = hashlib.sha256(b''.join(v[0] for v in values)).hexdigest()
    stamp = now()
    with db:
        db.execute("BEGIN IMMEDIATE")
        prev = db.execute("SELECT * FROM snapshots WHERE build=? ORDER BY revision DESC LIMIT 1",(build,)).fetchone()
        latest = db.execute("SELECT total FROM snapshots WHERE build<=? ORDER BY build DESC,revision DESC LIMIT 1",(build,)).fetchone()
        if latest and len(values)<latest[0]*.95:
            raise ValueError("卡表数量异常缩减，已保留上次成功版本")
        patch = patch or PATCHES.get(build) or (prev and prev["patch"])
        if prev and prev["digest"]==digest:
            sid = prev["sid"]
            if patch and not prev["patch"]:
                db.execute("UPDATE snapshots SET patch=? WHERE sid=?", (patch,sid))
        else:
            revision = prev["revision"]+1 if prev else 1
            sid = db.execute("""
                INSERT INTO snapshots(build,revision,patch,synced_utc,source,digest,total,collectible,bg_pool)
                VALUES (?,?,?,?,?,?,?,?,?)""",(build,revision,patch,stamp,f"{BASE}/{build}/",digest,len(values),
                sum(v[17] for v in values),sum(v[19] for v in values))).lastrowid
            # New snapshots reuse identical records. Missing cards stay accessible only in older snapshots.
            marks = ",".join("?" for _ in values[0])
            db.executemany(f"INSERT INTO records VALUES(NULL,{marks}) ON CONFLICT(fingerprint) DO NOTHING",values)
            db.executemany("""INSERT INTO members SELECT ?,card_id,dbf_id,rid FROM records
                              WHERE fingerprint=?""",((sid,v[0]) for v in values))
            if db.execute("SELECT count(*) FROM members WHERE sid=?",(sid,)).fetchone()[0]!=len(values):
                raise ValueError("成员数校验失败")
            db.execute("ANALYZE")
        db.execute("INSERT OR REPLACE INTO checks VALUES (?,?,?)",(build,stamp,sid))
    return dict(db.execute("SELECT * FROM snapshots WHERE sid=?",(sid,)).fetchone())


def sync(db, force=False, build=None, patch=None):
    target = build if build is not None else upstream_build(force)
    if target<=0:
        raise ValueError("build 应为正整数")
    prev = db.execute("SELECT sid FROM snapshots WHERE build=? ORDER BY revision DESC LIMIT 1",(target,)).fetchone()
    if prev and not force and not patch:
        print(f"本地已有 build {target}；使用 sync --force 复核同构建热修")
        return
    def download(locale):
        return json.loads(fetch(f"{BASE}/{target}/{locale}/cards.json",force))
    with concurrent.futures.ThreadPoolExecutor(2) as ex:
        zh,en = ex.map(download,("zhCN","enUS"))
    result = ingest(db,target,zh,en,patch)
    print(now(), "未变化" if prev and result['sid']==prev[0] else "已写入",
          f"{target}:{result['revision']}",result['total'],"张")


def select_cards(db,args):
    cond,params = [],[]
    if args.cmd!="history":
        cond.append("sid=?")
        params.append(resolve(db,args.version)["sid"])
    q = args.query
    if q:
        if q.isdecimal():
            cond.append("dbf_id=?")
            params.append(int(q))
        elif args.contains:
            cond.append("(instr(name,?) OR instr(lower(name_en),lower(?)) OR instr(lower(card_id),lower(?)))")
            params.extend([q]*3)
        else:
            cond.append("(card_id=? OR name=? OR name_en=? COLLATE NOCASE)")
            params.extend([q]*3)
    for field in ("cost","attack","health","tech_level"):
        v=getattr(args,field)
        if v is not None:
            cond.append(field+"=?")
            params.append(v)
    for flag in ("bg_pool","battlegrounds","collectible"):
        if getattr(args,flag):
            cond.append(flag+"=1")
    if args.keyword:
        cond.append("(instr(text,?) OR instr(lower(mechanics),lower(?)) OR instr(lower(text_en),lower(?)))")
        params.extend([args.keyword]*3)
    if not cond or (args.cmd=="history" and not q):
        raise ValueError("请提供卡名、cardId 或 dbfId")
    local_art="EXISTS(SELECT 1 FROM art WHERE art.card_id=cards.card_id) AS has_local_art"
    sql="SELECT "+",".join((*FIELDS,local_art))+(",raw" if args.raw else "")+" FROM cards WHERE "+" AND ".join(cond)
    sql+=" ORDER BY build DESC,revision DESC,bg_pool DESC,collectible DESC,card_id LIMIT ?"
    rows=[dict(row) for row in db.execute(sql,(*params,args.limit))]
    for row in rows:
        row['mechanics']=json.loads(row['mechanics'])
        if args.raw: row['raw']=json.loads(row['raw'])
    return rows


def art(db,args):
    sid=resolve(db,args.version)['sid']
    rows=db.execute("SELECT card_id FROM cards WHERE sid=? AND (card_id=? OR dbf_id=? OR name=? OR name_en=? COLLATE NOCASE)",
                    (sid,*[args.query]*4)).fetchall()
    if len(rows)!=1:
        raise ValueError("没有唯一匹配；请先 get 查询，再指定 cardId")
    k=rows[0][0]
    cached=db.execute("SELECT image,mime FROM art WHERE card_id=?",(k,)).fetchone()
    if cached and not args.force:
        image=hs_art.png(cached[0],cached[1])
    else:
        if not args.force: raise ValueError("没有本地原画；可用 sync-art 补图或 art --force 单独下载")
        if not re.fullmatch(r"[a-zA-Z0-9_]+",k):raise ValueError("上游图像 ID 无效")
        url=f"https://art.hearthstonejson.com/v1/orig/{k}.png"
        image=fetch(url,args.force)
        hs_art.decode(image,"image/png")
        db.executescript(hs_art.SCHEMA)
        with db:
            db.execute("INSERT OR REPLACE INTO art VALUES (?,?,?,?,?)",(k,url,now(),'image/png',image))
            db.execute("DELETE FROM art_attempts WHERE card_id=?",(k,))
    with args.out.open("xb") as f:f.write(image)
    print(args.out)


def parser():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--db',type=Path,default=DB,help='默认 ~/.hs-advisor/data/cards.sqlite3')
    subs=p.add_subparsers(dest="cmd",required=True)
    a=subs.add_parser("sync",help="检查最新构建；强制同步可捕捉同 build 修订")
    a.add_argument('--build',type=int,help='指定上游历史 build 回填')
    a.add_argument('--patch',help='标记已核实的语义补丁号，如 37.2.2')
    a.add_argument('--force',action='store_true')
    a.add_argument('--no-art',action='store_true',help='只更新卡表，暂不下载缺图')
    a=subs.add_parser("sync-art",help="为全库补缺图，已有图片不重下，断点续传")
    a.add_argument('--limit',type=int,help='本次最多检测的卡牌数')
    a.add_argument('--force',action='store_true',help='也重新检测已标记无图或等待重试的 ID')
    subs.add_parser("import-client",help="不联网，从本机炉石客户端按原画 ID 补图")
    a=subs.add_parser("art-status",help="只从 SQLite 查看图片覆盖率")
    a.add_argument('--verify',action='store_true',help='逐张完整解码检查，不联网')
    a=subs.add_parser("versions",help="列出可离线查询的版本")
    a.add_argument('--json',action='store_true')
    for cmd in ('get','history','art'):
        a=subs.add_parser(cmd,help={'get':'按卡名或属性查询，默认最新','history':'按 cardId 查看历次版本','art':'离线导出原画 PNG；仅 --force 时联网'}[cmd])
        a.add_argument('query',nargs='?' if cmd=='get' else None,help='中文名、英文名、cardId 或 dbfId')
        if cmd!='history':a.add_argument('-v','--version',help='补丁号、build 或 build:修订号')
        if cmd=='art':
            a.add_argument('--out',type=Path,required=True,help='保存到新的 PNG 文件')
            g=a.add_mutually_exclusive_group()
            g.add_argument('--force',action='store_true')
            g.add_argument('--offline',action='store_true')
            continue
        a.add_argument('--contains',action='store_true',help='名称部分匹配')
        a.add_argument('--keyword',help='简中或英文牌文、mechanics')
        for field in ('cost','attack','health','tier'):
            a.add_argument('--'+field,dest='tech_level' if field=='tier' else field,type=int)
        a.add_argument('--bg',dest='battlegrounds',action='store_true',help='战棋相关记录，包括衍生、金卡和历史卡')
        a.add_argument('--pool',dest='bg_pool',action='store_true',help='有战棋池标记的普通随从及法术，非实时禁用列表')
        a.add_argument('--collectible',action='store_true')
        a.add_argument('--limit',type=int,default=100 if cmd=='history' else 30)
        a.add_argument('--raw',action='store_true',help='带完整 zhCN 卡片字段，按 JSON 输出')
        a.add_argument('--json',action='store_true')
    return p


def main():
    args=parser().parse_args()
    os.umask(0o077)
    db=connect(args.db,write=args.cmd in ('sync','sync-art','import-client') or (args.cmd=='art' and args.force))
    if args.cmd=='import-client':
        from hs_client_art import import_art
        import_art(db,args.db,now)
        hs_art.status(db)
        return 0
    if args.cmd=='art-status':
        hs_art.status(db)
        return 0 if not args.verify or hs_art.verify(db) else 1
    if args.cmd=='sync-art':
        hs_art.sync(db,args.db,now,force=args.force,limit=args.limit)
        hs_art.status(db)
        return 0
    if args.cmd=='sync':
        with args.db.expanduser().with_suffix('.sync.lock').open('a') as lock:
            try:
                fcntl.flock(lock,fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise ValueError("另一项同步正在运行，当前仍可离线查卡") from None
            sync(db,args.force,args.build,args.patch)
        if not args.no_art:
            hs_art.sync(db,args.db,now)
        return 0
    if args.cmd=='art':
        art(db,args)
        return 0
    if args.cmd=='versions':
        rows=[dict(r) for r in db.execute("""SELECT s.*,c.checked_utc FROM snapshots s
            LEFT JOIN checks c ON c.sid=s.sid ORDER BY s.build DESC,s.revision DESC""")]
    else:
        rows=select_cards(db,args)
    if args.json or getattr(args,"raw",False):
        print(json.dumps(rows,ensure_ascii=False,indent=2))
    else:
        for v in rows:
            prefix=f"{v['build']}:{v['revision']} {v['patch'] or '-'}"
            if args.cmd=='versions':
                print(prefix,v['total'],'张 / 可收藏',v['collectible'],'/ 战棋池标记',v['bg_pool'],'核验',v['checked_utc'] or v['synced_utc'])
            else:
                stats=[('cost','费'),('attack','攻'),('health','血'),('tech_level','本'),('durability','耐久')]
                if v["battlegrounds"] and v["kind"]=="MINION":
                    stats.pop(0)
                    if v['name'].startswith('时空扭曲'):
                        stats=[('cost','时光标记'),('attack','攻'),('health','血')]
                label=' '.join(str(v[key])+suffix for key,suffix in stats if v[key] is not None)
                print(prefix,v['card_id'],v['dbf_id'],v['name'],v['name_en'],label,
                      "· 本地图" if v['has_local_art'] else "· 未收录图")
                print(' ',re.sub(r'<[^>]*>|\[x\]','',v['text'] or '').replace('\n',' '),' '.join(v['mechanics']))
    return 0 if rows else 1


if __name__=='__main__':
    try:
        sys.exit(main())
    except (sqlite3.Error,ValueError,KeyError,OSError,RuntimeError,subprocess.CalledProcessError) as e:
        print(now(),"hs-cards:",e,file=sys.stderr)
        sys.exit(2)
