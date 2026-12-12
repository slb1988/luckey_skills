"""One-run, group-only WeChat unread media inventory. No collector, publisher or network."""

import argparse
import base64
from collections import Counter, defaultdict
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import re
import resource
import stat
import subprocess
import sys
import time
import unicodedata

ROOT = Path('/Volumes/Data/wechat-sync')
GROUP = re.compile(r'[0-9]{1,30}@chatroom')
NATIVE = re.compile(r'message/message_[0-9]+\.db')
GAPS = {'thumbnail', 'not_found'}
LIMIT = 50000


def check(ok):
    if not ok:
        raise ValueError('precondition failed')


def report(**values):
    print(json.dumps(values, ensure_ascii=False, sort_keys=True), flush=True)


def positive(x):
    return type(x) is int and 0 < x < 2**63


def snapshot(session, peers=None):
    """An empty tuple means a verified zero badge, not an absent or invalid row."""
    frozen, skipped = {}, Counter()
    params = () if peers is None else tuple(peers)
    where = 'unread_count>0'
    if peers is not None:
        if not params:
            return frozen, skipped
        check(len(params) == len(set(params)) <= 800 and all(GROUP.fullmatch(p) for p in params))
        where = 'username COLLATE BINARY IN (' + ','.join('?' for _ in params) + ')'
    session.execute('BEGIN')
    try:
        rows = session.execute(f"""
            SELECT username, unread_count, unread_first_msg_srv_id
              FROM SessionTable WHERE {where} AND is_hidden=0
               AND username GLOB '*@chatroom' LIMIT 801""", params)
        check(len(rows) <= 800)
        seen, total = set(), 0
        for r in rows:
            peer, count = r['username'], r['unread_count']
            if not isinstance(peer, str) or not GROUP.fullmatch(peer):
                skipped['unconfirmed_group'] += 1
                continue
            check(peer not in seen and (positive(count) or (peers is not None and type(count) is int and count == 0)))
            seen.add(peer)
            total += count
            check(total <= LIMIT)
            names = session.execute('SELECT rowid AS id FROM Name2Id WHERE user_name=? COLLATE BINARY LIMIT 2', (peer,))
            if len(names) != 1 or not positive(names[0]['id']):
                skipped['no_mapping'] += count
                continue
            unread = session.execute("""
                SELECT server_id,local_id,create_time FROM SessionUnreadListTable_1
                WHERE username_id=? ORDER BY server_id,local_id,create_time LIMIT ?""",
                (names[0]['id'], count + 1))
            ids = tuple((m['server_id'], m['local_id'], m['create_time']) for m in unread)
            anchor = r['unread_first_msg_srv_id']
            if count == 0:
                if not ids and anchor in (None, 0):
                    frozen[peer] = ()
                else:
                    skipped['ambiguous_zero'] += 1
                continue
            if not ids:
                skipped['no_list'] += count
                continue
            sids = {t[0] for t in ids}
            if (len(ids) != count or len(sids) != count or
                    not all(positive(i) for triple in ids for i in triple) or
                    (anchor and anchor not in sids)):
                skipped['partial_or_ambiguous'] += count
                continue
            frozen[peer] = ids
        return frozen, skipped
    finally:
        session.execute('ROLLBACK')


def unread_progress(frozen, current, peers):
    """Counts refer to the original IDs. Incoming messages cannot cancel a decrease."""
    counts = dict(groups=0, unchanged_groups=0, cleared_groups=0, unknown_groups=0,
                  original_ids=0, remaining_ids=0, removed_ids=0, unknown_ids=0, new_ids=0)
    for peer in peers:
        before = {sid: (lid, ts) for sid, lid, ts in frozen[peer]}
        after = {sid: (lid, ts) for sid, lid, ts in current.get(peer, ())}
        counts['groups'] += 1
        counts['original_ids'] += len(before)
        common = before.keys() & after.keys()
        if peer not in current or any(before[sid] != after[sid] for sid in common):
            counts['unknown_groups'] += 1
            counts['unknown_ids'] += len(before)
            continue
        counts['unchanged_groups'] += before == after
        counts['cleared_groups'] += not after
        counts['remaining_ids'] += len(common)
        counts['removed_ids'] += len(before) - len(common)
        counts['new_ids'] += len(after) - len(common)
    return counts


