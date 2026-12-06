"""Synthetic end-to-end test: no account access, no keys, ephemeral loopback port."""
import os,sys,sqlite3,json,hashlib,wave,io,subprocess,time,http.client,tempfile
from pathlib import Path
from archive import schema
from test_incremental import png
ENTRY=Path(__file__).resolve().parents[2]/'viewer.py'
def main():
 with tempfile.TemporaryDirectory(dir=os.environ['TEST_OUTPUT']) as temp:
  base=Path(temp);source=base/'source.sqlite';out=base/'output';peers={'fixture_peer_a':'Peer A','fixture_peer_b':'Peer B'}
  with sqlite3.connect(source) as c:
   for name in ('messages','sources','contacts'):c.execute(schema()[name])
   c.execute("INSERT INTO sources VALUES('fixture','g1')")
   for n in range(6):
    peer=list(peers)[n%2];kind=34 if n==0 else 49 if n==1 else 1
    text='<msg><appmsg><title>Fixture rich</title><type>5</type></appmsg></msg>' if kind==49 else 'synthetic searchable'
    c.execute('INSERT INTO messages VALUES('+','.join('?'*16)+')',('fixture','g1','Chat_fixture',n,100+n,peer,'fixture_self',100+n,kind,text,'ok','{}',hashlib.sha256(str(n).encode()).hexdigest(),0,1.,2.))
  common=['--source',str(source),'--output',str(out),'--self-id','fixture_self','--peers',json.dumps(peers)]
  def cli(*args):return subprocess.check_output([sys.executable,str(ENTRY),*args],text=True)
  assert json.loads(cli('bootstrap',*common))['added']==6
  assert json.loads(cli('incremental',*common))['added']==0
  with sqlite3.connect(out/'chat.sqlite') as c:
   assert len(c.execute('PRAGMA table_info(messages)').fetchall())==16
   assert len(c.execute('PRAGMA table_info(current_messages)').fetchall())==18
  items=[]
  def message(n):return dict(source='fixture',generation='g1',table_name='Chat_fixture',local_id=n,conversation=list(peers)[n%2],server_id=str(100+n),fingerprint=hashlib.sha256(str(n).encode()).hexdigest())
  for size in (4,2):
   data=png(size,size);sha=hashlib.sha256(data).hexdigest();(base/(sha+'.png')).write_bytes(data)
   items.append(dict(message=message(2),path=sha+'.png',sha256=sha,format='png',role='hd_variant' if size==4 else 'thumbnail',evidence={'method':'exact_message_identity_sha256'}))
  pcm=io.BytesIO()
  with wave.open(pcm,'wb') as w:w.setnchannels(1);w.setsampwidth(2);w.setframerate(24000);w.writeframes(b'\0\0'*2400)
  wav=pcm.getvalue();wh=hashlib.sha256(wav).hexdigest();raw=b'#!SILK_V3 synthetic provenance only';sh=hashlib.sha256(raw).hexdigest()
  (base/'fixture.wav').write_bytes(wav);(base/'fixture.silk').write_bytes(raw)
  items.append(dict(message=message(0),path='fixture.wav',sha256=wh,format='wav',role='voice_exact',original_path='fixture.silk',source_sha256=sh,evidence=dict(method='VoiceInfo_chat_name_id_svr_id_and_silk_sha256',conversation='fixture_peer_a',svr_id='100',source_sha256=sh,wav_sha256=wh,chat_name_id=1)))
  manifest=base/'manifest.json';manifest.write_text(json.dumps({'schema':1,'items':items}))
  cli('media','--output',str(out),'--manifest',str(manifest));before={p.name:p.read_bytes() for p in (out/'media').iterdir()}
  cli('media','--output',str(out),'--manifest',str(manifest));cli('incremental',*common)
  assert all((out/'media'/n).read_bytes()==b for n,b in before.items())
  with sqlite3.connect(out/'chat.sqlite') as c:
   assert c.execute('SELECT a.width FROM message_media m JOIN media_assets a USING(sha256) WHERE m.local_id=2 AND m.preferred=1').fetchone()[0]==4
  proc=subprocess.Popen([sys.executable,str(ENTRY),'serve','--output',str(out),'--port','0'],stdout=subprocess.PIPE,text=True)
  try:
   line=proc.stdout.readline().strip();assert '127.0.0.1:' in line;port=int(line.rsplit(':',1)[1])
   def get(path,headers={}):
    h=http.client.HTTPConnection('127.0.0.1',port,timeout=5);h.request('GET',path,headers=headers);r=h.getresponse();data=r.read();h.close();return r.status,dict(r.getheaders()),data
   assert len(json.loads(get('/api/conversations')[2]))==2
   s,h,b=get('/api/messages?conversation=fixture_peer_a&limit=1');j=json.loads(b);assert j['has_more'] and len(j['messages'])==1
   assert json.loads(get('/api/messages?conversation=fixture_peer_a&limit=1&before='+j['next_cursor'])[2])['messages'][0]['local_id']!=j['messages'][0]['local_id']
   assert len(json.loads(get('/api/messages?conversation=fixture_peer_a&q=searchable')[2])['messages'])==3
   assert json.loads(get('/api/messages?conversation=fixture_peer_b')[2])['messages'][0]['rich']['title']=='Fixture rich'
   assert len(json.loads(get('/api/voice-links')[2]))==1
   s,h,b=get('/media/'+wh,{'Range':'bytes=0-9'});assert s==206 and len(b)==10 and h['Content-Type']=='audio/wav'
   assert get('/media/'+wh,{'Range':'bytes=999999-'} )[0]==416
   assert get('/',{'Host':'evil.invalid'})[0]==403
   assert get('/',{'Origin':'http://evil.invalid'})[0]==403
   assert get('/../chat.sqlite')[0]==404
   assert get('/viewer-config.json')[0]==404
   assert get('/')[0]==200
  finally:proc.terminate();proc.wait(timeout=5)
 print('PASS: fresh bootstrap, 2 peers, repeat, 16/18 fields, exact media, no downgrade/overwrite, search/pagination/rich/voice API, HTTP Range/MIME/Host/Origin/path/default loopback')
if __name__=='__main__':main()
