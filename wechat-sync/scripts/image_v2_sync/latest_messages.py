"""Follow the captured end of each live table without moving the history cursors."""
import contextlib
import fcntl
import hashlib
import os
from pathlib import Path
import stat
import time
import uuid

from archive_scope import excluded
from production_fast_core import Ledger, digest, held_locks, path_ok, release_root, require, ro
from production_deploy import ROOT, SOURCE, TARGET, MEDIA, WORKER, LEDGERS, check_scope
from production_collector_entry import worker_engine
from media_lifecycle import assert_current
from sync_engine import MESSAGE_FILE, MESSAGE_TABLE, TAIL, fingerprint, packed
import wechat_sync as cli


# Device numbers macOS hands out to local volumes (observed 0x100000d..0x100001c).
DEV_SPAN = range(0x1000000, 0x1001000)


def same_file(path, generation):
    """True when `generation` was fingerprinted from this very file: same inode and same
    header (the encrypted DB's salt, which changes on recreation), with only st_dev
    different. A reboot can renumber the volume, which changes every generation even
    though nothing about the file changed. A recreated file has a new inode/salt: False."""
    st = path.stat()
    with path.open('rb') as f:
        header = f.read(16)
    tail = f':{st.st_ino}:'.encode() + header
    return any(hashlib.sha256(str(d).encode() + tail).hexdigest() == generation for d in DEV_SPAN)


def has_identity(row):
    sid = row.get('server_id')
    return type(sid) is int and sid > 0


def identity_only(engine):
    """Rows without a positive server_id (local-only system notices, unsent messages)
    cannot be archived under (conversation, server_id), and the collector row contract
    rejects them, aborting the whole batch with them. Leave them unrecorded. If the
    server assigns an id while the row is still the table's newest, the next poll
    records it; once later rows moved the cursor past it, it is a hole like any other
    and left to history collection."""
    record = engine.record

    def guarded(key, source, table, row, now):
        return record(key, source, table, row, now) if has_identity(row) else 0
    engine.record = guarded
    return engine


def previous_generations(store, account, expected):
    """Older generations of each current shard that provably came from the same file."""
    out = {}
    for key, current in expected.items():
        gens = [r[0] for r in store.execute('SELECT DISTINCT generation FROM checkpoints WHERE source=?', (key,))]
        out[key] = tuple(g for g in gens if g != current and same_file(account/key, g))
    return out


def recent(store, key, previous=()):
    # These rows are the durable cursor. Do not take MAX from the live DB:
    # that would skip arrivals since the last successful collection.
    # After a benign generation change (same file, see same_file) the earlier
    # generation's rows of this table still mark how far it was captured.
    rows = {}
    for generation in (*previous, key[1]):  # current generation last, so it wins
        for r in store.execute(
                "SELECT local_id,server_id,conversation,fingerprint,deleted FROM messages "
                "WHERE source=? AND generation=? AND table_name=? ORDER BY local_id DESC LIMIT ?",
                (key[0], generation, key[2], TAIL)):
            rows[r[0]] = tuple(r)
    return [rows[k] for k in sorted(rows, reverse=True)[:TAIL]]


def read_table(engine, shard, source, table, peer, now):
    require(MESSAGE_TABLE.fullmatch(table) and source.conversations.get(table) == peer
            and peer and not excluded(peer), 'latest table scope')
    identity = (shard, source.generation, table)
    seen = recent(engine.store, identity, getattr(engine, 'latest_previous', {}).get(shard, ()))
    require(all(r[2] == peer for r in seen), 'latest conversation drift')
    cutoff = seen[0][0] if seen else -1
    require(type(cutoff) is int, 'latest local id type')
    known = {r[0]: r for r in seen}
    db = source.db
    db.execute('BEGIN')
    try:
        # Never leapfrog a full batch by inserting the live tail first.
        rows = db.execute(f'SELECT * FROM "{table}" WHERE local_id>? ORDER BY local_id LIMIT ?',
                          (cutoff, engine.batch + 1))
        tail = db.execute(f'SELECT * FROM "{table}" WHERE local_id<=? ORDER BY local_id DESC LIMIT ?',
                          (cutoff, TAIL)) if seen else []
        db.execute('COMMIT')
    except BaseException:
        db.execute('ROLLBACK')
        raise
    pending = []
    for row in tail:
        old = known.get(row['local_id'])
        if old is None:
            continue  # Not a revision of a captured row. Leave it to history.
        require(row.get('server_id') == old[1], 'latest row identity changed')
        if old[4] or hashlib.sha256(packed(row).encode()).hexdigest() != old[3]:
            pending.append(row)
    new = rows[:engine.batch]
    last = cutoff
    for row in new:
        require(type(row['local_id']) is int and row['local_id'] > last, 'latest order drift')
        last = row['local_id']
    if not pending and not new:
        return 0, False
    with engine.store:
        changed = sum(engine.record(shard, source, table, row, now) for row in pending + new)
        require(fingerprint(source.path) == source.generation, 'latest source replaced')
    return changed, len(rows) > engine.batch


