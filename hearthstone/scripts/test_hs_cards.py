"""Run: python3 -m unittest -v test_hs_cards.py (temporary databases only)."""
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
import hs_cards as hs

def card(key='X', dbf=2, **props):
    return dict(id=key,dbfId=dbf,name=props.pop("name","测试"),type="MINION",set="BATTLEGROUNDS",**props)


class CatalogTest(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name)/"test.sqlite3"
        self.db=hs.connect(self.path,write=True)
        self.addCleanup(self.db.close)

    def save(self,build,rows,en=None,version=None):
        with patch.object(hs,"validate",lambda a:{c['id']:c for c in a}):
            return hs.ingest(self.db,build,rows,en or rows,version)

    def query(self,*args):
        return hs.select_cards(self.db,hs.parser().parse_args(args))

    def test_revision_revert_idempotent_and_order(self):
        seed=card(cost=0,attack=4,health=6,text="战吼",mechanics=['BATTLECRY'])
        other=card("Y",3)
        self.save(25,[seed,other],version="2.5")
        self.assertEqual(1,self.save(25,[other,seed])["revision"])
        hotfix=card(cost=3,attack=5,health=7,text="圣盾",mechanics=['DIVINE_SHIELD'])
        self.save(25,[hotfix,other])
        self.assertEqual(0,self.query('get','2','-v','25:1')[0]['cost'])
        self.assertEqual(5,self.query('get','X','-v','2.5','--keyword','圣盾')[0]['attack'])
        self.assertEqual(3,self.db.execute("SELECT COUNT(*) FROM records").fetchone()[0])
        self.save(25,[seed,other])
        self.save(24,[seed,other])
        self.assertEqual([3,2,1,1],[r['revision'] for r in self.query('history','X')])
        self.assertEqual(25,hs.resolve(self.db)['build'])
        self.assertEqual(3,hs.resolve(self.db)['revision'])

    def test_removals_same_name_and_missing_values(self):
        self.save(100,[card(),card("Y",3,cost=0)])
        with self.assertRaises(ValueError):
            self.save(101,[card()])
        self.save(101,[card(),card('Z',4,name='新随从')])
        self.assertEqual([],self.query("get","Y"))
        self.assertEqual(2,len(self.query("get","测试","-v","100")))
        self.assertEqual(1,len(self.query("get","测试","-v","100","--cost","0")))
        self.assertIsNone(self.query("get","测试")[0]['cost'])
        with self.assertRaises(ValueError):self.query('get','测试','-v','8888')

    def test_invalid_input_keeps_last_good_version(self):
        self.save(2,[card()])
        with self.assertRaises(ValueError):hs.ingest(self.db,3,[card()],[card()])
        with self.assertRaises(ValueError):self.save(4,[card()],[card(dbf=7)])
        with self.assertRaises(sqlite3.IntegrityError):self.save(5,[card(cost=4),card("D",2)])
        self.assertEqual(2,hs.resolve(self.db)["build"])
        self.assertEqual(1,self.db.execute("SELECT COUNT(*) FROM records").fetchone()[0])

    def test_resolve_latest_and_pin_downloads(self):
        self.save(123,[card()])
        calls=[]
        def fake_fetch(u,force):
            calls.append((u,force))
            if u.endswith('/latest/'):return b'<a href="/v1/123/">123</a>'
            return json.dumps([card(health=5)]).encode()
        with patch.object(hs,'fetch',fake_fetch),patch.object(hs,'validate',lambda arr:{c['id']:c for c in arr}):
            hs.sync(self.db)
            self.assertEqual(1,len(calls))
            hs.sync(self.db,True)
            self.assertEqual(4,len(calls))
            self.assertTrue(all(flag and '/123/' in url for url,flag in calls[2:]))
            self.assertEqual(5,self.query('get','2')[0]['health'])
            self.assertEqual(4,len(calls))

    def test_art_and_lookup_offline(self):
        self.save(99,[card()])
        with patch.object(hs,'fetch',side_effect=AssertionError("network")):
            out=Path(self.tmp.name)/'x.png'
            self.db.execute("INSERT INTO art VALUES('X','url','utc','image/png',?)",(b"offline",))
            args=hs.parser().parse_args(['art','X','--offline','--out',str(out)])
            hs.art(self.db,args)
            self.assertEqual(b"offline",out.read_bytes())
            self.assertFalse(hs.select_cards(self.db,hs.parser().parse_args(['get','unknown'])))


    def test_art_fill_resume_and_shared_prints(self):
        from io import BytesIO
        from PIL import Image
        import hs_art
        buf=BytesIO()
        Image.new('RGB',(36,36),'darkblue').save(buf,'WEBP')
        blob=buf.getvalue()
        self.save(10,[card("X",1,artist="Artist"),card("CORE_X",2,artist="Artist"),
                      card("Y",3),card("Z",4),card("TUTR_X",5,artist="Other")])
        with patch.object(hs_art,'download',side_effect=lambda k,_:
                ('ok','local:test','image/webp',blob) if k=='X' else ('no-image',None,None,None)):
            hs_art.sync(self.db,self.path,hs.now)
        self.assertEqual(2,self.db.execute("SELECT count(*) FROM art").fetchone()[0])
        self.assertEqual(1,self.query('get','CORE_X')[0]['has_local_art'])
        self.assertEqual(0,self.query('get','Y')[0]['has_local_art'])
        self.assertEqual("shared:X",self.db.execute("SELECT url FROM art WHERE card_id='CORE_X'").fetchone()[0])
        self.assertEqual([],hs_art.pending(self.db))
        self.assertEqual(3,len(hs_art.pending(self.db,force=True)))
        self.assertTrue(hs_art.verify(self.db))
        with patch.object(hs_art,'download',side_effect=AssertionError('network')),patch.object(hs,'fetch',side_effect=AssertionError('network')):
            hs_art.sync(self.db,self.path,hs.now)
            out=Path(self.tmp.name)/'old.png'
            hs.art(self.db,hs.parser().parse_args(['art','CORE_X','--out',str(out)]))
            with Image.open(out) as im:
                self.assertEqual(('PNG',(36,36)),(im.format,im.size))
            with self.assertRaises(ValueError):
                hs.art(self.db,hs.parser().parse_args(['art','Z','--out',str(out)]))

    def test_retry_corruption_and_new_cards(self):
        import hs_art
        self.db.executescript(hs_art.SCHEMA)
        self.save(10,[card("X",1)])
        hs_art.write_batch(self.db,[("X",("http-500",None,None,None))],hs.now())
        self.assertEqual([],hs_art.pending(self.db))
        self.db.execute("UPDATE art_attempts SET retry_at=0")
        self.db.commit()
        self.save(11,[card('Y',2,isBattlegroundsPoolMinion=True)])
        self.assertEqual(['Y','X'],[row[0] for row in hs_art.pending(self.db)])
        for mime in ('image/png','image/webp'):
            with self.assertRaises((ValueError,OSError)):
                hs_art.decode(b'<html>not an image</html>',mime)
        self.db.execute("INSERT INTO art VALUES('X','url','utc','image/png',?)",(b'broken',))
        self.assertFalse(hs_art.verify(self.db))


if __name__=='__main__':
    unittest.main()
