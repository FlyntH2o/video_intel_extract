#!/usr/bin/env python3
"""HaTLDW 轻量在线多语种 ASR 轮换池：静音切片、动态抢单、确定性合并与通用断点缓存。"""

from __future__ import annotations

import hashlib
import html
import json
import math
import os
import re
import tempfile
import threading
import time
import unicodedata
import uuid
from pathlib import Path
from typing import Any, Callable
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse
from urllib.request import Request, urlopen

import av
import numpy as np

from hatldw.api_pool import (
    _cooldown_duration_for_status,
    _normalize_node,
    _read_http_error,
    _sanitize_error_text,
)
from hatldw.paths import resolve_data_dir

SAMPLE_RATE = 16000
MP3_BITRATE = 24000
SILENCE_DB = -30.0
MIN_SILENCE_SEC = 0.45
CHUNK_OVERLAP_SEC = 2.0
TIMED_CHUNK_MIN_SEC = 300.0
TIMED_CHUNK_TARGET_SEC = 420.0
TIMED_CHUNK_MAX_SEC = 480.0
SHORT_CHUNK_MIN_SEC = 30.0
SHORT_CHUNK_TARGET_SEC = 40.0
SHORT_CHUNK_MAX_SEC = 45.0
MAX_GLOBAL_CONCURRENCY = 6
_MAX_RESPONSE_BYTES = 16 * 1024 * 1024
_ANALYSIS_HOP_SEC = 0.02


class AsrError(RuntimeError):
    """ASR 供应商/协议错误；消息已脱敏。"""

    def __init__(self, message: str, status: int | None = None, retry_after: str = "") -> None:
        super().__init__(message)
        self.status = status
        self.retry_after = retry_after


