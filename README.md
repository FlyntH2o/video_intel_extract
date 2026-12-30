# 视频内容多模态提取工具 `0.1.0-alpha.13`

> **免责声明**：本工具为纯本地运行的视频多模态内容分析、学习笔记与无障碍信息辅助工具，默认仅临时解析并自动删除临时文件、不提供音视频成品下载保存；严禁用于侵犯版权、未经授权二次分发、商业盗搬或绕过平台付费限制，使用者须遵守目标平台条款与当地法律法规并自负全责。

本地优先、省词元的视频多模态提取原型，采用**极简主入口＋统一五板块宽屏设置中心＋Radix 12 阶海拔配色与 M3/Carbon 五级按钮体系**（BewlyCat 暗灰基因 / 浅色纯白分层 / 聚焦型 Pro 四色辉光、SVG Favicon、6px 美化滚动条与 纯 DOM 渲染）。

## 查看画面与字幕

选择「画面帧与字幕」可逐张检查提取结果。下方按命中顺序等分为帧带，稀疏时显示缩略图，密集时改用刻度。悬停查看时间，点击或拖动切帧，也可用上、下一帧按钮和键盘左右键。这里仅展示命中帧，不播放视频。展开画面文字可看完整 OCR、视觉描述及清晰度。

切帧优先定位覆盖该时刻的字幕，空档定位最近的字幕起点。点击字幕或段落中的句子可反查最近的帧，等距时取较早帧。进度条显示最新状态和耗时，点击右侧日志图标查看完整记录，按 Esc 返回。

## 设置中心

桌面使用左右两栏，手机使用顶部五项导航。方向键切换分区，Esc 关闭并返回原入口。下载、抽帧和字幕共用分段控件，数字参数使用同一组加减键。Pro 模式在导航和浮层使用半透明材质；需要时可在系统中减少透明度或动态效果。

## 核心特性（`0.1.0-alpha.13` 新增与保留）

- **硬字幕几何与内容双重门禁＋全片一致性回退**：`run_local_ocr` 记录四角点倾角与宽高比并收紧置信度（`>= 0.65`、过滤纯符号乱码）；`split_ocr_subtitle_and_screen` 同时校验水平倾角 `<= 12°`、居中字幕带、置信度 `>= 0.72` 与非道具/非 UI 文本，无可靠底部对话字幕时自动归还 `screen_text` 并平滑回退软字幕（含 `ai-zh`）；`download_video_with_ytdlp` 补齐 `source_meta.uploader`/`author` 使 UP 主水印过滤真实生效。
- **关键帧直显画面文字与视觉描述＋字幕 4 秒容差联动**：播放器下方同步直显 `#frameDescription` 与 `#frameScreenText`；帧切字幕仅在命中区间或时间差 `<= 4s` 时高亮，避免无字幕帧误高亮无关旧文本。
- **免费视觉池节流、429 短退避重试与大帧数均匀抽样**：`ApiPoolClient` 支持最小请求间隔与遇 `429` 退避重试，大帧数（`>40`）自动均匀送审上限 `72` 帧并改用 `3` 列 `6` 帧拼图；冷却时短暂等待恢复，避免连环空跑跳过。

- **Radix 12 阶色阶海拔＋聚焦型 Pro 辉光**：严格拉开画布（Step 1）→ 凹槽（Inset）→ 面板（Step 2）→ 控件（Step 3/4/5）及边框三阶（Step 6/7/8）感知亮度；修复暗色 Pro 辉光下激活态塌陷问题；辉光仅聚焦于首屏主入口与设置弹窗头部，整页主次起伏清晰。
- **M3 / Carbon 五级按钮体系＋动态状态胶囊**：区分 L1 实心主钮（`开始提取` / `保存轮换池配置`）、L2 色调次主钮（`复制 Markdown` / `立即整理` / `仅重筛`）、L3 抬升实体工具钮、L4 幽灵低频钮（`日志` / `恢复默认参数` / `关闭`）与 L5 警示钮（`停止任务`）；状态胶囊与实体按钮解耦并按实时状态切换 `.is-on`。
- **SVG Favicon＋单排防折行＋Playwright 实机渲染核验**：补齐内联 SVG `<link rel="icon">` 及服务端 `/favicon.ico`、`/favicon.svg`（HTTP 200）；收紧顶栏确保 `>=1200px` 单排不折行；通过 `ponytail` 清理遗留旧抽屉死样式。

