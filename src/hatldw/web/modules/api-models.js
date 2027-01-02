import { COOKIE_STORAGE_KEY, PRESETS, getAiSetupPrompt } from './config.js';
import { $, appendLocalLog, clearEntering, connection, markEntering, renderParams, renderPresetUI, setChoice, setError, setVlmSourceUI, state, tabs, updateStatusPills } from './state.js';
import { savePreferences } from './theme-manager.js';
import { closeSubMoreMenu, cueIsStarred, getActiveSubtitles, renderFrameRail, renderSubtitles, review, switchFrameNoteTab, toggleFrameNoteExpanded, updateFrameNoteExpandState } from './review-player.js';
import { renderComments } from './comments-tree.js';
import { bindDisclosureHover, bindWheelAdjust, buildDropdown, wheelHintIcon, wheelNext } from './controls-manager.js';

export function closeQuickPopover() {
  const pop = $('quickPopover');
  if (!pop) return;
  clearEntering(pop);
  pop.hidden = true;
  pop.replaceChildren();
  $('pillQuality')?.setAttribute('aria-expanded', 'false');
  $('pillPreset')?.setAttribute('aria-expanded', 'false');
}

export function openQuickPopover(anchor, kind) {
  const pop = $('quickPopover');
  if (!pop || !anchor) return;
  const wasOpen = !pop.hidden && pop.dataset.kind === kind;
  closeQuickPopover();
  if (wasOpen) return;

  pop.dataset.kind = kind;
  const items = kind === 'quality'
    ? [
        { val: '480p', label: '480p', hint: '极速' },
        { val: '720p', label: '720p', hint: '均衡' },
        { val: '1080p', label: '1080p', hint: isAuthUnlocked() ? '高清' : '需登录态' },
        { val: 'best', label: '原画', hint: isAuthUnlocked() ? '最高' : '需登录态' },
      ]
    : [
        { val: 'fast', label: '极速', hint: '0.5 fps' },
        { val: 'balanced', label: '均衡', hint: '1.0 fps' },
        { val: 'fine', label: '精细', hint: '2.0 fps' },
        { val: 'custom', label: '自定义', hint: '打开微调' },
      ];

  const current = kind === 'quality' ? state.quality : state.preset;
  const nodes = items.map((it) => {
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = it.val === current ? 'vie-pop-opt is-active' : 'vie-pop-opt';
    const l = document.createElement('span');
    l.textContent = it.label;
    const r = document.createElement('span');
    r.className = 'vie-muted-inline';
    r.textContent = it.hint;
    btn.append(l, r);
    btn.addEventListener('click', () => {
      if (kind === 'quality') {
        state.quality = it.val;
        document.querySelectorAll('[data-quality]').forEach((b) => setChoice(b, b.dataset.quality === it.val));
        updateStatusPills();
      } else if (it.val === 'custom') {
        renderPresetUI('custom');
        openSettingsModal('video');
      } else {
        const p = PRESETS[it.val];
        if (p) {
          state.params.fps = p.fps;
          state.params.diff = p.diff;
          state.params.blur = p.blur;
          state.params.batchSize = p.batchSize;
          renderParams();
          renderPresetUI(it.val);
        }
      }
      savePreferences();
      closeQuickPopover();
    });
    return btn;
  });
  pop.replaceChildren(...nodes);
  const rect = anchor.getBoundingClientRect();
  pop.style.left = `${Math.max(10, Math.min(window.innerWidth - 196, Math.round(rect.left)))}px`;
  pop.style.top = `${Math.round(rect.bottom + 6)}px`;
  markEntering(pop);
  pop.hidden = false;
  anchor.setAttribute('aria-expanded', 'true');
}

export let settingsTrigger;

export const settingsTitles = {
  video: '视频提取', subtitles: '字幕与导出', comments: '评论采集', vision: '视觉与模型池',
  appearance: '外观与样式', auth: '登录态与 Cookies'
};

export function switchSettingsTab(tabName) {
  const target = Object.hasOwn(settingsTitles, tabName) && !(state.remote && tabName === 'auth') ? tabName : 'video';
  $('settingsSection').textContent = settingsTitles[target];
  document.querySelectorAll('[data-settings-tab]').forEach((b) => {
    const active = b.dataset.settingsTab === target;
    b.tabIndex = active ? 0 : -1;
    b.id = 'category-' + b.dataset.settingsTab;
    b.setAttribute('aria-controls', 'pane-' + b.dataset.settingsTab);
    setChoice(b, active);

  });
  document.querySelectorAll('[data-settings-pane]').forEach((pane) => {
    pane.id = 'pane-' + pane.dataset.settingsPane;
    pane.setAttribute('role','tabpanel');
    pane.setAttribute('aria-labelledby', 'category-' + pane.dataset.settingsPane);
    pane.hidden = pane.dataset.settingsPane !== target;
  });
  document.querySelector('.vie-settings-body').scrollTop = 0;
  if (target === 'vision' && !state.remote) renderPoolModal();
  if (target === 'vision') loadHardwareInfo(false);
}

export function openSettingsModal(tabName) {
  closeQuickPopover();
  const modal = $('settingsModal');
  if (!modal) return;
  settingsTrigger = document.activeElement;
  document.querySelector('.vie-app').inert = true;
  switchSettingsTab(tabName || 'video');
  modal.hidden = false;
  $('openSettingsBtn')?.setAttribute('aria-expanded', 'true');
  modal.querySelector('[aria-selected=true]')?.focus();
}

export function closeSettingsModal() {
  const modal = $('settingsModal');
  if (!modal || modal.hidden) return;
  modal.hidden = true;
  clearEntering($('vieTooltip'));
  $('vieTooltip').hidden = true;
  document.querySelector('.vie-app').inert = false;
  settingsTrigger?.focus({preventScroll:true});
  $('openSettingsBtn')?.setAttribute('aria-expanded', 'false');
}

export function normBaseUrl(url) {
  const raw = String(url || '').trim();
  if (!raw) return '';
  try {
    const u = new URL(raw);
    return `${u.protocol.toLowerCase()}//${u.host.toLowerCase()}${u.pathname.replace(/\/+$/, '')}`;
  } catch (_) {
    return raw.replace(/\/+$/, '').toLowerCase();
  }
}

export function findKeyDonor(targetNode) {
  const tProv = String(targetNode.provider || '').trim().toLowerCase();
  const tUrl = normBaseUrl(targetNode.base_url);
  const list = state.poolConfig.nodes || [];
  for (const d of list) {
    if (!d || d === targetNode || d.id === targetNode.id) continue;
    if (!d.has_key && !d.api_key) continue;
    const dProv = String(d.provider || '').trim().toLowerCase();
    const sameProv = tProv && !['custom', 'local'].includes(tProv) && tProv === dProv;
    const dUrl = normBaseUrl(d.base_url);
    const sameUrl = Boolean(tUrl && dUrl && tUrl === dUrl);
    if (sameProv || sameUrl) return d;
  }
  return null;
}

export function isAuthUnlocked() {
  const cookieOn = $('cookieToggle').checked;
  const cookiesFile = $('cookiesFileInput').value.trim();
  return cookieOn || Boolean(cookiesFile);
}

