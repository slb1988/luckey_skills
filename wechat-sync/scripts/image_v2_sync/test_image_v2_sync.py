"""Synthetic tests: V2 layout/keys, proof acceptance AND refusal, exact-locator hardlink rules."""
import sys,io,os,ctypes,hashlib,importlib.util,tempfile,unittest
from pathlib import Path
R=Path('/Volumes/Data/wechat-sync');P=Path(__file__).resolve().parent/'image_v2_sync.py'
sys.path.insert(0,str(R))
spec=importlib.util.spec_from_file_location('image_v2_sync',P);M=importlib.util.module_from_spec(spec);spec.loader.exec_module(M)
from PIL import Image
cc=ctypes.CDLL('/usr/lib/system/libcommonCrypto.dylib').CCCrypt
cc.argtypes=[ctypes.c_uint32]*3+[ctypes.c_void_p,ctypes.c_size_t,ctypes.c_void_p,ctypes.c_void_p,ctypes.c_size_t,ctypes.c_void_p,ctypes.c_size_t,ctypes.POINTER(ctypes.c_size_t)]
def enc(key,pt):
    o=ctypes.create_string_buffer(len(pt));n=ctypes.c_size_t();assert cc(0,0,2,key,len(key),None,pt,len(pt),o,len(o),ctypes.byref(n))==0;return o.raw
def v2(plain,key,xor,aes=1024,tail=64):
    head=plain[:aes];pad=16;ct=enc(key,head+bytes([pad])*pad);mid=plain[aes:len(plain)-tail];t=bytes(b^xor for b in plain[len(plain)-tail:])
    return M.V2+aes.to_bytes(4,'little')+tail.to_bytes(4,'little')+b'\x01'+ct+mid+t
def jpeg(w,h,q=80):
    b=io.BytesIO();Image.new('RGB',(w,h),(10,120,200)).save(b,'JPEG',quality=q);return b.getvalue()