def stamp(frozen):
    return hashlib.sha256(json.dumps(frozen, sort_keys=True, separators=(',', ':')).encode()).digest()


def native_file(path, base):
    check(base in path.parents and path.is_file())
    for ext in ('', '-wal', '-shm', '-journal'):
        p = Path(str(path) + ext)
        check(not p.is_symlink())
        if p.exists():
            st = p.stat()
            check(p.resolve(strict=True) == p and stat.S_ISREG(st.st_mode)
                  and st.st_dev == base.stat().st_dev and st.st_nlink == 1)
    return path


def collect_types(db, table, ids, found):
    check(re.fullmatch('Msg_[0-9a-f]{32}', table))
    for offset in range(0, len(ids), 128):
        batch = ids[offset:offset+128]
        slots = ','.join('(?,?,?)' for _ in batch)
        query = f"""WITH wanted(sid,lid,ts) AS (VALUES {slots})
            SELECT m.server_id AS sid, (m.local_type & 4294967295) AS kind,
              CASE WHEN (m.local_type & 4294967295) IN (3,43)
                AND length(m.packed_info_data)<=1048576 THEN m.packed_info_data END AS pack
            FROM wanted w JOIN "{table}" m ON m.local_id=w.lid
             AND m.server_id=w.sid AND m.create_time=w.ts"""
        for hit in db.execute(query, tuple(x for triple in batch for x in triple)):
            found[hit['sid']].add((hit['kind'], hit['pack']))


def headers(base, paths, session_groups, db_factory, fingerprint):
    """The registered paths are a scope boundary, not a join to a stale collector generation."""
    found = defaultdict(lambda: defaultdict(set))
    if not session_groups:
        return found
    tables = {'Msg_' + hashlib.md5(peer.encode()).hexdigest(): peer for peer in session_groups}
    check(len(tables) == len(session_groups))
    markers = ','.join('?' for _ in tables)
    manifest = stamp(session_groups)
    versions = {p: fingerprint(native_file(p, base)) for p in paths}
    for path in versions:
        check(stamp(session_groups) == manifest)
        with db_factory(path) as db:
            check(db.execute('PRAGMA query_only')[0]['query_only'] == 1)
            names = db.execute("SELECT name FROM sqlite_schema WHERE type='table' AND name IN ("
                               + markers + ")", tuple(tables))
            for r in names:
                table = r['name']
                peer = tables[table]
                if len(db.execute('SELECT 1 FROM Name2Id WHERE user_name=? COLLATE BINARY LIMIT 2', (peer,))) == 1:
                    collect_types(db, table, session_groups[peer], found[peer])
    check(all(fingerprint(native_file(p, base)) == fp for p, fp in versions.items()))
    return found


def locations(module, account, peer, timestamp, kind, packed):
    check(GROUP.fullmatch(peer) and kind in (3, 43) and type(packed) is bytes and packed)
    raw = json.dumps({'packed_info_data': {'encoding': 'base64', 'data': base64.b64encode(packed).decode()}})
    row = [None] * 12
    row[5], row[7] = peer, timestamp
    if kind == 3:
        folder, stem = module.variant_dir(account, row), module.stem(raw)
        variants = module.VARIANTS
    else:
        folder, stem = module.video_dir(account, row), module.video_stem(raw)
        variants = [('raw' if suffix.startswith('_raw') else 'mp4', suffix)
                    for suffix, _, _ in module.VIDEO_NAMES]
    check(re.fullmatch('[a-f0-9]{32}', stem))
    return [(role, folder / (stem + suffix)) for role, suffix in variants]


def bind_targets(module, account, frozen, after, found, skipped):
    files = {}
    for peer, ids in frozen.items():
        if after.get(peer) != ids:
            skipped['moved'] += len(ids)
            continue
        for sid, _, ts in ids:
            matches = found.get(peer, {}).get(sid, set())
            if len(matches) != 1:
                skipped['unmatched_or_conflicting'] += 1
                continue
            kind, packed = next(iter(matches))
            if kind not in (3, 43):
                skipped['not_image_or_video'] += 1
                continue
            try:
                files[peer, sid, kind] = locations(module, account, peer, ts, kind, packed)
            except (ValueError, KeyError, OSError, TypeError, OverflowError):
                skipped['no_locator'] += 1
    return files


