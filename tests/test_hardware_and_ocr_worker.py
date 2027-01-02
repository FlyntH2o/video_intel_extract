"""检查点 1：硬件探测、五档推荐、DOM 扫描反例、受保护目录与打包安全测试。"""
from __future__ import annotations

import ast
import ctypes
import http.client
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest.mock import patch

from hatldw import api_pool as pool
from hatldw import hardware_profile as hardware
from hatldw import server
from hatldw import video_intel_extract as video

ROOT = Path(__file__).resolve().parent.parent
FAKE_PROTECTED = "fake-protected-dir-alpha7"


# verify-release: fake-data
def fake_dom_injection_counterexamples():
    el = type("FakeElement", (), {"innerHTML": "", "outerHTML": ""})()
    el.innerHTML += "<b>dot inner</b>"
    el.outerHTML += "<i>dot outer</i>"
    el['innerHTML'] = "<b>bracket inner single</b>"
    el["innerHTML"] += "<b>bracket inner double</b>"
    el['outerHTML'] += "<i>bracket outer single</i>"
    el["outerHTML"] = "<i>bracket outer double</i>"
    el.insertAdjacentHTML("beforeend", "<span>x</span>")
    document = type("FakeDocument", (), {"write": lambda self, value: None})()
    document.write("<span>x</span>")
    return (el.innerHTML == "<b>dot inner</b>", el.outerHTML == "<i>dot outer</i>")


