"""Read-only consistency check of ONE conversation: collector source vs archive vs the served web API.

  python3 check_conversation.py <conversation_id> [--out <file.json>] [--port 8876]

Layers (each reported separately):
  messages  every live source message (current generations) appears in the API exactly once with the
            same server_id, type, create_time and content; archive-only rows are listed (kept by design).
  media     every media item the API lists is fetched over HTTP: full SHA-256, size, and for images a
            full decode with the declared pixels. Attachment-bearing messages without usable media are
            listed by type with a reason hint (image: whether local V2 variants exist); a video counts only
            with a preferred, displayable MP4.
Exit status 1 when any mismatch is found. Prints counts only, never message text.
"""
import argparse,datetime,hashlib,io,json,sqlite3,sys,urllib.parse,urllib.request
from pathlib import Path
ROOT=Path('/Volumes/Data/wechat-sync');SOURCE=Path(json.loads((ROOT/'collector/generation-profile.json').read_text())['source'])
KINDS={3:'image',34:'voice',43:'video',47:'sticker',49:'app'}

def ro(p):
    c=sqlite3.connect('file:'+str(p)+'?mode=ro',uri=True);c.execute('PRAGMA query_only=ON');return c

def api_messages(base,conv):
    out=[];before=None
    while True:
        q={'conversation':conv,'limit':'200'}
        if before is not None:q['before']=str(before)
        d=json.load(urllib.request.urlopen(base+'/api/messages?'+urllib.parse.urlencode(q),timeout=60))
        out.extend(d['messages'])
        if not d['has_more']:return out
        before=d['next_cursor']

def appmsg_type(content):
    import re
    m=re.search(r'<type>(\d+)</type>',content or '');return int(m[1]) if m else None

def main():
    ap=argparse.ArgumentParser();ap.add_argument('conversation');ap.add_argument('--out');ap.add_argument('--port',default='8876');a=ap.parse_args()
    base='http://127.0.0.1:'+a.port;conv=a.conversation;problems=[]
    s=ro(SOURCE);s.execute('BEGIN')
    src={}
    for r in s.execute('select m.server_id,m.message_type,m.create_time,m.content,m.deleted from messages m join sources g using(source,generation) where m.conversation=?',(conv,)):
        if r[4]:continue
        src.setdefault(str(r[0]),[]).append(r)
    s.rollback()
    dup_src=[k for k,v in src.items() if len(v)>1]
    msgs=api_messages(base,conv);api={}
    for m in msgs:api.setdefault(m['server_id'],[]).append(m)
    dup_api=[k for k,v in api.items() if len(v)>1]
    missing=[k for k in src if k not in api];extra=[k for k in api if k not in src]
    diff=[]
    for k,(r,) in ((k,v[:1]) for k,v in src.items() if k in api):
        m=api[k][0]
        if (int(m['message_type']),m['create_time'],m['content'])!=(r[1],r[2],r[3]):diff.append(dict(server_id=k,fields=[f for f,x,y in (('type',int(m['message_type']),r[1]),('time',m['create_time'],r[2]),('content',m['content'],r[3])) if x!=y]))
    ordinals=[m['ordinal'] for m in msgs];order_ok=sorted(ordinals)==list(range(1,len(ordinals)+1))
    if missing:problems.append('source messages missing from web')
    if diff:problems.append('web differs from source')
    if dup_api:problems.append('duplicate server_id in web')
    # media layer
    fetched={};media_bad=[];no_media={}
    for m in msgs:
        t=int(m['message_type'])&0xffffffff
        for x in m['media']:
            h=x['sha256']
            if h not in fetched:
                try:
                    b=urllib.request.urlopen(base+'/media/'+h,timeout=60).read();ok=hashlib.sha256(b).hexdigest()==h and len(b)==x['size']
                    if ok and x['format']=='iso_bmff':ok=b[4:8]==b'ftyp'
                    if ok and x['format'] in ('jpeg','png') and x['displayable']:
                        from PIL import Image
                        with Image.open(io.BytesIO(b)) as im:im.load();ok=im.size==(x['width'],x['height'])
                    fetched[h]=ok
                except Exception:fetched[h]=False
            if not fetched[h]:media_bad.append(dict(server_id=m['server_id'],sha256=h))
        usable=([x for x in m['media'] if x['displayable'] and x['preferred'] and x['format']=='iso_bmff'] if t==43 else
                [x for x in m['media'] if x['displayable'] or x['role']=='attachment_original']) or ([1] if m.get('voice_link') else [])
        need=t in (3,34,43) or (t==49 and appmsg_type(m['content']) in (6,))
        if need and not usable:
            no_media.setdefault(KINDS.get(t,str(t))+('/file' if t==49 else ''),[]).append(m['server_id'])
    imgs=[m for m in msgs if int(m['message_type'])==3]
    best=lambda m:max((x['width']*x['height'] for x in m['media'] if x['displayable'] and x['format'] in ('jpeg','png')),default=0)
    thumb_only=[m['server_id'] for m in imgs if m['media'] and all(x['role']=='thumbnail' for x in m['media'] if x['displayable'])]
    if media_bad:problems.append('media fetch/SHA/decode failures')
    r=dict(conversation=conv,checked_at=datetime.datetime.now().isoformat(timespec='seconds'),
        messages=dict(source_live=len(src),web=len(msgs),missing_in_web=len(missing),web_only=len(extra),content_mismatch=len(diff),duplicate_source=len(dup_src),duplicate_web=len(dup_api),ordered=order_ok),
        media=dict(items=sum(len(m['media']) for m in msgs),unique_files=len(fetched),fetch_ok=sum(fetched.values()),failures=len(media_bad),
                   images=len(imgs),images_with_large=sum(1 for m in imgs if any(x['role']!='thumbnail' and x['displayable'] for x in m['media'])),images_thumbnail_only=len(thumb_only),
                   without_usable_media={k:len(v) for k,v in no_media.items()}),
        problems=problems,detail=dict(missing=missing[:50],web_only=extra[:50],mismatch=diff[:50],media_failures=media_bad[:50],without_usable_media=no_media,thumbnail_only=thumb_only))
    out=json.dumps(r,ensure_ascii=False,sort_keys=True)
    if a.out:Path(a.out).write_text(out+'\n')
    print(json.dumps({k:r[k] for k in ('messages','media','problems')},ensure_ascii=False,sort_keys=True))
    sys.exit(1 if problems else 0)
if __name__=='__main__':main()