export function updateQualityLockUI() {
  const unlocked = isAuthUnlocked();
  const hint = $('qualityLockHint');
  hint.textContent = unlocked
    ? '全部画质可用'
    : '登录后可选 1080p 和原画';

  document.querySelectorAll('.vie-qual-btn[data-needs-auth="true"]').forEach((btn) => {
    btn.classList.toggle('is-locked', !unlocked);
  });
  updateStatusPills();
}

export function saveCookiesPath(val) {
  try {
    if (val) localStorage.setItem(COOKIE_STORAGE_KEY, val);
    else localStorage.removeItem(COOKIE_STORAGE_KEY);
  } catch (_) {
    // ignore storage errors
  }
}

export function applyCookieSelection(item, tipPrefix) {
  const filePath = String(item.path || '').trim();
  $('cookiesFileInput').value = filePath;
  saveCookiesPath(filePath);
  if (!$('cookieToggle').checked) {
    $('cookieToggle').checked = true;
    $('cookiePicker').hidden = false;
  }
  updateQualityLockUI();

  const box = $('cookieScanBox');
  box.hidden = false;
  const row = document.createElement('div');
  row.className = 'vie-cookie-status';
  const badge = document.createElement('span');
  if (item.sessdata_valid) {
    badge.className = 'vie-cookie-badge';
    badge.textContent = 'SESSDATA 有效';
  } else if (item.has_sessdata) {
    badge.className = 'vie-cookie-badge is-warn';
    badge.textContent = 'SESSDATA 已过期';
  } else if (item.has_bilibili) {
    badge.className = 'vie-cookie-badge is-warn';
    badge.textContent = '无 SESSDATA';
  } else {
    badge.className = 'vie-cookie-badge is-err';
    badge.textContent = '不含 B站域';
  }
  const label = document.createElement('span');
  label.textContent = `${tipPrefix}${item.filename || 'cookies.txt'}（已自动解锁 1080p / 原画）`;
  row.append(badge, label);
  box.replaceChildren(row);
}

export function showCookieMessage(text, tone) {
  const box = $('cookieScanBox');
  box.hidden = false;
  const row = document.createElement('div');
  row.className = 'vie-cookie-status';
  if (tone) {
    const badge = document.createElement('span');
    badge.className = `vie-cookie-badge ${tone === 'err' ? 'is-err' : 'is-warn'}`;
    badge.textContent = tone === 'err' ? '失败' : '提示';
    row.append(badge);
  }
  const msg = document.createElement('span');
  msg.textContent = text;
  row.append(msg);
  box.replaceChildren(row);
}

export async function scanLocalCookies() {
  const btn = $('scanCookiesBtn');
  btn.disabled = true;
  try {
    const resp = await fetch('/api/cookies/scan');
    const data = await resp.json();
    if (!resp.ok || !data.ok) throw new Error(data.error || `扫描失败 (${resp.status})`);
    const items = Array.isArray(data.items) ? data.items : [];
    if (items.length === 0) {
      showCookieMessage('未在项目/下载/桌面/文档找到有效的 cookies.txt，请先导出或拖入文件。', 'warn');
      return;
    }
    if (items.length === 1) {
      applyCookieSelection(items[0], '已自动载入：');
      return;
    }
    const box = $('cookieScanBox');
    box.hidden = false;
    const head = document.createElement('div');
    head.className = 'vie-cookie-status';
    head.textContent = `找到 ${items.length} 份候选文件，请点选（已按有效 SESSDATA 优先排序）：`;
    const list = document.createElement('div');
    list.className = 'vie-cookie-dropdown';
    for (const it of items) {
      const opt = document.createElement('button');
      opt.type = 'button';
      opt.className = 'vie-cookie-item';
      const left = document.createElement('span');
      left.textContent = `${it.filename}（${it.dir_label}）`;
      const right = document.createElement('span');
      right.className = 'vie-cookie-item-meta';
      const st = it.sessdata_valid ? '有效 SESSDATA' : (it.has_sessdata ? 'SESSDATA 过期' : (it.has_bilibili ? '无 SESSDATA' : '非 B站'));
      right.textContent = `${st} · ${it.mtime_str || ''}`;
      opt.append(left, right);
      opt.addEventListener('click', () => applyCookieSelection(it, '已选：'));
      list.append(opt);
    }
    box.replaceChildren(head, list);
  } catch (err) {
    showCookieMessage(err.message || '自动扫描失败', 'err');
  } finally {
    btn.disabled = false;
  }
}

export async function importCookieText(rawText) {
  const content = String(rawText || '').trim();
  if (!content) {
    showCookieMessage('剪贴板为空，请先复制 Netscape cookies.txt 文本。', 'warn');
    return;
  }
  try {
    let body = { content };
    if (/^[\[{]/.test(content)) {
      let data;
      try { data = JSON.parse(content); }
      catch { throw new Error('浏览器导出格式错误，请检查 JSON。'); }
      const rows = Array.isArray(data) ? data : data?.cookies;
      if (!Array.isArray(rows) || !rows.length || rows.some(c =>
        !c || typeof c.domain !== 'string' || !/(^|\.)bilibili\.com$/i.test(c.domain)
        || !c.name || typeof c.value !== 'string')) {
        throw new Error('请仅粘贴 B 站的浏览器导出数组。');
      }
      body = { cookies: rows };
    }
    const resp = await fetch('/api/cookies/import', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json; charset=utf-8' },
      body: JSON.stringify(body),
    });
    const data = await resp.json();
    if (!resp.ok || !data.ok) throw new Error(data.error || `导入失败 (${resp.status})`);
    $('cookiePasteFallback').hidden = true;
    $('cookiePasteInput').value = '';
    applyCookieSelection(data, '已粘贴导入：');
  } catch (err) {
    showCookieMessage(err.message || '粘贴导入失败', 'err');
  }
}

export async function pasteCookiesFromClipboard() {
  if (navigator.clipboard && typeof navigator.clipboard.readText === 'function') {
    try {
      const text = await navigator.clipboard.readText();
      if (text && text.trim()) {
        await importCookieText(text);
        return;
      }
    } catch (_) {
      // 无剪贴板权限时平滑展开降级粘贴框
    }
  }
  const fb = $('cookiePasteFallback');
  fb.hidden = false;
  $('cookiePasteInput').focus();
  showCookieMessage('请在下方输入框按 Ctrl+V 粘贴 Netscape Cookie 文本后点击「确认导入」。', 'warn');
}

export async function importCookieFile(file) {
  if (!file) return;
  if (!String(file.name || '').toLowerCase().endsWith('.txt')) {
    showCookieMessage('仅支持导入 Netscape 格式 .txt 文件。', 'err');
    return;
  }
  try {
    const resp = await fetch('/api/cookies/import', {
      method: 'POST',
      headers: { 'Content-Type': 'text/plain; charset=utf-8' },
      body: file,
    });
    const data = await resp.json();
    if (!resp.ok || !data.ok) throw new Error(data.error || `导入失败 (${resp.status})`);
    applyCookieSelection(data, '已导入：');
  } catch (err) {
    showCookieMessage(err.message || '导入失败', 'err');
  }
}

export function bindTooltips() {
  const tip = $('vieTooltip');
  let activeTarget = null;

  const positionTip = (anchor) => {
    const pad = 10;
    const rect = anchor.getBoundingClientRect();
    tip.style.left = '0px';
    tip.style.top = '0px';
    if (tip.hidden) markEntering(tip);
    tip.hidden = false;
    const tw = tip.offsetWidth;
    const th = tip.offsetHeight;
    let left = rect.left + rect.width / 2 - tw / 2;
    left = Math.max(pad, Math.min(window.innerWidth - tw - pad, left));
    let top = rect.top - th - 8;
    if (top < pad) {
      top = Math.min(window.innerHeight - th - pad, rect.bottom + 8);
    }
    tip.style.left = `${Math.round(left)}px`;
    tip.style.top = `${Math.round(top)}px`;
  };

  const showTip = (el) => {
    const text = el.getAttribute('data-tooltip');
    if (!text) return;
    activeTarget = el;
    tip.textContent = text;
    positionTip(el);
  };

  const hideTip = () => {
    activeTarget = null;
    clearEntering(tip);
    tip.hidden = true;
  };

  document.querySelectorAll('.vie-help-btn').forEach((btn) => {
    btn.addEventListener('mouseenter', () => showTip(btn));
    btn.addEventListener('focus', () => showTip(btn));
    btn.addEventListener('mouseleave', hideTip);
    btn.addEventListener('blur', hideTip);
    btn.addEventListener('click', (e) => {
      e.preventDefault();
      e.stopPropagation();
      if (activeTarget === btn && !tip.hidden) hideTip();
      else showTip(btn);
    });
  });

  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') {
      if (!tip.hidden) hideTip();
      closeQuickPopover();
      closeSubMoreMenu();
      closeSettingsModal();
    }
  });
  window.addEventListener('scroll', () => {
    if (activeTarget && !tip.hidden) positionTip(activeTarget);
  }, { passive: true });
  window.addEventListener('resize', () => {
    if (activeTarget && !tip.hidden) positionTip(activeTarget);
  });
}

