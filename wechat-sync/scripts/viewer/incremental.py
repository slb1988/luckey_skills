#!/usr/bin/env python3
"""Manual, archive-preserving full-scan incremental importer. No collector control."""
import argparse, base64, collections, contextlib, fcntl, hashlib, json, os, re
import sqlite3, sys, tempfile, time, uuid
from pathlib import Path
os.umask(0o077)
ROOT = Path(__file__).resolve().parent
SRC = None
TRIAL = None
ACCOUNT = 'fixture_self'
PEERS = {'fixture_peer_a':'Peer A','fixture_peer_b':'Peer B'}
ID = ('source', 'generation', 'table_name', 'local_id')
COLS = (*ID, 'server_id', 'conversation', 'sender', 'create_time', 'message_type',
        'content', 'decode_status', 'raw_json', 'fingerprint', 'deleted', 'first_seen', 'updated_at')
WHERE = 'source=? AND generation=? AND table_name=? AND local_id=?'

def ident(r): return tuple(r[k] for k in ID)
def encoded(x): return json.dumps(x, ensure_ascii=False, sort_keys=True)
def ro(p):
    c = sqlite3.connect(p.resolve().as_uri()+'?mode=ro', uri=True)
    c.row_factory = sqlite3.Row
    c.execute('PRAGMA query_only=ON')
    return c

@contextlib.contextmanager
def writer(root):
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (root/'.incremental.lock').open('a+b') as lock:
        os.chmod(root/'.incremental.lock', 0o600)
        try: fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError: raise RuntimeError('Another importer holds the single-writer lock')
        try: yield
        finally: fcntl.flock(lock, fcntl.LOCK_UN)

def migrate(db, root):
    version = db.execute('PRAGMA user_version').fetchone()[0]
    if version > 2: raise ValueError('Unsupported newer archive version')
    if version == 2: return None
    backup_dir = root/'backups'; backup_dir.mkdir(mode=0o700, exist_ok=True)
    backup = backup_dir/('chat-before-v2-'+uuid.uuid4().hex+'.sqlite')
    with sqlite3.connect(backup) as b: db.backup(b)
    os.chmod(backup, 0o600)
    db.execute('BEGIN IMMEDIATE')
    try:
        statements = [
            'CREATE TABLE IF NOT EXISTS archive_meta(key TEXT PRIMARY KEY,value TEXT NOT NULL)',
            '''CREATE TABLE IF NOT EXISTS sync_runs(id INTEGER PRIMARY KEY,started REAL,finished REAL,
               status TEXT,summary_json TEXT)''',
            '''CREATE TABLE IF NOT EXISTS sync_state(account TEXT PRIMARY KEY,source_path TEXT,
               incarnation TEXT,source_generations TEXT,checkpoint INTEGER,last_run INTEGER)''',
            '''CREATE TABLE IF NOT EXISTS source_aliases(account TEXT,incarnation TEXT,source TEXT,
               generation TEXT,table_name TEXT,local_id INTEGER,target_source TEXT,target_generation TEXT,
               target_table TEXT,target_id INTEGER,last_run INTEGER,
               PRIMARY KEY(account,incarnation,source,generation,table_name,local_id))''',
            '''CREATE TABLE IF NOT EXISTS archive_status(source TEXT,generation TEXT,table_name TEXT,
               local_id INTEGER,state TEXT,last_run INTEGER,PRIMARY KEY(source,generation,table_name,local_id))''',
            '''CREATE TABLE IF NOT EXISTS message_revisions(id INTEGER PRIMARY KEY,run_id INTEGER,
               source TEXT,generation TEXT,table_name TEXT,local_id INTEGER,previous_json TEXT)''',
            '''CREATE TABLE IF NOT EXISTS identity_conflicts(id INTEGER PRIMARY KEY,run_id INTEGER,
               reason TEXT,identity_json TEXT)''',
            'CREATE INDEX IF NOT EXISTS archive_server ON messages(conversation,server_id)',
            'DROP VIEW IF EXISTS current_messages',
            '''CREATE VIEW current_messages AS SELECT m.*,COALESCE(c.display_name,m.sender) AS sender_name,
               COALESCE(g.display_name,m.conversation) AS conversation_name FROM messages m
               LEFT JOIN contacts c ON c.username=m.sender LEFT JOIN contacts g ON g.username=m.conversation'''
        ]
        for sql in statements: db.execute(sql)
        db.execute('INSERT INTO archive_meta VALUES(?,?)', ('account', ACCOUNT))
        db.execute('INSERT INTO archive_meta VALUES(?,?)', ('migration_backup', str(backup)))
        db.execute('PRAGMA user_version=2'); db.commit()
    except BaseException: db.rollback(); raise
    return str(backup)

