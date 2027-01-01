import { $, SVG_NS, setChoice, state, updateMarkdownStats } from './state.js';
import { renderComments } from './comments-tree.js';

export function resetResultView(placeholderText) {
  state.currentMarkdown = '';
  state.currentResult = null;
  $('metricFrames').textContent = '0';
  $('metricSubs').textContent = '0';
  $('metricComments').textContent = '0';
  $('copyMdBtn').disabled = true;
  $('copySubBtn').disabled = true;

  const dlMd = $('downloadMdBtn');
  const dlJson = $('downloadJsonBtn');
  const dlSubTxt = $('downloadSubTxtBtn');
  const dlSubSrt = $('downloadSubSrtBtn');
  [dlMd, dlJson, dlSubTxt, dlSubSrt].forEach((a) => {
    a.removeAttribute('href');
    a.classList.add('is-disabled');
    a.setAttribute('aria-disabled', 'true');
  });

  renderFrameRail([]);
  review.captions = [];
  review.starts = [];
  resetCueStars();
  review.active = null;
  $('subStatusNote').textContent = '';
  const empty = $('framesEmpty');
  empty.hidden = false;
  empty.textContent = placeholderText;
  $('subtitlesBox').replaceChildren();
  $('subtitlesBox').hidden = true;
  $('subtitlesEmpty').hidden = false;
  $('subtitlesEmpty').textContent = placeholderText;
  $('commentList').replaceChildren();
  const cEmpty = $('commentsEmpty');
  cEmpty.hidden = false;
  cEmpty.textContent = placeholderText;
  $('markdownPre').textContent = placeholderText;
}

export function getActiveSubtitles() {
  const res = state.currentResult;
  if (!res) return [];
  const soft = Array.isArray(res.soft_subtitles) ? res.soft_subtitles : [];
  const hard = Array.isArray(res.hard_subtitles) ? res.hard_subtitles : [];
  const polished = Array.isArray(res.polished_subtitles) ? res.polished_subtitles : [];
  if (state.subVersion === 'polished' && polished.length > 0) return polished;
  if (state.subSource === 'hard') return hard;
  if (state.subSource === 'soft') return soft;
  return res.raw_subtitles || soft || hard;
}

// 命中帧按时间排序，进度条按帧等分。视频时间与界面序号分开处理。

export const review = { frames: [], times: [], captions: [], starts: [], index: -1, active: null, starred: new Set() };

export const framePercent = i => (i + 0.5) * 100 / review.frames.length;

export function resetCueStars() {
  review.starred.clear();
  $('onlyKeyCues').checked = false;
  $('onlyKeyCues').disabled = true;
}

export function renderFrameAnchors() {
  const marks = new Map();
  const frames = review.frames;
  // At most one visual anchor and one starred anchor per interval; a star wins.
  const addMark = (i, isKey) => {
    const bucket = Math.floor(i * 16 / frames.length);
    if (!marks.has(bucket) || (isKey && !marks.get(bucket).isKey)) marks.set(bucket, { i, isKey });
  };
  frames.forEach((frame, i) => {
    if (frame.visual_desc?.trim()) addMark(i, false);
  });
  review.captions.forEach(cue => {
    for (const { key, time } of cue.parts) {
      if (frames.length && review.starred.has(key)) addMark(floorFrameIndex(review.times, time), true);
    }
  });
  $('frameSegments').replaceChildren(...Array.from(marks.values(), ({ i, isKey }) => {
    const mark = document.createElement('span');
    mark.className = 'vie-frame-mark';
    mark.classList.toggle('is-key', isKey);
    mark.dataset.anchor = isKey ? 'diamond' : 'dot';
    mark.style.left = framePercent(i) + '%';
    return mark;
  }));
}

export function clockLabel(sec) {
  const n = Math.max(0, Math.floor(Number(sec) || 0));
  const pad = x => String(x).padStart(2, '0');
  return (n >= 3600 ? pad(Math.floor(n / 3600)) + ':' : '') +
    pad(Math.floor(n / 60) % 60) + ':' + pad(n % 60);
}