- **统一五板块宽屏设置中心（消灭多层折叠）**：合并原侧滑抽屉与独立 API 池弹窗为左侧导航＋右侧平铺的宽屏弹窗（`视频提取` / `字幕与导出` / `评论采集` / `视觉与模型池` / `登录态与 Cookies`），4 项抽帧步进器直接 2×2 平铺，首页本地上传区直接内置外挂字幕框。
- **本地偏好全量持久化＋任务中止**：`localStorage` 记忆全部非凭据界面与提取参数（严禁存 API Key 与 Cookie）；新增 `POST /api/jobs/<id>/cancel` 与「停止任务」按钮，安全中断并清理临时视频。
- **字幕优先级、去重瘦身与四角落水印剔除**：区分人工官方软字幕与 `ai-*` 轨道（AI 软字幕与硬字幕并存时默认画面硬字幕优先＋空档补漏）；连续滚动硬字幕合并去重；提供「喂 AI 精简版 / 完整归档版」双模式切换与 >15,000 字手机附件上传提示；三重过滤四角落 `XXX-bilibili` / OCR 畸变串 / `1919` 图标误识及 `≥20%` 静态角标，绝不误删中部正文。
- **API 轮换池密钥保留、同平台自动复用与主提取管线直连**：
  - 弹窗重绘时完整保留尚未保存的新输入密钥；顶部 `+ 预设` 防重复建空卡并支持「+ 新增节点」；新增节点命中同 `provider` 或同 `base_url` 时通过 `inherit_key_from` 自动安全复用已存密钥（零明文回显）。
  - 阶段 `[3/4]` 正式接入 `_POOL_CLIENT`（`vlm_source="pool"|"manual"|"off"`）：当轮换池有可用视觉节点时默认免 `/models` 探测直连调用；关闭离线 OCR 且启用视觉 API 时自动输出结构化 `visual_desc` / `screen_text` / `subtitle_text` 并汇总 `hard_subtitles`（`source="vlm_vision"`）。

- **多免费 API 轮换池＋自动故障转移＋思考开关（`api_pool.py`）**：
  - 私有密钥仅保存在本机 `api_pool.local.json`（已在 `.gitignore` 中排除，同步/分享时绝不外传），另附无密钥模板 `api_pool.example.json`。
  - 内置 7 组免费 OpenAI 兼容预设：智谱视觉（`glm-4.6v-flash`）、智谱纯文本（`glm-4.7-flash`）、Google AI Studio（`gemini-3.5-flash-lite`）、OpenRouter 免费路由、Groq（`qwen/qwen3.8-27b`）、NVIDIA NIM、本地 LM Studio / Ollama。
  - 自动按优先级轮换，遇 `429`（冷却 60s）、`402`（冷却 15 分钟）、`401/403`、`5xx` 或超时无缝切换；支持全局/单节点思考模式开关（自动适配智谱/DeepSeek 与 Qwen/vLLM 参数，遇 400 自动剥离重试并记忆）。
- **OCR 底部硬字幕坐标拆离＋帧与字幕双向定位**：
  - 记录每帧 OCR 文本框归一化坐标（`ocr_boxes_detail`），自动剔除四角落高频固定台标/水印，拆离 `subtitle_text`（画面硬字幕）与 `screen_text`（画面文字），并去重合并为结构化 `hard_subtitles`。
  - `画面帧与字幕` 联动视图支持切换 `软字幕 / 硬字幕 OCR`、`原始版 / 整理版`、`带时间戳 / 连贯段落`，一键复制纯字幕及下载 `.txt` / `.srt`。
  - **独立免重跑按钮**：「重新提取字幕」（重拉官方软字幕或按底部区域如 `74%–98%` 毫秒级重拆硬字幕）与「重新整理字幕」（本地清洗或走免费 API 轮换池忠实校对，严禁删减观点）。
- **AI 高价值评论筛选（保留硬核争吵/杠精）＋独立重爬/重筛**：
  - 保留事实核查、数据/出处/一线经验及**有实质信息增量的争吵与硬核杠精**，剔除纯玩梗复读、灌水与无信息量骂街；非破坏性标注标签与理由，保留完整原始评论树。
  - 独立 `POST /api/tasks/<id>/refetch-comments`（`refetch` / `refilter`），零重下视频、零重抽帧、零重跑 OCR。