export function restoreSavedCookiePath() {
  try {
    const saved = localStorage.getItem(COOKIE_STORAGE_KEY);
    if (saved && saved.trim()) {
      $('cookiesFileInput').value = saved.trim();
      $('cookieToggle').checked = true;
      $('cookiePicker').hidden = false;
    }
  } catch (_) {
    // ignore storage errors
  }
}

export async function runReextractSubtitles(mode) {
  if (!state.currentJobId) {
    setError('请先完成一次提取任务后再单独重提或整理字幕。');
    return;
  }
  setError('');
  const btns = [$('reextractSubBtn'), $('polishSubBtn'), $('runSoftSubBtn'), $('runHardResplitBtn'), $('runPolishSubBtn')];
  btns.forEach((b) => { b.disabled = true; });
  try {
    const payload = {
      mode,
      cookies_file: $('cookiesFileInput').value.trim(),
      browser_cookies: $('cookieToggle').checked ? state.browser : 'none',
      sub_y_min: Number($('subYMinInput').value || 82) / 100,
      sub_y_max: Number($('subYMaxInput').value || 98) / 100,
      source: state.subSource,
      use_ai_polish: $('useAiPolishToggle').checked,
      thinking_mode: $('polishThinkSelect').value || 'off',
    };
    const resp = await fetch(`/api/tasks/${state.currentJobId}/reextract-subtitles`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    const data = await resp.json();
    if (!resp.ok || !data.ok) {
      const errText = data.error || `操作失败 (${resp.status})`;
      setError(errText);
      $('subStatusNote').textContent = errText;
      appendLocalLog(errText);
      return;
    }
    if (state.currentResult) {
      state.currentResult.soft_subtitles = data.soft_subtitles;
      state.currentResult.hard_subtitles = data.hard_subtitles;
      state.currentResult.raw_subtitles = data.raw_subtitles;
      state.currentResult.polished_subtitles = data.polished_subtitles;
      state.currentResult.primary_subtitle_source = data.primary_subtitle_source;
      state.currentResult.sub_band = data.sub_band;
      state.currentResult.keyframes = data.keyframes;
      state.currentResult.markdown = data.markdown;
    }
    if (mode === 'polish' && Array.isArray(data.polished_subtitles) && data.polished_subtitles.length > 0) {
      state.subVersion = 'polished';
      document.querySelectorAll('[data-sub-version]').forEach((b) => setChoice(b, b.dataset.subVersion === 'polished'));
    }
    state.currentMarkdown = data.markdown || '';
    $('markdownPre').textContent = state.currentMarkdown;
    $('metricSubs').textContent = String((data.polished_subtitles && data.polished_subtitles.length) || (data.raw_subtitles || []).length);
    $('subStatusNote').textContent = data.note || '';
    renderFrameRail(data.keyframes || []);
    renderSubtitles();
    appendLocalLog(data.note || '字幕已更新');
  } catch (err) {
    setError(err.message);
  } finally {
    btns.forEach((b) => { b.disabled = false; });
  }
}

export async function runRefetchComments(mode) {
  if (!state.currentJobId) {
    setError('请先完成一次提取任务后再单独重爬或重筛评论。');
    return;
  }
  setError('');
  const btns = [$('refetchCommentsBtn'), $('refilterCommentsBtn')];
  btns.forEach((b) => { b.disabled = true; });
  try {
    const payload = {
      mode,
      comment_limit: state.params.commentLimit,
      sub_reply_limit: state.params.subReplyLimit,
      comment_sort: state.commentSort,
      cookies_file: $('cookiesFileInput').value.trim(),
      browser_cookies: $('cookieToggle').checked ? state.browser : 'none',
      use_ai_filter: $('aiFilterOnRefetch').checked,
      thinking_mode: state.poolConfig.global_thinking_mode || 'off',
    };
    const resp = await fetch(`/api/tasks/${state.currentJobId}/refetch-comments`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    const data = await resp.json();
    if (!resp.ok || !data.ok) {
      const errText = data.error || `操作失败 (${resp.status})`;
      setError(errText);
      appendLocalLog(errText);
      return;
    }
    if (state.currentResult) {
      state.currentResult.comments = data.comments || [];
      state.currentResult.comments_count = data.comments_count || 0;
      state.currentResult.markdown = data.markdown || '';
    }
    state.currentMarkdown = data.markdown || '';
    $('markdownPre').textContent = state.currentMarkdown;
    $('metricComments').textContent = String(data.comments_count || 0);
    if (mode === 'refilter') {
      state.commentFilter = 'ai';
      document.querySelectorAll('[data-comment-filter]').forEach((b) => setChoice(b, b.dataset.commentFilter === 'ai'));
    }
    renderComments(data.comments || []);
    appendLocalLog(data.note || '评论已更新');
  } catch (err) {
    setError(err.message);
  } finally {
    btns.forEach((b) => { b.disabled = false; });
  }
}

export let poolWake;

export function renderPoolBadge(data) {
  state.poolEnabledCount = data.available_count ?? data.enabled_count ?? 0;
  state.poolVisionCount = data.vision_available_count ?? data.vision_enabled_count ?? 0;
  updateStatusPills();
  clearTimeout(poolWake);
  if (data.retry_after_sec > 0) {
    poolWake = setTimeout(() => loadPoolConfig(true), (data.retry_after_sec + 1) * 1000);
  }
}

export function renderPoolModal() {
  const gmode = state.poolConfig.global_thinking_mode || 'off';
  document.querySelectorAll('[data-pool-think]').forEach((b) => {
    setChoice(b, b.dataset.poolThink === gmode);
  });

  const presetBar = $('poolPresetBar');
  const pBtns = (state.poolConfig.presets || []).map((p) => {
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'vie-soft-btn vie-btn-compact';
    btn.textContent = `+ ${p.name}`;
    btn.addEventListener('click', () => {
      const pUrl = normBaseUrl(p.base_url);
      const dupIdx = (state.poolConfig.nodes || []).findIndex(
        (ex) =>
          String(ex.provider || '').toLowerCase() === String(p.provider || '').toLowerCase() &&
          String(ex.model || '').trim() === String(p.model || '').trim() &&
          normBaseUrl(ex.base_url) === pUrl
      );
      if (dupIdx >= 0) {
        const cards = $('poolNodeList').querySelectorAll('.vie-pool-card');
        const el = cards[dupIdx];
        if (el) {
          el.scrollIntoView({ behavior: 'smooth', block: 'center' });
          el.classList.remove('is-highlight');
          void el.offsetWidth;
          el.classList.add('is-highlight');
          setTimeout(() => el.classList.remove('is-highlight'), 1500);
        }
        $('poolSaveHint').textContent = '该预设节点已存在（如需同平台加新模型可点「+ 新增节点」或修改模型名）';
        return;
      }
      const newNode = {
        ...p,
        id: `${p.id}-${Date.now().toString(36)}`,
        api_key: '',
        has_key: false,
        masked_key: '',
        enabled: false,
      };
      const donor = findKeyDonor(newNode);
      if (donor) newNode.inherit_key_from = donor.id;
      state.poolConfig.nodes.push(newNode);
      renderPoolModal();
      $('poolSaveHint').textContent = donor
        ? `已添加预设节点，检测到同平台密钥可留空自动复用（${donor.masked_key || '待保存的新密钥'}）。`
        : '已添加预设节点，请填入本机 API Key 后保存。';
    });
    return btn;
  });

  const addCustomBtn = document.createElement('button');
  addCustomBtn.type = 'button';
  addCustomBtn.className = 'vie-accent-btn vie-btn-compact';
  addCustomBtn.textContent = '+ 新增节点';
  addCustomBtn.addEventListener('click', () => {
    const newNode = {
      id: `custom-${Date.now().toString(36)}`,
      name: '自定义新节点',
      provider: 'custom',
      base_url: '',
      model: '',
      capabilities: ['text'],
      thinking_mode: 'off',
      enabled: false,
      priority: 50,
      api_key: '',
      has_key: false,
      masked_key: '',
    };
    state.poolConfig.nodes.push(newNode);
    renderPoolModal();
    $('poolSaveHint').textContent = '已添加空白节点；填入与已有节点相同的 Base URL 可自动复用同平台密钥。';
  });
  presetBar.replaceChildren(addCustomBtn, ...pBtns);

  const list = $('poolNodeList');
  const cards = (state.poolConfig.nodes || []).map((n, idx) => {
    const card = document.createElement('div');
    card.className = 'vie-pool-card';

    const r1 = document.createElement('div');
    r1.className = 'vie-pool-row';
    const nameIn = document.createElement('input');
    nameIn.className = 'vie-input';
    nameIn.value = n.name || '';
    nameIn.placeholder = '节点名称';
    nameIn.addEventListener('input', () => { n.name = nameIn.value; });

    const urlIn = document.createElement('input');
    urlIn.className = 'vie-input';
    urlIn.value = n.base_url || '';
    urlIn.placeholder = 'Base URL';

    const modelIn = document.createElement('input');
    modelIn.className = 'vie-input';
    modelIn.value = n.model || '';
    modelIn.placeholder = '模型名';
    modelIn.addEventListener('input', () => { n.model = modelIn.value; });

    const enLabel = document.createElement('label');
    enLabel.className = 'vie-row-label vie-click-label vie-switch-row';
    const enTxt = document.createElement('span');
    enTxt.textContent = '启用';
    const enSwitch = document.createElement('span');
    enSwitch.className = 'vie-switch';
    const enChk = document.createElement('input');
    enChk.type = 'checkbox';
    enChk.checked = Boolean(n.enabled);
    enChk.setAttribute('aria-label', '启用节点');
    enChk.addEventListener('change', () => { n.enabled = enChk.checked; });
    const enTrack = document.createElement('span');
    enTrack.className = 'vie-switch-track';
    enTrack.setAttribute('aria-hidden', 'true');
    enSwitch.append(enChk, enTrack);
    enLabel.append(enTxt, enSwitch);
    nameIn.setAttribute('aria-label','节点名称');
    urlIn.setAttribute('aria-label','节点地址');
    modelIn.setAttribute('aria-label','模型名');
    r1.append(nameIn, urlIn, modelIn, enLabel);

    const r2 = document.createElement('div');
    r2.className = 'vie-pool-row-2';
    const keyIn = document.createElement('input');
    keyIn.type = 'password';
    keyIn.className = 'vie-input';
    if (n.api_key) keyIn.value = n.api_key;

    const statusSpan = document.createElement('div');
    statusSpan.className = 'vie-muted-inline';

    const syncKeyHints = () => {
      if (!n.api_key && !n.has_key) {
        const donor = findKeyDonor(n);
        n.inherit_key_from = donor ? donor.id : '';
        if (donor && donor.has_key) {
          keyIn.placeholder = `将自动复用同平台已存密钥 ${donor.masked_key}（留空即复用，填入则覆盖）`;
        } else if (donor && donor.api_key) {
          keyIn.placeholder = '将自动复用同平台待保存密钥（留空即复用，填入则覆盖）';
        } else {
          keyIn.placeholder = '填入本机 API Key（绝不回显）';
        }
      } else if (n.has_key) {
        keyIn.placeholder = `已存密钥 ${n.masked_key}（留空保持不变）`;
      } else {
        keyIn.placeholder = '待保存的新密钥（点击保存写入本机）';
      }
      const keyState = n.api_key
        ? '待保存的新密钥'
        : (n.has_key ? '已存密钥' : (n.inherit_key_from ? '自动复用同平台密钥' : '未填密钥'));
      const cdState = n.cooldown_sec > 0 ? `冷却 ${n.cooldown_sec}s` : '就绪';
      statusSpan.textContent = `${(n.capabilities || ['text']).join('+')} · ${keyState} · ${cdState}`;
    };

    syncKeyHints();
    urlIn.addEventListener('input', () => {
      n.base_url = urlIn.value;
      syncKeyHints();
    });
    keyIn.addEventListener('input', () => {
      n.api_key = keyIn.value;
      syncKeyHints();
    });

    const prioIn = document.createElement('input');
    prioIn.type = 'number';
    prioIn.className = 'vie-input vie-pool-priority';
    prioIn.value = String(n.priority || 50);
    prioIn.min = '1';
    prioIn.max = '999';
    prioIn.addEventListener('input', () => { n.priority = Number(prioIn.value || 50); });

    const thSel = document.createElement('div');
    thSel.className = 'vie-dd-compact';
    prioIn.setAttribute('aria-label','优先级');
    keyIn.setAttribute('aria-label','节点密钥');
    buildDropdown(thSel, [
      { value: 'off', label: '关思考' },
      { value: 'on', label: '开思考' },
      { value: 'auto', label: '默认' },
    ], '节点思考模式', n.thinking_mode || 'off');
    thSel.addEventListener('change', () => { n.thinking_mode = thSel.value; });

    const testBtn = document.createElement('button');
    testBtn.type = 'button';
    testBtn.className = 'vie-soft-btn vie-btn-compact';
    testBtn.textContent = '测速';
    testBtn.addEventListener('click', async () => {
      testBtn.disabled = true;
      statusSpan.textContent = '探测中...';
      try {
        const resp = await fetch('/api/pool/test', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ node: n, thinking_mode: state.poolConfig.global_thinking_mode }),
        });
        const d = await resp.json();
        statusSpan.textContent = d.message || (d.ok ? '成功' : '失败');
      } catch (err) {
        statusSpan.textContent = `测速失败：${err.message}`;
      } finally {
        testBtn.disabled = false;
      }
    });

    const delBtn = document.createElement('button');
    delBtn.type = 'button';
    delBtn.className = 'vie-soft-btn vie-btn-compact';
    delBtn.textContent = '删除';
    delBtn.addEventListener('click', () => {
      state.poolConfig.nodes.splice(idx, 1);
      renderPoolModal();
    });

    r2.append(keyIn, prioIn, thSel, testBtn, delBtn);
    card.append(r1, r2, statusSpan);
    return card;
  });
  list.replaceChildren(...cards);
}