KEY=b'0123456789abcdef';XOR=0x5a
M.TOOLS_STR={n:str(p.resolve()) for n,p in M.TOOLS.items()}
class T(unittest.TestCase):
    def test_roundtrip_and_wrong_key(self):
        p=jpeg(300,200);d=v2(p,KEY,XOR);self.assertEqual(M.decrypt_v2(d,KEY,XOR),p)
        with self.assertRaises(ValueError):M.decrypt_v2(d,b'fedcba9876543210',XOR)
        self.assertIsNone(M.plaintext(d,[(XOR,b'fedcba9876543210')]))
        self.assertEqual(M.plaintext(d,[(1,b'fedcba9876543210'),(XOR,KEY)]),p)
    def test_layout_refusals(self):
        d=bytearray(v2(jpeg(300,200),KEY,XOR));d[14]=2
        with self.assertRaises(ValueError):M.decrypt_v2(bytes(d),KEY,XOR)
        d=bytearray(v2(jpeg(300,200),KEY,XOR));d[6:10]=(1000).to_bytes(4,'little')
        with self.assertRaises(ValueError):M.decrypt_v2(bytes(d),KEY,XOR)
        with self.assertRaises(ValueError):M.decrypt_v2(b'\xff\xd8\xff'+b'0'*100,KEY,XOR)
    def test_thumbnail_proof(self):
        p=jpeg(180,120);kv={'cdnthumbwidth':'180','cdnthumbheight':'120','cdnthumblength':str(len(p))}
        got,why=M.prove(kv,'thumbnail',p,{});self.assertEqual(got[3]['kind'],'thumbnail')
        nolen={k:v for k,v in kv.items() if k!='cdnthumblength'}
        got,why=M.prove(dict(nolen,cdnthumbwidth='181'),'thumbnail',p,{});self.assertIsNone(got);self.assertEqual(why,'thumbnail_pixels_not_declared')
        got,why=M.prove(dict(kv,cdnthumbwidth='181'),'thumbnail',p,{});self.assertEqual(got[3]['kind'],'thumbnail_length')  # exact length, 1px rounding
        got,why=M.prove(dict(kv,cdnthumblength='5'),'thumbnail',p,{});self.assertIsNone(got)
    def test_thumbnail_length_aspect_proof(self):
        # Real case: declared 488x469 + exact cdnthumblength, local CDN thumb is 218x210 (same shape, scaled).
        p=jpeg(218,210);kv={'cdnthumbwidth':'488','cdnthumbheight':'469','cdnthumblength':str(len(p))}
        got,why=M.prove(kv,'thumbnail',p,{});self.assertEqual(got[3]['kind'],'thumbnail_length');self.assertEqual(got[0],p)
        up=jpeg(240,92);got,_=M.prove({'cdnthumbwidth':'120','cdnthumbheight':'45','cdnthumblength':str(len(up))},'thumbnail',up,{});self.assertEqual(got[3]['kind'],'thumbnail_length')
        got,why=M.prove({'cdnthumbwidth':'120','cdnthumbheight':'40','cdnthumblength':str(len(up))},'thumbnail',up,{});self.assertIsNone(got)  # 3:1 vs 2.6:1
        got,why=M.prove({'cdnthumbwidth':'0','cdnthumbheight':'0','cdnthumblength':str(len(up))},'thumbnail',up,{});self.assertIsNone(got)  # no declared shape
        big=jpeg(976,938);got,_=M.prove(dict(kv,cdnthumblength=str(len(big))),'thumbnail',big,{});self.assertEqual(got[3]['kind'],'thumbnail_length')
        # refusals: length off by one, length absent/zero, shape differs (rotated / cropped), non-digit fields
        for bad in (dict(kv,cdnthumblength=str(len(p)+1)),dict(kv,cdnthumblength='0'),{k:v for k,v in kv.items() if k!='cdnthumblength'},
                    dict(kv,cdnthumbwidth='469',cdnthumbheight='488'),dict(kv,cdnthumbheight='300'),dict(kv,cdnthumblength=' '+str(len(p))),
                    dict(kv,cdnthumbwidth='0'),dict(kv,cdnthumblength='１'*len(str(len(p)))),dict(kv,cdnthumbwidth=None)):
            got,why=M.prove(bad,'thumbnail',p,{});self.assertIsNone(got,bad);self.assertEqual(why,'thumbnail_pixels_not_declared')
        # never used for large roles
        got,why=M.prove(kv,'normal',p,{});self.assertIsNone(got);self.assertEqual(why,'not_declared')
    def test_large_proof(self):
        p=jpeg(1200,800);md=hashlib.md5(p).hexdigest()
        got,_=M.prove({'md5':md,'hdlength':str(len(p))},'hd',p,{});self.assertEqual((got[3]['field'],got[3]['length_field']),('md5','hdlength'))
        got,why=M.prove({'md5':md,'hdlength':str(len(p)+1)},'hd',p,{});self.assertIsNone(got);self.assertEqual(why,'not_declared')
        got,_=M.prove({'hdmd5':md,'length':str(len(p)+5),'hdlength':'9'},'normal',p,{});self.assertIsNone(got)  # hdmd5 only pairs with hdlength
        got,_=M.prove({'md5':'0'*32,'length':str(len(p))},'normal',p,{});self.assertEqual(got[3]['kind'],'locator_length')  # exact declared size
        got,why=M.prove({'md5':'0'*32,'length':str(len(p)+1)},'normal',p,{});self.assertIsNone(got);self.assertEqual(why,'not_declared')
        got,why=M.prove({'md5':'0'*32,'length':str(len(p)),'hdlength':'7'},'hd',p,{});self.assertIsNone(got)  # hd needs hdlength
        got,why=M.prove({'length':'0'},'normal',p,{});self.assertIsNone(got)
        got,why=M.prove({'md5':md,'length':str(len(p))},'normal',b'\xff\xd8\xff'+p[3:-2],{});self.assertIsNone(got)  # truncated body
    def test_container_must_be_declared(self):
        got,why=M.prove({'md5':'0'*32,'length':'10'},'normal',b'wxgf'+b'x'*50,{});self.assertEqual(why,'container_not_declared')
        got,why=M.prove({'md5':'0'*32,'length':'54'},'normal',b'wxgf'+b'x'*50,M.TOOLS_STR);self.assertEqual(why,'container_decode_refused')
        got,why=M.prove({},'thumbnail',b'wxgf'+b'x'*50,{});self.assertEqual(why,'thumbnail_container')
    def test_container_colour_alpha(self):
        import subprocess
        def hevc(img,fmt):
            b=io.BytesIO();img.save(b,'PNG')
            r=subprocess.run(['/opt/homebrew/bin/ffmpeg','-v','error','-f','png_pipe','-i','pipe:0','-c:v','libx265','-x265-params','log-level=none:lossless=1','-pix_fmt',fmt,'-frames:v','1','-f','hevc','pipe:1'],input=b.getvalue(),capture_output=True);assert r.returncode==0;return r.stdout
        col=Image.new('RGB',(64,48),(200,30,30));half=Image.new('L',(64,48),255);half.paste(0,(0,0,32,48))
        out=M.decode_container(b'wxgf'+b'\x00'*36+hevc(half,'gray')+hevc(col,'yuv444p'),M.TOOLS_STR)
        with Image.open(io.BytesIO(out)) as im:
            self.assertEqual((im.mode,im.size),('RGBA',(64,48)));self.assertEqual(im.getpixel((5,5))[3],0);self.assertEqual(im.getpixel((50,5))[3],255)
        out=M.decode_container(b'wxgf'+b'\x00'*36+hevc(Image.new('L',(64,48),255),'gray')+hevc(col,'yuv444p'),M.TOOLS_STR)
        with Image.open(io.BytesIO(out)) as im:self.assertEqual(im.mode,'RGB')
        with self.assertRaises(ValueError):M.decode_container(b'wxgf'+b'\x00'*36+hevc(half,'gray')+hevc(half,'gray'),M.TOOLS_STR)
        with self.assertRaises(ValueError):M.decode_container(b'wxgf'+b'\x00'*36+hevc(half,'gray')+hevc(Image.new('L',(32,48),255),'gray')+hevc(col,'yuv444p'),M.TOOLS_STR)
    def test_file_attachment(self):
        import zipfile,time as _t
        with tempfile.TemporaryDirectory(dir='/Volumes/Data/wechat-sync/collector/work/tmp') as tmp:
            acct=Path(tmp);ts=1790000000;mo=__import__('datetime').datetime.fromtimestamp(ts).strftime('%Y-%m');d=acct/'msg'/'file'/mo;d.mkdir(parents=True)
            body=b'print(1)\n'*50;md=hashlib.md5(body).hexdigest()
            def row(md5=md,n=len(body),title='a.py',ext='py'):
                x=f'<msg><appmsg><title>{title}</title><type>6</type><appattach><totallen>{n}</totallen><fileext>{ext}</fileext></appattach><md5>{md5}</md5></appmsg></msg>'
                return (None,)*7+(ts,49,x)
            (d/'a.py').write_bytes(body)
            f,notes=M.observe_file(acct,row());self.assertEqual(len(f),1);self.assertEqual((f[0]['fmt'],f[0]['proof']['kind']),('attachment','appmsg_md5_totallen'))
            f,notes=M.observe_file(acct,row(md5='0'*32));self.assertEqual(f,[]);self.assertIn('file:md5_differs',notes)
            f,notes=M.observe_file(acct,row(n=len(body)+1));self.assertEqual(f,[]);self.assertIn('file:size_differs',notes)
            os.link(d/'a.py',d/'b.py');f,notes=M.observe_file(acct,row());self.assertEqual(f,[]);self.assertIn('file:unsafe_inode',notes);os.unlink(d/'b.py')
            f,notes=M.observe_file(acct,row(title='../a.py'));self.assertEqual(f,[])  # unsafe title is never used
            zb=io.BytesIO()
            with zipfile.ZipFile(zb,'w') as z:z.writestr('x.txt','hello'*100)
            zz=bytearray(zb.getvalue());(d/'g.zip').write_bytes(zz)
            f,_=M.observe_file(acct,row(md5=hashlib.md5(zz).hexdigest(),n=len(zz),title='g.zip',ext='zip'));self.assertEqual(f[0]['fmt'],'zip_container')
            i=zz.find(b'hello');zz[i]^=1;(d/'g.zip').write_bytes(zz)
            f,notes=M.observe_file(acct,row(md5=hashlib.md5(zz).hexdigest(),n=len(zz),title='g.zip',ext='zip'));self.assertEqual(f,[]);self.assertIn('file:zip_invalid',notes)
            self.assertFalse(M.is_file((None,)*8+(49,'<msg><appmsg><type>5</type></appmsg></msg>')))
    def test_video(self):
        import subprocess,json as _j,base64 as _b
        def mp4(path,vcodec,extra=()):
            r=subprocess.run(['/opt/homebrew/bin/ffmpeg','-v','error','-f','lavfi','-i','testsrc=size=98x66:rate=10:duration=1','-f','lavfi','-i','sine=duration=1',
                              '-c:v',vcodec,*extra,'-pix_fmt','yuv420p','-c:a','aac','-shortest','-y',str(path)],capture_output=True);assert r.returncode==0,r.stderr;return path.read_bytes()
        def packed(st):
            inner=b'\x42\x20'+st.encode();body=b'\x08\x19\x10\x02\x22'+bytes([len(inner)])+inner+b'\x58\x00'
            return _j.dumps({'packed_info_data':{'encoding':'base64','data':_b.b64encode(body).decode()}})
        st='0123456789abcdef0123456789abcdef'
        self.assertEqual(M.video_stem(packed(st)),st)
        with self.assertRaises(ValueError):M.video_stem(packed('X'*32))
        with self.assertRaises(ValueError):M.video_stem(_j.dumps({'packed_info_data':{'encoding':'base64','data':_b.b64encode(b'\x22\x05\x42\x20').decode()}}))  # truncated
        with tempfile.TemporaryDirectory(dir='/Volumes/Data/wechat-sync/collector/work/tmp') as tmp:
            acct=Path(tmp);ts=1790000000;mo=__import__('datetime').datetime.fromtimestamp(ts).strftime('%Y-%m');d=acct/'msg'/'video'/mo;d.mkdir(parents=True)
            h264=mp4(d/(st+'.mp4'),'libx264');hevc=mp4(acct/'h.mp4','libx265',('-x265-params','log-level=none'))
            def row(attrs):
                x='<msg><videomsg '+' '.join(f'{k}="{v}"' for k,v in attrs.items())+' /></msg>'
                return (None,)*7+(ts,43,x,None,packed(st))
            ok={'md5':hashlib.md5(h264).hexdigest(),'length':str(len(h264))}
            f,notes=M.observe_video(acct,row(ok),M.TOOLS_STR)
            self.assertEqual([(v['role'],v['disp'],v['fmt']) for v in f],[('video_original',1,'iso_bmff')]);self.assertEqual(f[0]['proof']['kind'],'videomsg_md5_length')
            self.assertEqual((f[0]['meta']['width'],f[0]['meta']['height']),(98,66))
            f,notes=M.observe_video(acct,row(dict(ok,md5='0'*32)),M.TOOLS_STR)  # declared length but wrong MD5: locator_length tier
            self.assertEqual([(v['role'],v['disp']) for v in f],[('video_original',1)]);self.assertEqual(f[0]['proof']['kind'],'videomsg_locator_length');self.assertIn('video.mp4:locator_length',notes)
            f,notes=M.observe_video(acct,row(dict(length=str(len(h264)))),M.TOOLS_STR)  # declared length only, MD5 absent: same locator_length tier
            self.assertEqual([(v['role'],v['disp']) for v in f],[('video_original',1)]);self.assertEqual(f[0]['proof']['kind'],'videomsg_locator_length');self.assertIn('video.mp4:locator_length',notes)
            f,notes=M.observe_video(acct,row(dict(ok,md5='nothex')),M.TOOLS_STR);self.assertEqual((f,notes),([],[]))  # malformed declared MD5: refused
            f,notes=M.observe_video(acct,row(dict(ok,length=str(len(h264)+1))),M.TOOLS_STR);self.assertEqual(f,[]);self.assertIn('video.mp4:size_differs',notes)
            f,notes=M.observe_video(acct,row({}),M.TOOLS_STR);self.assertEqual((f,notes),([],[]))  # nothing declared -> nothing admitted
            os.link(d/(st+'.mp4'),acct/'other.mp4');f,notes=M.observe_video(acct,row(ok),M.TOOLS_STR);self.assertEqual(f,[]);self.assertIn('video.mp4:unsafe_inode',notes);os.unlink(acct/'other.mp4')
            (d/(st+'.mp4')).write_bytes(b'\x00\x00\x00\x18ftypmp42'+b'\x00'*(len(h264)-12));bad={'md5':hashlib.md5((d/(st+'.mp4')).read_bytes()).hexdigest(),'length':str(len(h264))}
            f,notes=M.observe_video(acct,row(bad),M.TOOLS_STR);self.assertEqual(f,[]);self.assertTrue(any(n.startswith('video:') for n in notes))  # declared but not a decodable video
            (d/(st+'_raw.mp4')).write_bytes(hevc);(d/(st+'.mp4')).write_bytes(h264)
            f,notes=M.observe_video(acct,row(dict(ok,rawmd5=hashlib.md5(hevc).hexdigest(),rawlength=str(len(hevc)))),M.TOOLS_STR)  # raw wins; HEVC gets a compatible copy
            self.assertEqual([(v['role'],v['disp']) for v in f],[('video_original',0),('video_compatible',1)]);self.assertEqual(f[0]['proof']['name'],st+'_raw.mp4')
            self.assertEqual(f[1]['valid']['video_codec'],'h264');self.assertEqual(f[1]['valid']['original_sha256'],f[0]['sha']);self.assertEqual((f[1]['meta']['width'],f[1]['meta']['height']),(98,66))
            g,_=M.observe_video(acct,row(dict(ok,rawmd5=hashlib.md5(hevc).hexdigest(),rawlength=str(len(hevc)))),M.TOOLS_STR);self.assertEqual(g[1]['sha'],f[1]['sha'])  # reproducible
            f,notes=M.observe_video(acct,row(dict(ok,rawmd5='0'*32,rawlength=str(len(hevc)))),M.TOOLS_STR)  # md5-exact beats a locator_length raw
            self.assertEqual([(v['role'],v['disp']) for v in f],[('video_original',1)]);self.assertEqual(f[0]['proof']['kind'],'videomsg_md5_length');self.assertEqual(f[0]['proof']['name'],st+'.mp4')
            f,notes=M.observe_video(acct,row(dict(ok,md5='0'*32,rawmd5='0'*32,rawlength=str(len(hevc)))),M.TOOLS_STR)  # raw wins within the locator_length tier; transcode kind follows the tier
            self.assertEqual([(v['role'],v['disp']) for v in f],[('video_original',0),('video_compatible',1)])
            self.assertEqual(f[0]['proof']['kind'],'videomsg_locator_length');self.assertEqual(f[0]['proof']['name'],st+'_raw.mp4');self.assertEqual(f[1]['proof']['kind'],'videomsg_locator_length_transcoded')
            self.assertTrue(M.is_video((None,)*8+(43,)));self.assertFalse(M.is_video((None,)*8+(3,)))
    def test_silk_structure(self):
        pk=lambda b:len(b).to_bytes(2,'little')+b
        ok=b'\x02#!SILK_V3'+pk(b'\n'*10)+pk(b'x'*30)+(-1).to_bytes(2,'little',signed=True)
        self.assertEqual(M.silk_packets(ok),2)  # 0a00 is a ten-byte packet, never a newline
        self.assertEqual(M.silk_packets(b'#!SILK_V3'+pk(b'y'*5)),1)
        for bad in (ok.replace(b'\n',b''),ok[:-3],b'#!SILK_V3',b'RIFF'+ok,ok+b'\x00'):
            with self.assertRaises(ValueError):M.silk_packets(bad)
    def test_playable_video_skip_guard(self):
        # plan skips observe_video when the message already has a playable linked video (adds would be [] anyway);
        # the predicate must be exactly the adds decision's one: a displayable iso_bmff among linked assets.
        A=lambda fmt,disp:(None,None,fmt,None,None,None,disp)
        self.assertTrue(M.playable_video({'media_assets':[A('jpeg',1),A('iso_bmff',1)]}))
        self.assertFalse(M.playable_video({'media_assets':[A('iso_bmff',0)]}))  # registered but not playable
        self.assertFalse(M.playable_video({'media_assets':[A('jpeg',1)]}))
        self.assertFalse(M.playable_video({'media_assets':[]}))
    def test_variant_hardlinks(self):
        with tempfile.TemporaryDirectory(dir='/Volumes/Data/wechat-sync/collector/work/tmp') as t:
            d=Path(t);s='a'*32;(d/(s+'.dat')).write_bytes(b'x'*10);os.link(d/(s+'.dat'),d/(s+'_h.dat'))
            r=M.read_variant(d,s,'_h.dat');self.assertEqual(r,b'x'*10);self.assertNotIsInstance(r,M.Linked)  # same-stem links are normal
            os.link(d/(s+'.dat'),d/'other.dat');r=M.read_variant(d,s,'_h.dat')  # cross-stem: bytes marked Linked, filtered later by proof kind
            self.assertIsInstance(r,M.Linked);self.assertEqual(bytes(r),b'x'*10);self.assertEqual(r.foreign,1)
            (d/(s+'_t.dat')).symlink_to(d/'other.dat');self.assertEqual(M.read_variant(d,s,'_t.dat'),'unsupported_inode_or_size')
            self.assertIsNone(M.read_variant(d,'b'*32,'_h.dat'))
            with self.assertRaises(ValueError):M.read_variant(d,s,'.jpg')
    def test_foreign_hardlink_association(self):
        # WeChat deduplicates identical content across chats into one inode. Content-MD5-bound proofs admit the
        # cross-linked variant (both messages then share one SHA-addressed asset); weaker proof tiers keep refusing.
        import base64 as _b, json as _j, hashlib as _h, datetime as _dt
        def packed_img(st):
            inner=b'\x22\x20'+st.encode();body=b'\x1a'+bytes([len(inner)])+inner
            return _j.dumps({'packed_info_data':{'encoding':'base64','data':_b.b64encode(body).decode()}})
        st='0123456789abcdef0123456789abcdef';zero='0'*32
        with tempfile.TemporaryDirectory(dir='/Volumes/Data/wechat-sync/collector/work/tmp') as tmp:
            acct=Path(tmp);conv='peer_x';ts=1790000000;mo=_dt.datetime.fromtimestamp(ts).strftime('%Y-%m')
            d=acct/'msg'/'attach'/_h.md5(conv.encode()).hexdigest()/mo/'Img';d.mkdir(parents=True)
            plain=jpeg(1200,800);md=_h.md5(plain).hexdigest();(d/(st+'.dat')).write_bytes(v2(plain,KEY,XOR))
            def row(content):
                r=[None]*12;r[5]=conv;r[7]=ts;r[8]=3;r[9]=content;r[11]=packed_img(st);return r
            keys=[(XOR,KEY)];decl_c=f'<msg><img md5="{md}" length="{len(plain)}"/></msg>'
            f,notes=M.observe(acct,keys,row(decl_c),row(decl_c),{})  # sole link: declared, unmarked
            self.assertEqual(len(f),1);self.assertEqual(f[0]['proof']['kind'],'declared');self.assertNotIn('shared_inode',f[0]['proof'])
            os.link(d/(st+'.dat'),acct/'elsewhere.dat')  # cross-stem link: declared still admits, marked
            f,notes=M.observe(acct,keys,row(decl_c),row(decl_c),{})
            self.assertEqual(len(f),1);self.assertEqual(f[0]['proof']['kind'],'declared');self.assertEqual(f[0]['proof']['shared_inode'],1)
            loc_c=f'<msg><img md5="{zero}" length="{len(plain)}"/></msg>'  # same inode, locator_length tier: refused
            f,notes=M.observe(acct,keys,row(loc_c),row(loc_c),{})
            self.assertEqual(f,[]);self.assertIn('.dat:foreign_hardlink_locator_length',notes)
            th_c=f'<msg><img md5="{md}" length="{len(plain)}" cdnthumbwidth="1200" cdnthumbheight="800" cdnthumblength="{len(plain)}"/></msg>'
            (d/(st+'_t.dat')).write_bytes(v2(plain,KEY,XOR));os.link(d/(st+'_t.dat'),acct/'thumb_elsewhere.dat')
            f,notes=M.observe(acct,keys,row(th_c),row(th_c),{})  # cross-linked thumbnail refused; declared large still admitted
            self.assertIn('_t.dat:foreign_hardlink_thumbnail',notes)
            self.assertEqual(len(f),1);self.assertEqual(f[0]['proof']['kind'],'declared')
    def test_key_derivation_from_names_only(self):
        with tempfile.TemporaryDirectory(dir='/Volumes/Data/wechat-sync/collector/work/tmp') as t:
            k=Path(t);(k/'key_300_x.statistic').write_text('');(k/'key_0_x').write_text('');(k/'unrelated').write_text('')
            old=M.KV;M.KV=k
            try:ks=M.keys_for(Path('/x/alice_2f04'))
            finally:M.KV=old
            self.assertEqual(ks,[(300&255,hashlib.md5(b'300alice_2f04').hexdigest()[:16].encode()),(300&255,hashlib.md5(b'300alice').hexdigest()[:16].encode())])
if __name__=='__main__':unittest.main(verbosity=1)
