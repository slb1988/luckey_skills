"""Simulated collector and clock; no start, credentials, DB or production writes."""
import sys
import contextlib
import sqlite3
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import sync_all as sync
import latest_messages as latest
from sync_engine import SyncEngine


class CollectionTests(unittest.TestCase):
    def collect(self, backlog, *args, step=300, stopped=None):
        child = Mock(pid=42, returncode=0)
        child.poll.return_value = None
        cli = Mock(_children={})
        cli.get_status.return_value = dict(instance="old")
        cli.running.return_value = False
        cli.start.side_effect = lambda: cli._children.update({child.pid: child})
        initial = dict(state="running", pid=child.pid, instance="new", started_at=100,
                       output=str(sync.SOURCE), errors=[])
        now = 0
        last = initial

        def statuses():
            nonlocal now, last
            yield initial
            for n, value in enumerate(backlog, 1):
                now += step
                if value is not None:
                    last = dict(initial, last_poll=100 + now, catching_up=value,
                                change_sequence=n, changes_this_poll=1)
                yield last
            self.fail("read beyond supplied polls")

        running = statuses()
        def status():
            if child.terminate.called:
                return {**last, "state": "stopped", **(stopped or {})}
            return next(running)

        clock = SimpleNamespace(time=lambda: 100, monotonic=lambda: now, sleep=lambda _: None)
        worker = Mock()
        worker.parent.__truediv__ = Mock(return_value=Mock(exists=lambda: False))
        disk = Mock(free=100 * 1024**3)
        self.addCleanup(child.terminate.assert_called_once_with)
        self.addCleanup(child.wait.assert_called_once_with, timeout=240)
        with patch.multiple(sync, cli=cli, idle_collector=lambda _: True, WORKER=worker,
                            time=clock, signal=Mock(), A=sync.ARGS.parse_args(args),
                            status=status, stage=Mock(), shutil=Mock(disk_usage=lambda _: disk)):
            return sync.collect_history()

    def test_history_continues_past_eight_polls_and_45_minutes(self):
        self.assertEqual(self.collect([True] * 15 + [False, False]), (17, True, 17))

    def test_duplicate_status_does_not_count_and_backlog_resets_streak(self):
        self.assertEqual(self.collect([False, None, True, False, False]), (5, True, 4))

    def test_explicit_increment_only(self):
        self.assertEqual(self.collect([True] * 3, "--max-polls", "3"), (3, False, 3))

    def test_stale_status_is_failure_even_after_two_polls(self):
        with self.assertRaisesRegex(RuntimeError, "no fresh poll"):
            self.collect([True, True] + [None] * 10)

    def test_changed_stop_waterline_not_reported_caught_up(self):
        with self.assertRaisesRegex(ValueError, "stop poll drift"):
            self.collect([False, False], stopped={"change_sequence": 3, "catching_up": True})

    def test_unmanaged_worker_refused_before_publish_or_start(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        out = root / 'validation' / 'sync-offline-test'
        out.mkdir(parents=True)
        for args in (['--include-history'], ['--max-polls', '2']):
            with patch.multiple(sync, A=sync.ARGS.parse_args(args), ROOT=root, OUT=out, path_ok=Mock(),
                                cli=Mock(VERSION='0.4.3'), resume_media=Mock(), publish=Mock()), \
                    contextlib.redirect_stdout(None):
                with self.assertRaisesRegex(ValueError, 'unmanaged history worker'):
                    sync.main()
                sync.resume_media.assert_not_called()
                sync.publish.assert_not_called()
                sync.cli.start.assert_not_called()

    def test_poll_error_never_counts_as_stable(self):
        with self.assertRaisesRegex(ValueError, "incomplete poll"):
            self.collect([False, 0])


class LatestTests(unittest.TestCase):
    def setUp(self):
        self.store = sqlite3.connect(':memory:')
        self.native = sqlite3.connect(':memory:')
        self.addCleanup(self.store.close)
        self.addCleanup(self.native.close)
        self.store.row_factory = self.native.row_factory = sqlite3.Row
        self.table = 'Msg_' + '0' * 32
        self.native.execute(f'CREATE TABLE "{self.table}" (local_id INTEGER PRIMARY KEY,server_id INTEGER,'
                            'local_type INTEGER,real_sender_id INTEGER,create_time INTEGER,message_content TEXT)')
        self.store.executescript("""
            CREATE TABLE messages(source,generation,table_name,local_id,server_id,conversation,sender,
                create_time,message_type,content,decode_status,raw_json,fingerprint,deleted,first_seen,updated_at,
                PRIMARY KEY(source,generation,table_name,local_id));
            CREATE TABLE changes(sequence INTEGER PRIMARY KEY AUTOINCREMENT,observed_at,operation,
                source,generation,table_name,local_id,payload_json);
            CREATE TABLE checkpoints(high_id,scan_id);
            INSERT INTO checkpoints VALUES(1,-1);
        """)
        def query(sql, params=()):
            return [dict(r) for r in self.native.execute(sql, params)]
        self.source = SimpleNamespace(generation='g', path='unused', db=SimpleNamespace(execute=query),
                                      conversations={self.table:'peer'}, names={1:'self'})
        self.engine = SyncEngine.__new__(SyncEngine)
        self.engine.store = self.store
        self.engine.batch = 500
        self.enterContext(patch.object(latest, 'fingerprint', return_value='g'))

    def insert(self, ids):
        with self.native:
            self.native.executemany(f'INSERT INTO "{self.table}" VALUES(?,?,1,1,100,?)',
                                    [(i, i + 2**54, str(i)) for i in ids])

    def read(self):
        return latest.read_table(self.engine, 'shard', self.source, self.table, 'peer', 123)

    def test_continue_from_record_not_history_or_current_native_max(self):
        self.insert([1, 1000])
        self.assertEqual(self.read(), (2, False))
        self.insert([999, *range(1001, 1701)])
        self.assertEqual(self.read(), (500, True))
        self.assertEqual(self.store.execute('select max(local_id) from messages').fetchone()[0], 1500)
        self.assertEqual(self.read(), (200, False))
        self.assertEqual(self.read(), (0, False))
        self.assertEqual(self.store.execute('select count(*) from messages').fetchone()[0], 702)
        self.assertEqual(self.store.execute('select count(*) from changes').fetchone()[0], 702)
        self.assertEqual(tuple(self.store.execute('select * from checkpoints').fetchone()), (1, -1))

    def test_frontier_is_table_and_generation_specific(self):
        self.insert([14, 19])
        self.read()
        for key in [('shard','other',self.table), ('other','g',self.table), ('shard','g','other')]:
            self.assertFalse(latest.recent(self.store, key))
        self.assertEqual(latest.recent(self.store, ('shard','g',self.table))[0][0], 19)

    def test_known_tail_revision_but_not_hole(self):
        self.insert([9])
        self.read()
        self.insert([8])
        with self.native:
            self.native.execute(f'UPDATE "{self.table}" SET message_content=? WHERE local_id=9', ('edited',))
        self.assertEqual(self.read(), (1, False))
        self.assertEqual([tuple(r) for r in self.store.execute('select local_id,content from messages')], [(9,'edited')])
        self.assertEqual([r[0] for r in self.store.execute('select operation from changes order by sequence')],
                         ['insert', 'update'])

    def test_identity_reuse_refuses_append(self):
        self.insert([1])
        self.read()
        self.insert([2])
        with self.native:
            self.native.execute(f'UPDATE "{self.table}" SET server_id=7 WHERE local_id=1')
        with self.assertRaisesRegex(ValueError, "identity changed"):
            self.read()
        self.assertEqual(self.store.execute('select count(*) from changes').fetchone()[0], 1)

    def test_generation_replaced_rolls_back_all_rows(self):
        self.insert([1, 2])
        with patch.object(latest,'fingerprint',return_value='other'):
            with self.assertRaisesRegex(ValueError, 'source replaced'):
                self.read()
        self.assertEqual(self.store.execute('select count(*) from messages').fetchone()[0], 0)
        self.assertEqual(self.store.execute('select count(*) from changes').fetchone()[0], 0)

    def test_identityless_row_skipped_not_blocking(self):
        latest.identity_only(self.engine)
        self.insert([1])
        with self.native:
            self.native.execute(f'INSERT INTO "{self.table}" VALUES(2,0,10000,1,100,?)', ('local notice',))
        self.assertEqual(self.read(), (1, False))
        self.assertEqual(self.read(), (0, False))  # re-offered every poll, still skipped
        with self.native:
            self.native.execute(f'UPDATE "{self.table}" SET server_id=99 WHERE local_id=2')
        self.assertEqual(self.read(), (1, False))  # id assigned while still newest: captured
        with self.native:
            self.native.execute(f'INSERT INTO "{self.table}" VALUES(3,0,10000,1,100,?)', ('local notice',))
        self.insert([4])
        self.assertEqual(self.read(), (1, False))
        self.assertEqual([r[0] for r in self.store.execute('select local_id from messages order by 1')], [1, 2, 4])

    def test_previous_same_file_generation_is_the_cursor(self):
        self.insert([1, 2, 3])
        self.read()  # captured under generation 'g'
        self.source.generation = 'h'
        self.enterContext(patch.object(latest, 'fingerprint', return_value='h'))
        self.engine.latest_previous = {'shard': ('g',)}
        self.insert([4])
        with self.native:
            self.native.execute(f'UPDATE "{self.table}" SET message_content=? WHERE local_id=2', ('edited',))
        self.assertEqual(self.read(), (2, False))  # new row 4 and the revised row 2; 1 and 3 not re-read
        self.assertEqual(sorted(tuple(r) for r in self.store.execute(
            "select local_id,content from messages where generation='h'")), [(2, 'edited'), (4, '4')])
        self.engine.latest_previous = {}
        self.assertEqual(self.read(), (0, False))  # cursor now comes from 'h' itself (local_id 4)

    def test_same_file_proof(self):
        import hashlib, tempfile
        with tempfile.NamedTemporaryFile() as f:
            f.write(b'SALT-0123456789ABCDEF-rest'); f.flush()
            st = Path(f.name).stat()
            gen = lambda dev, ino=st.st_ino, header=b'SALT-0123456789A': hashlib.sha256(
                f'{dev}:{ino}:'.encode() + header).hexdigest()
            self.assertTrue(latest.same_file(Path(f.name), gen(0x100000d)))
            self.assertTrue(latest.same_file(Path(f.name), gen(st.st_dev)))
            self.assertFalse(latest.same_file(Path(f.name), gen(0x100000d, ino=st.st_ino + 1)))
            self.assertFalse(latest.same_file(Path(f.name), gen(0x100000d, header=b'OTHER-SALT-01234')))

    def test_scope_refused_before_read(self):
        self.source.conversations[self.table] = 'gh_not_allowed'
        with self.assertRaisesRegex(ValueError, 'latest table scope'):
            latest.read_table(self.engine,'shard',self.source,self.table,'gh_not_allowed',123)

    def test_cli_modes(self):
        for args, expected in [([], 'latest'), (['--include-history'], 'history'),
                               (['--max-polls','2'], 'history'), (['--no-collect'], 'none')]:
            self.assertEqual(sync.collection_mode(sync.ARGS.parse_args(args)), expected)

    def test_two_fresh_latest_polls_and_stopped_status(self):
        state = dict(pid=123, state='running')
        @contextlib.contextmanager
        def session(*args):
            yield self.engine, {}, state
            state.update(state='stopped')

        reports = [dict(last_poll=101+i, catching_up=flag, errors=[], changes_this_poll=1,
                        change_sequence=11+i, sources=1, messages=21+i, scope_deferred_this_poll=0)
                   for i, flag in enumerate([False, True, False, False])]
        cli = Mock(_children={})
        cli.running.return_value = False
        clock = SimpleNamespace(time=lambda:100, monotonic=lambda:0, sleep=lambda _:None)
        with patch.object(latest,'session',session), patch.object(latest,'poll',side_effect=reports), \
             patch.multiple(sync,cli=cli,bound=Mock(),time=clock,stage=Mock(),status=lambda:state,
                            idle_collector=lambda _:True,WORKER=Path('/unused')/'worker.lock',
                            shutil=Mock(disk_usage=lambda _:SimpleNamespace(free=100*1024**3))):
            self.assertEqual(sync.collect_latest(dict(high=10,shards=1,checkpoint='test')), (14, True, 4))


if __name__ == "__main__":
    unittest.main()
