import { DEFAULT_PARAMS, PARAM_SPECS } from './config.js';
import { $, SVG_NS, clearEntering, detectPreset, markEntering, renderLogBox, renderParams, renderPresetUI, setChoice, state, syncExportModeUI } from './state.js';
import { savePreferences, syncAppearanceControls } from './theme-manager.js';
import { highlightCaption, review } from './review-player.js';

export function initSegmentedIndicators() {
  const segs = [...document.querySelectorAll('.vie-seg-ctrl')];
  const visibleStates = new WeakMap();
  const sync = (seg) => {
    const ind = seg.querySelector(':scope > .vie-seg-indicator');
    const active = seg.querySelector(':scope > button.is-active');
    if (!ind) return;
    const previous = visibleStates.get(seg);
    const activeVisible = !!(active && seg.getClientRects().length && active.getClientRects().length);
    const width = activeVisible ? active.offsetWidth : 0;
    const height = activeVisible ? active.offsetHeight : 0;
    if (!active || !activeVisible || !width || !height) {
      ind.style.opacity = '0';
      visibleStates.set(seg, { visible: false, width: 0 });
      return;
    }
    const unsynced = !previous || !previous.visible || previous.width === 0 ||
      !ind.style.width || parseFloat(ind.style.width) === 0;
    ind.style.removeProperty('opacity');
    if (unsynced) ind.style.transition = 'none';
    ind.style.width = width + 'px';
    ind.style.height = height + 'px';
    ind.style.translate = active.offsetLeft + 'px ' + active.offsetTop + 'px';
    if (unsynced) {
      void ind.offsetWidth;
      requestAnimationFrame(() => ind.style.removeProperty('transition'));
    }
    visibleStates.set(seg, { visible: true, width });
  };
  const all = () => segs.forEach(sync);
  segs.forEach((seg) => {
    if (seg.querySelector(':scope > .vie-seg-indicator')) return;
    const ind = document.createElement('span');
    ind.className = 'vie-seg-indicator';
    ind.setAttribute('aria-hidden', 'true');
    ind.style.transition = 'none';
    seg.prepend(ind);
    seg.classList.add('has-seg-indicator');
    sync(seg);
  });
  if ('ResizeObserver' in window) {
    const ro = new ResizeObserver((entries) => entries.forEach((entry) => sync(entry.target)));
    segs.forEach((seg) => ro.observe(seg));
  }
  const mo = new MutationObserver(all);
  segs.forEach((seg) => mo.observe(seg, {
    subtree: true, childList: true, attributes: true, attributeFilter: ['class', 'aria-selected', 'aria-pressed', 'hidden'],
  }));
  window.addEventListener('resize', all, { passive: true });
  requestAnimationFrame(() => {
    all();
    requestAnimationFrame(() => {
      segs.forEach((seg) => {
        const ind = seg.querySelector(':scope > .vie-seg-indicator');
        if (ind) ind.style.removeProperty('transition');
        seg.classList.add('is-indicator-ready');
      });
    });
  });
}

export let lastPageScrollAt = 0;
document.addEventListener('scroll', () => { lastPageScrollAt = performance.now(); }, { capture: true, passive: true });

export const WHEEL_HOVER_MS = 300;

export const WHEEL_SCROLL_GUARD_MS = 260;

export const WHEEL_COOLDOWN_MS = 210;

export const WHEEL_ACTIVE_MS = 550;

export function clampWheelDelta(event) {
  const raw = Number(event.deltaY) || 0;
  if (!Number.isFinite(raw)) return 0;
  return event.deltaMode === 1 ? raw * 16 : event.deltaMode === 2 ? raw * 120 : raw;
}

