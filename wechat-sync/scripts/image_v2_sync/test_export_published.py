"""Synthetic published archive only. No production DB, real chat or network."""
from contextlib import contextmanager, ExitStack, closing
from dataclasses import replace
import hashlib
import io
import json
import os
from pathlib import Path
import sqlite3
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import wave
import zlib

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import export_published as cli
from published_export.archive import Snapshot, COLS, PK
from published_export.assets import voice_proof
from published_export.bundle import export, verify
from published_export.common import Refused, encode
from published_export.content import project
from published_export.selection import Options, scan

ID = 2**54 + 123
GROUP = "synthetic@chatroom"
OPTIONS = Options((GROUP,))
LINKED = replace(OPTIONS, linked=True)
SHA = lambda data: hashlib.sha256(data).hexdigest()


def app(kind, body):
    return "<msg><appmsg><type>%s</type>%s</appmsg></msg>" % (kind, body)


def quote(sid):
    return app(57, "<title>my reply</title><refermsg><svrid>%s</svrid><content>FORBIDDEN</content>"
               "<displayname>not in scope</displayname></refermsg>" % sid)


def records(count):
    items = "".join('<dataitem datatype="1"><datadesc>nested %s</datadesc></dataitem>' % i for i in range(count))
    return app(19, "<title>合并记录</title><recorditem><![CDATA[<recordinfo><datalist>%s"
               "</datalist></recordinfo>]]></recorditem>" % items)


def png(n):
    def part(k, b):
        return struct.pack(">I", len(b)) + k + b + struct.pack(">I", zlib.crc32(k + b) & 0xffffffff)
    return (b"\x89PNG\r\n\x1a\n" + part(b"IHDR", struct.pack(">IIBBBBB", n, n, 8, 2, 0, 0, 0))
            + part(b"IDAT", zlib.compress((b"\0" + b"\x20\x70\x50" * n) * n)) + part(b"IEND", b""))


def validate(row):
    if SHA(row[11].encode()) != row[12]:
        raise Refused("fingerprint")