def publish(root, data, fmt):
    digest = hashlib.sha256(data).hexdigest()
    ext = {'jpeg': 'jpg', 'iso_bmff': 'mp4', 'zip_container': 'zip'}.get(fmt, fmt)
    if not re.fullmatch('[a-z0-9_]{1,30}', ext): ext = 'bin'
    media = root/'media'; media.mkdir(mode=0o700, exist_ok=True)
    dest = media/(digest+'.'+ext)
    if dest.exists():
        if hashlib.sha256(dest.read_bytes()).hexdigest() != digest:
            raise RuntimeError('Existing content-addressed file failed verification')
        return digest, str(dest.relative_to(root))
    fd, tmp = tempfile.mkstemp(prefix='.pending-', dir=media)
    try:
        with os.fdopen(fd, 'wb') as f:
            f.write(data); f.flush(); os.fsync(f.fileno())
        os.replace(tmp, dest)
        dfd = os.open(media, os.O_RDONLY)
        try: os.fsync(dfd)
        finally: os.close(dfd)
    finally:
        if os.path.exists(tmp): os.unlink(tmp)
    return digest, str(dest.relative_to(root))

def add_media(db, root, key, data, fmt, role, val, evidence):
    digest, path = publish(root, data, fmt)
    display = int(fmt in ('jpeg','png','gif','webp','iso_bmff') and bool(val.get('valid',val.get('ok',False))))
    streams = val.get('probe',{}).get('streams',[])
    dims = streams[0] if streams else val
    width, height = dims.get('width',0) or 0, dims.get('height',0) or 0
    db.execute('''INSERT INTO media_assets VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(sha256) DO UPDATE SET
        displayable=max(media_assets.displayable,excluded.displayable),width=max(media_assets.width,excluded.width),
        height=max(media_assets.height,excluded.height),validation_json=CASE WHEN excluded.displayable=1
        THEN excluded.validation_json ELSE media_assets.validation_json END''',
        (digest,path,fmt,len(data),width,height,display,encoded(val)))
    db.execute('INSERT OR IGNORE INTO message_media VALUES(?,?,?,?,?,?,?,0)',
               (*key,digest,role,encoded(evidence)))

def prefer(db):
    # A missing local source never removes a verified asset or degrades preferred quality.
    # AV import pins codec-compatible playback; original files and all links stay intact.
    pinned = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='av_preferences'").fetchone()
    for key in db.execute('SELECT DISTINCT source,generation,table_name,local_id FROM message_media').fetchall():
        if pinned:
            choice = db.execute('SELECT sha256,role FROM av_preferences WHERE '+WHERE,tuple(key)).fetchone()
            if choice:
                db.execute('UPDATE message_media SET preferred=0 WHERE '+WHERE,tuple(key))
                db.execute('UPDATE message_media SET preferred=1 WHERE '+WHERE+' AND sha256=? AND role=?',(*key,*choice))
                continue
        best = db.execute('''SELECT mm.sha256,mm.role FROM message_media mm JOIN media_assets a USING(sha256)
            WHERE '''+' AND '.join('mm.'+x+'=?' for x in ID)+'''
            AND a.displayable=1 ORDER BY a.width*a.height DESC,a.size DESC,mm.sha256,
            CASE WHEN mm.role='thumbnail' THEN 0 ELSE 1 END,mm.role LIMIT 1''',tuple(key)).fetchone()
        if best:
            db.execute('UPDATE message_media SET preferred=0 WHERE '+WHERE,tuple(key))
            db.execute('UPDATE message_media SET preferred=1 WHERE '+WHERE+' AND sha256=? AND role=?',(*key,*best))

