'use strict';
// Check the actual local page, without requesting any chat or logging row content.
const fs = require('node:fs');
const {createHash} = require('node:crypto');
const path = require('node:path');
const {pathToFileURL} = require('node:url');
const {spawn,execFileSync} = require('node:child_process');
const root = '/Volumes/Data/wechat-sync';
const tmp = path.join(root,'collector/work/tmp');
const job = process.argv[2];
if (!/^[0-9a-f]{32}$/.test(job) || fs.realpathSync(tmp) !== tmp) throw Error('invalid job or root');
const folder = path.join(root,'exports',job);
if (fs.realpathSync(folder)!==folder || (fs.statSync(folder).mode & 0o077)) throw Error('unsafe directory');
const pin=process.argv[3];
if(!/^[a-f0-9]{64}$/.test(pin)) throw Error('expected a trusted manifest digest');
const checked=JSON.parse(execFileSync('/Users/sun/Library/Application Support/violoop/pc/runtime/python/venv/bin/python3',
  ['-IB',path.join(__dirname,'collection_site.py'),'verify','--job',job,'--expect',pin],{encoding:'utf8'}));
const js=fs.readFileSync(path.join(folder,'entries.js'),'utf8');
const expected=JSON.parse(js.slice('window.collectionSnapshot='.length,-2));
const files=expected.flatMap(g=>g.rows.flatMap(r=>r.media?.files||[]));
const attachments=files.filter(f=>!f.displayable);
const file = pathToFileURL(path.join(folder,'index.html')).href;
const local = 'http://127.0.0.1:8877/';
const archive = 'http://127.0.0.1:8876/';
const profile = fs.mkdtempSync(path.join(tmp,'library-browser-'));
const downloads=fs.mkdtempSync(path.join(profile,'attachments-'));
function downloadDigest(name) {
  const file=path.join(downloads,name);
  const fd=fs.openSync(file,fs.constants.O_RDONLY | fs.constants.O_NOFOLLOW | fs.constants.O_NONBLOCK);
  try {
    const st=fs.fstatSync(fd);
    ensure(st.isFile() && st.nlink===1 && st.size<=512*1024**2,'invalid download');
    const hash=createHash('sha256'), buf=Buffer.alloc(256*1024);
    let read;
    while((read=fs.readSync(fd,buf,0,buf.length,null))) hash.update(buf.subarray(0,read));
    return hash.digest('hex');
  } finally {fs.closeSync(fd);}
}
const chrome = spawn('/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',[
  '--headless','--remote-debugging-pipe','--disable-background-networking','--disable-component-update',
  '--disable-sync','--disable-extensions','--no-first-run','--no-default-browser-check','--no-proxy-server',
  '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1','--use-mock-keychain','--password-store=basic',
  '--user-data-dir='+profile, '--window-size=1320,920', 'about:blank'
],{stdio:['ignore','ignore','ignore','pipe','pipe']});
const sleep = n => new Promise(res=>setTimeout(res,n));
let seq=0, tail='', dead=false, blocked=0, external=0;
const pending=new Map();
function send(method,params={},sessionId) {
  return new Promise((resolve,reject)=>{
    if (dead) return reject(Error('browser stopped'));
    pending.set(++seq,{resolve,reject});
    chrome.stdio[3].write(JSON.stringify({id:seq,method,params,sessionId})+'\0');
  });
}
chrome.on('exit',()=>{
  dead=true;
  for (const job of pending.values()) job.reject(Error('browser exited'));
});
chrome.stdio[4].setEncoding('utf8');
chrome.stdio[4].on('data',buf=>{
  const lines=(tail+buf).split('\0');tail=lines.pop();
  for (const line of lines) {
    if (!line) continue;
    const msg=JSON.parse(line);
    const p=pending.get(msg.id);
    if (p) {
      pending.delete(msg.id);
      if(msg.error)p.reject(Error('browser protocol error'));else p.resolve(msg.result);
    }
    if (msg.method==='Network.requestWillBeSent') {
      const u=msg.params.request.url;
      if (/^https?:/.test(u) && !u.startsWith(archive) && !u.startsWith(local)) external++;
    }
    if (msg.method==='Fetch.requestPaused') {
      blocked++;
      const payload={conversations:[],counts:{all:0,group:0,contact:0},total:0,has_more:false,next_offset:0};
      send('Fetch.fulfillRequest',{requestId:msg.params.requestId,responseCode:200,
        responseHeaders:[{name:'Content-Type',value:'application/json'}],
        body:Buffer.from(JSON.stringify(payload)).toString('base64')},msg.sessionId).catch(()=>{});
    }
  }
});
function ensure(value,why) { if(!value)throw Error(why); }
async function attach(targetId) {
  const {sessionId}=await send('Target.attachToTarget',{targetId,flatten:true});
  const call=(method,params)=>send(method,params,sessionId);
  const evaluate=async expression=>{
    const r=await call('Runtime.evaluate',{expression,returnByValue:true,awaitPromise:true,userGesture:true,timeout:30000});
    ensure(!r.exceptionDetails,'DOM evaluation failed');
    return r.result.value;
  };
  const wait=async (expr,name)=>{
    for(let n=0;n<110;n++){
      if(await evaluate(expr))return;
      await sleep(50);
    }
    throw Error('timeout: '+name);
  };
  await call('Page.enable');
  await call('Network.enable');
  return {call,evaluate,wait};
}
const audit = async function() {
  const section = location.hash.slice(1);
  const groups = window.collectionSnapshot;
  const ref = new Map();
  for(const [i,g] of groups.entries()) {
    if (g.kind===section) for (const row of g.rows) ref.set('s'+i+'-'+row.id, row);
  }
  const seen=new Set();
  const $=id=>document.getElementById(id);
  let mismatched=0,pages=0,missing=0,media=0,labelled=0,decoded=0,played=0,downloadLinks=0;
  async function preview(el,asset) {
    const source=el.getAttribute('src') || el.getAttribute('href');
    if(source!==asset.path)return false;
    if (!asset.displayable) {
      if (!el.matches('a[download]'))return false;
      if (location.protocol==='http:')el.click();
      downloadLinks++;
      return true;
    }
    if (el.tagName==='IMG') {
      el.loading='eager';
      await el.decode();
      if (!el.naturalWidth || !el.naturalHeight)return false;
      decoded++;
      return true;
    }
    if (el.tagName!=='VIDEO')return false;
    el.muted=true;
    try {
      await el.play();
      for(let n=0;n<80&&!el.currentTime;n++)await new Promise(resolve=>setTimeout(resolve,35));
      if(!(el.currentTime>0 && el.videoWidth>0 && el.videoHeight>0 && el.duration>0))return false;
      played++;
      return true;
    } finally { el.pause(); }
  }
  const aligned=()=>document.body.scrollWidth<=window.innerWidth+2;
  const inside=el=>!!el && el.getBoundingClientRect().width>0 && el.getBoundingClientRect().height>0;
  do {
    pages++;
    for(const card of document.querySelectorAll('article')) {
      const k=card.dataset.entry, row=ref.get(k), heading=card.querySelector('h2');
      if (!row || !inside(heading) || seen.has(k)) { mismatched++; continue; }
      seen.add(k);
      if (!heading.textContent.trim()) missing++;
      if (section === 'stickers') {
        if (row.text !== '未命名表情') {
          labelled++;
          if (heading.textContent !== row.text) mismatched++;
        }
        if(card.querySelector('code')?.textContent!==row.fingerprint) mismatched++;
      } else {
        const [first,...rest]=row.text.split('\n');
        const title=first || row.kind;
        const body=card.querySelector('.prose')?.textContent || '';
        if (title.length>160 ? body!==row.text : heading.textContent!==title || body!==rest.join('\n')) mismatched++;
        if (row.time && card.dataset.day!==row.time.slice(0,10)) mismatched++;
      }
      const nodes=card.querySelectorAll('.gallery img,.gallery video,.gallery a[download]');
      const assets=row.media?.files||[];
      if(nodes.length!==assets.length)mismatched++;
      for(let i=0;i<assets.length;i++) {
        if(!nodes[i] || !await preview(nodes[i],assets[i]))mismatched++;
        media++;
      }
    }
    if($('next').disabled)break;
    $('next').click();
  } while(pages<=1000);
  const wideFits=aligned();
  $('clear').click();
  const firstRow=ref.values().next().value;
  const needle=firstRow?.fingerprint || firstRow?.text?.trim()?.slice(0,3) || '';
  $('q').value=needle;
  $('q').dispatchEvent(new Event('input'));
  const hits=Number($('result').dataset.count);
  $('q').value='no-record-test-%-08c32e500';
  $('q').dispatchEvent(new Event('input'));
  const resettable=$('result').dataset.count==='0' && !document.querySelector('article');
  $('clear').click();
  let facetTotal=0;
  const facets=Array.from($('facets').children).slice(1);
  for(const f of facets) {
    f.click();
    if (Number($('result').dataset.count)!==Number(f.lastElementChild.textContent)) mismatched++;
    facetTotal+=Number($('result').dataset.count);
  }
  $('clear').click();
  const linked=Array.from(ref.values()).filter(r=>r.media?.files.length).length;
  if (linked) {
    $('attachment').value='media';
    $('attachment').dispatchEvent(new Event('change'));
    if(Number($('result').dataset.count)!==linked || !document.querySelector('.gallery'))mismatched++;
    $('clear').click();
  }
  const first=document.querySelector('.toggle');
  let expanded=null;
  if(first) {first.click();expanded=first.getAttribute('aria-expanded')==='true';}
  return {section,expected:ref.size,seen:seen.size,pages,missing,mismatched,media,labelled,decoded,played,downloadLinks,linked,
    search:!ref.size||!!(needle&&hits),resettable,facets:facets.length,facetTotal,wideFits,expanded};
};
async function run() {
  await send('Browser.setDownloadBehavior',{behavior:'allow',downloadPath:downloads});
  const main=await attach((await send('Target.createTarget',{url:'about:blank'})).targetId);
  await main.call('Fetch.enable',{patterns:[{urlPattern:archive+'api/*'},{urlPattern:archive+'media/*'}]});
  await main.call('Page.navigate',{url:archive});
  await main.wait('document.querySelectorAll("nav.collections a").length===3','local navigation');
  const results=[];
  const sections=['favorites','stickers','moments'];
  for (const id of sections) {
    const url=local+'#'+id;
    const href=JSON.stringify(url);
    ensure(await main.evaluate('!!document.querySelector("nav.collections a[href=\''+url+'\']")'),'navigation destination');
    await main.evaluate('Array.from(document.querySelectorAll("nav.collections a")).find(a=>a.href==='+href+').click()');
    let target;
    for(let n=0;n<90&&!target;n++) {
      target=(await send('Target.getTargets')).targetInfos.find(t=>t.url===url && t.type==='page');
      if(!target)await sleep(60);
    }
    ensure(target,'new tab '+id);
    const reader=await attach(target.targetId);
    await reader.wait('document.body?.dataset.view==="'+id+'" && document.getElementById("result")?.dataset.count!==undefined','reader '+id);
    const result=await reader.evaluate('('+audit.toString()+')()');
    if(result.linked) {
      await reader.evaluate("location.hash='#"+id+"/media'");
      await reader.wait('document.getElementById("attachment").value==="media" && Number(document.getElementById("result").dataset.count)==='+result.linked,'linked media deep link');
      result.directLink=true;
    }
    await reader.call('Emulation.setDeviceMetricsOverride',{width:390,height:844,deviceScaleFactor:1,mobile:true});
    await sleep(200);
    result.mobileFits=await reader.evaluate('document.documentElement.scrollWidth<=innerWidth+2');
    results.push(result);
    await send('Target.closeTarget',{targetId:target.targetId});
  }
  const offline=await attach((await send('Target.createTarget',{url:'about:blank'})).targetId);
  await offline.call('Network.emulateNetworkConditions',{offline:true,latency:0,downloadThroughput:0,uploadThroughput:0});
  await offline.call('Page.navigate',{url:file+'#favorites'});
  for(const r of results) {
    await offline.wait('document.body?.dataset.view==="'+r.section+'"','offline '+r.section);
    r.offline=await offline.evaluate('Number(document.querySelector("#result").dataset.count)');
    if (r.media) {
      const localResult=await offline.evaluate('('+audit.toString()+')()');
      r.offlineMedia=localResult.media;
      ensure(!localResult.mismatched && localResult.media===r.media && localResult.played===r.played &&
        localResult.decoded===r.decoded && localResult.downloadLinks===r.downloadLinks,'offline media check');
    }
    const next=sections[sections.indexOf(r.section)+1];
    if(next)await offline.evaluate('document.getElementById("'+next+'").click()');
  }
  const wanted=new Set(attachments.map(f=>f.sha256));
  for(let i=0;i<100 && wanted.size;i++) {
    for(const entry of fs.readdirSync(downloads)) {
      if(!entry.endsWith('.crdownload') && !entry.startsWith('.')) wanted.delete(downloadDigest(entry));
    }
    if(wanted.size)await sleep(50);
  }
  ensure(!wanted.size,'attachment download bytes');
  const ok = !external && results.reduce((n,r)=>n+r.media,0)===files.length &&
    results.every(r=>checked.records[r.section]===r.expected&&!r.missing&&!r.mismatched&&r.seen===r.expected&&r.facetTotal===r.expected&&
    r.offline===r.expected&&r.resettable&&r.search&&r.wideFits&&r.mobileFits&&r.expanded!==false);
  console.log(JSON.stringify({ok,results,external,downloadChecks:attachments.length,chatRequestsIntercepted:blocked}));
  if(!ok)process.exitCode=1;
}
const timer=setTimeout(()=>chrome.kill('SIGTERM'),90000);
run().catch(e=>{console.error(e.message);process.exitCode=1;}).finally(async()=>{
  await send('Browser.close').catch(()=>{});
  for(let n=0;n<60&&!dead;n++)await sleep(50);
  if(!dead)chrome.kill('SIGTERM');
  clearTimeout(timer);
  fs.rmSync(profile,{recursive:true,force:true,maxRetries:3});
});
