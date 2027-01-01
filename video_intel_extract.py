"""根目录单向兼容转发：实现位于 hatldw.video_intel_extract，本模块不保存任何状态。"""
from __future__ import annotations

from hatldw.video_intel_extract import *  # noqa: F401,F403
from hatldw.video_intel_extract import main


def __getattr__(name):
    import hatldw.video_intel_extract as _impl
    return getattr(_impl, name)


if __name__ == "__main__":
    raise SystemExit(main())
