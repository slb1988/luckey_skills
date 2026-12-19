"""One user-requested sync, run end to end in order (never scheduled):
  collect (new arrivals since the last captured row per table by default) -> verified stop -> sync_once publish -> idempotence
  -> local media for the scope -> outbox risk register (pending only) -> checks.
  --watch-only refreshes the register without collecting, publishing or probing WeChat media.

  PY=<fixed Violoop python>; "$PY" sync_all.py [--media-scope pending|conversation:<id>|none]
        [--check <conversation_id> ...] [--include-history [--max-polls N] | --no-collect]
Evidence: /Volumes/Data/wechat-sync/validation/sync-<random>/ (+ -media sibling). Exit 1 on any refusal or check failure.
"""
import sys, os, argparse, tempfile, subprocess
from pathlib import Path
os.umask(0o077)
ROOTPATH=Path('/Volumes/Data/wechat-sync');HERE=Path(__file__).resolve().parent
PYBIN=Path('/Users/sun/Library/Application Support/violoop/pc/runtime/python/venv/bin/python3')
SKILLBIN=Path('/Users/sun/.violoop/skills/wechat-sync/scripts');TMP=ROOTPATH/'collector/work/tmp'
if __name__=='__main__' and os.environ.get('SYNC_ALL_ENV')!='1':
    if Path(sys.executable).resolve()!=PYBIN.resolve() or not os.path.ismount('/Volumes/Data'):raise SystemExit('refused: fixed Violoop python and mounted /Volumes/Data required')
    env=dict(os.environ,SYNC_ALL_ENV='1',CLI=str(SKILLBIN/'wechat_sync.py'),TMPDIR=str(TMP),SQLITE_TMPDIR=str(TMP),PYTHONPATH=str(SKILLBIN))
    os.execve(str(PYBIN),[str(PYBIN),'-B',__file__,*sys.argv[1:]],env)
ARGS=argparse.ArgumentParser();ARGS.add_argument('--media-scope',default='pending');ARGS.add_argument('--check',action='append',default=[])
def poll_limit(value):
    n=int(value)
    if n<2:raise argparse.ArgumentTypeError('at least two polls required')
    return n

ARGS.add_argument('--max-polls',type=poll_limit,help='explicit bounded history collection (>=2)')
MODE=ARGS.add_mutually_exclusive_group()
MODE.add_argument('--include-history',action='store_true',help='also drain the original historical cursors')
MODE.add_argument('--no-collect',action='store_true')
def watch_plan(value):
    if not value or Path(value).name != value:
        raise argparse.ArgumentTypeError('expected a media evidence directory name')
    return value

MODE.add_argument('--watch-only',nargs='?',const=True,type=watch_plan,metavar='MEDIA_PLAN',
                  help='inventory only; optionally reuse notes from the latest committed pending plan')
POLL_STALL_SECONDS=45*60
A=ARGS.parse_args() if __name__=='__main__' else None
if A and A.watch_only and (A.check or A.max_polls or A.media_scope!='pending'):
    ARGS.error('--watch-only does not collect, select media or run page checks')
OUT=Path(tempfile.mkdtemp(prefix='watch-' if A.watch_only else 'sync-',dir=ROOTPATH/'validation')) if A else None
sys.path.insert(0,str(ROOTPATH))
import os,sys,shutil,contextlib
from pathlib import Path
from production_deploy import ROOT,SOURCE,TARGET,MEDIA,WORKER,LEDGERS,check_scope
from production_fast_core import environment,release_root,path_ok,held_locks,require,strict,digest,Ledger,ro
from production_rollback import check_idle,read_json
from collector_protocol import SKILL,budget,token
from fast_publish import target_token
from media_lifecycle import assert_current,pins
from sync_engine import MESSAGE_FILE
import wechat_sync as cli

def totals(t):
    n,c,d,g=t.execute("select coalesce(sum(message_count),0),count(*),count(distinct conversation),coalesce(sum(conversation like '%@chatroom'),0) from conversation_summary").fetchone()
    require(c==d,'conversation summary uniqueness')
    return dict(messages=n,conversations=c,groups=g)

