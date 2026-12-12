"""Reusable, append-only local media sync: image thumbnails + large images (V2 decrypted in memory)
and file attachments (appmsg type 6) for exact messages.

plan     read-only: locate the message's exact _t/.dat/_h.dat files, decrypt V2 in memory
         (key from kvcomm directory entry NAMES + account name; never persisted), prove each
         decoded variant against the message's own declaration, freeze a plan in validation/.
publish  under both original locks and the media session: re-prove every pending variant from
         the exact local ciphertext, place content-addressed files, append edges with media and
         target receipts per item (parent modes absent / waiting / parent, as reviewed_image_batch).
verify   read-only: committed prefix and scope projections.

Proofs (nothing else is admitted). Files: exact _t/.dat/_h.dat and _t_M/_M/_h_M.dat of the message stem;
V2 is decrypted in memory, plain JPEG/PNG copies are read as is.
  thumbnail                  pixels == declared cdnthumbwidth/height (and cdnthumblength)
  thumbnail_length           exact thumbnail locator, bytes == declared non-zero cdnthumblength, pixels have the
                             declared cdnthumbwidth:height shape (|w*H-h*W| <= max(W,H,w,h)); WeChat stores scaled thumbs
  declared                   MD5 + byte length == a declared md5/length field pair
  locator_length             exact locator file with exactly the declared length (normal) / hdlength (hd)
  *_container                same two rules applied to a decrypted wxgf; HEVC (colour, or colour + 8-bit
                             alpha) -> PNG via pinned ffmpeg, single frame per stream, bounded size
  appmsg_md5_totallen        file attachment at msg/file/<month>/<title or md5.ext> with the declared md5 + totallen
                             (ZIP must pass CRC and an expansion bound); registered non-displayable, attachment_original
  videomsg_md5_length        video at msg/video/<month>/<stem>.mp4 (md5+length) or <stem>_raw.mp4 (rawmd5+rawlength),
                             stem from packed_info; video_original. H.264+AAC is displayable as is; otherwise the pinned
                             ffmpeg transcodes to H.264/AAC twice, both outputs must be byte-identical (video_compatible)
  videomsg_locator_length    same exact locator with exactly the declared length/rawlength but a different or absent
                             MD5 (WeChat remuxes on manual download, byte size preserved); md5-exact proofs always win,
                             raw wins within a tier; same probe/transcode rules apply
Only variants with more pixels than the message's current best displayable image are added;
existing edges, preferred flags and parent receipts are never changed.
Cross-stem hardlinks (WeChat deduplicates identical content across chats into one inode): the variant
bytes are still read at the exact locator, but only content-MD5-bound proofs (declared / *_container)
admit them; locator_length / thumbnail* on a cross-linked inode stay refused. Content-identical
messages then share one SHA-addressed asset, which is the association the hardlink implies.
"""
import argparse,base64,ctypes,datetime,hashlib,io,math,os,re,shutil,stat,subprocess,sys,tempfile,time
from pathlib import Path
from contextlib import closing,ExitStack
from production_fast_core import ROOT,Ledger,digest,encode,held_locks,path_ok,release_root,require,ro,strict,fsync_dir,RESERVE
from production_deploy import SOURCE,TARGET,MEDIA,WORKER,LEDGERS
from production_rollback import check_idle
from media_lifecycle import assert_current,checkpoint_media,cp_read,pins,session
from generation_versions import packed
from importer import begin,finish,exact_insert,token
from candidate import WHERE,budget,read_bytes
from image_contract import inspect
from voice_batch import SessionLedger
from reviewed_image_batch import Index,decl,declared,stem,decoded_container
from production_row_contract import validate_row
from generation_versions import prior_alias,reconstruct,sha
import zipfile
from xml.etree import ElementTree as ET

NAME='image_v2_sync.py';KIND='image_v2_sync_v1'
KV=Path('/Users/sun/Library/Containers/com.tencent.xinWeChat/Data/Documents/app_data/net/kvcomm')
V2=b'\x07\x08V2\x08\x07';MIB=1024**2;LIMIT=85*MIB
TOOLS={n:Path('/opt/homebrew/bin')/n for n in ('ffprobe','ffmpeg')}
H=lambda b:hashlib.sha256(b).hexdigest()
LARGE=[('md5','length'),('md5','hdlength'),('hdmd5','hdlength'),('origmd5','origlength'),('origmd5','hdlength')]

# ---------- V2 decoding (layout identical to skill wxv2.parse_layout/decrypt_v2) ----------
_cc=None
def _aes_ecb(key,ct):
    global _cc
    if _cc is None:
        _cc=ctypes.CDLL('/usr/lib/system/libcommonCrypto.dylib').CCCrypt
        _cc.argtypes=[ctypes.c_uint32]*3+[ctypes.c_void_p,ctypes.c_size_t,ctypes.c_void_p,ctypes.c_void_p,ctypes.c_size_t,ctypes.c_void_p,ctypes.c_size_t,ctypes.POINTER(ctypes.c_size_t)];_cc.restype=ctypes.c_int32
    out=ctypes.create_string_buffer(len(ct));n=ctypes.c_size_t()
    require(_cc(1,0,2,key,len(key),None,ct,len(ct),out,len(out),ctypes.byref(n))==0 and n.value==len(ct),'AES-ECB failed')
    return out.raw[:n.value]

def decrypt_v2(data,key,xor):
    """Raises ValueError for any non-matching layout/key."""
    if len(data)<31 or data[:6]!=V2:raise ValueError('not V2')
    aes,tail=int.from_bytes(data[6:10],'little'),int.from_bytes(data[10:14],'little')
    if data[14]!=1 or tail>0x100000 or aes==0 or aes%16:raise ValueError('unsupported V2 layout')
    end=15+aes+16;xs=len(data)-tail if tail else len(data)
    if end>len(data) or xs<end:raise ValueError('V2 regions overlap')
    pt=_aes_ecb(key,data[15:end]);pad=pt[-1]
    if not 1<=pad<=16 or pt[-pad:]!=bytes([pad])*pad or len(pt)-pad!=aes:raise ValueError('wrong key')
    return pt[:-pad]+data[end:xs]+bytes(b^xor for b in data[xs:])

def keys_for(account):
    """Candidate (xor, aes) pairs; derived in memory only from directory entry names."""
    names=[account.name]+([account.name.rsplit('_',1)[0]] if '_' in account.name else [])
    out=[]
    for p in KV.iterdir():
        m=re.search(r'key_(?:reportnow_)?(\d+)_',p.name)
        if m and int(m[1])>0:
            code=int(m[1])
            for n in names:
                pair=(code&255,hashlib.md5(f'{code}{n}'.encode()).hexdigest()[:16].encode())
                if pair not in out:out.append(pair)
    require(out,'no V2 key candidates');return out

def plaintext(data,keys):
    for x,k in keys:
        try:c=decrypt_v2(data,k,x)
        except ValueError:continue
        if c[:3]==b'\xff\xd8\xff' or c[:8]==b'\x89PNG\r\n\x1a\n' or c[:4]==b'wxgf':return c
    return None

# ---------- exact local variants ----------
def account():
    cfg=strict((WORKER.parent/'config.json').read_text());profile=strict(path_ok(ROOT/'collector/generation-profile.json').read_text())
    a=Path(cfg['account']).parent
    require(cfg['output']==profile['source']==str(path_ok(SOURCE)) and Path(cfg['account'])==a/'db_storage' and a.resolve(strict=True)==a and a.name==profile['account'],'account binding')
    return a

