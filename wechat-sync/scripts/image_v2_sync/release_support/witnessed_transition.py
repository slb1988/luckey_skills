"""One frozen old->new release only. Code backups, no database/media copies.
Forward recovery: recognize exact old/new files and one witnessed SQL receipt.
Unknown bytes/receipt state stop. Never call migrate/global_genesis.
"""
import argparse, uuid
from production_fast_core import *
import production_deploy as deploy
import media_lifecycle as life
from importer import token
from fast_publish import source_state,commit,dynamic_budget
from install_primitives import atomic_record,encoded,current,durable_file,sync_file
HERE=Path(__file__).absolute().parent

def blob(p):return path_ok(p).read_bytes()
def home_blob(p,limit=65536):
    p=Path(p).absolute();home=deploy.LEDGERS
    require(p.parent==home and p.name in ('media-saga.json','media-genesis.json','media-transition.json','collector.ledger','publish.ledger','media.ledger','collector.schema.json','lifecycle.json'),'unapproved HOME read')
    require(home.resolve(strict=True)==home,'redirected HOME witness')
    hs=home.stat();require(hs.st_uid==os.getuid() and not hs.st_mode&0o077,'unsafe HOME permissions')
    fd=os.open(p,os.O_RDONLY|os.O_NOFOLLOW)
    try:
        st=os.fstat(fd);now=p.stat()
        require(stat.S_ISREG(st.st_mode) and st.st_nlink==1 and st.st_uid==os.getuid() and not st.st_mode&0o077,'unsafe HOME inode')
        require(st.st_dev==hs.st_dev and (st.st_dev,st.st_ino)==(now.st_dev,now.st_ino),'HOME inode/device drift')
        require(st.st_size<=limit,'HOME size limit')
        with os.fdopen(fd,'rb',closefd=False) as f:data=f.read(limit+1)
        require(len(data)==st.st_size and len(data)<=limit,'HOME changed while reading')
        return data
    finally:os.close(fd)

def home_record(p,data):
    require(p==deploy.LEDGERS/'media-transition.json','unapproved HOME write')
    # Existing records must not pass through Data-only atomic_record/path_ok.
    if p.exists():
        require(home_blob(p)==data,'existing HOME record differs')
        with private_open(p,os.O_RDONLY) as f:os.fsync(f.fileno())
        fsync_dir(p.parent)
    else:atomic_record(p,data)

def path_preconditions(root,home,e):
    require(e.parent.resolve(strict=True)==e.parent and e.parent.stat().st_dev==root.stat().st_dev,'evidence parent device/path')
    require(os.access(e.parent,os.W_OK|os.X_OK),'evidence permissions')
    for directory in (root,root/'runtime',home):
        require(directory.resolve(strict=True)==directory and directory.is_dir(),'write parent redirected')
        require(os.access(directory,os.W_OK|os.X_OK),'write parent permissions')
    for name in ('collector.ledger','publish.ledger','media.ledger'):
        home_blob(home/name,Ledger.LIMIT);Ledger(home/name).records()
        require(os.access(home/name,os.W_OK),'witness not writable')
    for name in ('collector.schema.json','lifecycle.json','media-genesis.json'):
        strict(home_blob(home/name).decode())
    if (home/'media-transition.json').exists():home_blob(home/'media-transition.json')
    for db in (deploy.SOURCE,deploy.TARGET,deploy.MEDIA):
        path_ok(db)
        for suffix in ('-wal','-shm','-journal'):
            side=Path(str(db)+suffix)
            if side.exists():path_ok(side)
    require(os.access(deploy.TARGET,os.W_OK) and os.access(deploy.TARGET.parent,os.W_OK|os.X_OK),'target write permissions')

def put(p,b):
    # A crash can leave an inert temporary; retain it as evidence, never execute it.
    q=p.with_name(p.name+'.upgrade-'+uuid.uuid4().hex)
    durable_file(q,b);os.replace(q,p);fsync_dir(p.parent)