export function bindWheelAdjust(el, onStep) {
  if (!el) return;
  let hoverStart = 0;
  let hovered = false;
  let ready = false;
  let readyTimer = 0;
  let nextAllowedAt = 0;
  let activeTimer = 0;
  const clearReady = () => {
    ready = false;
    clearTimeout(readyTimer);
    readyTimer = 0;
    el.classList.remove('is-wheel-ready');
  };
  const armReady = () => {
    readyTimer = 0;
    if (!hovered) return;
    const now = performance.now();
    const wait = Math.max(WHEEL_HOVER_MS - (now - hoverStart), WHEEL_SCROLL_GUARD_MS - (now - lastPageScrollAt));
    if (wait > 0) {
      readyTimer = setTimeout(armReady, wait + 4);
      return;
    }
    ready = true;
    el.classList.add('is-wheel-ready');
  };
  el.addEventListener('mouseenter', () => {
    hovered = true;
    hoverStart = performance.now();
    clearReady();
    readyTimer = setTimeout(armReady, WHEEL_HOVER_MS);
  });
  el.addEventListener('mouseleave', () => {
    hovered = false;
    hoverStart = 0;
    clearReady();
    el.classList.remove('is-wheel-active');
    clearTimeout(activeTimer);
  });
  el.addEventListener('wheel', (event) => {
    if (!ready) return;
    if (event.ctrlKey || event.metaKey) return;
    const dx = Number(event.deltaX) || 0;
    const rawDy = Number(event.deltaY) || 0;
    if (Math.abs(dx) > Math.abs(rawDy) && Math.abs(dx) >= 8) return;
    event.preventDefault();
    event.stopPropagation();
    const dy = clampWheelDelta(event);
    const now = performance.now();
    if (now < nextAllowedAt || Math.abs(dy) < 4) return;
    if (!onStep(dy < 0 ? 1 : -1)) return;
    nextAllowedAt = performance.now() + WHEEL_COOLDOWN_MS;
    el.classList.add('is-wheel-active');
    clearTimeout(activeTimer);
    activeTimer = setTimeout(() => el.classList.remove('is-wheel-active'), WHEEL_ACTIVE_MS);
  }, { passive: false });
}

export function wheelHintIcon(extraClass) {
  const tpl = $('stepWheelIcon');
  if (!tpl) return null;
  const icon = tpl.content.firstElementChild.cloneNode(true);
  if (extraClass) {
    icon.classList.remove('vie-step-wheel');
    icon.classList.add(extraClass);
  }
  return icon;
}

export function wheelNext(list, current, direction) {
  const index = Math.max(0, list.indexOf(current));
  return list[(index + (direction > 0 ? 1 : list.length - 1)) % list.length];
}

export function bindSteppers() {
  document.querySelectorAll('.vie-seg-ctrl button, .vie-browser-btn').forEach(button => {
    setChoice(button, button.classList.contains('is-active'));
  });
  const wheelIcon = $('stepWheelIcon').content;
  document.querySelectorAll('.vie-stepper').forEach((wrap) => {
    const key = wrap.dataset.param;
    const spec = PARAM_SPECS[key];
    if (!spec) return;
    wrap.append(wheelIcon.cloneNode(true));
    const step = (direction) => {
      const next = state.params[key] + direction * spec.step;
      const clamped = Math.max(spec.min, Math.min(spec.max, next));
      const value = Number(clamped.toFixed(spec.decimals));
      if (state.params[key] === value) return false;
      state.params[key] = value;
      renderParams();
      const outEl = $(spec.el);
      if (outEl) {
        outEl.classList.remove('is-stepped');
        void outEl.offsetWidth;
        outEl.classList.add('is-stepped');
        clearTimeout(outEl._stepBounceTimer);
        outEl._stepBounceTimer = setTimeout(() => outEl.classList.remove('is-stepped'), 260);
      }
      if (['fps', 'diff', 'blur', 'batchSize'].includes(key)) renderPresetUI(detectPreset());
      savePreferences();
      return true;
    };
    wrap.querySelectorAll('.vie-step-btn').forEach((btn) => {
      btn.addEventListener('click', () => step(Number(btn.dataset.dir)));
    });
    bindWheelAdjust(wrap, (direction) => step(direction));
  });

  $('resetParamsBtn').addEventListener('click', () => {
    $('qualityInlineTip').hidden = true;
    state.params = { ...DEFAULT_PARAMS };
    syncAppearanceControls(true);
    state.quality = '720p';
    state.biliCdn = 'overseas';
    state.subtitlePriority = 'hard_first';
    state.exportMode = 'compact';
    state.commentSort = 'hot';
    state.vlmMode = 'standard';
    document.querySelectorAll('[data-quality]').forEach((b) => setChoice(b, b.dataset.quality === '720p'));
    document.querySelectorAll('[data-bili-cdn]').forEach((b) => setChoice(b, b.dataset.biliCdn === 'overseas'));
    if ($('biliThreadsWrap')) $('biliThreadsWrap').hidden = false;
    document.querySelectorAll('[data-sub-priority]').forEach((b) => setChoice(b, b.dataset.subPriority === 'hard_first'));
    document.querySelectorAll('[data-comment-sort]').forEach((b) => setChoice(b, b.dataset.commentSort === 'hot'));
    document.querySelectorAll('[data-vlm-mode]').forEach((b) => setChoice(b, b.dataset.vlmMode === 'standard'));
    if ($('ocrToggle')) $('ocrToggle').checked = true;
    if ($('ocrFields')) $('ocrFields').hidden = false;
    $('ocrDevice').value = 'auto';
    $('ocrCls').checked = false;
    if ($('autoCleanupToggle')) $('autoCleanupToggle').checked = true;
    if ($('dedupRollingToggle')) $('dedupRollingToggle').checked = true;
    if ($('removeWatermarkToggle')) $('removeWatermarkToggle').checked = true;
    if ($('cornerPixelMaskToggle')) $('cornerPixelMaskToggle').checked = true;
    if ($('fetchCommentsToggle')) $('fetchCommentsToggle').checked = true;
    if ($('commentOptions')) $('commentOptions').hidden = false;
    if ($('aiFilterDefaultToggle')) $('aiFilterDefaultToggle').checked = false;
    if ($('aiFilterOnRefetch')) $('aiFilterOnRefetch').checked = false;
    if ($('vlmNoThinkToggle')) $('vlmNoThinkToggle').checked = true;
    syncExportModeUI('compact');
    renderParams();
    renderPresetUI('balanced');
    savePreferences();
  });
}