def media_scan(db, root, pairs, stats, live=None, kv=None, trial=TRIAL):
    """Re-evaluate exact hash matches on every run, including unchanged messages."""
    from wxv2 import decrypt_v2, validate_image, sniff_image
    if live is None: raise ValueError('Explicit account root required')
    live = Path(live)
    keys = []
    if kv is not None and kv.exists():
        for p in kv.iterdir():
            m = re.search(r'key_(?:reportnow_)?(\d+)_',p.name)
            if m and int(m[1]) > 0:
                code = int(m[1])
                for account in (ACCOUNT, live.name):
                    keys.append((code&255,hashlib.md5(f'{code}{account}'.encode()).hexdigest()[:16].encode()))
    indexes = {}
    for peer in PEERS:
        directory = live/'msg/attach'/hashlib.md5(peer.encode()).hexdigest()
        index = collections.defaultdict(list)
        if directory.exists():
            for p in directory.rglob('*'):
                if p.is_symlink() or not p.is_file(): continue
                # Refuse symlinked ancestors escaping the bounded conversation directory.
                if directory.resolve() not in p.resolve().parents: continue
                for token in re.findall(r'[a-fA-F0-9]{32}',p.name): index[token.lower()].append(p)
        indexes[peer] = index
    try:
        for r,key in pairs:
            hashes = set(x.lower() for x in re.findall(r'[a-fA-F0-9]{32}',r['content'] or ''))
            try:
                packed = json.loads(r['raw_json']).get('packed_info_data',{})
                if isinstance(packed,dict) and packed.get('encoding') == 'base64':
                    hashes.update(x.decode().lower() for x in re.findall(rb'[a-fA-F0-9]{32}',base64.b64decode(packed['data'])))
            except (ValueError,KeyError,TypeError): pass
            paths = set(p for h in hashes for p in indexes[r['conversation']].get(h,[]))
            for p in paths:
                try:
                    data = p.read_bytes()
                    role = 'thumbnail' if '_t.' in p.name else 'hd_variant' if '_h.' in p.name else 'image_variant_original_not_asserted'
                    fmt = sniff_image(data); enc = data.startswith(b'\x07\x08V2')
                    evidence = {'method':'exact_hash_filename_in_conversation_directory','name':p.name}
                    if enc:
                        add_media(db,root,key,data,'wechat_v2_encrypted',role,{},evidence)
                        plain = None
                        for xor,aes in keys:
                            try:
                                candidate = decrypt_v2(data,aes,xor)
                                if sniff_image(candidate) != 'unknown' or candidate.startswith(b'wxgf'):
                                    plain = candidate; break
                            except Exception: pass
                        if plain is None:
                            stats['media_failures'] += 1; continue
                        data = plain
                    elif fmt == 'unknown' and data:
                        for sig in (b'\xff\xd8\xff',b'\x89PNG\r\n\x1a\n',b'GIF89a',b'RIFF'):
                            xor = data[0]^sig[0]
                            if bytes(x^xor for x in data[:len(sig)]) == sig:
                                data = bytes(x^xor for x in data); break
                    val = validate_image(data)
                    fmt = 'wxgf' if data.startswith(b'wxgf') else val.get('format','unknown')
                    add_media(db,root,key,data,fmt,role,val,evidence)
                except (OSError,ValueError): stats['media_failures'] += 1
    finally: keys.clear()

def choose_target(db, r, incarnation, run, bootstrap):
    key = ident(r)
    alias = db.execute('''SELECT target_source,target_generation,target_table,target_id FROM source_aliases
        WHERE account=? AND incarnation=? AND '''+WHERE,(ACCOUNT,incarnation,*key)).fetchone()
    if alias:
        old = db.execute('SELECT * FROM messages WHERE '+WHERE,tuple(alias)).fetchone()
        # Explicit nonzero server-ID reuse is a collision, not an edit of the old record.
        if old and old['server_id'] and r['server_id'] and old['server_id'] != r['server_id']:
            db.execute('INSERT INTO identity_conflicts(run_id,reason,identity_json) VALUES(?,?,?)',
                       (run,'local_identity_reused_with_different_server_id',encoded(key)))
        else: return tuple(alias)
    elif bootstrap:
        old = db.execute('SELECT * FROM messages WHERE '+WHERE,key).fetchone()
        if old and (not old['server_id'] or not r['server_id'] or old['server_id'] == r['server_id']): return key
    if r['server_id']:
        candidates = db.execute('''SELECT * FROM messages WHERE conversation=? AND server_id=?
            AND sender IS ? AND create_time IS ? AND message_type IS ?''',
            tuple(r[c] for c in ('conversation','server_id','sender','create_time','message_type'))).fetchall()
        if len(candidates) == 1: return ident(candidates[0])
        if candidates:
            db.execute('INSERT INTO identity_conflicts(run_id,reason,identity_json) VALUES(?,?,?)',
                       (run,'ambiguous_server_identity_preserved_separately',encoded(key)))
    if not db.execute('SELECT 1 FROM messages WHERE '+WHERE,key).fetchone(): return key
    # No evidence strong enough to merge: preserve both, never match on mutable fingerprint.
    return (key[0],key[1]+'@archive-'+uuid.uuid4().hex,key[2],key[3])

