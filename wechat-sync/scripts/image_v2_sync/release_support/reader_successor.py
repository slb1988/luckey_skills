"""Stage a reviewed macOS reader successor. Never edit the vendor install or the genesis witness."""
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess

VENDOR = Path('/Users/sun/.violoop/skills/wechat-sync/scripts')
NATIVE = 'native/libwechat_reader.dylib'
READERS = ('cipher_reader.py', 'sync_engine.py', 'wechat_sync.py', 'runtime_support.py',
           'db_export.py', 'watch_messages.py', 'message_query.py', 'local_api.py',
           'keychain_store.py', NATIVE)
INSTALL = ('collector_protocol.py', 'media_lifecycle.py', 'production_fast_core.py')


def require(ok, message):
    if not ok:
        raise ValueError(message)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def digest(value):
    return sha(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False).encode())


def regular(path, device):
    require(path.resolve(strict=True) == path, 'redirected dependency')
    info = path.stat()
    require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_dev == device
            and info.st_uid == os.getuid() and not info.st_mode & 0o022, 'unsafe dependency')
    return path.read_bytes()


def reviewed(root, backup, approval, oldraw, old):
    require(backup.parent == root / 'validation' and backup.resolve(strict=True) == backup
            and not backup.stat().st_mode & 0o077, 'private backup required')
    dev = root.stat().st_dev
    raw = regular(backup / 'backup.json', dev)
    require(sha(raw) == approval, 'reviewed backup SHA required')
    manifest = json.loads(raw)
    require(digest(manifest) == sha(raw.removesuffix(b'\n')), 'noncanonical backup inventory')

    def before(name):
        data = regular(backup / name, dev)
        require(manifest[name] == dict(bytes=len(data), sha256=sha(data)), 'backup drift: ' + name)
        return data

    require(oldraw == before('media-release.json') and type(old['format']) is int and old['format'] == 5,
            'expected exact format-5 parent')
    require(set(old['installed']) == {'cipher_reader.py', 'sync_engine.py'}, 'unknown predecessor readers')
    for name, expected in old['files'].items():
        require(Path(name).name == name and name not in ('', '.', '..'), 'unsafe release name')
        data = before('production/' + name)
        require(sha(data) == expected and data == regular(root / name, dev), 'parent drift: ' + name)
    for name, expected in old['installed'].items():
        require(sha(before('pinned/' + name)) == expected, 'missing approved old reader: ' + name)
    vendor_dev = VENDOR.stat().st_dev
    after = {}
    for name in READERS:
        data = before('incoming/' + name)
        require(data == regular(VENDOR / name, vendor_dev), 'unreviewed reader: ' + name)
        after[name] = sha(data)
    require(all(after[n] != h for n, h in old['installed'].items()), 'unexpected dependency delta')
    require(b'\nVERSION = "0.4.3"\n' in before('incoming/wechat_sync.py'), 'unreviewed CLI version')
    subprocess.run(['/usr/bin/codesign', '--verify', '--strict', '--all-architectures',
                    '-R=anchor apple generic and certificate leaf[subject.OU] = "ZY7VY5FFP3"',
                    str(VENDOR / NATIVE)], check=True)
    return after


# The original installed pins still authenticate the immutable collector genesis.
# The upgrade receipt binds the successor engine and the entire macOS reader closure.
VALIDATOR = '''
def reader_successor(m):
    fields={'format','root','worker','witness','files','installed','before','install','authorization','parent_release_sha256'}
    require(set(m)==fields and m['authorization']=='REQUIRES_PARENT_APPROVAL','reader release schema')
    require((m['root'],m['worker'],m['witness'])==(str(ROOT),str(WORKER),str(WORKER.parent/'fast-witness')),'reader paths')
    require(m['installed']==READER_INSTALLED,'reader closure drift')
    files,before,parent=m['files'],m['before'],m['parent_release_sha256']
    require(type(files) is dict and type(before) is dict and set(files)==set(before),'reader file set')
    for h in [parent,*files.values(),*before.values()]:
        require(type(h) is str and len(h)==64 and set(h)<=set('0123456789abcdef'),'reader release SHA')
    fixed={n:h for n,h in files.items() if n not in ('production_fast_core.py','image_v2_sync.py')}
    require(digest(fixed)==READER_FIXED and 'image_v2_sync.py' in files,'reader fixed code')
    require(files.get('production_fast_core.py')==hashlib.sha256(path_ok(Path(__file__).absolute()).read_bytes()).hexdigest(),'reader core bytes')
    delta={n for n in files if files[n]!=before[n]}
    if parent==READER_PARENT:
        require(digest(before)==READER_BEFORE and m['install']==list(READER_INSTALL) and delta==set(READER_INSTALL),'reader transition delta')
    else:
        require(m['install']==['image_v2_sync.py'] and delta=={'image_v2_sync.py'},'module-only reader successor')
    return m

def verify_reader_genesis(pin,source_schema):
    require(pin=={'schema':source_schema,'engine':RELEASE_INSTALLED['sync_engine.py']},'reader genesis drift')

def reader_engine(pin,source_schema,path,ledger,source):
    production=path==source
    require(production==(ledger==WORKER.parent/'fast-witness'/'collector.ledger'),'collector source/witness mismatch')
    if not production:return pin['engine']
    verify_reader_genesis(pin,source_schema)
    return READER_INSTALLED['sync_engine.py']

'''

ENGINE = '''        from production_deploy import SOURCE
        expected_engine=reader_engine(pin,self.expected,self.path,ledger.path,SOURCE)
        require(expected_engine==hashlib.sha256((SKILL/'sync_engine.py').read_bytes()).hexdigest(),'installed engine code drift')'''


def replace_once(source, anchor, replacement):
    require(source.count(anchor) == 1, 'unexpected predecessor code: ' + anchor[:48])
    return source.replace(anchor, replacement)


def stage(payload, parent_sha, before, installed):
    require(set(installed) == set(READERS), 'incomplete reader closure')
    for name, expected in before.items():
        require(sha((payload / name).read_bytes()) == expected, 'payload not exact parent: ' + name)
    protocol, life, core = (payload / name for name in INSTALL)
    protocol.write_text(replace_once(protocol.read_text(),
        "        require(pin['engine']==hashlib.sha256((SKILL/'sync_engine.py').read_bytes()).hexdigest(),'installed engine code drift')", ENGINE))
    life.write_text(replace_once(life.read_text(), "for n in ('sync_engine.py','cipher_reader.py'):",
                                 'for n in READER_INSTALLED:'))
    fixed = {n: sha((payload / n).read_bytes()) for n in before if n not in (core.name, 'image_v2_sync.py')}
    constants = dict(READER_PARENT=parent_sha, READER_BEFORE=digest(before), READER_FIXED=digest(fixed),
                     READER_INSTALLED=installed, READER_INSTALL=INSTALL)
    header = ''.join(f'{key} = {value!r}\n' for key, value in constants.items())
    branch = "    if type(m) is dict and type(m.get('format')) is int and m['format']==6:return reader_successor(m)\n"
    anchor = 'def release_manifest(text):\n    m=strict(text)\n'
    source = replace_once(core.read_text(), anchor, header + VALIDATOR + anchor + branch)
    source = replace_once(source, '    for name,want in RELEASE_INSTALLED.items():',
        "    expected=READER_INSTALLED if m['format']==6 else RELEASE_INSTALLED\n"
        "    require(m['installed']==expected,'installed dependency set')\n"
        "    for name,want in expected.items():")
    core.write_text(source)