export function bindTabs() {
  const tabBtns = document.querySelectorAll('[data-tab]');
  tabBtns.forEach(btn => {
    const id = btn.dataset.tab;
    const panel = $('tab' + id[0].toUpperCase() + id.slice(1));
    btn.id = id + 'Tab';
    btn.setAttribute('aria-controls',panel.id);
    panel.setAttribute('role','tabpanel');
    panel.setAttribute('aria-labelledby',btn.id);
    btn.addEventListener('click', () => {
      const target = btn.dataset.tab;
      tabBtns.forEach((b) => {
        const active = b === btn;
        setChoice(b, active);

      });
      $('tabFrames').hidden = target !== 'frames';
      if (target === 'frames' && review.active) highlightCaption(Number(review.active.dataset.cue));
      $('tabComments').hidden = target !== 'comments';
      $('tabMarkdown').hidden = target !== 'markdown';
    });
  });
}

export function bindDisclosureHover(container) {
  let openTimer = 0;
  let closeTimer = 0;
  const cancelClose = () => {
    if (!closeTimer) return;
    clearTimeout(closeTimer);
    closeTimer = 0;
  };
  container.addEventListener('mouseenter', () => {
    clearTimeout(openTimer);
    cancelClose();
    openTimer = setTimeout(() => container.classList.add('is-pull-hover'), 300);
  });
  container.addEventListener('mouseleave', () => {
    clearTimeout(openTimer);
    cancelClose();
    closeTimer = setTimeout(() => {
      closeTimer = 0;
      container.classList.remove('is-pull-hover');
    }, 200);
  });
}

export function bindLogs() {
  const strip = document.querySelector('.vie-progress-strip');
  const btn = $('toggleLogsBtn');
  const box = $('logBox');
  bindDisclosureHover(strip);
  function toggleLogs() {
    const expanded = box.inert;
    if (!expanded && box.contains(document.activeElement)) btn.focus({ preventScroll: true });
    box.inert = !expanded;
    strip.classList.toggle('is-log-open', expanded);
    btn.setAttribute('aria-expanded', String(expanded));
    btn.textContent = expanded ? '点击收起详细日志' : '点击展开详细日志';
    if (expanded) renderLogBox();
  }
  strip.addEventListener('click', (event) => {
    if (event.target.closest?.('#logBox')) return;
    toggleLogs();
  });
  strip.addEventListener('keydown', (event) => {
    if (event.key === 'Escape' && !box.inert) {
      event.preventDefault();
      toggleLogs();
    }
  });
}

