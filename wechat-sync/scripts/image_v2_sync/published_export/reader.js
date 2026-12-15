'use strict';
const byId = id => document.getElementById(id);
const list = byId('timeline');
const ends = JSON.parse(list.dataset.ends);
const chat = list.dataset.chat;
const notice = byId('status');
const labels = {image:'图片',audio:'音频原件',file:'文件',video:'视频',voice_exact:'语音',voice_original:'语音原件',video_original:'视频原件',
  video_compatible:'兼容视频',attachment_original:'附件',thumbnail:'缩略图',hd_variant:'大图'};
const states = {text_only:'已提取正文',partial:'仅部分已关联',download_only:'仅供下载',unlinked:'未关联', skipped:'按设置跳过', thumbnail_only:'仅缩略图',
  cover_only:'仅视频封面', not_playable:'无可播放版本', unsupported:'格式不支持', available:'可用'};
let pages = [], position = 0, total = 0, busy = false;
const cache = new Map();
if (list.dataset.collection) {
  byId('sender').parentNode.hidden = true;
  if (list.dataset.collection === 'stickers') {
    for (const id of ['since','until']) byId(id).parentNode.hidden = true;
  }
}

function element(parent, tag, text, cls) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (cls) node.className = cls;
  parent.append(node);
  return node;
}

async function load(i) {
  if (cache.has(i)) return cache.get(i);
  const script = document.createElement('script');
  script.src = chat + '-' + (i + 1) + '.js';
  window.archivePart = null;
  try {
    await new Promise((ok, fail) => {
      script.onload = ok;
      script.onerror = fail;
      document.head.append(script);
    });
    const rows = window.archivePart;
    const start = ends[i - 1] || 0;
    if (!Array.isArray(rows) || rows.length !== ends[i] - start ||
        !rows.every((r, n) => r.id === 'm' + (start + n + 1))) throw Error('chunk');
    cache.set(i, rows);
    if (cache.size > 3) cache.delete(cache.keys().next().value);
    return rows;
  } finally {
    script.remove();
    window.archivePart = null;
  }
}

function draw(parent, row) {
  const box = element(parent, 'article', undefined, row.direction);
  box.id = row.id;
  element(box, 'small', [row.sender,row.time.replace('T',' '),row.kind].filter(Boolean).join(' · '));
  if ('reply' in row) {
    if (row.reply) element(box,'a','查看引用原消息 ↗','reply').href = '#' + row.reply;
    else element(box,'p','引用不在选区或无法定位','notice');
  }
  if (row.text) element(box, 'p', row.text);
  if (row.detail) {
    element(box,'a','展开合并转发 · ' + row.children.length + ' 项 →','reply').href = row.detail;
    const printItems = (items, target) => {
      for (const child of items) {
        const entry = element(target, 'p', [child.time,child.sender,child.kind,child.text].join(' '));
        if (child.children) printItems(child.children, entry);
      }
    };
    printItems(row.children, element(box,'div',undefined,'paper'));
  }
  if (row.media) {
    element(box,'small', states[row.media.status], 'notice');
    for (const file of row.media.files) {
      if (file.displayable) {
        const tag = {wav:'audio',iso_bmff:'video',jpeg:'img',png:'img',webp:'img',gif:'img'}[file.format];
        if (tag) {
          const media = element(box,tag);
          if (tag === 'img') { media.alt = row.kind; media.loading = 'lazy'; }
          else { media.controls = true; media.preload = 'none'; }
          media.src = file.path;
        }
      }
      const link = element(box, 'a', '保存' + (labels[file.role] || row.kind) + ' · ' + file.size + ' B', 'file');
      link.href = file.path;
      link.download = file.path.split('/').pop();
      if (file.role === 'attachment_original' && row.extension) {
        const stem = row.text.replace(/[\\/:*?"<>|\u0000-\u001f\u007f]/g,'_').replace(/^[. ]+/, '')
          .replace(/\.[^.]+$/, '').slice(0,60);
        link.download = (stem || 'attachment') + '.' + row.extension;
        element(box, 'small', '建议文件名：' + link.download + ' · 若浏览器按摘要保存，可手动改名。', 'notice');
      }
    }
  }
  for (const warning of row.warnings) element(box, 'small', '提示：' + warning, 'notice');
}

async function show(n, anchor, printing=false) {
  const fragment = document.createDocumentFragment();
  for (const part of printing ? pages : pages.slice(n,n+1)) {
    const rows = await load(part.i);
    for (const r of part.matches || rows.keys()) draw(fragment, rows[r]);
  }
  list.replaceChildren(fragment);
  position = n;
  notice.textContent = total ? total + ' 条 · ' + (n+1) + ' / ' + pages.length + ' 页' : '没有匹配的消息';
  if (anchor) byId(anchor)?.scrollIntoView({block:'center'});
  else window.scrollTo(0,0);
}

function bodyText(row) {
  return [row.kind,row.text,...(row.children || []).map(bodyText)].join('\n').toLowerCase();
}

async function find(anchor) {
  const q = byId('query').value.toLowerCase(), who = byId('sender').value.toLowerCase();
  const a = byId('since').value, b = byId('until').value;
  const selection = [];
  let count = 0;
  for (let i = 0; i < ends.length; i++) {
    if (!(q || who || a || b)) {
      selection.push({i});
      count = ends[i];
      continue;
    }
    const matches = [];
    (await load(i)).forEach((row, j) => {
      const day = row.time.slice(0,10);
      if ((!a || a <= day) && (!b || b >= day) && row.sender.toLowerCase().includes(who)
          && (!q || bodyText(row).includes(q))) matches.push(j);
    });
    count += matches.length;
    if (matches.length) selection.push({i,matches});
  }
  pages = selection;
  total = count;
  const page = anchor ? ends.findIndex(end => end >= Number(anchor.slice(1))) : 0;
  await show(Math.max(0,page), anchor);
}

async function run(fn) {
  if (busy) return;
  busy = true;
  document.querySelectorAll('button').forEach(b => b.disabled = true);
  try { await fn(); }
  catch { notice.textContent = '分片缺失或损坏，结果不完整。请核验归档。'; }
  finally {
    busy = false;
    for (const id of ['search','reset']) byId(id).disabled = false;
    byId('prev').disabled = position <= 0;
    byId('next').disabled = position >= pages.length - 1;
    byId('print').disabled = !total || notice.textContent.includes('不完整');
  }
}

function jump() {
  document.querySelectorAll('input').forEach(el => el.value = '');
  const id = location.hash.slice(1);
  return find(/^m[1-9][0-9]*$/.test(id) ? id : '');
}
byId('search').onclick = () => run(() => find());
byId('reset').onclick = () => run(() => {
  document.querySelectorAll('input').forEach(el => el.value = '');
  return find();
});
byId('prev').onclick = () => run(() => show(position-1));
byId('next').onclick = () => run(() => show(position+1));
byId('print').onclick = () => run(async () => {
  await show(position, null, true);
  window.print();
  await show(position);
});
document.addEventListener('keydown', e => {
  if (e.key === 'Enter' && e.target.tagName === 'INPUT') run(() => find());
});
window.addEventListener('hashchange', () => run(jump));
list.addEventListener('click', e => {
  if (e.target.tagName === 'A' && e.target.hash && e.target.hash === location.hash) run(jump);
});
run(jump);