def variant_dir(acct,row):
    return acct/'msg'/'attach'/hashlib.md5(row[5].encode()).hexdigest()/datetime.datetime.fromtimestamp(row[7]).strftime('%Y-%m')/'Img'

# (role, exact file suffix). WeChat also writes plain JPEG/PNG copies under the _M names.
VARIANTS=(('thumbnail','_t.dat'),('normal','.dat'),('hd','_h.dat'),('thumbnail','_t_M.dat'),('normal','_M.dat'),('hd','_h_M.dat'))
ROLE=dict((s,r) for r,s in VARIANTS)
class Linked(bytes):
    """Exact-locator variant bytes whose inode is also linked from outside this stem's own variant set (WeChat
    deduplicates identical content across chats by hardlinking). Admitted only for proof kinds that bind the full
    decrypted content cryptographically (declared / declared_container); publish re-reads and re-proves the exact
    bytes in-lock, so a later foreign-side change fails the re-proof loudly instead of corrupting the archive.
    Content-identical messages then share the same SHA-addressed asset: the association WeChat implies."""
def read_variant(d,st_name,suffix):
    """Exact file; same-stem variant hardlinks are normal (WeChat links .dat/_h.dat). Cross-stem links come back
    as Linked and are filtered by proof kind in observe(); never auto-admitted on location/length alone."""
    require(suffix in ROLE,'unknown variant suffix');p=d/(st_name+suffix)
    if not os.path.lexists(p):return None
    require(p.parent.resolve(strict=True)==p.parent,'redirected variant directory')
    st=p.lstat()
    if not stat.S_ISREG(st.st_mode) or not 0<st.st_size<=LIMIT:return 'unsupported_inode_or_size'
    sib=[q for q in (d/(st_name+x) for x in ROLE) if os.path.lexists(q) and (q.lstat().st_dev,q.lstat().st_ino)==(st.st_dev,st.st_ino)]
    foreign=st.st_nlink-len(sib)
    with os.fdopen(os.open(p,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK),'rb') as f:
        fs=os.fstat(f.fileno());require((fs.st_dev,fs.st_ino,fs.st_size)==(st.st_dev,st.st_ino,st.st_size),'variant changed');b=f.read(st.st_size+1)
    require(len(b)==st.st_size,'variant changed while reading')
    if foreign>0:o=Linked(b);o.foreign=foreign;return o
    return b

def tool_pins():
    return {n:H(p.resolve(strict=True).read_bytes()) for n,p in TOOLS.items()}

VPS=b'\x00\x00\x00\x01\x40\x01'
def _hevc_png(stream,tools):
    """One bounded single-frame HEVC stream -> (png bytes, pix_fmt). Same limits as reviewed_image_batch."""
    def run(args):
        p=__import__('subprocess').run(args,input=stream,stdout=-1,stderr=-1,timeout=15);require(p.returncode==0 and not p.stderr.strip(),'offline decoder refused stream');return p.stdout
    a=['-v','error','-max_alloc','134217728','-protocol_whitelist','pipe','-threads','1','-max_pixels','24000000']
    pr=strict(run([tools['ffprobe'],*a,'-f','hevc','-count_frames','-show_entries','stream=codec_type,codec_name,width,height,pix_fmt,nb_read_frames','-of','json','-i','pipe:0']).decode()).get('streams',[])
    require(len(pr)==1 and pr[0].get('codec_name')=='hevc' and pr[0].get('nb_read_frames')=='1' and 0<pr[0]['width']*pr[0]['height']<=24000000 and pr[0].get('pix_fmt') in ('yuv420p','yuvj420p','yuv444p','yuvj444p','yuv422p','yuvj422p','gray'),'not a verified single 8-bit frame')
    out=run([tools['ffmpeg'],'-nostdin',*a,'-xerror','-err_detect','explode','-f','hevc','-i','pipe:0','-map','0:v:0','-frames:v','1','-threads','1','-pix_fmt','gray' if pr[0]['pix_fmt']=='gray' else 'rgb24','-c:v','png','-f','image2pipe','pipe:1'])
    return out,pr[0]['pix_fmt']

def decode_container(blob,tools):
    """wxgf -> PNG. One colour stream, or colour + 8-bit alpha stream (split at the two VPS NAL starts)."""
    require(blob[:4]==b'wxgf' and len(blob)<=32*MIB,'container bound')
    cuts=[i for i in range(len(blob)) if blob.startswith(VPS,i)]
    if len(cuts)==1:return decoded_container(blob,tools)
    require(len(cuts)==2,'unsupported stream count')
    parts=[_hevc_png(blob[cuts[0]:cuts[1]],tools),_hevc_png(blob[cuts[1]:],tools)]
    colour=[b for b,f in parts if f!='gray'];alpha=[b for b,f in parts if f=='gray'];require(len(colour)==len(alpha)==1,'colour/alpha pair required')
    from PIL import Image
    with Image.open(io.BytesIO(colour[0])) as c,Image.open(io.BytesIO(alpha[0])) as m:
        c.load();m.load();require(c.size==m.size and c.mode=='RGB' and m.mode=='L','colour/alpha geometry')
        if m.getextrema()==(255,255):return colour[0]
        o=io.BytesIO();rgba=c.copy();rgba.putalpha(m);rgba.save(o,format='PNG');return o.getvalue()

def large_proof(kv,role,md,n):
    pair=next(([f,g] for f,g in LARGE if declared(kv,md,n,f,g)),None)
    if pair:return dict(kind='declared',field=pair[0],length_field=pair[1])
    # Exact message locator + exactly the declared byte length of that variant (reviewed_image_batch 'cipher' rule).
    lf='hdlength' if role=='hd' else 'length'
    if kv.get(lf,'')==str(n) and n>0:return dict(kind='locator_length',length_field=lf)
    return None

def thumb_length_aspect(kv,meta,n):
    """Declared cdnthumblength == n exactly (non-zero) and pixels have the declared shape within one pixel of rounding
    (at the larger of the two scales: WeChat stores both down- and up-scaled thumbs). 0x0 declarations have no shape: refused."""
    L,W,Hd=(str(kv.get(k) or '') for k in ('cdnthumblength','cdnthumbwidth','cdnthumbheight'))
    if not (L.isascii() and W.isascii() and Hd.isascii() and L.isdigit() and W.isdigit() and Hd.isdigit()):return False
    L,W,Hd=int(L),int(W),int(Hd);w,h=meta['width'],meta['height']
    return L>0 and L==n and W>0 and Hd>0 and w>0 and h>0 and abs(w*Hd-h*W)<=max(W,Hd,w,h)  # one pixel at the larger image's scale

def prove(kv,role,plain,tools):
    """Return (bytes, fmt, meta, proof) for a displayable proven image, or (None, reason)."""
    if plain[:4]==b'wxgf':
        if role=='thumbnail':return None,'thumbnail_container'
        pf=large_proof(kv,role,hashlib.md5(plain).hexdigest(),len(plain))
        if pf is None:return None,'container_not_declared'
        try:png=decode_container(plain,tools)
        except Exception:return None,'container_decode_refused'
        try:meta=inspect(png,'png')
        except (ValueError,OSError,SyntaxError):return None,'container_png_invalid'
        pf.update(kind=pf['kind']+'_container',variant=role,container_sha=H(plain));return (png,'png',meta,pf),None
    fmt='jpeg' if plain[:3]==b'\xff\xd8\xff' else 'png'
    try:meta=inspect(plain,fmt)
    except (ValueError,OSError,SyntaxError,KeyError):return None,'decode_failed'
    md,n=hashlib.md5(plain).hexdigest(),len(plain)
    if role=='thumbnail':
        ok=(str(meta['width']),str(meta['height']))==(kv.get('cdnthumbwidth'),kv.get('cdnthumbheight')) and kv.get('cdnthumblength','0') in ('','0',str(n))
        if ok:return (plain,fmt,meta,dict(kind='thumbnail',variant=role)),None
        # WeChat often stores the CDN thumbnail at other pixels than cdnthumbwidth/height declare (scaled, same shape).
        # Admit it only on the exact locator with exactly the declared non-zero cdnthumblength AND the declared aspect ratio.
        if thumb_length_aspect(kv,meta,n):return (plain,fmt,meta,dict(kind='thumbnail_length',variant=role)),None
        return None,'thumbnail_pixels_not_declared'
    pf=large_proof(kv,role,md,n)
    if pf is None:return None,'not_declared'
    pf['variant']=role;return (plain,fmt,meta,pf),None

