<div align="center">

<img src="./src/hatldw/assets/logo.svg" alt="哈基米省流 HaTLDW Logo" width="96" height="96" />

# 哈基米省流 HaTLDW

**本地优先、极度省词元的视频多模态省流工作台 —— 把长视频压成图文时间轴与精华热评**

[![Version](https://img.shields.io/badge/Version-0.1.3--alpha.7-6366f1?style=flat-square)](#快速开始)
[![Python](https://img.shields.io/badge/Python-3.10%2B-38bdf8?style=flat-square)](#快速开始)
[![Mode](https://img.shields.io/badge/Local--First-Zero%20Telemetry-10b981?style=flat-square)](#隐私与安全)
[![Suite](https://img.shields.io/badge/HaGemini%20Suite-HaTLDW-818cf8?style=flat-square)](#致谢与免责声明)

[![快速启动 HaTLDW](https://img.shields.io/badge/⚡%20快速启动%20HaTLDW-2563eb?style=for-the-badge)](#快速开始)
&nbsp;&nbsp;
[![查看实机预览](https://img.shields.io/badge/%F0%9F%8E%AC%20%E6%9F%A5%E7%9C%8B%E5%AE%9E%E6%9C%BA%E9%A2%84%E8%A7%88-1e293b?style=for-the-badge)](#实机预览)

[效果](#实机预览) | [亮点](#核心亮点) | [快速开始](#快速开始) | [配置与模型池](#配置与模型池) | [隐私与安全](#隐私与安全) | [致谢与免责声明](#致谢与免责声明)

</div>

---

## 实机预览

> 下方全部截图均来自脱敏演示环境（合成占位帧与模拟节点，不含任何真实密钥、Cookie 或私人信息）。

<div align="center">
  <img src="./src/hatldw/assets/hero-workbench.png" alt="哈基米省流 HaTLDW 主入口与状态胶囊" width="100%" />
  <br/>
  <sub>一屏极简主入口：粘贴 B 站 / BV 号 / YouTube 链接或上传本地视频，状态胶囊实时一览清晰度、抽帧档位、OCR 与视觉池状态</sub>
</div>

---

## 0.1.3-alpha.7 检查点 2：OCR 子进程、硬件分级与本地视觉安全卸载

- DirectML 离线文字识别改走独立短命子进程：命令行只传临时 JSON 路径，静态遮罩走 `.npy` 临时文件；stdout 使用纯 ASCII 协议，stderr 独立落日志，固定 `CREATE_NO_WINDOW` 并在游戏共存时降优先级；任务纳入 Windows Job Object，取消/超时直接终止整个进程组并确认退出后才归还 GPU 槽位，崩溃或异常 EOF 从当前帧回退 CPU。
- 新增 Windows PDH 显存采样（`PdhAddEnglishCounterW` → `PdhGetCounterInfoW` → `PdhExpandWildCardPathW` → 逐项 `PdhAddCounterW`），按子进程真实 PID 与 DXGI AdapterLuid 验收专用显存回落；系统缺少计数器对象时如实标记为不可验证。
- 视频提取任务按硬件五档拦截本地视觉：档 0/档 1 与游戏共存一律跳过或改走云端视觉节点；仅设置中心手动覆盖档 2 及以上且未开启游戏共存时放行。回环 HTTP 统一绕过系统代理，服务识别校验 `/api/ps` 与 `/api/v1/models` 响应结构，任务结束仅卸载本任务新加载的 Ollama / LM Studio 实例，预加载模型保留不动。
- 双路径关闭思考：Ollama 在原始 HTTP 顶层与直连 SDK `extra_body` 发送 `reasoning_effort: none`，遇 400/422 剥离时记录警告并验证最终响应不含思考内容。
- 设置中心新增硬件探测、五档生效档位、游戏共存切换与一键应用推荐参数；新增本机 `GET/POST /api/hardware`，远程访问返回 403；前端既有 0.1.2-beta.1 视觉样式与六层 CSS 顺序保持不变。

[返回顶部](#哈基米省流-hatldw)
## 0.1.3-alpha.6 4K 抽帧性能重构与保留素材改参重跑

- 阶段一抽帧改为 PyAV 帧级多线程解码（`thread_type="AUTO"`）+ 单会话复用 `VideoReformatter` 在 C 层等比缩到 320px 小图后再裁底 22%，切变阈值经 4K 真值合成片四档校准保持 27.0；非采样/非切变帧跳过拉普拉斯与 4K 原图转换，关键帧默认限宽 1920px 落盘；阶段缓存版本升至 `v: 2`。
- 扫描满 15 秒后按已推进视频时长实时上报 `eta_sec`，预计超过 600 秒附带 `slow_warning` 中文预警；任务进入阶段 1/2/3 后可点「停止并改参」保留已下载视频、字幕与热评，修改参数后以全新任务与全新日志表跳过下载、原地从抽帧重跑；新增「放弃保留素材」与 24 小时过期暂存清扫（活跃引用与正在重跑素材不误删）。
- 极速档 `NONREF` 跳帧保持全量解码（4K 合成片基准未达“耗时缩短 > 30%”硬判据）；硬件解码默认关闭并预留 `off` / `d3d11va` / `cuda`；阶段二 DirectML/CUDA 推理异常回退 CPU 时输出脱敏后的异常类型与简短原因。
- 修复 CSS `@layer` 小锁图标跨层回归（规则迁至末层 `states.css`，登录态解锁后 1080p/原画小锁隐藏）；日志新增整型 `ts_ms` 与任务内递增 `seq`，前端本地日志使用独立 `local_seq`，跨零点及同毫秒混排顺序确定。
- `scripts/verify_release.py` 外部锚点改由环境变量 `HATLDW_VERIFY_ANCHOR` 提供并新增 `--require-anchor` 与本机 `scripts/.anchor-required` 双保险（加入 `.gitignore`，公开仓不提交），缺失或不匹配直接非零退出。

[返回顶部](#哈基米省流-hatldw)
## 0.1.3-alpha.5 前端原生分层与 ES Modules 拆分

- 保持零视觉改动：`app.css` 拆为 `styles/` 下 tokens、base、layout、components、themes、states 六层，全部 `!important` 收归末层 `states.css`，`@property --vie-prism-angle` 归入 `tokens.css`；原深色炭灰收官、三档按压与键盘焦点环层叠顺序保持等价。
- `app.js` 拆为 `modules/` 下 9 个原生 ES Modules，入口仅静态 import 并保持 `init()` 原有调用顺序与 `vie-shell-ready` 末次派发；共享常量、状态、DOM 辅助集中于底层模块，静态依赖图零循环。
- 服务端新增 `/styles/*.css` 与 `/modules/*.js` 白名单静态路由（resolve 后目录约束与精确 MIME）；Service Worker 缓存名升至 `vie-shell-0.1.3-alpha5-v1` 并覆盖新模块路径；便携清单与离线/浏览器契约测试同步。
- 新增 `scripts/verify_release.py` 发布总检脚本（外部只读锚点自校验、语法/隐私/导入边界/ES Modules 循环依赖/全量离线测试，`--with-browser` 单次合跑浏览器验收）。

[返回顶部](#哈基米省流-hatldw)
## 0.1.3-alpha.4 目录重整与路径加固

- 后端迁入标准 PyPA `src/hatldw/` 包，`web/` 与 `assets/` 随包分发；根目录保留零状态单向兼容转发入口，`packaging/pack_portable.py` 为唯一打包实现。
- 新增 `paths.py` 三态数据目录解析（`HATLDW_DATA_DIR` → `.portable` 同级 `data/` → 冻结态 `%AppData%\HaTLDW`，源码开发态仍为仓库根目录）与 `runtime.py` 进程级共享 API 池/冷却表；安装目录只读时不写入资源目录。
- `HaTldwHTTPServer` 类属性 `request_queue_size = 128`，启动时断言队列配置生效；修复 ASR 单顶层长块动态细分后工作线程被初始块数截断为 1 的并发边界。
- 前端 `app.css` 与 `app.js` 保持不变；仅同步 `index.html` 版本号与 `sw.js` 缓存名 `vie-shell-0.1.3-alpha4-v1`。

## 0.1.3-alpha.3 纯后端热修

- ASR 混合池改为单一全片覆盖队列：有时戳节点存在时切 5–8 分钟长块；无时戳节点认领超过自身 `max_chunk_seconds` 的区间时，仅对该区间按既有静音点动态细分为 30–45 秒子块（2s 重叠、严格落在父区间内），子块可被任意健康节点接手。全片音频只转录 1 倍覆盖，废弃 timed+short 两套计划并行双跑。
- ASR 节点冷却与滚动预算（RPM/RPD/ASH/ASD）持久化在 `ApiPoolClient` 上并跨任务生效，`/api/pool` 的 `cooldown_sec` 与 `asr_available_count` 实时反映；`_call_openai()` 在自动语种时省略 `language` 表单字段。
- `test_node()` 对纯 ASR 节点用 0.5 秒 16 kHz 单声道 24 kbps 测试 MP3 探测对应听写协议（OpenAI/Cloudflare/Deepgram/AssemblyAI），绝不请求 `/chat/completions`；拦截未替换的 `{account_id}` 占位与缺失的 base_url/model/api_key，失败信息脱敏且不回显 Bearer、Token 或裸 Key。

## 0.1.3-alpha.2 纯后端更新

- 抽帧升级为 PyAV 容器时间戳解码与 PySceneDetect 裁底切变检测：切变与帧差仅计算去掉底部 20%–25% 后的上半主画面，静态 PPT 用低阈值增量帧差辅检；底部字幕带只写硬字幕列表，非台词底栏杂字直接丢弃，不再回流画面要点。
- API 池新增 `asr` 听写能力与 6 组默认关闭的免费/外挂预设（硅基流动 SenseVoice、Groq Whisper Turbo、Cloudflare Whisper Turbo、Deepgram Nova-3 赠金溢出、AssemblyAI Universal-2 赠金溢出、本地 OpenAI 兼容端点）；`/api/pool` 同步输出 `asr_available_count` / `asr_enabled_count`，鉴权头一律使用不随重定向转发的请求头并脱敏错误文本。
- 新增 `asr_router.py`：16 kHz 单声道 24 kbps MP3 静音切片（默认 2s 重叠）、时戳节点 5–8 分钟长块、无时戳节点 30–45 秒短块、共享待办队列 + 节点级信号量 + 全局并发不超过 6 的动态抢单、429/5xx/超时冷却与自动退回队列、按 `(source_audio_sha256, start_ms, end_ms)` 复用的通用切片缓存、确定性偏移合并与 70% 时间交集去重。
- 字幕优先级锁死为：人工官方软字幕 ＞ 在线 ASR 轮换池 ＞ 净化底部硬字幕 OCR ＞ 平台 AI 软字幕；音轨、切片听写与抽帧产物均支持阶段缓存复用，既有 AI 整理字幕入口继续兼容。

## 0.1.1 纯后端更新

- Google AI Studio 节点自动使用 Gemini 原生 REST：`x-goog-api-key` 认证，支持文本与 `inlineData` base64 多模态输入；按模型代际转换 `thinkingConfig`，并在不支持时自动降级/剥离。测速失败原因会显示脱敏后的 `error.status`、`error.message` 与 `details.reason`。
- 云端免费视觉池新增 `max_vlm_batches`（默认 16 批，范围 4–40），超量时按全片时间轴均匀抽样覆盖首尾；任务快照新增 `vlm_cooling_down` / `can_skip_vlm` / `vlm_skipped`，可用 `POST /api/tasks/<job_id>/skip-vlm` 或 `/api/jobs/<job_id>/skip-vlm` 安全跳过后续视觉批次。
- 抽帧改为顺序解码与有界 CPU 线程池解耦；DirectML OCR 使用多线程异步预取；录屏类高频界面 OCR 行会按跨帧频次与模糊变体统计剔除，官方人工软字幕存在且画面文字冗余时「喂 AI 精简版」自动压缩单帧 OCR 长度，完整版保留全量明细。

## 核心亮点

### 1. 五板块宽屏设置中心（所见即所得）
把视频提取、字幕与导出、评论采集、视觉与模型池、登录态与 Cookies 五大模块清晰分开；预设档位（极速 / 均衡 / 精细）一键切换，核心参数全部平铺可调。

<div align="center">
  <img src="./src/hatldw/assets/settings-center.png" alt="五板块宽屏设置中心" width="88%" />
</div>

### 2. 硬字幕与画面文字联动视图
自动按帧差与清晰度筛出高信息量关键帧，支持本地离线文字识别与画面描述双显；按水平倾角与居中字幕带自动识别真实硬字幕，避免把画面里的铭牌、斜拍文字误切进字幕轨，切帧与字幕双向定位。

<div align="center">
  <img src="./src/hatldw/assets/frames-subtitles.png" alt="硬字幕与画面文字联动视图" width="88%" />
</div>

### 3. 热门评论树与 AI 精选
抓取 B 站热门主评与高赞楼中楼，支持一键用免费文本模型筛出高信息密度讨论；结果区一键复制「喂 AI 精简版」或导出完整 Markdown、JSON、TXT 与 SRT。

<div align="center">
  <img src="./src/hatldw/assets/comments-tree.png" alt="热门评论树与 AI 精选视图" width="88%" />
</div>

---

## 断线与多标签页

应用只从网络读取外壳与接口。断线后状态胶囊可立即复检，回到页面或网络恢复时自动重连。若页面版本和服务不同，请保存未提交内容后点更新提示。新版不再用旧缓存显示工作台，导航离线时显示自动重连页。
各标签页独立浏览，通过处理队列查看同一服务内的任务进度。取消会停止指定任务。重复启动遇到端口占用时，可在已有地址的 /api/health 确认服务版本。

## 视频库与批量任务

- 链接或 BV 号用 Shift+Enter 换行，回车提交。队列按顺序执行，可逐条取消。本次进程退出后队列不保留，已完成的时间轴仍可检索。
- Ctrl+K 或 Cmd+K 搜标题、链接和画面要点。深搜包含字幕和评论。索引保存在 runs/search.sqlite3。点字幕命中可定位原帧，分组可选 1、3、5、10 条。
- 处理队列面板内可勾选导出内容，历史多选可合并 Markdown 或 EPUB。EPUB 内嵌配图，文字格式只提供图片路径。词元量按 UTF-8 字节粗估。
- 追问和主题高光仅在主动提交时向配置的文本节点发送问题及相关字幕、画面文字，最多取 16000 字符。记录保存在对应任务的 questions.json。系统通知须主动启用。

## 快速开始

```bash
# 1. 创建并激活独立虚拟环境
python -m venv .venv
.venv\Scripts\activate  # Windows

# 2. 安装轻量依赖
pip install -r requirements.txt

# 3. 以可编辑方式安装本包（构建后端为 setuptools）
pip install setuptools
pip install -e . --no-build-isolation --no-deps

# 4. 启动本地工作台（仅监听本机回环地址）
python -m hatldw --host 127.0.0.1 --port 51621
```

打开浏览器访问 `http://127.0.0.1:51621` 即可使用。

> 根目录 `server.py` 保留为零状态兼容入口，`python server.py` 等价；命令行也可直接运行 `video_intel_extract.py` 批量处理本地视频与外挂字幕。

### 目录结构

```text
src/hatldw/             Python 包（核心模块、paths.py、runtime.py）
src/hatldw/web/         前端静态资源（随包分发，本阶段视觉零改动）
src/hatldw/assets/      README 截图与 Logo（随包分发）
tests/                  离线测试（test_layout_and_paths.py 等）
packaging/              便携 ZIP 打包脚本（无 __init__.py）
docs/                   项目规范手册（naming_and_layout.md）
pyproject.toml          setuptools 构建、包数据、ruff 与 import-linter 配置
根目录薄转发 *.py       仅导出 hatldw.*，不保存任何状态
```

---

## MCP 无头接入

后端提供仅走 stdio 的 MCP v2 无头入口 `mcp_server.py`，只暴露 4 个全脱敏工具：`extract_video`（仅接受 http/https 链接或 B 站 BV 号）、`get_task_status`、`get_result_markdown`（默认 12,000 / 最大 30,000 字符游标分页）与 `search_library`。协议帧由官方 SDK 的 `stdio_server()` 在文件描述符层隔离，日志统一写入 `stderr`。

在支持 MCP 的宿主中登记（`cwd` 设为项目根目录；若宿主不支持 `cwd`，把 `command` 换成项目内 `.venv\Scripts\python.exe` 的路径）：

```json
{
  "mcpServers": {
    "hatldw": {
      "command": ".venv\\Scripts\\python.exe",
      "args": ["mcp_server.py"],
      "cwd": "."
    }
  }
}
```

> 依赖见 `requirements.txt` 中的 `mcp>=2,<3`；离线单测运行 `.venv\Scripts\python.exe tests\test_mcp.py`，目录/路径契约测试运行 `.venv\Scripts\python.exe tests\test_layout_and_paths.py`。

---

### 离线 OCR 加速

默认安装使用 CPU。设置中心 → 视频提取 → 离线 OCR 可选自动、优先 GPU 或仅 CPU。自动和优先 GPU 都会尝试已安装的独显后端，初始化或推理失败时从当前帧切回 CPU。GPU 每次处理一个任务，其他任务使用 CPU。线程上限 12 时，长视频的 CPU 模式使用 4 个独立实例，每个 3 线程。顶栏显示设备，任务日志记录实际配置。`/api/health` 的 `ocr_device` 空闲时表示启动时核验的默认设备，识别期间显示活动任务的后端。

文字倒置检测默认关闭。需要识别旋转 180° 的文字或复现旧版行为时开启。识别批量保留 6，密集帧测试中 16 和 32 更慢且改变了部分文本。命令行对应 `--ocr-device auto|gpu|cpu` 和 `--use-cls`。

Windows 可在**新的独立虚拟环境**按上方步骤装好基础依赖，再执行以下命令。每个环境只保留一种 ONNX Runtime。切换前停止使用该环境的进程。

```powershell
python -m pip uninstall -y onnxruntime
python -m pip install -r requirements-gpu.txt
python -m pip check
```

- [DirectML](https://onnxruntime.ai/docs/execution-providers/DirectML-ExecutionProvider.html) 使用上面的命令。若系统未提供独显标志，将使用 CPU。
- [NVIDIA CUDA](https://onnxruntime.ai/docs/execution-providers/CUDA-ExecutionProvider.html) 请先核对显卡驱动及 CUDA、cuDNN 版本，将第二行换成 `python -m pip install "onnxruntime-gpu[cuda,cudnn]"`。
- 已装 [OpenVINO EP](https://onnxruntime.ai/docs/execution-providers/OpenVINO-ExecutionProvider.html) 和 OpenVINO Python 运行库时，只选可确认的 Intel 独显，跳过 NPU。恢复 CPU 可在新环境安装 `requirements.txt`。

## 配置与模型池

- **多节点免费视觉 / 文本轮换池**：复制包内示例 `src/hatldw/api_pool.example.json` 为数据目录（源码开发态为仓库根目录）的本机私有 `api_pool.local.json`（已被 `.gitignore` 严格忽略），即可在设置中心管理智谱、Google AI Studio、OpenRouter、Groq 或本地 LM Studio / Ollama 节点。
- **自动节流与防限频**：内置请求间隔控制、遇 `429` 短退避重试、冷却切换及大帧数均匀抽样拼图策略，降低单条长视频触发平台限流中断的概率。
- **本地偏好记忆**：界面主题、清晰度、抽帧参数与导出档位自动记忆在浏览器本地（绝不保存任何 API Key 或 Cookie 原文）。

---

## 隐私与安全

- **仅限本机访问**：默认严格绑定 `127.0.0.1`，不向公网暴露任何端口。
- **零硬编码凭据**：所有密钥与登录态仅驻留本地受忽略文件；后端接口返回强制脱敏，日志不打印任何原文。
- **临时视频自动清理**：链接直扒模式默认在提取完成后自动删除临时原视频文件，仅保留关键帧缩略图与图文报告。

---

## 致谢与免责声明

- **开源致谢**：B 站多 CDN 换源与多线程 Range 分片并发下载思路借鉴自 MIT 开源项目 [`MrTangLuyao/Bilibili-thread-ripper`](https://github.com/MrTangLuyao/Bilibili-thread-ripper)，感谢原作者的优秀贡献。
- **家族联动**：与 **HaGemini HUD** 同属个人效率工具组合。

> **免责声明**：本工具为纯本地运行的视频多模态内容分析、学习笔记与无障碍信息辅助工具，默认仅临时解析并自动删除临时文件、不提供音视频成品下载保存；严禁用于侵犯版权、未经授权二次分发、商业盗搬或绕过平台付费限制。使用者须遵守目标平台服务条款与当地法律法规并自负全责。
