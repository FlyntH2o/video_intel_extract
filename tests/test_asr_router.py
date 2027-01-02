#!/usr/bin/env python3
"""全链路离线单测：ASR 轮换池、动态抢单、缓存、合并、双轨裁底抽帧与硬字幕隔离（零真实密钥）。"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import tempfile
import threading
import time
import unittest
import wave
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlparse

import numpy as np

from hatldw import api_pool as pool
from hatldw import asr_router as asr
from hatldw import video_intel_extract as video

def _fake_key(label: str, number: int) -> str:
    return "-".join(("unit", "test", "key", label, f"{number:04d}"))


KEY_SLOW = _fake_key("slow", 1)
KEY_FAST = _fake_key("fast", 2)
KEY_429 = _fake_key("429", 3)
KEY_BAD = _fake_key("bad", 4)
KEY_CF = _fake_key("cf", 5)
KEY_DG = _fake_key("dg", 6)
KEY_AA = _fake_key("aa", 7)
KEY_NONE = _fake_key("none", 8)
KEY_LOCAL = _fake_key("local", 9)
KEY_MED = _fake_key("med", 10)
KEY_MIX = _fake_key("mix", 11)
KEY_LEAK = _fake_key("leak", 12)
ALL_KEYS = (KEY_SLOW, KEY_FAST, KEY_429, KEY_BAD, KEY_CF, KEY_DG, KEY_AA, KEY_NONE, KEY_LOCAL, KEY_MED, KEY_MIX,
            KEY_LEAK)


def make_wav(path: Path, seconds: float = 4.0, sample_rate: int = 16000) -> Path:
    total = int(seconds * sample_rate)
    samples = np.zeros(total, dtype=np.float32)
    for k in range(int(math.ceil(seconds))):
        start = int((k + 0.15) * sample_rate)
        end = min(total, start + int(0.35 * sample_rate))
        if end > start:
            waves = np.sin(2.0 * math.pi * 440.0 * np.arange(end - start) / sample_rate)
            samples[start:end] = 0.28 * waves
    pcm = np.clip(samples * 32767.0, -32767, 32767).astype(np.int16)
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(sample_rate)
        wav.writeframes(pcm.tobytes())
    return path


class MockAsrServer:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.calls: list[dict] = []
        self.counts: Counter = Counter()
        self.active: Counter = Counter()
        self.peaks: Counter = Counter()
        self.schemes: dict[str, set] = {}
        self.delays = {"slow": 0.12, "med": 0.03, "fast": 0.01}
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, fmt, *args):  # noqa: A002
                return

            def _auth_key(self) -> tuple[str, str]:
                raw = str(self.headers.get("Authorization") or "")
                if raw.lower().startswith("bearer "):
                    return "bearer", raw[7:].strip()
                if raw.lower().startswith("token "):
                    return "token", raw[6:].strip()
                return ("bare" if raw else "none"), raw.strip()

            def _send(self, code: int, payload: dict, extra: dict | None = None) -> None:
                raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                for k, v in (extra or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(raw)

            def _handle(self, method: str, body: bytes) -> None:
                scheme, key = self._auth_key()
                path = urlparse(self.path).path
                ident = key or "local-anon"
                with outer.lock:
                    outer.counts[ident] += 1
                    outer.active[ident] += 1
                    outer.peaks[ident] = max(outer.peaks[ident], outer.active[ident])
                    outer.calls.append({"method": method, "path": path, "key": ident, "scheme": scheme,
                                        "auth": str(self.headers.get("Authorization") or ""),
                                        "body_len": len(body), "t": time.monotonic(),
                                        "form_names": [m.decode("utf-8", "replace") for m in re.findall(rb'name="([^"]+)"', body)],
                                        "form_values": {k.decode("utf-8", "replace"): v.decode("utf-8", "replace")
                                                        for k, v in re.findall(rb'name="([^"]+)"\r\n\r\n([^\r\n]*)', body)}})
                    outer.schemes.setdefault(ident, set()).add(scheme)
                try:
                    if "slow" in ident:
                        time.sleep(outer.delays["slow"])
                    elif "med" in ident:
                        time.sleep(outer.delays["med"])
                    elif "fast" in ident or "local" in ident:
                        time.sleep(outer.delays["fast"])
                    if ident == KEY_429:
                        self._send(429, {"error": {"message": f"too many requests for {ident}"}}, {"Retry-After": "1"})
                        return
                    if ident == KEY_BAD:
                        self._send(401, {"error": {"message": f"invalid credential {ident}"}})
                        return
                    if ident == KEY_LEAK:
                        self._send(401, {"error": {"message": f"Authorization: Bearer {ident} Token {ident} raw={ident}"}})
                        return
                    if path == "/openai/audio/transcriptions":
                        if ident == KEY_MIX:
                            self._send(200, {"text": f"混合分段第{outer.counts[ident]}段"})
                            return
                        if ident == KEY_NONE:
                            self._send(200, {"text": "纯文本短句"})
                        else:
                            self._send(200, {"text": "alpha beta", "segments": [
                                {"start": 0.0, "end": 0.5, "text": "alpha"},
                                {"start": 0.6, "end": 1.0, "text": "beta"},
                            ]})
                        return
                    if path.startswith("/cf/"):
                        vtt = ("WEBVTT\n\n00:00:00.000 --> 00:00:00.600\nhello cue\n\n"
                               "00:00:00.600 --> 00:00:01.000\nsecond cue\n")
                        self._send(200, {"success": True, "result": {"vtt": vtt, "text": "hello cue second cue"}})
                        return
                    if path.startswith("/deepgram/"):
                        self._send(200, {"results": {"channels": [{"alternatives": [{
                            "transcript": "Hello world.",
                            "words": [
                                {"word": "hello", "punctuated_word": "Hello", "start": 0.0, "end": 0.4},
                                {"word": "world", "punctuated_word": "world.", "start": 0.5, "end": 1.0},
                            ],
                        }]}]}})
                        return
                    if path == "/assembly/v2/upload":
                        self._send(200, {"upload_url": f"{outer.url}/uploaded/audio"})
                        return
                    if path == "/assembly/v2/transcript":
                        self._send(200, {"id": "aa-task-1", "status": "queued"})
                        return
                    if path == "/assembly/v2/transcript/aa-task-1":
                        self._send(200, {"status": "completed", "text": "Assembly words.", "words": [
                            {"start": 0, "end": 450, "word": "Assembly", "punctuated_word": "Assembly"},
                            {"start": 500, "end": 900, "word": "words", "punctuated_word": "words."},
                        ]})
                        return
                    self._send(404, {"error": {"message": "not found"}})
                finally:
                    with outer.lock:
                        outer.active[ident] -= 1

            def do_POST(self):  # noqa: N802
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length > 0 else b""
                self._handle("POST", body)

            def do_GET(self):  # noqa: N802
                self._handle("GET", b"")

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    @property
    def url(self) -> str:
        host, port = self.httpd.server_address[:2]
        return f"http://{host}:{port}"

    def start(self) -> "MockAsrServer":
        self.thread.start()
        return self

    def stop(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=3)


def make_node(nid: str, key: str, base: str, model: str, *, protocol: str = "openai", provider: str = "custom",
              ts: str = "segment", conc: int = 1, priority: int = 10, gift: bool = False,
              language_hint: list[str] | None = None, max_file_bytes: int = 26214400) -> dict:
    return {
        "id": nid, "name": nid, "provider": provider, "base_url": base, "api_key": key, "model": model,
        "capabilities": ["asr"], "protocol": protocol, "timestamp_mode": ts, "max_concurrency": conc,
        "priority": priority, "enabled": True, "max_file_bytes": max_file_bytes, "max_chunk_seconds": 480,
        "language_hint": language_hint or ["*"], "is_gift_credit": gift, "thinking_mode": "off",
    }


FAST_OVERRIDES = {"target_sec": 1.2, "min_chunk_sec": 0.8, "max_chunk_sec": 1.6, "overlap_sec": 0.3}


class AsrRouterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.tmp.name)
        cls.server = MockAsrServer().start()

    @classmethod
    def tearDownClass(cls):
        cls.server.stop()
        cls.tmp.cleanup()

    def setUp(self):
        with self.server.lock:
            self.server.calls.clear()
            self.server.counts.clear()
            self.server.active.clear()
            self.server.peaks.clear()
            self.server.schemes.clear()

    def _wav(self, name: str, seconds: float = 4.0) -> Path:
        return make_wav(self.root / name, seconds)

    def _client(self, nodes: list[dict]):
        return pool.ApiPoolClient(config_data={"global_thinking_mode": "off", "nodes": nodes})

    def test_presets_pool_fields_and_secret_sanitization(self):
        by_id = {p["id"]: p for p in pool.FREE_API_PRESETS}
        expected = {"siliconflow-sensevoice", "groq-whisper-turbo", "cloudflare-whisper-turbo",
                    "deepgram-nova3", "assemblyai-universal2", "local-asr-openai"}
        self.assertTrue(expected.issubset(by_id))
        for pid in expected:
            self.assertFalse(by_id[pid]["enabled"])
            self.assertIn("asr", by_id[pid]["capabilities"])
        g = by_id["groq-whisper-turbo"]
        self.assertEqual((g["rpm_limit"], g["rpd_limit"], g["ash_limit"], g["asd_limit"]), (10, 100, 1800, 7200))
        self.assertEqual(g["base_url"], "https://api.groq.com/openai/v1")
        self.assertEqual(g["max_file_bytes"], 25 * 1024 * 1024)
        self.assertEqual(g["timestamp_mode"], "segment")
        self.assertEqual(by_id["cloudflare-whisper-turbo"]["protocol"], "native_cloudflare")
        self.assertEqual(by_id["deepgram-nova3"]["timestamp_mode"], "word")
        self.assertTrue(by_id["deepgram-nova3"]["is_gift_credit"])
        self.assertTrue(by_id["assemblyai-universal2"]["is_gift_credit"])
        self.assertEqual(by_id["siliconflow-sensevoice"]["timestamp_mode"], "none")
        self.assertEqual(by_id["siliconflow-sensevoice"]["language_hint"], ["zh", "en", "yue", "ja", "ko"])
        self.assertEqual(by_id["local-asr-openai"]["provider"], "local")

        text_node = pool._normalize_node({"id": "t", "provider": "x", "base_url": "https://one.invalid/v1",
                                          "model": "m", "capabilities": ["text"], "enabled": True, "api_key": KEY_FAST})
        self.assertEqual(text_node["capabilities"], ["text"])
        self.assertEqual(text_node["protocol"], "openai")
        asr_node = pool._normalize_node({"id": "a", "provider": "deepgram", "base_url": "https://two.invalid/v1",
                                         "model": "nova-3", "capabilities": ["asr"], "enabled": True,
                                         "api_key": KEY_DG, "protocol": "native_deepgram", "max_concurrency": 99,
                                         "timestamp_mode": "bad", "language_hint": "zh, en", "is_gift_credit": 1})
        self.assertEqual(asr_node["protocol"], "native_deepgram")
        self.assertEqual(asr_node["max_concurrency"], 16)
        self.assertEqual(asr_node["timestamp_mode"], "word")
        self.assertEqual(asr_node["language_hint"], ["zh", "en"])
        self.assertTrue(asr_node["is_gift_credit"])

        cfg = {"global_thinking_mode": "off", "nodes": [
            {"id": "a", "name": "asr", "provider": "groq", "base_url": self.server.url + "/openai", "model": "m",
             "api_key": KEY_FAST, "capabilities": ["asr"], "enabled": True, "protocol": "openai",
             "timestamp_mode": "segment", "max_concurrency": 2},
            {"id": "t", "name": "txt", "provider": "x", "base_url": "https://one.invalid/v1", "model": "m",
             "api_key": KEY_SLOW, "capabilities": ["text"], "enabled": True},
            {"id": "v", "name": "vis", "provider": "x", "base_url": "https://two.invalid/v1", "model": "m",
             "api_key": KEY_MED, "capabilities": ["vision"], "enabled": True},
        ]}
        safe = pool.sanitize_pool_for_api(cfg)
        self.assertEqual(safe["asr_available_count"], 1)
        self.assertEqual(safe["asr_enabled_count"], 1)
        self.assertEqual(safe["available_count"], 3)
        self.assertEqual(safe["vision_available_count"], 1)
        dumped = json.dumps(safe, ensure_ascii=False)
        for key in (KEY_FAST, KEY_SLOW, KEY_MED):
            self.assertNotIn(key, dumped)
        self.assertEqual(safe["nodes"][0]["protocol"], "openai")
        self.assertEqual(safe["nodes"][0]["max_concurrency"], 2)

        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "pool.json"
            saved = pool.save_pool_config(path, cfg)
            self.assertEqual(pool.load_pool_config(path)["nodes"][0]["timestamp_mode"], "segment")
            self.assertEqual(saved["nodes"][0]["api_key"], KEY_FAST)
            outside = dict(cfg)
            outside["nodes"] = [dict(cfg["nodes"][0], api_key="")]
            kept = pool.save_pool_config(path, outside)
            self.assertEqual(kept["nodes"][0]["api_key"], KEY_FAST)

        hidden_mail = "hidden" + chr(64) + "example.invalid"
        dirty = f"Authorization: Bearer {KEY_FAST} Token {KEY_DG} key={KEY_AA} email {hidden_mail}"
        clean = pool._sanitize_error_text(dirty, (KEY_FAST, KEY_DG, KEY_AA))
        for key in (KEY_FAST, KEY_DG, KEY_AA):
            self.assertNotIn(key, clean)
        self.assertNotIn(hidden_mail, clean)

    def test_audio_extraction_defaults_silence_and_timestamp_plans(self):
        src = self._wav("defaults.wav", 6.0)
        out = self.root / "defaults.mp3"
        meta = asr.extract_audio_16k_mono_mp3(src, out)
        self.assertEqual((meta["sample_rate"], meta["channels"], meta["bitrate"]), (16000, 1, 24000))
        self.assertGreater(out.stat().st_size, 1000)
        self.assertLess(out.stat().st_size, int(6.5 * 24000 / 8) + 4096)
        with __import__("av").open(str(out)) as container:
            stream = container.streams.audio[0]
            self.assertEqual(int(stream.cctx.rate), 16000)
            self.assertEqual(stream.cctx.layout.name, "mono")

        timed = asr.plan_chunks(900.0, True)
        self.assertGreaterEqual(len(timed), 2)
        for chunk in timed[:-1]:
            self.assertGreaterEqual(chunk["duration_sec"], 300.0)
            self.assertLessEqual(chunk["duration_sec"], 480.0)
        self.assertLessEqual(max(c["duration_sec"] for c in timed), 600.0)
        self.assertEqual(timed[0]["start_sec"], 0.0)
        for prev, cur in zip(timed, timed[1:]):
            self.assertAlmostEqual(prev["end_sec"] - cur["start_sec"], 2.0, delta=0.001)
            self.assertGreaterEqual(cur["start_sec"], prev["start_sec"])

        short = asr.plan_chunks(120.0, False)
        for chunk in short[:-1]:
            self.assertGreaterEqual(chunk["duration_sec"], 30.0)
            self.assertLessEqual(chunk["duration_sec"], 45.0)

        sr = 16000
        pcm = 0.2 * np.sin(2.0 * math.pi * 440.0 * np.arange(sr * 80) / sr).astype(np.float32)
        pcm[int(sr * 38):int(sr * 39.5)] = 0.0
        gaps = asr._find_silences(pcm, -30.0, 0.45)
        self.assertTrue(any(abs(a - 38.0) < 0.1 and abs(b - 39.5) < 0.1 for a, b in gaps))
        plan = asr.plan_chunks(80.0, False, silences=gaps)
        self.assertLess(abs(plan[0]["end_sec"] - 38.75), 0.15)
        self.assertAlmostEqual(plan[1]["start_sec"], plan[0]["end_sec"] - 2.0, delta=0.01)

    def test_openai_offsets_and_protocol_variants(self):
        src = self._wav("protocols.wav", 4.0)
        cases = [
            ("groq", make_node("groq", KEY_FAST, self.server.url + "/openai", "whisper", provider="groq"),
             self.server.url + "/openai", "alpha", 0.0),
            ("cf", make_node("cf", KEY_CF, self.server.url + "/cf/accounts/acct/ai/run",
                             "@cf/openai/whisper-large-v3-turbo", protocol="native_cloudflare", provider="cloudflare", ts="vtt"),
             self.server.url + "/cf/accounts/acct/ai/run", "hello cue", 0.0),
            ("dg", make_node("dg", KEY_DG, self.server.url + "/deepgram/v1/listen", "nova-3",
                             protocol="native_deepgram", provider="deepgram", ts="word"),
             self.server.url + "/deepgram/v1/listen", "Hello world.", 0.0),
            ("aa", make_node("aa", KEY_AA, self.server.url + "/assembly/v2", "universal-2",
                             protocol="native_assemblyai", provider="assemblyai", ts="word"),
             self.server.url + "/assembly/v2", "Assembly words.", 0.0),
        ]
        for name, node, _base, expected_text, expected_offset in cases:
            with self.subTest(name=name):
                cache = self.root / f"cache_{name}"
                res = asr.transcribe_with_pool(src, self._client([node]), cache_dir=cache,
                                               poll_interval=0.01, cooldown_sec=0.05, chunk_overrides=FAST_OVERRIDES)
                self.assertTrue(res["ok"], res)
                subs = res["subtitles"]
                self.assertTrue(subs)
                self.assertEqual(res["source"], "在线免费 ASR 轮换池")
                self.assertTrue(any(expected_text in s["text"] for s in subs), subs)
                self.assertAlmostEqual(subs[0]["start_sec"], expected_offset, delta=0.01)
                # 至少有一个非首块片段严格落在块偏移之后，证明偏移加法生效。
                self.assertTrue(any(s["start_sec"] >= 0.85 for s in subs), subs)
                dumped = json.dumps(res, ensure_ascii=False)
                for key in ALL_KEYS:
                    self.assertNotIn(key, dumped)
                # 缓存键只包含音频哈希与毫秒区间，不含供应商/模型。
                files = list((cache / "asr_chunks").rglob("*.json"))
                self.assertTrue(files)
                for fp in files:
                    rel = fp.relative_to(cache).as_posix()
                    self.assertNotIn("groq", rel)
                    self.assertNotIn("nova-3", rel)
                    self.assertRegex(fp.name, r"^\d{10}_\d{10}\.json$")
        self.assertIn("bearer", self.server.schemes.get(KEY_CF, set()))
        self.assertIn("token", self.server.schemes.get(KEY_DG, set()))
        self.assertIn("bare", self.server.schemes.get(KEY_AA, set()))
        # 每个请求都带鉴权，且 CF/DG 路径正确。
        self.assertTrue(any(c["path"].startswith("/cf/accounts/acct/ai/run/@cf/") for c in self.server.calls))
        self.assertTrue(any(c["path"] == "/deepgram/v1/listen" for c in self.server.calls))

    def test_untimed_short_chunks_and_local_endpoint(self):
        src = self._wav("untimed.wav", 3.0)
        node = make_node("sense", KEY_NONE, self.server.url + "/openai", "FunAudioLLM/SenseVoiceSmall",
                         provider="siliconflow", ts="none")
        cache = self.root / "cache_untimed"
        res = asr.transcribe_with_pool(src, self._client([node]), cache_dir=cache,
                                       chunk_overrides={"target_sec": 1.0, "min_chunk_sec": 0.7,
                                                        "max_chunk_sec": 1.2, "overlap_sec": 0.25})
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["stats"]["plans"].get("short"), res["stats"]["total_chunks"])
        self.assertGreaterEqual(res["stats"]["network_calls"], 2)
        # 重叠前缀去重：相同文本的短块不能原样堆叠（模拟端点每块返回同一句）。
        self.assertGreaterEqual(len(res["subtitles"]), 1)
        self.assertEqual(len({s["text"] for s in res["subtitles"]}), 1)
        self.assertTrue(all(s["end_sec"] > s["start_sec"] for s in res["subtitles"]))

        local = make_node("local", "", self.server.url + "/openai", "local-whisper", provider="local", ts="segment", conc=1)
        res2 = asr.transcribe_with_pool(src, self._client([local]), cache_dir=self.root / "cache_local",
                                        chunk_overrides=FAST_OVERRIDES)
        self.assertTrue(res2["ok"], res2)
        self.assertTrue(res2["subtitles"])

    def test_dynamic_grab_and_node_concurrency_locks(self):
        src = self._wav("dynamic.wav", 8.0)
        slow = make_node("slow-node", KEY_SLOW, self.server.url + "/openai", "whisper-slow",
                         conc=1, priority=10, provider="groq")
        fast = make_node("fast-node", KEY_FAST, self.server.url + "/openai", "whisper-fast",
                         conc=2, priority=20, provider="groq")
        res = asr.transcribe_with_pool(src, self._client([slow, fast]), cache_dir=self.root / "cache_dynamic",
                                       max_global_concurrency=6, cooldown_sec=0.05,
                                       chunk_overrides=FAST_OVERRIDES)
        self.assertTrue(res["ok"], res)
        with self.server.lock:
            slow_calls = self.server.counts[KEY_SLOW]
            fast_calls = self.server.counts[KEY_FAST]
            slow_peak = self.server.peaks[KEY_SLOW]
            fast_peak = self.server.peaks[KEY_FAST]
        self.assertGreater(fast_calls, slow_calls, (slow_calls, fast_calls))
        self.assertEqual(slow_peak, 1)
        self.assertLessEqual(fast_peak, 2)
        stats = res["stats"]
        self.assertLessEqual(stats["global_peak_concurrency"], 6)
        self.assertGreaterEqual(stats["global_peak_concurrency"], 2)
        self.assertLessEqual(stats["node_peak_concurrency"]["fast-node"], 2)
        self.assertEqual(stats["node_peak_concurrency"]["slow-node"], 1)

    def test_429_failover_cooldown_and_no_secret_leak(self):
        src = self._wav("failover.wav", 5.0)
        bad = make_node("rate-limited", KEY_429, self.server.url + "/openai", "whisper-rate",
                        conc=1, priority=1, provider="groq")
        healthy = make_node("healthy", KEY_FAST, self.server.url + "/openai", "whisper-ok",
                            conc=2, priority=20, provider="groq")
        res = asr.transcribe_with_pool(src, self._client([bad, healthy]), cache_dir=self.root / "cache_failover",
                                       max_retries=2, cooldown_sec=0.2, chunk_overrides=FAST_OVERRIDES)
        self.assertTrue(res["ok"], res)
        with self.server.lock:
            bad_calls = self.server.counts[KEY_429]
            healthy_calls = self.server.counts[KEY_FAST]
        self.assertGreaterEqual(bad_calls, 1)
        self.assertLessEqual(bad_calls, 2, "429 冷却期内不应继续打同一节点")
        self.assertEqual(healthy_calls, res["stats"]["total_chunks"])
        blob = json.dumps(res, ensure_ascii=False)
        for key in ALL_KEYS:
            self.assertNotIn(key, blob)
        self.assertTrue(any("HTTP 429" in e for e in res["stats"]["node_errors"]))

        only_bad = asr.transcribe_with_pool(src, self._client([bad]), cache_dir=self.root / "cache_only_bad",
                                            max_retries=1, cooldown_sec=0.05, chunk_overrides=FAST_OVERRIDES)
        self.assertFalse(only_bad["ok"])
        blob = json.dumps(only_bad, ensure_ascii=False)
        for key in ALL_KEYS:
            self.assertNotIn(key, blob)

        unauthorized = asr.transcribe_with_pool(src, self._client([
            make_node("bad-auth", KEY_BAD, self.server.url + "/openai", "whisper-bad", priority=1)
        ]), cache_dir=self.root / "cache_bad_auth", max_retries=0, cooldown_sec=0.05, chunk_overrides=FAST_OVERRIDES)
        self.assertFalse(unauthorized["ok"])
        self.assertNotIn(KEY_BAD, json.dumps(unauthorized, ensure_ascii=False))
    def test_mixed_pool_true_sharing_single_coverage_and_dynamic_split(self):
        src = self._wav("mixed_share.wav", 75.0)
        overrides = {"target_sec": 35.0, "min_chunk_sec": 30.0, "max_chunk_sec": 45.0, "overlap_sec": 2.0}
        timed = make_node("timed-node", KEY_SLOW, self.server.url + "/openai", "whisper-timed", ts="segment",
                          conc=1, priority=10, provider="groq")
        untimed = make_node("untimed-node", KEY_MIX, self.server.url + "/openai", "sense-untimed", ts="none",
                            conc=1, priority=20, provider="siliconflow")
        untimed["max_chunk_seconds"] = 30
        old_delay = self.server.delays["slow"]
        self.server.delays["slow"] = 0.8
        try:
            res = asr.transcribe_with_pool(src, self._client([timed, untimed]),
                                           cache_dir=self.root / "cache_mixed_share", max_global_concurrency=2,
                                           cooldown_sec=30.0, chunk_overrides=overrides)
        finally:
            self.server.delays["slow"] = old_delay
        self.assertTrue(res["ok"], res)
        stats = res["stats"]
        self.assertEqual(stats["plans"], {"timed": 2})
        self.assertEqual(stats["dynamic_splits"], 1)
        self.assertEqual(stats["total_chunks"], 3)
        self.assertEqual(stats["completed"], 3)
        self.assertEqual(stats["node_requests"]["timed-node"], 1)
        self.assertEqual(stats["node_requests"]["untimed-node"], 2)
        self.assertGreaterEqual(stats["node_audio_sec"]["timed-node"], 30.0)
        self.assertGreaterEqual(stats["node_audio_sec"]["untimed-node"], 30.0)
        # 单份全片覆盖：叶子总时长 = 全片 75s + (3-1) 个 2s 重叠，没有第二套短块全片计划。
        total_audio = stats["node_audio_sec"]["timed-node"] + stats["node_audio_sec"]["untimed-node"]
        self.assertAlmostEqual(total_audio, 75.0 + 2.0 * 2, delta=0.1)
        with self.server.lock:
            calls = list(self.server.calls)
            timed_calls = self.server.counts[KEY_SLOW]
            untimed_calls = self.server.counts[KEY_MIX]
        self.assertEqual(timed_calls, 1)
        self.assertEqual(untimed_calls, 2)
        self.assertTrue(all(c["path"] == "/openai/audio/transcriptions" for c in calls))
        body_bytes = sum(c["body_len"] for c in calls)
        # 24kbps 单份覆盖约 3KB/s；旧逻辑 timed+short 双跑全片会超过 40 万字节。
        self.assertGreater(body_bytes, int(74.0 * 3000 * 0.9))
        self.assertLess(body_bytes, int(83.0 * 3000 * 1.15))
        texts = [s["text"] for s in res["subtitles"]]
        self.assertEqual(texts, ["alpha", "beta", "混合分段第1段", "混合分段第2段"])
        self.assertEqual(len({(s["start_sec"], s["end_sec"]) for s in res["subtitles"]}), len(res["subtitles"]))

    def test_timed_429_takeover_by_untimed_dynamic_split(self):
        src = self._wav("mixed_429.wav", 75.0)
        overrides = {"target_sec": 35.0, "min_chunk_sec": 30.0, "max_chunk_sec": 45.0, "overlap_sec": 2.0}
        timed_bad = make_node("timed-429", KEY_429, self.server.url + "/openai", "whisper-timed-429", ts="segment",
                              conc=1, priority=10, provider="groq")
        untimed = make_node("untimed-takeover", KEY_MIX, self.server.url + "/openai", "sense-takeover", ts="none",
                            conc=2, priority=20, provider="siliconflow")
        untimed["max_chunk_seconds"] = 30
        client = self._client([timed_bad, untimed])
        res = asr.transcribe_with_pool(src, client, cache_dir=self.root / "cache_mixed_takeover",
                                       max_global_concurrency=3, cooldown_sec=30.0, chunk_overrides=overrides)
        self.assertTrue(res["ok"], res)
        stats = res["stats"]
        self.assertEqual(stats["dynamic_splits"], 2)
        self.assertEqual(stats["total_chunks"], 4)
        self.assertEqual(stats["completed"], 4)
        self.assertEqual(stats["node_requests"]["timed-429"], 1)
        self.assertEqual(stats["node_requests"]["untimed-takeover"], 4)
        self.assertTrue(client.is_cooling("timed-429"))
        safe = pool.sanitize_pool_for_api(client.get_config(), client.get_cooldowns_snapshot())
        safe_by_id = {n["id"]: n for n in safe["nodes"]}
        self.assertGreater(safe_by_id["timed-429"]["cooldown_sec"], 0)
        self.assertEqual(safe_by_id["untimed-takeover"]["cooldown_sec"], 0)
        with self.server.lock:
            self.assertEqual(self.server.counts[KEY_429], 1)
            self.assertEqual(self.server.counts[KEY_MIX], 4)
            self.assertFalse(any(c["path"].endswith("/chat/completions") for c in self.server.calls))
        texts = [s["text"] for s in res["subtitles"]]
        self.assertEqual(len(texts), 4)
        self.assertEqual(len(set(texts)), 4)
        self.assertTrue(all(t.startswith("混合分段") for t in texts), texts)

    def test_asr_test_node_probes_without_chat_completions(self):
        client = self._client([])
        cases = [
            ("openai", make_node("asr-openai", KEY_FAST, self.server.url + "/openai", "whisper-probe",
                                 protocol="openai", provider="groq", ts="segment"),
             "/openai/audio/transcriptions", "bearer"),
            ("cloudflare", make_node("asr-cf", KEY_CF, self.server.url + "/cf/accounts/acct/ai/run",
                                     "@cf/openai/whisper-large-v3-turbo", protocol="native_cloudflare",
                                     provider="cloudflare", ts="vtt"), "/cf/accounts/acct/ai/run/@cf/", "bearer"),
            ("deepgram", make_node("asr-dg", KEY_DG, self.server.url + "/deepgram/v1/listen", "nova-3",
                                   protocol="native_deepgram", provider="deepgram", ts="word"),
             "/deepgram/v1/listen", "token"),
            ("assemblyai", make_node("asr-aa", KEY_AA, self.server.url + "/assembly/v2", "universal-2",
                                     protocol="native_assemblyai", provider="assemblyai", ts="word"),
             "/assembly/v2/upload", "bare"),
        ]
        for name, node, expected_path, expected_scheme in cases:
            with self.subTest(name=name):
                with self.server.lock:
                    self.server.calls.clear()
                    self.server.counts.clear()
                    self.server.schemes.clear()
                res = client.test_node(node)
                self.assertTrue(res["ok"], res)
                self.assertEqual(res["protocol"], node["protocol"])
                self.assertEqual(res["model"], node["model"])
                self.assertGreaterEqual(res["latency_ms"], 0)
                with self.server.lock:
                    calls = list(self.server.calls)
                    schemes = set(self.server.schemes.get(node["api_key"], set()))
                self.assertTrue(calls)
                self.assertTrue(any(c["path"].startswith(expected_path) for c in calls), calls)
                self.assertTrue(any(c["body_len"] > 1000 for c in calls), calls)
                self.assertFalse(any(c["path"].endswith("/chat/completions") for c in calls), calls)
                self.assertIn(expected_scheme, schemes)
                dumped = json.dumps(res, ensure_ascii=False)
                for key in ALL_KEYS:
                    self.assertNotIn(key, dumped)
        placeholder = make_node("asr-cf-placeholder", KEY_CF,
                                "https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/run",
                                "@cf/openai/whisper-large-v3-turbo", protocol="native_cloudflare",
                                provider="cloudflare", ts="vtt")
        missing_base = make_node("asr-no-base", KEY_FAST, "", "whisper-x", provider="groq")
        missing_model = make_node("asr-no-model", KEY_FAST, self.server.url + "/openai", "", provider="groq")
        missing_key = make_node("asr-no-key", "", self.server.url + "/openai", "whisper-x", provider="groq")
        with self.server.lock:
            self.server.calls.clear()
        for node, keyword in ((placeholder, "account_id"), (missing_base, "base_url"), (missing_model, "model"),
                              (missing_key, "API Key")):
            with self.subTest(missing=node["id"]):
                res = client.test_node(node)
                self.assertFalse(res["ok"], res)
                self.assertIn(keyword, res["message"])
        with self.server.lock:
            self.assertEqual(len(self.server.calls), 0)
        # 401 报错脱敏：Bearer / Token / 裸 Key 均不得回显。
        leak = make_node("asr-leak", KEY_LEAK, self.server.url + "/openai", "whisper-leak", provider="groq")
        with self.server.lock:
            self.server.calls.clear()
        res = client.test_node(leak)
        self.assertFalse(res["ok"])
        self.assertEqual(res.get("http_status"), 401)
        self.assertIn("401", res["message"])
        dumped = json.dumps(res, ensure_ascii=False)
        for fragment in (KEY_LEAK, "Bearer " + KEY_LEAK, "Token " + KEY_LEAK):
            self.assertNotIn(fragment, dumped)
        with self.server.lock:
            calls = list(self.server.calls)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["path"], "/openai/audio/transcriptions")
        self.assertFalse(any("chat/completions" in c["path"] for c in calls))

    def test_openai_form_omits_language_for_auto(self):
        mp3 = self.root / "form_probe.mp3"
        asr._encode_mp3_16k_mono(np.zeros(1600, dtype=np.float32), mp3)
        timed = make_node("form-timed", KEY_FAST, self.server.url + "/openai", "whisper-form", ts="segment")
        untimed = make_node("form-untimed", KEY_NONE, self.server.url + "/openai", "sense-form", ts="none")
        for node, language, expected in ((timed, "auto", None), (untimed, "auto", None),
                                         (timed, "zh", "zh"), (untimed, "zh", "zh")):
            with self.subTest(model=node["model"], ts=node["timestamp_mode"], language=language):
                with self.server.lock:
                    self.server.calls.clear()
                asr._call_openai(node, mp3, language, 5.0)
                with self.server.lock:
                    calls = list(self.server.calls)
                self.assertEqual(len(calls), 1)
                self.assertEqual(calls[0]["path"], "/openai/audio/transcriptions")
                names = calls[0]["form_names"]
                self.assertIn("model", names)
                self.assertIn("file", names)
                if expected is None:
                    self.assertNotIn("language", names)
                    self.assertNotIn("language", calls[0]["form_values"])
                else:
                    self.assertEqual(calls[0]["form_values"].get("language"), expected)

    def test_cross_task_cooldown_persists_on_pool_client(self):
        src = self._wav("cross_task.wav", 5.0)
        bad = make_node("rate-limited", KEY_429, self.server.url + "/openai", "whisper-rate", conc=1, priority=1,
                        provider="groq")
        healthy = make_node("healthy", KEY_FAST, self.server.url + "/openai", "whisper-ok", conc=2, priority=20,
                            provider="groq")
        client = self._client([bad, healthy])
        res1 = asr.transcribe_with_pool(src, client, cache_dir=self.root / "cache_cross_1", max_retries=2,
                                        cooldown_sec=30.0, chunk_overrides=FAST_OVERRIDES)
        self.assertTrue(res1["ok"], res1)
        self.assertTrue(client.is_cooling("rate-limited"))
        safe = pool.sanitize_pool_for_api(client.get_config(), client.get_cooldowns_snapshot())
        safe_by_id = {n["id"]: n for n in safe["nodes"]}
        self.assertGreater(safe_by_id["rate-limited"]["cooldown_sec"], 0)
        self.assertEqual(safe_by_id["healthy"]["cooldown_sec"], 0)
        self.assertEqual(safe["asr_available_count"], 1)
        self.assertGreaterEqual(safe["retry_after_sec"], 1)
        with self.server.lock:
            bad_calls_first = self.server.counts[KEY_429]
            healthy_calls_first = self.server.counts[KEY_FAST]
        self.assertGreaterEqual(bad_calls_first, 1)
        self.assertGreater(healthy_calls_first, 0)
        res2 = asr.transcribe_with_pool(src, client, cache_dir=self.root / "cache_cross_2", max_retries=2,
                                        cooldown_sec=30.0, chunk_overrides=FAST_OVERRIDES)
        self.assertTrue(res2["ok"], res2)
        with self.server.lock:
            bad_calls_second = self.server.counts[KEY_429]
            healthy_calls_second = self.server.counts[KEY_FAST]
        self.assertEqual(bad_calls_second, bad_calls_first)
        self.assertGreater(healthy_calls_second, healthy_calls_first)
        self.assertEqual(res2["stats"]["node_requests"]["rate-limited"], 0)

    def test_asr_rolling_budget_persists_on_pool_client(self):
        src = self._wav("budget.wav", 4.0)
        node = make_node("budget-node", KEY_FAST, self.server.url + "/openai", "whisper-budget", conc=1, priority=10,
                         provider="groq")
        node["rpd_limit"] = 4
        client = self._client([node])
        res1 = asr.transcribe_with_pool(src, client, cache_dir=self.root / "cache_budget_1", max_retries=1,
                                        chunk_overrides=FAST_OVERRIDES)
        self.assertTrue(res1["ok"], res1)
        self.assertEqual(res1["stats"]["total_chunks"], 4)
        self.assertTrue(client.asr_budget_blocked(pool._normalize_node(node), 0.0))
        with self.server.lock:
            calls_first = len(self.server.calls)
        res2 = asr.transcribe_with_pool(src, client, cache_dir=self.root / "cache_budget_2", max_retries=1,
                                        chunk_overrides=FAST_OVERRIDES)
        self.assertFalse(res2["ok"])
        with self.server.lock:
            calls_second = len(self.server.calls)
        self.assertEqual(calls_second, calls_first)

    def test_cache_reuse_across_nodes_and_audio_stage(self):
        src = self._wav("cache.wav", 4.0)
        node_a = make_node("a", KEY_FAST, self.server.url + "/openai", "model-a", provider="groq")
        cache = self.root / "cache_shared"
        first = asr.transcribe_with_pool(src, self._client([node_a]), cache_dir=cache, chunk_overrides=FAST_OVERRIDES)
        self.assertTrue(first["ok"], first)
        first_calls = len(self.server.calls)
        self.assertGreater(first["stats"]["network_calls"], 0)
        self.assertFalse(first["stats"]["audio_cached"])

        node_b = make_node("b", KEY_FAST, self.server.url + "/openai", "different-model", provider="local", ts="segment")
        second = asr.transcribe_with_pool(src, self._client([node_b]), cache_dir=cache, chunk_overrides=FAST_OVERRIDES)
        self.assertTrue(second["ok"], second)
        self.assertEqual(len(self.server.calls), first_calls)
        self.assertEqual(second["stats"]["network_calls"], 0)
        self.assertGreater(second["stats"]["cache_hits"], 0)
        self.assertTrue(second["stats"]["audio_cached"])
        self.assertEqual([s["text"] for s in first["subtitles"]], [s["text"] for s in second["subtitles"]])
        self.assertEqual(cache.exists(), True)
        for fp in (cache / "asr_chunks").rglob("*.json"):
            self.assertRegex(fp.name, r"^\d{10}_\d{10}\.json$")

    def test_language_admission_and_gift_overflow_priority(self):
        src = self._wav("lang.wav", 2.0)
        zh_only = make_node("zh", KEY_FAST, self.server.url + "/openai", "zh-model", language_hint=["zh", "en"])
        wrong = asr.transcribe_with_pool(src, self._client([zh_only]), cache_dir=self.root / "cache_fr",
                                         language="fr", chunk_overrides=FAST_OVERRIDES)
        self.assertFalse(wrong["ok"])
        self.assertEqual(len(self.server.calls), 0)
        ok = asr.transcribe_with_pool(src, self._client([zh_only]), cache_dir=self.root / "cache_zh",
                                      language="zh-en", chunk_overrides=FAST_OVERRIDES)
        self.assertTrue(ok["ok"], ok)

        normal = make_node("normal", KEY_FAST, self.server.url + "/openai", "normal", conc=2, priority=200)
        gift = make_node("gift", KEY_SLOW, self.server.url + "/openai", "gift", conc=2, priority=1,
                         provider="deepgram", gift=True)
        res = asr.transcribe_with_pool(src, self._client([gift, normal]), cache_dir=self.root / "cache_gift",
                                       max_global_concurrency=2, chunk_overrides=FAST_OVERRIDES)
        self.assertTrue(res["ok"], res)
        # 只有 2 个 worker 且普通节点容量足够时，赠金节点不应抢占。
        self.assertEqual(self.server.counts[KEY_SLOW], 0)
        self.assertGreaterEqual(self.server.counts[KEY_FAST], 1)

    def test_70_percent_time_dedup_and_untimed_overlap_trim(self):
        chunks = [{"start_sec": 100.0, "duration_sec": 20.0, "overlap_prev_sec": 0.0}]
        results = {0: {"timed": True, "segments": [
            {"start": 1.0, "end": 5.0, "text": "Hello, 世界！"},
            {"start": 2.0, "end": 4.0, "text": "hello 世界"},
            {"start": 6.0, "end": 9.0, "text": "unique line."},
        ], "text": ""}}
        merged = asr.merge_chunk_results(chunks, results)
        self.assertEqual([s["text"] for s in merged], ["Hello, 世界！", "unique line."])
        self.assertAlmostEqual(merged[0]["start_sec"], 101.0, places=3)

        # 时间交集为较短段 50% 时不去重。
        results2 = {0: {"timed": True, "segments": [
            {"start": 0.0, "end": 2.0, "text": "same words"},
            {"start": 1.0, "end": 4.0, "text": "same words"},
        ], "text": ""}}
        merged2 = asr.merge_chunk_results([{"start_sec": 0.0, "duration_sec": 10.0}], results2)
        self.assertEqual(len(merged2), 2)

        untimed_chunks = [
            {"start_sec": 0.0, "duration_sec": 40.0, "overlap_prev_sec": 0.0},
            {"start_sec": 38.0, "duration_sec": 40.0, "overlap_prev_sec": 2.0},
            {"start_sec": 76.0, "duration_sec": 20.0, "overlap_prev_sec": 2.0},
        ]
        untimed_results = {0: {"timed": False, "text": "第一句话说完了，重叠开头", "segments": []},
                           1: {"timed": False, "text": "重叠开头第二句话继续", "segments": []},
                           2: {"timed": False, "text": "第三句话收尾", "segments": []}}
        merged3 = asr.merge_chunk_results(untimed_chunks, untimed_results)
        self.assertTrue(merged3[1]["text"].startswith("第二句话"), merged3)
        self.assertNotIn("重叠开头", merged3[1]["text"])
        self.assertAlmostEqual(merged3[1]["start_sec"], 40.0, places=3)
        self.assertEqual(len(merged3), 3)

    def test_hard_subtitle_isolation_and_priority_lock(self):
        bottom_noise = {"text": "自动连播 接下来播放 清晰度", "x_min": 0.2, "x_max": 0.8,
                        "y_min": 0.90, "y_max": 0.94, "score": 0.99, "angle_deg": 0.0, "source_height": 1080}
        top_content = {"text": "本页要点：季度营收", "x_min": 0.15, "x_max": 0.7,
                       "y_min": 0.20, "y_max": 0.30, "score": 0.95, "angle_deg": 0.0, "source_height": 1080}
        dialogue = {"text": "这是一句真正的人工硬字幕", "x_min": 0.3, "x_max": 0.7,
                    "y_min": 0.86, "y_max": 0.92, "score": 0.95, "angle_deg": 0.0, "source_height": 1080}
        frames = [{"timestamp_sec": i * 1.0, "ocr_boxes_detail": [dict(bottom_noise), dict(top_content), dict(dialogue)]}
                  for i in range(6)]
        stats: dict = {}
        hard = video.split_ocr_subtitle_and_screen(frames, sub_band=video.HARD_SUB_BAND, stats_out=stats)
        self.assertTrue(hard)
        self.assertTrue(all("人工硬字幕" in h["text"] for h in hard))
        for fr in frames:
            self.assertIn("季度营收", fr["screen_text"])
            self.assertNotIn("自动连播", fr["screen_text"])
            self.assertNotIn("清晰度", fr["screen_text"])
            self.assertNotIn("自动连播", fr["subtitle_text"])
        self.assertTrue(stats["bottom_band_isolated"])
        # 没有可靠台词时，底部候选也绝不回流 screen_text。
        frames2 = [{"timestamp_sec": 0.0, "ocr_boxes_detail": [dict(dialogue), dict(top_content)]}]
        video.split_ocr_subtitle_and_screen(frames2, sub_band=video.HARD_SUB_BAND)
        self.assertNotIn("人工硬字幕", frames2[0]["screen_text"])
        self.assertIn("季度营收", frames2[0]["screen_text"])

        soft = {"start_sec": 1.0, "end_sec": 2.0, "start_str": "00:01", "end_str": "00:02",
                "text": "official", "source": "soft_official"}
        ai = {"start_sec": 1.0, "end_sec": 2.0, "start_str": "00:01", "end_str": "00:02",
              "text": "ai", "source": "soft_ai"}
        hard_s = {"start_sec": 1.0, "end_sec": 2.0, "start_str": "00:01", "end_str": "00:02",
                  "text": "hard", "source": "ocr_hard"}
        asr_s = {"start_sec": 1.0, "end_sec": 2.0, "start_str": "00:01", "end_str": "00:02",
                 "text": "asr", "source": "asr_pool"}
        self.assertEqual(video.merge_authoritative_subtitles([soft, ai], [hard_s], soft_is_ai=False, asr_subs=[asr_s]),
                         ([soft, ai], "官方人工软字幕"))
        self.assertEqual(video.merge_authoritative_subtitles([ai], [hard_s], soft_is_ai=True, asr_subs=[asr_s]),
                         ([asr_s], "在线免费 ASR 轮换池"))
        combined, label = video.merge_authoritative_subtitles([ai], [hard_s], soft_is_ai=True, asr_subs=[])
        self.assertEqual(label, "画面硬字幕优先（AI 软字幕补漏）")
        self.assertEqual(combined[0]["text"], "hard")
        self.assertEqual(video.merge_authoritative_subtitles([], [], asr_subs=[asr_s]), ([asr_s], "在线免费 ASR 轮换池"))
        self.assertEqual(video.merge_authoritative_subtitles([], [hard_s]), ([hard_s], "净化底部硬字幕 OCR"))
        self.assertEqual(video.merge_authoritative_subtitles([ai], [], soft_is_ai=True), ([ai], "平台 AI 软字幕"))

    def test_keyframe_crop_resists_rolling_bottom_and_caches(self):
        import cv2

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            rolling = root / "rolling.mp4"
            writer = cv2.VideoWriter(str(rolling), cv2.VideoWriter_fourcc(*"mp4v"), 20.0, (320, 180))
            self.assertTrue(writer.isOpened())
            for i in range(80):
                frame = np.full((180, 320, 3), 210, dtype=np.uint8)
                cv2.rectangle(frame, (30, 25), (290, 120), (120, 160, 200), -1)
                # 底部 25% 每 2 帧滚动一次高对比字幕条，模拟持续滚动字幕。
                bar = 255 if (i // 2) % 2 == 0 else 0
                x0 = (i * 13) % 120
                cv2.rectangle(frame, (x0, 136), (x0 + 170, 172), (bar, bar, bar), -1)
                writer.write(frame)
            writer.release()
            cache = root / "cache"
            stats: dict = {}
            kfs = video.extract_keyframes(rolling, root / "out1", sample_fps=2.0, min_gap_sec=0.4,
                                          cache_dir=cache, stats_out=stats)
            self.assertTrue(kfs)
            self.assertLessEqual(len(kfs), 2, f"底部滚动字幕不应炸出大量重复帧: {len(kfs)}")
            self.assertEqual(stats["scene_cuts"], [])
            self.assertAlmostEqual(stats["roi_bottom_ratio"], 0.22, places=3)
            self.assertFalse(stats["cache_hit"])

            stats2: dict = {}
            kfs2 = video.extract_keyframes(rolling, root / "out2", sample_fps=2.0, min_gap_sec=0.4,
                                           cache_dir=cache, stats_out=stats2)
            self.assertTrue(stats2["cache_hit"])
            self.assertEqual([k.timestamp_sec for k in kfs2], [k.timestamp_sec for k in kfs])
            self.assertTrue(all(Path(k.frame_path).is_file() for k in kfs2))
            self.assertTrue(all(Path(k.frame_path).parent == root / "out2" / "frames" for k in kfs2))

            # 静态 PPT：上半主画面后段新增一块内容，低阈值增量帧差应捕获而不漏帧。
            slides = root / "slides.mp4"
            writer = cv2.VideoWriter(str(slides), cv2.VideoWriter_fourcc(*"mp4v"), 20.0, (320, 180))
            self.assertTrue(writer.isOpened())
            for i in range(80):
                frame = np.full((180, 320, 3), 235, dtype=np.uint8)
                cv2.rectangle(frame, (20, 20), (120, 80), (40, 80, 160), -1)
                if i >= 30:
                    cv2.rectangle(frame, (140, 90), (300, 130), (20, 20, 20), -1)
                writer.write(frame)
            writer.release()
            kfs3 = video.extract_keyframes(slides, root / "out3", sample_fps=2.0, diff_threshold=0.12,
                                           min_gap_sec=0.4, static_diff_threshold=0.02, cache_dir=root / "cache2")
            stamps = [k.timestamp_sec for k in kfs3]
            self.assertGreaterEqual(len(kfs3), 2, stamps)
            self.assertTrue(any(1.4 <= t <= 2.2 for t in stamps), stamps)

    def test_single_top_level_chunk_dynamic_split_runs_workers_in_parallel(self):
        src = self._wav("single_top_split.wav", 150.0)
        overrides = {"target_sec": 400.0, "min_chunk_sec": 300.0, "max_chunk_sec": 480.0, "overlap_sec": 2.0}
        # 有时戳节点存在时顶层长块计划只切出唯一 150s 块；它处于冷却中，不参与认领。
        timed = make_node("timed-cooling", KEY_NONE, self.server.url + "/openai", "whisper-timed",
                          ts="segment", conc=1, priority=10, provider="groq")
        timed["max_chunk_seconds"] = 30
        # 无时戳节点把唯一顶层块动态细分为多个 30s 子块，自身允许 3 路并发。
        untimed = make_node("untimed-split", KEY_MED, self.server.url + "/openai", "sense-untimed",
                            ts="none", conc=3, priority=20, provider="siliconflow")
        untimed["max_chunk_seconds"] = 30
        client = self._client([timed, untimed])
        client.mark_cooldown("timed-cooling", 30.0)
        old_delay = self.server.delays["med"]
        self.server.delays["med"] = 0.3
        try:
            res = asr.transcribe_with_pool(src, client,
                                           cache_dir=self.root / "cache_single_top_split",
                                           max_global_concurrency=3, cooldown_sec=30.0,
                                           chunk_overrides=overrides)
        finally:
            self.server.delays["med"] = old_delay
        self.assertTrue(res["ok"], res)
        stats = res["stats"]
        self.assertEqual(stats["plans"], {"timed": 1})
        self.assertEqual(stats["dynamic_splits"], 1)
        self.assertGreaterEqual(stats["total_chunks"], 4)
        self.assertEqual(stats["total_chunks"], stats["completed"])
        self.assertEqual(stats["network_calls"], stats["total_chunks"])
        self.assertEqual(stats["node_requests"]["timed-cooling"], 0)
        self.assertEqual(stats["node_requests"]["untimed-split"], stats["total_chunks"])
        self.assertGreaterEqual(stats["node_peak_concurrency"]["untimed-split"], 2)
        self.assertLessEqual(stats["node_peak_concurrency"]["untimed-split"], 3)
        self.assertLessEqual(stats["global_peak_concurrency"], 3)
        # 单倍覆盖：叶子总时长 = 全片 150s + 子块间 2s 重叠，没有第二套全片计划。
        expected_audio = 150.0 + 2.0 * (stats["total_chunks"] - 1)
        self.assertAlmostEqual(stats["node_audio_sec"]["untimed-split"], expected_audio, delta=0.2)
        with self.server.lock:
            self.assertEqual(self.server.counts[KEY_MED], stats["total_chunks"])
            self.assertEqual(self.server.peaks[KEY_MED], stats["node_peak_concurrency"]["untimed-split"])
            self.assertGreaterEqual(self.server.peaks[KEY_MED], 2)

    @staticmethod
    def _alpha8_sub(text, origin=None, source=None, lang=""):
        d = {"start_sec": 0.0, "end_sec": 1.0, "start_str": "0:00", "end_str": "0:01", "text": text}
        d["source"] = source or ("soft_ai" if origin in ("auto_orig", "auto_trans") else "soft_official")
        if origin:
            d["origin"] = origin
            d["lang"] = lang or origin
        return d

    def test_alpha8_language_detection_helpers(self):
        cn = [{"text": "这是一段中文字幕", "start_sec": 0, "end_sec": 1}]
        en = [{"text": "This is an English subtitle", "start_sec": 0, "end_sec": 1}]
        ja = [{"text": "これは日本語の字幕です", "start_sec": 0, "end_sec": 1}]
        mixed = [{"text": "这句话主要是中文 with a little English", "start_sec": 0, "end_sec": 1}]
        self.assertTrue(video._is_chinese_subtitles(cn))
        self.assertFalse(video._is_chinese_subtitles(en))
        self.assertFalse(video._is_chinese_subtitles(ja))
        self.assertFalse(video._is_chinese_subtitles([]))
        self.assertTrue(video._is_english_subtitles(en))
        self.assertFalse(video._is_english_subtitles(cn))
        self.assertFalse(video._is_english_subtitles(ja))
        self.assertFalse(video._is_english_subtitles([]))
        self.assertTrue(video._is_chinese_subtitles(mixed))

    def test_alpha8_youtube_origin_and_exact_track_selection(self):
        yt = "https://www.youtube.com/watch?v=abcdefghijk"
        info = {
            "automatic_captions": {
                "zh-Hans": [{"url": "https://rr.example/api/timedtext?lang=zh-Hans&tlang=zh-Hans", "ext": "vtt"}],
                "en-orig": [{"url": "https://rr.example/api/timedtext?lang=en&kind=asr", "ext": "vtt"}],
                "en-ja": [{"url": "https://rr.example/api/timedtext?lang=en-ja&tlang=en", "ext": "vtt"}],
            },
            "subtitles": {"en": [{"url": "https://rr.example/api/timedtext?lang=en", "ext": "srt"}]},
            "formats": [],
        }
        sel = video._select_subtitle_tracks(info, yt)
        self.assertEqual(sel["zh"]["key"], "zh-Hans")
        self.assertEqual(sel["zh"]["origin"], "auto_trans")
        self.assertEqual(sel["en"]["key"], "en")
        self.assertEqual(sel["en"]["origin"], "manual")
        self.assertTrue(sel["audio_is_en"])
        self.assertEqual(sel["audio_lang"], "en")
        combo = {
            "automatic_captions": {
                "zh-Hans-orig": [{"url": "https://rr.example/api/timedtext?lang=zh-Hans", "ext": "vtt"}],
                "zh-Hans-en": [{"url": "https://rr.example/api/timedtext?lang=zh-Hans-en", "ext": "vtt"}],
                "en-ja": [{"url": "https://rr.example/api/timedtext?lang=en-ja", "ext": "vtt"}],
            },
            "subtitles": {},
        }
        sel2 = video._select_subtitle_tracks(combo, yt)
        self.assertEqual(sel2["zh"]["key"], "zh-Hans-orig")
        self.assertEqual(sel2["zh"]["origin"], "auto_orig")
        self.assertEqual(sel2["en"]["key"], "en-ja")
        self.assertEqual(sel2["en"]["origin"], "auto_trans")
        self.assertFalse(sel2["audio_is_en"])
        self.assertEqual(sel2["audio_lang"], "zh")
        only_combo = {
            "subtitles": {
                "zh-Hans-en": [{"url": "https://rr.example/api/timedtext?lang=zh-Hans-en", "ext": "srt"}],
                "en-ja": [{"url": "https://rr.example/api/timedtext?lang=en-ja", "ext": "srt"}],
            },
        }
        sel3 = video._select_subtitle_tracks(only_combo, yt)
        self.assertEqual(sel3["zh"]["origin"], "auto_trans")
        self.assertEqual(sel3["en"]["origin"], "auto_trans")
        self.assertIsNone(sel3["audio_is_en"])

    def test_alpha8_bilibili_ai_en_and_zh_hant_exact_keys(self):
        bili = "https://www.bilibili.com/video/BV1JE411F741"
        info = {
            "subtitles": {"zh-Hant": [{"url": "https://api.example/sub?lan=zh-Hant", "ext": "srt"}]},
            "automatic_captions": {
                "ai-zh": [{"url": "https://api.example/sub?lan=ai-zh", "ext": "srt"}],
                "ai-en": [{"url": "https://api.example/sub?lan=ai-en", "ext": "srt"}],
            },
            "formats": [{"acodec": "aac", "language": None}],
        }
        sel = video._select_subtitle_tracks(info, bili)
        self.assertEqual(sel["zh"]["key"], "zh-Hant")
        self.assertEqual(sel["zh"]["origin"], "auto_orig")
        self.assertEqual(sel["en"]["key"], "ai-en")
        self.assertEqual(sel["en"]["origin"], "auto_orig")
        self.assertIsNone(sel["audio_is_en"])
        info2 = dict(info, formats=[{"acodec": "aac", "language": "zh"}])
        sel2 = video._select_subtitle_tracks(info2, bili)
        self.assertEqual(sel2["en"]["origin"], "auto_trans")
        self.assertFalse(sel2["audio_is_en"])

    def test_alpha8_subtitle_track_download_failure_is_isolated(self):
        from types import SimpleNamespace
        yt_url = "https://www.youtube.com/watch?v=abcdefghijk"
        info = {
            "subtitles": {"zh-Hans": [{"url": "https://rr.example/api/timedtext?lang=zh-Hans", "ext": "srt"}]},
            "automatic_captions": {"en-orig": [{"url": "https://rr.example/api/timedtext?lang=en", "ext": "srt"}]},
            "formats": [{"acodec": "aac", "language": "en"}],
        }
        state = {"fail_key": "en-orig", "download_calls": []}
        class FakeYDL:
            def __init__(self, opts):
                self.opts = opts
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False
            def extract_info(self, url, download=True):
                langs = list(self.opts.get("subtitleslangs") or [])
                if not download:
                    return info
                state["download_calls"].append(langs)
                if langs == [state["fail_key"]]:
                    raise RuntimeError("simulated single track failure")
                target = Path(self.opts["outtmpl"].replace("%(ext)s", "srt"))
                text = "中文字幕测试" if langs == ["zh-Hans"] else "English subtitle test"
                target.write_text(f"1\n00:00:00,000 --> 00:00:01,000\n{text}\n", encoding="utf-8")
                return info
        fake = SimpleNamespace(YoutubeDL=FakeYDL)
        with tempfile.TemporaryDirectory() as td, patch.object(video, "yt_dlp", fake):
            state["fail_key"] = "en-orig"
            res = video.fetch_soft_subtitle_tracks(yt_url, Path(td))
            self.assertEqual([s["text"] for s in res["soft_subtitles"]], ["中文字幕测试"])
            self.assertEqual(res["soft_subtitles"][0]["origin"], "manual")
            self.assertEqual(res["soft_subtitles"][0]["source"], "soft_official")
            self.assertEqual(res["soft_subtitles_en"], [])
            self.assertEqual(res["soft_meta"]["en_origin"], "")
            self.assertTrue(all(len(c) == 1 for c in state["download_calls"]))
            self.assertEqual(state["download_calls"], [["zh-Hans"], ["en-orig"]])
            state["fail_key"] = "zh-Hans"
            state["download_calls"].clear()
            res2 = video.fetch_soft_subtitle_tracks(yt_url, Path(td))
            self.assertEqual([s["text"] for s in res2["soft_subtitles_en"]], ["English subtitle test"])
            self.assertEqual(res2["soft_subtitles_en"][0]["origin"], "auto_orig")
            self.assertEqual(res2["soft_subtitles_en"][0]["source"], "soft_ai")
            self.assertEqual(res2["soft_subtitles"][0]["origin"], "auto_orig")
            self.assertEqual(state["download_calls"], [["zh-Hans"], ["en-orig"]])

    def test_alpha8_zh_first_priority_chain_and_no_mixed_fill(self):
        mk = self._alpha8_sub
        local_cn = mk("本地中文字幕", "local_upload")
        manual_cn = mk("平台人工中文字幕", "manual")
        auto_cn = mk("平台机翻中文字幕", "auto_trans")
        hard_cn = {"start_sec": 1.0, "end_sec": 2.0, "text": "中文画面字幕", "source": "ocr_hard"}
        vlm_cn = dict(hard_cn, source="vlm_vision")
        asr_cn = {"start_sec": 0.0, "end_sec": 1.0, "text": "中文在线听写", "source": "asr_pool"}
        en_manual = mk("English manual subtitle", "manual", lang="en")
        en_auto = mk("English auto subtitle", "auto_orig", lang="en")
        en_asr = {"start_sec": 0.0, "end_sec": 1.0, "text": "English ASR subtitle", "source": "asr_pool"}
        # (1) 本地上传中文优先于人工中文/中文画面/中文听写
        subs, label = video.merge_authoritative_subtitles([local_cn], [hard_cn], asr_subs=[asr_cn], soft_en_dicts=[en_manual])
        self.assertEqual(subs, [local_cn])
        self.assertEqual(label, "官方/外挂软字幕")
        # (2) 真人工中文优先于中文画面/中文听写
        subs, label = video.merge_authoritative_subtitles([manual_cn], [hard_cn], asr_subs=[asr_cn], soft_en_dicts=[en_manual])
        self.assertEqual(subs, [manual_cn])
        self.assertEqual(label, "官方人工软字幕")
        # (3) 中文画面字幕严格排在中文听写与非中文人工轨之前，且不被英文自动轨补缺混排
        subs, label = video.merge_authoritative_subtitles([en_manual], [hard_cn], asr_subs=[asr_cn], soft_en_dicts=[en_auto])
        self.assertEqual(subs, [hard_cn])
        self.assertEqual(label, "净化底部硬字幕 OCR")
        subs, label = video.merge_authoritative_subtitles([en_manual], [vlm_cn], asr_subs=[asr_cn])
        self.assertEqual(subs, [vlm_cn])
        self.assertEqual(label, "视觉 API 提取硬字幕")
        # (4) 中文听写排在中文自动/机翻与非中文轨之前
        subs, label = video.merge_authoritative_subtitles([en_manual], [], asr_subs=[asr_cn], soft_en_dicts=[auto_cn])
        self.assertEqual(subs, [asr_cn])
        self.assertEqual(label, "在线免费 ASR 轮换池")
        # (5) 中文自动/机翻排在非中文人工轨之前
        subs, label = video.merge_authoritative_subtitles([en_manual], [], asr_subs=[], soft_en_dicts=[auto_cn])
        self.assertEqual(subs, [auto_cn])
        self.assertEqual(label, "平台 AI 软字幕")
        # (6) 全非中文沿用旧顺序与旧标签；英文听写不得插到中文画面前面
        subs, label = video.merge_authoritative_subtitles([en_manual], [], asr_subs=[en_asr], soft_en_dicts=[en_auto])
        self.assertEqual(subs, [en_manual])
        self.assertEqual(label, "官方人工软字幕")
        subs, label = video.merge_authoritative_subtitles([en_manual], [hard_cn], asr_subs=[en_asr])
        self.assertEqual(subs, [hard_cn])
        self.assertEqual(label, "净化底部硬字幕 OCR")

    def test_alpha8_original_en_four_scenarios(self):
        mk = self._alpha8_sub
        en_manual = mk("English manual", "manual", lang="en")
        en_orig_auto = mk("English original auto", "auto_orig", lang="en-orig")
        en_mt = mk("English machine translation", "auto_trans", lang="en-zh")
        en_asr = {"start_sec": 0.0, "end_sec": 1.0, "text": "English ASR result", "source": "asr_pool"}
        zh_manual = mk("中文字幕", "manual", lang="zh-Hans")
        zh_asr = {"start_sec": 0.0, "end_sec": 1.0, "text": "中文听写结果", "source": "asr_pool"}
        local_en = mk("Local English subtitle", "local_upload", lang="")
        kwargs = {"subtitle_lang_pref": "original_en"}
        # 本地英文字幕优先于原版人工英文
        subs, label = video.merge_authoritative_subtitles([local_en], [], asr_subs=[en_asr], soft_en_dicts=[en_manual], audio_is_en=True, **kwargs)
        self.assertEqual(subs, [local_en])
        self.assertEqual(label, "官方/外挂软字幕")
        # audio_is_en True：人工英文 > 英文听写/原语自动 > 英文机翻
        subs, label = video.merge_authoritative_subtitles([zh_manual], [], asr_subs=[en_asr], soft_en_dicts=[en_manual], audio_is_en=True, **kwargs)
        self.assertEqual(subs, [en_manual])
        self.assertEqual(label, "官方人工软字幕")
        subs, label = video.merge_authoritative_subtitles([en_orig_auto], [], asr_subs=[en_asr], soft_en_dicts=[], audio_is_en=True, **kwargs)
        self.assertEqual(subs, [en_asr])
        self.assertEqual(label, "在线免费 ASR 轮换池")
        subs, label = video.merge_authoritative_subtitles([en_orig_auto], [], asr_subs=[], soft_en_dicts=[en_mt], audio_is_en=True, **kwargs)
        self.assertEqual(subs, [en_orig_auto])
        self.assertEqual(label, "平台 AI 软字幕")
        subs, label = video.merge_authoritative_subtitles([zh_manual], [], asr_subs=[zh_asr], soft_en_dicts=[en_mt], audio_is_en=True, **kwargs)
        self.assertEqual(subs, [en_mt])
        self.assertEqual(label, "平台 AI 软字幕")
        # audio_is_en False：跳过听写，人工英文 > 英文机翻（含 ai-en 归入 auto_trans）
        subs, label = video.merge_authoritative_subtitles([zh_manual], [], asr_subs=[en_asr], soft_en_dicts=[en_mt], audio_is_en=False, **kwargs)
        self.assertEqual(subs, [en_mt])
        self.assertEqual(label, "平台 AI 软字幕")
        subs, label = video.merge_authoritative_subtitles([en_manual], [], asr_subs=[en_asr], soft_en_dicts=[en_mt], audio_is_en=False, **kwargs)
        self.assertEqual(subs, [en_manual])
        self.assertEqual(label, "官方人工软字幕")
        subs, label = video.merge_authoritative_subtitles([en_orig_auto], [], asr_subs=[en_asr], soft_en_dicts=[], audio_is_en=False, **kwargs)
        self.assertEqual(subs, [])
        self.assertEqual(label, "暂无字幕")
        # audio_is_en None：不丢弃 ai-en（auto_orig），人工英文 > 英文听写 > 英文自动 > 英文机翻
        subs, label = video.merge_authoritative_subtitles([en_orig_auto], [], asr_subs=[], soft_en_dicts=[en_mt], audio_is_en=None, **kwargs)
        self.assertEqual(subs, [en_orig_auto])
        self.assertEqual(label, "平台 AI 软字幕")
        subs, label = video.merge_authoritative_subtitles([en_orig_auto], [], asr_subs=[en_asr], soft_en_dicts=[], audio_is_en=None, **kwargs)
        self.assertEqual(subs, [en_asr])
        self.assertEqual(label, "在线免费 ASR 轮换池")
        subs, label = video.merge_authoritative_subtitles([en_manual], [], asr_subs=[en_asr], soft_en_dicts=[en_orig_auto], audio_is_en=None, **kwargs)
        self.assertEqual(subs, [en_manual])
        self.assertEqual(label, "官方人工软字幕")
        # 全部英文缺失且存在中文：不静默替换中文
        subs, label = video.merge_authoritative_subtitles([zh_manual], [], asr_subs=[zh_asr], soft_en_dicts=[], audio_is_en=True, **kwargs)
        self.assertEqual(subs, [])
        self.assertEqual(label, "暂无字幕")

    def test_alpha8_source_code_mapping_keeps_legacy_labels(self):
        cases = {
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
        for label, code in cases.items():
            self.assertEqual(video.resolve_subtitle_source_code(label), code)
        self.assertEqual(video.resolve_subtitle_source_code("官方人工软字幕", [{"origin": "local_upload", "source": "soft_official", "text": "中文"}]), "soft_external")
        self.assertEqual(video.resolve_subtitle_source_code("官方人工软字幕", [{"origin": "auto_orig", "source": "soft_ai", "text": "x"}]), "platform_ai")
        self.assertEqual(video.resolve_subtitle_source_code("平台 AI 软字幕", [{"origin": "auto_trans", "source": "soft_ai", "text": "x"}]), "platform_ai")
        result = video.merge_authoritative_subtitles([], [])
        self.assertIsInstance(result, tuple)
        self.assertEqual(len(result), 2)
        self.assertEqual(result, ([], "暂无字幕"))
        manual_cn = {"start_sec": 0.0, "end_sec": 1.0, "text": "中文人工字幕", "source": "soft_official", "origin": "manual"}
        self.assertEqual(video.merge_authoritative_subtitles([manual_cn], [], soft_is_ai=False)[1], "官方人工软字幕")

    def test_alpha8_local_upload_chinese_skips_asr_and_keeps_origin(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            sub = root / "local.srt"
            sub.write_text("1\n00:00:00,000 --> 00:00:01,000\n本地导入的中文字幕\n", encoding="utf-8")
            kfs = [video.KeyframeItem(1, 0.5, "0:00", "frame.jpg", 0.1, 100.0, screen_text="画面文字", subtitle_text="")]
            class FakePool:
                def available_nodes(self, capability=None):
                    return [{}] if capability == "asr" else []
            with patch.object(video, "extract_keyframes", return_value=kfs), \
                    patch("hatldw.asr_router.transcribe_with_pool", side_effect=AssertionError("local upload must skip ASR")):
                res = video.run_pipeline(root / "input.mp4", root / "out", sub, ocr_enabled=False, vlm_source="off",
                                         pool_client=FakePool(), asr_enabled=True, min_blur=0.0,
                                         subtitle_local_upload=True)
            self.assertEqual(res["soft_subtitles"][0]["origin"], "local_upload")
            self.assertEqual(res["soft_subtitles"][0]["source"], "soft_official")
            self.assertEqual(res["raw_subtitles"][0]["text"], "本地导入的中文字幕")
            self.assertEqual(res["primary_subtitle_source"], "官方/外挂软字幕")
            self.assertEqual(res["primary_subtitle_source_code"], "soft_external")
            self.assertEqual(res["soft_meta"]["subtitle_lang_pref"], "zh_first")
            self.assertEqual(res["asr"]["status"], "skipped")
            self.assertEqual(res["soft_subtitles_en"], [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