def _load_verify():
    spec = importlib.util.spec_from_file_location("hatldw_verify_release_test", ROOT / "scripts" / "verify_release.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class HardwareTierTests(unittest.TestCase):
    def test_tier_boundaries_focused_and_game_coexist(self):
        focus = [(3.49, 0), (3.5, 1), (7.49, 1), (7.5, 2), (10.49, 2), (10.5, 3),
                 (14.49, 3), (14.5, 4), (24.0, 4)]
        for gib, expected in focus:
            rec = hardware.build_recommendation(gib, is_discrete=True, game_coexist=False,
                                                adapter_name="Generic Discrete GPU")
            self.assertEqual(rec["tier"], expected, (gib, "focused"))
            self.assertEqual(rec["local_vision_allowed"], expected >= 2, gib)
        for gib, _ in focus:
            expected = 0 if gib < 3.5 else 1
            rec = hardware.build_recommendation(gib, is_discrete=True, game_coexist=True,
                                                adapter_name="Generic Discrete GPU")
            self.assertEqual(rec["tier"], expected, (gib, "game"))
            self.assertFalse(rec["local_vision_allowed"], gib)
            self.assertIsNone(rec["recommended"], gib)

    def test_integrated_or_unconfirmed_large_vram_is_tier_zero(self):
        intel = {"name": "Intel(R) Graphics", "vendor_id": 0x8086, "device_id": 0x7D67,
                 "vram_bytes": 16 * hardware.GIB, "vram_gib": 16.0, "luid": 200, "flags": 0,
                 "high_performance_index": 1, "adapter_number": 1, "source": "dxgi_factory6"}
        intel_ort = {"ep_name": "DmlExecutionProvider", "discrete": False, "luid": 200,
                     "description": "Intel(R) Graphics", "high_performance_index": 1, "adapter_number": 1}
        with patch.object(hardware, "probe_dxgi_adapters", return_value=[intel]), \
             patch.object(hardware, "probe_registry_adapters", return_value=[]), \
             patch.object(hardware, "probe_ort_dml_devices", return_value=[intel_ort]):
            report = hardware.detect_hardware_profile()
        self.assertEqual(report["tier"], 0)
        self.assertEqual(report["verification"]["status"], "integrated")
        self.assertFalse(report["is_discrete"])
        self.assertTrue(report["is_integrated"])
        self.assertFalse(report["recommendation"]["local_vision_allowed"])
        self.assertEqual(report["recommendation"]["vision_source"], "cloud_free_pool")
        self.assertIsNone(report["recommendation"]["recommended"])
        with patch.object(hardware, "probe_dxgi_adapters", return_value=[intel]), \
             patch.object(hardware, "probe_registry_adapters", return_value=[]), \
             patch.object(hardware, "probe_ort_dml_devices", return_value=[]):
            unconfirmed = hardware.detect_hardware_profile()
        self.assertEqual(unconfirmed["tier"], 0)
        self.assertEqual(unconfirmed["verification"]["status"], "unconfirmed")
        self.assertFalse(unconfirmed["recommendation"]["local_vision_allowed"])

    def test_cross_verification_and_directml_device_id_separation(self):
        nvidia = {"name": "Test Discrete GPU", "vendor_id": 0x10DE, "device_id": 0x1234,
                  "vram_bytes": 12 * hardware.GIB, "vram_gib": 12.0, "luid": 111, "flags": 0,
                  "high_performance_index": 0, "adapter_number": 0, "source": "dxgi_factory6"}
        ort = {"ep_name": "DmlExecutionProvider", "discrete": True, "luid": 111,
               "description": "Test Discrete GPU", "high_performance_index": 0, "adapter_number": 0}
        with patch.object(hardware, "probe_dxgi_adapters", return_value=[nvidia]), \
             patch.object(hardware, "probe_registry_adapters", return_value=[]), \
             patch.object(hardware, "probe_ort_dml_devices", return_value=[ort]):
            report = hardware.detect_hardware_profile()
        self.assertEqual(report["tier"], 3)
        self.assertEqual(report["verification"]["confirmed_by"], "onnxruntime:Discrete=1")
        mismatched = dict(ort, luid=999)
        with patch.object(hardware, "probe_dxgi_adapters", return_value=[nvidia]), \
             patch.object(hardware, "probe_registry_adapters", return_value=[]), \
             patch.object(hardware, "probe_ort_dml_devices", return_value=[mismatched]):
            rejected = hardware.detect_hardware_profile()
        self.assertEqual(rejected["tier"], 0)
        self.assertEqual(rejected["verification"]["status"], "unconfirmed")
        with patch.object(hardware, "probe_dxgi_adapters", return_value=[nvidia]), \
             patch.object(hardware, "probe_registry_adapters", return_value=[]), \
             patch.object(hardware, "probe_ort_dml_devices", return_value=[]):
            manual = hardware.detect_hardware_profile(manual_discrete=True)
        self.assertEqual(manual["tier"], 3)
        self.assertEqual(manual["verification"]["confirmed_by"], "manual")
        fake_ep = types.SimpleNamespace(
            ep_name="DmlExecutionProvider", ep_options={"device_id": "0"},
            device=types.SimpleNamespace(metadata={"Discrete": "1", "LUID": "111", "Description": "Test Discrete GPU",
                                                  "DxgiHighPerformanceIndex": "0", "DxgiAdapterNumber": "0"}))
        fake_ort = types.SimpleNamespace(get_ep_devices=lambda: [fake_ep])
        with patch.dict(sys.modules, {"onnxruntime": fake_ort}):
            devices = hardware.probe_ort_dml_devices()
        self.assertEqual(len(devices), 1)
        self.assertTrue(devices[0]["discrete"])
        self.assertEqual(devices[0]["luid"], 111)
        self.assertNotIn("device_id", devices[0])
        self.assertNotIn("ep_options", devices[0])

    def test_gtx16_pascal_and_paddle_conservatism(self):
        gtx16 = hardware.build_recommendation(6.0, is_discrete=True, adapter_name="NVIDIA GeForce GTX 1660 SUPER",
                                              vendor_id=0x10DE)
        self.assertEqual(gtx16["tier"], 1)
        self.assertFalse(gtx16["local_vision_allowed"])
        self.assertTrue(any("BF16" in note and "FP16" in note for note in gtx16["notes"]))
        self.assertFalse(gtx16["paddleocr_vl_allowed"])
        pascal = hardware.build_recommendation(8.0, is_discrete=True, adapter_name="NVIDIA GeForce GTX 1080",
                                               vendor_id=0x10DE)
        self.assertEqual(pascal["tier"], 2)
        self.assertEqual((pascal["recommended"]["model"], pascal["recommended"]["quant"]), ("Qwen3.5-4B", "Q4_K_M"))
        self.assertTrue(any("CUDA 12" in note and "Vulkan" in note for note in pascal["notes"]))
        self.assertTrue(any("PaddleOCR-VL-1.8" in note and "Pascal" in note for note in pascal["notes"]))
        self.assertFalse(pascal["paddleocr_vl_allowed"])
        self.assertFalse(pascal["paddleocr_vl_recommended"])
        explicit_pascal = hardware.build_recommendation(8.0, is_discrete=True,
                                                         adapter_name="NVIDIA GeForce GTX 1080",
                                                         vendor_id=0x10DE, compute_capability=(6, 1))
        self.assertFalse(explicit_pascal["paddleocr_vl_allowed"])
        self.assertNotIn("PaddleOCR-VL-1.8", json.dumps(pascal["recommended"], ensure_ascii=False))
        mid = hardware.build_recommendation(12.0, is_discrete=True, adapter_name="NVIDIA GeForce RTX 3060",
                                            vendor_id=0x10DE)
        self.assertEqual(mid["tier"], 3)
        self.assertEqual((mid["recommended"]["model"], mid["recommended"]["quant"]), ("Qwen3.5-9B", "Q4_K_M"))
        self.assertTrue(any("b9493" in alt["note"] and "Unsloth" in alt["note"] for alt in mid["alternatives"]))
        self.assertTrue(any("计算能力未知" in note and "PaddleOCR-VL-1.8" in note for note in mid["notes"]))
        self.assertFalse(mid["paddleocr_vl_allowed"])
        self.assertFalse(mid["paddleocr_vl_recommended"])
        big = hardware.build_recommendation(16.0, is_discrete=True, adapter_name="NVIDIA GeForce RTX 4090",
                                            vendor_id=0x10DE)
        self.assertEqual(big["tier"], 4)
        self.assertEqual((big["recommended"]["model"], big["recommended"]["quant"]), ("Qwen3.5-9B", "Q6_K"))
        self.assertTrue(any(alt["model"] == "Gemma 4 12B" for alt in big["alternatives"]))


class _FakeRegistryKey:
    def __init__(self, name):
        self.name = name


class _FakeWinreg:
    HKEY_LOCAL_MACHINE = _FakeRegistryKey("HKLM")
    KEY_READ = 1

    def __init__(self, values, subkeys):
        self._class_key = _FakeRegistryKey("class")
        self._values = values
        self._subkeys = subkeys
        self.opened = []

    def OpenKey(self, key, name, reserved=0, access=0):
        if key is self.HKEY_LOCAL_MACHINE:
            return self._class_key
        if key is self._class_key:
            self.opened.append(name)
            if name in self._values:
                return _FakeRegistryKey(name)
        raise FileNotFoundError(name)

    def EnumKey(self, key, index):
        if key is self._class_key and index < len(self._subkeys):
            return self._subkeys[index]
        raise OSError("no more registry values")

    def QueryValueEx(self, key, name):
        values = self._values.get(key.name, {})
        if name not in values:
            raise FileNotFoundError(name)
        return values[name]

    def CloseKey(self, key):
        return None


class RegistryFallbackTests(unittest.TestCase):
    def _fake_registry(self):
        qword = "HardwareInformation.qwMemorySize"
        values = {
            "0000": {qword: (12 * hardware.GIB, 11), "DriverDesc": ("NVIDIA GeForce RTX 5070 Ti Laptop GPU", 1),
                     "ProviderName": ("NVIDIA", 1), "MatchingDeviceId": (r"PCI\VEN_10DE&DEV_2C02", 1)},
            "0001": {qword: ((4 * hardware.GIB).to_bytes(8, "little"), 3), "DriverDesc": ("Intel(R) Graphics", 1),
                     "ProviderName": ("Intel", 1), "MatchingDeviceId": (r"PCI\VEN_8086&DEV_7D67", 1)},
            "0002": {qword: (16 * hardware.GIB, 11), "DriverDesc": ("Microsoft Basic Render Driver", 1),
                     "ProviderName": ("Microsoft", 1), "MatchingDeviceId": (r"ROOT\BASICRENDER", 1)},
            "0003": {qword: ((8 * hardware.GIB).to_bytes(8, "little"), 3), "DriverDesc": ("VMware Virtual SVGA", 1),
                     "ProviderName": ("VMware", 1), "MatchingDeviceId": (r"PCI\VEN_15AD&DEV_0405", 1)},
            "Properties": {qword: (32 * hardware.GIB, 11)},
            "00001": {qword: (32 * hardware.GIB, 11)},
        }
        return _FakeWinreg(values, ["0000", "0001", "0002", "0003", "Properties", "00001", "abcd"])

    def test_qwmemory_decoding_and_registry_filtering(self):
        self.assertEqual(hardware._decode_qw_memory_size(11, 5 * hardware.GIB), 5 * hardware.GIB)
        self.assertEqual(hardware._decode_qw_memory_size(3, (5 * hardware.GIB).to_bytes(8, "little")),
                         5 * hardware.GIB)
        self.assertEqual(hardware._decode_qw_memory_size(3, (0xF0000000).to_bytes(4, "little")), 0xF0000000)
        self.assertIsNone(hardware._decode_qw_memory_size(3, b"\x00" * 16))
        self.assertIsNone(hardware._decode_qw_memory_size(3, b"\x00" * 3))
        self.assertIsNone(hardware._decode_qw_memory_size(11, b"\x00" * 8))
        self.assertIsNone(hardware._decode_qw_memory_size(11, -1))
        reg = self._fake_registry()
        adapters = hardware.probe_registry_adapters(reg)
        self.assertEqual([item["subkey"] for item in adapters], ["0000", "0001"])
        self.assertEqual([item["vram_bytes"] for item in adapters], [12 * hardware.GIB, 4 * hardware.GIB])
        self.assertNotIn("Properties", reg.opened)
        self.assertNotIn("00001", reg.opened)
        self.assertNotIn("abcd", reg.opened)

    def test_error_126_falls_back_and_still_requires_ort_discrete(self):
        reg_adapter = {"name": "NVIDIA GeForce RTX 5070 Ti Laptop GPU", "vendor_id": 0x10DE, "device_id": 0x2C02,
                       "vram_bytes": 12 * hardware.GIB, "vram_gib": 12.0, "luid": None, "flags": 0,
                       "high_performance_index": None, "adapter_number": None, "source": "registry"}
        ort = {"ep_name": "DmlExecutionProvider", "discrete": True, "luid": None,
               "description": reg_adapter["name"], "high_performance_index": None, "adapter_number": None}
        with patch.object(hardware, "probe_dxgi_adapters", side_effect=OSError(126, "dxgi.dll missing")), \
             patch.object(hardware, "probe_registry_adapters", return_value=[reg_adapter]), \
             patch.object(hardware, "probe_ort_dml_devices", return_value=[ort]):
            report = hardware.detect_hardware_profile()
        self.assertEqual(report["source"], "registry_fallback")
        self.assertIn("126", report["error"] or "")
        self.assertEqual(report["tier"], 3)
        self.assertEqual(report["verification"]["status"], "discrete")
        self.assertTrue(any("注册表" in note for note in report["recommendation"]["notes"]))

    def test_real_dxgi_probe_smoke_for_rtx_5070_ti(self):
        if os.name != "nt":
            with self.assertRaises(OSError):
                hardware.probe_dxgi_adapters()
            return
        adapters = hardware.probe_dxgi_adapters()
        self.assertTrue(adapters)
        self.assertEqual(ctypes.sizeof(hardware.DXGI_ADAPTER_DESC1), 312)
        for item in adapters:
            self.assertGreater(item["vram_bytes"], 0)
            self.assertIsInstance(item["luid"], int)
        rtx = [item for item in adapters if "RTX 5070 TI" in item["name"].upper()]
        if rtx:
            with patch.object(hardware, "probe_dxgi_adapters", return_value=[rtx[0]]):
                report = hardware.detect_hardware_profile()
            self.assertEqual(report["adapter"]["name"], rtx[0]["name"])
            self.assertEqual(report["adapter_luid"], rtx[0]["luid"])
            self.assertTrue(report["is_discrete"])
            self.assertEqual(report["verification"]["confirmed_by"], "onnxruntime:Discrete=1")
            expected = hardware.recommend_tier(rtx[0]["vram_bytes"] / hardware.GIB, is_discrete=True)
            self.assertEqual(report["tier"], expected)
            if "LAPTOP" in rtx[0]["name"].upper():
                self.assertEqual(report["tier"], 3)


class BlockedPathSecurityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.http = server.HaTldwHTTPServer(("127.0.0.1", 0), server.VideoIntelHandler)
        cls.http.gate = server.AccessGate()
        cls.thread = threading.Thread(target=cls.http.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.http.shutdown()
        cls.http.server_close()
        cls.thread.join(timeout=5)

    def _post(self, body):
        conn = http.client.HTTPConnection(*self.http.server_address, timeout=5)
        try:
            conn.request("POST", "/api/extract", json.dumps(body).encode("utf-8"), {"Content-Type": "application/json"})
            response = conn.getresponse()
            return response.status, response.read()
        finally:
            conn.close()

    def test_loader_is_fail_closed_and_import_refuses_broken_local_file(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            self.assertEqual(server.load_blocked_paths(tmp / "missing.json"), set())
            valid = tmp / "valid.json"
            valid.write_text(json.dumps([FAKE_PROTECTED]), encoding="utf-8")
            self.assertEqual(server.load_blocked_paths(valid), {FAKE_PROTECTED})
            broken = tmp / "broken.json"
            broken.write_text("{not-json", encoding="utf-8")
            with self.assertRaises(RuntimeError):
                server.load_blocked_paths(broken)
            for payload in ('{"paths": []}', '["ok", ""]', "[123]"):
                invalid = tmp / "invalid.json"
                invalid.write_text(payload, encoding="utf-8")
                with self.assertRaises(RuntimeError):
                    server.load_blocked_paths(invalid)
            data_dir = tmp / "broken_data"
            data_dir.mkdir()
            (data_dir / "blocked_paths.local.json").write_text("{broken", encoding="utf-8")
            env = os.environ.copy()
            env["HATLDW_DATA_DIR"] = str(data_dir)
            env["PYTHONUTF8"] = "1"
            proc = subprocess.run([sys.executable, "-c", "import hatldw.server"], cwd=ROOT, env=env,
                                  capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn("受保护目录", proc.stderr)

    def test_cookies_video_subtitle_entrypoints_return_403_for_fake_protected_dir(self):
        fake_root = Path(tempfile.gettempdir()) / FAKE_PROTECTED
        with patch.object(server, "BLOCKED_PATH_PARTS", set(server.BLOCKED_PATH_PARTS) | {FAKE_PROTECTED}), \
             patch.object(server, "YTDLP_AVAILABLE", True), \
             patch.object(server, "_enqueue_job", side_effect=AssertionError("blocked path must not enqueue")):
            status, _ = self._post({"video_url": "https://www.bilibili.com/video/BV1JE411F741",
                                     "cookies_file": str(fake_root / "cookies.txt")})
            self.assertEqual(status, 403, "cookies_file")
            status, _ = self._post({"video_path": str(fake_root / "clip.mp4")})
            self.assertEqual(status, 403, "video_path")
            with tempfile.TemporaryDirectory() as td:
                valid_video = Path(td) / "allowed.mp4"
                valid_video.write_bytes(b"0")
                status, _ = self._post({"video_path": str(valid_video),
                                         "subtitle_path": str(fake_root / "subs.srt")})
                self.assertEqual(status, 403, "subtitle_path")


    def test_blocked_path_entrypoints_use_natural_language_403_message(self):
        expected = "这个位置是受保护文件夹，不能读写"
        fake_root = Path(tempfile.gettempdir()) / FAKE_PROTECTED
        def check(raw):
            text = raw.decode("utf-8")
            self.assertEqual(json.loads(text)["error"], expected)
            self.assertNotIn("受保护目录红线", text)
            self.assertNotIn("红线", text)
        with patch.object(server, "BLOCKED_PATH_PARTS", set(server.BLOCKED_PATH_PARTS) | {FAKE_PROTECTED}), \
             patch.object(server, "YTDLP_AVAILABLE", True), \
             patch.object(server, "_enqueue_job", side_effect=AssertionError("blocked path must not enqueue")):
            status, raw = self._post({"video_url": "https://www.bilibili.com/video/BV1JE411F741",
                                      "cookies_file": str(fake_root / "cookies.txt")})
            self.assertEqual(status, 403, "cookies_file")
            check(raw)
            status, raw = self._post({"video_path": str(fake_root / "clip.mp4")})
            self.assertEqual(status, 403, "video_path")
            check(raw)
            with tempfile.TemporaryDirectory() as td:
                valid_video = Path(td) / "allowed.mp4"
                valid_video.write_bytes(b"0")
                status, raw = self._post({"video_path": str(valid_video),
                                          "subtitle_path": str(fake_root / "subs.srt")})
                self.assertEqual(status, 403, "subtitle_path")
                check(raw)

    def test_main_logs_gentle_missing_blocked_paths_notice(self):
        expected = "未设置本机自定义受保护文件夹，内置保护照常生效。需要时可创建 blocked_paths.local.json。"
        class FakeServer:
            request_queue_size = 128
            allow_reuse_address = True
            daemon_threads = True
            def __init__(self, addr, handler):
                self.server_address = ("127.0.0.1", 0)
                self.closed = False
            def serve_forever(self):
                pass
            def server_close(self):
                self.closed = True
        with tempfile.TemporaryDirectory() as td:
            with patch.object(server, "BLOCKED_PATHS_FILE", Path(td) / "missing.json"), \
                 patch.object(server, "RUNS_DIR", Path(td) / "runs"), \
                 patch.object(server, "INGEST_DIR", Path(td) / "ingest"), \
                 patch.object(server, "HaTldwHTTPServer", FakeServer), \
                 patch.object(server, "default_ocr_device", return_value="cpu"), \
                 patch.object(server, "_cleanup_stale_preserved", return_value=0), \
                 patch.object(sys, "argv", ["server.py", "--host", "127.0.0.1", "--port", "0"]):
                with self.assertLogs("video_intel_extract.server", level="INFO") as captured:
                    server.main()
        record = next(r for r in captured.records if r.getMessage() == expected)
        self.assertEqual(record.levelname, "INFO")


class VerifyHardeningTests(unittest.TestCase):
    def test_dom_counterexamples_are_detected_and_verifier_does_not_hit_itself(self):
        verify = _load_verify()
        source = Path(__file__).read_text(encoding="utf-8")
        tree = ast.parse(source)
        node = next(item for item in tree.body if isinstance(item, ast.FunctionDef)
                    and item.name == "fake_dom_injection_counterexamples")
        block = source.splitlines()[node.lineno - 1:node.end_lineno]
        matched, negative = 0, 0
        for line in block:
            if '= type("FakeElement"' in line:
                continue
            if "innerHTML" not in line and "outerHTML" not in line and "insertAdjacentHTML" not in line and "document.write" not in line:
                continue
            if "==" in line:
                self.assertIsNone(verify.DOM_SINK_RE.search(line), line)
                negative += 1
            else:
                self.assertIsNotNone(verify.DOM_SINK_RE.search(line), line)
                matched += 1
        self.assertGreaterEqual(matched, 8)
        self.assertGreaterEqual(negative, 1)
        verifier_source = (ROOT / "scripts" / "verify_release.py").read_text(encoding="utf-8")
        self.assertEqual([line for line in verifier_source.splitlines() if verify.DOM_SINK_RE.search(line)], [])

    def test_workspace_import_ownership(self):
        verify = _load_verify()
        verify.assert_workspace_import_ownership()




FAKE_OCR_WORKER_SCRIPT = r'''import json, os, sys, time
PREFIX = "@@HATLDW_OCR@@"
def emit(obj):
    sys.stdout.write(PREFIX + json.dumps(obj, ensure_ascii=True, separators=(",", ":")) + "\n")
    sys.stdout.flush()
mode = sys.argv[1]
with open(sys.argv[2], encoding="utf-8") as fh:
    job = json.load(fh)
frames = job["frames"]
emit({"type": "hello", "pid": os.getpid(), "device": "Fake DirectML GPU"})
if mode == "crash":
    emit({"type": "error", "seq": 0, "message": "fake gpu crash"})
    raise SystemExit(2)
if mode in ("timeout", "cancel"):
    time.sleep(60)
    raise SystemExit(0)
if mode == "unicode":
    emit({"type": "frame", "seq": 0, "entries": [[[[0, 0], [4, 0], [4, 4], [0, 4]], "中✓😀", 1.0]],
          "h_orig": 100, "h_cur": 50, "w_cur": 50})
    raise SystemExit(0)
if mode == "big":
    for seq in range(len(frames)):
        emit({"type": "frame", "seq": seq, "entries": [], "h_orig": 32, "h_cur": 32, "w_cur": 32})
    raise SystemExit(0)
raise SystemExit(3)
'''


def _windows_pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        kernel32.GetExitCodeProcess.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel32.OpenProcess(0x1000, False, int(pid))
        if not handle:
            return False
        try:
            code = wintypes.DWORD()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return False
            return int(code.value) == 259
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


class OcrWorkerProcessTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.script = Path(self._tmp.name) / "fake_worker.py"
        self.script.write_text(FAKE_OCR_WORKER_SCRIPT, encoding="utf-8")

    def tearDown(self):
        self._tmp.cleanup()

    def _command(self, job_path, mode):
        base_executable = str(getattr(sys, "_base_executable", "") or sys.executable)
        return [base_executable, str(self.script), mode, str(job_path)]

    def _cpu_engine(self, *args, **kwargs):
        def engine(img, use_cls):
            return [([[0, 0], [4, 0], [4, 4], [0, 4]], "cpu-fallback", 1.0)]
        return engine

    def _items(self, count):
        return [video.KeyframeItem(i + 1, float(i), str(i), "missing.jpg", 1.0, 1.0) for i in range(count)]

    def test_worker_command_real_pid_source_and_frozen_forms(self):
        with patch.object(video.sys, "frozen", False, create=True), \
                patch.object(video.sys, "executable", r"C:\venv\Scripts\python.exe"), \
                patch.object(video.sys, "_base_executable", r"C:\Base\python.exe", create=True):
            self.assertEqual(video._worker_command(Path("job.json")),
                             [r"C:\Base\python.exe", "-m", "hatldw.ocr_worker", "job.json"])
            self.assertEqual(video._worker_env().get("__PYVENV_LAUNCHER__"), r"C:\venv\Scripts\python.exe")
        with patch.object(video.sys, "frozen", True, create=True), \
                patch.object(video.sys, "executable", r"C:\app\HaTLDW.exe"):
            self.assertEqual(video._worker_command(Path("job.json")),
                             [r"C:\app\HaTLDW.exe", "--ocr-worker-job", "job.json"])

    def test_default_ocr_device_never_builds_session_in_main_process(self):
        with patch.object(video, "_gpu_provider", return_value=("DirectML", {"device_id": "0"})), \
                patch.object(video, "_gpu_engine", side_effect=AssertionError("main process GPU session")):
            self.assertEqual(video.default_ocr_device(), "DirectML GPU")

    def test_fake_worker_crash_falls_back_cpu_and_reports_pid(self):
        events = []
        items = self._items(2)
        with patch.object(video, "_gpu_provider", return_value=("DirectML", {"device_id": "0"})), \
                patch.object(video, "_worker_command", side_effect=lambda p: self._command(p, "crash")), \
                patch.object(video, "_create_rapidocr_engine", side_effect=self._cpu_engine), \
                patch.object(video, "load_image_for_ocr", return_value=video.np.zeros((8, 8, 3), dtype="uint8")):
            out = video.run_local_ocr(items, ocr_device="gpu", corner_pixel_mask=False, progress_cb=events.append)
        self.assertEqual([x.ocr_text for x in out], ["cpu-fallback", "cpu-fallback"])
        messages = " | ".join(str(e.get("message", "")) for e in events)
        self.assertIn("已从第 1 帧平滑回退至 CPU", messages)
        pid = next(int(e["ocr_worker_pid"]) for e in events if e.get("ocr_worker_pid"))
        self.assertFalse(_windows_pid_alive(pid))

    def test_fake_worker_timeout_falls_back_cpu(self):
        events = []
        items = self._items(1)
        with patch.object(video, "OCR_WORKER_FRAME_TIMEOUT_SEC", 0.35), \
                patch.object(video, "_gpu_provider", return_value=("DirectML", {"device_id": "0"})), \
                patch.object(video, "_worker_command", side_effect=lambda p: self._command(p, "timeout")), \
                patch.object(video, "_create_rapidocr_engine", side_effect=self._cpu_engine), \
                patch.object(video, "load_image_for_ocr", return_value=video.np.zeros((8, 8, 3), dtype="uint8")):
            started = time.monotonic()
            out = video.run_local_ocr(items, ocr_device="gpu", corner_pixel_mask=False, progress_cb=events.append)
            elapsed = time.monotonic() - started
        self.assertEqual(out[0].ocr_text, "cpu-fallback")
        self.assertLess(elapsed, 4.0)
        self.assertTrue(any("超时" in str(e.get("message", "")) for e in events))
        self.assertTrue(any("平滑回退至 CPU" in str(e.get("message", "")) for e in events))
        pid = next(int(e["ocr_worker_pid"]) for e in events if e.get("ocr_worker_pid"))
        self.assertFalse(_windows_pid_alive(pid))

    def test_fake_worker_cancel_terminates_job_within_two_seconds(self):
        events = []
        seen = threading.Event()
        cancel = threading.Event()
        errors = []

        def progress(event):
            events.append(event)
            if event.get("ocr_worker_pid"):
                seen.set()

        def worker():
            try:
                video.run_local_ocr(self._items(1), ocr_device="gpu", corner_pixel_mask=False,
                                    cancel_event=cancel, progress_cb=progress)
            except video.JobCancelledError:
                pass
            except BaseException as exc:
                errors.append(exc)

        with patch.object(video, "_gpu_provider", return_value=("DirectML", {"device_id": "0"})), \
                patch.object(video, "_worker_command", side_effect=lambda p: self._command(p, "cancel")):
            thread = threading.Thread(target=worker, daemon=True)
            thread.start()
            self.assertTrue(seen.wait(5), events)
            pid = next(int(e["ocr_worker_pid"]) for e in events if e.get("ocr_worker_pid"))
            started = time.monotonic()
            cancel.set()
            thread.join(timeout=2.5)
            elapsed = time.monotonic() - started
            self.assertFalse(thread.is_alive(), "cancel deadlocked")
            self.assertLess(elapsed, 2.0, elapsed)
            self.assertFalse(errors, errors)
            self.assertFalse(_windows_pid_alive(pid))

    def test_fake_worker_unicode_roundtrip_under_pythonutf8_zero(self):
        events = []
        with patch.dict(os.environ, {"PYTHONUTF8": "0"}), \
                patch.object(video, "_gpu_provider", return_value=("DirectML", {"device_id": "0"})), \
                patch.object(video, "_worker_command", side_effect=lambda p: self._command(p, "unicode")):
            out = video.run_local_ocr(self._items(1), ocr_device="gpu", corner_pixel_mask=False,
                                      progress_cb=events.append)
        self.assertEqual(out[0].ocr_text, "中✓😀")
        self.assertTrue(any("GPU" in str(e.get("ocr_device", "")) for e in events))

    def test_fake_worker_starts_with_1200_frame_job_list(self):
        with patch.object(video, "_gpu_provider", return_value=("DirectML", {"device_id": "0"})), \
                patch.object(video, "_worker_command", side_effect=lambda p: self._command(p, "big")):
            out = video.run_local_ocr(self._items(1200), ocr_device="gpu", corner_pixel_mask=False)
        self.assertEqual(len(out), 1200)
        self.assertEqual(out[-1].ocr_text, "")


    def test_real_directml_worker_pdh_vram_reclaim(self):
        if os.name != "nt" or video.RapidOCR is None:
            return
        provider = video._gpu_provider()
        if not provider:
            return
        report = hardware.detect_hardware_profile()
        luid = report.get("adapter_luid")
        before = hardware.sample_gpu_adapter_dedicated_usage()
        if not before.get("available"):
            print("PDH_RESULT unverifiable: GPU Adapter Memory counter unavailable", flush=True)
            return
        with tempfile.TemporaryDirectory() as td:
            import cv2
            items = []
            for idx in range(12):
                img = video.np.full((360, 640, 3), 245, video.np.uint8)
                cv2.putText(img, f"GPU OCR TEST {idx} 2027", (30, 180), cv2.FONT_HERSHEY_SIMPLEX,
                            0.9, (10, 10, 10), 2, cv2.LINE_AA)
                path = Path(td) / f"frame_{idx}.jpg"
                cv2.imwrite(str(path), img)
                items.append(video.KeyframeItem(idx + 1, float(idx), f"0:{idx:02d}", str(path), 0.2, 100.0))
            state = {"pid": None, "samples": [], "error": None, "done": False}

            def progress(event):
                if event.get("ocr_worker_pid"):
                    state["pid"] = int(event["ocr_worker_pid"])

            def run():
                try:
                    state["out"] = video.run_local_ocr(
                        items, ocr_device="gpu", corner_pixel_mask=False, progress_cb=progress)
                except BaseException as exc:
                    state["error"] = repr(exc)
                finally:
                    state["done"] = True

            thread = threading.Thread(target=run, daemon=True)
            thread.start()
            while not state["done"]:
                pid = state["pid"]
                if pid:
                    state["samples"].append(hardware.sample_gpu_process_dedicated_usage(pid, luid))
                time.sleep(0.03)
            thread.join(timeout=2)
            self.assertIsNone(state["error"], state["error"])
            self.assertIsNotNone(state["pid"], "worker PID handshake missing")
            if not state["samples"] or not state["samples"][0].get("available"):
                print("PDH_RESULT unverifiable: GPU Process Memory counter unavailable", flush=True)
                return
            peak = max(int(sample.get("total_bytes") or 0) for sample in state["samples"])
            self.assertGreater(peak, 0, "PDH never observed >0 dedicated bytes for live worker")
            after = hardware.sample_gpu_process_dedicated_usage(state["pid"], luid)
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline and int(after.get("total_bytes") or 0) > 0:
                time.sleep(0.2)
                after = hardware.sample_gpu_process_dedicated_usage(state["pid"], luid)
            self.assertEqual(int(after.get("total_bytes") or 0), 0, after)
            adapter_after = hardware.sample_gpu_adapter_dedicated_usage()
            delta_mb = (int(adapter_after.get("total_bytes") or 0) - int(before.get("total_bytes") or 0)) / 1048576.0
            if abs(delta_mb) > 150.0:
                print(f"PDH_ADAPTER_DELTA_WARN delta_mb={delta_mb:.2f}", flush=True)
            print("PDH_RESULT " + json.dumps({
                "pid": state["pid"], "adapter": report.get("adapter", {}).get("name"), "luid": luid,
                "peak_worker_dedicated_bytes": peak, "after_worker_dedicated_bytes": int(after.get("total_bytes") or 0),
                "after_worker_status": after.get("status"), "adapter_before_bytes": int(before.get("total_bytes") or 0),
                "adapter_after_bytes": int(adapter_after.get("total_bytes") or 0),
                "adapter_delta_mb": round(delta_mb, 2),
                "adapter_delta_warn": abs(delta_mb) > 150.0,
            }, ensure_ascii=False), flush=True)



class LocalServiceLifecycleTests(unittest.TestCase):
    def test_service_recognition_requires_json_structure_not_http_200(self):
        self.assertIsNone(pool._ollama_ps_names({"error": "not ollama"}))
        self.assertIsNone(pool._ollama_ps_names({"models": [{"bad": 1}]}))
        self.assertIsNone(pool._lmstudio_models({"data": []}))
        self.assertIsNone(pool._lmstudio_models({"models": [{"key": "x"}]}))
        self.assertEqual(pool.normalize_ollama_model_name("registry.ollama.ai/library/Qwen3.5-9B"),
                         "qwen3.5-9b:latest")
        self.assertEqual(pool.normalize_ollama_model_name("Qwen3.5:9B"), "qwen3.5:9b")
        with patch.object(pool, "local_http_json", side_effect=[(200, {"ok": "html"}), (200, {"data": []})]):
            snap = pool.local_service_snapshot("http://127.0.0.1:65530/v1", timeout=0.1)
        self.assertFalse(snap["ok"])
        self.assertEqual(snap["kind"], "unknown")

    def test_ollama_raw_http_reasoning_effort_none_and_400_warning(self):
        node = {"id": "ollama-local", "name": "Ollama", "provider": "ollama", "api_key": "",
                "base_url": "http://127.0.0.1:11434/v1", "model": "qwen3.5:9b", "enabled": True}
        client = pool.ApiPoolClient(config_data={"nodes": [node], "global_thinking_mode": "off"})
        self.assertEqual(pool.build_thinking_extra_body("ollama", "off"),
                         {"chat_template_kwargs": {"enable_thinking": False}})
        calls = []

        def fake_post(url, api_key, payload, timeout=35.0, **kw):
            calls.append((dict(payload), timeout))
            return {"choices": [{"message": {"content": "ok"}}]}

        with patch.object(client, "_http_post_json", side_effect=fake_post):
            client._call_single_node(node, [{"role": "user", "content": "x"}], "off", timeout=60.0)
        self.assertEqual(calls[0][0]["reasoning_effort"], "none")
        self.assertEqual(calls[0][1], 120.0)
        calls.clear()
        with patch.object(client, "_http_post_json", side_effect=fake_post):
            client._call_single_node(node, [{"role": "user", "content": "x"}], "on", timeout=60.0)
        self.assertNotIn("reasoning_effort", calls[0][0])

        client2 = pool.ApiPoolClient(config_data={"nodes": [node], "global_thinking_mode": "off"})
        state = {"n": 0}

        def reject_then_ok(url, api_key, payload, timeout=35.0, **kw):
            state["n"] += 1
            calls.append((dict(payload), timeout))
            if state["n"] == 1:
                from urllib.error import HTTPError
                raise HTTPError(url, 400, "bad", {}, io.BytesIO(b'{"error":{"message":"unsupported reasoning_effort"}}'))
            return {"choices": [{"message": {"content": "ok"}}]}

        calls.clear()
        with patch.object(client2, "_http_post_json", side_effect=reject_then_ok), \
                self.assertLogs("hatldw.api_pool", level="WARNING") as logs:
            reply = client2._call_single_node(node, [{"role": "user", "content": "x"}], "off", timeout=60.0)
        self.assertEqual(reply, "ok")
        self.assertNotIn("reasoning_effort", calls[1][0])
        self.assertNotIn("chat_template_kwargs", calls[1][0])
        self.assertTrue(any("剥离" in line for line in logs.output))

    def test_ollama_unload_only_new_target_and_lmstudio_instance_diff(self):
        tracker = video._LocalVlmTracker()
        tracker.add_candidate("http://127.0.0.1:11434/v1", "", "Qwen3.5-9B")
        tracker.prepared = True
        tracker.pre["http://127.0.0.1:11434"] = {"ok": True, "kind": "ollama",
            "root": "http://127.0.0.1:11434", "loaded": ["qwen3.5-9b:latest"], "models": [], "instance_ids": []}
        tracker.attempted.add("http://127.0.0.1:11434")
        post = {"ok": True, "kind": "ollama", "root": "http://127.0.0.1:11434",
                "loaded": ["qwen3.5-9b:latest"], "models": [], "instance_ids": []}
        with patch.object(video, "local_service_snapshot", return_value=post), \
                patch.object(video, "local_http_json", side_effect=AssertionError("preloaded model must stay")):
            tracker.cleanup()

        tracker = video._LocalVlmTracker()
        tracker.add_candidate("http://127.0.0.1:11434/v1", "", "Qwen3.5-9B")
        tracker.prepared = True
        tracker.pre["http://127.0.0.1:11434"] = {"ok": True, "kind": "ollama",
            "root": "http://127.0.0.1:11434", "loaded": [], "models": [], "instance_ids": []}
        tracker.attempted.add("http://127.0.0.1:11434")
        loading = {"ok": True, "kind": "ollama", "root": "http://127.0.0.1:11434",
                   "loaded": ["qwen3.5-9b:latest"], "models": [], "instance_ids": []}
        unloaded = {"ok": True, "kind": "ollama", "root": "http://127.0.0.1:11434",
                    "loaded": [], "models": [], "instance_ids": []}
        posts = []

        def fake_http(url, method="GET", payload=None, api_key="", timeout=5.0):
            posts.append((url, method, payload, timeout))
            return 200, {"done_reason": "unload"}

        with patch.object(video, "local_service_snapshot", side_effect=[loading, unloaded]), \
                patch.object(video, "local_http_json", side_effect=fake_http), \
                patch.object(video, "ollama_version_diagnostic", return_value="ollama version test"):
            tracker.cleanup()
        self.assertEqual(posts[0][0], "http://127.0.0.1:11434/api/generate")
        self.assertEqual(posts[0][2], {"model": "Qwen3.5-9B", "prompt": "", "keep_alive": 0})
        self.assertEqual(posts[0][3], 5.0)

        tracker = video._LocalVlmTracker()
        tracker.add_candidate("http://127.0.0.1:1234/v1", "local-key", "qwen3.5-9b")
        tracker.prepared = True
        root = "http://127.0.0.1:1234"
        tracker.pre[root] = {"ok": True, "kind": "lm_studio", "root": root, "loaded": [],
            "models": [{"key": "qwen3.5-9b", "instance_ids": ["pre"]}], "instance_ids": ["pre"]}
        tracker.attempted.add(root)
        post_lm = {"ok": True, "kind": "lm_studio", "root": root, "loaded": [],
                   "models": [{"key": "qwen3.5-9b", "instance_ids": ["pre", "new"]},
                              {"key": "other", "instance_ids": ["other-new"]}],
                   "instance_ids": ["pre", "new", "other-new"]}
        lm_posts = []

        def fake_lm(url, method="GET", payload=None, api_key="", timeout=5.0):
            lm_posts.append((url, method, payload, api_key, timeout))
            return 200, {"instance_id": "new"}

        with patch.object(video, "local_service_snapshot", return_value=post_lm), \
                patch.object(video, "local_http_json", side_effect=fake_lm):
            tracker.cleanup()
        self.assertEqual(lm_posts, [("http://127.0.0.1:1234/api/v1/models/unload", "POST",
                                     {"instance_id": "new"}, "local-key", 5.0)])

    def test_direct_path_no_think_and_unload_finally(self):
        from types import SimpleNamespace
        created = []
        calls = []

        class FakeCompletions:
            def create(self, **kwargs):
                calls.append(kwargs)
                return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(
                    content=json.dumps({"1": "本地描述"}), reasoning_content=None))])

        class FakeOpenAI:
            def __init__(self, **kwargs):
                created.append(kwargs)
                self.chat = SimpleNamespace(completions=FakeCompletions())

            def close(self):
                pass

        frame = video.KeyframeItem(1, 0.0, "0:00", "x.jpg", 1, 1)
        with patch.object(video, "OpenAI", FakeOpenAI), \
                patch.object(video, "build_contact_sheet", return_value=b"jpg"), \
                patch.object(video, "local_service_kind", return_value="ollama"):
            # 本地快照器单独替换为最小无网络实现，保留 finally 卸载入口。
            class SafeTracker:
                def __init__(self): self.cleaned = False
                def add_candidate(self, *a, **k): return ""
                def prepare(self): return None
                def mark_attempt(self, *a, **k): return None
                def cleanup(self): self.cleaned = True

            with patch.object(video, "_LocalVlmTracker", SafeTracker):
                ok = video.describe_with_vlm([frame], base_url="http://127.0.0.1:11434/v1",
                                             api_key="k", model="qwen3.5:9b", batch_size=1,
                                             max_vlm_batches=4, no_think=True, allow_local_vlm=True)
        self.assertFalse(ok)
        self.assertEqual(frame.visual_desc, "本地描述")
        self.assertEqual(calls[0]["extra_body"]["reasoning_effort"], "none")
        self.assertEqual(calls[0]["timeout"], 120.0)
        self.assertEqual(created[0]["timeout"], 120.0)
        self.assertIn("http_client", created[0])


class HardwareVisionGateTests(unittest.TestCase):
    def _profile(self, *, tier=3, discrete=True, integrated=False, vram=11.664):
        return {"tier": tier, "vram_gib": vram, "is_discrete": discrete, "is_integrated": integrated,
                "adapter": {"name": "NVIDIA GeForce RTX 5070 Ti Laptop GPU" if discrete else "Intel(R) Graphics",
                            "vendor_id": 0x10DE if discrete else 0x8086},
                "verification": {"confirmed_by": "onnxruntime:Discrete=1" if discrete else "onnxruntime:Discrete!=1"},
                "source": "dxgi", "error": None, "adapter_luid": 81504, "recommendation": {}}

    def _gate(self, profile, manual=None, game=False):
        with tempfile.TemporaryDirectory() as td, patch.object(server, "BASE_DIR", Path(td)), \
                patch.object(server, "_HARDWARE_PROBE_CACHE", profile):
            if manual is not None or game:
                hardware.save_hardware_preferences(td, {"manual_tier": manual, "game_coexist": game})
            return server._hardware_payload()

    def test_integrated_large_reserved_vram_archives_tier_zero_and_manual_override_risk(self):
        rec = hardware.build_recommendation(16.0, is_discrete=False, adapter_name="Intel(R) Graphics")
        self.assertEqual(rec["tier"], 0)
        self.assertFalse(rec["local_vision_allowed"])
        profile = self._profile(tier=0, discrete=False, integrated=True, vram=16.0)
        self.assertFalse(self._gate(profile)["allow_local_vlm"])
        self.assertTrue(self._gate(profile, manual=2)["allow_local_vlm"])
        self.assertFalse(self._gate(profile, manual=2, game=True)["allow_local_vlm"])
        self.assertIn("游戏共存", self._gate(profile, manual=2, game=True)["local_vlm_block_reason"])

    def test_tier_zero_and_one_manual_direct_are_skipped_with_reason(self):
        for tier in (0, 1):
            profile = self._profile(tier=tier, discrete=tier == 1, integrated=tier == 0,
                                    vram=5.0 if tier == 1 else 16.0)
            gate = self._gate(profile)
            self.assertFalse(gate["allow_local_vlm"], tier)
            self.assertIn(f"档 {tier}", gate["local_vlm_block_reason"])
            events = []
            with patch.object(video, "OpenAI", side_effect=AssertionError("must not start local model")):
                result = video.describe_with_vlm(
                    [video.KeyframeItem(1, 0, "0", "x", 1, 1)], base_url="http://127.0.0.1:11434/v1",
                    allow_local_vlm=gate["allow_local_vlm"],
                    local_vlm_block_reason=gate["local_vlm_block_reason"], progress_cb=events.append)
            self.assertFalse(result)
            self.assertTrue(any(gate["local_vlm_block_reason"] in str(e.get("message", "")) for e in events))

    def test_tier_zero_and_one_mixed_pool_skips_local_and_uses_cloud(self):
        local_node = {"id": "local-v", "name": "local", "provider": "local", "api_key": "",
                      "base_url": "http://127.0.0.1:9/v1", "model": "qwen3.5-9b",
                      "capabilities": ["vision"], "enabled": True, "priority": 1}
        cloud_node = {"id": "cloud-v", "name": "cloud", "provider": "remote", "api_key": "fake-key",
                      "base_url": "https://example.invalid/v1", "model": "glm-4.6v-flash",
                      "capabilities": ["vision"], "enabled": True, "priority": 2}
        for tier in (0, 1):
            client = pool.ApiPoolClient(config_data={"nodes": [local_node, cloud_node],
                                                     "global_thinking_mode": "off"})
            calls = []

            def send(node, messages, **kwargs):
                calls.append(node["id"])
                return json.dumps({str(i): "云端描述" for i in range(1, 3)})

            frames = [video.KeyframeItem(i, float(i), "0", "x", 1, 1) for i in (1, 2)]
            with patch.object(video, "build_contact_sheet", return_value=b"jpg"), \
                    patch.object(client, "_call_single_node", side_effect=send), \
                    patch.object(video, "_LocalVlmTracker", side_effect=AssertionError("no network tracker")):
                class SafeTracker:
                    def add_candidate(self, *a, **k): return ""
                    def prepare(self): return None
                    def mark_attempt(self, *a, **k): return None
                    def cleanup(self): return None
                with patch.object(video, "_LocalVlmTracker", SafeTracker):
                    video.describe_with_vlm(frames, pool_client=client, batch_size=2, max_vlm_batches=4,
                                            allow_local_vlm=False, local_vlm_block_reason="测试拦截")
            self.assertEqual(calls, ["cloud-v"], tier)
            self.assertTrue(all(f.visual_desc == "云端描述" for f in frames))

    def test_manual_tier_two_allows_direct_local_vision(self):
        profile = self._profile(tier=0, discrete=False, integrated=True, vram=16.0)
        gate = self._gate(profile, manual=2)
        self.assertTrue(gate["allow_local_vlm"])
        self.assertEqual(gate["effective_tier"], 2)

        from types import SimpleNamespace
        calls = []

        class FakeCompletions:
            def create(self, **kwargs):
                calls.append(kwargs)
                return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(
                    content=json.dumps({"1": "放行成功"}), reasoning_content=None))])

        class FakeOpenAI:
            def __init__(self, **kwargs):
                self.chat = SimpleNamespace(completions=FakeCompletions())
            def close(self): pass

        frame = video.KeyframeItem(1, 0, "0", "x", 1, 1)
        with patch.object(video, "OpenAI", FakeOpenAI), \
                patch.object(video, "build_contact_sheet", return_value=b"jpg"), \
                patch.object(video, "local_service_kind", return_value="lm_studio"):
            ok = video.describe_with_vlm([frame], base_url="http://127.0.0.1:1234/v1", api_key="k",
                                         model="m", batch_size=1, max_vlm_batches=4, no_think=True,
                                         allow_local_vlm=gate["allow_local_vlm"],
                                         local_vlm_block_reason=gate["local_vlm_block_reason"])
        self.assertFalse(ok)
        self.assertEqual(frame.visual_desc, "放行成功")
        self.assertTrue(calls)

    def test_pipeline_marks_blocked_direct_vision_skipped_with_chinese_reason(self):
        reason = "当前生效档位为档 0（核显/低显存/未确认独显），已强制拦截本地视觉模型，防止显存爆满死机。"
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "out"
            kfs = [video.KeyframeItem(1, 0.0, "0:00", "missing.jpg", 0.2, 100.0)]
            with patch.object(video, "extract_keyframes", return_value=kfs), \
                    patch.object(video, "build_contact_sheet", side_effect=AssertionError("must not call VLM")), \
                    patch.object(video, "OpenAI", side_effect=AssertionError("must not start local model")):
                report = video.run_pipeline(
                    Path("missing.mp4"), out, ocr_enabled=False, vlm_source="manual",
                    vlm_url="http://127.0.0.1:11434/v1", allow_local_vlm=False,
                    local_vlm_block_reason=reason, min_blur=0.0, asr_enabled=False,
                )
        self.assertEqual(report["vision"]["status"], "skipped")
        self.assertEqual(report["vision"]["reason"], reason)


if __name__ == "__main__":
    unittest.main(verbosity=2)