def _fmt_ts(sec: float) -> str:
    sec = max(0.0, float(sec or 0.0))
    h = int(sec // 3600)
    m = int((sec % 3600) // 60)
    s = int(sec % 60)
    return f"{h}:{m:02d}:{s:02d}" if h > 0 else f"{m:02d}:{s:02d}"


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as fp:
        for block in iter(lambda: fp.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        tmp.write_bytes(data)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _atomic_json(path: Path, data: dict[str, Any]) -> None:
    _atomic_write(path, json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8"))


def _decode_audio_mono16k(path: Path) -> np.ndarray:
    samples: list[np.ndarray] = []
    with av.open(str(path)) as container:
        if not container.streams.audio:
            raise AsrError("输入文件没有音轨")
        resampler = av.AudioResampler(format="s16", layout="mono", rate=SAMPLE_RATE)
        for frame in container.decode(audio=0):
            for out in resampler.resample(frame):
                arr = out.to_ndarray()
                samples.append(np.asarray(arr, dtype=np.float32).reshape(-1) / 32768.0)
        for out in resampler.resample(None):
            arr = out.to_ndarray()
            samples.append(np.asarray(arr, dtype=np.float32).reshape(-1) / 32768.0)
    return np.concatenate(samples) if samples else np.zeros(0, dtype=np.float32)


def _encode_mp3_16k_mono(samples: np.ndarray, out_path: Path, bitrate: int = MP3_BITRATE) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_name(f".{out_path.stem}.{uuid.uuid4().hex[:8]}.tmp.mp3")
    pcm = np.clip(np.asarray(samples, dtype=np.float32) * 32768.0, -32768, 32767).astype(np.int16).reshape(1, -1)
    try:
        with av.open(str(tmp), "w", format="mp3") as container:
            stream = container.add_stream("mp3", rate=SAMPLE_RATE)
            cc = stream.codec_context
            cc.format = "s16p"
            cc.layout = "mono"
            cc.bit_rate = int(bitrate)
            cc.rate = SAMPLE_RATE
            if pcm.shape[1] == 0:
                pcm = np.zeros((1, 1600), dtype=np.int16)
            for offset in range(0, pcm.shape[1], SAMPLE_RATE):
                frame = av.AudioFrame.from_ndarray(pcm[:, offset:offset + SAMPLE_RATE].copy(), format="s16p", layout="mono")
                frame.sample_rate = SAMPLE_RATE
                frame.pts = offset
                for packet in stream.encode(frame):
                    container.mux(packet)
            for packet in stream.encode(None):
                container.mux(packet)
        os.replace(tmp, out_path)
    finally:
        tmp.unlink(missing_ok=True)


def extract_audio_16k_mono_mp3(source_media: Path, out_path: Path) -> dict[str, Any]:
    """用 PyAV 抽取 16 kHz 单声道 24 kbps MP3（约 10 分钟 1.72 MB）。"""
    t0 = time.perf_counter()
    samples = _decode_audio_mono16k(Path(source_media))
    _encode_mp3_16k_mono(samples, Path(out_path))
    return {
        "audio_path": str(out_path),
        "sample_rate": SAMPLE_RATE,
        "channels": 1,
        "bitrate": MP3_BITRATE,
        "duration_sec": round(len(samples) / float(SAMPLE_RATE), 3),
        "size_bytes": Path(out_path).stat().st_size,
        "elapsed_sec": round(time.perf_counter() - t0, 2),
    }


def _find_silences(samples: np.ndarray, silence_db: float = SILENCE_DB, min_silence_sec: float = MIN_SILENCE_SEC,
                   sample_rate: int = SAMPLE_RATE) -> list[tuple[float, float]]:
    if samples.size == 0:
        return []
    hop = max(1, int(round(sample_rate * _ANALYSIS_HOP_SEC)))
    usable = samples[: (samples.size // hop) * hop].reshape(-1, hop)
    if usable.shape[0] == 0:
        return []
    rms = np.sqrt(np.mean(np.square(usable), axis=1) + 1e-12)
    silent = rms <= (10.0 ** (float(silence_db) / 20.0))
    min_frames = max(1, int(math.ceil(float(min_silence_sec) / _ANALYSIS_HOP_SEC)))
    spans: list[tuple[float, float]] = []
    run_start: int | None = None
    for idx, flag in enumerate(silent.tolist() + [False]):
        if flag and run_start is None:
            run_start = idx
        elif not flag and run_start is not None:
            if idx - run_start >= min_frames:
                spans.append((run_start * _ANALYSIS_HOP_SEC, idx * _ANALYSIS_HOP_SEC))
            run_start = None
    return spans


def plan_chunks(duration_sec: float, timestamped: bool = True, *, overlap_sec: float = CHUNK_OVERLAP_SEC,
                silence_db: float = SILENCE_DB, min_silence_sec: float = MIN_SILENCE_SEC,
                target_sec: float | None = None, min_chunk_sec: float | None = None,
                max_chunk_sec: float | None = None,
                silences: list[tuple[float, float]] | None = None) -> list[dict[str, Any]]:
    """按静音位置落刀；默认有时戳 5–8 分钟长块，无时戳 30–45 秒短块，首尾保留 2s 重叠。"""
    duration = max(0.0, float(duration_sec or 0.0))
    if duration <= 0.0:
        return []
    if timestamped:
        tgt = float(TIMED_CHUNK_TARGET_SEC if target_sec is None else target_sec)
        lo = float(TIMED_CHUNK_MIN_SEC if min_chunk_sec is None else min_chunk_sec)
        hi = float(min(TIMED_CHUNK_MAX_SEC, max_chunk_sec) if max_chunk_sec is not None else TIMED_CHUNK_MAX_SEC)
    else:
        tgt = float(SHORT_CHUNK_TARGET_SEC if target_sec is None else target_sec)
        lo = float(SHORT_CHUNK_MIN_SEC if min_chunk_sec is None else min_chunk_sec)
        hi = float(min(SHORT_CHUNK_MAX_SEC, max_chunk_sec) if max_chunk_sec is not None else SHORT_CHUNK_MAX_SEC)
    lo = max(0.1, min(lo, tgt))
    hi = max(tgt, min(hi, tgt + 60.0 if timestamped else tgt))
    gaps = silences if silences is not None else []
    midpoints = [round((a + b) / 2.0, 3) for a, b in gaps if b > a]
    chunks: list[dict[str, Any]] = []
    pos = 0.0
    overlap_used = max(0.0, float(overlap_sec))
    guard = 0
    while pos < duration - 0.05 and guard < 100000:
        guard += 1
        remaining = duration - pos
        first = not chunks
        if remaining <= hi + 0.01:
            end = duration
        else:
            left = pos + lo
            right = min(duration, pos + hi)
            cands = [m for m in midpoints if left <= m <= right and m > pos + 0.1]
            if cands:
                end = min(cands, key=lambda x: (abs(x - (pos + tgt)), x))
            else:
                end = min(duration, pos + min(tgt, hi))
        if end <= pos + 0.05:
            break
        chunks.append({
            "start_sec": round(pos, 3),
            "end_sec": round(end, 3),
            "start_ms": int(round(pos * 1000.0)),
            "end_ms": int(round(end * 1000.0)),
            "duration_sec": round(end - pos, 3),
            "overlap_prev_sec": 0.0,
        })
        if end >= duration - 0.02:
            break
        step_overlap = min(overlap_used, (end - pos) * 0.5)
        next_pos = end - step_overlap
        if next_pos <= pos + 0.05:
            next_pos = pos + max(0.05, (end - pos) * 0.5)
        pos = next_pos
    # 记录每个非首块开头与上一块重叠的时长，供纯文本节点估计唯一区间。
    for i in range(1, len(chunks)):
        chunks[i]["overlap_prev_sec"] = round(max(0.0, chunks[i - 1]["end_sec"] - chunks[i]["start_sec"]), 3)
    return chunks


def _node_runtime(node: dict[str, Any]) -> dict[str, Any]:
    return {
        "node": node,
        "sem": threading.Semaphore(max(1, int(node.get("max_concurrency", 1)))),
        "lock": threading.Lock(),
        "request_times": [],
        "audio_times": [],
        "requests": 0,
        "audio_sec": 0.0,
        "in_flight": 0,
        "peak_in_flight": 0,
    }


def _language_code(language: str) -> str:
    raw = str(language or "auto").strip().lower().replace("_", "-")
    if raw in ("", "auto", "multi", "*"):
        return ""
    if raw in ("zh-en", "zh-cn", "zh-tw", "cmn", "mandarin"):
        return "zh"
    return raw.split("-")[0]


def _node_language_ok(node: dict[str, Any], language: str) -> bool:
    code = _language_code(language)
    if not code:
        return True
    hints = [str(x).strip().lower() for x in (node.get("language_hint") or ["*"])]
    return any(h in ("*", "any", "multi", "auto") or h == code or _language_code(h) == code for h in hints)


def _node_budget_blocked(rt: dict[str, Any], now: float, audio_sec: float) -> bool:
    node = rt["node"]
    rpm = int(node.get("rpm_limit") or 0)
    rpd = int(node.get("rpd_limit") or 0)
    ash = int(node.get("ash_limit") or 0)
    asd = int(node.get("asd_limit") or 0)
    with rt["lock"]:
        reqs = [t for t in rt["request_times"] if now - t < 86400.0]
        rt["request_times"] = reqs
        auds = [(t, s) for t, s in rt["audio_times"] if now - t < 86400.0]
        rt["audio_times"] = auds
        last_min = sum(1 for t in reqs if now - t < 60.0)
        last_hour_audio = sum(s for t, s in auds if now - t < 3600.0)
        day_audio = sum(s for _t, s in auds)
        if rpm and last_min >= rpm:
            return True
        if rpd and len(reqs) >= rpd:
            return True
        if ash and last_hour_audio + audio_sec > ash:
            return True
        if asd and day_audio + audio_sec > asd:
            return True
    return False


def _record_budget(rt: dict[str, Any], now: float, audio_sec: float) -> None:
    with rt["lock"]:
        rt["request_times"].append(now)
        rt["audio_times"].append((now, max(0.0, float(audio_sec))))


def _multipart_body(fields: dict[str, str], file_field: str, filename: str, file_bytes: bytes,
                    file_mime: str = "audio/mpeg") -> tuple[bytes, str]:
    boundary = f"----HaTLDW{uuid.uuid4().hex}"
    chunks: list[bytes] = []
    for key, value in fields.items():
        if value is None or value == "":
            continue
        chunks.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"{key}\"\r\n\r\n{value}\r\n".encode("utf-8"))
    chunks.append(
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"{file_field}\"; filename=\"{filename}\"\r\n"
        f"Content-Type: {file_mime}\r\n\r\n".encode("utf-8")
    )
    chunks.append(file_bytes)
    chunks.append(f"\r\n--{boundary}--\r\n".encode("utf-8"))
    return b"".join(chunks), f"multipart/form-data; boundary={boundary}"


def _unredirected_request(url: str, *, method: str = "POST", data: bytes | None = None,
                          headers: dict[str, str] | None = None, auth_header: tuple[str, str] | None = None,
                          timeout: float = 90.0) -> Request:
    req = Request(url, data=data, method=method, headers=headers or {})
    if auth_header:
        # 鉴权头永不随重定向转发。
        req.add_unredirected_header(auth_header[0], auth_header[1])
    return req


def _request_json(url: str, *, secrets: tuple[str, ...], method: str = "POST", data: bytes | None = None,
                  headers: dict[str, str] | None = None, auth_header: tuple[str, str] | None = None,
                  timeout: float = 90.0) -> dict[str, Any]:
    req = _unredirected_request(url, method=method, data=data, headers=headers, auth_header=auth_header, timeout=timeout)
    try:
        with urlopen(req, timeout=timeout) as resp:
            raw = resp.read(_MAX_RESPONSE_BYTES).decode("utf-8", errors="replace")
        return json.loads(raw) if raw.strip() else {}
    except HTTPError as exc:
        retry_after = str((exc.headers or {}).get("Retry-After", "") or "")
        info = _read_http_error(exc, secrets)
        code = int(exc.code)
        exc.close()
        detail = _sanitize_error_text(str(info.get("detail") or ""), secrets)
        raise AsrError(f"HTTP {code}" + (f"（{detail}）" if detail else ""), status=code, retry_after=retry_after) from None
    except (URLError, TimeoutError, OSError) as exc:
        raise AsrError(f"连接超时/异常（{type(exc).__name__}）") from None


def _request_plain(url: str, *, secrets: tuple[str, ...], method: str = "GET", data: bytes | None = None,
                   headers: dict[str, str] | None = None, auth_header: tuple[str, str] | None = None,
                   timeout: float = 90.0) -> str:
    req = _unredirected_request(url, method=method, data=data, headers=headers, auth_header=auth_header, timeout=timeout)
    try:
        with urlopen(req, timeout=timeout) as resp:
            return resp.read(_MAX_RESPONSE_BYTES).decode("utf-8", errors="replace")
    except HTTPError as exc:
        retry_after = str((exc.headers or {}).get("Retry-After", "") or "")
        info = _read_http_error(exc, secrets)
        code = int(exc.code)
        exc.close()
        detail = _sanitize_error_text(str(info.get("detail") or ""), secrets)
        raise AsrError(f"HTTP {code}" + (f"（{detail}）" if detail else ""), status=code, retry_after=retry_after) from None
    except (URLError, TimeoutError, OSError) as exc:
        raise AsrError(f"连接超时/异常（{type(exc).__name__}）") from None


def _parse_vtt_time(text: str) -> float:
    raw = text.strip().replace(",", ".")
    parts = raw.split(":")
    if len(parts) == 3:
        return int(parts[0]) * 3600 + int(parts[1]) * 60 + float(parts[2])
    if len(parts) == 2:
        return int(parts[0]) * 60 + float(parts[1])
    return float(parts[0])


def parse_vtt(text: str) -> list[dict[str, Any]]:
    """解析 WebVTT 为标准 cue，再做块内时间偏移。"""
    cues: list[dict[str, Any]] = []
    lines = str(text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    i = 0
    while i < len(lines):
        line = lines[i].strip()
        if "-->" in line:
            left, right = line.split("-->", 1)
            right = right.strip().split()[0] if right.strip() else ""
            try:
                start = _parse_vtt_time(left.strip())
                end = _parse_vtt_time(right)
            except (ValueError, IndexError):
                i += 1
                continue
            i += 1
            body: list[str] = []
            while i < len(lines) and lines[i].strip():
                body.append(re.sub(r"<[^>]+>", "", lines[i]).strip())
                i += 1
            cue_text = re.sub(r"\s+", " ", html.unescape(" ".join(body))).strip()
            if cue_text and end > start:
                cues.append({"start": round(start, 3), "end": round(end, 3), "text": cue_text})
        else:
            i += 1
    return cues


def _join_words(words: list[str]) -> str:
    out = ""
    for word in words:
        w = str(word or "").strip()
        if not w:
            continue
        if not out:
            out = w
        elif re.match(r"^[\u3000-\u9fff]", w) and re.search(r"[\u3000-\u9fff]$", out):
            out += w
        else:
            out += (" " if out else "") + w
    return out


def _cues_from_words(words: list[dict[str, Any]], *, millis: bool = False) -> list[dict[str, Any]]:
    cues: list[dict[str, Any]] = []
    cur: list[dict[str, Any]] = []
    scale = 0.001 if millis else 1.0

    def flush() -> None:
        nonlocal cur
        if not cur:
            return
        start = float(cur[0].get("start", 0.0) or 0.0) * scale
        end = float(cur[-1].get("end", cur[-1].get("start", 0.0)) or 0.0) * scale
        txt = _join_words([str(w.get("punctuated_word") or w.get("word") or "") for w in cur])
        if txt and end > start:
            cues.append({"start": round(start, 3), "end": round(end, 3), "text": txt})
        cur = []

    for word in words:
        if not isinstance(word, dict):
            continue
        w = str(word.get("punctuated_word") or word.get("word") or "").strip()
        if not w:
            continue
        start = float(word.get("start", 0.0) or 0.0) * scale
        if cur:
            prev_end = float(cur[-1].get("end", cur[-1].get("start", 0.0)) or 0.0) * scale
            gap = start - prev_end
            if gap > 0.9 or (len(cur) >= 12 and gap > 0.35):
                flush()
        if not cur:
            cur_start = float(word.get("start", 0.0) or 0.0)
            cur.append({**word, "start": cur_start, "end": float(word.get("end", cur_start) or cur_start)})
        else:
            cur.append({**word, "start": float(word.get("start", 0.0) or 0.0),
                        "end": float(word.get("end", word.get("start", 0.0)) or 0.0)})
        if re.search(r"[.!?。！？]$", w):
            flush()
    flush()
    # 极短且无标点的词会单独成段时，合并相邻小段，保持句子级可读性。
    merged: list[dict[str, Any]] = []
    for cue in cues:
        if merged and cue["end"] - cue["start"] < 0.8 and cue["start"] - merged[-1]["end"] < 0.6:
            merged[-1]["end"] = cue["end"]
            merged[-1]["text"] = _join_words([merged[-1]["text"], cue["text"]])
        else:
            merged.append(cue)
    return merged


def _normalize_result(data: dict[str, Any], timestamp_mode: str, text_hint: str = "") -> dict[str, Any]:
    segments: list[dict[str, Any]] = []
    if timestamp_mode == "vtt":
        raw_vtt = None
        if isinstance(data.get("result"), dict):
            raw_vtt = data["result"].get("vtt")
        raw_vtt = raw_vtt or data.get("vtt")
        if raw_vtt:
            segments = parse_vtt(str(raw_vtt))
    if not segments:
        raw_segs = data.get("segments")
        if isinstance(raw_segs, list):
            for seg in raw_segs:
                if not isinstance(seg, dict):
                    continue
                txt = str(seg.get("text") or "").strip()
                try:
                    st = float(seg.get("start", 0.0) or 0.0)
                    en = float(seg.get("end", st) or st)
                except (TypeError, ValueError):
                    continue
                if txt and en > st:
                    segments.append({"start": round(st, 3), "end": round(en, 3), "text": txt})
    if not segments:
        raw_words = data.get("words")
        if isinstance(raw_words, list) and raw_words:
            segments = _cues_from_words(raw_words)
    text = str(text_hint or data.get("text") or "").strip()
    if not text and isinstance(data.get("result"), dict):
        text = str(data["result"].get("text") or "").strip()
    if not text and segments:
        text = " ".join(str(s.get("text") or "") for s in segments).strip()
    segments.sort(key=lambda x: (float(x["start"]), float(x["end"])))
    return {"v": 1, "timed": bool(segments), "text": text, "segments": segments}


def _openai_endpoint(node: dict[str, Any]) -> str:
    base = str(node.get("base_url") or "").strip().rstrip("/")
    return base if base.endswith("/audio/transcriptions") else base + "/audio/transcriptions"


def _cloudflare_endpoint(node: dict[str, Any]) -> str:
    base = str(node.get("base_url") or "").strip().rstrip("/")
    model = str(node.get("model") or "").strip().lstrip("/")
    if "{account_id}" in base or not base:
        raise AsrError("Cloudflare account_id 未配置", status=400)
    if model and not base.endswith("/" + model):
        base = base + "/" + model
    return base


def _deepgram_endpoint(node: dict[str, Any], language: str) -> str:
    base = str(node.get("base_url") or "https://api.deepgram.com/v1/listen").strip()
    parsed = urlparse(base)
    if "/listen" not in parsed.path:
        path = (parsed.path.rstrip("/") + "/v1/listen") if parsed.path else "/v1/listen"
        parsed = parsed._replace(path=path)
    query = dict(parse_qsl(parsed.query))
    query.update({"model": str(node.get("model") or "nova-3"), "smart_format": "true", "punctuate": "true"})
    code = _language_code(language)
    if code:
        query["language"] = code
    return urlunparse(parsed._replace(query=urlencode(query)))


def _assemblyai_base(node: dict[str, Any]) -> str:
    base = str(node.get("base_url") or "https://api.assemblyai.com/v2").strip().rstrip("/")
    if not base.endswith("/v2") and "/v2/" not in base + "/":
        base = base + "/v2"
    return base


def _call_openai(node: dict[str, Any], chunk_path: Path, language: str, timeout: float) -> dict[str, Any]:
    key = str(node.get("api_key") or "").strip()
    secret = (key,)
    audio = chunk_path.read_bytes()
    ts_mode = str(node.get("timestamp_mode") or "segment")
    fields = {
        "model": str(node.get("model") or ""),
        "response_format": "json" if ts_mode == "none" else "verbose_json",
    }
    code = _language_code(language)
    if code:
        fields["language"] = code
    body, ctype = _multipart_body(fields, "file", chunk_path.name, audio, "audio/mpeg")
    headers = {"Content-Type": ctype, "Accept": "application/json"}
    auth = ("Authorization", f"Bearer {key}") if key else None
    data = _request_json(_openai_endpoint(node), secrets=secret, data=body, headers=headers, auth_header=auth, timeout=timeout)
    return _normalize_result(data, ts_mode)


def _call_cloudflare(node: dict[str, Any], chunk_path: Path, language: str, timeout: float) -> dict[str, Any]:
    key = str(node.get("api_key") or "").strip()
    if not key:
        raise AsrError("节点未配置 API Key", status=401)
    audio = chunk_path.read_bytes()
    headers = {"Content-Type": "audio/mpeg", "Accept": "application/json"}
    data = _request_json(_cloudflare_endpoint(node), secrets=(key,), data=audio, headers=headers,
                         auth_header=("Authorization", f"Bearer {key}"), timeout=timeout)
    if data.get("success") is False:
        errors = data.get("errors") or []
        msg = "; ".join(str(e.get("message") or e.get("code") or "") for e in errors if isinstance(e, dict))
        raise AsrError(_sanitize_error_text(msg or "Cloudflare 返回失败", (key,)), status=400)
    return _normalize_result(data, str(node.get("timestamp_mode") or "vtt"))


def _call_deepgram(node: dict[str, Any], chunk_path: Path, language: str, timeout: float) -> dict[str, Any]:
    key = str(node.get("api_key") or "").strip()
    if not key:
        raise AsrError("节点未配置 API Key", status=401)
    audio = chunk_path.read_bytes()
    headers = {"Content-Type": "audio/mpeg", "Accept": "application/json"}
    data = _request_json(_deepgram_endpoint(node, language), secrets=(key,), data=audio, headers=headers,
                         auth_header=("Authorization", f"Token {key}"), timeout=timeout)
    alternatives = (((data.get("results") or {}).get("channels") or [{}])[0].get("alternatives") or [{}])
    alt = alternatives[0] if isinstance(alternatives, list) and alternatives else {}
    words = alt.get("words") if isinstance(alt, dict) else None
    norm = _normalize_result({"words": words or [], "text": (alt.get("transcript") if isinstance(alt, dict) else "") or ""},
                             str(node.get("timestamp_mode") or "word"))
    return norm


def _call_assemblyai(node: dict[str, Any], chunk_path: Path, language: str, timeout: float,
                     poll_interval: float = 0.5) -> dict[str, Any]:
    key = str(node.get("api_key") or "").strip()
    if not key:
        raise AsrError("节点未配置 API Key", status=401)
    base = _assemblyai_base(node)
    audio = chunk_path.read_bytes()
    uploaded = _request_json(base + "/upload", secrets=(key,), data=audio,
                             headers={"Content-Type": "application/octet-stream", "Accept": "application/json"},
                             auth_header=("Authorization", key), timeout=timeout)
    upload_url = str(uploaded.get("upload_url") or "").strip()
    if not upload_url:
        raise AsrError("AssemblyAI 上传未返回 upload_url", status=400)
    payload: dict[str, Any] = {"audio_url": upload_url, "punctuate": True, "format_text": True}
    code = _language_code(language)
    if code:
        payload["language_code"] = code
    else:
        payload["language_detection"] = True
    created = _request_json(base + "/transcript", secrets=(key,), data=json.dumps(payload).encode("utf-8"),
                            headers={"Content-Type": "application/json", "Accept": "application/json"},
                            auth_header=("Authorization", key), timeout=timeout)
    tid = str(created.get("id") or "").strip()
    if not tid:
        raise AsrError("AssemblyAI 未返回转写任务 id", status=400)
    deadline = time.monotonic() + max(30.0, timeout * 4.0)
    while True:
        time.sleep(max(0.0, poll_interval))
        got = _request_json(f"{base}/transcript/{tid}", secrets=(key,), method="GET",
                            headers={"Accept": "application/json"}, auth_header=("Authorization", key), timeout=timeout)
        status = str(got.get("status") or "").lower()
        if status == "completed":
            words = []
            for w in got.get("words") or []:
                if not isinstance(w, dict):
                    continue
                words.append({**w, "start": float(w.get("start", 0) or 0) / 1000.0,
                              "end": float(w.get("end", w.get("start", 0)) or 0) / 1000.0})
            return _normalize_result({"words": words, "text": got.get("text") or ""},
                                     str(node.get("timestamp_mode") or "word"))
        if status == "error":
            raise AsrError(_sanitize_error_text(str(got.get("error") or "AssemblyAI 转写失败"), (key,)), status=400)
        if time.monotonic() >= deadline:
            raise AsrError("AssemblyAI 转写超时", status=504)


def probe_asr_node(node: dict[str, Any], timeout: float = 15.0) -> dict[str, Any]:
    """用 0.5 秒 16 kHz 单声道 24 kbps 测试音探测节点；HTTP 200 即成功（空文本也算连通）。"""
    protocol = str(node.get("protocol") or "openai")
    calls = {
        "openai": lambda p: _call_openai(node, p, "auto", timeout),
        "native_cloudflare": lambda p: _call_cloudflare(node, p, "auto", timeout),
        "native_deepgram": lambda p: _call_deepgram(node, p, "auto", timeout),
        "native_assemblyai": lambda p: _call_assemblyai(node, p, "auto", timeout, poll_interval=0.2),
    }
    call = calls.get(protocol)
    if call is None:
        raise AsrError("不支持的 ASR 协议", status=400)
    fd, name = tempfile.mkstemp(prefix="hatldw_asr_probe_", suffix=".mp3")
    os.close(fd)
    probe = Path(name)
    try:
        t = np.arange(int(SAMPLE_RATE * 0.5), dtype=np.float32) / float(SAMPLE_RATE)
        _encode_mp3_16k_mono(0.05 * np.sin(2.0 * np.pi * 440.0 * t).astype(np.float32), probe)
        return call(probe)
    finally:
        probe.unlink(missing_ok=True)


def _cooldown_for(node: dict[str, Any], err: AsrError, cooldown_sec: float | None) -> float:
    if cooldown_sec is not None:
        return max(0.0, float(cooldown_sec))
    if err.retry_after:
        try:
            ra = float(err.retry_after)
            if ra > 0:
                return min(3600.0, ra)
        except ValueError:
            ra = _cooldown_duration_for_status(err.status, err.retry_after)
            if ra > 0:
                return float(ra)
    if err.status is not None:
        return float(_cooldown_duration_for_status(err.status))
    return 30.0


def _normalize_chunk_segments(result: dict[str, Any]) -> dict[str, Any]:
    segs = []
    for s in result.get("segments") or []:
        try:
            st = float(s.get("start", 0.0) or 0.0)
            en = float(s.get("end", st) or st)
        except (TypeError, ValueError):
            continue
        txt = re.sub(r"\s+", " ", str(s.get("text") or "")).strip()
        if txt and en > st:
            segs.append({"start": round(st, 3), "end": round(en, 3), "text": txt})
    segs.sort(key=lambda x: (x["start"], x["end"]))
    return {"v": 1, "timed": bool(segs), "text": str(result.get("text") or "").strip(), "segments": segs}


def _normalize_for_match(text: str) -> str:
    return "".join(ch.lower() for ch in str(text or "") if ch.isalnum())


def _trim_overlap_prefix(prev_text: str, cur_text: str, min_chars: int = 3) -> str:
    """纯文本短块在 2s 重叠处的确定性前缀去重（仅当规范化后缀/前缀一致时裁剪）。"""
    prev_norm_chars: list[str] = []
    cur_pairs: list[tuple[str, int]] = []
    for ch in str(prev_text or ""):
        if ch.isalnum():
            prev_norm_chars.append(ch.lower())
    for idx, ch in enumerate(str(cur_text or "")):
        if ch.isalnum():
            cur_pairs.append((ch.lower(), idx))
    prev_norm = "".join(prev_norm_chars)
    cur_norm = "".join(ch for ch, _ in cur_pairs)
    limit = min(len(prev_norm), len(cur_norm))
    best = 0
    for k in range(limit, min_chars - 1, -1):
        if prev_norm[-k:] == cur_norm[:k]:
            best = k
            break
    if best <= 0:
        return str(cur_text or "").strip()
    cut_idx = cur_pairs[best - 1][1] + 1
    rest = str(cur_text or "")[cut_idx:].lstrip(" \t\r\n,.;:!?，。；：！？、")
    return rest.strip()


def merge_chunk_results(chunks: list[dict[str, Any]], results: dict[int, dict[str, Any]]) -> list[dict[str, Any]]:
    """确定性偏移合并：abs = offset + local；70% 时间交集 + 归一化文本自动去重。"""
    raw_segs: list[dict[str, Any]] = []
    for idx, chunk in enumerate(chunks):
        res = results.get(idx)
        if not res:
            continue
        offset = float(chunk.get("start_sec", 0.0) or 0.0)
        chunk_dur = float(chunk.get("duration_sec", 0.0) or 0.0)
        if res.get("timed") and res.get("segments"):
            for seg in res["segments"]:
                txt = re.sub(r"\s+", " ", str(seg.get("text") or "")).strip()
                if not txt:
                    continue
                st = offset + float(seg.get("start", 0.0) or 0.0)
                en = offset + float(seg.get("end", 0.0) or 0.0)
                if en <= st:
                    continue
                raw_segs.append({"start_sec": st, "end_sec": en, "text": txt, "_untimed": False})
        else:
            txt = re.sub(r"\s+", " ", str(res.get("text") or "")).strip()
            if not txt:
                continue
            overlap_prev = max(0.0, min(float(chunk.get("overlap_prev_sec", 0.0) or 0.0), chunk_dur * 0.5))
            st = offset + overlap_prev
            en = offset + chunk_dur
            if en > st:
                raw_segs.append({"start_sec": st, "end_sec": en, "text": txt, "_untimed": True,
                                 "_overlap": overlap_prev > 0.05})
    raw_segs.sort(key=lambda x: (x["start_sec"], x["end_sec"], x["text"]))
    kept: list[dict[str, Any]] = []
    for seg in raw_segs:
        norm = _normalize_for_match(seg["text"])
        if not norm:
            continue
        st, en = float(seg["start_sec"]), float(seg["end_sec"])
        dur = max(0.0, en - st)
        duplicate = False
        for prev in reversed(kept[-12:]):
            pst, pen = float(prev["start_sec"]), float(prev["end_sec"])
            inter = max(0.0, min(en, pen) - max(st, pst))
            shorter = min(dur, max(0.0, pen - pst))
            if shorter > 0 and (inter / shorter) >= 0.70 - 1e-9:
                pnorm = _normalize_for_match(prev["text"])
                if norm == pnorm or (min(len(norm), len(pnorm)) >= 6 and (norm in pnorm or pnorm in norm)):
                    duplicate = True
                    if len(seg["text"]) > len(prev["text"]):
                        prev["text"] = seg["text"]
                    prev["end_sec"] = max(pen, en)
                    break
        if duplicate:
            continue
        if seg.get("_untimed") and kept:
            prev = kept[-1]
            if seg.get("_overlap") or st < float(prev["end_sec"]) - 0.05:
                trimmed = _trim_overlap_prefix(prev["text"], seg["text"])
                if not _normalize_for_match(trimmed):
                    continue
                seg["text"] = trimmed
        kept.append({"start_sec": round(st, 3), "end_sec": round(en, 3), "text": seg["text"]})
    out: list[dict[str, Any]] = []
    for seg in kept:
        st = max(0.0, float(seg["start_sec"]))
        en = max(st, float(seg["end_sec"]))
        out.append({
            "start_sec": round(st, 3),
            "end_sec": round(en, 3),
            "start_str": _fmt_ts(st),
            "end_str": _fmt_ts(en),
            "text": seg["text"],
            "source": "asr_pool",
        })
    return out


class AsrRouter:
    """线程安全的在线 ASR 抢单路由器。"""

    def __init__(self, pool_client: Any = None, *, config: dict[str, Any] | None = None, cache_dir: Path | None = None,
                 max_global_concurrency: int = MAX_GLOBAL_CONCURRENCY, max_retries: int = 3,
                 cooldown_sec: float | None = None, poll_interval: float = 0.5, timeout: float = 90.0,
                 chunk_overrides: dict[str, Any] | None = None) -> None:
        self.pool_client = pool_client
        self.config = config
        self.cache_dir = Path(cache_dir) if cache_dir is not None else (resolve_data_dir() / "asr_cache")
        self.max_global_concurrency = max(1, min(MAX_GLOBAL_CONCURRENCY, int(max_global_concurrency)))
        self.max_retries = max(0, int(max_retries))
        self.cooldown_sec = cooldown_sec
        self.poll_interval = max(0.0, float(poll_interval))
        self.timeout = max(5.0, float(timeout))
        self.chunk_overrides = dict(chunk_overrides or {})
        self._lock = threading.Lock()
        self._cooldowns: dict[str, float] = {}
        self._errors: list[str] = []
        self._runtime: dict[str, dict[str, Any]] = {}
        self._global_in_flight = 0
        self._global_peak = 0
        self._network_calls = 0
        self._cache_hits = 0
        self._dynamic_splits = 0
        self._nodes: list[dict[str, Any]] = []

    def _load_nodes(self) -> list[dict[str, Any]]:
        raw_nodes: list[dict[str, Any]] = []
        if self.pool_client is not None:
            try:
                raw_nodes = list(self.pool_client.available_nodes(capability="asr"))
            except Exception:
                raw_nodes = []
        if not raw_nodes:
            cfg = self.config
            if cfg is None and self.pool_client is not None:
                try:
                    cfg = self.pool_client.get_config()
                except Exception:
                    cfg = None
            if isinstance(cfg, dict):
                for n in cfg.get("nodes") or []:
                    if not isinstance(n, dict):
                        continue
                    norm = _normalize_node(n)
                    if (norm["enabled"] and "asr" in norm["capabilities"] and norm["base_url"] and norm["model"]
                            and (norm["api_key"] or norm["provider"] == "local")):
                        raw_nodes.append(norm)
        seen: set[str] = set()
        nodes: list[dict[str, Any]] = []
        for n in raw_nodes:
            norm = _normalize_node(n)
            if norm["id"] in seen or not norm["base_url"] or not norm["model"]:
                continue
            if not (norm["api_key"] or norm["provider"] == "local"):
                continue
            seen.add(norm["id"])
            nodes.append(norm)
        return nodes

    def _is_cooling(self, node_id: str) -> bool:
        if self.pool_client is not None:
            fn = getattr(self.pool_client, "is_cooling", None)
            if callable(fn):
                return bool(fn(node_id))
        with self._lock:
            return self._cooldowns.get(node_id, 0.0) > time.monotonic()

    def _mark_cooldown(self, node_id: str, seconds: float) -> None:
        if self.pool_client is not None:
            fn = getattr(self.pool_client, "mark_cooldown", None)
            if callable(fn):
                fn(node_id, max(0.0, float(seconds)))
                return
        with self._lock:
            until = time.monotonic() + max(0.0, float(seconds))
            self._cooldowns[node_id] = max(self._cooldowns.get(node_id, 0.0), until)

    def _budget_blocked(self, rt: dict[str, Any], audio_sec: float) -> bool:
        if self.pool_client is not None and callable(getattr(self.pool_client, "asr_budget_blocked", None)):
            return bool(self.pool_client.asr_budget_blocked(rt["node"], audio_sec))
        return _node_budget_blocked(rt, time.monotonic(), audio_sec)

    def _record_usage(self, rt: dict[str, Any], audio_sec: float) -> None:
        if self.pool_client is not None and callable(getattr(self.pool_client, "record_asr_usage", None)):
            self.pool_client.record_asr_usage(rt["node"]["id"], audio_sec)
        else:
            _record_budget(rt, time.monotonic(), audio_sec)

    def _is_cached(self, path: Path) -> bool:
        return path.is_file() and path.stat().st_size > 0

    def _load_cache(self, path: Path) -> dict[str, Any] | None:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("v") == 1:
                return _normalize_chunk_segments(data)
        except (OSError, ValueError, TypeError):
            return None
        return None

    def _chunk_cache_path(self, audio_sha: str, start_ms: int, end_ms: int) -> Path:
        # 仅绑定 (source_audio_sha256, start_ms, end_ms)，绝不包含供应商/模型名。
        return self.cache_dir / "asr_chunks" / audio_sha[:2] / audio_sha / f"{int(start_ms):010d}_{int(end_ms):010d}.json"

    def _slice_cache_path(self, audio_sha: str, start_ms: int, end_ms: int) -> Path:
        return self.cache_dir / "slices" / audio_sha[:2] / audio_sha / f"{int(start_ms):010d}_{int(end_ms):010d}.mp3"

    def _call_node(self, node: dict[str, Any], chunk_path: Path, language: str) -> dict[str, Any]:
        protocol = str(node.get("protocol") or "openai")
        if protocol == "openai":
            return _call_openai(node, chunk_path, language, self.timeout)
        if protocol == "native_cloudflare":
            return _call_cloudflare(node, chunk_path, language, self.timeout)
        if protocol == "native_deepgram":
            return _call_deepgram(node, chunk_path, language, self.timeout)
        if protocol == "native_assemblyai":
            return _call_assemblyai(node, chunk_path, language, self.timeout, self.poll_interval)
        raise AsrError("不支持的 ASR 协议", status=400)

    def transcribe(self, source_media: Path, *, language: str = "auto",
                   progress_cb: Callable[[str], None] | None = None,
                   cancel_event: threading.Event | None = None) -> dict[str, Any]:
        source_media = Path(source_media)
        if not source_media.is_file():
            return {"ok": False, "subtitles": [], "error": "ASR 输入文件不存在", "source": "在线免费 ASR 轮换池", "stats": {}}
        self._errors = []
        self._network_calls = 0
        self._cache_hits = 0
        self._dynamic_splits = 0
        self._global_peak = 0
        self._nodes = self._load_nodes()
        if not self._nodes:
            return {"ok": False, "subtitles": [], "error": "未启用具备 asr 能力的可用节点", "source": "在线免费 ASR 轮换池", "stats": {}}
        lang_nodes = [n for n in self._nodes if _node_language_ok(n, language)]
        if not lang_nodes:
            return {"ok": False, "subtitles": [], "error": f"无适配语种 {language} 的 ASR 节点", "source": "在线免费 ASR 轮换池", "stats": {}}
        self._runtime = {n["id"]: _node_runtime(n) for n in lang_nodes}
        has_timed = any(str(n.get("timestamp_mode") or "segment") != "none" for n in lang_nodes)

        source_sha = _file_sha256(source_media)
        audio_key = hashlib.sha256(f"{source_sha}|16000|mono|mp3|{MP3_BITRATE}".encode("utf-8")).hexdigest()
        audio_path = self.cache_dir / "audio" / f"{audio_key}.mp3"
        audio_meta: dict[str, Any]
        if audio_path.is_file() and audio_path.stat().st_size > 0:
            audio_meta = {"audio_path": str(audio_path), "cached": True}
        else:
            if progress_cb:
                progress_cb("抽取 16 kHz 单声道 MP3 音轨...")
            audio_meta = extract_audio_16k_mono_mp3(source_media, audio_path)
            audio_meta["cached"] = False
        audio_sha = _file_sha256(audio_path)
        if cancel_event is not None and cancel_event.is_set():
            return {"ok": False, "subtitles": [], "error": "任务已取消", "source": "在线免费 ASR 轮换池", "stats": {}}
        samples = _decode_audio_mono16k(audio_path)
        duration_sec = len(samples) / float(SAMPLE_RATE)
        silences = _find_silences(samples, float(self.chunk_overrides.get("silence_db", SILENCE_DB)),
                                  float(self.chunk_overrides.get("min_silence_sec", MIN_SILENCE_SEC)))
        shared = {k: v for k, v in self.chunk_overrides.items() if k not in ("silence_db", "min_silence_sec")}

        # 单份全片覆盖：有时戳节点存在时切长块，否则直接切短块；拆分只替换单个区间，绝不追加第二套全片计划。
        plan_name = "timed" if has_timed else "short"
        base_chunks = plan_chunks(duration_sec, has_timed, silences=silences, **shared)
        if not base_chunks:
            return {"ok": False, "subtitles": [], "error": "音频为空，无法切分", "source": "在线免费 ASR 轮换池", "stats": {}}
        items: list[dict[str, Any]] = []
        for base in base_chunks:
            item = dict(base)
            item["plan"] = plan_name
            items.append(item)
        n_base = len(items)
        attempts = [0] * n_base
        queue: list[int] = list(range(n_base))
        queue_lock = threading.Lock()
        pending_lock = threading.Lock()
        pending_cv = threading.Condition(pending_lock)
        results: dict[int, dict[str, Any]] = {}
        state = {"remaining": n_base, "stop": False}

        def _pop() -> int | None:
            with queue_lock:
                return queue.pop(0) if queue else None

        def _split_interval(chunk: dict[str, Any], node: dict[str, Any]) -> list[dict[str, Any]]:
            start = float(chunk["start_sec"])
            end = float(chunk["end_sec"])
            dur = end - start
            node_max = float(node.get("max_chunk_seconds") or SHORT_CHUNK_TARGET_SEC)
            opts = dict(shared)
            tgt = float(opts.get("target_sec") or SHORT_CHUNK_TARGET_SEC)
            opts["target_sec"] = max(0.1, min(tgt, node_max))
            if opts.get("max_chunk_sec") is not None:
                opts["max_chunk_sec"] = min(float(opts["max_chunk_sec"]), node_max)
            local_gaps = [(max(a, start) - start, min(b, end) - start) for a, b in silences if b > start and a < end]
            parts = plan_chunks(dur, False, silences=local_gaps, **opts)
            children: list[dict[str, Any]] = []
            for part in parts:
                sub_start = round(start + float(part["start_sec"]), 3)
                sub_end = round(min(end, start + float(part["end_sec"])), 3)
                if sub_end <= sub_start + 0.05:
                    continue
                children.append({
                    "start_sec": sub_start,
                    "end_sec": sub_end,
                    "start_ms": int(round(sub_start * 1000.0)),
                    "end_ms": int(round(sub_end * 1000.0)),
                    "duration_sec": round(sub_end - sub_start, 3),
                    "overlap_prev_sec": 0.0,
                    "plan": plan_name,
                })
            return children

        def _candidates(chunk: dict[str, Any]) -> list[tuple[dict[str, Any], str]]:
            dur = float(chunk.get("duration_sec", 0.0) or 0.0)
            out: list[tuple[dict[str, Any], str, int]] = []
            for rt in self._runtime.values():
                node = rt["node"]
                ts_mode = str(node.get("timestamp_mode") or "segment")
                default_max = TIMED_CHUNK_MAX_SEC if ts_mode != "none" else SHORT_CHUNK_TARGET_SEC
                limit = float(node.get("max_chunk_seconds") or default_max)
                if not _node_language_ok(node, language) or self._is_cooling(node["id"]):
                    continue
                if ts_mode == "none" and dur > limit + 0.05:
                    # 无时戳节点只认领该区间做动态细分，不在此处发请求、不记预算。
                    out.append((rt, "split", 0))
                elif dur <= limit + 0.05 and not self._budget_blocked(rt, dur):
                    out.append((rt, "complete", 1))
            out.sort(key=lambda x: (bool(x[0]["node"].get("is_gift_credit")), -x[2],
                                    int(x[0]["node"].get("priority", 50)), x[0]["node"]["id"]))
            return [(rt, action) for rt, action, _score in out]

        def _try_pick(chunk: dict[str, Any]) -> tuple[dict[str, Any], str] | None:
            while not state["stop"]:
                if cancel_event is not None and cancel_event.is_set():
                    state["stop"] = True
                    return None
                cands = _candidates(chunk)
                if not cands:
                    return None
                for rt, action in cands:
                    if rt["sem"].acquire(blocking=False):
                        return rt, action
                time.sleep(0.01)
            return None

        def _requeue_or_fail(idx: int) -> None:
            attempts[idx] += 1
            if attempts[idx] <= self.max_retries:
                with queue_lock:
                    queue.append(idx)
                time.sleep(0.05)
            else:
                with pending_lock:
                    state["remaining"] -= 1
                    pending_cv.notify_all()

        def _worker() -> None:
            while True:
                if state["stop"]:
                    return
                if cancel_event is not None and cancel_event.is_set():
                    state["stop"] = True
                    with pending_cv:
                        pending_cv.notify_all()
                    return
                with queue_lock:
                    if not queue and state["remaining"] <= 0:
                        return
                idx = _pop()
                if idx is None:
                    with pending_cv:
                        if state["remaining"] <= 0:
                            return
                        pending_cv.wait(timeout=0.05)
                    continue
                chunk = items[idx]
                if chunk.get("cancelled"):
                    continue
                start_ms, end_ms = int(chunk["start_ms"]), int(chunk["end_ms"])
                cache_path = self._chunk_cache_path(audio_sha, start_ms, end_ms)
                cached = self._load_cache(cache_path) if self._is_cached(cache_path) else None
                if cached is not None:
                    with pending_lock:
                        results[idx] = cached
                        state["remaining"] -= 1
                        self._cache_hits += 1
                        pending_cv.notify_all()
                    continue
                picked = _try_pick(chunk)
                if picked is None:
                    if state["stop"]:
                        return
                    _requeue_or_fail(idx)
                    continue
                rt, action = picked
                node = rt["node"]
                if action == "split":
                    children = _split_interval(chunk, node)
                    rt["sem"].release()
                    if not children:
                        _requeue_or_fail(idx)
                        continue
                    with pending_lock:
                        with queue_lock:
                            chunk["cancelled"] = True
                            base = len(items)
                            for child in children:
                                items.append(child)
                                attempts.append(0)
                            queue.extend(range(base, len(items)))
                        state["remaining"] += len(children) - 1
                        self._dynamic_splits += 1
                        pending_cv.notify_all()
                    continue
                chunk_path = self._slice_cache_path(audio_sha, start_ms, end_ms)
                if not chunk_path.is_file() or chunk_path.stat().st_size <= 0:
                    slice_audio = samples[int(chunk["start_sec"] * SAMPLE_RATE):int(chunk["end_sec"] * SAMPLE_RATE)]
                    _encode_mp3_16k_mono(slice_audio, chunk_path)
                started = False
                err_text = ""
                dur = float(chunk.get("duration_sec", 0.0) or 0.0)
                try:
                    size = os.path.getsize(chunk_path)
                    if size > int(node.get("max_file_bytes") or 26214400):
                        raise AsrError(f"切片 {size} 字节超过节点上限", status=413)
                    with rt["lock"]:
                        rt["in_flight"] += 1
                        rt["peak_in_flight"] = max(rt["peak_in_flight"], rt["in_flight"])
                        rt["requests"] += 1
                        rt["audio_sec"] += dur
                    with self._lock:
                        self._global_in_flight += 1
                        self._global_peak = max(self._global_peak, self._global_in_flight)
                        self._network_calls += 1
                    started = True
                    self._record_usage(rt, dur)
                    normalized = _normalize_chunk_segments(self._call_node(node, chunk_path, language))
                    if not normalized["timed"] and not normalized["text"]:
                        raise AsrError("节点返回空转写", status=502)
                    _atomic_json(cache_path, normalized)
                    with pending_lock:
                        results[idx] = normalized
                        state["remaining"] -= 1
                        pending_cv.notify_all()
                except AsrError as exc:
                    err_text = _sanitize_error_text(str(exc), (str(node.get("api_key") or ""),))
                    if started or exc.status is not None:
                        self._mark_cooldown(node["id"], _cooldown_for(node, exc, self.cooldown_sec))
                except Exception as exc:
                    err_text = _sanitize_error_text(f"{type(exc).__name__}", (str(node.get("api_key") or ""),))
                    self._mark_cooldown(node["id"], _cooldown_for(node, AsrError(err_text), self.cooldown_sec))
                finally:
                    if started:
                        with rt["lock"]:
                            rt["in_flight"] = max(0, rt["in_flight"] - 1)
                        with self._lock:
                            self._global_in_flight = max(0, self._global_in_flight - 1)
                    rt["sem"].release()
                if err_text:
                    with self._lock:
                        self._errors.append(f"{node['name']}: {err_text}")
                    _requeue_or_fail(idx)

        total_cap = sum(max(1, int(n.get("max_concurrency", 1))) for n in lang_nodes)
        # 顶层块可能在运行中动态细分，工作线程数只受全局与节点并发上限约束，不被初始块数截断。
        worker_count = min(self.max_global_concurrency, max(1, total_cap))
        threads = [threading.Thread(target=_worker, name=f"asr-worker-{i}", daemon=True) for i in range(worker_count)]
        for t in threads:
            t.start()
        for t in threads:
            while t.is_alive():
                t.join(timeout=0.2)
                if cancel_event is not None and cancel_event.is_set():
                    state["stop"] = True
                    with pending_cv:
                        pending_cv.notify_all()
        if cancel_event is not None and cancel_event.is_set():
            return {"ok": False, "subtitles": [], "error": "任务已取消", "source": "在线免费 ASR 轮换池", "stats": {}}

        active = sorted((i for i, ch in enumerate(items) if not ch.get("cancelled")),
                        key=lambda i: (items[i]["start_sec"], items[i]["end_sec"]))
        complete = bool(active) and all(i in results for i in active)
        stats = {
            "plans": {plan_name: n_base},
            "completed": len(results),
            "total_chunks": len(active),
            "selected_plan": plan_name if complete else "",
            "network_calls": self._network_calls,
            "cache_hits": self._cache_hits,
            "dynamic_splits": self._dynamic_splits,
            "global_peak_concurrency": self._global_peak,
            "node_peak_concurrency": {nid: rt["peak_in_flight"] for nid, rt in self._runtime.items()},
            "node_requests": {nid: rt["requests"] for nid, rt in self._runtime.items()},
            "node_audio_sec": {nid: round(rt["audio_sec"], 3) for nid, rt in self._runtime.items()},
            "node_errors": list(self._errors)[:20],
            "audio_cached": bool(audio_meta.get("cached")),
            "audio_sha256": audio_sha,
            "duration_sec": round(duration_sec, 3),
        }
        if not complete:
            err = "；".join(dict.fromkeys(self._errors[:4])) or "ASR 轮换池全部节点不可用"
            return {"ok": False, "subtitles": [], "error": _sanitize_error_text(err, tuple(str(n.get("api_key") or "") for n in self._nodes)),
                    "source": "在线免费 ASR 轮换池", "stats": stats}
        chosen_chunks: list[dict[str, Any]] = []
        for idx in active:
            chunk = dict(items[idx])
            chunk["overlap_prev_sec"] = 0.0 if not chosen_chunks else round(
                max(0.0, float(chosen_chunks[-1]["end_sec"]) - float(chunk["start_sec"])), 3)
            chosen_chunks.append(chunk)
        chosen_results = {j: results[idx] for j, idx in enumerate(active)}
        merged = merge_chunk_results(chosen_chunks, chosen_results)
        if not merged:
            return {"ok": False, "subtitles": [], "error": "ASR 未返回有效字幕文本", "source": "在线免费 ASR 轮换池", "stats": stats}
        return {
            "ok": True,
            "subtitles": merged,
            "source": "在线免费 ASR 轮换池",
            "error": "",
            "stats": stats,
            "audio_path": str(audio_path),
        }


def transcribe_with_pool(source_media: Path, pool_client: Any = None, *, cache_dir: Path | None = None,
                         language: str = "auto", progress_cb: Callable[[str], None] | None = None,
                         cancel_event: threading.Event | None = None,
                         max_global_concurrency: int = MAX_GLOBAL_CONCURRENCY, max_retries: int = 3,
                         cooldown_sec: float | None = None, poll_interval: float = 0.5,
                         timeout: float = 90.0, config: dict[str, Any] | None = None,
                         chunk_overrides: dict[str, Any] | None = None) -> dict[str, Any]:
    """便捷入口：给定视频与轮换池客户端，返回与既有字幕合并器兼容的字幕列表。"""
    router = AsrRouter(pool_client, config=config, cache_dir=cache_dir, max_global_concurrency=max_global_concurrency,
                       max_retries=max_retries, cooldown_sec=cooldown_sec, poll_interval=poll_interval,
                       timeout=timeout, chunk_overrides=chunk_overrides)
    return router.transcribe(Path(source_media), language=language, progress_cb=progress_cb, cancel_event=cancel_event)
