#!/usr/bin/env python3
"""Synthetic isolated tests. No chat content is copied or printed."""
import json, multiprocessing, os, shutil, sqlite3, struct, tempfile, zlib
from pathlib import Path
import incremental as inc

def png(w,h):
    def chunk(k,b): return struct.pack('>I',len(b))+k+b+struct.pack('>I',zlib.crc32(k+b)&0xffffffff)
    return b'\x89PNG\r\n\x1a\n'+chunk(b'IHDR',struct.pack('>IIBBBBB',w,h,8,2,0,0,0))+chunk(b'IDAT',zlib.compress((b'\0'+b'\x30\x60\x90'*w)*h))+chunk(b'IEND',b'')

def seed(root,src):
    root.mkdir(mode=0o700)
    from archive import schema
    sql = schema()
    with sqlite3.connect(root/'chat.sqlite') as c:
        for t in ('messages','sources','contacts','conversations','media_assets','message_media','export_runs'): c.execute(sql[t])
        c.execute('CREATE VIEW current_messages AS SELECT * FROM messages')
        for peer,name in inc.PEERS.items(): c.execute('INSERT INTO conversations VALUES(?,?,?,0,NULL,NULL)',(peer,name,inc.ACCOUNT))
    with sqlite3.connect(src) as c:
        for t in ('messages','sources','contacts'): c.execute(sql[t])
        c.execute('CREATE TABLE changes(sequence INTEGER PRIMARY KEY,payload_json TEXT)')
        c.execute("INSERT INTO sources VALUES('fixture','g1')")

def put(src,id=1,gen='g1',server=101,text='synthetic',stamp=100,deleted=0):
    values = ('fixture',gen,'Chat_fixture',id,server,'fixture_peer_a','fixture_self',stamp,1,text,'ok','{}',str(id),deleted,1.,2.)
    with sqlite3.connect(src) as c:
        c.execute('INSERT OR REPLACE INTO messages VALUES('+','.join('?' for _ in values)+')',values)
        c.execute("INSERT INTO changes(payload_json) VALUES('{}')")

def count(root,t='messages'):
    with inc.ro(root/'chat.sqlite') as c: return c.execute('SELECT count(*) FROM '+t).fetchone()[0]

def crash(root,src):
    def hook(db,r,p,s):
        inc.add_media(db,r,p[0][1],png(9,9),'png','hd_variant',{'valid':True,'width':9,'height':9},{'fixture':True})
        os._exit(23)
    inc.sync(root,src,hook)

