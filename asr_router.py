"""根目录单向兼容转发：实现位于 hatldw.asr_router，本模块不保存任何状态。"""
from __future__ import annotations

from hatldw.asr_router import *  # noqa: F401,F403


def __getattr__(name):
    import hatldw.asr_router as _impl
    return getattr(_impl, name)
