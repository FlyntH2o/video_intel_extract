# 命名与目录布局规范

本手册约束 HaTLDW 的目录职责、文件名风格与开发期静态检查边界。变更布局前先改本手册与测试。

## PyPA src 布局

- `src/hatldw/` 是唯一可导入的 Python 包源码目录，安装后由 `setuptools` 发现。
- 包内只读静态资源固定在 `src/hatldw/web/`、`src/hatldw/assets/` 与 `src/hatldw/api_pool.example.json`。
- 运行期可写数据只写入 `hatldw.paths.resolve_data_dir()` 返回的数据目录；不得写入包目录或安装目录。
- 数据目录优先级为 `HATLDW_DATA_DIR` → 程序或项目根目录同级 `.portable` 标记对应的 `data/` → 冻结态 `%AppData%\HaTLDW`（非 Windows 为 `~/.hatldw`）→ 源码开发态仓库根目录。
- 根目录保留的 `server.py`、`mcp_server.py`、`video_intel_extract.py`、`api_pool.py`、`asr_router.py`、`library_tools.py`、`pack_portable.py` 只做零状态单向转发，不定义全局变量、缓存或单例。
- `packaging/pack_portable.py` 是唯一便携打包实现；`packaging/` 不得放置 `__init__.py`，避免遮蔽第三方 `packaging` 库。

## 命名规范

- Python 模块、函数、变量使用 `snake_case`；类与异常使用 `PascalCase`；常量使用 `UPPER_SNAKE_CASE`。
- 前端 HTML、CSS、JS、图片与清单等静态资源文件名使用 `kebab-case`（含版本化缓存名时同样以连字符分隔单词）。
- 测试文件以 `test_` 开头，统一放在顶层 `tests/`；运行脚本从 `tests/` 定位仓库根目录时使用 `.parent.parent`。
- 文档使用小写英文与下划线，如 `docs/naming_and_layout.md`。

## tests 与 packaging 分工

- `tests/` 只放可离线重复执行的自动化测试，不承载运行时业务逻辑；路径、导入、转发层与打包清单契约由 `tests/test_layout_and_paths.py` 确定性校验。
- `packaging/` 只放构建与分发脚本；便携 ZIP 必须包含 `src/hatldw/`（含 `web/` 与 `assets/`）、`packaging/pack_portable.py`、`pyproject.toml` 与 `docs/`，并排除 `.venv`、`.git`、私有配置与 GB 级模型权重。

## 开发期检查工具边界

- Python 主检查使用 `ruff` 与 `import-linter>=2.9,<3`；二者已在 `pyproject.toml` 的 `dev` 可选依赖与工具配置中声明，本阶段不联网安装。
- `tach-org/tach` 仅作为 Python 分层检查的备选，不替代 `import-linter` 的主检查地位。
- 阶段二前端 ES Modules 循环依赖扫描选用 `dependency-cruiser`；`madge` 已停止维护，仅可作人工辅助参考。
- `ls-lint` 在 Windows 仅使用官方预编译二进制或 `scoop install main/ls-lint`，严禁要求模型自行编译 Go 工具链。

## 编辑约定

- `.editorconfig` 锁定 UTF-8、LF、末尾换行；Python 使用 4 空格缩进，Web 文件使用 2 空格缩进。
- 本阶段 `app.css` 与 `app.js` 保持阶段定稿内容不变；拆分 CSS 层与 ES Modules 留待阶段二。
