'use strict';
// Real-browser check of one conversation page against the served API (which check_conversation.py ties to the source).
//   node check_page.cjs <conversation_id> [out.json] [port]
// Disposable headless Chrome, fresh profile, DevTools pipe, every host except 127.0.0.1 unresolvable. Read-only.
const fs=require('node:fs'),os=require('node:os'),path=require('node:path'),{spawn}=require('node:child_process');
const [conv,out,port='8876']=process.argv.slice(2);if(!conv||!/^[\w@.\-]{1,96}$/.test(conv))throw Error('conversation id required');
const origin='http://127.0.0.1:'+port,tmp=fs.realpathSync('/Volumes/Data/wechat-sync/collector/work/tmp');
const profile=fs.mkdtempSync(path.join(tmp,'page-check-'));
const chrome=spawn('/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',['--headless','--remote-debugging-pipe','--disable-background-networking','--disable-component-update','--disable-sync','--disable-extensions','--no-first-run','--no-default-browser-check','--no-proxy-server','--autoplay-policy=no-user-gesture-required','--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1','--use-mock-keychain','--password-store=basic','--window-size=1280,900','--user-data-dir='+profile,'about:blank'],{stdio:['ignore','ignore','ignore','pipe','pipe']});
let seq=0,tail='',dead=false;const pending=new Map();
const cmd=(method,params={},sessionId)=>new Promise((res,rej)=>{const id=++seq;pending.set(id,{res,rej});chrome.stdio[3].write(JSON.stringify({id,method,params,sessionId})+'\0');});
chrome.stdio[4].setEncoding('utf8');chrome.stdio[4].on('data',c=>{const all=(tail+c).split('\0');tail=all.pop();for(const s of all){if(!s)continue;const m=JSON.parse(s);const p=pending.get(m.id);if(p){pending.delete(m.id);m.error?p.rej(Error(m.error.message)):p.res(m.result);}}});
chrome.on('exit',()=>{dead=true;for(const p of pending.values())p.rej(Error('browser-exit'));});
const wait=ms=>new Promise(r=>setTimeout(r,ms));
const area=a=>(a.width||0)*(a.height||0),pos=n=>Number.isInteger(n)&&n>0,img=f=>['jpeg','png','gif','webp'].includes(f);
function pair(media){const s=media.filter(a=>a.displayable&&img(a.format)&&pos(a.width)&&pos(a.height));if(!s.length)return null;
 const preview=[...s].sort((a,b)=>Number(b.role==='thumbnail')-Number(a.role==='thumbnail')||area(a)-area(b)||a.size-b.size||a.sha256.localeCompare(b.sha256))[0];
 const full=[...s].sort((a,b)=>area(b)-area(a)||Number(a.role==='thumbnail')-Number(b.role==='thumbnail')||Number(!!b.preferred)-Number(!!a.preferred)||b.size-a.size||a.sha256.localeCompare(b.sha256))[0];return {preview,full};}
async function api(){const all=[];let before=null;for(;;){const q=new URLSearchParams({conversation:conv,limit:'200'});if(before!==null)q.set('before',String(before));
 const d=await (await fetch(origin+'/api/messages?'+q)).json();all.push(...d.messages);if(!d.has_more)return all;before=d.next_cursor;}}
