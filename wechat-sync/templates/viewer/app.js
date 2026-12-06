'use strict';

const $=id=>document.getElementById(id);
let conversations=[],current=null,cursor=null,term='',revision=0,loading=false,timer;
const date=new Intl.DateTimeFormat('zh-CN',{year:'numeric',month:'2-digit',day:'2-digit'});
const fullDate=new Intl.DateTimeFormat('zh-CN',{year:'numeric',month:'long',day:'numeric',hour:'2-digit',minute:'2-digit',hour12:false});
function el(tag,cls,text){const n=document.createElement(tag);if(cls)n.className=cls;if(text!==undefined)n.textContent=text;return n;}
async function api(path){const r=await fetch(path,{credentials:'same-origin'});if(!r.ok)throw Error('本机服务返回 '+r.status);return r.json();}
function list(){const parent=$('conversations');parent.replaceChildren();for(const c of conversations){if(!c.display_name.includes($('conversation-search').value.trim()))continue;const b=el('button','conversation'+(current?.id===c.id?' active':''));b.setAttribute('role','listitem');b.setAttribute('aria-pressed',current?.id===c.id?'true':'false');b.append(el('span','avatar',c.display_name[0]));const info=el('div','conversation-info'),line=el('div','conversation-title');line.append(el('strong','',c.display_name),el('time','',date.format(c.last_time*1000)));info.append(line,el('p','',`${c.message_count.toLocaleString()} 条本机消息`));b.append(info);b.onclick=()=>switchTo(c);parent.append(b);}}
async function switchTo(c){InlineVoice.stopAll();clearTimeout(timer);current=c;cursor=null;term='';$('message-search').value='';revision++;loading=false;list();$('title').textContent=c.display_name;$('subtitle').textContent=`${c.message_count.toLocaleString()} 条消息 · ${date.format(c.first_time*1000)} 至 ${date.format(c.last_time*1000)}`;$('messages').replaceChildren();await load(true);}
function mediaUrl(a){return '/media/'+a.sha256;}
function image(a){const button=el('button','image-button'),img=el('img');img.src=mediaUrl(a);img.alt='聊天图片';img.loading='lazy';img.width=Math.min(a.width||250,280);img.height=Math.round(img.width*(a.height||250)/(a.width||250));img.onerror=()=>{button.replaceWith(el('div','missing','图片无法显示 · 文件已保留'));};button.append(img);button.onclick=()=>{$('large-image').src=mediaUrl(a);$('image-caption').textContent=`${a.width} × ${a.height} 像素 · ${Math.round(a.size/1024)} KB${a.role==='thumbnail'?' · 仅有缩略图':''}`;$('lightbox').showModal();};return button;}
function render(m){const row=el('article','message '+m.direction);row.dataset.ordinal=m.ordinal;row.dataset.kind=m.presentation.kind;const own=m.direction==='self';row.append(el('span','avatar',own?'我':current.display_name[0]));const body=el('div','body');body.append(el('div','sender',own?'我':m.sender_name||'发送者未识别'));const p=m.presentation;const best=m.media.find(a=>a.preferred&&a.displayable);let bubble=el('div','bubble');
if(p.kind===34){bubble.append(InlineVoice.create(m));body.append(bubble);}
else if(p.kind===49&&m.rich){body.append(renderRichMessage(m));}
else if(best&&['jpeg','png','gif','webp'].includes(best.format)){bubble.classList.add('media-card');bubble.append(image(best));body.append(bubble);if(p.kind===43||p.kind===62){row.dataset.mediaStatus='cover-only';body.append(el('p','media-meta','仅有封面 · 未找到视频本体 · 不可播放'));}else body.append(el('p','media-meta',`${best.role==='thumbnail'?'仅有缩略图 · ':''}${best.width} × ${best.height} · 已选最高像素版本`));}
else if(best&&best.format==='iso_bmff'){bubble.classList.add('media-card');const v=el('video');v.src=mediaUrl(best);v.controls=true;v.preload='none';v.setAttribute('playsinline','');bubble.append(v);body.append(bubble);row.dataset.mediaStatus='playable';const versions=el('div','video-versions');for(const a of m.media.filter(a=>a.format==='iso_bmff')){const link=el('a','',a.role==='video_compatible'?'下载兼容版本':'下载原始高清视频');link.href=mediaUrl(a);link.download=a.sha256+'.mp4';versions.append(link);}body.append(versions);}
else if(p.kind===3||p.kind===43||p.kind===62||p.kind===47){bubble.classList.add('media-card');const unsupported=m.media.some(a=>a.format==='wxgf');bubble.append(el('div','missing',`${p.text} · ${unsupported?'已解密 wxgf，浏览器不可显示':'未找到可显示的本地附件'}`));body.append(bubble);}
else if(p.kind===49){bubble.classList.add('file-card');bubble.append(el('strong','',p.text));const f=m.media.find(a=>['pdf','zip_container'].includes(a.format));if(f){bubble.append(el('div','media-meta',`${Math.round(f.size/1024)} KB · 本地附件`));const link=el('a','','保存附件');link.href=mediaUrl(f);link.download='attachment';bubble.append(link);}else bubble.append(el('div','media-meta','结构化解析结果缺失；保留原始展示，不代表原始卡片内容完整'));body.append(bubble);}
else{bubble.textContent=p.text||'空消息';body.append(bubble);}row.append(body);return row;}
function fragment(messages){const f=document.createDocumentFragment();let last=null;for(const m of messages){const bucket=Math.floor(m.create_time/300);if(last!==bucket){const t=el('div','date-group',fullDate.format(m.create_time*1000));t.dataset.time=m.create_time;f.append(t);last=bucket;}f.append(render(m));}return f;}
async function load(reset=false){if(!current||loading)return;const rev=revision;loading=true;$('older').disabled=true;$('older').textContent='正在读取…';$('empty').hidden=true;const timeline=$('timeline'),height=timeline.scrollHeight,top=timeline.scrollTop;try{const q=new URLSearchParams({conversation:current.id,limit:'60'});if(!reset&&cursor)q.set('before',cursor);if(term)q.set('q',term);const data=await api('/api/messages?'+q);if(rev!==revision)return;cursor=data.next_cursor;const f=fragment(data.messages);if(reset){$('messages').replaceChildren(f);timeline.scrollTop=timeline.scrollHeight;}else{$('messages').prepend(f);timeline.scrollTop=top+timeline.scrollHeight-height;}$('older').hidden=!data.has_more;$('older').textContent='加载更早消息';$('empty').hidden=!!data.messages.length;$('empty').textContent=term?'此会话中没有匹配的正文':'没有消息';$('search-state').textContent=term?'正文搜索结果 · 分页显示':'';}catch(e){if(rev===revision){$('empty').hidden=false;$('empty').textContent='读取失败：'+e.message;$('older').textContent='重试加载';$('older').hidden=false;}}finally{if(rev===revision){loading=false;$('older').disabled=false;}}}
$('older').onclick=()=>load();$('conversation-search').oninput=list;
$('message-search').oninput=()=>{InlineVoice.stopAll();clearTimeout(timer);timer=setTimeout(()=>{term=$('message-search').value.trim();revision++;loading=false;cursor=null;$('messages').replaceChildren();load(true);},250);};
$('clear-search').onclick=()=>{$('message-search').value='';$('message-search').oninput();};
$('close-image').onclick=()=>{$('lightbox').close();$('large-image').removeAttribute('src');};$('lightbox').onclick=e=>{if(e.target===$('lightbox'))$('close-image').click();};
(async()=>{try{InlineVoice.setMappings(await api('/api/voice-links'));conversations=await api('/api/conversations');list();if(conversations.length)await switchTo(conversations[0]);}catch(e){$('subtitle').textContent='本机服务不可用：'+e.message;}})();

