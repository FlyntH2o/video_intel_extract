import { $, clearEntering, connection, extractVideoLinks, setChoice, setError, showStatus, state, stopElapsedTimer, tabs, updateUrlTools } from './state.js';
import { savePreferences } from './theme-manager.js';
import { clockLabel, floorFrameIndex, renderResults, renderSubtitles, review, showFrame } from './review-player.js';

export const selectedIds = new Set();

export const watched = new Set();

export let panel = '', searchSeq = 0, exportSeq = 0, queueTimer, queuePending = false;

export let exportIds = [], toastTimer;

export function libError(message = '') {
  $('libError').textContent = message;
  $('libError').hidden = !message;
}

export async function libraryRequest(action, body) {
  const response = await fetch('/api/library/' + action, {
    method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body)
  });
  if (response.ok && body.format === 'epub') return response.blob();
  const data = await response.json();
  if (!data.ok) throw new Error(data.error || '读取失败');
  return data;
}

export function linkButton(text, action) {
  const btn = document.createElement('button');
  btn.className = 'lib-link';
  btn.textContent = text;
  btn.onclick = action;
  return btn;
}

export function markText(root, word) {
  if (!word) return;
  const pattern = new RegExp(word.replace(/[.*+?^$()|[\]\\{}]/g, '\\$&'), 'gi');
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
  const nodes = [];
  while (walker.nextNode()) nodes.push(walker.currentNode);
  for (const node of nodes) {
    const value = node.data;
    const frag = document.createDocumentFragment();
    let pos = 0;
    for (const match of value.matchAll(pattern)) {
      const mark = document.createElement('mark');
      mark.textContent = match[0];
      frag.append(value.slice(pos,match.index),mark);
      pos = match.index + match[0].length;
    }
    if (pos) {
      frag.append(value.slice(pos));
      node.replaceWith(frag);
    }
  }
}

export async function openResult(hit, word = '') {
  try {
    const data = state.remote ? await (await fetch('/api/jobs/'+hit.id)).json()
      : await libraryRequest('open',{id:hit.id});
    if (!data.result) throw new Error('结果尚未就绪');
    clearTimeout(state.pollTimer);
    state.currentJobId = hit.id;
    stopElapsedTimer();
    $('runBtn').disabled = false;
    $('runBtnLabel').textContent = '开始提取';
    $('stopBtn').hidden = true;
    $('library').close();
    renderResults(data.result);
    $('framesTab').click();
    if (hit.kind === 'soft' || hit.kind === 'hard') {
      document.querySelector('[data-sub-source="'+hit.kind+'"]').click();
      const i = review.starts.findLastIndex(t => t <= hit.sec);
      if (i >= 0) {
        const cue = $('subtitlesBox').querySelector('[data-cue="'+i+'"]');
        cue?.click();
        if (review.frames.length) showFrame(floorFrameIndex(review.times,hit.sec),i);
        cue?.scrollIntoView({block:'center'});
      }
      markText($('subtitlesBox'),word);
    } else if (hit.kind === 'comments') {
      $('commentsTab').click();
      markText($('tabComments'),word);
      $('tabComments').querySelector('mark')?.scrollIntoView({block:'center'});
    } else if (hit.sec != null) {
      showFrame(floorFrameIndex(review.times,hit.sec));
      markText($('tabFrames'),word);
    }
    showStatus(hit.kind === 'url' ? hit.title+' · '+hit.url : data.result.video_name || '已完成', Boolean(word));
    markText($('logStatus'),word);
    markText($('markdownPre'),word);
  } catch (e) { setError(e.message); libError(e.message); }
}