def bound():
    environment();release_root(ROOT)
    require(Path(cli.__file__).resolve(strict=True)==SKILL/'wechat_sync.py'==Path(os.environ['CLI']),'installed CLI mismatch')
    require(Path(os.environ['TMPDIR'])==path_ok(ROOT/'collector/work/tmp')==Path(os.environ['SQLITE_TMPDIR']),'temp storage mismatch')
    cfg=strict((WORKER.parent/'config.json').read_text())
    profile=strict(path_ok(ROOT/'collector/generation-profile.json').read_text())
    a=Path(cfg['account'])
    require(cfg['output']==profile['source']==str(path_ok(SOURCE)) and a.resolve(strict=True)==a and a.name=='db_storage' and a.parent.name==profile['account'],'account/source/profile mismatch')
    return a

def idle_collector(st):
    """Stopped cleanly, or a stale 'error' left by a crashed worker (no live worker, lock free). Ledger state is
    checked separately by assert_current; a torn collector PREPARE needs production_deploy.py recover first."""
    if st.get('initialized') is not True or st.get('running') is not False or cli.running(cli.HOME):return False
    if st.get('state')=='stopped' and not st.get('errors'):return True
    if st.get('state')=='error':
        with (OUT/'stale-collector-error.json').open('w') as f:print(encode(dict(errors=st.get('errors'),pid=st.get('pid'),instance=st.get('instance'))),file=f)
        return True
    return False

def preflight():
    a=bound()
    st=cli.get_status()
    require(idle_collector(st),'collector not stopped cleanly')
    with held_locks([ROOT/'runtime/update.lock',WORKER]),contextlib.ExitStack() as stack:
        check_idle(LEDGERS)
        require(read_json(path_ok(ROOT/'runtime/fast-active.json'))==read_json(LEDGERS/'lifecycle.json'),'fast marker mismatch')
        s,t,m=[stack.enter_context(contextlib.closing(ro(p))) for p in (SOURCE,TARGET,MEDIA)]
        for d in (s,t,m):d.execute('BEGIN')
        check_scope(t)
        cp=assert_current(s,t,m,Ledger(LEDGERS/'collector.ledger'),Ledger(LEDGERS/'publish.ledger'))
        require(cp['media_release']['pins']==pins() and target_token(t)['checkpoint']==digest(cp) and cp['last']==cp['source']['token']['high'],'checkpoint drift')
        shards={str(p.relative_to(a)) for p in (a/'message').glob('*.db') if MESSAGE_FILE.fullmatch(p.name)}
        require(shards and shards=={name for name,_ in cp['source']['sources']},'source shard set changed')
        bs,bt=budget(s,ROOT),budget(t,ROOT)
        require(bs['permitted'] and bt['permitted'],'disk budget')
        return dict(checkpoint=digest(cp),media_head=digest(cp['media_token']),high=cp['last'],summary=totals(t),shards=len(shards),free_bytes=shutil.disk_usage(ROOT).free,source_bytes=SOURCE.stat().st_size,target_bytes=TARGET.stat().st_size,media_bytes=MEDIA.stat().st_size)

import collections, json, time, signal, subprocess
from production_fast_core import encode, schema
from fast_publish import source_state
from importer import token as media_token

def stage(name,**fields):
    row=dict(time=time.time(),stage=name,**fields)
    with (OUT/'stages.jsonl').open('a') as f:
        print(encode(row),file=f,flush=True);os.fsync(f.fileno())
    print(encode(row),flush=True)

def store_result(name,r):
    with (OUT/name).open('x') as f:
        print(encode(r),file=f,flush=True);os.fsync(f.fileno())

def brief(r):return {k:r[k] for k in ('high','summary','shards','free_bytes','source_bytes','target_bytes','media_bytes')}

def status():return strict((WORKER.parent/'status.json').read_text())

def safe_error(exc):
    msg=str(exc)
    if type(exc).__name__=='ExportError':
        if '钥匙串' in msg or 'Keychain' in msg:return 'configured credential unavailable'
        if '密钥' in msg or 'key' in msg.lower():return 'configured credential not accepted'
        return 'installed collector could not start or verify configured source'
    if isinstance(exc,(AssertionError,RuntimeError,ValueError)) and msg and len(msg)<160 and all(c.isascii() and (c.isalnum() or c in ' ._-:;') for c in msg):return msg
    return type(exc).__name__

def collection_mode(args):
    if args.no_collect:return 'none'
    if args.include_history or args.max_polls is not None:return 'history'
    return 'latest'