$('voice-archive-open').onclick=async()=>{InlineVoice.stopAll();
 if(!current)return;const peer=current.id;$('voice-archive-title').textContent=current.display_name+' · 未关联语音档案';
 const container=$('voice-archive-items');container.replaceChildren(el('p','','正在读取…'));$('voice-archive').showModal();
 try{const data=await api('/api/voice-archive?'+new URLSearchParams({conversation:peer}));container.replaceChildren();
 container.append(el('p','',`${data.items.length} 个已解码音频 · 会话归属确定，但不是逐消息对应；不按时长、时间或顺序猜测。`));
 for(const [i,a] of data.items.entries()){const item=el('section','voice-archive-item');item.append(el('p','',`档案 ${i+1} · ${(a.duration_ms/1000).toFixed(2)} 秒 · 未精确关联`));const audio=el('audio');audio.controls=true;audio.preload='none';audio.src=mediaUrl(a);const link=el('a','','下载 WAV');link.href=mediaUrl(a);link.download=a.sha256+'.wav';item.append(audio,link);container.append(item);}}
 catch(e){container.replaceChildren(el('p','','档案读取失败：'+e.message));}
};
$('voice-archive-close').onclick=()=>{$('voice-archive').close();for(const a of $('voice-archive-items').querySelectorAll('audio'))a.pause();};
$('voice-archive').addEventListener('close',()=>{for(const a of $('voice-archive-items').querySelectorAll('audio'))a.pause();});

