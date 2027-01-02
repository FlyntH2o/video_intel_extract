import { PRESETS } from './config.js';
import { $, appendLocalLog, appendLogs, connection, extractVideoLinks, pageVersion, renderParams, renderPresetUI, resetLogs, setChoice, setError, setVlmSourceUI, showStatus, startElapsedTimer, state, stopElapsedTimer, syncExportModeUI, syncUrlInputHeight, tabs, updateStatusPills, updateUrlTools } from './state.js';
import { savePreferences } from './theme-manager.js';
import { renderResults, resetResultView } from './review-player.js';
import { complete, panel, queueTimer, updateQueue, watched } from './library-queue.js';
import { importCookieFile, importCookieText, isAuthUnlocked, loadPoolConfig, pasteCookiesFromClipboard, saveCookiesPath, scanLocalCookies, updateQualityLockUI } from './api-models.js';

export function bindInputModeControls() {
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

export function bindDropzone(zoneId, inputId, nameId, hintId, kind) {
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

export async function uploadFile(file, kind) {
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

export function refreshPreserveUI() {
  const show = Boolean(state.preservedJobId) && !state.activeReuseJobId;
  const banner = $('preserveBanner');
  if (!banner) return;
  banner.hidden = !show;
  if (!show) return;
  $('preserveBannerText').textContent = '已保留本次下载视频与热评，修改参数后点击开始提取将直接跳过下载从抽帧重跑';
  $('discardMediaBtn').hidden = false;
  $('discardMediaBtn').disabled = false;
}

export function clearPreservedState() {
  state.preservedJobId = '';
  state.preservedUrl = '';
  const banner = $('preserveBanner');
  if (banner) banner.hidden = true;
}

export function pollJob(jobId) {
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
    $('reconfigBtn').hidden = true;
    $('reconfigBtn').disabled = false;
    $('skipVlmBtn').hidden = true;
    $('skipVlmBtn').disabled = false;
    $('slowWarnBanner').hidden = true;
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
      const canReconfig = data.status === 'running' && data.has_stage0 && Number(data.stage || 0) >= 1;
      $('reconfigBtn').hidden = !canReconfig;
      $('reconfigBtn').disabled = false;
      const slow = Boolean(data.slow_warning) && data.status === 'running';
      $('slowWarnBanner').hidden = !slow;
      if (slow) {
        const etaMin = Number(data.eta_sec) > 0 ? Math.ceil(Number(data.eta_sec) / 60) : 0;
        const etaTxt = etaMin ? '（预计还需约 ' + etaMin + ' 分钟）' : '';
        $('slowWarnBanner').textContent = '扫描速度较慢，预计耗时偏长' + etaTxt + '；'
          + (canReconfig ? '可点击「停止并改参」保留已下视频，切换更轻参数后跳过下载重跑。'
            : '可切换更轻参数后重跑。');
      }
      if (data.vlm_cooling_down) showStatus('视觉模型冷却中，可跳过识图');
      if (data.status === 'done') {
        if (state.activeReuseJobId && state.preservedJobId === state.activeReuseJobId) clearPreservedState();
        state.activeReuseJobId = '';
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
        refreshPreserveUI();
      } else if (data.status === 'cancelled' || data.status === 'error') {
        const stopped = data.status === 'cancelled';
        const kept = stopped && Boolean(data.preserved) && Boolean(data.can_reconfig);
        if (kept) {
          state.preservedJobId = jobId;
          state.preservedUrl = state.lastSubmittedUrl || state.preservedUrl || $('videoUrlInput').value.trim();
        }
        state.activeReuseJobId = '';
        finish(kept ? '已保留素材' : (stopped ? '已中止' : '失败'));
        if (kept) {
          setError('');
          appendLocalLog('已保留本次下载视频与热评，修改参数后点击开始提取将直接跳过下载从抽帧重跑');
          showStatus('已保留下载素材，可改参重跑');
        } else {
          appendLocalLog(stopped ? '已中止' : data.error || '提取失败');
          setError(stopped ? '任务已中止。' : data.error || '提取失败');
        }
        refreshPreserveUI();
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
        state.activeReuseJobId = '';
        refreshPreserveUI();
      }
    }
  }
  tick();
}

export async function startExtract() {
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

  const reuseId = state.inputMode === 'url' && state.preservedJobId && state.preservedUrl === videoUrlVal
    && links.length <= 1 ? state.preservedJobId : '';
  state.lastSubmittedUrl = videoUrlVal;

  const runBtn = $('runBtn');
  runBtn.disabled = true;
  $('runBtnLabel').textContent = '处理中...';
  $('progressFill').parentElement.setAttribute('aria-valuenow', '0');
  $('progressPct').textContent = '0%';
  $('progressFill').style.width = '0%';
  resetLogs();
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
      preset: state.preset,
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
      if (reuseId) payload.reuse_job_id = reuseId;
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
    if (!resp.ok || !data.ok) throw new Error(data.error || '启动失败 (' + resp.status + ')');
    for (const id of data.job_ids || [data.job_id]) watched.add(id);
    tabs?.postMessage('changed');
    updateQueue();
    state.currentJobId = data.job_id;
    state.activeReuseJobId = reuseId || '';
    if (reuseId) refreshPreserveUI();
    $('stopBtn').hidden = false;
    $('stopBtn').disabled = false;
    showStatus(reuseId ? '已复用保留素材，跳过下载' : '任务已提交');
    pollJob(data.job_id);
  } catch (err) {
    state.activeReuseJobId = '';
    stopElapsedTimer();
    $('progressElapsed').textContent = '失败';
    appendLocalLog(err.message);
    runBtn.disabled = false;
    $('runBtnLabel').textContent = '开始提取';
    $('stopBtn').hidden = true;
    setError(err.message);
  }
}

