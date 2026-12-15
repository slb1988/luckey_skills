'use strict';
// Run only on isolated synthetic archive fixtures.
const fs = require('node:fs'), path = require('node:path');
const {pathToFileURL} = require('node:url');
const {spawn} = require('node:child_process');
const assert = require('node:assert/strict');
const tmp = fs.realpathSync(process.env.TEST_OUTPUT);
const folder = fs.realpathSync(process.argv[2]);
assert(folder.startsWith(tmp + path.sep) && path.basename(folder) === 'moved archive #1');
const profile = fs.mkdtempSync(path.join(tmp, 'export-page-test-'));
const chrome = spawn('/Applications/Google Chrome.app/Contents/MacOS/Google Chrome', [
  '--headless','--remote-debugging-pipe','--disable-background-networking','--disable-component-update',
  '--disable-sync','--disable-extensions','--no-first-run','--no-default-browser-check','--no-proxy-server',
  '--autoplay-policy=no-user-gesture-required','--host-resolver-rules=MAP * ~NOTFOUND',
  '--use-mock-keychain','--password-store=basic','--user-data-dir=' + profile, 'about:blank'
], {stdio:['ignore','ignore','ignore','pipe','pipe']});
const pending = new Map();
const downloads = [];
const wait = ms => new Promise(resolve => setTimeout(resolve, ms));
let id = 0, tail = '', external = 0, dead = false;
function command(method, params={}, sessionId) {
  return new Promise((resolve,reject) => {
    pending.set(++id, {resolve,reject});
    chrome.stdio[3].write(JSON.stringify({id,method,params,sessionId}) + '\0');
  });
}
chrome.stdio[4].setEncoding('utf8');
chrome.stdio[4].on('data', data => {
  const lines = (tail + data).split('\0');
  tail = lines.pop();
  for (const line of lines) {
    if (!line) continue;
    const msg = JSON.parse(line);
    if (msg.method === 'Network.requestWillBeSent' && /^https?:/.test(msg.params.request.url)) external++;
    if (msg.method === 'Browser.downloadWillBegin') downloads.push(msg.params.suggestedFilename);
    if (msg.method === 'Browser.downloadProgress' && msg.params.state !== 'inProgress') downloads.push(msg.params.state);
    const job = pending.get(msg.id);
    if (job) {
      pending.delete(msg.id);
      if (msg.error) job.reject(Error(msg.error.message)); else job.resolve(msg.result);
    }
  }
});
chrome.on('exit', () => {
  dead = true;
  for (const job of pending.values()) job.reject(Error('Chrome exited'));
});
async function test() {
  const {targetId} = await command('Target.createTarget',{url:'about:blank'});
  const {sessionId} = await command('Target.attachToTarget',{targetId,flatten:true});
  const call = (method,params) => command(method,params,sessionId);
  const evaluate = async expression => {
    const r = await call('Runtime.evaluate',{expression,awaitPromise:true,returnByValue:true,timeout:5000});
    if (r.exceptionDetails) throw Error('browser script: '+r.exceptionDetails.text);
    return r.result.value;
  };
  const until = async (expression, name) => {
    for (let n=0;n<100;n++) {
      if (await evaluate(expression)) return;
      await wait(35);
    }
    throw Error(name + ': ' + await evaluate('document.querySelector("#status")?.textContent || document.title'));
  };
  const url = name => pathToFileURL(path.join(folder,name)).href;
  await call('Network.enable');
  await call('Network.emulateNetworkConditions', {offline:true,latency:0,downloadThroughput:0,uploadThroughput:0});
  await command('Browser.setDownloadBehavior',{behavior:'allow', downloadPath:profile, eventsEnabled:true});
  if (process.argv[3] === '--sticker-site') {
    await call('Page.navigate',{url:url('index.html')+'#stickers/media'});
    await until('document.querySelector("#result")?.dataset.count==="402"', 'sticker collection');
    const counts=await evaluate(`(async ()=>{
      const seen = new Set();
      let pages=0, decoded=0;
      do {
        pages++;
        for (const img of document.querySelectorAll('article img')) {
          img.loading='eager';
          await img.decode();
          if (img.naturalWidth===9 && img.naturalHeight===7) decoded++;
          seen.add(img.src);
        }
        const next = document.getElementById('next');
        if (next.disabled) break;
        next.click();
      } while (pages<20);
      return [decoded,seen.size,pages];
    })()`);
    assert.deepEqual(counts,[402,402,9]);
    const [ref,album]=await evaluate('(()=>{ const g=window.collectionSnapshot.find(g=>g.album_ref && g.rows.length); return [g.rows[0].sticker_ref,g.album_ref]; })()');
    assert.match(ref,/^[a-f0-9]{64}$/);
    assert.match(album,/^[a-f0-9]{64}$/);
    await evaluate("location.hash='#stickers/item/"+ref+"/"+album+"'");
    await until('document.querySelector("#result").dataset.count==="1" && !!document.querySelector("article img")','exact lookup');
    await evaluate("location.hash='#stickers/item/"+ref+"/"+'f'.repeat(64)+"'");
    await until('document.querySelector("#result").dataset.count==="0"', 'wrong album refused');
    await evaluate("location.hash='#stickers/item/"+ref.slice(0,12)+"'");
    await until('document.querySelector("#result").dataset.count==="0"', 'short key not matched');
    await evaluate('document.getElementById("clear").click()');
    await until('document.querySelector("#result").dataset.count==="402"', 'reset exact lookup');
    assert.equal(external,0);
    console.log('Synthetic offline site: 402 unique images decoded on 9 pages, 0 HTTP requests');
    return;
  }
  await call('Page.navigate',{url:url('index.html')});
  await until('document.querySelector(".chat") !== null','index');
  await evaluate('document.querySelector(".chat").click()');
  if (process.argv[3] === '--collections') {
    await until('document.querySelectorAll("article").length===2','Moments list');
    await until('document.querySelector("#m1 img")?.naturalWidth===12','animation decoded');
    await evaluate('document.querySelector("video").play().then(()=>true)');
    await until('document.querySelector("video").currentTime>0','moment video clock');
    await evaluate('document.querySelector("#query").value="second item";document.querySelector("#search").click()');
    await until('document.querySelectorAll("article").length===1 && !!document.getElementById("m2")','moment search');
    assert.equal(external,0);
    console.log('Moved local collection, animation, video playback, search and 0 HTTP requests OK');
    return;
  }
  await until('document.querySelectorAll("article").length===4','first page');
  assert.equal(await evaluate('document.querySelectorAll("#m1 img").length'),0);
  await until('document.querySelector("#m2 img")?.naturalWidth===8','decoded image');
  await evaluate('document.querySelector("audio").play().then(()=>true)');
  await until('document.querySelector("audio").currentTime > 0','voice clock');
  await evaluate('document.querySelector("#query").value="nested 100"; document.querySelector("#search").click()');
  await until('document.querySelectorAll("article").length===1 && document.getElementById("m4")','nested search');
  await evaluate('document.querySelector("#m4 a.reply").click()');
  await until('document.querySelectorAll("article").length===101','standalone forward');
  await evaluate('document.querySelector("main>a").click()');
  await until('document.querySelectorAll("article").length===4','forward return');
  await evaluate('document.querySelector("#query").value="my reply";document.querySelector("#search").click()');
  await until('document.querySelectorAll("article").length===1 && document.getElementById("m5")','cross-page search');
  await evaluate('document.querySelector("#m5 a.reply").click()');
  await until('location.hash==="#m1" && document.getElementById("m1")!==null','quote target');
  await evaluate('document.querySelector("#next").click()');
  await until('document.querySelector("#m6 a.file")!==null','file link');
  const name = await evaluate('document.querySelector("#m6 a.file").download');
  await evaluate('document.querySelector("#m6 a.file").click()');
  assert.equal(name, 'file.txt');
  // Chrome treats sibling file: URLs as separate origins and uses the actual
  // SHA filename rather than the download attribute. Validate the saved bytes.
  for (let i=0;i<180 && downloads.length<2;i++) await wait(30);
  const sha = require('node:crypto').createHash('sha256').update('file').digest('hex');
  assert.deepEqual(downloads, [sha + '.bin', 'completed']);
  const downloaded = path.join(profile, sha + '.bin');
  assert.equal(fs.readFileSync(downloaded,'utf8'), 'file');
  await evaluate('document.querySelector("video").play().then(()=>true)');
  await until('document.querySelector("video").currentTime>0','video clock');
  await evaluate('window.print=()=>{window.printed=document.querySelectorAll("article").length};document.querySelector("#print").click()');
  await until('window.printed===7 && document.querySelectorAll("article").length===3','print selection and restore');
  await evaluate('document.querySelector("#sender").value="member";document.querySelector("#search").click()');
  await until('document.querySelector("#status").textContent.startsWith("7 条") && document.querySelectorAll("article").length===4','sender filter');
  await evaluate('document.querySelector("#since").value="2099-01-01";document.querySelector("#search").click()');
  await until('document.querySelector("#status").textContent==="没有匹配的消息"','date filter');
  assert.equal(external,0);
  console.log('file:// moved package, media, download, navigation, search, print and 0 HTTP requests OK');
}
const timer = setTimeout(() => chrome.kill('SIGTERM'),35000);
test().catch(err=>{console.error(err.message); process.exitCode=1;}).finally(async()=>{
  if (!dead) await command('Browser.close').catch(()=>{});
  for (let i=0;i<40 && !dead;i++) await wait(50);
  if (!dead) chrome.kill('SIGTERM');
  clearTimeout(timer);
  fs.rmSync(profile,{recursive:true,force:true,maxRetries:3});
});