export async function searchLibrary() {
  const seq = ++searchSeq;
  const q = $('query').value.trim();
  const box = $('hits');
  libError();
  $('newLink').hidden = true;
  try {
    const {rows} = await libraryRequest('search',{q,deep:$('deep').checked});
    if (seq !== searchSeq) return;
    box.replaceChildren();
    for (const hit of rows) {
      const row = document.createElement('div');
      row.className = 'lib-row';
      const pickHit = document.createElement('label');
      pickHit.className = 'vie-pick-hit';
      const pick = document.createElement('input');
      pick.type = 'checkbox';
      pick.className = 'vie-pick-check';
      pick.checked = selectedIds.has(hit.id);
      pick.setAttribute('aria-label','选择 '+hit.title);
      pick.onchange = () => {
        if (pick.checked) selectedIds.add(hit.id);
        else selectedIds.delete(hit.id);
        box.querySelectorAll('input').forEach((el,i) => el.checked = selectedIds.has(rows[i].id));
        $('combine').disabled = !selectedIds.size;
      };
      pickHit.append(pick);
      const hint = hit.sec == null ? '' : clockLabel(hit.sec)+' · ';
      const btn = linkButton(hit.title+(hit.text ? '\n'+hint+hit.text : ''),()=>openResult(hit,q));
      markText(btn,q);
      row.append(pickHit,btn);
      box.append(row);
    }
    if (!rows.length) box.textContent = '暂无匹配视频';
    $('newLink').hidden = !!rows.length || extractVideoLinks(q).length !== 1;
  } catch(e) { if (seq===searchSeq) libError(e.message); }
}

export function complete(id) {
  if (!watched.delete(id)) return;
  const toast = $('completedToast');
  toast.textContent = '提取完成 · 查看结果';
  toast.hidden = false;
  toast.onclick = () => { toast.hidden = true; openResult({id}); };
  clearTimeout(toastTimer);
  toastTimer = setTimeout(()=>toast.hidden=true,5500);
  if ($('notify').checked && window.Notification?.permission === 'granted') {
    try {
      const note = new Notification('视频提取完成',{silent:true});
      note.onclick = () => { window.focus(); openResult({id}); note.close(); };
    } catch { $('notify').checked = false; }
  }
}

export async function updateQueue() {
  if (queuePending) return;
  clearTimeout(queueTimer);
  queuePending = true;
  try {
    const response = await fetch('/api/queue',{cache:'no-store',signal:AbortSignal.timeout(6000)});
    if (!response.ok) throw new Error('队列不可用');
    const {rows} = await response.json();
    const names = {queued:'排队',running:'运行',done:'完成',cancelled:'已取消',error:'失败',cancelling:'中止中'};
    const box = $('queueRows');
    box.replaceChildren();
    let active = 0;
    const known = new Set(rows.map(job=>job.job_id));
    for (const id of watched) if (!known.has(id)) watched.delete(id);
    for (const job of rows.slice().reverse()) {
      const id = job.job_id;
      const live = ['queued','running','cancelling'].includes(job.status);
      if (live) {active++; watched.add(id);}
      else if (job.status==='done') complete(id);
      else watched.delete(id);
      const row = document.createElement('div');
      row.className = 'lib-row';
      const btn = linkButton((names[job.status] || job.status)+' '+job.percent+'% · '+(job.label || id),()=>openResult({id}));
      btn.disabled = job.status !== 'done';
      row.append(btn);
      if (live) row.append(linkButton('取消',async()=>{
        await fetch('/api/jobs/'+id+'/cancel',{method:'POST'});
        tabs?.postMessage('changed');
        updateQueue();
      }));
      box.append(row);
    }
    if (!rows.length) box.textContent = '队列为空';
    $('queueCount').textContent = active ? ' '+active : '';
  } catch { if(panel==='queue') libError('无法读取队列'); }
  finally {
    queuePending = false;
    if (connection.online && (watched.size || panel==='queue')) queueTimer = setTimeout(updateQueue,1800);
  }
}

export function exportBody(format) {
  return {ids:exportIds,format,fields:[...$('fields').querySelectorAll(':checked')].map(e=>e.value)};
}

export async function previewExport() {
  const seq = ++exportSeq;
  const fmt = $('format').value;
  $('preview').textContent = '';
  $('estimate').textContent = '';
  $('saveExport').disabled = $('copyExport').disabled = true;
  libError();
  try {
    const data = await libraryRequest('export',exportBody(fmt==='epub'?'md':fmt));
    if (seq!==exportSeq) return;
    $('preview').textContent = data.text;
    const chars = Array.from(data.text).length;
    const tokens = Math.ceil(new TextEncoder().encode(data.text).length/3);
    $('estimate').textContent = exportIds.length+' 部视频 · '+chars+' 字符 · 约 '+tokens+' 词元';
    $('saveExport').disabled = $('copyExport').disabled = false;
  } catch(e) { if(seq===exportSeq) libError(e.message); }
}

