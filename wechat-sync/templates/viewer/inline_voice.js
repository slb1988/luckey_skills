/* Serial integration only. No archive fallback, inference, network metadata or remote URLs. */
(function (global) {
  'use strict';
  const fields = ['source','generation','table_name','local_id','server_id','conversation','fingerprint'];
  const hash = /^[a-f0-9]{64}$/;
  const key = m => JSON.stringify(fields.map(f => String(m[f] ?? '')));
  const make = (tag, cls, text) => {
    const n = document.createElement(tag); n.className = cls || '';
    if (text !== undefined) n.textContent = text;
    return n;
  };
  const time = s => { s = Number.isFinite(s) ? Math.max(0,s) : 0; return Math.floor(s/60)+':'+String(Math.floor(s%60)).padStart(2,'0'); };
  let mappings = new Map(), active = null, audio = null, epoch = 0;
  function player() {
    if (audio) return audio;
    audio = make('audio','inline-voice-engine'); audio.hidden = true; audio.preload = 'none';
    document.body.append(audio);
    for (const ev of ['loadedmetadata','durationchange','timeupdate','play','pause','ended','waiting','playing','error']) {
      audio.addEventListener(ev, () => {
        if (!active) return;
        if (ev === 'error') { active.failed = true; active.state = '加载失败，可重试'; }
        else if (ev === 'waiting') active.state = '正在加载…';
        else if (ev === 'ended') active.state = '已播放完毕';
        else if (ev === 'playing' || ev === 'play') active.state = '播放中';
        else if (ev === 'pause' && !active.failed) active.state = '已暂停';
        active.update();
      });
    }
    return audio;
  }
  function stopAll() {
    epoch++;
    const old = active; active = null;
    if (audio) { audio.pause(); try { audio.currentTime = 0; } catch (_) {} }
    if (old) { old.position = 0; old.failed = false; old.state = '已停止'; old.update(); }
  }
  function setMappings(links) {
    stopAll(); mappings = new Map();
    const duplicates = new Set();
    for (const link of links || []) {
      const m = link.message, e = link.evidence;
      if (!m || fields.some(f => m[f] === undefined || m[f] === null || String(m[f]) === '') ||
          typeof m.server_id !== 'string' || !hash.test(link.sha256 || '') ||
          !hash.test(link.source_sha256 || '') || !hash.test(m.fingerprint || '') ||
          !e || e.method !== 'VoiceInfo_chat_name_id_svr_id_and_silk_sha256' ||
          e.conversation !== m.conversation || e.svr_id !== m.server_id ||
          e.source_sha256 !== link.source_sha256 || e.wav_sha256 !== link.sha256 ||
          !Number.isSafeInteger(e.chat_name_id) || e.chat_name_id < 1) continue;
      const k = key(m);
      if (mappings.has(k)) duplicates.add(k);
      mappings.set(k, link);
    }
    for (const k of duplicates) mappings.delete(k); // Fail closed on ambiguous entries.
    return mappings.size;
  }
  function create(m) {
    const box = make('section','inline-voice');
    const duration = Math.max(0, Number(m.presentation?.duration || 0)/1000);
    const link = typeof m.server_id === 'string' ? mappings.get(key(m)) : null;
    const asset = link && (m.media || []).find(a => a.sha256 === link.sha256 && a.format === 'wav' && a.displayable);
    if (!asset) {
      box.classList.add('unmapped'); box.dataset.voiceStatus = 'unmapped';
      box.append(make('span','voice-label','语音'+(duration ? ' · '+Math.round(duration)+' 秒' : '')),
        make('span','voice-status','未精确映射音频，不能播放；未按时长猜测关联'));
      return box;
    }
    box.dataset.voiceStatus = 'mapped';
    const toggle = make('button','voice-toggle','播放'); toggle.type = 'button';
    toggle.setAttribute('aria-pressed','false');
    const range = make('input','voice-progress'), clock = make('output','voice-clock'), status = make('span','voice-status','就绪');
    range.type = 'range'; range.min = '0'; range.max = '1'; range.value = '0'; range.step = '0.05'; range.disabled = true;
    range.setAttribute('aria-label','语音播放进度'); status.setAttribute('role','status'); status.setAttribute('aria-live','polite');
    const c = { box, position:0, duration, failed:false, state:'就绪', update() {
      const selected = active === c;
      if (selected && audio && Number.isFinite(audio.duration)) c.duration = audio.duration;
      if (selected && audio) c.position = audio.currentTime || 0;
      const playing = selected && audio && !audio.paused && !audio.ended && !c.failed;
      toggle.dataset.action = playing ? 'pause' : c.failed ? 'retry' : 'play';
      toggle.setAttribute('aria-label',playing ? '暂停语音' : c.failed ? '重试播放语音' : '播放语音');
      toggle.setAttribute('aria-pressed',String(!!playing));
      range.max = String(c.duration || 1); range.value = String(c.position);
      range.disabled = !selected || !Number.isFinite(audio?.duration) || c.failed;
      range.setAttribute('aria-valuetext',time(c.position)+' / '+time(c.duration));
      clock.value = time(c.position)+' / '+time(c.duration);
      clock.textContent = clock.value; if (status.textContent !== c.state) status.textContent = c.state;
      box.style.setProperty('--voice-progress',Math.min(100,c.position/(c.duration||1)*100)+'%');
      box.dataset.playback = c.failed ? 'error' : playing ? 'playing' : c.state === '已停止' ? 'stopped' : 'paused';
    }};
    async function play(restart) {
      const a = player();
      if (active === c && !restart && !a.paused && !a.ended) { ++epoch; a.pause(); return; }
      if (active !== c || c.failed) {
        stopAll(); active = c;
        // Restrict resource requests to the local hash endpoint, never XML voiceurl.
        a.src = '/media/'+link.sha256;
        a.load();
      }
      if (restart || a.ended) { try { a.currentTime = 0; } catch (_) {} }
      // Stop any existing archive or video playback as well.
      for (const other of document.querySelectorAll('audio,video')) if (other !== a) other.pause();
      c.failed = false; c.state = '正在加载…'; c.update();
      const request = ++epoch;
      try { await a.play(); if (request !== epoch || active !== c) return; c.state = '播放中'; }
      catch (err) {
        if (request !== epoch || active !== c) return;
        c.failed = true; c.state = err?.name === 'NotAllowedError' ? '浏览器阻止播放，请点击重试' : '加载失败，可重试';
      }
      if (active === c) c.update();
    }
    // One bubble-sized button; the overlaid thin range is the seek-only surface.
    let suppressClickUntil = 0, pointer = null;
    toggle.onclick = e => { if (performance.now() > suppressClickUntil) play(false); };
    toggle.onpointerdown = e => { pointer={x:e.clientX,y:e.clientY}; };
    toggle.onpointermove = e => {
      if (!pointer || !(e.buttons & 1)) return;
      if (Math.abs(e.clientX-pointer.x)>6 || Math.abs(e.clientY-pointer.y)>6) {
        suppressClickUntil=performance.now()+500;
        if(active===c && Number.isFinite(audio?.duration)) {
          const rect=toggle.getBoundingClientRect(); audio.currentTime=Math.max(0,Math.min(1,(e.clientX-rect.left)/rect.width))*audio.duration; c.update();
        }
      }
    };
    toggle.onpointerup = toggle.onpointercancel = () => {pointer=null;};
    range.onpointerdown = e => {e.stopPropagation(); suppressClickUntil=performance.now()+500;};
    range.onclick = e => {e.stopPropagation(); suppressClickUntil=performance.now()+500;};
    range.oninput = () => { if (active === c && Number.isFinite(audio.duration)) { audio.currentTime = Math.min(audio.duration,Math.max(0,Number(range.value))); c.update(); } };
    const waves=make('span','voice-waves','▂ ▅ ▇'); waves.setAttribute('aria-hidden','true');
    toggle.append(waves,clock); box.append(toggle,range,status); c.update();
    return box;
  }
  // Safety net for search/re-render removal. Explicit stopAll before switchTo is still required.
  new MutationObserver(() => { if (active && !active.box.isConnected) stopAll(); }).observe(document.documentElement,{childList:true,subtree:true});
  document.addEventListener('play',e=>{ if(e.target!==audio && /^(AUDIO|VIDEO)$/.test(e.target.tagName)) stopAll(); },true);
  global.addEventListener('pagehide',stopAll);
  global.InlineVoice = Object.freeze({create,setMappings,stopAll});
})(window);
