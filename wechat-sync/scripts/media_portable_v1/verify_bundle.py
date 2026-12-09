"""Offline integrity/size/static-import report. Does not import archived code or read originals."""
import hashlib
import json
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main():
    rows = json.loads((HERE / 'source-closure.json').read_text())
    groups = {}
    for row in rows:
        path = HERE / row['file']
        if not path.resolve().is_relative_to(HERE) or path.is_symlink():
            raise ValueError('archive path escape')
        if sha(path) != row['archived_sha256'] or path.stat().st_size > 256 * 1024:
            raise ValueError('archive digest/size mismatch')
        for dep in row['imports_local']:
            if not (HERE / 'frozen' / row['group'] / (dep + '.py.txt')).is_file():
                raise ValueError('local static dependency absent')
        g = groups.setdefault(row['group'], dict(files=0, external=set()))
        g['files'] += 1
        g['external'].update(row['imports_external'])
    checked = 0
    for line in (HERE / 'SHA256SUMS.txt').read_text().splitlines():
        expected, name = line.split('  ', 1)
        path = HERE / name
        if not path.resolve().is_relative_to(HERE) or path.is_symlink():
            raise ValueError('checksum path escape')
        if sha(path) != expected:
            raise ValueError('bundle SHA mismatch: ' + name)
        checked += 1
    for path in HERE.rglob('*'):
        if path.is_file() and path.stat().st_size > 256 * 1024:
            raise ValueError('file too large')
    for group in groups.values():
        group['external'] = sorted(group['external'])
    print(json.dumps(dict(status='verified', archived_files=len(rows), checksum_files=checked,
        sealed_source_code_files=sum(r['source_seal_checked'] for r in rows), groups=groups,
        source_rechecked=False, production_runtime_complete=False, database_connected=False,
        network=False), indent=2))
    return 0

if __name__ == '__main__':
    raise SystemExit(main())
