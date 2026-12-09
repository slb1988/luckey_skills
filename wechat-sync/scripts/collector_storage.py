"""Pinned storage for the explicitly migrated collector account; no credential storage."""
import os
from pathlib import Path
import tempfile
import sys
from db_export import ExportError
VOLUME = Path('/Volumes/Data')
ROOT = VOLUME / 'wechat-sync/collector'
OUTPUT = ROOT / 'accounts/62eae94b5747f212/messages.sqlite3'
WORK = ROOT / 'work'
ACCOUNT_PREFIX = '62eae94b5747f212'

def managed(value):
    return str(value.get('keychain_account', '')).startswith(ACCOUNT_PREFIX)

def require_storage(value):
    if not managed(value):
        return
    fixed = Path('/Users/sun/Library/Application Support/violoop/pc/runtime/python/venv/bin/python3')
    if Path(sys.executable).resolve() != fixed.resolve():
        raise ExportError('Migrated collector requires fixed Violoop Python/SQLite runtime')
    # Validate before mkdir/open; never manufacture an absent /Volumes mount point.
    if not os.path.ismount(VOLUME):
        raise ExportError('Required /Volumes/Data is not mounted; collector fails closed')
    output = Path(value['output'])
    if output != OUTPUT or output.resolve(strict=True) != OUTPUT or not OUTPUT.is_file():
        raise ExportError('Migrated collector requires existing pinned Data source; no fallback')
    for p in (ROOT, OUTPUT.parent, WORK, WORK / 'tmp'):
        if p.resolve(strict=True) != p or p.stat().st_dev != VOLUME.stat().st_dev:
            raise ExportError('Collector storage missing, redirected or on wrong volume')
    if OUTPUT.stat().st_dev != VOLUME.stat().st_dev:
        raise ExportError('Collector database is not on Data')
    os.environ['TMPDIR'] = str(WORK / 'tmp')
    os.environ['SQLITE_TMPDIR'] = str(WORK / 'tmp')
    tempfile.tempdir = str(WORK / 'tmp')

def log_path(value, home):
    require_storage(value)
    return WORK / 'worker.log' if managed(value) else home / 'worker.log'
