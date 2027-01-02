"""离线单测：无头 MCP v2 协议层（内存客户端 + stdio 子进程，不访问网络）。"""
import json
import os
import queue
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import anyio
from mcp import Client

from hatldw import mcp_server
from hatldw import server

ROOT = Path(__file__).resolve().parent.parent
BS = chr(92)
EXPECTED_TOOLS = ["extract_video", "get_result_markdown", "get_task_status", "search_library"]


def result_text(result):
    return "".join(getattr(part, "text", "") for part in (result.content or []))


def result_data(result):
    structured = getattr(result, "structured_content", None)
    if isinstance(structured, dict):
        if set(structured) == {"result"} and isinstance(structured["result"], dict):
            return structured["result"]
        return structured
    return json.loads(result_text(result))


class McpProtocolTests(unittest.TestCase):
    def call(self, name, arguments):
        async def go():
            async with Client(mcp_server.mcp) as client:
                return await client.call_tool(name, arguments)
        return anyio.run(go)

    def call_ok(self, name, arguments):
        result = self.call(name, arguments)
        self.assertFalse(result.is_error, result_text(result))
        return result_data(result)

    def call_err(self, name, arguments):
        result = self.call(name, arguments)
        self.assertTrue(result.is_error, "expected a sanitized tool error")
        return result_text(result)

    def test_list_tools_exactly_four(self):
        async def go():
            async with Client(mcp_server.mcp) as client:
                return await client.list_tools()
        tools = anyio.run(go).tools
        self.assertEqual(len(tools), 4)
        self.assertEqual(sorted(tool.name for tool in tools), EXPECTED_TOOLS)
        schemas = {tool.name: tool.input_schema for tool in tools}
        self.assertEqual(schemas["extract_video"]["required"], ["url_or_bv"])
        self.assertEqual(schemas["get_task_status"]["required"], ["job_id"])
        self.assertEqual(schemas["get_result_markdown"]["required"], ["job_id"])
        self.assertEqual(schemas["search_library"]["required"], ["query"])
        self.assertEqual(schemas["extract_video"]["properties"]["preset"]["default"], "balanced")
        self.assertEqual(schemas["extract_video"]["properties"]["quality"]["default"], "720p")
        self.assertEqual(schemas["get_result_markdown"]["properties"]["limit"]["default"], 12000)
        self.assertEqual(schemas["get_result_markdown"]["properties"]["mode"]["default"], "concise")
        self.assertEqual(schemas["search_library"]["properties"]["limit"]["default"], 20)
        self.assertEqual(schemas["search_library"]["properties"]["deep"]["default"], False)

    def test_extract_video_submits_job_with_preset(self):
        class NeverRun:
            def __init__(self):
                self.submitted = []

            def submit(self, function, *args, **kwargs):
                self.submitted.append((function, args, kwargs))

        serial = NeverRun()
        created = []
        try:
            with patch.object(server, "_SERIAL", serial):
                data = self.call_ok("extract_video", {
                    "url_or_bv": "BV1JE411F741",
                    "quality": "1080p",
                    "preset": "fine",
                    "ocr_enabled": False,
                    "fetch_comments": True,
                })
                created.append(data["job_id"])
                self.assertRegex(data["job_id"], r"^[a-f0-9]{12}$")
                self.assertEqual(data["status"], "queued")
                self.assertEqual(data["quality"], "1080p")
                self.assertEqual(data["preset"], "fine")
                self.assertFalse(data["ocr_enabled"])
                self.assertTrue(data["fetch_comments"])
                self.assertEqual(len(serial.submitted), 1)
                params = serial.submitted[0][1][1]
                self.assertEqual(params["video_url"], "https://www.bilibili.com/video/BV1JE411F741")
                self.assertEqual(params["quality"], "1080p")
                self.assertEqual(params["fps"], 2.0)
                self.assertEqual(params["diff"], 0.06)
                self.assertEqual(params["blur"], 45.0)
                self.assertEqual(params["batch_size"], 2)
                self.assertFalse(params["ocr_enabled"])
                self.assertTrue(params["fetch_comments"])
                self.assertEqual(params["vlm_source"], "off")
                self.assertEqual(params["browser_cookies"], "none")
                with server._JOBS_LOCK:
                    self.assertIn(data["job_id"], server._JOBS)
        finally:
            with server._JOBS_LOCK:
                for uid in created:
                    server._JOBS.pop(uid, None)

    def test_extract_video_rejects_local_paths_and_bad_args(self):
        before = len(server._JOBS)
        bad_inputs = [
            "C:" + BS + "Users" + BS + "someone" + BS + "video.mp4",
            "file:///C:/tmp/a.mp4",
            BS + BS + "server" + BS + "share" + BS + "a.mp4",
            "/etc/passwd",
            "../clip.mp4",
            "ftp://example.invalid/v.mp4",
            "",
            "BV123",
        ]
        for bad in bad_inputs:
            err = self.call_err("extract_video", {"url_or_bv": bad})
            self.assertTrue(err)
            self.assertNotIn("Users", err)
            self.assertNotIn("someone", err)
            self.assertNotIn("/etc/passwd", err)
        for extra in ({"quality": "4k"}, {"preset": "custom"}, {"preset": "detailed"}):
            err = self.call_err("extract_video", {"url_or_bv": "BV1JE411F741", **extra})
            self.assertTrue(err)
        self.assertEqual(len(server._JOBS), before)

    def test_task_status_and_error_redaction(self):
        uid = "b" * 12
        secret_key = "sk-" + "Q" * 24
        email = "person" + "@" + "example" + ".com"
        cookie_value = "abcd" + "1234efgh" + "5678"
        path_text = "C:" + BS + "Users" + BS + "someone" + BS + "x.txt"
        error_text = "失败 api_key=" + secret_key + " Cookie: SESSDATA=" + cookie_value + "; mail " + email + " path " + path_text
        job = {
            "job_id": uid,
            "status": "running",
            "percent": 57,
            "stage": 2,
            "error": error_text,
            "logs": [{"ts": "00:00:01", "stage": 2, "message": "OCR 中 " + secret_key}],
            "label": "https://www.bilibili.com/video/BV1JE411F741",
            "created_at": "t0",
            "finished_at": None,
            "result": None,
        }
        with patch.dict(server._JOBS, {uid: job}, clear=False):
            data = self.call_ok("get_task_status", {"job_id": uid})
        self.assertEqual(data["job_id"], uid)
        self.assertEqual(data["status"], "running")
        self.assertEqual(data["percent"], 57)
        self.assertEqual(data["stage"], 2)
        self.assertTrue(data["stage_summary"])
        self.assertFalse(data["has_result"])
        flat = json.dumps(data, ensure_ascii=False)
        for raw in (secret_key, cookie_value, email, "C:" + BS + "Users", "someone"):
            self.assertNotIn(raw, flat)
        self.assertIn("<已脱敏>", flat)
        for bad in ("../../etc", "ABCDEF123456", "a" * 11, "g" * 12, ""):
            self.assertTrue(self.call_err("get_task_status", {"job_id": bad}))
        self.assertTrue(self.call_err("get_task_status", {"job_id": "c" * 12}))

    def test_task_status_disk_fallback(self):
        uid = "d" * 12
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / uid).mkdir()
            (root / uid / "timeline.json").write_text("{}", encoding="utf-8")
            with patch.object(server, "RUNS_DIR", root):
                data = self.call_ok("get_task_status", {"job_id": uid})
        self.assertEqual(data["status"], "done")
        self.assertTrue(data["has_result"])
        self.assertEqual(data["percent"], 100)

    def test_result_markdown_pagination_limit_and_redaction(self):
        uid = "e" * 12
        secret_key = "sk-" + "Z" * 24
        email = "reader" + "@" + "example" + ".org"
        cookie_value = "sess" + "9876543210" + "abcd"
        path_text = "C:" + BS + "Users" + BS + "someone" + BS + "notes.txt"
        compact = "H 摘要 key " + secret_key + " mail " + email + " SESSDATA=" + cookie_value + " path " + path_text + " "
        compact += "".join("[%04d] 时间轴片段内容。" % i for i in range(400))
        full = "完整版 " + "F" * 700 + " end"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / uid).mkdir()
            (root / uid / "timeline_report_compact.md").write_text(compact, encoding="utf-8")
            (root / uid / "timeline_report_full.md").write_text(full, encoding="utf-8")
            with patch.object(server, "RUNS_DIR", root):
                page1 = self.call_ok("get_result_markdown", {"job_id": uid, "mode": "concise", "offset": 0, "limit": 500})
                self.assertLessEqual(len(page1["content"]), 500)
                self.assertTrue(page1["has_more"])
                self.assertEqual(page1["next_offset"], len(page1["content"]))
                self.assertEqual(page1["limit"], 500)
                expected = mcp_server.redact_text(compact)
                self.assertEqual(page1["total_chars"], len(expected))
                collected = page1["content"]
                cursor = page1["next_offset"]
                pages = 1
                while cursor is not None:
                    page = self.call_ok("get_result_markdown", {"job_id": uid, "mode": "concise", "offset": cursor, "limit": 500})
                    self.assertLessEqual(len(page["content"]), 500)
                    self.assertEqual(page["offset"], cursor)
                    collected += page["content"]
                    if page["has_more"]:
                        self.assertEqual(page["next_offset"], cursor + len(page["content"]))
                        cursor = page["next_offset"]
                    else:
                        self.assertIsNone(page["next_offset"])
                        cursor = None
                    pages += 1
                    self.assertLess(pages, 100)
                self.assertGreater(pages, 1)
                self.assertEqual(collected, expected)
                for raw in (secret_key, email, cookie_value, path_text, "C:" + BS + "Users", "someone"):
                    self.assertNotIn(raw, collected)
                clamped = self.call_ok("get_result_markdown", {"job_id": uid, "mode": "detailed", "offset": 0, "limit": 999999})
                self.assertEqual(clamped["limit"], 30000)
                self.assertLessEqual(len(clamped["content"]), 30000)
                self.assertTrue(clamped["content"].startswith("完整版 FFF"))
                self.assertFalse(clamped["has_more"])
                self.assertIsNone(clamped["next_offset"])
                beyond = self.call_ok("get_result_markdown", {"job_id": uid, "offset": 10 ** 9, "limit": 100})
                self.assertEqual(beyond["content"], "")
                self.assertFalse(beyond["has_more"])
                self.assertIsNone(beyond["next_offset"])
                for bad_args in ({"mode": "raw"}, {"offset": -1}, {"limit": 0}, {"limit": -5}):
                    self.assertTrue(self.call_err("get_result_markdown", {"job_id": uid, **bad_args}))
                self.assertTrue(self.call_err("get_result_markdown", {"job_id": "../../x"}))
                self.assertTrue(self.call_err("get_result_markdown", {"job_id": "f" * 12}))

    def test_search_library_hits_and_limits(self):
        uid = "0a1b2c3d4e5f"
        email = "owner" + "@" + "example" + ".net"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / uid).mkdir()
            title = "测试 标题 " + email
            timeline = {
                "source_meta": {"title": title, "url": "https://example.invalid/v/1"},
                "keyframes": [],
                "soft_subtitles": [{"start_sec": 12.0, "end_sec": 13.5, "text": "这是 蓝鲸 检索词 的句子"}],
                "comments": [],
            }
            (root / uid / "timeline.json").write_text(json.dumps(timeline, ensure_ascii=False), encoding="utf-8")
            with patch.object(server, "RUNS_DIR", root):
                shallow = self.call_ok("search_library", {"query": "蓝鲸", "deep": False})
                deep = self.call_ok("search_library", {"query": "蓝鲸", "deep": True})
                by_title = self.call_ok("search_library", {"query": "标题", "deep": False})
                clamped = self.call_ok("search_library", {"query": "蓝鲸", "deep": True, "limit": 9999})
        self.assertEqual(shallow["count"], 0)
        self.assertGreaterEqual(deep["count"], 1)
        hit = deep["hits"][0]
        for key in ("job_id", "title", "timestamp", "snippet"):
            self.assertIn(key, hit)
        self.assertEqual(hit["job_id"], uid)
        self.assertEqual(hit["timestamp"], "[00:12]")
        self.assertIn("蓝鲸", hit["snippet"])
        self.assertEqual(clamped["limit"], 50)
        self.assertGreaterEqual(by_title["count"], 1)
        self.assertNotIn(email, json.dumps(deep, ensure_ascii=False))
        self.assertNotIn(email, json.dumps(by_title, ensure_ascii=False))
        for bad in ({"query": ""}, {"query": "   "}, {"query": "蓝鲸", "limit": 0}, {"query": "蓝鲸", "limit": -1}):
            self.assertTrue(self.call_err("search_library", bad))

    def test_redact_nested_values_and_unexpected_errors(self):
        secret_key = "sk-" + "A" * 24
        email = "x" + "@" + "example" + ".com"
        path_text = "G:" + BS + "my" + BS + "drive" + BS + "b.txt"
        raw = {
            "a": ["Authorization: Bearer " + secret_key, "Cookie: SESSDATA=abc123; b=2", "mail " + email, path_text, "ok text"],
            "n": 3,
        }
        out = mcp_server.redact(raw)
        flat = json.dumps(out, ensure_ascii=False)
        for bad in (secret_key, email, "SESSDATA=abc123", "C:" + BS + "Users", "G:" + BS + "my"):
            self.assertNotIn(bad, flat)
        self.assertEqual(out["n"], 3)
        self.assertIn("ok text", out["a"])
        boom = RuntimeError("boom " + secret_key + " " + email + " " + "C:" + BS + "Users" + BS + "someone" + BS + "x")
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(server, "RUNS_DIR", Path(tmp)):
                with patch.object(mcp_server.library, "search", side_effect=boom):
                    err = self.call_err("search_library", {"query": "测试"})
        for bad in (secret_key, email, "C:" + BS + "Users", "someone"):
            self.assertNotIn(bad, err)
        self.assertIn("boom", err)
        for marker in ("<凭据已脱敏>", "<邮箱已脱敏>", "<路径已脱敏>"):
            self.assertIn(marker, err)

    def test_stdio_subprocess_stdout_only_jsonrpc(self):
        env = dict(os.environ)
        env["PYTHONIOENCODING"] = "utf-8"
        proc = subprocess.Popen(
            [sys.executable, str(ROOT / "mcp_server.py")],
            cwd=str(ROOT),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            env=env,
        )
        lines = queue.Queue()

        def reader():
            for line in proc.stdout:
                lines.put(line)

        reader_thread = threading.Thread(target=reader, daemon=True)
        reader_thread.start()
        frames = []

        def send(message):
            proc.stdin.write(json.dumps(message, ensure_ascii=False) + "\n")
            proc.stdin.flush()

        def wait_id(want, timeout=90):
            deadline = time.time() + timeout
            while time.time() < deadline:
                try:
                    line = lines.get(timeout=0.5)
                except queue.Empty:
                    if proc.poll() is not None and lines.empty():
                        self.fail("子进程提前退出 code=%s" % proc.returncode)
                    continue
                self.assertTrue(line.strip(), "stdout 出现空帧")
                try:
                    frame = json.loads(line)
                except json.JSONDecodeError:
                    self.fail("stdout 出现非 JSON-RPC 文本：" + line[:200])
                self.assertEqual(frame.get("jsonrpc"), "2.0")
                frames.append(frame)
                if frame.get("id") == want:
                    return frame
            self.fail("等待 MCP 响应超时")

        try:
            send({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
                "protocolVersion": "2025-06-18", "capabilities": {},
                "clientInfo": {"name": "offline-test", "version": "1"}}})
            init_frame = wait_id(1)
            self.assertEqual(init_frame["result"]["serverInfo"]["version"], "0.1.3-alpha.7")
            send({"jsonrpc": "2.0", "method": "notifications/initialized"})
            send({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
            list_frame = wait_id(2)
            names = sorted(tool["name"] for tool in list_frame["result"]["tools"])
            self.assertEqual(names, EXPECTED_TOOLS)
            proc.stdin.close()
            proc.wait(timeout=30)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=10)
            stderr = proc.stderr.read()
        reader_thread.join(timeout=5)
        while not lines.empty():
            line = lines.get()
            frame = json.loads(line)
            self.assertEqual(frame.get("jsonrpc"), "2.0")
            frames.append(frame)
        proc.stdout.close()
        proc.stderr.close()
        self.assertEqual(proc.returncode, 0)
        self.assertTrue(frames)
        self.assertIn("HaTLDW MCP", stderr)
        self.assertNotIn("HaTLDW MCP", "".join(json.dumps(f, ensure_ascii=False) for f in frames))


if __name__ == "__main__":
    unittest.main()
