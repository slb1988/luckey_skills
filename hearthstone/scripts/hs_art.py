"""Offline-first portrait storage shared by the card CLI and scheduled sync."""
from concurrent.futures import ThreadPoolExecutor, as_completed
from io import BytesIO
import fcntl
import re
import shutil
import threading
import time
from pathlib import Path

ROOT = 'https://art.hearthstonejson.com/v1'
MAX = 6 * 1024 * 1024
local = threading.local()
SCHEMA = """
CREATE TABLE IF NOT EXISTS art_attempts(
 card_id TEXT PRIMARY KEY, result TEXT NOT NULL, checked INTEGER NOT NULL,
 retry_at INTEGER NOT NULL, attempts INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS retry_time ON art_attempts(retry_at);
"""


def decode(content, mime):
    from PIL import Image
    with Image.open(BytesIO(content)) as im:
        if im.format != {'image/png':'PNG', 'image/webp':'WEBP'}.get(mime):
            raise ValueError('图片编码与 MIME 不符')
        if max(im.size)>4096 or min(im.size)<16:
            raise ValueError('图片尺寸不在预期内')
        if im.format=='PNG' and not content.endswith(b'IEND\xaeB\x60\x82'):
            raise ValueError('PNG 文件不完整')
        if im.format=='WEBP' and int.from_bytes(content[4:8],'little')+8 != len(content):
            raise ValueError('WebP 文件不完整')
        im.load()
        return im.copy()


def png(content, mime):
    if mime=='image/png':
        return content
    dest=BytesIO()
    decode(content,mime).save(dest,'PNG',compress_level=2)
    return dest.getvalue()


def download(k, try_orig):
    import requests
    if not re.fullmatch(r'[0-9A-Za-z_]+',k):
        return 'invalid-id',None,None,None
    if not hasattr(local,'session'):
        local.session=requests.Session()
        local.session.headers['User-Agent']='hs-cards/1.0 local offline cache'
    choices=[('512x','webp','image/webp')]
    if try_orig:
        choices.append(('orig','png','image/png'))
    for folder,ext,mime in choices:
        url=f'{ROOT}/{folder}/{k}.{ext}'
        try:
            with local.session.get(url,timeout=(7,20),stream=True,allow_redirects=False) as r:
                if r.status_code==404:
                    _=r.raw.read(1024)
                    continue
                if r.status_code!=200:
                    return f'http-{r.status_code}',None,None,None
                buf=bytearray()
                for part in r.iter_content(65536):
                    buf.extend(part)
                    if len(buf)>MAX:
                        raise ValueError('图片超出限制')
            content=bytes(buf)
            decode(content,mime)
            return 'ok',url,mime,content
        except (requests.RequestException,ValueError,OSError,SyntaxError) as e:
            return type(e).__name__,None,None,None
    return 'no-image',None,None,None


def pending(db, force=False, limit=None):
    if limit is not None and limit<1:
        raise ValueError("limit 必须大于零")
    # Include retired cards present only in historical snapshots as well.
    return db.execute("""
        SELECT r.card_id,max(r.collectible OR r.bg_pool) AS important
        FROM records r LEFT JOIN art a ON a.card_id=r.card_id
        LEFT JOIN art_attempts e ON e.card_id=r.card_id
        WHERE a.card_id IS NULL AND (? OR e.retry_at IS NULL OR e.retry_at<=?)
        GROUP BY r.card_id
        ORDER BY max(r.bg_pool) DESC, max(r.collectible) DESC,
                 max(r.kind NOT IN ('ENCHANTMENT','PET')) DESC, max(r.battlegrounds) DESC, r.card_id
        LIMIT ?""",(bool(force),int(time.time()),limit or -1)).fetchall()


def write_batch(db, batch, stamp):
    now=int(time.time())
    with db:
        for k,(result,url,mime,content) in batch:
            if result=='ok':
                db.execute('INSERT OR IGNORE INTO art VALUES(?,?,?,?,?)',(k,url,stamp,mime,content))
                db.execute('DELETE FROM art_attempts WHERE card_id=?',(k,))
            else:
                # Do not ask for thousands of artless effect records on every run.
                delay=60*86400+(sum(k.encode())%30)*86400 if result=='no-image' else 3600
                db.execute("""INSERT INTO art_attempts VALUES(?,?,?,?,1)
                    ON CONFLICT(card_id) DO UPDATE SET result=excluded.result,
                    checked=excluded.checked,retry_at=excluded.retry_at,attempts=attempts+1""",
                    (k,result,now,now+delay))


