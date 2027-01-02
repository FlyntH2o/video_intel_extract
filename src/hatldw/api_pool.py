#!/usr/bin/env python3
"""
多免费 OpenAI 兼容 API 轮换池与故障切换引擎（0.1.1）
- 私有密钥仅保存在本机 api_pool.local.json（已在 .gitignore 中排除，严禁上云）
- 对外查询一律强制脱敏为 has_key + masked_key，绝不回传或打印明文 API Key
- 自动处理 HTTP 429/402/401/403/5xx 与连接超时冷却并无缝切换下一节点
- 统一适配智谱/DeepSeek 与 Qwen/vLLM 思考模式开关，遇 400/422 不支持参数自动剥离重试一次
"""

from __future__ import annotations

import json
import logging
import re
import shutil
import subprocess
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlparse, urlunparse
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener, urlopen
from email.utils import parsedate_to_datetime
from math import ceil

ProgressCallback = Callable[[dict[str, Any]], None]
log = logging.getLogger("hatldw.api_pool")
_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
_LOCAL_SERVICE_CACHE: dict[tuple[str, str], tuple[str, float]] = {}
_LOCAL_SERVICE_CACHE_LOCK = threading.Lock()
_LOCAL_SERVICE_CACHE_TTL = 10.0
VLM_ERROR_CODES = ("401", "403", "402", "429", "cooldown")
_VLM_ERROR_CODE_SET = frozenset(VLM_ERROR_CODES)


def _normalize_cooldown_error_code(value: Any) -> str:
    return value if isinstance(value, str) and value in _VLM_ERROR_CODE_SET else "cooldown"

FREE_API_PRESETS: list[dict[str, Any]] = [
    {
        "id": "zhipu-vision",
        "name": "智谱视觉（glm-4.6v-flash）",
        "provider": "zhipu",
        "base_url": "https://open.bigmodel.cn/api/paas/v4",
        "model": "glm-4.6v-flash",
        "capabilities": ["text", "vision"],
        "thinking_mode": "off",
        "enabled": False,
        "priority": 10,
    },
    {
        "id": "zhipu-text",
        "name": "智谱纯文本（glm-4.7-flash）",
        "provider": "zhipu",
        "base_url": "https://open.bigmodel.cn/api/paas/v4",
        "model": "glm-4.7-flash",
        "capabilities": ["text"],
        "thinking_mode": "off",
        "enabled": False,
        "priority": 20,
    },
    {
        "id": "google-ai-studio",
        "name": "Google AI Studio（gemini-3.5-flash-lite）",
        "provider": "google",
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai/",
        "model": "gemini-3.5-flash-lite",
        "capabilities": ["text", "vision"],
        "thinking_mode": "off",
        "enabled": False,
        "priority": 30,
    },
    {
        "id": "openrouter-free",
        "name": "OpenRouter 免费路由",
        "provider": "openrouter",
        "base_url": "https://openrouter.ai/api/v1",
        "model": "openrouter/free",
        "capabilities": ["text", "vision"],
        "thinking_mode": "off",
        "enabled": False,
        "priority": 40,
    },
    {
        "id": "groq-qwen",
        "name": "Groq（qwen3.8-27b）",
        "provider": "groq",
        "base_url": "https://api.groq.com/openai/v1",
        "model": "qwen/qwen3.8-27b",
        "alt_models": ["openai/gpt-oss-120b"],
        "capabilities": ["text"],
        "thinking_mode": "off",
        "enabled": False,
        "priority": 50,
    },
    {
        "id": "nvidia-nim",
        "name": "NVIDIA NIM",
        "provider": "nvidia",
        "base_url": "https://integrate.api.nvidia.com/v1",
        "model": "meta/llama-3.3-70b-instruct",
        "capabilities": ["text"],
        "thinking_mode": "off",
        "enabled": False,
        "priority": 60,
    },
    {
        "id": "local-lm-studio",
        "name": "本地 LM Studio / Ollama",
        "provider": "local",
        "base_url": "http://127.0.0.1:1234/v1",
        "model": "qwen3.5-9b",
        "capabilities": ["text", "vision"],
        "thinking_mode": "off",
        "enabled": False,
        "priority": 90,
    },
    {
        "id": "siliconflow-sensevoice",
        "name": "硅基流动 SenseVoice（FunAudioLLM/SenseVoiceSmall）",
        "provider": "siliconflow",
        "base_url": "https://api.siliconflow.cn/v1",
        "model": "FunAudioLLM/SenseVoiceSmall",
        "capabilities": ["asr"],
        "protocol": "openai",
        "max_concurrency": 2,
        "max_file_bytes": 52428800,
        "timestamp_mode": "none",
        "max_chunk_seconds": 40,
        "language_hint": ["zh", "en", "yue", "ja", "ko"],
        "thinking_mode": "off",
        "enabled": False,
        "priority": 110,
    },
    {
        "id": "groq-whisper-turbo",
        "name": "Groq Whisper（whisper-large-v3-turbo）",
        "provider": "groq",
        "base_url": "https://api.groq.com/openai/v1",
        "model": "whisper-large-v3-turbo",
        "capabilities": ["asr"],
        "protocol": "openai",
        "max_concurrency": 2,
        "rpm_limit": 10,
        "rpd_limit": 100,
        "ash_limit": 1800,
        "asd_limit": 7200,
        "max_file_bytes": 26214400,
        "timestamp_mode": "segment",
        "max_chunk_seconds": 480,
        "language_hint": ["*"],
        "thinking_mode": "off",
        "enabled": False,
        "priority": 120,
    },
    {
        "id": "cloudflare-whisper-turbo",
        "name": "Cloudflare Workers AI Whisper（large-v3-turbo）",
        "provider": "cloudflare",
        "base_url": "https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/run",
        "model": "@cf/openai/whisper-large-v3-turbo",
        "capabilities": ["asr"],
        "protocol": "native_cloudflare",
        "max_concurrency": 2,
        "max_file_bytes": 26214400,
        "timestamp_mode": "vtt",
        "max_chunk_seconds": 480,
        "language_hint": ["*"],
        "thinking_mode": "off",
        "enabled": False,
        "priority": 130,
    },
    {
        "id": "local-asr-openai",
        "name": "本地 OpenAI 兼容听写外挂",
        "provider": "local",
        "base_url": "http://127.0.0.1:8000/v1",
        "model": "",
        "capabilities": ["asr"],
        "protocol": "openai",
        "max_concurrency": 1,
        "max_file_bytes": 104857600,
        "timestamp_mode": "segment",
        "max_chunk_seconds": 480,
        "language_hint": ["*"],
        "thinking_mode": "off",
        "enabled": False,
        "priority": 160,
    },
    {
        "id": "deepgram-nova3",
        "name": "Deepgram Nova-3（赠金溢出）",
        "provider": "deepgram",
        "base_url": "https://api.deepgram.com/v1/listen",
        "model": "nova-3",
        "capabilities": ["asr"],
        "protocol": "native_deepgram",
        "max_concurrency": 3,
        "max_file_bytes": 104857600,
        "timestamp_mode": "word",
        "max_chunk_seconds": 480,
        "language_hint": ["*"],
        "is_gift_credit": True,
        "thinking_mode": "off",
        "enabled": False,
        "priority": 310,
    },
    {
        "id": "assemblyai-universal2",
        "name": "AssemblyAI Universal-2（赠金溢出）",
        "provider": "assemblyai",
        "base_url": "https://api.assemblyai.com/v2",
        "model": "universal-2",
        "capabilities": ["asr"],
        "protocol": "native_assemblyai",
        "max_concurrency": 3,
        "max_file_bytes": 104857600,
        "timestamp_mode": "word",
        "max_chunk_seconds": 480,
        "language_hint": ["*"],
        "is_gift_credit": True,
        "thinking_mode": "off",
        "enabled": False,
        "priority": 320,
    },
]