export function bindPressFeedback() {
  const root = document.documentElement;
  const keyboardKeys = ['ArrowUp', 'ArrowDown', 'ArrowLeft', 'ArrowRight', 'Home', 'End'];
  document.addEventListener('keydown', (event) => {
    const editable = event.target.isContentEditable ||
      event.target.matches?.('textarea,input:not([type=checkbox],[type=radio],[type=range],[type=file],[type=button])');
    if (event.key === 'Tab' || (!editable && keyboardKeys.includes(event.key))) root.dataset.kbdNav = '1';
  }, true);
  const pressed = new Map();
  function release(id) {
    pressed.get(id)?.classList.remove('is-pressed');
    pressed.delete(id);
  }
  document.addEventListener('pointerdown', e => {
    delete root.dataset.kbdNav;
    if (e.pointerType === 'mouse') return;
    const btn = e.target.closest('button,a.vie-soft-btn,[role=button],summary,.vie-switch,.vie-dropzone');
    if (!btn || btn.matches(':disabled,.is-disabled,[aria-disabled=true],:has(input:disabled)')) return;
    pressed.set(e.pointerId,btn);
    btn.classList.add('is-pressed');
  }, true);
  for (const type of ['pointerup','pointercancel','lostpointercapture']) {
    document.addEventListener(type, e => release(e.pointerId), true);
  }
  window.addEventListener('blur', () => pressed.forEach((v,id) => release(id)));
}

export let openDropdown = null;

export function closeOpenDropdown(restoreFocus = false) {
  if (!openDropdown) return;
  const { btn, menu } = openDropdown;
  openDropdown = null;
  clearEntering(menu);
  menu.classList.remove('is-open');
  try { if (menu.matches(':popover-open')) menu.hidePopover(); } catch (_) { /* 无 popover 支持时忽略 */ }
  btn.setAttribute('aria-expanded', 'false');
  if (restoreFocus) btn.focus({ preventScroll: true });
}