export async function loadPoolConfig(statusOnly = false) {
  try {
    const resp = await fetch('/api/pool',{cache:'no-store',signal:AbortSignal.timeout(6000)});
    const data = await resp.json();
    if (resp.ok && data.ok && connection.online) {
      connection.poolSynced = true;
      renderPoolBadge(data);
      if (statusOnly) return;
      connection.poolReady = true;
      state.poolConfig = {
        global_thinking_mode: data.global_thinking_mode || 'off',
        nodes: Array.isArray(data.nodes) ? data.nodes : [],
        presets: Array.isArray(data.presets) ? data.presets : [],
      };
      if (!state.vlmSourceTouched && state.poolVisionCount > 0) {
        setVlmSourceUI('pool');
      }
      if (!state.remote) renderPoolModal();
    }
  } catch (_) {
    // 首次读取失败由下次心跳重试，不覆盖正在编辑的配置。
  }
}

export async function savePoolConfigFromModal() {
  const btn = $('savePoolBtn');
  btn.disabled = true;
  try {
    const resp = await fetch('/api/pool', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        global_thinking_mode: state.poolConfig.global_thinking_mode || 'off',
        nodes: state.poolConfig.nodes || [],
      }),
    });
    const data = await resp.json();
    if (!resp.ok || !data.ok) throw new Error(data.error || '保存失败');
    state.poolConfig.nodes = data.nodes || [];
    renderPoolBadge(data);
    const visCnt = state.poolVisionCount;
    if (!state.vlmSourceTouched && visCnt > 0) {
      setVlmSourceUI('pool');
    }
    renderPoolModal();
    $('poolSaveHint').textContent = '已保存 · 可用节点 ' + state.poolEnabledCount + ' · 视觉节点 ' + visCnt;
  } catch (err) {
    $('poolSaveHint').textContent = `保存失败：${err.message}`;
  } finally {
    btn.disabled = false;
  }
}