// Append to app.js on serial integration. Uses existing el()/image() helpers.
// No innerHTML, remote images, external navigation, iframe, or app execution.
function richText(parent, label, value) {
  if (value) parent.append(el('div', 'rich-field', label ? `${label}：${value}` : value));
}
function richDetails(p) {
  const box = el('details', 'rich-details');
  box.append(el('summary', '', '安全字段详情（本地解析）'));
  for (const field of p.details || []) {
    richText(box, field.path, field.value);
  }
  for (const [key, value] of Object.entries(p.fields || {})) richText(box, key, String(value));
  const notices = {
    miniapp_metadata_only_not_offline_executable:'仅展示小程序卡片元数据，不能离线运行小程序',
    historical_payment_metadata_not_live_status:'仅为消息中的历史支付字段，不代表当前到账或红包状态',
    semantic_title_missing:'原始字段中缺少可恢复标题，未猜测补全',
    remote_media_not_fetched:'远程封面、视频与直播未请求',
    details_truncated:'字段详情达到安全上限，部分未展示',
    nested_limit:'嵌套层数达到安全上限',
    record_count_limit:'记录数达到安全上限',
    sender_prefix_skipped:'已识别并跳过XML前的发送者前缀',
    xml_declaration_normalized:'已规范化导出XML声明，原始内容未改写'
  };
  for (const warning of p.warnings || []) richText(box, '解析说明', notices[warning] || warning);
  // URLs are inert text. Even whitelisted HTTP(S) addresses are never auto-requested.
  for (const link of p.remote_links || []) richText(box, `地址字段 ${link.field}`, link.url);
  if (p.raw_diagnostics) richText(box, '原始字段结构诊断', JSON.stringify(p.raw_diagnostics));
  if (p.status === 'partial') richText(box, '覆盖情况', '部分类型/字段未支持，以上保留安全详情，不代表内容完整');
  if (p.status === 'unavailable') richText(box, '覆盖情况', '源内容未能在安全限制内解析，未伪造卡片正文');
  return box;
}
function richReference(ref, depth) {
  const box = el('blockquote', 'rich-reference');
  richText(box, '引用发送者', ref.sender);
  if (ref.parsed) box.append(richCard(ref.parsed, depth + 1));
  else richText(box, '引用', ref.content);
  return box;
}
function richRecord(record, depth) {
  const box = el('section', 'rich-record');
  richText(box, '记录类型', record.type);
  richText(box, '发送者', record.sender);
  richText(box, '时间（原始值）', record.time);
  richText(box, '', record.title);
  richText(box, '', record.description);
  if (depth < 7) {
    if (record.reference) box.append(richReference(record.reference, depth));
    for (const child of record.nested || []) box.append(richRecord(child, depth + 1));
  }
  box.append(richDetails(record));
  return box;
}
function richCard(p, depth = 0) {
  const box = el('section', 'rich-card');
  box.append(el('div', 'media-meta', `${p.label || '嵌套记录'}${p.type ? ' · 类型 ' + p.type : ''}`));
  if (p.title) box.append(el('strong', '', p.title));
  // Missing title is explicit; never silently discard fallback and pretend complete.
  else richText(box, '', '原始消息未提供可恢复的语义标题');
  richText(box, '', p.description);
  richText(box, '来源', p.source);
  if (p.type === '33' || p.type === '36') {
    richText(box, '说明', '小程序卡片信息；不支持离线运行');
    richText(box, '页面', p.fields?.miniapp_page);
  }
  if (p.type === '6') {
    richText(box, '文件格式', p.fields?.file_extension);
    richText(box, '原始字节数', p.fields?.file_bytes);
  }
  if (p.type === '2000' || p.type === '2001') {
    richText(box, '金额（原始值）', p.fields?.amount_text);
    richText(box, '备注', p.fields?.payment_memo);
    richText(box, '状态子类型（原始值）', p.fields?.payment_subtype);
    richText(box, '红包卡片', p.fields?.redpacket_sender_title || p.fields?.redpacket_receiver_title);
    richText(box, '', '仅展示历史消息字段，不查询或推断当前支付状态');
  }
  if (p.type === '62') richText(box, '拍一拍原始模板', p.fields?.pat_template);
  if (depth < 7) {
    if (p.reference) box.append(richReference(p.reference, depth));
    if (p.records?.length) {
      const records = el('details', 'rich-records');
      records.append(el('summary', '', `合并记录 · ${p.records.length} 项（安全解析结果）`));
      for (const record of p.records) records.append(richRecord(record, depth + 1));
      box.append(records);
    }
  }
  box.append(richDetails(p));
  return box;
}
function renderRichMessage(m) {
  const bubble = el('div', 'bubble file-card');
  bubble.append(richCard(m.rich));
  // Exact existing relational media mapping only. Never infer local file paths.
  for (const thumb of m.rich.local_thumbnails || []) {
    const asset = m.media.find(a => a.sha256 === thumb.sha256 && a.displayable);
    if (asset) {bubble.append(image(asset)); break;}
  }
  const file = m.media.find(a => ['pdf', 'zip_container'].includes(a.format));
  if (file) {
    const link = el('a', '', '保存已精确映射的本地附件');
    link.href = mediaUrl(file); link.download = 'attachment'; bubble.append(link);
  } else if (m.rich.type === '6') richText(bubble, '', '文件元数据可读；未精确映射到本地附件，不能下载原文件');
  return bubble;
}

