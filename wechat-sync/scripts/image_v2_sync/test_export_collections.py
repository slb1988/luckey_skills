"""Isolated plaintext backups only; the installed archive, keys and WeChat are not opened."""
from contextlib import closing
import hashlib
from html import escape
import io
import json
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
import export_collections as cli
from collection_export import source
from published_export.common import Refused, encode

OWNER = "fixture-user"
RANGE = ["--since", "1970-01-01T00:01:40+00:00", "--until", "1970-01-01T00:03:20+00:00"]
FAVORITES = "CREATE TABLE fav_db_item(local_id INTEGER PRIMARY KEY,type INTEGER,flag INTEGER,update_time INTEGER,content TEXT)"
SNS = "CREATE TABLE SnsTimeLine(tid INTEGER,user_name TEXT,content TEXT,pack_info_buf TEXT)"


def sha(b):
    return hashlib.sha256(b).hexdigest()


def md5(b):
    return hashlib.md5(b, usedforsecurity=False).hexdigest()


def animation(fmt):
    from PIL import Image
    output = io.BytesIO()
    first, second = [Image.new("RGB", (12, 10), color) for color in ("red", "green")]
    first.save(output, fmt, save_all=True, append_images=[second], duration=40, loop=0)
    return output.getvalue()


def post(tid, author=OWNER, date=100, message="my post", media=""):
    return (f"<SnsDataItem><TimelineObject><username>{author}</username><id>{tid}</id>"
            f"<createTime>{date}</createTime><contentDesc>{escape(message)}</contentDesc>"
            "<ContentObject><title>title</title><contentUrl>https://example.test/post?token=PRIVATE</contentUrl>"
            f"<mediaList>{media}</mediaList></ContentObject></TimelineObject>"
            "<comment_user_list>PRIVATE</comment_user_list></SnsDataItem>")


def picture(data, kind=2):
    return (f'<media><type>{kind}</type><url md5="{md5(data)}" token="PRIVATE">'
            'https://example.test/PRIVATE</url><thumb md5="PRIVATE"/></media>')


