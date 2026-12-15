"""Optional, offline recovery from the user's installed Mac client. No game files are written."""
from collections import defaultdict
from io import BytesIO
from pathlib import Path
import gc
import re
import shutil
import sys
import warnings

from hs_art import decode, SCHEMA

GAME=Path('/Applications/Hearthstone')


def read_definitions(UnityPy, data, known):
    found=defaultdict(set)
    for index,p in enumerate(sorted(data.glob('carddef_*prefab*.unity3d'))):
        env=UnityPy.load(p.read_bytes())
        names={o.path_id:o.read().m_Name for o in env.objects if o.type.name=='GameObject'}
        for obj in env.objects:
            if obj.type.name!='MonoBehaviour':
                continue
            raw=obj.read_typetree()
            path=raw.get('m_PortraitTexturePath')
            if not path:
                continue
            k=names.get(raw['m_GameObject']['m_PathID'])
            guid=path.rpartition(':')[2]
            if k in known and re.fullmatch('[a-f0-9]{32}',guid):
                found[k].add(guid)
        if index%30==0:
            gc.collect()
    # Never choose between two conflicting portraits by file order.
    return {k:next(iter(g)) for k,g in found.items() if len(g)==1}


def import_art(db, db_path, clock):
    sys.path.insert(0,str(Path(__file__).resolve().parent/'.client-art-deps'))
    import UnityPy
    game_data=GAME/'Data'/'OSX'
    metadata=GAME/'Hearthstone.app'/'Contents'/'Resources'/'Data'/'globalgamemanagers'
    with metadata.open('rb') as f:
        version=re.search(rb'\d{4}\.\d+\.\d+[a-z]\d+',f.read(1024))
    if not version or not game_data.is_dir():
        raise ValueError('未识别本机客户端版本')
    UnityPy.config.FALLBACK_UNITY_VERSION=version[0].decode()
    warnings.filterwarnings('ignore',category=UnityPy.exceptions.UnityVersionFallbackWarning)
    db.executescript(SCHEMA)
    keys={r[0] for r in db.execute('SELECT DISTINCT card_id FROM members')}
    cached={r[0] for r in db.execute('SELECT card_id FROM art')}
    if keys<=cached:
        return
    missing=defaultdict(list)
    local={}
    for k,guid in read_definitions(UnityPy,game_data,keys).items():
        if k in cached:
            local.setdefault(guid,k)
        else:
            missing[guid].append(k)
    count=0
    with db:
        for g in list(missing):
            if g not in local:
                continue
            for k in missing.pop(g):
                count+=db.execute("""INSERT OR IGNORE INTO art
                    SELECT ?, 'client-shared:'||card_id, ?, mime,image FROM art WHERE card_id=?""",
                    (k,clock(),local[g])).rowcount
                db.execute("DELETE FROM art_attempts WHERE card_id=?",(k,))
    bundles=[*game_data.glob("cardtexture*_global-*-texture-*.unity3d"),
             *game_data.glob("essential*_global-texture-*.unity3d")]
    for index,p in enumerate(bundles):
        if not missing:
            break
        if shutil.disk_usage(Path(db_path).resolve().parent).free<2*1024**3:
            raise OSError("本地可用空间低于 2 GiB")
        env=UnityPy.load(p.read_bytes())
        rows=[]
        for g in set(env.container).intersection(missing):
            if env.container[g].type.name!='Texture2D':
                continue
            im=env.container[g].read().image
            if min(im.size)<48 or max(im.size)>2048:
                continue
            buf=BytesIO()
            im.save(buf,'WEBP',method=1,quality=91)
            payload=buf.getvalue()
            decode(payload,'image/webp')
            for k in missing.pop(g):
                rows.append((k,p.as_uri()+'#'+g,clock(),'image/webp',payload))
        if rows:
            with db:
                count+=db.executemany('INSERT OR IGNORE INTO art VALUES(?,?,?,?,?)',rows).rowcount
                db.executemany('DELETE FROM art_attempts WHERE card_id=?',[(v[0],) for v in rows])
        if index%8==0:
            gc.collect()
    print('客户端离线补图',count,'张；原有图片未覆盖。')