export function floorFrameIndex(times, targetSec) {
  if (!times || !times.length) return -1;
  const t = Number(targetSec) || 0;
  if (t < times[0]) return 0;
  let lo = 0, hi = times.length - 1, ans = 0;
  while (lo <= hi) {
    const mid = (lo + hi) >>> 1;
    if (times[mid] <= t) {
      ans = mid;
      lo = mid + 1;
    } else {
      hi = mid - 1;
    }
  }
  return ans;
}

export function closeSubMoreMenu() {
  const menu = $('subMoreMenu');
  const btn = $('subMoreBtn');
  if (menu) menu.hidden = true;
  if (btn) btn.setAttribute('aria-expanded', 'false');
}

export function switchFrameNoteTab(tabName) {
  const next = tabName === 'meta' ? 'meta' : 'summary';
  document.querySelectorAll('[data-frame-note-tab]').forEach((b) => {
    setChoice(b, b.dataset.frameNoteTab === next);
  });
  if ($('frameNoteSummary')) $('frameNoteSummary').hidden = next !== 'summary';
  if ($('frameNoteMeta')) $('frameNoteMeta').hidden = next !== 'meta';
  updateFrameNoteExpandState();
}

export function updateFrameNoteExpandState() {
  const content = $('frameNoteContent');
  const btn = $('frameNoteExpandBtn');
  const card = $('frameNoteCard');
  if (!content || !btn || !card) return;
  const expanded = content.classList.contains('is-expanded');
  const visible = content.clientWidth > 0;
  if (!visible) {
    card.classList.remove('is-expandable', 'is-expanded');
    return;
  }
  const limit = parseFloat(getComputedStyle(content).getPropertyValue('--vie-note-limit'));
  const height = content.scrollHeight;
  const expandable = height > limit + 4;
  content.style.setProperty('--vie-note-expanded', height + 'px');
  if (!expandable && expanded) content.classList.remove('is-expanded');
  card.classList.toggle('is-expandable', expandable);
  card.classList.toggle('is-expanded', expandable && expanded);
  const pull = btn.closest('.vie-disclosure-pull');
  if (pull) pull.hidden = !expandable;
  btn.textContent = expanded ? '点击收起' : '点击展开全部';
  btn.setAttribute('aria-expanded', String(expanded));
}

export function toggleFrameNoteExpanded() {
  const content = $('frameNoteContent');
  if (!content || !$('frameNoteCard').classList.contains('is-expandable')) return;
  content.classList.toggle('is-expanded');
  updateFrameNoteExpandState();
}

export function nearestIndex(times, time, intervals) {
  if (!times.length) return -1;
  let lo = 0, hi = times.length;
  while (lo < hi) {
    const mid = (lo + hi) >>> 1;
    if (times[mid] < time) lo = mid + 1;
    else hi = mid;
  }
  if (!lo || times[lo] === time) return lo;
  if (lo === times.length || (intervals && Number(intervals[lo - 1].end_sec) > time)) return lo - 1;
  return time - times[lo - 1] <= times[lo] - time ? lo - 1 : lo;
}

export function nearestCaptionWithin(starts, time, intervals, maxGapSec = 4.0) {
  const idx = nearestIndex(starts, time, intervals);
  if (idx < 0 || !intervals || !intervals[idx]) return -1;
  const item = intervals[idx];
  const st = Number(starts[idx]) || 0;
  const en = Number.isFinite(Number(item.end_sec)) ? Math.max(st, Number(item.end_sec)) : st + 1.5;
  if (time >= st && time <= en) return idx;
  const gap = time < st ? st - time : time - en;
  return gap <= maxGapSec ? idx : -1;
}

export function highlightCaption(i, scroll = true) {
  const box = $('subtitlesBox');
  const row = box.children[i]?.firstElementChild;
  if (row !== review.active) {
    review.active?.removeAttribute('aria-current');
    review.active = row || null;
    row?.setAttribute('aria-current', 'true');
  }
  if (!row || row.closest('[hidden]') || !scroll || !box.clientHeight) return;
  // 仅移动字幕容器，不让主页面随拖动来回跳。
  const top = row.getBoundingClientRect().top - box.getBoundingClientRect().top;
  const dest = box.scrollTop + top - Math.max(0, (box.clientHeight - row.offsetHeight) / 2);
  box.scrollTo({top: dest, behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'instant' : 'smooth'});
}