def playable_video(base):
    """The message already has a linked browser-playable video asset. observe_video would double-transcode any
    local HEVC only for the item to be dropped as no_gain (adds=[] when playable); skip that work up front.
    Same predicate the adds decision uses, so plan output is unchanged."""
    return any(a[6] and a[2]=='iso_bmff' for a in base['media_assets'])

def observe(acct,keys,row,n,tools):
    """All proven displayable variants of one message from its exact local files."""
    kv=decl(row);st_name=stem(row[11]);require(st_name==stem(n[11]),'canonical/native locator differ')
    d=variant_dir(acct,row);found={};notes=[]
    for role,suffix in VARIANTS:
        b=read_variant(d,st_name,suffix)
        if b is None:continue
        if isinstance(b,str):notes.append(suffix+':'+b);continue
        if b.startswith(V2):
            plain=plaintext(b,keys)
            if plain is None:notes.append(suffix+':no_key');continue
        elif b[:3]==b'\xff\xd8\xff' or b[:8]==b'\x89PNG\r\n\x1a\n':plain=b
        else:notes.append(suffix+':unknown_format');continue
        got,why=prove(kv,role,plain,tools)
        if got is None:notes.append(suffix+':'+why);continue
        data,fmt,meta,proof=got
        if isinstance(b,Linked):
            # Cross-chat hardlink: admit only when the full decrypted content is MD5-bound to the message's own
            # declaration; location/length-only and thumbnail proofs keep the old refusal.
            if proof['kind'] not in ('declared','declared_container'):notes.append(suffix+':foreign_hardlink_'+proof['kind']);continue
            proof['shared_inode']=b.foreign
        proof.update(suffix=suffix,cipher_sha=H(b),cipher_bytes=len(b),stem=st_name,month=d.parent.name)
        h=H(data)
        if h not in found or (found[h]['role']=='thumbnail' and role!='thumbnail'):
            found[h]=dict(sha=h,bytes=data,fmt=fmt,meta=meta,role='thumbnail' if role=='thumbnail' else 'decoded_variant_unproven_original',proof=proof)
    return list(found.values()),notes

# ---------- file attachments (appmsg type 6) ----------
def appmsg(row):
    v=row[9] or '';i=v.find('<')
    if not 0<=i<256 or len(v)>1024**2 or '<!DOCTYPE' in v.upper() or '<!ENTITY' in v.upper():return None
    try:x=ET.fromstring(v[i:])
    except ET.ParseError:return None
    a=[x] if x.tag=='appmsg' else x.findall('appmsg') if x.tag=='msg' else []
    if len(a)!=1:return None
    g=lambda path:(a[0].findtext(path) or '').strip()
    return dict(type=g('type'),md5=g('md5').lower(),n=g('appattach/totallen'),ext=g('appattach/fileext').lower().strip('.'),title=g('title'))

def is_file(row):return (row[8]&0xffffffff)==49 and (appmsg(row) or {}).get('type')=='6'

FILE_EXT={'pdf':'pdf','zip_container':'zip','attachment':'bin'}
def file_candidates(acct,row):
    x=appmsg(row);require(x and x['type']=='6' and re.fullmatch('[0-9a-f]{32}',x['md5']) and re.fullmatch('[0-9]{1,12}',x['n']) and int(x['n'])>0 and re.fullmatch('[a-z0-9]{1,12}',x['ext']),'file declaration')
    mo=datetime.datetime.fromtimestamp(row[7]).strftime('%Y-%m');d=acct/'msg'/'file'/mo;t=x['title']
    names=[x['md5']+'.'+x['ext']]
    if t and not t.startswith('.') and not re.search(r'[/\\:\x00-\x1f\x7f]',t) and len(t.encode())<=255 and t.lower().endswith('.'+x['ext']):names.insert(0,t)
    return x,d,mo,names

def read_file(p,n,limit=LIMIT):
    if not os.path.lexists(p):return None
    require(p.parent.resolve(strict=True)==p.parent,'redirected file directory');st=p.lstat()
    if not stat.S_ISREG(st.st_mode) or st.st_nlink!=1:return 'unsafe_inode'
    if st.st_size!=n:return 'size_differs'
    if n>limit:return 'over_single_asset_limit'
    with os.fdopen(os.open(p,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK),'rb') as f:
        fs=os.fstat(f.fileno());require((fs.st_dev,fs.st_ino,fs.st_size)==(st.st_dev,st.st_ino,st.st_size),'file changed');b=f.read(n+1)
    require(len(b)==n,'file changed while reading');return b

def file_format(b):
    if b.startswith(b'%PDF-'):return 'pdf'
    if b.startswith(b'PK\x03\x04'):
        with zipfile.ZipFile(io.BytesIO(b)) as z:require(sum(i.file_size for i in z.infolist())<=256*MIB and z.testzip() is None,'ZIP CRC or expansion bound')
        return 'zip_container'
    return 'attachment'

def observe_file(acct,row):
    """Exact msg/file/<month>/<title or md5.ext> whose MD5 and byte length equal the appmsg declaration."""
    x,d,mo,names=file_candidates(acct,row);found={};notes=[]
    for name in names:
        b=read_file(d/name,int(x['n']))
        if b is None:continue
        if isinstance(b,str):notes.append('file:'+b);continue
        if hashlib.md5(b).hexdigest()!=x['md5']:notes.append('file:md5_differs');continue
        try:fmt=file_format(b)
        except (ValueError,zipfile.BadZipFile,OSError):notes.append('file:zip_invalid');continue
        h=H(b);found.setdefault(h,dict(sha=h,bytes=b,fmt=fmt,meta=dict(width=0,height=0),role='attachment_original',proof=dict(kind='appmsg_md5_totallen',name=name,month=mo,md5=x['md5'])))
    if len(found)>1:return [],notes+['file:multiple_distinct_bodies']
    return list(found.values()),notes

# ---------- video (kind 43): exact msg/video/<month>/<stem>[_raw].mp4 ----------
VIDEO_LIMIT=512*MIB
VIDEO_NAMES=(('.mp4','md5','length'),('_raw.mp4','rawmd5','rawlength'))  # later entries win (raw = higher quality)
def is_video(row):return (row[8]&0xffffffff)==43

def _pb(data):
    """Bounded protobuf field list [(field, wiretype, value)]."""
    i=0;out=[]
    def vi():
        nonlocal i;v=0
        for j in range(10):
            require(i<len(data),'locator truncated');x=data[i];i+=1;require(j<9 or x<=1,'locator overflow');v|=(x&127)<<(j*7)
            if x<128:return v
        raise ValueError('locator varint')
    while i<len(data):
        f,w=divmod(vi(),8);require(0<f<2**29 and w in (0,1,2,5),'locator field')
        if w==0:out.append((f,0,vi()));continue
        n=vi() if w==2 else 8 if w==1 else 4;require(n<=len(data)-i,'locator length');out.append((f,w,data[i:i+n]));i+=n
    return out

