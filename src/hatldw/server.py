#!/usr/bin/env python3
"""
视频内容多模态提取工具本地 Web 服务（0.1.3-alpha.7）
- 仅使用 Python 标准库（ThreadingHTTPServer），严格绑定 127.0.0.1
- 支持链接直扒（yt-dlp＋B 站多 CDN＋多级树状热评）与本地视频/字幕上传双模式
- 预留 POST /api/ingest/bilibili 接收队列，并支持 POST /api/ingest/bilibili/run 一键触发提取
"""

from __future__ import annotations

import sys

# 必须早于任何 hatldw / cv2 / onnxruntime 导入，供冻结态与 Web 入口直接分流 OCR worker。
if "--ocr-worker-job" in sys.argv:
    from hatldw.ocr_worker import main as _ocr_worker_main

    raise SystemExit(_ocr_worker_main())

import argparse
import copy
import ipaddress
import errno
import socket
import os
import secrets
from http.cookies import CookieError, SimpleCookie
from urllib.parse import urlencode
import json
import logging
import mimetypes
import re
import shutil
import threading
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from hatldw import library_tools as library
import time
import uuid
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

from hatldw.api_pool import (
    ApiPoolClient,
    VLM_ERROR_CODES,
    load_pool_config,
    sanitize_pool_for_api,
    save_pool_config,
)
from hatldw.hardware_profile import (
    build_recommendation,
    detect_hardware_profile,
    effective_hardware_state,
    load_hardware_preferences,
    save_hardware_preferences,
)
from hatldw.runtime import get_shared_runtime
from hatldw.video_intel_extract import (
    APP_VERSION,
    HARD_SUB_BAND,
    MAX_COOKIE_FILE_BYTES,
    OCR_BACKEND,
    YTDLP_AVAILABLE,
    CommentItem,
    JobCancelledError,
    KeyframeItem,
    SubtitleItem,
    build_soft_meta,
    chrome_cookies_to_netscape,
    default_ocr_device,
    download_video_with_ytdlp,
    fetch_bilibili_hot_comments,
    fetch_soft_subtitles_only,
    filter_comments_with_ai,
    format_subtitles_srt,
    format_subtitles_txt,
    inspect_netscape_cookie_file,
    is_bilibili_url,
    merge_timeline_markdown,
    merge_authoritative_subtitles,
    normalize_video_url,
    polish_subtitles_with_ai,
    resolve_subtitle_source_code,
    run_pipeline,
    scan_local_cookie_files,
    scan_local_models,
    split_ocr_subtitle_and_screen,
)

_RUNTIME = get_shared_runtime()
BASE_DIR = _RUNTIME.data_dir
WEB_DIR = _RUNTIME.web_dir
RUNS_DIR = _RUNTIME.runs_dir
UPLOADS_DIR = RUNS_DIR / "_uploads"
INGEST_DIR = _RUNTIME.ingest_dir
POOL_CONFIG_PATH = _RUNTIME.pool_config_path
_POOL_CLIENT = _RUNTIME.pool_client
log = logging.getLogger("video_intel_extract.server")
_HARDWARE_LOCK = threading.Lock()
_HARDWARE_PROBE_CACHE: dict[str, Any] | None = None

_FAVICON_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">'
    '<rect width="32" height="32" rx="8" fill="#1d4ed8"/>'
    '<rect x="6" y="9" width="20" height="14" rx="3" fill="none" stroke="#ffffff" stroke-width="2"/>'
    '<path d="M13.5 13l6 3-6 3z" fill="#ffffff"/>'
    '</svg>'
)

ALLOWED_VIDEO_EXTS = {".mp4", ".mkv", ".webm", ".mov", ".avi"}
ALLOWED_SUB_EXTS = {".srt", ".vtt", ".json"}
ALLOWED_DOWNLOADS = {"timeline_report.md", "timeline.json", "subtitles.txt", "subtitles.srt"}
ALLOWED_QUALITIES = {"480p", "720p", "1080p", "best"}
ALLOWED_COOKIES = {"none", "chrome", "edge", "firefox", "opera", "brave"}
ALLOWED_BILI_CDNS = {"overseas", "cn", "native"}
ALLOWED_VLM_MODES = {"standard", "accessible_ad"}
ALLOWED_VLM_SOURCES = {"pool", "manual", "off"}
ALLOWED_COMMENT_SORTS = {"hot", "replies", "likes"}
ALLOWED_SUB_PRIORITIES = {"hard_first", "soft_first"}
ALLOWED_SUB_LANG_PREFS = {"zh_first", "original_en"}
ALLOWED_EXPORT_MODES = {"compact", "full"}
GENERIC_BLOCKED_PATH_PARTS = {".secrets", "token.json", "auth.json", ".env", "credentials.json", "client_secret.json"}
BLOCKED_PATHS_FILE = BASE_DIR / "blocked_paths.local.json"


def _clean_vlm_error_code(value: Any) -> str:
    return value if isinstance(value, str) and value in VLM_ERROR_CODES else ""


def load_blocked_paths(path: Path) -> set[str]:
    """加载本机受保护目录配置；文件存在但不可解析或结构非法时拒绝启动。"""
    if not path.exists():
        return set()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"受保护目录配置无效，拒绝启动: {path.name}") from exc
    if not isinstance(raw, list) or any(not isinstance(item, str) or not item.strip() for item in raw):
        raise RuntimeError(f"受保护目录配置结构非法，拒绝启动: {path.name}")
    return {item.strip().lower() for item in raw}


BLOCKED_PATH_PARTS = GENERIC_BLOCKED_PATH_PARTS | load_blocked_paths(BLOCKED_PATHS_FILE)
MAX_UPLOAD_BYTES = 2 * 1024 * 1024 * 1024  # 2 GiB
MAX_JSON_BYTES = 16 * 1024 * 1024  # 16 MiB
_JOB_ID_RE = re.compile(r"^[a-f0-9]{12}$")
_PRESERVED_MANIFEST_NAME = "preserved_manifest.json"
_PRESERVE_TTL_MS = 24 * 60 * 60 * 1000

_PRESERVE_LOCK = threading.Lock()
_REUSE_REFS: dict[str, int] = {}

_JOBS: dict[str, dict[str, Any]] = {}
_JOBS_LOCK = threading.Lock()
_SERIAL = ThreadPoolExecutor(max_workers=1, thread_name_prefix="extraction")


def _dispatch(uid, params):
    with _JOBS_LOCK:
        job = _JOBS[uid]
        if job["cancel_event"].is_set():
            return
        job["status"] = "running"
    _run_job(uid, params)

_UPLOADS: dict[str, dict[str, Any]] = {}
_UPLOADS_LOCK = threading.Lock()


def _safe_filename(name: str, fallback: str = "file.bin") -> str:
    base = Path(name or fallback).name
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", base).strip(" .")
    return cleaned or fallback


def _is_blocked_path(raw: str) -> bool:
    low = raw.lower()
    return any(part.lower() in low for part in BLOCKED_PATH_PARTS)


def _clamp_float(val: Any, default: float, lo: float, hi: float) -> float:
    try:
        num = float(val)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, num))


def _clamp_int(val: Any, default: int, lo: int, hi: int) -> int:
    try:
        num = int(round(float(val)))
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, num))


def _now_epoch_ms() -> int:
    return int(time.time() * 1000)


def _append_log_locked(job: dict[str, Any], stage: int, percent: int, message: str) -> None:
    """已持有 _JOBS_LOCK 时写入日志：整型纪元毫秒 ts_ms + 任务内全局递增 seq。"""
    now_ms = _now_epoch_ms()
    job["stage"] = stage
    job["percent"] = max(0, min(100, int(percent)))
    job["log_seq"] = int(job.get("log_seq") or 0) + 1
    logs = job.setdefault("logs", [])
    logs.append({
        "ts": time.strftime("%H:%M:%S", time.localtime(now_ms / 1000.0)),
        "ts_ms": now_ms,
        "seq": job["log_seq"],
        "stage": stage,
        "message": message,
    })
    if len(logs) > 240:
        job["logs"] = logs[-240:]


def _append_log(job_id: str, stage: int, percent: int, message: str) -> None:
    with _JOBS_LOCK:
        job = _JOBS.get(job_id)
        if not job:
            return
        _append_log_locked(job, stage, percent, message)


def _safe_media_relname(name: Any, allowed_exts: set[str]) -> str:
    """保留素材清单只接受纯文件名，拒绝路径分隔符与穿越。"""
    raw = str(name or "").strip()
    if not raw or raw in (".", "..") or "/" in raw or "\\" in raw or Path(raw).name != raw:
        return ""
    if Path(raw).suffix.lower() not in allowed_exts:
        return ""
    return raw


def _load_preserved_manifest(job_id: str) -> dict[str, Any] | None:
    """校验并解析 preserved_manifest.json；非法 job_id、路径穿越或文件缺失返回 None。"""
    if not _JOB_ID_RE.fullmatch(str(job_id or "")):
        return None
    path = RUNS_DIR / job_id / _PRESERVED_MANIFEST_NAME
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    video_file = _safe_media_relname(data.get("video_file"), ALLOWED_VIDEO_EXTS)
    if not video_file:
        return None
    subtitle_file = _safe_media_relname(data.get("subtitle_file"), ALLOWED_SUB_EXTS) if data.get("subtitle_file") else ""
    subtitle_file_en = _safe_media_relname(data.get("subtitle_file_en"), ALLOWED_SUB_EXTS) if data.get("subtitle_file_en") else ""
    soft_meta = data.get("soft_meta") if isinstance(data.get("soft_meta"), dict) else {}
    media_job_id = str(data.get("media_job_id") or job_id)
    if not _JOB_ID_RE.fullmatch(media_job_id):
        return None
    media_dir = RUNS_DIR / media_job_id / "_dl_tmp"
    if not (media_dir / video_file).is_file():
        return None
    if subtitle_file and not (media_dir / subtitle_file).is_file():
        subtitle_file = ""
    if subtitle_file_en and not (media_dir / subtitle_file_en).is_file():
        subtitle_file_en = ""
    try:
        created_at_ms = int(data.get("created_at_ms") or 0)
    except (TypeError, ValueError):
        created_at_ms = 0
    comments = data.get("comments") if isinstance(data.get("comments"), list) else []
    source_meta = data.get("source_meta") if isinstance(data.get("source_meta"), dict) else {}
    return {
        "video_file": video_file, "subtitle_file": subtitle_file, "subtitle_file_en": subtitle_file_en,
        "soft_meta": soft_meta, "media_job_id": media_job_id,
        "media_dir": media_dir, "created_at_ms": created_at_ms, "comments": comments, "source_meta": source_meta,
    }


def _write_preserved_manifest(job_dir: Path, video_file: str, subtitle_file: str, comments: list[Any],
                              source_meta: dict[str, Any] | None, media_job_id: str = "",
                              subtitle_file_en: str = "", soft_meta: dict[str, Any] | None = None) -> None:
    """原子写入保留素材清单；复用链（media_job_id）指向源目录并续期源清单。"""
    job_dir.mkdir(parents=True, exist_ok=True)
    manifest: dict[str, Any] = {
        "video_file": video_file,
        "subtitle_file": subtitle_file,
        "subtitle_file_en": subtitle_file_en,
        "soft_meta": soft_meta or {},
        "comments": comments,
        "source_meta": source_meta or {},
        "created_at_ms": _now_epoch_ms(),
    }
    if media_job_id and media_job_id != job_dir.name:
        manifest["media_job_id"] = media_job_id
    tmp = job_dir / ".preserved_manifest.tmp"
    tmp.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, job_dir / _PRESERVED_MANIFEST_NAME)
    if media_job_id and media_job_id != job_dir.name:
        src_dir = RUNS_DIR / media_job_id
        src_path = src_dir / _PRESERVED_MANIFEST_NAME
        try:
            src = json.loads(src_path.read_text(encoding="utf-8"))
            if isinstance(src, dict):
                src["created_at_ms"] = manifest["created_at_ms"]
                tmp2 = src_dir / ".preserved_manifest.tmp"
                tmp2.write_text(json.dumps(src, ensure_ascii=False), encoding="utf-8")
                os.replace(tmp2, src_path)
        except (OSError, ValueError):
            pass


def _collect_protected_job_ids_locked() -> set[str]:
    """已持有 _JOBS_LOCK：收集活跃/排队任务及 reuse_job_id 引用链，清扫时绝不误删。"""
    protected: set[str] = set()

    def protect(ref: str | None) -> None:
        current = str(ref or "")
        seen: set[str] = set()
        while current and _JOB_ID_RE.fullmatch(current) and current not in seen:
            seen.add(current)
            protected.add(current)
            try:
                data = json.loads((RUNS_DIR / current / _PRESERVED_MANIFEST_NAME).read_text(encoding="utf-8"))
            except (OSError, ValueError):
                break
            current = str(data.get("media_job_id") or "") if isinstance(data, dict) else ""

    for jid, job in _JOBS.items():
        if not isinstance(job, dict):
            continue
        status = str(job.get("status") or "")
        if job.get("busy") or status not in ("done", "error", "cancelled"):
            protected.add(jid)
            protect(job.get("reuse_job_id"))
    for ref in list(_REUSE_REFS.keys()):
        protect(ref)
    return protected