export function showFrame(index, caption = null) {
  const { frames, times, starts, captions } = review;
  if (!frames.length) return;
  const i = Math.max(0, Math.min(frames.length - 1, index));
  const frame = frames[i];
  if (i !== review.index) {
    const rail = $('frameRail');
    review.index = i;
    $('frameSegments').style.setProperty('--frame-progress', framePercent(i) + '%');
    const time = clockLabel(times[i]);
    $('framePosition').textContent = '#' + (i + 1) + ' / ' + frames.length;
    $('frameTime').textContent = time;
    rail.setAttribute('aria-valuenow', String(i + 1));
    rail.setAttribute('aria-valuetext', '第 ' + (i + 1) + ' 帧，' + time);
    $('prevFrame').disabled = i === 0;
    $('nextFrame').disabled = i === frames.length - 1;
    const image = $('frameImage');
    image.alt = '关键帧 ' + (i + 1) + '，' + time;
    image.hidden = false;
    $('expandFrame').hidden = false;
    $('framePlaceholder').hidden = true;
    image.src = frame.frame_url;
    // 拆分结果为空时不能回退至含水印和碎片的原始 OCR。
    const subtitle = (frame.subtitle_text || '').trim();
    const raw = frame.screen_text ?? (subtitle ? '' : frame.ocr_text || '');
    const screenItems = raw.split(/[|\n]/u).map(t => t.trim())
      .filter(t => t && t !== subtitle && !/^[a-z0-9\p{P}\p{S}]$/iu.test(t));
    const desc = (frame.visual_desc || '').trim();

    const visualBlock = $('frameVisualBlock');
    const descEl = $('frameDescription');
    if (visualBlock && descEl) {
      visualBlock.hidden = !desc;
      descEl.textContent = desc;
    }

    const screenBlock = $('frameScreenBlock');
    const screenList = $('frameScreenList');
    if (screenBlock && screenList) {
      screenBlock.hidden = !screenItems.length;
      const frag = document.createDocumentFragment();
      for (const line of screenItems) {
        const li = document.createElement('li');
        li.textContent = line;
        frag.append(li);
      }
      screenList.replaceChildren(frag);
    }

    const noteEmpty = $('frameNoteEmpty');
    if (noteEmpty) noteEmpty.hidden = Boolean(desc || screenItems.length);

    const content = $('frameNoteContent');
    if (content) {
      content.classList.remove('is-expanded');
      content.scrollTop = 0;
    }
    requestAnimationFrame(updateFrameNoteExpandState);

    const metaRows = [
      ['帧序号', '#' + (frame.index ?? i + 1)],
      ['时间戳', Number(frame.timestamp_sec).toFixed(2) + ' 秒'],
      ['变化度', Number(frame.diff_score || 0).toFixed(2)],
      ['清晰度', Number(frame.blur_score || 0).toFixed(1)],
      ['OCR 段数', (frame.ocr_boxes || 0) + ' 段'],
      ['识图状态', desc ? '已识图' : '无视觉描述'],
    ];
    if (subtitle) metaRows.push(['原始硬字幕', subtitle]);
    const metaEl = $('frameMetadata');
    if (metaEl) {
      const mFrag = document.createDocumentFragment();
      for (const [k, v] of metaRows) {
        const dt = document.createElement('dt');
        dt.textContent = k;
        const dd = document.createElement('dd');
        dd.textContent = v;
        mFrag.append(dt, dd);
      }
      metaEl.replaceChildren(mFrag);
    }
  }
  highlightCaption(caption ?? nearestCaptionWithin(starts, times[i], captions, 4.0), caption === null);
}