def collect_latest(before):
    import latest_messages as latest
    account=bound()
    require(idle_collector(cli.get_status()) and not cli._children, 'worker not idle')
    stable=polls=0
    last=time.time()
    high=before['high']
    deadline=time.monotonic()+POLL_STALL_SECONDS
    cancelled=False

    def request_stop(*_):
        nonlocal cancelled
        cancelled=True

    def check():
        if cancelled or (WORKER.parent/'stop.request').exists():raise RuntimeError('latest collection cancelled')
        if time.monotonic()>=deadline:raise RuntimeError('collector stalled: no fresh poll for 45 minutes')
        require(shutil.disk_usage(ROOT).free>12*1024**3,'disk reserve low')

    with contextlib.ExitStack() as stack:
        # Observe cancellation between batches, never mid-witness commit.
        for sig in (signal.SIGINT,signal.SIGTERM):
            stack.callback(signal.signal,sig,signal.signal(sig,request_stop))
        check()
        engine,expected,state=stack.enter_context(latest.session(account,before['checkpoint']))
        stage('collector_started',pid=state['pid'],mode='latest')
        while stable<2:
            observed=latest.poll(engine,expected,check)
            require(not observed['errors'] and type(observed['catching_up']) is bool
                    and observed['last_poll']>last and observed['sources']==before['shards']
                    and observed['change_sequence']==high+observed['changes_this_poll'],'latest poll drift')
            state.update(observed)
            cli.write_json(WORKER.parent/'status.json',state)
            high=state['change_sequence'];last=state['last_poll']
            polls+=1;stable=0 if state['catching_up'] else stable+1
            stage('poll',poll=polls,mode='latest',high=high,changes=state['changes_this_poll'],
                  messages=state['messages'],deferred=state['scope_deferred_this_poll'],
                  catching_up=state['catching_up'],errors=0)
            deadline=time.monotonic()+POLL_STALL_SECONDS
            if stable<2:time.sleep(3)
        check()
    stopped=status()
    require(stopped==state and stopped['state']=='stopped' and not cli.running(cli.HOME),'latest stop not verified')
    stage('collector_stopped',polls=polls,mode='latest',high=high,errors=0,caught_up=True)
    return high,True,polls


def collect_history():
    old=cli.get_status()
    require(idle_collector(old),'worker not idle')
    require(not cli._children and not (WORKER.parent/'stop.request').exists(),'existing worker lifecycle request')
    started=time.time();child=None;instance=None;last=started;polls=stable=0
    def alarm(*args):raise RuntimeError('collector startup timed out')
    try:
        signal.signal(signal.SIGALRM,alarm);signal.alarm(240)
        try:
            with open(os.devnull,'w') as sink,contextlib.redirect_stdout(sink):cli.start()
        finally:signal.alarm(0)
        kids=list(cli._children.values());require(len(kids)==1,'no unique direct child')
        child=kids[0];st=status();instance=st.get('instance')
        require(child.poll() is None and st.get('pid')==child.pid and instance and instance!=old.get('instance') and st.get('started_at',0)>=started and st.get('output')==str(SOURCE) and st.get('state')=='running' and not st.get('errors'),'collector ownership or startup state mismatch')
        stage('collector_started',pid=child.pid,max_polls=A.max_polls)
        # Bound silence between polls, not the duration of a progressing backfill.
        deadline=time.monotonic()+POLL_STALL_SECONDS
        while time.monotonic()<deadline:
            st=status()
            require(child.poll() is None and st.get('pid')==child.pid and st.get('instance')==instance and st.get('output')==str(SOURCE),'collector identity changed')
            require(st.get('state')=='running' and not st.get('errors'),'collector reported errors')
            require(shutil.disk_usage(ROOT).free>12*1024**3,'disk reserve low')
            fresh=st.get('last_poll') or 0
            if fresh>last:
                require(type(st.get('catching_up')) is bool and type(st.get('change_sequence')) is int,'incomplete poll')
                deadline=time.monotonic()+POLL_STALL_SECONDS
                last=fresh;high=st['change_sequence'];polls+=1
                stable=0 if st['catching_up'] else stable+1
                stage('poll',poll=polls,catching_up=st['catching_up'],high=high,messages=st.get('messages'),
                      changes=st.get('changes_this_poll'),deferred=st.get('scope_deferred_this_poll'),errors=0)
                if stable>=2 or (A.max_polls is not None and polls>=A.max_polls):break
            time.sleep(1)
        else:raise RuntimeError('collector stalled: no fresh poll for 45 minutes')
    finally:
        kids=list(cli._children.values());owned=child if child is not None else (kids[0] if len(kids)==1 else None)
        if owned is not None and owned.poll() is None:
            owned.terminate();owned.wait(timeout=240)
    st=status()
    require(child is not None and child.returncode==0 and st.get('state')=='stopped' and st.get('instance')==instance and st.get('pid')==child.pid and st.get('output')==str(SOURCE) and not st.get('errors') and not cli.running(cli.HOME),'stop not verified')
    require(polls>=2 and type(st.get('change_sequence')) is int,'not enough fresh polls')
    require(st.get('last_poll')==last and st['change_sequence']==high and st.get('catching_up') is (stable==0),'stop poll drift')
    require(stable>=2 or A.max_polls is not None,'default sync stopped before catch-up')
    stage('collector_stopped',polls=polls,high=high,errors=0,caught_up=stable>=2)
    return high,stable>=2,polls

