"""离线回归。只用环回端口、随机测试值与临时文件。"""
import http.client
import json
import secrets
import threading
import unittest
from unittest.mock import patch
from urllib.parse import quote

import server
import video_intel_extract as video
from api_pool import _normalize_node


class Preview(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.http = server.ThreadingHTTPServer(("127.0.0.1", 0), server.VideoIntelHandler)
        cls.origin = "https://preview.example.ts.net"
        cls.access = secrets.token_urlsafe(32)
        cls.http.gate = server.AccessGate(cls.access, [cls.origin])
        threading.Thread(target=cls.http.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.http.shutdown()
        cls.http.server_close()

    def request(self, path, body=None, remote=False, auth=False, headers=None, method=None):
        h = dict(headers or {})
        if remote:
            h["X-Forwarded-For"] = "192.0.2.1"
        if auth:
            h["Authorization"] = "Bearer " + self.access
        c = http.client.HTTPConnection(*self.http.server_address, timeout=5)
        try:
            c.request(method or ("POST" if body is not None else "GET"), path,
                      None if body is None else json.dumps(body).encode(), h)
            r = c.getresponse()
            return r.status, dict(r.getheaders()), r.read()
        finally:
            c.close()

    def test_shell(self):
        for path in ["/", "/app.css", "/app.js", "/manifest.webmanifest", "/sw.js",
                     "/icon-192.png", "/icon-512.png", "/favicon.ico", "/api/health"]:
            code, headers, data = self.request(path)
            self.assertEqual(code, 200, path)
            if path.endswith("webmanifest"):
                self.assertIn("manifest+json", headers["Content-Type"])
                self.assertEqual(json.loads(data)["share_target"]["method"],"GET")
            if path.endswith("health"):
                self.assertEqual(json.loads(data)["version"], "0.1.0-alpha.10")
        self.assertEqual(self.request("/server.py")[0], 404)

    def test_remote(self):
        for name in ("X-Forwarded-For", "Tailscale-User-Login", "Forwarded", "X-Real-IP"):
            self.assertEqual(self.request("/api/health", headers={name:"proxy"})[0],401)
        self.assertEqual(self.request("/",remote=True)[0],401)
        self.assertEqual(self.request("/",remote=True,auth=True)[0],200)
        self.assertEqual(self.request("/api/health", headers={"Host":"preview.example.ts.net"})[0],401)
        self.assertEqual(self.request("/",headers={"Host":"unauthorized.invalid"})[0],403)
        with patch.object(self.http, "gate", server.AccessGate()):
            self.assertEqual(self.request("/",remote=True)[0],403)
            self.assertEqual(self.request("/")[0],200)

    def test_session(self):
        code,h,_=self.request("/?token="+quote(self.access)+"&text=BV1JE411F741",remote=True)
        self.assertEqual(code,303)
        self.assertEqual(h["Location"],"/?text=BV1JE411F741")
        cookie=h["Set-Cookie"]
        self.assertTrue(all(k in cookie for k in ("Secure","SameSite=Lax","HttpOnly","Path=/")))
        self.assertFalse(self.access in cookie)
        fields={"Cookie":cookie.split(";")[0]}
        self.assertEqual(self.request("/api/health",headers=fields,remote=True)[0],200)
        self.assertEqual(self.request("/api/extract",{},headers=fields,remote=True)[0],403)
        self.assertEqual(self.request("/unlock",{},remote=True,auth=True)[0],204)
        self.assertEqual(self.request("/unlock",{},remote=True)[0],401)

    def test_cors(self):
        for origin, expected in [(self.origin,204),("https://unlisted.ts.net",403),
                ("http://localhost:9000",204),("chrome-extension://"+"a"*32,204),
                ("http://127.0.0.1.invalid",403),("null",403)]:
            self.assertEqual(self.request("/api/pool",method="OPTIONS",headers={"Origin":origin})[0],expected)
        self.assertEqual(self.request("/api/extract",{},headers={"Origin":"https://other.invalid"})[0],403)

    def test_restrictions(self):
        for path in ("/api/cookies/scan","/api/ingest/bilibili"):
            self.assertEqual(self.request(path,remote=True,auth=True)[0],403)
        for path in ("/api/pool","/api/pool/test","/api/cookies/import","/api/ingest/bilibili/run"):
            self.assertEqual(self.request(path,{},True,True)[0],403)
        for key in ("video_path","subtitle_path","cookies_file","browser_cookies","ingest_file","vlm_key","vlm_url"):
            self.assertEqual(self.request("/api/extract",{key:"blocked"},True,True)[0],403)
        with patch.object(server,"_enqueue_job",return_value="a"*12):
            self.assertEqual(self.request("/api/extract",{"video_url":"https://127.0.0.1/file"},True,True)[0],403)
            self.assertIn(self.request("/api/extract",{"video_url":"BV1JE411F741","vlm_source":"off"},True,True)[0],(200,202))

    def test_mask(self):
        cfg={"nodes":[_normalize_node({"id":"test","api_key":self.access})]}
        with patch.object(server,"load_pool_config",return_value=cfg):
            code,_,data=self.request("/api/pool",remote=True,auth=True)
            self.assertEqual(code,200)
            self.assertFalse(self.access.encode() in data or b'"api_key"' in data)

    def test_existing(self):
        self.assertEqual(video.normalize_video_url("BV1JE411F741"),"https://www.bilibili.com/video/BV1JE411F741")
        self.assertEqual(video.normalize_video_url("b23.tv/test"),"https://b23.tv/test")
        self.assertTrue(video.is_bilibili_url("https://www.bilibili.com/video/BV1JE411F741"))
        self.assertEqual(video.parse_srt_time("00:01:02,300"),62.3)
        self.assertEqual(server._clamp_int(56,3,1,16),16)
        self.assertEqual(self.request("/api/jobs/ffffffffffff/cancel",{})[0],404)
        self.assertEqual(self.request("/api/upload?kind=video&filename=invalid.exe",{})[0],400)
        stop=threading.Event()
        stop.set()
        with self.assertRaises(video.JobCancelledError):
            video._check_cancel(stop)


if __name__=="__main__":
    unittest.main()