export function renderFrameRail(input) {
  const { index } = review;
  const frames = (input || []).filter(f => f.frame_url && Number.isFinite(Number(f.timestamp_sec)))
    .sort((a,b) => a.timestamp_sec - b.timestamp_sec);
  review.frames = frames;
  review.times = frames.map(f => Number(f.timestamp_sec));
  review.index = -1;
  const segments = $('frameSegments');
  segments.replaceChildren();
  $('frameDeck').hidden = !frames.length;
  $('framePlaceholder').hidden = !!frames.length;
  $('frameHint').hidden = true;
  if (!frames.length) {
    $('frameImage').removeAttribute('src');
    $('frameImage').hidden = true;
    $('expandFrame').hidden = true;
    switchFrameNoteTab('summary');
    $('framesEmpty').textContent = '未命中画面帧，可调低抽帧阈值后重试。';
    return;
  }
  $('frameRail').setAttribute('aria-valuemax', String(frames.length));
  showFrame(Math.max(index, 0));
}

export function cueIsStarred(cue) {
  return cue.parts.some(({ key }) => review.starred.has(key));
}

export function updateCueMarks() {
  const box = $('subtitlesBox');
  const onlyKeys = $('onlyKeyCues').checked;
  let visible = 0;
  review.captions.forEach((cue, i) => {
    const entry = box.children[i];
    const row = entry.firstElementChild;
    const star = entry.lastElementChild;
    const marked = cueIsStarred(cue);
    row.classList.toggle('is-key', marked);
    row.querySelector('.vie-key-badge').hidden = !marked;
    star.setAttribute('aria-pressed', String(marked));
    const label = (marked ? '取消星标' : '添加星标') + ' · ' + clockLabel(cue.start_sec);
    star.setAttribute('aria-label', label);
    star.title = label;
    entry.hidden = onlyKeys && !marked;
    if (!entry.hidden) visible++;
  });
  $('copySubBtn').disabled = !visible;
  box.hidden = !visible;
  $('subtitlesEmpty').hidden = Boolean(visible);
  $('subtitlesEmpty').textContent = onlyKeys && review.captions.length
    ? '当前字幕没有星标要点。' : state.subSource === 'hard'
      ? '暂无硬字幕，可重新提取或调整字幕区域。' : '暂无软字幕，可重提或切换至硬字幕。';
  renderFrameAnchors();
}

