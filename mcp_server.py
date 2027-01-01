"""根目录单向兼容转发：实现位于 hatldw.mcp_server，本模块不保存任何状态。"""
from __future__ import annotations

from hatldw.mcp_server import *  # noqa: F401,F403
from hatldw.mcp_server import main


def __getattr__(name):
    import hatldw.mcp_server as _impl
    return getattr(_impl, name)


if __name__ == "__main__":
    main()