def video_stem(raw):
    """packed_info field 4 -> field 8: the 32-hex stem WeChat uses for msg/video/<month>/<stem>.mp4."""
    obj=strict(raw)['packed_info_data'];require(type(obj) is dict and obj.get('encoding')=='base64' and len(obj['data'])<=65536,'video locator encoding')
    vals=[v for f,w,sub in _pb(base64.b64decode(obj['data'],validate=True)) if f==4 and w==2 for k,ww,v in _pb(sub) if k==8 and ww==2]
    require(len(vals)==1 and re.fullmatch(rb'[0-9a-f]{32}',vals[0]),'video locator not unique');return vals[0].decode()

def video_decl(row):
    v=row[9] or '';i=v.find('<');require(0<=i<256 and len(v)<=1024**2 and '<!DOCTYPE' not in v.upper() and '<!ENTITY' not in v.upper(),'video XML envelope')
    try:x=ET.fromstring(v[i:])
    except ET.ParseError:raise ValueError('video XML')
    a=[x] if x.tag=='videomsg' else x.findall('videomsg') if x.tag=='msg' else []
    require(len(a)==1,'video declaration is ambiguous');return {k.lower():w for k,w in a[0].attrib.items()}

def video_dir(acct,row):return acct/'msg'/'video'/datetime.datetime.fromtimestamp(row[7]).strftime('%Y-%m')

def probe_video(path,tools):
    p=subprocess.run([tools['ffprobe'],'-v','error','-show_entries','format=format_name,duration:stream=codec_type,codec_name,pix_fmt,width,height:stream_disposition=attached_pic','-of','json',str(path)],capture_output=True,timeout=300)
    require(p.returncode==0,'video probe refused');j=strict(p.stdout.decode());fmt=j.get('format') or {};ss=j.get('streams') or []
    v=[s for s in ss if s.get('codec_type')=='video' and not (s.get('disposition') or {}).get('attached_pic')];au=[s for s in ss if s.get('codec_type')=='audio']
    try:d=float(fmt.get('duration','0'))
    except ValueError:d=0
    require('mp4' in fmt.get('format_name','').split(',') and len(v)==1 and len(au)<=1 and math.isfinite(d) and 0<d<=6*3600,'not a single-track MP4 video')
    w,h=v[0].get('width'),v[0].get('height');require(type(w) is int and type(h) is int and 0<w*h<=8192*8192,'video geometry')
    ok=v[0].get('codec_name')=='h264' and v[0].get('pix_fmt') in ('yuv420p','yuvj420p') and all(s.get('codec_name')=='aac' for s in au)
    return dict(width=w,height=h,duration=round(d,6),video_codec=v[0].get('codec_name'),pix_fmt=v[0].get('pix_fmt'),audio_codec=au[0].get('codec_name') if au else None,browser_codec_compatible=ok)

def transcode(src,tools,meta):
    """Pinned ffmpeg -> H.264/AAC MP4, single-threaded and bitexact; run twice, outputs must be identical."""
    outs=[]
    for _ in (1,2):
        with tempfile.TemporaryDirectory(prefix='video-',dir=ROOT/'collector/work/tmp') as d:
            o=Path(d)/'out.mp4'
            p=subprocess.run([tools['ffmpeg'],'-nostdin','-v','error','-threads','1','-i',str(src),'-map','0:V:0','-map','0:a:0?','-map_metadata','-1','-map_chapters','-1',
                              '-vf','scale=trunc(iw/2)*2:trunc(ih/2)*2','-c:v','libx264','-preset','veryfast','-crf','23','-pix_fmt','yuv420p','-x264-params','threads=1','-threads','1',
                              '-c:a','aac','-b:a','128k','-movflags','+faststart','-fflags','+bitexact','-flags:v','+bitexact','-flags:a','+bitexact','-f','mp4',str(o)],capture_output=True,timeout=3600)
            require(p.returncode==0 and o.is_file() and 0<o.stat().st_size<=VIDEO_LIMIT,'video transcode refused')
            if not outs:cm=probe_video(o,tools)
            outs.append(o.read_bytes())
    require(outs[0]==outs[1],'non-deterministic transcode')
    require(cm['browser_codec_compatible'] and cm['pix_fmt']=='yuv420p' and abs(cm['duration']-meta['duration'])<=0.5+0.02*meta['duration'],'transcode result')
    return outs[0],cm

def observe_video(acct,row,tools):
    kv=video_decl(row);st_name=video_stem(row[11]);d=video_dir(acct,row);exact=[];loc=[];notes=[]
    for suffix,mf,lf in VIDEO_NAMES:
        md,n=kv.get(mf,'').lower(),kv.get(lf,'')
        if md and not re.fullmatch('[0-9a-f]{32}',md):continue  # malformed declared MD5: distrust that variant's declaration
        if not (re.fullmatch('[0-9]{1,12}',n or '') and int(n)>0):continue
        b=read_file(d/(st_name+suffix),int(n),VIDEO_LIMIT)
        if b is None:continue
        if isinstance(b,str):notes.append('video'+suffix+':'+b);continue
        if md and hashlib.md5(b).hexdigest()==md:exact.append((suffix,mf,lf,b))
        else:loc.append((suffix,mf,lf,b));notes.append('video'+suffix+':locator_length')
    found=exact or loc
    if not found:return [],notes
    suffix,mf,lf,b=found[-1]
    proof=dict(kind='videomsg_md5_length' if exact else 'videomsg_locator_length',name=st_name+suffix,month=d.name,md5_field=mf,length_field=lf,source_sha=H(b))
    with tempfile.TemporaryDirectory(prefix='video-',dir=ROOT/'collector/work/tmp') as tdir:
        src=Path(tdir)/'in.mp4';src.write_bytes(b)
        try:meta=probe_video(src,tools)
        except ValueError as ex:return [],notes+['video:'+str(ex).split(':',1)[-1].strip()[:60]]
        orig=dict(sha=H(b),bytes=b,fmt='iso_bmff',meta=dict(width=meta['width'],height=meta['height']),valid=dict(meta,method=KIND),role='video_original',disp=int(meta['browser_codec_compatible']),proof=proof)
        if orig['disp']:return [orig],notes
        try:c,cm=transcode(src,tools,meta)
        except (ValueError,subprocess.TimeoutExpired) as ex:return [orig],notes+['video:'+str(ex).split(':',1)[-1].strip()[:60]]
    comp=dict(sha=H(c),bytes=c,fmt='iso_bmff',meta=dict(width=cm['width'],height=cm['height']),valid=dict(cm,method=KIND,original_sha256=orig['sha']),role='video_compatible',disp=1,proof=dict(proof,kind=proof['kind']+'_transcoded'))
    return [orig,comp],notes