export function renderSubtitles() {
  for (const b of document.querySelectorAll('[data-sub-view],[data-sub-source],[data-sub-version]')) {
    b.setAttribute('aria-pressed',String(b.classList.contains('is-active')));
  }
  const polished = Array.isArray(state.currentResult?.polished_subtitles)
    ? state.currentResult.polished_subtitles
    : [];
  const hasPolished = polished.length > 0;
  const versionCtrl = $('subVersionCtrl');
  if (versionCtrl) versionCtrl.hidden = !hasPolished;
  if (!hasPolished && state.subVersion === 'polished') {
    state.subVersion = 'raw';
    document.querySelectorAll('[data-sub-version]').forEach((b) => setChoice(b, b.dataset.subVersion === 'raw'));
  }

  const source = state.subVersion === 'polished' && hasPolished ? 'polished' : state.subSource;
  const cues = getActiveSubtitles().slice().sort((a,b) => a.start_sec - b.start_sec);
  const size = Number($('cueGroup').value);
  const list = [];
  for (let i=0; i<cues.length; i+=size) {
    const group = cues.slice(i,i+size);
    const parts = group.map((cue, offset) => ({
      key: source + ':' + (i + offset),
      time: Number(cue.start_sec) || 0
    }));
    list.push({...group[0], end_sec:group.at(-1).end_sec, text:group.map(c=>c.text).join(' '), parts});
  }
  const box = $('subtitlesBox');
  review.active = null;
  review.captions = list;
  review.starts = list.map(s => Number(s.start_sec) || 0);
  $('onlyKeyCues').disabled = !list.length;
  const para = state.subView === 'paragraph';
  box.classList.toggle('is-paragraph', para);
  const frag = document.createDocumentFragment();
  list.forEach((s,i) => {
    const entry = document.createElement(para ? 'span' : 'div');
    entry.className = 'vie-sub-entry';
    const row = document.createElement(para ? 'span' : 'button');
    row.className = 'vie-sub-line';
    row.dataset.cue = String(i);
    const matched = floorFrameIndex(review.times, review.starts[i]);
    const frameHint = matched >= 0
      ? `定位到 #${matched + 1} · ${clockLabel(review.times[matched])}`
      : clockLabel(review.starts[i]);
    row.title = frameHint;
    if (para && size>1) row.append(clockLabel(review.starts[i])+' ');
    if (para) {
      row.tabIndex = 0;
      row.setAttribute('role','button');
    } else {
      row.type = 'button';
      const ts = document.createElement('span');
      ts.className = 'vie-sub-ts';
      ts.textContent = s.start_str || clockLabel(review.starts[i]);
      row.append(ts);
    }
    const txt = document.createElement('span');
    txt.textContent = String(s.text || '').trim();
    row.append(txt);
    const badge = document.createElement('span');
    badge.className = 'vie-key-badge';
    badge.textContent = '要点';
    row.append(badge);
    const star = document.createElement('button');
    star.type = 'button';
    star.className = 'vie-cue-star';
    star.dataset.starCue = String(i);
    const icon = document.createElementNS(SVG_NS, 'svg');
    icon.setAttribute('class', 'vie-ico');
    icon.setAttribute('data-icon', 'star');
    icon.setAttribute('viewBox', '0 0 24 24');
    icon.setAttribute('width', '16');
    icon.setAttribute('height', '16');
    icon.setAttribute('stroke', 'currentColor');
    icon.setAttribute('stroke-width', '2');
    icon.setAttribute('stroke-linecap', 'round');
    icon.setAttribute('stroke-linejoin', 'round');
    icon.setAttribute('fill', 'none');
    icon.setAttribute('aria-hidden', 'true');
    const path = document.createElementNS(SVG_NS, 'path');
    path.setAttribute('d', 'M12 2.8l2.7 5.6 6.2.8-4.5 4.4 1.1 6.1L12 16.9l-5.5 2.8 1.1-6.1-4.5-4.4 6.2-.8z');
    icon.append(path);
    star.append(icon);
    entry.append(row, star);
    frag.append(entry);
    if (para) frag.append(' ');
  });
  box.replaceChildren(frag);
  updateCueMarks();
  if (review.index >= 0) highlightCaption(nearestCaptionWithin(review.starts, review.times[review.index], list, 4.0));
}

