"""Synthetic tests: no production paths, DB connections or sockets are allowed."""
import argparse
import hashlib
import io
import json
from email.message import Message
from pathlib import Path
import socket
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

import http_verify as h
import preflight as p

HERE = Path(__file__).resolve().parent
PAYLOAD = b'synthetic attachment fixture only'
ASSET = dict(sha256=hashlib.sha256(PAYLOAD).hexdigest(), bytes=len(PAYLOAD), format='attachment')


class Response(io.BytesIO):
    def __init__(self, data, status, length, fmt='application/octet-stream', disposition='attachment'):
        super().__init__(data)
        self.status = status
        self.headers = Message()
        self.headers['Content-Type'] = fmt
        self.headers['Content-Length'] = str(length)
        self.headers['Content-Disposition'] = disposition
        self.headers['Content-Range'] = f'bytes 0-{len(PAYLOAD)-1}/{len(PAYLOAD)}'


class FakeOpener:
    def __init__(self, corrupt=False, disposition='attachment'):
        self.requests = []
        self.corrupt = corrupt
        self.disposition = disposition

    def open(self, req, **kwargs):
        self.requests.append(req)
        data = PAYLOAD if not self.corrupt else b'X' * len(PAYLOAD)
        status = 206 if req.has_header('Range') else 200
        return Response(b'' if req.get_method() == 'HEAD' else data, status,
                        len(data), disposition=self.disposition)


class Offline(unittest.TestCase):
    def setUp(self):
        self.stack = []
        for target in ('socket.socket', 'sqlite3.connect', 'urllib.request.urlopen'):
            obj = patch(target, side_effect=AssertionError('forbidden real I/O'))
            obj.start()
            self.addCleanup(obj.stop)
        self.temp = tempfile.TemporaryDirectory(prefix='synthetic-', dir=HERE)
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def manifest(self, rows):
        raw = b'\n'.join(json.dumps(x).encode() for x in rows)
        path = self.root / 'fixture.jsonl'
        path.write_bytes(raw)
        return path, hashlib.sha256(raw).hexdigest()

    def test_manifest_dedup(self):
        path, sha = self.manifest([{'assets': [ASSET]}, {'assets': [ASSET]}])
        n, assets = h.load_assets(path, sha)
        self.assertEqual((n, len(assets)), (2, 1))

    def test_manifest_sha_drift(self):
        path, _ = self.manifest([{'assets': [ASSET]}])
        with self.assertRaises(ValueError): h.load_assets(path, '0' * 64)

    def test_bool_bytes_rejected(self):
        args = self.manifest([{'assets': [dict(ASSET, bytes=True)]}])
        with self.assertRaises(ValueError): h.load_assets(*args)

    def test_duplicate_conflict(self):
        args = self.manifest([{'assets': [ASSET, dict(ASSET, bytes=9)]}])
        with self.assertRaises(ValueError): h.load_assets(*args)

    def test_strict_json(self):
        for raw in ('{"a":1,"a":2}', '{"a":NaN}'):
            with self.assertRaises(ValueError): h.strict(raw)

    def test_manifest_symlink_rejected(self):
        path, sha = self.manifest([{'assets': [ASSET]}])
        link = self.root / 'link'
        link.symlink_to(path)
        with self.assertRaises(ValueError): h.load_assets(link, sha)

    def test_origin_scope(self):
        for value in ('https://127.0.0.1:80', 'http://example.com:80',
                      'http://user:pass@127.0.0.1:80', 'http://127.0.0.1:80/path',
                      'http://127.0.0.1'):
            with self.assertRaises(ValueError): h.origin(value)
        self.assertEqual(h.origin('http://127.0.0.1:8876/'), 'http://127.0.0.1:8876')

    def test_redirect_rejected(self):
        with self.assertRaises(ValueError):
            h.NoRedirect().redirect_request(None, None, 302, None, None, 'http://example.com')

    def test_http_contract_in_memory(self):
        opener = FakeOpener()
        self.assertEqual(h.verify_asset(ASSET, opener, 'http://127.0.0.1:8876')['status'], 'passed')
        self.assertEqual(len(opener.requests), 3)
        self.assertTrue(all(r.full_url.endswith('/media/' + ASSET['sha256']) for r in opener.requests))

    def test_http_sha_failure(self):
        self.assertEqual(h.verify_asset(ASSET, FakeOpener(corrupt=True), 'http://127.0.0.1:8876')['status'], 'failed')

    def test_attachment_disposition_failure(self):
        self.assertEqual(h.verify_asset(ASSET, FakeOpener(disposition='inline'), 'http://127.0.0.1:8876')['status'], 'failed')

    def test_default_cli_is_offline(self):
        path, sha = self.manifest([{'assets': [ASSET]}])
        with patch.object(sys, 'argv', ['http_verify.py', '--manifest', str(path), '--manifest-sha', sha]), \
             patch('urllib.request.build_opener', side_effect=AssertionError('network builder forbidden')), \
             patch('sys.stdout', new_callable=io.StringIO) as out:
            self.assertEqual(h.main(), 0)
            self.assertFalse(json.loads(out.getvalue())['network'])

    def test_execute_without_terminal_refused(self):
        path, sha = self.manifest([{'assets': [ASSET]}])
        with patch.object(sys, 'argv', ['http_verify.py', '--manifest', str(path), '--manifest-sha', sha,
                                       '--execute-authorized-http']):
            with self.assertRaises(ValueError): h.main()

    def test_preflight_filesystem_only(self):
        mount = self.root / 'volume'
        root = mount / 'archive'
        runtime = root / 'runtime'
        home = self.root / 'home'
        for d in (runtime, root / 'collector/accounts/SYNTHETIC', root / 'data', home / 'witness'):
            d.mkdir(parents=True, mode=0o700)
        for f in (runtime / 'update.lock', home / 'worker.lock',
                  root / 'collector/accounts/SYNTHETIC/messages.sqlite3',
                  root / 'data/all-current-messages.sqlite3', root / 'data/chat.sqlite'):
            f.touch(mode=0o600)
        args = argparse.Namespace(account='SYNTHETIC', mount=str(mount), root=str(root),
            runtime=str(runtime), python=sys.executable, worker_lock=str(home / 'worker.lock'), witness=str(home / 'witness'))
        with patch('os.path.ismount', return_value=True):
            self.assertFalse(p.inspect(args)['database_opened'])
        with patch('os.path.ismount', return_value=False):
            with self.assertRaises(ValueError): p.inspect(args)
        args.account = '../escape'
        with self.assertRaises(ValueError): p.inspect(args)

    def test_symlink_and_hardlink_guard(self):
        f = self.root / 'regular'
        f.touch(mode=0o600)
        link = self.root / 'symlink'
        link.symlink_to(f)
        with self.assertRaises(ValueError): p.safe_path(link)
        other = self.root / 'hardlink'
        other.hardlink_to(f)
        with self.assertRaises(ValueError): p.safe_path(f)

if __name__ == '__main__':
    unittest.main()
