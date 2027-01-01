"""进程级运行时上下文：路径、共享 ApiPoolClient 与冷却表。"""
from __future__ import annotations

import threading
from dataclasses import dataclass
from pathlib import Path

from hatldw.api_pool import ApiPoolClient
from hatldw.paths import resolve_data_dir, resolve_resource_dir


@dataclass
class AppRuntime:
    resource_dir: Path
    data_dir: Path
    web_dir: Path
    assets_dir: Path
    runs_dir: Path
    ingest_dir: Path
    models_dir: Path
    pool_config_path: Path
    pool_client: ApiPoolClient

    def ensure_directories(self) -> None:
        for directory in (self.runs_dir, self.ingest_dir):
            directory.mkdir(parents=True, exist_ok=True)

    def cooldown_snapshot(self) -> dict[str, float]:
        return self.pool_client.get_cooldowns_snapshot()


def build_runtime(*, data_dir: Path | str | None = None, resource_dir: Path | str | None = None,
                  pool_client: ApiPoolClient | None = None) -> AppRuntime:
    resource = (Path(resource_dir) if resource_dir is not None else resolve_resource_dir()).resolve()
    data = (Path(data_dir) if data_dir is not None else resolve_data_dir()).resolve()
    client = pool_client if pool_client is not None else ApiPoolClient(config_path=data / "api_pool.local.json")
    return AppRuntime(
        resource_dir=resource,
        data_dir=data,
        web_dir=resource / "web",
        assets_dir=resource / "assets",
        runs_dir=data / "runs",
        ingest_dir=data / "ingest_queue",
        models_dir=data / "models",
        pool_config_path=data / "api_pool.local.json",
        pool_client=client,
    )


_SHARED_RUNTIME: AppRuntime | None = None
_SHARED_LOCK = threading.Lock()


def get_shared_runtime() -> AppRuntime:
    global _SHARED_RUNTIME
    if _SHARED_RUNTIME is None:
        with _SHARED_LOCK:
            if _SHARED_RUNTIME is None:
                _SHARED_RUNTIME = build_runtime()
    return _SHARED_RUNTIME
