#!/usr/bin/env python3
"""哈基米省流 HaTLDW 无头 MCP v2 协议层（stdio，0.1.3-alpha.7）。

- 只暴露 4 个工具：extract_video / get_task_status / get_result_markdown / search_library
- 所有返回值与错误消息统一脱敏（密钥、Cookie、邮箱、本机绝对路径）
- stdio 协议通道由 MCP SDK 的 stdio_server() 在文件描述符层隔离；本模块只用 logging 写 stderr
"""
from __future__ import annotations

import sys

# 必须在 MCP / hatldw / cv2 / onnxruntime 之前分流，严禁污染 stdio fd 1。
if "--ocr-worker-job" in sys.argv:
    from hatldw.ocr_worker import main as _ocr_worker_main

    raise SystemExit(_ocr_worker_main())

import logging
import re
from typing import Any

from hatldw import library_tools as library
from hatldw import server
from hatldw import video_intel_extract as extractor
from hatldw.runtime import get_shared_runtime
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

log = logging.getLogger("hatldw.mcp")
APP_VERSION = extractor.APP_VERSION
_RUNTIME = get_shared_runtime()
POOL_CLIENT = _RUNTIME.pool_client

MAX_MARKDOWN_CHARS = 30000
DEFAULT_MARKDOWN_LIMIT = 12000
MAX_SEARCH_LIMIT = 50
_JOB_ID_RE = re.compile(r"[a-f0-9]{12}")

# 与 web/app.js 的 PRESETS 保持一致。
PRESETS: dict[str, dict[str, float]] = {
    "fast": {"fps": 0.5, "diff": 0.16, "blur": 25.0, "batch_size": 4},
    "balanced": {"fps": 1.0, "diff": 0.12, "blur": 35.0, "batch_size": 4},
    "fine": {"fps": 2.0, "diff": 0.06, "blur": 45.0, "batch_size": 2},
}