export function bindSubAndCommentAndPoolControls() {
  document.querySelectorAll('[data-sub-source]').forEach((btn) => {
    btn.addEventListener('click', () => {
      state.subSource = btn.dataset.subSource;
      document.querySelectorAll('[data-sub-source]').forEach((b) => setChoice(b, b === btn));
      renderSubtitles();
    });
  });
  document.querySelectorAll('[data-sub-version]').forEach((btn) => {
    btn.addEventListener('click', () => {
      state.subVersion = btn.dataset.subVersion;
      document.querySelectorAll('[data-sub-version]').forEach((b) => setChoice(b, b === btn));
      renderSubtitles();
    });
  });
  document.querySelectorAll('[data-sub-view]').forEach((btn) => {
    btn.addEventListener('click', () => {
      state.subView = btn.dataset.subView;
      document.querySelectorAll('[data-sub-view]').forEach((b) => setChoice(b, b === btn));
      renderSubtitles();
    });
  });
  document.querySelectorAll('[data-frame-note-tab]').forEach((btn) => {
    btn.addEventListener('click', () => switchFrameNoteTab(btn.dataset.frameNoteTab));
  });
  bindDisclosureHover($('frameNoteCard'));
  window.addEventListener('resize', updateFrameNoteExpandState);
  $('frameNoteCard').addEventListener('click', (event) => {
    const card = event.currentTarget;
    if (!card.classList.contains('is-expandable') || $('frameNoteSummary').hidden) return;
    if (event.target.closest?.('.vie-frame-note-tabs')) return;
    if ((window.getSelection()?.toString() || '').length) return;
    toggleFrameNoteExpanded();
  });

  $('subMoreBtn')?.addEventListener('click', (e) => {
    e.stopPropagation();
    const menu = $('subMoreMenu');
    const btn = $('subMoreBtn');
    if (!menu || !btn) return;
    const willOpen = menu.hidden;
    menu.hidden = !willOpen;
    btn.setAttribute('aria-expanded', String(willOpen));
  });
  document.addEventListener('click', (e) => {
    const menu = $('subMoreMenu');
    const wrap = document.querySelector('.vie-sub-more-wrap');
    if (menu && !menu.hidden && wrap && !wrap.contains(e.target)) {
      closeSubMoreMenu();
    }
  });
  $('downloadSubTxtBtn')?.addEventListener('click', () => closeSubMoreMenu());
  $('downloadSubSrtBtn')?.addEventListener('click', () => closeSubMoreMenu());

  $('reextractSubBtn').addEventListener('click', () => {
    closeSubMoreMenu();
    $('reextractSubPanel').hidden = !$('reextractSubPanel').hidden;
    $('polishSubPanel').hidden = true;
  });
  $('polishSubBtn').addEventListener('click', () => {
    closeSubMoreMenu();
    $('polishSubPanel').hidden = !$('polishSubPanel').hidden;
    $('reextractSubPanel').hidden = true;
  });
  $('runSoftSubBtn').addEventListener('click', () => runReextractSubtitles('soft'));
  $('runHardResplitBtn').addEventListener('click', () => runReextractSubtitles('hard_resplit'));
  $('runPolishSubBtn').addEventListener('click', () => runReextractSubtitles('polish'));
  $('copySubBtn').addEventListener('click', async () => {
    const subtitles = $('onlyKeyCues').checked ? review.captions.filter(cueIsStarred) : getActiveSubtitles();
    const text = subtitles.map((s) => String(s.text || '').trim()).filter(Boolean).join('\n');
    if (!text) return;
    try {
      await navigator.clipboard.writeText(text);
      const btn = $('copySubBtn');
      btn.style.transition = 'none';
      btn.classList.add('is-copied');
      void btn.offsetWidth;
      requestAnimationFrame(() => { btn.style.transition = ''; });
      setTimeout(() => btn.classList.remove('is-copied'), 1200);
    } catch (err) {
      setError(`复制纯字幕失败：${err.message}`);
    }
  });

  document.querySelectorAll('[data-comment-filter]').forEach((btn) => {
    btn.addEventListener('click', () => {
      state.commentFilter = btn.dataset.commentFilter;
      document.querySelectorAll('[data-comment-filter]').forEach((b) => setChoice(b, b === btn));
      renderComments(state.currentResult ? state.currentResult.comments : []);
    });
  });
  $('refetchCommentsBtn').addEventListener('click', () => runRefetchComments('refetch'));
  $('refilterCommentsBtn').addEventListener('click', () => runRefetchComments('refilter'));

  $('openPoolBtn').addEventListener('click', () => openSettingsModal('vision'));
  document.querySelectorAll('[data-pool-think]').forEach((btn) => {
    btn.addEventListener('click', () => {
      state.poolConfig.global_thinking_mode = btn.dataset.poolThink;
      renderPoolModal();
    });
  });
  $('savePoolBtn').addEventListener('click', savePoolConfigFromModal);
  $('copyAiSetupBtn').addEventListener('click', async () => {
    try {
      await navigator.clipboard.writeText(getAiSetupPrompt());
      const btn = $('copyAiSetupBtn');
      const old = btn.textContent;
      btn.textContent = '已复制配置提示词';
      setTimeout(() => { btn.textContent = old; }, 1400);
    } catch (err) {
      $('poolSaveHint').textContent = `复制失败：${err.message}`;
    }
  });
  $('refreshHardwareBtn')?.addEventListener('click', () => loadHardwareInfo(true));
  $('hardwareTierSelect')?.addEventListener('change', saveHardwareControls);
  $('gameCoexistToggle')?.addEventListener('change', saveHardwareControls);
  $('applyHardwareBtn')?.addEventListener('click', applyHardwareRecommendation);
}

