import { $, state, renderParams, detectPreset, renderPresetUI, setVlmSourceUI, reducedStatusMotion, finishStatus } from './modules/state.js';
import { loadPreferences, bindThemeControls } from './modules/theme-manager.js';
import { bindReview, bindLightbox } from './modules/review-player.js';
import { enhanceDropdowns, initSegmentedIndicators, bindPressFeedback, bindLogs, bindSteppers, bindTabs } from './modules/controls-manager.js';
import { bindLibrary } from './modules/library-queue.js';
import { restoreSavedCookiePath, renderRecommendedModels, updateQualityLockUI, bindTooltips, bindSubAndCommentAndPoolControls, bindDrawerAndPills, refreshLocalModelsStatus } from './modules/api-models.js';
import { bindInputModeControls, bindSharing, bindDropzone, bindConnection, bindRunControls, startExtract, cancelCurrentJob } from './modules/task-connection.js';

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
  bindLibrary(startExtract);
  bindDropzone('videoDropzone', 'videoFileInput', 'videoFileName', 'videoFileHint', 'video');
  bindDropzone('subDropzone', 'subFileInput', 'subFileName', 'subFileHint', 'subtitle');
  bindSteppers();
  bindTabs();
  bindSubAndCommentAndPoolControls();
  bindDrawerAndPills();
  if ($('refreshModelsBtn')) $('refreshModelsBtn').addEventListener('click', refreshLocalModelsStatus);
  bindRunControls();
  bindConnection().finally(() => document.dispatchEvent(new Event('vie-shell-ready')));
}

init();