# ---------- voice (VoiceInfo BLOB in media_N.db; same contract as importer.py kind 34) ----------
SKILL_SCRIPTS=Path('/Users/sun/.violoop/skills/wechat-sync/scripts')
DECODER=ROOT/'tools'/'silk-decoder';DECODER_SHA='08ab085cb37282ebbdf217ef9ddc44ea4dfe798a7b5b1a5144282c3092c6f45f'
class VoiceShards:
    """Read-only, indexed lookups only (no VoiceInfo scan); collector's existing Keychain secret, never persisted."""
    def __init__(self,acct):
        if str(SKILL_SCRIPTS) not in sys.path:sys.path.append(str(SKILL_SCRIPTS))
        from cipher_reader import Connection
        from keychain_store import Keychain,account_id
        A=acct/'db_storage';secret=Keychain().get(account_id(A));self.dbs=[];self.names={}
        try:
            for p in sorted((A/'message').glob('media_*.db')):
                if re.fullmatch(r'media_[0-9]{1,3}\.db',p.name) and p.resolve(strict=True)==p:
                    db=Connection(p,secret,readonly=True);db.execute('BEGIN');self.dbs.append((p.name,db))
        finally:secret=None
        require(self.dbs,'no voice shards')
    def close(self):
        for _,db in self.dbs:
            try:db.close()
            except Exception:pass
    def lookup(self,conv,sid):
        hits=[]
        for name,db in self.dbs:
            if (name,conv) not in self.names:
                r=db.execute('SELECT rowid AS id FROM Name2Id WHERE user_name=?',(conv,));self.names[(name,conv)]=r[0]['id'] if len(r)==1 else None
            cid=self.names[(name,conv)]
            if cid is None:continue
            sql='SELECT svr_id,voice_data FROM VoiceInfo WHERE chat_name_id=? AND svr_id=?'
            qp=[x['detail'] if isinstance(x,dict) else x[3] for x in db.execute('EXPLAIN QUERY PLAN '+sql,(cid,int(sid)))];require(not any('SCAN' in x for x in qp),'unindexed VoiceInfo query refused')
            for r in db.execute(sql,(cid,int(sid))):
                require(type(r['svr_id']) is int and r['svr_id']==int(sid) and type(r['voice_data']) is bytes,'VoiceInfo row type');hits.append((name,cid,r['voice_data']))
        return hits

def silk_packets(b):
    off=1 if b.startswith(b'\x02#!SILK_V3') else 0;require(b[off:off+9]==b'#!SILK_V3','SILK header');off+=9;count=0
    while off<len(b):
        require(off+2<=len(b),'SILK truncated');n=int.from_bytes(b[off:off+2],'little',signed=True);off+=2
        if n==-1:require(off==len(b),'SILK trailing bytes');break
        require(0<n<=5120 and off+n<=len(b),'SILK framing');off+=n;count+=1
    require(count>0,'empty SILK');return count

def silk_to_wav(blob):
    import subprocess,tempfile,wave
    require(H(read_bytes(DECODER,64*MIB))==DECODER_SHA,'decoder pin');packets=silk_packets(blob);pcm=[]
    for _ in (1,2):
        with tempfile.TemporaryDirectory(prefix='silk-',dir=ROOT/'collector/work/tmp') as d:
            (Path(d)/'in.silk').write_bytes(blob)
            z=subprocess.run([str(DECODER),'in.silk','out.pcm','-Fs_API','24000','-quiet'],cwd=d,capture_output=True,timeout=600,env={'PATH':'/usr/bin:/bin'})
            log=(z.stdout+z.stderr).lower();require(z.returncode==0 and b'error' not in log and b'returned' not in log,'SILK decoder refused')
            raw=(Path(d)/'out.pcm').read_bytes();require(raw and len(raw)%960==0 and packets*960<=len(raw)<=packets*5*960,'decoded PCM bounds');pcm.append(raw)
    require(pcm[0]==pcm[1],'non-deterministic decode');o=io.BytesIO()
    with wave.open(o,'wb') as w:w.setnchannels(1);w.setsampwidth(2);w.setframerate(24000);w.writeframes(pcm[0])
    wav=o.getvalue();n=len(pcm[0])//2;return wav,dict(frames=n,duration_ms=n/24)

def observe_voice(shards,row):
    hits=shards.lookup(row[5],row[4])
    if not hits:return [],['voice:not_in_local_voiceinfo']
    if len(hits)!=1:return [],['voice:ambiguous_rows']
    name,cid,blob=hits[0]
    try:wav,meta=silk_to_wav(blob)
    except ValueError as ex:return [],['voice:'+str(ex).split(':',1)[-1][:60]]
    proof=dict(kind='voiceinfo_exact',shard=name,chat_name_id=cid,blob_sha=H(blob),decoder_sha=DECODER_SHA)
    return [dict(sha=H(blob),bytes=blob,fmt='silk',meta=dict(width=0,height=0),valid={},role='voice_original',proof=proof),
            dict(sha=H(wav),bytes=wav,fmt='wav',meta=dict(width=0,height=0),valid=meta,role='voice_exact',proof=proof)],[]

def voice_rows(row,adds,assets):
    from importer import voice_link
    from candidate import METHOD
    by={v['role']:v for v in adds};chat=by['voice_original']['proof']['chat_name_id']
    link=voice_link(row,dict(chat_name_id=chat,assets=[dict(role=v['role'],sha256=v['sha']) for v in adds]))
    dur=strict(assets[by['voice_exact']['sha']]['validation_json'])['duration_ms']
    return link,(packed(row[:4]),encode(link)),(row[5],link['sha256'],dur,link['source_sha256'],'exact_'+METHOD)

# ---------- identity (reviewed_image_batch.current/parent without the image-only type check) ----------
def current_any(s,t,pk,peer,sid):
    cs=t.execute('select * from messages where conversation=? and server_id=?',(peer,int(sid))).fetchall();ns=s.execute('select m.* from messages m join sources g using(source,generation) where m.conversation=? and m.server_id=?',(peer,int(sid))).fetchall()
    require(len(cs)==len(ns)==1,'semantic identity missing/ambiguous');row,n=cs[0],ns[0];require(list(row[:4])==pk and row[13]==n[13]==0 and row[4:9]==n[4:9],'identity mismatch');validate_row(row);validate_row(n)
    cr,nr=sha(row),sha(n);a=prior_alias(t,packed(n[:4]));require(a and a[1:3]==(packed(pk),cr) and a[4]==nr and reconstruct(t,a)==n,'canonical/native version mismatch')
    return row,n,{'pk':pk,'peer':peer,'sid':str(row[4]),'fp':row[12],'snapshot':cr,'native':list(n[:4]),'native_sha':nr,'job':sha([pk,cr,row[8]])}

def parent_any(t,m,c,kind):
    job=c['job'];j=t.execute('select identity,snapshot_sha,kind,state,receipt from production_outbox where job=?',(job,)).fetchone();p=m.execute('select manifest_sha,token from candidate_media_receipts where job=?',(job,)).fetchone()
    if j is None:require(p is None,'orphan parent receipt');return {'mode':'absent'}
    require(j[0]==packed(c['pk']) and j[1]==c['snapshot'] and j[2]==kind,'outbox context')
    if j[3]=='waiting_authorization':require(j[4] is None and p is None,'waiting parent conflict');return {'mode':'waiting'}
    require(j[3]=='mapping_committed' and p and p[1]==j[4],'committed parent drift');pr=strict(p[1]);require(pr['job']==job and pr['manifest_sha']==p[0],'parent token');return {'mode':'parent','manifest':p[0],'receipt':digest(pr),'after':pr['after']}

# ---------- scope ----------
def edges(item):
    context=digest({k:item[k] for k in ('identity','parent','before','adds')});pk=item['identity']['pk']
    return [(*pk,v['sha'],v['role'],v['evidence'] if 'evidence' in v else encode(dict(method=KIND,proof=context,source=v['proof']['kind'])),v['preferred']) for v in item['adds']]

def asset_row(a):return (a['sha'],a['path'],a['fmt'],a['n'],a['w'],a['h'],a.get('disp',1),a['validation_json'])