def observe(account, candidates):
    meta = []
    for role, path in candidates:
        try:
            if account / 'msg' not in path.parents or path.resolve(strict=False) != path:
                return 'uncertain', ()
            s = path.lstat()
            if not stat.S_ISREG(s.st_mode) or s.st_dev != account.stat().st_dev or s.st_size <= 0:
                return 'uncertain', ()
            meta.append((role, s.st_ino, s.st_size, s.st_mtime_ns))
        except FileNotFoundError:
            continue
        except (RuntimeError, OSError):
            return 'uncertain', ()
    have = {t[0] for t in meta}
    level = next((k for k in ('raw', 'mp4', 'hd', 'normal', 'thumbnail') if k in have), 'not_found')
    return level, tuple(meta)


def sample(account, files):
    return {k: observe(account, candidates) for k, candidates in files.items()}


def gaps(states):
    return {key for key, (level, _) in states.items() if level in GAPS}


def summary(states):
    return dict(Counter(('image_' if k[2] == 3 else 'video_') + v[0] for k, v in states.items()))


def watch(account, files, before, seconds, on_sample=None):
    finish = time.monotonic() + seconds
    previous = before
    while True:
        time.sleep(max(0, min(2, finish - time.monotonic())))
        if on_sample is not None:
            on_sample()
        latest = sample(account, files)
        if latest != previous:
            report(stage='change', metadata_changes=sum(latest[k] != previous[k] for k in files),
                   local_candidates=summary(latest))
        if time.monotonic() >= finish:
            return latest, {k for k in latest if latest[k] == previous[k]}
        previous = latest


def eligible_groups(frozen, current, before, start, stable):
    eligible = {k: v for k, v in start.items() if k in stable and v == before[k]
                and k[0] in frozen and frozen[k[0]] == current.get(k[0])}
    return target_order(eligible)


def target_order(states):
    keys = gaps(states)
    counts = Counter(k[0] for k in keys)
    videos = {k[0] for k in keys if k[2] == 43}
    return sorted(counts, key=lambda p: (p not in videos, -counts[p], p))


def local_list(db, states, times):
    # Only explicit interactive use. Never persist names or pass them to an input field.
    check(sys.stdout.isatty() and sys.stdin.isatty())
    todo = gaps(states)
    for i, peer in enumerate(target_order(states), 1):
        row = db.execute('SELECT display_name FROM contacts WHERE username=?', (peer,)).fetchone()
        name = row[0] if row and isinstance(row[0], str) and row[0] != peer else '未命名群'
        label = ''.join(c for c in name if unicodedata.category(c)[0] != 'C')[:64]
        counts = Counter(k[2] for k in todo if k[0] == peer)
        latest = max(times[k] for k in todo if k[0] == peer)
        date = time.strftime('%m-%d %H:%M', time.localtime(latest))
        print(f'{i:2d}  图 {counts[3]:3d}  视频 {counts[43]:3d}  最近 {date}  {label}', flush=True)


class UnboundSession(Exception):
    pass


def real_pid(session_path):
    try:
        proc = subprocess.run(['/usr/bin/pgrep', '-x', 'WeChat'], capture_output=True, timeout=4)
        if proc.returncode != 0 or len(proc.stdout.splitlines()) != 1:
            raise UnboundSession
        pid = int(proc.stdout)
        # A cached db, a helper process or a leftover shared-memory file is not a live account.
        opened = subprocess.run(['/usr/sbin/lsof', '-nP', '-Fpf', '-a', '-p', str(pid), str(session_path)],
                                capture_output=True, timeout=8)
        rows = opened.stdout.splitlines()
        if (pid <= 0 or opened.returncode or rows[:1] != [f'p{pid}'.encode()]
                or not any(re.fullmatch(rb'f[0-9]+', row) for row in rows[1:])):
            raise UnboundSession
        return pid
    except (ValueError, OSError, subprocess.TimeoutExpired) as exc:
        raise UnboundSession from exc