export function bindDrawerAndPills() {
  const narrow = matchMedia('(max-width:760px)');
  const orient = () => document.querySelector('.vie-settings-nav')
    .setAttribute('aria-orientation', narrow.matches ? 'horizontal' : 'vertical');
  orient();
  narrow.addEventListener('change', orient);
  $('themeToggle').addEventListener('click', e => {
    const btn = e.currentTarget;
    btn.setAttribute('aria-expanded', String(btn.getAttribute('aria-expanded') !== 'true'));
  });
  $('settingsModal').addEventListener('keydown', e => {
    if (e.key === 'Tab') {
      const items = [...e.currentTarget.querySelectorAll('button, input, select, textarea, a[href]')]
        .filter(n => n.getClientRects().length && !n.disabled && n.tabIndex >= 0);
      const first = items[0], last = items[items.length - 1];
      if (document.activeElement === (e.shiftKey ? first : last)) {
        e.preventDefault();
        (e.shiftKey ? last : first)?.focus();
      }
    } else if (e.target.matches('[data-settings-tab]') && ['ArrowLeft','ArrowRight','ArrowUp','ArrowDown','Home','End'].includes(e.key)) {
      e.preventDefault();
      const tabs = [...e.currentTarget.querySelectorAll('[data-settings-tab]')].filter(n => !n.hidden);
      const direction = ['ArrowLeft','ArrowUp'].includes(e.key) ? -1 : 1;
      const tab = e.key === 'Home' ? tabs[0] : e.key === 'End' ? tabs.at(-1)
        : tabs[(tabs.indexOf(e.target) + direction + tabs.length) % tabs.length];
      tab.focus();
      tab.click();
    }
  });
  $('openSettingsBtn').addEventListener('click', () => openSettingsModal('video'));
  $('closeSettingsBtn').addEventListener('click', closeSettingsModal);
  $('settingsModal').addEventListener('click', (e) => {
    if (e.target === $('settingsModal')) closeSettingsModal();
  });
  document.querySelectorAll('[data-settings-tab]').forEach((btn) => {
    btn.addEventListener('click', () => switchSettingsTab(btn.dataset.settingsTab));
  });

  $('pillQuality').addEventListener('click', (e) => {
    e.stopPropagation();
    openQuickPopover($('pillQuality'), 'quality');
  });
  $('pillPreset').addEventListener('click', (e) => {
    e.stopPropagation();
    openQuickPopover($('pillPreset'), 'preset');
  });
  $('pillOcr').addEventListener('click', () => openSettingsModal('video'));
  $('pillComments').addEventListener('click', () => openSettingsModal('comments'));
  $('pillAuth').addEventListener('click', () => openSettingsModal('auth'));
  $('pillVlm').addEventListener('click', () => openSettingsModal('vision'));
  $('pillPool').addEventListener('click', () => openSettingsModal('vision'));

  document.addEventListener('click', (e) => {
    const pop = $('quickPopover');
    if (!pop || pop.hidden) return;
    if (!pop.contains(e.target) && e.target !== $('pillQuality') && e.target !== $('pillPreset')) {
      closeQuickPopover();
    }
  });
  bindWheelPickers();
}

