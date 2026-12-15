'use strict';
(() => {
  const groups = window.collectionSnapshot;
  if (!Array.isArray(groups)) return;
  const $ = id => document.getElementById(id);
  const names = {favorites:'收藏', stickers:'表情包', moments:'我的朋友圈'};
  const mediaNames = {image:'图片',video:'视频',audio:'音频',file:'附件',note:'笔记'};
  const warnings = {invalid_xml_character_replaced:'原文含无效字符，已用 � 标记',unsupported_content:'不支持的记录格式',
    no_readable_content:'没有可读取的正文',depth_limit:'嵌套层数超出上限',record_limit:'子项数超出上限',embedded_xml_omitted:'嵌套内容未展开'};
  const rows = {favorites:[],stickers:[],moments:[]};
  function node(parent, tag, text, cls) {
    const el = document.createElement(tag);
    if (text !== undefined) el.textContent = text;
    if (cls) el.className = cls;
    parent.append(el);
    return el;
  }
  for (const [index, group] of groups.entries()) {
    group.rows.forEach((row,i) => {
      const source = group.kind === 'stickers' ? group.name : row.kind;
      const text = row.text === '未命名表情' ? '' : row.text;
      rows[group.kind].push({
        ...row, key:'s' + index + '-' + row.id, ordinal:i+1, source, text,
        facet:group.kind === 'stickers' ? String(index) : row.kind,
        match:[source,text,row.fingerprint,row.time?.slice(0,10)].join('\n').toLowerCase(),
      });
    });
  }
  for (const [key,list] of Object.entries(rows)) {
    if (key !== 'stickers') list.sort((a,b) => b.time.localeCompare(a.time));
    node($(key),'span',String(list.length));
  }
  $('chats').hidden = location.protocol === 'file:';
  let section, all, facet, current, limit, lookup;
  const date = value => value.slice(0,16).replace('T',' ');
  function facets() {
    const values = [{value:'',title:'全部',n:all.length}];
    if (section === 'stickers') {
      groups.forEach((g,i) => {
        if (g.kind==='stickers') values.push({value:String(i),title:g.name,n:g.rows.length});
      });
    } else {
      const counts = new Map();
      all.forEach(row => counts.set(row.kind,(counts.get(row.kind)||0)+1));
      for (const [title,n] of [...counts].sort((a,b)=>b[1]-a[1])) values.push({value:title,title,n});
    }
    $('facets').replaceChildren();
    for (const {value,title,n} of values) {
      const button = node($('facets'),'button');
      button.type = 'button';
      button.value = value;
      node(button,'span',title);
      node(button,'span',String(n));
      button.onclick = () => {clearLookup();facet=value; render(0);window.scrollTo(0,0);};
    }
  }
  function media(box,row) {
    const files = row.media?.files || [];
    const slots = row.media?.slots || [];
    if (!slots.length) return;
    const missing = slots.filter(s=>s.status==='skipped' || s.status==='unlinked');
    if (files.length) {
      const area = node(box,'div',undefined,'gallery');
      for (const f of files) {
        if (!/^assets\/[a-f0-9]{64}\.[a-z0-9]+$/.test(f.path)) continue;
        if (f.displayable && ['gif','jpeg','webp','png'].includes(f.format)) {
          const a = node(area,'a');
          a.href = f.path; a.target='_blank'; a.rel='noopener noreferrer';
          const image=node(a,'img'); image.src=f.path;image.alt=row.kind;image.loading='lazy';
        } else if (f.displayable && f.format==='iso_bmff') {
          const video=node(area,'video');video.controls=true;video.preload='none';video.src=f.path;
        } else {
          const a = node(area,'a','下载'+(mediaNames[f.role] || '原件'));
          a.href=f.path;a.download=f.path.split('/').pop();
        }
      }
    }
    if (missing.length && section !== 'stickers') {
      const tally = new Map();
      missing.forEach(s=>tally.set(s.kind,(tally.get(s.kind)||0)+1));
      const label=[...tally].map(([k,n])=>(mediaNames[k]||'资源')+' × '+n).join(' · ');
      node(box,'span',label + ' · 本次未附原件','media-note');
    }
  }
  function draw(parent,row) {
    const box=node(parent,'article');
    box.dataset.entry=row.key;
    const meta=node(box,'div',undefined,'meta');
    node(meta,'span',row.source,'chip');
    node(meta,'span',section==='stickers' ? '#' + row.ordinal : date(row.time));
    if (section === 'stickers') {
      if (!row.media?.files.length) node(box,'div','未附原图','unavailable');
      media(box,row);
      node(box,'h2',row.text || '收藏表情 '+row.ordinal);
      node(box,'code',row.fingerprint);
    } else {
      const [first,...rest] = row.text.split('\n');
      const head = first || row.kind;
      const longTitle = head.length > 160;
      node(box,'h2',longTitle ? head.slice(0,155)+'…' : head);
      if (rest.length || longTitle) {
        const details=node(box,'div',longTitle ? row.text : rest.join('\n'),'prose');
        if (row.text.length>400 || rest.length>6) {
          details.classList.add('clamp');
          const toggle=node(box,'button','展开全文','toggle');
          toggle.onclick=()=>{
            const closed=details.classList.toggle('clamp');
            toggle.textContent=closed?'展开全文':'收起';
            toggle.setAttribute('aria-expanded',String(!closed));
          };
          toggle.setAttribute('aria-expanded','false');
        }
      }
      media(box,row);
      if (row.time) box.dataset.day=row.time.slice(0,10);
    }
    if (row.warnings.length) node(box,'small',row.warnings.map(w=>warnings[w] || '部分字段未能展示').join(' · '),'warning');
  }
  const mediaFilters = {
    media: ['已附原件', r=>r.media?.files.length],
    images: ['可看图片', r=>r.media?.files.some(f=>f.displayable && ['gif','jpeg','webp','png'].includes(f.format))],
    videos: ['可播放视频', r=>r.media?.files.some(f=>f.displayable && f.format==='iso_bmff')],
    downloads: ['可下载附件', r=>r.media?.files.some(f=>!f.displayable)],
    missing: ['缺少原件', r=>r.media?.slots.some(s=>s.status==='skipped' || s.status==='unlinked')],
  };
  function clearLookup() {
    if (!lookup) return;
    lookup = null;
    $('lookup').hidden = true;
    history.replaceState(null, '', '#stickers');
  }
  function render(page) {
    const q=$('q').value.trim().toLowerCase(), year=$('year').value;
    const accepts=mediaFilters[$('attachment').value]?.[1];
    const visible=all.filter(r=>(!lookup || lookup.has(r.key)) && (!facet || r.facet===facet) && (!year || r.time.startsWith(year)) &&
      (!q || r.match.includes(q)) && (!accepts || accepts(r)));
    for (const b of $('facets').children) b.setAttribute('aria-pressed',String(b.value===facet));
    const pages=Math.ceil(visible.length/limit);
    current=Math.max(0,Math.min(page,pages-1));
    $('number').textContent=(pages?current+1:0)+' / '+pages;
    $('previous').disabled=current===0;
    $('next').disabled=current+1>=pages;
    $('more').hidden=$('next').disabled;
    $('result').textContent='显示 '+visible.length.toLocaleString('zh-CN')+' / '+all.length.toLocaleString('zh-CN')+' 项';
    $('result').dataset.count=String(visible.length);
    const fragment=document.createDocumentFragment();
    visible.slice(current*limit,(current+1)*limit).forEach(r=>draw(fragment,r));
    if (!visible.length) {
      const empty=section==='stickers' && facet && !groups[Number(facet)].rows.length;
      node(fragment,'p',lookup?'当前资料包中没有匹配的表情。':empty?'此分类只有目录信息，备份中没有可展示的成员。':'没有符合条件的条目。','empty');
    }
    $('items').replaceChildren(fragment);
  }
  function reset(){
    facet='';$('q').value='';$('year').value='';$('attachment').value='';render(0);
  }
  function route(){
    const [requested,mediaFilter,ref,album,...extra]=location.hash.slice(1).split('/');
    lookup=null;
    $('lookup').hidden=true;
    section=Object.hasOwn(names,requested)?requested:'favorites';
    document.body.dataset.view=section;
    document.title=names[section]+' · 微信资料';
    all=rows[section];limit=section==='stickers'?48:30;
    for (const key of Object.keys(names)) {
      if (key===section) $(key).setAttribute('aria-current','page');
      else $(key).removeAttribute('aria-current');
    }
    $('heading').textContent=names[section];
    $('group-title').textContent=section==='stickers'?'分类与专辑':'内容类型';
    $('q').placeholder=section==='stickers'?'搜索表情说明、专辑或标识':'搜索标题、正文、日期';
    const years=[...new Set(all.map(r=>r.time.slice(0,4)).filter(Boolean))].sort().reverse();
    $('year').replaceChildren(new Option('全部年份',''), ...years.map(y=>new Option(y+' 年',y)));
    $('year').hidden=years.length<2;
    const missing=all.filter(mediaFilters.missing[1]).length;
    const linked=all.filter(mediaFilters.media[1]).length;
    $('attachment').replaceChildren(new Option('全部记录',''));
    for(const [value,[label,filter]] of Object.entries(mediaFilters)) {
      const count=all.filter(filter).length;
      if(count) $('attachment').add(new Option(label+' · '+count,value));
    }
    $('attachment').hidden=$('attachment').options.length<2;
    if(section==='favorites') $('intro').textContent='按收藏更新时间排列 · 不加载外部网页。' +
      (linked?linked+' 条附有本地原件。':'') + (missing?missing+' 条仍有未附原件。':'');
    if(section==='stickers') $('intro').textContent='按原顺序展示 · '+linked+' 项附有原图。无图时显示说明或编号和内容标识，不代表原图已恢复。';
    if(section==='moments') $('intro').textContent='仅本人发布、时间和身份已核对的本机缓存，不代表全部历史。' + (missing?'未附原图的记录只展示已知信息。':'');
    const omitted=groups.filter(g=>g.kind===section).reduce((n,g)=>n+g.omitted,0);
    if(omitted) $('intro').textContent+=' 另有 '+omitted+' 条未通过核对。';
    facets();reset();
    if(section==='stickers' && mediaFilter==='item') {
      const valid = s => /^[a-f0-9]{64}$/.test(s || '');
      const matched=valid(ref) && !extra.length && (album===undefined || valid(album))
        ? all.filter(r=>r.sticker_ref===ref && (!album || !groups[Number(r.facet)].album_ref ||
            groups[Number(r.facet)].album_ref===album)) : [];
      lookup=new Set(matched.map(r=>r.key));
      $('lookup').hidden=false;
      $('lookup').textContent=matched.length
        ? '聊天表情 · '+(matched.some(r=>r.media?.files.length)?'已匹配原件':'已匹配目录说明，原图未恢复')
        : '聊天表情 · 未匹配';
      render(0);
    } else if (Object.hasOwn(mediaFilters,mediaFilter)) {
      $('attachment').value=mediaFilter;
      if ($('attachment').value) render(0);
      else $('attachment').value='';
    }
    window.scrollTo(0,0);
  }
  $('q').oninput=$('year').onchange=$('attachment').onchange=()=>{clearLookup();render(0);};
  $('clear').onclick=()=>{clearLookup();reset();};
  $('previous').onclick=()=>{render(current-1);window.scrollTo(0,0);};
  $('next').onclick=$('more').onclick=()=>{render(current+1);window.scrollTo(0,0);};
  document.addEventListener('keydown',e=>{
    if(e.key==='/' && e.target.tagName!=='INPUT'){e.preventDefault();$('q').focus();}
  });
  window.addEventListener('hashchange',route);
  route();
})();