def ensure_bound(session_path, pid, generation, fingerprint):
    if real_pid(session_path) != pid or fingerprint(session_path) != generation:
        raise UnboundSession


def try_one(session_path, peers, probe=False, *, expected_pid=None):
    if not peers:
        return 'no_eligible_group', None
    check(len(peers) == len(set(peers)) <= 800 and all(GROUP.fullmatch(p) for p in peers))
    runner = Path(__file__).resolve().with_name('unread_groups_ax.swift')
    check(runner.is_file() and not runner.is_symlink())
    pid = real_pid(session_path)
    if expected_pid is not None and pid != expected_pid:
        raise UnboundSession
    request = {'pid': pid, 'groups': peers, 'probe': probe}
    try:
        res = subprocess.run(['/usr/bin/swift', str(runner)], input=json.dumps(request).encode(),
                             capture_output=True, timeout=25)
        check(res.returncode == 0)
        answer = json.loads(res.stdout)
        state = answer['state']
        check(state in {'no_window', 'no_list', 'no_exact_row', 'blocked', 'ready',
                        'press_failed', 'pressed_unconfirmed', 'selected'})
        if state in ('selected', 'pressed_unconfirmed', 'press_failed'):
            i = answer['index']
            check(not probe and type(i) is int and 0 <= i < len(peers))
            return state, peers[i]
        return state, None
    except (subprocess.TimeoutExpired, OSError, KeyError, ValueError, TypeError):
        return 'unknown_result_no_retry', None