export function buildDropdown(host, items, label, initial) {
  host.classList.add('vie-dd');
  host.options = items;
  let cur = items.find((o) => o.value === String(initial)) || items[0] || null;
  const btn = document.createElement('button');
  btn.type = 'button';
  btn.className = 'vie-dd-btn';
  btn.setAttribute('aria-haspopup', 'listbox');
  btn.setAttribute('aria-expanded', 'false');
  if (label) btn.setAttribute('aria-label', label);
  const txt = document.createElement('span');
  txt.className = 'vie-dd-text';
  const prefix = host.dataset.prefix || '';
  txt.textContent = cur ? prefix + cur.label : '';
  const chev = document.createElementNS(SVG_NS, 'svg');
  chev.setAttribute('class', 'vie-ico vie-dd-chev');
  chev.setAttribute('data-icon', 'chevron');
  chev.setAttribute('viewBox', '0 0 24 24');
  chev.setAttribute('width', '14');
  chev.setAttribute('height', '14');
  chev.setAttribute('fill', 'none');
  chev.setAttribute('stroke', 'currentColor');
  chev.setAttribute('stroke-width', '2.1');
  chev.setAttribute('stroke-linecap', 'round');
  chev.setAttribute('stroke-linejoin', 'round');
  chev.setAttribute('aria-hidden', 'true');
  const chevPath = document.createElementNS(SVG_NS, 'path');
  chevPath.setAttribute('d', 'M6 9l6 6 6-6');
  chev.append(chevPath);
  btn.append(txt, chev);
  const menu = document.createElement('div');
  menu.className = 'vie-dd-menu';
  menu.setAttribute('role', 'listbox');
  if (label) menu.setAttribute('aria-label', label);
  if (typeof menu.showPopover === 'function') menu.setAttribute('popover', 'manual');
  host.replaceChildren(btn, menu);

  Object.defineProperty(host, 'value', {
    configurable: true,
    get: () => (cur ? cur.value : ''),
    set: (v) => {
      const o = items.find((x) => x.value === String(v));
      if (!o) return;
      cur = o;
      txt.textContent = prefix + o.label;
    },
  });
  Object.defineProperty(host, 'selectedOptions', { configurable: true, get: () => (cur ? [cur] : []) });

  const optionButtons = () => [...menu.querySelectorAll('.vie-dd-opt:not(:disabled)')];
  function choose(o) {
    const changed = !cur || cur.value !== o.value;
    cur = o;
    txt.textContent = prefix + o.label;
    closeOpenDropdown(true);
    if (changed) host.dispatchEvent(new Event('change', { bubbles: true }));
  }
  function render() {
    const frag = document.createDocumentFragment();
    for (const o of items) {
      const b = document.createElement('button');
      b.type = 'button';
      b.className = 'vie-dd-opt';
      b.setAttribute('role', 'option');
      b.tabIndex = -1;
      b.disabled = Boolean(o.disabled);
      const selected = cur && cur.value === o.value;
      b.setAttribute('aria-selected', String(Boolean(selected)));
      b.textContent = o.label;
      b.addEventListener('click', () => choose(o));
      frag.append(b);
    }
    menu.replaceChildren(frag);
  }
  function position() {
    const r = btn.getBoundingClientRect();
    menu.style.minWidth = Math.max(96, Math.round(r.width)) + 'px';
    menu.style.left = '0px';
    menu.style.top = '0px';
    const mh = Math.min(menu.scrollHeight, 260);
    const below = window.innerHeight - r.bottom;
    const top = below >= mh + 12 || below >= r.top ? r.bottom + 6 : r.top - mh - 6;
    const mw = menu.offsetWidth;
    const left = Math.max(8, Math.min(window.innerWidth - mw - 8, r.left));
    menu.style.top = Math.max(8, Math.round(top)) + 'px';
    menu.style.left = Math.round(left) + 'px';
  }
  function open() {
    if (openDropdown && openDropdown.menu !== menu) closeOpenDropdown();
    render();
    markEntering(menu);
    menu.classList.add('is-open');
    try { if (menu.hasAttribute('popover')) menu.showPopover(); } catch (_) { /* 已打开 */ }
    position();
    openDropdown = { btn, menu, position };
    btn.setAttribute('aria-expanded', 'true');
    (menu.querySelector('[aria-selected=true]:not(:disabled)') || optionButtons()[0])?.focus({ preventScroll: true });
  }
  btn.addEventListener('click', () => {
    if (openDropdown && openDropdown.menu === menu) closeOpenDropdown(true);
    else open();
  });
  btn.addEventListener('keydown', (e) => {
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault();
      open();
    }
  });
  menu.addEventListener('keydown', (e) => {
    const opts = optionButtons();
    const at = opts.indexOf(document.activeElement);
    if (e.key === 'Escape') {
      e.preventDefault();
      e.stopPropagation();
      closeOpenDropdown(true);
    } else if (e.key === 'ArrowDown') {
      e.preventDefault();
      opts[Math.min(opts.length - 1, at + 1)]?.focus();
    } else if (e.key === 'ArrowUp') {
      e.preventDefault();
      opts[Math.max(0, at - 1)]?.focus();
    } else if (e.key === 'Home') {
      e.preventDefault();
      opts[0]?.focus();
    } else if (e.key === 'End') {
      e.preventDefault();
      opts.at(-1)?.focus();
    } else if (e.key === 'Tab') {
      closeOpenDropdown();
    }
  });
  return host;
}

export function enhanceDropdowns() {
  document.querySelectorAll('[data-options]').forEach((host) => {
    const items = host.dataset.options.split(',').map((s) => {
      const i = s.indexOf(':');
      return { value: s.slice(0, i), label: s.slice(i + 1), disabled: false };
    });
    buildDropdown(host, items, host.dataset.label || '', host.dataset.value);
  });
  document.addEventListener('pointerdown', (e) => {
    if (openDropdown && !openDropdown.menu.contains(e.target) && !openDropdown.btn.contains(e.target)) closeOpenDropdown();
  }, true);
  window.addEventListener('resize', () => closeOpenDropdown());
  window.addEventListener('scroll', (e) => {
    if (openDropdown && !openDropdown.menu.contains(e.target)) openDropdown.position();
  }, true);
}

/* 原生 dialog 灯箱：1×–4× 滚轮/按钮缩放、拖拽平移、左右切帧。 */