def audit_stop(before,high):
    bound()
    with held_locks([ROOT/'runtime/update.lock',WORKER]),contextlib.ExitStack() as stack:
        check_idle(LEDGERS)
        require(read_json(ROOT/'runtime/fast-active.json')==read_json(LEDGERS/'lifecycle.json'),'fast marker mismatch')
        s,t,m=[stack.enter_context(contextlib.closing(ro(p))) for p in (SOURCE,TARGET,MEDIA)]
        for d in (s,t,m):d.execute('BEGIN')
        check_scope(t); cp=strict(t.execute('select value from production_checkpoint where id=1').fetchone()[0])
        tr=target_token(t);Ledger(LEDGERS/'publish.ledger').reconcile(tr)
        require(digest(cp)==before['checkpoint']==tr['checkpoint'] and cp['last']==before['high'],'concurrent target change')
        current=source_state(s,Ledger(LEDGERS/'collector.ledger'));old=cp['source']['token'];now=current['token']
        require(now['high']==high>=before['high'] and now['epoch']==old['epoch'] and now['lineage']==old['lineage'] and now['revision']>=old['revision'],'source head or lineage drift')
        require(current['sources']==[tuple(v) for v in cp['source']['sources']] and current['schema']==cp['source']['schema'],'source generation or schema drift')
        mt=media_token(m,True);Ledger(LEDGERS/'media.ledger').reconcile(mt)
        require(mt==cp['media_token'] and cp['media_release']['pins']==pins() and digest(schema(t))==cp['target_schema'] and digest(schema(m))==cp['media_schema'],'release or schema drift')
        require(budget(t,ROOT)['permitted'],'publish disk budget')
    stage('publish_ready',start=before['high'],head=high,events=high-before['high'])

def publish(label):
    path=OUT/(label+'.log')
    with path.open('x') as f:
        op=subprocess.Popen([str(ROOT/'sync_once.sh'),'--execute','--mode','auto'],cwd=ROOT,stdout=f,stderr=subprocess.STDOUT)
        rc=op.wait(timeout=3600)
    data=path.read_text().strip()
    lines=data.splitlines()
    if rc:
        last={}
        try:last=strict(lines[-1])
        except (ValueError,IndexError):pass
        reason=safe_error(RuntimeError(last.get('reason','publication failed')))
        stage(label+'_refused',rc=rc,reason=reason,committed_pages=sum('"stage":"page_committed"' in line for line in lines))
        raise RuntimeError('publisher refused; no replay')
    pos=data.rfind('\n{\n');r=strict(data[pos+1:] if pos>=0 else data)
    require(type(r.get('changed')) is bool and r.get('full_scan') is False and type(r.get('pages')) is int and type(r.get('events')) is int,'unexpected publisher result')
    pages=[strict(line) for line in lines if line.startswith('{"') and line.endswith('}')]
    pages=[p for p in pages if p.get('stage')=='page_committed'];require(len(pages)==r['pages'],'page evidence count')
    stage(label,**{k:r[k] for k in ('changed','events','pages','start','last','head','counts') if k in r})
    return r,pages

def check_jobs(pages,first,last):
    jobs={};low=first
    with held_locks([ROOT/'runtime/update.lock',WORKER]),contextlib.closing(ro(TARGET)) as t:
        t.execute('BEGIN');check_idle(LEDGERS);check_scope(t)
        for page in pages:
            b=strict(t.execute('select receipt from production_batches where serial=?',(page['serial'],)).fetchone()[0])
            require(b['kind']=='delta' and b['low']==low and b['high']==page['last'],'page interval drift');low=b['high']
            require(t.execute('select receipt_sha from production_round_receipts where round_nonce=?',(b['nonce'],)).fetchone()==(digest(b),),'page receipt mismatch')
            for job,kind,state in t.execute('select o.job,o.kind,o.state from production_outbox_round r join production_outbox o using(job) where r.round_nonce=?',(b['nonce'],)):
                jobs[job]=(kind,state)
    require(low==last,'outbox range mismatch')
    return [dict(kind=kind,state=state,count=n) for (kind,state),n in sorted(collections.Counter(jobs.values()).items())]