class Collections(unittest.TestCase):
    def setUp(self):
        previous = os.umask(0o077)
        self.addCleanup(os.umask, previous)
        work = tempfile.TemporaryDirectory(dir=os.environ["TEST_OUTPUT"])
        self.addCleanup(work.cleanup)
        parent = Path(work.name).resolve()
        self.root = parent / "service"
        self.backup = parent / "independent backup"
        for path in [self.root / "collector/work/tmp", self.root / "backend", self.backup / "resources"]:
            path.mkdir(parents=True)
        (self.root / "backend/all_server.py").write_text("base.SELF_ID='fixture-user'\nAPPROVED_REVISIONS=frozenset(())\n")
        binding = patch.object(cli, "production_root", return_value=self.root)
        binding.start()
        self.addCleanup(binding.stop)

    def seed(self, kind, schema, rows=()):
        path = self.backup / source.DATABASES[kind]
        path.parent.mkdir()
        with closing(sqlite3.connect(path)) as db, db:
            db.executescript(schema)
            if rows:
                sql = ("INSERT INTO fav_db_item VALUES(?,?,?,?,?)" if kind == "favorites"
                       else "INSERT INTO SnsTimeLine VALUES(?,?,?,?)")
                db.executemany(sql, rows)
        return path

    def args(self, kind, group=""):
        flags = ["--kind", kind, "--backup", str(self.backup)]
        if group:
            flags.extend(["--group", group])
        result = cli.run(["inspect", *flags])
        self.assertEqual(result["state"], "schema_only")
        return flags + ["--schema", result["schema_sha256"], "--owner", OWNER]

    def rules(self, kind, items, group=""):
        rules = []
        for index, (entry, slot, data) in enumerate(items):
            rel = "resources/blob-%d" % index
            (self.backup / rel).write_bytes(data)
            rules.append(dict(id=str(entry), slot=slot, size=len(data), sha256=sha(data), path=rel))
        data = encode(dict(version=1, kind=kind, owner=OWNER, group=group, items=rules)).encode()
        (self.backup / "export-media.json").write_bytes(data)
        return ["--media-sha256", sha(data)]

    def build(self, flags):
        plan = cli.run(["plan", *flags])
        result = cli.run(["export", *flags, "--expect", plan["plan_sha256"]])
        verify = ["verify", "--job", result["job"], "--expect", result["manifest_sha256"]]
        self.assertEqual(cli.run(verify)["records"], plan["records"])
        path = Path(result["path"])
        for name in ("manifest.json", "index.json", "index.html", "c1-1.js", "resource-report.jsonl"):
            data = (path / name).read_text()
            self.assertNotIn("PRIVATE", data)
            self.assertNotIn(str(self.backup), data)
            self.assertNotIn(OWNER, data)
        return path, json.loads((path / "index.json").read_text()), verify

    def test_schema_only_never_reads_rows_or_media(self):
        self.seed("favorites", FAVORITES, [(1, 1, 0, 100, "PRIVATE")])
        (self.backup / "export-media.json").write_text("not json")
        connect = sqlite3.connect
        def guarded(*args, **kwargs):
            self.assertTrue(args[0].endswith("?mode=ro"))
            db = connect(*args, **kwargs)
            db.set_authorizer(lambda action, table, *_:
                              sqlite3.SQLITE_DENY if table == "fav_db_item" else sqlite3.SQLITE_OK)
            return db
        with patch.object(sqlite3, "connect", side_effect=guarded):
            self.args("favorites")
        self.assertFalse((self.root / "exports").exists())

    def test_reject_views_and_missing_scope(self):
        self.seed("favorites", "CREATE VIEW fav_db_item AS SELECT 1 local_id,0 flag,1 type,1 update_time,'x' content")
        self.assertRaises(Refused, self.args, "favorites")
        self.seed("moments", SNS)
        flags = self.args("moments")
        self.assertRaises(Refused, cli.run, ["plan", *flags])
        self.assertRaises(Refused, cli.run, ["plan", *flags, "--since", "2000-01-01"])
        self.assertRaises(Refused, cli.run, ["plan", *flags[:-1], "someone-else", *RANGE])

    def test_encrypted_or_redirected_input_fails(self):
        path = self.seed("favorites", FAVORITES)
        actual = path.with_suffix(".copy")
        path.rename(actual)
        path.symlink_to(actual)
        self.assertRaises(Refused, self.args, "favorites")
        path.unlink()
        path.write_bytes(b"x" * 8192)
        self.assertRaises(Refused, self.args, "favorites")
        self.assertRaises(Refused, source.checked_backup, self.root, self.root / "collector/work/tmp")

    def test_wal_includes_committed_rows_and_is_readonly(self):
        path = self.seed("favorites", FAVORITES)
        with closing(sqlite3.connect(path)) as writer:
            writer.execute("PRAGMA journal_mode=WAL")
            writer.execute("INSERT INTO fav_db_item VALUES (1,1,0,101,'wal')")
            writer.commit()
            before = [sha(p.read_bytes()) for p in (path, Path(str(path)+"-wal"))]
            flags = self.args("favorites") + RANGE
            _, rows, _ = self.build(flags)
            self.assertEqual(rows[0]["text"], "wal")
            self.assertEqual(before, [sha(p.read_bytes()) for p in (path, Path(str(path)+"-wal"))])
            with source.open_source(self.root, self.backup, source.Scope("favorites")) as (db, _, _):
                self.assertRaises(sqlite3.OperationalError, db.execute, "DELETE FROM fav_db_item")

    def test_favorites_filter_note_link_and_escape(self):
        note = ('<favitem type="18"><title>笔记</title><datalist><dataitem datatype="1">'
                '<datadesc>保留 &lt;img src=x&gt; ![[bad]]</datadesc><cdn_datakey>PRIVATE</cdn_datakey>'
                '</dataitem></datalist></favitem>')
        link = ("<favitem><weburlitem><pagetitle>分享</pagetitle><pagedesc>摘要</pagedesc>"
                "<clean_url>https://example.test/story?auth=PRIVATE#PRIVATE</clean_url></weburlitem></favitem>")
        self.seed("favorites", FAVORITES, [(1,1,0,100,"plain"), (2,18,0,101,note), (3,5,0,102,link),
                                          (4,1,1,101,"PRIVATE"), (5,1,0,200,"PRIVATE")])
        flags = self.args("favorites") + RANGE
        path, rows, _ = self.build(flags)
        self.assertEqual([row["source_id"] for row in rows], ["1", "2", "3"])
        self.assertEqual(len(list(path.glob("item-*.md"))), 3)
        note_text = (path / rows[1]["markdown"]).read_text()
        self.assertIn("保留", note_text)
        self.assertNotIn("![[", note_text)
        self.assertNotIn("<img", note_text)
        self.assertIn("https://example.test/story", rows[2]["text"])
        self.assertEqual(cli.run(["plan", *flags, "--type", "18", "--query", "保留"])["records"], 1)

    def test_projection_readable_without_private_transport_attributes(self):
        self.seed("favorites", FAVORITES, [
            (1,1,0,100,"<favitem><desc>前&#1;后</desc></favitem>"),
            (2,5,0,110,'<favitem><source><link>https://example.test/post?PRIVATE</link></source>'
                       '<datalist><dataitem datatype="0"/></datalist></favitem>'),
            (3,10,0,120,'<favitem><productitem><producttitle>商品甲</producttitle></productitem></favitem>'),
            (4,24,0,130,'<favitem><liteappitem><title>示例</title><des>说明</des><query>PRIVATE</query></liteappitem></favitem>'),
            (5,16,0,140,'<favitem><datalist><dataitem datatype="15"><fullsize>4096</fullsize>'
                        '<datafmt>.mp4</datafmt></dataitem></datalist></favitem>'),
            (6,20,0,150,'<favitem><finderFeed><nickname>作者</nickname><desc>视频摘要</desc></finderFeed></favitem>')])
        _, rows, _ = self.build(self.args("favorites") + RANGE)
        self.assertEqual(rows[0]["text"], "前�后")
        self.assertIn("invalid_xml_character_replaced", rows[0]["warnings"])
        self.assertEqual(rows[1]["text"], "https://example.test/post")
        self.assertEqual(rows[2]["text"], "商品甲")
        self.assertEqual(rows[3]["text"], "示例\n说明")
        self.assertEqual(rows[4]["kind"], "视频")
        self.assertIn("4,096",rows[4]["text"])
        self.assertEqual(rows[5]["text"], "作者\n视频摘要")

    def test_nested_enums_and_xml_budget(self):
        nested = '<recordinfo><datalist><dataitem datatype="4"><datadesc>声音</datadesc></dataitem></datalist></recordinfo>'
        xml = '<favitem><datalist><dataitem datatype="17"><recorditem>' + escape(nested) + '</recorditem></dataitem></datalist></favitem>'
        bad = '<!DOCTYPE test [<!ENTITY name "PRIVATE">]><favitem><desc>&name;</desc></favitem>'
        self.seed("favorites", FAVORITES, [(1,14,0,100,xml), (2,18,0,102,bad)])
        _, rows, _ = self.build(self.args("favorites") + RANGE)
        self.assertIn("语音", rows[0]["text"])
        self.assertEqual(rows[0]["media"]["slots"][0]["kind"], "audio")
        self.assertIn("unsupported_content", rows[1]["warnings"])

    def test_only_verified_html_note_text_survives(self):
        note = (b'<html><head><title>PRIVATE</title></head><body><p>First</p><div>Second &amp; 3</div>'
                b'<script>PRIVATE</script><img src="https://example.test/PRIVATE"><style>PRIVATE</style></body></html>')
        xml = ('<favitem type="18"><title>Note</title><datalist><dataitem datatype="8">'
               '<datafmt>.htm</datafmt><fullmd5>%s</fullmd5></dataitem></datalist></favitem>' % md5(note))
        self.seed("favorites", FAVORITES, [(1,18,0,100,xml)])
        flags = self.args("favorites") + RANGE + self.rules("favorites", [(1,1,note)])
        path, rows, _ = self.build(flags)
        self.assertIn("First\nSecond & 3", rows[0]["text"])
        self.assertEqual(rows[0]["media"]["status"], "text_only")
        self.assertFalse((path / "assets").exists())
        self.assertNotIn("PRIVATE", (path / "item-1.md").read_text())

    def test_verified_files_and_duplicate_bytes(self):
        data = b"fixture attachment"
        xml = '<favitem><datalist><dataitem datatype="8"><fullmd5>%s</fullmd5></dataitem></datalist></favitem>' % md5(data)
        self.seed("favorites", FAVORITES, [(1,8,0,100,xml), (2,8,0,100,xml)])
        flags = self.args("favorites") + RANGE + self.rules("favorites", [(1,1,data),(2,1,data)])
        path, rows, verify = self.build(flags)
        self.assertEqual(len(list((path / "assets").iterdir())), 1)
        self.assertEqual(rows[1]["media"]["status"], "download_only")
        asset = path / rows[0]["media"]["files"][0]["path"]
        self.assertEqual(asset.read_bytes(), data)
        asset.write_bytes(b"tamper")
        self.assertRaises(Refused, cli.run, verify)

    def test_sticker_order_animation_and_missing(self):
        data = animation("GIF")
        key = md5(data)
        self.seed("stickers", """
            CREATE TABLE kFavEmoticonOrderTable(md5 TEXT);
            CREATE TABLE kCustomEmoticonOrderTable(md5 TEXT);
            CREATE TABLE kNonStoreEmoticonTable(md5 TEXT,caption TEXT,auth_key TEXT);
            INSERT INTO kFavEmoticonOrderTable VALUES('%s'),('%s'),('%s');
            INSERT INTO kCustomEmoticonOrderTable VALUES('%s');
            INSERT INTO kNonStoreEmoticonTable VALUES('%s','合成动画','PRIVATE');
        """ % (key, "1"*32, key, "2"*32, key))
        flags = self.args("stickers", "favorites") + self.rules("stickers", [(key,1,data)], "favorites")
        path, rows, _ = self.build(flags)
        self.assertEqual([row["source_id"] for row in rows], [key, "1"*32])
        self.assertEqual(rows[0]["text"], "合成动画")
        self.assertEqual(rows[1]["media"]["status"], "unlinked")
        self.assertEqual((path / rows[0]["media"]["files"][0]["path"]).read_bytes(), data)
        self.assertEqual(self.build(self.args("stickers", "custom"))[1][0]["source_id"], "2"*32)

    def test_installed_album_only_and_webp(self):
        data = animation("WEBP")
        key = md5(data)
        self.seed("stickers", """
            CREATE TABLE kStoreEmoticonPackageTable(package_id_ TEXT,package_name_ TEXT,remove_time_ INTEGER);
            CREATE TABLE kStoreEmoticonFilesTable(package_id_ TEXT,md5_ TEXT,sort_order_ INTEGER);
            CREATE TABLE kStoreEmoticonCaptionsTable(package_id_ TEXT,md5_ TEXT,language_ TEXT,caption_ TEXT);
            INSERT INTO kStoreEmoticonPackageTable VALUES('a','专辑',0),('b','PRIVATE',1);
            INSERT INTO kStoreEmoticonFilesTable VALUES('a','%s',1),('b','%s',2);
            INSERT INTO kStoreEmoticonCaptionsTable VALUES('a','%s','en','test'),('a','%s','zh_CN','中文');
        """ % (key, "2"*32, key, key))
        flags = self.args("stickers", "package:a") + self.rules("stickers", [(key,1,data)], "package:a")
        path, rows, _ = self.build(flags)
        self.assertEqual(rows[0]["text"], "中文")
        self.assertEqual((path / rows[0]["media"]["files"][0]["path"]).read_bytes(), data)
        self.assertRaises(Refused, cli.run, ["plan", *self.args("stickers", "package:b")])

    def test_manifest_refuses_wrong_member_hash_and_symlink(self):
        self.seed("stickers", "CREATE TABLE kFavEmoticonOrderTable(md5 TEXT);"
                  "INSERT INTO kFavEmoticonOrderTable VALUES('" + "1"*32 + "')")
        flags = self.args("stickers","favorites")
        for target in ("2"*32, "1"*32):
            data = self.rules("stickers", [(target,1,b"not matching")], "favorites")
            self.assertRaises(Refused, cli.run, ["plan", *flags, *data])
        name = self.backup / "resources/blob-0"
        name.unlink()
        name.symlink_to(self.backup / "export-media.json")
        self.assertRaises(Refused, cli.run, ["plan", *flags, *data])
        self.assertRaises(Refused, cli.run, ["plan", *flags, "--media-sha256", "f"*64])

    def test_moments_owner_boundary_and_u64(self):
        tid = (1 << 64) - 10
        self.seed("moments", SNS, [(-10,OWNER,post(tid),"PRIVATE"),
                  (11,"other",post(11,"other",message="PRIVATE"),""),
                  (12,OWNER,post(12,"other",message="PRIVATE"),""),
                  (13,OWNER,post(99,message="PRIVATE"),""),
                  (14,OWNER,post(14,date=200,message="PRIVATE"),""),
                  (15,OWNER,b"not XML","")])
        flags = self.args("moments")
        plan = cli.run(["plan", *flags, *RANGE])
        self.assertEqual(plan["omitted"], {"identity_mismatch":2,"unsupported_content":1})
        _, rows, _ = self.build(flags + RANGE)
        self.assertEqual([r["source_id"] for r in rows], [str(tid)])
        self.assertEqual(cli.run(["plan", *flags, "--id", str(tid)])["records"],1)
        self.assertRaises(Refused, cli.run, ["plan", *flags, "--id", "12"])

    def media_site(self):
        from collection_export import site
        from collection_site import handler
        gif = animation("GIF")
        image = animation("WEBP")
        sticker = md5(image)
        xml = '<favitem><datalist><dataitem datatype="2"><fullmd5>%s</fullmd5></dataitem></datalist></favitem>' % md5(gif)
        self.seed("favorites", FAVORITES, [(1,2,0,100,xml)])
        self.seed("moments", SNS, [(1,OWNER,post(1), "")])
        self.seed("stickers", "CREATE TABLE kFavEmoticonOrderTable(md5 TEXT);"
                  "INSERT INTO kFavEmoticonOrderTable VALUES('" + sticker + "')")
        chosen = []
        for kind, group, ident, data in [("favorites", "", "1", gif), ("stickers", "favorites", sticker, image),
                                         ("moments", "", "1", None)]:
            pin = ""
            if data:
                resource = "resources/" + sha(data)
                (self.backup / resource).write_bytes(data)
                item = dict(id=ident, slot=1, path=resource, size=len(data), sha256=sha(data))
                encoded = encode(dict(version=1, owner=OWNER, kind=kind, group=group, items=[item])).encode()
                pin = sha(encoded)
                (self.backup / ("export-media-" + pin + ".json")).write_bytes(encoded)
            scope = source.Scope(kind, group, OWNER, ids=() if group else (ident,), media_sha256=pin)
            with source.open_source(self.root, self.backup, scope) as (_,_,sig):
                chosen.append((scope, sig))
        plan,_,_,_ = site.prepare(self.root, self.backup, chosen)
        self.assertEqual(plan["assets"],2)
        release = site.build(self.root, self.backup, chosen, plan["plan_sha256"])
        folder = Path(release["path"])
        h = handler(folder, folder.stat().st_dev, release["manifest_sha256"])
        return folder, h, gif

    def test_reader_queues_one_sticker_page_before_accept(self):
        from contextlib import ExitStack
        from http.client import HTTPConnection
        from threading import Thread
        from collection_site import CollectionHTTPServer
        _, endpoint, gif = self.media_site()
        with CollectionHTTPServer(("127.0.0.1", 0), endpoint) as http, ExitStack() as stack:
            clients = []
            for _ in range(48):
                client = stack.enter_context(closing(HTTPConnection("127.0.0.1", http.server_port, timeout=5)))
                client.request("GET", "/assets/" + sha(gif) + ".gif")
                clients.append(client)
            thread = Thread(target=http.serve_forever, daemon=True)
            thread.start()
            try:
                for client in clients:
                    response = client.getresponse()
                    self.assertEqual((response.status, response.read()), (200, gif))
            finally:
                http.shutdown()
                thread.join()

    def test_scoped_manifests_and_single_range_media(self):
        from http.client import HTTPConnection
        from threading import Thread
        from collection_site import CollectionHTTPServer
        folder, h, gif = self.media_site()
        http = CollectionHTTPServer(("127.0.0.1", 0), h)
        thread = Thread(target=http.serve_forever,daemon=True)
        thread.start()
        def request(value=None, method="GET"):
            with closing(HTTPConnection("127.0.0.1", http.server_port,timeout=5)) as c:
                headers = {"Range":value} if value is not None else {}
                c.request(method, "/assets/" + sha(gif) + ".gif", headers=headers)
                r = c.getresponse()
                return r.status,r.read(),r.headers
        try:
            self.assertEqual(request()[:2],(200,gif))
            self.assertEqual(request("bytes=0-2")[:2],(206,gif[:3]))
            self.assertEqual(request("bytes=4-")[:2],(206,gif[4:]))
            self.assertEqual(request("bytes=-7")[:2],(206,gif[-7:]))
            code,body,headers = request("bytes=2-5","HEAD")
            self.assertEqual((code,body,headers["Content-Length"],headers["Content-Range"]),
                             (206,b"", "4","bytes 2-5/%d" % len(gif)))
            for invalid in ("bytes=-0", "bytes=99-2", "bytes=0-3,5-9", "bytes=999999999-","bytes=-","bytes="+"9"*200+"-"):
                self.assertEqual(request(invalid)[:2],(416,b""))
            (folder / "assets" / (sha(gif)+".gif")).write_bytes(b"X"*len(gif))
            self.assertEqual(request("bytes=0-1")[0],409)
        finally:
            http.shutdown()
            http.server_close()
            thread.join()

    def test_combined_reader_scope_and_http_boundaries(self):
        from collection_export import site
        from collection_site import handler, CollectionHTTPServer
        from http.client import HTTPConnection
        from threading import Thread
        self.seed("favorites", FAVORITES, [(1,1,0,100,"a </script><img src=x>"), (2,1,0,300,"PRIVATE")])
        self.seed("moments", SNS, [(1,OWNER,post(1, message="", media='<media><size width="250.0" height="140"/></media>'),""),
                                    (2,"others",post(2,"others",message="PRIVATE"),"")])
        self.seed("stickers", """
            CREATE TABLE kFavEmoticonOrderTable(md5 TEXT);
            CREATE TABLE kNonStoreEmoticonTable(md5 TEXT,caption TEXT,product_id TEXT);
            CREATE TABLE kStoreEmoticonCaptionsTable(package_id_ TEXT,md5_ TEXT,language_ TEXT,caption_ TEXT);
            INSERT INTO kFavEmoticonOrderTable VALUES('%s');
            INSERT INTO kNonStoreEmoticonTable VALUES('%s',NULL,'good');
            INSERT INTO kStoreEmoticonCaptionsTable VALUES('other','%s','zh_CN','PRIVATE'),('good','%s','zh_CN','匹配');
        """ % tuple(["1"*32]*4))
        chosen = []
        for scope in [source.Scope("favorites", owner=OWNER, since=100, until=200),
                      source.Scope("stickers", "favorites", OWNER),
                      source.Scope("moments",owner=OWNER,ids=("1",))]:
            with source.open_source(self.root, self.backup, scope) as (_,_,sig):
                chosen.append((scope,sig))
        self.assertRaises(Refused, site.prepare, self.root, self.backup, chosen + [chosen[0]])
        preview, _, _, _ = site.prepare(self.root, self.backup, chosen)
        self.assertRaises(Refused, site.build, self.root, self.backup, chosen, "0"*64)
        done = site.build(self.root, self.backup, chosen, preview["plan_sha256"])
        self.assertEqual(done["records"], dict(favorites=1,stickers=1,moments=1))
        folder = Path(done["path"])
        endpoint = handler(folder, folder.stat().st_dev, done["manifest_sha256"])
        server = CollectionHTTPServer(("127.0.0.1", 0), endpoint)
        th = Thread(target=server.serve_forever, daemon=True)
        th.start()
        def get(path, headers=None, method="GET"):
            c = HTTPConnection("127.0.0.1",server.server_port,timeout=5)
            try:
                c.request(method,path,headers=headers or {})
                r=c.getresponse()
                return r.status, r.read(), r.headers
            finally:
                c.close()
        try:
            status, body, headers = get("/entries.js")
            self.assertEqual(status, 200)
            self.assertEqual(headers["Cache-Control"], "no-store")
            self.assertNotIn(b"PRIVATE", body)
            self.assertNotIn(b"</script>", body)
            self.assertNotIn(b"source_id", body)
            self.assertIn("匹配",body.decode())
            self.assertIn(site.sticker_ref("1"*32), body.decode())
            self.assertNotEqual(site.sticker_ref("1"*32), site.sticker_ref("1"*31+"2"))
            self.assertIn("250 × 140",body.decode())
            self.assertEqual(get("/", {"Sec-Fetch-Site":"same-site","Sec-Fetch-Mode":"navigate",
                                       "Sec-Fetch-Dest":"document"})[0],200)
            for path in ("/../entries.js", "/manifest.json", "/resource-report.jsonl", "/?test", "/favorite.db"):
                self.assertEqual(get(path)[0],404)
            for headers in ({"Origin":"https://example.test"}, {"Host":"external.test"},
                            {"Sec-Fetch-Site":"same-site"}, {"Sec-Fetch-Site":"cross-site"}):
                self.assertEqual(get("/entries.js", headers)[0],403)
            self.assertEqual(get("/",method="POST")[0],501)
            (folder/"entries.js").write_bytes(b"corrupt")
            self.assertEqual(get("/entries.js")[0],409)
            self.assertRaises(Refused,site.verify,folder,folder.stat().st_dev,done["manifest_sha256"])
        finally:
            server.shutdown()
            server.server_close()
            th.join()

    def test_snapshot_and_options_drift_rejected(self):
        path = self.seed("favorites", FAVORITES, [(1,1,0,100,"A")])
        flags = self.args("favorites") + RANGE
        plan = cli.run(["plan", *flags])
        self.assertRaises(Refused, cli.run, ["export", *flags, "--type","1","--expect",plan["plan_sha256"]])
        with closing(sqlite3.connect(path)) as writer, writer:
            writer.execute("UPDATE fav_db_item SET content='B'")
        self.assertRaises(Refused, cli.run, ["export", *flags, "--expect", plan["plan_sha256"]])
        self.assertFalse((self.root / "exports").exists())

    @unittest.skipUnless(os.environ.get("CHECK_OFFLINE_BROWSER") == "1", "opt-in offline browser check")
    def test_offline_moment(self):
        gif = animation("GIF")
        video = self.root / "example.mp4"
        subprocess.run(["/opt/homebrew/bin/ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i",
                        "color=c=blue:s=32x32:r=12:d=1", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                        "-movflags", "+faststart", str(video)], check=True, timeout=15)
        body = video.read_bytes()
        self.seed("moments", SNS, [(1,OWNER,post(1, media=picture(gif) + picture(body,6)), "PRIVATE"),
                                   (2,OWNER,post(2,message="second item"), "")])
        flags = self.args("moments") + RANGE + self.rules("moments", [(1,1,gif),(1,2,body)])
        path, rows, _ = self.build(flags)
        self.assertTrue(all(f["displayable"] for f in rows[0]["media"]["files"]))
        moved = self.root / "moved archive #1"
        path.rename(moved)
        subprocess.run(["node", str(HERE / "test_export_page.cjs"), str(moved), "--collections"],
                       check=True, timeout=50)


if __name__ == "__main__":
    unittest.main()
