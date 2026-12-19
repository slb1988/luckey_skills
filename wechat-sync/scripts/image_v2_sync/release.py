"""Install/update the pinned production copy of image_v2_sync.py through one witnessed code upgrade.

  build     --evidence <new validation dir>   copy current production code + this skill's module into payload/
  build-reader --evidence ... --backup ... --backup-sha ...  stage a reviewed 5 -> 6 dependency transition
  freeze    --evidence ...                    bind package.json to the live archive (read-only, both locks)
  preflight --evidence ... --package-sha X    witnessed_transition dry run (no writes)
  upgrade   --evidence ... --package-sha X --user-approved   install files, marker and one target receipt

Regular builds enroll the module once, then change ONLY image_v2_sync.py. A separate build-reader
requires the reviewed predecessor and vendor backup; it changes no image module, historical manifest
or installed vendor bytes. Later format-6 media builds retain the module-only rule.
Run with the fixed Violoop Python. Never edits production outside witnessed_transition.upgrade.
"""
import argparse,hashlib,importlib.util,json,os,shutil,sys
from pathlib import Path
HERE=Path(__file__).resolve().parent;ROOT=Path('/Volumes/Data/wechat-sync')
PY=Path('/Users/sun/Library/Application Support/violoop/pc/runtime/python/venv/bin/python3')
MOD='image_v2_sync.py';FIRST=('image_v2_sync.py','media_lifecycle.py','production_fast_core.py')
sha=lambda b:hashlib.sha256(b).hexdigest()
enc=lambda v:json.dumps(v,sort_keys=True,separators=(',',':'),ensure_ascii=False,allow_nan=False)
dig=lambda v:sha(enc(v).encode())
pack=lambda v:(enc(v)+'\n').encode()
def need(ok,why):
    if not ok:raise SystemExit('refused: '+why)

LIFECYCLE_ANCHOR="CODE += ('archive_scope.py','generation_merge.py','sync_once.py','update_archive.py')\n"
CORE_ANCHOR="def release_manifest(text):\n    m=strict(text)\n"
CORE_VALIDATOR='''
SYNC_BASE_PARENT='{parent}'
SYNC_BASE_BEFORE='{before}'
SYNC_FIXED='{fixed}'
SYNC_FIRST_INSTALL=('image_v2_sync.py','media_lifecycle.py','production_fast_core.py')
def image_sync_successor(m):
    """Format 5: first enrollment of image_v2_sync.py, then module-only successors; all other bytes fixed."""
    require(set(m)=={{'format','root','worker','witness','files','installed','before','install','authorization','parent_release_sha256'}} and type(m['format']) is int and m['format']==5 and m['authorization']=='REQUIRES_PARENT_APPROVAL','image sync successor schema')
    require((m['root'],m['worker'],m['witness'])==(str(ROOT),str(WORKER),str(WORKER.parent/'fast-witness')),'image sync paths')
    require(m['installed']==RELEASE_INSTALLED and type(m['before']) is dict and type(m['files']) is dict and set(m['before'])==set(m['files']) and 'image_v2_sync.py' in m['files'],'image sync names')
    require(digest({{n:v for n,v in m['files'].items() if n not in ('production_fast_core.py','image_v2_sync.py')}})==SYNC_FIXED and m['files']['production_fast_core.py']==hashlib.sha256(path_ok(Path(__file__).absolute()).read_bytes()).hexdigest(),'image sync fixed bytes')
    for h in m['files'].values():require(type(h) is str and len(h)==64 and set(h)<=set('0123456789abcdef'),'invalid release SHA')
    p=m['parent_release_sha256'];delta={{n for n in m['files'] if m['files'][n]!=m['before'][n]}}
    if p==SYNC_BASE_PARENT:require(digest(m['before'])==SYNC_BASE_BEFORE and m['install']==list(SYNC_FIRST_INSTALL) and delta==set(SYNC_FIRST_INSTALL),'first image sync release')
    else:require(type(p) is str and len(p)==64 and set(p)<=set('0123456789abcdef') and m['install']==['image_v2_sync.py'] and delta=={{'image_v2_sync.py'}} and m['before']['image_v2_sync.py'] is not None,'module-only image sync update')
    return m

'''
CORE_BRANCH="    if type(m) is dict and type(m.get('format')) is int and m['format']==5:return image_sync_successor(m)\n"

