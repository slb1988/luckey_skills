#!/usr/bin/env python3
"""Local-only read-only SQLite viewer. Standard library, no remote dependencies."""
import argparse,sqlite3,json,re,mimetypes,os
from pathlib import Path
from http.server import ThreadingHTTPServer,BaseHTTPRequestHandler
from urllib.parse import urlsplit,parse_qs,unquote
import xml.etree.ElementTree as ET
from rich_messages import parse_message
ROOT=Path(__file__).resolve().parent
PEERS=set()
SELF_ID='' 
IDENT=('source','generation','table_name','local_id')
def connect():
 c=sqlite3.connect((ROOT/'chat.sqlite').as_uri()+'?mode=ro',uri=True);c.row_factory=sqlite3.Row;c.execute('PRAGMA query_only=ON');return c

def presentation(r):
 kind=int(r['message_type'])&0xffffffff
 text=r['content'] or '';title='';duration=None
 xml=text[text.find('<'):] if '<' in text else ''
 if xml and '<!DOCTYPE' not in xml and '<!ENTITY' not in xml:
  try:
   root=ET.fromstring(xml)
   title=root.findtext('.//title') or root.findtext('.//appname') or ''
   voice=root.find('.//voicemsg')
   if voice is not None:duration=voice.get('voicelength')
  except (ET.ParseError,ValueError):pass
 labels={3:'图片',34:'语音',42:'名片',43:'视频',47:'表情',48:'位置',49:'文件 / 分享',50:'通话记录',10000:'系统消息'}
 return {'kind':kind,'text':text if kind in (1,10000) else title or labels.get(kind,'未解析消息'),'duration':duration}