export function bindWheelPickers() {
  const cueHost = $('cueGroup');
  const cueBtn = cueHost?.querySelector('.vie-dd-btn');
  if (cueBtn && !cueBtn.querySelector('.vie-wheel-hint')) {
    const hint = wheelHintIcon('vie-wheel-hint');
    if (hint) cueBtn.append(hint);
  }

  bindWheelAdjust($('pillQuality'), (direction) => {
    const values = isAuthUnlocked() ? ['480p', '720p', '1080p', 'best'] : ['480p', '720p'];
    const current = values.includes(state.quality) ? state.quality : '720p';
    const next = wheelNext(values, current, direction);
    if (next === state.quality) return false;
    state.quality = next;
    document.querySelectorAll('[data-quality]').forEach((b) => setChoice(b, b.dataset.quality === next));
    closeQuickPopover();
    updateStatusPills();
    savePreferences();
    return true;
  });

  bindWheelAdjust($('pillPreset'), (direction) => {
    const values = ['fast', 'balanced', 'fine'];
    const current = values.includes(state.preset) ? state.preset : 'balanced';
    const next = wheelNext(values, current, direction);
    const p = PRESETS[next];
    if (!p || next === state.preset) return false;
    state.params.fps = p.fps;
    state.params.diff = p.diff;
    state.params.blur = p.blur;
    state.params.batchSize = p.batchSize;
    renderParams();
    renderPresetUI(next);
    closeQuickPopover();
    savePreferences();
    return true;
  });

  bindWheelAdjust($('pillOcr'), (direction) => {
    const box = $('ocrToggle');
    const next = wheelNext(['off', 'on'], box.checked ? 'on' : 'off', direction) === 'on';
    if (next === box.checked) return false;
    box.checked = next;
    $('ocrFields').hidden = !next;
    updateStatusPills();
    savePreferences();
    return true;
  });

  bindWheelAdjust($('pillComments'), (direction) => {
    const box = $('fetchCommentsToggle');
    const next = wheelNext(['off', 'on'], box.checked ? 'on' : 'off', direction) === 'on';
    if (next === box.checked) return false;
    box.checked = next;
    $('commentOptions').hidden = !next;
    updateStatusPills();
    savePreferences();
    return true;
  });

  bindWheelAdjust($('pillVlm'), (direction) => {
    const next = wheelNext(['off', 'pool', 'manual'], state.vlmSource, direction);
    if (next === state.vlmSource) return false;
    state.vlmSourceTouched = true;
    setVlmSourceUI(next);
    savePreferences();
    return true;
  });

  bindWheelAdjust(cueHost, (direction) => {
    if (!cueHost) return false;
    const next = wheelNext(['1', '3', '5', '10'], cueHost.value, direction);
    if (next === cueHost.value) return false;
    cueHost.value = next;
    renderSubtitles();
    savePreferences();
    return true;
  });
}

// 分享内容可含标题与中文标点。只填入识别出的地址，等用户确认后才提交。

export const RECOMMENDED_MODELS = [
  {
    id: 'pp-ocrv5-mobile',
    tier: '档一 · 轻薄本纯 CPU',
    name: 'PP-OCRv5 Mobile（默认）',
    desc: '轻量高速离线 OCR，省内存，适合日常教学与口播字幕。',
    apply: () => {
      if ($('ocrToggle')) $('ocrToggle').checked = true;
      if ($('ocrFields')) $('ocrFields').hidden = false;
      state.params.ocrThreads = 4;
      setVlmSourceUI('off');
    },
  },
  {
    id: 'pp-ocrv5-server',
    tier: '档一 · 轻薄本纯 CPU',
    name: 'PP-OCRv5 Server + 方向分类',
    desc: '更高文字识别精度（可放入 models/ocr/ 自动挂载）。',
    apply: () => {
      if ($('ocrToggle')) $('ocrToggle').checked = true;
      if ($('ocrFields')) $('ocrFields').hidden = false;
      state.params.ocrThreads = 6;
      setVlmSourceUI('off');
    },
  },
  {
    id: 'free-cloud-vision-pool',
    tier: '档二 · 无独显看斜拍/动画',
    name: '免费云端视觉池（BYOK）',
    desc: '零本地显卡需求，启用池内免费视觉节点并自动 429 节流。',
    apply: () => {
      if ($('ocrToggle')) $('ocrToggle').checked = true;
      if ($('ocrFields')) $('ocrFields').hidden = false;
      state.vlmSourceTouched = true;
      setVlmSourceUI('pool');
      if ($('vlmNoThinkToggle')) $('vlmNoThinkToggle').checked = true;
    },
  },
  {
    id: 'paddleocr-vl-1.8',
    tier: '档三 · 独显 / Mac',
    name: 'PaddleOCR-VL-1.8',
    desc: '文档/PPT 与复杂版面视觉识别（本地兼容接口）。',
    apply: () => {
      state.vlmSourceTouched = true;
      setVlmSourceUI('manual');
      if ($('vlmUrlInput')) $('vlmUrlInput').value = 'http://127.0.0.1:1234/v1';
      if ($('vlmModelInput')) $('vlmModelInput').value = 'paddleocr-vl-1.8';
      if ($('vlmNoThinkToggle')) $('vlmNoThinkToggle').checked = true;
    },
  },
  {
    id: 'glm-ocr',
    tier: '档三 · 独显 / Mac',
    name: 'GLM-OCR',
    desc: '多语言混排与公式/屏幕截图本地视觉 OCR 模型。',
    apply: () => {
      state.vlmSourceTouched = true;
      setVlmSourceUI('manual');
      if ($('vlmUrlInput')) $('vlmUrlInput').value = 'http://127.0.0.1:1234/v1';
      if ($('vlmModelInput')) $('vlmModelInput').value = 'glm-ocr';
      if ($('vlmNoThinkToggle')) $('vlmNoThinkToggle').checked = true;
    },
  },
  {
    id: 'qwen3.5-4b',
    tier: '档三 · 独显 / Mac',
    name: 'Qwen3.5-4B',
    desc: '轻量化本地多模态模型，兼顾速度与画面理解质量。',
    apply: () => {
      state.vlmSourceTouched = true;
      setVlmSourceUI('manual');
      if ($('vlmUrlInput')) $('vlmUrlInput').value = 'http://127.0.0.1:1234/v1';
      if ($('vlmModelInput')) $('vlmModelInput').value = 'qwen3.5-4b';
      if ($('vlmNoThinkToggle')) $('vlmNoThinkToggle').checked = true;
    },
  },
];

export function renderRecommendedModels() {
  const grid = $('recommendedModelsGrid');
  if (!grid) return;
  const frag = document.createDocumentFragment();
  RECOMMENDED_MODELS.forEach((m) => {
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'vie-rec-card';
    btn.dataset.recModel = m.id;
    const tier = document.createElement('span');
    tier.className = 'vie-rec-tier';
    tier.textContent = m.tier;
    const name = document.createElement('span');
    name.className = 'vie-rec-name';
    name.textContent = m.name;
    const desc = document.createElement('span');
    desc.className = 'vie-rec-desc';
    desc.textContent = m.desc;
    btn.append(tier, name, desc);
    btn.addEventListener('click', () => {
      m.apply();
      renderParams();
      updateStatusPills();
      savePreferences();
      if ($('recommendedModelHint')) $('recommendedModelHint').textContent = `已填入：${m.name}`;
    });
    frag.append(btn);
  });
  grid.replaceChildren(frag);
}

export async function refreshLocalModelsStatus() {
  const box = $('localModelsStatus');
  if (!box) return;
  box.textContent = '正在检测本地 models/ 目录...';
  try {
    const resp = await fetch('/api/models/status');
    const data = await resp.json();
    if (!resp.ok || !data.ok) {
      box.textContent = '检测失败：' + (data.error || resp.status);
      return;
    }
    const lines = [];
    if (!data.exists) {
      lines.push('本地 models/ 目录：尚未创建（不影响默认使用）。');
    } else {
      const detN = (data.ocr_packs && Array.isArray(data.ocr_packs.det)) ? data.ocr_packs.det.length : 0;
      const recN = (data.ocr_packs && Array.isArray(data.ocr_packs.rec)) ? data.ocr_packs.rec.length : 0;
      const vlmN = Array.isArray(data.vlm_packs) ? data.vlm_packs.length : 0;
      lines.push(`OCR 离线包：${data.ocr_ready ? '已就绪' : '未就绪'}（det ${detN} / rec ${recN}）｜本地视觉权重：${vlmN} 个｜总大小 ${data.total_size_mb || 0} MB`);
    }
    if (Array.isArray(data.missing_hints)) {
      data.missing_hints.forEach((h) => lines.push('• ' + h));
    }
    box.textContent = lines.join('\n');
  } catch (err) {
    box.textContent = '检测异常：' + (err && err.message ? err.message : '网络错误');
  }
}

