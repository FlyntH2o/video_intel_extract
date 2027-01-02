"""DirectML/CPU OCR 独立子进程：仅通过纯 ASCII 行协议与父进程通信。

入口：python -m hatldw.ocr_worker <job_json_path>，或冻结/服务入口的
--ocr-worker-job <job_json_path>。本模块顶层只导入标准库，避免父进程入口
分流前加载 cv2 / onnxruntime。
"""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from typing import Any

OCR_PROTOCOL_PREFIX = "@@HATLDW_OCR@@"
OCR_WORKER_JOB_FLAG = "--ocr-worker-job"


def _safe_reason(exc: BaseException) -> str:
    text = " ".join(str(exc).split())
    text = re.sub(r"(?:[A-Za-z]:[\\/]|\\\\|/home/|/Users/)[^\s'\"，。;；,]+", "<path>", text)
    text = re.sub(r"\b(?:sk-|AIza|gh[pousr]_|AKIA|xox[baprs]-|Bearer\s+)\S+", "<redacted>", text, flags=re.I)
    text = re.sub(r"\b[A-Za-z0-9_\-]{32,}\b", "<redacted>", text)
    return (text or type(exc).__name__).strip()[:160]


def _emit(message: dict[str, Any]) -> None:
    sys.stdout.write(OCR_PROTOCOL_PREFIX + json.dumps(message, ensure_ascii=True, separators=(",", ":")) + "\n")
    sys.stdout.flush()


def _job_path(argv: list[str] | None = None) -> str:
    args = list(sys.argv if argv is None else argv)
    if OCR_WORKER_JOB_FLAG in args:
        index = args.index(OCR_WORKER_JOB_FLAG)
        if index + 1 >= len(args):
            raise ValueError("缺少 OCR worker 任务文件路径")
        return args[index + 1]
    for item in args[1:]:
        if not item.startswith("-"):
            return item
    raise ValueError("缺少 OCR worker 任务文件路径")


def _run_job(job_path: str) -> int:
    job = json.loads(Path(job_path).read_text(encoding="utf-8"))
    frames = job.get("frames")
    if not isinstance(frames, list) or not frames:
        raise ValueError("OCR worker 任务帧清单为空")
    import cv2
    import numpy as np
    from hatldw import video_intel_extract as vie

    threads = max(1, min(int(job.get("ocr_threads") or 4), 12))
    if job.get("game_coexist"):
        threads = max(1, min(threads, 2))
    try:
        cv2.setNumThreads(threads)
    except Exception:
        pass
    max_w = max(640, int(job.get("max_w") or 1280))
    static_mask = None
    mask_path = str(job.get("static_mask_path") or "")
    if mask_path:
        static_mask = np.load(mask_path)
    use_cls = bool(job.get("use_cls", False))
    ocr_device = str(job.get("ocr_device") or "gpu").strip().lower()
    provider = None
    if ocr_device != "cpu":
        provider = vie._gpu_provider()
        if not provider:
            raise RuntimeError("未检测到可用的独立显卡 OCR 执行器")
    if provider:
        engine = vie._gpu_engine(provider, threads, use_cls)
        device = provider[0] + " GPU"
    else:
        engine = vie._create_rapidocr_engine(threads)
        device = vie._cpu_layout(threads, len(frames))[2]
    _emit({"type": "hello", "pid": os.getpid(), "device": device})

    for seq, entry in enumerate(frames):
        try:
            img = vie.load_image_for_ocr(Path(str(entry.get("frame_path") or "")))
            if static_mask is not None:
                img = vie.apply_corner_static_mask(img, static_mask)
            h_orig, width = img.shape[:2]
            if width > max_w:
                img = cv2.resize(img, (max_w, max(1, round(h_orig * max_w / width))), interpolation=cv2.INTER_AREA)
            raw = engine(img, use_cls=use_cls)
            rows = []
            for box, text, score in vie._parse_ocr_entries(raw):
                box_value = box.tolist() if hasattr(box, "tolist") else box
                rows.append([box_value, str(text), float(score)])
            _emit({
                "type": "frame", "seq": seq, "entries": rows,
                "h_orig": int(h_orig), "h_cur": int(img.shape[0]), "w_cur": int(img.shape[1]),
            })
        except Exception as exc:
            _emit({"type": "error", "seq": seq, "message": _safe_reason(exc)})
            return 2
    return 0


def main(argv: list[str] | None = None) -> int:
    try:
        path = _job_path(argv)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    try:
        return _run_job(path)
    except Exception as exc:
        try:
            _emit({"type": "error", "message": _safe_reason(exc)})
        except Exception:
            pass
        print(_safe_reason(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