class TestPublished(unittest.TestCase):
    def setUp(self):
        old = os.umask(0o077)
        self.addCleanup(os.umask, old)
        tmp = tempfile.TemporaryDirectory(dir=os.environ["TEST_OUTPUT"])
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        (self.root / "collector/work/tmp").mkdir(parents=True)
        (self.root / "media").mkdir()
        self.db = db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.row_factory = sqlite3.Row
        db.execute("CREATE TABLE messages(" + ",".join(COLS) + ",PRIMARY KEY(" + ",".join(PK) + "))")
        db.executescript("""
            CREATE VIEW current_messages AS SELECT *, 'Test Member' AS sender_name FROM messages WHERE deleted=0;
            CREATE TABLE conversation_summary(conversation,conversation_name);
            ATTACH DATABASE ':memory:' AS legacy;
            CREATE TABLE legacy.messages AS SELECT * FROM messages;
            CREATE TABLE legacy.message_media(source,generation,table_name,local_id,sha256,role,preferred);
            CREATE TABLE legacy.media_assets(sha256 PRIMARY KEY,path,size,format,displayable,width,height);
            CREATE TABLE legacy.voice_links(message_key,link_json);
        """)
        db.executemany("INSERT INTO conversation_summary VALUES(?,?)",
                       [(GROUP, "Test <Group>"), ("other", "Other"), ("excluded", "No")])
        self.snapshot = Snapshot(db, self.root, "fixture", "me", lambda p: p == "excluded",
                                 validate, lambda *_: [], frozenset())

    @contextmanager
    def open_snapshot(self, linked):
        self.db.execute("PRAGMA query_only=ON")
        try:
            yield self.snapshot
        finally:
            self.db.execute("PRAGMA query_only=OFF")

    def put(self, n, kind=1, body="text", peer=GROUP, sender="friend", stamp=100, sid=None):
        raw = encode(dict(local_id=n, server_id=sid or ID + n, local_type=kind, create_time=stamp,
                          message_content=body, private="RAW-NEVER-EXPORT", download_status=0))
        vals = ("source", "generation", "table_" + peer, n, sid or ID + n, peer, sender, stamp, kind,
                body, "text", raw, SHA(raw.encode()), 0, 1., 1.)
        self.db.execute("INSERT INTO messages VALUES(" + ",".join("?" for _ in vals) + ")", vals)
        return dict(zip(COLS, vals))

    def asset(self, row, role, fmt, data, display=1, n=0):
        h = SHA(data)
        name = "media/" + h + ".test"
        (self.root / name).write_bytes(data)
        key = tuple(row[k] for k in PK)
        self.db.execute("INSERT INTO legacy.messages SELECT * FROM messages WHERE local_id=? AND "
                        "conversation=? AND NOT EXISTS(SELECT 1 FROM legacy.messages WHERE local_id=? AND conversation=?)",
                        (key[-1], row["conversation"]) * 2)
        if not self.db.execute("SELECT 1 FROM legacy.media_assets WHERE sha256=?", (h,)).fetchone():
            self.db.execute("INSERT INTO legacy.media_assets VALUES (?,?,?,?,?,?,?)", (h, name, len(data), fmt, display, n, n))
        self.db.execute("INSERT INTO legacy.message_media VALUES(?,?,?,?,?,?,1)", (*key, h, role))
        return h

    def voice(self, row):
        audio = io.BytesIO()
        with wave.open(audio, "wb") as w:
            w.setparams((1, 2, 8000, 8000, "NONE", ""))
            w.writeframes(b"\0\0" * 8000)
        wav = self.asset(row, "voice_exact", "wav", audio.getvalue())
        raw = self.asset(row, "voice_original", "silk", b"synthetic", 0)
        identity = {k: row[k] for k in (*PK, "sender", "conversation", "server_id", "fingerprint", "create_time")}
        link = dict(message=identity, sha256=wav, source_sha256=raw, evidence=dict(
            snapshot_identity=identity, conversation=GROUP, method="VoiceInfo_chat_name_id_svr_id_and_silk_sha256",
            svr_id=str(row["server_id"]), chat_name_id=1, source_sha256=raw, wav_sha256=wav))
        self.db.execute("INSERT INTO legacy.voice_links VALUES(?,?)", (encode([row[k] for k in PK]), encode(link)))
        return link

    def make(self, options=OPTIONS):
        summary = scan(self.snapshot, options).summary
        self.assertNotIn("RAW-NEVER-EXPORT", encode(summary))
        result = export(self.root, options, summary["plan_sha256"], self.open_snapshot)
        path = Path(result["path"])
        self.assertEqual(verify(path, path.stat().st_dev, result["manifest_sha256"])["messages"], summary["messages"])
        return path

    def read_rows(self, path, chat="c1"):
        return [json.loads(line) for line in (path / (chat + ".jsonl")).read_text().splitlines()]

    def test_refuse_empty_unknown_excluded_and_repeated(self):
        for peers in [(), ("",), (GROUP, "unknown"), ("excluded",), (GROUP, GROUP)]:
            with self.assertRaises(Refused):
                scan(self.snapshot, Options(peers))
        self.put(1)
        self.assertRaises(Refused, self.make, replace(OPTIONS, query="absent"))
        self.assertFalse((self.root / "exports").exists())

    def test_filters_time_order_and_large_reference_ids(self):
        self.put(2, (57 << 32) | 49, quote(ID + 1))
        self.put(1, body="friend:\r\nMixed CASE")
        self.put(1, peer="other", body="FORBIDDEN")
        self.put(3, body="FORBIDDEN", stamp=101)
        self.put(4, body="FORBIDDEN", sender="me")
        opt = replace(OPTIONS, since=100, until=101, sender="friend")
        folder = self.make(opt)
        rows = self.read_rows(folder)
        self.assertEqual([r["text"] for r in rows], ["Mixed CASE", "my reply"])
        self.assertEqual(rows[1]["reply"], "m1")
        self.assertEqual(scan(self.snapshot, replace(opt, query="mixed")).summary["messages"], 1)
        self.assertEqual(scan(self.snapshot, replace(opt, query="FORBIDDEN")).summary["messages"], 0)
        for f in folder.iterdir():
            data = f.read_bytes()
            for forbidden in (b"FORBIDDEN", b"RAW-NEVER-EXPORT", GROUP.encode(), str(ID+1).encode()):
                self.assertNotIn(forbidden, data)
        only = self.make(replace(opt, base=49, subtype=57))
        self.assertIsNone(self.read_rows(only)[0]["reply"])

    def test_duplicate_reference_and_same_id_in_other_chat(self):
        self.put(1)
        self.put(2, sid=ID+1)
        self.put(3, 49, quote(ID+1))
        self.put(1, peer="other")
        self.put(2, 49, quote(ID+1), peer="other")
        path = self.make(Options((GROUP, "other")))
        self.assertIsNone(self.read_rows(path)[2]["reply"])
        self.assertEqual(self.read_rows(path, "c2")[1]["reply"], "m1")

    def test_bounded_nested_and_long_description(self):
        self.put(1, 49, records(101))
        self.put(2, 49, app(5, "<des>" + "甲"*16001 + "</des><url>https://example.test/doc?token=PRIVATE</url>"))
        self.put(3, 49, "<!DOCTYPE test><msg/>")
        self.put(4, 49, app(19, "<recorditem><recordinfo><datalist><dataitem datatype='17'><recordxml>"
                 "<recordinfo><datalist><dataitem datatype='8'><datatitle>附件</datatitle></dataitem>"
                 "</datalist></recordinfo></recordxml></dataitem></datalist></recordinfo></recorditem>"))
        folder = self.make()
        rows = self.read_rows(folder)
        self.assertEqual(len(rows[0]["children"]), 101)
        self.assertIn("nested 100", (folder / "c1-m1.html").read_text())
        self.assertIn("甲"*16001, rows[1]["text"])
        self.assertNotIn("PRIVATE", rows[1]["text"])
        self.assertIn("dtd_or_entity_forbidden", rows[2]["warnings"])
        self.assertEqual(rows[3]["children"][0]["children"][0]["media_status"], "skipped")
        self.assertNotIn("children", self.read_rows(self.make(replace(OPTIONS, expand=False)))[0])

    def test_more_types_no_private_fields(self):
        cases = [(42, '<msg nickname="Card"/>', "名片", "Card"),
                 (42, '<msg><nickname>Card</nickname></msg>', "名片", "Card"),
                 (48, '<msg><location x="70" label="Place"/></msg>', "位置", "Place"),
                 (47, '<msg><gameext type="2" content="7"/></msg>', "表情", "骰子：4 点"),
                 (49, app(87, "<title>A</title>"), "群公告", "A"),
                 (49, app(62, "<finderFeed><desc>video</desc></finderFeed>"), "视频号", "video"),
                 (49, app(62, "<pat/><title>pat</title>"), "拍一拍", "pat"),
                 (49, app(44, "<title>unknown</title>"), "未识别卡片", "unknown")]
        for i, (kind, body, name, text) in enumerate(cases):
            row = project(self.put(i, kind, body))
            self.assertEqual((row["kind"], row["text"]), (name, text))

    def test_nested_filter_and_system_quotes(self):
        self.put(1, 10002, "FORBIDDEN")
        self.put(2, 49, quote(ID + 1))
        self.put(3, 49, app(62, "<pat/><title>FORBIDDEN</title>"))
        self.put(4, 49, app(19, '<recorditem><datalist><dataitem datatype="10000">'
                 '<datadesc>FORBIDDEN</datadesc></dataitem></datalist></recorditem>'))
        path = self.make(replace(OPTIONS, exclude_system=True))
        self.assertNotIn("FORBIDDEN", (path / "c1.jsonl").read_text())
        self.assertEqual(len(self.read_rows(path)), 2)

    def test_markdown_javascript_and_odd_separators(self):
        attack = "</script><img onerror='bad()'>![[embed]]\u2028\u0085\n# title"
        self.put(1, body=attack)
        path = self.make()
        self.assertEqual(self.read_rows(path)[0]["text"], attack)
        self.assertNotIn("![[", (path / "c1.md").read_text())
        self.assertNotIn("<img", (path / "c1.md").read_text())
        self.assertNotIn("</script>", (path / "c1-1.js").read_text())

    def test_record_budget_is_explicit_and_hint_is_not_a_child(self):
        row = self.put(1, 49, records(4))
        with patch("published_export.content.MAX_ITEMS", 3):
            out = project(row)
            self.assertEqual(len(out["children"]), 3)
            self.assertIn("record_limit:read=3,total=4", out["warnings"])

    def test_no_media_operations_if_skipped(self):
        self.put(1, 3)
        with patch("published_export.assets.exact_assets", side_effect=AssertionError):
            for options in (OPTIONS, replace(LINKED, skip=("image",))):
                self.assertEqual(self.read_rows(self.make(options))[0]["media"]["status"], "skipped")

    def test_images_download_only_files_video_and_dedup(self):
        for i in range(1, 3):
            row = self.put(i, 3)
            self.asset(row, "thumbnail", "png", png(2), n=2)
            self.asset(row, "hd_variant", "png", png(8), n=8)
        self.asset(self.put(3, 49, app(6, "<title>file</title>")), "attachment_original", "attachment", b"file", 0)
        self.asset(self.put(4, 62), "cover", "png", png(4), n=4)
        self.asset(self.put(5, 43), "video_original", "iso_bmff", b"raw", 0)
        self.put(6, 47)
        folder = self.make(LINKED)
        rows = self.read_rows(folder)
        self.assertEqual([r["media"]["status"] for r in rows], ["available"]*3 + ["cover_only", "not_playable", "unlinked"])
        self.assertEqual(len(list((folder / "assets").iterdir())), 3)
        self.assertEqual(rows[0]["media"]["files"][0]["sha256"], SHA(png(8)))
        self.assertEqual(rows[2]["media"]["files"][0]["role"], "attachment_original")
        self.assertEqual((folder / "manifest.json").read_bytes(), (self.make(LINKED) / "manifest.json").read_bytes())

    def test_exact_voice_and_authorized_revision_only(self):
        row = self.put(1, 34, "中文语音")
        link = self.voice(row)
        self.assertEqual(len(self.read_rows(self.make(LINKED))[0]["media"]["files"]), 1)
        raw = encode(dict(json.loads(row["raw_json"]), download_status=1))
        revised = dict(row, raw_json=raw, fingerprint=SHA(raw.encode()))
        self.db.execute("UPDATE messages SET raw_json=?,fingerprint=?", (raw, revised["fingerprint"]))
        self.assertEqual(scan(self.snapshot, LINKED).summary["assets"], 0)
        self.snapshot.voice_revisions = frozenset([(voice_proof(row), voice_proof(revised), voice_proof(link))])
        self.assertEqual(scan(self.snapshot, replace(LINKED, originals=True)).summary["assets"], 2)
        self.db.execute("INSERT INTO legacy.voice_links SELECT * FROM legacy.voice_links")
        self.assertRaises(Refused, scan, self.snapshot, LINKED)

    def test_mismatch_symlink_tamper_and_cancel(self):
        h = self.asset(self.put(1, 3), "thumbnail", "png", png(3), n=3)
        folder = self.make(LINKED)
        (folder / "c1.md").write_text("tamper")
        self.assertRaises(Refused, verify, folder, folder.stat().st_dev)
        orig = self.root / "media" / (h + ".test")
        orig.write_bytes(b"x" * orig.stat().st_size)
        self.assertRaises(Refused, self.make, LINKED)
        orig.unlink()
        orig.symlink_to(folder / "assets" / (h + ".png"))
        self.assertRaises(Refused, self.make, LINKED)
        with patch("published_export.bundle.render", side_effect=KeyboardInterrupt):
            self.assertRaises(KeyboardInterrupt, self.make)
        self.assertEqual(list((self.root / "collector/work/tmp").iterdir()), [])
        self.assertEqual(list((self.root / "exports").iterdir()), [folder])

    def test_spool_corruption_fails_before_publication(self):
        self.put(1)
        from published_export.render import render
        def tamper(folder, spool, selection):
            path = spool / "c1"
            path.write_bytes(path.read_bytes().replace(b'"text":"text"', b'"text":"fake"'))
            render(folder, spool, selection)
        with patch("published_export.bundle.render", side_effect=tamper):
            self.assertRaisesRegex(Refused, "冻结选区", self.make)
        self.assertFalse((self.root / "exports").exists())

    def test_insufficient_space_and_stale_plan(self):
        self.put(1)
        expected = scan(self.snapshot, OPTIONS).summary["plan_sha256"]
        self.put(2)
        self.assertRaises(Refused, export, self.root, OPTIONS, expected, self.open_snapshot)
        with patch("published_export.selection.shutil.disk_usage") as usage:
            usage.return_value.free = 3
            self.assertRaises(Refused, self.make)
        self.assertFalse((self.root / "exports").exists())

    def test_cli_time_and_formats(self):
        args, options = cli.arguments(["--conversation", GROUP, "--since", "1970-01-01T00:01:40+00:00",
                                       "--format", "md"])
        self.assertEqual((args.action, options.since, options.expand), ("plan", 100, False))
        self.put(1)
        path = self.make(options)
        self.assertEqual(sorted(f.name for f in path.iterdir()), ["c1.md", "manifest.json", "resource-report.jsonl"])
        self.assertRaises(Refused, cli.arguments, ["verify", "--job", "../media"])
        self.assertRaises(Refused, cli.arguments, ["export", "--conversation", GROUP])

    @unittest.skipUnless(os.environ.get("CHECK_ARCHIVE_ADAPTER") == "1", "local read-only adapter test")
    def test_witnessed_synthetic_adapter(self):
        # Only the production code is imported. Every DB, lock and ledger below is a fixture.
        from published_export import archive
        sys.path.insert(0, str(archive.production_root()))
        import production_fast_core as core
        import production_deploy as deploy
        import media_lifecycle
        import archive_scope
        db = self.db
        self.asset(self.put(1, 3, "合成图片"), "thumbnail", "png", png(3), n=3)
        data = self.root / "data"
        runtime = self.root / "runtime"
        ledgers = self.root / "witness"
        backend = self.root / "backend"
        for d in (data, runtime, ledgers, backend):
            d.mkdir()
        (backend / "all_server.py").write_text("base.SELF_ID = 'me'\nAPPROVED_REVISIONS = frozenset(())\n")
        worker = self.root / "worker.lock"
        worker.touch()
        (runtime / "update.lock").touch()
        marker = runtime / "fast-active.json"
        marker.write_text('{"protocol":2}')
        (ledgers / "lifecycle.json").write_text(marker.read_text())
        target, media = data / "all-current-messages.sqlite3", data / "chat.sqlite"
        db.execute("CREATE TABLE production_checkpoint(id,value)")
        db.execute("CREATE TABLE production_batches(serial,receipt)")
        db.execute("CREATE TABLE legacy.candidate_media_receipts(token)")
        token = dict(serial=1, nonce="nonce", lineage="fixture")
        db.execute("INSERT INTO legacy.candidate_media_receipts VALUES(?)", (encode(token),))
        db.commit()
        with closing(sqlite3.connect(media)) as m:
            db.backup(m, name="legacy")
            cp = dict(archive_scope=archive_scope.SCOPE_SHA, media_token=token,
                      target_schema=core.digest(core.schema(db)), media_schema=core.digest(core.schema(m)),
                      media_release=dict(pins={"mock":"pin"}, enabled=True))
        receipt = dict(token, checkpoint=core.digest(cp))
        db.execute("INSERT INTO production_checkpoint VALUES(1,?)", (encode(cp),))
        db.execute("INSERT INTO production_batches VALUES(1,?)", (encode(receipt),))
        db.commit()
        with closing(sqlite3.connect(target)) as t:
            db.backup(t)
        for name, value in (("media",token), ("publish",receipt)):
            ledger = core.Ledger(ledgers / (name + ".ledger"))
            ledger.create("fixture")
            ledger.append("PREPARE", serial=1, nonce="nonce", prior=None)
            ledger.append("COMMIT", serial=1, nonce="nonce", token=value)
        before = [SHA(p.read_bytes()) for p in (target, media)]
        with ExitStack() as stack:
            stack.enter_context(patch.object(archive, "production_root", return_value=self.root))
            stack.enter_context(patch.object(cli, "production_root", return_value=self.root))
            stack.enter_context(patch.multiple(deploy, TARGET=target, MEDIA=media, LEDGERS=ledgers, WORKER=worker))
            stack.enter_context(patch.object(core, "release_root", side_effect=lambda p:self.assertEqual(p, self.root)))
            stack.enter_context(patch.object(media_lifecycle, "pins", return_value={"mock":"pin"}))
            original_ro = core.ro
            def isolated_read(path):
                self.assertIn(path, (target, media))
                return original_ro(path)
            stack.enter_context(patch.object(core, "ro", side_effect=isolated_read))
            flags = ["--conversation", GROUP, "--media", "linked"]
            result = cli.run(["plan", *flags])
            self.assertEqual(result["assets"], 1)
            created = cli.run(["export", *flags, "--expect", result["plan_sha256"]])
            checked = cli.run(["verify", "--job", created["job"], "--expect", created["manifest_sha256"]])
            self.assertEqual(checked["messages"], 1)
            with core.held_locks([worker]):
                self.assertRaises(BlockingIOError, cli.run, flags)
            marker.write_text("{}")
            self.assertRaises(Refused, cli.run, flags)
        self.assertEqual(before, [SHA(p.read_bytes()) for p in (target, media)])

    @unittest.skipUnless(os.environ.get("CHECK_OFFLINE_BROWSER") == "1", "opt-in synthetic Chrome check")
    def test_disconnected_browser(self):
        self.put(1, body="First <img src='https://example.test/leak'>")
        self.asset(self.put(2, 3), "hd_variant", "png", png(8), n=8)
        self.voice(self.put(3, 34))
        self.put(4, 49, records(101))
        self.put(5, 49, quote(ID + 1))
        self.asset(self.put(6, 49, app(6, "<title>file.txt</title><appattach><fileext>txt</fileext></appattach>")), "attachment_original", "attachment", b"file", 0)
        video = self.root / "synthetic.mp4"
        subprocess.run(["/opt/homebrew/bin/ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i",
                        "color=c=green:s=32x32:r=12:d=1", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(video)],
                       check=True, timeout=15)
        self.asset(self.put(7, 43), "video_compatible", "iso_bmff", video.read_bytes())
        with patch("published_export.render.MAX_ROWS", 4):
            folder = self.make(LINKED)
        moved = self.root / "moved archive #1"
        folder.rename(moved)
        subprocess.run(["node", str(HERE / "test_export_page.cjs"), str(moved)], check=True, timeout=45)


if __name__ == "__main__":
    unittest.main()