_EMAIL_RE = re.compile(r"(?i)(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")
_WIN_PATH_RE = re.compile(r"(?<![A-Za-z0-9])[A-Za-z]:[\\/][^\s\"'<>|，。；）】]*")
_UNC_PATH_RE = re.compile(r"\\\\[^\s\"'<>|，。；）】]+")
_FILE_URL_RE = re.compile(r"(?i)\bfile://[^\s\"'<>|]+")
_POSIX_HOME_RE = re.compile(r"(?<![\w:/])/(?:Users|home|root)/[^\s\"'<>|，。；）】]+")
_TILDE_PATH_RE = re.compile(r"(?<![\w~])~/[^\s\"'<>|，。；）】]+")
_COOKIE_LINE_RE = re.compile(r"(?im)^\s*(?:cookie|set-cookie)\s*:\s*[^\r\n]*")
_BEARER_RE = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{6,}")
_URL_USERINFO_RE = re.compile(r"(?i)(https?://)([^/\s:@]+):([^/\s@]+)@")
_CREDENTIAL_KV_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9_])(\"?(?:api[_-]?key|apikey|access[_-]?token|refresh[_-]?token|id[_-]?token|"
    r"session[_-]?id|token|secret|client[_-]?secret|password|passwd|authorization|sessdata|bili_jct|"
    r"dedeuserid|buvid3|a1)\"?\s*[:=]\s*\"?)([^\"'\s,;&}\]]+)"
)
_KEY_PATTERNS = (
    re.compile(r"(?i)\b(?:sk|pk|rk)-(?:ant-|proj-)?[A-Za-z0-9_-]{12,}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{20,}\b"),
    re.compile(r"(?<![A-Za-z0-9])AQ\.[A-Za-z0-9_-]{16,}"),
    re.compile(r"\b(?:gsk_|xox[baprs]-|ghp_|github_pat_)[A-Za-z0-9_-]{10,}\b"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"),
)
_LOCAL_PATHISH_RE = re.compile(r"(?i)^(?:[a-z]:[\\/]|\\\\|/|~|\.{1,2}[\\/])")


def redact_text(text: Any) -> str:
    """把任意文本中的凭据、邮箱与本机绝对路径替换为固定占位符。"""
    value = str(text or "")
    value = _COOKIE_LINE_RE.sub("Cookie: <已脱敏>", value)
    value = _URL_USERINFO_RE.sub(r"\1<已脱敏>@", value)
    value = _BEARER_RE.sub("Bearer <已脱敏>", value)
    value = _CREDENTIAL_KV_RE.sub(lambda m: m.group(1) + "<已脱敏>", value)
    for pattern in _KEY_PATTERNS:
        value = pattern.sub("<凭据已脱敏>", value)
    value = _FILE_URL_RE.sub("<路径已脱敏>", value)
    value = _WIN_PATH_RE.sub("<路径已脱敏>", value)
    value = _UNC_PATH_RE.sub("<路径已脱敏>", value)
    value = _POSIX_HOME_RE.sub("<路径已脱敏>", value)
    value = _TILDE_PATH_RE.sub("<路径已脱敏>", value)
    value = _EMAIL_RE.sub("<邮箱已脱敏>", value)
    return value


def redact(value: Any) -> Any:
    """递归脱敏工具返回值。"""
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, dict):
        return {str(key): redact(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact(item) for item in value]
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return redact_text(value)


def _require_job_id(job_id: Any) -> str:
    if not isinstance(job_id, str) or not _JOB_ID_RE.fullmatch(job_id):
        raise ValueError("job_id 须为 12 位小写十六进制")
    return job_id


def _extract_video(url_or_bv: Any, quality: Any, preset: Any, ocr_enabled: Any, fetch_comments: Any) -> dict[str, Any]:
    if not isinstance(url_or_bv, str) or not url_or_bv.strip():
        raise ValueError("url_or_bv 不能为空")
    raw = url_or_bv.strip()
    if _LOCAL_PATHISH_RE.match(raw) or "\\" in raw and not re.search(r"https?://", raw, re.I):
        raise ValueError("仅支持 http/https 视频链接或 B 站 BV 号，不接受本机路径")
    if not isinstance(quality, str) or quality.strip().lower() not in server.ALLOWED_QUALITIES:
        raise ValueError("quality 仅支持 480p、720p、1080p、best")
    if not isinstance(preset, str) or preset.strip().lower() not in PRESETS:
        raise ValueError("preset 仅支持 fast、balanced、fine")
    if not isinstance(ocr_enabled, bool) or not isinstance(fetch_comments, bool):
        raise ValueError("ocr_enabled 与 fetch_comments 须为布尔值")
    url = extractor.normalize_video_url(raw)
    quality_key = quality.strip().lower()
    preset_key = preset.strip().lower()
    body = {
        "video_url": url,
        "quality": quality_key,
        "ocr_enabled": ocr_enabled,
        "fetch_comments": fetch_comments,
        "vlm_source": "off",
        "browser_cookies": "none",
        **PRESETS[preset_key],
    }
    params = server.parse_common_params(body, remote=False)
    gate = server.local_vision_gate()
    params.update({
        "allow_local_vlm": bool(gate["allow_local_vlm"]),
        "local_vlm_block_reason": str(gate["local_vlm_block_reason"]),
        "game_coexist": bool(gate["game_coexist"]),
    })
    job_id = server._enqueue_job(dict(params, video_url=url), has_stage0=True)
    with server._JOBS_LOCK:
        job = server._JOBS.get(job_id) or {}
        status = str(job.get("status") or "queued")
        percent = job.get("percent", 1)
        stage = job.get("stage", 0)
    return {
        "job_id": job_id,
        "status": status,
        "percent": percent,
        "stage": stage,
        "quality": quality_key,
        "preset": preset_key,
        "ocr_enabled": ocr_enabled,
        "fetch_comments": fetch_comments,
    }


def _get_task_status(job_id: Any) -> dict[str, Any]:
    job_id = _require_job_id(job_id)
    snapshot: dict[str, Any] | None = None
    with server._JOBS_LOCK:
        job = server._JOBS.get(job_id)
        if job is not None:
            logs = job.get("logs") or []
            summary = str(logs[-1].get("message") or "") if logs and isinstance(logs[-1], dict) else ""
            snapshot = {
                "status": str(job.get("status") or "queued"),
                "percent": max(0, min(100, int(job.get("percent") or 0))),
                "stage": job.get("stage"),
                "stage_summary": summary,
                "error": str(job.get("error") or ""),
                "label": str(job.get("label") or ""),
                "created_at": job.get("created_at"),
                "finished_at": job.get("finished_at"),
                "has_result": job.get("result") is not None,
            }
    if snapshot is None:
        if (server.RUNS_DIR / job_id / "timeline.json").is_file():
            snapshot = {
                "status": "done",
                "percent": 100,
                "stage": 4,
                "stage_summary": "已生成时间轴结果（历史任务）",
                "error": "",
                "label": "",
                "created_at": None,
                "finished_at": None,
                "has_result": True,
            }
        else:
            raise ValueError("任务不存在")
    return {"job_id": job_id, **snapshot}


def _get_result_markdown(job_id: Any, mode: Any, offset: Any, limit: Any) -> dict[str, Any]:
    job_id = _require_job_id(job_id)
    if not isinstance(mode, str) or mode.strip().lower() not in ("concise", "detailed"):
        raise ValueError("mode 仅支持 concise 或 detailed")
    if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
        raise ValueError("offset 须为非负整数")
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
        raise ValueError("limit 须为正整数")
    mode_key = mode.strip().lower()
    limit = min(limit, MAX_MARKDOWN_CHARS)
    base = server.RUNS_DIR.resolve()
    job_dir = (base / job_id).resolve()
    if not job_dir.is_relative_to(base):
        raise ValueError("任务不存在")
    preferred = "timeline_report_compact.md" if mode_key == "concise" else "timeline_report_full.md"
    target = None
    for name in (preferred, "timeline_report.md"):
        candidate = job_dir / name
        if candidate.is_file() and not candidate.is_symlink():
            target = candidate
            break
    if target is None:
        raise ValueError("未找到该任务的 Markdown 结果")
    try:
        raw_text = target.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ValueError("Markdown 结果无法读取") from exc
    text = redact_text(raw_text)
    total = len(text)
    chunk = text[offset:offset + limit]
    next_offset = offset + len(chunk) if offset + limit < total else None
    return {
        "job_id": job_id,
        "mode": mode_key,
        "offset": offset,
        "limit": limit,
        "total_chars": total,
        "next_offset": next_offset,
        "has_more": next_offset is not None,
        "content": chunk,
    }


def _search_library(query: Any, deep: Any, limit: Any) -> dict[str, Any]:
    if not isinstance(query, str) or not query.strip():
        raise ValueError("query 不能为空")
    if not isinstance(deep, bool):
        raise ValueError("deep 须为布尔值")
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
        raise ValueError("limit 须为正整数")
    limit = min(limit, MAX_SEARCH_LIMIT)
    query_text = query.strip()[:256]
    runs = server.RUNS_DIR
    runs.mkdir(parents=True, exist_ok=True)
    rows = library.search(runs, query_text, deep)
    hits: list[dict[str, Any]] = []
    for row in rows:
        uid = str(row.get("id") or "")
        if not _JOB_ID_RE.fullmatch(uid):
            continue
        sec = row.get("sec")
        hits.append({
            "job_id": uid,
            "title": str(row.get("title") or ""),
            "timestamp": library.clock(sec) if isinstance(sec, (int, float)) else "",
            "sec": sec if isinstance(sec, (int, float)) else None,
            "snippet": str(row.get("text") or ""),
        })
        if len(hits) >= limit:
            break
    return {"query": query_text, "deep": deep, "limit": limit, "count": len(hits), "hits": hits}


def _safe_call(function, *args):
    try:
        return redact(function(*args))
    except ToolError as exc:
        raise ToolError(redact_text(exc)) from None
    except Exception as exc:
        message = redact_text(str(exc) or "工具执行失败")
        log.warning("MCP 工具 %s 失败：%s（%s）", function.__name__, message, type(exc).__name__)
        raise ToolError(message) from None


mcp = MCPServer(
    "hatldw",
    version=APP_VERSION,
    instructions="哈基米省流 HaTLDW 无头工具：提交视频提取、查询任务、分页读取时间轴 Markdown、检索本地视频库；全部返回与错误均已脱敏。",
    log_level="WARNING",
)


@mcp.tool()
def extract_video(url_or_bv: str, quality: str = "720p", preset: str = "balanced",
                  ocr_enabled: bool = True, fetch_comments: bool = False) -> dict[str, Any]:
    """提交视频提取任务。url_or_bv 仅接受 http/https 视频链接或 B 站 BV 号（不接受本机路径）；返回 job_id 与初始状态。"""
    return _safe_call(_extract_video, url_or_bv, quality, preset, ocr_enabled, fetch_comments)


@mcp.tool()
def get_task_status(job_id: str) -> dict[str, Any]:
    """查询任务状态、百分比、阶段摘要与脱敏后的错误说明。"""
    return _safe_call(_get_task_status, job_id)


@mcp.tool()
def get_result_markdown(job_id: str, mode: str = "concise", offset: int = 0, limit: int = DEFAULT_MARKDOWN_LIMIT) -> dict[str, Any]:
    """分页读取任务时间轴 Markdown。mode 为 concise 或 detailed；limit 默认 12000、最大 30000 字符；返回 content 与 next_offset/has_more 游标。"""
    return _safe_call(_get_result_markdown, job_id, mode, offset, limit)


@mcp.tool()
def search_library(query: str, deep: bool = False, limit: int = 20) -> dict[str, Any]:
    """检索本地视频库，返回脱敏命中列表（job_id、标题、时间戳与摘要片段）；deep=True 时同时检索字幕与评论。"""
    return _safe_call(_search_library, query, deep, limit)


def _configure_logging() -> None:
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    log.handlers[:] = [handler]
    log.setLevel(logging.INFO)
    log.propagate = False


def main() -> None:
    _configure_logging()
    log.info("HaTLDW MCP %s 启动（stdio）", APP_VERSION)
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