class Handler(BaseHTTPRequestHandler):
 server_version='LocalReadOnly/1'
 def log_message(self,*a):pass # No message text, search strings or paths in logs.
 def end_headers(self):
  self.send_header('X-Content-Type-Options','nosniff');self.send_header('Cache-Control','no-store')
  self.send_header('Referrer-Policy','no-referrer');self.send_header('Cross-Origin-Resource-Policy','same-origin')
  self.send_header('Content-Security-Policy',"default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self'; media-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
  super().end_headers()
 def fail(self,n):self.send_response(n);self.send_header('Content-Length','0');self.end_headers()
 def guard(self):
  expected=f'{self.connection.getsockname()[0]}:{self.server.server_port}'
  if self.headers.get('Host')!=expected:return False
  if self.headers.get('Origin') not in (None,'http://'+expected):return False
  if self.headers.get('Sec-Fetch-Site') not in (None,'same-origin','none'):return False
  return True
 def do_POST(self):self.fail(405)
 do_PUT=do_POST;do_DELETE=do_POST;do_PATCH=do_POST;do_OPTIONS=do_POST
 def do_HEAD(self):self.do_GET()
 def json(self,data):
  b=json.dumps(data,ensure_ascii=False).encode();self.send_response(200);self.send_header('Content-Type','application/json; charset=utf-8');self.send_header('Content-Length',str(len(b)));self.end_headers()
  if self.command!='HEAD':self.wfile.write(b)
 def file(self,p,mime,download=False):
  size=p.stat().st_size;start=0;end=size-1;status=200
  rg=self.headers.get('Range')
  if rg:
   m=re.fullmatch(r'bytes=(\d*)-(\d*)',rg)
   if not m or not any(m.groups()):return self.fail(416)
   if not m[1]:start=max(0,size-int(m[2]))
   else:start=int(m[1]);end=min(end,int(m[2])) if m[2] else end
   if start>end or start>=size:return self.fail(416)
   status=206
  self.send_response(status);self.send_header('Content-Type',mime);self.send_header('Accept-Ranges','bytes');self.send_header('Content-Length',str(end-start+1))
  if status==206:self.send_header('Content-Range',f'bytes {start}-{end}/{size}')
  if download:self.send_header('Content-Disposition','attachment; filename="attachment'+p.suffix+'"')
  self.end_headers()
  if self.command=='HEAD':return
  with p.open('rb') as f:
   f.seek(start);remaining=end-start+1
   while remaining:
    data=f.read(min(65536,remaining))
    if not data:break
    self.wfile.write(data);remaining-=len(data)
 def do_GET(self):
  if not self.guard():return self.fail(403)
  try:self.route()
  except (ValueError,KeyError,OverflowError):self.fail(400)
  except (BrokenPipeError,ConnectionResetError):pass
 def route(self):
  if len(self.path)>8192:return self.fail(414)
  u=urlsplit(self.path);path=unquote(u.path)
  if u.scheme or u.netloc:return self.fail(400)
  q=parse_qs(u.query,keep_blank_values=True)
  if any(len(v)!=1 for v in q.values()):return self.fail(400)
  if path in ('/','/app.js','/style.css','/inline_voice.js','/inline_voice.css'):
   if q:return self.fail(400)
   name='index.html' if path=='/' else path[1:]
   mime='text/html' if path=='/' else 'text/css' if name.endswith('.css') else 'text/javascript'
   return self.file(ROOT/name,mime+'; charset=utf-8')
  with connect() as db:
   if path=='/api/voice-links':
    if q:return self.fail(400)
    return self.json([json.loads(r[0]) for r in db.execute('SELECT link_json FROM voice_links')])
   if path=='/api/conversations':
    if q:return self.fail(400)
    return self.json([dict(r) for r in db.execute('select * from conversations order by last_time desc')])
   if path=='/api/voice-archive':
    if set(q)!={'conversation'}:return self.fail(400)
    peer=q['conversation'][0]
    if peer not in PEERS:return self.fail(404)
    rows=db.execute('''SELECT v.sha256,v.duration_ms,v.attribution,a.size FROM voice_archive v JOIN media_assets a USING(sha256) WHERE v.conversation=? ORDER BY v.sha256''',(peer,)).fetchall()
    return self.json({'mapping':'conversation_only_not_message_mapping','items':[dict(r) for r in rows]})
   if path=='/api/messages':
    if set(q)-{'conversation','before','limit','q'}:return self.fail(400)
    peer=q['conversation'][0]
    if peer not in PEERS:return self.fail(404)
    limit=int(q.get('limit',['60'])[0]);before=int(q.get('before',[str(2**63-1)])[0]);term=q.get('q',[''])[0]
    if not 1<=limit<=200 or len(term)>200 or before<0:return self.fail(400)
    # Stable rowid cursor in canonical chronological order, not timestamp-only.
    sql='''WITH ordered AS (SELECT m.*, row_number() OVER (ORDER BY m.create_time,m.source,m.generation,m.table_name,m.local_id) AS ordinal FROM current_messages m WHERE conversation=?) SELECT * FROM ordered WHERE ordinal<?'''
    # View rowid is NULL; identity is the original composite key, ordinal is snapshot-stable.
    args=[peer,before]
    if term:sql+=' AND instr(lower(content),lower(?))>0';args.append(term)
    sql+=' ORDER BY ordinal DESC LIMIT ?';args.append(limit+1)
    rows=[dict(r) for r in db.execute(sql,args)];more=len(rows)>limit;rows=rows[:limit]
    for r in rows:
     r.pop('identity_rowid',None) # Keep raw_json for bounded metadata diagnostics only.
     r['local_id']=str(r['local_id']);r['server_id']=str(r['server_id']);r['message_type']=str(r['message_type'])
     assets=db.execute('select a.*,mm.role,mm.preferred from message_media mm join media_assets a on mm.sha256=a.sha256 where mm.source=? and mm.generation=? and mm.table_name=? and mm.local_id=? order by mm.preferred desc,a.width*a.height desc,a.size desc',tuple(r[c] for c in IDENT)).fetchall()
     r['media']=[{k:a[k] for k in ('sha256','format','size','width','height','displayable','role','preferred')} for a in assets]
     r['rich']=parse_message(r,r['media']);r.pop('raw_json',None)
     r['presentation']=({'kind':49,'text':r['rich']['title'] or r['rich']['label'],'duration':None} if r['rich'] else presentation(r));r['direction']='self' if r['sender']==SELF_ID else 'peer' if r['sender']==peer else 'unknown'
    return self.json({'messages':list(reversed(rows)),'next_cursor':str(rows[-1]['ordinal']) if rows and more else None,'has_more':more})
   m=re.fullmatch('/media/([a-f0-9]{64})',path)
   if m:
    if q:return self.fail(400)
    a=db.execute('select * from media_assets where sha256=?',(m[1],)).fetchone()
    if not a:return self.fail(404)
    candidate=ROOT/a['path'];p=candidate.resolve()
    if candidate.is_symlink() or not p.is_relative_to((ROOT/'media').resolve()) or not p.is_file():return self.fail(403)
    safe={'jpeg':'image/jpeg','png':'image/png','gif':'image/gif','webp':'image/webp','iso_bmff':'video/mp4','wav':'audio/wav'}
    mime=safe.get(a['format'],'application/octet-stream')
    return self.file(p,mime,a['format'] not in safe)
  self.fail(404)