def sync(root=ROOT, source=SRC, media_hook=media_scan, fail_at=None):
    root, source = Path(root).resolve(), Path(source).resolve()
    with writer(root):
        if not (root/'chat.sqlite').exists():
            raise RuntimeError('Seed chat.sqlite is required; run initial build in a new directory first')
        db = sqlite3.connect(root/'chat.sqlite', timeout=30)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA foreign_keys=ON')
        backup = migrate(db,root)
        if db.execute("SELECT value FROM archive_meta WHERE key='account'").fetchone()[0] != ACCOUNT:
            raise RuntimeError('Account mismatch; use a separate archive')
        db.execute('PRAGMA journal_mode=WAL'); db.execute('PRAGMA synchronous=FULL')
        stats = dict(added=0,modified=0,unchanged=0,media_added=0,media_links_added=0,
                     media_completed=0,media_upgraded=0,media_failures=0,missing=0,deleted=0)
        src = None
        try:
            state = db.execute('SELECT * FROM sync_state WHERE account=?',(ACCOUNT,)).fetchone()
            if state and state['source_path'] != str(source):
                raise RuntimeError('Source path/account boundary changed; use a separate archive')
            rows, contacts, generations = [], [], []
            checkpoint = 0; incarnation = state['incarnation'] if state else 'absent'
            if source.exists():
                before_open = source.stat()
                src = ro(source); src.execute('BEGIN')
                if tuple(r[1] for r in src.execute('PRAGMA table_info(messages)')) != COLS:
                    raise RuntimeError('Unsupported source schema; archive left unchanged')
                stat = source.stat()
                if (stat.st_dev,stat.st_ino,getattr(stat,'st_birthtime',None)) != (before_open.st_dev,before_open.st_ino,getattr(before_open,'st_birthtime',None)):
                    raise RuntimeError('Source replaced while opening; retry a stable snapshot')
                incarnation = hashlib.sha256(encoded([str(source),stat.st_dev,stat.st_ino,getattr(stat,'st_birthtime',None)]).encode()).hexdigest()
                generations = [tuple(r) for r in src.execute('SELECT source,generation FROM sources ORDER BY source')]
                rows = [dict(r) for r in src.execute('''SELECT m.* FROM messages m JOIN sources s
                    ON m.source=s.source AND m.generation=s.generation WHERE m.conversation IN ('''+','.join('?' for _ in PEERS)+')',tuple(PEERS))]
                people = set(PEERS) | {r['sender'] for r in rows if r['sender']}
                contacts = [tuple(r) for r in src.execute('SELECT * FROM contacts WHERE username IN ('+','.join('?' for _ in people)+')',tuple(people))]
                if src.execute("SELECT 1 FROM sqlite_master WHERE name='changes'").fetchone():
                    checkpoint = src.execute('SELECT COALESCE(MAX(sequence),0) FROM changes').fetchone()[0]
                base_incarnation = incarnation
                if state and state['incarnation'].startswith(base_incarnation+':'):
                    incarnation = state['incarnation']
                if state and checkpoint < state['checkpoint']:
                    incarnation = base_incarnation+':'+uuid.uuid4().hex
            stats['generation_changed'] = bool(state and (state['incarnation'] != incarnation or state['source_generations'] != encoded(generations) or checkpoint < state['checkpoint']))
            stats['source_missing'] = not source.exists()
            stats['checkpoint'] = checkpoint
            stats['strategy'] = 'consistent_full_scan_upsert; checkpoint_is_observed_not_skip_cursor'
            before_media = db.execute('SELECT count(*) FROM media_assets').fetchone()[0]
            before_links = db.execute('SELECT count(*) FROM message_media').fetchone()[0]
            before_pref = {tuple(r[:4]):r[4] for r in db.execute('SELECT source,generation,table_name,local_id,sha256 FROM message_media WHERE preferred=1')}
            db.execute('BEGIN IMMEDIATE')
            db.execute('CREATE INDEX IF NOT EXISTS alias_target_seen ON source_aliases(target_source,target_generation,target_table,target_id,last_run)')
            run = db.execute('INSERT INTO sync_runs(started,status) VALUES(?,?)',(time.time(),'running')).lastrowid
            pairs = []
            for r in rows:
                original = ident(r)
                key = choose_target(db,r,incarnation,run,state is None)
                values = tuple(key)+tuple(r[c] for c in COLS[4:])
                old = db.execute('SELECT * FROM messages WHERE '+WHERE,key).fetchone()
                if old is None:
                    db.execute('INSERT INTO messages VALUES('+','.join('?' for _ in COLS)+')',values)
                    stats['added'] += 1
                elif tuple(old) != values:
                    db.execute('INSERT INTO message_revisions(run_id,source,generation,table_name,local_id,previous_json) VALUES(?,?,?,?,?,?)',
                               (run,*key,encoded(dict(old))))
                    db.execute('UPDATE messages SET '+','.join(c+'=?' for c in COLS[4:])+' WHERE '+WHERE,(*values[4:],*key))
                    stats['modified'] += 1
                else: stats['unchanged'] += 1
                db.execute('''INSERT INTO source_aliases VALUES(?,?,?,?,?,?,?,?,?,?,?)
                    ON CONFLICT(account,incarnation,source,generation,table_name,local_id) DO UPDATE SET
                    target_source=excluded.target_source,target_generation=excluded.target_generation,
                    target_table=excluded.target_table,target_id=excluded.target_id,last_run=excluded.last_run''',
                    (ACCOUNT,incarnation,*original,*key,run))
                status = 'source_deleted' if r['deleted'] else 'present'
                db.execute('INSERT OR REPLACE INTO archive_status VALUES(?,?,?,?,?,?)',(*key,status,run))
                pairs.append((r,key))
            for r in db.execute('SELECT source,generation,table_name,local_id FROM messages').fetchall():
                found = db.execute('SELECT 1 FROM source_aliases WHERE target_source=? AND target_generation=? AND target_table=? AND target_id=? AND last_run=?',(*r,run)).fetchone()
                if not found: db.execute('INSERT OR REPLACE INTO archive_status VALUES(?,?,?,?,?,?)',(*r,'source_missing',run))
            for row in contacts: db.execute('INSERT OR REPLACE INTO contacts VALUES(?,?,?,?)',row)
            for s,g in generations: db.execute('INSERT OR REPLACE INTO sources VALUES(?,?)',(s,g))
            if fail_at == 'messages': raise RuntimeError('Injected interruption after messages')
            if media_hook: media_hook(db,root,pairs,stats)
            prefer(db)
            if fail_at == 'media': raise RuntimeError('Injected interruption after atomic media publish')
            for peer in PEERS:
                n,first,last = db.execute('SELECT count(*),min(create_time),max(create_time) FROM current_messages WHERE conversation=?',(peer,)).fetchone()
                db.execute('UPDATE conversations SET message_count=?,first_time=?,last_time=? WHERE id=?',(n,first,last,peer))
            stats['media_added'] = db.execute('SELECT count(*) FROM media_assets').fetchone()[0]-before_media
            stats['media_links_added'] = db.execute('SELECT count(*) FROM message_media').fetchone()[0]-before_links
            for r in db.execute('SELECT source,generation,table_name,local_id,sha256 FROM message_media WHERE preferred=1'):
                key = tuple(r[:4])
                if key not in before_pref: stats['media_completed'] += 1
                elif before_pref[key] != r[4]: stats['media_upgraded'] += 1
            stats['missing'] = db.execute("SELECT count(*) FROM archive_status WHERE state='source_missing'").fetchone()[0]
            stats['deleted'] = db.execute("SELECT count(*) FROM archive_status WHERE state='source_deleted'").fetchone()[0]
            db.execute('INSERT OR REPLACE INTO sync_state VALUES(?,?,?,?,?,?)',
                       (ACCOUNT,str(source),incarnation,encoded(generations),checkpoint,run))
            stats['run_id'] = run
            stats['backup'] = backup
            assert not db.execute('PRAGMA foreign_key_check').fetchall()
            db.execute('UPDATE sync_runs SET finished=?,status=?,summary_json=? WHERE id=?',
                       (time.time(),'committed',encoded(stats),run))
            if fail_at == 'checkpoint': raise RuntimeError('Injected interruption before commit')
            db.commit()
            return stats
        except BaseException:
            db.rollback(); raise
        finally:
            if src: src.close()
            db.close()
            for name in ('chat.sqlite','chat.sqlite-wal','chat.sqlite-shm'):
                p = root/name
                if p.exists(): os.chmod(p,0o600)

