export const COOKIE_STORAGE_KEY = 'vie_cookies_file';

export const PRESETS = {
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

export const DEFAULT_PARAMS = {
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

export const PARAM_SPECS = {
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

export const PREFS_STORAGE_KEY = 'vie_prefs_v1';

export const APPEARANCE_FIELDS = [
  ['data-scheme', 'data-page-scheme', 'dark'],
  ['data-texture', 'data-capsule-theme', 'proglow'],
  ['data-bg-choice', 'data-bg-style', 'mesh'],
  ['data-glow', 'data-glow-color', 'blue'],
  ['data-press-choice', 'data-press-style', 'glow-inset'],
  ['data-status-choice', 'data-status-motion', 'typing'],
  ['data-pull-choice', 'data-pull-mode', 'hover'],
];

export const getAiSetupPrompt = () => [
  '请帮我配置当前目录的 video_intel_extract 免费 API 轮换池（零硬编码密钥、不上传任何隐私文件）：',
  '1. 确认 .gitignore 已包含 api_pool.local.json、.env 与 cookies.txt；',
  '2. 参考 api_pool.example.json 生成本地私有 api_pool.local.json，引导我依次获取并填入我自己的免费 API Key（推荐智谱 glm-4.6v-flash / glm-4.7-flash、Google AI Studio gemini-3.5-flash-lite、OpenRouter free、Groq 等）；',
  '3. 默认将 global_thinking_mode 设为 "off" 以提速省额，并把已填 Key 的节点 enabled 设为 true；',
  `4. 运行本地 ${window.location.origin}/api/pool 确认返回全脱敏（无明文 Key），再逐个用 /api/pool/test 探测连通性并汇报延迟与状态。`,
].join('\n');
