#!/usr/bin/env python3
"""Explicit offline conversions and narrow authorized VoiceInfo reads. Never initializes sync."""
import argparse,hashlib,json,os,subprocess,tempfile,wave,sys
from pathlib import Path
os.umask(0o077)

def run(args):
    r=subprocess.run([str(x) for x in args],capture_output=True,timeout=600)
    if r.returncode:raise RuntimeError('Offline tool failed; payload suppressed')
    return r.stdout

def probe_video(p):
    j=json.loads(run(['ffprobe','-v','error','-show_streams','-show_format','-of','json',p]))
    run(['ffmpeg','-v','error','-xerror','-i',p,'-f','null','-'])
    v=[s for s in j['streams'] if s['codec_type']=='video'];a=[s for s in j['streams'] if s['codec_type']=='audio']
    if not v or float(j['format'].get('duration',0))<=0:raise ValueError('Invalid video')
    return {'valid':True,'width':v[0]['width'],'height':v[0]['height'],'browser_codec_compatible':all(s.get('codec_name')=='h264' and s.get('pix_fmt')=='yuv420p' for s in v) and all(s.get('codec_name')=='aac' for s in a)}

def save(root,data,ext):
    sha=hashlib.sha256(data).hexdigest();p=root/(sha+'.'+ext)
    if p.exists():
        if p.read_bytes()!=data:raise ValueError('Existing SHA file corrupt')
    else:
        with p.open('xb') as f:f.write(data)
    return {'path':p.name,'sha256':sha}

def main():
    p=argparse.ArgumentParser(description=__doc__);s=p.add_subparsers(dest='command',required=True)
    for name in ('silk','video'):
        q=s.add_parser(name);q.add_argument('--input',required=True,type=Path);q.add_argument('--output',required=True,type=Path)
        if name=='silk':q.add_argument('--decoder',required=True,type=Path,help='Existing trusted SILK SDK decoder binary (not installed by this tool)')
    q=s.add_parser('voice-read');q.add_argument('--account-root',required=True,type=Path);q.add_argument('--keychain-identity',required=True);q.add_argument('--authorized',action='store_true',required=True)
    q.add_argument('--conversation',required=True);q.add_argument('--server-id',action='append',required=True,type=int);q.add_argument('--output',required=True,type=Path)
    a=p.parse_args();root=a.output.resolve();root.mkdir(mode=0o700,parents=True,exist_ok=True)
    if a.command=='voice-read':
        dbpath=a.account_root.resolve()/'message/media_0.db'
        if not dbpath.is_file():raise ValueError('Explicit media_0.db absent')
        sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
        from keychain_store import Keychain
        from cipher_reader import Connection
        secret=None;items=[]
        try:
            secret=Keychain().get(a.keychain_identity)
            with Connection(dbpath,secret,readonly=True) as db:
                secret=None
                cols={t:[r['name'] for r in db.execute('PRAGMA table_info('+t+')')] for t in ('Name2Id','VoiceInfo')}
                if 'user_name' not in cols['Name2Id'] or not {'svr_id','voice_data','chat_name_id'}.issubset(cols['VoiceInfo']):raise ValueError('Unsupported VoiceInfo schema')
                names=db.execute('SELECT rowid AS id FROM Name2Id WHERE user_name=?',(a.conversation,))
                if len(names)!=1:raise ValueError('Nonunique conversation')
                chat=names[0]['id'];db.execute('BEGIN')
                rows=db.execute('SELECT svr_id,voice_data FROM VoiceInfo WHERE chat_name_id=? AND svr_id IN ('+','.join('?' for _ in a.server_id)+')',(chat,*a.server_id))
                if len({r['svr_id'] for r in rows})!=len(rows):raise ValueError('Duplicate server ID')
                for r in rows:
                    if not isinstance(r['voice_data'],bytes):raise ValueError('Expected BLOB')
                    item=save(root,r['voice_data'],'silk');item.update(conversation=a.conversation,server_id=str(r['svr_id']),chat_name_id=chat);items.append(item)
                db.execute('ROLLBACK')
        finally:secret=None
        report={'schema':1,'rows':items,'requested_count':len(a.server_id),'found_count':len(items)}
    else:
        original=save(root,a.input.read_bytes(),'silk' if a.command=='silk' else 'mp4')
        with tempfile.TemporaryDirectory(dir=root) as d:
            temp=Path(d)
            if a.command=='silk':
                pcm=temp/'audio.pcm';run([a.decoder.resolve(),a.input.resolve(),pcm,'-Fs_API','24000','-quiet'])
                raw=pcm.read_bytes()
                if not raw or len(raw)%2:raise ValueError('Invalid PCM')
                converted=temp/'audio.wav'
                with wave.open(str(converted),'wb') as w:w.setnchannels(1);w.setsampwidth(2);w.setframerate(24000);w.writeframes(raw)
                result=save(root,converted.read_bytes(),'wav')
            else:
                probe_video(a.input);converted=temp/'compatible.mp4'
                run(['ffmpeg','-v','error','-i',a.input.resolve(),'-map','0:v:0','-map','0:a?','-c:v','libx264','-pix_fmt','yuv420p','-crf','18','-c:a','aac','-movflags','+faststart',converted])
                if not probe_video(converted)['browser_codec_compatible']:raise ValueError('Conversion incompatible')
                result=save(root,converted.read_bytes(),'mp4')
        report={'original':original,'converted':result,'mapping':'not_inferred; supply exact message manifest'}
    dest=root/'adapter-report.json'
    if dest.exists():raise ValueError('Report exists; choose fresh output directory')
    dest.write_text(json.dumps(report,indent=2));print(json.dumps({'status':'complete','report':'adapter-report.json'}))
if __name__=='__main__':
    try:main()
    except Exception as e:print(json.dumps({'status':'blocked','error_type':type(e).__name__}),file=sys.stderr);sys.exit(1)