def hit(fault,stage):
    if fault==stage:raise RuntimeError('injected '+stage)
def read_binding(s,t,m,home):
    sl=Ledger(home/'collector.ledger');tl=Ledger(home/'publish.ledger');ml=Ledger(home/'media.ledger')
    cp=life.assert_current(s,t,m,sl,tl)
    return dict(checkpoint=cp,target=token(t),media=token(m,True),source=strict(encode(source_state(s,sl))),
        genesis_pointer=home_blob(home/'media-genesis.json').decode(),
        genesis_receipt=list(m.execute("SELECT * FROM candidate_media_receipts WHERE job='__genesis__'").fetchone()),
        heads={n:Ledger(home/(n+'.ledger')).records()[-1]['sha'] for n in ('collector','publish','media')})
def check_reader_parent(old,new,raw):
    require(old['format']==5 and new['format']==6 and old['installed']==RELEASE_INSTALLED,'reader predecessor')
    require(hashlib.sha256(raw).hexdigest()==READER_PARENT==new['parent_release_sha256']
            and old['files']==new['before'],'reader parent drift')
    for n,h in RELEASE_INSTALLED.items():
        require(current(HERE/(n+'.before'))==h,'unverified old reader: '+n)

def check_reader_binding(old,new,prior,home):
    if new['format']!=6:return
    require(old['format'] in (5,6) and new['before']==old['files'],'unknown reader predecessor')
    expected=dict(old['files'],**{'installed/'+n:h for n,h in old['installed'].items()})
    release=prior['checkpoint']['media_release']
    require(release['enabled'] is True and release['pins']==expected,'old checkpoint pin drift')
    verify_reader_genesis(strict(home_blob(home/'collector.schema.json').decode()),prior['source']['schema'])

def files_state(root,p):
    state={}
    for n,h in p['new']['files'].items():
        v=current(root/n);require(v in (p['new']['before'].get(n),h),'unknown code bytes: '+n);state[n]=v
    return state