def build(E, *, backup=None, backup_sha=None):
    need(os.path.ismount('/Volumes/Data') and E.parent==ROOT/'validation' and E.is_dir() and E.resolve()==E
         and E.stat().st_dev==ROOT.stat().st_dev and not E.stat().st_mode&0o077 and not any(E.iterdir()),
         'empty private validation directory required')
    oldraw=(ROOT/'runtime/media-release.json').read_bytes();old=json.loads(oldraw)
    first=old['format'] not in (5,6)
    installing_readers=backup is not None
    installed=old['installed']
    if installing_readers:
        from release_support import reader_successor as reader
        installed=reader.reviewed(ROOT,backup,backup_sha,oldraw,old)
        spec=importlib.util.spec_from_file_location('reader_parent',ROOT/'production_fast_core.py')
        parent=importlib.util.module_from_spec(spec);spec.loader.exec_module(parent)
        parent.environment()
        need(parent.release_manifest(oldraw.decode())==old,'invalid predecessor')
    D=E/'payload';D.mkdir(mode=0o700)
    for n in old['files']:shutil.copy2(ROOT/n,D/n)
    (D/'old-release.json').write_bytes(oldraw)
    for n in ('witnessed_transition.py','install_primitives.py'):shutil.copy2(HERE/'release_support'/n,D/n)
    if installing_readers:
        before=dict(old['files']);install=list(reader.INSTALL)
        reader.stage(D,sha(oldraw),before,installed)
        for n in old['installed']:
            shutil.copy2(backup/'pinned'/n,D/(n+'.before'))
        (D/'reviewed-backup.sha256').write_text(backup_sha+'\n')
    else:
        shutil.copy2(HERE/MOD,D/MOD)
    if first:
        need(MOD not in old['files'],'module already pinned under a non-format-5 release')
        s=(D/'media_lifecycle.py').read_text();need(s.count(LIFECYCLE_ANCHOR)==1,'media_lifecycle anchor');(D/'media_lifecycle.py').write_text(s.replace(LIFECYCLE_ANCHOR,LIFECYCLE_ANCHOR+"CODE += ('image_v2_sync.py',)\n"))
        before=dict(old['files'],**{MOD:None})
        files={n:sha((D/n).read_bytes()) for n in before if n!='production_fast_core.py'}
        fixed=dig({n:v for n,v in files.items() if n!=MOD})
        c=(D/'production_fast_core.py').read_text();need(c.count(CORE_ANCHOR)==1 and 'image_sync_successor' not in c,'core anchor')
        c=c.replace(CORE_ANCHOR,CORE_VALIDATOR.format(parent=sha(oldraw),before=dig(before),fixed=fixed)+CORE_ANCHOR+CORE_BRANCH);(D/'production_fast_core.py').write_text(c)
        install=list(FIRST)
    elif not installing_readers:
        before=dict(old['files']);install=[MOD];need(sha((D/MOD).read_bytes())!=before[MOD],'module unchanged; nothing to release')
    files={n:sha((D/n).read_bytes()) for n in before}
    fmt=6 if installing_readers or old['format']==6 else 5
    new=dict(format=fmt,root=old['root'],worker=old['worker'],witness=old['witness'],installed=installed,authorization='REQUIRES_PARENT_APPROVAL',parent_release_sha256=sha(oldraw),before=before,files=files,install=install)
    (E/'new-release.json').write_bytes(pack(new))
    seal={str(p.relative_to(E)):sha(p.read_bytes()) for p in sorted(D.iterdir())};seal['new-release.json']=sha(pack(new))
    (E/'code-seal.json').write_bytes(pack(seal))
    return dict(state='built',first_release=first,install=install,seal_sha256=sha(pack(seal)),module_sha256=files[MOD])

def verify_payload(E,expected=None):
    D=E/'payload'
    need(E.parent==ROOT/'validation' and D.resolve(strict=True)==D and
         not E.stat().st_mode&0o077 and not D.stat().st_mode&0o077,'private release directory required')
    device=ROOT.stat().st_dev
    def read(p):
        need(p.resolve(strict=True)==p and p.is_file() and p.stat().st_dev==device and
             p.stat().st_nlink==1 and p.stat().st_uid==os.getuid(),'unsafe release file')
        return p.read_bytes()
    raw=read(E/'code-seal.json')
    need(expected is None or sha(raw)==expected,'unapproved payload seal')
    seal=json.loads(raw)
    need(raw==pack(seal),'noncanonical payload seal')
    actual={'payload/'+p.name for p in D.iterdir()}|{'new-release.json'}
    need(set(seal)==actual,'missing or unsealed payload member')
    for n,h in seal.items():need(sha(read(E/n))==h,'sealed payload drift: '+n)
    return seal