def _release_reuse_ref_locked(job: dict[str, Any] | None) -> None:
    if not isinstance(job, dict) or not job.get("_reuse_ref_held"):
        return
    job["_reuse_ref_held"] = False
    ref = str(job.get("reuse_job_id") or "")
    if not ref:
        return
    remain = int(_REUSE_REFS.get(ref, 0)) - 1
    if remain > 0:
        _REUSE_REFS[ref] = remain
    else:
        _REUSE_REFS.pop(ref, None)


def _cleanup_stale_preserved() -> int:
    """锁内收集保护集，锁外仅删除 created_at_ms 超过 24 小时且未被引用的保留素材。"""
    if not RUNS_DIR.is_dir():
        return 0
    now_ms = _now_epoch_ms()
    with _JOBS_LOCK:
        protected = _collect_protected_job_ids_locked()
        candidates: list[str] = []
        for entry in RUNS_DIR.iterdir():
            if not entry.is_dir() or not _JOB_ID_RE.fullmatch(entry.name):
                continue
            manifest = entry / _PRESERVED_MANIFEST_NAME
            if not manifest.is_file():
                continue
            try:
                data = json.loads(manifest.read_text(encoding="utf-8"))
                created = int(data.get("created_at_ms") or 0)
            except (OSError, ValueError, TypeError):
                continue
            if created and now_ms - created > _PRESERVE_TTL_MS and entry.name not in protected:
                candidates.append(entry.name)
    if not candidates:
        return 0
    removed = 0
    with _PRESERVE_LOCK:
        with _JOBS_LOCK:
            protected = _collect_protected_job_ids_locked()
            fresh: list[str] = []
            for jid in candidates:
                if jid in protected:
                    continue
                manifest = RUNS_DIR / jid / _PRESERVED_MANIFEST_NAME
                try:
                    data = json.loads(manifest.read_text(encoding="utf-8"))
                    created = int(data.get("created_at_ms") or 0)
                except (OSError, ValueError, TypeError):
                    continue
                if created and _now_epoch_ms() - created > _PRESERVE_TTL_MS:
                    fresh.append(jid)
        for jid in fresh:
            job_dir = RUNS_DIR / jid
            shutil.rmtree(job_dir / "_dl_tmp", ignore_errors=True)
            try:
                (job_dir / _PRESERVED_MANIFEST_NAME).unlink(missing_ok=True)
            except OSError:
                pass
            removed += 1
    return removed


