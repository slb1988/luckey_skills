"""Offline synthetic outbox and media; no WeChat process, keys, service or production writes."""
import csv
import hashlib
import io
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import sync_all as sync
import media_watch as watch
from generation_versions import packed, sha

SID = 2**62 + 217
CLOCK = 1800000000


class WatchTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.out = self.root / 'validation' / 'watch-test'
        self.out.mkdir(parents=True)
        (self.root / 'media').mkdir()
        (self.root / 'collector/work').mkdir(parents=True)
        self.folder = self.root / 'collector/work/media-watch'
        self.cp = dict(last=7, source={'token': {'lineage': 'a'}})
        self.t, self.m = sqlite3.connect(':memory:'), sqlite3.connect(':memory:')
        for db in (self.t, self.m):
            self.addCleanup(db.close)
            db.execute("""CREATE TABLE messages(source,generation,table_name,local_id,server_id,conversation,
                       sender,create_time,message_type,content,decode_status,raw_json,fingerprint,deleted,
                       first_seen,updated_at, PRIMARY KEY(source,generation,table_name,local_id))""")
        self.t.execute('CREATE TABLE production_outbox(job PRIMARY KEY,identity,snapshot_sha,kind,state,receipt)')
        self.m.executescript("""
            CREATE TABLE message_media(source,generation,table_name,local_id,sha256,role,evidence_json,preferred);
            CREATE TABLE media_assets(sha256 PRIMARY KEY,path,format,size,width,height,displayable,validation_json);
            CREATE TABLE voice_links(message_key PRIMARY KEY,link_json);
            CREATE TABLE candidate_media_receipts(job PRIMARY KEY,manifest_sha,token);
        """)

    def enqueue(self, local=1, kind=43, peer='peer', body='<msg><videomsg/></msg>'):
        pk = ['shard', 'v1', 'table', local]
        row = (*pk, SID, peer, 'sender', CLOCK - 60, kind, body, 'ok', '{}', 'd'*64, 0, 0, 0)
        snap = sha(row)
        job = sha([pk, snap, kind])
        self.t.execute('INSERT INTO messages VALUES(' + ','.join('?'*16) + ')', row)
        self.t.execute('INSERT INTO production_outbox VALUES(?,?,?,?,?,NULL)',
                       (job, packed(pk), snap, kind, 'waiting_authorization'))
        return job, row

    def link(self, row, role='video_original', fmt='iso_bmff', disp=True, size=120):
        data = (role + str(size) + str(row[3])).encode()
        h = hashlib.sha256(data).hexdigest()
        path = Path('media') / (h + '.bin')
        (self.root / path).write_bytes(data)
        self.m.execute('INSERT OR IGNORE INTO messages VALUES(' + ','.join('?'*16) + ')', row)
        self.m.execute('INSERT INTO message_media VALUES(?,?,?,?,?,?,?,?)', (*row[:4], h, role, '{}', int(disp)))
        self.m.execute('INSERT INTO media_assets VALUES(?,?,?,?,?,?,?,?)',
                       (h, str(path), fmt, len(data), size, size, int(disp), '{}'))
        return self.root / path

    def commit(self, job):
        token = packed({'job': job})
        self.t.execute("UPDATE production_outbox SET state='mapping_committed',receipt=? WHERE job=?", (token, job))
        self.m.execute('INSERT INTO candidate_media_receipts VALUES(?,?,?)', (job, 'manifest', token))

    def run_once(self, prior=None, reasons=None):
        return watch.reconcile(self.t, self.m, self.root, prior, reasons or {}, CLOCK)

    def refresh(self, path=None):
        return watch.refresh(self.t, self.m, self.root, self.out, self.cp, path)

    def test_delayed_video_and_no_new_messages(self):
        job, row = self.enqueue()
        from image_v2_sync import targets
        gaps, changes, _ = self.run_once()
        self.assertEqual(changes, [])
        self.assertEqual(targets(self.t, 'pending'), [(*row[:4], row[5], SID)])
        self.assertTrue(gaps[job]['retry'])
        self.assertEqual(gaps[job]['sid'], str(SID))
        self.assertEqual(self.run_once(gaps)[0], gaps)
        self.assertEqual(len(targets(self.t, 'pending')), 1)
        self.link(row)
        self.assertEqual(self.run_once(gaps)[0][job]['issue'], 'unverified')
        self.commit(job)
        cleared, changes, _ = self.run_once(gaps)
        self.assertFalse(cleared)
        self.assertEqual(targets(self.t, 'pending'), [])
        self.assertEqual(changes, [('recovered', gaps[job])])
        self.assertEqual(self.run_once(cleared)[1], [])

    def test_same_server_id_in_two_chats_does_not_clear_both(self):
        a, row = self.enqueue()
        initial, _, _ = self.run_once()
        b, _ = self.enqueue(local=2, peer='other')
        self.link(row)
        self.commit(a)
        gaps, changes, _ = self.run_once(initial)
        self.assertEqual(set(gaps), {b})
        self.assertCountEqual([(k, v['peer']) for k, v in changes], [('new', 'other'), ('recovered', 'peer')])

    def test_lost_outbox_job_never_counts_as_recovery(self):
        job, _ = self.enqueue()
        prior, _, _ = self.run_once()
        self.t.execute('DELETE FROM production_outbox')
        gaps, changes, _ = self.run_once(prior)
        self.assertEqual(gaps[job]['issue'], 'absent')
        self.assertFalse(gaps[job]['retry'])
        self.assertEqual(changes[0][0], 'changed')

    def test_file_readback_and_both_receipts_required(self):
        job, row = self.enqueue()
        prior, _, _ = self.run_once()
        path = self.link(row)
        self.commit(job)
        original = path.read_bytes()
        path.write_bytes(b'x' * len(original))
        self.assertEqual(self.run_once(prior)[0][job]['issue'], 'unverified')
        path.unlink()
        self.assertIn(job, self.run_once(prior)[0])
        path.write_bytes(original)
        self.m.execute("UPDATE candidate_media_receipts SET token='{}'")
        self.assertIn(job, self.run_once(prior)[0])

    def test_thumbnail_and_equal_pixel_alternative_are_not_full_size(self):
        job, row = self.enqueue(kind=3)
        self.link(row, 'thumbnail', 'jpeg')
        self.commit(job)
        gaps, _, _ = self.run_once()
        self.assertFalse(gaps[job]['retry'])
        self.link(row, 'full_file', 'jpeg')
        self.assertEqual(self.run_once(gaps)[0][job]['issue'], 'thumbnail')
        self.link(row, 'hd_variant', 'jpeg', size=1200)
        self.assertEqual(self.run_once(gaps)[0], {})

    def test_unplayable_and_ordinary_video_are_distinct(self):
        job, row = self.enqueue(body='<msg><videomsg rawlength="9999"/></msg>')
        self.link(row, disp=False)
        self.commit(job)
        self.assertEqual(self.run_once()[0][job]['issue'], 'unplayable')
        self.link(row, 'video_compatible')
        self.assertEqual(self.run_once()[0][job]['issue'], 'raw_video')

    def test_displayable_but_nonpreferred_video_is_not_auto_repaired(self):
        job, row = self.enqueue()
        self.link(row)
        self.m.execute('UPDATE message_media SET preferred=0')
        gaps, _, _ = self.run_once()
        self.assertEqual(gaps[job]['issue'], 'unplayable')
        self.assertFalse(gaps[job]['retry'])

    def test_file_subtype_and_unsupported_jobs(self):
        file_job, row = self.enqueue(kind=(6 << 32) | 49)
        unknown, _ = self.enqueue(local=2, kind=62)
        self.link(row, 'attachment_original', 'attachment', False)
        gaps, _, counters = self.run_once()
        self.assertNotIn(file_job, gaps)
        self.assertEqual(counters['linked_waiting'], 1)
        self.assertEqual(gaps[unknown]['issue'], 'unsupported')
        self.assertFalse(gaps[unknown]['retry'])

    def test_voice_pair_with_incorrect_mapping_not_accepted(self):
        job, row = self.enqueue(kind=34)
        self.link(row, 'voice_original', 'silk', False)
        self.link(row, 'voice_exact', 'wav')
        self.commit(job)
        self.m.execute('INSERT INTO voice_links VALUES(?,?)', (packed(row[:4]), '{}'))
        self.assertEqual(self.run_once()[0][job]['issue'], 'voice_pair')

    def test_legacy_voice_key_and_duplicate_semantic_key(self):
        from importer import voice_link
        job, row = self.enqueue(kind=34)
        original = self.link(row, 'voice_original', 'silk', False)
        wav = self.link(row, 'voice_exact', 'wav')
        self.commit(job)
        assets = [dict(role='voice_original', sha256=original.stem), dict(role='voice_exact', sha256=wav.stem)]
        link = packed(voice_link(row, dict(chat_name_id=7, assets=assets)))
        self.m.execute('INSERT INTO voice_links VALUES(?,?)', (json.dumps(list(map(str,row[:4]))), link))
        self.assertNotIn(job, self.run_once()[0])
        self.m.execute('INSERT INTO voice_links VALUES(?,?)', (packed(row[:4]), link))
        self.assertEqual(self.run_once()[0][job]['issue'], 'voice_pair')

    def test_snapshot_reuse_does_not_match_other_content(self):
        job, row = self.enqueue()
        gaps, _, _ = self.run_once()
        self.link(row)
        self.commit(job)
        for db in [self.t, self.m]:
            db.execute("UPDATE messages SET content='updated'")
        self.assertIn(job, self.run_once(gaps)[0])

    def test_skipped_notes_are_not_resolution_and_ids_are_not_numbers(self):
        job, row = self.enqueue(peer='=FORMULA')
        path = self.out / 'skipped.jsonl'
        item = dict(pk=list(row[:4]), reason='no_proven_variant', notes=['video.mp4:size_differs'])
        path.write_text(packed(item) + '\n')
        report = self.refresh(path)
        self.assertTrue(report['baseline'])
        self.assertEqual(report['deletion'], 'blocked')
        self.assertEqual(report['new'], {})
        self.assertNotIn('FORMULA', packed(report))
        with (self.folder / '待补明细.csv').open(encoding='utf-8-sig') as f:
            entry, = csv.DictReader(f)
        self.assertEqual(entry['会话ID'], "'=FORMULA")
        self.assertEqual(entry['消息ID'], "'" + str(SID))
        self.assertEqual(entry['最近记录'], watch.NOTES['size'])
        path.write_text('')
        self.assertEqual(self.refresh(path)['unresolved'], 1)
        self.link(row)
        self.commit(job)
        self.assertEqual(self.refresh(path)['recovered'], {'视频': 1})
        self.assertEqual(self.refresh()['deletion'], 'not_certified')

    def test_corrupt_or_regressing_watch_does_not_replace_state(self):
        self.enqueue()
        self.refresh()
        path = self.folder / 'state.json'
        before = path.read_bytes()
        self.cp['last'] -= 1
        with self.assertRaises(ValueError):
            self.refresh()
        self.assertEqual(path.read_bytes(), before)
        self.cp['last'] += 1
        state = json.loads(before)
        state['gaps'].clear()
        path.write_text(packed(state))
        with self.assertRaises(ValueError):
            self.refresh()

    def test_identity_skip_and_recheck_without_attempt_do_not_claim_retry(self):
        job, row = self.enqueue()
        path = self.out / 'skipped.jsonl'
        path.write_text(packed(dict(pk=list(row[:4]), reason='identity:ambiguous')) + '\n')
        report = self.refresh(path)
        self.assertEqual(report['outside_retry'], 1)
        self.assertEqual(report['by_issue'], {'identity': 1})
        self.assertEqual(self.refresh()['retry'], 0)

    def test_notes_must_belong_to_current_pending_plan(self):
        folder = self.out.parent / 'sync-example-media-abc'
        folder.mkdir()
        raw = packed(dict(scope='pending', root=str(self.root), count=1, head=7))
        (folder/'plan.json').write_text(raw)
        (folder/'skipped.jsonl').write_text('')
        head = dict(plan=hashlib.sha256(raw.encode()).hexdigest())
        self.assertEqual(watch.bound_notes(self.root, folder.name, self.cp, head), folder/'skipped.jsonl')
        for name, token in [(folder.name, {'plan':'stale'}), ('../' + folder.name, head)]:
            with self.assertRaises(ValueError):
                watch.bound_notes(self.root, name, self.cp, token)
        self.cp['last'] += 1
        with self.assertRaises(ValueError):
            watch.bound_notes(self.root, folder.name, self.cp, head)
        with patch('sys.stderr', io.StringIO()), self.assertRaises(SystemExit):
            sync.ARGS.parse_args(['--watch-only', ''])

    def test_no_change_run_still_checks_media_before_page_checks(self):
        args = sync.ARGS.parse_args(['--no-collect'])
        out = self.out.parent / 'sync-test'
        out.mkdir()
        pre = dict(high=2, checkpoint='version', media_head='same', summary=dict(messages=1))
        events = []
        def watch_only(high, skipped):
            events.append(('watch', high, skipped.name))
            return {'deletion': 'blocked'}
        def checks():
            events.append('checks')
            return {}
        from contextlib import nullcontext
        with patch.multiple(sync, OUT=out, ROOT=self.root, A=args, stage=Mock(), resume_media=Mock(return_value=None),
                            publish=Mock(return_value=(dict(events=0,pages=0,changed=False), [])),
                            preflight=Mock(return_value=pre), brief=Mock(return_value={}),
                            ro=Mock(), held_locks=Mock(return_value=nullcontext()), check_idle=Mock(), check_scope=Mock(),
                            target_token=Mock(return_value={'checkpoint':'version'}), token=Mock(return_value={'high':2}),
                            run_media=Mock(return_value={'evidence':'validation/media-test'}),
                            media_watch=watch_only, run_checks=checks), patch('sys.stdout', io.StringIO()):
            sync.main()
        self.assertEqual(events, [('watch', 2, 'skipped.jsonl'), 'checks'])
        self.assertEqual(json.loads((out/'result.json').read_text())['media_watch']['deletion'], 'blocked')

    def test_watch_only_never_launches_collection(self):
        args = sync.ARGS.parse_args(['--watch-only'])
        with patch.multiple(sync, OUT=self.out, ROOT=self.root, A=args, stage=Mock(),
                            media_watch=Mock(return_value={'deletion':'blocked'}), publish=Mock(),
                            resume_media=Mock(), collect_latest=Mock(), run_media=Mock()), patch('sys.stdout', io.StringIO()):
            sync.main()
            for method in [sync.resume_media, sync.publish, sync.collect_latest, sync.run_media]:
                method.assert_not_called()
        self.assertEqual(json.loads((self.out / 'result.json').read_text())['state'], 'inventory_only')

    def test_bad_media_verify_count_blocks_next_stage(self):
        outputs = [(0, dict(state='planned',items=1)), (0, dict(state='committed')),
                   (0, dict(state='verified',total=1,committed=0))]
        with patch.multiple(sync, A=sync.ARGS.parse_args([]), ROOT=self.root, OUT=self.out,
                            tool=Mock(side_effect=outputs)), self.assertRaises(ValueError):
            sync.run_media()


if __name__ == '__main__':
    unittest.main()
