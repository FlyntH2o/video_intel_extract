import { DEFAULT_PARAMS, PARAM_SPECS, PRESETS } from './config.js';

export const state = {
  inputMode: 'url',
  quality: '720p',
  biliCdn: 'overseas',
  preset: 'balanced',
  vlmMode: 'standard',
  vlmSource: 'off',
  vlmSourceTouched: false,
  subtitlePriority: 'hard_first',
  exportMode: 'compact',
  commentSort: 'hot',
  commentFilter: 'all',
  subSource: 'soft',
  subVersion: 'raw',
  subView: 'timestamp',
  browser: 'chrome',
  params: { ...DEFAULT_PARAMS },
  videoFile: null,
  subFile: null,
  pollTimer: null,
  elapsedTimer: null,
  startedAtMs: 0,
  currentJobId: '',
  currentResult: null,
  currentMarkdown: '',
  preservedJobId: '',
  preservedUrl: '',
  activeReuseJobId: '',
  lastSubmittedUrl: '',
  poolEnabledCount: 0,
  poolVisionCount: 0,
  poolConfig: { global_thinking_mode: 'off', nodes: [], presets: [] },
};

export const $ = (id) => document.getElementById(id);

export const enterTimers = new WeakMap();

export function markEntering(el) {
  if (!el) return;
  el.classList.add('is-entering');
  clearTimeout(enterTimers.get(el));
  enterTimers.set(el, setTimeout(() => el.classList.remove('is-entering'), 260));
}

export function clearEntering(el) {
  if (!el) return;
  clearTimeout(enterTimers.get(el));
  el.classList.remove('is-entering');
}

export function setError(msg) {
  const el = $('errorBanner');
  if (!msg) {
    el.hidden = true;
    el.textContent = '';
    return;
  }
  el.textContent = msg;
  el.hidden = false;
}

export function syncExportModeUI(mode) {
  const m = mode === 'full' ? 'full' : 'compact';
  state.exportMode = m;
  document.querySelectorAll('[data-export-mode]').forEach((b) => setChoice(b, b.dataset.exportMode === m));
  document.querySelectorAll('[data-export-mode-pref]').forEach((b) => setChoice(b, b.dataset.exportModePref === m));
  if (state.currentResult) {
    const text = m === 'full'
      ? (state.currentResult.markdown_full || state.currentResult.markdown || '')
      : (state.currentResult.markdown_compact || state.currentResult.markdown || '');
    state.currentMarkdown = text;
    $('markdownPre').textContent = text || '无输出内容。';
    updateMarkdownStats(text);
    const dlMd = $('downloadMdBtn');
    if (state.currentJobId && dlMd) {
      dlMd.href = `/api/jobs/${state.currentJobId}/download/timeline_report.md?mode=${m}`;
    }
  }
}

export function updateMarkdownStats(text) {
  const len = String(text || '').length;
  const cntEl = $('mdCharCount');
  if (cntEl) cntEl.textContent = `${len.toLocaleString()} 字`;
  const hint = $('mdLongHint');
  if (hint) hint.hidden = len <= 15000;
}

export function setChoice(button, active) {
  button.classList.toggle('is-active', active);
  button.setAttribute(button.getAttribute('role') === 'tab' ? 'aria-selected' : 'aria-pressed', String(active));
}

export function renderParams() {
  for (const [key, spec] of Object.entries(PARAM_SPECS)) {
    const val = state.params[key];
    const output = $(spec.el);
    output.textContent = spec.decimals > 0 ? val.toFixed(spec.decimals) : String(Math.round(val));
    output.previousElementSibling.disabled = val <= spec.min;
    output.nextElementSibling.disabled = val >= spec.max;
  }
  const root = document.documentElement;
  root.style.setProperty('--vie-glass-blur', state.params.glassBlur + 'px');
  root.style.setProperty('--vie-glow-strength-light', state.params.glowStrengthLight / 100);
  root.style.setProperty('--vie-glow-strength-dark', state.params.glowStrengthDark / 100);
  root.style.setProperty('--vie-surface-shadow-depth', state.params.surfaceShadowDepth / 100);
  root.style.setProperty('--vie-shadow-depth', state.params.shadowDepth / 100);
  updateStatusPills();
}

