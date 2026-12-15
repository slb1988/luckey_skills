"""Synthetic imports from explicit picks. Does not touch a WeChat account or remote service."""
from contextlib import closing
from dataclasses import asdict
import io
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import prepare_stickers as cli
from collection_export import site, source
from published_export.common import Refused, encode, strict
from test_export_collections import animation, md5, sha, FAVORITES, SNS, OWNER, post


def png(n):
    from PIL import Image
    stream = io.BytesIO()
    Image.new("RGB", (9, 7), (n >> 8, n % 256, 72)).save(stream, "PNG")
    return stream.getvalue()


class StickerTests(unittest.TestCase):
    def setUp(self):
        old = os.umask(0o077)
        self.addCleanup(os.umask, old)
        work = tempfile.TemporaryDirectory(dir=os.environ["TEST_OUTPUT"])
        self.addCleanup(work.cleanup)
        base = Path(work.name).resolve()
        self.root = base / "service"
        self.backup = base / "backup"
        self.request = self.root / "validation/test/collection-request.json"
        self.inputs = base / "manual picks/sticker-files.json"
        for path in (self.root / "collector/work/tmp", self.request.parent, self.inputs.parent,
                     self.root / "backend", self.backup / "emoticon"):
            path.mkdir(parents=True)
        (self.root / "backend/all_server.py").write_text("base.SELF_ID='fixture-user'\nAPPROVED_REVISIONS=frozenset(())\n")
        binding = patch.object(cli, "production_root", return_value=self.root)
        binding.start()
        self.addCleanup(binding.stop)
        self.path = self.backup / "emoticon/emoticon.db"
        self.flags = ["--request", str(self.request), "--inputs", str(self.inputs)]

    def seed(self, loose, albums):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.executescript("""
                CREATE TABLE kFavEmoticonOrderTable(md5 TEXT);
                CREATE TABLE kStoreEmoticonPackageTable(package_id_ TEXT, package_name_ TEXT, remove_time_ INTEGER);
                CREATE TABLE kStoreEmoticonFilesTable(package_id_ TEXT, md5_ TEXT, sort_order_ INTEGER,
                    emoticon_offset_ INTEGER, emoticon_size_ INTEGER, thumb_offset_ INTEGER, thumb_size_ INTEGER);
            """)
            for data in loose:
                db.execute("INSERT INTO kFavEmoticonOrderTable VALUES(?)", (md5(data),))
            for label, contents in albums.items():
                db.execute("INSERT INTO kStoreEmoticonPackageTable VALUES(?,?,0)", (label, label))
                offset = 0
                for order, body in enumerate(contents):
                    db.execute("INSERT INTO kStoreEmoticonFilesTable VALUES(?,?,?,?,?,0,1)",
                               (label, md5(body), order, offset, len(body)))
                    offset += len(body)
        groups = []
        for group in ["favorites", *["package:" + k for k in albums]]:
            scope = source.Scope("stickers", group, OWNER)
            with source.open_source(self.root, self.backup, scope) as (_, _, sig):
                groups.append(dict(scope=asdict(scope), schema_sha256=sig))
        self.request.write_text(encode(dict(backup=str(self.backup), selections=groups)))

    def picks(self, *groups):
        self.inputs.write_text(encode(dict(version=1, groups=groups)))

    def stage(self):
        before = self.request.read_bytes()
        plan = cli.run(["plan", *self.flags])
        prepared = cli.run(["prepare", *self.flags, "--expect", plan["plan_sha256"]])
        self.assertEqual(before, self.request.read_bytes())
        self.assertEqual(prepared["state"], "prepared_not_published")
        self.assertFalse((self.root / "runtime/collection-site.json").exists())
        self.assertFalse((self.root / "exports").exists())
        entries = strict(Path(prepared["request"]).read_text())["selections"]
        return prepared, [(source.Scope(**t["scope"]), t["schema_sha256"]) for t in entries]

    def test_import_preserves_animated_bytes_dedupes_and_extends(self):
        gif, webp, extra = animation("GIF"), animation("WEBP"), png(2)
        self.seed([gif, extra], {"one": [webp, gif]})
        (self.inputs.parent / "single.png").write_bytes(gif)
        (self.inputs.parent / "album.bin").write_bytes(webp+gif)
        self.picks(dict(group="favorites",images=["single.png"]), dict(group="package:one", album="album.bin"))
        first, scopes = self.stage()
        self.assertEqual((first["added"], first["unique_objects"]), (3,2))
        for blob in (gif, webp):
            self.assertEqual((self.backup / "resources" / sha(blob)).read_bytes(), blob)
        old = [r.media_sha256 for r,_ in scopes]
        self.flags[1] = first["request"]
        (self.inputs.parent / "extra.png").write_bytes(extra)
        self.picks(dict(group="favorites",images=["extra.png","single.png"]))
        nxt, revised = self.stage()
        self.assertEqual((nxt["already_present"],nxt["added"]), (1,1))
        self.assertEqual(revised[1][0].media_sha256, old[1])
        self.assertNotEqual(revised[0][0].media_sha256, old[0])
        for digest in old:
            raw = (self.backup / ("export-media-" + digest + ".json")).read_bytes()
            self.assertEqual(sha(raw),digest)

    def test_wrong_member_or_padded_album_is_never_partial(self):
        a, b = png(1),png(2)
        self.seed([], {"one": [a,b]})
        self.picks(dict(group="package:one",album="input.pack"))
        for blob in (b+a, a+b[:-1], a+b+b"\x01", a+bytes(len(b))):
            with self.subTest(size=len(blob)):
                (self.inputs.parent / "input.pack").write_bytes(blob)
                self.assertRaises(Refused,cli.run,["plan",*self.flags])
                self.assertFalse((self.backup / "resources").exists())

    def test_bad_album_layout_refused_even_with_new_schema_receipt(self):
        a,b = png(1),png(2)
        self.seed([],{"one":[a,b]})
        self.picks(dict(group="package:one",album="pair.bin"))
        (self.inputs.parent / "pair.bin").write_bytes(a+b)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE kStoreEmoticonFilesTable SET emoticon_offset_=1 WHERE sort_order_=1")
        data = strict(self.request.read_text())
        scope = source.Scope(**data["selections"][1]["scope"])
        with source.open_source(self.root,self.backup,scope) as (_,_,sig):
            data["selections"][1]["schema_sha256"] = sig
        self.request.write_text(encode(data))
        self.assertRaisesRegex(Refused,"重叠",cli.run,["plan",*self.flags])

    def test_unselected_files_are_not_opened_and_tampering_is_refused(self):
        a,b = png(1),png(2)
        self.seed([a,b],{})
        chosen = self.inputs.parent / "pick.png"
        chosen.write_bytes(a)
        (self.inputs.parent / "unlisted.gif").symlink_to(self.path)
        self.picks(dict(group="favorites",images=["pick.png"]))
        plan = cli.run(["plan", *self.flags])
        self.assertEqual(plan["input_files"],1)
        chosen.write_bytes(b)
        self.assertRaisesRegex(Refused,"计划已变化",cli.run,["prepare",*self.flags,"--expect",plan["plan_sha256"]])
        self.assertFalse((self.backup / "resources").exists())
        for value in ("../pick.png", "unlisted.gif", "hidden/nested.gif"):
            self.picks(dict(group="favorites",images=[value]))
            self.assertRaises(Refused,cli.run,["plan",*self.flags])
        self.picks(dict(group="package:other",images=["pick.png"]))
        self.assertRaises(Refused,cli.run,["plan",*self.flags])

    def test_conflicting_object_stays_unchanged_and_no_request_is_published(self):
        data = png(12)
        self.seed([data], {})
        (self.inputs.parent / "pick.png").write_bytes(data)
        self.picks(dict(group="favorites", images=["pick.png"]))
        plan = cli.run(["plan", *self.flags])
        destination = self.backup / "resources" / sha(data)
        destination.parent.mkdir()
        destination.write_bytes(b"not the approved content")
        self.assertRaises(Refused, cli.run, ["prepare", *self.flags, "--expect", plan["plan_sha256"]])
        self.assertEqual(destination.read_bytes(), b"not the approved content")
        self.assertEqual(list((self.root / "validation").iterdir()), [self.request.parent])
        self.assertFalse(list(self.backup.glob("export-media-*.json")))

    def test_matching_hash_does_not_make_opaque_bytes_an_image(self):
        from PIL import UnidentifiedImageError
        data = b"not an image"
        self.seed([data],{})
        (self.inputs.parent / "file.bin").write_bytes(data)
        self.picks(dict(group="favorites",images=["file.bin"]))
        self.assertRaises(UnidentifiedImageError,cli.run,["plan",*self.flags])
        self.assertFalse((self.backup / "resources").exists())

    @unittest.skipUnless(os.environ.get("CHECK_OFFLINE_BROWSER")=="1", "opt-in synthetic browser")
    def test_full_layout_in_offline_chrome(self):
        singles = [png(i) for i in range(242)]
        packs = {}
        for i,n in enumerate([24,24,24,16,24,24,24]):
            packs["album%d"%i] = [png(300+25*i+k) for k in range(n)]
        self.seed(singles,packs)
        files = []
        for i,data in enumerate(singles):
            files.append("img-%d.png"%i)
            (self.inputs.parent / files[-1]).write_bytes(data)
        selected = [dict(group="favorites",images=files)]
        for group, parts in packs.items():
            selected.append(dict(group="package:"+group,album=group+".pack"))
            (self.inputs.parent / (group+".pack")).write_bytes(b"".join(parts))
        self.picks(*selected)
        prepared, scopes = self.stage()
        self.assertEqual(prepared["added"],402)
        for kind, schema, sql, values in (
            ("favorites",FAVORITES,"INSERT INTO fav_db_item VALUES(?,?,?,?,?)",(1,1,0,100,"synthetic")),
            ("moments",SNS,"INSERT INTO SnsTimeLine VALUES(?,?,?,?)",(1,OWNER,post(1),""))):
            path = self.backup / source.DATABASES[kind]
            path.parent.mkdir()
            with closing(sqlite3.connect(path)) as db, db:
                db.execute(schema)
                db.execute(sql,values)
            scope = source.Scope(kind,owner=OWNER,ids=("1",))
            with source.open_source(self.root,self.backup,scope) as (_,_,sig):
                scopes.append((scope,sig))
        summary,_,_,_ = site.prepare(self.root,self.backup,scopes)
        result = site.build(self.root,self.backup,scopes,summary["plan_sha256"])
        self.assertEqual(result["assets"],402)
        moved = self.root / "moved archive #1"
        Path(result["path"]).rename(moved)
        subprocess.run(["node", str(HERE/"test_export_page.cjs"), str(moved),"--sticker-site"],
                       check=True, timeout=60)


if __name__=="__main__":
    unittest.main()
