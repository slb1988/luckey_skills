"""Code-only install/recovery, no DB access or writer startup.
Errors are not rollback receipts. Preserve evidence and keep writers stopped.
Recovery never replays installation: all-after completes evidence; partial restores
validated before bytes. Unknown bytes fail closed, under both original locks.
"""
import argparse,ctypes,errno,hashlib,json,os,stat
from pathlib import Path
import production_fast_core as core
from production_fast_core import environment,require,held_locks,path_ok,private_open,fsync_dir,ROOT,WORKER,strict,release_manifest,release_hashes
HERE=Path(__file__).resolve().parent
def sha(p):return hashlib.sha256(path_ok(p).read_bytes()).hexdigest()
def current(p):
    require(not p.is_symlink(),'symlink refused')
    return sha(p) if p.exists() else None

def durable_file(p,data):
    with private_open(p,os.O_WRONLY|os.O_CREAT|os.O_EXCL) as f:
        f.write(data);f.flush();os.fsync(f.fileno())
def sync_file(p):
    with private_open(p,os.O_RDONLY) as f:os.fsync(f.fileno())
def publish_exclusive(src,dst):
    # Darwin's RENAME_EXCL is a single no-replace rename; a crash can never
    # leave the record hardlinked to its staging name.
    libc=ctypes.CDLL('/usr/lib/libSystem.B.dylib',use_errno=True)
    f=libc.renamex_np;f.argtypes=[ctypes.c_char_p,ctypes.c_char_p,ctypes.c_uint];f.restype=ctypes.c_int
    if f(os.fsencode(src),os.fsencode(dst),4)!=0:
        err=ctypes.get_errno();raise OSError(err,os.strerror(err),str(dst))

def record_inode(fd,p,limit):
    st=os.fstat(fd);now=p.lstat()
    require(stat.S_ISREG(st.st_mode) and st.st_uid==os.getuid() and not st.st_mode&0o077 and st.st_nlink==1 and st.st_dev==p.parent.stat().st_dev and (st.st_dev,st.st_ino)==(now.st_dev,now.st_ino) and st.st_size<=limit,'unsafe record inode')
    return st

def verify_record(p,data):
    fd=os.open(p,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    try:
        record_inode(fd,p,len(data));require(os.pread(fd,len(data)+1,0)==data,'existing record differs');os.fsync(fd)
    finally:os.close(fd)

def atomic_record(p,data):
    require(p.parent.resolve(strict=True)==p.parent and len(data)<=4*1024**2,'record binding')
    tmp=p.with_name(p.name+'.tmp-'+hashlib.sha256(data).hexdigest())
    if os.path.lexists(p):
        verify_record(p,data)
        if os.path.lexists(tmp):
            verify_record(tmp,data);tmp.unlink()
        fsync_dir(p.parent);return
    opts=os.O_RDWR|os.O_NOFOLLOW|os.O_NONBLOCK
    try:fd=os.open(tmp,opts|os.O_CREAT|os.O_EXCL,0o600)
    except FileExistsError:fd=os.open(tmp,opts)
    try:
        st=record_inode(fd,tmp,len(data));prefix=os.pread(fd,len(data)+1,0)
        require(len(prefix)==st.st_size and data.startswith(prefix),'interrupted record bytes differ')
        pos=len(prefix)
        while pos<len(data):
            n=os.pwrite(fd,data[pos:],pos);require(n>0,'short record write');pos+=n
        os.fsync(fd);record_inode(fd,tmp,len(data));require(os.pread(fd,len(data)+1,0)==data,'record bytes changed')
        try:publish_exclusive(tmp,p)
        except FileExistsError:
            verify_record(p,data);record_inode(fd,tmp,len(data));tmp.unlink()
        fsync_dir(p.parent)
    finally:os.close(fd)
def encoded(v):return (core.encode(v)+'\n').encode()
def check_before(m):
    for n,h in m['before'].items():require(current(ROOT/n)==h,'production code drift: '+n)
def states(m):
    out={}
    for n,h in m['files'].items():
        actual=current(ROOT/n)
        require(actual in (m['before'][n],h),'unknown code bytes: '+n)
        out[n]='after' if actual==h else 'before'
    return out

def intent_for(m,approved):
    return dict(format=1,manifest_sha=approved,root=m['root'],worker=m['worker'],before=m['before'],after=m['files'],install=m['install'])
def backups(e,m):
    for n in m['install']:
        old=m['before'][n]
        if old is None:require(not (e/n).exists(),'unexpected backup')
        else:require(sha(e/n)==old,'backup SHA mismatch: '+n);sync_file(e/n)
    fsync_dir(e);fsync_dir(e.parent)
def terminal(e,approved,state):
    atomic_record(e/'installed.json',encoded(dict(manifest_sha=approved,state=state)))
    fsync_dir(e.parent)
    return dict(state=state,genesis=False)

def recover(e,m,approved,raw):
    require(e.is_dir(),'no install evidence');path_ok(e)
    st=states(m);marker=ROOT/'runtime/media-release.json'
    if marker.exists():require(path_ok(marker).read_bytes()==raw,'unknown/partial release marker')
    intent=e/'intent.json'
    if not intent.exists():
        check_before(m);require(not marker.exists(),'marker without intent')
        return terminal(e,approved,'aborted_before_intent')
    require(strict(path_ok(intent).read_text())==intent_for(m,approved),'intent mismatch')
    backups(e,m);sync_file(intent);fsync_dir(e);fsync_dir(e.parent)
    if (e/'installed.json').exists():
        term=strict(path_ok(e/'installed.json').read_text())
        require(term.get('manifest_sha')==approved,'terminal approval mismatch')
        if term.get('state')=='code_installed_migration_not_run':
            require(all(v=='after' for v in st.values()) and marker.exists(),'installed terminal drift')
            release_hashes(m,ROOT);sync_file(marker);fsync_dir(marker.parent)
        else:
            require(term.get('state') in ('rolled_back_code_only','aborted_before_intent'),'unknown terminal')
            check_before(m);require(not marker.exists(),'rollback marker conflict')
        return terminal(e,approved,term['state'])
    if all(v=='after' for v in st.values()):
        release_hashes(m,ROOT)
        for n in m['install']:sync_file(ROOT/n)
        fsync_dir(ROOT)
        # Complete only marker/evidence, never replay any payload overwrite.
        atomic_record(marker,raw)
        return terminal(e,approved,'code_installed_migration_not_run')
    require(not marker.exists(),'marker with partial code: manual review required')
    for n in reversed(m['install']):
        if st[n]!='after':continue
        if m['before'][n] is None:
            q=e/(n+'.removed-'+os.urandom(8).hex())
            os.rename(ROOT/n,q);fsync_dir(ROOT);fsync_dir(e)
        else:
            tmp=ROOT/(n+'.restore-'+os.urandom(8).hex())
            durable_file(tmp,(e/n).read_bytes());require(sha(tmp)==m['before'][n],'restore SHA mismatch')
            os.replace(tmp,ROOT/n);fsync_dir(ROOT)
    check_before(m)
    for n in m['install']:
        if m['before'][n] is not None:sync_file(ROOT/n)
    fsync_dir(ROOT)
    return terminal(e,approved,'rolled_back_code_only')

