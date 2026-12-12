"""In-memory fixtures only. No keychain, live chat or UI operations."""
import json
from pathlib import Path
import sqlite3
from types import SimpleNamespace
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import unread_media as u

ROOM = '1000001@chatroom'
OTHER = '1000002@chatroom'
SID = 2**54 + 1
T = 1700000000
PHOTO = (ROOM, SID, 3)
VIDEO = (OTHER, SID, 43)
TABLE = 'Msg_' + '1' * 32


class Fixture:
    def __init__(self):
        self.db = sqlite3.connect(':memory:', isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(f"""
          CREATE TABLE SessionTable(username,type,is_hidden,unread_count,unread_first_msg_srv_id);
          CREATE TABLE Name2Id(user_name);
          CREATE TABLE SessionUnreadListTable_1(username_id,server_id,local_id,create_time);
          CREATE TABLE {TABLE}(local_id INTEGER PRIMARY KEY,server_id INTEGER,local_type,create_time,packed_info_data);
        """)

    def group(self, name, ids, count=None, hidden=0, anchor=None):
        n = len(ids) if count is None else count
        self.db.execute('insert into SessionTable values (?,0,?,?,?)',
                        (name, hidden, n, ids[0] if ids and anchor is None else anchor))
        rid = self.db.execute('insert into Name2Id values (?)', (name,)).lastrowid
        self.db.executemany('insert into SessionUnreadListTable_1 values (?,?,?,?)',
                            [(rid, sid, i + 1, T) for i, sid in enumerate(ids)])

    def execute(self, sql, args=()):
        return [dict(r) for r in self.db.execute(sql, args)]


class TestUnread(unittest.TestCase):
    def setUp(self):
        self.s = Fixture()
        self.addCleanup(self.s.db.close)

    def test_only_confirmed_groups(self):
        for name in [ROOM, 'gh_fake', 'notice', 'wxid_person', 'gh_fake@chatroom', '1000001@chatroom.extra']:
            self.s.group(name, [SID])
        self.s.group(OTHER, [SID], hidden=1)
        self.s.db.execute('pragma query_only=ON')
        frozen, _ = u.snapshot(self.s)
        self.assertEqual(frozen, {ROOM: ((SID, 1, T),)})
        self.assertFalse(self.s.db.in_transaction)

    def test_no_guessing_from_counts(self):
        self.s.group(ROOM, [], count=25)
        self.s.group(OTHER, [SID, SID])
        self.s.group('1@chatroom', [SID], anchor=SID+1)
        self.s.group('2@chatroom', [SID], count=2)
        self.s.group('3@chatroom', [0])
        frozen, refused = u.snapshot(self.s)
        self.assertFalse(frozen)
        self.assertEqual(refused['no_list'], 25)
        self.assertEqual(refused['partial_or_ambiguous'], 6)

    def test_exact_join_not_message_text_or_local_id_only(self):
        self.s.db.executemany(f'INSERT INTO {TABLE} VALUES(?,?,?,?,?)', [
            (1, SID, (5 << 32) | 43, T, b'locator'),
            (2, SID+1, 1, T, b'irrelevant'),
            (3, SID+2, 3, T+1, b'time mismatch'),
            (4, SID+4, 3, T, b'wrong id'),
            (5, SID+5, 3, T, b'not approved')])
        ids = [(SID+i, i+1, T) for i in range(4)]
        out = u.defaultdict(set)
        u.collect_types(self.s, TABLE, ids, out)
        self.assertEqual(dict(out), {SID: {(43, b'locator')}, SID+1: {(1, None)}})
        self.assertRaises(ValueError, u.collect_types, self.s, 'unknown', ids, out)

    def test_skip_changed_or_conflicting(self):
        frozen = {ROOM: ((SID,1,T),), OTHER: ((SID,2,T),)}
        found = {ROOM: {SID: {(3,b'a'),(3,b'b')}}, OTHER: {SID: {(3,b'c')}}}
        skipped = u.Counter()
        files = u.bind_targets(None,None,frozen,{ROOM:frozen[ROOM]},found,skipped)
        self.assertFalse(files)
        self.assertEqual(skipped, {'moved':1,'unmatched_or_conflicting':1})

    def test_video_priority_and_preaction_change(self):
        frozen = {ROOM: ((SID,1,T),), OTHER: ((SID,2,T),)}
        before = {PHOTO: ('thumbnail',()), VIDEO: ('not_found',())}
        peers = u.eligible_groups(frozen, frozen, before, before, set(before))
        self.assertEqual(peers, [OTHER,ROOM])
        changed = {**before, PHOTO: ('normal',())}
        self.assertFalse(u.eligible_groups(frozen, {ROOM:frozen[ROOM]}, before, changed, set(before)))
        self.assertEqual(u.eligible_groups(frozen,frozen,before,before,{PHOTO}),[ROOM])

    def test_metadata_is_not_a_playability_check(self):
        account = Path('/offline-test')
        image = account/'msg'/'attach'/'x'
        fake = SimpleNamespace(st_ino=7,st_mode=0o100600,st_size=100,st_dev=1,st_mtime_ns=8)
        with patch.object(Path,'resolve',lambda p,**_:p), patch.object(Path,'stat',return_value=fake):
            with patch.object(Path,'lstat',side_effect=[fake,FileNotFoundError()]):
                self.assertEqual(u.observe(account,[('thumbnail',image),('normal',image)])[0],'thumbnail')
            with patch.object(Path,'lstat',side_effect=FileNotFoundError()):
                self.assertEqual(u.observe(account,[('mp4',image)])[0],'not_found')
            with patch.object(Path,'lstat',side_effect=PermissionError()):
                self.assertEqual(u.observe(account,[('normal',image)])[0],'uncertain')
            self.assertEqual(u.observe(account,[('hd',Path('/outside'))])[0],'uncertain')
            fake.st_size=0
            self.assertEqual(u.observe(account,[('normal',image)])[0],'uncertain')

    def test_no_public_or_unknown_navigation(self):
        with patch.object(u.subprocess, 'run') as app:
            for peers in [['gh_x'],['gh_x@chatroom'],['notifymessage'],[ROOM,ROOM],['微信']]:
                self.assertRaises(ValueError, u.try_one, None, peers)
            self.assertEqual(u.try_one(None,[]), ('no_eligible_group',None))
            app.assert_not_called()

    def test_no_retry_or_assuming_ui_success(self):
        with patch.object(u,'real_pid',return_value=123), patch.object(u.subprocess,'run') as app:
            app.return_value=SimpleNamespace(returncode=0,stdout=b'{"state":"no_list"}')
            self.assertEqual(u.try_one(None,[ROOM],True), ('no_list',None))
            self.assertTrue(json.loads(app.call_args.kwargs['input'])['probe'])
            app.return_value.stdout=b'{"state":"selected","index":5}'
            self.assertEqual(u.try_one(None,[ROOM]), ('unknown_result_no_retry',None))
            app.return_value.stdout=b'{"state":"pressed_unconfirmed","index":0}'
            self.assertEqual(u.try_one(None,[ROOM]), ('pressed_unconfirmed',ROOM))
            app.side_effect=u.subprocess.TimeoutExpired('observer',5)
            self.assertEqual(u.try_one(None,[ROOM]), ('unknown_result_no_retry',None))
            self.assertEqual(app.call_count,4)

    def test_reject_late_candidate_until_stable(self):
        before={PHOTO:('thumbnail',())}
        after={PHOTO:('hd',())}
        with patch.object(u.time,'monotonic',side_effect=[0,0,2]), patch.object(u.time,'sleep'), \
                patch.object(u,'report'),patch.object(u,'sample',return_value=after):
            end,stable=u.watch(None,{},before,2)
        self.assertEqual(end,after)
        self.assertFalse(stable)


if __name__=='__main__':
    unittest.main()
