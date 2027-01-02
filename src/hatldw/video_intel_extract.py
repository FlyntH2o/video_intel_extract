#!/usr/bin/env python3
"""
视频内容多模态提取工具（本地优先、省词元原型 0.1.3-alpha.7）
管线流程：
1. 低帧率扫描 + 像素差值/感知哈希去重 + 大跳变区间二分补帧 + 稳定性/清晰度过滤
2. 本地离线 RapidOCR 提取画面文字，按文本相似度去重
3. 拼图（Contact Sheet）打包关键帧，可选调用本地 LM Studio 或 OpenAI 兼容视觉接口
4. 解析 SRT/VTT/B站 JSON 字幕，按统一时间戳主轴合并输出 Markdown + JSON
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import logging
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor, as_completed, wait
from queue import Empty, Full, Queue
from tempfile import NamedTemporaryFile
from dataclasses import asdict, dataclass, field
from difflib import SequenceMatcher
from http.cookiejar import MozillaCookieJar
from io import BytesIO
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlencode, urlparse, urlunparse
from urllib.request import ProxyHandler, Request, build_opener, urlopen

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from hatldw.api_pool import (
    VLM_ERROR_CODES,
    is_loopback_url as _is_loopback_url,
    local_http_json,
    local_service_kind,
    local_service_root,
    local_service_snapshot,
    normalize_ollama_model_name,
    ollama_version_diagnostic,
)
from hatldw.ocr_worker import OCR_PROTOCOL_PREFIX, OCR_WORKER_JOB_FLAG
from hatldw.paths import resolve_data_dir

APP_VERSION = "0.1.3-alpha.7"
OCR_WORKER_FIRST_TIMEOUT_SEC = 180.0
OCR_WORKER_FRAME_TIMEOUT_SEC = 120.0
# 底部硬字幕物理隔离带（占画面底部 22%，位于要求的 20%–25% 区间内）。
HARD_SUB_BAND = (0.78, 1.0)
CONTENT_ROI_BOTTOM_RATIO = 0.22
# 阶段一 4K 扫描先在 FFmpeg C 层等比缩到 320px 宽小图，再裁底送入切变/帧差检测。
SCAN_MAX_WIDTH = 320
# 落盘关键帧默认等比限宽 1920px（原图不超过 1920px 时按原尺寸保存）。
KEYFRAME_JPEG_MAX_WIDTH = 1920
# 裁底 22% + 320px 小图在 4K 真值合成片（cut_times=2.0/5.0/8.0s）上校准；27.0 达成 3/3 命中且零误切。
SCENE_CUT_THRESHOLD = 27.0
# 极速档 NONREF 跳帧硬闸门：4K@30fps 全量 0.313s / NONREF 0.321s（未缩短）；
# 4K@60fps 含 B 帧 0.427s / 0.301s（仅缩短 29.56%，仍 < 30%）→ 判据①未达标，保持全量解码。
NONREF_BENCHMARK_APPROVED = False
NONREF_MIN_FPS = 60.0
ALLOWED_HWACCEL = ("off", "d3d11va", "cuda")
SCAN_ETA_MIN_ELAPSED_SEC = 15.0
SCAN_SLOW_WARN_SEC = 600.0
MODELS_DIR = resolve_data_dir() / "models"
log = logging.getLogger("video_intel_extract")


class JobCancelledError(Exception):
    """用户主动中止任务时抛出的受控取消异常。"""


def _check_cancel(cancel_event: threading.Event | None) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise JobCancelledError("任务已被用户中止")

OCR_BACKEND = "none"
RapidOCR: Any = None
try:
    from rapidocr import RapidOCR as _ModernRapidOCR

    RapidOCR = _ModernRapidOCR
    OCR_BACKEND = "rapidocr"
except ImportError:
    try:
        from rapidocr_onnxruntime import RapidOCR as _LegacyRapidOCR

        RapidOCR = _LegacyRapidOCR
        OCR_BACKEND = "rapidocr_onnxruntime"
    except ImportError:
        RapidOCR = None
        OCR_BACKEND = "none"

try:
    from openai import OpenAI
except ImportError:
    OpenAI = None

try:
    import yt_dlp
except ImportError:
    yt_dlp = None

YTDLP_AVAILABLE = yt_dlp is not None
_BV_RE = re.compile(r"^[Bb][Vv][0-9A-Za-z]{10}$")
_BARE_HOSTS = (
    "b23.tv/",
    "m.bilibili.com/",
    "m.youtube.com/",
    "bilibili.com/",
    "www.bilibili.com/",
    "youtu.be/",
    "youtube.com/",
    "www.youtube.com/",
)
_QUALITY_FORMATS = {
    "480p": "bestvideo[height<=480][ext=mp4]/best[height<=480][ext=mp4]/bestvideo[height<=480]/best[height<=480]/best",
    "720p": "bestvideo[height<=720][ext=mp4]/best[height<=720][ext=mp4]/bestvideo[height<=720]/best[height<=720]/best",
    "1080p": "bestvideo[height<=1080][ext=mp4]/best[height<=1080][ext=mp4]/bestvideo[height<=1080]/best[height<=1080]/best",
    "best": "bestvideo[ext=mp4]+bestaudio[ext=m4a]/bestvideo+bestaudio/best",
}
_SUPPORTED_BROWSERS = ("chrome", "edge", "firefox", "opera", "brave")
_SUB_LANG_PRIORITY = ("ai-zh", "zh-hans", "zh-cn", "zh", "en")

ProgressCallback = Callable[[dict[str, Any]], None]


@dataclass
class KeyframeItem:
    index: int
    timestamp_sec: float
    timestamp_str: str
    frame_path: str
    diff_score: float
    blur_score: float
    ocr_text: str = ""
    ocr_boxes: int = 0
    ocr_boxes_detail: list[dict[str, Any]] = field(default_factory=list)
    subtitle_text: str = ""
    screen_text: str = ""
    visual_desc: str = ""


@dataclass
class SubtitleItem:
    start_sec: float
    end_sec: float
    text: str


@dataclass
class CommentItem:
    rpid: str
    author: str
    likes: int
    content: str
    ctime: int = 0
    rcount: int = 0
    location: str = ""
    is_top: bool = False
    is_up: bool = False
    is_featured_thread: bool = False
    fetched_replies: int = 0
    ai_keep: bool = True
    ai_tags: list[str] = field(default_factory=list)
    ai_reason: str = ""
    replies: list[dict[str, Any]] = field(default_factory=list)
    reply_tree: list[dict[str, Any]] = field(default_factory=list)


def _emit(
    progress_cb: ProgressCallback | None,
    stage: int,
    percent: int,
    message: str,
    **details: Any,
) -> None:
    if progress_cb is not None:
        progress_cb(
            {
                "stage": stage,
                "total_stages": 4,
                "percent": max(0, min(100, int(percent))),
                "message": message,
                **details,
            }
        )


def fmt_ts(sec: float) -> str:
    sec = max(0.0, sec)
    h = int(sec // 3600)
    m = int((sec % 3600) // 60)
    s = int(sec % 60)
    return f"{h:02d}:{m:02d}:{s:02d}" if h > 0 else f"{m:02d}:{s:02d}"


def compute_dhash(gray: np.ndarray, hash_size: int = 8) -> np.ndarray:
    resized = cv2.resize(gray, (hash_size + 1, hash_size), interpolation=cv2.INTER_AREA)
    return resized[:, 1:] > resized[:, :-1]


def hamming_ratio(h1: np.ndarray, h2: np.ndarray) -> float:
    return float(np.count_nonzero(h1 != h2)) / float(h1.size)


def frame_diff_score(gray_a: np.ndarray, gray_b: np.ndarray) -> float:
    small_a = cv2.resize(gray_a, (160, 90), interpolation=cv2.INTER_AREA)
    small_b = cv2.resize(gray_b, (160, 90), interpolation=cv2.INTER_AREA)
    diff = cv2.absdiff(small_a, small_b)
    mean_delta = float(np.mean(diff)) / 255.0
    changed_ratio = float(np.mean(diff > 22))
    return round(mean_delta * 0.45 + changed_ratio * 0.55, 4)


def laplacian_blur_score(gray: np.ndarray) -> float:
    small = cv2.resize(gray, (480, 270), interpolation=cv2.INTER_AREA)
    return float(cv2.Laplacian(small, cv2.CV_64F).var())


def save_jpeg_safe(path: Path, bgr: np.ndarray, quality: int = 88) -> None:
    """使用 imencode + write_bytes 规避 Windows 中文路径下 cv2.imwrite 静默失败。"""
    ok, encoded = cv2.imencode(".jpg", bgr, [int(cv2.IMWRITE_JPEG_QUALITY), int(quality)])
    if not ok:
        raise RuntimeError(f"JPEG 编码失败: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(encoded.tobytes())


def load_image_for_ocr(path: Path) -> np.ndarray:
    """使用 fromfile + imdecode 规避 Windows 中文路径读取失败。"""
    raw = np.fromfile(str(path), dtype=np.uint8)
    img = cv2.imdecode(raw, cv2.IMREAD_COLOR)
    if img is None:
        raise RuntimeError(f"无法读取关键帧图像: {path}")
    return img


def read_frame_at(cap: cv2.VideoCapture, frame_idx: int) -> np.ndarray | None:
    cap.set(cv2.CAP_PROP_POS_FRAMES, frame_idx)
    ok, frame = cap.read()
    return frame if ok else None


def _resolve_frame_ts_from_ms(
    pos_ms: float,
    frame_idx: int,
    fps: float,
    prev_ts_sec: float | None = None,
) -> float:
    fallback = frame_idx / fps if fps > 0 else 0.0
    if not math.isfinite(pos_ms) or pos_ms < 0:
        return fallback
    ts = pos_ms / 1000.0
    if frame_idx == 0:
        return ts if ts <= 1.0 else fallback
    if ts <= 0:
        return fallback
    if prev_ts_sec is not None and ts < prev_ts_sec - 1e-3:
        return fallback
    return ts


def _resolve_frame_ts_sec(
    cap: cv2.VideoCapture,
    frame_idx: int,
    fps: float,
    prev_ts_sec: float | None = None,
) -> float:
    """优先使用视频容器真实毫秒时间戳（规避 VFR 长片漂移），异常时安全回退 frame_idx / fps。"""
    try:
        pos_ms = float(cap.get(cv2.CAP_PROP_POS_MSEC))
    except Exception:
        return frame_idx / fps if fps > 0 else 0.0
    return _resolve_frame_ts_from_ms(pos_ms, frame_idx, fps, prev_ts_sec)


def _keyframe_feature(frame: np.ndarray) -> tuple[np.ndarray, np.ndarray, float]:
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    small = cv2.resize(gray, (160, 90), interpolation=cv2.INTER_AREA)
    return small, compute_dhash(small), laplacian_blur_score(gray)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as fp:
        for block in iter(lambda: fp.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _crop_content_region(frame: np.ndarray, bottom_ratio: float = CONTENT_ROI_BOTTOM_RATIO) -> np.ndarray:
    """裁掉底部字幕带，只保留上半主画面参与切变/帧差与抽帧。"""
    height = int(frame.shape[0]) if getattr(frame, "shape", None) is not None and len(frame.shape) >= 2 else 0
    if height <= 2:
        return frame
    ratio = max(0.20, min(0.25, float(bottom_ratio)))
    keep = max(1, min(height - 1, int(round(height * (1.0 - ratio)))))
    return frame[:keep, :]


def _frame_ts_ticks(frame: Any) -> int | None:
    """严格整型时间戳回退链：best_effort_timestamp -> pts -> dts；不使用 float frame.time。"""
    for attr in ("best_effort_timestamp", "pts", "dts"):
        value = getattr(frame, attr, None)
        if value is not None:
            try:
                return int(value)
            except (TypeError, ValueError):
                continue
    return None


def _scan_size(width: int, height: int) -> tuple[int, int]:
    """C 层缩图尺寸：宽 320px、偶数高；原宽不足 320px 时保持原尺寸。"""
    width = int(width or 0)
    height = int(height or 0)
    if width <= 0 or height <= 0:
        return SCAN_MAX_WIDTH, 180
    if width < SCAN_MAX_WIDTH:
        return width, height
    return SCAN_MAX_WIDTH, max(2, int(round(height * SCAN_MAX_WIDTH / float(width) / 2.0)) * 2)


def _limit_jpeg_width(bgr: np.ndarray, max_width: int = KEYFRAME_JPEG_MAX_WIDTH) -> np.ndarray:
    height, width = bgr.shape[:2]
    if width <= max_width:
        return bgr
    return cv2.resize(bgr, (max_width, max(1, int(round(height * max_width / float(width))))), interpolation=cv2.INTER_AREA)


def _estimate_scan_eta(elapsed_sec: float, progressed: float, total: float) -> float | None:
    """扫描满 15 秒后按已推进时长占比估算剩余墙钟秒数。"""
    if elapsed_sec < SCAN_ETA_MIN_ELAPSED_SEC or total <= 0 or progressed <= 0:
        return None
    frac = min(1.0, float(progressed) / float(total))
    if frac <= 0:
        return None
    return max(0.0, float(elapsed_sec) * (1.0 - frac) / frac)


class _SkipFrameFallback(Exception):
    """极速档 NONREF 跳帧的整型时间戳校验失败，回退全量解码。"""


def extract_keyframes(
    video_path: Path,
    out_dir: Path,
    sample_fps: float = 1.0,
    diff_threshold: float = 0.12,
    big_jump_threshold: float = 0.35,
    dhash_threshold: float = 0.12,
    min_blur: float = 35.0,
    min_gap_sec: float = 0.6,
    max_bisect_depth: int = 2,
    cancel_event: threading.Event | None = None,
    progress_cb: ProgressCallback | None = None,
    cache_dir: Path | None = None,
    sub_band_top: float = HARD_SUB_BAND[0],
    static_diff_threshold: float = 0.02,
    stats_out: dict[str, Any] | None = None,
    hwaccel: str = "off",
    preset: str = "balanced",
) -> list[KeyframeItem]:
    """PyAV 帧级多线程解码 + C 层缩图 + PySceneDetect 裁底切变检测 + 静态画面低阈值增量辅检。

    切变与帧差只在 320px 小图去掉底部 20%–25% 后的上半主画面计算；底部滚动字幕不会触发重复帧，
    拉普拉斯清晰度与原图转换只发生在采样/切变候选帧上。
    """
    frames_dir = out_dir / "frames"
    frames_dir.mkdir(parents=True, exist_ok=True)
    roi_bottom_ratio = max(0.20, min(0.25, 1.0 - float(sub_band_top)))
    preset_name = str(preset or "balanced").strip().lower()
    skip_eligible = bool(NONREF_BENCHMARK_APPROVED and preset_name == "fast")
    cache_root: Path | None = None
    source_sha = ""
    params_key = {
        "v": 2,
        "sample_fps": round(float(sample_fps), 4),
        "diff_threshold": round(float(diff_threshold), 4),
        "big_jump_threshold": round(float(big_jump_threshold), 4),
        "dhash_threshold": round(float(dhash_threshold), 4),
        "min_blur": round(float(min_blur), 2),
        "min_gap_sec": round(float(min_gap_sec), 3),
        "max_bisect_depth": int(max_bisect_depth),
        "static_diff_threshold": round(float(static_diff_threshold), 4),
        "roi_bottom_ratio": round(roi_bottom_ratio, 4),
        "scan_width": SCAN_MAX_WIDTH,
        "threshold": SCENE_CUT_THRESHOLD,
        "decode": "nonref" if skip_eligible else "full",
        "engine": "pyav+scenedetect-roi",
    }
    if cache_dir is not None:
        try:
            source_sha = _sha256_file(video_path)
            cache_key = hashlib.sha256(
                (source_sha + "|" + json.dumps(params_key, sort_keys=True, separators=(",", ":"))).encode("utf-8")
            ).hexdigest()
            cache_root = Path(cache_dir) / "keyframes" / cache_key
            manifest_path = cache_root / "manifest.json"
            if manifest_path.is_file():
                cached = json.loads(manifest_path.read_text(encoding="utf-8"))
                items: list[KeyframeItem] = []
                for rec in cached.get("items") or []:
                    fname = Path(str(rec.get("file") or "")).name
                    src_path = cache_root / "frames" / fname
                    if not fname or not src_path.is_file():
                        raise FileNotFoundError(fname)
                    dst_path = frames_dir / fname
                    if not dst_path.exists():
                        shutil.copy2(src_path, dst_path)
                    items.append(KeyframeItem(
                        index=int(rec["index"]), timestamp_sec=float(rec["timestamp_sec"]),
                        timestamp_str=str(rec["timestamp_str"]), frame_path=str(dst_path),
                        diff_score=float(rec["diff_score"]), blur_score=float(rec["blur_score"]),
                    ))
                if items:
                    if stats_out is not None:
                        stats_out.update({
                            "cache_hit": True, "decoded_frames": int(cached.get("decoded_frames", 0)),
                            "scene_cuts": list(cached.get("scene_cuts") or []),
                            "roi_bottom_ratio": roi_bottom_ratio, "engine": "pyav+scenedetect-roi",
                        })
                    return items
        except Exception:
            cache_root = None

    import av
    from scenedetect import ContentDetector, FrameTimecode

    next_sample_gap = 1.0 / max(0.2, float(sample_fps))
    hwaccel_name = str(hwaccel or "off").strip().lower()
    if hwaccel_name not in ALLOWED_HWACCEL:
        hwaccel_name = "off"

    def scan_once(skip_nonref: bool) -> dict[str, Any]:
        raw_kept: list[dict[str, Any]] = []
        cut_times: list[float] = []
        decoded = 0
        fps = 25.0
        total_frames = 0
        duration_sec = 0.0
        scan_w, scan_h = SCAN_MAX_WIDTH, 180
        effective_hwaccel = "off"
        for stale in frames_dir.glob("kf_*.jpg"):
            try:
                stale.unlink()
            except OSError:
                pass
        open_kwargs: dict[str, Any] = {}
        if hwaccel_name != "off":
            try:
                from av.codec.hwaccel import HWAccel

                open_kwargs["hwaccel"] = HWAccel(hwaccel_name, allow_software_fallback=True)
                effective_hwaccel = hwaccel_name
            except Exception as exc:
                log.warning("硬件解码 %s 初始化失败（%s），改用 AUTO 多线程软解", hwaccel_name, type(exc).__name__)
                open_kwargs = {}
        with av.open(str(video_path), **open_kwargs) as container:
            if not container.streams.video:
                raise RuntimeError(f"无法打开视频文件: {video_path}")
            vstream = container.streams.video[0]
            try:
                vstream.thread_type = "AUTO"
            except Exception:
                try:
                    vstream.codec_context.thread_type = "AUTO"
                except Exception:
                    pass
            try:
                fps = float(vstream.average_rate or vstream.guessed_rate or 25.0)
            except Exception:
                fps = 25.0
            if not math.isfinite(fps) or fps <= 0:
                fps = 25.0
            skip_nonref = bool(skip_nonref and fps >= NONREF_MIN_FPS)
            if skip_nonref:
                vstream.codec_context.skip_frame = "NONREF"
            try:
                total_frames = int(vstream.frames or 0)
            except Exception:
                total_frames = 0
            try:
                duration_sec = float(container.duration or 0.0) / 1_000_000.0
            except Exception:
                duration_sec = 0.0
            if duration_sec <= 0 and total_frames > 0:
                duration_sec = total_frames / fps
            codec_ctx = vstream.codec_context
            src_w = int(getattr(codec_ctx, "width", 0) or getattr(vstream, "width", 0) or 0)
            src_h = int(getattr(codec_ctx, "height", 0) or getattr(vstream, "height", 0) or 0)
            scan_w, scan_h = _scan_size(src_w, src_h)
            time_base = vstream.time_base
            reformatter = av.video.reformatter.VideoReformatter()
            detector = ContentDetector(
                threshold=SCENE_CUT_THRESHOLD,
                min_scene_len=max(1, int(round(fps * max(0.1, float(min_gap_sec))))),
            )
            next_sample_ts = 0.0
            last_kept_small: np.ndarray | None = None
            last_kept_hash: np.ndarray | None = None
            last_kept_ts = -1e9
            saved_count = 0
            prev_ticks: int | None = None
            scan_started = time.perf_counter()
            try:
                for decoded, frame in enumerate(container.decode(vstream), start=1):
                    _check_cancel(cancel_event)
                    ticks = _frame_ts_ticks(frame)
                    if skip_nonref:
                        if ticks is None:
                            raise _SkipFrameFallback("best_effort_timestamp/pts/dts 均为空")
                        if prev_ticks is not None and ticks <= prev_ticks:
                            raise _SkipFrameFallback("整型时间戳检测到倒退或重复")
                        prev_ticks = ticks
                    if ticks is not None and time_base is not None:
                        try:
                            ts = float(ticks * time_base)
                        except Exception:
                            ts = float(decoded - 1) / fps
                    else:
                        ts = float(decoded - 1) / fps
                    if not math.isfinite(ts) or ts < 0:
                        ts = float(decoded - 1) / fps
                    # 每帧只在 C 层缩到 320px 小图；4K 原图不参与逐帧特征计算。
                    small_bgr = reformatter.reformat(
                        frame, width=scan_w, height=scan_h, format="bgr24", interpolation="FAST_BILINEAR"
                    ).to_ndarray(format="bgr24")
                    content_small = _crop_content_region(small_bgr, roi_bottom_ratio)
                    gray = cv2.cvtColor(content_small, cv2.COLOR_BGR2GRAY)
                    small = cv2.resize(gray, (160, 90), interpolation=cv2.INTER_AREA)
                    hash_b = compute_dhash(small)
                    try:
                        cuts = detector.process_frame(FrameTimecode(decoded - 1, fps), content_small) or []
                    except Exception:
                        cuts = []
                    is_cut = bool(cuts)
                    if is_cut:
                        cut_times.append(round(ts, 3))
                    sample_due = (not raw_kept) or (ts + 1e-6 >= next_sample_ts)
                    if sample_due:
                        next_sample_ts = ts + next_sample_gap
                    if sample_due or is_cut:
                        # 仅采样/切变候选帧才转换较清晰原图，用于清晰度校验与按需落盘。
                        big_bgr = frame.to_ndarray(format="bgr24")
                        blur = laplacian_blur_score(cv2.cvtColor(big_bgr, cv2.COLOR_BGR2GRAY))
                        gap = ts - last_kept_ts
                        if last_kept_small is None:
                            should_keep = True
                            diff_score = 1.0
                        else:
                            diff = cv2.absdiff(last_kept_small, small)
                            mean_delta = float(np.mean(diff)) / 255.0
                            changed_ratio = float(np.mean(diff > 22))
                            diff_score = round(mean_delta * 0.45 + changed_ratio * 0.55, 4)
                            h_dist = hamming_ratio(last_kept_hash, hash_b) if last_kept_hash is not None else 1.0
                            strong = is_cut or diff_score >= diff_threshold or h_dist >= dhash_threshold
                            static_increment = diff_score >= max(0.005, float(static_diff_threshold))
                            gap_ok = gap >= max(0.0, float(min_gap_sec) - 0.05)
                            blur_ok = blur >= float(min_blur) or is_cut or diff_score >= float(big_jump_threshold)
                            should_keep = gap_ok and blur_ok and (strong or static_increment)
                        if should_keep:
                            saved_count += 1
                            ts_str = fmt_ts(ts)
                            img_path = frames_dir / f"kf_{saved_count:04d}_{ts_str.replace(':', '-')}.jpg"
                            save_jpeg_safe(img_path, _limit_jpeg_width(big_bgr), 88)
                            raw_kept.append({
                                "f_idx": decoded - 1, "timestamp_sec": round(ts, 2), "timestamp_str": ts_str,
                                "frame_path": str(img_path), "file": img_path.name,
                                "diff_score": float(diff_score), "blur_score": round(float(blur), 1),
                            })
                            last_kept_small, last_kept_hash, last_kept_ts = small, hash_b, ts
                    if progress_cb and decoded % max(1, int(fps * 2)) == 0:
                        ratio = (ts / duration_sec) if duration_sec > 0 else ((decoded / total_frames) if total_frames > 0 else 0.0)
                        pct = 5 + int(max(0.0, min(1.0, ratio)) * 20)
                        eta = _estimate_scan_eta(time.perf_counter() - scan_started, ratio, 1.0)
                        details: dict[str, Any] = {}
                        message = f"扫描主画面 {fmt_ts(ts)}，已初筛 {len(raw_kept)} 张"
                        if eta is not None:
                            details["eta_sec"] = round(eta, 1)
                            details["slow_warning"] = bool(eta > SCAN_SLOW_WARN_SEC)
                            if eta > SCAN_SLOW_WARN_SEC:
                                message += (
                                    f"｜预计还需约 {int(math.ceil(eta / 60.0))} 分钟，耗时偏长，"
                                    "可点击「停止并改参」切换更轻参数（无需重下视频）"
                                )
                        _emit(progress_cb, 1, pct, message, **details)
            finally:
                # 只在容器仍打开、已解出至少一帧且 codec_context 确实打开时防御性 flush。
                try:
                    cc = getattr(vstream, "codec_context", None)
                    if (
                        decoded > 0
                        and not getattr(container, "closed", False)
                        and cc is not None
                        and getattr(cc, "is_open", False)
                    ):
                        cc.flush_buffers()
                except Exception:
                    pass
        return {
            "raw_kept": raw_kept, "cut_times": cut_times, "decoded": decoded, "fps": fps,
            "total_frames": total_frames, "duration_sec": duration_sec, "scan_size": [scan_w, scan_h],
            "hwaccel": effective_hwaccel, "skip_frame": "NONREF" if skip_nonref else "off",
            "elapsed_sec": round(time.perf_counter() - scan_started, 3),
        }

    want_skip = skip_eligible
    attempt = 0
    while True:
        attempt += 1
        try:
            scan = scan_once(want_skip and attempt == 1)
            break
        except _SkipFrameFallback as exc:
            log.warning("极速档 NONREF 跳帧校验失败（%s），关闭 skip_frame 并从第 1 帧回退全量解码", exc)
            _emit(progress_cb, 1, 5, "极速档跳帧时间戳校验未通过，已关闭跳帧并从第 1 帧回退全量解码...")
            want_skip = False

    raw_kept = scan["raw_kept"]
    cut_times = scan["cut_times"]
    decoded = scan["decoded"]
    items: list[KeyframeItem] = []
    for n, rec in enumerate(raw_kept, start=1):
        items.append(KeyframeItem(
            index=n, timestamp_sec=rec["timestamp_sec"], timestamp_str=rec["timestamp_str"],
            frame_path=rec["frame_path"], diff_score=rec["diff_score"], blur_score=rec["blur_score"],
        ))
    if stats_out is not None:
        elapsed = float(scan["elapsed_sec"])
        stats_out.update({
            "cache_hit": False, "decoded_frames": decoded, "scene_cuts": cut_times,
            "roi_bottom_ratio": roi_bottom_ratio, "engine": "pyav+scenedetect-roi",
            "scan_size": scan["scan_size"], "hwaccel": scan["hwaccel"], "skip_frame": scan["skip_frame"],
            "threshold": SCENE_CUT_THRESHOLD, "scan_elapsed_sec": elapsed,
            "scan_fps": round(decoded / elapsed, 2) if elapsed > 0 else None,
        })
    if cache_root is not None and raw_kept:
        try:
            cached_frames = cache_root / "frames"
            cached_frames.mkdir(parents=True, exist_ok=True)
            rec_items = []
            for n, rec in enumerate(raw_kept, start=1):
                src = Path(rec["frame_path"])
                dst = cached_frames / src.name
                shutil.copy2(src, dst)
                rec_items.append({
                    "index": n, "timestamp_sec": rec["timestamp_sec"], "timestamp_str": rec["timestamp_str"],
                    "file": src.name, "diff_score": rec["diff_score"], "blur_score": rec["blur_score"],
                })
            manifest = {"v": 2, "source_sha256": source_sha, "params": params_key,
                        "decoded_frames": decoded, "scene_cuts": cut_times, "items": rec_items}
            tmp_manifest = cache_root / ".manifest.tmp"
            tmp_manifest.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp_manifest, cache_root / "manifest.json")
        except OSError:
            pass
    return items

def _parse_ocr_entries(raw_result: Any) -> list[tuple[Any, str, float]]:
    """兼容 rapidocr v3 RapidOCROutput 与旧版 rapidocr_onnxruntime 元组返回格式。"""
    if raw_result is None:
        return []
    # Modern rapidocr v3+ returns RapidOCROutput with .boxes / .txts / .scores
    if hasattr(raw_result, "txts") and hasattr(raw_result, "boxes"):
        txts = raw_result.txts or ()
        boxes = raw_result.boxes if raw_result.boxes is not None else ()
        scores = raw_result.scores or ()
        entries: list[tuple[Any, str, float]] = []
        for idx, text in enumerate(txts):
            box = boxes[idx] if idx < len(boxes) else [[0, 0]]
            score = float(scores[idx]) if idx < len(scores) else 0.0
            entries.append((box, str(text), score))
        return entries

    # Legacy rapidocr_onnxruntime returns (list_of_rows, elapse)
    rows = raw_result[0] if isinstance(raw_result, tuple) else raw_result
    if not rows:
        return []
    entries = []
    for row in rows:
        if isinstance(row, (list, tuple)) and len(row) >= 3:
            entries.append((row[0], str(row[1]), float(row[2])))
    return entries


def scan_local_models(models_dir: Path | None = None) -> dict[str, Any]:
    """扫描本地 models/ 离线模型包目录（仅返回相对文件名，零本机绝对路径泄露）。"""
    root = Path(models_dir) if models_dir is not None else MODELS_DIR
    if not root.exists() or not root.is_dir():
        return {
            "exists": False,
            "ocr_ready": False,
            "ocr_packs": [],
            "vlm_packs": [],
            "total_size_mb": 0.0,
            "missing_hints": [
                "未检测到本地 models/ 目录；当前默认使用随包/在线内置轻量 OCR 模型。",
                "如需离线部署，可将 PP-OCRv5 Mobile/Server 的 det/rec ONNX 文件放入 models/ocr/，或将本地视觉模型放入 models/vlm/。",
            ],
        }

    ocr_files: list[str] = []
    vlm_files: list[str] = []
    total_bytes = 0
    for p in sorted(root.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(root).as_posix()
        low = p.name.lower()
        try:
            total_bytes += p.stat().st_size
        except OSError:
            pass
        if low.endswith(".onnx"):
            ocr_files.append(rel)
        elif low.endswith((".gguf", ".safetensors")):
            vlm_files.append(rel)

    det_files = [f for f in ocr_files if "det" in Path(f).name.lower()]
    rec_files = [f for f in ocr_files if "rec" in Path(f).name.lower()]
    cls_files = [f for f in ocr_files if "cls" in Path(f).name.lower()]
    ocr_ready = bool(det_files and rec_files)

    hints: list[str] = []
    if not ocr_ready:
        if ocr_files:
            hints.append("models/ 中已有部分 ONNX 文件，但未同时识别到 det（检测）与 rec（识别）模型，将回退内置 OCR。")
        else:
            hints.append("未在 models/ 中找到离线 OCR ONNX 包，当前使用内置轻量模型；可按需导入 PP-OCRv5 Mobile/Server。")
    if not vlm_files:
        hints.append("未在 models/ 中找到本地视觉权重（.gguf / .safetensors）；看斜拍/动画建议启用免费云端视觉池或本地 LM Studio。")

    return {
        "exists": True,
        "ocr_ready": ocr_ready,
        "ocr_packs": {
            "det": det_files,
            "rec": rec_files,
            "cls": cls_files,
        },
        "vlm_packs": vlm_files,
        "total_size_mb": round(total_bytes / (1024 * 1024), 2),
        "missing_hints": hints,
    }


_GPU_SLOT = threading.Lock()


def _gpu_provider() -> tuple[str, dict] | None:
    if OCR_BACKEND != "rapidocr":
        return None
    try:
        import onnxruntime as ort

        available = ort.get_available_providers()
        if "CUDAExecutionProvider" in available:
            if hasattr(ort, "preload_dlls"):
                ort.preload_dlls()
            return "CUDA", {}
        if "DmlExecutionProvider" in available:
            for ep in ort.get_ep_devices():
                if ep.ep_name == "DmlExecutionProvider" and ep.device.metadata.get("Discrete") == "1":
                    return "DirectML", {"device_id": ep.ep_options["device_id"]}
        if "OpenVINOExecutionProvider" in available:
            from openvino import Core

            core = Core()
            for name in core.available_devices:
                if name.startswith("GPU") and "DISCRETE" in str(core.get_property(name, "DEVICE_TYPE")).upper():
                    return "OpenVINO", {"device_type": name}
    except Exception:
        # 驱动、运行库或独显信息不可用时不启动 GPU 会话。
        return None
    return None


def _cpu_layout(threads: int, frames: int) -> tuple[int, int, str]:
    budget = min(os.cpu_count() or 1, max(1, threads or 12), 12)
    workers = min(frames, 4, max(1, budget // 2))
    intra = budget // workers
    return workers, intra, f"CPU {workers}×{intra}"


def _gpu_engine(provider: tuple[str, dict], threads: int, use_cls: bool):
    name, options = provider
    ep = ("Dml" if name == "DirectML" else name) + "ExecutionProvider"
    explicit = name == "OpenVINO" or options.get("device_id", "0") != "0"
    engine = _create_rapidocr_engine(min(threads or 3, 3), gpu="" if explicit else name)
    # RapidOCR 延迟创建会话。只检查已安装的 EP 会把驱动回退误报为 GPU。
    for part in ("det", "rec", "cls") if use_cls else ("det", "rec"):
        model = getattr(engine, f"text_{part}") or getattr(engine, f"_load_{part}_model")()
        session = model.session.session
        if explicit:
            session.set_providers([(ep, options), "CPUExecutionProvider"])
        if session.get_providers()[0] != ep:
            raise RuntimeError("OCR 会话未启用独显")
        session.disable_fallback()
    return engine


def default_ocr_device() -> str:
    if RapidOCR is None:
        return "未安装"
    # 只读 EP 元数据，绝不在主进程创建 DirectML InferenceSession。
    provider = _gpu_provider()
    if provider:
        return provider[0] + " GPU"
    return _cpu_layout(4, 4)[2]


def _create_rapidocr_engine(ocr_threads: int = 4, models_dir: Path | None = None, *, gpu: str = "") -> Any:
    """创建受线程上限约束的 RapidOCR 引擎，优先挂载本地 models/ 中完整的离线 ONNX 包。"""
    threads = int(ocr_threads or 0)
    if threads > 0:
        cpu_max = os.cpu_count() or threads
        threads = max(1, min(cpu_max, threads))
        # 只改本次推理会话，避免并行任务竞争进程级线程变量。

    root = Path(models_dir) if models_dir is not None else MODELS_DIR
    scan = scan_local_models(root)
    local_det = str(root / scan["ocr_packs"]["det"][0]) if scan.get("ocr_ready") else ""
    local_rec = str(root / scan["ocr_packs"]["rec"][0]) if scan.get("ocr_ready") else ""
    local_cls = str(root / scan["ocr_packs"]["cls"][0]) if (scan.get("ocr_ready") and scan["ocr_packs"]["cls"]) else ""

    if OCR_BACKEND == "rapidocr":
        params: dict[str, Any] = {"Rec.rec_batch_num": 6}
        if gpu == "DirectML":
            params["EngineConfig.onnxruntime.use_dml"] = True
        elif gpu == "CUDA":
            params["EngineConfig.onnxruntime.use_cuda"] = True
        if threads > 0:
            params["EngineConfig.onnxruntime.intra_op_num_threads"] = threads
            params["EngineConfig.onnxruntime.inter_op_num_threads"] = 1
        if local_det and local_rec:
            params["Det.model_path"] = local_det
            params["Rec.model_path"] = local_rec
            if local_cls:
                params["Cls.model_path"] = local_cls
        try:
            return RapidOCR(params=params)
        except Exception:
            if not local_det or gpu:
                raise
            return RapidOCR(params={k: v for k, v in params.items() if not k.endswith(".model_path")})

    kwargs: dict[str, Any] = {}
    if threads > 0:
        kwargs["intra_op_num_threads"] = threads
        kwargs["inter_op_num_threads"] = 1
    if local_det and local_rec:
        kwargs["det_model_path"] = local_det
        kwargs["rec_model_path"] = local_rec
        if local_cls:
            kwargs["cls_model_path"] = local_cls
    if kwargs:
        try:
            return RapidOCR(**kwargs)
        except Exception:
            return RapidOCR()
    return RapidOCR()


def compute_corner_static_mask(image_paths: list[Path], max_samples: int = 16) -> np.ndarray | None:
    """基于跨帧时序方差＋空间边缘检测，生成仅限四角落的静态水印像素遮罩（中心区域恒为 0）。"""
    if cv2 is None or np is None or len(image_paths) < 3:
        return None
    total = len(image_paths)
    if total > max_samples:
        idxs = sorted({int(round(i * (total - 1) / (max_samples - 1))) for i in range(max_samples)})
        chosen = [image_paths[i] for i in idxs]
    else:
        chosen = list(image_paths)

    ref_w, ref_h = 640, 360
    grays: list[np.ndarray] = []
    for p in chosen:
        try:
            img = load_image_for_ocr(Path(p))
            if img is None or img.size == 0:
                continue
            small = cv2.resize(img, (ref_w, ref_h), interpolation=cv2.INTER_AREA)
            grays.append(cv2.cvtColor(small, cv2.COLOR_BGR2GRAY).astype(np.float32))
        except Exception:
            continue
    if len(grays) < 3:
        return None

    stack = np.stack(grays, axis=0)
    temporal_std = np.std(stack, axis=0)
    mean_img = np.mean(stack, axis=0).astype(np.uint8)
    gx = cv2.Sobel(mean_img, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(mean_img, cv2.CV_32F, 0, 1, ksize=3)
    grad_mag = cv2.magnitude(gx, gy)

    roi = np.zeros((ref_h, ref_w), dtype=bool)
    x_l = int(ref_w * 0.25)
    x_r = int(ref_w * 0.75)
    y_t = int(ref_h * 0.15)
    y_b = int(ref_h * 0.85)
    roi[:y_t, :x_l] = True
    roi[:y_t, x_r:] = True
    roi[y_b:, :x_l] = True
    roi[y_b:, x_r:] = True

    static_edge = roi & (temporal_std <= 8.0) & (grad_mag >= 12.0)
    mask_u8 = (static_edge.astype(np.uint8) * 255)
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (5, 5))
    mask_u8 = cv2.dilate(mask_u8, kernel, iterations=1)
    # 再次强制清零非四角区域，绝不误伤中部正文
    mask_u8[~roi] = 0
    if int(np.count_nonzero(mask_u8)) < 40:
        return None
    return mask_u8


def apply_corner_static_mask(img_bgr: np.ndarray, mask_u8: np.ndarray | None) -> np.ndarray:
    """将预计算的四角静态像素遮罩填平为局部角域中位色（零中心改动）。"""
    if mask_u8 is None or cv2 is None or np is None or img_bgr is None or img_bgr.size == 0:
        return img_bgr
    h, w = img_bgr.shape[:2]
    m = mask_u8
    if m.shape[0] != h or m.shape[1] != w:
        m = cv2.resize(mask_u8, (w, h), interpolation=cv2.INTER_NEAREST)
    active = m > 0
    if not np.any(active):
        return img_bgr
    out = img_bgr.copy()
    bg_pixels = out[~active]
    fill_color = np.median(bg_pixels, axis=0).astype(np.uint8) if bg_pixels.size else np.array([0, 0, 0], dtype=np.uint8)
    out[active] = fill_color
    return out


def dedup_cross_frame_lines(
    frames: list[Any],
    sim_threshold: float = 0.88,
    stats_out: dict[str, Any] | None = None,
) -> int:
    """跨帧高频 UI 行/模糊变体/常驻词统计剔除，再剥离相邻帧重复残行。"""
    def _get(obj: Any, key: str, default: Any = None) -> Any:
        return obj.get(key, default) if isinstance(obj, dict) else getattr(obj, key, default)

    def _set(obj: Any, key: str, val: Any) -> None:
        if isinstance(obj, dict):
            obj[key] = val
        else:
            setattr(obj, key, val)

    total = len(frames)
    if total < 2:
        if stats_out is not None:
            stats_out.update({
                "cross_frame_lines_deduped": 0,
                "ui_static_lines_removed": 0,
                "ui_fuzzy_lines_removed": 0,
                "ui_resident_terms_removed": 0,
                "ui_adjacent_lines_removed": 0,
                "ocr_screen_chars_before": 0,
                "ocr_screen_chars_after": 0,
                "ocr_screen_compression_ratio": 1.0,
            })
        return 0

    line_lists: list[list[str]] = []
    freq: dict[str, set[int]] = {}
    chars_before = 0
    for fi, fr in enumerate(frames):
        raw = str(_get(fr, "screen_text", "") or "").strip()
        parts = [p.strip() for p in raw.split("|") if p.strip()]
        line_lists.append(parts)
        chars_before += sum(len(p) for p in parts)
        seen = set()
        for part in parts:
            norm = _norm_wm_text(part)
            if norm and norm not in seen:
                seen.add(norm)
                freq.setdefault(norm, set()).add(fi)

    if total >= 20:
        frequency_cut = 0.30
    elif total >= 8:
        frequency_cut = 0.40
    elif total >= 5:
        frequency_cut = 0.60
    else:
        frequency_cut = 1.01

    # 把 OCR 细微错字导致的近似变体并成同一模板，再按覆盖帧数判定常驻 UI。
    candidates = sorted((n for n, fs in freq.items() if len(fs) >= 2), key=lambda n: (-len(freq[n]), -len(n), n))
    clusters: list[dict[str, Any]] = []
    for norm in candidates:
        chosen = None
        for cluster in clusters:
            rep = cluster["rep"]
            if abs(len(rep) - len(norm)) > max(2, int(max(len(rep), len(norm)) * 0.30)):
                continue
            need = 0.86 if min(len(rep), len(norm)) >= 6 else 0.91
            if SequenceMatcher(None, rep, norm).ratio() >= need:
                chosen = cluster
                break
        if chosen is None:
            clusters.append({"rep": norm, "members": {norm}, "frames": set(freq[norm])})
        else:
            chosen["members"].add(norm)
            chosen["frames"].update(freq[norm])

    static_norms: set[str] = set()
    fuzzy_norms: set[str] = set()
    static_clusters = 0
    for cluster in clusters:
        if len(cluster["frames"]) / float(total) >= frequency_cut:
            static_clusters += 1
            static_norms.update(cluster["members"])
            if len(cluster["members"]) > 1:
                fuzzy_norms.update(cluster["members"])

    token_frames: dict[str, set[int]] = {}
    token_re = re.compile(r"[一-龥]{2,}|[A-Za-z]{2,}")
    for norm, hit_frames in freq.items():
        for tok in set(token_re.findall(norm)):
            token_frames.setdefault(tok, set()).update(hit_frames)
    resident_tokens = {tok for tok, hit in token_frames.items() if len(hit) / float(total) >= frequency_cut}

    removed_static = 0
    removed_fuzzy = 0
    removed_resident = 0
    removed_adjacent = 0
    prev_kept: list[str] = []
    chars_after = 0
    for fi, fr in enumerate(frames):
        parts = line_lists[fi]
        if not parts:
            prev_kept = []
            continue
        non_static: list[str] = []
        for part in parts:
            norm = _norm_wm_text(part)
            if norm in static_norms:
                if norm in fuzzy_norms:
                    removed_fuzzy += 1
                else:
                    removed_static += 1
                continue
            toks = token_re.findall(norm)
            if (len(norm) <= 24 and len(toks) >= 2 and not re.search(r"\d", norm)
                    and all(tok in resident_tokens for tok in toks)):
                removed_resident += 1
                continue
            non_static.append(part)
        if prev_kept and non_static:
            novel: list[str] = []
            for part in non_static:
                if not any(SequenceMatcher(None, part, prev).ratio() >= sim_threshold for prev in prev_kept):
                    novel.append(part)
            if novel and len(novel) < len(non_static):
                removed_adjacent += len(non_static) - len(novel)
                final_parts = novel
            else:
                final_parts = non_static
        else:
            final_parts = non_static
        prev_kept = non_static if non_static else parts
        _set(fr, "screen_text", " | ".join(final_parts))
        chars_after += sum(len(p) for p in final_parts)

    removed = removed_static + removed_fuzzy + removed_resident + removed_adjacent
    if stats_out is not None:
        stats_out.update({
            "cross_frame_lines_deduped": removed,
            "ui_static_lines_removed": removed_static,
            "ui_fuzzy_lines_removed": removed_fuzzy,
            "ui_resident_terms_removed": removed_resident,
            "ui_adjacent_lines_removed": removed_adjacent,
            "ui_static_line_clusters": static_clusters,
            "ocr_screen_chars_before": chars_before,
            "ocr_screen_chars_after": chars_after,
            "ocr_screen_compression_ratio": round(chars_after / max(1, chars_before), 4),
        })
    return removed


def _normalize_ocr_box(box: Any, img_w: int, img_h: int) -> tuple[float, float, float, float]:
    """将 OCR 四角点像素坐标归一化至 [0.0, 1.0]。"""
    xs: list[float] = []
    ys: list[float] = []
    if box is not None:
        try:
            for pt in box:
                if len(pt) >= 2:
                    xs.append(float(pt[0]))
                    ys.append(float(pt[1]))
        except (TypeError, ValueError):
            pass
    if not xs or not ys or img_w <= 0 or img_h <= 0:
        return (0.0, 0.0, 0.0, 0.0)
    x_min = max(0.0, min(1.0, min(xs) / float(img_w)))
    x_max = max(0.0, min(1.0, max(xs) / float(img_w)))
    y_min = max(0.0, min(1.0, min(ys) / float(img_h)))
    y_max = max(0.0, min(1.0, max(ys) / float(img_h)))
    return (round(x_min, 4), round(y_min, 4), round(x_max, 4), round(y_max, 4))


_PLATFORM_WM_RE = re.compile(
    r"(bilibili|biltibili|bitibili|bilbili|lilibili|bililili|dilibili|bi1ibili|bilibi1i|哔哩哔哩|\bb站\b)",
    re.IGNORECASE,
)
_CORNER_ICON_DIGITS_RE = re.compile(r"^(?:1919|11919|41919|919)$")
_SEP_SPLIT_RE = re.compile(r"[\s|｜\-—·•/:：]+")


def _norm_wm_text(text: str) -> str:
    return re.sub(r"[\s|｜\-—·•/:：_.,，。!！?？]+", "", str(text or "")).lower()


def _matches_platform_watermark(text: str, author_name: str = "") -> bool:
    raw = str(text or "").strip()
    if not raw:
        return False
    if _PLATFORM_WM_RE.search(raw):
        return True
    parts = [p for p in _SEP_SPLIT_RE.split(raw) if p]
    if any(_CORNER_ICON_DIGITS_RE.match(p) for p in parts):
        if len(parts) == 1 or len(raw) <= 24:
            return True
    clean_author = _norm_wm_text(author_name)
    norm_raw = _norm_wm_text(raw)
    if len(clean_author) >= 2 and norm_raw and (clean_author == norm_raw or (clean_author in norm_raw and len(raw) <= len(author_name) + 12)):
        return True
    return False


def is_ai_subtitle_path(sub_path: Path | None) -> bool:
    if not sub_path:
        return False
    low = sub_path.name.lower()
    return any(tok in low for tok in (".ai-", "_ai-", "ai-zh", "ai-en", ".ai_", "ai-"))


def _dedup_hard_subtitles(entries: list[dict[str, Any]], max_gap_sec: float = 8.0) -> list[dict[str, Any]]:
    """合并连续停驻多帧的重复硬字幕与逐字展开/前缀包含关系的滚动硬字幕。"""
    if not entries:
        return []
    merged: list[dict[str, Any]] = []
    for cur in entries:
        txt = re.sub(r"\s+", " ", str(cur.get("text") or "")).strip()
        if not txt:
            continue
        ts_start = float(cur.get("start_sec", 0.0) or 0.0)
        ts_end = float(cur.get("end_sec", ts_start + 1.5) or (ts_start + 1.5))
        norm_cur = _norm_wm_text(txt)
        if merged:
            prev = merged[-1]
            prev_end = float(prev.get("end_sec", prev["start_sec"]) or 0.0)
            gap = ts_start - prev_end
            if gap <= max_gap_sec:
                norm_prev = _norm_wm_text(prev["text"])
                sim = SequenceMatcher(None, norm_prev, norm_cur).ratio() if (norm_prev and norm_cur) else 0.0
                shorter_len = min(len(norm_prev), len(norm_cur))
                is_contained = shorter_len >= 3 and (norm_prev in norm_cur or norm_cur in norm_prev)
                if sim >= 0.82 or is_contained:
                    prev["end_sec"] = round(max(prev_end, ts_end), 2)
                    prev["end_str"] = fmt_ts(prev["end_sec"])
                    if len(txt) > len(prev["text"]):
                        prev["text"] = txt
                    continue
        merged.append(
            {
                "start_sec": round(ts_start, 2),
                "end_sec": round(ts_end, 2),
                "start_str": fmt_ts(ts_start),
                "end_str": fmt_ts(ts_end),
                "text": txt,
                "source": str(cur.get("source") or "ocr_hard"),
            }
        )
    return merged


def _ocr_box_geometry(box: Any, img_w: int, img_h: int) -> tuple[float, float]:
    """从 OCR 四角点估算水平倾角（度，0..90）与归一化宽高比。"""
    angle_deg = 0.0
    aspect_ratio = 1.0
    if box is None:
        return (angle_deg, aspect_ratio)
    try:
        pts = [(float(pt[0]), float(pt[1])) for pt in box if len(pt) >= 2]
        if len(pts) >= 2:
            # 优先使用顶边向量（pt[0] -> pt[1]）计算相对水平线的倾角
            dx = pts[1][0] - pts[0][0]
            dy = pts[1][1] - pts[0][1]
            if abs(dx) > 1e-3 or abs(dy) > 1e-3:
                raw_ang = abs(math.degrees(math.atan2(dy, dx)))
                if raw_ang > 90.0:
                    raw_ang = 180.0 - raw_ang
                angle_deg = round(raw_ang, 2)
            edge_w = math.hypot(dx, dy)
            edge_h = math.hypot(pts[2][0] - pts[1][0], pts[2][1] - pts[1][1]) if len(pts) >= 3 else 0.0
            if edge_h > 1e-3:
                aspect_ratio = round(edge_w / edge_h, 2)
            elif img_w > 0 and img_h > 0:
                xs = [p[0] for p in pts]
                ys = [p[1] for p in pts]
                h_px = max(ys) - min(ys)
                if h_px > 1e-3:
                    aspect_ratio = round((max(xs) - min(xs)) / h_px, 2)
    except (TypeError, ValueError):
        pass
    return (angle_deg, aspect_ratio)


_PROP_NOISE_PATTERNS = (
    re.compile(r"^[\s\d,.:;/+\-~×xX%$¥€£•·#]+$"),  # 纯数字/编号/时间/日期/金额序列
    re.compile(r"^\d+(?:\.\d+)?\s*(?:V|A|W|mA|kW|Hz|GHz|MHz|GB|MB|TB|mm|cm|m|kg|℃|°C)\b", re.I),  # 电气与硬件参数
    re.compile(r"\b\d+\s*[VvAaWw]\s*[~～]?\s*\d*\s*[AaWw]?\b"),  # 类似 "250V~ 10A"
    re.compile(r"\b\d+\s*[×xX]\s*\d+\s*[GgMmTt]\b"),  # 类似 "8×24G"
    re.compile(r"\b(?:MAX|MIN|USB|HDMI|TYPE-?C|AC|DC)\b", re.I),  # 常见设备铭牌
)

_UI_CHROME_TOKENS = (
    "最后登录", "注册时间", "发短消息", "返回顶部", "举报", "引用", "编辑", "管理",
    "发件人", "上次同步", "队列", "应用程序", "下载 中简", "自动扣款", "担保放款",
    "KDE Connect", "AutoPay", "Visa", "USDT", "Debian", "中简",
    "弹幕礼仪", "发一条友善的弹幕", "自动连播", "接下来播放", "视频选集", "稍后再看",
    "画中画", "清晰度", "倍速", "已关注", "充电", "点赞", "投币", "收藏", "分享",
    "登录", "注册", "请先登录", "发送弹幕", "全屏", "音量",
)
_UI_SINGLE_CONTROLS_RE = re.compile(
    r"(?:(?:弹幕|倍速|清晰度|自动|字幕|音量|全屏|画中画|稍后再看|自动连播|接下来播放|视频选集|"
    r"登录|注册|充电|已关注|收藏|分享|点赞|投币|发送|请先登录|发送弹幕|弹幕礼仪|"
    r"发一条友善的弹幕|稿件举报|精件举报|发件举报)[\s·|｜/，,、]*)+$"
)


def _is_prop_or_noise_text(txt: str) -> bool:
    """判定文本是否为明显非台词的道具铭牌、纯数字、电气参数、乱码符号或短英文型号。"""
    s = re.sub(r"\s+", " ", str(txt or "")).strip()
    if not s or len(s) <= 1:
        return True
    if re.fullmatch(r"[\W_]+", s):
        return True
    for pat in _PROP_NOISE_PATTERNS:
        if pat.search(s):
            return True
    # 孤立短英文/型号词（不含中文且 <= 3 个词、无常见完整句标点）
    has_cjk = bool(re.search(r"[\u4e00-\u9fff]", s))
    if not has_cjk:
        words = [w for w in re.split(r"\s+", s) if w]
        if len(words) <= 3 and len(s) <= 22 and not re.search(r"[.!?]$", s):
            return True
    # 字符集异常：含大量非中英文非标点噪声
    alnum_cjk = len(re.findall(r"[\u4e00-\u9fffA-Za-z0-9]", s))
    if alnum_cjk == 0 or (alnum_cjk / max(len(s.replace(" ", "")), 1)) < 0.45:
        return True
    return False


def _is_ui_chrome_text(txt: str) -> bool:
    """判定候选硬字幕是否像网页/论坛/桌面系统 UI 界面文字而非底部对话字幕。"""
    s = str(txt or "").strip()
    if not s:
        return False
    # 播放器底栏词只按完整按钮或按钮组合匹配，保留含相同词语的台词。
    player_text = re.sub(r"[\s·|｜，、。…⋯]+", "", s)
    if re.fullmatch(r"(?:发送|[稿精]件举报|弹幕礼仪|发一条友善的(?:弹幕)?)+", player_text):
        return True
    if _UI_SINGLE_CONTROLS_RE.fullmatch(s):
        return True
    hits = sum(1 for tok in _UI_CHROME_TOKENS if tok in s)
    if hits >= 2:
        return True
    if hits >= 1 and len(s) >= 18:
        return True
    if "|" in s and s.count("|") >= 2:
        return True
    return False


SUBTITLE_LANG_PREFS = ("zh_first", "original_en")
SUBTITLE_ORIGINS = ("manual", "auto_orig", "auto_trans", "local_upload")
SUBTITLE_NOTICE_NO_EN = "这个视频没有英文字幕"
_SUBTITLE_SINGLE_LANG_RE = re.compile(
    r"^(?:zh(?:-(?:hans|hant|cn|tw|hk|sg))?(?:-(?:cn|tw|hk|sg))?|en(?:-(?:us|gb|au|ca|in|ie|nz|za|ph))?)$"
)
_HAN_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
_KANA_RE = re.compile(r"[\u3040-\u30ff\u31f0-\u31ff]")
_LATIN_RE = re.compile(r"[A-Za-z]")


def _normalize_subtitle_lang_pref(pref: Any) -> str:
    value = str(pref or "zh_first").strip().lower()
    return value if value in SUBTITLE_LANG_PREFS else "zh_first"


def _normalize_subtitle_origin(origin: Any) -> str:
    value = str(origin or "").strip()
    return value if value in SUBTITLE_ORIGINS else ""


def _origin_to_source(origin: str) -> str:
    return "soft_ai" if origin in ("auto_orig", "auto_trans") else "soft_official"


def _subtitle_script_stats(subs: Any) -> tuple[int, int, int, int, int, int]:
    lines: list[str] = []
    for sub in subs or []:
        text = str(sub.get("text") or "") if isinstance(sub, dict) else str(getattr(sub, "text", "") or "")
        lines.extend(line.strip() for line in text.splitlines() if line.strip())
    total = len(lines)
    han = sum(len(_HAN_RE.findall(line)) for line in lines)
    kana = sum(len(_KANA_RE.findall(line)) for line in lines)
    latin = sum(len(_LATIN_RE.findall(line)) for line in lines)
    han_lines = sum(1 for line in lines if _HAN_RE.search(line))
    latin_lines = sum(1 for line in lines if _LATIN_RE.search(line))
    return total, han, kana, latin, han_lines, latin_lines


def _is_chinese_subtitles(subs: Any) -> bool:
    """有效非空字幕行中汉字占比达标才算中文；假名多于汉字的日文轨道不算。"""
    total, han, kana, latin, han_lines, _ = _subtitle_script_stats(subs)
    if total == 0 or han == 0 or kana > han:
        return False
    if han_lines / float(total) < 0.3:
        return False
    return han / float(max(1, han + latin)) >= 0.15


def _is_english_subtitles(subs: Any) -> bool:
    """有效非空字幕行中拉丁字母占主导才算英文。"""
    total, han, kana, latin, _, latin_lines = _subtitle_script_stats(subs)
    if total == 0 or latin == 0:
        return False
    if han > latin or kana > latin:
        return False
    return latin_lines / float(total) >= 0.4


def _subtitle_track_identity(subs: list[dict[str, Any]] | None) -> tuple[str, str, str]:
    lang = ""
    source = ""
    for sub in subs or []:
        if isinstance(sub, dict):
            if not lang:
                lang = str(sub.get("lang") or "").strip()
            if not source:
                source = str(sub.get("source") or "").strip()
    for sub in subs or []:
        origin = _normalize_subtitle_origin(sub.get("origin")) if isinstance(sub, dict) else ""
        if origin:
            return lang, origin, source or _origin_to_source(origin)
    if source == "soft_ai":
        return lang, "auto_orig", "soft_ai"
    return lang, "", source


def build_soft_meta(
    soft_dicts: list[dict[str, Any]] | None,
    soft_en_dicts: list[dict[str, Any]] | None = None,
    *,
    audio_is_en: bool | None = None,
    audio_lang: str = "",
    subtitle_lang_pref: str = "zh_first",
    primary_subs: list[dict[str, Any]] | None = None,
    prior: dict[str, Any] | None = None,
) -> dict[str, Any]:
    main_lang, main_origin, main_source = _subtitle_track_identity(soft_dicts)
    en_lang, en_origin, en_source = _subtitle_track_identity(soft_en_dicts)
    prior_meta = prior or {}
    if not main_origin:
        main_origin = _normalize_subtitle_origin(prior_meta.get("main_origin"))
    if not en_origin:
        en_origin = _normalize_subtitle_origin(prior_meta.get("en_origin"))
    if not main_lang:
        main_lang = str(prior_meta.get("main_lang") or "")
    if not en_lang:
        en_lang = str(prior_meta.get("en_lang") or "")
    if main_origin and not main_source:
        main_source = _origin_to_source(main_origin)
    if en_origin and not en_source:
        en_source = _origin_to_source(en_origin)
    pref = _normalize_subtitle_lang_pref(subtitle_lang_pref or prior_meta.get("subtitle_lang_pref"))
    notice = SUBTITLE_NOTICE_NO_EN if pref == "original_en" and not primary_subs else ""
    return {
        "main_lang": main_lang, "main_origin": main_origin, "main_source": main_source,
        "lang": main_lang, "origin": main_origin,
        "en_lang": en_lang, "en_origin": en_origin, "en_source": en_source,
        "lang_en": en_lang, "origin_en": en_origin,
        "audio_is_en": audio_is_en, "audio_lang": str(audio_lang or ""),
        "subtitle_lang_pref": pref, "subtitle_notice": notice,
    }


_SUBTITLE_SOURCE_CODES = {
    "官方人工软字幕": "manual_soft",
    "官方/外挂软字幕": "soft_external",
    "在线免费 ASR 轮换池": "asr",
    "画面硬字幕优先（AI 软字幕补漏）": "hard_ai_fill",
    "视觉 API 提取硬字幕": "vlm",
    "净化底部硬字幕 OCR": "hard_ocr",
    "画面硬字幕 OCR 拆分": "hard_ocr",
    "平台 AI 软字幕": "platform_ai",
    "暂无字幕": "none",
}


def resolve_subtitle_source_code(label: str, subs: list[dict[str, Any]] | None = None, origin: str = "",
                                 source: str = "", **_: Any) -> str:
    """旧中文标签 → 标准来源码；新数据优先按字幕行的 origin/source 校正软字幕来源。"""
    if isinstance(subs, str):
        origin, subs = subs, None
    text = str(label or "").strip()
    code = _SUBTITLE_SOURCE_CODES.get(text, "")
    if not code:
        if "人工软字幕" in text:
            code = "manual_soft"
        elif "外挂软字幕" in text:
            code = "soft_external"
        elif "ASR" in text:
            code = "asr"
        elif "硬字幕" in text and "补漏" in text:
            code = "hard_ai_fill"
        elif "硬字幕" in text and ("VLM" in text or "视觉" in text):
            code = "vlm"
        elif "硬字幕" in text:
            code = "hard_ocr"
        elif "平台 AI" in text:
            code = "platform_ai"
        elif "暂无" in text:
            code = "none"
    if code in ("asr", "hard_ai_fill", "vlm", "hard_ocr"):
        return code
    items = [s for s in (subs or []) if isinstance(s, dict)]
    if not items:
        return code or "none"
    origins = {str(s.get("origin") or "").strip() for s in items}
    sources = {str(s.get("source") or "").strip() for s in items}
    if origin:
        origins.add(str(origin).strip())
    if source:
        sources.add(str(source).strip())
    if "local_upload" in origins:
        return "soft_external"
    if "soft_ai" in sources or (origins & {"auto_orig", "auto_trans"}):
        return "platform_ai"
    if "manual" in origins:
        return "manual_soft"
    return code or "none"


def _sub_sig(s: dict[str, Any]) -> tuple[Any, ...]:
    def _f(v: Any) -> float:
        try:
            return round(float(v or 0.0), 2)
        except (TypeError, ValueError):
            return 0.0
    return (_f(s.get("start_sec")), _f(s.get("end_sec")), str(s.get("text") or ""),
            str(s.get("source") or ""), str(s.get("origin") or ""), str(s.get("lang") or ""))


def _dedupe_subtitle_list(subs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set[tuple[Any, ...]] = set()
    out: list[dict[str, Any]] = []
    for s in subs:
        if not isinstance(s, dict):
            continue
        sig = _sub_sig(s)
        if sig in seen:
            continue
        seen.add(sig)
        out.append(s)
    return out


def _legacy_merge(soft_dicts: list[dict[str, Any]], hard_subs: list[dict[str, Any]],
                  soft_is_ai: bool, asr_list: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], str]:
    """全部非中文候选的兼容保底：保持原 merge_authoritative_subtitles 的顺序与标签。"""
    if soft_dicts and not soft_is_ai:
        return list(soft_dicts), "官方人工软字幕"
    if asr_list:
        return asr_list, "在线免费 ASR 轮换池"
    if soft_dicts and hard_subs:
        combined = [dict(h) for h in hard_subs]
        for s in soft_dicts:
            st = float(s.get("start_sec", 0.0) or 0.0)
            en = float(s.get("end_sec", st + 1.0) or (st + 1.0))
            overlaps = any(
                not (en < float(h["start_sec"]) - 1.5 or st > float(h["end_sec"]) + 1.5)
                for h in hard_subs
            )
            if not overlaps:
                fill_item = dict(s)
                fill_item["source"] = "soft_ai_fill"
                combined.append(fill_item)
        combined.sort(key=lambda x: float(x.get("start_sec", 0.0) or 0.0))
        return combined, "画面硬字幕优先（AI 软字幕补漏）"
    if hard_subs:
        if str(hard_subs[0].get("source") or "") == "vlm_vision":
            return list(hard_subs), "视觉 API 提取硬字幕"
        return list(hard_subs), "净化底部硬字幕 OCR"
    if soft_dicts:
        return list(soft_dicts), ("平台 AI 软字幕" if soft_is_ai else "官方/外挂软字幕")
    return [], "暂无字幕"


def _hard_subtitle_label(hard_list: list[dict[str, Any]]) -> str:
    if str(hard_list[0].get("source") or "") == "vlm_vision":
        return "视觉 API 提取硬字幕"
    return "净化底部硬字幕 OCR"


def merge_authoritative_subtitles(
    soft_dicts: list[dict[str, Any]],
    hard_subs: list[dict[str, Any]],
    soft_is_ai: bool = False,
    subtitle_priority: str = "hard_first",
    asr_subs: list[dict[str, Any]] | None = None,
    *,
    soft_en_dicts: list[dict[str, Any]] | None = None,
    subtitle_lang_pref: str = "zh_first",
    audio_is_en: bool | None = None,
) -> tuple[list[dict[str, Any]], str]:
    """保持二元组返回。zh_first 按中文字幕身份排序；全非中文时沿用旧顺序与旧标签。"""
    asr_list = list(asr_subs or [])
    hard_list = list(hard_subs or [])
    soft_main = list(soft_dicts or [])
    pref = _normalize_subtitle_lang_pref(subtitle_lang_pref)
    main_fallback = "manual" if soft_is_ai is False else "auto_orig"

    def _track(items: list[dict[str, Any]], fallback_origin: str) -> dict[str, Any]:
        origin = ""
        lang = ""
        for s in items:
            if not origin:
                origin = _normalize_subtitle_origin(s.get("origin"))
            if not lang:
                lang = str(s.get("lang") or "").strip()
        if not origin:
            origin = "auto_orig" if any(str(s.get("source") or "") == "soft_ai" for s in items) else fallback_origin
        return {"subs": items, "origin": origin, "lang": lang,
                "is_cn": _is_chinese_subtitles(items), "is_en": _is_english_subtitles(items),
                "source": _origin_to_source(origin)}

    tracks: list[dict[str, Any]] = []
    if soft_main:
        tracks.append(_track(soft_main, main_fallback))
    soft_en = list(soft_en_dicts or [])
    if soft_en:
        sig_main = [_sub_sig(s) for s in soft_main]
        sig_en = [_sub_sig(s) for s in soft_en]
        if not (sig_main and sig_main == sig_en):
            tracks.append(_track(soft_en, "manual"))

    def _first(pred: Any) -> dict[str, Any] | None:
        for t in tracks:
            if pred(t):
                return t
        return None

    if pref == "original_en":
        t = _first(lambda x: x["origin"] == "local_upload" and x["is_en"])
        if t:
            return list(t["subs"]), "官方/外挂软字幕"
        if audio_is_en is True:
            t = _first(lambda x: x["origin"] == "manual" and x["is_en"])
            if t:
                return list(t["subs"]), "官方人工软字幕"
            if asr_list and _is_english_subtitles(asr_list):
                return asr_list, "在线免费 ASR 轮换池"
            t = _first(lambda x: x["origin"] == "auto_orig" and x["is_en"])
            if t:
                return list(t["subs"]), "平台 AI 软字幕"
            t = _first(lambda x: x["origin"] == "auto_trans" and x["is_en"])
            if t:
                return list(t["subs"]), "平台 AI 软字幕"
            return [], "暂无字幕"
        if audio_is_en is False:
            t = _first(lambda x: x["origin"] == "manual" and x["is_en"])
            if t:
                return list(t["subs"]), "官方人工软字幕"
            t = _first(lambda x: x["origin"] == "auto_trans" and x["is_en"])
            if t:
                return list(t["subs"]), "平台 AI 软字幕"
            return [], "暂无字幕"
        t = _first(lambda x: x["origin"] == "manual" and x["is_en"])
        if t:
            return list(t["subs"]), "官方人工软字幕"
        if asr_list and _is_english_subtitles(asr_list):
            return asr_list, "在线免费 ASR 轮换池"
        t = _first(lambda x: x["origin"] == "auto_orig" and x["is_en"])
        if t:
            return list(t["subs"]), "平台 AI 软字幕"
        t = _first(lambda x: x["origin"] == "auto_trans" and x["is_en"])
        if t:
            return list(t["subs"]), "平台 AI 软字幕"
        return [], "暂无字幕"

    hard_cn = _is_chinese_subtitles(hard_list)
    asr_cn = _is_chinese_subtitles(asr_list)
    any_cn = any(t["is_cn"] for t in tracks) or hard_cn or asr_cn
    if not any_cn:
        if soft_en_dicts is not None:
            fb_soft = soft_main or soft_en
            fb_soft = _dedupe_subtitle_list(fb_soft)
            fb_is_ai = bool(fb_soft) and all(str(s.get("source") or "") == "soft_ai" for s in fb_soft)
        else:
            fb_soft, fb_is_ai = soft_main, soft_is_ai
        return _legacy_merge(fb_soft, hard_list, fb_is_ai, asr_list)
    t = _first(lambda x: x["origin"] == "local_upload" and x["is_cn"])
    if t:
        return list(t["subs"]), "官方/外挂软字幕"
    t = _first(lambda x: x["origin"] == "manual" and x["is_cn"])
    if t:
        return list(t["subs"]), "官方人工软字幕"
    if hard_cn:
        return hard_list, _hard_subtitle_label(hard_list)
    if asr_cn:
        return asr_list, "在线免费 ASR 轮换池"
    auto_tracks = [x for x in tracks if x["is_cn"] and x["origin"] in ("auto_orig", "auto_trans")]
    auto_tracks.sort(key=lambda x: 0 if x["origin"] == "auto_orig" else 1)
    if auto_tracks:
        return list(auto_tracks[0]["subs"]), "平台 AI 软字幕"
    fb_soft = _dedupe_subtitle_list(soft_main or soft_en)
    fb_is_ai = bool(fb_soft) and all(str(s.get("source") or "") == "soft_ai" for s in fb_soft)
    return _legacy_merge(fb_soft, hard_list, fb_is_ai, asr_list)


def _clean_screen(text: str) -> str:
    """只剔除单独成框的英数和符号碎片，保留单个汉字和正文中的数字。"""
    parts = (p.strip() for p in re.split(r"[|\n]", text))
    return " | ".join(p for p in parts if p and not re.fullmatch(r"[a-zA-Z0-9\W_]", p))


def split_ocr_subtitle_and_screen(
    frames: list[Any],
    sub_band: tuple[float, float] = (0.82, 0.98),
    author_name: str = "",
    remove_watermarks: bool = True,
    dedup_rolling_subs: bool = True,
    stats_out: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """纯函数：按归一化坐标拆离底部硬字幕与画面文字，并三重过滤四角落水印（严禁误删中部正文）。"""
    y_lo = max(0.0, min(0.99, float(sub_band[0])))
    y_hi = max(y_lo + 0.01, min(1.0, float(sub_band[1])))

    def _get(obj: Any, key: str, default: Any = None) -> Any:
        return obj.get(key, default) if isinstance(obj, dict) else getattr(obj, key, default)

    def _set(obj: Any, key: str, val: Any) -> None:
        if isinstance(obj, dict):
            obj[key] = val
        else:
            setattr(obj, key, val)

    def _is_corner_box(b: dict[str, Any]) -> bool:
        x0 = float(b.get("x_min", 0.0))
        y0 = float(b.get("y_min", 0.0))
        x1 = float(b.get("x_max", 0.0))
        y1 = float(b.get("y_max", 0.0))
        xc = (x0 + x1) / 2.0
        yc = (y0 + y1) / 2.0
        w = max(0.0, x1 - x0)
        h = max(0.0, y1 - y0)
        if (xc < 0.25 or xc > 0.75) and (yc < 0.15 or yc > 0.85):
            return True
        return w <= 0.42 and h <= 0.16 and (x0 < 0.25 or x1 > 0.75) and (y0 < 0.15 or y1 > 0.85)

    corner_norm_hits: dict[str, set[int]] = {}
    total_frames = len(frames)
    if remove_watermarks:
        for fi, fr in enumerate(frames):
            boxes = _get(fr, "ocr_boxes_detail", []) or []
            for b in boxes:
                txt = str(b.get("text") or "").strip()
                if txt and len(txt) <= 28 and _is_corner_box(b):
                    nt = _norm_wm_text(txt)
                    if nt:
                        corner_norm_hits.setdefault(nt, set()).add(fi)

    watermark_norms: set[str] = set()
    if remove_watermarks and total_frames >= 3:
        for nt, hit_set in corner_norm_hits.items():
            if len(hit_set) / float(total_frames) >= 0.20:
                watermark_norms.add(nt)

    removed_count = 0
    removed_samples: dict[str, int] = {}
    frame_work: list[tuple[Any, list[dict[str, Any]], list[dict[str, Any]]]] = []
    valid_dialogue_frames = 0

    for fr in frames:
        boxes = list(_get(fr, "ocr_boxes_detail", []) or [])
        sub_boxes: list[dict[str, Any]] = []
        scr_boxes: list[dict[str, Any]] = []

        for b in boxes:
            txt = str(b.get("text") or "").strip()
            if not txt:
                continue
            x0 = float(b.get("x_min", 0.0))
            x1 = float(b.get("x_max", 0.0))
            xc = (x0 + x1) / 2.0
            yc = (float(b.get("y_min", 0.0)) + float(b.get("y_max", 0.0))) / 2.0
            angle_deg = float(b.get("angle_deg", 0.0) or 0.0)
            score = float(b.get("score", 1.0) or 0.0)
            in_corner = _is_corner_box(b)
            is_wm = False
            if remove_watermarks and in_corner:
                nt = _norm_wm_text(txt)
                if _matches_platform_watermark(txt, author_name=author_name):
                    is_wm = True
                elif nt in watermark_norms:
                    is_wm = True
                elif any(
                    len(nt) >= 3 and len(wn) >= 3 and SequenceMatcher(None, nt, wn).ratio() >= 0.82
                    for wn in watermark_norms
                ):
                    is_wm = True
            if is_wm:
                removed_count += 1
                removed_samples[txt] = removed_samples.get(txt, 0) + 1
                continue

            # 低清帧仅对居中、横向且含多个汉字的台词放宽，手动重提的裁区不外扩。
            low_res = (0 < int(b.get("source_height") or 0) <= 480
                       and 0.30 <= xc <= 0.70 and x1 - x0 >= 0.08
                       and len(re.findall(r"[一-龥]", txt)) >= 2)
            in_sub_band = y_lo <= yc <= y_hi
            if low_res and (y_lo, y_hi) == (0.82, 0.98):
                in_sub_band = 0.79 <= yc <= 0.985
            is_horizontal = abs(angle_deg) <= 12.0
            is_centered = (0.25 <= xc <= 0.75) or (x0 <= 0.45 and x1 >= 0.55)
            good_conf = score >= (0.65 if low_res else 0.72)
            is_dialogue_box = (
                in_sub_band
                and is_horizontal
                and is_centered
                and good_conf
                and not _is_prop_or_noise_text(txt)
                and not _is_ui_chrome_text(txt)
            )
            if is_dialogue_box:
                sub_boxes.append(b)
            elif y_lo <= yc <= y_hi:
                # 物理隔离：底部字幕带内的非台词杂字（底栏/侧栏 UI 等）直接丢弃，绝不回流画面要点。
                removed_count += 1
            else:
                scr_boxes.append(b)

        sub_boxes.sort(key=lambda b: (round(float(b.get("y_min", 0.0)) / 0.04), float(b.get("x_min", 0.0))))
        scr_boxes.sort(key=lambda b: (round(float(b.get("y_min", 0.0)) / 0.04), float(b.get("x_min", 0.0))))
        joined_sub = " ".join(str(b.get("text") or "").strip() for b in sub_boxes).strip()
        if joined_sub and 2 <= len(joined_sub) <= 60 and not _is_ui_chrome_text(joined_sub):
            valid_dialogue_frames += 1
        frame_work.append((fr, sub_boxes, scr_boxes))

    # 全片一致性检测：若几乎没有连贯底部对话字幕，则判定本片无可靠底部硬字幕轨，全部归还 screen_text
    has_real_hard_sub_track = True
    if total_frames >= 5:
        ratio = valid_dialogue_frames / float(total_frames)
        if valid_dialogue_frames < 3 or (ratio < 0.08 and valid_dialogue_frames < 8):
            has_real_hard_sub_track = False
    elif valid_dialogue_frames == 0:
        has_real_hard_sub_track = False

    raw_hard_subs: list[dict[str, Any]] = []
    for fr, sub_boxes, scr_boxes in frame_work:
        if not has_real_hard_sub_track and sub_boxes:
            # 物理隔离：底部带绝不回写 screen_text；无可靠硬字幕轨时直接丢弃。
            sub_boxes = []
        sub_text = " ".join(str(b.get("text") or "").strip() for b in sub_boxes).strip()
        scr_text = " | ".join(str(b.get("text") or "").strip() for b in scr_boxes).strip()
        _set(fr, "subtitle_text", sub_text)
        _set(fr, "screen_text", _clean_screen(scr_text))

        if sub_text:
            ts_sec = float(_get(fr, "timestamp_sec", 0.0) or 0.0)
            raw_hard_subs.append(
                {
                    "start_sec": round(ts_sec, 2),
                    "end_sec": round(ts_sec + 1.5, 2),
                    "start_str": fmt_ts(ts_sec),
                    "end_str": fmt_ts(ts_sec + 1.5),
                    "text": sub_text,
                    "source": "ocr_hard",
                }
            )

    if stats_out is not None:
        top_samples = sorted(removed_samples.items(), key=lambda kv: kv[1], reverse=True)[:8]
        stats_out["removed_count"] = removed_count
        stats_out["samples"] = [k for k, _ in top_samples]
        stats_out["hard_sub_rejected_as_props"] = not has_real_hard_sub_track
        stats_out["valid_dialogue_frames"] = valid_dialogue_frames
        stats_out["bottom_band_isolated"] = True

    return _dedup_hard_subtitles(raw_hard_subs) if dedup_rolling_subs else raw_hard_subs


def clean_subtitles_locally(subs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """确定性本地字幕清洗：合并相邻重复/重叠断句、滤除孤立符号。"""
    cleaned: list[dict[str, Any]] = []
    for raw in subs or []:
        txt = re.sub(r"\s+", " ", str(raw.get("text") or "")).strip()
        # 去掉纯标点/孤立噪声字符
        if not txt or re.fullmatch(r"[\W_]+", txt):
            continue
        start_sec = float(raw.get("start_sec", 0.0) or 0.0)
        end_sec = float(raw.get("end_sec", start_sec + 1.0) or (start_sec + 1.0))
        src = str(raw.get("source") or "soft")
        if cleaned:
            prev = cleaned[-1]
            if SequenceMatcher(None, prev["text"], txt).ratio() >= 0.86:
                prev["end_sec"] = round(max(prev["end_sec"], end_sec), 2)
                prev["end_str"] = fmt_ts(prev["end_sec"])
                if len(txt) > len(prev["text"]):
                    prev["text"] = txt
                continue
        row = {
            "start_sec": round(start_sec, 2),
            "end_sec": round(max(start_sec, end_sec), 2),
            "start_str": fmt_ts(start_sec),
            "end_str": fmt_ts(max(start_sec, end_sec)),
            "text": txt,
            "source": src,
        }
        for key in ("origin", "lang"):
            if raw.get(key):
                row[key] = raw[key]
        cleaned.append(row)
    return cleaned


def polish_subtitles_with_ai(
    subs: list[dict[str, Any]],
    pool_client: Any = None,
    thinking_mode: str = "off",
    batch_size: int = 25,
    log_fn: Callable[[str], None] | None = None,
) -> tuple[list[dict[str, Any]], str]:
    """先本地清洗，再可选调用免费 API 轮换池整理（严格忠实原意，严禁总结或删减）。"""
    base = clean_subtitles_locally(subs)
    if not base:
        return [], "无有效字幕可供整理"
    if pool_client is None:
        return base, f"已完成本地清洗去重（共 {len(base)} 条）"

    polished: list[dict[str, Any]] = []
    used_notes: list[str] = []
    ai_ok_any = False

    sys_prompt = (
        "你是逐字稿字幕校对员。请严格按以下规则整理给定 JSON 字幕列表：\n"
        "1. 仅做相邻去重、修正明显 OCR 错别字、补全标点与合理分段；\n"
        "2. 必须 100% 忠实保留原话意思与时间顺序；\n"
        "3. 严禁总结、严禁缩写、严禁删减任何观点或细节；\n"
        "4. 仅输出 JSON 对象 {\"items\": [{\"i\": 原序号整数, \"text\": \"校对后文本\"}]}。"
    )

    for start in range(0, len(base), batch_size):
        chunk = base[start : start + batch_size]
        in_items = [{"i": idx, "t": row["start_str"], "text": row["text"]} for idx, row in enumerate(chunk)]
        user_prompt = json.dumps({"items": in_items}, ensure_ascii=False)
        content, note = pool_client.chat_completion(
            messages=[
                {"role": "system", "content": sys_prompt},
                {"role": "user", "content": user_prompt},
            ],
            capability="text",
            thinking_override=thinking_mode if thinking_mode in ("off", "on") else None,
            temperature=0.1,
            log_fn=log_fn,
        )
        if not content:
            polished.extend(chunk)
            used_notes.append(f"批次 {start // batch_size + 1} 回退本地清洗（{note}）")
            continue

        m = re.search(r"\{[\s\S]*\}", content)
        mapping: dict[int, str] = {}
        if m:
            try:
                parsed = json.loads(m.group(0))
                for it in parsed.get("items") or []:
                    if isinstance(it, dict) and isinstance(it.get("i"), int) and isinstance(it.get("text"), str):
                        val = it["text"].strip()
                        if val:
                            mapping[it["i"]] = val
            except json.JSONDecodeError:
                pass
        if mapping:
            ai_ok_any = True
            used_notes.append(note)
        else:
            used_notes.append("模型未返回合法 JSON，回退本地清洗")

        for idx, row in enumerate(chunk):
            new_row = dict(row)
            if idx in mapping:
                new_row["text"] = mapping[idx]
            polished.append(new_row)

    summary = (
        f"已完成 AI 忠实校对整理（{len(polished)} 条｜{used_notes[0] if used_notes else ''}）"
        if ai_ok_any
        else f"已完成本地清洗（{len(polished)} 条｜AI 未执行：{used_notes[0] if used_notes else '无可用节点'}）"
    )
    return polished, summary


def filter_comments_with_ai(
    comments: list[CommentItem],
    pool_client: Any = None,
    thinking_mode: str = "off",
    batch_size: int = 20,
    log_fn: Callable[[str], None] | None = None,
) -> tuple[list[CommentItem], str]:
    """AI 高价值评论筛选：保留事实核查、经验补充与有实质信息增量的争吵/硬核杠精，剔除灌水复读。"""
    if not comments:
        return comments, "无评论可筛选"
    if pool_client is None:
        return comments, "未提供 API 轮换池，保留全部原始评论"

    sys_prompt = (
        "你是高信息密度评论区策展编辑。请评估每条评论（含前排高赞楼中楼）并严格按 JSON 输出筛选结果：\n"
        "【保留 keep=true】：\n"
        "- 事实核查、数据、出处、一线经验补充；\n"
        "- 有实质信息增量的争吵与硬核杠精（挑逻辑漏洞、戳双标、提反例、抠前提与现实成本边界，火药味再浓也必须保留！）。\n"
        "【剔除 keep=false】：\n"
        "- 纯玩梗复读、前排灌水、无脑夸夸、无信息量人身攻击或车轱辘互喷。\n"
        "tags 可选示例：[\"事实补充\", \"逻辑挑刺\", \"实质辩论\", \"一线经验\", \"反例提醒\"]。\n"
        "仅输出 JSON 对象 {\"items\": [{\"rpid\": \"...\", \"keep\": true, \"tags\": [\"...\"], \"reason\": \"不超过24字的一句话理由\"}]}。"
    )

    ok_batches = 0
    last_note = ""
    for start in range(0, len(comments), batch_size):
        chunk = comments[start : start + batch_size]
        in_rows = []
        for c in chunk:
            sub_preview = " / ".join(str(r.get("content") or "")[:60] for r in (c.replies or [])[:3])
            in_rows.append(
                {
                    "rpid": c.rpid,
                    "likes": c.likes,
                    "rcount": c.rcount,
                    "content": c.content[:260],
                    "sub_preview": sub_preview,
                }
            )
        content, note = pool_client.chat_completion(
            messages=[
                {"role": "system", "content": sys_prompt},
                {"role": "user", "content": json.dumps({"items": in_rows}, ensure_ascii=False)},
            ],
            capability="text",
            thinking_override=thinking_mode if thinking_mode in ("off", "on") else None,
            temperature=0.1,
            log_fn=log_fn,
        )
        last_note = note
        if not content:
            continue
        m = re.search(r"\{[\s\S]*\}", content)
        if not m:
            continue
        try:
            parsed = json.loads(m.group(0))
            by_id = {str(x.get("rpid")): x for x in (parsed.get("items") or []) if isinstance(x, dict)}
            if by_id:
                ok_batches += 1
                for c in chunk:
                    verdict = by_id.get(c.rpid)
                    if verdict is not None:
                        c.ai_keep = bool(verdict.get("keep", True))
                        raw_tags = verdict.get("tags")
                        c.ai_tags = [str(t).strip()[:12] for t in raw_tags[:3]] if isinstance(raw_tags, list) else []
                        c.ai_reason = str(verdict.get("reason") or "").strip()[:48]
        except json.JSONDecodeError:
            continue

    if ok_batches == 0:
        return comments, f"AI 筛评未执行（保留全部 {len(comments)} 条原评论｜{last_note}）"
    kept = sum(1 for c in comments if c.ai_keep)
    return comments, f"AI 筛评完成：保留 {kept}/{len(comments)} 条高价值评论（{last_note}）"


def _fmt_srt_ts(sec: float) -> str:
    ms_total = max(0, int(round(sec * 1000)))
    h, rem = divmod(ms_total, 3600000)
    m, rem = divmod(rem, 60000)
    s, ms = divmod(rem, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def format_subtitles_srt(subs: list[dict[str, Any]]) -> str:
    lines: list[str] = []
    for idx, s in enumerate(subs or [], start=1):
        st = float(s.get("start_sec", 0.0) or 0.0)
        ed = max(st + 0.5, float(s.get("end_sec", st + 1.5) or (st + 1.5)))
        lines.extend([str(idx), f"{_fmt_srt_ts(st)} --> {_fmt_srt_ts(ed)}", str(s.get("text") or "").strip(), ""])
    return "\n".join(lines).strip() + ("\n" if lines else "")


def format_subtitles_txt(subs: list[dict[str, Any]]) -> str:
    return "\n".join(f"[{s.get('start_str') or fmt_ts(float(s.get('start_sec', 0.0) or 0.0))}] {str(s.get('text') or '').strip()}" for s in (subs or []))


def _is_youtube_url(url: str) -> bool:
    host = (urlparse(str(url or "")).hostname or "").lower()
    return host == "youtu.be" or host == "youtube.com" or host.endswith(".youtube.com") or host.endswith("youtube-nocookie.com")


def _canonical_audio_lang(value: Any) -> str:
    text = str(value or "").strip().lower().replace("_", "-")
    if not text:
        return ""
    if text.startswith("ai-"):
        text = text[3:]
    if text.endswith("-orig"):
        text = text[:-5]
    return text.split("-")[0].strip()


def _infer_audio_language(info: dict[str, Any] | None) -> tuple[bool | None, str]:
    """读 info.language、音轨 language、automatic_captions 的 -orig 语言码推断原声。"""
    data = info if isinstance(info, dict) else {}
    raw: list[str] = []
    if data.get("language"):
        raw.append(str(data["language"]))
    for fmt in data.get("formats") or []:
        if not isinstance(fmt, dict):
            continue
        if str(fmt.get("acodec") or "").strip().lower() == "none":
            continue
        if fmt.get("language"):
            raw.append(str(fmt["language"]))
    for cap_key in ("requested_formats", "requested_downloads"):
        for fmt in data.get(cap_key) or []:
            if isinstance(fmt, dict) and fmt.get("language"):
                raw.append(str(fmt["language"]))
    for key in (data.get("automatic_captions") or {}):
        low = str(key or "").strip().lower()
        if low.endswith("-orig"):
            raw.append(low[:-5])
    for value in raw:
        lang = _canonical_audio_lang(value)
        if lang:
            return (lang == "en"), lang
    return None, ""


def _looks_like_translation_key(key: str) -> bool:
    low = str(key or "").strip().lower()
    if low.startswith("ai-"):
        return False
    stem = low[:-5] if low.endswith("-orig") else low
    if not (stem == "zh" or stem.startswith("zh-") or stem == "en" or stem.startswith("en-")):
        return False
    return not bool(_SUBTITLE_SINGLE_LANG_RE.fullmatch(stem))


def _is_chinese_subtitle_key(key: str) -> bool:
    low = str(key or "").strip().lower()
    return low == "zh" or low.startswith("zh-") or low.startswith("zh_") or low == "ai-zh" or low.startswith("ai-zh-") or low.startswith("ai-zh_")


def _is_english_subtitle_key(key: str) -> bool:
    low = str(key or "").strip().lower()
    return low == "en" or low.startswith("en-") or low.startswith("en_") or low == "ai-en" or low.startswith("ai-en-") or low.startswith("ai-en_")


def _subtitle_variant_rank(key: str, chinese: bool) -> int:
    low = str(key or "").strip().lower()
    order = (
        ["zh-hans-orig", "zh-orig", "zh-hant-orig", "zh-hans", "zh-cn", "zh", "zh-hant", "zh-tw", "ai-zh"]
        if chinese else
        ["en-orig", "en", "en-us", "en-gb", "ai-en"]
    )
    for idx, tag in enumerate(order):
        if low == tag:
            return idx
    stem = low[:-5] if low.endswith("-orig") else low
    for idx, tag in enumerate(order):
        if stem == tag:
            return idx
    return len(order) + 1


def _select_subtitle_tracks(info: dict[str, Any] | None, url: str) -> dict[str, Any]:
    """精确挑出最多一条中文轨和一条英文轨：真人工 > 原语自动 > 机翻；元数据缺失保守按自动。"""
    data = info if isinstance(info, dict) else {}
    platform = "youtube" if _is_youtube_url(url) else ("bilibili" if is_bilibili_url(url) else "other")
    audio_is_en, audio_lang = _infer_audio_language(data)
    entries: dict[str, dict[str, Any]] = {}
    for cap_key, kind in (("subtitles", "manual"), ("automatic_captions", "auto")):
        for key, formats in (data.get(cap_key) or {}).items():
            if not isinstance(formats, list):
                continue
            rec = entries.setdefault(str(key), {"kinds": set(), "urls": [], "exts": []})
            rec["kinds"].add(kind)
            for fmt in formats:
                if isinstance(fmt, dict) and fmt.get("url"):
                    rec["urls"].append(str(fmt["url"]))
                    if fmt.get("ext"):
                        rec["exts"].append(str(fmt["ext"]).lower())
    ranked: dict[str, list[tuple[tuple[Any, ...], dict[str, Any]]]] = {"zh": [], "en": []}
    for key, rec in entries.items():
        if not rec["urls"]:
            continue
        chinese = _is_chinese_subtitle_key(key)
        role = "zh" if chinese else ("en" if _is_english_subtitle_key(key) else "")
        if not role:
            continue
        low = key.strip().lower()
        if any("tlang=" in u.lower() for u in rec["urls"]):
            origin = "auto_trans"
        elif low.startswith("ai-"):
            track_lang = _canonical_audio_lang(low)
            origin = "auto_trans" if (audio_lang and track_lang and track_lang != audio_lang) else "auto_orig"
        elif platform == "youtube":
            if _looks_like_translation_key(key):
                origin = "auto_trans"
            elif rec["kinds"] == {"manual"}:
                origin = "manual"
            else:
                origin = "auto_orig"
        else:
            origin = "auto_trans" if _looks_like_translation_key(key) else "auto_orig"
        origin_rank = {"manual": 0, "auto_orig": 1, "auto_trans": 2}.get(origin, 2)
        fmt_rank = 0 if "srt" in rec["exts"] else (1 if "vtt" in rec["exts"] else 2)
        rank = (origin_rank, _subtitle_variant_rank(key, chinese), fmt_rank, low)
        ranked[role].append((rank, {"key": key, "lang": key, "origin": origin,
                                    "source": _origin_to_source(origin), "urls": list(rec["urls"])}))
    chosen: dict[str, dict[str, Any] | None] = {"zh": None, "en": None}
    for role in ("zh", "en"):
        if ranked[role]:
            ranked[role].sort(key=lambda pair: pair[0])
            chosen[role] = ranked[role][0][1]
    return {"zh": chosen["zh"], "en": chosen["en"], "audio_is_en": audio_is_en,
            "audio_lang": audio_lang, "platform": platform}


def _subtitle_only_opts(target_dir: Path, lang_key: str, *, cookie_file: str = "",
                        browser_cookies: str = "none") -> dict[str, Any]:
    opts: dict[str, Any] = {
        "skip_download": True,
        "writesubtitles": True,
        "writeautomaticsub": True,
        "subtitleslangs": [lang_key],
        "subtitlesformat": "srt/vtt/best",
        "outtmpl": str(target_dir / "source.%(ext)s"),
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
    }
    cookie_path = str(cookie_file or "").strip()
    if cookie_path and Path(cookie_path).expanduser().is_file():
        opts["cookiefile"] = str(Path(cookie_path).expanduser())
    elif browser_cookies in _SUPPORTED_BROWSERS:
        opts["cookiesfrombrowser"] = (browser_cookies,)
    return opts


def _find_subtitle_file(directory: Path) -> Path | None:
    candidates = [p for p in directory.iterdir() if p.is_file() and p.suffix.lower() in (".srt", ".vtt")]
    candidates.sort(key=lambda p: (0 if p.suffix.lower() == ".srt" else 1, p.name))
    return candidates[0] if candidates else None


def _download_selected_subtitle_tracks(clean_url: str, info: dict[str, Any] | None, dl_dir: Path,
                                       *, cookie_file: str = "", browser_cookies: str = "none") -> dict[str, Any]:
    """选中轨道各自单独调用一次 yt-dlp 字幕下载并单独捕获异常；单轨失败绝不牵连另一轨。"""
    dl_dir.mkdir(parents=True, exist_ok=True)
    selection = _select_subtitle_tracks(info, clean_url)
    tracks: dict[str, dict[str, Any]] = {}
    for role in ("zh", "en"):
        cand = selection.get(role)
        entry: dict[str, Any] = {"path": None, "lang": "", "origin": "", "source": ""}
        if cand:
            tmp_dir = dl_dir / f"_sub_{role}"
            shutil.rmtree(tmp_dir, ignore_errors=True)
            tmp_dir.mkdir(parents=True, exist_ok=True)
            try:
                try:
                    opts = _subtitle_only_opts(tmp_dir, str(cand["key"]), cookie_file=cookie_file, browser_cookies=browser_cookies)
                    with yt_dlp.YoutubeDL(opts) as ydl:
                        ydl.extract_info(clean_url, download=True)
                except Exception as exc:
                    if browser_cookies in _SUPPORTED_BROWSERS and _is_cookie_db_error(exc):
                        opts = _subtitle_only_opts(tmp_dir, str(cand["key"]), cookie_file="", browser_cookies="none")
                        with yt_dlp.YoutubeDL(opts) as ydl:
                            ydl.extract_info(clean_url, download=True)
                    else:
                        raise
                found = _find_subtitle_file(tmp_dir)
                if found is not None:
                    safe_key = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(cand["key"])) or role
                    dst = dl_dir / f"source.{safe_key}{found.suffix.lower()}"
                    if dst.exists():
                        dst.unlink()
                    shutil.move(str(found), str(dst))
                    entry.update({"path": dst, "lang": str(cand["lang"]), "origin": str(cand["origin"]),
                                  "source": str(cand["source"])})
            except Exception:
                entry.update({"path": None, "lang": "", "origin": "", "source": ""})
            finally:
                shutil.rmtree(tmp_dir, ignore_errors=True)
        tracks[role] = entry
    main_role = "zh" if tracks["zh"]["path"] is not None else ("en" if tracks["en"]["path"] is not None else "")
    main = tracks[main_role] if main_role else None
    soft_meta = {
        "main_lang": str((main or {}).get("lang") or ""),
        "main_origin": str((main or {}).get("origin") or ""),
        "main_source": str((main or {}).get("source") or ""),
        "en_lang": str(tracks["en"]["lang"]) if tracks["en"]["path"] is not None else "",
        "en_origin": str(tracks["en"]["origin"]) if tracks["en"]["path"] is not None else "",
        "en_source": str(tracks["en"]["source"]) if tracks["en"]["path"] is not None else "",
        "audio_is_en": selection.get("audio_is_en"),
        "audio_lang": str(selection.get("audio_lang") or ""),
        "lang": str((main or {}).get("lang") or ""),
        "origin": str((main or {}).get("origin") or ""),
        "lang_en": str(tracks["en"]["lang"]) if tracks["en"]["path"] is not None else "",
        "origin_en": str(tracks["en"]["origin"]) if tracks["en"]["path"] is not None else "",
        "subtitle_lang_pref": "zh_first",
        "subtitle_notice": "",
    }
    return {"tracks": tracks, "sub_path": (main or {}).get("path"), "sub_path_en": tracks["en"]["path"],
            "soft_meta": soft_meta, "audio_is_en": selection.get("audio_is_en"),
            "audio_lang": str(selection.get("audio_lang") or ""),
            "selected_zh": selection.get("zh"), "selected_en": selection.get("en")}


def _load_track_dicts(path: Path | None, origin: str, lang: str) -> list[dict[str, Any]]:
    if path is None or not Path(path).is_file():
        return []
    src = _origin_to_source(origin)
    out: list[dict[str, Any]] = []
    for s in load_subtitles(Path(path)):
        out.append({
            "start_sec": round(s.start_sec, 2), "end_sec": round(s.end_sec, 2),
            "start_str": fmt_ts(s.start_sec), "end_str": fmt_ts(s.end_sec),
            "text": s.text, "source": src, "origin": origin, "lang": lang,
        })
    return out


def _empty_fetch_result(note: str) -> dict[str, Any]:
    return {
        "soft_subtitles": [], "soft_subtitles_en": [], "soft_tracks": {},
        "soft_meta": {"main_lang": "", "main_origin": "", "main_source": "",
                      "en_lang": "", "en_origin": "", "en_source": "",
                      "audio_is_en": None, "audio_lang": ""},
        "note": note,
    }


def fetch_soft_subtitle_tracks(url: str, out_dir: Path, browser_cookies: str = "none",
                               cookies_file: str = "", progress_cb: ProgressCallback | None = None) -> dict[str, Any]:
    """轻量重拉中英双轨软字幕：先取 info，再逐条确切键单独下载并保留 origin。"""
    if yt_dlp is None:
        return _empty_fetch_result("未安装 yt-dlp，无法重拉官方软字幕")
    clean_url = normalize_video_url(url)
    dl_dir = out_dir / "_sub_tmp"
    shutil.rmtree(dl_dir, ignore_errors=True)
    dl_dir.mkdir(parents=True, exist_ok=True)
    cookie_file_clean = str(cookies_file or "").strip()
    has_cookie_file = bool(cookie_file_clean and Path(cookie_file_clean).expanduser().is_file())
    has_browser_cookie = browser_cookies in _SUPPORTED_BROWSERS and not has_cookie_file

    def _info_opts(use_auth: bool) -> dict[str, Any]:
        opts: dict[str, Any] = {"skip_download": True, "noplaylist": True, "quiet": True,
                                "no_warnings": True, "noprogress": True}
        if use_auth:
            if has_cookie_file:
                opts["cookiefile"] = str(Path(cookie_file_clean).expanduser())
            elif browser_cookies in _SUPPORTED_BROWSERS:
                opts["cookiesfrombrowser"] = (browser_cookies,)
        return opts

    try:
        try:
            _emit(progress_cb, 0, 50, "正在轻量解析视频字幕轨道信息...")
            with yt_dlp.YoutubeDL(_info_opts(has_cookie_file or has_browser_cookie)) as ydl:
                info = ydl.extract_info(clean_url, download=False)
        except Exception as exc:
            if has_browser_cookie and _is_cookie_db_error(exc):
                _emit(progress_cb, 0, 50, "浏览器 Cookie 库被锁定，已切换游客态重拉软字幕...")
                with yt_dlp.YoutubeDL(_info_opts(False)) as ydl:
                    info = ydl.extract_info(clean_url, download=False)
            else:
                raise
        sub = _download_selected_subtitle_tracks(
            clean_url, info or {}, dl_dir,
            cookie_file=cookie_file_clean if has_cookie_file else "",
            browser_cookies=browser_cookies if has_browser_cookie else "none",
        )
        zt = sub["tracks"]["zh"]
        et = sub["tracks"]["en"]
        zh = _load_track_dicts(zt["path"], str(zt["origin"]), str(zt["lang"]))
        en = _load_track_dicts(et["path"], str(et["origin"]), str(et["lang"]))
        parts = []
        if zh:
            parts.append(f"中文轨 {zt['lang']} {len(zh)} 条")
        if en:
            parts.append(f"英文轨 {et['lang']} {len(en)} 条")
        note = ("已重拉软字幕（" + "，".join(parts) + "）") if parts else "该视频当前登录态下未返回可用官方软字幕"
        tracks_info = {
            role: {"lang": str(t["lang"]), "origin": str(t["origin"]), "source": str(t["source"])}
            for role, t in sub["tracks"].items() if t.get("path") is not None
        }
        return {"soft_subtitles": zh or en, "soft_subtitles_en": en, "soft_tracks": tracks_info,
                "soft_meta": dict(sub["soft_meta"]), "note": note}
    except Exception as exc:
        return _empty_fetch_result(f"重拉官方软字幕失败（{type(exc).__name__}）")
    finally:
        shutil.rmtree(dl_dir, ignore_errors=True)


def fetch_soft_subtitles_only(
    url: str,
    out_dir: Path,
    browser_cookies: str = "none",
    cookies_file: str = "",
    progress_cb: ProgressCallback | None = None,
    result_out: dict[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], str]:
    """仅轻量调用 yt-dlp --skip-download 重拉软字幕（零视频流下载）；result_out 可选带回英文轨与元数据。"""
    result = fetch_soft_subtitle_tracks(url, out_dir, browser_cookies=browser_cookies,
                                        cookies_file=cookies_file, progress_cb=progress_cb)
    if isinstance(result_out, dict):
        result_out.update(result)
    return list(result.get("soft_subtitles") or []), str(result.get("note") or "")


def _sanitize_gpu_error_reason(exc: Exception) -> str:
    """GPU 推理异常只保留可读的简短原因：去掉本地路径、凭据与大段标识。"""
    try:
        text = " ".join(str(exc).split())
    except Exception:
        return ""
    text = re.sub(r"(?:[A-Za-z]:[\\/]|\\\\|/home/|/Users/)[^\s'\"，。;；,]+|<path>", "<path>", text)
    text = re.sub(r"\b(?:sk-|AIza|gh[pousr]_|AKIA|xox[baprs]-|Bearer\s+)\S+", "<redacted>", text, flags=re.I)
    text = re.sub(r"\b[A-Za-z0-9_\-]{32,}\b", "<redacted>", text)
    return text.strip()[:120]




class _OcrWorkerError(RuntimeError):
    """OCR worker 超时、握手失败或异常退出；由父进程从当前帧回退 CPU。"""


_WORKER_JOB_OBJECT_KILL_ON_CLOSE = 0x2000
_OLLAMA_VERSION_LOGGED = False


def _worker_command(job_json_path: Path | str) -> list[str]:
    path = str(job_json_path)
    if getattr(sys, "frozen", False):
        return [sys.executable, OCR_WORKER_JOB_FLAG, path]
    base_executable = str(getattr(sys, "_base_executable", "") or sys.executable)
    executable = base_executable if base_executable != sys.executable else sys.executable
    return [executable, "-m", "hatldw.ocr_worker", path]


def _worker_env() -> dict[str, str]:
    env = os.environ.copy()
    base_executable = str(getattr(sys, "_base_executable", "") or sys.executable)
    if not getattr(sys, "frozen", False) and base_executable != sys.executable:
        env["__PYVENV_LAUNCHER__"] = sys.executable
    return env


def _worker_creationflags(game_coexist: bool = False) -> int:
    if os.name != "nt":
        return 0
    flags = int(getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if game_coexist:
        flags |= int(getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0))
    return flags




def _create_win_job(proc: subprocess.Popen) -> int | None:
    if os.name != "nt":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        class BASIC_LIMIT(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_longlong),
                ("PerJobUserTimeLimit", ctypes.c_longlong),
                ("LimitFlags", wintypes.DWORD),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", wintypes.DWORD),
                ("SchedulingClass", wintypes.DWORD),
            ]

        class IO_COUNTERS(ctypes.Structure):
            _fields_ = [(name, ctypes.c_uint64) for name in (
                "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
                "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]

        class EXTENDED_LIMIT(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", BASIC_LIMIT),
                ("IoInfo", IO_COUNTERS),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
        kernel32.CreateJobObjectW.restype = wintypes.HANDLE
        kernel32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        kernel32.SetInformationJobObject.restype = wintypes.BOOL
        kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
        kernel32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
        kernel32.TerminateJobObject.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        job = kernel32.CreateJobObjectW(None, None)
        if not job:
            return None
        info = EXTENDED_LIMIT()
        info.BasicLimitInformation.LimitFlags = _WORKER_JOB_OBJECT_KILL_ON_CLOSE
        if not kernel32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)):
            kernel32.CloseHandle(job)
            return None
        handle = getattr(proc, "_handle", None)
        if handle and kernel32.AssignProcessToJobObject(job, wintypes.HANDLE(int(handle))):
            return int(job)
        kernel32.CloseHandle(job)
        return None
    except Exception as exc:
        log.warning("OCR worker Job Object 创建失败：%s", _sanitize_gpu_error_reason(exc))
        return None


def _terminate_win_job(job: int | None) -> None:
    if job and os.name == "nt":
        try:
            import ctypes
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.TerminateJobObject.argtypes = [ctypes.c_void_p, ctypes.c_uint]
            kernel32.TerminateJobObject.restype = ctypes.c_int
            kernel32.TerminateJobObject(ctypes.c_void_p(job), 1)
        except Exception:
            pass


def _close_win_job(job: int | None) -> None:
    if job and os.name == "nt":
        try:
            import ctypes
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
            kernel32.CloseHandle.restype = ctypes.c_int
            kernel32.CloseHandle(ctypes.c_void_p(job))
        except Exception:
            pass


def _ensure_worker_exit(proc: subprocess.Popen | None, job: int | None) -> bool:
    """终止整个 Job 并最多等待 2 秒；只有确认退出才允许释放 GPU 槽位。"""
    if proc is None:
        _close_win_job(job)
        return True
    try:
        if proc.poll() is None:
            _terminate_win_job(job)
            if job is None:
                try:
                    proc.kill()
                except OSError:
                    pass
            try:
                proc.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                _terminate_win_job(job)
                try:
                    proc.kill()
                except OSError:
                    pass
                try:
                    proc.wait(timeout=0.2)
                except subprocess.TimeoutExpired:
                    return False
        return proc.poll() is not None
    finally:
        if proc.poll() is not None:
            _close_win_job(job)


def _decode_worker_message(line: str) -> dict[str, Any] | None:
    text = str(line or "").strip()
    if not text.startswith(OCR_PROTOCOL_PREFIX):
        return None
    try:
        payload = json.loads(text[len(OCR_PROTOCOL_PREFIX):])
    except json.JSONDecodeError as exc:
        raise _OcrWorkerError("OCR worker 协议 JSON 无效") from exc
    if not isinstance(payload, dict):
        raise _OcrWorkerError("OCR worker 协议消息不是对象")
    return payload


def _worker_message(messages: Queue, proc: subprocess.Popen, cancel_event: threading.Event | None,
                    timeout_sec: float) -> dict[str, Any]:
    deadline = time.monotonic() + max(0.05, float(timeout_sec))
    while True:
        if cancel_event is not None and cancel_event.is_set():
            raise JobCancelledError("任务已被用户中止")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise _OcrWorkerError(f"OCR worker 超时（{float(timeout_sec):g} 秒）")
        try:
            item = messages.get(timeout=min(0.1, remaining))
        except Empty:
            continue
        if item is None:
            raise _OcrWorkerError("OCR worker 异常 EOF")
        if isinstance(item, BaseException):
            raise _OcrWorkerError(f"OCR worker 输出读取失败（{type(item).__name__}）")
        payload = _decode_worker_message(item)
        if payload is not None:
            return payload


def _ocr_worker_frames(items, max_w, static_mask, ocr_threads, ocr_device, use_cls, cancel_event,
                       progress_cb, game_coexist, provider, state):
    """启动独立 worker 并逐帧产出；finally 中终止整个 Job，确认退出后再归还 GPU 槽。"""
    temp_parent = Path(resolve_data_dir()) / "temp"
    try:
        temp_parent.mkdir(parents=True, exist_ok=True)
        temp_dir = Path(tempfile.mkdtemp(prefix="hatldw_ocr_", dir=str(temp_parent)))
    except OSError:
        temp_dir = Path(tempfile.mkdtemp(prefix="hatldw_ocr_"))
    proc: subprocess.Popen | None = None
    job: int | None = None
    log_handle = None
    reader: threading.Thread | None = None
    messages: Queue = Queue()
    succeeded = False
    try:
        mask_path = ""
        if static_mask is not None:
            mask_path = str(temp_dir / "static_mask.npy")
            np.save(mask_path, static_mask)
        job_path = temp_dir / "job.json"
        job_payload = {
            "frames": [{"frame_path": str(Path(item.frame_path))} for item in items],
            "max_w": int(max_w), "static_mask_path": mask_path, "ocr_threads": int(ocr_threads),
            "ocr_device": str(ocr_device), "use_cls": bool(use_cls), "game_coexist": bool(game_coexist),
        }
        job_path.write_text(json.dumps(job_payload, ensure_ascii=True), encoding="utf-8")
        log_path = temp_dir / "worker.log"
        log_handle = log_path.open("ab", buffering=0)
        proc = subprocess.Popen(
            _worker_command(job_path), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=log_handle,
            cwd=str(Path(__file__).resolve().parent), env=_worker_env(), text=True, encoding="utf-8",
            errors="replace", bufsize=1, creationflags=_worker_creationflags(bool(game_coexist)),
        )
        job = _create_win_job(proc)

        def pump() -> None:
            try:
                if proc.stdout is not None:
                    for line in proc.stdout:
                        messages.put(line)
            except Exception as exc:
                messages.put(exc)
            finally:
                messages.put(None)

        reader = threading.Thread(target=pump, name="ocr-worker-reader", daemon=True)
        reader.start()
        hello = _worker_message(messages, proc, cancel_event, OCR_WORKER_FIRST_TIMEOUT_SEC)
        if hello.get("type") == "error":
            raise _OcrWorkerError(str(hello.get("message") or "OCR worker 启动失败"))
        if hello.get("type") != "hello":
            raise _OcrWorkerError("OCR worker 首条消息不是握手包")
        if int(hello.get("pid") or 0) != int(proc.pid):
            raise _OcrWorkerError("OCR worker 握手 PID 与实际进程不符")
        label = str(hello.get("device") or (provider[0] + " GPU" if provider else "CPU"))
        if provider and "GPU" not in label:
            label = provider[0] + " GPU"
        _emit(progress_cb, 2, 30,
              f"{OCR_BACKEND} · {label} · 倒置检测{'开' if use_cls else '关'}",
              ocr_device=label, ocr_worker_pid=int(proc.pid))
        for seq in range(len(items)):
            message = _worker_message(messages, proc, cancel_event, OCR_WORKER_FRAME_TIMEOUT_SEC)
            if message.get("type") == "error":
                raise _OcrWorkerError(str(message.get("message") or "OCR worker 帧处理失败"))
            if message.get("type") != "frame" or int(message.get("seq", -1)) != seq:
                raise _OcrWorkerError("OCR worker 帧序号不符")
            rows = message.get("entries")
            if not isinstance(rows, list):
                raise _OcrWorkerError("OCR worker 结果格式无效")
            entries: list[tuple[Any, str, float]] = []
            for row in rows:
                if isinstance(row, (list, tuple)) and len(row) >= 3:
                    entries.append((row[0], str(row[1]), float(row[2])))
            yield entries, int(message.get("h_orig") or 0), (
                int(message.get("h_cur") or 0), int(message.get("w_cur") or 0))
        succeeded = True
    except Exception:
        # 仅记录脱敏原因，不把 worker 日志原文/路径带进进度事件。
        try:
            detail = _sanitize_gpu_error_reason(sys.exc_info()[1] or _OcrWorkerError("unknown"))
            if detail:
                log.warning("OCR worker 异常：%s", detail)
        except Exception:
            pass
        raise
    finally:
        try:
            if proc is not None and succeeded:
                try:
                    proc.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    pass
            exited = _ensure_worker_exit(proc, job)
            state["exited"] = bool(exited)
            if not exited:
                log.warning("OCR worker 在 2 秒内未确认退出，保留 GPU 槽位防止重叠占用")
        finally:
            if proc is not None and proc.stdout is not None:
                try:
                    proc.stdout.close()
                except Exception:
                    pass
            if log_handle is not None:
                try:
                    log_handle.close()
                except Exception:
                    pass
            if reader is not None:
                reader.join(timeout=0.2)
            try:
                shutil.rmtree(temp_dir, ignore_errors=True)
            except Exception:
                pass


def _ocr_frames(items, max_w, static_mask, ocr_threads, ocr_device, use_cls, cancel_event, progress_cb,
                *, isolated: bool = True, game_coexist: bool = False):
    if game_coexist:
        ocr_threads = max(1, min(int(ocr_threads or 4), 2))
    def prepare(item):
        _check_cancel(cancel_event)
        img = load_image_for_ocr(Path(item.frame_path))
        if static_mask is not None:
            img = apply_corner_static_mask(img, static_mask)
        h, w = img.shape[:2]
        if w > max_w:
            img = cv2.resize(img, (max_w, max(1, round(h * max_w / w))), interpolation=cv2.INTER_AREA)
        return img, h

    def infer(source):
        img, height = source.result()
        _check_cancel(cancel_event)
        if not hasattr(local, "engine"):
            local.engine = (_gpu_engine(provider, ocr_threads, use_cls) if provider
                            else _create_rapidocr_engine(intra))
        _check_cancel(cancel_event)
        raw = local.engine(img, use_cls=use_cls)
        return raw, height, img.shape[:2]

    provider = None if ocr_device == "cpu" else _gpu_provider()
    pos = 0
    if provider and isolated:
        if not _GPU_SLOT.acquire(blocking=False):
            provider = None
        else:
            state = {"slot_held": True, "exited": False}
            stream = _ocr_worker_frames(
                items, max_w, static_mask, ocr_threads, ocr_device, use_cls, cancel_event,
                progress_cb, game_coexist, provider, state,
            )
            try:
                for index, result in enumerate(stream):
                    pos = index + 1
                    yield result
                return
            except JobCancelledError:
                raise
            except Exception as exc:
                reason = _sanitize_gpu_error_reason(exc)
                detail = f"：{reason}" if reason else ""
                _emit(
                    progress_cb, 2, 30 + pos * 28 // max(len(items), 1),
                    f"{provider[0]} GPU 推理异常（{type(exc).__name__}{detail}），"
                    f"已从第 {pos + 1} 帧平滑回退至 CPU",
                    ocr_device="CPU（GPU 回退）",
                )
                provider = None
            finally:
                try:
                    stream.close()
                finally:
                    if state.get("slot_held") and state.get("exited"):
                        _GPU_SLOT.release()
                        state["slot_held"] = False
    if provider and not _GPU_SLOT.acquire(blocking=False):
        provider = None
    while pos < len(items):
        workers, intra, label = _cpu_layout(ocr_threads, len(items) - pos)
        if provider:
            workers, label = 1, provider[0] + " GPU"
        local = threading.local()
        reader_workers = min(4, max(2, (os.cpu_count() or 4) // 2)) if provider else 2
        prefetch_window = (reader_workers + 2) if provider else (workers * 2)
        reader = ThreadPoolExecutor(max_workers=reader_workers, thread_name_prefix="ocr-prep")
        pool = ThreadPoolExecutor(workers)
        pending = deque()
        announced = False
        try:
            ahead = reader.submit(prepare, items[pos])
            while pos < len(items):
                _check_cancel(cancel_event)
                while ahead is not None and len(pending) < prefetch_window:
                    pending.append(pool.submit(infer, ahead))
                    next_pos = pos + len(pending)
                    ahead = reader.submit(prepare, items[next_pos]) if next_pos < len(items) else None
                future = pending[0]
                if cancel_event is not None:
                    while not future.done():
                        _check_cancel(cancel_event)
                        wait([future], timeout=.05)
                try:
                    result = future.result()
                except JobCancelledError:
                    raise
                except Exception as exc:
                    if not provider:
                        raise
                    reason = _sanitize_gpu_error_reason(exc)
                    detail = f"：{reason}" if reason else ""
                    _emit(
                        progress_cb, 2, 30 + pos * 28 // len(items),
                        f"{provider[0]} GPU 推理异常（{type(exc).__name__}{detail}），"
                        f"已从第 {pos + 1} 帧平滑回退至 CPU",
                        ocr_device="CPU（GPU 回退）",
                    )
                    break  # 从出错帧切换 CPU，已汇总的帧不重跑。
                _check_cancel(cancel_event)
                if not announced:
                    _emit(progress_cb, 2, 30 + pos * 28 // len(items),
                          f"{OCR_BACKEND} · {label} · 倒置检测{'开' if use_cls else '关'}", ocr_device=label)
                    announced = True
                pending.popleft()
                yield result
                pos += 1
        finally:
            reader.shutdown(wait=False, cancel_futures=True)
            pool.shutdown(wait=False, cancel_futures=True)
            if provider:
                # 取消不等待原生推理，GPU 槽位保留到最后一帧退出。
                if pending:
                    pending[0].add_done_callback(lambda _: _GPU_SLOT.release())
                else:
                    _GPU_SLOT.release()
        provider = None


def run_local_ocr(
    items: list[KeyframeItem],
    text_dedup_ratio: float = 0.88,
    ocr_threads: int = 4,
    ocr_max_width: int = 1280,
    sub_band: tuple[float, float] = HARD_SUB_BAND,
    author_name: str = "",
    remove_watermarks: bool = True,
    corner_pixel_mask: bool = True,
    dedup_rolling_subs: bool = True,
    cancel_event: threading.Event | None = None,
    progress_cb: ProgressCallback | None = None,
    ocr_device: str = "auto",
    use_cls: bool = False,
    isolate_gpu: bool = True,
    game_coexist: bool = False,
) -> list[KeyframeItem]:
    if RapidOCR is None:
        _emit(progress_cb, 2, 55, "未安装 RapidOCR，跳过本地 OCR 步骤。")
        return items

    max_w = max(640, int(ocr_max_width or 1280))
    _check_cancel(cancel_event)
    if not items:
        return items
    static_mask = (
        compute_corner_static_mask([Path(it.frame_path) for it in items])
        if (corner_pixel_mask and remove_watermarks and len(items) >= 3)
        else None
    )
    if static_mask is not None:
        _emit(progress_cb, 2, 29, f"已生成四角静态像素水印遮罩（屏蔽 {int(np.count_nonzero(static_mask))} 个采样角像素）")
    cleaned: list[KeyframeItem] = []
    last_text = ""
    total = max(len(items), 1)

    frames = _ocr_frames(
        items, max_w, static_mask, ocr_threads, ocr_device, use_cls, cancel_event, progress_cb,
        isolated=isolate_gpu, game_coexist=game_coexist,
    )
    for pos, (raw_out, h_orig, (h_cur, w_cur)) in enumerate(frames, start=1):
        item = items[pos - 1]
        entries = _parse_ocr_entries(raw_out)
        lines: list[str] = []
        boxes_detail: list[dict[str, Any]] = []
        if entries:
            ordered = sorted(entries, key=lambda r: (round(float(r[0][0][1]) / 18), float(r[0][0][0])))
            for box, text, score in ordered:
                clean_t = text.strip()
                if score >= 0.65 and clean_t and not re.fullmatch(r"[\W_]+", clean_t):
                    lines.append(clean_t)
                    xmin, ymin, xmax, ymax = _normalize_ocr_box(box, w_cur, h_cur)
                    angle_deg, aspect_ratio = _ocr_box_geometry(box, w_cur, h_cur)
                    boxes_detail.append(
                        {
                            "text": clean_t,
                            "score": round(float(score), 3),
                            "source_height": h_orig,
                            "x_min": xmin,
                            "y_min": ymin,
                            "x_max": xmax,
                            "y_max": ymax,
                            "angle_deg": angle_deg,
                            "aspect_ratio": aspect_ratio,
                        }
                    )
        merged_text = " | ".join(lines)
        item.ocr_text = merged_text
        item.ocr_boxes = len(lines)
        item.ocr_boxes_detail = boxes_detail

        pct = 30 + int((pos / total) * 28)
        _emit(progress_cb, 2, pct, f"OCR 识别第 {pos}/{total} 张 [{item.timestamp_str}]（命中 {len(lines)} 段）")

        if merged_text and last_text:
            sim = SequenceMatcher(None, last_text, merged_text).ratio()
            if sim >= text_dedup_ratio and item.diff_score < 0.22:
                continue

        if merged_text:
            last_text = merged_text
        cleaned.append(item)

    for idx, it in enumerate(cleaned, start=1):
        it.index = idx
    split_ocr_subtitle_and_screen(
        cleaned,
        sub_band=sub_band,
        author_name=author_name,
        remove_watermarks=remove_watermarks,
        dedup_rolling_subs=dedup_rolling_subs,
    )
    return cleaned


def _load_badge_font(size: int = 18) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = [
        Path(r"C:\Windows\Fonts\msyh.ttc"),
        Path(r"C:\Windows\Fonts\segoeui.ttf"),
        Path(r"C:\Windows\Fonts\arial.ttf"),
    ]
    for font_path in candidates:
        if font_path.exists():
            try:
                return ImageFont.truetype(str(font_path), size=size)
            except OSError:
                continue
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def build_contact_sheet(batch: list[KeyframeItem], cols: int = 2, tile_w: int = 640) -> bytes:
    cols = max(1, int(cols))
    # 严格限制拼图总宽 <= 1280px，显著缩短本地 9B 视觉模型单批推理耗时
    tile_w = min(int(tile_w), max(320, 1280 // cols))
    font = _load_badge_font(size=20)
    tiles: list[Image.Image] = []
    tile_h = 360
    for item in batch:
        im = Image.open(item.frame_path).convert("RGB")
        ratio = tile_w / im.width
        h = int(im.height * ratio)
        tile_h = max(tile_h, h)
        im = im.resize((tile_w, h), Image.Resampling.LANCZOS)
        draw = ImageDraw.Draw(im)
        badge = f"#{item.index} [{item.timestamp_str}]"
        bbox = draw.textbbox((0, 0), badge, font=font)
        tw = bbox[2] - bbox[0]
        th = bbox[3] - bbox[1]
        pad_x, pad_y = 10, 6
        x0, y0 = 8, 8
        draw.rounded_rectangle(
            [(x0, y0), (x0 + tw + pad_x * 2, y0 + th + pad_y * 2)],
            radius=8,
            fill=(15, 18, 24),
        )
        draw.text((x0 + pad_x - bbox[0], y0 + pad_y - bbox[1]), badge, fill=(255, 235, 120), font=font)
        tiles.append(im)

    rows = math.ceil(len(tiles) / cols)
    canvas = Image.new("RGB", (cols * tile_w, rows * tile_h), (24, 24, 28))
    for i, tile in enumerate(tiles):
        r, c = divmod(i, cols)
        canvas.paste(tile, (c * tile_w, r * tile_h))

    buf = BytesIO()
    canvas.save(buf, format="JPEG", quality=82)
    return buf.getvalue()


def build_vlm_request_payload(
    batch: list[KeyframeItem],
    b64: str,
    model: str,
    prompt_mode: str = "standard",
    no_think: bool = True,
    extract_text_and_subs: bool = False,
) -> dict[str, Any]:
    """构造视觉模型请求载荷；支持标准摘要、无障碍客观口述及关闭离线 OCR 时的结构化文字/硬字幕提取。"""
    ids_hint = ", ".join(f"#{x.index}({x.timestamp_str})" for x in batch)
    ocr_context = "\n".join(
        f"#{x.index} [{x.timestamp_str}] OCR参考: {x.ocr_text[:200] or '无明显文字'}"
        for x in batch
    )
    if prompt_mode == "accessible_ad":
        desc_style = (
            "以盲人口述影像（无障碍客观口述）风格客观描述画面主体、人物动作、"
            "空间位置变化、场景切换与关键屏幕文字（50到110字），严禁主观脑补、评价或废话寒暄"
        )
    else:
        desc_style = (
            "简洁中文画面描述（40到90字），重点说明画面主体、颜色氛围、界面或物件、人物表情动作及视觉反差"
        )

    think_prefix = "/no_think\n请直接输出最终 JSON，不要输出思考过程。\n" if no_think else ""
    if extract_text_and_subs:
        prompt = (
            f"{think_prefix}这是一张按编号拼接的视频关键帧网格图，包含格子: {ids_hint}。\n"
            "当前已关闭本地 OCR，请同时识别画面描述、画面正文文字与画面底部硬字幕。\n"
            "请严格输出 JSON 对象，键为格子编号数字字符串（如 \"1\"），值为对象：\n"
            "{\"visual_desc\": \"...\", \"screen_text\": \"画面正文/标题/PPT文字（无则空串）\", \"subtitle_text\": \"画面底部硬字幕/对话字幕（无则空串）\"}\n"
            f"其中 visual_desc 要求：{desc_style}。"
        )
    else:
        prompt = (
            f"{think_prefix}这是一张按编号拼接的视频关键帧网格图，包含格子: {ids_hint}。\n"
            "请严格输出 JSON 对象，键为格子编号数字字符串（如 \"1\"），"
            f"值为{desc_style}；不要重复照抄已有 OCR 文字，仅纠正明显漏字或误读。\n"
            f"已有本地 OCR 参考:\n{ocr_context}"
        )

    payload: dict[str, Any] = {
        "model": model,
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
                ],
            }
        ],
        "temperature": 0.2,
    }
    if no_think:
        payload["extra_body"] = {
            "enable_thinking": False,
            "chat_template_kwargs": {"enable_thinking": False},
        }
    return payload


def _apply_vlm_parsed_batch(batch: list[KeyframeItem], raw: str) -> None:
    """解析 VLM 返回的 JSON，兼容结构化 dict 与纯字符串两种格式。"""
    m = re.search(r"\{[\s\S]*\}", str(raw or ""))
    if not m:
        return
    try:
        parsed: dict[str, Any] = json.loads(m.group(0))
    except json.JSONDecodeError:
        return
    if not isinstance(parsed, dict):
        return
    for item in batch:
        val = parsed.get(str(item.index))
        if val is None:
            val = parsed.get(f"#{item.index}")
        if isinstance(val, dict):
            value = val.get("visual_desc") or val.get("desc") or val.get("description")
            desc = value.strip() if isinstance(value, str) else ""
            screen = _clean_screen(str(val.get("screen_text") or ""))
            sub = str(val.get("subtitle_text") or "").strip()
            if desc:
                item.visual_desc = desc
            if screen:
                item.screen_text = screen
            if sub:
                item.subtitle_text = sub
            if not item.ocr_text and (screen or sub):
                item.ocr_text = " | ".join(p for p in (screen, sub) if p)
        elif isinstance(val, str) and val.strip():
            item.visual_desc = val.strip()


def extract_vlm_hard_subtitles(items: list[KeyframeItem]) -> list[dict[str, Any]]:
    """当关闭离线 OCR 时，将视觉模型识别出的 subtitle_text 按相邻相似度去重汇总为 hard_subtitles。"""
    subs: list[dict[str, Any]] = []
    for item in items:
        text = str(item.subtitle_text or "").strip()
        if not text:
            continue
        if subs and SequenceMatcher(None, subs[-1]["text"], text).ratio() >= 0.85:
            subs[-1]["end_sec"] = round(float(item.timestamp_sec), 2)
            subs[-1]["end_str"] = fmt_ts(float(item.timestamp_sec))
            continue
        ts = round(float(item.timestamp_sec), 2)
        ts_str = fmt_ts(ts)
        subs.append(
            {
                "start_sec": ts,
                "end_sec": ts,
                "start_str": ts_str,
                "end_str": ts_str,
                "text": text,
                "source": "vlm_vision",
            }
        )
    return subs


class _LocalVlmTracker:
    """记录任务前本地模型快照与本次实际尝试的节点，任务结束仅卸载新增实例。"""

    def __init__(self) -> None:
        self.candidates: dict[str, dict[str, Any]] = {}
        self.pre: dict[str, dict[str, Any]] = {}
        self.attempted: set[str] = set()
        self.prepared = False

    def add_candidate(self, base_url: str, api_key: str = "", model: str = "") -> str:
        if not _is_loopback_url(base_url):
            return ""
        root = local_service_root(base_url)
        if not root:
            return ""
        candidate = self.candidates.setdefault(root, {"base_url": base_url, "api_key": api_key or "", "models": set()})
        if api_key and not candidate["api_key"]:
            candidate["api_key"] = api_key
        if model:
            candidate["models"].add(str(model))
        return root

    def prepare(self) -> None:
        if self.prepared:
            return
        self.prepared = True
        for root, candidate in self.candidates.items():
            snapshot = local_service_snapshot(candidate["base_url"], candidate["api_key"], timeout=1.5)
            self.pre[root] = snapshot
            if not snapshot.get("ok"):
                log.warning("本地视觉服务 %s 未能确认类型或读取模型快照，跳过自动卸载", root)

    def mark_attempt(self, base_url: str, api_key: str = "", model: str = "") -> None:
        root = self.add_candidate(base_url, api_key, model)
        if root:
            self.attempted.add(root)
            if not self.prepared:
                self.prepare()

    def cleanup(self) -> None:
        for root in sorted(self.attempted):
            candidate = self.candidates.get(root)
            snapshot = self.pre.get(root)
            try:
                _unload_new_local_models(snapshot, candidate)
            except Exception as exc:
                log.warning("本地视觉模型自动卸载失败（%s）：%s", root, type(exc).__name__)


def _unload_new_local_models(pre: dict[str, Any] | None, candidate: dict[str, Any] | None) -> None:
    if not pre or not candidate or not pre.get("ok"):
        return
    base_url = str(candidate.get("base_url") or "")
    api_key = str(candidate.get("api_key") or "")
    kind = str(pre.get("kind") or "unknown")
    root = str(pre.get("root") or "")
    if not root or not _is_loopback_url(base_url) or kind not in ("ollama", "lm_studio"):
        return
    post = local_service_snapshot(base_url, api_key, timeout=1.5)
    if not post.get("ok") or post.get("kind") != kind:
        log.warning("本地视觉服务 %s 任务后类型无法确认，跳过自动卸载", root)
        return
    targets = sorted(str(item) for item in (candidate.get("models") or set()) if str(item).strip())
    if not targets:
        return
    if kind == "ollama":
        pre_loaded = set(pre.get("loaded") or [])
        post_loaded = set(post.get("loaded") or [])
        version = ollama_version_diagnostic()
        if version:
            log.info("本机 Ollama 诊断版本：%s", version)
        for target in targets:
            normalized = normalize_ollama_model_name(target)
            if normalized not in post_loaded:
                log.info("Ollama 目标模型 %s 任务后未加载，无需卸载", target)
                continue
            if normalized in pre_loaded:
                log.info("Ollama 模型 %s 在任务前已预加载，保留不卸载", target)
                continue
            status, data = local_http_json(
                root + "/api/generate", "POST",
                {"model": target, "prompt": "", "keep_alive": 0}, api_key=api_key, timeout=5.0,
            )
            if not 200 <= status < 300 or not isinstance(data, dict) or data.get("done_reason") != "unload":
                log.warning("Ollama 卸载请求未确认 done_reason=unload（HTTP %s，模型 %s）", status, target)
                continue
            deadline = time.monotonic() + 5.0
            removed = False
            while time.monotonic() < deadline:
                check = local_service_snapshot(base_url, api_key, timeout=1.0)
                if (check.get("ok") and check.get("kind") == "ollama"
                        and normalized not in set(check.get("loaded") or [])):
                    removed = True
                    break
                time.sleep(0.2)
            if removed:
                log.info("已精准卸载本任务新加载的 Ollama 模型：%s", target)
            else:
                log.warning("Ollama 模型 %s 卸载后在 5 秒内仍出现在 /api/ps", target)
        return
    pre_ids = set(pre.get("instance_ids") or [])
    lower_targets = [item.casefold() for item in targets]
    for item in post.get("models") or []:
        key = str(item.get("key") or "").strip().casefold()
        target_match = any(
            key and (key == target or key.endswith("/" + target) or target.endswith("/" + key))
            for target in lower_targets
        )
        for instance_id in item.get("instance_ids") or []:
            if instance_id in pre_ids:
                continue
            instance_lower = str(instance_id).casefold()
            if not target_match and not any(target in instance_lower for target in lower_targets):
                continue
            status, _data = local_http_json(
                root + "/api/v1/models/unload", "POST", {"instance_id": instance_id},
                api_key=api_key, timeout=5.0,
            )
            if 200 <= status < 300:
                log.info("已精准卸载本任务新加载的 LM Studio 实例：%s", instance_id)
            else:
                log.warning("LM Studio 卸载实例失败（HTTP %s，实例 %s）", status, instance_id)


def _vision_pool_nodes(pool_client: Any, allow_local: bool) -> list[dict[str, Any]]:
    if pool_client is None:
        return []
    try:
        nodes = list(pool_client.available_nodes("vision", allow_local=allow_local))
    except TypeError:
        nodes = list(pool_client.available_nodes("vision"))
    if not allow_local:
        nodes = [n for n in nodes if not (
            str(n.get("provider") or "").strip().lower() == "local"
            and _is_loopback_url(str(n.get("base_url") or ""))
        )]
    return nodes


def _clean_vlm_error_code(value: Any) -> str:
    return value if isinstance(value, str) and value in VLM_ERROR_CODES else ""


def _active_vlm_error_code(pool_client: Any, allow_local: bool) -> str:
    if pool_client is None:
        return ""
    fn = getattr(pool_client, "active_cooldown_error_code", None)
    if not callable(fn):
        return ""
    try:
        try:
            value = fn("vision", allow_local=allow_local)
        except TypeError:
            try:
                value = fn("vision")
            except TypeError:
                value = fn()
    except Exception:
        return ""
    return _clean_vlm_error_code(value)


def _pool_wait_seconds(pool_client: Any, allow_local: bool) -> int | None:
    if allow_local:
        return pool_client.next_available_wait_sec("vision")
    try:
        return pool_client.next_available_wait_sec("vision", allow_local=False)
    except TypeError:
        return pool_client.next_available_wait_sec("vision")


def _extract_vlm_final_text(resp: Any) -> str:
    choices = getattr(resp, "choices", None) or []
    message = getattr(choices[0], "message", None) if choices else None
    for attr in ("reasoning_content", "reasoning"):
        if getattr(message, attr, None):
            log.warning("视觉响应仍包含思考字段 %s，已丢弃并仅解析最终答案", attr)
    content = str(getattr(message, "content", "") or "")
    stripped = re.sub(r"<think>[\s\S]*?</think>", "", content, flags=re.I).strip()
    if stripped != content.strip():
        log.warning("视觉响应仍包含 <think> 思考段，已丢弃并仅解析最终答案")
    return stripped


def describe_with_vlm(
    items: list[KeyframeItem],
    base_url: str = "",
    api_key: str = "",
    model: str = "",
    batch_size: int = 4,
    prompt_mode: str = "standard",
    no_think: bool = True,
    pool_client: Any = None,
    extract_text_and_subs: bool = False,
    cancel_event: threading.Event | None = None,
    progress_cb: ProgressCallback | None = None,
    max_vlm_batches: int = 16,
    vlm_skip_event: threading.Event | None = None,
    allow_local_vlm: bool = True,
    local_vlm_block_reason: str = "",
) -> bool:
    """视觉调用统一入口：负责本地服务快照、客户端关闭与 try/finally 精准卸载。"""
    tracker = _LocalVlmTracker()
    holder: dict[str, Any] = {"client": None, "http_client": None}
    try:
        return _describe_with_vlm_impl(
            items, base_url=base_url, api_key=api_key, model=model, batch_size=batch_size,
            prompt_mode=prompt_mode, no_think=no_think, pool_client=pool_client,
            extract_text_and_subs=extract_text_and_subs, cancel_event=cancel_event,
            progress_cb=progress_cb, max_vlm_batches=max_vlm_batches, vlm_skip_event=vlm_skip_event,
            allow_local_vlm=allow_local_vlm, local_vlm_block_reason=local_vlm_block_reason,
            tracker=tracker, client_holder=holder,
        )
    finally:
        client = holder.get("client") if isinstance(holder, dict) else None
        if client is not None:
            try:
                client.close()
            except Exception:
                pass
        http_client = holder.get("http_client") if isinstance(holder, dict) else None
        if http_client is not None:
            try:
                http_client.close()
            except Exception:
                pass
        tracker.cleanup()


def _describe_with_vlm_impl(
    items: list[KeyframeItem],
    base_url: str = "",
    api_key: str = "",
    model: str = "",
    batch_size: int = 4,
    prompt_mode: str = "standard",
    no_think: bool = True,
    pool_client: Any = None,
    extract_text_and_subs: bool = False,
    cancel_event: threading.Event | None = None,
    progress_cb: ProgressCallback | None = None,
    max_vlm_batches: int = 16,
    vlm_skip_event: threading.Event | None = None,
    allow_local_vlm: bool = True,
    local_vlm_block_reason: str = "",
    tracker: _LocalVlmTracker | None = None,
    client_holder: dict[str, Any] | None = None,
) -> bool:
    """批量识图；云端池默认最多 16 批，超容量时按全片时间轴均匀抽样首尾分镜。"""
    if pool_client is None and OpenAI is None:
        _emit(progress_cb, 3, 82, "未安装 openai SDK，跳过视觉模型描述。", vlm_error_code="")
        return False
    if not items:
        return False
    if not allow_local_vlm and pool_client is None and _is_loopback_url(base_url):
        reason = local_vlm_block_reason or "当前硬件档位禁止启用本地视觉模型。"
        _emit(progress_cb, 3, 84, f"已安全跳过本地视觉模型：{reason}",
              vlm_cooling_down=False, can_skip_vlm=False, vlm_skipped=True, vlm_error_code="")
        return False
    if tracker is None:
        tracker = _LocalVlmTracker()

    batch_size = max(1, min(9, int(batch_size)))
    try:
        max_batches = int(max_vlm_batches)
    except (TypeError, ValueError):
        max_batches = 16
    max_batches = max(4, min(40, max_batches))
    selected_items = list(items)
    if pool_client is not None:
        batch_size = min(batch_size, 4)
        budget = max_batches * batch_size
        if len(selected_items) > budget:
            idxs = sorted({int(round(i * (len(selected_items) - 1) / max(1, budget - 1))) for i in range(budget)})
            selected_items = [selected_items[i] for i in idxs]
    client = None
    if pool_client is None:
        if _is_loopback_url(base_url):
            try:
                import httpx as http_backend
            except ImportError:  # 当前 OpenAI SDK 3.76 使用同接口的 httpx2 后端。
                import httpx2 as http_backend
            http_client = http_backend.Client(trust_env=False, timeout=120.0)
            client = OpenAI(base_url=base_url, api_key=api_key, http_client=http_client, timeout=120.0)
            if client_holder is not None:
                client_holder["http_client"] = http_client
        else:
            client = OpenAI(base_url=base_url, api_key=api_key)
        if client_holder is not None:
            client_holder["client"] = client
        tracker.add_candidate(base_url, api_key, model)
    # 保留所有帧，免费池最多四帧一批，避免低清拼图和长片抽样漏帧。
    cols = 2
    interval = 2.5
    if pool_client is not None:
        nodes = _vision_pool_nodes(pool_client, allow_local_vlm)
        if not nodes:
            reason = local_vlm_block_reason if not allow_local_vlm else "没有可用视觉节点"
            _emit(progress_cb, 3, 62, f"视觉池跳过：{reason}",
                  vlm_cooling_down=False, can_skip_vlm=False, vlm_skipped=False, vlm_error_code="")
            return False
        for node in nodes:
            if (str(node.get("provider") or "").strip().lower() == "local"
                    or _is_loopback_url(str(node.get("base_url") or ""))):
                tracker.add_candidate(str(node.get("base_url") or ""),
                                      str(node.get("api_key") or ""), str(node.get("model") or ""))
        if len(nodes) == 1 and nodes[0].get("provider") != "local":
            interval = 5.0
        sample_tag = f"，全片均匀抽样 {len(selected_items)}/{len(items)} 帧，最多 {max_batches} 批" if len(selected_items) < len(items) else f"，最多 {max_batches} 批"
        _emit(progress_cb, 3, 62, f"视觉池：{len(items)} 帧，2 列，每格 640px，{batch_size} 帧/批{sample_tag}")
    tracker.prepare()
    total_batches = math.ceil(len(selected_items) / batch_size)
    mode_tag = "无障碍口述" if prompt_mode == "accessible_ad" else "标准摘要"
    if extract_text_and_subs:
        mode_tag = f"{mode_tag}+文字/硬字幕"

    def is_skipped() -> bool:
        return bool(vlm_skip_event is not None and vlm_skip_event.is_set())

    def finish_skipped() -> bool:
        _emit(progress_cb, 3, 84, "已跳过后续视觉批次，保留已完成结果",
              vlm_cooling_down=False, can_skip_vlm=False, vlm_skipped=True, vlm_error_code="")
        return True

    def wait_for_retry(seconds: float) -> bool:
        if cancel_event is None and vlm_skip_event is None:
            time.sleep(seconds)
            return False
        end_ts = time.time() + max(0.0, float(seconds))
        while time.time() < end_ts:
            _check_cancel(cancel_event)
            if is_skipped():
                return True
            remain = end_ts - time.time()
            if remain <= 0:
                break
            if cancel_event is not None:
                cancel_event.wait(min(0.1, remain))
            else:
                time.sleep(min(0.1, remain))
        _check_cancel(cancel_event)
        return is_skipped()

    for b_idx, start in enumerate(range(0, len(selected_items), batch_size), start=1):
        if is_skipped():
            return finish_skipped()
        _check_cancel(cancel_event)
        batch = selected_items[start : start + batch_size]
        progress = 62 + int((b_idx - 1) / total_batches * 20)

        def report(message: str, cooling: bool = False, error_code: str | None = None) -> None:
            details: dict[str, Any] = {"vlm_cooling_down": bool(cooling), "can_skip_vlm": True}
            if error_code is not None:
                details["vlm_error_code"] = _clean_vlm_error_code(error_code)
            _emit(progress_cb, 3, progress, f"视觉批次 {b_idx}/{total_batches} · {message}", **details)

        report(f"{mode_tag}，{len(batch)} 帧")
        pending = batch
        budget = 185
        for attempt in range(1, 4):
            if is_skipped():
                return finish_skipped()
            _check_cancel(cancel_event)
            if pool_client is not None:
                wait = _pool_wait_seconds(pool_client, allow_local_vlm)
                if wait is None or (wait and wait + 1 > budget):
                    reason = "无可用节点" if wait is None else f"剩余冷却 {wait}s 超出本批等待预算"
                    code = _active_vlm_error_code(pool_client, allow_local_vlm) if wait is not None else ""
                    report(f"{reason}，停止识图，保留已有结果", error_code=code)
                    return False
                if wait:
                    delay = wait + 1
                    budget -= delay
                    report(f"全池冷却，可取消等待 {delay}s 后继续本批", cooling=True,
                           error_code=_active_vlm_error_code(pool_client, allow_local_vlm))
                    if wait_for_retry(delay):
                        return finish_skipped()
                    report("冷却结束，继续本批")
            sheet_bytes = build_contact_sheet(pending, cols=cols, tile_w=640)
            payload = build_vlm_request_payload(
                pending, base64.b64encode(sheet_bytes).decode("ascii"), model or "vision",
                prompt_mode=prompt_mode, no_think=no_think, extract_text_and_subs=extract_text_and_subs,
            )
            if pool_client is None:
                break
            if attempt > 1:
                report(f"重试 {attempt - 1}/2，尚缺 {len(pending)} 帧")
            try:
                allow_kwargs = {"allow_local": False} if not allow_local_vlm else {}
                raw, note = pool_client.chat_completion(
                    messages=payload["messages"], capability="vision",
                    thinking_override=("off" if no_think else "on"), temperature=0.2,
                    timeout=60.0, min_interval_sec=interval, max_429_retries=0,
                    cancel_event=cancel_event,
                    on_node_attempt=lambda node: tracker.mark_attempt(
                        str(node.get("base_url") or ""), str(node.get("api_key") or ""),
                        str(node.get("model") or "")),
                    **allow_kwargs,
                )
            except InterruptedError:
                _check_cancel(cancel_event)
                raise
            _check_cancel(cancel_event)
            if raw:
                _apply_vlm_parsed_batch(pending, raw)
                pending = [f for f in pending if not f.visual_desc.strip()]
                if not pending:
                    report(f"成功 {len(batch)}/{len(batch)} 帧", error_code="")
                    break
                report(f"缺少有效描述 {len(pending)} 帧，检查 JSON 与帧编号")
            else:
                errors = re.findall(r"HTTP [0-9]{3}|冷却中|(?:连接超时/异常|调用异常)（[A-Za-z]+）", note or "")
                report("、".join(errors) or "返回空内容",
                       error_code=_active_vlm_error_code(pool_client, allow_local_vlm))
            if is_skipped():
                return finish_skipped()
        if pool_client is not None:
            if is_skipped():
                return finish_skipped()
            if pending:
                report(f"重试上限，本批成功 {len(batch) - len(pending)}/{len(batch)} 帧",
                       error_code=_active_vlm_error_code(pool_client, allow_local_vlm))
                if _pool_wait_seconds(pool_client, allow_local_vlm) != 0:
                    report("节点持续不可用，停止识图，保留已完成批次",
                           error_code=_active_vlm_error_code(pool_client, allow_local_vlm))
                    return False
            continue

        assert client is not None
        local_direct = _is_loopback_url(base_url)
        call_payload = dict(payload)
        if local_direct and no_think and local_service_kind(base_url, api_key, timeout=1.0) == "ollama":
            extra_body = dict(call_payload.get("extra_body") or {})
            extra_body["reasoning_effort"] = "none"
            call_payload["extra_body"] = extra_body
            log.info("直连 Ollama 视觉请求关闭思考：extra_body.reasoning_effort=none")
        call_extra = {"timeout": 120.0} if local_direct else {}
        tracker.mark_attempt(base_url, api_key, model or "vision")
        try:
            resp = client.chat.completions.create(**call_payload, **call_extra)
        except Exception as exc:
            err_msg = str(exc).lower()
            status_code = getattr(exc, "status_code", None)
            if "extra_body" in call_payload and (status_code in (400, 422) or any(
                    k in err_msg for k in ("extra_body", "enable_thinking", "chat_template_kwargs",
                                           "unknown", "unrecognized", "400", "422"))):
                log.warning("直连视觉节点不支持 extra_body 思考控制（HTTP %s），已剥离并重试", status_code or "unknown")
                fallback_payload = {k: v for k, v in call_payload.items() if k != "extra_body"}
                resp = client.chat.completions.create(**fallback_payload, **call_extra)
            else:
                raise
        raw = _extract_vlm_final_text(resp)
        _apply_vlm_parsed_batch(batch, raw)
    return False


def normalize_video_url(raw: str) -> str:
    """标准化 B 站 BV 号、短链或常见视频链接，并仅放行 http/https 公开地址。"""
    text = str(raw or "").strip()
    if not text:
        raise ValueError("视频链接不能为空")
    if not _BV_RE.fullmatch(text):
        # 分享文本中的链接优先，保留分 P 等查询参数。
        link = re.search(r"https?://[^\s<>「」【】]+", text, re.I)
        if link:
            text = link[0].rstrip("。，；：！？、.,;!?)）】]\"'")
        elif match := re.search(r"(?<![A-Za-z0-9])BV[A-Za-z0-9]{10}(?![A-Za-z0-9])", text, re.I):
            if not any(text.lower().startswith(h) for h in _BARE_HOSTS):
                text = match[0]
    if _BV_RE.fullmatch(text):
        return "https://www.bilibili.com/video/BV" + text[2:]
    if "://" not in text and any(text.lower().startswith(h) for h in _BARE_HOSTS):
        text = "https://" + text
    parsed = urlparse(text)
    if (parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username is not None
            or "\\" in parsed.netloc or any(c.isspace() for c in text)):
        raise ValueError("不支持的视频链接格式")
    return text


def _pick_best_subtitle(dl_dir: Path) -> Path | None:
    candidates = [p for p in dl_dir.iterdir() if p.is_file() and p.suffix.lower() in (".srt", ".vtt")]
    if not candidates:
        return None

    def rank(p: Path) -> tuple[int, int, int]:
        low = p.name.lower()
        is_ai = 1 if is_ai_subtitle_path(p) else 0
        for idx, tag in enumerate(_SUB_LANG_PRIORITY):
            if f".{tag}." in low or f".{tag}-" in low or f".{tag}_" in low:
                return (is_ai, idx, 0 if p.suffix.lower() == ".srt" else 1)
        return (is_ai, len(_SUB_LANG_PRIORITY), 0 if p.suffix.lower() == ".srt" else 1)

    candidates.sort(key=rank)
    return candidates[0]


def _pick_downloaded_video(dl_dir: Path) -> Path | None:
    exts = (".mp4", ".mkv", ".webm", ".mov", ".flv")
    candidates = [p for p in dl_dir.iterdir() if p.is_file() and p.suffix.lower() in exts]
    if not candidates:
        return None
    candidates.sort(key=lambda p: p.stat().st_size, reverse=True)
    return candidates[0]


def _is_cookie_db_error(exc: Exception) -> bool:
    """识别 Windows Chrome/Edge Cookie 数据库锁占、无法复制或 DPAPI/App-Bound 解密失败。"""
    msg = str(exc).lower()
    markers = (
        "could not copy",
        "cookie database",
        "cookiesfrombrowser",
        "dpapi",
        "app-bound",
        "failed to decrypt",
        "decrypt chrome",
        "decrypt edge",
    )
    if any(m in msg for m in markers):
        return True
    return "cookie" in msg and ("locked" in msg or "permission denied" in msg or "being used" in msg)


# B 站多 CDN 换源与多线程 Range 下载策略借鉴 MIT 开源项目 MrTangLuyao/Bilibili-thread-ripper。
BILI_CDN_POOLS: dict[str, list[str]] = {
    "overseas": [
        "upos-sz-mirrorcosov.bilivideo.com",
        "upos-sz-mirroraliov.bilivideo.com",
        "cn-hk-eq-01-01.bilivideo.com",
        "cn-hk-eq-01-03.bilivideo.com",
    ],
    "cn": [
        "upos-sz-mirrorali.bilivideo.com",
        "upos-sz-mirrorhw.bilivideo.com",
        "upos-sz-mirrorbos.bilivideo.com",
        "upos-sz-mirrorcos.bilivideo.com",
        "upos-sz-mirror08c.bilivideo.com",
        "upos-sz-mirrorbd.bilivideo.com",
    ],
}
_BILI_SLOW_HOSTS = ("mcdn.", "szbdyd.com", "mountaintoys.cn")
_DESKTOP_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"


def is_bilibili_url(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return any(host == d or host.endswith("." + d) for d in ("bilibili.com", "b23.tv", "bilivideo.com"))


def is_slow_mcdn_url(url: str) -> bool:
    """过滤 MCDN / P2P 慢节点。"""
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    path = (parsed.path or "").lower()
    query = (parsed.query or "").lower()
    if any(m in host for m in _BILI_SLOW_HOSTS):
        return True
    if "/v1/resource/" in path or "os=mcdn" in query:
        return True
    return False


def build_bili_cdn_candidates(raw_urls: list[str], cdn_mode: str = "overseas") -> list[str]:
    """剔除慢节点并将普通直链换源至选定 CDN 池，保留原链/akamaized 兜底。"""
    clean_raw = [u for u in raw_urls if u and not is_slow_mcdn_url(u)]
    pool = BILI_CDN_POOLS.get(cdn_mode, BILI_CDN_POOLS["overseas"])
    seen: set[str] = set()
    ordered: list[str] = []

    def _push(u: str) -> None:
        if u and u not in seen:
            seen.add(u)
            ordered.append(u)

    for src in clean_raw:
        parsed = urlparse(src)
        host = (parsed.hostname or "").lower()
        if "akamaized" not in host and host.endswith("bilivideo.com"):
            for mirror_host in pool:
                _push(urlunparse(parsed._replace(netloc=mirror_host)))
    for src in clean_raw:
        _push(src)
    # 若全部被判定为慢节点，仍保留原地址做最后兜底
    if not ordered:
        for src in raw_urls:
            _push(src)
    return ordered


def _parse_content_range_total(header_val: str | None) -> int | None:
    if not header_val:
        return None
    m = re.search(r"bytes\s+\d+-\d+/(\d+)", header_val, re.I)
    return int(m.group(1)) if m else None


def download_range_multithreaded(
    candidate_urls: list[str],
    dst_path: Path,
    threads: int = 8,
    chunk_size: int = 1024 * 1024,
    headers: dict[str, str] | None = None,
    progress_cb: ProgressCallback | None = None,
    timeout: float = 12.0,
    cancel_event: threading.Event | None = None,
) -> dict[str, Any]:
    """纯标准库 HTTP Byte Range 多线程并发下载；连续 2 次 0 字节失败自动拉黑节点。"""
    if not candidate_urls:
        raise RuntimeError("无可用直链候选节点")
    threads = max(1, min(16, int(threads)))
    chunk_size = max(256 * 1024, int(chunk_size))
    req_headers = {"User-Agent": _DESKTOP_UA, "Referer": "https://www.bilibili.com/"}
    if headers:
        for k, v in headers.items():
            # 严禁夹带未授权 Cookie
            if k.lower() != "cookie":
                req_headers[k] = v

    t0 = time.perf_counter()
    fail_lock = threading.Lock()
    zero_byte_fails: dict[str, int] = {}
    blacklisted: set[str] = set()

    def _host_key(u: str) -> str:
        return (urlparse(u).netloc or u).lower()

    def _record_zero_fail(u: str) -> None:
        hk = _host_key(u)
        with fail_lock:
            cnt = zero_byte_fails.get(hk, 0) + 1
            zero_byte_fails[hk] = cnt
            if cnt >= 2:
                blacklisted.add(hk)

    def _healthy_urls() -> list[str]:
        with fail_lock:
            return [u for u in candidate_urls if _host_key(u) not in blacklisted]

    # 1. 探测 Range 206 与总长度
    total_size: int | None = None
    for cand in candidate_urls:
        _check_cancel(cancel_event)
        if _host_key(cand) in blacklisted:
            continue
        probe_h = {**req_headers, "Range": "bytes=0-0"}
        try:
            req = Request(cand, headers=probe_h, method="GET")
            with urlopen(req, timeout=timeout) as resp:
                status = getattr(resp, "status", resp.getcode())
                sample = resp.read(1)
                if status != 206:
                    raise RuntimeError(f"节点不支持 HTTP 206（状态码 {status}）")
                if not sample:
                    _record_zero_fail(cand)
                    continue
                total = _parse_content_range_total(resp.headers.get("Content-Range"))
                if total and total > 0:
                    total_size = total
                    break
        except Exception as exc:
            if "不支持 HTTP 206" in str(exc):
                continue
            _record_zero_fail(cand)
            continue

    _check_cancel(cancel_event)
    if not total_size:
        raise RuntimeError("所有候选节点均不支持 HTTP 206 Range 或返回空数据")

    ranges: list[tuple[int, int, int]] = []
    pos = 0
    idx = 0
    while pos < total_size:
        end = min(total_size - 1, pos + chunk_size - 1)
        ranges.append((idx, pos, end))
        pos = end + 1
        idx += 1

    done_lock = threading.Lock()
    done_bytes = {"val": 0}
    last_emit = {"pct": -1}

    def _fetch_chunk(item: tuple[int, int, int]) -> tuple[int, bytes]:
        c_idx, start, end = item
        expected = end - start + 1
        for round_no in range(2):
            pool = _healthy_urls()
            if not pool:
                raise RuntimeError("全部 CDN 节点均被拉黑，终止分片下载")
            # 不同分片错峰分配节点实现多节点并发
            rotated = pool[(c_idx + round_no) % len(pool):] + pool[:(c_idx + round_no) % len(pool)]
            for cand in rotated:
                _check_cancel(cancel_event)
                hk = _host_key(cand)
                with fail_lock:
                    if hk in blacklisted:
                        continue
                try:
                    req = Request(cand, headers={**req_headers, "Range": f"bytes={start}-{end}"}, method="GET")
                    with urlopen(req, timeout=timeout) as resp:
                        status = getattr(resp, "status", resp.getcode())
                        if status != 206:
                            raise RuntimeError(f"非 206 响应: {status}")
                        if resp.headers.get("Content-Range", "").lower() != f"bytes {start}-{end}/{total_size}":
                            raise RuntimeError("分片区间与请求不匹配")
                        data = resp.read(expected + 1)
                        _check_cancel(cancel_event)
                        if len(data) == 0:
                            _record_zero_fail(cand)
                            continue
                        if len(data) != expected:
                            raise RuntimeError(f"分片长度不符: {len(data)} != {expected}")
                        with fail_lock:
                            zero_byte_fails[hk] = 0
                        with done_lock:
                            done_bytes["val"] += len(data)
                            pct = int(round((done_bytes["val"] / total_size) * 100))
                            if progress_cb and pct != last_emit["pct"] and (pct % 10 == 0 or pct in (1, 100)):
                                last_emit["pct"] = pct
                                elapsed_now = max(0.05, time.perf_counter() - t0)
                                mbps = (done_bytes["val"] / 1024 / 1024) / elapsed_now
                                _emit(
                                    progress_cb,
                                    0,
                                    3 + int((pct / 100.0) * 16),
                                    f"[0/4] 多线程直下 {pct}%（{mbps:.2f} MB/s，{threads} 线程）",
                                )
                        return c_idx, data
                except JobCancelledError:
                    raise
                except Exception:
                    continue
        raise RuntimeError(f"分片 #{c_idx} ({start}-{end}) 全部节点重试失败")

    # 一批至多两倍线程数，按偏移落盘，不在内存里拼整段视频。
    dst_path.parent.mkdir(parents=True, exist_ok=True)
    part = NamedTemporaryFile(dir=dst_path.parent, suffix=".part", delete=False)
    tmp = Path(part.name)
    try:
        with part, ThreadPoolExecutor(max_workers=threads) as pool:
            step = 2 * threads
            for first in range(0, len(ranges), step):
                _check_cancel(cancel_event)
                futures = [pool.submit(_fetch_chunk, rg) for rg in ranges[first:first + step]]
                try:
                    for fut in as_completed(futures):
                        _check_cancel(cancel_event)
                        index, payload = fut.result()
                        part.seek(ranges[index][1])
                        part.write(payload)
                finally:
                    for fut in futures:
                        fut.cancel()
        _check_cancel(cancel_event)
        tmp.replace(dst_path)
    finally:
        tmp.unlink(missing_ok=True)

    elapsed = max(0.001, time.perf_counter() - t0)
    speed_mbps = (total_size / 1024 / 1024) / elapsed
    return {
        "bytes": total_size,
        "elapsed_sec": elapsed,
        "speed_mbps": speed_mbps,
        "blacklisted_nodes": sorted(blacklisted),
        "threads": threads,
    }


def _select_bili_video_format(info: dict[str, Any], quality: str) -> dict[str, Any] | None:
    """从 yt-dlp 元信息挑选纯视频流（免音轨与合流），按清晰度上限就近匹配。"""
    cap_h = {"480p": 480, "720p": 720, "1080p": 1080}.get(quality, 99999)
    fmts = info.get("formats") or []
    video_only = [
        f for f in fmts
        if f.get("url") and f.get("vcodec") not in (None, "none") and (f.get("acodec") in (None, "none"))
    ]
    pool = video_only or [f for f in fmts if f.get("url") and f.get("vcodec") not in (None, "none")]
    if not pool:
        return None
    within = [f for f in pool if (f.get("height") or 0) <= cap_h]
    chosen_pool = within or pool
    chosen_pool.sort(
        key=lambda f: (
            int(f.get("height") or 0),
            1 if (f.get("ext") or "").lower() == "mp4" else 0,
            float(f.get("tbr") or 0.0),
        ),
        reverse=True,
    )
    return chosen_pool[0]


def download_video_with_ytdlp(
    url: str,
    out_dir: Path,
    quality: str = "720p",
    browser_cookies: str = "none",
    cookies_file: str = "",
    bili_cdn: str = "overseas",
    bili_threads: int = 8,
    cancel_event: threading.Event | None = None,
    progress_cb: ProgressCallback | None = None,
) -> dict[str, Any]:
    """拉取公开视频与可选字幕：B 站优先多 CDN 多线程纯视频流直下，其余或异常自动回退原生 yt-dlp。"""
    if yt_dlp is None:
        raise RuntimeError("未安装 yt-dlp，请先在独立虚拟环境中安装 yt-dlp")
    _check_cancel(cancel_event)

    t0 = time.perf_counter()
    clean_url = normalize_video_url(url)
    fmt = _QUALITY_FORMATS.get(quality, _QUALITY_FORMATS["720p"])
    dl_dir = out_dir / "_dl_tmp"
    dl_dir.mkdir(parents=True, exist_ok=True)
    ffmpeg_bin = shutil.which("ffmpeg")
    cookie_file_clean = str(cookies_file or "").strip()
    has_cookie_file = bool(cookie_file_clean and Path(cookie_file_clean).expanduser().is_file())
    has_browser_cookie = browser_cookies in _SUPPORTED_BROWSERS and not has_cookie_file
    has_auth = has_cookie_file or has_browser_cookie
    last_pct = {"val": -1}
    downgrade_msg = "浏览器正在运行导致 Cookie 库被锁定，已自动切换为无登录态继续抓取，并按需回落至游客最高可用清晰度"

    def _hook(d: dict[str, Any]) -> None:
        _check_cancel(cancel_event)
        status = d.get("status")
        if status == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
            done = d.get("downloaded_bytes") or 0
            ratio = (done / total) if total > 0 else 0.0
            dl_pct = int(round(ratio * 100))
            if dl_pct != last_pct["val"] and (dl_pct % 5 == 0 or dl_pct in (1, 100)):
                last_pct["val"] = dl_pct
                speed = d.get("speed")
                speed_txt = f" {speed / 1024 / 1024:.2f} MB/s" if speed else ""
                _emit(progress_cb, 0, 2 + int(ratio * 16), f"[0/4] 下载视频 {dl_pct}%{speed_txt}")
        elif status == "finished":
            _emit(progress_cb, 0, 19, "[0/4] 媒体流下载完成，正在收尾封装...")

    def _build_opts(with_subs: bool, use_auth: bool, skip_download: bool = False) -> dict[str, Any]:
        opts: dict[str, Any] = {
            "format": fmt,
            "outtmpl": str(dl_dir / "source.%(ext)s"),
            "noplaylist": True,
            "quiet": True,
            "no_warnings": True,
            "noprogress": True,
            "progress_hooks": [_hook],
            "merge_output_format": "mp4",
            "ignoreerrors": False,
            "skip_download": skip_download,
        }
        if ffmpeg_bin:
            opts["ffmpeg_location"] = str(Path(ffmpeg_bin).parent)
        # 字幕不再随视频一起按通配符抓取，统一由 _download_selected_subtitle_tracks 逐条确切键隔离下载。
        if use_auth:
            if has_cookie_file:
                opts["cookiefile"] = str(Path(cookie_file_clean).expanduser())
            elif browser_cookies in _SUPPORTED_BROWSERS:
                opts["cookiesfrombrowser"] = (browser_cookies,)
        return opts

    def _extract_once(with_subs: bool, use_auth: bool, skip_download: bool = False) -> dict[str, Any] | None:
        _check_cancel(cancel_event)
        with yt_dlp.YoutubeDL(_build_opts(with_subs=with_subs, use_auth=use_auth, skip_download=skip_download)) as ydl:
            result = ydl.extract_info(clean_url, download=not skip_download)
            _check_cancel(cancel_event)
            return result

    info: dict[str, Any] | None = None
    video_path: Path | None = None
    fast_label = ""
    effective_auth = has_auth

    # B 站优先走多 CDN 换源 + 多线程纯视频流直下（免音轨下载与 FFmpeg 合流）
    if is_bilibili_url(clean_url) and bili_cdn in ("overseas", "cn"):
        mode_name = "海外" if bili_cdn == "overseas" else "大陆"
        _emit(progress_cb, 0, 2, f"[0/4] 正在解析 B 站纯视频流直链（{mode_name}节点 / {quality}）...")
        try:
            try:
                info = _extract_once(with_subs=False, use_auth=effective_auth, skip_download=True)
            except Exception as exc:
                if has_browser_cookie and _is_cookie_db_error(exc):
                    _emit(progress_cb, 0, 3, f"[0/4] {downgrade_msg}")
                    effective_auth = False
                    info = _extract_once(with_subs=False, use_auth=False, skip_download=True)
                else:
                    raise

            chosen = _select_bili_video_format(info or {}, quality) if info else None
            if not chosen:
                raise RuntimeError("未找到可用的纯视频流地址")
            raw_urls = [str(chosen["url"])]
            for extra in chosen.get("backup_url") or []:
                if isinstance(extra, str):
                    raw_urls.append(extra)
            cands = build_bili_cdn_candidates(raw_urls, cdn_mode=bili_cdn)
            dst_ext = chosen.get("ext") or "mp4"
            dst_video = dl_dir / f"source.{dst_ext}"
            dl_stat = download_range_multithreaded(
                cands,
                dst_video,
                threads=bili_threads,
                cancel_event=cancel_event,
                headers={"Referer": "https://www.bilibili.com/"},
                progress_cb=progress_cb,
            )
            video_path = dst_video
            fast_label = f"B 站{mode_name} {dl_stat['threads']} 线程，约 {dl_stat['speed_mbps']:.1f} MB/s"
        except Exception as fast_exc:
            _check_cancel(cancel_event)
            _emit(progress_cb, 0, 4, f"[0/4] B 站多线程加速未命中（{type(fast_exc).__name__}），无缝回退原生 yt-dlp...")
            video_path = None

    # 原生 yt-dlp 兜底路径（非 B 站、选原生或快速路径回退）：只下视频，字幕随后按确切键逐条隔离下载
    if video_path is None:
        _emit(progress_cb, 0, 2, f"[0/4] 正在通过原生 yt-dlp 解析链接（清晰度 {quality}）...")
        try:
            info = _extract_once(with_subs=False, use_auth=effective_auth)
        except Exception as exc:
            if has_browser_cookie and effective_auth and _is_cookie_db_error(exc):
                _emit(progress_cb, 0, 4, f"[0/4] {downgrade_msg}")
                effective_auth = False
                info = _extract_once(with_subs=False, use_auth=False)
            else:
                raise
        video_path = _pick_downloaded_video(dl_dir)
        if video_path is None:
            raise RuntimeError("yt-dlp 未产出可用视频文件")
        fast_label = "原生 yt-dlp"

    _check_cancel(cancel_event)
    subtitle_tracks = _download_selected_subtitle_tracks(
        clean_url, info or {}, dl_dir,
        cookie_file=cookie_file_clean if (effective_auth and has_cookie_file) else "",
        browser_cookies=browser_cookies if (effective_auth and has_browser_cookie) else "none",
    )
    sub_path = subtitle_tracks.get("sub_path")
    stage0_sec = round(time.perf_counter() - t0, 2)
    sub_hint = f"命中字幕 {sub_path.name}" if sub_path is not None else "无公开字幕，已平滑跳过"
    _emit(progress_cb, 0, 20, f"[0/4] 完成，耗时 {stage0_sec:.1f}s（{fast_label}｜{sub_hint}）")

    title = str((info or {}).get("title") or video_path.stem).strip()
    uploader = str((info or {}).get("uploader") or (info or {}).get("channel") or "").strip()
    duration_sec = (info or {}).get("duration")
    width = (info or {}).get("width")
    height = (info or {}).get("height")
    resolution = f"{width}x{height}" if width and height else str((info or {}).get("resolution") or quality)

    raw_aid = (info or {}).get("aid") or (info or {}).get("id")
    aid_val = int(raw_aid) if isinstance(raw_aid, int) or (isinstance(raw_aid, str) and raw_aid.isdigit()) else None

    tracks_map = subtitle_tracks.get("tracks") or {}
    zh_track = tracks_map.get("zh") or {}
    en_track = tracks_map.get("en") or {}
    main_track = zh_track if zh_track.get("path") is not None else en_track
    soft_main_out = _load_track_dicts(main_track.get("path"), str(main_track.get("origin") or ""),
                                      str(main_track.get("lang") or ""))
    soft_en_out = _load_track_dicts(en_track.get("path"), str(en_track.get("origin") or ""),
                                    str(en_track.get("lang") or ""))
    return {
        "video_path": video_path,
        "sub_path": sub_path,
        "sub_path_en": subtitle_tracks.get("sub_path_en"),
        "soft_subtitles": soft_main_out,
        "soft_subtitles_en": soft_en_out,
        "soft_tracks": tracks_map,
        "soft_meta": subtitle_tracks.get("soft_meta") or {},
        "audio_is_en": subtitle_tracks.get("audio_is_en"),
        "audio_lang": subtitle_tracks.get("audio_lang") or "",
        "dl_dir": dl_dir,
        "stage0_sec": stage0_sec,
        "aid": aid_val,
        "source_meta": {
            "title": title,
            "uploader": uploader,
            "author": uploader,
            "url": clean_url,
            "duration_sec": float(duration_sec) if duration_sec else None,
            "resolution": resolution,
        },
    }


_MIXIN_KEY_ENC_TAB = [
    46, 47, 18, 2, 53, 8, 23, 32, 15, 50, 10, 31, 58, 3, 45, 35,
    27, 43, 5, 49, 33, 9, 42, 19, 29, 28, 14, 39, 12, 38, 41, 13,
    37, 48, 7, 16, 24, 55, 40, 61, 26, 17, 0, 1, 60, 51, 30, 4,
    22, 25, 54, 21, 56, 59, 6, 63, 57, 62, 11, 36, 20, 34, 44, 52,
]
_BILI_RISK_CODES = {
    -401: "需要登录态认证（-401）",
    -412: "触发请求前置拦截（-412）",
    -352: "触发风控校验（-352）",
    12002: "评论区已关闭（12002）",
}


def _extract_bvid(url: str) -> str:
    m = re.search(r"(BV[0-9A-Za-z]{10})", url, re.I)
    return m.group(1) if m else ""


MAX_COOKIE_FILE_BYTES = 5 * 1024 * 1024  # 5 MiB
_COOKIE_SCAN_SKIP_DIRS = {".venv", ".git", ".secrets", "runs", "__pycache__", "node_modules"}


def chrome_cookies_to_netscape(cookies: list[dict[str, Any]]) -> str:
    """将 Chrome MV3 chrome.cookies.getAll() JSON 数组转为标准 Netscape cookies.txt 文本（严禁打印原文）。"""
    if not isinstance(cookies, list) or not cookies:
        raise ValueError("cookies 必须为非空数组")
    lines = ["# Netscape HTTP Cookie File", ""]
    count = 0
    for raw in cookies:
        if not isinstance(raw, dict):
            continue
        domain = re.sub(r"[\r\n\t]+", "", str(raw.get("domain") or "")).strip()
        name = re.sub(r"[\r\n\t]+", "", str(raw.get("name") or "")).strip()
        value = re.sub(r"[\r\n\t]+", "", str(raw.get("value") or ""))
        if not domain or not name:
            continue
        path = re.sub(r"[\r\n\t]+", "", str(raw.get("path") or "/")).strip() or "/"
        include_sub = "FALSE" if raw.get("hostOnly") is True else ("TRUE" if domain.startswith(".") else "FALSE")
        secure = "TRUE" if raw.get("secure") else "FALSE"
        exp_raw = raw.get("expirationDate")
        try:
            expires = max(0, int(round(float(exp_raw)))) if exp_raw is not None else 0
        except (TypeError, ValueError):
            expires = 0
        lines.append(f"{domain}\t{include_sub}\t{path}\t{secure}\t{expires}\t{name}\t{value}")
        count += 1
    if count == 0:
        raise ValueError("cookies 数组中未包含有效条目")
    return "\n".join(lines) + "\n"


def inspect_netscape_cookie_file(path: Path) -> dict[str, Any]:
    """校验合法 Netscape cookies.txt 并返回脱敏状态（严禁返回或打印 Cookie 明文值）。"""
    result: dict[str, Any] = {
        "valid_netscape": False,
        "has_bilibili": False,
        "has_sessdata": False,
        "sessdata_valid": False,
        "size": 0,
        "error": "",
    }
    try:
        st = path.stat()
    except OSError:
        result["error"] = "文件不可读"
        return result
    if not path.is_file() or st.st_size <= 0 or st.st_size > MAX_COOKIE_FILE_BYTES:
        result["error"] = "文件为空或超过 5 MB 限制"
        return result
    result["size"] = int(st.st_size)

    try:
        jar = MozillaCookieJar(str(path))
        jar.load(ignore_discard=True, ignore_expires=True)
    except Exception:
        result["error"] = "非有效 Netscape cookies.txt 格式"
        return result

    now_ts = time.time()
    cookies_list = list(jar)
    if not cookies_list:
        result["error"] = "文件中未包含有效 Cookie 条目"
        return result

    result["valid_netscape"] = True
    for c in cookies_list:
        domain = (c.domain or "").lower()
        if "bilibili.com" in domain:
            result["has_bilibili"] = True
            if c.name == "SESSDATA" and bool(c.value):
                result["has_sessdata"] = True
                if c.expires is None or c.expires == 0 or c.expires > now_ts:
                    result["sessdata_valid"] = True
    return result


def scan_local_cookie_files(
    project_dir: Path,
    roots: list[tuple[str, Path]] | None = None,
) -> list[dict[str, Any]]:
    """仅扫描 4 个透明白名单目录（当前层 + 1 层），按有效 SESSDATA 优先及修改时间降序返回脱敏摘要。"""
    if roots is None:
        home = Path.home()
        roots = [
            ("项目目录", project_dir),
            ("下载目录", home / "Downloads"),
            ("桌面", home / "Desktop"),
            ("文档", home / "Documents"),
        ]

    seen: set[str] = set()
    found: list[dict[str, Any]] = []

    def _check_file(fp: Path, dir_label: str) -> None:
        try:
            if fp.is_symlink() or not fp.is_file():
                return
            name_low = fp.name.lower()
            if "cookie" not in name_low or fp.suffix.lower() != ".txt":
                return
            resolved = str(fp.resolve())
            if resolved in seen:
                return
            seen.add(resolved)
            st = fp.stat()
            if st.st_size <= 0 or st.st_size > MAX_COOKIE_FILE_BYTES:
                return
            info = inspect_netscape_cookie_file(fp)
            if not info["valid_netscape"]:
                return
            found.append(
                {
                    "filename": fp.name,
                    "path": resolved,
                    "dir_label": dir_label,
                    "mtime": float(st.st_mtime),
                    "mtime_str": time.strftime("%Y-%m-%d %H:%M", time.localtime(st.st_mtime)),
                    "size": int(st.st_size),
                    "has_bilibili": bool(info["has_bilibili"]),
                    "has_sessdata": bool(info["has_sessdata"]),
                    "sessdata_valid": bool(info["sessdata_valid"]),
                }
            )
        except OSError:
            return

    for label, root in roots:
        if not root or not root.exists() or not root.is_dir():
            continue
        try:
            entries = list(root.iterdir())
        except OSError:
            continue
        for entry in entries:
            try:
                if entry.is_symlink():
                    continue
                if entry.is_file():
                    _check_file(entry, label)
                elif entry.is_dir() and entry.name.lower() not in _COOKIE_SCAN_SKIP_DIRS:
                    sub_label = f"{label}/{entry.name}"
                    try:
                        for sub_entry in entry.iterdir():
                            if not sub_entry.is_symlink() and sub_entry.is_file():
                                _check_file(sub_entry, sub_label)
                    except OSError:
                        continue
            except OSError:
                continue

    found.sort(
        key=lambda x: (
            1 if x["sessdata_valid"] else 0,
            1 if x["has_sessdata"] else 0,
            1 if x["has_bilibili"] else 0,
            float(x["mtime"]),
        ),
        reverse=True,
    )
    return found


def _load_netscape_cookie_header(cookies_file: str) -> tuple[str, bool]:
    """仅在用户显式提供 Netscape cookies.txt 时读取 bilibili 域 Cookie，严禁打印原文。"""
    raw_path = str(cookies_file or "").strip()
    if not raw_path:
        return "", False
    p = Path(raw_path).expanduser()
    if not p.is_file():
        return "", False
    try:
        jar = MozillaCookieJar(str(p))
        jar.load(ignore_discard=True, ignore_expires=True)
        pairs: list[str] = []
        has_sessdata = False
        for c in jar:
            if "bilibili.com" in (c.domain or ""):
                pairs.append(f"{c.name}={c.value}")
                if c.name == "SESSDATA" and bool(c.value):
                    has_sessdata = True
        return "; ".join(pairs), has_sessdata
    except Exception:
        return "", False


def _load_browser_cookie_header(browser_cookies: str) -> tuple[str, bool, str]:
    """按需调用 yt_dlp 在内存中提取指定浏览器 bilibili.com 域 Cookie（不落盘、不打印原文）。"""
    bname = str(browser_cookies or "none").strip().lower()
    if bname not in _SUPPORTED_BROWSERS or yt_dlp is None:
        return "", False, ""
    try:
        from yt_dlp.cookies import extract_cookies_from_browser

        jar = extract_cookies_from_browser(bname)
        pairs: list[str] = []
        has_sessdata = False
        for c in jar:
            if "bilibili.com" in (getattr(c, "domain", "") or ""):
                pairs.append(f"{c.name}={c.value}")
                if c.name == "SESSDATA" and bool(c.value):
                    has_sessdata = True
        if not pairs:
            return "", False, f"未在 {bname} 中找到 bilibili.com 登录 Cookie，评论已使用游客态"
        return "; ".join(pairs), has_sessdata, ""
    except Exception as exc:
        if _is_cookie_db_error(exc):
            return "", False, f"{bname} Cookie 库被锁定，评论已自动降级为游客态"
        return "", False, f"读取 {bname} 登录态失败，评论已降级为游客态"


_BUVID_CACHE: dict[str, str] = {"cookie": ""}
_BUVID_LOCK = threading.Lock()


def _bili_json_get(url: str, headers: dict[str, str], timeout: float = 8.0) -> dict[str, Any]:
    req = Request(url, headers=headers, method="GET")
    try:
        with urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8", errors="ignore"))
    except Exception as exc:
        status = getattr(exc, "code", None)
        if status is not None:
            raise RuntimeError(f"HTTP {status}（{urlparse(url).path}）") from exc
        raise


def _sign_bili_wbi_params(params: dict[str, Any], img_key: str, sub_key: str) -> dict[str, str]:
    raw_key = img_key + sub_key
    mixin_key = "".join(raw_key[i] for i in _MIXIN_KEY_ENC_TAB if i < len(raw_key))[:32]
    signed: dict[str, str] = {}
    for k, v in params.items():
        clean_v = re.sub(r"[!'()*]", "", str(v))
        signed[str(k)] = clean_v
    signed["wts"] = str(int(time.time()))
    ordered = sorted(signed.items())
    query = urlencode(ordered)
    signed["w_rid"] = hashlib.md5((query + mixin_key).encode("utf-8")).hexdigest()
    return signed


def _fetch_bili_wbi_keys(headers: dict[str, str], timeout: float = 8.0) -> tuple[str, str] | None:
    try:
        nav = _bili_json_get("https://api.bilibili.com/x/web-interface/nav", headers=headers, timeout=timeout)
        wbi = ((nav.get("data") or {}).get("wbi_img") or {})
        img_url = str(wbi.get("img_url") or "")
        sub_url = str(wbi.get("sub_url") or "")
        if not img_url or not sub_url:
            return None
        img_key = Path(urlparse(img_url).path).stem
        sub_key = Path(urlparse(sub_url).path).stem
        if img_key and sub_key:
            return img_key, sub_key
    except Exception:
        return None
    return None


def _fetch_bili_buvid_cookie(headers: dict[str, str], timeout: float = 8.0) -> str:
    """调用 B 站公开 finger/spi 接口获取并缓存游客 buvid3/buvid4（避免 HTTP 412 拦截）。"""
    with _BUVID_LOCK:
        cached = _BUVID_CACHE.get("cookie") or ""
    if cached:
        return cached
    try:
        data = _bili_json_get("https://api.bilibili.com/x/frontend/finger/spi", headers=headers, timeout=timeout)
        inner = data.get("data") or {}
        parts = []
        if inner.get("b_3"):
            parts.append(f"buvid3={inner['b_3']}")
        if inner.get("b_4"):
            parts.append(f"buvid4={inner['b_4']}")
        val = "; ".join(parts)
        if val:
            with _BUVID_LOCK:
                _BUVID_CACHE["cookie"] = val
        return val
    except Exception:
        return ""


def _merge_cookie_headers(base_cookie: str, extra_cookie: str) -> str:
    kv: dict[str, str] = {}
    for blob in (extra_cookie, base_cookie):
        for seg in str(blob or "").split(";"):
            if "=" in seg:
                k, v = seg.split("=", 1)
                k = k.strip()
                if k:
                    kv[k] = v.strip()
    return "; ".join(f"{k}={v}" for k, v in kv.items())


def _clean_location(row: dict[str, Any]) -> str:
    ctrl = row.get("reply_control") or {}
    loc = str(ctrl.get("location") or "").strip()
    return loc.replace("IP属地：", "").strip()


def _parse_sub_reply_node(row: dict[str, Any], upper_mid: int | None, root_mid: int | None) -> dict[str, Any]:
    member = row.get("member") or {}
    content = row.get("content") or {}
    mid_raw = member.get("mid")
    mid_val = int(mid_raw) if str(mid_raw or "").isdigit() else None
    msg = str(content.get("message") or "").strip()
    reply_to_name = ""
    m_to = re.match(r"^回复\s*@([^:\s：]+)\s*[:：]\s*", msg)
    if m_to:
        reply_to_name = m_to.group(1).strip()
    return {
        "rpid": str(row.get("rpid") or ""),
        "parent": str(row.get("parent") or ""),
        "root": str(row.get("root") or ""),
        "dialog": str(row.get("dialog") or ""),
        "author": str(member.get("uname") or "匿名").strip(),
        "likes": int(row.get("like") or 0),
        "ctime": int(row.get("ctime") or 0),
        "content": msg,
        "is_up": bool(upper_mid and mid_val == upper_mid),
        "is_louzhu": bool(root_mid and mid_val == root_mid),
        "location": _clean_location(row),
        "reply_to_name": reply_to_name,
        "is_missing": False,
    }


def build_reply_tree(root_rpid: str, flat_replies: list[dict[str, Any]], max_depth: int = 8) -> list[dict[str, Any]]:
    """纯函数：按 parent 递归重建多级楼内套楼树（含防环、缺失父节点聚合占位与分支热度排序）。"""
    root_id = str(root_rpid or "")
    by_id: dict[str, dict[str, Any]] = {}
    for raw in flat_replies:
        rid = str(raw.get("rpid") or "")
        if not rid or rid == root_id:
            continue
        node = dict(raw)
        node["rpid"] = rid
        node["parent"] = str(node.get("parent") or root_id)
        node["children"] = []
        by_id[rid] = node

    # 聚合缺失父节点，避免断裂孤儿评论平铺失真
    missing_parents: dict[str, dict[str, Any]] = {}
    for node in list(by_id.values()):
        pid = node["parent"]
        if pid and pid != root_id and pid not in by_id and pid not in missing_parents:
            target_name = node.get("reply_to_name") or ""
            label = f"@{target_name} · 评论不在本页或已丢失" if target_name else "评论不在本页或已丢失"
            missing_parents[pid] = {
                "rpid": pid,
                "parent": root_id,
                "root": root_id,
                "dialog": "",
                "author": "已丢失/不在本页",
                "likes": 0,
                "ctime": max(0, int(node.get("ctime") or 0) - 1),
                "content": label,
                "is_up": False,
                "is_louzhu": False,
                "location": "",
                "reply_to_name": "",
                "is_missing": True,
                "children": [],
            }
    for pid, mnode in missing_parents.items():
        by_id[pid] = mnode

    children_map: dict[str, list[dict[str, Any]]] = {}
    for node in by_id.values():
        pid = node["parent"]
        if pid == root_id or pid not in by_id or pid == node["rpid"]:
            pid = root_id
        children_map.setdefault(pid, []).append(node)

    def _attach(node: dict[str, Any], visited: set[str], depth: int) -> None:
        if depth >= max_depth:
            return
        kids = [k for k in children_map.get(node["rpid"], []) if k["rpid"] not in visited]
        kids.sort(key=lambda x: (int(x.get("ctime") or 0), str(x.get("rpid") or "")))
        node["children"] = kids
        for k in kids:
            _attach(k, visited | {k["rpid"]}, depth + 1)

    top_nodes = list(children_map.get(root_id, []))
    for tnode in top_nodes:
        _attach(tnode, {root_id, tnode["rpid"]}, 1)

    def _branch_heat(node: dict[str, Any]) -> tuple[int, int]:
        likes_sum = int(node.get("likes") or 0)
        count = 1
        for ch in node.get("children") or []:
            cl, cc = _branch_heat(ch)
            likes_sum += cl
            count += cc
        return likes_sum, count

    top_nodes.sort(
        key=lambda n: (
            _branch_heat(n)[0] + _branch_heat(n)[1] * 12,
            -int(n.get("ctime") or 0),
        ),
        reverse=True,
    )
    return top_nodes


def _parse_bili_reply_node(
    row: dict[str, Any],
    upper_mid: int | None,
    is_top: bool,
    max_sub: int,
) -> tuple[CommentItem, int | None]:
    member = row.get("member") or {}
    content = row.get("content") or {}
    mid_raw = member.get("mid")
    root_mid = int(mid_raw) if str(mid_raw or "").isdigit() else None
    rcount = int(row.get("rcount") or 0)
    inline_flat: list[dict[str, Any]] = []
    for sub in row.get("replies") or []:
        if isinstance(sub, dict):
            inline_flat.append(_parse_sub_reply_node(sub, upper_mid, root_mid))
    if max_sub >= 0 and len(inline_flat) > max_sub:
        inline_flat = inline_flat[:max_sub]
    root_rpid = str(row.get("rpid") or "")
    item = CommentItem(
        rpid=root_rpid,
        author=str(member.get("uname") or "匿名").strip(),
        likes=int(row.get("like") or 0),
        content=str(content.get("message") or "").strip(),
        ctime=int(row.get("ctime") or 0),
        rcount=rcount,
        location=_clean_location(row),
        is_top=is_top,
        is_up=bool(upper_mid and root_mid == upper_mid),
        is_featured_thread=(rcount >= 5),
        fetched_replies=len(inline_flat),
        replies=inline_flat,
        reply_tree=build_reply_tree(root_rpid, inline_flat) if inline_flat else [],
    )
    return item, root_mid


def _sort_main_comments(items: list[CommentItem], comment_sort: str) -> list[CommentItem]:
    if comment_sort == "replies":
        return sorted(items, key=lambda c: (1 if c.is_top else 0, c.rcount, c.likes), reverse=True)
    if comment_sort == "likes":
        return sorted(items, key=lambda c: (1 if c.is_top else 0, c.likes, c.rcount), reverse=True)
    # 综合热度：置顶优先，5+ 回复精品讨论串额外加权
    return sorted(
        items,
        key=lambda c: (
            1 if c.is_top else 0,
            (200 if c.is_featured_thread else 0) + c.likes + c.rcount * 12,
        ),
        reverse=True,
    )


def fetch_bilibili_hot_comments(
    url: str,
    aid: int | None = None,
    max_comments: int = 25,
    max_sub_replies: int = 20,
    comment_sort: str = "hot",
    cookies_file: str = "",
    browser_cookies: str = "none",
    timeout: float = 8.0,
    throttle_sec: float = 0.35,
    cancel_event: threading.Event | None = None,
    progress_cb: ProgressCallback | None = None,
) -> tuple[list[CommentItem], float, str]:
    """抓取 B 站热门主评与多级楼中楼树（Cookie 优先级：cookies_file > browser_cookies > 游客 buvid3/buvid4）。"""
    if not is_bilibili_url(url):
        return [], 0.0, "非 B 站链接，跳过热门评论抓取"
    _check_cancel(cancel_event)

    t0 = time.perf_counter()
    max_comments = max(1, min(50, int(max_comments)))
    max_sub_replies = max(0, min(100, int(max_sub_replies)))
    bvid = _extract_bvid(url)
    referer = f"https://www.bilibili.com/video/{bvid}/" if bvid else "https://www.bilibili.com/"
    headers = {
        "User-Agent": _DESKTOP_UA,
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        "Referer": referer,
        "Origin": "https://www.bilibili.com",
    }

    user_cookie = ""
    is_logged_in = False
    auth_label = "游客态(B站通常限首屏约3条)"
    b_name = str(browser_cookies or "none").strip().lower()

    file_cookie, file_has_sess = _load_netscape_cookie_header(cookies_file)
    if file_cookie:
        user_cookie = file_cookie
        is_logged_in = file_has_sess
        auth_label = "登录态(cookies.txt)" if file_has_sess else "Cookie文件(无SESSDATA)"
    elif b_name in _SUPPORTED_BROWSERS:
        br_cookie, br_has_sess, br_warn = _load_browser_cookie_header(b_name)
        if br_warn:
            _emit(progress_cb, 0, 20, br_warn)
        if br_cookie:
            user_cookie = br_cookie
            is_logged_in = br_has_sess
            auth_label = f"登录态({b_name})" if br_has_sess else f"浏览器Cookie({b_name},无SESSDATA)"

    has_buvid = "buvid3=" in user_cookie.lower()
    if not has_buvid:
        guest_buvid = _fetch_bili_buvid_cookie(headers, timeout=timeout)
        merged = _merge_cookie_headers(user_cookie, guest_buvid)
        if merged:
            headers["Cookie"] = merged
            has_buvid = "buvid3=" in merged.lower()
    elif user_cookie:
        headers["Cookie"] = user_cookie

    try:
        oid = int(aid) if aid else None
        if not oid:
            if not bvid:
                return [], round(time.perf_counter() - t0, 2), "未解析到 BV 号，跳过评论抓取"
            view_data = _bili_json_get(
                f"https://api.bilibili.com/x/web-interface/view?bvid={bvid}",
                headers=headers,
                timeout=timeout,
            )
            if view_data.get("code") != 0:
                code = view_data.get("code")
                return [], round(time.perf_counter() - t0, 2), f"视频信息接口返回异常（{code}），跳过评论抓取"
            oid = int((view_data.get("data") or {}).get("aid") or 0) or None
            if not oid:
                return [], round(time.perf_counter() - t0, 2), "未获取到稿件 oid，跳过评论抓取"

        keys = _fetch_bili_wbi_keys(headers, timeout=timeout)
        time.sleep(throttle_sec)

        # 三级主评接口回退：wbi/main -> main -> reply(sort=2)
        tier_used = ""
        payload: dict[str, Any] | None = None
        last_errs: list[str] = []

        tier_specs: list[tuple[str, str]] = []
        if keys:
            signed = _sign_bili_wbi_params(
                {
                    "oid": oid,
                    "type": 1,
                    "mode": 3,
                    "pagination_str": json.dumps({"offset": ""}, separators=(",", ":")),
                    "plat": 1,
                    "web_location": 1315875,
                },
                keys[0],
                keys[1],
            )
            tier_specs.append(("wbi/main", f"https://api.bilibili.com/x/v2/reply/wbi/main?{urlencode(signed)}"))
        tier_specs.append(("main", f"https://api.bilibili.com/x/v2/reply/main?oid={oid}&type=1&mode=3&next=0"))
        tier_specs.append(("reply", f"https://api.bilibili.com/x/v2/reply?oid={oid}&type=1&sort=2&pn=1&ps=20"))

        for t_idx, (t_name, t_url) in enumerate(tier_specs):
            if t_idx > 0:
                time.sleep(throttle_sec)
            try:
                resp = _bili_json_get(t_url, headers=headers, timeout=timeout)
                code = resp.get("code")
                if code == 0:
                    payload = resp
                    tier_used = t_name
                    break
                reason = _BILI_RISK_CODES.get(code, f"code={code}")
                last_errs.append(f"{t_name}: {reason}")
            except Exception as exc:
                last_errs.append(f"{t_name}: {exc}")

        if payload is None:
            err_summary = "；".join(last_errs) or "未知异常"
            msg = f"热门评论未抓取（三级均失败｜{err_summary}），已继续主流程"
            _emit(progress_cb, 0, 20, msg)
            return [], round(time.perf_counter() - t0, 2), msg

        data = payload.get("data") or {}
        upper_mid_raw = (data.get("upper") or {}).get("mid")
        upper_mid = int(upper_mid_raw) if str(upper_mid_raw or "").isdigit() else None

        collected: list[CommentItem] = []
        root_mid_map: dict[str, int | None] = {}
        seen_rpids: set[str] = set()

        def _ingest_rows(rows: list[dict[str, Any]], is_top: bool) -> None:
            for row in rows:
                if not isinstance(row, dict):
                    continue
                if len(collected) >= max_comments and not is_top:
                    break
                item, rmid = _parse_bili_reply_node(row, upper_mid, is_top=is_top, max_sub=max_sub_replies)
                if item.rpid and item.rpid not in seen_rpids and item.content:
                    seen_rpids.add(item.rpid)
                    root_mid_map[item.rpid] = rmid
                    collected.append(item)

        raw_tops: list[dict[str, Any]] = []
        top_obj = data.get("top") or {}
        if isinstance(top_obj, dict) and isinstance(top_obj.get("upper"), dict):
            raw_tops.append(top_obj["upper"])
        if isinstance(data.get("top_replies"), list):
            raw_tops.extend(x for x in data["top_replies"] if isinstance(x, dict))
        _ingest_rows(raw_tops, is_top=True)
        _ingest_rows(list(data.get("replies") or []), is_top=False)

        # 若首屏未拉满主评上限，按需温和翻页（最多额外翻 4 页）
        cursor_obj = data.get("cursor") or {}
        is_end = bool(cursor_obj.get("is_end"))
        next_offset = str(((cursor_obj.get("pagination_reply") or {}).get("next_offset")) or "")
        next_cursor = cursor_obj.get("next") or 0
        for page_no in range(2, 6):
            if len(collected) >= max_comments or is_end:
                break
            time.sleep(throttle_sec)
            try:
                if tier_used == "wbi/main" and next_offset and keys:
                    pg_signed = _sign_bili_wbi_params(
                        {
                            "oid": oid,
                            "type": 1,
                            "mode": 3,
                            "pagination_str": json.dumps({"offset": next_offset}, separators=(",", ":")),
                            "plat": 1,
                            "web_location": 1315875,
                        },
                        keys[0],
                        keys[1],
                    )
                    p_url = f"https://api.bilibili.com/x/v2/reply/wbi/main?{urlencode(pg_signed)}"
                elif tier_used == "reply":
                    p_url = f"https://api.bilibili.com/x/v2/reply?oid={oid}&type=1&sort=2&pn={page_no}&ps=20"
                elif next_cursor:
                    p_url = f"https://api.bilibili.com/x/v2/reply/main?oid={oid}&type=1&mode=3&next={next_cursor}"
                else:
                    break
                p_resp = _bili_json_get(p_url, headers=headers, timeout=timeout)
                if p_resp.get("code") != 0:
                    break
                p_data = p_resp.get("data") or {}
                p_rows = list(p_data.get("replies") or [])
                if not p_rows:
                    break
                _ingest_rows(p_rows, is_top=False)
                p_cursor = p_data.get("cursor") or {}
                is_end = bool(p_cursor.get("is_end"))
                next_offset = str(((p_cursor.get("pagination_reply") or {}).get("next_offset")) or "")
                next_cursor = p_cursor.get("next") or 0
            except Exception:
                break

        collected = _sort_main_comments(collected, comment_sort)[:max_comments]

        # 高盖楼 / 精品讨论串（rcount >= 5）多页深挖楼中楼（前 12 条主评，总请求硬预算 30 次）
        if max_sub_replies > 0:
            sub_req_budget = 30
            sub_req_used = 0
            candidates = sorted(
                collected,
                key=lambda c: (1 if c.is_featured_thread else 0, c.rcount, c.likes),
                reverse=True,
            )[:12]
            for item in candidates:
                if sub_req_used >= sub_req_budget:
                    break
                if item.rcount <= len(item.replies) or len(item.replies) >= max_sub_replies:
                    continue
                seen_sub: dict[str, dict[str, Any]] = {str(x.get("rpid")): x for x in item.replies if x.get("rpid")}
                max_pages = min(5, max(1, math.ceil(max_sub_replies / 20)))
                for pn in range(1, max_pages + 1):
                    if sub_req_used >= sub_req_budget or len(seen_sub) >= max_sub_replies:
                        break
                    sub_req_used += 1
                    time.sleep(throttle_sec)
                    try:
                        sub_url = (
                            f"https://api.bilibili.com/x/v2/reply/reply"
                            f"?oid={oid}&type=1&root={item.rpid}&pn={pn}&ps=20"
                        )
                        sub_data = _bili_json_get(sub_url, headers=headers, timeout=timeout)
                        if sub_data.get("code") != 0:
                            break
                        subs = list((sub_data.get("data") or {}).get("replies") or [])
                        if not subs:
                            break
                        for s in subs:
                            if not isinstance(s, dict):
                                continue
                            parsed_s = _parse_sub_reply_node(s, upper_mid, root_mid_map.get(item.rpid))
                            if parsed_s["rpid"] and parsed_s["rpid"] not in seen_sub:
                                seen_sub[parsed_s["rpid"]] = parsed_s
                                if len(seen_sub) >= max_sub_replies:
                                    break
                        if len(subs) < 20:
                            break
                    except Exception:
                        break
                flat = sorted(seen_sub.values(), key=lambda x: (int(x.get("ctime") or 0), str(x.get("rpid") or "")))
                item.replies = flat[:max_sub_replies]
                item.fetched_replies = len(item.replies)
                item.reply_tree = build_reply_tree(item.rpid, item.replies)

        featured_cnt = sum(1 for c in collected if c.is_featured_thread)
        elapsed = round(time.perf_counter() - t0, 2)
        buvid_tag = "buvid3已注入" if has_buvid else "无buvid3"
        guest_hint = ""
        if not is_logged_in and len(collected) <= 5 and len(collected) < max_comments:
            guest_hint = "｜游客态受首屏条数限制，导入 cookies.txt 或开启浏览器登录态可翻页拉满"
        note = f"已抓主评 {len(collected)} 条（精品串 {featured_cnt}，{auth_label}，接口 {tier_used}，{buvid_tag}，耗时 {elapsed:.1f}s{guest_hint}）"
        _emit(progress_cb, 0, 20, note)
        return collected, elapsed, note
    except Exception as exc:
        elapsed = round(time.perf_counter() - t0, 2)
        note = f"热门评论未抓取（{exc}），已跳过并继续主流程"
        _emit(progress_cb, 0, 20, note)
        return [], elapsed, note


def parse_srt_time(t: str) -> float:
    parts = t.strip().split(":")
    if len(parts) == 3:
        h, m, rest = parts
    elif len(parts) == 2:
        h = "0"
        m, rest = parts
    else:
        raise ValueError(f"无法解析字幕时间戳: {t}")
    s, ms = re.split(r"[.,]", rest)
    return int(h) * 3600 + int(m) * 60 + int(s) + int(ms) / 1000.0


def load_subtitles(sub_path: Path | None) -> list[SubtitleItem]:
    if not sub_path or not sub_path.exists():
        return []

    raw = sub_path.read_text(encoding="utf-8", errors="ignore")
    if sub_path.suffix.lower() == ".json":
        data = json.loads(raw)
        body = data.get("body", data) if isinstance(data, dict) else data
        subs: list[SubtitleItem] = []
        for row in body:
            if isinstance(row, dict) and "content" in row:
                subs.append(
                    SubtitleItem(
                        start_sec=float(row.get("from", 0.0)),
                        end_sec=float(row.get("to", 0.0)),
                        text=str(row["content"]).strip(),
                    )
                )
        return subs

    pattern = re.compile(
        r"((?:\d{1,2}:)?\d{1,2}:\d{2}[.,]\d{3})\s*-->\s*((?:\d{1,2}:)?\d{1,2}:\d{2}[.,]\d{3})[^\n]*\n([\s\S]*?)(?=\n\s*\n|\Z)"
    )
    subs = []
    for start_s, end_s, block in pattern.findall(raw):
        cleaned_lines = []
        for x in block.splitlines():
            line = re.sub(r"<[^>]+>", "", x).strip()
            if line and not line.isdigit():
                cleaned_lines.append(line)
        clean_line = " ".join(cleaned_lines)
        if clean_line:
            subs.append(SubtitleItem(parse_srt_time(start_s), parse_srt_time(end_s), clean_line))
    return subs


def merge_timeline_markdown(
    video_path: Path,
    keyframes: list[KeyframeItem],
    subtitles: list[SubtitleItem],
    out_dir: Path,
    source_meta: dict[str, Any] | None = None,
    comments: list[CommentItem] | None = None,
    hard_subtitles: list[dict[str, Any]] | None = None,
    asr_subtitles: list[dict[str, Any]] | None = None,
    polished_subtitles: list[dict[str, Any]] | None = None,
    subtitle_source_label: str = "",
    sub_band: tuple[float, float] = HARD_SUB_BAND,
    author_name: str = "",
    soft_is_ai: bool = False,
    subtitle_priority: str = "hard_first",
    remove_watermarks: bool = True,
    dedup_rolling_subs: bool = True,
    export_mode: str = "compact",
    screen_stats: dict[str, Any] | None = None,
    soft_subtitles: list[dict[str, Any]] | None = None,
    soft_subtitles_en: list[dict[str, Any]] | None = None,
    soft_meta: dict[str, Any] | None = None,
    subtitle_lang_pref: str = "zh_first",
) -> tuple[Path, Path, str]:
    comments_list = comments or []
    if soft_subtitles is not None:
        soft_dicts = [dict(s) for s in soft_subtitles if isinstance(s, dict)]
    else:
        soft_dicts = [
            {
                "start_sec": round(s.start_sec, 2),
                "end_sec": round(s.end_sec, 2),
                "start_str": fmt_ts(s.start_sec),
                "end_str": fmt_ts(s.end_sec),
                "text": s.text,
                "source": "soft_ai" if soft_is_ai else "soft_official",
            }
            for s in subtitles
        ]
    soft_en_list = [dict(s) for s in (soft_subtitles_en or []) if isinstance(s, dict)]
    meta_in = dict(soft_meta or {})
    pref = _normalize_subtitle_lang_pref(subtitle_lang_pref or meta_in.get("subtitle_lang_pref"))
    audio_is_en = meta_in.get("audio_is_en") if meta_in.get("audio_is_en") in (True, False, None) else None
    hard_list = (
        hard_subtitles
        if hard_subtitles is not None
        else split_ocr_subtitle_and_screen(
            keyframes,
            sub_band=sub_band,
            author_name=author_name,
            remove_watermarks=remove_watermarks,
            dedup_rolling_subs=dedup_rolling_subs,
        )
    )
    auto_primary, auto_label = merge_authoritative_subtitles(
        soft_dicts,
        hard_list,
        soft_is_ai=soft_is_ai,
        subtitle_priority=subtitle_priority,
        asr_subs=asr_subtitles,
        soft_en_dicts=soft_en_list,
        subtitle_lang_pref=pref,
        audio_is_en=audio_is_en,
    )
    raw_primary = auto_primary
    primary_source = subtitle_source_label or auto_label
    soft_meta_out = build_soft_meta(
        soft_dicts, soft_en_list, audio_is_en=audio_is_en,
        audio_lang=str(meta_in.get("audio_lang") or ""), subtitle_lang_pref=pref,
        primary_subs=raw_primary, prior=meta_in,
    )
    primary_source_code = resolve_subtitle_source_code(
        primary_source, raw_primary, origin=str(soft_meta_out.get("main_origin") or ""),
    )
    display_subs = polished_subtitles if polished_subtitles else raw_primary
    polish_tag = "（已整理）" if polished_subtitles else ""

    heading = (source_meta or {}).get("title") or video_path.name
    header_lines = [f"# 视频时间轴提取档案 {heading}", ""]
    if source_meta:
        meta_parts = []
        if source_meta.get("url"):
            meta_parts.append(f"来源链接 {source_meta['url']}")
        if source_meta.get("duration_sec"):
            meta_parts.append(f"时长 {fmt_ts(float(source_meta['duration_sec']))}")
        if source_meta.get("resolution"):
            meta_parts.append(f"清晰度 {source_meta['resolution']}")
        if meta_parts:
            header_lines.append(" | ".join(meta_parts))
    header_lines.append(
        f"关键帧数 {len(keyframes)} 张，软字幕 {len(soft_dicts)} 条，硬字幕 {len(hard_list)} 条，热门评论 {len(comments_list)} 条。"
    )
    header_lines.append("")
    header_lines.extend([f"## 独立字幕文本（来源：{primary_source}{polish_tag}）", ""])
    if display_subs:
        for s in display_subs:
            ts_str = str(s.get("start_str") or fmt_ts(float(s.get("start_sec", 0.0) or 0.0)))
            header_lines.append(f"[{ts_str}] {str(s.get('text') or '').strip()}")
    else:
        header_lines.append("（暂无可用字幕，可在网页端「字幕文本」标签页点击「重新提取字幕」）")

    def _build_comments_md() -> list[str]:
        out: list[str] = []
        if not comments_list:
            return out

        def _render_tree_md(nodes: list[dict[str, Any]], depth: int) -> None:
            indent = "  " * depth
            for n in nodes:
                n_tags = []
                if n.get("is_up"):
                    n_tags.append("[UP主]")
                if n.get("is_louzhu"):
                    n_tags.append("[楼主]")
                if n.get("is_missing"):
                    n_tags.append("[已丢失/不在本页]")
                tag_str = (" " + " ".join(n_tags)) if n_tags else ""
                n_body = " ".join(str(n.get("content") or "").splitlines())
                likes_txt = "" if n.get("is_missing") else f"（赞 {n.get('likes', 0)}）"
                out.append(f"{indent}- **{n.get('author', '匿名')}**{tag_str}{likes_txt}：{n_body}")
                kids = n.get("children") or []
                if kids:
                    _render_tree_md(kids, depth + 1)

        out.extend(["", "## 热门评论与高赞楼中楼", ""])
        for idx, c in enumerate(comments_list, start=1):
            tags = []
            if c.is_top:
                tags.append("[置顶]")
            if c.is_up:
                tags.append("[UP主]")
            if c.is_featured_thread:
                tags.append("[精品讨论]")
            for at in c.ai_tags or []:
                tags.append(f"[{at}]")
            tag_str = (" " + " ".join(tags)) if tags else ""
            rc_txt = f" · 共 {c.rcount} 条回复（已抓 {c.fetched_replies} 条）" if c.rcount > 0 else ""
            body_one_line = " ".join(c.content.splitlines())
            out.append(f"{idx}. **{c.author}**{tag_str}（赞 {c.likes}{rc_txt}）：{body_one_line}")
            if c.reply_tree:
                _render_tree_md(c.reply_tree, 1)
            elif c.replies:
                _render_tree_md(c.replies, 1)
        return out

    comments_md = _build_comments_md()

    screen_values = [str(kf.screen_text or "").strip() for kf in keyframes]
    total_screen_chars = sum(len(x) for x in screen_values)
    high_ocr_redundancy = False
    if screen_stats is not None:
        before_chars = int(screen_stats.get("ocr_screen_chars_before", 0) or 0)
        after_chars = int(screen_stats.get("ocr_screen_chars_after", total_screen_chars) or 0)
        high_ocr_redundancy = before_chars >= 200 and after_chars <= before_chars * 0.72
    else:
        occ = 0
        unique_norms: set[str] = set()
        for value in screen_values:
            for part in re.split(r"[|\n]", value):
                norm = _norm_wm_text(part)
                if norm:
                    occ += 1
                    unique_norms.add(norm)
        high_ocr_redundancy = occ >= 6 and len(unique_norms) / float(occ) <= 0.72
    compress_compact = high_ocr_redundancy and bool(soft_dicts) and not soft_is_ai
    compact_screen_limit = 140 if compress_compact else 0

    def _info_score(line: str) -> float:
        norm = _norm_wm_text(line)
        if not norm:
            return -1.0
        digits = len(re.findall(r"\d", line))
        cjk = len(re.findall(r"[一-龥]", line))
        density = len(set(norm)) / float(max(len(norm), 1))
        chrome = sum(1 for term in ("设置", "帮助", "菜单", "未读", "消息", "登录", "下载", "更多", "点赞", "关注", "收藏", "分享", "评论", "发送", "搜索", "文件", "编辑", "查看", "首页") if term in norm)
        return digits * 1.25 + cjk * 0.22 + density * 3.5 + min(len(line), 80) * 0.025 - chrome * 2.0

    compact_lines = list(header_lines)
    compact_lines.extend(["", "## 时间轴增量画面（精简去重）", ""])
    last_scr_norm = ""
    prev_screen_lines: list[str] = []
    kept_inc = 0
    compact_chars_before = 0
    compact_chars_after = 0
    for kf in keyframes:
        scr = str(kf.screen_text or "").strip()
        desc = str(kf.visual_desc or "").strip()
        compact_chars_before += len(scr)
        if compress_compact:
            if scr:
                parts = [p.strip() for p in re.split(r"[|\n]", scr) if p.strip()]
                novel_lines: list[str] = []
                for part in parts:
                    part_norm = _norm_wm_text(part)
                    if not part_norm:
                        continue
                    if prev_screen_lines and any(SequenceMatcher(None, part_norm, q).ratio() >= 0.88 for q in prev_screen_lines):
                        continue
                    novel_lines.append(part)
                if novel_lines:
                    ranked = sorted(enumerate(novel_lines), key=lambda pair: (-_info_score(pair[1]), pair[0]))
                    chosen: list[tuple[int, str]] = []
                    used = 0
                    for pos, line in ranked:
                        extra = len(line) + (3 if chosen else 0)
                        if used + extra <= compact_screen_limit:
                            chosen.append((pos, line))
                            used += extra
                    if not chosen:
                        pos, line = ranked[0]
                        chosen = [(pos, line[:compact_screen_limit])]
                    chosen_map = dict(chosen)
                    scr = " | ".join(chosen_map[i] for i in sorted(chosen_map))
                else:
                    scr = ""
                prev_screen_lines = parts
            else:
                prev_screen_lines = []
        else:
            scr_norm = _norm_wm_text(scr)
            if scr_norm and last_scr_norm and SequenceMatcher(None, last_scr_norm, scr_norm).ratio() >= 0.90:
                scr = ""
            elif scr_norm:
                last_scr_norm = scr_norm
        compact_chars_after += len(scr)
        if not scr and not desc:
            continue
        kept_inc += 1
        compact_lines.append(f"### [{kf.timestamp_str}]")
        if scr:
            compact_lines.append(f"画面增量文字 {scr}")
        if desc:
            compact_lines.append(f"画面描述 {desc}")
        compact_lines.append("")
    if kept_inc == 0:
        compact_lines.append("（剥离水印与字幕后无额外画面增量文字或视觉描述。）")
    compact_lines.extend(comments_md)
    md_compact = "\n".join(compact_lines)
    if screen_stats is not None:
        screen_stats["compact_screen_compressed"] = bool(compress_compact)
        screen_stats["compact_screen_limit_chars"] = compact_screen_limit
        screen_stats["compact_screen_ocr_chars_before"] = compact_chars_before
        screen_stats["compact_screen_ocr_chars_after"] = compact_chars_after
        screen_stats["compact_screen_compression_ratio"] = round(compact_chars_after / max(1, compact_chars_before), 4)

    events: list[dict[str, Any]] = []
    for sub in display_subs:
        st_sec = float(sub.get("start_sec", 0.0) or 0.0)
        events.append({"t": st_sec, "ts": str(sub.get("start_str") or fmt_ts(st_sec)), "kind": "subtitle", "text": str(sub.get("text") or "")})
    for kf in keyframes:
        events.append(
            {
                "t": kf.timestamp_sec,
                "ts": kf.timestamp_str,
                "kind": "frame",
                "index": kf.index,
                "frame_path": kf.frame_path,
                "diff_score": kf.diff_score,
                "blur_score": kf.blur_score,
                "ocr_text": kf.ocr_text,
                "screen_text": kf.screen_text,
                "subtitle_text": kf.subtitle_text,
                "visual_desc": kf.visual_desc,
            }
        )
    events.sort(key=lambda e: (e["t"], 0 if e["kind"] == "frame" else 1))
    full_lines = list(header_lines)
    full_lines.extend(["", "## 时间轴画面与口播", ""])
    for ev in events:
        if ev["kind"] == "frame":
            full_lines.append(f"### [{ev['ts']}] 关键帧 #{ev['index']}（变化度 {ev['diff_score']} / 清晰度 {ev['blur_score']}）")
            if ev["screen_text"]:
                full_lines.append(f"画面文字 {ev['screen_text']}")
            if ev["subtitle_text"]:
                full_lines.append(f"画面字幕 {ev['subtitle_text']}")
            if not ev["screen_text"] and not ev["subtitle_text"] and ev["ocr_text"]:
                full_lines.append(f"画面文字 {ev['ocr_text']}")
            if ev["visual_desc"]:
                full_lines.append(f"画面描述 {ev['visual_desc']}")
            full_lines.append(f"截图文件 `{Path(ev['frame_path']).name}`")
            full_lines.append("")
        else:
            full_lines.append(f"[{ev['ts']}] 口播 {ev['text']}")
    full_lines.extend(comments_md)
    md_full = "\n".join(full_lines)

    md_text = md_full if str(export_mode or "compact").lower() == "full" else md_compact
    md_path = out_dir / "timeline_report.md"
    json_path = out_dir / "timeline.json"
    md_path.write_text(md_text, encoding="utf-8")
    (out_dir / "timeline_report_compact.md").write_text(md_compact, encoding="utf-8")
    (out_dir / "timeline_report_full.md").write_text(md_full, encoding="utf-8")
    json_path.write_text(
        json.dumps(
            {
                "version": APP_VERSION,
                "ocr_backend": OCR_BACKEND,
                "source_meta": source_meta,
                "video": str(video_path),
                "sub_band": [round(sub_band[0], 3), round(sub_band[1], 3)],
                "primary_subtitle_source": primary_source,
                "primary_subtitle_source_code": primary_source_code,
                "soft_meta": soft_meta_out,
                "keyframes": [asdict(k) for k in keyframes],
                "subtitles": [asdict(s) for s in subtitles],
                "soft_subtitles": soft_dicts,
                "soft_subtitles_en": soft_en_list,
                "hard_subtitles": hard_list,
                "asr_subtitles": list(asr_subtitles or []),
                "raw_subtitles": raw_primary,
                "polished_subtitles": polished_subtitles or [],
                "comments": [asdict(c) for c in comments_list],
                "markdown_compact": md_compact,
                "markdown_full": md_full,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    return md_path, json_path, md_text


def _probe_vlm_endpoint(base_url: str, api_key: str) -> tuple[bool, str]:
    """轻量探测 OpenAI 兼容视觉接口连通性与已加载模型状态（不上传图片）。"""
    probe_url = base_url.rstrip("/") + "/models"
    req = Request(probe_url, method="GET")
    if api_key:
        req.add_header("Authorization", f"Bearer {api_key}")
    try:
        open_call = build_opener(ProxyHandler({})).open if _is_loopback_url(base_url) else urlopen
        with open_call(req, timeout=4) as resp:
            raw = resp.read().decode("utf-8", errors="ignore")
            if resp.status >= 400:
                return False, f"HTTP {resp.status}"
            data = json.loads(raw) if raw.strip() else {}
            models = data.get("data") if isinstance(data, dict) else None
            if isinstance(models, list) and len(models) == 0:
                return False, "接口已启动但尚未加载任何模型"
            return True, "接口连通正常"
    except Exception as exc:
        return False, f"接口不可达（{type(exc).__name__}）"


def run_pipeline(
    video_path: Path,
    out_dir: Path,
    sub_path: Path | None = None,
    sample_fps: float = 1.0,
    diff_threshold: float = 0.12,
    min_blur: float = 35.0,
    batch_size: int = 4,
    ocr_enabled: bool = True,
    ocr_threads: int = 4,
    ocr_max_width: int = 1280,
    vlm_url: str = "",
    vlm_key: str = "lm-studio",
    vlm_model: str = "qwen3.5-9b",
    vlm_prompt_mode: str = "standard",
    vlm_no_think: bool = True,
    vlm_source: str = "auto",
    pool_client: Any = None,
    source_meta: dict[str, Any] | None = None,
    comments: list[CommentItem] | None = None,
    stage0_sec: float = 0.0,
    comment_sec: float = 0.0,
    subtitle_priority: str = "hard_first",
    dedup_rolling_subs: bool = True,
    remove_watermarks: bool = True,
    corner_pixel_mask: bool = True,
    export_mode: str = "compact",
    soft_is_ai: bool | None = None,
    cancel_event: threading.Event | None = None,
    progress_cb: ProgressCallback | None = None,
    ocr_device: str = "auto",
    use_cls: bool = False,
    vlm_skip_event: threading.Event | None = None,
    max_vlm_batches: int = 16,
    cache_dir: Path | None = None,
    asr_enabled: bool = True,
    asr_language: str = "auto",
    preset: str = "balanced",
    hwaccel: str = "off",
    allow_local_vlm: bool = True,
    local_vlm_block_reason: str = "",
    game_coexist: bool = False,
    subtitle_lang_pref: str = "zh_first",
    sub_path_en: Path | None = None,
    soft_meta: dict[str, Any] | None = None,
    subtitle_local_upload: bool = False,
) -> dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    stage_cache = Path(cache_dir) if cache_dir is not None else (out_dir / ".hatldw_cache")
    stage_cache.mkdir(parents=True, exist_ok=True)
    comments_list = comments or []
    author_name = str((source_meta or {}).get("uploader") or (source_meta or {}).get("author") or "").strip()
    _check_cancel(cancel_event)
    t1 = time.perf_counter()
    _emit(progress_cb, 1, 2, "[1/4] 正在做帧差抽帧与跳帧二分补检...")
    kfs = extract_keyframes(
        video_path,
        out_dir,
        sample_fps=sample_fps,
        diff_threshold=diff_threshold,
        min_blur=min_blur,
        cancel_event=cancel_event,
        progress_cb=progress_cb,
        cache_dir=stage_cache,
        hwaccel=hwaccel,
        preset=preset,
    )
    stage1_sec = round(time.perf_counter() - t1, 2)
    _emit(progress_cb, 1, 26, f"[1/4] 完成，耗时 {stage1_sec:.1f}s（初筛保留 {len(kfs)} 张关键帧）")

    _check_cancel(cancel_event)
    t2 = time.perf_counter()
    if ocr_enabled:
        _emit(progress_cb, 2, 28, f"[2/4] 正在启动本地 OCR（限宽 {ocr_max_width}px）...")
        kfs = run_local_ocr(
            kfs,
            ocr_threads=ocr_threads,
            ocr_device=ocr_device,
            use_cls=use_cls,
            ocr_max_width=ocr_max_width,
            sub_band=HARD_SUB_BAND,
            author_name=author_name,
            remove_watermarks=remove_watermarks,
            corner_pixel_mask=corner_pixel_mask,
            dedup_rolling_subs=dedup_rolling_subs,
            cancel_event=cancel_event,
            progress_cb=progress_cb,
            game_coexist=game_coexist,
        )
        stage2_sec = round(time.perf_counter() - t2, 2)
        _emit(progress_cb, 2, 60, f"[2/4] 完成，耗时 {stage2_sec:.1f}s（去重后剩 {len(kfs)} 张高信息量关键帧）")
    else:
        stage2_sec = 0.0
        _emit(progress_cb, 2, 60, "[2/4] 已关闭离线 OCR，极速跳过（耗时 0.0s）。")

    t3 = time.perf_counter()
    stage3_error_code = ""
    def _progress_cb_stage3(event: dict[str, Any]) -> None:
        nonlocal stage3_error_code
        if "vlm_error_code" in event:
            stage3_error_code = _clean_vlm_error_code(event.get("vlm_error_code"))
        if progress_cb is not None:
            progress_cb(event)
    try:
        max_batches = int(max_vlm_batches)
    except (TypeError, ValueError):
        max_batches = 16
    max_batches = max(4, min(40, max_batches))
    vsrc = str(vlm_source or "auto").strip().lower()
    all_vision_nodes = list(pool_client.available_nodes(capability="vision")) if pool_client is not None else []
    eligible_vision_nodes = _vision_pool_nodes(pool_client, allow_local_vlm) if pool_client is not None else []
    has_pool_vision = bool(eligible_vision_nodes)
    local_pool_blocked = bool(not allow_local_vlm and all_vision_nodes and not eligible_vision_nodes)
    extract_text_and_subs = not ocr_enabled
    mode_tag = "无障碍口述" if vlm_prompt_mode == "accessible_ad" else "标准摘要"
    if extract_text_and_subs:
        mode_tag = f"{mode_tag}+文字/硬字幕"

    # 识图结果只按实际生成的逐帧描述判定。批次结束或仅提取到 OCR 均不等于成功。
    use_pool = vsrc in ("pool", "auto") and has_pool_vision
    reason = ""
    vlm_skipped = False
    if vsrc == "off":
        reason = "未启用"
    elif not kfs:
        reason = "没有命中帧"
    elif not allow_local_vlm and vsrc in ("manual", "auto") and vlm_url.strip() and _is_loopback_url(vlm_url.strip()):
        reason = local_vlm_block_reason or "当前硬件档位禁止启用本地视觉模型，已安全跳过。"
    elif not use_pool:
        if vsrc == "pool" or not vlm_url.strip():
            if local_pool_blocked:
                reason = local_vlm_block_reason or "当前硬件档位禁止启用本地视觉模型，已安全跳过。"
            else:
                reason = "没有可用视觉节点" if vsrc == "pool" else "未配置视觉模型"
        elif OpenAI is None:
            reason = "缺少本地接口组件"
        else:
            _emit(progress_cb, 3, 61, "[3/4] 正在检测视觉模型接口连通性...")
            if not _probe_vlm_endpoint(vlm_url.strip(), vlm_key or "lm-studio")[0]:
                reason = "本地视觉模型未就绪"
    if reason:
        status = "skipped"
    else:
        source_label = "视觉池" if use_pool else "本地视觉模型"
        _emit(progress_cb, 3, 62, f"[3/4] 正在调用{source_label}（{mode_tag}）...")
        try:
            vlm_skipped = bool(describe_with_vlm(
                kfs,
                base_url=vlm_url.strip(),
                api_key=vlm_key or "lm-studio",
                model=vlm_model or "qwen3.5-9b",
                batch_size=batch_size,
                prompt_mode=vlm_prompt_mode,
                no_think=vlm_no_think,
                pool_client=pool_client if use_pool else None,
                extract_text_and_subs=extract_text_and_subs,
                cancel_event=cancel_event,
                progress_cb=_progress_cb_stage3,
                max_vlm_batches=max_batches,
                vlm_skip_event=vlm_skip_event,
                allow_local_vlm=allow_local_vlm,
                local_vlm_block_reason=local_vlm_block_reason,
            ))
        except JobCancelledError:
            raise
        except Exception as exc:
            reason = f"调用失败（{type(exc).__name__}）"
        status = "failed"
    described = sum(bool(k.visual_desc.strip()) for k in kfs)
    skipped_effective = bool(vlm_skipped and described < len(kfs))
    if described:
        status = "done" if described == len(kfs) else "partial"
    elif status == "failed" and not reason:
        reason = "未返回有效画面描述"
    if skipped_effective:
        status = "partial" if described else "skipped"
        reason = "已按请求跳过后续视觉批次"
    vision = {"status": status, "described": described, "total": len(kfs), "reason": reason, "vlm_skipped": skipped_effective, "max_vlm_batches": max_batches}
    stage3_sec = round(time.perf_counter() - t3, 2)
    label = {"skipped": "跳过", "failed": "失败", "partial": "部分完成", "done": "完成"}[status]
    detail = f" · {reason}" if reason else ""
    _emit(progress_cb, 3, 84, f"[3/4] 识图{label} · {described}/{len(kfs)} 帧{detail}（{stage3_sec:.1f}s）",
          vlm_cooling_down=False, can_skip_vlm=False, vlm_skipped=skipped_effective,
          vlm_error_code=stage3_error_code)

    _check_cancel(cancel_event)
    t4 = time.perf_counter()
    _emit(progress_cb, 4, 88, "[4/4] 正在按时间戳合并字幕、去水印与精简档案...")
    pref = _normalize_subtitle_lang_pref(subtitle_lang_pref)
    meta_in = dict(soft_meta or {})
    audio_is_en = meta_in.get("audio_is_en") if meta_in.get("audio_is_en") in (True, False, None) else None
    audio_lang = str(meta_in.get("audio_lang") or "")
    subs = load_subtitles(sub_path)
    if subtitle_local_upload:
        main_origin = "local_upload"
        main_lang = ""
    else:
        main_origin = _normalize_subtitle_origin(meta_in.get("main_origin"))
        main_lang = str(meta_in.get("main_lang") or "")
        if not main_origin:
            main_origin = "manual" if soft_is_ai is False else "auto_orig"
    soft_dicts = [
        {
            "start_sec": round(s.start_sec, 2),
            "end_sec": round(s.end_sec, 2),
            "start_str": fmt_ts(s.start_sec),
            "end_str": fmt_ts(s.end_sec),
            "text": s.text,
            "source": _origin_to_source(main_origin),
            "origin": main_origin,
            "lang": main_lang,
        }
        for s in subs
    ]
    soft_en_dicts: list[dict[str, Any]] = []
    if sub_path_en is not None:
        same_en_path = sub_path is not None and Path(sub_path_en).resolve() == Path(sub_path).resolve()
        if same_en_path:
            if _is_english_subtitles(soft_dicts):
                soft_en_dicts = [dict(s) for s in soft_dicts]
        elif Path(sub_path_en).is_file():
            en_origin = _normalize_subtitle_origin(meta_in.get("en_origin")) or "auto_orig"
            en_lang = str(meta_in.get("en_lang") or "")
            soft_en_dicts = [
                {
                    "start_sec": round(s.start_sec, 2),
                    "end_sec": round(s.end_sec, 2),
                    "start_str": fmt_ts(s.start_sec),
                    "end_str": fmt_ts(s.end_sec),
                    "text": s.text,
                    "source": _origin_to_source(en_origin),
                    "origin": en_origin,
                    "lang": en_lang,
                }
                for s in load_subtitles(Path(sub_path_en))
            ]
    if not soft_dicts and soft_en_dicts:
        soft_dicts = [dict(s) for s in soft_en_dicts]
        if not main_origin:
            main_origin = str(soft_en_dicts[0].get("origin") or "auto_orig")
    detected_soft_ai = bool(soft_dicts) and all(str(s.get("source") or "") == "soft_ai" for s in soft_dicts)
    has_local_cn = any(_normalize_subtitle_origin(s.get("origin")) == "local_upload" for s in soft_dicts) and _is_chinese_subtitles(soft_dicts)
    has_manual_cn = any(_normalize_subtitle_origin(s.get("origin")) == "manual" for s in soft_dicts) and _is_chinese_subtitles(soft_dicts)
    has_local_en = any(_normalize_subtitle_origin(s.get("origin")) == "local_upload" for s in soft_dicts) and _is_english_subtitles(soft_dicts)
    has_manual_en = any(_normalize_subtitle_origin(s.get("origin")) == "manual" for s in soft_dicts) and _is_english_subtitles(soft_dicts)
    if soft_en_dicts:
        has_manual_cn = has_manual_cn or (any(_normalize_subtitle_origin(s.get("origin")) == "manual" for s in soft_en_dicts) and _is_chinese_subtitles(soft_en_dicts))
        has_manual_en = has_manual_en or (any(_normalize_subtitle_origin(s.get("origin")) == "manual" for s in soft_en_dicts) and _is_english_subtitles(soft_en_dicts))
    if pref == "original_en":
        skip_asr = has_local_en or has_manual_en or audio_is_en is False
    else:
        skip_asr = has_local_cn or has_manual_cn
    asr_subs: list[dict[str, Any]] = []
    asr_sec = 0.0
    asr_result: dict[str, Any] = {"status": "skipped", "reason": "未启用", "subtitles_count": 0, "source": ""}
    if asr_enabled and pool_client is not None and not skip_asr:
        try:
            has_asr_nodes = bool(pool_client.available_nodes(capability="asr"))
        except Exception:
            has_asr_nodes = False
        if not has_asr_nodes:
            asr_result["reason"] = "无可用 ASR 节点"
        else:
            ta = time.perf_counter()
            _emit(progress_cb, 4, 86, "[4/4] 在线 ASR 轮换池静音切片与多线程抢单听写...")
            try:
                from hatldw.asr_router import transcribe_with_pool

                asr_res = transcribe_with_pool(
                    video_path, pool_client, cache_dir=stage_cache, language=asr_language,
                    cancel_event=cancel_event,
                    progress_cb=lambda msg: _emit(progress_cb, 4, 86, f"[4/4] {msg}"),
                )
                if asr_res.get("ok") and asr_res.get("subtitles"):
                    asr_subs = list(asr_res["subtitles"])
                    asr_result = {"status": "done", "reason": "", "subtitles_count": len(asr_subs),
                                  "source": str(asr_res.get("source") or "在线免费 ASR 轮换池"),
                                  "stats": asr_res.get("stats") or {}}
                else:
                    asr_result = {"status": "failed", "reason": str(asr_res.get("error") or "未返回有效字幕"),
                                  "subtitles_count": 0, "source": str(asr_res.get("source") or "在线免费 ASR 轮换池"),
                                  "stats": asr_res.get("stats") or {}}
            except JobCancelledError:
                raise
            except Exception as exc:
                asr_result = {"status": "failed", "reason": f"调用异常（{type(exc).__name__}）",
                              "subtitles_count": 0, "source": "在线免费 ASR 轮换池", "stats": {}}
            asr_sec = round(time.perf_counter() - ta, 2)
    elif asr_enabled and pool_client is not None and skip_asr:
        asr_result["reason"] = "优先字幕已命中，已跳过在线听写"
    wm_stats: dict[str, Any] = {"removed_count": 0, "samples": []}
    if ocr_enabled:
        hard_subs = split_ocr_subtitle_and_screen(
            kfs,
            sub_band=HARD_SUB_BAND,
            author_name=author_name,
            remove_watermarks=remove_watermarks,
            dedup_rolling_subs=dedup_rolling_subs,
            stats_out=wm_stats,
        )
        dedup_cross_frame_lines(kfs, stats_out=wm_stats)
    else:
        raw_vlm_subs = extract_vlm_hard_subtitles(kfs)
        hard_subs = _dedup_hard_subtitles(raw_vlm_subs) if dedup_rolling_subs else raw_vlm_subs
    primary_subs, primary_source = merge_authoritative_subtitles(
        soft_dicts,
        hard_subs,
        soft_is_ai=detected_soft_ai,
        subtitle_priority=subtitle_priority,
        asr_subs=asr_subs,
        soft_en_dicts=soft_en_dicts,
        subtitle_lang_pref=pref,
        audio_is_en=audio_is_en,
    )
    soft_meta_out = build_soft_meta(
        soft_dicts, soft_en_dicts, audio_is_en=audio_is_en, audio_lang=audio_lang,
        subtitle_lang_pref=pref, primary_subs=primary_subs, prior=meta_in,
    )
    primary_source_code = resolve_subtitle_source_code(
        primary_source, primary_subs, origin=str(soft_meta_out.get("main_origin") or ""),
    )
    md_path, json_path, md_text = merge_timeline_markdown(
        video_path,
        kfs,
        subs,
        out_dir,
        source_meta=source_meta,
        comments=comments_list,
        hard_subtitles=hard_subs,
        asr_subtitles=asr_subs,
        subtitle_source_label=primary_source,
        sub_band=HARD_SUB_BAND,
        author_name=author_name,
        soft_is_ai=detected_soft_ai,
        subtitle_priority=subtitle_priority,
        remove_watermarks=remove_watermarks,
        dedup_rolling_subs=dedup_rolling_subs,
        export_mode=export_mode,
        screen_stats=wm_stats,
        soft_subtitles=soft_dicts,
        soft_subtitles_en=soft_en_dicts,
        soft_meta=soft_meta_out,
        subtitle_lang_pref=pref,
    )
    md_compact = (out_dir / "timeline_report_compact.md").read_text(encoding="utf-8")
    md_full = (out_dir / "timeline_report_full.md").read_text(encoding="utf-8")
    stage4_sec = round(time.perf_counter() - t4, 2)
    total_sec = round(stage0_sec + comment_sec + stage1_sec + stage2_sec + stage3_sec + stage4_sec, 2)
    wm_log = ""
    if wm_stats.get("removed_count", 0) > 0:
        sample_str = "、".join(wm_stats["samples"][:4])
        wm_log = f"｜剔除水印 {wm_stats['removed_count']} 框（{sample_str}）"
    _emit(
        progress_cb,
        4,
        100,
        f"[4/4] 完成｜下载 {stage0_sec:.1f}s / 评论 {comment_sec:.1f}s / 抽帧 {stage1_sec:.1f}s / "
        f"OCR {stage2_sec:.1f}s / 视觉 {stage3_sec:.1f}s / 合稿 {stage4_sec:.1f}s（其中 ASR {asr_sec:.1f}s）｜总耗时 {total_sec:.1f}s"
        f"（{len(kfs)} 帧，软字幕 {len(soft_dicts)} / ASR {len(asr_subs)} / 硬字幕 {len(hard_subs)}，{len(comments_list)} 评论{wm_log}）",
    )

    return {
        "version": APP_VERSION,
        "ocr_backend": OCR_BACKEND,
        "vision": vision,
        "source_meta": source_meta,
        "video": str(video_path),
        "out_dir": str(out_dir),
        "md_path": str(md_path),
        "json_path": str(json_path),
        "markdown": md_text,
        "markdown_compact": md_compact,
        "markdown_full": md_full,
        "watermark_stats": wm_stats,
        "keyframes": [asdict(k) for k in kfs],
        "subtitles_count": len(primary_subs),
        "subtitles": [asdict(s) for s in subs],
        "soft_subtitles": soft_dicts,
        "soft_subtitles_en": soft_en_dicts,
        "soft_meta": soft_meta_out,
        "hard_subtitles": hard_subs,
        "asr_subtitles": asr_subs,
        "asr": asr_result,
        "raw_subtitles": primary_subs,
        "polished_subtitles": [],
        "primary_subtitle_source": primary_source,
        "primary_subtitle_source_code": primary_source_code,
        "sub_band": [round(HARD_SUB_BAND[0], 3), round(HARD_SUB_BAND[1], 3)],
        "comments_count": len(comments_list),
        "comments": [asdict(c) for c in comments_list],
        "timings": {
            "stage0_sec": stage0_sec,
            "comment_sec": comment_sec,
            "stage1_sec": stage1_sec,
            "stage2_sec": stage2_sec,
            "stage3_sec": stage3_sec,
            "stage4_sec": stage4_sec,
            "asr_sec": asr_sec,
            "total_sec": total_sec,
        },
    }


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    parser = argparse.ArgumentParser(description="视频帧差抽帧 + 本地 OCR + 拼图识图 + 时间戳合稿")
    parser.add_argument("video", type=Path, help="本地视频路径 (.mp4/.mkv/.webm)")
    parser.add_argument("--sub", type=Path, default=None, help="可选字幕文件 (.srt/.vtt/B站.json)")
    parser.add_argument("--out", type=Path, default=Path("./video_extract_out"), help="输出目录")
    parser.add_argument("--fps", type=float, default=1.0, help="粗扫每秒帧数，默认 1.0")
    parser.add_argument("--diff", type=float, default=0.12, help="保留帧最小差值阈值，默认 0.12")
    parser.add_argument("--blur", type=float, default=35.0, help="清晰度检测阈值，默认 35")
    parser.add_argument("--batch-size", type=int, default=4, help="视觉拼图每批帧数，默认 4")
    parser.add_argument("--no-ocr", action="store_true", help="关闭离线 OCR（极速纯抽帧＋字幕模式）")
    parser.add_argument("--ocr-device", choices=("auto", "gpu", "cpu"), default="auto")
    parser.add_argument("--use-cls", action="store_true", help="检测并校正倒置文字")
    parser.add_argument("--ocr-threads", type=int, default=4, help="RapidOCR ONNX 线程上限，默认 4（0 为自动）")
    parser.add_argument("--ocr-max-width", type=int, default=1280, help="OCR 输入最长边缩放上限，默认 1280")
    parser.add_argument("--vlm-url", type=str, default="", help="可选视觉模型地址，如 http://127.0.0.1:1234/v1")
    parser.add_argument("--vlm-key", type=str, default="lm-studio", help="视觉接口密钥")
    parser.add_argument("--vlm-model", type=str, default="qwen3.5-9b", help="视觉模型名")
    parser.add_argument("--vlm-mode", choices=("standard", "accessible_ad"), default="standard", help="视觉提示词模式")
    parser.add_argument("--allow-think", action="store_true", help="允许视觉模型输出思考过程（默认关闭以提速）")
    args = parser.parse_args()

    def _print_progress(event: dict[str, Any]) -> None:
        log.info("[%3d%%] %s", event['percent'], event['message'])

    run_pipeline(
        video_path=args.video,
        out_dir=args.out,
        sub_path=args.sub,
        sample_fps=args.fps,
        diff_threshold=args.diff,
        min_blur=args.blur,
        batch_size=args.batch_size,
        ocr_enabled=not args.no_ocr,
        ocr_threads=args.ocr_threads,
        ocr_device=args.ocr_device,
        use_cls=args.use_cls,
        ocr_max_width=args.ocr_max_width,
        vlm_url=args.vlm_url,
        vlm_key=args.vlm_key,
        vlm_model=args.vlm_model,
        vlm_prompt_mode=args.vlm_mode,
        vlm_no_think=not args.allow_think,
        progress_cb=_print_progress,
    )


if __name__ == "__main__":
    main()
