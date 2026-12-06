"""Exact, bounded manifest importer. No implicit media discovery or network."""
import hashlib,json,sqlite3,wave,io
from pathlib import Path
import incremental as inc
from wxv2 import validate_image

def import_manifest(root,path):
    doc=json.loads(path.read_text())
    if doc.get('schema')!=1 or not isinstance(doc.get('items'),list):raise ValueError('Manifest schema must be 1')
    cfg=json.loads((root/'viewer-config.json').read_text()); prepared=[]
    for item in doc['items']:
        identity=item['message']
        if identity['conversation'] not in cfg['peers']:raise ValueError('Out of scope')
        p=(path.parent/item['path']).resolve()
        if not p.is_relative_to(path.parent) or not p.is_file():raise ValueError('Manifest path escapes its directory')
        data=p.read_bytes();sha=hashlib.sha256(data).hexdigest()
        if sha!=item['sha256']:raise ValueError('SHA mismatch')
        fmt=item['format'];val={};e=item['evidence'];role=item['role']
        if fmt in ('png','jpeg'):
            val=validate_image(data)
            if val['format']!=fmt or not val['ok']:raise ValueError('Invalid image')
        elif fmt=='wav':
            with wave.open(io.BytesIO(data)) as w:
                if w.getnframes()<=0:raise ValueError('Empty WAV')
                val={'valid':True}
            original=(path.parent/item['original_path']).resolve()
            if not original.is_relative_to(path.parent):raise ValueError('Original escapes manifest directory')
            raw=original.read_bytes()
            if hashlib.sha256(raw).hexdigest()!=item['source_sha256']:raise ValueError('Source BLOB SHA mismatch')
            if e.get('method')!='VoiceInfo_chat_name_id_svr_id_and_silk_sha256' or e.get('conversation')!=identity['conversation'] or str(e.get('svr_id'))!=str(identity['server_id']) or e.get('source_sha256')!=item['source_sha256'] or e.get('wav_sha256')!=sha or not isinstance(e.get('chat_name_id'),int) or e['chat_name_id']<1:raise ValueError('Exact voice evidence required')
        elif fmt=='iso_bmff':
            from media_adapter import probe_video
            val=probe_video(p)
            val['full_decode_verified']=True
            val['valid']=val['browser_codec_compatible']
            if role=='video_compatible' and not val['browser_codec_compatible']:raise ValueError('Not H264/AAC compatible')
        elif fmt not in ('wxgf','silk','wechat_v2_encrypted'):raise ValueError('Unsupported manifest format')
        if fmt!='wav':
            if e.get('method')!='exact_message_identity_sha256':raise ValueError('Explicit identity/SHA provenance required')
        if role=='video_compatible':
            originals=[x for x in doc['items'] if x.get('sha256')==item.get('original_sha256') and x.get('role')=='video_original' and x.get('message')==identity and x.get('format')=='iso_bmff']
            if len(originals)!=1:raise ValueError('Compatible copy requires exact original in same manifest')
        prepared.append((item,data,val))
    with inc.writer(root),sqlite3.connect(root/'chat.sqlite') as db:
        db.row_factory=sqlite3.Row;db.execute('PRAGMA foreign_keys=ON');db.execute('BEGIN IMMEDIATE')
        db.execute('CREATE TABLE IF NOT EXISTS av_preferences(source TEXT,generation TEXT,table_name TEXT,local_id INTEGER,sha256 TEXT,role TEXT,PRIMARY KEY(source,generation,table_name,local_id))')
        for item,data,val in prepared:
            m=item['message'];key=tuple(m[k] for k in inc.ID)
            row=db.execute('SELECT * FROM messages WHERE '+inc.WHERE,key).fetchone()
            if not row or any(str(row[k])!=str(m[k]) for k in (*inc.ID,'conversation','server_id','fingerprint')):raise ValueError('Stale/ambiguous message identity')
            inc.add_media(db,root,key,data,item['format'],item['role'],val,item['evidence'])
            if item['format']=='wav':
                raw=(path.parent/item['original_path']).read_bytes()
                inc.add_media(db,root,key,raw,'silk','voice_original',{},item['evidence'])
                db.execute('UPDATE media_assets SET displayable=1 WHERE sha256=?',(item['sha256'],))
                link={k:item[k] for k in ('message','sha256','source_sha256','evidence')}
                db.execute('INSERT OR REPLACE INTO voice_links VALUES(?,?)',(json.dumps(key),json.dumps(link)))
            if item['format']=='iso_bmff' and val['browser_codec_compatible']:
                previous=db.execute('SELECT a.width*a.height FROM av_preferences v JOIN media_assets a USING(sha256) WHERE '+ ' AND '.join('v.'+k+'=?' for k in inc.ID),key).fetchone()
                area=val['width']*val['height']
                if not previous or area>=previous[0]:db.execute('INSERT OR REPLACE INTO av_preferences VALUES(?,?,?,?,?,?)',(*key,item['sha256'],item['role']))
        inc.prefer(db)
        if db.execute('PRAGMA foreign_key_check').fetchall():raise ValueError('Foreign keys failed')
    return {'status':'committed','manifest_items':len(prepared)}