def project(base,row,item,assets):
    e=edges(item);require(base['messages'] in ([],[row]),'media snapshot differs')
    require(not any(v[4]==x[4] for v in base['message_media'] for x in e),'already linked')
    out=dict(base,messages=[row],message_media=base['message_media']+e,media_assets=sorted(base['media_assets']+[asset_row(assets[x[4]]) for x in e],key=lambda a:a[0]))
    if item.get('kind')==34:
        _,vl,va=voice_rows(row,item['adds'],assets);require(not base['voice_links'],'preexisting voice link')
        out['voice_links']=[list(vl)];out['voice_archive']=sorted(base['voice_archive']+([] if list(va) in [list(x) for x in base['voice_archive']] else [list(va)]),key=lambda a:(a[0],a[1]))
    return out

def targets(t,scope):
    if scope.startswith('conversation:'):
        conv=scope.split(':',1)[1];require(re.fullmatch(r'[A-Za-z0-9_@.\-]{1,96}',conv) is not None,'conversation id')
        return [tuple(r) for r in t.execute('select source,generation,table_name,local_id,conversation,server_id from messages where conversation=? and deleted=0 and (message_type in (3,34,43) or (message_type&4294967295) in (43,49)) order by create_time,local_id',(conv,))]
    require(scope=='pending','scope must be pending or conversation:<id>')
    out=[]
    for ident, in t.execute("select identity from production_outbox where (kind&4294967295) in (3,34,43,49) and state='waiting_authorization' and receipt is null order by rowid"):
        pk=strict(ident);r=t.execute('select source,generation,table_name,local_id,conversation,server_id from messages where '+WHERE,pk).fetchone()
        if r:out.append(tuple(r))
    return out

def item_key(it):return it['identity']['job'] if it['parent']['mode']=='waiting' else KIND+':'+digest(it)

# ---------- plan ----------
def write_new(p,b):
    with p.open('xb') as f:f.write(b);f.flush();os.fsync(f.fileno())

def plan(evidence,scope):
    release_root(ROOT);E=path_ok(evidence);require(E.parent==ROOT/'validation' and not E.stat().st_mode&0o077,'private validation evidence directory')
    require(not (E/'plan.json').exists(),'plan already frozen');(E/'objects').mkdir(mode=0o700,exist_ok=True)
    acct=account();keys=keys_for(acct);tools=dict((n,str(p.resolve(strict=True))) for n,p in TOOLS.items());tp=tool_pins()
    items=[];assets={};skipped=[];shards=None
    try:
     with held_locks([ROOT/'runtime/update.lock',WORKER]),ExitStack() as st:
        check_idle(LEDGERS);s,t,m=[st.enter_context(closing(ro(p))) for p in (SOURCE,TARGET,MEDIA)]
        for d in (s,t,m):d.execute('BEGIN')
        cp=assert_current(s,t,m,Ledger(LEDGERS/'collector.ledger'),Ledger(LEDGERS/'publish.ledger'))
        require(cp['media_release']['enabled'] and cp['media_release']['pins']==pins() and pins().get(NAME)==H(read_bytes(ROOT/NAME,1024**2)),'not the enrolled release')
        idx=Index(m);seen=set()
        for pk4 in targets(t,scope):
            pk=list(pk4[:4])
            try:row,n,ident=current_any(s,t,pk,pk4[4],str(pk4[5]))
            except ValueError as ex:skipped.append(dict(pk=pk,reason='identity:'+str(ex)[:80]));continue
            image=row[8]==3;voice=row[8]==34;video=is_video(row)
            if not image and not voice and not video and not is_file(row):continue
            if voice and shards is None:shards=VoiceShards(acct)
            legacy=m.execute('select source,generation,table_name,local_id from messages where conversation=? and server_id=?',(row[5],row[4])).fetchall()
            if legacy not in ([],[tuple(pk)]):skipped.append(dict(pk=pk,reason='ambiguous_media_identity'));continue
            base=idx.scope(m,pk);par=parent_any(t,m,ident,row[8])
            if video and playable_video(base):skipped.append(dict(pk=pk,reason='no_gain'));continue
            try:found,notes=observe(acct,keys,row,n,tools) if image else observe_voice(shards,row) if voice else observe_video(acct,row,tools) if video else observe_file(acct,row)
            except ValueError as ex:skipped.append(dict(pk=pk,reason='locator:'+str(ex)[:80]));continue
            linked={e[4] for e in base['message_media']}
            oldpx=max((a[4]*a[5] for a in base['media_assets'] if a[6] and a[2] in ('jpeg','png','gif','webp') and a[4]>0 and a[5]>0),default=0)
            playable=playable_video(base)
            if image:adds=[v for v in found if v['sha'] not in linked and v['meta']['width']*v['meta']['height']>oldpx]
            elif voice:adds=[] if base['message_media'] or base['voice_links'] else found
            elif video:adds=[] if playable else [v for v in found if v['sha'] not in linked]
            else:adds=[] if any(e[5]=='attachment_original' for e in base['message_media']) else [v for v in found if v['sha'] not in linked]
            if not adds:skipped.append(dict(pk=pk,reason='no_gain' if found else 'no_proven_variant',notes=notes));continue
            for v in adds:
                if v['sha'] in assets:continue
                reg=m.execute('select * from media_assets where sha256=?',(v['sha'],)).fetchone()
                if reg is not None:
                    require(reg[2]==v['fmt'] and reg[3]==len(v['bytes']) and (reg[4],reg[5])==(v['meta']['width'],v['meta']['height']) and reg[6]==v.get('disp',int(image or v['role']=='voice_exact')),'registered asset conflict')
                    a=dict(sha=reg[0],path=reg[1],fmt=reg[2],n=reg[3],w=reg[4],h=reg[5],validation_json=reg[7],existing=True,disp=reg[6])
                elif video:a=dict(sha=v['sha'],path='media/'+v['sha']+'.mp4',fmt='iso_bmff',n=len(v['bytes']),w=v['meta']['width'],h=v['meta']['height'],validation_json=encode(v['valid']),existing=False,disp=v['disp'])
                elif voice:a=dict(sha=v['sha'],path='media/'+v['sha']+'.'+v['fmt'],fmt=v['fmt'],n=len(v['bytes']),w=0,h=0,validation_json=encode(v['valid']),existing=False,disp=int(v['role']=='voice_exact'))
                elif not image:a=dict(sha=v['sha'],path='media/'+v['sha']+'.'+FILE_EXT[v['fmt']],fmt=v['fmt'],n=len(v['bytes']),w=0,h=0,validation_json='{}',existing=False,disp=0)
                else:a=dict(sha=v['sha'],path='media/'+v['sha']+'.'+{'jpeg':'jpg'}.get(v['fmt'],v['fmt']),fmt=v['fmt'],n=len(v['bytes']),w=v['meta']['width'],h=v['meta']['height'],validation_json=encode(dict(v['meta'],method=KIND)),existing=False,disp=1)
                assets[v['sha']]=a;o=E/'objects'/v['sha']
                if not o.exists():write_new(o,v['bytes'])
            oldpref=any(e[7] for e in base['message_media']);best=max(adds,key=lambda v:(v['meta']['width']*v['meta']['height'],v['role']!='thumbnail',v['sha']))
            item=dict(identity=ident,kind=row[8],parent=par,before=digest(base),had_snapshot=bool(base['messages']),old_max_pixels=oldpx,
                      adds=[dict(sha=v['sha'],role=v['role'],preferred=v['disp'] if video else int(v['role']=='voice_exact') if voice else int(image and not oldpref and v is best),proof=v['proof']) for v in adds])
            if voice:
                link,_,_=voice_rows(row,item['adds'],assets)
                for v in item['adds']:v['evidence']=encode(link['evidence'])
            item['after']=digest(project(base,row,item,assets));key=item_key(item);require(key not in seen,'duplicate item');seen.add(key);items.append(item)
        raw_items=b''.join((encode(x)+'\n').encode() for x in items);raw_assets=b''.join((encode(a)+'\n').encode() for a in sorted(assets.values(),key=lambda a:a['sha']))
        q=dict(action=KIND,root=str(ROOT),scope=scope,account=acct.name,head=cp['last'],checkpoint=digest(cp),target=digest(token(t)),media=digest(token(m,True)),
               release=H(read_bytes(ROOT/'runtime/media-release.json',65536)),tools=tp,count=len(items),items_sha=H(raw_items),assets_sha=H(raw_assets))
    finally:
        if shards is not None:shards.close()
    write_new(E/'items.jsonl',raw_items);write_new(E/'assets.jsonl',raw_assets);write_new(E/'skipped.jsonl',b''.join((encode(x)+'\n').encode() for x in skipped))
    write_new(E/'plan.json',(encode(q)+'\n').encode());fsync_dir(E)
    by=lambda f:{k:sum(1 for x in items for v in x['adds'] if f(v)==k) for k in {f(v) for x in items for v in x['adds']}}
    reasons={};[reasons.__setitem__(x['reason'],reasons.get(x['reason'],0)+1) for x in skipped]
    return dict(state='planned',plan_sha=H((encode(q)+'\n').encode()),items=len(items),adds_by_proof=by(lambda v:v['proof']['kind']),new_files=sum(not a['existing'] for a in assets.values()),skipped=reasons,business_written=False)