_VALID_THINKING_MODES = {"off", "on", "auto"}
_VALID_CAPS = {"text", "vision", "asr"}
_VALID_ASR_PROTOCOLS = {"openai", "native_cloudflare", "native_deepgram", "native_assemblyai"}
_VALID_TIMESTAMP_MODES = {"word", "segment", "vtt", "none"}


def _sanitize_error_text(text: str, secrets: tuple[str, ...] = ()) -> str:
    """脱敏上游错误正文，强制拦截密钥、Bearer Token 与完整邮箱域。"""
    safe = str(text or "")
    for secret in secrets:
        if secret and len(secret) >= 4:
            safe = safe.replace(secret, "[REDACTED]")
    safe = re.sub(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", "[email]", safe)
    safe = re.sub(r"(?i)\b(?:bearer|basic)\s+[A-Za-z0-9._~+/=-]{4,}", "Bearer [REDACTED]", safe)
    safe = re.sub(r"(?i)\btoken\s+[A-Za-z0-9._~+/=-]{4,}", "Token [REDACTED]", safe)
    safe = re.sub(r"(?i)\b(?:AQ\.|AIza|sk-|hf_|ghp_|github_pat_|xox[baprs]-)[A-Za-z0-9._~+/=-]{4,}", "[REDACTED]", safe)
    safe = re.sub(r"(?i)((?:x-goog-api-key|api[_-]?key|access[_-]?token|refresh[_-]?token|id[_-]?token|authorization|token|secret|cookie)\s*[:=]\s*)[^\s,;]+", r"\1[REDACTED]", safe)
    safe = re.sub(r"(?i)([?&](?:key|api_key|token|access_token)=)[^&\s]+", r"\1[REDACTED]", safe)
    return re.sub(r"\s+", " ", safe).strip()[:500]


def _read_http_error(exc: HTTPError, secrets: tuple[str, ...] = ()) -> dict[str, Any]:
    """有界读取并解析 HTTPError JSON，返回脱敏后的 status/message/details.reason。"""
    cached = getattr(exc, "_vie_safe_error", None)
    if isinstance(cached, dict):
        return cached
    raw = ""
    try:
        chunk = exc.read(16384)
        raw = chunk.decode("utf-8", errors="replace") if isinstance(chunk, (bytes, bytearray)) else str(chunk or "")
    except Exception:
        raw = ""
    status = ""
    message = ""
    reasons: list[str] = []
    try:
        body = json.loads(raw)
        err = body.get("error") if isinstance(body, dict) else None
        if isinstance(err, dict):
            status = str(err.get("status") or err.get("type") or "")
            message = str(err.get("message") or err.get("msg") or err.get("detail") or "")
            details = err.get("details") or []
            if isinstance(details, list):
                for item in details:
                    if isinstance(item, dict) and item.get("reason"):
                        reasons.append(str(item["reason"]))
        elif isinstance(body, dict):
            status = str(body.get("status") or "")
            message = str(body.get("message") or body.get("detail") or "")
    except (ValueError, TypeError):
        message = raw
    status = _sanitize_error_text(status, secrets)[:120]
    message = _sanitize_error_text(message, secrets)[:360]
    reasons = [_sanitize_error_text(x, secrets)[:120] for x in reasons[:8] if x]
    detail = " · ".join(p for p in (status, message, ("reason=" + ",".join(reasons)) if reasons else "") if p)
    if not detail:
        detail = _sanitize_error_text(raw, secrets)[:360]
    info = {
        "http_status": int(exc.code),
        "status": status,
        "message": message,
        "reasons": reasons,
        "detail": detail[:500],
    }
    setattr(exc, "_vie_safe_error", info)
    return info


def _is_google_native_node(node: dict[str, Any]) -> bool:
    return (str(node.get("provider") or "").strip().lower() == "google"
            or (urlparse(str(node.get("base_url") or "")).hostname or "").lower()
            == "generativelanguage.googleapis.com")


def _google_native_endpoint(node: dict[str, Any]) -> str:
    base = str(node.get("base_url") or "").strip().rstrip("/")
    model = str(node.get("model") or "").strip()
    if model.startswith("models/"):
        model = model[7:]
    parsed = urlparse(base)
    path = parsed.path.rstrip("/")
    if ":generateContent" in path:
        return base
    root = f"{parsed.scheme}://{parsed.netloc}"
    if path.endswith("/openai"):
        path = path[:-7]
    if "/models/" in path:
        path = path.split("/models/", 1)[0]
    if not path:
        path = "/v1beta"
    elif "/v1beta" not in path and "/v1alpha" not in path:
        path = (path[:-3] + "/v1beta") if path.endswith("/v1") else (path + "/v1beta")
    return f"{root}{path}/models/{quote(model, safe='-_.~')}:generateContent"


def _google_thinking_config(model: str, mode: str) -> dict[str, Any] | None:
    """按代际生成 thinkingConfig：2.5* 用 budget，3*/helium 用 minimal，4* 用 low 且绝不发 budget。"""
    m = str(mode or "").strip().lower()
    if m not in ("on", "off"):
        return None
    name = str(model or "").lower().split("/")[-1]
    on = m == "on"
    if "gemini-4" in name:
        return {"thinkingLevel": "high" if on else "low", "includeThoughts": False}
    if "gemini-3" in name or "gemini-helium" in name:
        return {"thinkingLevel": "high" if on else "minimal", "includeThoughts": False}
    if "gemini-2.5" in name or "gemini-2-5" in name or "thinking" in name:
        return {"thinkingBudget": -1 if on else 0, "includeThoughts": False}
    return None

def _google_content_parts(content: Any) -> list[dict[str, Any]]:
    if isinstance(content, str):
        return [{"text": content}]
    if not isinstance(content, list):
        return [{"text": str(content or "")}]
    parts: list[dict[str, Any]] = []
    for item in content:
        if isinstance(item, str):
            parts.append({"text": item})
            continue
        if not isinstance(item, dict):
            continue
        typ = str(item.get("type") or "")
        if typ in ("text", "input_text", "output_text"):
            if item.get("text") is not None:
                parts.append({"text": str(item.get("text"))})
        elif typ in ("image_url", "input_image"):
            image = item.get("image_url", item.get("url"))
            url = str((image.get("url") if isinstance(image, dict) else image) or "")
            match = re.match(r"^data:([^;,]+)?(;base64)?,(.*)$", url, re.S)
            if match and match.group(2) and match.group(3):
                parts.append({"inlineData": {"mimeType": match.group(1) or "image/jpeg", "data": match.group(3)}})
            elif url:
                parts.append({"fileData": {"mimeType": match.group(1) if match and match.group(1) else "image/jpeg", "fileUri": url}})
        elif "inlineData" in item:
            parts.append({"inlineData": item["inlineData"]})
        elif item.get("text") is not None:
            parts.append({"text": str(item.get("text"))})
    return parts


def _build_google_native_payload(messages: list[dict[str, Any]], model: str, thinking_mode: str,
                                 temperature: float, max_tokens: int | None) -> dict[str, Any]:
    contents: list[dict[str, Any]] = []
    system_parts: list[dict[str, Any]] = []
    for message in messages:
        if not isinstance(message, dict):
            continue
        role = str(message.get("role") or "user").lower()
        parts = _google_content_parts(message.get("content"))
        if not parts:
            continue
        if role in ("system", "developer"):
            system_parts.extend(parts)
            continue
        g_role = "model" if role == "assistant" else "user"
        if contents and contents[-1]["role"] == g_role:
            contents[-1]["parts"].extend(parts)
        else:
            contents.append({"role": g_role, "parts": parts})
    generation_config: dict[str, Any] = {"temperature": temperature}
    if max_tokens is not None:
        generation_config["maxOutputTokens"] = int(max_tokens)
    thinking = _google_thinking_config(model, thinking_mode)
    if thinking is not None:
        generation_config["thinkingConfig"] = thinking
    payload: dict[str, Any] = {"contents": contents, "generationConfig": generation_config}
    if system_parts:
        payload["systemInstruction"] = {"parts": system_parts}
    return payload


def mask_api_key(key: str) -> str:
    raw = str(key or "").strip()
    if not raw:
        return ""
    if len(raw) <= 10:
        return "***"
    prefix = raw[:3]
    suffix = raw[-4:]
    return f"{prefix}***{suffix}"


def _normalize_node(raw: dict[str, Any], fallback_priority: int = 50) -> dict[str, Any]:
    nid = str(raw.get("id") or f"node-{uuid.uuid4().hex[:8]}").strip()[:64]
    caps_raw = raw.get("capabilities")
    if isinstance(caps_raw, list):
        caps = [c for c in caps_raw if c in _VALID_CAPS] or ["text"]
    else:
        caps = ["text"]
    tmode = str(raw.get("thinking_mode") or "off").strip().lower()
    if tmode not in _VALID_THINKING_MODES:
        tmode = "off"
    try:
        prio = int(raw.get("priority", fallback_priority))
    except (TypeError, ValueError):
        prio = fallback_priority
    provider = str(raw.get("provider") or "custom").strip().lower()[:32]
    protocol = str(raw.get("protocol") or "").strip().lower()
    if protocol not in _VALID_ASR_PROTOCOLS:
        protocol = {"cloudflare": "native_cloudflare", "deepgram": "native_deepgram",
                    "assemblyai": "native_assemblyai"}.get(provider, "openai")
    default_ts = {"native_cloudflare": "vtt", "native_deepgram": "word",
                  "native_assemblyai": "word"}.get(protocol, "segment")
    timestamp_mode = str(raw.get("timestamp_mode") or default_ts).strip().lower()
    if timestamp_mode not in _VALID_TIMESTAMP_MODES:
        timestamp_mode = default_ts

    def _bounded_int(key: str, default: int, lo: int, hi: int) -> int:
        try:
            return max(lo, min(hi, int(raw.get(key, default))))
        except (TypeError, ValueError):
            return default

    hint_raw = raw.get("language_hint")
    if isinstance(hint_raw, str):
        hint_raw = re.split(r"[\s,;/]+", hint_raw)
    if isinstance(hint_raw, list):
        hints = [str(x).strip().lower() for x in hint_raw if str(x).strip()][:24]
    else:
        hints = []
    if not hints:
        hints = ["*"]
    return {
        "id": nid,
        "name": str(raw.get("name") or nid).strip()[:80],
        "provider": provider,
        "base_url": str(raw.get("base_url") or "").strip()[:300],
        "api_key": str(raw.get("api_key") or "").strip(),
        "model": str(raw.get("model") or "").strip()[:120],
        "capabilities": caps,
        "thinking_mode": tmode,
        "enabled": bool(raw.get("enabled", False)),
        "priority": max(1, min(999, prio)),
        "protocol": protocol,
        "max_concurrency": _bounded_int("max_concurrency", 1, 1, 16),
        "rpm_limit": _bounded_int("rpm_limit", 0, 0, 1000000),
        "rpd_limit": _bounded_int("rpd_limit", 0, 0, 10000000),
        "ash_limit": _bounded_int("ash_limit", 0, 0, 100000000),
        "asd_limit": _bounded_int("asd_limit", 0, 0, 1000000000),
        "max_file_bytes": _bounded_int("max_file_bytes", 26214400, 1048576, 1073741824),
        "max_chunk_seconds": _bounded_int("max_chunk_seconds", 480 if timestamp_mode != "none" else 40, 30, 600),
        "timestamp_mode": timestamp_mode,
        "language_hint": hints,
        "is_gift_credit": bool(raw.get("is_gift_credit", False)),
    }


def load_pool_config(path: Path) -> dict[str, Any]:
    default_cfg: dict[str, Any] = {
        "global_thinking_mode": "off",
        "nodes": [_normalize_node(p, p["priority"]) for p in FREE_API_PRESETS],
    }
    if not path.is_file():
        return default_cfg
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return default_cfg
        gmode = str(raw.get("global_thinking_mode") or "off").strip().lower()
        if gmode not in _VALID_THINKING_MODES:
            gmode = "off"
        nodes_raw = raw.get("nodes")
        if not isinstance(nodes_raw, list):
            return default_cfg
        nodes = [_normalize_node(n, (idx + 1) * 10) for idx, n in enumerate(nodes_raw) if isinstance(n, dict)]
        nodes.sort(key=lambda x: x["priority"])
        return {"global_thinking_mode": gmode, "nodes": nodes}
    except (OSError, json.JSONDecodeError):
        return default_cfg


def _norm_base_url(url: str) -> str:
    raw = str(url or "").strip()
    if not raw:
        return ""
    parsed = urlparse(raw)
    if parsed.scheme and parsed.netloc:
        path = parsed.path.rstrip("/")
        if parsed.username is not None or parsed.query or parsed.fragment:
            return ""
        return f"{parsed.scheme.lower()}://{parsed.netloc.lower()}{path}"
    return raw.rstrip("/").lower()


def _is_same_platform(a: dict[str, Any], b: dict[str, Any]) -> bool:
    # 服务商名称可编辑，复用密钥必须校验完整端点。
    url_a = _norm_base_url(str(a.get("base_url") or ""))
    url_b = _norm_base_url(str(b.get("base_url") or ""))
    return bool(url_a and url_a == url_b)


def save_pool_config(path: Path, incoming: dict[str, Any]) -> dict[str, Any]:
    """保留未提交新密钥节点的既有 api_key，支持同平台 inherit_key_from 安全继承，原子写入 api_pool.local.json。"""
    existing = load_pool_config(path)
    existing_by_id = {n["id"]: n for n in existing.get("nodes", [])}

    gmode = str(incoming.get("global_thinking_mode") or existing.get("global_thinking_mode") or "off").strip().lower()
    if gmode not in _VALID_THINKING_MODES:
        gmode = "off"

    nodes_in = incoming.get("nodes")
    if not isinstance(nodes_in, list):
        nodes_in = existing.get("nodes", [])

    cleaned_nodes: list[dict[str, Any]] = []
    inherit_map: dict[str, str] = {}
    clear_ids: set[str] = set()
    for idx, raw in enumerate(nodes_in):
        if not isinstance(raw, dict):
            continue
        norm = _normalize_node(raw, (idx + 1) * 10)
        clear_key = bool(raw.get("clear_key", False))
        if clear_key:
            norm["api_key"] = ""
            clear_ids.add(norm["id"])
        elif (not norm["api_key"] and norm["id"] in existing_by_id
              and _is_same_platform(norm, existing_by_id[norm["id"]])):
            norm["api_key"] = existing_by_id[norm["id"]].get("api_key", "")
        donor_id = str(raw.get("inherit_key_from") or "").strip()
        if donor_id:
            inherit_map[norm["id"]] = donor_id
        cleaned_nodes.append(norm)

    # 供体池：合并已有已存节点与本轮提交节点（本轮带新 key 者优先）
    donor_pool: dict[str, dict[str, Any]] = dict(existing_by_id)
    for norm in cleaned_nodes:
        if norm["api_key"] or norm["id"] not in donor_pool:
            donor_pool[norm["id"]] = norm

    for norm in cleaned_nodes:
        if norm["id"] in clear_ids or norm["api_key"]:
            continue
        donor_id = inherit_map.get(norm["id"], "")
        if not donor_id or donor_id not in donor_pool:
            continue
        donor = donor_pool[donor_id]
        if donor.get("api_key") and _is_same_platform(norm, donor):
            norm["api_key"] = donor["api_key"]

    cleaned_nodes.sort(key=lambda x: x["priority"])
    out = {"global_thinking_mode": gmode, "nodes": cleaned_nodes}
    tmp = path.with_suffix(".tmp.local")
    tmp.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)
    return out