def main():
    out=[]
    with tempfile.TemporaryDirectory(prefix='wechat-incremental-fixture-') as d:
        base=Path(d); root=base/'viewer'; src=base/'source.sqlite'
        seed(root,src); put(src)
        def run(label,**kw):
            r=inc.sync(root,src,kw.pop('media_hook',None),**kw)
            out.append({'case':label,**r}); return r
        assert run('first')['added']==1
        assert run('repeat')['added']==0 and count(root)==1
        put(src,id=2,server=102,stamp=200)
        assert run('new')['added']==1
        put(src,text='synthetic changed')
        assert run('body_edit')['modified']==1 and count(root,'message_revisions')==1
        put(src,id=3,server=103,stamp=1)
        assert run('late_older')['added']==1
        with sqlite3.connect(src) as c: c.execute('DELETE FROM messages WHERE local_id=2')
        assert run('source_disappearance')['missing']==1 and count(root)==3
        put(src,deleted=1,text='synthetic changed')
        assert run('source_deleted')['deleted']==1 and count(root)==3
        def media(w,h):
            def hook(db,r,pairs,s):
                inc.add_media(db,r,pairs[0][1],png(w,h),'png','thumbnail' if w==2 else 'hd_variant',{'valid':True,'width':w,'height':h},{'fixture':True})
            return hook
        # Exercise the actual exact-hash resolver, not only a mocked media publisher.
        import hashlib
        live=base/'live';kv=base/'empty-kv';trial=base/'empty-trial'
        directory=live/'msg/attach'/hashlib.md5(b'fixture_peer_a').hexdigest()
        directory.mkdir(parents=True)
        token='a'*32
        put(src,deleted=1,text=token)
        def resolve(db,r,pairs,s): inc.media_scan(db,r,pairs,s,live=live,kv=kv,trial=trial)
        assert run('attachment_not_yet_present',media_hook=resolve)['media_added']==0
        (directory/(token+'_t.dat')).write_bytes(png(2,2))
        assert run('attachment_late',media_hook=resolve)['media_completed']==1
        (directory/(token+'_h.dat')).write_bytes(png(4,4))
        assert run('hd_upgrade',media_hook=resolve)['media_upgraded']==1
        for p in directory.iterdir(): p.unlink()
        assert run('attachment_temporarily_missing',media_hook=resolve)['media_upgraded']==0 and count(root,'media_assets')==2
        put(src,id=4,server=104)
        before=count(root)
        with inc.ro(root/'chat.sqlite') as c:
            checkpoint=c.execute('SELECT checkpoint FROM sync_state').fetchone()[0]
        for phase in ('messages','media','checkpoint'):
            try: inc.sync(root,src,media(6,6),fail_at=phase)
            except RuntimeError: pass
            else: raise AssertionError('failure injection failed')
            assert count(root)==before
            with inc.ro(root/'chat.sqlite') as c: assert c.execute('SELECT checkpoint FROM sync_state').fetchone()[0]==checkpoint
        assert run('failure_retry')['added']==1
        import subprocess, sys
        proc=subprocess.run([sys.executable,'-c','from pathlib import Path; from test_incremental import crash; import sys; crash(Path(sys.argv[1]),Path(sys.argv[2]))',str(root),str(src)],cwd=Path(__file__).parent, env=dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1])),timeout=30)
        assert proc.returncode==23
        assert count(root,'media_assets')==2
        assert run('hard_crash_retry')['added']==0
        # Source generation switch; same server/time/sender/type aliases existing record.
        with sqlite3.connect(src) as c: c.execute("UPDATE sources SET generation='g2'")
        put(src,id=71,gen='g2',server=103,stamp=1)
        put(src,id=72,gen='g2',server=0,stamp=1)
        r=run('generation_switch'); assert r['generation_changed'] and r['added']==1
        assert run('generation_repeat')['added']==0
        # File replacement with unchanged generation, zero server IDs must not be guessed identical.
        replacement=base/'replacement.sqlite'
        with sqlite3.connect(src) as a,sqlite3.connect(replacement) as b: a.backup(b)
        os.replace(replacement,src)
        r=run('source_file_replaced'); assert r['generation_changed'] and r['added']==1
        # Explicit local-ID reuse must preserve old identity rather than overwrite.
        before=count(root);put(src,id=71,gen='g2',server=999,stamp=10)
        assert run('identity_collision')['added']==1 and count(root)==before+1
        assert run('identity_collision_repeat')['added']==0
        # A reset change journal in the same inode starts an independent identity epoch.
        with sqlite3.connect(src) as c: c.execute('DELETE FROM changes')
        assert run('checkpoint_reset')['generation_changed']
        assert run('checkpoint_reset_repeat')['added']==0
        # WAL reader holds a consistent snapshot during an uncommitted writer.
        reader=inc.ro(root/'chat.sqlite');reader.execute('BEGIN');n=reader.execute('SELECT count(*) FROM messages').fetchone()[0]
        put(src,id=73,gen='g2',server=1001)
        def concurrent(db,r,p,s):
            assert reader.execute('SELECT count(*) FROM messages').fetchone()[0]==n
            with inc.ro(root/'chat.sqlite') as c: assert c.execute('SELECT count(*) FROM messages').fetchone()[0]==n
        assert run('concurrent_read',media_hook=concurrent)['added']==1
        assert reader.execute('SELECT count(*) FROM messages').fetchone()[0]==n
        reader.close(); assert count(root)==n+1
        with inc.writer(root):
            try: inc.sync(root,src,None)
            except RuntimeError: pass
            else: raise AssertionError('writer lock not enforced')
        out.append({'case':'second_writer_rejected','passed':True})
        src.unlink()
        assert run('source_file_missing')['missing']==count(root)
        with inc.ro(root/'chat.sqlite') as c:
            assert c.execute('PRAGMA integrity_check').fetchone()[0]=='ok'
            assert not c.execute('PRAGMA foreign_key_check').fetchall()
            assert c.execute('SELECT count(*) FROM current_messages').fetchone()[0]==count(root)
        assert list((root/'backups').glob('*.sqlite'))
    report={'status':'passed','isolated':True,'cases':out,'failure_injection_phases':['messages','media','checkpoint','process_exit_23'],'archive_integrity':'ok'}
    (Path(os.environ['TEST_OUTPUT'])/'incremental-fixture-report.json').write_text(json.dumps(report,indent=2))
    print(json.dumps({'status':'passed','cases':len(out),'failure_phases':4,'integrity':'ok'}))
if __name__=='__main__':main()