def load(evidence):
    E=path_ok(evidence);require(E.parent==ROOT/'validation','evidence location')
    raw=read_bytes(E/'plan.json',65536);q=strict(raw.decode());require(q['action']==KIND and q['root']==str(ROOT),'plan schema')
    ri=read_bytes(E/'items.jsonl',64*MIB) if q['count'] else b'';ra=read_bytes(E/'assets.jsonl',16*MIB) if q['count'] else b''
    require(H(ri)==q['items_sha'] and H(ra)==q['assets_sha'],'plan member drift')
    items=[strict(l) for l in ri.decode().splitlines()];assets={a['sha']:a for a in map(strict,ra.decode().splitlines())};require(len(items)==q['count'],'plan count')
    return E,H(raw),q,items,assets

# ---------- publish ----------
def reprove(acct,keys,tools,row,n,it,assets,E,shards=None):
    """Fresh in-lock proof: exact cipher bytes -> same plaintext/derivative SHA as planned."""
    if row[8]==34:
        hits=shards.lookup(row[5],row[4]);require(len(hits)==1,'voice row changed');name,cid,blob=hits[0];by={v['role']:v for v in it['adds']}
        p=by['voice_original']['proof'];require((name,cid,H(blob))==(p['shard'],p['chat_name_id'],p['blob_sha'])==(p['shard'],p['chat_name_id'],by['voice_original']['sha']),'voice proof drift')
        wav,meta=silk_to_wav(blob);require(H(wav)==by['voice_exact']['sha'],'voice decode does not reproduce')
        for v in it['adds']:require(read_bytes(E/'objects'/v['sha'],assets[v['sha']]['n'])==(blob if v['role']=='voice_original' else wav),'frozen object differs')
        return
    if is_video(row):
        kv=video_decl(row);st_name=video_stem(row[11]);d=video_dir(acct,row);ps={encode({k:v['proof'][k] for k in ('name','month','md5_field','length_field','source_sha')}) for v in it['adds']}
        require(len(ps)==1,'video proof set');p=it['adds'][0]['proof'];sx={s:(mf,lf) for s,mf,lf in VIDEO_NAMES}
        require(p['month']==d.name and p['name'] in {st_name+s for s in sx} and sx[p['name'][len(st_name):]]==(p['md5_field'],p['length_field']),'video locator mismatch')
        b=read_file(d/p['name'],int(kv.get(p['length_field'],'0') or 0),VIDEO_LIMIT)
        require(isinstance(b,bytes) and H(b)==p['source_sha'],'exact local video changed')
        require(p.get('kind') in ('videomsg_md5_length','videomsg_locator_length'),'video proof kind')
        if p['kind']=='videomsg_md5_length':require(hashlib.md5(b).hexdigest()==kv.get(p['md5_field'],'').lower(),'exact local video changed')
        for v in it['adds']:
            o=read_bytes(E/'objects'/v['sha'],assets[v['sha']]['n']);require(H(o)==v['sha'] and (v['role']!='video_original' or o==b),'frozen object differs')
        return
    if row[8]!=3:
        x,d,mo,names=file_candidates(acct,row);(v,)=it['adds'];p=v['proof'];require(p['name'] in names and p['month']==mo,'file locator mismatch')
        b=read_file(d/p['name'],int(x['n']));require(isinstance(b,bytes) and H(b)==v['sha'] and hashlib.md5(b).hexdigest()==x['md5'] and file_format(b)==assets[v['sha']]['fmt'],'exact local file changed')
        require(read_bytes(E/'objects'/v['sha'],len(b))==b,'frozen object differs');return
    kv=decl(row);st_name=stem(row[11]);require(st_name==stem(n[11]),'locator drift');d=variant_dir(acct,row)
    for v in it['adds']:
        p=v['proof'];require(p['stem']==st_name and p['month']==d.parent.name,'locator mismatch')
        b=read_variant(d,st_name,p['suffix']);require(isinstance(b,bytes) and H(b)==p['cipher_sha'] and len(b)==p['cipher_bytes'],'exact local file changed')
        plain=plaintext(b,keys) if b.startswith(V2) else b;require(plain is not None,'cipher no longer decodes')
        got,why=prove(kv,p['variant'],plain,tools);require(got is not None and H(got[0])==v['sha'] and got[3]['kind']==p['kind'],'proof does not reproduce: '+str(why))
        a=assets[v['sha']];o=read_bytes(E/'objects'/v['sha'],a['n']);require(o==got[0],'frozen object differs')

def place(a,data):
    p=ROOT/a['path'];require(p.parent==ROOT/'media' and len(Path(a['path']).parts)==2,'asset path')
    if os.path.lexists(p):require(read_bytes(path_ok(p),a['n'])==data,'content address collision');return 0
    require(shutil.disk_usage(ROOT).free-len(data)>=RESERVE,'disk reserve')
    tmp=ROOT/'media'/('.pending-'+H(os.urandom(16))[:24])
    with open(tmp,'xb') as f:os.chmod(tmp,0o600);f.write(data);f.flush();os.fsync(f.fileno())
    try:os.link(tmp,p,follow_symlinks=False)
    finally:os.unlink(tmp)
    fsync_dir(p.parent);require(read_bytes(path_ok(p),a['n'])==data,'placement readback');return 1

def status(t,m,items,plan_sha):
    """Committed prefix: list of (mr, tr) per item; requires contiguity."""
    out=[];open_=False
    for pos,it in enumerate(items):
        key=item_key(it);r=m.execute('select manifest_sha,token from candidate_media_receipts where job=?',(key,)).fetchone()
        if r is None:open_=True;out.append((None,None));continue
        require(not open_,'non-contiguous committed items');mr=strict(r[1])
        require(r[0]==digest(it) and mr['kind']==KIND and mr['job']==key and mr['plan']==plan_sha and mr['pos']==pos,'media receipt mismatch')
        tr=t.execute("select receipt from production_batches where json_extract(receipt,'$.kind')=? and json_extract(receipt,'$.item')=?",(KIND,digest(it))).fetchall()
        require(len(tr)<=1,'duplicate target receipt');tr=strict(tr[0][0]) if tr else None
        if tr:require(tr['media_receipt']==digest(mr) and tr['plan']==plan_sha,'target receipt mismatch')
        else:open_=True
        out.append((mr,tr))
    return out