let hardwareInfo = null;
let hardwareLoading = false;

function renderHardwareInfo(data) {
  const profile = data.profile || {};
  const rec = data.recommendation || profile.recommendation || {};
  const adapter = profile.adapter || {};
  const kind = profile.is_discrete ? '独立显卡' : (profile.is_integrated ? '核显/集成显卡' : '未确认独显（按低显存处理）');
  const name = adapter.name || '未探测到可用适配器';
  const vram = Number(profile.vram_gib || 0).toFixed(2);
  const lines = [
    `自动识别：${name} · ${vram} GiB · ${kind}`,
    `自动推荐：档 ${data.auto_tier} · ${rec.local_vision_allowed ? '本地视觉放行' : '本地视觉拦截 / 云端视觉池'}`,
    `当前生效：档 ${data.effective_tier} · ${data.manual_tier === null || data.manual_tier === undefined ? '自动推荐' : '手动覆盖'} · ${data.game_coexist ? '游戏共存' : '专注提取'}`,
    data.allow_local_vlm
      ? '本地视觉：允许（档 2 及以上且未开启游戏共存）'
      : `本地视觉：已拦截 · ${data.local_vlm_block_reason || ''}`,
  ];
  const recOcr = rec.ocr && rec.ocr.summary ? rec.ocr.summary : '—';
  const recVision = rec.recommended && rec.recommended.model
    ? `推荐视觉模型：${rec.recommended.model} ${rec.recommended.quant || ''}`.trim()
    : '视觉建议：免费云端视觉池';
  lines.push(`推荐 OCR：${recOcr} · ${recVision}`);
  $('hardwareStatus').textContent = lines.join('\n');
  const tierSelect = $('hardwareTierSelect');
  if (tierSelect) tierSelect.value = data.manual_tier === null || data.manual_tier === undefined ? 'auto' : String(data.manual_tier);
  if ($('gameCoexistToggle')) $('gameCoexistToggle').checked = Boolean(data.game_coexist);
  const manual = data.manual_tier;
  const low = !profile.is_discrete || Number(profile.vram_gib || 0) < 3.5 || Number(data.auto_tier) < 2;
  if ($('hardwareRiskWarning')) $('hardwareRiskWarning').hidden = !(typeof manual === 'number' && manual >= 2 && low);
  if ($('hardwareGateHint')) $('hardwareGateHint').textContent = data.allow_local_vlm ? '本地视觉：放行' : '本地视觉：已拦截';
}

export async function loadHardwareInfo(refresh = false) {
  const box = $('hardwareStatus');
  if (!box) return hardwareInfo;
  if (hardwareInfo && !refresh) {
    renderHardwareInfo(hardwareInfo);
    return hardwareInfo;
  }
  if (hardwareLoading) return hardwareInfo;
  hardwareLoading = true;
  try {
    box.textContent = '正在探测显卡、显存与推荐档位…';
    const resp = await fetch('/api/hardware' + (refresh ? '?refresh=1' : ''), { cache: 'no-store', signal: AbortSignal.timeout(20000) });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok || !data.ok) {
      box.textContent = (resp.status === 403 || resp.status === 401)
        ? '硬件探测仅限本机设置中心使用。'
        : `硬件探测暂不可用：${data.error || ('HTTP ' + resp.status)}`;
      return hardwareInfo;
    }
    hardwareInfo = data;
    renderHardwareInfo(data);
    return data;
  } catch (err) {
    box.textContent = '硬件探测暂不可用：' + (err && err.message ? err.message : '网络错误');
    return hardwareInfo;
  } finally {
    hardwareLoading = false;
  }
}

async function saveHardwarePreferences(manualTier, gameCoexist) {
  const controls = [$('hardwareTierSelect'), $('gameCoexistToggle'), $('applyHardwareBtn')].filter(Boolean);
  controls.forEach((el) => { el.disabled = true; });
  try {
    const resp = await fetch('/api/hardware', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ manual_tier: manualTier, game_coexist: gameCoexist }),
    });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok || !data.ok) throw new Error(data.error || ('HTTP ' + resp.status));
    hardwareInfo = data;
    renderHardwareInfo(data);
    return data;
  } catch (err) {
    if (hardwareInfo) renderHardwareInfo(hardwareInfo);
    if ($('hardwareStatus')) $('hardwareStatus').textContent += '\n保存失败：' + (err && err.message ? err.message : '网络错误');
    return null;
  } finally {
    controls.forEach((el) => { el.disabled = false; });
  }
}

export async function saveHardwareControls() {
  const raw = $('hardwareTierSelect') ? $('hardwareTierSelect').value : 'auto';
  const manualTier = raw === 'auto' ? null : Number(raw);
  await saveHardwarePreferences(manualTier, Boolean($('gameCoexistToggle') && $('gameCoexistToggle').checked));
}

export async function applyHardwareRecommendation() {
  const data = await saveHardwarePreferences(null, Boolean($('gameCoexistToggle') && $('gameCoexistToggle').checked));
  if (!data) return;
  const rec = data.recommendation || {};
  const ocr = rec.ocr || {};
  if ($('ocrToggle')) $('ocrToggle').checked = true;
  if ($('ocrFields')) $('ocrFields').hidden = false;
  if ($('ocrDevice')) $('ocrDevice').value = ocr.mode === 'cpu' ? 'cpu' : 'auto';
  state.params.ocrThreads = ocr.threads === 'limited' ? 2 : 4;
  if (!data.allow_local_vlm) {
    if (state.vlmSource === 'manual') {
      state.vlmSourceTouched = true;
      setVlmSourceUI(state.poolVisionCount > 0 ? 'pool' : 'off');
    }
  } else if (state.vlmSource === 'off') {
    state.vlmSourceTouched = true;
    setVlmSourceUI('manual');
    if ($('vlmUrlInput') && !$('vlmUrlInput').value.trim()) $('vlmUrlInput').value = 'http://127.0.0.1:1234/v1';
    if ($('vlmModelInput')) $('vlmModelInput').value = String((rec.recommended && rec.recommended.model) || 'qwen3.5-9b').toLowerCase();
  }
  if ($('vlmNoThinkToggle')) $('vlmNoThinkToggle').checked = true;
  renderParams();
  updateStatusPills();
  savePreferences();
  if ($('hardwareStatus')) {
    $('hardwareStatus').textContent += `\n已应用推荐参数：OCR ${ocr.mode === 'cpu' ? '纯 CPU' : '自动设备'} / ${state.params.ocrThreads} 线程；本地视觉${data.allow_local_vlm ? '放行' : '保持拦截'}。`;
  }
}