def init(E,expected=None):
    need(PY.resolve()==Path(sys.executable).resolve() and os.path.ismount('/Volumes/Data'),'fixed runtime and volume required')
    # Importing a candidate must never add __pycache__ to the sealed directory.
    sys.dont_write_bytecode=True
    D=E/'payload';seal=verify_payload(E,expected)
    new=json.loads((E/'new-release.json').read_bytes());old=json.loads((D/'old-release.json').read_bytes())
    need(sha((D/'old-release.json').read_bytes())==new['parent_release_sha256'],'predecessor SHA mismatch')
    members=set(new['files'])|{'old-release.json','witnessed_transition.py','install_primitives.py'}
    if (old['format'],new['format'])==(5,6):
        members.update({'reviewed-backup.sha256','sync_engine.py.before','cipher_reader.py.before'})
    need(set(seal)=={'payload/'+n for n in members}|{'new-release.json'},'unexpected release closure')
    sys.path[:]=[str(D)]+[p for p in sys.path if p and (p.startswith(sys.base_prefix+'/') or p.startswith(sys.prefix+'/'))]
    for n in ('archive_location','generation_safety'):
        need(sha((ROOT/(n+'.py')).read_bytes())==old['files'][n+'.py']==new['files'][n+'.py'],'unchanged preload mismatch')
        spec=importlib.util.spec_from_file_location(n,ROOT/(n+'.py'));mod=importlib.util.module_from_spec(spec);sys.modules[n]=mod;spec.loader.exec_module(mod)
    import production_fast_core as c
    need(c.release_manifest((E/'new-release.json').read_text())==new,'payload core rejects new release');c.release_hashes(new,D)
    import media_lifecycle as life
    pins=dict(new['files'],**{'installed/'+k:v for k,v in new['installed'].items()});need(pins==life.pins(),'runtime pin closure');return c,old,new,pins,seal

def freeze(E):
    c,old,new,pins,seal=init(E)
    import witnessed_transition as up, production_deploy as dep
    from production_rollback import check_idle,read_json
    from contextlib import closing,ExitStack
    need(not (E/'package.json').exists(),'package already frozen')
    with c.held_locks([ROOT/'runtime/update.lock',dep.WORKER]),ExitStack() as st:
        check_idle(dep.LEDGERS);need((ROOT/'runtime/media-release.json').read_bytes()==(E/'payload/old-release.json').read_bytes(),'marker drift')
        need(read_json(ROOT/'runtime/fast-active.json')==read_json(dep.LEDGERS/'lifecycle.json'),'lifecycle drift')
        if (old['format'],new['format'])==(5,6):
            up.check_reader_parent(old,new,(E/'payload/old-release.json').read_bytes())
            c.release_hashes(new,E/'payload')
        else:
            c.release_hashes(old,ROOT)
        for n,h in new['before'].items():need((sha((ROOT/n).read_bytes()) if (ROOT/n).exists() else None)==h,'production code differs from before: '+n)
        for n in ('media-transition.json','media-saga.json','rollback.json'):need(not os.path.lexists(dep.LEDGERS/n),'unfinished writer: '+n)
        s,t,m=[st.enter_context(closing(c.ro(p))) for p in (dep.SOURCE,dep.TARGET,dep.MEDIA)]
        for d in (s,t,m):d.execute('BEGIN')
        dep.check_scope(t)
        b=up.read_binding(s,t,m,dep.LEDGERS)
        up.check_reader_binding(old,new,b,dep.LEDGERS)
    p=dict(format=new['format'],old=old,old_sha=new['parent_release_sha256'],new=new,new_pins=pins,binding=b,allow_verified_empty_saga=False,target_manifest_sha='0'*64,target_count=0,seal_sha256=sha(pack(seal)))
    raw=pack(json.loads(c.encode(p)))
    with (E/'package.json').open('xb') as f:
        f.write(raw);f.flush();os.fsync(f.fileno())
    c.fsync_dir(E)
    return dict(state='frozen_not_installed',package_sha256=sha(raw))

def run(E,pkg_sha,approved,phase):
    raw=(E/'package.json').read_bytes();need(sha(raw)==pkg_sha,'exact package SHA required')
    c,old,new,pins,seal=init(E,json.loads(raw)['seal_sha256']);p=c.strict(raw.decode())
    need(p['new']==new and p['old']==old and p['new_pins']==pins and p['seal_sha256']==sha(pack(seal)),'package/payload mismatch')
    import witnessed_transition as up
    if phase=='preflight':return up.upgrade(ROOT,p,pkg_sha,E/'upgrade',preflight=True)
    need(approved,'--user-approved required (record who approved in the run report)');need(not (E/'upgrade').exists(),'existing upgrade evidence: inspect, never replay')
    up.upgrade(ROOT,p,pkg_sha,E/'upgrade',preflight=True);return up.upgrade(ROOT,p,pkg_sha,E/'upgrade')

if __name__=='__main__':
    os.umask(0o077);ap=argparse.ArgumentParser();ap.add_argument('phase',choices=['build','build-reader','freeze','preflight','upgrade']);ap.add_argument('--evidence',type=Path,required=True)
    ap.add_argument('--backup',type=Path);ap.add_argument('--backup-sha')
    ap.add_argument('--package-sha');ap.add_argument('--user-approved',action='store_true');a=ap.parse_args();E=a.evidence.absolute()
    if a.phase=='build-reader':
        need(a.backup and a.backup_sha,'reviewed backup and SHA required')
        r=build(E,backup=a.backup.absolute(),backup_sha=a.backup_sha)
    else:
        need(a.backup is None and a.backup_sha is None,'unexpected reader inputs')
        r=build(E) if a.phase=='build' else freeze(E) if a.phase=='freeze' else run(E,a.package_sha,a.user_approved,a.phase)
    print(enc(r),flush=True)
