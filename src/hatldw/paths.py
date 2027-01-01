"""只读包内静态资源与可写用户数据目录的三态解析。"""
from __future__ import annotations

import os
import sys
from importlib import resources
from pathlib import Path

PACKAGE_NAME = "hatldw"
PORTABLE_MARKER = ".portable"


def _package_dir() -> Path:
    return Path(__file__).resolve().parent


def _project_root() -> Path:
    package_dir = _package_dir()
    for candidate in (package_dir, *package_dir.parents):
        if (candidate / "pyproject.toml").is_file():
            return candidate
    return package_dir


def _program_root() -> Path:
    return Path(sys.executable).resolve().parent


def resolve_resource_dir() -> Path:
    """定位包内只读静态资源目录（web/、assets/、api_pool.example.json）。"""
    try:
        root = resources.files(PACKAGE_NAME)
        if root.joinpath("web", "index.html").is_file():
            return Path(str(root)).resolve()
    except (ModuleNotFoundError, AttributeError, TypeError, FileNotFoundError, OSError):
        pass
    return _package_dir()


def resolve_data_dir() -> Path:
    """按 环境变量 → .portable 标记 → 冻结态默认 → 源码仓库根 的顺序解析可写数据目录。"""
    override = os.environ.get("HATLDW_DATA_DIR", "").strip()
    if override:
        return Path(override).expanduser().resolve()
    project_root = _project_root()
    for base in (project_root, _program_root()):
        try:
            if (base / PORTABLE_MARKER).is_file():
                return (base / "data").resolve()
        except OSError:
            continue
    if getattr(sys, "frozen", False):
        if os.name == "nt":
            appdata = os.environ.get("APPDATA", "").strip()
            base = Path(appdata).expanduser() if appdata else Path.home() / "AppData" / "Roaming"
            return (base / "HaTLDW").resolve()
        return (Path.home() / ".hatldw").resolve()
    return project_root.resolve()
