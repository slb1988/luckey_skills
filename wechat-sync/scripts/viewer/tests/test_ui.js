'use strict';
// Synthetic DOM/audio model; exercises real player code, not codec output.
const fs=require('fs'),vm=require('vm'),assert=require('assert'),path=require('path');
const root=path.resolve(__dirname,'../../../templates/viewer');
const all=[];
function node(tag){const n={tagName:tag.toUpperCase(),children:[],dataset:{},style:{setProperty(){}},classList:{add(){}},isConnected:true,events:{},paused:true,ended:false,currentTime:0,duration:4,append(...c){this.children.push(...c)},setAttribute(){},addEventListener(k,f){this.events[k]=f},getBoundingClientRect(){return {left:0,width:100}},pause(){this.paused=true;this.events.pause?.()},async play(){this.paused=false;this.events.play?.()},load(){},textContent:''};all.push(n);return n;}
const win={addEventListener(){}};
const ctx=vm.createContext({window:win,document:{createElement:node,body:node('body'),documentElement:node('html'),querySelectorAll(){return all.filter(n=>['AUDIO','VIDEO'].includes(n.tagName))},addEventListener(){}},MutationObserver:class{observe(){}},performance:{now(){return 1000}},console});
vm.runInContext(fs.readFileSync(root+'/inline_voice.js','utf8'),ctx);
const sha='a'.repeat(64),source='b'.repeat(64),m={source:'fixture',generation:'g1',table_name:'Chat_fixture',local_id:'1',server_id:'101',conversation:'fixture_peer_a',fingerprint:'c'.repeat(64),presentation:{duration:'4000'},media:[{sha256:sha,format:'wav',displayable:1}]};
const link={message:m,sha256:sha,source_sha256:source,evidence:{method:'VoiceInfo_chat_name_id_svr_id_and_silk_sha256',conversation:m.conversation,svr_id:m.server_id,source_sha256:source,wav_sha256:sha,chat_name_id:1}};
const api=win.InlineVoice;
(async()=>{
 assert.equal(api.setMappings([link]),1);const bubble=api.create(m);assert.equal(bubble.children.filter(x=>x.tagName==='BUTTON').length,1);
 const button=bubble.children[0],range=bubble.children[1];button.onclick({});await Promise.resolve();const audio=all.find(n=>n.tagName==='AUDIO');assert(audio&&!audio.paused);audio.currentTime=1;
 button.onclick({});assert(audio.paused);button.onclick({});await Promise.resolve();assert(!audio.paused&&audio.currentTime===1);
 range.value='2';range.oninput();assert.equal(audio.currentTime,2);
 button.onpointerdown({clientX:0,clientY:0});button.onpointermove({clientX:75,clientY:0,buttons:1});assert.equal(audio.currentTime,3);button.onclick({});assert(!audio.paused);
 api.stopAll();assert(audio.paused&&audio.currentTime===0);api.create(m);assert.equal(all.filter(n=>n.tagName==='AUDIO').length,1);
 assert.equal(api.setMappings([link,link]),0);assert.equal(api.create(m).dataset.voiceStatus,'unmapped');
 for(const f of ['app.js','inline_voice.js'])new vm.Script(fs.readFileSync(root+'/'+f,'utf8'));
 console.log('PASS: single bubble/play/pause/resume/seek/drag/click suppression/stop/shared engine/ambiguous fail closed; JS syntax');
})().catch(e=>{console.error(e);process.exitCode=1});