export function setVlmSourceUI(src) {
  const next = ['pool', 'manual', 'off'].includes(src) ? src : 'off';
  state.vlmSource = next;
  document.querySelectorAll('[data-vlm-source]').forEach((b) => {
    setChoice(b, b.dataset.vlmSource === next);
  });
  const fields = $('vlmFields');
  const manualFields = $('vlmManualFields');
  if (fields) fields.hidden = next === 'off';
  if (manualFields) manualFields.hidden = next !== 'manual';
  updateStatusPills();
}

export function updateStatusPills() {
  const qMap = { '480p': '480p', '720p': '720p', '1080p': '1080p', best: '原画' };
  const pMap = { fast: '极速', balanced: '均衡', fine: '精细', custom: '自定义' };
  const pq = $('pillQualityText');
  if (pq) pq.textContent = qMap[state.quality] || state.quality;
  $('pillQuality')?.classList.toggle('is-on', state.quality === '1080p' || state.quality === 'best');

  const pp = $('pillPresetText');
  if (pp) pp.textContent = pMap[state.preset] || state.preset;
  $('pillPreset')?.classList.toggle('is-on', state.preset !== 'balanced');

  const ocrOn = $('ocrToggle') ? $('ocrToggle').checked : true;
  const po = $('pillOcrText');
  if (po) po.textContent = ocrOn ? `OCR 开 · ${Math.round(state.params.ocrThreads)} 线程` : 'OCR 关';
  $('pillOcr')?.classList.toggle('is-on', ocrOn);

  const cmtOn = $('fetchCommentsToggle') ? $('fetchCommentsToggle').checked : true;
  const pc = $('pillCommentsText');
  if (pc) pc.textContent = cmtOn ? '热评 开 · 主评 ' + Math.round(state.params.commentLimit) + ' 条' : '热评 关';
  $('pillComments')?.classList.toggle('is-on', cmtOn);

  const cookiesFile = $('cookiesFileInput') ? $('cookiesFileInput').value.trim() : '';
  const cookieOn = $('cookieToggle') ? $('cookieToggle').checked : false;
  const pa = $('pillAuthText');
  if (pa) {
    if (cookiesFile) pa.textContent = 'Cookies 已载入';
    else if (cookieOn) pa.textContent = `登录态 ${state.browser}`;
    else pa.textContent = '登录态 游客';
  }
  $('pillAuth')?.classList.toggle('is-on', Boolean(cookiesFile) || cookieOn);

  const poolCnt = Number(state.poolEnabledCount || 0);
  const poolTxt = $('pillPoolText');
  if (poolTxt) poolTxt.textContent = !connection.online ? 'API 池待连接' : `API 池 ${poolCnt} 可用`;
  document.documentElement.dataset.poolReady = String(connection.online && poolCnt > 0);
  $('poolCountBadge').textContent = connection.online ? String(poolCnt) : '–';
  $('pillPool')?.classList.toggle('is-on', connection.online && poolCnt > 0);

  const pv = $('pillVlmText');
  const vlmOn = (state.vlmSource === 'pool' && state.poolVisionCount > 0) || state.vlmSource === 'manual';
  if (pv) {
    if (state.vlmSource === 'pool') {
      pv.textContent = state.poolVisionCount > 0 ? `视觉池 开 (${state.poolVisionCount})` : '视觉池 无节点';
    } else if (state.vlmSource === 'manual') {
      pv.textContent = '视觉描述 本地';
    } else {
      pv.textContent = '视觉描述 关';
    }
  }
  $('pillVlm')?.classList.toggle('is-on', vlmOn);

  const warn = $('ocrVlmWarnBanner');
  if (warn) {
    warn.hidden = ocrOn || vlmOn;
  }
}

export function detectPreset() {
  for (const key of ['fast', 'balanced', 'fine']) {
    const p = PRESETS[key];
    if (
      state.params.fps === p.fps &&
      state.params.diff === p.diff &&
      state.params.blur === p.blur &&
      state.params.batchSize === p.batchSize
    ) {
      return key;
    }
  }
  return 'custom';
}

