"""python -m hatldw 启动本地 Web 工作台。"""
from __future__ import annotations

from hatldw.runtime import get_shared_runtime
from hatldw.server import main as _server_main


def main() -> None:
    get_shared_runtime()
    _server_main()


if __name__ == "__main__":
    main()