export async function ask(mode) {
  const id = state.currentJobId;
  if (!id || !state.currentResult) return libError('请先打开视频结果');
  $('ask').disabled = $('highlights').disabled = true;
  libError();
  try {
    const {rows} = await libraryRequest('assistant',{id,mode,question:$('question').value});
    if (id!==state.currentJobId) return;
    $('answers').replaceChildren();
    for (const row of rows) {
      const title = document.createElement('strong');
      title.textContent = row.question;
      $('answers').append(title,'\n');
      for (const part of row.answer.split(/(\[\d+:\d{2}\])/)) {
        const m = part.match(/^\[(\d+):(\d{2})\]$/);
        $('answers').append(m ? linkButton(part,()=>{
          $('library').close();
          $('framesTab').click();
          showFrame(floorFrameIndex(review.times,Number(m[1])*60+Number(m[2])));
        }) : part);
      }
      $('answers').append('\n\n');
    }
    $('answers').scrollTop = $('answers').scrollHeight;
  } catch(e) { libError(e.message); }
  finally { $('ask').disabled = $('highlights').disabled = false; }
}

export function showLibrary(name, ids) {
  panel = state.remote ? 'queue' : name;
  libError();
  for (const btn of document.querySelectorAll('[data-panel]')) {
    const active = btn.dataset.panel===panel;
    setChoice(btn,active);
    btn.hidden = state.remote && !active;
    $('lib-'+btn.dataset.panel).hidden = !active;
  }
  if (!$('library').open) $('library').showModal();
  if (panel==='history') { $('query').focus(); searchLibrary(); }
  if (panel==='queue') updateQueue();
  if (panel==='ask') { $('answers').replaceChildren(); ask('history'); }
  if (panel==='export') {
    exportIds = ids || (state.currentResult ? [state.currentJobId] : []);
    for (const option of $('format').options) option.disabled = exportIds.length>1 && !['md','epub'].includes(option.value);
    if ($('format').selectedOptions[0].disabled) $('format').value='md';
    previewExport();
  }
}

export function bindLibrary(startExtractFn) {
  const library = $('library');
  $('openLibrary').onclick = () => showLibrary('queue');
  $('libClose').onclick = () => library.close();
  library.onclose = () => { panel=''; clearEntering(library); };
  library.addEventListener('click', (e) => {
    if (e.target !== library) return;
    const r = library.getBoundingClientRect();
    if (e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom) library.close();
  });
  document.querySelectorAll('[data-panel]').forEach(btn=>btn.onclick=()=>showLibrary(btn.dataset.panel));
  $('cueGroup').onchange = () => { renderSubtitles(); savePreferences(); };
  document.addEventListener('keydown',e=>{
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase()==='k') {
      e.preventDefault();
      showLibrary('history');
    }
  });
  let debounce;
  $('query').oninput = () => {
    clearTimeout(debounce);
    ++searchSeq;
    debounce=setTimeout(searchLibrary,180);
  };
  $('deep').onchange = searchLibrary;
  $('newLink').onclick = () => {
    const link = extractVideoLinks($('query').value)[0];
    if (!link) return;
    $('library').close();
    document.querySelector('[data-input-mode=url]').click();
    $('videoUrlInput').value = link;
    updateUrlTools();
    startExtractFn();
  };
  $('notify').onchange = async e => {
    if (!e.target.checked) return;
    try { e.target.checked = await Notification.requestPermission()==='granted'; }
    catch { e.target.checked=false; }
    if (!e.target.checked) libError('系统通知不可用，完成时仍会在页内提示');
  };
  $('combine').onclick = () => showLibrary('export',[...selectedIds]);
  $('fields').onchange = $('format').onchange = previewExport;
  $('copyExport').onclick = async () => {
    try { await navigator.clipboard.writeText($('preview').textContent); libError('已复制'); }
    catch { libError('请直接选择预览文本复制'); }
  };
  $('saveExport').onclick = async () => {
    const fmt = $('format').value;
    try {
      const blob = fmt==='epub' ? await libraryRequest('export',exportBody(fmt)) :
        new Blob([$('preview').textContent],{type:'text/plain;charset=utf-8'});
      const a = document.createElement('a');
      a.href=URL.createObjectURL(blob);
      a.download='HaTLDW.'+fmt;
      a.click();
      setTimeout(()=>URL.revokeObjectURL(a.href),30000);
    } catch(e) { libError(e.message); }
  };
}

/* 纯 DOM 毛玻璃下拉：菜单进入 Top Layer（popover），替代全部原生 select。 */