export function bindReview() {
  const rail = $('frameRail');
  const hint = $('frameHint');
  const box = $('subtitlesBox');
  const hintImage = $('frameHintImage');
  let dragging = null, previewIndex = -1, previewTimer;
  function hidePreview() {
    hint.hidden = true;
    hintImage.hidden = true;
    previewIndex = -1;
    clearTimeout(previewTimer);
  }
  hintImage.onload = () => { hintImage.hidden = hint.hidden; };
  hintImage.onerror = () => { hintImage.hidden = true; };
  function locate(e) {
    const rect = $('frameSegments').getBoundingClientRect();
    if (!rect.width || !review.frames.length) return;
    const i = Math.max(0, Math.min(review.frames.length - 1,
      e.clientX < rect.left + 1 ? 0 : e.clientX >= rect.right - 1 ? review.frames.length - 1 :
      Math.floor((e.clientX - rect.left) / rect.width * review.frames.length)));
    if (previewIndex !== i || hint.hidden) {
      previewIndex = i;
      $('frameHintTime').textContent = '#' + (i + 1) + ' · ' + clockLabel(review.times[i]);
      hint.hidden = false;
      hintImage.hidden = true;
      clearTimeout(previewTimer);
      previewTimer = setTimeout(() => {
        const url = review.frames[i]?.frame_url;
        if (!url || hint.hidden) return;
        if (hintImage.getAttribute('src') === url && hintImage.complete && hintImage.naturalWidth) {
          hintImage.hidden = false;
        } else {
          hintImage.src = url;
        }
      }, 80);
    }
    const left = rect.width * framePercent(i) / 100 - hint.offsetWidth / 2;
    hint.style.left = Math.max(0, Math.min(rect.width - hint.offsetWidth, left)) + 'px';
    if (dragging === e.pointerId && i !== review.index) showFrame(i);
  }
  rail.addEventListener('pointerdown', e => {
    if (e.button !== 0 || !e.isPrimary || dragging !== null) return;
    dragging = e.pointerId;
    rail.classList.add('is-dragging');
    rail.focus({preventScroll:true});
    rail.setPointerCapture(dragging);
    locate(e);
  });
  rail.addEventListener('pointermove', locate);
  rail.addEventListener('pointerleave', () => { if (dragging === null) hidePreview(); });
  for (const type of ['pointerup','lostpointercapture','pointercancel']) {
    rail.addEventListener(type, e => {
      if (e.pointerId !== dragging) return;
      dragging = null;
      rail.classList.remove('is-dragging');
      hidePreview();
    });
  }
  $('prevFrame').onclick = () => showFrame(review.index - 1);
  $('nextFrame').onclick = () => showFrame(review.index + 1);
  $('frameImage').onerror = () => {
    if (!$('frameImage').hasAttribute('src')) return;
    $('frameImage').hidden = true;
    $('expandFrame').hidden = true;
    $('framePlaceholder').hidden = false;
    $('framesEmpty').textContent = '这张帧图未能载入，请切换画面。';
  };
  const filter = $('onlyKeyCues');
  filter.addEventListener('change', updateCueMarks);
  box.addEventListener('click', e => {
    const star = e.target.closest('[data-star-cue]');
    if (star) {
      const cue = review.captions[Number(star.dataset.starCue)];
      const marked = cueIsStarred(cue);
      const { parts } = cue;
      for (const { key } of parts) {
        if (marked) review.starred.delete(key);
        else review.starred.add(key);
      }
      updateCueMarks();
      if (filter.checked && marked && document.documentElement.dataset.kbdNav === '1') {
        filter.focus({ preventScroll: true });
      }
      return;
    }
    const row = e.target.closest('[data-cue]');
    if (!row) return;
    const i = Number(row.dataset.cue);
    if (review.frames.length) showFrame(floorFrameIndex(review.times, review.starts[i]), i);
    else highlightCaption(i, false);
  });
  box.addEventListener('keydown', e => {
    if (e.target.matches('span[data-cue]') && (e.key === 'Enter' || e.key === ' ')) {
      e.preventDefault();
      e.target.click();
    }
  });
  document.addEventListener('keydown', e => {
    if ($('lightbox').open || $('library').open || !review.frames.length || $('tabFrames').hidden || !$('settingsModal').hidden ||
        !$('quickPopover').hidden || e.isComposing || e.defaultPrevented ||
        e.altKey || e.ctrlKey || e.metaKey || e.shiftKey || e.target.isContentEditable ||
        e.target.closest('#logBox,input,textarea,select,[data-input-mode]')) return;
    if (e.key.toLowerCase() === 'f') {
      e.preventDefault();
      openLightbox();
      return;
    }
    let next;
    if (e.key === 'ArrowLeft') next = review.index - 1;
    else if (e.key === 'ArrowRight') next = review.index + 1;
    else if (e.target === rail && e.key === 'Home') next = 0;
    else if (e.target === rail && e.key === 'End') next = review.frames.length - 1;
    else return;
    e.preventDefault();
    showFrame(next);
  });
}

