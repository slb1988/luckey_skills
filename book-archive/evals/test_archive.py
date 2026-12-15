"""Offline acceptance checks. Only the library program is copied from the trusted source."""
import argparse
import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

import make_fixture as fixture

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import archive as a
import nas

TRUSTED = None


class LibraryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if TRUSTED is None:
            raise unittest.SkipTest('请按 README 传入 --tool')
        cls.temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.temp.cleanup)
        cls.tool = Path(cls.temp.name) / 'trusted.py'
        shutil.copyfile(TRUSTED, cls.tool)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.root = fixture.build(self.base / 'Books', self.tool, 'clean')
        self.guide = self.root / a.GUIDE
        self.source = self.base / 'incoming'
        self.source.mkdir()
        self.plan = []
        for n, leaf in enumerate((fixture.LEAF, fixture.OTHER)):
            name = ('Lookup Rules.pdf', '0002.chm')[n]
            (self.source / name).write_bytes(f'fixture bytes {n}'.encode())
            self.plan.append(dict(file=name, title=f'独立新书{n}', leaf=leaf))
        self.plan[1].update(name='独立新书1.chm', evidence='合成书名页')
        self.items = a.prepare(self.root, self.source, self.plan)
        self.out = io.StringIO()
        self.enterContext(contextlib.redirect_stdout(self.out))

    def run_batch(self, keep=False, ensure=lambda: None):
        return a.archive(self.root, self.items, keep, ensure, settle=0)

    def cli(self, *args):
        with patch.object(sys, 'argv', ['archive.py', '--host', 'nas.test', *args]), \
                patch.object(nas, 'library', return_value=self.root):
            a.main()

    def test_cli_move_single_batch_and_search_recovery(self):
        (self.root / '01_待入库/other.txt').write_text('unrelated')
        (self.root / fixture.REL_TEXT).unlink()
        old = a.catalog(self.root)
        unrelated = self.source / 'leave.pdf'
        unrelated.write_text('keep me')
        with patch.object(a, 'tool', wraps=a.tool) as tool, patch.object(a.time, 'sleep'), \
                patch.object(nas, 'pfind', side_effect=[None, RuntimeError('offline')]) as api, \
                patch.object(sys, 'stdin', io.StringIO(json.dumps(self.plan))):
            with self.assertRaisesRegex(RuntimeError, '文件已归档'):
                self.cli('--source', str(self.source), '--plan', '-', '--apply')
        self.assertEqual([c.args[1] for c in tool.call_args_list], ['check', 'register', 'register', 'check'])
        self.assertEqual([c.args[1] for c in api.call_args_list], ['preflight', 'refresh'])
        batch, = (self.guide / '迁移记录').iterdir()
        self.assertEqual(list(self.source.iterdir()), [unrelated])
        a.verify(self.root, self.items, old)
        manifest = a.rows(batch / a.MANIFEST)
        for row, item in zip(manifest, self.items, strict=True):
            self.assertEqual((row[0], row[1], int(row[4]), row[8]),
                             (item.source.name, str(item.target), item.original[3], item.sha))
        self.assertIn('合成书名页', manifest[1])
        with patch.object(a, 'tool', side_effect=AssertionError), patch.object(nas, 'pfind') as api:
            self.cli('--verify', batch.name)
            self.cli('--refresh', batch.name)
            self.assertEqual([c.args[1] for c in api.call_args_list], ['verify', 'refresh'])
            self.assertEqual(api.call_args.args[2], [str(b.target) for b in self.items])

    def test_preview_and_failed_preflight_are_read_only(self):
        with patch.object(nas, 'pfind', side_effect=RuntimeError('not ready')) as api:
            self.cli('--source', str(self.source))
            with patch.object(sys, 'stdin', io.StringIO(json.dumps(self.plan))):
                self.cli('--source', str(self.source), '--plan', '-')
            api.assert_not_called()
            with patch.object(sys, 'stdin', io.StringIO(json.dumps(self.plan))), self.assertRaises(RuntimeError):
                self.cli('--source', str(self.source), '--plan', '-', '--apply')
        self.assertFalse(list((self.guide / '迁移记录').iterdir()))
        for b in self.items:
            b.original_ok()
            self.assertFalse((self.root / b.target).exists())

    def test_copy_keeps_sources_and_original_precision(self):
        self.run_batch(keep=True)
        book = self.items[0]
        book.original_ok()
        ns = book.original[3] // 100 * 100
        dest = self.root / book.target
        os.utime(dest, ns=(ns, ns))
        self.assertEqual(book.verify_copy(self.root), ns)
        os.utime(dest, ns=(ns, ns - 100))
        with self.assertRaisesRegex(ValueError, '写入时间'):
            book.verify_copy(self.root)

    def test_manual_index_stops_before_registration(self):
        old = a.catalog(self.root)
        page = self.root / fixture.OTHER / '索引.md'
        page.write_text('人写的导航')
        with self.assertRaisesRegex(ValueError, '非托管索引'):
            self.run_batch()
        self.assertEqual(page.read_text(), '人写的导航')
        self.assertEqual(a.catalog(self.root), old)
        self.assertFalse(any((self.root / b.target).exists() for b in self.items))

    def test_stop_on_new_unrelated_difference(self):
        check = a.check
        def changed(root):
            if (root / self.items[0].target).exists():
                (root / '01_待入库/other.txt').write_text('late change')
            return check(root)
        with patch.object(a, 'check', side_effect=changed), self.assertRaisesRegex(ValueError, '差异有变'):
            self.run_batch()
        for b in self.items:
            b.original_ok()

    def test_replaced_source_same_size_time_prevents_all_removals(self):
        last = self.items[-1]
        def replace():
            last.source.write_bytes(b'x' * last.original[2])
            os.utime(last.source, ns=(last.original[3], last.original[3]))
        checks = iter([lambda: None, replace])
        with self.assertRaisesRegex(ValueError, '原件已改变'):
            self.run_batch(ensure=lambda: next(checks)())
        self.assertTrue(all(b.source.exists() for b in self.items))

    def test_bad_link_and_tampered_target_block_removal(self):
        def broken():
            (self.root / '书库索引.md').write_text('no links')
        checks = iter([lambda: None, broken])
        with self.assertRaisesRegex(ValueError, '链接缺失'):
            self.run_batch(ensure=lambda: next(checks)())
        self.assertTrue(all(b.source.exists() for b in self.items))
        b = self.items[0]
        dst = self.root / b.target
        dst.write_bytes(b'x' * b.original[2])
        os.utime(dst, ns=(b.original[3], b.original[3]))
        with self.assertRaisesRegex(ValueError, '副本校验失败'):
            b.verify_copy(self.root)

    def test_collision_and_invalid_plan(self):
        original = self.plan[0]
        for change in ({'file': '../bad.pdf'}, {'name': 'new.pdf'}, {'file': '.hidden.pdf'},
                       {'leaf': '../outside'}, {'title': fixture.TITLE}, {'sha256': 'stale'},
                       {'name': '../x.pdf', 'evidence': 'no'}, {'host': 'other.test'}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                a.prepare(self.root, self.source, [original | change])
        dst = self.root / self.items[0].target
        dst.write_bytes(b'existing')
        with self.assertRaisesRegex(ValueError, '冲突'):
            a.prepare(self.root, self.source, self.plan)
        with self.assertRaisesRegex(ValueError, '目标已存在'):
            self.run_batch()
        self.assertEqual(dst.read_bytes(), b'existing')
        for b in self.items:
            b.original_ok()

    def test_duplicate_bytes_and_symlinks(self):
        src = self.items[0].source
        shutil.copyfile(self.root / fixture.REL_TEXT, src)
        with self.assertRaisesRegex(ValueError, '重复'):
            a.prepare(self.root, self.source, self.plan)
        src.unlink()
        src.symlink_to(self.items[1].source)
        with self.assertRaisesRegex(ValueError, '独立普通文件'):
            a.prepare(self.root, self.source, self.plan)

    def test_original_fixture_modes(self):
        for mode in ('intake', 'replace', 'index'):
            root = fixture.build(self.base / mode / 'Books', self.tool, mode)
            old = a.catalog(root)
            if mode == 'intake':
                src = root / '01_待入库/0007.epub'
                dst = root / fixture.BOOK / (fixture.TITLE + '（修订版）.epub')
                sha = a.digest(src)
                src.rename(dst)
                a.tool(root, 'register', fixture.BOOK, '--分类', fixture.LEAF, '--书名', fixture.TITLE)
                self.assertEqual(a.digest(dst), sha)
                self.assertFalse(a.check(root)[1])
            elif mode == 'replace':
                self.assertIn('内容已替换', a.tool(root, 'check', '--full', '--log'))
                self.assertEqual(a.catalog(root), old)
            else:
                with self.assertRaisesRegex(ValueError, '非托管索引'):
                    a.tool(root, 'index')
                self.assertTrue((root / fixture.LEAF / '索引.md').read_text().startswith('# 手写'))
                self.assertEqual(a.catalog(root), old)


class NasTests(unittest.TestCase):
    def test_mount_only_with_permission_and_correct_share(self):
        with patch.object(nas, 'mounted', return_value=False), patch.object(nas.subprocess, 'run') as run:
            with self.assertRaisesRegex(ValueError, '尚未挂载'):
                nas.library('nas.test', False)
            run.assert_not_called()
            with self.assertRaisesRegex(ValueError, '未在预期'):
                nas.library('nas.test', True)
            self.assertEqual(run.call_args.args[0][-1], 'smb://nas.test/ArchivedDocuments')
        line = '//user@nas.test/ArchivedDocuments on /Volumes/ArchivedDocuments (smbfs, nodev)'
        with patch.object(nas.subprocess, 'check_output', return_value=line):
            self.assertTrue(nas.mounted('nas.test'))
            with self.assertRaises(ValueError):
                nas.mounted('wrong.test')

    def test_guard_and_preflight_are_separate_from_update(self):
        with patch.object(nas.subprocess, 'run', return_value=Mock(returncode=41)) as run:
            with self.assertRaisesRegex(RuntimeError, '认证'):
                nas.pfind('nas.test', 'preflight')
            cmd = run.call_args.args[0]
            self.assertEqual(cmd[2:6], [str(nas.HELPER), 'pipe', 'PFIND_TOKEN', '--'])
            self.assertEqual(run.call_args.kwargs['cwd'], nas.VAULT)
        get = Mock(side_effect=[{'roots': [{'name': 'ArchivedDocuments'}]}, {'running': True}])
        nas.update(get, 'preflight', [])
        self.assertEqual([c.args[0] for c in get.call_args_list], ['status', 'update'])
        self.assertFalse(any(c.kwargs for c in get.call_args_list))

    def test_update_or_join_then_match_exact_paginated_path(self):
        target = '主题/A B.pdf'
        for status in (202, 409):
            conn = Mock()
            def response(code, body):
                return Mock(status=code, read=Mock(return_value=json.dumps(body).encode()))
            conn.getresponse.side_effect = [
                response(200, {'roots': [{'name': 'ArchivedDocuments', 'id': 'books'}]}),
                response(status, None), response(200, {'running': True}), response(200, {'running': False}),
                response(200, {'q': 'A B.pdf', 'items': ['Books/别处/A B.pdf'], 'next_offset': 64}),
                response(200, {'items': [{'path': '/nas/Books/' + target}], 'next_offset': None})]
            with patch.object(nas.http.client, 'HTTPConnection', return_value=conn), \
                    patch.object(nas.time, 'sleep'), patch.object(sys, 'stdin', Mock(buffer=io.BytesIO(os.urandom(8).hex().encode()))), \
                    patch.object(sys, 'argv', ['nas.py', 'nas.test', 'refresh', target]):
                nas.main()
            calls = conn.request.call_args_list
            self.assertEqual([c.args[0] for c in calls], ['GET', 'POST', 'GET', 'GET', 'GET', 'GET'])
            self.assertEqual(calls[1].args[1], '/api/v1/update')
            self.assertEqual(calls[1].kwargs['body'], b'')
            query = parse_qs(urlsplit(calls[-1].args[1]).query)
            self.assertEqual((query['q'], query['root'], query['offset']), (['A B.pdf'], ['books'], ['64']))

    def test_search_failure_and_unknown_progress_fail_closed(self):
        get = Mock(return_value={'q': 'test.pdf', 'items': ['Books/else/test.pdf'], 'next_offset': None})
        self.assertFalse(nas.indexed(get, 'here/test.pdf', None))
        for state in ({}, {'status': 'failed', 'running': False}):
            with self.assertRaises(SystemExit):
                nas.running(state)
        get.return_value = {'next_offset': 0}
        with self.assertRaises(SystemExit):
            nas.indexed(get, 'test.pdf', None)


if __name__ == '__main__':
    args = argparse.ArgumentParser()
    args.add_argument('--tool', type=Path, required=True, help='只读复制可信的书库工具.py')
    TRUSTED = args.parse_args().tool.resolve(strict=True)
    unittest.main(argv=sys.argv[:1], verbosity=2)
