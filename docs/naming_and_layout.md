# 命名与目录布局规范

本手册约束 HaTLDW 的目录职责、文件名风格与开发期静态检查边界。变更布局前先改本手册与测试。

## PyPA src 布局

- `src/hatldw/` 是唯一可导入的 Python 包源码目录，安装后由 `setuptools` 发现。
- 包内只读静态资源固定在 `src/hatldw/web/`、`src/hatldw/assets/` 与 `src/hatldw/api_pool.example.json`。
- 阶段二 `src/hatldw/web/` 保持入口 `app.css`、`app.js`、`index.html`、`sw.js` 不变；`web/styles/` 下固定 6 份原生化样式文件（`tokens.css`、`base.css`、`layout.css`、`components.css`、`themes.css`、`states.css`），`web/modules/` 下为 9 个零循环依赖的 ES Modules（`config.js`、`state.js`、`theme-manager.js`、`controls-manager.js`、`api-models.js`、`review-player.js`、`comments-tree.js`、`library-queue.js`、`task-connection.js`）。
- `app.css` 首行只声明六层顺序 `@layer tokens, base, layout, components, themes, states;`，其后只放六条带 `layer()` 的 `@import`；全部 `!important` 仅允许出现在末层 `states.css`，前五层不得出现。
- 运行期可写数据只写入 `hatldw.paths.resolve_data_dir()` 返回的数据目录；不得写入包目录或安装目录。
- 数据目录优先级为 `HATLDW_DATA_DIR` → 程序或项目根目录同级 `.portable` 标记对应的 `data/` → 冻结态 `%AppData%\HaTLDW`（非 Windows 为 `~/.hatldw`）→ 源码开发态仓库根目录。
- 根目录保留的 `server.py`、`mcp_server.py`、`video_intel_extract.py`、`api_pool.py`、`asr_router.py`、`library_tools.py`、`pack_portable.py` 只做零状态单向转发，不定义全局变量、缓存或单例。
- `packaging/pack_portable.py` 是唯一便携打包实现；`packaging/` 不得放置 `__init__.py`，避免遮蔽第三方 `packaging` 库。

## 命名规范

- Python 模块、函数、变量使用 `snake_case`；类与异常使用 `PascalCase`；常量使用 `UPPER_SNAKE_CASE`。
- 前端 HTML、CSS、JS、图片与清单等静态资源文件名使用 `kebab-case`（含版本化缓存名时同样以连字符分隔单词）。
- 上述命名由 `tests/test_layout_and_paths.py::test_05_directory_and_file_naming` 递归覆盖 `web/`、`web/styles/`、`web/modules/` 全部文件。
- 测试文件以 `test_` 开头，统一放在顶层 `tests/`；运行脚本从 `tests/` 定位仓库根目录时使用 `.parent.parent`。
- 文档使用小写英文与下划线，如 `docs/naming_and_layout.md`。

## tests 与 packaging 分工

- `tests/` 只放可离线重复执行的自动化测试，不承载运行时业务逻辑；路径、导入、转发层与打包清单契约由 `tests/test_layout_and_paths.py` 确定性校验。
- `packaging/` 只放构建与分发脚本；便携 ZIP 必须包含 `src/hatldw/`（含 `web/` 与 `assets/`）、`packaging/pack_portable.py`、`pyproject.toml` 与 `docs/`，并排除 `.venv`、`.git`、私有配置与 GB 级模型权重。
- `tests/test_preview.py` 校验 `/styles/*.css` 与 `/modules/*.js` 的白名单路由、精确 MIME、目录穿越 404 与远端会话鉴权；`tests/test_browser.py` 通过聚合读取入口与全部分层文件检查样式规则，并只在过滤无限循环动画后安全等待有限过渡。

## 开发期检查工具边界

- Python 主检查使用 `ruff` 与 `import-linter>=2.9,<3`；二者已在 `pyproject.toml` 的 `dev` 可选依赖与工具配置中声明，本阶段不联网安装。
- `tach-org/tach` 仅作为 Python 分层检查的备选，不替代 `import-linter` 的主检查地位。
- 阶段二前端 ES Modules 循环依赖扫描选用 `dependency-cruiser`；`madge` 已停止维护，仅可作人工辅助参考。
- `ls-lint` 在 Windows 仅使用官方预编译二进制或 `scoop install main/ls-lint`，严禁要求模型自行编译 Go 工具链。
- 发布总检统一入口为 `scripts/verify_release.py`，不使用 `pre-commit`，仅用 Python 标准库串联：自有 SHA-256 与外部只读锚点比对、Python `py_compile` 与 Node `--check`、隐私与危险 DOM 扫描、AST 导入边界、纯 Python ES Modules 循环依赖扫描，以及离线单测。传入 `--with-browser` 时单次合跑完整 `tests/test_browser.py`；未安装的 `ruff`、`import-linter`、`dependency-cruiser` 只如实报告，不联网安装。
- 外部锚点默认路径为工作区之外的 `C:\Users\Flynt\Documents\deepseek-harness\default-workspace\.hatldw_verify_anchor.sha256`，只保存脚本自身的 SHA-256 并设为只读；脚本改动后必须更新锚点并完整重跑总检。

## 编辑约定

- `.editorconfig` 锁定 UTF-8、LF、末尾换行；Python 使用 4 空格缩进，Web 文件使用 2 空格缩进。
- `index.html` 只把入口脚本切换为 `<script type="module" src="/app.js"></script>`；`<head>` 内同步首帧防闪预读脚本与 `setTimeout(reveal, 760)` 兜底保持原样。
- `app.js` 仅保留静态 `import`、原有 `init()` 调用顺序和末尾 `bindConnection().finally(() => document.dispatchEvent(new Event('vie-shell-ready')))`；子模块不得使用启动路径动态 `import()` 或 top-level `await`。
