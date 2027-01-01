import { APPEARANCE_FIELDS, PARAM_SPECS, PREFS_STORAGE_KEY } from './config.js';
import { $, finishStatus, setChoice, state, syncExportModeUI } from './state.js';

export function savePreferences() {
  try {
    const prefs = {
      scheme: document.documentElement.getAttribute('data-page-scheme') || 'dark',
      texture: document.documentElement.getAttribute('data-capsule-theme') || 'proglow',
      bgStyle: document.documentElement.dataset.bgStyle || 'mesh',
      glow: document.documentElement.getAttribute('data-glow-color') || 'blue',
      pressStyle: document.documentElement.dataset.pressStyle,
      progressShine: $('progressShineToggle').checked,
      statusMotion: document.documentElement.dataset.statusMotion,
      pullMode: document.documentElement.dataset.pullMode,
      quality: state.quality,
      biliCdn: state.biliCdn,
      preset: state.preset,
      params: { ...state.params },
      ocrDevice: $('ocrDevice').value,
      useCls: $('ocrCls').checked,
      ocrEnabled: $('ocrToggle') ? $('ocrToggle').checked : true,
      autoCleanup: $('autoCleanupToggle') ? $('autoCleanupToggle').checked : true,
      subtitlePriority: state.subtitlePriority,
      dedupRolling: $('dedupRollingToggle') ? $('dedupRollingToggle').checked : true,
      removeWatermarks: $('removeWatermarkToggle') ? $('removeWatermarkToggle').checked : true,
      cornerPixelMask: $('cornerPixelMaskToggle') ? $('cornerPixelMaskToggle').checked : true,
      exportMode: state.exportMode,
      fetchComments: $('fetchCommentsToggle') ? $('fetchCommentsToggle').checked : true,
      commentSort: state.commentSort,
      aiFilterDefault: $('aiFilterDefaultToggle') ? $('aiFilterDefaultToggle').checked : false,
      vlmSource: state.vlmSource,
      vlmMode: state.vlmMode,
      vlmNoThink: $('vlmNoThinkToggle') ? $('vlmNoThinkToggle').checked : true,
      browser: state.browser,
      cueGroup: $('cueGroup') ? $('cueGroup').value : '1',
    };
    localStorage.setItem(PREFS_STORAGE_KEY, JSON.stringify(prefs));
  } catch (_) {
    // ignore storage errors
  }
}

export function loadPreferences() {
  try {
    const raw = localStorage.getItem(PREFS_STORAGE_KEY);
    if (!raw) return;
    const p = JSON.parse(raw);
    if (!p || typeof p !== 'object') return;
    if (['480p', '720p', '1080p', 'best'].includes(p.quality)) {
      state.quality = p.quality;
      document.querySelectorAll('[data-quality]').forEach((b) => setChoice(b, b.dataset.quality === p.quality));
    }
    if (['overseas', 'cn', 'native'].includes(p.biliCdn)) {
      state.biliCdn = p.biliCdn;
      document.querySelectorAll('[data-bili-cdn]').forEach((b) => setChoice(b, b.dataset.biliCdn === p.biliCdn));
      if ($('biliThreadsWrap')) $('biliThreadsWrap').hidden = p.biliCdn === 'native';
    }
    if (p.preset === 'custom') state.preset = 'custom';
    if (p.params && typeof p.params === 'object') {
      const legacyRaw = p.params.glowStrength;
      const legacyGlow = legacyRaw === undefined || legacyRaw === null || legacyRaw === '' ? NaN : Number(legacyRaw);
      for (const [k, spec] of Object.entries(PARAM_SPECS)) {
        const raw = p.params[k];
        let val = raw === undefined || raw === null || raw === '' ? NaN : Number(raw);
        if ((k === 'glowStrengthLight' || k === 'glowStrengthDark') && !Number.isFinite(val) && Number.isFinite(legacyGlow)) val = legacyGlow;
        if (Number.isFinite(val)) {
          state.params[k] = Number(Math.max(spec.min, Math.min(spec.max, val)).toFixed(spec.decimals));
        }
      }
    }
    if (['auto', 'gpu', 'cpu'].includes(p.ocrDevice)) $('ocrDevice').value = p.ocrDevice;
    $('ocrCls').checked = p.useCls === true;
    if (typeof p.ocrEnabled === 'boolean' && $('ocrToggle')) {
      $('ocrToggle').checked = p.ocrEnabled;
      if ($('ocrFields')) $('ocrFields').hidden = !p.ocrEnabled;
    }
    if (typeof p.autoCleanup === 'boolean' && $('autoCleanupToggle')) {
      $('autoCleanupToggle').checked = p.autoCleanup;
    }
    if (p.subtitlePriority === 'hard_first' || p.subtitlePriority === 'soft_first') {
      state.subtitlePriority = p.subtitlePriority;
      document.querySelectorAll('[data-sub-priority]').forEach((b) => setChoice(b, b.dataset.subPriority === p.subtitlePriority));
    }
    if (typeof p.dedupRolling === 'boolean' && $('dedupRollingToggle')) $('dedupRollingToggle').checked = p.dedupRolling;
    if (typeof p.removeWatermarks === 'boolean' && $('removeWatermarkToggle')) $('removeWatermarkToggle').checked = p.removeWatermarks;
    if (typeof p.cornerPixelMask === 'boolean' && $('cornerPixelMaskToggle')) $('cornerPixelMaskToggle').checked = p.cornerPixelMask;
    if (p.exportMode === 'compact' || p.exportMode === 'full') {
      state.exportMode = p.exportMode;
      syncExportModeUI(p.exportMode);
    }
    if (typeof p.fetchComments === 'boolean' && $('fetchCommentsToggle')) {
      $('fetchCommentsToggle').checked = p.fetchComments;
      if ($('commentOptions')) $('commentOptions').hidden = !p.fetchComments;
    }
    if (['hot', 'replies', 'likes'].includes(p.commentSort)) {
      state.commentSort = p.commentSort;
      document.querySelectorAll('[data-comment-sort]').forEach((b) => setChoice(b, b.dataset.commentSort === p.commentSort));
    }
    if (typeof p.aiFilterDefault === 'boolean') {
      if ($('aiFilterDefaultToggle')) $('aiFilterDefaultToggle').checked = p.aiFilterDefault;
      if ($('aiFilterOnRefetch')) $('aiFilterOnRefetch').checked = p.aiFilterDefault;
    }
    if (p.vlmMode === 'standard' || p.vlmMode === 'accessible_ad') {
      state.vlmMode = p.vlmMode;
      document.querySelectorAll('[data-vlm-mode]').forEach((b) => setChoice(b, b.dataset.vlmMode === p.vlmMode));
    }
    if (typeof p.vlmNoThink === 'boolean' && $('vlmNoThinkToggle')) $('vlmNoThinkToggle').checked = p.vlmNoThink;
    if (['pool', 'manual', 'off'].includes(p.vlmSource)) {
      state.vlmSource = p.vlmSource;
      state.vlmSourceTouched = true;
    }
    if (['chrome', 'edge', 'firefox', 'opera', 'brave'].includes(p.browser)) {
      state.browser = p.browser;
      document.querySelectorAll('[data-browser]').forEach((b) => setChoice(b, b.dataset.browser === p.browser));
    }
    if (['1', '3', '5', '10'].includes(String(p.cueGroup)) && $('cueGroup')) {
      $('cueGroup').value = String(p.cueGroup);
    }
  } catch (_) {
    // ignore corrupted storage
  }
}