- **单一视觉焦点与 `cookies.txt` 一键扫描/粘贴/扩展联动**：保留顶栏下方通栏主入口、默认折叠「高级微调」4 步进器、单行进度日志、`GET /api/cookies/scan` 白名单脱敏扫描、`POST /api/cookies/import` 支持文件流 / `{"content": "<Netscape文本>"}` / Chrome MV3 `{"cookies": [...]}` 数组，前端一键「粘贴导入」（并兼容 `Ctrl+V` 粘贴与 `POST /api/ingest/bilibili` 可选附带 `cookies`），CORS/OPTIONS 仅放行 `127.0.0.1`、`localhost` 与 `chrome-extension://`，`wbi/main` WBI 重签名多页翻页与 B 站多 CDN Range 直下。

## 复制给 AI 助手自动配置（公开版引导提示词）

```text
请帮我配置当前目录的 video_intel_extract 免费 API 轮换池（零硬编码密钥、不上传任何隐私文件）：
1. 确认 .gitignore 已包含 api_pool.local.json、.env 与 cookies.txt；
2. 参考 api_pool.example.json 生成本地私有 api_pool.local.json，引导我依次获取并填入我自己的免费 API Key（推荐智谱 glm-4.6v-flash / glm-4.7-flash、Google AI Studio gemini-3.5-flash-lite、OpenRouter free、Groq 等）；
3. 默认将 global_thinking_mode 设为 "off" 以提速省额，并把已填 Key 的节点 enabled 设为 true；
4. 运行本地 http://127.0.0.1:51621/api/pool 确认返回全脱敏（无明文 Key），再逐个用 /api/pool/test 探测连通性并汇报延迟与状态。
```

## 开源致谢

B 站多 CDN 换源过滤（MCDN/P2P 慢节点识别与节点池治理）及 HTTP Byte Range 多线程并发下载策略借鉴自 MIT 协议开源项目 [MrTangLuyao/Bilibili-thread-ripper](https://github.com/MrTangLuyao/Bilibili-thread-ripper)，本项目以纯 Python 标准库实现适配逻辑，未强装外部二进制依赖。

## 快速开始

```bash
python -m venv .venv
# Windows: .venv\Scripts\python.exe -m pip install -r requirements.txt
# macOS/Linux: .venv/bin/python -m pip install -r requirements.txt
python server.py --port 51621
```

浏览器访问 `http://127.0.0.1:51621`。

## 手机访问与分享

默认仅监听本机回环。远程使用独立的 HTTPS 入口，先在本机登录自己的 Tailscale 网络，限制可访问该设备的成员。不要启用 Funnel，也不要向公网转发端口。

1. 确认该端口只用于本项目。运行 `tailscale serve --bg http://127.0.0.1:51621`，记下分配的 HTTPS 来源。若旧服务占用同一端口，请先等任务结束后停止它。
2. 在项目目录交互式执行 `.\.venv\Scripts\python.exe server.py --port 51621 --remote-auth --allow-origin https://machine.example.ts.net`。将示例来源换成实际地址，不带末尾斜杠。每次重启自动生成新的随机解锁码，控制台仅显示一次。后台启动需通过进程环境 VIE_AUTH_TOKEN 提供高强度随机值，不写入文件或命令行。
3. 手机接入相同私网，访问上一步的 HTTPS 地址，直接在解锁页输入一次。会话最多持续 12 小时，重启即失效。优先使用解锁页，带令牌的链接可能被浏览历史记录。本机管理密钥和登录态。远程用分享链接或上传文件发起任务，无法扫盘或指定电脑文件路径。仅将服务交给可信设备，访问令牌持有人共享远程任务权限。
4. 安装到主屏幕后可从支持分享目标的系统接收视频链接，分享仅填入，不自动提交。未显示分享目标时使用「粘贴」。断网仅能打开静态外壳，提取与导出须连接运行中的服务。停止共享可用 `tailscale serve --https=443 off`（仅该映射独占此端口时）。

参考 [Tailscale Serve](https://tailscale.com/docs/features/tailscale-serve) 和 [Web Share Target](https://developer.mozilla.org/en-US/docs/Web/Progressive_web_apps/Manifest/Reference/share_target)。

## 离线核验

在装好 requirements.txt 的隔离环境运行 `python -B -m unittest -v test_preview`。测试使用临时视频、内存模拟节点和随机回环端口，不连接外部视频站，也不使用真实服务密钥。

在另装有 Playwright、Pillow 和 Chrome 的测试环境中，可用 `python -B -m unittest -v test_browser` 检查桌面及手机四种主题，使用合成帧和字幕，不需要访问真实账号。
识图以当前任务实际生成的画面描述计数。API 池显示配置完整且未冷却的节点数，与识图成功帧数分开显示。
