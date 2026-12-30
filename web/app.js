(() => {
  'use strict';

  const COOKIE_STORAGE_KEY = 'vie_cookies_file';

  const PRESETS = {
    fast: {
      fps: 0.5,
      diff: 0.16,
      blur: 25,
      batchSize: 6,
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
  };

  const PREFS_STORAGE_KEY = 'vie_prefs_v1';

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

  function createCheckSvg() {
    const ns = 'http://www.w3.org/2000/svg';
    const svg = document.createElementNS(ns, 'svg');
    svg.setAttribute('viewBox', '0 0 24 24');
    svg.setAttribute('width', '12');
    svg.setAttribute('height', '12');
    svg.setAttribute('fill', 'none');
    svg.setAttribute('stroke', 'currentColor');
    svg.setAttribute('stroke-width', '2.6');
    svg.setAttribute('stroke-linecap', 'round');
    svg.setAttribute('stroke-linejoin', 'round');
    const path = document.createElementNS(ns, 'path');
    path.setAttribute('d', 'M20 6L9 17l-5-5');
    svg.append(path);
    return svg;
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
        glow: document.documentElement.getAttribute('data-glow-color') || 'blue',
        quality: state.quality,
        biliCdn: state.biliCdn,
        preset: state.preset,
        params: { ...state.params },
        ocrEnabled: $('ocrToggle') ? $('ocrToggle').checked : true,
        autoCleanup: $('autoCleanupToggle') ? $('autoCleanupToggle').checked : true,
        subtitlePriority: state.subtitlePriority,
        dedupRolling: $('dedupRollingToggle') ? $('dedupRollingToggle').checked : true,
        removeWatermarks: $('removeWatermarkToggle') ? $('removeWatermarkToggle').checked : true,
        exportMode: state.exportMode,
        fetchComments: $('fetchCommentsToggle') ? $('fetchCommentsToggle').checked : true,
        commentSort: state.commentSort,
        aiFilterDefault: $('aiFilterDefaultToggle') ? $('aiFilterDefaultToggle').checked : false,
        vlmSource: state.vlmSource,
        vlmMode: state.vlmMode,
        vlmNoThink: $('vlmNoThinkToggle') ? $('vlmNoThinkToggle').checked : true,
        browser: state.browser,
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
      const root = document.documentElement;
      if (p.scheme === 'dark' || p.scheme === 'light') {
        root.setAttribute('data-page-scheme', p.scheme);
        document.querySelectorAll('[data-scheme]').forEach((b) => b.classList.toggle('is-active', b.dataset.scheme === p.scheme));
      }
      if (p.texture === 'native' || p.texture === 'proglow') {
        root.setAttribute('data-capsule-theme', p.texture);
        document.querySelectorAll('[data-texture]').forEach((b) => b.classList.toggle('is-active', b.dataset.texture === p.texture));
      }
      if (['blue', 'green', 'amber', 'red'].includes(p.glow)) {
        root.setAttribute('data-glow-color', p.glow);
        document.querySelectorAll('[data-glow]').forEach((b) => b.classList.toggle('is-active', b.dataset.glow === p.glow));
      }
      if (['480p', '720p', '1080p', 'best'].includes(p.quality)) {
        state.quality = p.quality;
        document.querySelectorAll('[data-quality]').forEach((b) => b.classList.toggle('is-active', b.dataset.quality === p.quality));
      }
      if (['overseas', 'cn', 'native'].includes(p.biliCdn)) {
        state.biliCdn = p.biliCdn;
        document.querySelectorAll('[data-bili-cdn]').forEach((b) => b.classList.toggle('is-active', b.dataset.biliCdn === p.biliCdn));
        if ($('biliThreadsWrap')) $('biliThreadsWrap').hidden = p.biliCdn === 'native';
      }
      if (p.params && typeof p.params === 'object') {
        for (const [k, spec] of Object.entries(PARAM_SPECS)) {
          const val = Number(p.params[k]);
          if (Number.isFinite(val)) {
            state.params[k] = Number(Math.max(spec.min, Math.min(spec.max, val)).toFixed(spec.decimals));
          }
        }
      }
      if (typeof p.ocrEnabled === 'boolean' && $('ocrToggle')) {
        $('ocrToggle').checked = p.ocrEnabled;
        if ($('ocrFields')) $('ocrFields').hidden = !p.ocrEnabled;
      }
      if (typeof p.autoCleanup === 'boolean' && $('autoCleanupToggle')) {
        $('autoCleanupToggle').checked = p.autoCleanup;
      }
      if (p.subtitlePriority === 'hard_first' || p.subtitlePriority === 'soft_first') {
        state.subtitlePriority = p.subtitlePriority;
        document.querySelectorAll('[data-sub-priority]').forEach((b) => b.classList.toggle('is-active', b.dataset.subPriority === p.subtitlePriority));
      }
      if (typeof p.dedupRolling === 'boolean' && $('dedupRollingToggle')) $('dedupRollingToggle').checked = p.dedupRolling;
      if (typeof p.removeWatermarks === 'boolean' && $('removeWatermarkToggle')) $('removeWatermarkToggle').checked = p.removeWatermarks;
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
        document.querySelectorAll('[data-comment-sort]').forEach((b) => b.classList.toggle('is-active', b.dataset.commentSort === p.commentSort));
      }
      if (typeof p.aiFilterDefault === 'boolean') {
        if ($('aiFilterDefaultToggle')) $('aiFilterDefaultToggle').checked = p.aiFilterDefault;
        if ($('aiFilterOnRefetch')) $('aiFilterOnRefetch').checked = p.aiFilterDefault;
      }
      if (p.vlmMode === 'standard' || p.vlmMode === 'accessible_ad') {
        state.vlmMode = p.vlmMode;
        document.querySelectorAll('[data-vlm-mode]').forEach((b) => b.classList.toggle('is-active', b.dataset.vlmMode === p.vlmMode));
      }
      if (typeof p.vlmNoThink === 'boolean' && $('vlmNoThinkToggle')) $('vlmNoThinkToggle').checked = p.vlmNoThink;
      if (['pool', 'manual', 'off'].includes(p.vlmSource)) {
        state.vlmSource = p.vlmSource;
        state.vlmSourceTouched = true;
      }
      if (['chrome', 'edge', 'firefox', 'opera', 'brave'].includes(p.browser)) {
        state.browser = p.browser;
        document.querySelectorAll('[data-browser]').forEach((b) => b.classList.toggle('is-active', b.dataset.browser === p.browser));
      }
    } catch (_) {
      // ignore corrupted storage
    }
  }

  function syncExportModeUI(mode) {
    const m = mode === 'full' ? 'full' : 'compact';
    state.exportMode = m;
    document.querySelectorAll('[data-export-mode]').forEach((b) => b.classList.toggle('is-active', b.dataset.exportMode === m));
    document.querySelectorAll('[data-export-mode-pref]').forEach((b) => b.classList.toggle('is-active', b.dataset.exportModePref === m));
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

  function renderParams() {
    for (const [key, spec] of Object.entries(PARAM_SPECS)) {
      const val = state.params[key];
      $(spec.el).textContent = spec.decimals > 0 ? val.toFixed(spec.decimals) : String(Math.round(val));
    }
    $('advSummary').textContent = `${state.params.fps.toFixed(1)} · ${state.params.diff.toFixed(2)} · ${Math.round(state.params.blur)} · ${Math.round(state.params.batchSize)}`;
    updateStatusPills();
  }

  function setVlmSourceUI(src) {
    const next = ['pool', 'manual', 'off'].includes(src) ? src : 'off';
    state.vlmSource = next;
    document.querySelectorAll('[data-vlm-source]').forEach((b) => {
      b.classList.toggle('is-active', b.dataset.vlmSource === next);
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
    if (pc) pc.textContent = cmtOn ? `热评 开 · ${Math.round(state.params.commentLimit)}/${Math.round(state.params.subReplyLimit)}` : '热评 关';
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
    if (poolTxt) poolTxt.textContent = `API 池 ${poolCnt} 可用`;
    const poolDot = $('pillPoolDot');
    if (poolDot) poolDot.classList.toggle('is-on', poolCnt > 0);
    $('pillPool')?.classList.toggle('is-on', poolCnt > 0);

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
          document.querySelectorAll('[data-quality]').forEach((b) => b.classList.toggle('is-active', b.dataset.quality === it.val));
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
        closeQuickPopover();
      });
      return btn;
    });
    pop.replaceChildren(...nodes);
    const rect = anchor.getBoundingClientRect();
    pop.style.left = `${Math.max(10, Math.min(window.innerWidth - 196, Math.round(rect.left)))}px`;
    pop.style.top = `${Math.round(rect.bottom + 6)}px`;
    pop.hidden = false;
    anchor.setAttribute('aria-expanded', 'true');
  }

  let settingsTrigger;
  function switchSettingsTab(tabName) {
    const target = ['video', 'subtitles', 'comments', 'vision', 'auth'].includes(tabName) ? tabName : 'video';
    document.querySelectorAll('[data-settings-tab]').forEach((b) => {
      const active = b.dataset.settingsTab === target;
      b.classList.toggle('is-active', active);
      b.setAttribute('aria-selected', String(active));
    });
    document.querySelectorAll('[data-settings-pane]').forEach((pane) => {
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
    document.querySelector('.vie-app').inert = false;
    settingsTrigger?.focus({preventScroll:true});
    $('openSettingsBtn')?.setAttribute('aria-expanded', 'false');
  }

  function setLogsExpanded(expanded) {
    const box = $('logBox');
    const btn = $('toggleLogsBtn');
    if (!box || !btn) return;
    box.hidden = !expanded;
    btn.setAttribute('aria-expanded', String(Boolean(expanded)));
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
      ? '已开启登录态或已载入 cookies，4 档清晰度全部解锁'
      : '需登录态或 cookies.txt 解锁 1080p / 原画';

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
      const resp = await fetch('/api/cookies/import', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json; charset=utf-8' },
        body: JSON.stringify({ content }),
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
      b.classList.toggle('is-active', active);
      b.setAttribute('aria-selected', String(active));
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

  function bindThemeControls() {
    const root = document.documentElement;
    document.querySelectorAll('[data-scheme]').forEach((btn) => {
      btn.addEventListener('click', () => {
        root.setAttribute('data-page-scheme', btn.dataset.scheme);
        document.querySelectorAll('[data-scheme]').forEach((b) => b.classList.toggle('is-active', b === btn));
        savePreferences();
      });
    });
    document.querySelectorAll('[data-texture]').forEach((btn) => {
      btn.addEventListener('click', () => {
        root.setAttribute('data-capsule-theme', btn.dataset.texture);
        document.querySelectorAll('[data-texture]').forEach((b) => b.classList.toggle('is-active', b === btn));
        savePreferences();
      });
    });
    document.querySelectorAll('[data-glow]').forEach((btn) => {
      btn.addEventListener('click', () => {
        root.setAttribute('data-glow-color', btn.dataset.glow);
        document.querySelectorAll('[data-glow]').forEach((b) => b.classList.toggle('is-active', b === btn));
        savePreferences();
      });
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
          b.classList.toggle('is-active', active);
          b.setAttribute('aria-selected', String(active));
        });
        $('inputPaneUrl').hidden = mode !== 'url';
        $('inputPaneLocal').hidden = mode !== 'local';
        setError('');
      });
    });

    document.querySelectorAll('[data-quality]').forEach((btn) => {
      btn.addEventListener('click', () => {
        state.quality = btn.dataset.quality;
        document.querySelectorAll('[data-quality]').forEach((b) => b.classList.toggle('is-active', b === btn));
        const tip = $('qualityInlineTip');
        if (tip) tip.hidden = !(btn.dataset.needsAuth === 'true' && !isAuthUnlocked());
        updateStatusPills();
        savePreferences();
      });
    });

    document.querySelectorAll('[data-browser]').forEach((btn) => {
      btn.addEventListener('click', () => {
        state.browser = btn.dataset.browser;
        document.querySelectorAll('[data-browser]').forEach((b) => b.classList.toggle('is-active', b === btn));
        updateStatusPills();
        savePreferences();
      });
    });

    document.querySelectorAll('[data-bili-cdn]').forEach((btn) => {
      btn.addEventListener('click', () => {
        state.biliCdn = btn.dataset.biliCdn;
        document.querySelectorAll('[data-bili-cdn]').forEach((b) => b.classList.toggle('is-active', b === btn));
        $('biliThreadsWrap').hidden = state.biliCdn === 'native';
      });
    });

    document.querySelectorAll('[data-comment-sort]').forEach((btn) => {
      btn.addEventListener('click', () => {
        state.commentSort = btn.dataset.commentSort;
        document.querySelectorAll('[data-comment-sort]').forEach((b) => b.classList.toggle('is-active', b === btn));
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
        document.querySelectorAll('[data-sub-priority]').forEach((b) => b.classList.toggle('is-active', b === btn));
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

    ['dedupRollingToggle', 'removeWatermarkToggle', 'autoCleanupToggle', 'vlmNoThinkToggle'].forEach((id) => {
      $(id)?.addEventListener('change', savePreferences);
    });
    $('aiFilterDefaultToggle')?.addEventListener('change', (e) => {
      if ($('aiFilterOnRefetch')) $('aiFilterOnRefetch').checked = e.target.checked;
      savePreferences();
    });

    document.querySelectorAll('[data-vlm-mode]').forEach((btn) => {
      btn.addEventListener('click', () => {
        state.vlmMode = btn.dataset.vlmMode;
        document.querySelectorAll('[data-vlm-mode]').forEach((b) => b.classList.toggle('is-active', b === btn));
        savePreferences();
      });
    });

    $('fetchCommentsToggle').addEventListener('change', (e) => {
      $('commentOptions').hidden = !e.target.checked;
      updateStatusPills();
      savePreferences();
    });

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
      if (pasted && (pasted.includes('\n') || pasted.includes('\t') || pasted.toLowerCase().includes('# netscape'))) {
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
      if (e.key === 'Enter' && !$('runBtn').disabled) {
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

  function bindSteppers() {
    document.querySelectorAll('.vie-stepper').forEach((wrap) => {
      const key = wrap.dataset.param;
      const spec = PARAM_SPECS[key];
      if (!spec) return;
      wrap.querySelectorAll('.vie-step-btn').forEach((btn) => {
        btn.addEventListener('click', () => {
          const dir = Number(btn.dataset.dir || 0);
          const next = state.params[key] + dir * spec.step;
          const clamped = Math.max(spec.min, Math.min(spec.max, next));
          state.params[key] = Number(clamped.toFixed(spec.decimals));
          renderParams();
          if (['fps', 'diff', 'blur', 'batchSize'].includes(key)) {
            renderPresetUI(detectPreset());
          }
          savePreferences();
        });
      });
    });

    $('resetParamsBtn').addEventListener('click', () => {
      state.params = { ...DEFAULT_PARAMS };
      state.quality = '720p';
      state.biliCdn = 'overseas';
      state.subtitlePriority = 'hard_first';
      state.exportMode = 'compact';
      state.commentSort = 'hot';
      state.vlmMode = 'standard';
      document.querySelectorAll('[data-quality]').forEach((b) => b.classList.toggle('is-active', b.dataset.quality === '720p'));
      document.querySelectorAll('[data-bili-cdn]').forEach((b) => b.classList.toggle('is-active', b.dataset.biliCdn === 'overseas'));
      if ($('biliThreadsWrap')) $('biliThreadsWrap').hidden = false;
      document.querySelectorAll('[data-sub-priority]').forEach((b) => b.classList.toggle('is-active', b.dataset.subPriority === 'hard_first'));
      document.querySelectorAll('[data-comment-sort]').forEach((b) => b.classList.toggle('is-active', b.dataset.commentSort === 'hot'));
      document.querySelectorAll('[data-vlm-mode]').forEach((b) => b.classList.toggle('is-active', b.dataset.vlmMode === 'standard'));
      if ($('ocrToggle')) $('ocrToggle').checked = true;
      if ($('ocrFields')) $('ocrFields').hidden = false;
      if ($('autoCleanupToggle')) $('autoCleanupToggle').checked = true;
      if ($('dedupRollingToggle')) $('dedupRollingToggle').checked = true;
      if ($('removeWatermarkToggle')) $('removeWatermarkToggle').checked = true;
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
    tabBtns.forEach((btn) => {
      btn.addEventListener('click', () => {
        const target = btn.dataset.tab;
        tabBtns.forEach((b) => {
          const active = b === btn;
          b.classList.toggle('is-active', active);
          b.setAttribute('aria-selected', String(active));
        });
        $('tabFrames').hidden = target !== 'frames';
        $('tabSubtitles').hidden = target !== 'subtitles';
        $('tabComments').hidden = target !== 'comments';
        $('tabMarkdown').hidden = target !== 'markdown';
      });
    });
  }

  function cleanLogMessage(raw) {
    return String(raw || '').replace(/^\[\d+\/\d+\]\s*/, '');
  }

  function appendLogs(logs) {
    const box = $('logBox');
    const nodes = [];
    for (const row of logs || []) {
      const line = document.createElement('div');
      line.className = 'vie-log-line';
      const ts = document.createElement('span');
      ts.className = 'vie-log-muted';
      ts.textContent = `${row.ts} · `;
      const msg = document.createElement('span');
      msg.textContent = cleanLogMessage(row.message);
      line.append(ts, msg);
      nodes.push(line);
    }
    if (nodes.length > 0) {
      box.replaceChildren(...nodes);
      box.scrollTop = box.scrollHeight;
    }
  }

  function updateStagePills(currentStage, status, hasStage0) {
    document.querySelectorAll('.vie-flow-step').forEach((step) => {
      const s = Number(step.dataset.stage || 0);
      const dot = step.querySelector('.vie-flow-dot');
      step.classList.remove('is-active', 'is-done', 'is-skipped');
      if (s === 0 && !hasStage0) {
        step.classList.add('is-skipped');
        dot.textContent = '0';
        return;
      }
      if (status === 'done' || s < currentStage) {
        step.classList.add('is-done');
        dot.replaceChildren(createCheckSvg());
      } else {
        dot.textContent = String(s);
        if (s === currentStage && status === 'running') {
          step.classList.add('is-active');
        }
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

    $('frameList').replaceChildren();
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
    if (state.subSource === 'soft') return soft.length > 0 ? soft : hard;
    return res.raw_subtitles || soft || hard;
  }

  function renderSubtitles() {
    const list = getActiveSubtitles();
    const box = $('subtitlesBox');
    const empty = $('subtitlesEmpty');
    $('copySubBtn').disabled = list.length === 0;
    if (!list.length) {
      box.replaceChildren();
      box.hidden = true;
      empty.hidden = false;
      empty.textContent = state.subSource === 'soft'
        ? '当前无官方软字幕，可切换「硬字幕 OCR」查看或点击「重新提取字幕」。'
        : '当前暂无硬字幕 OCR 记录，可点击「重新提取字幕」调整底部区域重拆。';
      return;
    }
    empty.hidden = true;
    box.hidden = false;
    if (state.subView === 'paragraph') {
      const p = document.createElement('p');
      p.className = 'vie-sub-para';
      p.textContent = list.map((s) => String(s.text || '').trim()).filter(Boolean).join(' ');
      box.replaceChildren(p);
      return;
    }
    const rows = list.map((s) => {
      const row = document.createElement('div');
      row.className = 'vie-sub-line';
      const ts = document.createElement('span');
      ts.className = 'vie-sub-ts';
      ts.textContent = s.start_str || '';
      const txt = document.createElement('span');
      txt.textContent = String(s.text || '').trim();
      row.append(ts, txt);
      return row;
    });
    box.replaceChildren(...rows);
  }

  function renderFramesList(keyframes) {
    const list = $('frameList');
    const empty = $('framesEmpty');
    if (!keyframes || !keyframes.length) {
      list.replaceChildren();
      empty.hidden = false;
      empty.textContent = '未提取到满足阈值的关键帧，可尝试降低 diff 阈值。';
      return;
    }

    empty.hidden = true;
    const cards = keyframes.map((kf) => {
      const card = document.createElement('article');
      card.className = 'vie-frame-card';

      const img = document.createElement('img');
      img.className = 'vie-frame-thumb';
      img.loading = 'lazy';
      img.alt = `关键帧 #${kf.index} ${kf.timestamp_str}`;
      img.src = kf.frame_url;

      const body = document.createElement('div');
      body.className = 'vie-frame-body';

      const pills = document.createElement('div');
      pills.className = 'vie-capsule-row';

      const timePill = document.createElement('span');
      timePill.className = 'vie-time-pill';
      timePill.textContent = kf.timestamp_str;

      const idxPill = document.createElement('span');
      idxPill.className = 'vie-meta-pill';
      idxPill.textContent = `帧 #${kf.index}`;

      const diffPill = document.createElement('span');
      diffPill.className = 'vie-meta-pill is-neutral';
      diffPill.textContent = `变化 ${Number(kf.diff_score).toFixed(2)}`;

      const blurPill = document.createElement('span');
      blurPill.className = 'vie-meta-pill is-neutral';
      blurPill.textContent = `清晰 ${Number(kf.blur_score).toFixed(1)}`;

      pills.append(timePill, idxPill, diffPill, blurPill);
      if (kf.ocr_boxes > 0) {
        const ocrPill = document.createElement('span');
        ocrPill.className = 'vie-meta-pill';
        ocrPill.textContent = `OCR ${kf.ocr_boxes} 段`;
        pills.append(ocrPill);
      }
      if (kf.visual_desc) {
        const vlmPill = document.createElement('span');
        vlmPill.className = 'vie-meta-pill';
        vlmPill.textContent = 'VLM';
        pills.append(vlmPill);
      }
      body.append(pills);

      if (kf.screen_text || kf.subtitle_text) {
        if (kf.screen_text) {
          const sp = document.createElement('p');
          sp.className = 'vie-frame-text';
          sp.textContent = `画面文字：${kf.screen_text}`;
          body.append(sp);
        }
        if (kf.subtitle_text) {
          const subP = document.createElement('p');
          subP.className = 'vie-frame-sub';
          subP.textContent = `画面字幕：${kf.subtitle_text}`;
          body.append(subP);
        }
      } else {
        const ocrP = document.createElement('p');
        ocrP.className = 'vie-frame-text';
        ocrP.textContent = kf.ocr_text ? `画面文字：${kf.ocr_text}` : '未检出明显画面文字。';
        body.append(ocrP);
      }

      if (kf.visual_desc) {
        const descP = document.createElement('p');
        descP.className = 'vie-frame-sub';
        descP.textContent = `视觉描述：${kf.visual_desc}`;
        body.append(descP);
      }

      card.append(img, body);
      return card;
    });

    list.replaceChildren(...cards);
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
    const commentsArr = Array.isArray(result.comments) ? result.comments : [];
    const softArr = Array.isArray(result.soft_subtitles) ? result.soft_subtitles : [];
    const hardArr = Array.isArray(result.hard_subtitles) ? result.hard_subtitles : [];
    if (softArr.length === 0 && hardArr.length > 0) state.subSource = 'hard';
    else if (softArr.length > 0) state.subSource = 'soft';
    document.querySelectorAll('[data-sub-source]').forEach((b) => b.classList.toggle('is-active', b.dataset.subSource === state.subSource));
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
    renderFramesList(result.keyframes || []);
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
        updateStagePills(data.stage, data.status, Boolean(data.has_stage0));
        appendLogs(data.logs);
        if (data.status === 'done') {
          finish('', data.result?.timings?.total_sec);
          renderResults(data.result);
        } else if (data.status === 'cancelled' || data.status === 'error') {
          const stopped = data.status === 'cancelled';
          finish(stopped ? '已中止' : '失败');
          setLogsExpanded(true);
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
          setError(err.message + '。后台任务可能仍在运行，请勿重复提交。');
        }
      }
    }
    tick();
  }

  async function startExtract() {
    setError('');
    const raw = $('videoUrlInput').value.trim();
    const videoUrlVal = sharedVideo(raw) || raw;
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
        export_mode: state.exportMode,
      };

      if (state.inputMode === 'url') {
        payload.video_url = videoUrlVal;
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
      state.currentJobId = data.job_id;
      $('stopBtn').hidden = false;
      $('stopBtn').disabled = false;
      updateStagePills(data.has_stage0 ? 0 : 1, 'running', Boolean(data.has_stage0));
      pollJob(data.job_id);
    } catch (err) {
      stopElapsedTimer();
      $('progressElapsed').textContent = '待命';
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
      appendLocalLog('已发送停止任务请求，等待当前步骤安全退出...');
    } catch (err) {
      setError(err.message);
      btn.disabled = false;
    }
  }

  async function checkHealth() {
    const pill = $('healthPill');
    const text = $('healthText');
    try {
      const resp = await fetch('/api/health');
      const data = await resp.json();
      if (data.ok) {
        pill.classList.add('is-ok');
        $('versionBadge').textContent = data.version;
        state.remote = !!data.remote;
        if (state.remote) {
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
        const ytdlpTag = data.ytdlp_available ? 'yt-dlp 就绪' : 'yt-dlp 未装';
        text.textContent = `OCR: ${data.ocr_backend} · ${ytdlpTag}`;
      } else {
        throw new Error('服务异常');
      }
    } catch (_) {
      pill.classList.add('is-err');
      text.textContent = '服务离线';
    }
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

  function appendLocalLog(msg) {
    const box = $('logBox');
    const line = document.createElement('div');
    line.className = 'vie-log-line';
    const ts = document.createElement('span');
    ts.className = 'vie-log-muted';
    ts.textContent = `${new Date().toTimeString().slice(0, 8)} · `;
    const span = document.createElement('span');
    span.textContent = msg;
    line.append(ts, span);
    box.append(line);
    box.scrollTop = box.scrollHeight;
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
        sub_y_min: Number($('subYMinInput').value || 74) / 100,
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
        document.querySelectorAll('[data-sub-version]').forEach((b) => b.classList.toggle('is-active', b.dataset.subVersion === 'polished'));
      }
      state.currentMarkdown = data.markdown || '';
      $('markdownPre').textContent = state.currentMarkdown;
      $('metricSubs').textContent = String((data.polished_subtitles && data.polished_subtitles.length) || (data.raw_subtitles || []).length);
      $('subStatusNote').textContent = data.note || '';
      renderFramesList(data.keyframes || []);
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
        document.querySelectorAll('[data-comment-filter]').forEach((b) => b.classList.toggle('is-active', b.dataset.commentFilter === 'ai'));
      }
      renderComments(data.comments || []);
      appendLocalLog(data.note || '评论已更新');
    } catch (err) {
      setError(err.message);
    } finally {
      btns.forEach((b) => { b.disabled = false; });
    }
  }

  function renderPoolBadge(enabledCount, visionCount) {
    state.poolEnabledCount = Number(enabledCount || 0);
    if (typeof visionCount === 'number') state.poolVisionCount = visionCount;
    $('poolCountBadge').textContent = String(state.poolEnabledCount);
    $('poolStatusDot').classList.toggle('is-on', state.poolEnabledCount > 0);
    updateStatusPills();
  }

  function renderPoolModal() {
    const gmode = state.poolConfig.global_thinking_mode || 'off';
    document.querySelectorAll('[data-pool-think]').forEach((b) => {
      b.classList.toggle('is-active', b.dataset.poolThink === gmode);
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
      enLabel.className = 'vie-row-label vie-click-label';
      const enChk = document.createElement('input');
      enChk.type = 'checkbox';
      enChk.checked = Boolean(n.enabled);
      enChk.addEventListener('change', () => { n.enabled = enChk.checked; });
      const enTxt = document.createElement('span');
      enTxt.textContent = '启用';
      enLabel.append(enChk, enTxt);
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
      prioIn.className = 'vie-input';
      prioIn.value = String(n.priority || 50);
      prioIn.min = '1';
      prioIn.max = '999';
      prioIn.addEventListener('input', () => { n.priority = Number(prioIn.value || 50); });

      const thSel = document.createElement('select');
      thSel.className = 'vie-input';
      for (const [val, lbl] of [['off', '关思考'], ['on', '开思考'], ['auto', '默认']]) {
        const op = document.createElement('option');
        op.value = val;
        op.textContent = lbl;
        if ((n.thinking_mode || 'off') === val) op.selected = true;
        thSel.append(op);
      }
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

  async function loadPoolConfig() {
    try {
      const resp = await fetch('/api/pool');
      const data = await resp.json();
      if (resp.ok && data.ok) {
        state.poolConfig = {
          global_thinking_mode: data.global_thinking_mode || 'off',
          nodes: Array.isArray(data.nodes) ? data.nodes : [],
          presets: Array.isArray(data.presets) ? data.presets : [],
        };
        const visCnt = typeof data.vision_enabled_count === 'number'
          ? data.vision_enabled_count
          : state.poolConfig.nodes.filter((x) => x.enabled && x.has_key && (x.capabilities || []).includes('vision')).length;
        renderPoolBadge(data.enabled_count || 0, visCnt);
        if (!state.vlmSourceTouched && visCnt > 0) {
          setVlmSourceUI('pool');
        }
      }
    } catch (_) {
      // ignore offline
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
      const visCnt = typeof data.vision_enabled_count === 'number'
        ? data.vision_enabled_count
        : state.poolConfig.nodes.filter((x) => x.enabled && x.has_key && (x.capabilities || []).includes('vision')).length;
      renderPoolBadge(data.enabled_count || 0, visCnt);
      if (!state.vlmSourceTouched && visCnt > 0) {
        setVlmSourceUI('pool');
      }
      renderPoolModal();
      $('poolSaveHint').textContent = `已保存至本机 api_pool.local.json（已启用可用节点：${data.enabled_count || 0}，视觉节点：${visCnt}）。`;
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
        document.querySelectorAll('[data-sub-source]').forEach((b) => b.classList.toggle('is-active', b === btn));
        renderSubtitles();
      });
    });
    document.querySelectorAll('[data-sub-version]').forEach((btn) => {
      btn.addEventListener('click', () => {
        state.subVersion = btn.dataset.subVersion;
        document.querySelectorAll('[data-sub-version]').forEach((b) => b.classList.toggle('is-active', b === btn));
        renderSubtitles();
      });
    });
    document.querySelectorAll('[data-sub-view]').forEach((btn) => {
      btn.addEventListener('click', () => {
        state.subView = btn.dataset.subView;
        document.querySelectorAll('[data-sub-view]').forEach((b) => b.classList.toggle('is-active', b === btn));
        renderSubtitles();
      });
    });
    $('reextractSubBtn').addEventListener('click', () => {
      $('reextractSubPanel').hidden = !$('reextractSubPanel').hidden;
      $('polishSubPanel').hidden = true;
    });
    $('polishSubBtn').addEventListener('click', () => {
      $('polishSubPanel').hidden = !$('polishSubPanel').hidden;
      $('reextractSubPanel').hidden = true;
    });
    $('runSoftSubBtn').addEventListener('click', () => runReextractSubtitles('soft'));
    $('runHardResplitBtn').addEventListener('click', () => runReextractSubtitles('hard_resplit'));
    $('runPolishSubBtn').addEventListener('click', () => runReextractSubtitles('polish'));
    $('copySubBtn').addEventListener('click', async () => {
      const text = getActiveSubtitles().map((s) => String(s.text || '').trim()).filter(Boolean).join('\n');
      if (!text) return;
      try {
        await navigator.clipboard.writeText(text);
        const btn = $('copySubBtn');
        const old = btn.textContent;
        btn.textContent = '已复制';
        setTimeout(() => { btn.textContent = old; }, 1200);
      } catch (err) {
        setError(`复制纯字幕失败：${err.message}`);
      }
    });

    document.querySelectorAll('[data-comment-filter]').forEach((btn) => {
      btn.addEventListener('click', () => {
        state.commentFilter = btn.dataset.commentFilter;
        document.querySelectorAll('[data-comment-filter]').forEach((b) => b.classList.toggle('is-active', b === btn));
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
      } else if (e.target.matches('[data-settings-tab]') && ['ArrowLeft','ArrowRight'].includes(e.key)) {
        const tabs = [...e.currentTarget.querySelectorAll('[data-settings-tab]')].filter(n => !n.hidden);
        const tab = tabs[(tabs.indexOf(e.target) + (e.key === 'ArrowLeft' ? -1 : 1) + tabs.length) % tabs.length];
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

    $('toggleLogsBtn').addEventListener('click', () => {
      setLogsExpanded($('logBox').hidden);
    });

    document.addEventListener('click', (e) => {
      const pop = $('quickPopover');
      if (!pop || pop.hidden) return;
      if (!pop.contains(e.target) && e.target !== $('pillQuality') && e.target !== $('pillPreset')) {
        closeQuickPopover();
      }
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
    const params = new URLSearchParams(location.search);
    const shared = ['url','text','title'].map(k => sharedVideo(params.get(k))).find(Boolean);
    if (shared) {
      document.querySelector('[data-input-mode=url]').click();
      input.value = shared;
      history.replaceState(null, '', location.pathname);
    }
    $('pasteVideo').onclick = async () => {
      try {
        const video = sharedVideo(await navigator.clipboard.readText());
        if (!video) { setError('剪贴板中未识别到视频链接或 BV 号'); return; }
        input.value = video;
        setError('');
      } catch {
        input.focus();
        setError('请在输入框内长按粘贴');
      }
    };
    if ('serviceWorker' in navigator) {
      navigator.serviceWorker.register('/sw.js').catch(() => {
        $('healthPill').title = '离线外壳暂不可用，可继续在线提取';
      });
    }
  }

  function init() {
    restoreSavedCookiePath();
    loadPreferences();
    renderParams();
    renderPresetUI(detectPreset());
    setLogsExpanded(false);
    setVlmSourceUI(state.vlmSource);
    updateQualityLockUI();
    bindTooltips();
    bindThemeControls();
    bindInputModeControls();
    bindSharing();
    bindDropzone('videoDropzone', 'videoFileInput', 'videoFileName', 'videoFileHint', 'video');
    bindDropzone('subDropzone', 'subFileInput', 'subFileName', 'subFileHint', 'subtitle');
    bindSteppers();
    bindTabs();
    bindSubAndCommentAndPoolControls();
    bindDrawerAndPills();

    $('runBtn').addEventListener('click', startExtract);
    $('stopBtn').addEventListener('click', cancelCurrentJob);
    $('copyMdBtn').addEventListener('click', async () => {
      if (!state.currentMarkdown) return;
      try {
        await navigator.clipboard.writeText(state.currentMarkdown);
        const btn = $('copyMdBtn');
        const old = btn.lastChild.textContent;
        btn.lastChild.textContent = ' 已复制';
        setTimeout(() => { btn.lastChild.textContent = old; }, 1200);
      } catch (err) {
        setError(`复制失败：${err.message}`);
      }
    });

    checkHealth();
    loadPoolConfig().then(() => { if (!state.remote) renderPoolModal(); });
  }

  init();
})();