def sanitize_pool_for_api(cfg: dict[str, Any], cooldown_map: dict[str, float] | None = None) -> dict[str, Any]:
    """强制脱敏：绝不向前端或日志返回明文 API Key。"""
    now = time.time()
    cmap = cooldown_map or {}
    safe_nodes: list[dict[str, Any]] = []
    for n in cfg.get("nodes", []):
        raw_key = str(n.get("api_key") or "")
        until = float(cmap.get(n["id"], 0.0) or 0.0)
        cooldown_left = max(1, int(round(until - now))) if until > now else 0
        safe_nodes.append(
            {
                "id": n["id"],
                "name": n["name"],
                "provider": n["provider"],
                "base_url": _norm_base_url(n["base_url"]),
                "model": n["model"],
                "capabilities": list(n.get("capabilities") or ["text"]),
                "thinking_mode": n.get("thinking_mode", "off"),
                "enabled": bool(n.get("enabled", False)),
                "priority": int(n.get("priority", 50)),
                "has_key": bool(raw_key) or str(n.get("provider") or "").strip().lower() in ("local", "ollama"),
                "masked_key": mask_api_key(raw_key),
                "cooldown_sec": cooldown_left,
                "protocol": n.get("protocol", "openai"),
                "max_concurrency": int(n.get("max_concurrency", 1)),
                "rpm_limit": int(n.get("rpm_limit", 0)),
                "rpd_limit": int(n.get("rpd_limit", 0)),
                "ash_limit": int(n.get("ash_limit", 0)),
                "asd_limit": int(n.get("asd_limit", 0)),
                "max_file_bytes": int(n.get("max_file_bytes", 26214400)),
                "max_chunk_seconds": int(n.get("max_chunk_seconds", 480)),
                "timestamp_mode": n.get("timestamp_mode", "segment"),
                "language_hint": list(n.get("language_hint") or ["*"]),
                "is_gift_credit": bool(n.get("is_gift_credit", False)),
            }
        )
    # 启用计数保留给旧客户端。指示灯只统计配置完整、未冷却的节点。
    configured = [n for n in safe_nodes if n["enabled"] and n["model"] and n["base_url"]
                  and (n["has_key"] or n["provider"] == "local")]
    ready = [n for n in configured if not n["cooldown_sec"]]
    return {
        "available_count": len(ready),
        "vision_available_count": sum("vision" in n["capabilities"] for n in ready),
        "asr_available_count": sum("asr" in n["capabilities"] for n in ready),
        "retry_after_sec": min((n["cooldown_sec"] for n in configured if n["cooldown_sec"]), default=0),
        "global_thinking_mode": cfg.get("global_thinking_mode", "off"),
        "nodes": safe_nodes,
        "enabled_count": sum(1 for x in safe_nodes if x["enabled"] and (x["has_key"] or x["provider"] == "local")),
        "vision_enabled_count": sum(
            1
            for x in safe_nodes
            if x["enabled"] and "vision" in (x.get("capabilities") or []) and (x["has_key"] or x["provider"] == "local")
        ),
        "asr_enabled_count": sum(
            1
            for x in safe_nodes
            if x["enabled"] and "asr" in (x.get("capabilities") or []) and (x["has_key"] or x["provider"] == "local")
        ),
        "presets": FREE_API_PRESETS,
    }


