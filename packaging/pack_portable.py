#!/usr/bin/env python3
"""哈基米省流 HaTLDW 便携离线打包脚本（严格排除 GB 级模型权重、虚拟环境与全部私有配置）。"""
from __future__ import annotations

import argparse
import re
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EXCLUDE_DIRS = {".git", ".venv", "__pycache__", "runs", "ingest_queue", "dist", "build", "node_modules",
                ".secrets", ".pytest_cache", "data", "video_extract_out", "scratch", "playwright-report",
                "test-results"}
EXCLUDE_NAMES = {"api_pool.local.json", "cookies.txt", ".env", ".env.local", ".DS_Store", "Thumbs.db", "desktop.ini",
                 ".anchor-required", ".portable", "auth.json", "token.json"}
EXCLUDE_EXTS = {".pyc", ".pyo", ".log", ".gguf", ".safetensors", ".bin", ".pt", ".pth", ".ckpt"}
PRIVATE_RE = re.compile(
    r"(?:^|/)(?:api_pool\.local\.json|.*\.local\.json|.*\.local(?:\..*)?|"
    r".*cookies?\.txt|.*_cookies\.txt|\.env(?:\..*)?|"
    r"credentials.*\.json|client_secret.*\.json|"
    r".*\.(?:tmp(?:\..*)?|part|pem|key))$",
    re.I,
)
MAX_ONNX_BYTES = 50 * 1024 * 1024

MODELS_GUIDE_TXT = """哈基米省流 HaTLDW · 本地 models/ 离线模型包目录说明
================================================

本便携包不包含 GB 级大模型权重文件。默认安装依赖后即可使用内置轻量 OCR。

1. 离线 OCR 模型包（可选）：
   将 PP-OCRv5 Mobile 或 Server 的 det / rec（可选 cls）ONNX 文件放入：
     models/ocr/
   启动后在设置中心「视觉与模型池 → 本地 models/ 离线包校验」点击刷新即可检测并自动挂载。

2. 本地视觉模型权重（可选，需独显或 Mac 统一内存）：
   可将 PaddleOCR-VL-1.8、GLM-OCR 或 Qwen3.5-4B 等权重文件放入：
     models/vlm/
   并在本地 LM Studio / Ollama 中加载，然后在设置中心推荐模型卡片一键填参。

3. 零独显推荐：
   在设置中心填入免费云端视觉节点（如智谱 glm-4.6v-flash / Gemini Flash-Lite），无需下载本地大模型。
"""


def read_app_version() -> str:
    src = (ROOT / "src" / "hatldw" / "video_intel_extract.py").read_text(encoding="utf-8")
    m = re.search(r'^APP_VERSION\s*=\s*"([^"]+)"', src, re.M)
    return m.group(1) if m else "dev"


def collect_portable_files(root: Path = ROOT) -> list[Path]:
    files: list[Path] = []
    for p in sorted(root.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(root)
        if any(part in EXCLUDE_DIRS or part.endswith(".egg-info") for part in rel.parts):
            continue
        if p.name in EXCLUDE_NAMES or PRIVATE_RE.search(rel.as_posix()):
            continue
        if p.suffix.lower() in EXCLUDE_EXTS:
            continue
        if p.suffix.lower() == ".onnx" and p.stat().st_size > MAX_ONNX_BYTES:
            continue
        files.append(p)
    return files


def build_portable_zip(out_path: Path, root: Path = ROOT, dry_run: bool = False) -> dict:
    files = collect_portable_files(root)
    manifest = [p.relative_to(root).as_posix() for p in files]
    manifest.append("models/README.txt")
    if dry_run:
        return {"ok": True, "dry_run": True, "count": len(manifest), "files": manifest}

    out_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for p in files:
            arcname = p.relative_to(root).as_posix()
            zf.write(p, arcname=arcname)
        zf.writestr("models/README.txt", MODELS_GUIDE_TXT.encode("utf-8"))
    return {
        "ok": True,
        "dry_run": False,
        "zip_path": str(out_path),
        "count": len(manifest),
        "size_bytes": out_path.stat().st_size,
    }


def main(argv: list[str] | None = None) -> int:
    ver = read_app_version()
    ap = argparse.ArgumentParser(description="构建不含大模型权重与私有配置的便携离线 ZIP 包")
    ap.add_argument("--dry-run", action="store_true", help="仅打印打包清单，不写入 ZIP")
    ap.add_argument("--out", default=str(ROOT / "dist" / f"HaTLDW-{ver}-portable.zip"), help="输出 ZIP 路径")
    args = ap.parse_args(argv)

    res = build_portable_zip(Path(args.out), root=ROOT, dry_run=args.dry_run)
    if args.dry_run:
        print(f"DRY_RUN count={res['count']}")
        for item in res["files"]:
            print(f"  {item}")
    else:
        print(f"PACKED ok={res['ok']} count={res['count']} bytes={res['size_bytes']} path={res['zip_path']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