def check_files(account, expected):
    files = {str(p.relative_to(account)): p for p in (account/'message').glob('*.db')
             if MESSAGE_FILE.fullmatch(p.name)}
    require(files and files.keys() == expected.keys(), 'latest shard set changed')
    for key, path in files.items():
        require(path.resolve(strict=True) == path and fingerprint(path) == expected[key],
                'latest source generation changed')
    return files


def poll(engine, expected, check):
    check()
    files = check_files(engine.account, expected)
    now = time.time()
    engine.refresh_contacts(now)
    require(not engine.contact_error, 'contact refresh failed')
    changed = deferred = 0
    backlog = False
    for shard, path in sorted(files.items()):
        check()
        key, source = engine.open_source(path)
        require(key == shard and source.generation == expected[key], 'latest source drift')
        source.refresh_names()
        tables = [r['name'] for r in source.db.execute("SELECT name FROM sqlite_schema WHERE type='table'")
                  if MESSAGE_TABLE.fullmatch(r['name'])]
        require(tables, 'no message tables')
        for table in tables:
            check()
            peer = source.conversations.get(table)
            if not isinstance(peer, str) or not peer:
                deferred += 1
                continue
            if not excluded(peer):
                n, more = read_table(engine, key, source, table, peer, now)
                changed += n
                backlog |= more
    check_files(engine.account, expected)
    count = engine.store.execute('SELECT count(*) FROM current_messages').fetchone()[0]
    high = engine.store.execute('SELECT coalesce(max(sequence),0) FROM changes').fetchone()[0]
    check()
    return dict(last_poll=time.time(), messages=count, change_sequence=high,
                changes_this_poll=changed, sources=len(files), catching_up=backlog,
                scope_deferred_this_poll=deferred, errors=[])


@contextlib.contextmanager
def lock_existing(path, mode):
    require(path.resolve(strict=True) == path, 'redirected lock')
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and os.path.samestat(info, path.stat()),
                'wrong lock inode')
        fcntl.flock(fd, mode | fcntl.LOCK_NB)
        yield fd
    finally:
        os.close(fd)


@contextlib.contextmanager
def session(account, checkpoint):
    """One foreground poller, using the installed collector factory and original locks."""
    require(cli.HOME == WORKER.parent, 'wrong worker home')
    status = cli.HOME/'status.json'
    with lock_existing(WORKER, fcntl.LOCK_EX) as fd, lock_existing(cli.EXPORT_CACHE/'run.lock', fcntl.LOCK_SH):
        require(not (cli.HOME/'stop.request').exists(), 'existing worker stop request')
        cfg = cli.config(cli.HOME)
        require(cfg['output'] == str(SOURCE) and Path(cfg['account']) == account, 'latest binding changed')
        with held_locks([ROOT/'runtime/update.lock']), contextlib.ExitStack() as stack:
            from production_rollback import check_idle, read_json
            release_root(ROOT)
            check_idle(LEDGERS)
            require(read_json(path_ok(ROOT/'runtime/fast-active.json')) == read_json(LEDGERS/'lifecycle.json'),
                    'fast marker mismatch')
            s, t, m = [stack.enter_context(contextlib.closing(ro(p))) for p in (SOURCE, TARGET, MEDIA)]
            for db in (s, t, m):
                db.execute('BEGIN')
            check_scope(t)
            cp = assert_current(s, t, m, Ledger(LEDGERS/'collector.ledger'), Ledger(LEDGERS/'publish.ledger'))
            require(digest(cp) == checkpoint, 'checkpoint changed before latest collection')
            expected = dict(cp['source']['sources'])
        check_files(account, expected)
        state = dict(state='running', instance=uuid.uuid4().hex, pid=os.getpid(), started_at=time.time(),
                     output=str(SOURCE), version=cli.VERSION, errors=[], collection_mode='latest')
        secret = cli.Keychain().get(cfg['keychain_account'])
        try:
            require(len(secret) == 32 and cli.verify_live(account, secret) == len(expected),
                    'configured account verification failed')
            with worker_engine(account, SOURCE, secret, fd) as engine:
                secret = None
                identity_only(engine)
                engine.latest_previous = previous_generations(engine.store, account, expected)
                cli.write_json(status, state)
                yield engine, expected, state
            state['state'] = 'stopped'
        except BaseException:
            state.update(state='error', errors=[dict(error='latest collection interrupted')])
            raise
        finally:
            secret = None
            state['stopped_at'] = time.time()
            cli.write_json(status, state)


