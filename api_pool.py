"""根目录单向兼容转发：实现位于 hatldw.api_pool，本模块不保存任何状态。"""
from __future__ import annotations

from hatldw.api_pool import *  # noqa: F401,F403


def __getattr__(name):
    import hatldw.api_pool as _impl
    return getattr(_impl, name)