def reuse_prints(db, stamp):
    # Only after a direct miss: a shared title alone is not a card identity.
    candidates=db.execute("""
        SELECT c.card_id,c.name,c.name_en,c.kind,json_extract(c.raw,'$.artist'),
               json_extract(c.raw,'$.battlegroundsNormalDbfId')
        FROM current_cards c JOIN art_attempts e ON c.card_id=e.card_id
        WHERE e.result='no-image' AND c.kind NOT IN ('ENCHANTMENT','PET')
        AND (substr(upper(c.card_id),1,5) IN ('CORE_','TUTR_')
             OR substr(c.card_id,1,4)='VAN_'
             OR json_extract(c.raw,'$.battlegroundsNormalDbfId') IS NOT NULL)
    """).fetchall()
    copied=0
    with db:
        for k,zh,en,kind,artist,normal in candidates:
            field,value=('dbf_id',normal) if normal else ('card_id',k.partition('_')[2])
            src=db.execute(f"""SELECT card_id FROM current_cards WHERE {field}=?
                AND name=? AND name_en=? AND kind=? AND json_extract(raw,'$.artist') IS ?""",
                (value,zh,en,kind,artist)).fetchone()
            if not src or src[0]==k:
                continue
            n=db.execute("""INSERT OR IGNORE INTO art
                SELECT ?, 'shared:'||card_id, ?, mime, image FROM art WHERE card_id=?""",
                (k,stamp,src[0])).rowcount
            if n:
                db.execute('DELETE FROM art_attempts WHERE card_id=?',(k,))
                copied+=1
    return copied


def sync(db,path,clock,*,force=False,limit=None):
    from collections import Counter
    db.executescript(SCHEMA)
    lockfile=Path(path).expanduser().resolve().with_suffix('.art.lock')
    with lockfile.open('a') as lock:
        try:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            print('图片同步已在运行，继续使用本地缓存。',flush=True)
            return
        reuse_prints(db,clock())
        tasks=pending(db,force,limit)
        print(clock(),'待补图',len(tasks),flush=True)
        if not tasks:
            return
        totals=Counter()
        since=time.monotonic()
        with ThreadPoolExecutor(max_workers=8) as pool:
            for pos in range(0,len(tasks),32):
                if shutil.disk_usage(lockfile.parent).free<2*1024**3:
                    raise OSError('本地可用空间低于 2 GiB，已暂停补图')
                jobs={pool.submit(download,k,priority):k for k,priority in tasks[pos:pos+32]}
                batch=[(jobs[f],f.result()) for f in as_completed(jobs)]
                write_batch(db,batch,clock())
                totals.update(r[0] for _,r in batch)
                n=sum(totals.values())
                if pos%320==0 or n==len(tasks):
                    print(clock(),f'{n}/{len(tasks)}',dict(totals),flush=True)
                if totals['http-429'] or totals['http-403'] or totals['http-503'] or n-totals['ok']-totals['no-image']>=40:
                    raise RuntimeError('上游限流或连续错误，已保存进度，下次从缺图处继续')
                # Keep a ceiling on requests even when hitting a warm edge cache.
                time.sleep(max(0,n/20-(time.monotonic()-since)))
        shared=reuse_prints(db,clock())
        print(clock(),'复用同源卡图',shared,flush=True)
        if sum(totals.values())>totals['ok']+totals['no-image']:
            raise RuntimeError('部分下载失败，已记录待重试项')


def status(db):
    have=db.execute("SELECT count(*) FROM sqlite_master WHERE name='art_attempts'").fetchone()[0]
    hints='art_attempts' if have else '(SELECT NULL card_id,NULL result)'
    base=f"""SELECT count(*) total,count(a.card_id) local,
      coalesce(sum(a.card_id IS NULL AND e.result='no-image'),0) unavailable,
      coalesce(sum(a.card_id IS NULL AND e.result IS NOT NULL AND e.result<>'no-image'),0) failed
      FROM {{source}} c LEFT JOIN art a ON c.card_id=a.card_id
      LEFT JOIN {hints} e ON c.card_id=e.card_id """
    for label,frm,where in (
        ('全部版本去重','(SELECT DISTINCT card_id FROM members)',''),
        ('最新版本','current_cards',''),
        ('可收藏','current_cards','WHERE collectible=1'),
        ('战棋池','current_cards','WHERE bg_pool=1')):
        total,got,missing,failed=db.execute(base.format(source=frm)+where).fetchone()
        print(f"{label}：本地 {got:,}/{total:,}，未找到原画 {missing:,}，失败 {failed:,}，待查 {total-got-missing-failed:,}")


def verify(db):
    def invalid(row):
        try:
            decode(row[3],row[2])
        except (ValueError,OSError,SyntaxError):
            return row[1]

    pos=count=0
    bad=[]
    # Bounded batches release the read snapshot between checks for WAL checkpointing.
    with ThreadPoolExecutor(4) as pool:
        while True:
            rows=db.execute('SELECT rowid,card_id,mime,image FROM art WHERE rowid>? ORDER BY rowid LIMIT 64',(pos,)).fetchall()
            if not rows: break
            pos=rows[-1][0]
            count+=len(rows)
            bad.extend(k for k in pool.map(invalid,rows) if k)
    print('逐张解码',count,'损坏',len(bad),bad[:20])
    return not bad
