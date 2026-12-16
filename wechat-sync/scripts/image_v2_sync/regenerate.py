#!/usr/bin/env python3
"""Benign source-generation transition, e.g. after a reboot renumbered the WeChat volume.

A shard's generation is sha256(st_dev:st_ino:header). When a reboot gives the volume a new
st_dev, every shard looks recreated and latest collection refuses with
'latest source generation changed'. This script, run once in that state:

1. proves each changed shard is the same file (same inode and header, only st_dev differs);
2. records the current generations in the collector's sources, reading no message rows
   (a normal witnessed collector transaction, same locks and entry as the worker);
3. runs the pinned `fast_maintenance.py reattach-generation`, whose full read-only
   reconciliation refuses on any identity conflict, to advance the checkpoint.

Then `regenerate.py --rescan [chunk minutes, default 10]` re-reads every in-scope table under the new
generation (media planning and conversation checks look rows up in the current generation
only); rerun to resume. Afterwards run sync_all.py as usual. Until the rescan finishes,
latest collection continues each table from the previous generation's cursor (same file),
so new messages are never missed; published rows always stay.
A shard whose inode or header changed was really recreated: this refuses, run nothing else.
"""
import json, os, subprocess, sys, tempfile
from pathlib import Path

ROOTPATH = Path('/Volumes/Data/wechat-sync')
PYBIN = Path('/Users/sun/Library/Application Support/violoop/pc/runtime/python/venv/bin/python3')
SKILLBIN = Path('/Users/sun/.violoop/skills/wechat-sync/scripts')
TMP = ROOTPATH/'collector/work/tmp'
if __name__ == '__main__' and os.environ.get('SYNC_ALL_ENV') != '1':
    if Path(sys.executable).resolve() != PYBIN.resolve() or not os.path.ismount('/Volumes/Data'):
        raise SystemExit('refused: fixed Violoop python and mounted /Volumes/Data required')
    env = dict(os.environ, SYNC_ALL_ENV='1', CLI=str(SKILLBIN/'wechat_sync.py'), TMPDIR=str(TMP),
               SQLITE_TMPDIR=str(TMP), PYTHONPATH=str(SKILLBIN))
    os.execve(str(PYBIN), [str(PYBIN), '-B', __file__, *sys.argv[1:]], env)

sys.path.insert(0, str(Path(__file__).resolve().parent))
import sync_all as sync
import latest_messages as latest
from production_fast_core import require


def reattach():
    out = subprocess.run([str(PYBIN), '-B', str(ROOTPATH/'fast_maintenance.py'), 'reattach-generation'],
                         cwd=ROOTPATH, capture_output=True, text=True, timeout=1800)
    lines = out.stdout.strip().splitlines()
    result = json.loads(lines[-1]) if lines else dict(state='no_output', rc=out.returncode)
    require(out.returncode == 0 and result.get('state') in ('generation_reattached', 'already_current'),
            'reattach-generation refused: ' + str(result.get('reason', result.get('state')))[:120])
    return result


def rescan(chunk_minutes):
    """Alternate publish and bounded rescan chunks: every chunk starts from a fully published,
    verified checkpoint (preflight) and each publish stays bounded. Stops at completion."""
    import time
    account = sync.bound()
    stop = sync.WORKER.parent/'stop.request'
    def check():
        require(not stop.exists(), 'rescan cancelled')
    chunks = []
    for i in range(1000):
        pub, _ = sync.publish(f'publish_{i}')
        sync.stage('chunk_published', chunk=i, events=pub['events'], counts=pub.get('counts', {}))
        before = sync.preflight()
        if i == 0:
            sync.stage('preflight', **sync.brief(before))
        if chunks and chunks[-1]['complete']:
            break
        with latest.session(account, before['checkpoint']) as (engine, expected, state):
            r = latest.rescan(engine, expected, check, time.monotonic() + chunk_minutes * 60,
                              lambda **k: sync.stage('rescan_progress', chunk=i, **k))
            high = engine.store.execute('SELECT coalesce(max(sequence),0) FROM changes').fetchone()[0]
            state.update(change_sequence=high, collection_mode='rescan')
        chunks.append(dict(r, chunk=i, from_high=before['high'], to_high=high))
        sync.stage('rescan_chunk', **chunks[-1])
    require(chunks and chunks[-1]['complete'], 'rescan did not complete')
    sync.store_result('result.json', dict(chunks=chunks, summary=before['summary'], high=before['high']))
    sync.stage('rescan_complete', chunks=len(chunks), high=before['high'], summary=before['summary'])


def main():
    sync.OUT = Path(tempfile.mkdtemp(prefix='regenerate-', dir=ROOTPATH/'validation'))
    print('evidence', sync.OUT, flush=True)
    if len(sys.argv) > 1 and sys.argv[1] == '--rescan':
        return rescan(float(sys.argv[2]) if len(sys.argv) > 2 else 10)
    account = sync.bound()
    require(sync.idle_collector(sync.cli.get_status()) and not sync.cli._children, 'worker not idle')
    reg = latest.register_generations(account)
    sync.stage('generations_registered', changed=len(reg['changed']), written=len(reg['written']))
    result = reattach()
    sync.stage('reattached', **{k: result[k] for k in ('state', 'evidence', 'counts', 'epoch', 'high') if k in result})
    sync.store_result('result.json', dict(registered=reg, reattach=result))
    sync.stage('complete')


if __name__ == '__main__':
    try:
        main()
    except BaseException as exc:
        if sync.OUT:
            sync.stage('blocked', error_type=type(exc).__name__, reason=str(exc)[:300])
        raise
