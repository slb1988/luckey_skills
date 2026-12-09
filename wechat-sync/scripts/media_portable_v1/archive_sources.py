"""Archive reviewed source code ONLY, never manifests/data. Explicit offline maintainer tool.
Does not import source code. Output stays under this directory. Never touches production.
"""
import argparse
import ast
import hashlib
import json
from pathlib import Path
import re
import sys

HERE = Path(__file__).resolve().parent
GROUPS = {
    'images': ('image-publish-candidate-20261209-1140', ['finish_images.py', 'image_batch.py']),
    'voice-prep': ('voice-import-prep-20261209-0938', ['prepare.py']),
    'voice-fixed': ('voice-inventory-fix-20261209-1020', ['voice_batch.py', 'receipt_inventory.py']),
    'video': ('video-file-ready-20261209-1106', ['batch_entry_v2.py']),
    'http': ('video-file-http-prep-20261209-1208', ['verify_http_v3.py']),
}

def sha(b):
    return hashlib.sha256(b).hexdigest()

def sanitize(text):
    # No original user/account binding or frozen business digest in portable code.
    text = re.sub(r'/Users/[^/\s\x27\x22]+', '/HOME_REBIND', text)
    text = re.sub(r'collector/accounts/[^/\s\x27\x22]+/', 'collector/accounts/ACCOUNT_REBIND/', text)
    text = re.sub(r'xwechat_files/[^/\s\x27\x22]+', 'xwechat_files/ACCOUNT_REBIND', text)
    text = re.sub(r"(?<=account=')[^']+", 'ACCOUNT_REBIND', text)
    text = re.sub(r"(?<=account==')[^']+", 'ACCOUNT_REBIND', text)
    # Local account names can also occur in quoted row-account checks.
    text = re.sub(r"(['\"])[A-Za-z0-9]+_[0-9a-f]{4}\1", "'ACCOUNT_REBIND'", text)
    text = re.sub(r'\b[0-9a-f]{64}\b', 'BUSINESS_SHA_REBIND', text)
    return '# REFERENCE ONLY: sanitized frozen code, NOT EXECUTABLE RELEASE.\n' + text

def imports(text):
    result = set()
    for node in ast.walk(ast.parse(text)):
        if isinstance(node, ast.Import):
            result.update(a.name.split('.')[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            result.add(node.module.split('.')[0])
    return result

def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--validation', type=Path, required=True)
    p.add_argument('--write-reference-copy', action='store_true')
    args = p.parse_args()
    if not args.write_reference_copy:
        print('Read-only default: no files opened/copied. Explicit archive write flag required.')
        return
    if (HERE / 'frozen').exists():
        raise SystemExit('Archive already exists; never overwrite evidence')
    records = []
    for group, (dirname, seeds) in GROUPS.items():
        source = args.validation / dirname
        pending = list(seeds)
        seal = {}
        if group == 'images':
            seal = json.loads((source / 'CODE-SEAL.json').read_text())
            pending += [n for n in seal if n.endswith(('.py', '.js'))]
        seen = set()
        while pending:
            name = pending.pop()
            if name in seen:
                continue
            if Path(name).name != name:
                raise ValueError('nonlocal source name')
            path = source / name
            if path.is_symlink() or path.stat().st_size > 256 * 1024:
                raise ValueError('unsafe source')
            raw = path.read_bytes()
            if name in seal and sha(raw) != seal[name]:
                raise ValueError('source seal mismatch: ' + name)
            text = raw.decode('utf-8')
            seen.add(name)
            deps = imports(text) if name.endswith('.py') else set()
            local = sorted(m for m in deps if (source / (m + '.py')).is_file())
            pending += [m + '.py' for m in local]
            external = sorted(deps - set(local) - set(sys.stdlib_module_names))
            cleaned = sanitize(text).encode()
            destination = HERE / 'frozen' / group / (name + '.txt')
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(cleaned)
            records.append(dict(group=group, source=dirname + '/' + name,
                file=destination.relative_to(HERE).as_posix(), source_sha256=sha(raw),
                archived_sha256=sha(cleaned), source_seal_checked=name in seal,
                imports_local=local, imports_external=external,
                transform='binding/business-SHA redaction + non-executable reference header'))
    (HERE / 'source-closure.json').write_text(json.dumps(records, indent=2) + '\n')
    print(json.dumps(dict(files=len(records), source_seal_verified=sum(r['source_seal_checked'] for r in records))))

if __name__ == '__main__':
    main()
