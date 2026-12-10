"""Report (default) or delete (--apply) validation/ entries that nothing depends on.

  "$PY" prune_validation.py [--min-age-days 2] [--apply]

KEEP (never deleted):
  * referenced by production code/tests (*.py), runtime markers, witness ledgers (fast-witness/*.json),
    or docs (README/AGENTS/GENERATION-MERGE/docs/**);
  * modified within --min-age-days, or an image_v2_sync plan bound to a pending media saga;
  * containing any file > 1 MB that is neither a SQLite copy nor content already stored in media/ (by SHA-256).
DELETABLE: everything else. Run during no sync (takes the update lock only to read the saga state).
"""
import argparse,hashlib,json,os,shutil,sys,time
from pathlib import Path
R=Path('/Volumes/Data/wechat-sync');V=R/'validation';HOME=Path('/Users/sun/Library/Application Support/WeChat-Export/fast-witness')
SQL=('.sqlite','.sqlite3','.db','.sqlite-wal','.sqlite-shm','.sqlite3-wal','.sqlite3-shm','.sqlite-journal')

def refs():
    srcs=list(R.glob('*.py'))+list(R.glob('*.md'))+list(R.glob('*.sh'))+list((R/'runtime').glob('*'))+list((R/'docs').rglob('*.md'))+list((R/'backend').glob('*.py'))+list((R/'tools').glob('*.py'))+list(HOME.glob('*.json'))
    out={}
    for p in srcs:
        try:out[p]=p.read_text(errors='ignore')
        except (OSError,IsADirectoryError):pass
    return out

def media_names():
    return {p.name.split('.')[0] for p in (R/'media').iterdir()}

def sha(p):
    h=hashlib.sha256()
    with open(p,'rb') as f:
        for b in iter(lambda:f.read(1<<20),b''):h.update(b)
    return h.hexdigest()

def classify(d,texts,media,min_age):
    hit=sorted({p.name for p,t in texts.items() if d.name in t})
    if hit:return 'keep','referenced by '+', '.join(hit[:3]),0
    newest=0;total=0;unknown=[]
    for root,_,fs in os.walk(d) if d.is_dir() else [(str(d.parent),[],[d.name])]:
        for f in fs:
            p=Path(root)/f;st=p.lstat();total+=st.st_size;newest=max(newest,st.st_mtime)
            if st.st_size>1<<20 and not p.name.endswith(SQL) and sha(p) not in media:unknown.append(str(p.relative_to(V)))
    if time.time()-newest<min_age*86400:return 'keep','recent',total
    if (d/'plan.json').is_file() and (HOME/'media-saga.json').exists():
        if hashlib.sha256((d/'plan.json').read_bytes()).hexdigest()==json.loads((HOME/'media-saga.json').read_text()).get('manifest_sha'):return 'keep','pending media saga plan',total
    if unknown:return 'keep',f'{len(unknown)} large non-SQLite files not in media/ (e.g. {unknown[0]})',total
    return 'delete','unreferenced; only SQLite copies, media duplicates or small evidence',total

def main():
    ap=argparse.ArgumentParser();ap.add_argument('--min-age-days',type=float,default=2);ap.add_argument('--apply',action='store_true');a=ap.parse_args()
    if not os.path.ismount('/Volumes/Data'):sys.exit('refused: /Volumes/Data not mounted')
    texts=refs();media=media_names();rows=[]
    for d in sorted(V.iterdir()):
        if d.name=='.DS_Store':continue
        c,why,n=classify(d,texts,media,a.min_age_days);rows.append((d,c,why,n))
    dele=[r for r in rows if r[1]=='delete'];keep=[r for r in rows if r[1]=='keep']
    for d,c,why,n in sorted(rows,key=lambda r:-r[3]):print(f'{c:6} {n/1e9:7.2f} GB  {d.name}  — {why}')
    print(json.dumps(dict(delete=len(dele),delete_gb=round(sum(r[3] for r in dele)/1e9,2),keep=len(keep),keep_gb=round(sum(r[3] for r in keep)/1e9,2),applied=a.apply)))
    if a.apply:
        for d,_,_,_ in dele:
            if d.is_dir():shutil.rmtree(d)
            else:d.unlink()
        print('deleted',len(dele))
if __name__=='__main__':main()