export function renderResults(result) {
  state.currentResult = result;
  resetCueStars();
  const commentsArr = Array.isArray(result.comments) ? result.comments : [];
  const softArr = Array.isArray(result.soft_subtitles) ? result.soft_subtitles : [];
  const hardArr = Array.isArray(result.hard_subtitles) ? result.hard_subtitles : [];
  state.subVersion = 'raw';
  document.querySelectorAll('[data-sub-version]').forEach(b => setChoice(b, b.dataset.subVersion === 'raw'));
  const usable = rows => rows.some(row => String(row?.text || '').trim());
  const primary = result.primary_subtitle_source || '';
  const manualSoft = /人工软字幕|外挂软字幕/.test(primary)
    && !softArr.some(row => row?.source === 'soft_ai');
  const preferHard = state.subtitlePriority === 'hard_first' && !manualSoft;
  state.subSource = usable(hardArr) && (!usable(softArr) || preferHard) ? 'hard' : 'soft';
  document.querySelectorAll('[data-sub-source]').forEach((b) => setChoice(b, b.dataset.subSource === state.subSource));
  if (Array.isArray(result.sub_band) && result.sub_band.length === 2) {
    $('subYMinInput').value = String(Math.round(Number(result.sub_band[0]) * 100));
    $('subYMaxInput').value = String(Math.round(Number(result.sub_band[1]) * 100));
  }

  state.currentMarkdown = state.exportMode === 'full'
    ? (result.markdown_full || result.markdown || '')
    : (result.markdown_compact || result.markdown || '');
  $('markdownPre').textContent = state.currentMarkdown || '无输出内容。';
  updateMarkdownStats(state.currentMarkdown);
  $('metricFrames').textContent = String((result.keyframes || []).length);
  $('metricSubs').textContent = String(result.subtitles_count || 0);
  $('metricComments').textContent = String(commentsArr.length);
  renderFrameRail(result.keyframes || []);
  renderSubtitles();
  renderComments(commentsArr);

  $('copyMdBtn').disabled = !state.currentMarkdown;
  const dlMd = $('downloadMdBtn');
  const dlJson = $('downloadJsonBtn');
  const dlSubTxt = $('downloadSubTxtBtn');
  const dlSubSrt = $('downloadSubSrtBtn');
  dlMd.href = `/api/jobs/${state.currentJobId}/download/timeline_report.md?mode=${state.exportMode}`;
  dlJson.href = result.json_url;
  dlSubTxt.href = result.sub_txt_url || `/api/jobs/${state.currentJobId}/download/subtitles.txt`;
  dlSubSrt.href = result.sub_srt_url || `/api/jobs/${state.currentJobId}/download/subtitles.srt`;
  [dlMd, dlJson, dlSubTxt, dlSubSrt].forEach((a) => {
    a.classList.remove('is-disabled');
    a.setAttribute('aria-disabled', 'false');
  });
}

export const lightbox = { zoom: 1, x: 0, y: 0, drag: null };

export function lbClampPan() {
  const stage = $('lbStage');
  const img = $('lbImage');
  const maxX = Math.max(0, (img.offsetWidth * lightbox.zoom - stage.clientWidth) / 2);
  const maxY = Math.max(0, (img.offsetHeight * lightbox.zoom - stage.clientHeight) / 2);
  lightbox.x = Math.max(-maxX, Math.min(maxX, lightbox.x));
  lightbox.y = Math.max(-maxY, Math.min(maxY, lightbox.y));
}

export function lbApply() {
  lbClampPan();
  $('lbImage').style.transform = `translate(${lightbox.x}px, ${lightbox.y}px) scale(${lightbox.zoom})`;
  $('lbReset').textContent = Math.round(lightbox.zoom * 100) + '%';
  $('lbStage').classList.toggle('is-zoomed', lightbox.zoom > 1);
  $('lbZoomIn').disabled = lightbox.zoom >= 4;
  $('lbZoomOut').disabled = lightbox.zoom <= 1;
}

export function lbSetZoom(next, cx = 0, cy = 0) {
  const z = Math.max(1, Math.min(4, Number(next.toFixed(2))));
  const ratio = z / lightbox.zoom;
  lightbox.x = cx - (cx - lightbox.x) * ratio;
  lightbox.y = cy - (cy - lightbox.y) * ratio;
  lightbox.zoom = z;
  if (z === 1) { lightbox.x = 0; lightbox.y = 0; }
  lbApply();
}

export function lbSync() {
  const frame = review.frames[review.index];
  if (!frame) return;
  const time = clockLabel(review.times[review.index]);
  $('lbImage').src = frame.frame_url;
  $('lbImage').alt = '关键帧 ' + (review.index + 1) + '，' + time;
  $('lbTime').textContent = time;
  $('lbPos').textContent = '#' + (review.index + 1) + ' / ' + review.frames.length;
  const cue = review.active ? Number(review.active.dataset.cue) : -1;
  const text = (cue >= 0 && review.captions[cue] ? String(review.captions[cue].text || '') : '') ||
    String(frame.subtitle_text || '') || String(frame.visual_desc || '');
  $('lbCaption').textContent = text.trim().slice(0, 120);
  $('lbPrev').disabled = review.index <= 0;
  $('lbNext').disabled = review.index >= review.frames.length - 1;
  lightbox.zoom = 1;
  lightbox.x = 0;
  lightbox.y = 0;
  lbApply();
}