export function renderPresetUI(presetKey) {
  state.preset = presetKey;
  document.querySelectorAll('[data-preset]').forEach((b) => {
    const active = b.dataset.preset === presetKey;
    setChoice(b, active);

  });
  $('presetDescCard').textContent = (PRESETS[presetKey] || PRESETS.custom).desc;
  updateStatusPills();
}

export function cleanLogMessage(raw) {
  return String(raw || '').replace(/^\[\d+\/\d+\]\s*/, '');
}

// 状态条保留一行，日志正文只在打开时构建，不抢用户查看旧记录的滚动位置。

export let taskLogs = [], localLogs = [], latestStatus = '';
let localLogSeq = 0;

export function compareLogRows(a, b) {
  const am = Number.isFinite(a?.ts_ms) ? a.ts_ms : 0;
  const bm = Number.isFinite(b?.ts_ms) ? b.ts_ms : 0;
  if (am !== bm) return am - bm;
  const aServer = a?.seq !== null;
  const bServer = b?.seq !== null;
  if (aServer !== bServer) return aServer ? -1 : 1;
  if (aServer) return Number(a?.seq || 0) - Number(b?.seq || 0);
  return Number(a?.local_seq || 0) - Number(b?.local_seq || 0);
}

export function renderLogBox() {
  const box = $('logBox');
  if (box.inert) return;
  const follow = box.scrollHeight - box.scrollTop - box.clientHeight < 12;
  const lines = [...taskLogs, ...localLogs].sort(compareLogRows);
  if (!lines.length) {
    box.textContent = '暂无日志';
    return;
  }
  const frag = document.createDocumentFragment();
  for (const row of lines) {
    const line = document.createElement('div');
    line.className = 'vie-log-line';
    const ts = document.createElement('span');
    ts.className = 'vie-log-muted';
    ts.textContent = row.ts + ' · ';
    line.append(ts, cleanLogMessage(row.message));
    frag.append(line);
  }
  box.replaceChildren(frag);
  if (follow) box.scrollTop = box.scrollHeight;
}

export let statusFrame;

export const reducedStatusMotion = matchMedia('(prefers-reduced-motion: reduce)');

export function finishStatus() {
  cancelAnimationFrame(statusFrame);
  const line = $('logStatus');
  line.classList.remove('is-typing');
  if (latestStatus) line.textContent = latestStatus;
}

export function showStatus(text, direct = false) {
  if (latestStatus === text && !direct) return;
  latestStatus = text;
  $('logAnnouncement').textContent = text;
  if (direct || reducedStatusMotion.matches || document.documentElement.dataset.statusMotion === 'instant') {
    finishStatus();
  } else {
    cancelAnimationFrame(statusFrame);
    const line = $('logStatus');
    const chars = Array.from(text);
    const started = performance.now();
    const duration = Math.min(chars.length * 18, 360);
    line.textContent = '';
    line.classList.add('is-typing');
    const type = (now) => {
      if (now - started >= duration) {
        finishStatus();
        return;
      }
      const visible = chars.slice(0, Math.max(1, Math.floor(chars.length * (now - started) / duration))).join('');
      if (line.textContent !== visible) line.textContent = visible;
      statusFrame = requestAnimationFrame(type);
    };
    statusFrame = requestAnimationFrame(type);
  }
  renderLogBox();
}

export function appendLogs(logs) {
  if (!logs?.length) return;
  const prev = taskLogs.at(-1), last = logs.at(-1);
  const changed = !prev || prev.ts_ms !== last.ts_ms || prev.seq !== last.seq
    || prev.ts !== last.ts || prev.message !== last.message || taskLogs.length !== logs.length;
  taskLogs = logs;
  if (!changed) return;
  const text = cleanLogMessage(last.message);
  if (latestStatus === text) renderLogBox();
  else showStatus(text);
}

export function appendLocalLog(message) {
  const tsMs = Date.now();
  localLogSeq += 1;
  localLogs.push({ts: new Date(tsMs).toTimeString().slice(0,8), ts_ms: tsMs, local_seq: localLogSeq, seq: null, message});
  if (localLogs.length > 240) localLogs.shift();
  showStatus(message);
}

