(() => {
  'use strict';

  const COOKIE_STORAGE_KEY = 'vie_cookies_file';

  const PRESETS = {
    fast: {
      fps: 0.5,
      diff: 0.16,
      blur: 25,
      batchSize: 4,
      desc: '速度：极快 · 细节：基础｜适合长视频快速摸底、口播类少变动画面',
    },
    balanced: {
      fps: 1.0,
      diff: 0.12,
      blur: 35,
      batchSize: 4,
      desc: '速度：快 · 细节：清晰｜日常 B 站/YouTube 视频首选',
    },
    fine: {
      fps: 2.0,
      diff: 0.06,
      blur: 45,
      batchSize: 2,
      desc: '速度：较慢 · 细节：极细｜适合 PPT、高密度文字与快节奏剪辑',
    },
    custom: {
      desc: '自定义档位｜已手动微调参数，点击极速/均衡/精细可一键回填',
    },
  };

  const DEFAULT_PARAMS = {
    fps: PRESETS.balanced.fps,
    diff: PRESETS.balanced.diff,
    blur: PRESETS.balanced.blur,
    batchSize: PRESETS.balanced.batchSize,
    biliThreads: 8,
    commentLimit: 25,
    subReplyLimit: 20,
    ocrThreads: 4,
    vlmBatches: 16,
    glassBlur: 20,
    glowStrengthLight: 85,
    glowStrengthDark: 50,
    surfaceShadowDepth: 100,
    shadowDepth: 60,
  };

  const PARAM_SPECS = {
    fps: { min: 0.5, max: 5.0, step: 0.5, decimals: 1, el: 'valFps' },
    diff: { min: 0.01, max: 0.5, step: 0.01, decimals: 2, el: 'valDiff' },
    blur: { min: 0, max: 200, step: 5, decimals: 0, el: 'valBlur' },
    batchSize: { min: 1, max: 9, step: 1, decimals: 0, el: 'valBatch' },
    biliThreads: { min: 1, max: 16, step: 1, decimals: 0, el: 'valBiliThreads' },
    commentLimit: { min: 5, max: 50, step: 5, decimals: 0, el: 'valCommentLimit' },
    subReplyLimit: { min: 0, max: 100, step: 5, decimals: 0, el: 'valSubReplyLimit' },
    ocrThreads: { min: 1, max: 12, step: 1, decimals: 0, el: 'valOcrThreads' },
    vlmBatches: { min: 4, max: 40, step: 1, decimals: 0, el: 'valVlmBatches' },
    glassBlur: { min: 0, max: 36, step: 2, decimals: 0, el: 'valGlassBlur' },
    glowStrengthLight: { min: 0, max: 100, step: 10, decimals: 0, el: 'valGlowStrengthLight' },
    glowStrengthDark: { min: 0, max: 100, step: 10, decimals: 0, el: 'valGlowStrengthDark' },
    surfaceShadowDepth: { min: 0, max: 100, step: 10, decimals: 0, el: 'valSurfaceShadowDepth' },
    shadowDepth: { min: 0, max: 100, step: 10, decimals: 0, el: 'valShadowDepth' },
  };

  const PREFS_STORAGE_KEY = 'vie_prefs_v1';
  const APPEARANCE_FIELDS = [
    ['data-scheme', 'data-page-scheme', 'dark'],
    ['data-texture', 'data-capsule-theme', 'proglow'],
    ['data-bg-choice', 'data-bg-style', 'mesh'],
    ['data-glow', 'data-glow-color', 'blue'],
    ['data-press-choice', 'data-press-style', 'glow-inset'],
    ['data-status-choice', 'data-status-motion', 'typing'],
    ['data-pull-choice', 'data-pull-mode', 'hover'],
  ];

  const getAiSetupPrompt = () => [
    '请帮我配置当前目录的 video_intel_extract 免费 API 轮换池（零硬编码密钥、不上传任何隐私文件）：',
    '1. 确认 .gitignore 已包含 api_pool.local.json、.env 与 cookies.txt；',
    '2. 参考 api_pool.example.json 生成本地私有 api_pool.local.json，引导我依次获取并填入我自己的免费 API Key（推荐智谱 glm-4.6v-flash / glm-4.7-flash、Google AI Studio gemini-3.5-flash-lite、OpenRouter free、Groq 等）；',
    '3. 默认将 global_thinking_mode 设为 "off" 以提速省额，并把已填 Key 的节点 enabled 设为 true；',
    `4. 运行本地 ${window.location.origin}/api/pool 确认返回全脱敏（无明文 Key），再逐个用 /api/pool/test 探测连通性并汇报延迟与状态。`,
  ].join('\n');

  const state = {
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
    poolEnabledCount: 0,
    poolVisionCount: 0,
    poolConfig: { global_thinking_mode: 'off', nodes: [], presets: [] },
  };

  const $ = (id) => document.getElementById(id);

  const enterTimers = new WeakMap();
  function markEntering(el) {
    if (!el) return;
    el.classList.add('is-entering');
    clearTimeout(enterTimers.get(el));
    enterTimers.set(el, setTimeout(() => el.classList.remove('is-entering'), 260));
  }
  function clearEntering(el) {
    if (!el) return;
    clearTimeout(enterTimers.get(el));
    el.classList.remove('is-entering');
  }

  function setError(msg) {
    const el = $('errorBanner');
    if (!msg) {
      el.hidden = true;
      el.textContent = '';
      return;
    }
    el.textContent = msg;
    el.hidden = false;
  }

  function savePreferences() {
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

  function loadPreferences() {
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

  function syncExportModeUI(mode) {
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

  function updateMarkdownStats(text) {
    const len = String(text || '').length;
    const cntEl = $('mdCharCount');
    if (cntEl) cntEl.textContent = `${len.toLocaleString()} 字`;
    const hint = $('mdLongHint');
    if (hint) hint.hidden = len <= 15000;
  }

  function setChoice(button, active) {
    button.classList.toggle('is-active', active);
    button.setAttribute(button.getAttribute('role') === 'tab' ? 'aria-selected' : 'aria-pressed', String(active));
  }

  function renderParams() {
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

  function setVlmSourceUI(src) {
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

  function updateStatusPills() {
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
    if (poolTxt) poolTxt.textContent = !online ? 'API 池待连接' : `API 池 ${poolCnt} 可用`;
    document.documentElement.dataset.poolReady = String(online && poolCnt > 0);
    $('poolCountBadge').textContent = online ? String(poolCnt) : '–';
    $('pillPool')?.classList.toggle('is-on', online && poolCnt > 0);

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

  function closeQuickPopover() {
    const pop = $('quickPopover');
    if (!pop) return;
    clearEntering(pop);
    pop.hidden = true;
    pop.replaceChildren();
    $('pillQuality')?.setAttribute('aria-expanded', 'false');
    $('pillPreset')?.setAttribute('aria-expanded', 'false');
  }

  function openQuickPopover(anchor, kind) {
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

  let settingsTrigger;
  const settingsTitles = {
    video: '视频提取', subtitles: '字幕与导出', comments: '评论采集', vision: '视觉与模型池',
    appearance: '外观与样式', auth: '登录态与 Cookies'
  };
  function switchSettingsTab(tabName) {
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
  }

  function openSettingsModal(tabName) {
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

  function closeSettingsModal() {
    const modal = $('settingsModal');
    if (!modal || modal.hidden) return;
    modal.hidden = true;
    clearEntering($('vieTooltip'));
    $('vieTooltip').hidden = true;
    document.querySelector('.vie-app').inert = false;
    settingsTrigger?.focus({preventScroll:true});
    $('openSettingsBtn')?.setAttribute('aria-expanded', 'false');
  }

  function normBaseUrl(url) {
    const raw = String(url || '').trim();
    if (!raw) return '';
    try {
      const u = new URL(raw);
      return `${u.protocol.toLowerCase()}//${u.host.toLowerCase()}${u.pathname.replace(/\/+$/, '')}`;
    } catch (_) {
      return raw.replace(/\/+$/, '').toLowerCase();
    }
  }

  function findKeyDonor(targetNode) {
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

  function isAuthUnlocked() {
    const cookieOn = $('cookieToggle').checked;
    const cookiesFile = $('cookiesFileInput').value.trim();
    return cookieOn || Boolean(cookiesFile);
  }

  function updateQualityLockUI() {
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

  function saveCookiesPath(val) {
    try {
      if (val) localStorage.setItem(COOKIE_STORAGE_KEY, val);
      else localStorage.removeItem(COOKIE_STORAGE_KEY);
    } catch (_) {
      // ignore storage errors
    }
  }

  function applyCookieSelection(item, tipPrefix) {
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

  function showCookieMessage(text, tone) {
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

  async function scanLocalCookies() {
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

  async function importCookieText(rawText) {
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

  async function pasteCookiesFromClipboard() {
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

  async function importCookieFile(file) {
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

  function detectPreset() {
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

  function renderPresetUI(presetKey) {
    state.preset = presetKey;
    document.querySelectorAll('[data-preset]').forEach((b) => {
      const active = b.dataset.preset === presetKey;
      setChoice(b, active);

    });
    $('presetDescCard').textContent = (PRESETS[presetKey] || PRESETS.custom).desc;
    updateStatusPills();
  }

  function bindTooltips() {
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

  function syncAppearanceControls(reset = false) {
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

  function previewPressChoice(btn) {
    if (window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches) return;
    clearTimeout(btn._pressPreviewTimer);
    requestAnimationFrame(() => {
      btn.classList.add('is-pressed');
      btn._pressPreviewTimer = setTimeout(() => btn.classList.remove('is-pressed'), 320);
    });
  }

  let prismSweepTimer;
  let ambientGhostTimer;
  function triggerPrismSweep() {
    if (window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches) return;
    const root = document.documentElement;
    root.classList.remove('vie-prism-sweep');
    void root.offsetWidth;
    root.classList.add('vie-prism-sweep');
    clearTimeout(prismSweepTimer);
    prismSweepTimer = setTimeout(() => root.classList.remove('vie-prism-sweep'), 320);
  }

  function crossfadeAmbient(change) {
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

  function initSegmentedIndicators() {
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

  function bindThemeControls() {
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

  function bindInputModeControls() {
    const modeBtns = document.querySelectorAll('[data-input-mode]');
    modeBtns.forEach((btn) => {
      btn.addEventListener('click', () => {
        const mode = btn.dataset.inputMode;
        state.inputMode = mode;
        modeBtns.forEach((b) => {
          const active = b === btn;
          setChoice(b, active);

        });
        $('inputPaneUrl').hidden = mode !== 'url';
        $('inputPaneLocal').hidden = mode !== 'local';
        if (mode === 'url') requestAnimationFrame(updateUrlTools);
        setError('');
      });
    });

    document.querySelectorAll('[data-quality]').forEach((btn) => {
      btn.addEventListener('click', () => {
        state.quality = btn.dataset.quality;
        document.querySelectorAll('[data-quality]').forEach((b) => setChoice(b, b === btn));
        const tip = $('qualityInlineTip');
        if (tip) tip.hidden = !(btn.dataset.needsAuth === 'true' && !isAuthUnlocked());
        updateStatusPills();
        savePreferences();
      });
    });

    document.querySelectorAll('[data-browser]').forEach((btn) => {
      btn.addEventListener('click', () => {
        state.browser = btn.dataset.browser;
        document.querySelectorAll('[data-browser]').forEach((b) => setChoice(b, b === btn));
        updateStatusPills();
        savePreferences();
      });
    });

    document.querySelectorAll('[data-bili-cdn]').forEach((btn) => {
      btn.addEventListener('click', () => {
        state.biliCdn = btn.dataset.biliCdn;
        document.querySelectorAll('[data-bili-cdn]').forEach((b) => setChoice(b, b === btn));
        $('biliThreadsWrap').hidden = state.biliCdn === 'native';
        savePreferences();
      });
    });

    document.querySelectorAll('[data-comment-sort]').forEach((btn) => {
      btn.addEventListener('click', () => {
        state.commentSort = btn.dataset.commentSort;
        document.querySelectorAll('[data-comment-sort]').forEach((b) => setChoice(b, b === btn));
        savePreferences();
      });
    });

    document.querySelectorAll('[data-preset]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const key = btn.dataset.preset;
        if (key === 'custom') {
          renderPresetUI('custom');
          savePreferences();
          return;
        }
        const p = PRESETS[key];
        if (!p) return;
        state.params.fps = p.fps;
        state.params.diff = p.diff;
        state.params.blur = p.blur;
        state.params.batchSize = p.batchSize;
        renderParams();
        renderPresetUI(key);
        savePreferences();
      });
    });

    document.querySelectorAll('[data-sub-priority]').forEach((btn) => {
      btn.addEventListener('click', () => {
        state.subtitlePriority = btn.dataset.subPriority;
        document.querySelectorAll('[data-sub-priority]').forEach((b) => setChoice(b, b === btn));
        savePreferences();
      });
    });

    document.querySelectorAll('[data-export-mode-pref]').forEach((btn) => {
      btn.addEventListener('click', () => {
        syncExportModeUI(btn.dataset.exportModePref);
        savePreferences();
      });
    });

    document.querySelectorAll('[data-export-mode]').forEach((btn) => {
      btn.addEventListener('click', () => {
        syncExportModeUI(btn.dataset.exportMode);
        savePreferences();
      });
    });

    ['dedupRollingToggle', 'removeWatermarkToggle', 'cornerPixelMaskToggle', 'autoCleanupToggle', 'vlmNoThinkToggle'].forEach((id) => {
      $(id)?.addEventListener('change', savePreferences);
    });
    $('aiFilterDefaultToggle')?.addEventListener('change', (e) => {
      if ($('aiFilterOnRefetch')) $('aiFilterOnRefetch').checked = e.target.checked;
      savePreferences();
    });

    document.querySelectorAll('[data-vlm-mode]').forEach((btn) => {
      btn.addEventListener('click', () => {
        state.vlmMode = btn.dataset.vlmMode;
        document.querySelectorAll('[data-vlm-mode]').forEach((b) => setChoice(b, b === btn));
        savePreferences();
      });
    });

    $('fetchCommentsToggle').addEventListener('change', (e) => {
      $('commentOptions').hidden = !e.target.checked;
      updateStatusPills();
      savePreferences();
    });

    $('ocrDevice').addEventListener('change', savePreferences);
    $('ocrCls').addEventListener('change', savePreferences);
    $('ocrToggle').addEventListener('change', (e) => {
      $('ocrFields').hidden = !e.target.checked;
      updateStatusPills();
      savePreferences();
    });

    document.querySelectorAll('[data-vlm-source]').forEach((btn) => {
      btn.addEventListener('click', () => {
        state.vlmSourceTouched = true;
        setVlmSourceUI(btn.dataset.vlmSource);
        savePreferences();
      });
    });

    $('cookieToggle').addEventListener('change', (e) => {
      $('cookiePicker').hidden = !e.target.checked;
      updateQualityLockUI();
    });

    $('cookiesFileInput').addEventListener('input', (e) => {
      saveCookiesPath(e.target.value.trim());
      updateQualityLockUI();
    });

    $('cookiesFileInput').addEventListener('paste', (e) => {
      const pasted = e.clipboardData ? e.clipboardData.getData('text') : '';
      if (pasted && (/^\s*[\[{]/.test(pasted) || pasted.includes('\n') || pasted.includes('\t') || pasted.toLowerCase().includes('# netscape'))) {
        e.preventDefault();
        importCookieText(pasted);
      }
    });

    $('pasteCookiesBtn').addEventListener('click', pasteCookiesFromClipboard);
    $('confirmCookiePasteBtn').addEventListener('click', () => importCookieText($('cookiePasteInput').value));
    $('scanCookiesBtn').addEventListener('click', scanLocalCookies);
    $('importCookiesBtn').addEventListener('click', () => $('cookiesFilePicker').click());
    $('cookiesFilePicker').addEventListener('change', (e) => {
      if (e.target.files && e.target.files[0]) importCookieFile(e.target.files[0]);
      e.target.value = '';
    });

    const cookieDrop = $('cookieDropZone');
    cookieDrop.addEventListener('dragover', (e) => {
      e.preventDefault();
      cookieDrop.classList.add('is-dragover');
    });
    cookieDrop.addEventListener('dragleave', () => cookieDrop.classList.remove('is-dragover'));
    cookieDrop.addEventListener('drop', (e) => {
      e.preventDefault();
      cookieDrop.classList.remove('is-dragover');
      if (e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files[0]) {
        importCookieFile(e.dataTransfer.files[0]);
      }
    });

    $('videoUrlInput').addEventListener('keydown', (e) => {
      if (e.key === 'Enter' && !e.shiftKey && !e.isComposing && !$('runBtn').disabled) {
        e.preventDefault();
        startExtract();
      }
    });
  }

  function bindDropzone(zoneId, inputId, nameId, hintId, kind) {
    const zone = $(zoneId);
    const input = $(inputId);

    const applyFile = (file) => {
      if (!file) return;
      if (kind === 'video') state.videoFile = file;
      else state.subFile = file;
      $(nameId).textContent = file.name;
      $(hintId).textContent = `${(file.size / 1024 / 1024).toFixed(2)} MB`;
      zone.classList.add('is-selected');
      setError('');
    };

    zone.addEventListener('click', () => input.click());
    zone.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' || e.key === ' ') {
        e.preventDefault();
        input.click();
      }
    });
    input.addEventListener('change', () => applyFile(input.files[0]));
    zone.addEventListener('dragover', (e) => { e.preventDefault(); zone.classList.add('is-dragover'); });
    zone.addEventListener('dragleave', () => zone.classList.remove('is-dragover'));
    zone.addEventListener('drop', (e) => {
      e.preventDefault();
      zone.classList.remove('is-dragover');
      if (e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files[0]) {
        applyFile(e.dataTransfer.files[0]);
      }
    });
  }

  let lastPageScrollAt = 0;
  document.addEventListener('scroll', () => { lastPageScrollAt = performance.now(); }, { capture: true, passive: true });

  const WHEEL_HOVER_MS = 300;
  const WHEEL_SCROLL_GUARD_MS = 260;
  const WHEEL_COOLDOWN_MS = 210;
  const WHEEL_ACTIVE_MS = 550;

  function clampWheelDelta(event) {
    const raw = Number(event.deltaY) || 0;
    if (!Number.isFinite(raw)) return 0;
    return event.deltaMode === 1 ? raw * 16 : event.deltaMode === 2 ? raw * 120 : raw;
  }

  function bindWheelAdjust(el, onStep) {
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

  function wheelHintIcon(extraClass) {
    const tpl = $('stepWheelIcon');
    if (!tpl) return null;
    const icon = tpl.content.firstElementChild.cloneNode(true);
    if (extraClass) {
      icon.classList.remove('vie-step-wheel');
      icon.classList.add(extraClass);
    }
    return icon;
  }

  function wheelNext(list, current, direction) {
    const index = Math.max(0, list.indexOf(current));
    return list[(index + (direction > 0 ? 1 : list.length - 1)) % list.length];
  }

  function bindSteppers() {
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

  function bindTabs() {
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

  function cleanLogMessage(raw) {
    return String(raw || '').replace(/^\[\d+\/\d+\]\s*/, '');
  }

  // 状态条保留一行，日志正文只在打开时构建，不抢用户查看旧记录的滚动位置。
  let taskLogs = [], localLogs = [], latestStatus = '';
  function renderLogBox() {
    const box = $('logBox');
    if (box.inert) return;
    const follow = box.scrollHeight - box.scrollTop - box.clientHeight < 12;
    const lines = [...taskLogs, ...localLogs].sort((a,b) => a.ts.localeCompare(b.ts));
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

  let statusFrame;
  const reducedStatusMotion = matchMedia('(prefers-reduced-motion: reduce)');
  function finishStatus() {
    cancelAnimationFrame(statusFrame);
    const line = $('logStatus');
    line.classList.remove('is-typing');
    if (latestStatus) line.textContent = latestStatus;
  }

  function showStatus(text, direct = false) {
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

  function appendLogs(logs) {
    if (!logs?.length) return;
    const prev = taskLogs.at(-1), last = logs.at(-1);
    const changed = !prev || prev.ts !== last.ts || prev.message !== last.message || taskLogs.length !== logs.length;
    taskLogs = logs;
    if (!changed) return;
    const text = cleanLogMessage(last.message);
    if (latestStatus === text) renderLogBox();
    else showStatus(text);
  }

  function appendLocalLog(message) {
    localLogs.push({ts: new Date().toTimeString().slice(0,8), message});
    if (localLogs.length > 240) localLogs.shift();
    showStatus(message);
  }

  function bindDisclosureHover(container) {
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

  function bindLogs() {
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

  function startElapsedTimer() {
    stopElapsedTimer();
    state.startedAtMs = Date.now();
    $('progressElapsed').textContent = '0.0s';
    state.elapsedTimer = setInterval(() => {
      const sec = (Date.now() - state.startedAtMs) / 1000;
      $('progressElapsed').textContent = `${sec.toFixed(1)}s`;
    }, 200);
  }

  function stopElapsedTimer(finalSec) {
    if (state.elapsedTimer) {
      clearInterval(state.elapsedTimer);
      state.elapsedTimer = null;
    }
    if (typeof finalSec === 'number' && Number.isFinite(finalSec)) {
      $('progressElapsed').textContent = `总 ${finalSec.toFixed(1)}s`;
    }
  }

  function resetResultView(placeholderText) {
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

  function getActiveSubtitles() {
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
  const review = { frames: [], times: [], captions: [], starts: [], index: -1, active: null, starred: new Set() };
  const framePercent = i => (i + 0.5) * 100 / review.frames.length;

  function resetCueStars() {
    review.starred.clear();
    $('onlyKeyCues').checked = false;
    $('onlyKeyCues').disabled = true;
  }

  function renderFrameAnchors() {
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

  function clockLabel(sec) {
    const n = Math.max(0, Math.floor(Number(sec) || 0));
    const pad = x => String(x).padStart(2, '0');
    return (n >= 3600 ? pad(Math.floor(n / 3600)) + ':' : '') +
      pad(Math.floor(n / 60) % 60) + ':' + pad(n % 60);
  }

  function floorFrameIndex(times, targetSec) {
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

  function closeSubMoreMenu() {
    const menu = $('subMoreMenu');
    const btn = $('subMoreBtn');
    if (menu) menu.hidden = true;
    if (btn) btn.setAttribute('aria-expanded', 'false');
  }

  function switchFrameNoteTab(tabName) {
    const next = tabName === 'meta' ? 'meta' : 'summary';
    document.querySelectorAll('[data-frame-note-tab]').forEach((b) => {
      setChoice(b, b.dataset.frameNoteTab === next);
    });
    if ($('frameNoteSummary')) $('frameNoteSummary').hidden = next !== 'summary';
    if ($('frameNoteMeta')) $('frameNoteMeta').hidden = next !== 'meta';
    updateFrameNoteExpandState();
  }

  function updateFrameNoteExpandState() {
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

  function toggleFrameNoteExpanded() {
    const content = $('frameNoteContent');
    if (!content || !$('frameNoteCard').classList.contains('is-expandable')) return;
    content.classList.toggle('is-expanded');
    updateFrameNoteExpandState();
  }

  function nearestIndex(times, time, intervals) {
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

  function nearestCaptionWithin(starts, time, intervals, maxGapSec = 4.0) {
    const idx = nearestIndex(starts, time, intervals);
    if (idx < 0 || !intervals || !intervals[idx]) return -1;
    const item = intervals[idx];
    const st = Number(starts[idx]) || 0;
    const en = Number.isFinite(Number(item.end_sec)) ? Math.max(st, Number(item.end_sec)) : st + 1.5;
    if (time >= st && time <= en) return idx;
    const gap = time < st ? st - time : time - en;
    return gap <= maxGapSec ? idx : -1;
  }

  function highlightCaption(i, scroll = true) {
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

  function showFrame(index, caption = null) {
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

  function renderFrameRail(input) {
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

  function cueIsStarred(cue) {
    return cue.parts.some(({ key }) => review.starred.has(key));
  }

  function updateCueMarks() {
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

  function renderSubtitles() {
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

  function bindReview() {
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

  function buildTreeDom(nodes, depth) {
    const branch = document.createElement('div');
    branch.className = 'vie-tree-branch';
    for (const node of nodes || []) {
      const wrap = document.createElement('div');
      wrap.className = 'vie-tree-node';

      const line = document.createElement('div');
      line.className = node.is_missing ? 'vie-tree-line is-missing' : 'vie-tree-line';

      const author = document.createElement('strong');
      author.textContent = node.author || '匿名';
      line.append(author);

      if (node.is_up) {
        const up = document.createElement('span');
        up.className = 'vie-meta-pill';
        up.style.marginLeft = '5px';
        up.textContent = 'UP主';
        line.append(up);
      }
      if (node.is_louzhu) {
        const lz = document.createElement('span');
        lz.className = 'vie-meta-pill is-neutral';
        lz.style.marginLeft = '5px';
        lz.textContent = '楼主';
        line.append(lz);
      }

      if (!node.is_missing) {
        const meta = document.createElement('span');
        meta.className = 'vie-tree-meta';
        meta.textContent = `赞 ${Number(node.likes || 0)}${node.location ? ` · ${node.location}` : ''}`;
        line.append(meta);
      }

      const content = document.createTextNode(`：${node.content || ''}`);
      line.append(content);
      wrap.append(line);

      if (Array.isArray(node.children) && node.children.length > 0 && depth < 8) {
        wrap.append(buildTreeDom(node.children, depth + 1));
      }
      branch.append(wrap);
    }
    return branch;
  }

  function renderComments(comments) {
    const list = $('commentList');
    const empty = $('commentsEmpty');
    const all = Array.isArray(comments) ? comments : [];
    const shown = state.commentFilter === 'ai' ? all.filter((c) => c.ai_keep !== false) : all;
    if (!shown.length) {
      list.replaceChildren();
      empty.hidden = false;
      empty.textContent = all.length > 0
        ? '当前 AI 精选筛选结果为空，可切回「全部原始评论」或调整免费 API 节点重筛。'
        : '暂无热门评论（可能为非 B 站视频、游客受限、评论区关闭或触发风控跳过；可点击上方「重新爬取评论」）。';
      return;
    }

    empty.hidden = true;
    const cards = shown.map((c) => {
      const card = document.createElement('article');
      card.className = c.ai_keep === false ? 'vie-comment-card is-filtered' : 'vie-comment-card';

      const head = document.createElement('div');
      head.className = 'vie-comment-head';

      const author = document.createElement('span');
      author.className = 'vie-comment-author';
      author.textContent = c.author || '匿名';
      head.append(author);

      if (c.is_top) {
        const topPill = document.createElement('span');
        topPill.className = 'vie-meta-pill';
        topPill.textContent = '置顶';
        head.append(topPill);
      }
      if (c.is_up) {
        const upPill = document.createElement('span');
        upPill.className = 'vie-meta-pill';
        upPill.textContent = 'UP主';
        head.append(upPill);
      }
      if (c.is_featured_thread) {
        const featPill = document.createElement('span');
        featPill.className = 'vie-meta-pill is-featured';
        featPill.textContent = '精品讨论';
        head.append(featPill);
      }
      if (Array.isArray(c.ai_tags)) {
        for (const t of c.ai_tags) {
          const tp = document.createElement('span');
          tp.className = 'vie-meta-pill';
          tp.textContent = String(t);
          head.append(tp);
        }
      }

      const likePill = document.createElement('span');
      likePill.className = 'vie-meta-pill is-neutral';
      likePill.textContent = `赞 ${Number(c.likes || 0)}`;
      head.append(likePill);

      const rcount = Number(c.rcount || 0);
      const fetched = Number(c.fetched_replies || (Array.isArray(c.replies) ? c.replies.length : 0));
      if (rcount > 0) {
        const rcPill = document.createElement('span');
        rcPill.className = 'vie-meta-pill is-neutral';
        rcPill.textContent = `共 ${rcount} 条回复（已抓 ${fetched} 条）`;
        head.append(rcPill);
      }

      if (c.location) {
        const locSpan = document.createElement('span');
        locSpan.className = 'vie-muted-inline';
        locSpan.textContent = c.location;
        head.append(locSpan);
      }

      const body = document.createElement('p');
      body.className = 'vie-comment-body';
      body.textContent = c.content || '';
      card.append(head, body);
      if (c.ai_reason) {
        const rp = document.createElement('div');
        rp.className = 'vie-ai-reason';
        rp.textContent = `AI 筛选说明：${c.ai_reason}`;
        card.append(rp);
      }

      const treeData = Array.isArray(c.reply_tree) && c.reply_tree.length > 0
        ? c.reply_tree
        : (Array.isArray(c.replies) ? c.replies : []);

      if (treeData.length > 0) {
        const treeWrap = buildTreeDom(treeData, 1);
        if (treeData.length > 4) {
          treeWrap.hidden = true;
          const toggle = document.createElement('button');
          toggle.type = 'button';
          toggle.className = 'vie-tree-toggle';
          toggle.textContent = `展开对话树（${treeData.length} 个分支 / ${fetched} 条已抓）`;
          toggle.addEventListener('click', () => {
            treeWrap.hidden = !treeWrap.hidden;
            toggle.textContent = treeWrap.hidden
              ? `展开对话树（${treeData.length} 个分支 / ${fetched} 条已抓）`
              : '收起对话树';
          });
          card.append(toggle, treeWrap);
        } else {
          card.append(treeWrap);
        }
      }
      return card;
    });

    list.replaceChildren(...cards);
  }

  function renderResults(result) {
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

  async function uploadFile(file, kind) {
    const url = `/api/upload?kind=${encodeURIComponent(kind)}&filename=${encodeURIComponent(file.name)}`;
    const resp = await fetch(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/octet-stream' },
      body: file,
    });
    const data = await resp.json();
    if (!resp.ok || !data.ok) throw new Error(data.error || `上传失败 (${resp.status})`);
    return data.upload_id;
  }

  function pollJob(jobId) {
    clearTimeout(state.pollTimer);
    let failures = 0;
    function finish(label, elapsed) {
      state.pollTimer = null;
      stopElapsedTimer(elapsed);
      if (label) $('progressElapsed').textContent = label;
      $('runBtn').disabled = false;
      $('runBtnLabel').textContent = '开始提取';
      $('stopBtn').hidden = true;
      $('stopBtn').disabled = false;
      $('skipVlmBtn').hidden = true;
      $('skipVlmBtn').disabled = false;
    }

    // 每次只保留一个进度请求，断线重查原任务，不重复提交。
    async function tick() {
      if (state.currentJobId !== jobId) return;
      let retry = true;
      try {
        const resp = await fetch('/api/jobs/' + jobId, {signal: AbortSignal.timeout(12000)});
        retry = resp.status >= 500 || resp.status === 408;
        if (!resp.ok) throw new Error('状态查询失败 HTTP ' + resp.status);
        const data = await resp.json();
        if (state.currentJobId !== jobId) return;
        if (!data.ok) throw new Error(data.error || '查询任务失败');
        if (failures) setError('');
        failures = 0;
        $('progressPct').textContent = data.percent + '%';
        $('progressFill').style.width = data.percent + '%';
        $('progressFill').parentElement.setAttribute('aria-valuenow', String(data.percent));
        appendLogs(data.logs);
        if (data.ocr_device) $('healthText').textContent = data.ocr_device;
        $('skipVlmBtn').hidden = !(data.can_skip_vlm && data.status === 'running');
        if (data.vlm_cooling_down) showStatus('视觉模型冷却中，可跳过识图');
        if (data.status === 'done') {
          finish('', data.result?.timings?.total_sec);
          renderResults(data.result);
          complete(jobId);
          const frames = data.result.keyframes || [];
          const n = frames.filter(f => f.visual_desc?.trim()).length;
          const vision = data.result.vision;
          const note = n ? '识图 ' + n + '/' + frames.length + ' 帧'
            : (vision?.status === 'failed' ? '识图失败' : '识图跳过') + (vision?.reason ? ' · ' + vision.reason : '');
          showStatus('已完成 · ' + note);
          if (vision && vision.status !== 'skipped') loadPoolConfig(true);
        } else if (data.status === 'cancelled' || data.status === 'error') {
          const stopped = data.status === 'cancelled';
          finish(stopped ? '已中止' : '失败');
          appendLocalLog(stopped ? '已中止' : data.error || '提取失败');
          setError(stopped ? '任务已中止。' : data.error || '提取失败');
        } else {
          state.pollTimer = setTimeout(tick, 650);
        }
      } catch (err) {
        if (state.currentJobId !== jobId) return;
        if (retry && failures < 4) {
          const wait = 2 ** failures++;
          setError('进度连接中断，' + wait + ' 秒后重连（' + failures + '/4）');
          state.pollTimer = setTimeout(tick, wait * 1000);
        } else {
          finish('异常');
          appendLocalLog('进度连接异常');
          setError(err.message + '。后台任务可能仍在运行，请勿重复提交。');
        }
      }
    }
    tick();
  }

  async function startExtract() {
    setError('');
    const raw = $('videoUrlInput').value.trim();
    const links = extractVideoLinks(raw);
    const videoUrlVal = links[0] || raw;
    const videoPathVal = $('videoPathInput').value.trim();

    if (state.inputMode === 'url') {
      if (!videoUrlVal) {
        setError('请先粘贴视频链接或 B 站 BV 号。');
        return;
      }
    } else if (!state.videoFile && !videoPathVal) {
      setError('请先选择本地视频文件，或填写本地视频路径。');
      return;
    }

    const runBtn = $('runBtn');
    runBtn.disabled = true;
    $('runBtnLabel').textContent = '处理中...';
    $('progressFill').parentElement.setAttribute('aria-valuenow', '0');
    $('progressPct').textContent = '0%';
    $('progressFill').style.width = '0%';
    taskLogs = [];
    localLogs = [];
    showStatus('正在准备任务…');
    startElapsedTimer();
    resetResultView('等待本次任务产出...');

    try {
      const payload = {
        fps: state.params.fps,
        diff: state.params.diff,
        blur: state.params.blur,
        batch_size: state.params.batchSize,
        ocr_enabled: $('ocrToggle').checked,
        ocr_threads: state.params.ocrThreads,
        ocr_device: $('ocrDevice').value,
        use_cls: $('ocrCls').checked,
        ocr_max_width: 1280,
        vlm_source: state.vlmSource,
        vlm_enabled: state.vlmSource === 'manual',
        vlm_url: $('vlmUrlInput').value.trim(),
        vlm_model: $('vlmModelInput').value.trim(),
        vlm_key: $('vlmKeyInput').value.trim(),
        vlm_prompt_mode: state.vlmMode,
        vlm_no_think: $('vlmNoThinkToggle').checked,
        subtitle_priority: state.subtitlePriority,
        dedup_rolling_subs: $('dedupRollingToggle') ? $('dedupRollingToggle').checked : true,
        remove_watermarks: $('removeWatermarkToggle') ? $('removeWatermarkToggle').checked : true,
        corner_pixel_mask: $('cornerPixelMaskToggle') ? $('cornerPixelMaskToggle').checked : true,
        export_mode: state.exportMode,
        max_vlm_batches: state.params.vlmBatches,
      };

      if (state.inputMode === 'url') {
        payload.video_url = videoUrlVal;
        if (links.length > 1) payload.video_urls = links;
        payload.quality = state.quality;
        payload.bili_cdn = state.biliCdn;
        payload.bili_threads = state.params.biliThreads;
        payload.fetch_comments = $('fetchCommentsToggle').checked;
        payload.comment_sort = state.commentSort;
        payload.comment_limit = state.params.commentLimit;
        payload.sub_reply_limit = state.params.subReplyLimit;
        payload.auto_cleanup_video = $('autoCleanupToggle').checked;
        payload.browser_cookies = $('cookieToggle').checked ? state.browser : 'none';
        payload.cookies_file = $('cookiesFileInput').value.trim();
      } else {
        if (state.videoFile) payload.video_upload_id = await uploadFile(state.videoFile, 'video');
        else payload.video_path = videoPathVal;
        if (state.subFile) payload.subtitle_upload_id = await uploadFile(state.subFile, 'subtitle');
      }

      if (state.remote) {
        delete payload.vlm_key;
        delete payload.vlm_url;
        delete payload.cookies_file;
        delete payload.browser_cookies;
      }
      const resp = await fetch('/api/extract', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });
      const data = await resp.json();
      if (!resp.ok || !data.ok) throw new Error(data.error || `启动失败 (${resp.status})`);
      for (const id of data.job_ids || [data.job_id]) watched.add(id);
      tabs?.postMessage('changed');
      updateQueue();
      state.currentJobId = data.job_id;
      $('stopBtn').hidden = false;
      $('stopBtn').disabled = false;
      showStatus('任务已提交');
      pollJob(data.job_id);
    } catch (err) {
      stopElapsedTimer();
      $('progressElapsed').textContent = '失败';
      appendLocalLog(err.message);
      runBtn.disabled = false;
      $('runBtnLabel').textContent = '开始提取';
      $('stopBtn').hidden = true;
      setError(err.message);
    }
  }

  async function cancelCurrentJob() {
    if (!state.currentJobId) return;
    const btn = $('stopBtn');
    btn.disabled = true;
    try {
      const resp = await fetch(`/api/jobs/${state.currentJobId}/cancel`, { method: 'POST' });
      const data = await resp.json();
      if (!resp.ok || !data.ok) throw new Error(data.error || '取消失败');
      tabs?.postMessage('changed');
      appendLocalLog('已发送停止任务请求，等待当前步骤安全退出...');
    } catch (err) {
      setError(err.message);
      btn.disabled = false;
    }
  }

  const pageVersion = $('versionBadge').textContent.trim();
  const tabs = typeof BroadcastChannel === 'function' ? new BroadcastChannel('vie-queue') : null;
  let checking = false, heartbeat, failures = 0, poolReady = false, poolSynced = false, online = false;

  async function checkHealth() {
    if (checking) return;
    checking = true;
    clearTimeout(heartbeat);
    const pill = $('healthPill');
    const text = $('healthText');
    const recovered = !online;
    try {
      const resp = await fetch('/api/health',{cache:'no-store',signal:AbortSignal.timeout(6000)});
      const data = await resp.json();
      if (!resp.ok || !data.ok) throw new Error();
      online = true;
      failures = 0;
      $('updateShell').hidden = !data.version || data.version === pageVersion;
      if (!$('updateShell').hidden) {
        $('updateShell').textContent = '服务已更新到 '+data.version+'，点击刷新页面';
        navigator.serviceWorker?.getRegistration().then(reg=>reg?.update()).catch(()=>{});
      }
      if (data.remote && !state.remote) {
        state.remote = true;
        $('videoPathInput').hidden = true;
        $('cookiesFileInput').value = '';
        $('cookieToggle').checked = false;
        if (state.vlmSource === 'manual') setVlmSourceUI('off');
        $('autoCleanupToggle').checked = true;
        $('autoCleanupToggle').disabled = true;
        for (const node of document.querySelectorAll(
          '#openPoolBtn,#pillPool,#pillAuth,[data-settings-tab=auth],.vie-pool-divider,[data-vlm-source=manual]')) {
          node.hidden = true;
        }
      }
      text.textContent = data.ocr_device || data.ocr_backend;
      pill.title = (data.ocr_backend || '在线') + ' · ' + (data.ytdlp_available ? 'yt-dlp 就绪' : 'yt-dlp 未装') + ' · 点击重新检测';
      const pool = recovered || !poolSynced ? loadPoolConfig(poolReady) : null;
      if (recovered || data.active_jobs || watched.size || panel === 'queue') updateQueue();
      return pool;
    } catch {
      online = poolSynced = false;
      failures++;
      text.textContent = '服务离线';
      pill.title = '正在重连，点击立即重试';
      clearTimeout(queueTimer);
      updateStatusPills();
    } finally {
      pill.classList.toggle('is-ok',online);
      pill.classList.toggle('is-err',!online);
      checking = false;
      heartbeat = setTimeout(checkHealth,online ? (document.hidden ? 60000 : 25000)
        : Math.min(30000,1000 * 2 ** Math.min(failures-1,5)));
    }
  }

  function bindConnection() {
    $('healthPill').onclick = checkHealth;
    $('updateShell').onclick = () => location.reload();
    window.addEventListener('online',checkHealth);
    document.addEventListener('visibilitychange',()=>{
      if (!document.hidden) checkHealth();
    });
    if (tabs) tabs.onmessage = () => updateQueue();
    if ('serviceWorker' in navigator) {
      navigator.serviceWorker.addEventListener('controllerchange',checkHealth);
      navigator.serviceWorker.addEventListener('message',e=>{
        if (e.data === 'vie-version-check') {
          e.ports[0]?.postMessage(pageVersion);
          checkHealth();
        }
      });
      navigator.serviceWorker.register('/sw.js',{updateViaCache:'none'}).catch(()=>{});
    }
    return checkHealth();
  }

  function restoreSavedCookiePath() {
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

  async function runReextractSubtitles(mode) {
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

  async function runRefetchComments(mode) {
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

  let poolWake;
  function renderPoolBadge(data) {
    state.poolEnabledCount = data.available_count ?? data.enabled_count ?? 0;
    state.poolVisionCount = data.vision_available_count ?? data.vision_enabled_count ?? 0;
    updateStatusPills();
    clearTimeout(poolWake);
    if (data.retry_after_sec > 0) {
      poolWake = setTimeout(() => loadPoolConfig(true), (data.retry_after_sec + 1) * 1000);
    }
  }

  function renderPoolModal() {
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

  async function loadPoolConfig(statusOnly = false) {
    try {
      const resp = await fetch('/api/pool',{cache:'no-store',signal:AbortSignal.timeout(6000)});
      const data = await resp.json();
      if (resp.ok && data.ok && online) {
        poolSynced = true;
        renderPoolBadge(data);
        if (statusOnly) return;
        poolReady = true;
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

  async function savePoolConfigFromModal() {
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

  function bindSubAndCommentAndPoolControls() {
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
        btn.classList.add('is-copied');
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
  }

  function bindDrawerAndPills() {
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

  function bindWheelPickers() {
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
  function sharedVideo(text) {
    const source = String(text || '').trim();
    const link = source.match(/(?:^|[^a-z0-9._/-])((?:https?:\/\/)?(?:(?:www\.|m\.)?(?:bilibili\.com|youtube\.com)|b23\.tv|youtu\.be)\/[a-z0-9%_~.:/?#&=+-]+)/i);
    if (link) {
      const url = link[1].replace(/[.]+$/, '');
      return /^https?:/i.test(url) ? url : 'https://' + url;
    }
    const bv = source.match(/(?:^|[^a-z0-9])bv([a-z0-9]{10})(?![a-z0-9])/i);
    return bv ? 'BV' + bv[1] : '';
  }

  function bindSharing() {
    const input = $('videoUrlInput');
    const pane = $('inputPaneUrl');
    const params = new URLSearchParams(location.search);
    const shared = ['url','text','title'].map(k => sharedVideo(params.get(k))).find(Boolean);
    if (shared) {
      document.querySelector('[data-input-mode=url]').click();
      input.value = shared;
      history.replaceState(null, '', location.pathname);
    }
    const appendLinks = (links, replace = false) => {
      if (!links.length) return false;
      const merged = replace ? links : [...new Set([...extractVideoLinks(input.value), ...links])];
      input.value = merged.join('\n');
      updateUrlTools();
      return true;
    };
    let replaceOnPaste = false;
    $('pasteVideo').addEventListener('pointerdown', () => {
      replaceOnPaste = input.value.length > 0 && input.selectionStart === 0 && input.selectionEnd === input.value.length;
    });
    $('pasteVideo').onclick = async () => {
      try {
        const links = extractVideoLinks(await navigator.clipboard.readText());
        if (!links.length) { setError('剪贴板中未识别到视频链接或 BV 号'); return; }
        const allSelected = replaceOnPaste || (input.value.length > 0 && input.selectionStart === 0 && input.selectionEnd === input.value.length);
        replaceOnPaste = false;
        appendLinks(links, allSelected);
        setError('');
      } catch {
        replaceOnPaste = false;
        input.focus();
        setError('请在输入框内手动粘贴');
      }
    };
    $('copyVideo').onclick = async () => {
      try { await navigator.clipboard.writeText(input.value); setError(''); }
      catch { setError('复制失败，请手动复制输入框内容'); }
    };
    $('clearVideo').onclick = () => {
      input.value = '';
      updateUrlTools();
      setError('');
      input.focus();
    };
    input.addEventListener('input', updateUrlTools);
    window.addEventListener('resize', () => { if (!pane.hidden) syncUrlInputHeight(); }, { passive: true });
    pane.addEventListener('click', async (event) => {
      if (event.target.closest?.('button') || input.value.trim()) return;
      if (!navigator.permissions?.query || !navigator.clipboard?.readText) return;
      try {
        const permission = await navigator.permissions.query({ name: 'clipboard-read' });
        if (permission.state !== 'granted') return;
        const text = await navigator.clipboard.readText();
        if (input.value.trim()) return;
        const links = extractVideoLinks(text);
        if (!links.length) return;
        input.value = links.join('\n');
        updateUrlTools();
        setError('');
      } catch {}
    });
    updateUrlTools();
  }

  // 触屏滚动或取消时及时释放按压态，避免移动端悬停粘住。
  function bindPressFeedback() {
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

  const RECOMMENDED_MODELS = [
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

  function renderRecommendedModels() {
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

  async function refreshLocalModelsStatus() {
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

  function syncUrlInputHeight() {
    const input = $('videoUrlInput');
    if (!input) return;
    if (window.CSS?.supports?.('field-sizing', 'content')) {
      input.style.removeProperty('height');
      return;
    }
    input.style.height = 'auto';
    input.style.height = Math.max(24, Math.min(112, input.scrollHeight)) + 'px';
  }

  function updateUrlTools() {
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

  function extractVideoLinks(raw) {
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

  const selectedIds = new Set();
  const watched = new Set();
  let panel = '', searchSeq = 0, exportSeq = 0, queueTimer, queuePending = false;
  let exportIds = [], toastTimer;

  function libError(message = '') {
    $('libError').textContent = message;
    $('libError').hidden = !message;
  }

  async function libraryRequest(action, body) {
    const response = await fetch('/api/library/' + action, {
      method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body)
    });
    if (response.ok && body.format === 'epub') return response.blob();
    const data = await response.json();
    if (!data.ok) throw new Error(data.error || '读取失败');
    return data;
  }

  function linkButton(text, action) {
    const btn = document.createElement('button');
    btn.className = 'lib-link';
    btn.textContent = text;
    btn.onclick = action;
    return btn;
  }

  function markText(root, word) {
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

  async function openResult(hit, word = '') {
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

  async function searchLibrary() {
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

  function complete(id) {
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

  async function updateQueue() {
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
      if (online && (watched.size || panel==='queue')) queueTimer = setTimeout(updateQueue,1800);
    }
  }

  function exportBody(format) {
    return {ids:exportIds,format,fields:[...$('fields').querySelectorAll(':checked')].map(e=>e.value)};
  }

  async function previewExport() {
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

  async function ask(mode) {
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

  function showLibrary(name, ids) {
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

  function bindLibrary() {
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
      startExtract();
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
  const SVG_NS = 'http://www.w3.org/2000/svg';
  let openDropdown = null;

  function closeOpenDropdown(restoreFocus = false) {
    if (!openDropdown) return;
    const { btn, menu } = openDropdown;
    openDropdown = null;
    clearEntering(menu);
    menu.classList.remove('is-open');
    try { if (menu.matches(':popover-open')) menu.hidePopover(); } catch (_) { /* 无 popover 支持时忽略 */ }
    btn.setAttribute('aria-expanded', 'false');
    if (restoreFocus) btn.focus({ preventScroll: true });
  }

  function buildDropdown(host, items, label, initial) {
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

  function enhanceDropdowns() {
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
  const lightbox = { zoom: 1, x: 0, y: 0, drag: null };

  function lbClampPan() {
    const stage = $('lbStage');
    const img = $('lbImage');
    const maxX = Math.max(0, (img.offsetWidth * lightbox.zoom - stage.clientWidth) / 2);
    const maxY = Math.max(0, (img.offsetHeight * lightbox.zoom - stage.clientHeight) / 2);
    lightbox.x = Math.max(-maxX, Math.min(maxX, lightbox.x));
    lightbox.y = Math.max(-maxY, Math.min(maxY, lightbox.y));
  }

  function lbApply() {
    lbClampPan();
    $('lbImage').style.transform = `translate(${lightbox.x}px, ${lightbox.y}px) scale(${lightbox.zoom})`;
    $('lbReset').textContent = Math.round(lightbox.zoom * 100) + '%';
    $('lbStage').classList.toggle('is-zoomed', lightbox.zoom > 1);
    $('lbZoomIn').disabled = lightbox.zoom >= 4;
    $('lbZoomOut').disabled = lightbox.zoom <= 1;
  }

  function lbSetZoom(next, cx = 0, cy = 0) {
    const z = Math.max(1, Math.min(4, Number(next.toFixed(2))));
    const ratio = z / lightbox.zoom;
    lightbox.x = cx - (cx - lightbox.x) * ratio;
    lightbox.y = cy - (cy - lightbox.y) * ratio;
    lightbox.zoom = z;
    if (z === 1) { lightbox.x = 0; lightbox.y = 0; }
    lbApply();
  }

  function lbSync() {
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

  function lbStep(delta) {
    const next = review.index + delta;
    if (next < 0 || next >= review.frames.length) return;
    showFrame(next);
    lbSync();
  }

  function openLightbox() {
    const dlg = $('lightbox');
    if ($('frameImage').hidden || review.index < 0 || dlg.open) return;
    lbSync();
    dlg.showModal();
  }

  function bindLightbox() {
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

  function init() {
    enhanceDropdowns();
    initSegmentedIndicators();
    restoreSavedCookiePath();
    loadPreferences();
    renderParams();
    renderPresetUI(state.preset === 'custom' ? 'custom' : detectPreset());
    renderRecommendedModels();
    bindPressFeedback();
    reducedStatusMotion.addEventListener('change', (event) => { if (event.matches) finishStatus(); });
    bindReview();
    bindLightbox();
    bindLogs();
    setVlmSourceUI(state.vlmSource);
    updateQualityLockUI();
    bindTooltips();
    bindThemeControls();
    bindInputModeControls();
    bindSharing();
    bindLibrary();
    bindDropzone('videoDropzone', 'videoFileInput', 'videoFileName', 'videoFileHint', 'video');
    bindDropzone('subDropzone', 'subFileInput', 'subFileName', 'subFileHint', 'subtitle');
    bindSteppers();
    bindTabs();
    bindSubAndCommentAndPoolControls();
    bindDrawerAndPills();
    if ($('refreshModelsBtn')) $('refreshModelsBtn').addEventListener('click', refreshLocalModelsStatus);

    $('runBtn').addEventListener('click', startExtract);
    $('stopBtn').addEventListener('click', cancelCurrentJob);
    $('skipVlmBtn').addEventListener('click', async () => {
      if (!state.currentJobId) return;
      const btn = $('skipVlmBtn');
      btn.disabled = true;
      try {
        const resp = await fetch(`/api/tasks/${state.currentJobId}/skip-vlm`, { method: 'POST' });
        const d = await resp.json().catch(() => ({}));
        if (!resp.ok || !d.ok) throw new Error(d.error || `跳过失败 (${resp.status})`);
        btn.hidden = true;
        appendLocalLog('已请求跳过识图');
      } catch (err) {
        setError(err.message);
        btn.disabled = false;
      }
    });
    let copyTimer;
    $('copyMdBtn').addEventListener('click', async () => {
      if (!state.currentMarkdown) return;
      try {
        await navigator.clipboard.writeText(state.currentMarkdown);
        const btn = $('copyMdBtn');
        clearTimeout(copyTimer);
        btn.classList.add('is-copied');
        copyTimer = setTimeout(() => btn.classList.remove('is-copied'), 1200);
      } catch (err) {
        setError(`复制失败：${err.message}`);
      }
    });

    bindConnection().finally(() => document.dispatchEvent(new Event('vie-shell-ready')));
  }

  init();
})();