def is_loopback_url(url: str) -> bool:
    try:
        parsed = urlparse(str(url or "").strip())
        return parsed.scheme in ("http", "https") and (parsed.hostname or "").lower() in _LOOPBACK_HOSTS
    except ValueError:
        return False


def local_service_root(base_url: str) -> str:
    parsed = urlparse(str(base_url or "").strip())
    if not parsed.scheme or not parsed.netloc:
        return ""
    path = parsed.path.rstrip("/")
    if path.endswith("/chat/completions"):
        path = path[: -len("/chat/completions")]
    if path.endswith("/v1"):
        path = path[:-3]
    elif "/v1/" in path:
        path = path.split("/v1/", 1)[0]
    return urlunparse((parsed.scheme, parsed.netloc, path.rstrip("/"), "", "", ""))


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def local_http_json(url: str, method: str = "GET", payload: dict[str, Any] | None = None,
                    api_key: str = "", timeout: float = 5.0) -> tuple[int, Any]:
    """回环地址专用 JSON 请求：强制绕过系统代理、不跟随重定向，密钥不进入普通头。"""
    if not is_loopback_url(url):
        raise ValueError("仅允许本地回环地址")
    headers = {"Accept": "application/json"}
    body = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = Request(url, data=body, headers=headers, method=method)
    if api_key:
        req.add_unredirected_header("Authorization", f"Bearer {api_key}")
    opener = build_opener(ProxyHandler({}), _NoRedirect())
    try:
        with opener.open(req, timeout=max(0.1, float(timeout))) as resp:
            raw = resp.read(4 * 1024 * 1024).decode("utf-8", errors="replace")
            try:
                data = json.loads(raw) if raw.strip() else None
            except json.JSONDecodeError:
                # Ollama /api/generate 默认可能按 NDJSON 流式返回；取最后一条 JSON。
                rows: list[Any] = []
                try:
                    for line in raw.splitlines():
                        if line.strip():
                            rows.append(json.loads(line))
                except json.JSONDecodeError:
                    return int(getattr(resp, "status", 0) or 0), None
                data = rows[-1] if rows else None
            return int(getattr(resp, "status", 200) or 200), data
    except HTTPError as exc:
        try:
            exc.read(1024)
            exc.close()
        except Exception:
            pass
        return int(exc.code or 0), None
    except (URLError, TimeoutError, OSError, ValueError):
        return 0, None