export function syncAppearanceControls(reset = false) {
  const root = document.documentElement;
  for (const [choice, attr, defaultValue] of APPEARANCE_FIELDS) {
    if (reset) root.setAttribute(attr, defaultValue);
    document.querySelectorAll('[' + choice + ']').forEach((btn) => {
      setChoice(btn, btn.getAttribute(choice) === root.getAttribute(attr));
    });
  }
  if (reset) root.dataset.progressShine = 'on';
  $('progressShineToggle').checked = root.dataset.progressShine === 'on';
}

export function previewPressChoice(btn) {
  if (window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches) return;
  clearTimeout(btn._pressPreviewTimer);
  requestAnimationFrame(() => {
    btn.classList.add('is-pressed');
    btn._pressPreviewTimer = setTimeout(() => btn.classList.remove('is-pressed'), 320);
  });
}

export let prismSweepTimer;

export let ambientGhostTimer;

export function triggerPrismSweep() {
  if (window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches) return;
  const root = document.documentElement;
  root.classList.remove('vie-prism-sweep');
  void root.offsetWidth;
  root.classList.add('vie-prism-sweep');
  clearTimeout(prismSweepTimer);
  prismSweepTimer = setTimeout(() => root.classList.remove('vie-prism-sweep'), 320);
}

export function crossfadeAmbient(change) {
  const ambient = document.querySelector('.vie-ambient');
  const reduced = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  if (!ambient || reduced) { change(); return; }
  const base = getComputedStyle(ambient);
  const streak = getComputedStyle(ambient, '::before');
  let ghost = null;
  if (parseFloat(base.opacity) > 0.01 && (base.backgroundImage !== 'none' || base.backgroundColor !== 'rgba(0, 0, 0, 0)')) {
    document.querySelectorAll('.vie-ambient-ghost').forEach((node) => node.remove());
    ghost = document.createElement('div');
    ghost.className = 'vie-ambient-ghost';
    ghost.setAttribute('aria-hidden', 'true');
    ghost.style.backgroundColor = base.backgroundColor;
    ghost.style.backgroundImage = base.backgroundImage;
    ghost.style.opacity = base.opacity;
    if (streak.display !== 'none' && streak.backgroundImage !== 'none') {
      const layer = document.createElement('span');
      layer.style.mixBlendMode = streak.mixBlendMode;
      layer.style.opacity = streak.opacity;
      layer.style.backgroundImage = streak.backgroundImage;
      ghost.append(layer);
    }
    ambient.after(ghost);
  }
  change();
  if (ghost) {
    requestAnimationFrame(() => ghost.classList.add('is-leaving'));
    clearTimeout(ambientGhostTimer);
    ambientGhostTimer = setTimeout(() => ghost.remove(), 300);
  }
}

export function bindThemeControls() {
  const root = document.documentElement;
  syncAppearanceControls();
  const ambientAttrs = new Set(['data-page-scheme', 'data-capsule-theme', 'data-bg-style', 'data-glow-color']);
  for (const [choice, attr] of APPEARANCE_FIELDS) {
    document.querySelectorAll('[' + choice + ']').forEach((btn) => {
      btn.addEventListener('click', () => {
        const next = btn.getAttribute(choice);
        if (root.getAttribute(attr) !== next) {
          if (ambientAttrs.has(attr)) {
            crossfadeAmbient(() => root.setAttribute(attr, next));
            triggerPrismSweep();
          } else {
            root.setAttribute(attr, next);
          }
        }
        syncAppearanceControls();
        if (root.dataset.statusMotion === 'instant') finishStatus();
        savePreferences();
        if (choice === 'data-press-choice') previewPressChoice(btn);
      });
    });
  }
  $('progressShineToggle').addEventListener('change', (event) => {
    root.dataset.progressShine = event.target.checked ? 'on' : 'off';
    savePreferences();
  });
}