def tool(label,argv,timeout=7200):
    path=OUT/(label+'.log')
    with path.open('x') as f:rc=subprocess.run(argv,cwd=ROOT,stdout=f,stderr=subprocess.STDOUT,timeout=timeout).returncode
    lines=[l for l in path.read_text().splitlines() if l.startswith('{')];last=strict(lines[-1]) if lines else {}
    stage(label,rc=rc,**{k:v for k,v in last.items() if k in ('state','items','adds_by_proof','skipped','completed_this_run','files_placed','committed','total','files_verified','problems','messages','media')})
    return rc,last

def resume_media():
    """A media publish interrupted earlier leaves runtime saga bound to its plan SHA: finish that exact plan first."""
    import hashlib
    saga=LEDGERS/'media-saga.json'
    if not saga.exists():return None
    want=read_json(saga).get('manifest_sha')
    found=[d for d in (ROOT/'validation').iterdir() if d.is_dir() and ('-media-' in d.name or d.name.startswith('image-v2-run-')) and (d/'plan.json').is_file() and hashlib.sha256((d/'plan.json').read_bytes()).hexdigest()==want]
    require(len(found)==1,'pending media saga is not from an image_v2_sync plan; inspect manually, do not delete it')
    entry=[str(PYBIN),'-B',str(ROOT/'image_v2_sync.py')]
    rc,pub=tool('media_resume',entry+['publish','--evidence',str(found[0]),'--recover']);require(rc==0 and pub.get('state') in ('committed','already_committed'),'media resume refused')
    rc,ver=tool('media_resume_verify',entry+['verify','--evidence',str(found[0])]);require(rc==0 and ver.get('state')=='verified','media resume verify failed')
    require(not saga.exists(),'saga still pending after resume')
    return str(found[0].relative_to(ROOT))

def run_media():
    E=Path(tempfile.mkdtemp(prefix=OUT.name+'-media-',dir=ROOT/'validation'))
    entry=[str(PYBIN),'-B',str(ROOT/'image_v2_sync.py')]
    rc,plan=tool('media_plan',entry+['plan','--evidence',str(E),'--scope',A.media_scope]);require(rc==0,'media plan refused')
    require(plan.get('state')=='planned' and type(plan.get('items')) is int and plan['items']>=0,'missing media plan result')
    if plan['items']:
        rc,pub=tool('media_publish',entry+['publish','--evidence',str(E)]);require(rc==0 and pub.get('state') in ('committed','already_committed'),'media publish refused; inspect, then --recover with the same plan')
        rc,ver=tool('media_verify',entry+['verify','--evidence',str(E)]);require(rc==0 and ver.get('state')=='verified','media verify failed')
        require(all(type(ver.get(k)) is int and ver[k]==plan['items'] for k in ('committed','total')),
                'incomplete media verification')
    return dict(evidence=str(E.relative_to(ROOT)),items=plan['items'],adds_by_proof=plan.get('adds_by_proof',{}),skipped=plan.get('skipped',{}))

def media_watch(high=None, skipped=None):
    import media_watch as watch
    bound()
    with held_locks([ROOT/'runtime/update.lock',WORKER]),contextlib.ExitStack() as stack:
        check_idle(LEDGERS)
        require(read_json(path_ok(ROOT/'runtime/fast-active.json'))==read_json(LEDGERS/'lifecycle.json'),'fast marker mismatch')
        require(not os.path.lexists(LEDGERS/'media-saga.json'),'media saga pending')
        s,t,m=[stack.enter_context(contextlib.closing(ro(p))) for p in (SOURCE,TARGET,MEDIA)]
        for d in (s,t,m):d.execute('BEGIN')
        check_scope(t)
        cp=assert_current(s,t,m,Ledger(LEDGERS/'collector.ledger'),Ledger(LEDGERS/'publish.ledger'))
        require(cp['media_release']['pins']==pins() and target_token(t)['checkpoint']==digest(cp)
                and cp['last']==cp['source']['token']['high'] and (high is None or high==cp['last']),'media watch checkpoint drift')
        if isinstance(A.watch_only,str):
            skipped=watch.bound_notes(ROOT,A.watch_only,cp,target_token(t))
        elif skipped is not None:
            require(skipped==watch.bound_notes(ROOT,skipped.parent.name,cp,target_token(t)),'media watch path drift')
        report=watch.refresh(t,m,ROOT,OUT,cp,skipped)
    stage('media_watch',**report)
    return report

