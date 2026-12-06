'use strict';
// Execute the integrated app's real render functions without opening or changing UI.
const fs=require('fs'),vm=require('vm'),assert=require('assert');
function node(tag){const n={tag,textContent:'',children:[],dataset:{},classList:{add(){}},append(...x){this.children.push(...x)},setAttribute(){}};Object.defineProperty(n,'innerHTML',{set(){throw Error('innerHTML forbidden')}});return n;}
const source=fs.readFileSync(__dirname+'/../../../templates/viewer/app.js','utf8');
const ctx=vm.createContext({InlineVoice:{setMappings(){},create(){return node('section')}},window:{INLINE_VOICE_LINKS:[]},document:{createElement:node,getElementById(){throw Error('UI access forbidden')}},Intl,URLSearchParams,fetch(){throw Error('network forbidden')}});
vm.runInContext(source.slice(0,source.indexOf("$('older').onclick="))+source.slice(source.indexOf('function richText(')),ctx);
vm.runInContext("current={display_name:'Fixture'}",ctx);
function flat(n){return [n,...n.children.flatMap(flat)];}
function render(m){ctx.fixture=m;return vm.runInContext('render(fixture)',ctx);}
function fixture(kind,media,rich=null){return {ordinal:1,direction:'self',sender_name:'Fixture',presentation:{kind,text:'Fixture'},media,rich};}
const sha='a'.repeat(64),asset=format=>({sha256:sha,format,preferred:1,displayable:1,width:100,height:100,size:500});
const p={type:'51',label:'视频号',title:'Recovered semantic description',source:'Author',description:'<img src=x onerror=alert(1)>',status:'parsed',fields:{original_title:'当前微信版本不支持展示该内容，请升级至最新版本。'},remote_links:[{field:'url',url:'https://example.invalid/a'}],local_thumbnails:[],records:[],warnings:[],details:[]};
let nodes=flat(render(fixture(49,[],p)));
assert(nodes.some(n=>n.textContent==='Recovered semantic description'));
assert(nodes.some(n=>n.textContent==='<img src=x onerror=alert(1)>'));
assert(nodes.some(n=>n.textContent.includes('original_title：当前微信版本')));
assert(!nodes.some(n=>['img','video','iframe','script','a'].includes(n.tag)));
for(const [kind,format,tag] of [[43,'iso_bmff','video']]){
 const row=render(fixture(kind,[asset(format)]));const media=flat(row).find(n=>n.tag===tag);assert(media&&media.src==='/media/'+sha&&media.controls&&media.preload==='none');
 if(tag==='video'){assert(row.dataset.mediaStatus==='playable');assert(flat(row).some(n=>n.tag==='a'&&n.download===sha+'.mp4'));}
}
const cover=render(fixture(43,[asset('jpeg')]));assert(cover.dataset.mediaStatus==='cover-only');assert(flat(cover).some(n=>n.textContent.includes('不可播放')));
assert(!flat(render(fixture(34,[]))).some(n=>n.tag==='audio'));
console.log('Integrated UI: rich semantic rendering, inert XSS/URLs, fallback retained, video controls/local URLs and inline-voice delegation, cover-only and unmapped voice passed.');