def register_generations(account):
    """Benign generation transition: record each shard's current generation in the
    collector's sources, reading no message rows. Every changed shard must be the same
    file as the checkpoint's generation (same_file). The write is a normal witnessed
    collector transaction; the pinned `fast_maintenance.py reattach-generation`, run
    next, reconciles and advances the checkpoint, and refuses on any conflict."""
    require(cli.HOME == WORKER.parent, 'wrong worker home')
    with lock_existing(WORKER, fcntl.LOCK_EX) as fd, lock_existing(cli.EXPORT_CACHE/'run.lock', fcntl.LOCK_SH):
        require(not (cli.HOME/'stop.request').exists(), 'existing worker stop request')
        cfg = cli.config(cli.HOME)
        require(cfg['output'] == str(SOURCE) and Path(cfg['account']) == account, 'binding changed')
        with held_locks([ROOT/'runtime/update.lock']), contextlib.closing(ro(TARGET)) as t:
            from production_rollback import check_idle, read_json
            from production_fast_core import strict
            release_root(ROOT)
            check_idle(LEDGERS)
            require(read_json(path_ok(ROOT/'runtime/fast-active.json')) == read_json(LEDGERS/'lifecycle.json'),
                    'fast marker mismatch')
            t.execute('BEGIN')
            check_scope(t)
            cp = strict(t.execute('SELECT value FROM production_checkpoint WHERE id=1').fetchone()[0])
            published = dict(cp['source']['sources'])
        files = {str(p.relative_to(account)): p for p in (account/'message').glob('*.db')
                 if MESSAGE_FILE.fullmatch(p.name)}
        require(files and files.keys() == published.keys(), 'shard set changed')
        plan = {}
        for key, path in sorted(files.items()):
            require(path.resolve(strict=True) == path, 'redirected shard')
            current = fingerprint(path)
            if current != published[key]:
                require(same_file(path, published[key]), 'source file replaced: inode or header changed')
                plan[key] = current
        require(plan, 'no generation change')
        secret = cli.Keychain().get(cfg['keychain_account'])
        try:
            require(len(secret) == 32 and cli.verify_live(account, secret) == len(files),
                    'configured account verification failed')
            with worker_engine(account, SOURCE, secret, fd) as engine:
                secret = None
                written = []
                for key, generation in sorted(plan.items()):
                    row = engine.store.execute('SELECT generation FROM sources WHERE source=?', (key,)).fetchone()
                    if row is not None and row[0] == generation:
                        continue
                    with engine.store:
                        engine.store.execute('INSERT OR REPLACE INTO sources VALUES(?,?)', (key, generation))
                        require(fingerprint(files[key]) == generation, 'source changed during registration')
                    written.append(key)
                registered = dict(tuple(r) for r in engine.store.execute('SELECT source,generation FROM sources'))
                require(registered == {k: fingerprint(p) for k, p in files.items()}, 'registration incomplete')
        finally:
            secret = None
    return dict(changed=sorted(plan), written=written)


def rescan(engine, expected, check, deadline=None, progress=lambda **k: None):
    """Re-read every in-scope table under the current generation through the installed
    engine's own history cursor (checkpoints.high_id; read_batch), table by table until
    each is exhausted. Media planning and conversation checks resolve rows in the current
    generation only, so after a generation change this restores them. Rows already
    recorded unchanged are no-ops. Stops between batches at `deadline`; rerun resumes."""
    files = check_files(engine.account, expected)
    done = rows = batches = 0
    for key, path in sorted(files.items()):
        key, source = engine.open_source(path)
        require(source.generation == expected[key], 'rescan source drift')
        source.refresh_names()
        tables = [r['name'] for r in source.db.execute("SELECT name FROM sqlite_schema WHERE type='table'")
                  if MESSAGE_TABLE.fullmatch(r['name'])]
        for table in tables:
            peer = source.conversations.get(table)
            if not isinstance(peer, str) or not peer or excluded(peer):
                continue
            more = True
            while more:
                check()
                if deadline is not None and time.monotonic() >= deadline:
                    return dict(complete=False, tables_done=done, changed=rows, batches=batches)
                n, more = engine.read_batch(key, source, table, time.time())
                rows += n; batches += 1
            done += 1
            if done % 200 == 0:
                progress(tables_done=done, changed=rows, batches=batches, shard=key)
    check_files(engine.account, expected)
    return dict(complete=True, tables_done=done, changed=rows, batches=batches)