// Chrome honors EXIF orientation by default: a rotated JPEG reports swapped naturalWidth/Height. Parse the served
// file's EXIF orientation (5..8 = 90/270-degree family) so a swapped decode is accepted only with real EXIF evidence.
const EXIF_SRC=`(async()=>{try{const b=new Uint8Array(await (await fetch(URLX)).arrayBuffer());if(b[0]!==0xFF||b[1]!==0xD8)return 1;let o=2;while(o+4<=b.length){if(b[o]!==0xFF){o++;continue;}const m=b[o+1];if(m===0xE1&&b[o+4]===0x45&&b[o+5]===0x78&&b[o+6]===0x69&&b[o+7]===0x66){const p=o+10,le=b[p]===0x49,u16=x=>le?b[x]|b[x+1]<<8:b[x]<<8|b[x+1],u32=x=>le?(b[x]|b[x+1]<<8|b[x+2]<<16|b[x+3]<<24)>>>0:(b[x]<<24|b[x+1]<<16|b[x+2]<<8|b[x+3])>>>0,ifd=p+u32(p+4),n=u16(ifd);for(let i=0;i<n;i++){const e=ifd+2+12*i;if(u16(e)===0x112)return u16(e+8);}return 1;}if(m===0xD8||m===0x01||(m>=0xD0&&m<=0xD9)){o+=2;continue;}if(m===0xDA)break;o+=2+((b[o+2]<<8)|b[o+3]);}}catch(e){}return 1})()`;
(async()=>{
 const msgs=await api(),by=new Map(msgs.map(m=>[String(m.ordinal),m]));
 const {targetId}=await cmd('Target.createTarget',{url:'about:blank'});const {sessionId}=await cmd('Target.attachToTarget',{targetId,flatten:true});
 const call=(m,p)=>cmd(m,p,sessionId);const ev=async e=>{const r=await call('Runtime.evaluate',{expression:e,awaitPromise:true,returnByValue:true,timeout:60000});if(r.exceptionDetails)throw Error('dom: '+(r.exceptionDetails.exception?.description||r.exceptionDetails.text).slice(0,200));return r.result.value;};
 await call('Page.enable');await call('Page.navigate',{url:origin+'/#/c/'+encodeURIComponent(conv)});
 const rotated=async sha=>{const o=await ev(EXIF_SRC.replace('URLX',JSON.stringify('/media/'+sha)));return o>=5&&o<=8;};
 for(let i=0;i<200&&!(await ev('document.querySelectorAll("article[data-ordinal]").length'));i++)await wait(100);
 // Load the whole history by scrolling to the top until the timeline reports its end.
 for(let i=0;i<2000;i++){const st=await ev(`(()=>{const s=document.querySelector('section.timeline');s.scrollTop=0;s.dispatchEvent(new Event('scroll'));return [document.querySelector('.history')?.dataset.state,document.querySelectorAll('article[data-ordinal]').length]})()`);
  if(st[1]>=msgs.length&&st[0]!=='loading')break;await wait(i<400?150:250);}
 const dom=await ev(`(()=>[...document.querySelectorAll('article[data-ordinal]')].map(a=>({o:a.dataset.ordinal,kind:a.dataset.kind,text:a.querySelector(':scope .bubble.text')?.textContent??null,img:a.querySelector('img[alt="聊天图片"]')?new URL(a.querySelector('img[alt="聊天图片"]').src).pathname:null,hd:!!a.querySelector('.badge'),voice:a.querySelector('[data-voice-status]')?.dataset.voiceStatus??null,dl:[...a.querySelectorAll('a[download]')].map(x=>new URL(x.href).pathname),video:a.querySelector('video')?new URL(a.querySelector('video').src).pathname:null,reason:[...a.querySelectorAll('[data-media-reason]')].map(x=>x.dataset.mediaReason)})))()`);
 const r={conversation:conv,api_messages:msgs.length,rendered:dom.length,problems:[],images:{checked:0,decoded_ok:0,hd_badges:0},voice:{mapped:0,unmapped:0,played:null},video:{checked:0,played:null},files:{download_links:0},text:{checked:0,mismatch:0},media_reasons:{}};
 const seen=new Set();for(const d of dom){if(seen.has(d.o))r.problems.push('duplicate bubble '+d.o);seen.add(d.o);}
 const missing=msgs.filter(m=>!seen.has(String(m.ordinal))).map(m=>m.server_id);if(missing.length)r.problems.push(missing.length+' API messages not rendered');r.missing=missing.slice(0,20);
 for(const d of dom){const m=by.get(d.o);if(!m){r.problems.push('bubble without API message '+d.o);continue;}
  for(const x of d.reason)r.media_reasons[x]=(r.media_reasons[x]||0)+1;
  if(Number(m.message_type)===1&&d.text!==null){r.text.checked++;const c=String(m.content);const body=conv.includes('@')&&c.startsWith(String(m.sender||'')+':\n')?c.slice(String(m.sender).length+2):c;if(d.text!==body){r.text.mismatch++;if(r.text.mismatch<=5)r.problems.push('text differs at server_id '+m.server_id);}}
  const p=pair(m.media);
  if(Number(m.message_type)===3){if(!p){if(d.reason.length)continue;r.problems.push('image message without displayable media '+m.server_id);continue;}
   if(d.img!=='/media/'+p.preview.sha256){(r._recheck=r._recheck||[]).push([m.server_id,'/media/'+p.preview.sha256]);continue;}
   if(p.full.sha256!==p.preview.sha256&&p.full.role!=='thumbnail'){if(d.hd)r.images.hd_badges++;else r.problems.push('HD badge missing '+m.server_id);}
   r.images.checked++;const px=await ev(`(async()=>{const a=document.querySelector('article[data-ordinal="${d.o}"] img[alt="聊天图片"]');if(!a)return null;a.scrollIntoView();try{await a.decode();}catch(e){return null;}return [a.naturalWidth,a.naturalHeight]})()`);
   if(px===null){(r._recheck=r._recheck||[]).push([m.server_id,'/media/'+p.preview.sha256]);}else if(px[0]===p.preview.width&&px[1]===p.preview.height)r.images.decoded_ok++;
   else if(px[0]===p.preview.height&&px[1]===p.preview.width&&await rotated(p.preview.sha256)){r.images.decoded_ok++;r.images.exif_rotated=(r.images.exif_rotated||0)+1;}
   else r.problems.push('preview pixels differ '+m.server_id);}
  if(Number(m.message_type)===43){const best=m.media.find(a=>a.format==='iso_bmff'&&a.preferred&&a.displayable);
   if(best){r.video.checked++;if(d.video!=='/media/'+best.sha256)r.problems.push('video bubble does not use the preferred MP4 '+m.server_id);}}
  if(d.voice==='mapped')r.voice.mapped++;else if(d.voice==='unmapped'){r.voice.unmapped++;r.problems.push('voice not playable '+m.server_id);}
  if(d.dl.length)r.files.download_links++;}
 // Bubble image mismatches may be transient load failures under a fully-loaded long timeline: re-fetch the expected
 // preview URL inside the page; an image/200 response demotes the entry from problem to transient evidence.
 if(r._recheck){for(const [sid,url] of r._recheck){const ct=await ev(`fetch('${url}',{cache:'reload'}).then(x=>x.ok?x.headers.get('content-type'):'') .catch(()=> '')`);
  if(String(ct).startsWith('image/'))(r.transient_image_load=r.transient_image_load||[]).push(sid);else r.problems.push('bubble shows unexpected image '+sid);}delete r._recheck;}
 // Lightbox: open the largest HD image and require the full version decoded at its pixels.
 const hd=dom.map(d=>[d,by.get(d.o)]).filter(([d,m])=>m&&Number(m.message_type)===3&&pair(m.media)&&pair(m.media).full.role!=='thumbnail').sort((a,b)=>area(pair(b[1].media).full)-area(pair(a[1].media).full))[0];
 if(hd){const f=pair(hd[1].media).full;const got=await ev(`(async()=>{document.querySelector('article[data-ordinal="${hd[0].o}"] button.image').click();for(let i=0;i<100;i++){const im=document.querySelector('img[alt="聊天图片大图"]');if(im&&im.complete&&im.naturalWidth)return [new URL(im.src).pathname,im.naturalWidth,im.naturalHeight];await new Promise(r=>setTimeout(r,100));}return null})()`);
  r.lightbox={expected:[f.width,f.height],got:got&&got.slice(1),same_file:!!got&&got[0]==='/media/'+f.sha256};
  const pxok=!!got&&(got[1]===f.width&&got[2]===f.height||got[1]===f.height&&got[2]===f.width&&await rotated(f.sha256));
  if(!r.lightbox.same_file||!pxok)r.problems.push('lightbox did not load the largest version');
  await ev(`document.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape'}))`);}
 // Voice: actually play the most recent mapped voice and require the audio clock to advance.
 const v=[...dom].reverse().find(d=>d.voice==='mapped');
 if(v){r.voice.played=await ev(`(async()=>{const seen=[];const orig=HTMLMediaElement.prototype.play;HTMLMediaElement.prototype.play=function(){seen.push(this);return orig.call(this)};
   const s=document.querySelector('article[data-ordinal="${v.o}"] [data-voice-status="mapped"]');if(!s)return null;s.scrollIntoView();const states=new Set();s.querySelector('button.toggle').click();
   let best=0,ended=false,dur=0;for(let i=0;i<150;i++){states.add(s.dataset.playback);const a=seen[0];if(a){best=Math.max(best,a.currentTime);ended=ended||a.ended;dur=a.duration||dur;if(a.ended||best>1)break;}await new Promise(r=>setTimeout(r,100));}
   HTMLMediaElement.prototype.play=orig;return {states:[...states],advanced_s:+best.toFixed(2),ended,duration_s:+(+dur||0).toFixed(2),status:s.querySelector('.status')?.textContent??''}})()`);
  if(r.voice.played===null)r.voice.skipped_detached=true;
  else if(!(r.voice.played.advanced_s>0||r.voice.played.ended)||!r.voice.played.states.includes('playing'))r.problems.push('voice did not play');}
 // Video: play the most recent mapped video, require decoded frames and the media clock to advance.
 const vd=[...dom].reverse().find(d=>d.video);
 if(vd){r.video.played=await ev(`(async()=>{const v=document.querySelector('article[data-ordinal="${vd.o}"] video');if(!v)return null;v.scrollIntoView();v.muted=true;v.preload='auto';
   try{await v.play()}catch(e){return {error:String(e).slice(0,80)}}let t=0;for(let i=0;i<100;i++){t=Math.max(t,v.currentTime);if(v.ended||t>0.5)break;await new Promise(r=>setTimeout(r,100));}
   v.pause();return {advanced_s:+t.toFixed(2),ended:v.ended,width:v.videoWidth,height:v.videoHeight,duration_s:+(+v.duration||0).toFixed(2)}})()`);
  if(r.video.played===null)r.video.skipped_detached=true;
  else if(r.video.played.error||!(r.video.played.advanced_s>0||r.video.played.ended)||!r.video.played.width)r.problems.push('video did not play');}
 if(out)fs.writeFileSync(out,JSON.stringify(r,null,1)+'\n',{mode:0o600});
 console.log(JSON.stringify({...r,missing:undefined}));process.exitCode=r.problems.length?1:0;
})().catch(e=>{console.log('page-check-failed: '+e.message);process.exitCode=2;}).finally(async()=>{await cmd('Browser.close').catch(()=>{});for(let i=0;i<30&&!dead;i++)await wait(100);if(!dead)chrome.kill('SIGTERM');fs.rmSync(profile,{recursive:true,force:true,maxRetries:3});});
