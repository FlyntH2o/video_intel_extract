"""根目录单向兼容转发：用 importlib 按文件路径加载 packaging/pack_portable.py，不保存任何状态。"""
from __future__ import annotations

import importlib.util
from pathlib import Path


def _backend():
    path = Path(__file__).resolve().parent / "packaging" / "pack_portable.py"
    spec = importlib.util.spec_from_file_location("hatldw_packaging_pack_portable", path)
    if spec is None or spec.loader is None:
        raise ImportError("无法加载 packaging/pack_portable.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def __getattr__(name):
    return getattr(_backend(), name)


def main(argv=None):
    return _backend().main(argv)


if __name__ == "__main__":
    raise SystemExit(main())