def normalize_ollama_model_name(name: str) -> str:
    text = str(name or "").strip().lower()
    for prefix in ("registry.ollama.ai/", "library/"):
        if text.startswith(prefix):
            text = text[len(prefix):]
    if "/library/" in text:
        text = text.replace("/library/", "/", 1)
    tail = text.rsplit("/", 1)[-1]
    if ":" not in tail:
        text += ":latest"
    return text


def _ollama_ps_names(data: Any) -> list[str] | None:
    if not isinstance(data, dict) or not isinstance(data.get("models"), list):
        return None
    names: list[str] = []
    for item in data["models"]:
        if not isinstance(item, dict):
            return None
        name = item.get("name") or item.get("model")
        if not isinstance(name, str) or not name.strip():
            return None
        names.append(name.strip())
    return names


def _lmstudio_models(data: Any) -> list[dict[str, Any]] | None:
    if not isinstance(data, dict) or not isinstance(data.get("models"), list):
        return None
    models: list[dict[str, Any]] = []
    for item in data["models"]:
        if not isinstance(item, dict):
            return None
        instances = item.get("loaded_instances")
        if not isinstance(instances, list):
            return None
        ids: list[str] = []
        for instance in instances:
            if not isinstance(instance, dict) or not isinstance(instance.get("id"), str):
                return None
            ids.append(instance["id"])
        key = str(item.get("key") or item.get("id") or item.get("model") or "")
        models.append({"key": key, "instance_ids": ids})
    return models


def local_service_snapshot(base_url: str, api_key: str = "", timeout: float = 1.5) -> dict[str, Any]:
    """识别回环服务并返回已加载模型快照；响应结构不符一律判为 unknown。"""
    root = local_service_root(base_url)
    base = {"ok": False, "kind": "unknown", "root": root, "loaded": [], "models": [], "instance_ids": []}
    if not root or not is_loopback_url(base_url):
        base["kind"] = "remote"
        return base
    _, data = local_http_json(root + "/api/ps", api_key=api_key, timeout=timeout)
    names = _ollama_ps_names(data)
    if names is not None:
        return {**base, "ok": True, "kind": "ollama",
                "loaded": sorted({normalize_ollama_model_name(name) for name in names})}
    _, data = local_http_json(root + "/api/v1/models", api_key=api_key, timeout=timeout)
    models = _lmstudio_models(data)
    if models is not None:
        instance_ids = sorted({iid for model in models for iid in model["instance_ids"]})
        return {**base, "ok": True, "kind": "lm_studio", "models": models, "instance_ids": instance_ids}
    return base


def local_service_kind(base_url: str, api_key: str = "", *, use_cache: bool = True, timeout: float = 1.0) -> str:
    if not is_loopback_url(base_url):
        return "remote"
    root = local_service_root(base_url)
    key = (root, api_key or "")
    now = time.time()
    if use_cache:
        with _LOCAL_SERVICE_CACHE_LOCK:
            cached = _LOCAL_SERVICE_CACHE.get(key)
            if cached and now - cached[1] < _LOCAL_SERVICE_CACHE_TTL:
                return cached[0]
    kind = str(local_service_snapshot(base_url, api_key=api_key, timeout=timeout).get("kind") or "unknown")
    with _LOCAL_SERVICE_CACHE_LOCK:
        _LOCAL_SERVICE_CACHE[key] = (kind, now)
    return kind