def publish(evidence,recover=False):
    release_root(ROOT);E,plan_sha,q,items,assets=load(evidence)
    raw=read_bytes(ROOT/'runtime/media-release.json',65536);require(H(raw)==q['release'] and pins().get(NAME)==H(read_bytes(ROOT/NAME,1024**2)),'release changed since plan')
    if not items:return dict(state='nothing_to_publish',business_written=False)
    if not recover:require(not os.path.lexists(LEDGERS/'media-saga.json'),'unfinished saga: inspect, then --recover with the same plan')
    acct=account();require(acct.name==q['account'],'account changed');keys=keys_for(acct);require(tool_pins()==q['tools'],'converter changed')
    tools=dict((n,str(p.resolve(strict=True))) for n,p in TOOLS.items());state={}
    shards=VoiceShards(acct) if any(it.get('kind')==34 for it in items) else None
    try:return _publish(E,plan_sha,q,items,assets,acct,keys,tools,state,shards,recover)
    finally:
        if shards is not None:shards.close()

def _publish(E,plan_sha,q,items,assets,acct,keys,tools,state,shards,recover):
    def pre(s,t,m):
        cp=cp_read(t);require(cp['last']==q['head'],'source head moved since plan; plan again')
        st=status(t,m,items,plan_sha);state['st']=st;first=next((i for i,(mr,tr) in enumerate(st) if tr is None),len(items))
        if first==0 and st[0][0] is None:require(digest(cp)==q['checkpoint'] and digest(token(t))==q['target'] and digest(token(m,True))==q['media'],'archive changed since plan; plan again')
        idx=Index(m)
        for pos in range(first,len(items)):
            it=items[pos];mr=st[pos][0];ident=it['identity'];row,n,cur=current_any(s,t,ident['pk'],ident['peer'],ident['sid']);require(cur==ident and row[8]==it.get('kind',3),'identity drift')
            base=idx.scope(m,ident['pk'])
            if mr is None:
                require(digest(base)==it['before'] and parent_any(t,m,cur,row[8])==it['parent'],'item scope drift');reprove(acct,keys,tools,row,n,it,assets,E,shards)
            else:require(digest(base)==mr['after'],'media-only state drift')
            state[pos]=row
        state['first']=first
    changed=placed=0
    with session(ROOT,recover=recover,manifest_sha=plan_sha,validate_readers=pre) as (t,m,ml0,tl0):
        require('first' in state,'no locked validation');ml=SessionLedger(ml0);tl=SessionLedger(tl0);idx=Index(m)
        for pos in range(state['first'],len(items)):
            for v in items[pos]['adds']:
                a=assets[v['sha']];placed+=place(a,read_bytes(E/'objects'/v['sha'],a['n']))
        for pos in range(state['first'],len(items)):
            it=items[pos];row=state[pos];pk=it['identity']['pk'];key=item_key(it);ih=digest(it);mr=state['st'][pos][0];ee=edges(it)
            if not t.in_transaction:t.execute('BEGIN IMMEDIATE')
            if not m.in_transaction:m.execute('BEGIN IMMEDIATE')
            require(shutil.disk_usage(ROOT).free-budget(m,ROOT,0)-budget(t,ROOT,0)>=RESERVE,'combined journal reserve');previous=digest(token(t))
            if mr is None:
                require(digest(idx.scope(m,pk))==it['before'],'live scope drift');mr=begin(m,ml,KIND,True)
                mr.update(job=key,manifest_sha=ih,plan=plan_sha,pos=pos,parent=it['parent'],before=it['before'],prior_target=previous,prior_media=digest(token(m,True)))
                if not it['had_snapshot']:m.execute('insert into messages values('+','.join('?'*16)+')',row)
                for e in ee:
                    exact_insert(m,'media_assets',asset_row(assets[e[4]]),'sha256=?',(e[4],));exact_insert(m,'message_media',e,WHERE+' and sha256=? and role=?',e[:6])
                if it.get('kind')==34:
                    _,vl,va=voice_rows(row,it['adds'],assets)
                    exact_insert(m,'voice_links',vl,'message_key=?',(vl[0],));exact_insert(m,'voice_archive',va,'conversation=? AND sha256=?',(va[0],va[1]));idx=Index(m)
                mr['after']=digest(idx.scope(m,pk));require(mr['after']==it['after'],'not the frozen projection')
                m.execute('insert into candidate_media_receipts values(?,?,?)',(key,ih,encode(mr)));finish(m,ml,mr)
            else:require(digest(idx.scope(m,pk))==mr['after'] and mr['prior_target']==previous,'media-only recovery drift');m.rollback()
            tr=begin(t,tl,KIND);tr.update(plan=plan_sha,item=ih,pos=pos,media_receipt=digest(mr),previous=previous)
            if it['parent']['mode']=='waiting':
                c=t.execute("update production_outbox set state='mapping_committed',receipt=? where job=? and identity=? and snapshot_sha=? and kind=? and state='waiting_authorization' and receipt is null",(encode(mr),key,packed(pk),it['identity']['snapshot'],it.get('kind',3)));require(c.rowcount==1,'primary job not pending')
            checkpoint_media(t,m,tr);t.execute('insert into production_batches values(?,?)',(tr['serial'],encode(tr)));finish(t,tl,tr);changed+=1
            if (pos+1)%50==0:print(encode(dict(stage='items_committed',completed=pos+1,total=len(items))),flush=True)
        if m.in_transaction:m.rollback()
        if t.in_transaction:t.rollback()
    return dict(state='committed' if changed else 'already_committed',business_written=bool(changed),completed_this_run=changed,files_placed=placed,total=len(items),plan_sha=plan_sha)

def verify(evidence):
    release_root(ROOT);E,plan_sha,q,items,assets=load(evidence)
    with held_locks([ROOT/'runtime/update.lock',WORKER]),ExitStack() as st:
        check_idle(LEDGERS);s,t,m=[st.enter_context(closing(ro(p))) for p in (SOURCE,TARGET,MEDIA)]
        for d in (s,t,m):d.execute('BEGIN')
        assert_current(s,t,m,Ledger(LEDGERS/'collector.ledger'),Ledger(LEDGERS/'publish.ledger'));sts=status(t,m,items,plan_sha);idx=Index(m);done=0;files=0
        for it,(mr,tr) in zip(items,sts):
            if mr is None or tr is None:continue
            base=idx.scope(m,it['identity']['pk']);require(digest(base)==mr['after']==it['after'],'committed scope drift')
            for v in it['adds']:
                a=assets[v['sha']];b=read_bytes(path_ok(ROOT/a['path']),a['n']);require(H(b)==a['sha'],'published file drift');files+=1
            done+=1
    return dict(state='verified' if done==len(items) else 'partial',committed=done,total=len(items),files_verified=files,business_written=False)

if __name__=='__main__':
    os.umask(0o077);ap=argparse.ArgumentParser();ap.add_argument('phase',choices=['plan','publish','verify']);ap.add_argument('--evidence',type=Path,required=True)
    ap.add_argument('--scope',default='pending');ap.add_argument('--recover',action='store_true');a=ap.parse_args()
    r=plan(a.evidence,a.scope) if a.phase=='plan' else publish(a.evidence,a.recover) if a.phase=='publish' else verify(a.evidence)
    print(encode(r),flush=True)