def _run_job(job_id: str, params: dict[str, Any]) -> None:
    out_dir = RUNS_DIR / job_id
    dl_dir: Path | None = None
    temp_sub_path: Path | None = params.get("temp_sub_path")
    video_url: str = params.get("video_url") or ""
    reuse_id: str = str(params.get("reuse_job_id") or "")
    with _JOBS_LOCK:
        cancel_event: threading.Event | None = _JOBS.get(job_id, {}).get("cancel_event")
        vlm_skip_event: threading.Event | None = _JOBS.get(job_id, {}).get("vlm_skip_event")
    scale_pipeline = bool(video_url or reuse_id)
    gate = local_vision_gate()

    def progress_cb_stage0(event: dict[str, Any]) -> None:
        _append_log(job_id, event["stage"], event["percent"], event["message"])

    def progress_cb_pipeline(event: dict[str, Any]) -> None:
        with _JOBS_LOCK:
            job_ref = _JOBS.get(job_id)
            if job_ref is not None:
                if "ocr_device" in event:
                    job_ref["ocr_device"] = event["ocr_device"]
                for key in ("vlm_cooling_down", "can_skip_vlm", "vlm_skipped", "slow_warning"):
                    if key in event:
                        job_ref[key] = bool(event[key])
                if "vlm_error_code" in event:
                    job_ref["vlm_error_code"] = _clean_vlm_error_code(event["vlm_error_code"])
                if "eta_sec" in event:
                    job_ref["eta_sec"] = event["eta_sec"]
        pct = event["percent"]
        if scale_pipeline:
            pct = 20 + int(round((pct / 100.0) * 80))
        _append_log(job_id, event["stage"], pct, event["message"])

    video_path: Path | None = None
    local_sub_path: Path | None = params.get("sub_path")
    sub_path: Path | None = local_sub_path
    sub_path_en: Path | None = None
    soft_meta_in: dict[str, Any] = {}
    subtitle_local_upload = bool(local_sub_path)
    if local_sub_path:
        soft_meta_in = {"main_origin": "local_upload", "main_lang": ""}
    manifest_soft_meta: dict[str, Any] = dict(soft_meta_in)
    source_meta: dict[str, Any] | None = None
    comments_list: list[CommentItem] = []
    comment_note = ""
    stage0_sec = 0.0
    comment_sec = 0.0
    stage0_done = False
    reused_manifest: dict[str, Any] | None = None
    try:
        if reuse_id:
            reused_manifest = _load_preserved_manifest(reuse_id)
            if reused_manifest is None:
                raise RuntimeError("保留素材不存在或已过期")
            media_dir: Path = reused_manifest["media_dir"]
            video_path = media_dir / reused_manifest["video_file"]
            sub_path = media_dir / reused_manifest["subtitle_file"] if reused_manifest["subtitle_file"] else None
            sub_path_en = media_dir / reused_manifest["subtitle_file_en"] if reused_manifest["subtitle_file_en"] else None
            soft_meta_in = dict(reused_manifest.get("soft_meta") or {})
            subtitle_local_upload = str(soft_meta_in.get("main_origin") or "") == "local_upload"
            manifest_soft_meta = dict(soft_meta_in)
            source_meta = dict(reused_manifest.get("source_meta") or {}) or None
            if params.get("fallback_title") and source_meta is not None and not source_meta.get("title"):
                source_meta["title"] = params["fallback_title"]
            for row in reused_manifest.get("comments") or []:
                if isinstance(row, dict):
                    comments_list.append(CommentItem(**{
                        k: v for k, v in row.items() if k in CommentItem.__dataclass_fields__
                    }))
            comment_note = "复用保留热评，已跳过下载与评论抓取"
            _append_log(job_id, 1, 20, "[0/4] 已复用保留素材与热评，跳过下载，直接按新参数从抽帧阶段重跑。")
        elif video_url:
            out_dir.mkdir(parents=True, exist_ok=True)
            dl_dir = out_dir / "_dl_tmp"
            dl = download_video_with_ytdlp(
                url=video_url,
                out_dir=out_dir,
                quality=params["quality"],
                browser_cookies=params["browser_cookies"],
                cookies_file=params.get("cookies_file", ""),
                bili_cdn=params.get("bili_cdn", "overseas"),
                bili_threads=params.get("bili_threads", 8),
                cancel_event=cancel_event,
                progress_cb=progress_cb_stage0,
            )
            dl_dir = dl["dl_dir"]
            video_path = dl["video_path"]
            stage0_sec = float(dl.get("stage0_sec") or 0.0)
            dl_meta = dict(dl.get("soft_meta") or {})
            if local_sub_path is not None:
                sub_path = local_sub_path
                subtitle_local_upload = True
                sub_path_en = dl.get("sub_path_en")
                soft_meta_in = {
                    "main_origin": "local_upload", "main_lang": "",
                    "en_lang": dl_meta.get("en_lang", ""), "en_origin": dl_meta.get("en_origin", ""),
                    "en_source": dl_meta.get("en_source", ""),
                    "audio_is_en": dl_meta.get("audio_is_en"), "audio_lang": dl_meta.get("audio_lang", ""),
                }
            else:
                sub_path = dl.get("sub_path") if dl.get("sub_path") is not None else sub_path
                sub_path_en = dl.get("sub_path_en")
                soft_meta_in = dl_meta
                subtitle_local_upload = False
            manifest_soft_meta = dict(soft_meta_in)
            source_meta = dl.get("source_meta")
            stage0_done = bool(video_path is not None and dl_dir is not None and Path(video_path).is_file())
            if params.get("fallback_title") and source_meta and not source_meta.get("title"):
                source_meta["title"] = params["fallback_title"]
            if params.get("fetch_comments", True) and is_bilibili_url(video_url):
                comments_list, comment_sec, comment_note = fetch_bilibili_hot_comments(
                    url=video_url,
                    aid=dl.get("aid"),
                    max_comments=params.get("comment_limit", 25),
                    max_sub_replies=params.get("sub_reply_limit", 20),
                    comment_sort=params.get("comment_sort", "hot"),
                    cookies_file=params.get("cookies_file", ""),
                    browser_cookies=params.get("browser_cookies", "none"),
                    cancel_event=cancel_event,
                    progress_cb=progress_cb_stage0,
                )
            else:
                comment_note = ""

        if video_path is None:
            raise RuntimeError("未获取到有效视频输入")

        res = run_pipeline(
            video_path=video_path,
            out_dir=out_dir,
            sub_path=sub_path,
            sample_fps=params["fps"],
            diff_threshold=params["diff"],
            min_blur=params["blur"],
            batch_size=params["batch_size"],
            ocr_enabled=params.get("ocr_enabled", True),
            ocr_threads=params.get("ocr_threads", 4),
            ocr_device=params["ocr_device"],
            use_cls=params["use_cls"],
            ocr_max_width=params.get("ocr_max_width", 1280),
            vlm_url=params["vlm_url"],
            vlm_key=params["vlm_key"],
            vlm_model=params["vlm_model"],
            vlm_prompt_mode=params.get("vlm_prompt_mode", "standard"),
            vlm_no_think=params.get("vlm_no_think", True),
            vlm_source=params.get("vlm_source", "off"),
            pool_client=_POOL_CLIENT,
            source_meta=source_meta,
            comments=comments_list,
            stage0_sec=stage0_sec,
            comment_sec=comment_sec,
            subtitle_priority=params.get("subtitle_priority", "hard_first"),
            subtitle_lang_pref=params.get("subtitle_lang_pref", "zh_first"),
            sub_path_en=sub_path_en,
            soft_meta=soft_meta_in,
            subtitle_local_upload=subtitle_local_upload,
            dedup_rolling_subs=params.get("dedup_rolling_subs", True),
            remove_watermarks=params.get("remove_watermarks", True),
            corner_pixel_mask=params.get("corner_pixel_mask", True),
            export_mode=params.get("export_mode", "compact"),
            max_vlm_batches=params.get("max_vlm_batches", 16),
            cache_dir=RUNS_DIR / "_stage_cache",
            asr_language=params.get("asr_language", "auto"),
            vlm_skip_event=vlm_skip_event,
            cancel_event=cancel_event,
            progress_cb=progress_cb_pipeline,
            preset=params.get("preset", "balanced"),
            hwaccel=params.get("hwaccel", "off"),
            allow_local_vlm=bool(gate["allow_local_vlm"]),
            local_vlm_block_reason=str(gate["local_vlm_block_reason"]),
            game_coexist=bool(gate["game_coexist"]),
        )
        manifest_soft_meta = dict(res.get("soft_meta") or soft_meta_in or {})
        keyframes_ui = []
        for kf in res["keyframes"]:
            fname = Path(kf["frame_path"]).name
            keyframes_ui.append(
                {
                    **kf,
                    "filename": fname,
                    "frame_url": f"/api/jobs/{job_id}/frames/{fname}",
                }
            )
        with _JOBS_LOCK:
            job = _JOBS[job_id]
            if cancel_event is not None and cancel_event.is_set():
                raise JobCancelledError
            job["status"] = "done"
            job["stage"] = 4
            job["percent"] = 100
            job["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            job["vlm_cooling_down"] = False
            job["can_skip_vlm"] = False
            job["slow_warning"] = False
            job["eta_sec"] = None
            if (res.get("vision") or {}).get("vlm_skipped"):
                job["vlm_skipped"] = True
                job["vlm_error_code"] = ""
            job["result"] = {
                "version": res["version"],
                "ocr_backend": res["ocr_backend"],
                "source_meta": source_meta,
                "video_name": (source_meta or {}).get("title") or video_path.name,
                "keyframes": keyframes_ui,
                "vision": res["vision"],
                "subtitles_count": res["subtitles_count"],
                "soft_subtitles": res.get("soft_subtitles") or [],
                "soft_subtitles_en": res.get("soft_subtitles_en") or [],
                "soft_meta": res.get("soft_meta") or {},
                "hard_subtitles": res.get("hard_subtitles") or [],
                "asr_subtitles": res.get("asr_subtitles") or [],
                "asr": res.get("asr") or {},
                "raw_subtitles": res.get("raw_subtitles") or [],
                "polished_subtitles": res.get("polished_subtitles") or [],
                "primary_subtitle_source": res.get("primary_subtitle_source") or "暂无字幕",
                "primary_subtitle_source_code": res.get("primary_subtitle_source_code") or resolve_subtitle_source_code(
                    res.get("primary_subtitle_source") or "暂无字幕", res.get("raw_subtitles") or []),
                "sub_band": res.get("sub_band") or list(HARD_SUB_BAND),
                "comments": res.get("comments") or [],
                "comments_count": res.get("comments_count", 0),
                "comment_note": comment_note if (video_url or reuse_id) else "",
                "timings": res.get("timings") or {},
                "markdown": res["markdown"],
                "markdown_compact": res.get("markdown_compact") or res["markdown"],
                "markdown_full": res.get("markdown_full") or res["markdown"],
                "watermark_stats": res.get("watermark_stats") or {"removed_count": 0, "samples": []},
                "md_url": f"/api/jobs/{job_id}/download/timeline_report.md",
                "json_url": f"/api/jobs/{job_id}/download/timeline.json",
                "sub_txt_url": f"/api/jobs/{job_id}/download/subtitles.txt",
                "sub_srt_url": f"/api/jobs/{job_id}/download/subtitles.srt",
            }
    except JobCancelledError:
        with _JOBS_LOCK:
            job = _JOBS.get(job_id)
            if job:
                job["status"] = "cancelled"
                job["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                job["error"] = ""
                job["vlm_cooling_down"] = False
                job["vlm_error_code"] = ""
                job["can_skip_vlm"] = False
                job["slow_warning"] = False
                _append_log_locked(job, job.get("stage", 0), job.get("percent", 0), "任务已被用户中止。")
    except Exception as exc:
        with _JOBS_LOCK:
            job = _JOBS.get(job_id)
            if job:
                cancelled = bool(cancel_event and cancel_event.is_set())
                job["status"] = "cancelled" if cancelled else "error"
                if cancelled:
                    job["vlm_error_code"] = ""
                job["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                job["vlm_cooling_down"] = False
                job["can_skip_vlm"] = False
                job["slow_warning"] = False
                # 不将上游异常中的签名地址、请求头或私有路径回显到浏览器。
                job["error"] = "" if cancelled else f"任务未完成（{type(exc).__name__}），请检查来源与网络连接"
                _append_log_locked(job, job.get("stage", 0), job.get("percent", 0), job["error"] or "已中止任务")
    finally:
        with _JOBS_LOCK:
            job_ref = _JOBS.get(job_id)
            preserve_requested = bool(job_ref and job_ref.get("preserve_media"))
            status_now = str(job_ref.get("status") or "") if job_ref else ""
        preserved_ok = False
        if preserve_requested:
            try:
                if reused_manifest is not None:
                    _write_preserved_manifest(
                        RUNS_DIR / job_id, reused_manifest["video_file"], reused_manifest["subtitle_file"],
                        [asdict(c) for c in comments_list], source_meta, reused_manifest["media_job_id"],
                        subtitle_file_en=reused_manifest.get("subtitle_file_en", ""),
                        soft_meta=manifest_soft_meta or reused_manifest.get("soft_meta") or {},
                    )
                    preserved_ok = True
                elif stage0_done and dl_dir is not None and video_path is not None and dl_dir.is_dir() and video_path.is_file():
                    video_rel = video_path.resolve().relative_to(dl_dir.resolve()).as_posix()
                    sub_rel = ""
                    sub_rel_en = ""
                    for _p, _is_en in ((sub_path, False), (sub_path_en, True)):
                        if _p is None or not Path(_p).is_file():
                            continue
                        try:
                            _rel = Path(_p).resolve().relative_to(dl_dir.resolve()).as_posix()
                        except ValueError:
                            continue
                        if _is_en:
                            sub_rel_en = _rel
                        else:
                            sub_rel = _rel
                    video_name = _safe_media_relname(video_rel, ALLOWED_VIDEO_EXTS)
                    sub_name = _safe_media_relname(sub_rel, ALLOWED_SUB_EXTS) if sub_rel else ""
                    sub_name_en = _safe_media_relname(sub_rel_en, ALLOWED_SUB_EXTS) if sub_rel_en else ""
                    if video_name:
                        _write_preserved_manifest(
                            out_dir, video_name, sub_name, [asdict(c) for c in comments_list], source_meta,
                            subtitle_file_en=sub_name_en, soft_meta=manifest_soft_meta or soft_meta_in,
                        )
                        preserved_ok = True
            except (OSError, ValueError):
                preserved_ok = False
        with _JOBS_LOCK:
            job = _JOBS.get(job_id)
            if job is not None:
                job["preserved"] = bool(preserved_ok)
                job["can_reconfig"] = bool(preserved_ok and status_now == "cancelled")
                job["slow_warning"] = False
                current_percent = int(job.get("percent", 0) or 0)
                current_stage = int(job.get("stage", 0) or 0)
            else:
                current_percent, current_stage = 0, 0
        if preserved_ok:
            _append_log(job_id, current_stage or 1, current_percent,
                        "已保留本次下载视频与热评，修改参数后点击开始提取将直接跳过下载从抽帧重跑。")
        elif preserve_requested and dl_dir is not None and dl_dir.exists():
            try:
                shutil.rmtree(dl_dir, ignore_errors=True)
                _append_log(job_id, current_stage or 4, current_percent,
                            "阶段 0 下载尚未完成，未保留临时素材，已清理临时下载原视频。")
            except OSError:
                pass
        elif dl_dir is not None and (params.get("auto_cleanup_video", True) or status_now != "done"):
            try:
                if dl_dir.exists():
                    shutil.rmtree(dl_dir, ignore_errors=True)
                    _append_log(job_id, 4, 100 if status_now == "done" else current_percent,
                                "已自动清理临时下载原视频，仅保留关键帧与报告。")
            except OSError:
                pass
        if temp_sub_path is not None and temp_sub_path.exists():
            try:
                temp_sub_path.unlink(missing_ok=True)
            except OSError:
                pass
        with _JOBS_LOCK:
            _release_reuse_ref_locked(_JOBS.get(job_id))
        try:
            _cleanup_stale_preserved()
        except Exception:
            pass


def _active_jobs():
    with _JOBS_LOCK:
        return sum(bool(job.get("busy")) or job["status"] in ("queued", "running", "cancelling") for job in _JOBS.values())


def _enqueue_job_locked(params: dict[str, Any], has_stage0: bool, *, init_stage: int | None = None,
                        initial_message: str = "") -> str:
    job_id = uuid.uuid4().hex[:12]
    resolved_stage = (0 if has_stage0 else 1) if init_stage is None else int(init_stage)
    job = {
        "job_id": job_id,
        "remote": params.get("remote", False),
        "status": "queued",
        "label": params.get("video_url", "").split("?")[0][:140] or "本地视频",
        "has_stage0": has_stage0,
        "stage": resolved_stage,
        "percent": 1,
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "finished_at": None,
        "error": "",
        "logs": [],
        "log_seq": 0,
        "result": None,
        "cancel_event": threading.Event(),
        "vlm_skip_event": threading.Event(),
        "vlm_cooling_down": False,
        "vlm_error_code": "",
        "can_skip_vlm": False,
        "vlm_skipped": False,
        "slow_warning": False,
        "eta_sec": None,
        "preserved": False,
        "can_reconfig": False,
        "reuse_job_id": str(params.get("reuse_job_id") or ""),
        "_reuse_ref_held": bool(params.get("_reuse_ref_held")),
    }
    message = initial_message or (
        "任务已创建，准备抓取链接与字幕..." if has_stage0 else "任务已创建，跳过 [0/4] 并启动本地抽帧管线..."
    )
    _append_log_locked(job, resolved_stage, 1, message)
    _JOBS[job_id] = job
    _SERIAL.submit(_dispatch, job_id, params)
    return job_id


def _enqueue_job(params: dict[str, Any], has_stage0: bool, *, init_stage: int | None = None,
                 initial_message: str = "") -> str:
    with _JOBS_LOCK:
        return _enqueue_job_locked(params, has_stage0, init_stage=init_stage, initial_message=initial_message)


def _load_ingest_entry(filename: str) -> dict[str, Any]:
    safe = _safe_filename(filename, "")
    target = (INGEST_DIR / safe).resolve()
    if not safe or not target.is_relative_to(INGEST_DIR.resolve()) or not target.is_file():
        raise FileNotFoundError("找不到指定的 B 站待处理队列条目")
    return json.loads(target.read_text(encoding="utf-8"))


_ALLOWED_ORIGIN_RE = re.compile(
    r"^(?:https?://(?:127\.0\.0\.1|localhost)(?::\d{1,5})?|chrome-extension://[a-p]{32}|chrome-extension://[A-Za-z0-9_-]{8,64})$",
    re.I,
)


def _allowed_cors_origin(origin: str) -> bool:
    raw = str(origin or "").strip()
    if not raw:
        return True
    return bool(_ALLOWED_ORIGIN_RE.fullmatch(raw))


def _import_cookie_bytes_to_local(payload_bytes: bytes) -> dict[str, Any]:
    """校验 Netscape cookies.txt 字节并原子写入本地忽略文件 cookies.txt（严禁回显原文）。"""
    if not payload_bytes or len(payload_bytes) > MAX_COOKIE_FILE_BYTES:
        return {"ok": False, "status": 400, "error": "cookies.txt 为空或超过 5 MB 限制"}
    tmp_path = BASE_DIR / ".cookies_import_tmp.txt"
    dst_path = BASE_DIR / "cookies.txt"
    try:
        tmp_path.write_bytes(payload_bytes)
        check = inspect_netscape_cookie_file(tmp_path)
        if not check["valid_netscape"]:
            tmp_path.unlink(missing_ok=True)
            return {"ok": False, "status": 400, "error": check["error"] or "文件内容不是有效的 Netscape cookies.txt 格式"}
        tmp_path.replace(dst_path)
    except OSError as exc:
        tmp_path.unlink(missing_ok=True)
        return {"ok": False, "status": 500, "error": f"保存 cookies.txt 失败: {exc}"}
    return {
        "ok": True,
        "status": 200,
        "path": str(dst_path.resolve()),
        "filename": "cookies.txt",
        "has_bilibili": bool(check["has_bilibili"]),
        "has_sessdata": bool(check["has_sessdata"]),
        "sessdata_valid": bool(check["sessdata_valid"]),
    }


_LOCAL_HOST = re.compile(r"(?:127\.0\.0\.1|localhost|\[::1\])(?::\d{1,5})?", re.I)
_TS_ORIGIN = re.compile(r"https://(?:[a-z0-9-]+\.)+ts\.net(?::\d{1,5})?", re.I)
_PROXY_FIELDS = {"forwarded", "x-real-ip", "via", "x-original-host"}
_STATIC = {
    "/manifest.webmanifest": "application/manifest+json",
    "/sw.js": "text/javascript; charset=utf-8",
    "/icon-192.png": "image/png",
    "/icon-512.png": "image/png",
}
_SESSION_NAME = "__Host-vie"
_SESSION_SECONDS = 12 * 3600


class AccessGate:
    """每个服务进程独立的会话，只在内存中保存，重启立即失效。"""
    def __init__(self, token="", origins=()):
        self.token = token.encode()
        self.origins = frozenset(origins)
        self.sessions = {}
        self.lock = threading.Lock()

    def valid(self, candidate):
        return bool(self.token) and secrets.compare_digest(candidate.encode(), self.token)

    def issue(self):
        now = time.monotonic()
        session = secrets.token_urlsafe(32)
        with self.lock:
            self.sessions = {key: expiry for key, expiry in self.sessions.items() if expiry > now}
            if len(self.sessions) >= 128:
                self.sessions.pop(next(iter(self.sessions)))
            self.sessions[session] = now + _SESSION_SECONDS
        return (f"{_SESSION_NAME}={session}; Path=/; Max-Age={_SESSION_SECONDS}; "
                "HttpOnly; SameSite=Lax; Secure")

    def signed_in(self, header):
        jar = SimpleCookie()
        try:
            jar.load(header)
        except CookieError:
            return False
        session = jar.get(_SESSION_NAME)
        with self.lock:
            return bool(session and self.sessions.get(session.value, 0) > time.monotonic())


def _remote_result(value):
    """远端只需要文件名和同源资源地址，不应带出本机目录。"""
    if isinstance(value, dict):
        return {k: Path(v).name if k in ("video", "frame_path") and isinstance(v, str)
                else _remote_result(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_remote_result(item) for item in value]
    return value


def _hardware_probe(refresh: bool = False) -> dict[str, Any]:
    global _HARDWARE_PROBE_CACHE
    with _HARDWARE_LOCK:
        if _HARDWARE_PROBE_CACHE is None or refresh:
            _HARDWARE_PROBE_CACHE = detect_hardware_profile()
        return copy.deepcopy(_HARDWARE_PROBE_CACHE)


def _hardware_payload(refresh: bool = False) -> dict[str, Any]:
    probe = _hardware_probe(refresh=refresh)
    preferences = load_hardware_preferences(BASE_DIR)
    adapter = probe.get("adapter") or {}
    recommendation = build_recommendation(
        float(probe.get("vram_gib") or 0.0),
        is_discrete=bool(probe.get("is_discrete")),
        game_coexist=bool(preferences.get("game_coexist")),
        adapter_name=str(adapter.get("name") or ""),
        vendor_id=adapter.get("vendor_id"),
        manual_override=str((probe.get("verification") or {}).get("confirmed_by") or "") == "manual",
    )
    profile = copy.deepcopy(probe)
    profile["tier"] = recommendation["tier"]
    profile["recommendation"] = recommendation
    profile["game_coexist"] = bool(preferences.get("game_coexist"))
    state = effective_hardware_state(profile, preferences)
    return {
        "ok": True, "profile": profile, "recommendation": recommendation,
        "preferences": preferences, **state,
    }


def local_vision_gate(refresh: bool = False) -> dict[str, Any]:
    payload = _hardware_payload(refresh=refresh)
    return {key: payload[key] for key in (
        "auto_tier", "manual_tier", "effective_tier", "game_coexist",
        "allow_local_vlm", "local_vlm_block_reason",
    )}


def parse_common_params(body: dict[str, Any], remote: bool = False) -> dict[str, Any]:
    """把请求体规整为任务参数；Web 与无头 MCP 入口共用。"""
    vlm_enabled = bool(body.get("vlm_enabled", False))
    raw_vlm_source = str(body.get("vlm_source") or "").strip().lower()
    if raw_vlm_source in ALLOWED_VLM_SOURCES:
        vlm_source = raw_vlm_source
    elif _POOL_CLIENT.available_nodes(capability="vision"):
        vlm_source = "pool"
    elif vlm_enabled:
        vlm_source = "manual"
    else:
        vlm_source = "off"
    quality = str(body.get("quality") or "720p").strip().lower()
    if quality not in ALLOWED_QUALITIES:
        quality = "720p"
    browser_cookies = str(body.get("browser_cookies") or "none").strip().lower()
    if browser_cookies not in ALLOWED_COOKIES:
        browser_cookies = "none"
    bili_cdn = str(body.get("bili_cdn") or "overseas").strip().lower()
    if bili_cdn not in ALLOWED_BILI_CDNS:
        bili_cdn = "overseas"
    cookies_file = str(body.get("cookies_file") or "").strip()
    vlm_prompt_mode = str(body.get("vlm_prompt_mode") or "standard").strip().lower()
    if vlm_prompt_mode not in ALLOWED_VLM_MODES:
        vlm_prompt_mode = "standard"
    comment_sort = str(body.get("comment_sort") or "hot").strip().lower()
    if comment_sort not in ALLOWED_COMMENT_SORTS:
        comment_sort = "hot"
    subtitle_priority = str(body.get("subtitle_priority") or "hard_first").strip().lower()
    if subtitle_priority not in ALLOWED_SUB_PRIORITIES:
        subtitle_priority = "hard_first"
    subtitle_lang_pref = str(body.get("subtitle_lang_pref") or "zh_first").strip().lower()
    if subtitle_lang_pref not in ALLOWED_SUB_LANG_PREFS:
        subtitle_lang_pref = "zh_first"
    export_mode = str(body.get("export_mode") or "compact").strip().lower()
    if export_mode not in ALLOWED_EXPORT_MODES:
        export_mode = "compact"
    preset = str(body.get("preset") or "balanced").strip().lower()
    if preset not in ("fast", "balanced", "fine", "custom"):
        preset = "balanced"
    hwaccel = str(body.get("hwaccel") or "off").strip().lower()
    if hwaccel not in ("off", "d3d11va", "cuda"):
        hwaccel = "off"
    gate = local_vision_gate()
    params = {
        "remote": remote,
        "fps": _clamp_float(body.get("fps"), 1.0, 0.2, 6.0),
        "diff": _clamp_float(body.get("diff"), 0.12, 0.01, 0.8),
        "blur": _clamp_float(body.get("blur"), 35.0, 0.0, 500.0),
        "batch_size": _clamp_int(body.get("batch_size"), 4, 1, 9),
        "max_vlm_batches": _clamp_int(body.get("max_vlm_batches"), 16, 4, 40),
        "ocr_enabled": bool(body.get("ocr_enabled", True)),
        "ocr_device": body.get("ocr_device") if body.get("ocr_device") in ("cpu", "gpu") else "auto",
        "use_cls": body.get("use_cls") is True,
        "ocr_threads": _clamp_int(body.get("ocr_threads"), 4, 0, 12),
        "ocr_max_width": _clamp_int(body.get("ocr_max_width"), 1280, 640, 2560),
        "fetch_comments": bool(body.get("fetch_comments", True)),
        "comment_limit": _clamp_int(body.get("comment_limit"), 25, 1, 50),
        "sub_reply_limit": _clamp_int(body.get("sub_reply_limit"), 20, 0, 100),
        "comment_sort": comment_sort,
        "quality": quality,
        "bili_cdn": bili_cdn,
        "bili_threads": _clamp_int(body.get("bili_threads"), 8, 1, 16),
        "auto_cleanup_video": bool(body.get("auto_cleanup_video", True)),
        "browser_cookies": browser_cookies,
        "cookies_file": cookies_file,
        "vlm_url": str(body.get("vlm_url") or "http://127.0.0.1:1234/v1").strip() if (vlm_source == "manual" or vlm_enabled) else "",
        "vlm_key": str(body.get("vlm_key") or "lm-studio").strip(),
        "vlm_model": str(body.get("vlm_model") or "qwen3.5-9b").strip(),
        "vlm_prompt_mode": vlm_prompt_mode,
        "vlm_no_think": bool(body.get("vlm_no_think", True)),
        "vlm_source": vlm_source,
        "subtitle_priority": subtitle_priority,
        "subtitle_lang_pref": subtitle_lang_pref,
        "dedup_rolling_subs": bool(body.get("dedup_rolling_subs", True)),
        "remove_watermarks": bool(body.get("remove_watermarks", True)),
        "corner_pixel_mask": bool(body.get("corner_pixel_mask", True)),
        "export_mode": export_mode,
        "preset": preset,
        "hwaccel": hwaccel,
        "allow_local_vlm": bool(gate["allow_local_vlm"]),
        "local_vlm_block_reason": str(gate["local_vlm_block_reason"]),
        "game_coexist": bool(gate["game_coexist"]),
    }
    return params


_parse_common_params = parse_common_params


class HaTldwHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True
    request_queue_size = 128

    def server_bind(self):
        if not hasattr(socket, 'SO_EXCLUSIVEADDRUSE'):
            return super().server_bind()
        # Windows 的 SO_REUSEADDR 可能抢占已有监听，独占绑定优先。
        self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        self.allow_reuse_address = False
        try:
            super().server_bind()
        finally:
            self.allow_reuse_address = True

    def handle_error(self, request, client_address):
        if not isinstance(sys.exc_info()[1], (BrokenPipeError, ConnectionResetError, ConnectionAbortedError)):
            super().handle_error(request, client_address)


def _assert_listener_queue(listener: HaTldwHTTPServer) -> None:
    if listener.request_queue_size < 128:
        raise RuntimeError("HTTP 监听队列小于 128，拒绝启动")


# 旧名保留给已有调用方；实现与队列配置均以 HaTldwHTTPServer 为准。
LocalHTTPServer = HaTldwHTTPServer


class VideoIntelHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 60

    def handle_one_request(self):
        # 限制空闲 keep-alive，读取上传正文前恢复原超时。
        self.connection.settimeout(12)
        super().handle_one_request()

    def parse_request(self):
        self.connection.settimeout(self.timeout)
        return super().parse_request()

    def log_message(self, format: str, *args: Any) -> None:
        return

    def _origin_allowed(self, origin):
        return _allowed_cors_origin(origin) or origin in self.server.gate.origins

    def _cors_headers_if_allowed(self):
        origin = self.headers.get("Origin", "")
        if origin and self._origin_allowed(origin):
            return {"Access-Control-Allow-Origin": origin, "Vary": "Origin"}
        return {}

    def _deny(self, status, message):
        self.close_connection = True
        if self.command == "POST" and not getattr(self, "_body_consumed", False):
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except (TypeError, ValueError):
                length = -1
            # Drain small rejected JSON bodies so Windows does not reset the socket before the 4xx arrives.
            if 0 < length <= 65536:
                try:
                    self.rfile.read(length)
                    self._body_consumed = True
                except OSError:
                    pass
        self._send_json({"ok": False, "error": message}, status)
        return False

    def _check_origin_guard(self, path: str) -> bool:
        gate = self.server.gate
        host = self.headers.get("Host", "").lower()
        origin = self.headers.get("Origin", "")
        if len(self.headers.get_all("Host", [])) != 1 or len(self.headers.get_all("Origin", [])) > 1:
            return self._deny(400, "请求来源不明确")
        if self.command == "POST" and self.headers.get("Sec-Fetch-Site") == "cross-site" and not origin:
            return self._deny(403, "缺少可信来源")
        if not self._origin_allowed(origin):
            return self._deny(403, "来源未授权")
        local_host = bool(_LOCAL_HOST.fullmatch(host))
        if not local_host and "https://" + host not in gate.origins:
            return self._deny(403, "主机未授权")
        forwarded = any(name.lower().startswith(("x-forwarded-", "tailscale-"))
                        or name.lower() in _PROXY_FIELDS for name in self.headers)
        self.remote = (forwarded or not local_host or origin in gate.origins
                       or not ipaddress.ip_address(self.client_address[0]).is_loopback)
        if (self.headers.get("Transfer-Encoding") or len(self.headers.get_all("Content-Length", [])) > 1
                or not re.fullmatch(r"[0-9]{1,10}", self.headers.get("Content-Length", "0"))):
            return self._deny(400, "请求体格式不支持")
        if not self.remote:
            return True
        if not gate.token:
            return self._deny(403, "服务未启用远程访问")
        if self.command == "OPTIONS":
            return True
        query = parse_qs(urlparse(self.path).query)
        auth = self.headers.get("Authorization", "")
        bearer = auth.startswith("Bearer ") and gate.valid(auth[7:])
        if self.command == "GET" and path in ("/", "/index.html") and "token" in query:
            if not gate.valid(query["token"][0]):
                return self._deny(401, "解锁失败")
            safe = urlencode({k: query[k][0] for k in ("url", "text", "title") if k in query})
            self._send_bytes(b"", "text/plain", 303, {
                "Location": "/" + ("?" + safe if safe else ""), "Set-Cookie": gate.issue()})
            return False
        if self.command == "POST" and path == "/unlock":
            self.close_connection = True
            if not bearer:
                return self._deny(401, "解锁失败")
            self._send_bytes(b"", "text/plain", 204, {"Set-Cookie": gate.issue()})
            return False
        if not bearer and not gate.signed_in(self.headers.get("Cookie", "")):
            if self.command == "GET" and path in ("/", "/index.html"):
                self._send_bytes((WEB_DIR / "unlock.html").read_bytes(), "text/html; charset=utf-8", 401)
                return False
            return self._deny(401, "请重新解锁")
        if self.command == "POST" and not bearer and origin not in gate.origins:
            return self._deny(403, "请从已授权的 HTTPS 地址提交")
        resource = re.match(r"/api/(?:tasks|jobs)/([a-f0-9]{12})(?:/|$)", path)
        if resource:
            with _JOBS_LOCK:
                allowed = _JOBS.get(resource[1], {}).get("remote", False)
            if not allowed:
                return self._deny(404, "任务不存在")
        if path.startswith(("/api/cookies/", "/api/ingest/")) or (
                self.command == "POST" and path.startswith("/api/pool")):
            return self._deny(403, "仅限本机管理")
        return True

    def do_OPTIONS(self) -> None:
        origin = self.headers.get("Origin", "")
        if not origin:
            self._deny(403, "缺少来源")
            return
        if not self._check_origin_guard(urlparse(self.path).path):
            return
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", origin)
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization")
        self.send_header("Access-Control-Max-Age", "600")
        self.send_header("Vary", "Origin")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _send_bytes(
        self,
        body: bytes,
        content_type: str,
        status: int = 200,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        if status >= 400 and self.command == "POST":
            if not getattr(self, "_body_consumed", False):
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                except (TypeError, ValueError):
                    length = -1
                if 0 < length <= 65536:
                    try:
                        self.rfile.read(length)
                        self._body_consumed = True
                    except OSError:
                        pass
            self.close_connection = True
        self.send_response(status)
        if self.close_connection:
            self.send_header("Connection", "close")
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("X-Content-Type-Options", "nosniff")
        for k, v in self._cors_headers_if_allowed().items():
            self.send_header(k, v)
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        if body:
            self.wfile.write(body)

    def _send_json(self, payload: dict[str, Any], status: int = 200) -> None:
        if getattr(self, "remote", False):
            payload = _remote_result(payload)
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send_bytes(raw, "application/json; charset=utf-8", status=status)

    def _read_json_body(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length") or "0")
        if length < 0 or length > MAX_JSON_BYTES:
            self.close_connection = True
            raise ValueError("请求体体积超出限制")
        raw = self.rfile.read(length) if length > 0 else b"{}"
        self._body_consumed = True
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("JSON 顶层必须是对象")
        if self.remote:
            forbidden = ("video_path", "subtitle_path", "cookies_file", "cookies", "ingest_file",
                         "vlm_url", "vlm_key", "api_key", "vlm_enabled", "reuse_job_id")
            if (any(data.get(k) for k in forbidden) or str(data.get("vlm_source", "")).strip().lower() == "manual"
                    or data.get("browser_cookies") not in (None, "", "none")):
                raise PermissionError
            if data.get("video_url"):
                url = urlparse(normalize_video_url(data["video_url"]))
                if (url.hostname not in {"b23.tv", "bilibili.com", "www.bilibili.com",
                        "m.bilibili.com", "youtu.be", "youtube.com", "www.youtube.com",
                        "m.youtube.com"} or url.username is not None or url.port is not None
                        or "\\" in url.netloc or not url.path.strip("/")):
                    raise PermissionError
            data["auto_cleanup_video"] = True
        return data

    def _serve_layer_asset(self, folder: str, filename: str, mime: str) -> None:
        base = (WEB_DIR / folder).resolve()
        target = (base / filename).resolve()
        if (base.parent != WEB_DIR.resolve() or target.parent != base or not target.is_file()):
            self._send_json({"ok": False, "error": "资源不存在"}, status=404)
            return
        self._send_bytes(target.read_bytes(), mime, status=200)

    def _serve_static(self, rel_name: str, mime: str) -> None:
        target = (WEB_DIR / rel_name).resolve()
        if not target.is_relative_to(WEB_DIR.resolve()) or not target.is_file():
            self._send_json({"ok": False, "error": "资源不存在"}, status=404)
            return
        self._send_bytes(target.read_bytes(), mime, status=200)

    def _parse_common_params(self, body: dict[str, Any]) -> dict[str, Any]:
        return parse_common_params(body, self.remote)

    def _ocr_device(self):
        with _JOBS_LOCK:
            for job in reversed(_JOBS.values()):
                if job.get("ocr_device") and job["stage"] == 2 and job["status"] == "running":
                    return job["ocr_device"]
        return getattr(self.server, "ocr_device", "CPU")

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = unquote(parsed.path)
        if not self._check_origin_guard(path):
            return

        if path in _STATIC:
            self._serve_static(path[1:], _STATIC[path])
            return
        if path == "/" or path == "/index.html":
            self._serve_static("index.html", "text/html; charset=utf-8")
            return
        if path == "/app.css":
            self._serve_static("app.css", "text/css; charset=utf-8")
            return
        if path == "/app.js":
            self._serve_static("app.js", "text/javascript; charset=utf-8")
            return
        style_match = re.fullmatch(r"/styles/([a-z0-9-]+\.css)", path)
        if style_match:
            self._serve_layer_asset("styles", style_match.group(1), "text/css; charset=utf-8")
            return
        module_match = re.fullmatch(r"/modules/([a-z0-9-]+\.js)", path)
        if module_match:
            self._serve_layer_asset("modules", module_match.group(1), "text/javascript; charset=utf-8")
            return
        if path == "/favicon.ico" or path == "/favicon.svg":
            self._send_bytes(_FAVICON_SVG.encode("utf-8"), "image/svg+xml; charset=utf-8", status=200)
            return

        if path == "/api/queue":
            with _JOBS_LOCK:
                rows = [{k: job.get(k) for k in ("job_id","label","status","percent","created_at")}
                        for job in _JOBS.values() if not self.remote or job.get("remote")]
            self._send_json({"ok": True, "rows": rows})
            return

        if path == "/api/health":
            self._send_json(
                {
                    "ok": True,
                    "version": APP_VERSION,
                    "remote": self.remote,
                    "active_jobs": _active_jobs(),
                    "ocr_backend": OCR_BACKEND,
                    "ocr_device": self._ocr_device(),
                    "ytdlp_available": YTDLP_AVAILABLE,
                    "ffmpeg_available": bool(shutil.which("ffmpeg")),
                    "default_vlm_url": "http://127.0.0.1:1234/v1",
                    "default_vlm_model": "qwen3.5-9b",
                }
            )
            return

        if path == "/api/pool":
            cfg = load_pool_config(POOL_CONFIG_PATH)
            safe = sanitize_pool_for_api(cfg, _POOL_CLIENT.get_cooldowns_snapshot())
            if self.remote:
                safe = {k: safe[k] for k in ("enabled_count", "vision_enabled_count", "available_count", "vision_available_count", "asr_enabled_count", "asr_available_count", "retry_after_sec") if k in safe}
            self._send_json({"ok": True, **safe})
            return

        if path == "/api/hardware":
            if self.remote:
                self._deny(403, "硬件探测仅限本机")
                return
            query = parse_qs(parsed.query)
            refresh = str(query.get("refresh", ["0"])[0]).lower() in ("1", "true", "yes")
            self._send_json(_hardware_payload(refresh=refresh))
            return

        if path == "/api/models/status":
            self._send_json({"ok": True, **scan_local_models()})
            return

        if path == "/api/cookies/scan":
            items = scan_local_cookie_files(BASE_DIR)
            self._send_json({"ok": True, "count": len(items), "items": items})
            return

        if path == "/api/ingest/bilibili":
            INGEST_DIR.mkdir(parents=True, exist_ok=True)
            files = sorted(INGEST_DIR.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
            items = []
            for fp in files[:30]:
                try:
                    data = json.loads(fp.read_text(encoding="utf-8"))
                    items.append(
                        {
                            "file": fp.name,
                            "bvid": data.get("bvid", ""),
                            "title": data.get("title", ""),
                            "url": data.get("url", ""),
                            "received_at": data.get("received_at", ""),
                        }
                    )
                except (OSError, json.JSONDecodeError):
                    continue
            self._send_json({"ok": True, "queued_count": len(files), "items": items})
            return

        m_job = re.fullmatch(r"/api/(?:jobs|tasks)/([a-f0-9]{12})", path)
        if m_job:
            job_id = m_job.group(1)
            with _JOBS_LOCK:
                job = _JOBS.get(job_id)
                if job:
                    clean_job = {k: v for k, v in job.items()
                                 if k not in ("cancel_event", "vlm_skip_event") and not k.startswith("_")}
                    clean_job.setdefault("vlm_cooling_down", False)
                    clean_job.setdefault("can_skip_vlm", False)
                    clean_job.setdefault("vlm_skipped", False)
                    clean_job.setdefault("preserved", False)
                    clean_job.setdefault("can_reconfig", False)
                    clean_job.setdefault("slow_warning", False)
                    clean_job.setdefault("eta_sec", None)
                    clean_job.setdefault("has_stage0", False)
                    clean_job["vlm_error_code"] = _clean_vlm_error_code(clean_job.get("vlm_error_code"))
                    current_status = str(job.get("status") or "")
                    clean_job["vlm_cooling_down"] = bool(clean_job.get("vlm_cooling_down")) and current_status == "running"
                    clean_job["can_skip_vlm"] = bool(current_status == "running" and job.get("stage") == 3 and not clean_job.get("vlm_skipped"))
                    snapshot = json.loads(json.dumps(clean_job, ensure_ascii=False))
                else:
                    snapshot = None
            if not snapshot:
                self._send_json({"ok": False, "error": "任务不存在"}, status=404)
                return
            self._send_json({"ok": True, **snapshot})
            return

        m_frame = re.fullmatch(r"/api/jobs/([a-f0-9]{12})/frames/([A-Za-z0-9._-]+)", path)
        if m_frame:
            job_id, fname = m_frame.group(1), m_frame.group(2)
            base_frames = (RUNS_DIR / job_id / "frames").resolve()
            target = (base_frames / fname).resolve()
            if not target.is_relative_to(base_frames) or not target.is_file():
                self._send_json({"ok": False, "error": "图片不存在"}, status=404)
                return
            mime = mimetypes.guess_type(target.name)[0] or "image/jpeg"
            self._send_bytes(target.read_bytes(), mime, status=200)
            return

        m_dl = re.fullmatch(r"/api/jobs/([a-f0-9]{12})/download/([A-Za-z0-9._-]+)", path)
        if m_dl:
            job_id, fname = m_dl.group(1), m_dl.group(2)
            if fname not in ALLOWED_DOWNLOADS:
                self._send_json({"ok": False, "error": "不允许下载该文件"}, status=403)
                return
            base_job = (RUNS_DIR / job_id).resolve()
            if fname == "timeline_report.md":
                qs = parse_qs(parsed.query)
                req_mode = str((qs.get("mode") or [""])[0]).strip().lower()
                if req_mode == "compact" and (base_job / "timeline_report_compact.md").is_file():
                    target_md = base_job / "timeline_report_compact.md"
                    self._send_bytes(
                        target_md.read_bytes(),
                        "text/markdown; charset=utf-8",
                        status=200,
                        extra_headers={"Content-Disposition": 'attachment; filename="timeline_report_compact.md"'},
                    )
                    return
                if req_mode == "full" and (base_job / "timeline_report_full.md").is_file():
                    target_md = base_job / "timeline_report_full.md"
                    self._send_bytes(
                        target_md.read_bytes(),
                        "text/markdown; charset=utf-8",
                        status=200,
                        extra_headers={"Content-Disposition": 'attachment; filename="timeline_report_full.md"'},
                    )
                    return
            if fname in ("subtitles.txt", "subtitles.srt"):
                tj = base_job / "timeline.json"
                if not tj.is_file():
                    self._send_json({"ok": False, "error": "字幕数据不存在"}, status=404)
                    return
                tdata = json.loads(tj.read_text(encoding="utf-8"))
                subs_src = tdata.get("polished_subtitles") or tdata.get("raw_subtitles") or tdata.get("soft_subtitles") or tdata.get("hard_subtitles") or []
                content = format_subtitles_txt(subs_src) if fname.endswith(".txt") else format_subtitles_srt(subs_src)
                mime = "text/plain; charset=utf-8"
                self._send_bytes(
                    content.encode("utf-8"),
                    mime,
                    status=200,
                    extra_headers={"Content-Disposition": f'attachment; filename="{fname}"'},
                )
                return
            target = (base_job / fname).resolve()
            if not target.is_relative_to(base_job) or not target.is_file():
                self._send_json({"ok": False, "error": "文件不存在"}, status=404)
                return
            mime = "text/markdown; charset=utf-8" if fname.endswith(".md") else "application/json; charset=utf-8"
            body = target.read_bytes()
            if self.remote and fname == "timeline.json":
                body = json.dumps(_remote_result(json.loads(body)), ensure_ascii=False).encode("utf-8")
            self._send_bytes(
                body,
                mime,
                status=200,
                extra_headers={"Content-Disposition": f'attachment; filename="{fname}"'},
            )
            return

        self._send_json({"ok": False, "error": "接口不存在"}, status=404)

    def do_POST(self) -> None:
        try:
            self._handle_post()
        except PermissionError:
            self._deny(403, "远程访问不能提交本机路径或修改凭据")
        except (ValueError, TypeError):
            self._deny(400, "请求参数无效")

    def _handle_post(self) -> None:
        parsed = urlparse(self.path)
        path = unquote(parsed.path)
        if not self._check_origin_guard(path):
            return

        if path == "/api/tasks":
            path = "/api/extract"

        if path.startswith("/api/library/"):
            if self.remote:
                return self._deny(403, "历史与助手仅限本机")
            try:
                body = self._read_json_body()
                if path == "/api/library/search":
                    rows = library.search(RUNS_DIR, str(body.get("q","")), body.get("deep") is True)
                    return self._send_json({"ok": True, "rows": rows})
                if path == "/api/library/open":
                    return self._send_json({"ok": True, "result": library.read_job(RUNS_DIR, body["id"])})
                if path == "/api/library/export":
                    fmt = body["format"]
                    content = library.render(RUNS_DIR, body["ids"], body["fields"], fmt)
                    if fmt == "epub":
                        return self._send_bytes(content, "application/epub+zip")
                    return self._send_json({"ok": True, "text": content})
                if path == "/api/library/assistant":
                    rows = library.assistant(RUNS_DIR, body["id"], body["mode"], body.get("question",""), _POOL_CLIENT)
                    return self._send_json({"ok": True, "rows": rows})
            except ValueError as exc:
                return self._deny(400, str(exc)[:100])
            except (OSError, sqlite3.Error, KeyError, AttributeError, TypeError):
                return self._deny(400, "本地资料不可用，请检查任务")
            return self._deny(404, "接口不存在")

        m_skip_vlm = re.fullmatch(r"/api/(?:tasks|jobs)/([a-f0-9]{12})/skip-vlm", path)
        if m_skip_vlm:
            job_id = m_skip_vlm.group(1)
            with _JOBS_LOCK:
                job = _JOBS.get(job_id)
                if not job:
                    self._send_json({"ok": False, "error": "任务不存在"}, status=404)
                    return
                st = str(job.get("status") or "")
                if st in ("done", "error", "cancelled"):
                    self._send_json({"ok": True, "job_id": job_id, "status": st,
                                     "vlm_skipped": bool(job.get("vlm_skipped")), "message": "任务已结束"})
                    return
                skip_event = job.get("vlm_skip_event")
                if not isinstance(skip_event, threading.Event):
                    skip_event = threading.Event()
                    job["vlm_skip_event"] = skip_event
                skip_event.set()
                job["vlm_skipped"] = True
                job["vlm_cooling_down"] = False
                job["can_skip_vlm"] = False
                job["vlm_error_code"] = ""
                _append_log_locked(job, job.get("stage", 0), job.get("percent", 0),
                                   "已请求跳过后续视觉批次，保留已完成批次与全部 OCR、字幕、热评。")
            self._send_json({"ok": True, "job_id": job_id, "status": st, "vlm_skipped": True, "can_skip_vlm": False})
            return

        m_cancel = re.fullmatch(r"/api/jobs/([a-f0-9]{12})/cancel", path)
        if m_cancel:
            job_id = m_cancel.group(1)
            try:
                body = self._read_json_body()
            except (ValueError, json.JSONDecodeError) as exc:
                self._send_json({"ok": False, "error": f"无效请求体: {exc}"}, status=400)
                return
            preserve_media = body.get("preserve_media") is True
            if preserve_media and self.remote:
                return self._deny(403, "仅限本机使用保留素材")
            response_status = ""
            extra: dict[str, Any] = {}
            missing = False
            with _JOBS_LOCK:
                job = _JOBS.get(job_id)
                if not job:
                    missing = True
                else:
                    st = str(job.get("status") or "")
                    ev = job.get("cancel_event")
                    if st in ("done", "error", "cancelled"):
                        response_status = st
                        extra = {"preserved": bool(job.get("preserved")), "can_reconfig": bool(job.get("can_reconfig"))}
                    elif preserve_media and st == "queued":
                        if isinstance(ev, threading.Event):
                            ev.set()
                        job["status"] = "cancelled"
                        job["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                        job["slow_warning"] = False
                        job["vlm_error_code"] = ""
                        _release_reuse_ref_locked(job)
                        _append_log_locked(job, job.get("stage", 0), job.get("percent", 0),
                                           "下载尚未开始，无法保留临时素材，任务已取消。")
                        response_status = "cancelled"
                        extra = {"preserved": False, "can_reconfig": False}
                    elif preserve_media:
                        job["preserve_media"] = True
                        if isinstance(ev, threading.Event):
                            ev.set()
                        job["vlm_error_code"] = ""
                        _append_log_locked(job, job.get("stage", 0), job.get("percent", 0),
                                           "已收到停止并改参请求，正在安全中止并保留已下载素材...")
                        response_status = "cancelling"
                        extra = {"preserve_requested": True}
                    elif st == "queued":
                        if isinstance(ev, threading.Event):
                            ev.set()
                        job["status"] = "cancelled"
                        job["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                        job["vlm_error_code"] = ""
                        _release_reuse_ref_locked(job)
                        _append_log_locked(job, job.get("stage", 0), job.get("percent", 0), "任务已取消。")
                        response_status = "cancelled"
                        extra = {"preserved": False, "can_reconfig": False}
                    else:
                        if isinstance(ev, threading.Event):
                            ev.set()
                        job["vlm_error_code"] = ""
                        _append_log_locked(job, job.get("stage", 0), job.get("percent", 0),
                                           "已收到停止请求，正在安全中止并清理临时文件...")
                        response_status = "cancelling"
            if missing:
                self._send_json({"ok": False, "error": "任务不存在"}, status=404)
                return
            self._send_json({"ok": True, "job_id": job_id, "status": response_status, **extra})
            return

        m_discard = re.fullmatch(r"/api/jobs/([a-f0-9]{12})/discard-media", path)
        if m_discard:
            try:
                self._read_json_body()
            except (ValueError, json.JSONDecodeError):
                pass
            if self.remote:
                return self._deny(403, "仅限本机管理保留素材")
            job_id = m_discard.group(1)
            conflict = ""
            discarded = False
            with _PRESERVE_LOCK:
                with _JOBS_LOCK:
                    job = _JOBS.get(job_id)
                    st = str(job.get("status") or "") if job else ""
                    if job and (job.get("busy") or st not in ("done", "error", "cancelled")):
                        conflict = "任务仍在运行，无法清理保留素材"
                    elif job_id in _collect_protected_job_ids_locked():
                        conflict = "保留素材正在被重跑引用，无法清理"
                    else:
                        job_dir = RUNS_DIR / job_id
                        if (job_dir / _PRESERVED_MANIFEST_NAME).is_file():
                            discarded = True
                if not conflict and discarded:
                    job_dir = RUNS_DIR / job_id
                    shutil.rmtree(job_dir / "_dl_tmp", ignore_errors=True)
                    try:
                        (job_dir / _PRESERVED_MANIFEST_NAME).unlink(missing_ok=True)
                    except OSError:
                        pass
                    with _JOBS_LOCK:
                        job = _JOBS.get(job_id)
                        if job is not None:
                            job["preserved"] = False
                            job["can_reconfig"] = False
            if conflict:
                self._send_json({"ok": False, "error": conflict}, status=409)
                return
            self._send_json({"ok": True, "job_id": job_id, "discarded": discarded})
            return

        if path == "/api/hardware":
            if self.remote:
                return self._deny(403, "硬件设置仅限本机")
            try:
                body = self._read_json_body()
            except (ValueError, json.JSONDecodeError):
                return self._deny(400, "请求参数无效")
            current = load_hardware_preferences(BASE_DIR)
            manual_raw = body.get("manual_tier", current.get("manual_tier"))
            if manual_raw in (None, "", "auto"):
                manual_tier = None
            elif isinstance(manual_raw, bool):
                return self._deny(400, "手动档位须为自动或 0 到 4 档")
            else:
                try:
                    manual_tier = int(manual_raw)
                except (TypeError, ValueError):
                    return self._deny(400, "手动档位须为自动或 0 到 4 档")
                if manual_tier < 0 or manual_tier > 4:
                    return self._deny(400, "手动档位须为自动或 0 到 4 档")
            game = body.get("game_coexist", current.get("game_coexist", False))
            if not isinstance(game, bool):
                return self._deny(400, "游戏共存开关须为布尔值")
            try:
                save_hardware_preferences(BASE_DIR, {"manual_tier": manual_tier, "game_coexist": game})
            except (OSError, ValueError) as exc:
                return self._deny(500, f"保存硬件设置失败: {type(exc).__name__}")
            self._send_json(_hardware_payload())
            return

        if path == "/api/pool":
            try:
                body = self._read_json_body()
            except (ValueError, json.JSONDecodeError) as exc:
                self._send_json({"ok": False, "error": f"无效请求体: {exc}"}, status=400)
                return
            try:
                saved = save_pool_config(POOL_CONFIG_PATH, body)
                self._send_json({"ok": True, **sanitize_pool_for_api(saved, _POOL_CLIENT.get_cooldowns_snapshot())})
            except OSError as exc:
                self._send_json({"ok": False, "error": f"保存轮换池配置失败: {exc}"}, status=500)
            return

        if path == "/api/pool/test":
            try:
                body = self._read_json_body()
            except (ValueError, json.JSONDecodeError) as exc:
                self._send_json({"ok": False, "error": f"无效请求体: {exc}"}, status=400)
                return
            node_cfg = body.get("node") if isinstance(body.get("node"), dict) else body
            thinking_override = str(body.get("thinking_mode") or "").strip().lower() or None
            res = _POOL_CLIENT.test_node(node_cfg, thinking_override=thinking_override)
            self._send_json(res, status=200)
            return

        m_resub = re.fullmatch(r"/api/(?:tasks|jobs)/([a-f0-9]{12})/reextract-subtitles", path)
        if m_resub:
            job_id = m_resub.group(1)
            try:
                body = self._read_json_body()
            except (ValueError, json.JSONDecodeError) as exc:
                self._send_json({"ok": False, "error": f"无效请求体: {exc}"}, status=400)
                return
            mode = str(body.get("mode") or "soft").strip().lower()
            if mode not in ("soft", "hard_resplit", "polish"):
                self._send_json({"ok": False, "error": f"不支持的字幕操作模式: {mode}"}, status=400)
                return
            out_dir = RUNS_DIR / job_id
            tj_path = out_dir / "timeline.json"
            with _JOBS_LOCK:
                job = _JOBS.get(job_id)
                if job and job.get("busy"):
                    self._send_json({"ok": False, "error": "当前任务正在执行字幕或评论重处理，请稍候重试"}, status=409)
                    return
                if job:
                    job["busy"] = True
            try:
                if not tj_path.is_file():
                    self._send_json({"ok": False, "error": "找不到该任务的 timeline.json"}, status=404)
                    return
                tdata = json.loads(tj_path.read_text(encoding="utf-8"))
                kfs_objs = [
                    KeyframeItem(**{k: v for k, v in kf.items() if k in KeyframeItem.__dataclass_fields__})
                    for kf in (tdata.get("keyframes") or [])
                ]
                soft_list = list(tdata.get("soft_subtitles") or [])
                if not soft_list and tdata.get("subtitles"):
                    soft_list = [
                        {
                            "start_sec": float(s.get("start_sec", 0.0)),
                            "end_sec": float(s.get("end_sec", 0.0)),
                            "start_str": "",
                            "end_str": "",
                            "text": str(s.get("text") or ""),
                            "source": "soft_official",
                        }
                        for s in tdata["subtitles"]
                    ]
                soft_en_list = list(tdata.get("soft_subtitles_en") or [])
                soft_meta_prior = dict(tdata.get("soft_meta") or {})
                lang_pref = str(soft_meta_prior.get("subtitle_lang_pref") or "zh_first").strip().lower()
                if lang_pref not in ALLOWED_SUB_LANG_PREFS:
                    lang_pref = "zh_first"
                audio_is_en = soft_meta_prior.get("audio_is_en")
                if audio_is_en not in (True, False, None):
                    audio_is_en = None
                hard_list = list(tdata.get("hard_subtitles") or [])
                asr_list = list(tdata.get("asr_subtitles") or [])
                polished_list = list(tdata.get("polished_subtitles") or [])
                sb_raw = tdata.get("sub_band") or list(HARD_SUB_BAND)
                sub_band = (float(sb_raw[0]), float(sb_raw[1]))
                primary_source = str(tdata.get("primary_subtitle_source") or "")
                note = ""

                if mode == "soft":
                    src_url = str(((tdata.get("source_meta") or {}).get("url")) or "").strip()
                    if not src_url:
                        self._send_json({"ok": False, "error": "该任务无来源视频链接，无法重拉官方软字幕"}, status=400)
                        return
                    cookies_file = str(body.get("cookies_file") or "").strip()
                    browser_cookies = str(body.get("browser_cookies") or "none").strip().lower()
                    tracks_out: dict[str, Any] = {}
                    new_soft, note = fetch_soft_subtitles_only(
                        src_url,
                        out_dir,
                        browser_cookies=browser_cookies,
                        cookies_file=cookies_file,
                        result_out=tracks_out,
                    )
                    if not new_soft:
                        # 失败保留既有字幕不销毁
                        self._send_json({"ok": False, "error": note, "preserved": True}, status=200)
                        return
                    soft_list = new_soft
                    if tracks_out:
                        soft_en_list = list(tracks_out.get("soft_subtitles_en") or [])
                        new_meta = dict(tracks_out.get("soft_meta") or {})
                        soft_meta_prior = new_meta
                        audio_is_en = new_meta.get("audio_is_en") if new_meta.get("audio_is_en") in (True, False, None) else None
                    polished_list = []

                elif mode == "hard_resplit":
                    y_min = _clamp_float(body.get("sub_y_min"), sub_band[0], 0.0, 0.95)
                    y_max = _clamp_float(body.get("sub_y_max"), sub_band[1], y_min + 0.02, 1.0)
                    sub_band = (y_min, y_max)
                    hard_list = split_ocr_subtitle_and_screen(kfs_objs, sub_band=sub_band)
                    if not soft_list:
                        primary_source = "画面硬字幕 OCR 拆分"
                    polished_list = []
                    note = f"已按底部区域 {int(round(y_min * 100))}%–{int(round(y_max * 100))}% 重拆硬字幕（共 {len(hard_list)} 条，零重跑 OCR）"

                elif mode == "polish":
                    target_src = str(body.get("source") or "").strip().lower()
                    if target_src == "hard":
                        base_subs = hard_list
                    elif target_src == "soft":
                        base_subs = soft_list
                    elif target_src == "asr":
                        base_subs = asr_list
                    else:
                        official_soft = [s for s in soft_list if str(s.get("source") or "") != "soft_ai"]
                        base_subs = official_soft or asr_list or hard_list or soft_list
                    if not base_subs:
                        self._send_json({"ok": False, "error": "当前暂无可供整理的字幕"}, status=400)
                        return
                    use_ai = bool(body.get("use_ai_polish", False))
                    tmode = str(body.get("thinking_mode") or "off").strip().lower()
                    polished_list, note = polish_subtitles_with_ai(
                        base_subs,
                        pool_client=_POOL_CLIENT if use_ai else None,
                        thinking_mode=tmode,
                        log_fn=lambda m: _append_log(job_id, 4, 100, m),
                    )

                soft_is_ai_flag = bool(soft_list) and all(str(s.get("source") or "") == "soft_ai" for s in soft_list)
                raw_primary, primary_source = merge_authoritative_subtitles(
                    soft_list, hard_list, soft_is_ai=soft_is_ai_flag, subtitle_priority="hard_first", asr_subs=asr_list,
                    soft_en_dicts=soft_en_list, subtitle_lang_pref=lang_pref, audio_is_en=audio_is_en,
                )
                soft_meta_out = build_soft_meta(
                    soft_list, soft_en_list, audio_is_en=audio_is_en,
                    audio_lang=str(soft_meta_prior.get("audio_lang") or ""), subtitle_lang_pref=lang_pref,
                    primary_subs=raw_primary, prior=soft_meta_prior,
                )
                primary_source_code = resolve_subtitle_source_code(
                    primary_source, raw_primary, origin=str(soft_meta_out.get("main_origin") or ""),
                )
                sub_items = [
                    SubtitleItem(float(s.get("start_sec", 0.0)), float(s.get("end_sec", 0.0)), str(s.get("text") or ""))
                    for s in soft_list
                ]
                comments_objs = [
                    CommentItem(**{k: v for k, v in c.items() if k in CommentItem.__dataclass_fields__})
                    for c in (tdata.get("comments") or [])
                ]
                _md_p, _js_p, md_text = merge_timeline_markdown(
                    Path(str(tdata.get("video") or "video.mp4")),
                    kfs_objs,
                    sub_items,
                    out_dir,
                    source_meta=tdata.get("source_meta"),
                    comments=comments_objs,
                    hard_subtitles=hard_list,
                    asr_subtitles=asr_list,
                    polished_subtitles=polished_list or None,
                    subtitle_source_label=primary_source,
                    sub_band=sub_band,
                    soft_subtitles=soft_list,
                    soft_subtitles_en=soft_en_list,
                    soft_meta=soft_meta_out,
                    subtitle_lang_pref=lang_pref,
                )
                kfs_ui = []
                for kf in kfs_objs:
                    d = json.loads(json.dumps(kf.__dict__, ensure_ascii=False))
                    fname = Path(kf.frame_path).name
                    d["filename"] = fname
                    d["frame_url"] = f"/api/jobs/{job_id}/frames/{fname}"
                    kfs_ui.append(d)

                with _JOBS_LOCK:
                    if job and job.get("result") is not None:
                        job["result"]["keyframes"] = kfs_ui
                        job["result"]["soft_subtitles"] = soft_list
                        job["result"]["hard_subtitles"] = hard_list
                        job["result"]["asr_subtitles"] = asr_list
                        job["result"]["raw_subtitles"] = raw_primary
                        job["result"]["polished_subtitles"] = polished_list
                        job["result"]["subtitles_count"] = len(polished_list or raw_primary)
                        job["result"]["primary_subtitle_source"] = primary_source
                        job["result"]["primary_subtitle_source_code"] = primary_source_code
                        job["result"]["soft_subtitles_en"] = soft_en_list
                        job["result"]["soft_meta"] = soft_meta_out
                        job["result"]["sub_band"] = [round(sub_band[0], 3), round(sub_band[1], 3)]
                        job["result"]["markdown"] = md_text
                _append_log(job_id, 4, 100, note)
                self._send_json(
                    {
                        "ok": True,
                        "mode": mode,
                        "note": note,
                        "soft_subtitles": soft_list,
                        "soft_subtitles_en": soft_en_list,
                        "soft_meta": soft_meta_out,
                        "hard_subtitles": hard_list,
                        "asr_subtitles": asr_list,
                        "raw_subtitles": raw_primary,
                        "polished_subtitles": polished_list,
                        "primary_subtitle_source": primary_source,
                        "primary_subtitle_source_code": primary_source_code,
                        "sub_band": [round(sub_band[0], 3), round(sub_band[1], 3)],
                        "keyframes": kfs_ui,
                        "markdown": md_text,
                    }
                )
                return
            finally:
                with _JOBS_LOCK:
                    if job:
                        job["busy"] = False

        m_recmt = re.fullmatch(r"/api/(?:tasks|jobs)/([a-f0-9]{12})/refetch-comments", path)
        if m_recmt:
            job_id = m_recmt.group(1)
            try:
                body = self._read_json_body()
            except (ValueError, json.JSONDecodeError) as exc:
                self._send_json({"ok": False, "error": f"无效请求体: {exc}"}, status=400)
                return
            mode = str(body.get("mode") or "refetch").strip().lower()
            if mode not in ("refetch", "refilter"):
                self._send_json({"ok": False, "error": f"不支持的评论操作模式: {mode}"}, status=400)
                return
            out_dir = RUNS_DIR / job_id
            tj_path = out_dir / "timeline.json"
            with _JOBS_LOCK:
                job = _JOBS.get(job_id)
                if job and job.get("busy"):
                    self._send_json({"ok": False, "error": "当前任务正在执行字幕或评论重处理，请稍候重试"}, status=409)
                    return
                if job:
                    job["busy"] = True
            try:
                if not tj_path.is_file():
                    self._send_json({"ok": False, "error": "找不到该任务的 timeline.json"}, status=404)
                    return
                tdata = json.loads(tj_path.read_text(encoding="utf-8"))
                comments_objs = [
                    CommentItem(**{k: v for k, v in c.items() if k in CommentItem.__dataclass_fields__})
                    for c in (tdata.get("comments") or [])
                ]
                note = ""
                if mode == "refetch":
                    src_url = str(((tdata.get("source_meta") or {}).get("url")) or "").strip()
                    if not src_url or not is_bilibili_url(src_url):
                        self._send_json({"ok": False, "error": "仅支持对 B 站视频重新爬取评论"}, status=400)
                        return
                    new_comments, _sec, fetch_note = fetch_bilibili_hot_comments(
                        url=src_url,
                        max_comments=_clamp_int(body.get("comment_limit"), 25, 1, 50),
                        max_sub_replies=_clamp_int(body.get("sub_reply_limit"), 20, 0, 100),
                        comment_sort=str(body.get("comment_sort") or "hot").strip().lower(),
                        cookies_file=str(body.get("cookies_file") or "").strip(),
                        browser_cookies=str(body.get("browser_cookies") or "none").strip().lower(),
                    )
                    if not new_comments:
                        self._send_json({"ok": False, "error": f"重爬未获取到新评论，已保留原有评论（{fetch_note}）", "preserved": True}, status=200)
                        return
                    comments_objs = new_comments
                    note = fetch_note
                    if bool(body.get("use_ai_filter", False)):
                        comments_objs, fnote = filter_comments_with_ai(
                            comments_objs,
                            pool_client=_POOL_CLIENT,
                            thinking_mode=str(body.get("thinking_mode") or "off").strip().lower(),
                            log_fn=lambda m: _append_log(job_id, 4, 100, m),
                        )
                        note = f"{note}｜{fnote}"
                else:
                    if not comments_objs:
                        self._send_json({"ok": False, "error": "当前无历史评论可筛选"}, status=400)
                        return
                    comments_objs, note = filter_comments_with_ai(
                        comments_objs,
                        pool_client=_POOL_CLIENT,
                        thinking_mode=str(body.get("thinking_mode") or "off").strip().lower(),
                        log_fn=lambda m: _append_log(job_id, 4, 100, m),
                    )

                kfs_objs = [
                    KeyframeItem(**{k: v for k, v in kf.items() if k in KeyframeItem.__dataclass_fields__})
                    for kf in (tdata.get("keyframes") or [])
                ]
                soft_list = list(tdata.get("soft_subtitles") or [])
                soft_en_list = list(tdata.get("soft_subtitles_en") or [])
                soft_meta_prior = dict(tdata.get("soft_meta") or {})
                lang_pref = str(soft_meta_prior.get("subtitle_lang_pref") or "zh_first").strip().lower()
                if lang_pref not in ALLOWED_SUB_LANG_PREFS:
                    lang_pref = "zh_first"
                sub_items = [
                    SubtitleItem(float(s.get("start_sec", 0.0)), float(s.get("end_sec", 0.0)), str(s.get("text") or ""))
                    for s in soft_list
                ]
                sb_raw = tdata.get("sub_band") or list(HARD_SUB_BAND)
                _md_p, _js_p, md_text = merge_timeline_markdown(
                    Path(str(tdata.get("video") or "video.mp4")),
                    kfs_objs,
                    sub_items,
                    out_dir,
                    source_meta=tdata.get("source_meta"),
                    comments=comments_objs,
                    hard_subtitles=tdata.get("hard_subtitles"),
                    asr_subtitles=tdata.get("asr_subtitles") or [],
                    polished_subtitles=tdata.get("polished_subtitles") or None,
                    subtitle_source_label=str(tdata.get("primary_subtitle_source") or ""),
                    sub_band=(float(sb_raw[0]), float(sb_raw[1])),
                    soft_subtitles=soft_list,
                    soft_subtitles_en=soft_en_list,
                    soft_meta=soft_meta_prior,
                    subtitle_lang_pref=lang_pref,
                )
                comments_dicts = [json.loads(json.dumps(c.__dict__, ensure_ascii=False)) for c in comments_objs]
                with _JOBS_LOCK:
                    if job and job.get("result") is not None:
                        job["result"]["comments"] = comments_dicts
                        job["result"]["comments_count"] = len(comments_dicts)
                        job["result"]["markdown"] = md_text
                _append_log(job_id, 4, 100, note)
                self._send_json(
                    {
                        "ok": True,
                        "mode": mode,
                        "note": note,
                        "comments": comments_dicts,
                        "comments_count": len(comments_dicts),
                        "markdown": md_text,
                    }
                )
                return
            finally:
                with _JOBS_LOCK:
                    if job:
                        job["busy"] = False

        if path == "/api/cookies/import":
            length = int(self.headers.get("Content-Length") or "0")
            if length <= 0 or length > MAX_COOKIE_FILE_BYTES:
                self._send_json({"ok": False, "error": "cookies.txt 为空或超过 5 MB 限制"}, status=400)
                return
            content_type = (self.headers.get("Content-Type") or "").lower()
            raw_body = self.rfile.read(length)
            if "application/json" in content_type:
                try:
                    data = json.loads(raw_body.decode("utf-8"))
                    if not isinstance(data, dict):
                        raise ValueError("JSON 顶层必须是对象")
                    if isinstance(data.get("cookies"), list):
                        netscape_text = chrome_cookies_to_netscape(data["cookies"])
                        payload_bytes = netscape_text.encode("utf-8")
                    else:
                        content_str = data.get("content")
                        if not isinstance(content_str, str) or not content_str.strip():
                            raise ValueError("缺少有效 content 或 cookies 字段")
                        payload_bytes = content_str.encode("utf-8")
                except (ValueError, json.JSONDecodeError) as exc:
                    self._send_json({"ok": False, "error": f"无效 Cookie 数据: {exc}"}, status=400)
                    return
            else:
                payload_bytes = raw_body

            res = _import_cookie_bytes_to_local(payload_bytes)
            status = int(res.pop("status", 200))
            self._send_json(res, status=status)
            return

        if path == "/api/upload":
            qs = parse_qs(parsed.query)
            kind = (qs.get("kind") or [""])[0]
            raw_name = (qs.get("filename") or ["upload.bin"])[0]
            safe_name = _safe_filename(raw_name, "upload.bin")
            ext = Path(safe_name).suffix.lower()

            if kind == "video":
                if ext not in ALLOWED_VIDEO_EXTS:
                    self._send_json({"ok": False, "error": f"不支持的视频格式: {ext or '未知'}"}, status=400)
                    return
            elif kind == "subtitle":
                if ext not in ALLOWED_SUB_EXTS:
                    self._send_json({"ok": False, "error": f"不支持的字幕格式: {ext or '未知'}"}, status=400)
                    return
            else:
                self._send_json({"ok": False, "error": "kind 参数必须为 video 或 subtitle"}, status=400)
                return

            length = int(self.headers.get("Content-Length") or "0")
            if length <= 0 or length > MAX_UPLOAD_BYTES:
                self._send_json({"ok": False, "error": "文件为空或超过 2 GiB 限制"}, status=400)
                return

            UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
            upload_id = uuid.uuid4().hex[:12]
            dst = UPLOADS_DIR / f"{upload_id}_{safe_name}"
            remaining = length
            written = 0
            try:
                with dst.open("wb") as fh:
                    while remaining > 0:
                        chunk = self.rfile.read(min(1024 * 1024, remaining))
                        if not chunk:
                            raise ConnectionError("上传中断")
                        fh.write(chunk)
                        remaining -= len(chunk)
                        written += len(chunk)
            except OSError:
                dst.unlink(missing_ok=True)
                self._send_json({"ok": False, "error": "上传中断或写入失败"}, status=500)
                return

            with _UPLOADS_LOCK:
                _UPLOADS[upload_id] = {
                    "remote": self.remote,
                    "kind": kind,
                    "filename": safe_name,
                    "path": dst,
                    "size": written,
                }
            self._send_json({"ok": True, "upload_id": upload_id, "filename": safe_name, "size": written})
            return

        if path == "/api/extract":
            try:
                body = self._read_json_body()
            except (ValueError, json.JSONDecodeError) as exc:
                self._send_json({"ok": False, "error": f"无效请求体: {exc}"}, status=400)
                return

            params = self._parse_common_params(body)
            reuse_raw = body.get("reuse_job_id")
            reuse_id = ""
            if reuse_raw not in (None, ""):
                if self.remote:
                    return self._deny(403, "远程访问不能复用本机保留素材")
                if not isinstance(reuse_raw, str) or not _JOB_ID_RE.fullmatch(reuse_raw):
                    self._send_json({"ok": False, "error": "reuse_job_id 格式无效"}, status=400)
                    return
                reuse_id = reuse_raw
            if reuse_id:
                params["reuse_job_id"] = reuse_id
                if body.get("fallback_title"):
                    params["fallback_title"] = str(body.get("fallback_title") or "").strip()
                new_job_id = ""
                with _PRESERVE_LOCK:
                    with _JOBS_LOCK:
                        if _load_preserved_manifest(reuse_id) is not None:
                            _REUSE_REFS[reuse_id] = int(_REUSE_REFS.get(reuse_id, 0)) + 1
                            params["_reuse_ref_held"] = True
                            new_job_id = _enqueue_job_locked(
                                params, True, init_stage=1,
                                initial_message="任务已创建，复用保留素材并跳过下载，直接从抽帧阶段重跑...",
                            )
                if not new_job_id:
                    self._send_json({"ok": False, "error": "保留素材不存在、已失效或已过期，请重新下载"}, status=400)
                    return
                self._send_json({"ok": True, "job_id": new_job_id, "has_stage0": True, "reused": True})
                return
            ingest_file = str(body.get("ingest_file") or "").strip()
            video_url_raw = str(body.get("video_url") or "").strip()
            temp_sub_path: Path | None = None

            if ingest_file:
                try:
                    entry = _load_ingest_entry(ingest_file)
                except (FileNotFoundError, json.JSONDecodeError) as exc:
                    self._send_json({"ok": False, "error": str(exc)}, status=400)
                    return
                video_url_raw = str(entry.get("url") or entry.get("bvid") or "").strip()
                params["fallback_title"] = str(entry.get("title") or "").strip()
                subs_raw = entry.get("subtitles")
                if isinstance(subs_raw, list) and subs_raw:
                    UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
                    temp_sub_path = UPLOADS_DIR / f"ingest_{uuid.uuid4().hex[:10]}.json"
                    temp_sub_path.write_text(json.dumps({"body": subs_raw}, ensure_ascii=False), encoding="utf-8")
                    params["sub_path"] = temp_sub_path
                    params["temp_sub_path"] = temp_sub_path

            if video_url_raw:
                if not YTDLP_AVAILABLE:
                    self._send_json({"ok": False, "error": "服务端未安装 yt-dlp，无法直扒视频链接"}, status=500)
                    return
                try:
                    params["video_url"] = normalize_video_url(video_url_raw)
                except ValueError as exc:
                    self._send_json({"ok": False, "error": str(exc)}, status=400)
                    return
                c_file = params.get("cookies_file") or ""
                if c_file:
                    if _is_blocked_path(c_file):
                        self._send_json({"ok": False, "error": "这个位置是受保护文件夹，不能读写"}, status=403)
                        return
                    if not Path(c_file).expanduser().is_file():
                        self._send_json({"ok": False, "error": "指定的本地 cookies.txt 文件不存在"}, status=400)
                        return
                urls = [params["video_url"]]
                if body.get("video_urls"):
                    if self.remote or ingest_file or not isinstance(body["video_urls"], list):
                        return self._deny(400, "仅支持本机链接列表")
                    try:
                        urls = list(dict.fromkeys(normalize_video_url(url) for url in body["video_urls"]))
                    except ValueError:
                        return self._deny(400, "列表含无效链接，请检查后重新提交")
                ids = [_enqueue_job(dict(params,video_url=url), has_stage0=True) for url in urls]
                self._send_json({"ok": True, "job_id": ids[0], "job_ids": ids, "has_stage0": True})
                return

            # 本地文件模式
            video_path: Path | None = None
            video_upload_id = str(body.get("video_upload_id") or "").strip()
            video_raw_path = str(body.get("video_path") or "").strip()
            if video_upload_id:
                with _UPLOADS_LOCK:
                    info = _UPLOADS.get(video_upload_id)
                if not info or info["kind"] != "video" or (self.remote and not info.get("remote")):
                    self._send_json({"ok": False, "error": "找不到已上传的视频"}, status=400)
                    return
                video_path = Path(info["path"])
            elif video_raw_path:
                if _is_blocked_path(video_raw_path):
                    self._send_json({"ok": False, "error": "这个位置是受保护文件夹，不能读写"}, status=403)
                    return
                cand = Path(video_raw_path).expanduser()
                if not cand.is_file() or cand.suffix.lower() not in ALLOWED_VIDEO_EXTS:
                    self._send_json({"ok": False, "error": "本地视频路径不存在或格式不支持"}, status=400)
                    return
                video_path = cand
            else:
                self._send_json({"ok": False, "error": "请粘贴视频链接，或选择本地视频文件"}, status=400)
                return

            sub_path: Path | None = None
            sub_upload_id = str(body.get("subtitle_upload_id") or "").strip()
            sub_raw_path = str(body.get("subtitle_path") or "").strip()
            if sub_upload_id:
                with _UPLOADS_LOCK:
                    s_info = _UPLOADS.get(sub_upload_id)
                if not s_info or s_info["kind"] != "subtitle" or (self.remote and not s_info.get("remote")):
                    self._send_json({"ok": False, "error": "找不到已上传的字幕"}, status=400)
                    return
                sub_path = Path(s_info["path"])
            elif sub_raw_path:
                if _is_blocked_path(sub_raw_path):
                    self._send_json({"ok": False, "error": "这个位置是受保护文件夹，不能读写"}, status=403)
                    return
                cand_s = Path(sub_raw_path).expanduser()
                if not cand_s.is_file() or cand_s.suffix.lower() not in ALLOWED_SUB_EXTS:
                    self._send_json({"ok": False, "error": "本地字幕路径不存在或格式不支持"}, status=400)
                    return
                sub_path = cand_s

            params["video_path"] = video_path
            params["sub_path"] = sub_path
            job_id = _enqueue_job(params, has_stage0=False)
            self._send_json({"ok": True, "job_id": job_id, "has_stage0": False})
            return

        if path == "/api/ingest/bilibili/run":
            try:
                body = self._read_json_body()
            except (ValueError, json.JSONDecodeError) as exc:
                self._send_json({"ok": False, "error": f"无效 JSON: {exc}"}, status=400)
                return
            filename = str(body.get("file") or "").strip()
            if not filename:
                self._send_json({"ok": False, "error": "缺少 file 参数"}, status=400)
                return
            try:
                entry = _load_ingest_entry(filename)
            except (FileNotFoundError, json.JSONDecodeError) as exc:
                self._send_json({"ok": False, "error": str(exc)}, status=404)
                return
            if not YTDLP_AVAILABLE:
                self._send_json({"ok": False, "error": "服务端未安装 yt-dlp"}, status=500)
                return
            raw_target = str(entry.get("url") or entry.get("bvid") or "").strip()
            try:
                norm_url = normalize_video_url(raw_target)
            except ValueError as exc:
                self._send_json({"ok": False, "error": str(exc)}, status=400)
                return
            params = self._parse_common_params(body)
            params["video_url"] = norm_url
            params["fallback_title"] = str(entry.get("title") or "").strip()
            cookie_import_info: dict[str, Any] | None = None
            if isinstance(body.get("cookies"), list) and body["cookies"]:
                try:
                    netscape_text = chrome_cookies_to_netscape(body["cookies"])
                    cookie_import_info = _import_cookie_bytes_to_local(netscape_text.encode("utf-8"))
                    if cookie_import_info.get("ok"):
                        params["cookies_file"] = str(cookie_import_info["path"])
                except ValueError:
                    cookie_import_info = {"ok": False, "error": "cookies 数组格式无效"}
            subs_raw = entry.get("subtitles")
            if isinstance(subs_raw, list) and subs_raw:
                UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
                temp_sub_path = UPLOADS_DIR / f"ingest_{uuid.uuid4().hex[:10]}.json"
                temp_sub_path.write_text(json.dumps({"body": subs_raw}, ensure_ascii=False), encoding="utf-8")
                params["sub_path"] = temp_sub_path
                params["temp_sub_path"] = temp_sub_path
            job_id = _enqueue_job(params, has_stage0=True)
            resp_payload: dict[str, Any] = {"ok": True, "job_id": job_id, "has_stage0": True, "url": norm_url}
            if cookie_import_info is not None:
                resp_payload["cookies_imported"] = bool(cookie_import_info.get("ok"))
                resp_payload["sessdata_valid"] = bool(cookie_import_info.get("sessdata_valid"))
            self._send_json(resp_payload)
            return

        if path == "/api/ingest/bilibili":
            try:
                body = self._read_json_body()
            except (ValueError, json.JSONDecodeError) as exc:
                self._send_json({"ok": False, "error": f"无效 JSON: {exc}"}, status=400)
                return

            bvid = str(body.get("bvid") or "").strip()
            title = str(body.get("title") or "").strip()
            if not bvid and not title:
                self._send_json({"ok": False, "error": "至少需提供 bvid 或 title"}, status=400)
                return

            cookies_imported = False
            sessdata_valid = False
            if isinstance(body.get("cookies"), list) and body["cookies"]:
                try:
                    netscape_text = chrome_cookies_to_netscape(body["cookies"])
                    c_res = _import_cookie_bytes_to_local(netscape_text.encode("utf-8"))
                    cookies_imported = bool(c_res.get("ok"))
                    sessdata_valid = bool(c_res.get("sessdata_valid"))
                except ValueError:
                    cookies_imported = False

            INGEST_DIR.mkdir(parents=True, exist_ok=True)
            safe_id = re.sub(r"[^A-Za-z0-9_-]+", "_", bvid or "item")[:32]
            queue_id = f"{time.strftime('%Y%m%d_%H%M%S')}_{safe_id}_{uuid.uuid4().hex[:6]}"
            out_file = INGEST_DIR / f"{queue_id}.json"
            # 严禁将 Cookie 原文写入队列文件，仅保留脱敏布尔标记
            record = {
                "queue_id": queue_id,
                "source": "bilibili",
                "received_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                "bvid": bvid,
                "title": title,
                "url": str(body.get("url") or "").strip(),
                "author": str(body.get("author") or "").strip(),
                "duration_sec": body.get("duration_sec"),
                "subtitles": body.get("subtitles") or [],
                "comments": body.get("comments") or [],
                "cookies_imported": cookies_imported,
                "sessdata_valid": sessdata_valid,
                "meta": body.get("meta") or {},
            }
            out_file.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
            total = len(list(INGEST_DIR.glob("*.json")))
            self._send_json(
                {
                    "ok": True,
                    "queue_id": queue_id,
                    "file": out_file.name,
                    "queued_count": total,
                    "cookies_imported": cookies_imported,
                    "sessdata_valid": sessdata_valid,
                }
            )
            return

        self._send_json({"ok": False, "error": "接口不存在"}, status=404)


def main() -> None:
    logging.basicConfig(stream=sys.stderr, level=logging.INFO, format="%(message)s")
    if not BLOCKED_PATHS_FILE.exists():
        log.info("未设置本机自定义受保护文件夹，内置保护照常生效。需要时可创建 blocked_paths.local.json。")
    parser = argparse.ArgumentParser(description="视频内容多模态提取工具本地 Web 服务")
    parser.add_argument("--host", default="127.0.0.1", help="仅允许本机回环地址 127.0.0.1")
    parser.add_argument("--port", type=int, default=51620, help="监听端口，默认 51620（0 为自动分配）")
    parser.add_argument("--remote-auth", action="store_true", help="允许经加密代理访问并强制认证")
    parser.add_argument("--allow-origin", action="append", default=[], help="明确授权的 HTTPS ts.net 来源")
    args = parser.parse_args()
    if any(not _TS_ORIGIN.fullmatch(o) for o in args.allow_origin):
        parser.error("远程来源须为完整的 HTTPS ts.net 来源")
    token = ""
    if args.remote_auth:
        token = os.environ.get("VIE_AUTH_TOKEN", "").strip()
        if not token:
            token = secrets.token_urlsafe(32)
            if not sys.stdout.isatty():
                parser.error("后台远程模式请使用 VIE_AUTH_TOKEN")
            log.warning("本次远程解锁令牌（仅显示一次） %s", token)
        if len(token) < 24 or not token.isascii() or not token.isprintable():
            parser.error("请使用至少 24 位随机 ASCII 令牌")
        os.environ.pop("VIE_AUTH_TOKEN", None)

    if args.host not in ("127.0.0.1", "localhost", "::1"):
        raise SystemExit("安全限制：仅允许绑定本机回环地址 127.0.0.1")

    RUNS_DIR.mkdir(parents=True, exist_ok=True)
    INGEST_DIR.mkdir(parents=True, exist_ok=True)
    try:
        removed = _cleanup_stale_preserved()
        if removed:
            log.info("已清理过期保留素材目录 %d 个", removed)
    except Exception:
        log.warning("启动时清理过期保留素材失败")

    try:
        server = HaTldwHTTPServer((args.host, args.port), VideoIntelHandler)
    except OSError as exc:
        if exc.errno not in (errno.EADDRINUSE, errno.EACCES) and getattr(exc,'winerror',0) not in (10048,10013):
            raise
        parser.error(f"端口 {args.port} 已占用或不可绑定。请先访问 http://{args.host}:{args.port}/api/health 核实已有服务，或指定其他端口。")
    _assert_listener_queue(server)
    server.gate = AccessGate(token, args.allow_origin)
    server.ocr_device = default_ocr_device()
    bound_host, bound_port = server.server_address[:2]
    log.info("video_intel_extract %s listening on http://%s:%s", APP_VERSION, bound_host, bound_port)
    log.info("ocr_backend=%s ytdlp_available=%s", OCR_BACKEND, YTDLP_AVAILABLE)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