export async function cancelCurrentJob() {
  if (!state.currentJobId) return;
  const btn = $('stopBtn');
  btn.disabled = true;
  try {
    const resp = await fetch('/api/jobs/' + state.currentJobId + '/cancel', { method: 'POST' });
    const data = await resp.json();
    if (!resp.ok || !data.ok) throw new Error(data.error || '取消失败');
    tabs?.postMessage('changed');
    appendLocalLog('已发送停止任务请求，等待当前步骤安全退出...');
  } catch (err) {
    setError(err.message);
    btn.disabled = false;
  }
}

export async function reconfigCurrentJob() {
  if (!state.currentJobId) return;
  const btn = $('reconfigBtn');
  btn.disabled = true;
  try {
    const resp = await fetch('/api/jobs/' + state.currentJobId + '/cancel', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ preserve_media: true }),
    });
    const data = await resp.json();
    if (!resp.ok || !data.ok) throw new Error(data.error || '停止并改参失败');
    appendLocalLog('已发送停止并改参请求，正在安全中止并保留本次下载素材...');
  } catch (err) {
    setError(err.message);
    btn.disabled = false;
  }
}

export async function discardPreservedMedia() {
  const id = state.preservedJobId;
  if (!id) return;
  const btn = $('discardMediaBtn');
  btn.disabled = true;
  try {
    const resp = await fetch('/api/jobs/' + id + '/discard-media', { method: 'POST' });
    const data = await resp.json();
    if (!resp.ok || !data.ok) throw new Error(data.error || '放弃保留素材失败');
    clearPreservedState();
    refreshPreserveUI();
    appendLocalLog('已放弃保留素材');
  } catch (err) {
    setError(err.message);
    btn.disabled = false;
  }
}

export async function checkHealth() {
  if (connection.checking) return;
  connection.checking = true;
  clearTimeout(connection.heartbeat);
  const pill = $('healthPill');
  const text = $('healthText');
  const recovered = !connection.online;
  try {
    const resp = await fetch('/api/health',{cache:'no-store',signal:AbortSignal.timeout(6000)});
    const data = await resp.json();
    if (!resp.ok || !data.ok) throw new Error();
    connection.online = true;
    connection.failures = 0;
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
    const pool = recovered || !connection.poolSynced ? loadPoolConfig(connection.poolReady) : null;
    if (recovered || data.active_jobs || watched.size || panel === 'queue') updateQueue();
    return pool;
  } catch {
    connection.online = connection.poolSynced = false;
    connection.failures++;
    text.textContent = '服务离线';
    pill.title = '正在重连，点击立即重试';
    clearTimeout(queueTimer);
    updateStatusPills();
  } finally {
    pill.classList.toggle('is-ok',connection.online);
    pill.classList.toggle('is-err',!connection.online);
    connection.checking = false;
    connection.heartbeat = setTimeout(checkHealth,connection.online ? (document.hidden ? 60000 : 25000)
      : Math.min(30000,1000 * 2 ** Math.min(connection.failures-1,5)));
  }
}

export function bindConnection() {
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

export function sharedVideo(text) {
  const source = String(text || '').trim();
  const link = source.match(/(?:^|[^a-z0-9._/-])((?:https?:\/\/)?(?:(?:www\.|m\.)?(?:bilibili\.com|youtube\.com)|b23\.tv|youtu\.be)\/[a-z0-9%_~.:/?#&=+-]+)/i);
  if (link) {
    const url = link[1].replace(/[.]+$/, '');
    return /^https?:/i.test(url) ? url : 'https://' + url;
  }
  const bv = source.match(/(?:^|[^a-z0-9])bv([a-z0-9]{10})(?![a-z0-9])/i);
  return bv ? 'BV' + bv[1] : '';
}

export function bindSharing() {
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

export function bindRunControls() {

  $('runBtn').addEventListener('click', startExtract);

  $('stopBtn').addEventListener('click', cancelCurrentJob);

  $('reconfigBtn').addEventListener('click', reconfigCurrentJob);

  $('discardMediaBtn').addEventListener('click', discardPreservedMedia);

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

      // 复制反馈立即定格按钮位置，避免按压回弹尾帧与“已复制”轻回弹叠加造成亚像素漂移。
      btn.style.transition = 'none';
      btn.classList.add('is-copied');
      void btn.offsetWidth;
      requestAnimationFrame(() => { btn.style.transition = ''; });

      copyTimer = setTimeout(() => btn.classList.remove('is-copied'), 1200);

    } catch (err) {

      setError(`复制失败：${err.message}`);

    }

  });

}