export function startElapsedTimer() {
  stopElapsedTimer();
  state.startedAtMs = Date.now();
  $('progressElapsed').textContent = '0.0s';
  state.elapsedTimer = setInterval(() => {
    const sec = (Date.now() - state.startedAtMs) / 1000;
    $('progressElapsed').textContent = `${sec.toFixed(1)}s`;
  }, 200);
}

export function stopElapsedTimer(finalSec) {
  if (state.elapsedTimer) {
    clearInterval(state.elapsedTimer);
    state.elapsedTimer = null;
  }
  if (typeof finalSec === 'number' && Number.isFinite(finalSec)) {
    $('progressElapsed').textContent = `总 ${finalSec.toFixed(1)}s`;
  }
}

export const pageVersion = $('versionBadge').textContent.trim();

export const tabs = typeof BroadcastChannel === 'function' ? new BroadcastChannel('vie-queue') : null;

export function syncUrlInputHeight() {
  const input = $('videoUrlInput');
  if (!input) return;
  if (window.CSS?.supports?.('field-sizing', 'content')) {
    input.style.removeProperty('height');
    return;
  }
  input.style.height = 'auto';
  input.style.height = Math.max(24, Math.min(112, input.scrollHeight)) + 'px';
}

export function updateUrlTools() {
  const input = $('videoUrlInput');
  const pane = $('inputPaneUrl');
  if (!input || !pane) return;
  const hasValue = input.value.trim().length > 0;
  const count = extractVideoLinks(input.value).length;
  const badge = $('urlCount');
  if (badge) { badge.textContent = `${count} 条链接`; badge.hidden = !hasValue; }
  if ($('copyVideo')) $('copyVideo').hidden = !hasValue;
  if ($('clearVideo')) $('clearVideo').hidden = !hasValue;
  pane.classList.toggle('has-value', hasValue);
  syncUrlInputHeight();
}

export function extractVideoLinks(raw) {
  const text = String(raw ?? '');
  const scheme = 'https?:\\/\\/';
  const host = '(?:www\\.|m\\.)?(?:bilibili\\.com|b23\\.tv|youtube\\.com|youtu\\.be)\\/';
  const mark = '(?:' + scheme + '|' + host + ')';
  const nextMark = '(?:' + scheme + '|(?<=[A-Za-z0-9])' + host + ')';
  const body = "[A-Za-z0-9\\-._~:/?#\\[\\]@!$&'()*+,;=%]";
  const urlRe = new RegExp(mark + body + '+?(?=' + nextMark + '|[^' + body.slice(1, -1) + ']|$)', 'gi');
  const bvRe = /(?<![0-9A-Za-z])BV[0-9A-Za-z]{10}(?![0-9A-Za-z])/gi;
  const trailing = /[.,;:!?，。！？；：、）】》"'\]}]+$/g;
  const tokens = [], spans = [];
  for (const match of text.matchAll(urlRe)) {
    const rawMatch = match[0];
    const start = match.index;
    spans.push([start, start + rawMatch.length]);
    let value = rawMatch.replace(trailing, '');
    if (!value) continue;
    if (!/^https?:\/\//i.test(value)) value = 'https://' + value.replace(/^\/+/, '');
    tokens.push({ at: start, value });
  }
  for (const match of text.matchAll(bvRe)) {
    const start = match.index, end = start + match[0].length;
    if (spans.some(([s, e]) => start >= s && end <= e)) continue;
    tokens.push({ at: start, value: 'BV' + match[0].slice(2) });
  }
  tokens.sort((a, b) => a.at - b.at);
  const seen = new Set();
  return tokens.reduce((out, token) => {
    if (!seen.has(token.value)) { seen.add(token.value); out.push(token.value); }
    return out;
  }, []);
}

export const SVG_NS = 'http://www.w3.org/2000/svg';

export const connection = { checking: false, heartbeat: null, failures: 0, poolReady: false, poolSynced: false, online: false };

export function resetLogs() { taskLogs = []; localLogs = []; localLogSeq = 0; }
