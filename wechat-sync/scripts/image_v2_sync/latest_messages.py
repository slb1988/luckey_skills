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


def recent(store, key):
    # These rows are the durable cursor. Do not take MAX from the live DB:
    # that would skip arrivals since the last successful collection.
    return [tuple(r) for r in store.execute(
        "SELECT local_id,server_id,conversation,fingerprint,deleted FROM messages "
        "WHERE source=? AND generation=? AND table_name=? ORDER BY local_id DESC LIMIT ?",
        (*key, TAIL))]


def read_table(engine, shard, source, table, peer, now):
    require(MESSAGE_TABLE.fullmatch(table) and source.conversations.get(table) == peer
            and peer and not excluded(peer), 'latest table scope')
    identity = (shard, source.generation, table)
    seen = recent(engine.store, identity)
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