def run_checks():
    out={}
    for conv in A.check:
        tag=conv.replace('@','_')
        rc1,data=tool('check_data_'+tag,[str(PYBIN),'-B',str(HERE/'check_conversation.py'),conv,'--out',str(OUT/('check-data-'+tag+'.json'))])
        rc2,page=tool('check_page_'+tag,['node',str(HERE/'check_page.cjs'),conv,str(OUT/('check-page-'+tag+'.json'))],timeout=900)
        out[conv]=dict(data_ok=rc1==0,page_ok=rc2==0,problems=(data.get('problems') or [])+(page.get('problems') or []))
    return out

def main():
    path_ok(OUT);print('evidence '+str(OUT),flush=True)
    require(OUT.parent==ROOT/'validation' and OUT.name.startswith('watch-' if A.watch_only else 'sync-'),'wrong evidence directory')
    if A.watch_only:
        report=media_watch()
        store_result('result.json',dict(state='inventory_only',media_watch=report))
        stage('inventory_complete',deletion=report['deletion'])
        return
    require(A.media_scope in ('pending','none') or A.media_scope.startswith('conversation:'),'media scope')
    require(not any((OUT/n).exists() for n in ('stages.jsonl','result.json','publish.log','idempotence.log')),'existing run')
    # The upstream 0.4.3 background worker no longer calls production_collector_entry.
    require(collection_mode(A)!='history' or cli.VERSION!='0.4.3','unmanaged history worker refused')
    resumed=resume_media()
    if resumed:stage('media_resumed',evidence=resumed)
    # Results a crashed earlier run collected but never published: publish them first (guarded entry; no-op otherwise).
    pre,_=publish('pending_publish')
    before=preflight();stage('preflight',**brief(before))
    mode=collection_mode(A)
    if mode=='none':high,caught,polls=before['high'],None,0;stage('collect_skipped')
    else:
        high,caught,polls=collect_latest(before) if mode=='latest' else collect_history()
        audit_stop(before,high)
    pub,pages=publish('publish')
    require(pub['events']==high-before['high'] and (not pub['changed'] or (pub['start']==before['high'] and pub['head']==pub['last']==high)),'publish did not match stopped waterline')
    after=preflight()
    require(after['high']==high and after['media_head']==before['media_head'] and after['summary']['messages']-before['summary']['messages']==pub.get('counts',{}).get('add',0),'published summary or media receipt mismatch')
    noop,_=publish('idempotence')
    require(noop['changed'] is False and noop['pages']==noop['events']==0,'idempotence failed')
    with held_locks([ROOT/'runtime/update.lock',WORKER]),contextlib.closing(ro(TARGET)) as target,contextlib.closing(ro(SOURCE)) as source:
        target.execute('BEGIN');source.execute('BEGIN');check_idle(LEDGERS);check_scope(target)
        require(target_token(target)['checkpoint']==after['checkpoint'] and token(source)['high']==high,'input or checkpoint changed during idempotence check')
    jobs=check_jobs(pages,before['high'],high) if pages else []
    media=run_media() if A.media_scope!='none' else dict(state='skipped')
    watch=(media_watch(high, ROOT/media['evidence']/'skipped.jsonl') if A.media_scope=='pending'
           else dict(state='not_checked',deletion='not_certified'))
    checks=run_checks()
    state={'none':'published_without_collect','latest':'published_latest',
           'history':'published_caught_up' if caught else 'published_increment'}[mode]
    result=dict(evidence=str(OUT.relative_to(ROOT)),media=media,media_watch=watch,checks=checks,collection_mode=mode,state=state,collector_stopped=True,caught_up=caught,polls=polls,from_high=before['high'],to_high=high,events=pub['events'],pages=pub['pages'],counts=pub.get('counts',{}),before=before['summary'],after=after['summary'],no_op_verified=True,media_receipt_unchanged=True,outbox=jobs)
    store_result('result.json',result);stage('complete',**result)
    if any(not (c['data_ok'] and c['page_ok']) for c in checks.values()):sys.exit(1)

if __name__=='__main__':
    try:main()
    except BaseException as exc:
        stage('blocked',error_type=type(exc).__name__,reason=safe_error(exc))
        sys.exit(1)
