"""Offline reader-release tests: synthetic paths and bytes, no installed reader or live DB."""
from copy import deepcopy
import importlib.util
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import release
from release_support import reader_successor as reader


class ReaderReleaseTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.evidence = self.root / 'validation/candidate'
        self.payload = self.evidence / 'payload'
        self.payload.mkdir(parents=True, mode=0o700)
        self.evidence.chmod(0o700)
        self.parent = reader.sha(b'parent')
        self.installed = {name: reader.sha(name.encode()) for name in reader.READERS}
        for name, data in {
            'image_v2_sync.py': 'image = True\n',
            'media_lifecycle.py': "for n in ('sync_engine.py','cipher_reader.py'):\n    pass\n",
            'collector_protocol.py': "def fixture():\n        require(pin['engine']==hashlib.sha256((SKILL/'sync_engine.py').read_bytes()).hexdigest(),'installed engine code drift')\n",
            'production_fast_core.py': '''import hashlib
from pathlib import Path
from json import loads as strict
from release_support.reader_successor import digest, require
ROOT=Path('/archive')
WORKER=Path('/witness/worker.lock')
RELEASE_INSTALLED={'sync_engine.py':'old'}
def path_ok(path):return path
def release_manifest(text):
    m=strict(text)
    raise ValueError('not a reader release')
def release_hashes(m,directory):
    for name,want in RELEASE_INSTALLED.items():
        pass
''',
        }.items():
            (self.payload / name).write_text(data)
        self.before = self.hashes()

    def hashes(self):
        return {p.name: reader.sha(p.read_bytes()) for p in self.payload.iterdir()}

    def stage(self):
        reader.stage(self.payload, self.parent, self.before, self.installed)
        files = self.hashes()
        for path in self.payload.glob('*.py'):
            compile(path.read_text(), str(path), 'exec')
        spec = importlib.util.spec_from_file_location('fixture_reader', self.payload / 'production_fast_core.py')
        core = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(core)
        obj = dict(format=6, root=str(core.ROOT), worker=str(core.WORKER), witness='/witness/fast-witness',
                   before=self.before, files=files, installed=self.installed, install=list(reader.INSTALL),
                   parent_release_sha256=self.parent, authorization='REQUIRES_PARENT_APPROVAL')
        return core, obj

    def test_exact_parent_and_only_reader_changes(self):
        core, obj = self.stage()
        self.assertEqual(core.release_manifest(release.enc(obj)), obj)
        for key, bad in [('format', 6.0), ('install', []), ('parent_release_sha256', '0' * 64),
                         ('installed', {}), ('root', '/wrong')]:
            with self.subTest(key=key), self.assertRaises(ValueError):
                core.release_manifest(release.enc({**obj, key: bad}))
        for field in ('before', 'files', 'installed'):
            changed = deepcopy(obj)
            changed[field][next(iter(changed[field]))] = 'b' * 64
            with self.subTest(field=field), self.assertRaises(ValueError):
                core.release_manifest(release.enc(changed))

    def test_module_only_successor_keeps_reader_frozen(self):
        core, obj = self.stage()
        image = 'image_v2_sync.py'
        nxt = dict(obj, parent_release_sha256=reader.digest(obj), before=obj['files'],
                   files={**obj['files'], image: 'c' * 64}, install=[image])
        self.assertEqual(core.release_manifest(release.enc(nxt)), nxt)
        nxt['files']['collector_protocol.py'] = 'd' * 64
        with self.assertRaises(ValueError):
            core.release_manifest(release.enc(nxt))

    def test_swapped_reader_or_missing_parent_file_fails_closed(self):
        (self.payload / 'collector_protocol.py').write_text('# changed')
        with self.assertRaisesRegex(ValueError, 'exact parent'):
            self.stage()
        with self.assertRaisesRegex(ValueError, 'incomplete reader'):
            reader.stage(self.payload, self.parent, self.before, {})

    def test_store_requires_production_source_and_ledger_as_a_pair(self):
        core, _ = self.stage()
        pin = {'engine': 'old', 'schema': 'same'}
        source = self.root / 'source'
        ledger = core.WORKER.parent / 'fast-witness/collector.ledger'
        check = lambda p, l, original=pin: core.reader_engine(original, 'same', p, l, source)
        self.assertEqual(check(source, ledger), self.installed['sync_engine.py'])
        self.assertEqual(check(self.root / 'fixture', self.root / 'test.ledger'), 'old')
        for p, l in [(source, self.root / 'wrong.ledger'), (self.root / 'wrong', ledger)]:
            with self.assertRaises(ValueError):
                check(p, l)
        for field in ('engine', 'schema'):
            with self.assertRaises(ValueError):
                check(source, ledger, {**pin, field: 'substitution'})

    def test_extra_import_or_replaced_file_rejected_before_loading(self):
        (self.evidence / 'new-release.json').write_bytes(b'{}')
        seal = {'payload/' + n: h for n, h in self.before.items()}
        seal['new-release.json'] = reader.sha(b'{}')
        (self.evidence / 'code-seal.json').write_bytes(release.pack(seal))
        with patch.object(release, 'ROOT', self.root):
            self.assertEqual(release.verify_payload(self.evidence), seal)
            extra = self.payload / 'shadow.py'
            extra.touch()
            with self.assertRaises(SystemExit):
                release.verify_payload(self.evidence)
            extra.unlink()
            (self.payload / 'production_fast_core.py').write_text('# drift')
            with self.assertRaises(SystemExit):
                release.verify_payload(self.evidence)

    def test_wrong_package_rejected_before_any_import(self):
        (self.evidence / 'package.json').write_bytes(b'{}')
        with patch.object(release, 'init') as init, self.assertRaises(SystemExit):
            release.run(self.evidence, '1' * 64, True, 'upgrade')
        init.assert_not_called()