def run(args):
    from contextlib import ExitStack
    mount = ROOT.parent
    check(os.path.ismount(mount) and not mount.is_symlink() and ROOT.resolve(strict=True) == ROOT
          and ROOT.stat().st_dev == mount.stat().st_dev)
    sys.path.insert(0, str(ROOT))
    import production_fast_core as core
    core.environment()
    with ExitStack() as session_stack:
        with core.held_locks([ROOT / 'runtime/update.lock', core.WORKER]):
            core.release_root(ROOT)
            sys.path.insert(0, str(core.SKILL))
            import wechat_sync as wx
            import collector_storage as storage
            import image_v2_sync as media
            from sync_engine import fingerprint
            from production_deploy import SOURCE
            check(Path(wx.__file__).resolve() == core.SKILL / 'wechat_sync.py')
            check(Path(media.__file__).resolve() == ROOT / 'image_v2_sync.py')
            cfg = wx.config(wx.HOME)
            profile = core.strict(core.path_ok(ROOT / 'collector/generation-profile.json').read_text())
            base = Path(cfg['account'])
            account = base.parent
            check(storage.managed(cfg) and base.name == 'db_storage' and base.resolve(strict=True) == base
                  and account.name == profile['account'] and profile['root'] == str(ROOT)
                  and profile['source'] == cfg['output'] == str(core.path_ok(SOURCE)))
            session_path = native_file(base / 'session/session.db', base)
            pid = real_pid(session_path)
            names = [pair[0] for pair in profile['canonical_sources']]
            with closing(core.ro(SOURCE)) as db:
                registered = {r[0] for r in db.execute('SELECT source FROM sources')}
            check(len(names) == len(registered) and set(names) == registered)
            paths = [base / n for n in names if NATIVE.fullmatch(n)]
            check(0 < len(paths) <= 40)
            session_gen = fingerprint(session_path)
            key = wx.Keychain().get(cfg['keychain_account'])
            try:
                check(len(key) == 32)
                conn = session_stack.enter_context(wx.Connection(session_path, key, readonly=True))
                check(conn.execute('PRAGMA query_only')[0]['query_only'] == 1)
                frozen, skipped = snapshot(conn)
                frozen_sha = stamp(frozen)
                found = headers(base, paths, frozen, lambda p: wx.Connection(p, key, readonly=True), fingerprint)
            finally:
                del key
            after, _ = snapshot(conn, frozen)
            ensure_bound(session_path, pid, session_gen, fingerprint)
            check(stamp(frozen) == frozen_sha)
            files = bind_targets(media, account, frozen, after, found, skipped)
            before = sample(account, files)
            report(stage='frozen', groups_with_ids=len(frozen), unread_ids=sum(map(len, frozen.values())),
                   skipped=skipped, local_candidates=summary(before), gap_groups=len(target_order(before)))
            if args.local_list:
                times = {(p, sid): ts for p, ids in frozen.items() for sid, _, ts in ids}
                with closing(core.ro(SOURCE)) as db:
                    local_list(db, before, {k: times[k[:2]] for k in files})
        if not files:
            if args.try_one or args.probe_ui:
                report(stage='navigation', state='no_eligible_group', eligible_groups=0)
            return
        tracked = target_order(before)
        last_progress = unread_progress(frozen, frozen, tracked)
        last_version = None

        def recheck(force=False):
            nonlocal last_progress, last_version
            ensure_bound(native_file(session_path, base), pid, session_gen, fingerprint)
            version = conn.execute('PRAGMA data_version')[0]['data_version']
            if not force and version == last_version:
                return
            current, _ = snapshot(conn, tracked)
            progress = unread_progress(frozen, current, tracked)
            if force or progress != last_progress:
                report(stage='unread', **progress)
            last_progress, last_version = progress, version
            return current

        start = before
        state, target = None, None
        if args.try_one or args.probe_ui:
            if args.try_one:
                start, stable = watch(account, files, before, 20, recheck)
            else:
                stable = set(before)
            current = recheck(force=True)
            peers = eligible_groups(frozen, current, before, start, stable)
            state, target = try_one(session_path, peers, args.probe_ui, expected_pid=pid)
            report(stage='navigation', state=state, eligible_groups=len(peers))
            if target:
                report(stage='target_before', local_candidates=summary({k:v for k,v in start.items() if k[0]==target}))
        may_have_acted = target is not None or (args.try_one and state == 'unknown_result_no_retry')
        seconds = max(args.watch, 20 if may_have_acted else 0)
        if seconds:
            if not (args.try_one or args.probe_ui):
                recheck(force=True)
            end, stable = watch(account, files, start, seconds, recheck)
            current = recheck(force=True)
            improved = {k for k in gaps(start) & stable if end[k][0] in ('normal','hd','mp4','raw')}
            report(stage='observed', seconds=seconds, local_candidates=summary(end),
                   stable_new_candidates=len(improved), gap_groups=len(target_order(end)))
            if target:
                result = unread_progress(frozen, current, [target])
                changed = None if result['unknown_groups'] else not result['unchanged_groups']
                report(stage='target_after', unread_list_changed=changed, unread=result,
                       stable_new_candidates=sum(k[0] == target for k in improved),
                       local_candidates=summary({k:v for k,v in end.items() if k[0]==target}))
        if state in ('unknown_result_no_retry', 'press_failed', 'pressed_unconfirmed'):
            return 3
        if (args.try_one or args.probe_ui) and state not in ('selected', 'ready', 'no_eligible_group'):
            return 2


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--read-unread', action='store_true', required=True, help='once, using the authorized collector account')
    parser.add_argument('--local-list', action='store_true', help='show group labels on an interactive local terminal only')
    parser.add_argument('--watch', type=int, default=0, metavar='SECONDS',
                        help='watch original unread IDs and matching local media for up to 900 seconds')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--probe-ui', action='store_true', help='inspect AX target availability without switching chats')
    mode.add_argument('--try-one', action='store_true', help='allow at most one verified unread group to be opened (may clear its unread badge)')
    args = parser.parse_args()
    if not 0 <= args.watch <= 900 or (args.local_list and not (sys.stdin.isatty() and sys.stdout.isatty())):
        parser.error('watch must be 0..900; --local-list requires an interactive terminal')
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    os.umask(0o077)
    try:
        return run(args) or 0
    except UnboundSession:
        report(stage='stopped', reason='live_account_not_verified', retry=False)
        return 4
    except Exception as error:
        report(stage='stopped', reason=type(error).__name__, retry=False)
        return 1


if __name__ == '__main__':
    sys.exit(main())