def ollama_version_diagnostic() -> str:
    exe = shutil.which("ollama")
    if not exe:
        return ""
    try:
        proc = subprocess.run([exe, "--version"], capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=3, check=False,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        text = (proc.stdout or proc.stderr or "").strip().splitlines()
        return _sanitize_error_text(text[0] if text else "")[:120]
    except (OSError, subprocess.SubprocessError):
        return ""


def build_thinking_extra_body(provider: str, mode: str) -> dict[str, Any] | None:
    """按供应商适配思考模式开关参数。"""
    m = str(mode or "off").strip().lower()
    if m == "auto":
        return None
    enabled = (m == "on")
    prov = str(provider or "").strip().lower()
    if prov in ("zhipu", "deepseek"):
        return {"thinking": {"type": "enabled" if enabled else "disabled"}}
    return {"chat_template_kwargs": {"enable_thinking": enabled}}


def _cooldown_duration_for_status(status_code: int | None, retry_after: str = "") -> int:
    if status_code == 402:
        return 900  # 15 分钟
    if status_code in (401, 403):
        return 300  # 5 分钟
    if status_code in (429, 503) and retry_after:
        try:
            delay = (int(retry_after) if retry_after.isdigit()
                     else ceil(parsedate_to_datetime(retry_after).timestamp() - time.time()))
            return min(3600, max(1, delay)) if delay > 0 else 60
        except (ValueError, TypeError, OverflowError, OSError):
            pass
    return 60


class ApiPoolClient:
    """线程安全的免费 API 轮换与故障转移客户端。"""

    def __init__(self, config_path: Path | None = None, config_data: dict[str, Any] | None = None) -> None:
        self.config_path = config_path
        self._config_data = config_data
        self._lock = threading.Lock()
        self._cooldowns: dict[str, float] = {}
        self._cooldown_codes: dict[str, str] = {}
        self._last_call_ts: dict[str, float] = {}
        self._asr_request_times: dict[str, list[float]] = {}
        self._asr_audio_times: dict[str, list[tuple[float, float]]] = {}
        self._no_extra_body: set[str] = set()
        self._google_minimal_unsupported: set[str] = set()

    def get_config(self) -> dict[str, Any]:
        if self._config_data is not None:
            return self._config_data
        if self.config_path is not None:
            return load_pool_config(self.config_path)
        return {"global_thinking_mode": "off", "nodes": []}

    def get_cooldowns_snapshot(self) -> dict[str, float]:
        with self._lock:
            return dict(self._cooldowns)

    def mark_cooldown(self, node_id: str, seconds: float, error_code: str = "cooldown") -> None:
        """线程安全地写入冷却截止时刻（epoch 秒），并记录最近一次触发冷却的错误码。"""
        code = _normalize_cooldown_error_code(error_code)
        with self._lock:
            now = time.time()
            until = now + max(0.0, float(seconds))
            previous = self._cooldowns.get(node_id, 0.0)
            if previous <= now:
                previous = 0.0
            new_until = max(previous, until)
            if new_until > now:
                self._cooldowns[node_id] = new_until
                if new_until > previous or not self._cooldown_codes.get(node_id):
                    self._cooldown_codes[node_id] = code
            else:
                self._cooldowns.pop(node_id, None)
                self._cooldown_codes.pop(node_id, None)

    def is_cooling(self, node_id: str) -> bool:
        with self._lock:
            if self._cooldowns.get(node_id, 0.0) <= time.time():
                self._cooldowns.pop(node_id, None)
                self._cooldown_codes.pop(node_id, None)
                return False
            return True

    def _clear_cooldown(self, node_id: str) -> None:
        with self._lock:
            self._cooldowns.pop(node_id, None)
            self._cooldown_codes.pop(node_id, None)

    def active_cooldown_error_code(self, capability: str = "vision", allow_local: bool = True) -> str:
        """按 401/403 > 402 > 429 > cooldown 返回当前活跃冷却的错误码；无冷却返回空串。"""
        nodes = self.available_nodes(capability, allow_local=allow_local)
        if not nodes:
            return ""
        active: set[str] = set()
        now = time.time()
        with self._lock:
            for node in nodes:
                nid = str(node.get("id") or "")
                if self._cooldowns.get(nid, 0.0) <= now:
                    if nid in self._cooldowns or nid in self._cooldown_codes:
                        self._cooldowns.pop(nid, None)
                        self._cooldown_codes.pop(nid, None)
                    continue
                code = self._cooldown_codes.get(nid, "cooldown")
                active.add(code if isinstance(code, str) and code in _VLM_ERROR_CODE_SET else "cooldown")
        for code in VLM_ERROR_CODES:
            if code in active:
                return code
        return ""

    def asr_budget_blocked(self, node: dict[str, Any], audio_sec: float) -> bool:
        """ASR 滚动预算（RPM/RPD/ASH/ASD），状态挂在客户端上跨任务保留。"""
        nid = str(node.get("id") or "")
        rpm = int(node.get("rpm_limit") or 0)
        rpd = int(node.get("rpd_limit") or 0)
        ash = int(node.get("ash_limit") or 0)
        asd = int(node.get("asd_limit") or 0)
        with self._lock:
            now = time.time()
            reqs = [t for t in self._asr_request_times.get(nid, []) if now - t < 86400.0]
            self._asr_request_times[nid] = reqs
            auds = [(t, s) for t, s in self._asr_audio_times.get(nid, []) if now - t < 86400.0]
            self._asr_audio_times[nid] = auds
            if rpm and sum(1 for t in reqs if now - t < 60.0) >= rpm:
                return True
            if rpd and len(reqs) >= rpd:
                return True
            if ash and sum(s for t, s in auds if now - t < 3600.0) + audio_sec > ash:
                return True
            if asd and sum(s for _t, s in auds) + audio_sec > asd:
                return True
        return False

    def record_asr_usage(self, node_id: str, audio_sec: float) -> None:
        with self._lock:
            now = time.time()
            self._asr_request_times.setdefault(node_id, []).append(now)
            self._asr_audio_times.setdefault(node_id, []).append((now, max(0.0, float(audio_sec))))

    def _effective_thinking(self, cfg: dict[str, Any], node: dict[str, Any], override: str | None) -> str:
        if override in ("off", "on"):
            return override
        gmode = str(cfg.get("global_thinking_mode") or "auto").lower()
        if gmode in ("off", "on"):
            return gmode
        nmode = str(node.get("thinking_mode") or "off").lower()
        return nmode if nmode in _VALID_THINKING_MODES else "off"

    def _mark_cooldown(self, node_id: str, seconds: int, error_code: str = "cooldown") -> None:
        self.mark_cooldown(node_id, max(1.0, float(seconds)), error_code)

    def _is_cooling(self, node_id: str) -> bool:
        return self.is_cooling(node_id)

    def _http_post_json(
        self,
        url: str,
        api_key: str,
        payload: dict[str, Any],
        timeout: float = 35.0,
        *,
        headers_extra: dict[str, str] | None = None,
        use_bearer: bool = True,
    ) -> dict[str, Any]:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        secret_names = {"authorization", "x-goog-api-key"}
        secret_headers: dict[str, str] = {}
        for name, value in (headers_extra or {}).items():
            # 鉴权头走 unredirected，重定向时不会泄露给第三方域名。
            if name.lower() in secret_names:
                secret_headers[name] = value
            else:
                headers[name] = value
        req = Request(url, data=body, headers=headers, method="POST")
        if api_key and use_bearer:
            secret_headers["Authorization"] = f"Bearer {api_key}"
        for name, value in secret_headers.items():
            req.add_unredirected_header(name, value)
        opener = build_opener(ProxyHandler({})) if is_loopback_url(url) else None
        open_call = opener.open if opener is not None else urlopen
        with open_call(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="ignore")
            return json.loads(raw) if raw.strip() else {}

    def _call_google_native(
        self,
        node: dict[str, Any],
        messages: list[dict[str, Any]],
        thinking_mode: str,
        temperature: float = 0.2,
        max_tokens: int | None = None,
        timeout: float = 35.0,
    ) -> str:
        api_key = str(node.get("api_key") or "").strip()
        if not api_key:
            raise RuntimeError("节点未配置 API Key")
        node_id = node["id"]
        payload = _build_google_native_payload(messages, str(node.get("model") or ""), thinking_mode, temperature, max_tokens)
        gen_cfg = payload["generationConfig"]
        with self._lock:
            skip_thinking = node_id in self._no_extra_body
            prefer_low = node_id in self._google_minimal_unsupported
        if skip_thinking:
            gen_cfg.pop("thinkingConfig", None)
        elif (prefer_low and isinstance(gen_cfg.get("thinkingConfig"), dict)
              and gen_cfg["thinkingConfig"].get("thinkingLevel") == "minimal"):
            gen_cfg["thinkingConfig"] = {**gen_cfg["thinkingConfig"], "thinkingLevel": "low"}
        thinking_cfg = gen_cfg.get("thinkingConfig")
        # 失败链：原配置 → 仅在 minimal 被拒时降级 low → 剥离 thinkingConfig。
        variants = [payload]
        if isinstance(thinking_cfg, dict) and thinking_cfg.get("thinkingLevel") == "minimal":
            low_payload = json.loads(json.dumps(payload))
            low_payload["generationConfig"]["thinkingConfig"]["thinkingLevel"] = "low"
            variants.append(low_payload)
        if thinking_cfg:
            bare_payload = json.loads(json.dumps(payload))
            bare_payload["generationConfig"].pop("thinkingConfig", None)
            variants.append(bare_payload)
        url = _google_native_endpoint(node)
        idx = 0
        while True:
            body = variants[idx]
            try:
                data = self._http_post_json(url, api_key, body, timeout=timeout, use_bearer=False,
                                            headers_extra={"x-goog-api-key": api_key})
                break
            except HTTPError as exc:
                _read_http_error(exc, (api_key,))
                exc.close()
                if exc.code in (400, 422) and idx + 1 < len(variants):
                    next_thinking = variants[idx + 1]["generationConfig"].get("thinkingConfig")
                    if (isinstance(thinking_cfg, dict) and thinking_cfg.get("thinkingLevel") == "minimal"
                            and isinstance(next_thinking, dict) and next_thinking.get("thinkingLevel") == "low"):
                        with self._lock:
                            self._google_minimal_unsupported.add(node_id)
                    if not next_thinking:
                        with self._lock:
                            self._no_extra_body.add(node_id)
                    idx += 1
                    continue
                raise
        candidates = data.get("candidates") or []
        if not candidates or not isinstance(candidates[0], dict):
            feedback = data.get("promptFeedback") or {}
            blocked = str(feedback.get("blockReason") or "").strip()
            raise RuntimeError("Gemini 接口未返回有效 candidates" + (f"（{blocked}）" if blocked else ""))
        content = candidates[0].get("content") or {}
        parts = content.get("parts") or []
        text = "".join(str(p.get("text") or "") for p in parts if isinstance(p, dict) and p.get("thought") is not True)
        return text.strip()

    def _call_single_node(
        self,
        node: dict[str, Any],
        messages: list[dict[str, Any]],
        thinking_mode: str,
        temperature: float = 0.2,
        max_tokens: int | None = None,
        timeout: float = 35.0,
    ) -> str:
        base_url = str(node.get("base_url") or "").rstrip("/")
        if not base_url:
            raise RuntimeError("节点缺少 base_url")
        endpoint = base_url if base_url.endswith("/chat/completions") else f"{base_url}/chat/completions"
        api_key = str(node.get("api_key") or "").strip()
        if not api_key and str(node.get("provider") or "").strip().lower() not in ("local", "ollama"):
            raise RuntimeError("节点未配置 API Key")
        local = is_loopback_url(base_url)
        effective_timeout = max(float(timeout), 120.0) if local else float(timeout)
        provider = str(node.get("provider") or "").strip().lower()
        is_ollama = provider == "ollama" or (local and local_service_kind(base_url, api_key, timeout=1.0) == "ollama")

        if _is_google_native_node(node):
            return self._call_google_native(node, messages, thinking_mode, temperature, max_tokens, effective_timeout)

        payload: dict[str, Any] = {
            "model": node.get("model") or "",
            "messages": messages,
            "temperature": temperature,
        }
        if max_tokens is not None:
            payload["max_tokens"] = int(max_tokens)

        node_id = node["id"]
        with self._lock:
            skip_extra = node_id in self._no_extra_body
        extra = None if skip_extra else build_thinking_extra_body(node.get("provider", ""), thinking_mode)
        if extra:
            payload.update(extra)
        thinking_fields: set[str] = set(extra or {})
        if is_ollama and thinking_mode == "off" and not skip_extra:
            payload["reasoning_effort"] = "none"
            thinking_fields.add("reasoning_effort")
            log.info("本地视觉节点 %s 关闭思考：发送 reasoning_effort=none", node.get("name") or node_id)

        try:
            data = self._http_post_json(endpoint, api_key, payload, timeout=effective_timeout)
        except HTTPError as exc:
            _read_http_error(exc, (api_key,))
            exc.close()
            if exc.code in (400, 422) and thinking_fields:
                # 自动剥离不被支持的思考模式参数并记住该节点
                with self._lock:
                    self._no_extra_body.add(node_id)
                log.warning("节点 %s 不支持思考控制字段 %s（HTTP %s），已剥离并重试",
                            node.get("name") or node_id, sorted(thinking_fields), exc.code)
                clean_payload = {k: v for k, v in payload.items() if k not in thinking_fields}
                try:
                    data = self._http_post_json(endpoint, api_key, clean_payload, timeout=effective_timeout)
                except HTTPError as retry_exc:
                    _read_http_error(retry_exc, (api_key,))
                    retry_exc.close()
                    raise
            else:
                raise

        choices = data.get("choices") or []
        if not choices or not isinstance(choices[0], dict):
            raise RuntimeError("接口未返回有效 choices")
        msg = choices[0].get("message") or {}
        content = msg.get("content")
        if is_ollama and msg.get("reasoning_content") or is_ollama and msg.get("reasoning"):
            log.warning("本地 Ollama 节点 %s 在关闭思考后仍返回思考内容，已忽略思考字段", node.get("name") or node_id)
        return str(content or "").strip()

    def available_nodes(self, capability: str = "text", allow_local: bool = True) -> list[dict[str, Any]]:
        cfg = self.get_config()
        cands = [
            n
            for n in cfg.get("nodes", [])
            if n.get("enabled")
            and capability in (n.get("capabilities") or ["text"])
            and (n.get("api_key") or str(n.get("provider") or "").strip().lower() in ("local", "ollama"))
            and n.get("base_url")
            and n.get("model")
            and (allow_local or not (
                str(n.get("provider") or "").strip().lower() == "local"
                and is_loopback_url(str(n.get("base_url") or ""))
            ))
        ]
        cands.sort(key=lambda x: int(x.get("priority", 50)))
        return cands

    def next_available_wait_sec(self, capability: str = "vision", allow_local: bool = True) -> int | None:
        """无配置返回 None，至少一个就绪返回 0；否则取最早解封时刻。"""
        nodes = self.available_nodes(capability, allow_local=allow_local)
        if not nodes:
            return None
        with self._lock:
            first = min(self._cooldowns.get(n["id"], 0) for n in nodes)
        return max(0, ceil(first - time.time()))

    def _sleep_cancelable(self, seconds: float, cancel_event: Any = None) -> None:
        end_ts = time.time() + max(0.0, float(seconds))
        while time.time() < end_ts:
            if cancel_event is not None and cancel_event.is_set():
                raise InterruptedError("任务已取消")
            remain = end_ts - time.time()
            time.sleep(min(0.2, max(0.01, remain)))

    def chat_completion(
        self,
        messages: list[dict[str, Any]],
        capability: str = "text",
        thinking_override: str | None = None,
        temperature: float = 0.2,
        max_tokens: int | None = None,
        timeout: float = 35.0,
        min_interval_sec: float = 0.0,
        max_429_retries: int = 0,
        cancel_event: Any = None,
        log_fn: Callable[[str], None] | None = None,
        allow_local: bool = True,
        on_node_attempt: Callable[[dict[str, Any]], None] | None = None,
    ) -> tuple[str | None, str]:
        """按优先级轮换调用免费 API 池；支持节流间隔与 429 短退避重试，全部失败不阻断主流程。"""
        cfg = self.get_config()
        cands = self.available_nodes(capability=capability, allow_local=allow_local)
        if not cands:
            return None, f"未启用具备 {capability} 能力的可用 API 节点"

        errors: list[str] = []
        for idx, node in enumerate(cands):
            nid = node["id"]
            if self._is_cooling(nid):
                errors.append(f"{node['name']}(冷却中)")
                continue
            tmode = self._effective_thinking(cfg, node, thinking_override)
            is_local = str(node.get("provider") or "").lower() == "local"
            has_alt = any(not self._is_cooling(c["id"]) for c in cands[idx + 1 :])
            retries_left = max(0, int(max_429_retries)) if (not is_local and not has_alt) else 0
            attempt = 0

            while True:
                # 多任务竞争同一节点时，检查间隔和预留发送时刻需要持有同一把锁。
                while True:
                    if cancel_event is not None and cancel_event.is_set():
                        raise InterruptedError("任务已取消")
                    with self._lock:
                        now = time.time()
                        cooling = self._cooldowns.get(nid, 0) > now
                        wait_need = 0 if is_local else self._last_call_ts.get(nid, 0) + min_interval_sec - now
                        if cooling or wait_need <= 0:
                            if not cooling:
                                self._last_call_ts[nid] = now
                            break
                    self._sleep_cancelable(wait_need, cancel_event=cancel_event)
                if cooling:
                    errors.append("节点冷却中")
                    break
                try:
                    if on_node_attempt is not None:
                        try:
                            on_node_attempt(node)
                        except Exception as hook_exc:
                            log.warning("视觉节点调用前回调失败：%s", type(hook_exc).__name__)
                    content = self._call_single_node(
                        node,
                        messages,
                        thinking_mode=tmode,
                        temperature=temperature,
                        max_tokens=max_tokens,
                        timeout=timeout,
                    )
                    self._clear_cooldown(nid)
                    return content, f"命中节点：{node['name']}（思考：{tmode}）"
                except HTTPError as exc:
                    retry_after_hdr = (exc.headers or {}).get("Retry-After", "")
                    err_info = _read_http_error(exc, (str(node.get("api_key") or ""),))
                    http_code = str(exc.code)
                    exc.close()
                    if exc.code == 429 and retries_left > 0:
                        attempt += 1
                        retries_left -= 1
                        try:
                            ra_val = int(float(retry_after_hdr)) if retry_after_hdr else 0
                        except (TypeError, ValueError):
                            ra_val = 0
                        backoff = max(ra_val, min(12, 4 * attempt))
                        backoff = min(15, backoff)
                        if log_fn:
                            log_fn(f"API 节点限频：{node['name']} HTTP 429，退避 {backoff}s 后第 {attempt} 次重试...")
                        self._sleep_cancelable(backoff, cancel_event=cancel_event)
                        continue
                    cd = _cooldown_duration_for_status(exc.code, retry_after_hdr)
                    if exc.code == 429 and max_429_retries > 0 and not has_alt:
                        cd = min(cd, 30)
                    self._mark_cooldown(nid, cd, http_code)
                    detail = str(err_info.get("detail") or "")[:300]
                    note = f"{node['name']}: HTTP {exc.code}" + (f"（{detail}）" if detail else "") + f"，已冷却 {cd}s"
                    errors.append(note)
                    if log_fn:
                        log_fn(f"API 节点切换：{note}")
                    break
                except (URLError, TimeoutError, OSError) as exc:
                    self._mark_cooldown(nid, 60)
                    note = f"{node['name']}: 连接超时/异常（{type(exc).__name__}），已冷却 60s"
                    errors.append(note)
                    if log_fn:
                        log_fn(f"API 节点切换：{note}")
                    break
                except Exception as exc:
                    self._mark_cooldown(nid, 60)
                    note = f"{node['name']}: 调用异常（{type(exc).__name__}）"
                    errors.append(note)
                    if log_fn:
                        log_fn(f"API 节点切换：{note}")
                    break

        return None, "；".join(errors) or "API 轮换池全部节点不可用"

    def test_node(self, node_cfg: dict[str, Any], thinking_override: str | None = None) -> dict[str, Any]:
        """对指定节点做最小连通性探测（零明文密钥回显）。"""
        cfg = self.get_config()
        norm = _normalize_node(node_cfg)
        if not norm["api_key"] and norm["id"]:
            for ex in cfg.get("nodes", []):
                if ex["id"] == norm["id"] and ex.get("api_key") and _is_same_platform(norm, ex):
                    norm["api_key"] = ex["api_key"]
                    break
        if not norm["api_key"]:
            donor_id = str(node_cfg.get("inherit_key_from") or "").strip()
            if donor_id:
                for ex in cfg.get("nodes", []):
                    if ex["id"] == donor_id and ex.get("api_key") and _is_same_platform(norm, ex):
                        norm["api_key"] = ex["api_key"]
                        break
        caps = set(norm.get("capabilities") or [])
        if "asr" in caps and "text" not in caps and "vision" not in caps:
            return self._test_asr_node(norm)
        tmode = self._effective_thinking(cfg, norm, thinking_override)
        t0 = time.perf_counter()
        try:
            reply = self._call_single_node(
                norm,
                [{"role": "user", "content": "请回复OK"}],
                thinking_mode=tmode,
                temperature=0.0,
                max_tokens=8,
                timeout=15.0,
            )
            ms = int(round((time.perf_counter() - t0) * 1000))
            return {
                "ok": True,
                "latency_ms": ms,
                "model": norm["model"],
                "thinking_mode": tmode,
                "message": f"连通正常（{ms} ms，思考：{tmode}，响应：{(reply or '空')[:20]}）",
            }
        except HTTPError as exc:
            ms = int(round((time.perf_counter() - t0) * 1000))
            info = _read_http_error(exc, (str(norm.get("api_key") or ""),))
            exc.close()
            reason_txt = " · ".join(p for p in (info.get("status"), info.get("message"),
                                                   ("reason=" + ",".join(info.get("reasons") or [])) if info.get("reasons") else "") if p)
            return {
                "ok": False,
                "latency_ms": ms,
                "model": norm["model"],
                "http_status": exc.code,
                "error_status": info.get("status", ""),
                "error_reason": ", ".join(info.get("reasons") or []),
                "message": f"HTTP {exc.code}（{ms} ms）" + (f" · {reason_txt}" if reason_txt else ""),
            }
        except Exception as exc:
            ms = int(round((time.perf_counter() - t0) * 1000))
            return {
                "ok": False,
                "latency_ms": ms,
                "model": norm["model"],
                "message": f"连接失败（{type(exc).__name__}，{ms} ms）",
            }

    def _test_asr_node(self, norm: dict[str, Any]) -> dict[str, Any]:
        """纯 ASR 节点用 0.5s 测试音探测听写端点，绝不请求 /chat/completions。"""
        protocol = str(norm.get("protocol") or "openai")
        model = str(norm.get("model") or "")
        base_url = str(norm.get("base_url") or "").strip()
        key = str(norm.get("api_key") or "")
        t0 = time.perf_counter()

        def _fail(message: str, status: int | None = None) -> dict[str, Any]:
            ms = int(round((time.perf_counter() - t0) * 1000))
            if key:
                message = message.replace(key, "[REDACTED]")
            out: dict[str, Any] = {"ok": False, "latency_ms": ms, "protocol": protocol, "model": model,
                                   "message": _sanitize_error_text(message, (key,))}
            if status is not None:
                out["http_status"] = int(status)
            return out

        if not base_url:
            return _fail("节点缺少 base_url")
        if protocol == "native_cloudflare" and "{account_id}" in base_url:
            return _fail("Cloudflare 节点缺少 account_id：请将 base_url 中的 {account_id} 替换为真实账户 ID 后重试")
        if not model:
            return _fail("节点缺少 model")
        if not key and norm.get("provider") != "local":
            return _fail("节点未配置 API Key")
        try:
            from hatldw.asr_router import probe_asr_node

            probe_asr_node(norm, timeout=15.0)
            ms = int(round((time.perf_counter() - t0) * 1000))
            return {"ok": True, "latency_ms": ms, "protocol": protocol, "model": model,
                    "message": f"连通正常（{ms} ms，协议：{protocol}，模型：{model}）"}
        except Exception as exc:
            status = getattr(exc, "status", None)
            detail = _sanitize_error_text(str(exc), (key,))
            if status is not None:
                return _fail(detail or f"HTTP {status}（{int(round((time.perf_counter() - t0) * 1000))} ms）",
                             int(status))
            ms = int(round((time.perf_counter() - t0) * 1000))
            return _fail(f"连接失败（{type(exc).__name__}，{ms} ms）")