def upgrade(root,p,approved,e,recover=False,fault=None,preflight=False):
    """Caller authenticates frozen package; fixture callers use only isolated roots."""
    root=Path(root);home=deploy.LEDGERS
    require(root==deploy.ROOT,'root binding')
    if root!=ROOT:isolated(root)
    else:environment();path_ok(root)
    oldraw=(HERE/'old-release.json').read_bytes();newraw=encoded(p['new'])
    require(strict(oldraw.decode())==p['old'],'old marker package mismatch')
    release_manifest(encode(p['new']));release_hashes(p['new'],HERE)
    with held_locks([root/'runtime/update.lock',deploy.WORKER]):
        require(not (home/'rollback.json').exists(),'rollback pending')
        saga=home/'media-saga.json'
        if saga.exists():
            require(p.get('allow_verified_empty_saga') is True,'saga not reviewed')
            require(home_blob(saga).decode()==p['empty_saga'],'saga drift')
            require(strict(p['empty_saga'])==dict(manifest_sha=p['target_manifest_sha']),'saga target binding')
            require(p['binding']['media']['kind']=='media_genesis' and p['binding']['target']['kind']=='media_code_upgrade_once','not an untouched import')
        # Only this frozen, proven-empty saga may be retired after successful upgrade.
        marker=root/'runtime/media-release.json';journal=home/'media-transition.json'
        require(blob(marker) in (oldraw,newraw),'unknown marker')
        state=files_state(root,p)
        path_preconditions(root,home,e)
        if p['new']['format']==6:
            require(hashlib.sha256(oldraw).hexdigest()==p['old_sha']==p['new']['parent_release_sha256'],'reader lineage drift')
            require(strict(home_blob(home/'lifecycle.json').decode())==strict(blob(root/'runtime/fast-active.json').decode()),'reader lifecycle drift')
            if p['old']['format']==5:check_reader_parent(p['old'],p['new'],oldraw)
            check_reader_binding(p['old'],p['new'],p['binding'],home)
            release_hashes(p['new'],HERE)
        s=ro(deploy.SOURCE);t=ro(deploy.TARGET) if preflight else deploy.writable(deploy.TARGET);m=ro(deploy.MEDIA)
        try:
            s.execute('BEGIN');m.execute('BEGIN');t.create_function('production_publish',0,lambda:1);t.execute('BEGIN' if preflight else 'BEGIN IMMEDIATE')
            cp=life.cp_read(t);prior=p['binding'];tl=Ledger(home/'publish.ledger')
            # Small immutable genesis pointer + existing receipt bind preserved history.
            require(home_blob(home/'media-genesis.json').decode()==prior['genesis_pointer'],'genesis pointer drift')
            require(list(m.execute("SELECT * FROM candidate_media_receipts WHERE job='__genesis__'").fetchone())==prior['genesis_receipt'],'genesis receipt drift')
            require(token(m,True)==prior['media'],'media advanced')
            require(source_state(s,Ledger(home/'collector.ledger'))==dict(prior['source'],sources=[tuple(x) for x in prior['source']['sources']]),'source advanced')
            for n in ('media','collector'):require(Ledger(home/(n+'.ledger')).records()[-1]['sha']==prior['heads'][n],n+' witness drift')
            Ledger(home/'media.ledger').reconcile(token(m,True))
            after=strict(encode(prior['checkpoint']));after['media_release']['pins']=p['new_pins']
            require(cp in (prior['checkpoint'],after),'checkpoint drift')
            if not (e/'intent.json').exists():
                require(not journal.exists() and not (e/'done.json').exists(),'unknown transition')
                require(cp==prior['checkpoint'] and token(t)==prior['target'],'prior target drift')
                require(blob(marker)==oldraw,'marker advanced without intent')
                require(all(state[n]==p['new']['before'].get(n) for n in state),'files advanced without intent')
                require(read_binding(s,t,m,home)==prior,'frozen binding drift')
                require(tl.path.stat().st_size<=tl.LIMIT-65536,'upgrade needs bounded ledger headroom; no implicit rotation')
                tl.reconcile(token(t))
                require(dynamic_budget(t,root)['permitted'],'upgrade transaction budget')
                for n in p['new']['install']:
                    require(os.access(root,os.W_OK|os.X_OK),'code parent permissions')
                pointer=strict(home_blob(home/'media-genesis.json').decode())
                genesis=life.load_intent(home/'media-genesis.json',root)
                require(digest(genesis)==pointer['sha'],'genesis closure drift')
                if preflight:
                    return dict(state='preflight_passed',first_write_reached=False,production_written=False,
                        data_device=root.stat().st_dev,home_device=home.stat().st_dev,
                        schema={k:digest(schema(d)) for k,d in [('source',s),('target',t),('media',m)]},
                        binding_sha=digest(prior),code_state='exact_old',intent=False)
                e.mkdir(mode=0o700,exist_ok=True);fsync_dir(e.parent)
                for n in p['new']['install']:
                    if p['new']['before'].get(n) is not None:atomic_record(e/n,blob(root/n))
                require(tl.path.stat().st_size<=tl.LIMIT-65536,'upgrade needs bounded ledger headroom; no implicit rotation')
                serial,lineage=tl.reconcile(token(t))
                nonce=digest(['image-addendum-code-upgrade',approved,prior['heads']['publish'],lineage,serial+1])[:32]
                receipt=dict(kind='media_code_upgrade_once',serial=serial+1,lineage=lineage,nonce=nonce,checkpoint=digest(after),package_sha=approved,prior_release=p['old_sha'])
                intent=dict(package_sha=approved,receipt=receipt)
                atomic_record(e/'intent.json',encoded(intent));hit(fault,'after_intent')
            else:
                require(not preflight,'existing intent: diagnose/recovery required; no replay')
                require(recover,'existing intent requires explicit recovery')
                intent=strict(blob(e/'intent.json').decode());require(intent['package_sha']==approved,'intent package mismatch')
            sync_file(e/'intent.json');fsync_dir(e);fsync_dir(e.parent)
            receipt=intent['receipt']
            require(receipt['checkpoint']==digest(after) and receipt['package_sha']==approved and receipt['prior_release']==p['old_sha'],'receipt binding drift')
            for n in p['new']['install']:
                if p['new']['before'].get(n) is not None:require(current(e/n)==p['new']['before'][n],'backup drift')
            if (e/'done.json').exists():
                require(not saga.exists(),'unexpected saga after completed upgrade')
                require(not journal.exists() and strict(blob(e/'done.json').decode())==intent,'terminal drift')
                require(cp==after and token(t)==receipt and blob(marker)==newraw,'terminal state drift');tl.reconcile(receipt)
                require(all(state[n]==h for n,h in p['new']['files'].items()),'terminal code drift')
                atomic_record(e/'done.json',encoded(intent))
                return dict(state='already_upgraded',business_replayed=False)
            home_record(journal,encoded(dict(protocol='voice-code-upgrade-once',evidence=str(e),package_sha=approved)))
            hit(fault,'after_journal')
            tok=token(t)
            require(tok in (prior['target'],receipt),'unknown target receipt')
            expected=dict(kind='PREPARE',serial=receipt['serial'],nonce=receipt['nonce'],prior=prior['target'],previous=prior['heads']['publish'])
            prepared=dict(expected,sha=digest(expected))
            committed=dict(kind='COMMIT',serial=receipt['serial'],nonce=receipt['nonce'],token=receipt,previous=prepared['sha'])
            committed['sha']=digest(committed)
            if tok==receipt:
                require(tl.records()[-1] in (prepared,committed),'unexpected committed witness head')
                require(cp==after,'committed checkpoint mismatch');tl.reconcile(tok,repair=True)
            else:
                require(cp==prior['checkpoint'],'checkpoint without receipt')
                rs=tl.records();last=rs[-1]
                if last['sha']==prior['heads']['publish']:
                    tl.reconcile(tok);tl.append('PREPARE',serial=receipt['serial'],nonce=receipt['nonce'],prior=tok)
                else:require(last==dict(expected,sha=digest(expected)),'unknown pending witness')
            hit(fault,'after_prepare')
            for n in p['new']['install']:
                if state[n]!=p['new']['files'][n]:put(root/n,blob(HERE/n))
                hit(fault,'file:'+n)
            release_hashes(p['new'],root);hit(fault,'after_files')
            if tok!=receipt:
                require(dynamic_budget(t,root)['permitted'],'upgrade transaction budget')
                t.execute('UPDATE production_checkpoint SET value=? WHERE id=1',(encode(after),))
                commit(t,tl,receipt,'after_commit' if fault=='after_sql' else None)
            else:t.rollback()
            hit(fault,'after_witness')
            if blob(marker)!=newraw:put(marker,newraw)
            hit(fault,'after_marker')
            if saga.exists():
                require(p.get('allow_verified_empty_saga') is True and home_blob(saga).decode()==p['empty_saga'],'empty saga drift at retirement')
                require(token(m,True)==prior['media'] and prior['media']['kind']=='media_genesis','media advanced before retirement')
                tl.reconcile(receipt)
                atomic_record(e/'retired-empty-saga.json',encoded(dict(saga=strict(p['empty_saga']),prior_target=prior['target'],media=prior['media'],upgrade_receipt=receipt)))
                saga.unlink();fsync_dir(home)
                hit(fault,'after_empty_saga_retired')
            # Durable terminal goes AFTER journal removal. If removal succeeds and
            # terminal write fails, recovery reconstructs from the unchanged intent.
            journal.unlink();fsync_dir(home);hit(fault,'after_unfence')
            atomic_record(e/'done.json',encoded(intent))
            return dict(state='upgraded',genesis_rebuilt=False,databases_copied=False)
        finally:s.close();t.close();m.close()

