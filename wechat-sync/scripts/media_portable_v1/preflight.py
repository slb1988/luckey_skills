"""Read-only binding checks. No DB open, network, subprocess, lock acquisition or secrets.
Successful checks are NOT production execution authorization or release verification.
"""
import argparse
import json
import os
from pathlib import Path
import re
import stat
import sys


def safe_path(value, *, directory=False):
    p = Path(value)
    if not p.is_absolute() or p.resolve(strict=True) != p:
        raise ValueError('missing, relative or redirected path')
    st = p.stat()
    if directory:
        if not stat.S_ISDIR(st.st_mode):
            raise ValueError('expected directory')
    elif not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
        raise ValueError('expected single-link regular file')
    if st.st_uid != os.getuid() or st.st_mode & 0o022:
        raise ValueError('unexpected owner or group/world-writable path')
    return p


def inspect(args):
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', args.account):
        raise ValueError('account must be an explicit single path component')
    mount = Path(args.mount)
    if not mount.is_absolute() or mount.resolve(strict=True) != mount or not os.path.ismount(mount):
        raise ValueError('required volume not mounted; no fallback')
    root = safe_path(args.root, directory=True)
    if root == mount or not root.is_relative_to(mount) or root.stat().st_dev != mount.stat().st_dev:
        raise ValueError('root not on required volume')
    runtime = safe_path(args.runtime, directory=True)
    if not runtime.is_relative_to(root):
        raise ValueError('runtime must be under archive root')
    if not Path(args.python).is_absolute() or Path(args.python).resolve(strict=True) != Path(sys.executable).resolve(strict=True):
        raise ValueError('invoke with the explicitly bound Python/SQLite runtime')
    # HOME exception is checked independently, never forced onto Data device.
    worker = safe_path(args.worker_lock)
    witness = safe_path(args.witness, directory=True)
    if worker.parent != witness.parent:
        raise ValueError('worker and witness must share reviewed HOME state parent')
    safe_path(worker.parent, directory=True)
    update = safe_path(runtime / 'update.lock')
    if update.stat().st_dev != root.stat().st_dev:
        raise ValueError('update lock device mismatch')
    for name in (f'collector/accounts/{args.account}/messages.sqlite3',
                 'data/all-current-messages.sqlite3', 'data/chat.sqlite'):
        p = safe_path(root / name)
        if p.stat().st_dev != root.stat().st_dev:
            raise ValueError('database device mismatch')
    return dict(status='paths_checked_only', database_opened=False, network=False,
                production_written=False, release_verified=False, authorized=False,
                lock_order=['runtime/update.lock', 'HOME/worker.lock'],
                credential_binding='not_read; rebind via system Keychain on migration')


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for name in ('root', 'mount', 'python', 'account', 'runtime', 'worker-lock', 'witness'):
        p.add_argument('--' + name, required=True)
    args = p.parse_args()
    try:
        result = inspect(args)
    except (ValueError, OSError):
        # Do not echo a private account/path or incidental contents on failure.
        print(json.dumps(dict(status='blocked', reason='binding or filesystem check failed',
                              database_opened=False, production_written=False)))
        return 2
    print(json.dumps(result))
    return 0

if __name__ == '__main__':
    raise SystemExit(main())