export function lbStep(delta) {
  const next = review.index + delta;
  if (next < 0 || next >= review.frames.length) return;
  showFrame(next);
  lbSync();
}

export function openLightbox() {
  const dlg = $('lightbox');
  if ($('frameImage').hidden || review.index < 0 || dlg.open) return;
  lbSync();
  dlg.showModal();
}

export function bindLightbox() {
  const dlg = $('lightbox');
  const stage = $('lbStage');
  const img = $('frameImage');
  img.tabIndex = 0;
  img.setAttribute('role', 'button');
  img.title = '点击放大查看';
  img.addEventListener('click', openLightbox);
  $('expandFrame').addEventListener('click', openLightbox);
  img.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' || e.key === ' ') {
      e.preventDefault();
      openLightbox();
    }
  });
  $('lbClose').addEventListener('click', () => dlg.close());
  dlg.addEventListener('click', (e) => { if (e.target === dlg) dlg.close(); });
  $('lbPrev').addEventListener('click', () => lbStep(-1));
  $('lbNext').addEventListener('click', () => lbStep(1));
  $('lbZoomIn').addEventListener('click', () => lbSetZoom(lightbox.zoom + 0.5));
  $('lbZoomOut').addEventListener('click', () => lbSetZoom(lightbox.zoom - 0.5));
  $('lbReset').addEventListener('click', () => lbSetZoom(1));
  stage.addEventListener('wheel', (e) => {
    e.preventDefault();
    const r = stage.getBoundingClientRect();
    const cx = e.clientX - r.left - r.width / 2;
    const cy = e.clientY - r.top - r.height / 2;
    lbSetZoom(lightbox.zoom * (e.deltaY < 0 ? 1.2 : 1 / 1.2), cx, cy);
  }, { passive: false });
  stage.addEventListener('dblclick', (e) => {
    const r = stage.getBoundingClientRect();
    lbSetZoom(lightbox.zoom > 1 ? 1 : 2, e.clientX - r.left - r.width / 2, e.clientY - r.top - r.height / 2);
  });
  stage.addEventListener('pointerdown', (e) => {
    if (lightbox.zoom <= 1 || e.button !== 0) return;
    lightbox.drag = { id: e.pointerId, sx: e.clientX, sy: e.clientY, ox: lightbox.x, oy: lightbox.y };
    stage.setPointerCapture(e.pointerId);
    stage.classList.add('is-dragging');
  });
  stage.addEventListener('pointermove', (e) => {
    const d = lightbox.drag;
    if (!d || d.id !== e.pointerId) return;
    lightbox.x = d.ox + e.clientX - d.sx;
    lightbox.y = d.oy + e.clientY - d.sy;
    lbApply();
  });
  for (const type of ['pointerup', 'pointercancel', 'lostpointercapture']) {
    stage.addEventListener(type, (e) => {
      if (lightbox.drag && lightbox.drag.id === e.pointerId) {
        lightbox.drag = null;
        stage.classList.remove('is-dragging');
      }
    });
  }
  dlg.addEventListener('keydown', (e) => {
    if (e.key === 'ArrowLeft' || e.key === 'ArrowRight') {
      e.preventDefault();
      e.stopPropagation();
      lbStep(e.key === 'ArrowLeft' ? -1 : 1);
    } else if (e.key === '+' || e.key === '=') {
      lbSetZoom(lightbox.zoom + 0.5);
    } else if (e.key === '-') {
      lbSetZoom(lightbox.zoom - 0.5);
    } else if (e.key === '0') {
      lbSetZoom(1);
    }
  });
  dlg.addEventListener('close', () => {
    lightbox.drag = null;
    $('lbImage').removeAttribute('src');
    if (document.activeElement === document.body && !img.hidden) img.focus({ preventScroll: true });
  });
}
