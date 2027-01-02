"""离线回归。只用环回端口、随机测试值与临时文件。"""
import io
import tempfile
from pathlib import Path
from hatldw import api_pool as pool
import http.client
import json
import secrets
import threading
import unittest
from unittest.mock import patch
from urllib.parse import quote

from hatldw import server
from hatldw import video_intel_extract as video
from hatldw.api_pool import _normalize_node


class Preview(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.http = server.LocalHTTPServer(("127.0.0.1", 0), server.VideoIntelHandler)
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

    def test_multi_page(self):
        from contextlib import closing
        from concurrent.futures import ThreadPoolExecutor
        uid='c'*12
        def tab(_):
            with closing(http.client.HTTPConnection(*self.http.server_address,timeout=5)) as conn:
                for path in ('health','pool','queue','jobs/'+uid):
                    conn.request('GET','/api/'+path)
                    response=conn.getresponse()
                    self.assertEqual(response.status,200)
                    self.assertEqual(response.getheader('Cache-Control'),'no-store')
                    self.assertFalse(response.will_close)
                    data=json.loads(response.read())
                    if path=='queue':
                        self.assertEqual(data['rows'][0]['percent'],44)
                    if path.startswith('jobs/'):
                        self.assertEqual(data['percent'],44)
        self.assertTrue(self.http.allow_reuse_address and self.http.daemon_threads)
        with self.assertRaises(OSError):
            with server.LocalHTTPServer(self.http.server_address,server.VideoIntelHandler):
                pass
        jobs={uid:dict(job_id=uid,status='running',percent=44,stage=1)}
        with patch.object(server,'_JOBS',jobs), patch.object(server,'load_pool_config',return_value={'nodes':[]}):
            with ThreadPoolExecutor(max_workers=3) as executor:
                list(executor.map(tab,range(3)))
        for error in (BrokenPipeError,ConnectionResetError,ConnectionAbortedError):
            with patch('http.server.ThreadingHTTPServer.handle_error') as report:
                try:
                    raise error()
                except error:
                    self.http.handle_error(None,None)
                report.assert_not_called()
        self.assertEqual(self.request('/api/health')[0],200)

    def test_shell(self):
        for path in ["/", "/app.css", "/app.js", "/manifest.webmanifest", "/sw.js",
                     "/icon-192.png", "/icon-512.png", "/favicon.ico", "/api/health"]:
            code, headers, data = self.request(path)
            self.assertEqual(code, 200, path)
            if path.endswith("webmanifest"):
                self.assertIn("manifest+json", headers["Content-Type"])
                self.assertEqual(json.loads(data)["share_target"]["method"],"GET")
            if path == "/sw.js":
                self.assertIn(b"vie-shell-0.1.3-alpha7-v1", data)
            if path.endswith("health"):
                self.assertIn("ocr_device", json.loads(data))
                self.assertEqual(json.loads(data)["version"], "0.1.3-alpha.7")
        self.assertEqual(self.request("/server.py")[0], 404)

    def test_frontend_layers_modules_and_traversal(self):
        style_files = sorted((server.WEB_DIR / "styles").glob("*.css"))
        module_files = sorted((server.WEB_DIR / "modules").glob("*.js"))
        self.assertEqual({p.name for p in style_files}, {"tokens.css", "base.css", "layout.css", "components.css", "themes.css", "states.css"})
        self.assertTrue(6 <= len(module_files) <= 10)
        for folder, files, mime in (("styles", style_files, "text/css; charset=utf-8"),
                                    ("modules", module_files, "text/javascript; charset=utf-8")):
            for path in files:
                code, headers, data = self.request(f"/{folder}/{path.name}")
                self.assertEqual(code, 200, path.name)
                self.assertEqual(headers["Content-Type"], mime, path.name)
                self.assertEqual(headers["X-Content-Type-Options"], "nosniff", path.name)
                self.assertEqual(data, path.read_bytes(), path.name)
        code, headers, _ = self.request("/app.js")
        self.assertEqual((code, headers["Content-Type"]), (200, "text/javascript; charset=utf-8"))
        for bad in ("/styles/../server.py", "/styles/%2e%2e/server.py", "/styles/..%2fserver.py",
                    "/styles/%2e%2e%2fapp.css", "/styles/nested/tokens.css", "/styles/tokens.txt",
                    "/styles/Tokens.css", "/modules/../app.js", "/modules/%2e%2e/app.js",
                    "/modules/nested/config.js", "/modules/config.txt", "/modules/config.js/extra"):
            self.assertEqual(self.request(bad)[0], 404, bad)
        for path in ("/styles/tokens.css", "/modules/config.js"):
            self.assertEqual(self.request(path, remote=True)[0], 401, path)
            self.assertEqual(self.request(path, remote=True, auth=True)[0], 200, path)
        code, headers, _ = self.request("/?token=" + quote(self.access), remote=True)
        self.assertEqual(code, 303)
        jar = {"Cookie": headers["Set-Cookie"].split(";")[0]}
        for path in ("/styles/base.css", "/modules/state.js"):
            self.assertEqual(self.request(path, remote=True, headers=jar)[0], 200, path)
        sw = self.request("/sw.js")[2]
        self.assertIn(b"vie-shell-0.1.3-alpha7-v1", sw)
        self.assertIn(b"styles\\/[a-z0-9-]+\\.css", sw)
        self.assertIn(b"modules\\/[a-z0-9-]+\\.js", sw)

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


    def test_remote_separation(self):
        with patch.dict(server._JOBS,{"f"*12:{"status":"running","remote":False}}):
            for tail in ("","/frames/thumb.png","/download/timeline.json","/cancel","/refetch-comments"):
                method="POST" if tail.startswith(("/cancel","/refetch")) else "GET"
                self.assertEqual(self.request("/api/jobs/"+"f"*12+tail,remote=True,auth=True,method=method)[0],404)
        for key in ["manual"," Manual "]:
            self.assertEqual(self.request("/api/extract", {"vlm_source":key},True,True)[0],403)
        with patch.dict(server._UPLOADS,{"local":{"kind":"video","remote":False}}):
            self.assertEqual(self.request("/api/extract",{"video_upload_id":"local"},True,True)[0],400)

    def test_remote_results(self):
        uid="d"*12
        fixture={"video":"sample/clip.mp4","keyframes":[{"frame_path":"sample/frames/one.jpg"}]}
        job={"remote":True,"result":fixture,"status":"done"}
        with tempfile.TemporaryDirectory() as d, patch.object(server,"RUNS_DIR",Path(d)), patch.dict(server._JOBS,{uid:job}):
            folder=Path(d)/uid
            folder.mkdir()
            (folder/"timeline.json").write_text(json.dumps(fixture),encoding="utf-8")
            for tail in ("","/download/timeline.json"):
                code,_,data=self.request("/api/jobs/"+uid+tail,remote=True,auth=True)
                self.assertEqual(code,200)
                self.assertTrue(b"sample/" not in data and b"one.jpg" in data)
            self.assertEqual(fixture["video"],"sample/clip.mp4")

    def test_links(self):
        self.assertEqual(video.normalize_video_url("分享 bv1JE411F741。"),"https://www.bilibili.com/video/BV1JE411F741")
        self.assertEqual(video.normalize_video_url("分享 https://b23.tv/abc。"),"https://b23.tv/abc")
        self.assertEqual(video.normalize_video_url("m.bilibili.com/video/BV1JE411F741?p=2"),
                         "https://m.bilibili.com/video/BV1JE411F741?p=2")
        self.assertFalse(video.is_bilibili_url("https://fakebilibili.com/file"))
        for bad in ["","file:///test","invalid"]:
            with self.assertRaises(ValueError):
                video.normalize_video_url(bad)

    def test_vision_recovery(self):
        from urllib.error import HTTPError
        from types import SimpleNamespace
        nodes = [dict(id="single", name="demo", provider="remote", api_key=self.access,
                      base_url="https://example.invalid", model="demo", capabilities=["vision"], enabled=True)]
        client = pool.ApiPoolClient(config_data=dict(nodes=nodes))
        frames = [SimpleNamespace(index=i, timestamp_str="0:00", visual_desc="", ocr_text="") for i in range(1,83)]
        now, calls, ids = [1000.0], [], []
        def sheet(batch, cols, tile_w):
            self.assertEqual((cols, tile_w),(2,640))
            self.assertLessEqual(len(batch),4)
            ids[:] = [f.index for f in batch]
            return b""
        def send(*args, **kw):
            self.assertEqual(kw["timeout"],60)
            calls.append((now[0], ids[:]))
            if len(calls) in (2, 5):
                raise HTTPError("https://example.invalid",429,"",{"Retry-After":"47"},None)
            return json.dumps({str(i):"ok" for i in ids})
        def advance(sec):
            now[0] += sec
        with patch.object(video,"build_contact_sheet",sheet), patch.object(client,"_call_single_node",send), \
             patch.object(pool.time,"time",lambda:now[0]), patch.object(pool.time,"sleep",advance):
            video.describe_with_vlm(frames,batch_size=6,pool_client=client,max_vlm_batches=40)
            self.assertEqual(len(calls),23)
            self.assertTrue(all(f.visual_desc=="ok" for f in frames))
            for i in (1,4):
                self.assertEqual(calls[i][1],calls[i+1][1])
                self.assertGreaterEqual(calls[i+1][0]-calls[i][0],48)
            self.assertTrue(all(b[0]-a[0]>=5 for a,b in zip(calls,calls[1:])))
            client._mark_cooldown("single",50)
            event=threading.Event()
            with patch.object(event,"wait",side_effect=lambda n:event.set()):
                with self.assertRaises(video.JobCancelledError):
                    video.describe_with_vlm(frames,pool_client=client,cancel_event=event)

    def test_ocr_low_resolution(self):
        b=dict(source_height=480, x_min=.35,x_max=.65,y_min=.78,y_max=.83,score=.67)
        f=dict(ocr_boxes_detail=[dict(b,text=t) for t in ["t","1","—","I","这是画面字幕","山"]])
        self.assertTrue(video.split_ocr_subtitle_and_screen([f]))
        self.assertEqual(f["subtitle_text"],"这是画面字幕")
        self.assertEqual(f["screen_text"],"山")
        self.assertEqual(video._clean_screen("t | R2 | A股 | 1 | —"),"R2 | A股")

    def test_bilibili_player_buttons_stay_out_of_hard_subtitles(self):
        boxes = ("发送", "稿件举报", "精件举报", "弹幕礼仪", "发一条友善的…",
                 "发一条友善的弹幕 发送 · 弹幕礼仪", "请把这段视频发送给我")
        frame = {"ocr_boxes_detail": [
            dict(source_height=1080, x_min=.28, x_max=.72, y_min=.86, y_max=.92,
                 score=.95, text=text) for text in boxes
        ]}
        self.assertTrue(video.split_ocr_subtitle_and_screen([frame]))
        self.assertEqual(frame["subtitle_text"], boxes[-1])

    def test_sub_band_tightened_and_pos_msec(self):
        # yc=0.76 (between 0.74 and 0.82) must stay in screen_text under default (0.82, 0.98)
        f_slide=dict(ocr_boxes_detail=[
            dict(source_height=1080,x_min=.25,x_max=.75,y_min=.74,y_max=.78,score=.95,text="幻灯片底部正文"),
            dict(source_height=1080,x_min=.30,x_max=.70,y_min=.86,y_max=.92,score=.95,text="真正的底部硬字幕"),
        ])
        self.assertTrue(video.split_ocr_subtitle_and_screen([f_slide]))
        self.assertEqual(f_slide["subtitle_text"],"真正的底部硬字幕")
        self.assertIn("幻灯片底部正文",f_slide["screen_text"])

        class FakeCap:
            def __init__(self, ms):
                self._ms = ms
            def get(self, prop):
                return self._ms
        self.assertAlmostEqual(video._resolve_frame_ts_sec(FakeCap(12345.0), 30, 25.0, 10.0), 12.345)
        # Non-monotonic timestamp falls back to frame_idx / fps
        self.assertAlmostEqual(video._resolve_frame_ts_sec(FakeCap(5000.0), 300, 25.0, 10.0), 12.0)
        # Invalid/zero non-first frame falls back
        self.assertAlmostEqual(video._resolve_frame_ts_sec(FakeCap(0.0), 50, 25.0, 1.0), 2.0)
        self.assertAlmostEqual(video._resolve_frame_ts_sec(FakeCap(float("nan")), 50, 25.0, 1.0), 2.0)
        # First frame with reasonable near-zero msec accepted, huge junk rejected
        self.assertAlmostEqual(video._resolve_frame_ts_sec(FakeCap(40.0), 0, 25.0, None), 0.04)
        self.assertAlmostEqual(video._resolve_frame_ts_sec(FakeCap(5000.0), 0, 25.0, None), 0.0)

    def test_cooldown(self):
        cd=pool._cooldown_duration_for_status
        self.assertEqual([cd(i) for i in [401,402,403,429]],[300,900,300,60])
        self.assertEqual(cd(429,"147"),147)
        self.assertEqual(cd(503,"invalid"),60)
        self.assertEqual(cd(429,"99999"),3600)
        client=pool.ApiPoolClient(config_data={})
        client._mark_cooldown("a",900)
        until=client.get_cooldowns_snapshot()["a"]
        client._mark_cooldown("a",4)
        self.assertEqual(client.get_cooldowns_snapshot()["a"],until)

    def test_endpoint_binding(self):
        node={"provider":"sample","id":"a","name":"one","model":"tiny","base_url":"https://one.invalid/v1"}
        self.assertTrue(pool._is_same_platform(node,dict(node,base_url=node["base_url"]+"/")))
        other=dict(node,base_url="https://two.invalid/v1")
        self.assertFalse(pool._is_same_platform(node,other))
        # 仅在内存中模拟已保存的节点。
        with tempfile.TemporaryDirectory() as d, patch.object(pool,"load_pool_config",
                return_value={"nodes":[dict(node,api_key=self.access)]}):
            saved=pool.save_pool_config(Path(d)/"pool.json",{"nodes":[other]})
            self.assertFalse(saved["nodes"][0]["api_key"])

    def test_ocr_pipeline(self):
        engines = set()
        ready = threading.Event()
        def create(*args, **kwargs):
            def engine(img, use_cls):
                engines.add(engine)
                self.assertTrue(use_cls)
                n = int(img[0, 0, 0])
                if n == 0:
                    self.assertTrue(ready.wait(2))
                ready.set()
                return [([[0,0],[4,0],[4,4],[0,4]], str(n // 2), 1.)]
            return engine

        def read(path):
            return video.np.full((8, 8, 3), int(path.name), dtype="uint8")

        items = [video.KeyframeItem(i, i, str(i), str(i), .1, 1) for i in range(8)]
        events = []
        with patch.object(video.os,"cpu_count",return_value=12), patch.object(video,"_create_rapidocr_engine",side_effect=create), \
             patch.object(video,"load_image_for_ocr",side_effect=read):
            out = video.run_local_ocr(items, ocr_threads=12, ocr_device="cpu", use_cls=True,
                                      corner_pixel_mask=False, progress_cb=events.append)
        self.assertGreater(len(engines), 1)
        self.assertEqual([(i.index,i.timestamp_sec,i.ocr_text) for i in out],
                         [(n+1,n*2,str(n)) for n in range(4)])
        pct = [e["percent"] for e in events]
        self.assertEqual(pct,sorted(pct))

    def test_ocr_fallback(self):
        item = video.KeyframeItem(1,0,"0","0",1,1)
        events = []
        with patch.object(video,"_gpu_provider",return_value=("CUDA", {})), \
             patch.object(video,"_create_rapidocr_engine") as create, \
             patch.object(video,"load_image_for_ocr",return_value=video.np.zeros((8,8,3))) as read:
            cpu = create.return_value
            cpu.return_value = []
            create.side_effect = [RuntimeError("GPU unavailable"),cpu]
            video.run_local_ocr([item], ocr_device="gpu",progress_cb=events.append, isolate_gpu=False)
            self.assertFalse(cpu.call_args.kwargs["use_cls"])
            self.assertTrue(any("CPU" in e.get("ocr_device","") for e in events))
            read.reset_mock()
            cancel = threading.Event()
            cancel.set()
            with self.assertRaises(video.JobCancelledError):
                video.run_local_ocr([item],cancel_event=cancel)
            read.assert_not_called()

    def test_ocr_cancel_running(self):
        cancel, release, finished = threading.Event(), threading.Event(), threading.Event()

        def engine(img, use_cls):
            cancel.set()
            release.wait(3)
            finished.set()
            return []

        item = video.KeyframeItem(1,0,"0","0",1,1)
        with patch.object(video,"_create_rapidocr_engine",return_value=engine), \
             patch.object(video,"load_image_for_ocr",return_value=video.np.zeros((8,8,3))):
            try:
                with self.assertRaises(video.JobCancelledError):
                    video.run_local_ocr([item], ocr_device="cpu", cancel_event=cancel)
                self.assertFalse(finished.is_set())
            finally:
                release.set()

    def test_ocr_api(self):
        handler = object.__new__(server.VideoIntelHandler)
        handler.remote = False
        cfg = handler._parse_common_params(dict(vlm_source="off", ocr_device="gpu", use_cls=True))
        self.assertEqual((cfg["ocr_device"],cfg["use_cls"]), ("gpu",True))
        cfg = handler._parse_common_params(dict(vlm_source="off", ocr_device="npu", use_cls="false"))
        self.assertEqual((cfg["ocr_device"],cfg["use_cls"]), ("auto",False))
        job = dict(stage=2,status="running",ocr_device="CPU 4×3")
        with patch.dict(server._JOBS, {"a":job}):
            self.assertEqual(json.loads(self.request("/api/health")[2])["ocr_device"],"CPU 4×3")

    def test_gpu_sessions(self):
        import onnxruntime as ort
        with patch.object(ort, "get_available_providers", return_value=["CPUExecutionProvider"]):
            self.assertIsNone(video._gpu_provider())
        with patch.object(video, "_create_rapidocr_engine") as create:
            det = create.return_value.text_det.session.session
            det.get_providers.return_value = ["CPUExecutionProvider"]
            with self.assertRaises(RuntimeError):
                video._gpu_engine(("DirectML", {"device_id":"0"}), 4, False)
            det.get_providers.return_value = ["DmlExecutionProvider"]
            rec = create.return_value.text_rec.session.session
            rec.get_providers.return_value = ["DmlExecutionProvider"]
            video._gpu_engine(("DirectML", {"device_id":"1"}), 4, False)
            rec.set_providers.assert_called_once_with([("DmlExecutionProvider", {"device_id":"1"}), "CPUExecutionProvider"])

    def test_ocr_limits(self):
        with patch.object(video,"OCR_BACKEND","rapidocr"), patch.object(video,"RapidOCR") as init:
            video._create_rapidocr_engine(1)
            self.assertEqual(init.call_args.kwargs["params"]["EngineConfig.onnxruntime.intra_op_num_threads"],1)

    def test_download(self):
        blob=bytes(range(256))*2901
        cancel=threading.Event()
        class Response(io.BytesIO):
            def getcode(self):
                return 206
        def respond(req,**kw):
            low,high=map(int,req.get_header("Range")[6:].split("-"))
            resp=Response(blob[low:high+1])
            resp.headers={"Content-Range":f"bytes {low}-{high}/{len(blob)}"}
            return resp
        with tempfile.TemporaryDirectory() as d, patch.object(video,"urlopen",side_effect=respond):
            dst=Path(d)/"source.mp4"
            def get(cb=None):
                return video.download_range_multithreaded(
                    ["https://media.invalid/demo"],dst,threads=2,chunk_size=262144,
                    cancel_event=cancel,progress_cb=cb)
            self.assertEqual(get()["bytes"],len(blob))
            self.assertTrue(dst.read_bytes()==blob)
            dst.write_bytes(b"old")
            with self.assertRaises(video.JobCancelledError):
                get(lambda e:cancel.set())
            self.assertEqual(dst.read_bytes(),b"old")
            self.assertFalse(list(Path(d).glob("*.part")))

    def test_cleanup_on_error_or_cancel(self):
        with tempfile.TemporaryDirectory() as d, patch.object(server,"RUNS_DIR",Path(d)):
            for exc,status in [(video.JobCancelledError(),"cancelled"),(OSError(self.access),"error")]:
                uid=secrets.token_hex(6)
                tmp=Path(d)/uid/"_dl_tmp"
                tmp.mkdir(parents=True)
                (tmp/"video.part").write_bytes(b"test")
                job={"logs":[],"cancel_event":threading.Event(),"percent":0,"status":"running"}
                with patch.dict(server._JOBS,{uid:job}), patch.object(server,"download_video_with_ytdlp",side_effect=exc):
                    server._run_job(uid,dict(video_url="BV1JE411F741",quality="720p",browser_cookies="none",auto_cleanup_video=False))
                    self.assertEqual(job["status"],status)
                    self.assertFalse(tmp.exists())
                    self.assertFalse(self.access in str(job))

    def test_subtitles_comments(self):
        with tempfile.TemporaryDirectory() as d:
            src=Path(d)/"test.vtt"
            src.write_text("WEBVTT\n\n00:01.200 --> 00:02.500\n<c>字幕</c>\n",encoding="utf-8")
            self.assertEqual(video.load_subtitles(src)[0].text,"字幕")
        tree=video.build_reply_tree("1",[{"rpid":"2","parent":"1"},{"rpid":"3","parent":"2"}])
        self.assertEqual(tree[0]["children"][0]["rpid"],"3")

    def test_pool_status(self):
        import time
        cfg={"nodes":[_normalize_node(dict(id="test",name="demo",enabled=True,api_key=self.access,
          model="sample",base_url="https://example.org/v1",capabilities=["vision","text"]))]}
        for cooldown,count in ((0,1),(60,0)):
            safe=pool.sanitize_pool_for_api(cfg,{"test":time.time()+cooldown})
            self.assertEqual((safe["available_count"],safe["vision_available_count"]),(count,count))

    def test_pipeline(self):
        import cv2
        import numpy as np
        with tempfile.TemporaryDirectory() as d:
            src=Path(d)/"clip.avi"
            out=Path(d)/"result"
            sub=Path(d)/"sub.srt"
            sub.write_text("1\n00:00:00,000 --> 00:00:01,500\nsample video\n",encoding="utf-8")
            writer=cv2.VideoWriter(str(src),cv2.VideoWriter_fourcc(*"MJPG"),10,(320,180))
            try:
                self.assertTrue(writer.isOpened())
                for i in range(24):
                    frame=np.full((180,320,3),20 if i<10 else 190,dtype=np.uint8)
                    cv2.putText(frame,str(i),(35,100),0,2,(0,255,255),3)
                    writer.write(frame)
            finally:
                writer.release()
            res=video.run_pipeline(src,out,sub,ocr_enabled=False,vlm_source="off",min_blur=0)
            self.assertEqual(res["vision"]["status"],"skipped")
            from unittest.mock import Mock
            client=Mock()
            client.available_nodes.return_value=[{}]
            client.next_available_wait_sec.return_value=0
            for raw,expected in [("","failed"),("invalid","failed"),("{}","failed"),
                                 ('{"1":{"visual_desc":"可见"}}',"partial"),
                                 (json.dumps({str(i):"画面" for i in range(1,12)}),"done")]:
                client.chat_completion.return_value=(raw,"")
                report=video.run_pipeline(src,out,sub,ocr_enabled=False,vlm_source="pool",pool_client=client,min_blur=0)
                self.assertEqual(report["vision"]["status"],expected)
                self.assertEqual(report["vision"]["described"],sum(bool(k["visual_desc"]) for k in report["keyframes"]))
            client.chat_completion.side_effect=TimeoutError()
            report=video.run_pipeline(src,out,sub,ocr_enabled=False,vlm_source="pool",pool_client=client,min_blur=0)
            self.assertEqual(report["vision"]["status"],"failed")
            self.assertIn("TimeoutError",report["vision"]["reason"])
            self.assertTrue(res["keyframes"] and res["soft_subtitles"])
            self.assertTrue(res["markdown_compact"] and res["markdown_full"])
            for name in ("timeline_report.md","timeline_report_compact.md","timeline_report_full.md","timeline.json"):
                self.assertGreater((out/name).stat().st_size,0)


    def test_batch(self):
        bv="BV1JE411F741"
        batch=dict(video_url=bv, video_urls=[bv,video.normalize_video_url(bv),"https://youtu.be/example"],vlm_source="off")
        with patch.object(server,'_enqueue_job',side_effect=['a'*12,'b'*12]) as enqueue:
            code,_,data=self.request("/api/extract",batch)
            self.assertEqual(code,200)
            self.assertEqual(json.loads(data)['job_ids'],['a'*12,'b'*12])
            batch['video_urls'].append("bad")
            self.assertEqual(self.request("/api/extract",batch)[0],400)
            self.assertEqual(enqueue.call_count,2)

    def test_serial_and_cancel(self):
        entered, release = threading.Event(), threading.Event()
        order = []
        def runner(uid, params):
            entered.set()
            release.wait(5)
            order.append(uid)
        with patch.object(server, '_JOBS', {}), patch.object(server,'_run_job',runner):
            first = server._enqueue_job({}, False)
            self.assertTrue(entered.wait(2))
            second = server._enqueue_job({}, False)
            third = server._enqueue_job({}, False)
            try:
                self.assertEqual(server._JOBS[second]['status'],'queued')
                self.assertEqual(self.request('/api/jobs/'+second+'/cancel',{})[0],200)
                self.assertEqual(server._JOBS[second]['status'],'cancelled')
            finally:
                release.set()
                server._SERIAL.submit(lambda:None).result(timeout=5)
            self.assertEqual(order,[first,third])

    def test_library(self):
        import zipfile
        import xml.etree.ElementTree as ET
        from unittest.mock import Mock
        from hatldw import library_tools as lib
        with tempfile.TemporaryDirectory() as tmp, patch.object(server,'RUNS_DIR',Path(tmp)):
            root=Path(tmp)
            ids=['a'*12,'b'*12]
            data=dict(source_meta=dict(title="测试标题 & 资料",url="https://example.org/a"),
                      soft_subtitles=[dict(start_sec=7,end_sec=9,text="原话中文检索")],
                      keyframes=[dict(timestamp_sec=6,frame_path='image.jpg',screen_text='画面重点',visual_desc='说明')],
                      comments=[dict(content='热评',replies=[dict(content='回复')])])
            for uid in ids:
                d=root/uid
                (d/'frames').mkdir(parents=True)
                (d/'timeline.json').write_text(json.dumps(data),encoding='utf-8')
                (d/'frames/image.jpg').write_bytes(b'frame')
            self.assertEqual(len(lib.search(root,'测试标题',False)),2)
            self.assertFalse(lib.search(root,'中文',False))
            self.assertEqual(lib.search(root,'中文检索',True)[0]['sec'],7)
            self.assertEqual(len(lib.search(root,'回复',True)),2)
            self.assertEqual(self.request('/api/library/search',dict(q='画面'))[0],200)
            self.assertEqual(self.request('/api/library/open',dict(id='../'))[0],400)
            self.assertEqual(self.request('/api/library/search',{},remote=True,auth=True)[0],403)
            text=lib.render(root,ids,['subs','comments'],'md')
            self.assertEqual(text.count('原话'),2)
            self.assertNotIn('说明',text)
            self.assertIn('00:00:07,000',lib.render(root,ids[:1],['subs'],'srt'))
            book=lib.render(root,ids,['image','subs'],'epub')
            with zipfile.ZipFile(io.BytesIO(book)) as z:
                self.assertEqual(z.infolist()[0].filename,'mimetype')
                self.assertEqual(z.infolist()[0].compress_type,0)
                self.assertEqual(z.read('mimetype'),b'application/epub+zip')
                for file in ('META-INF/container.xml','content.opf','nav.xhtml','c0.xhtml','c1.xhtml'):
                    ET.fromstring(z.read(file))
                self.assertEqual(len([s for s in z.namelist() if s.endswith('.jpg')]),2)
            client=Mock()
            client.available_nodes.return_value=[]
            with self.assertRaises(ValueError):
                lib.assistant(root,ids[0],'ask','问题',client)
            client.chat_completion.assert_not_called()
            client.available_nodes.return_value=[{}]
            client.chat_completion.return_value=('答案 [00:07]','')
            result=lib.assistant(root,ids[0],'ask','问题',client)
            self.assertEqual(lib.assistant(root,ids[0],'history','',client),result)
            client.chat_completion.return_value=('答案 [00:17]','')
            with self.assertRaises(ValueError):
                lib.assistant(root,ids[0],'highlights','主题',client)
            (root/ids[0]/'timeline.json').unlink()
            self.assertEqual(len(lib.search(root,'测试标题',False)),1)

    def test_google_native_protocol(self):
        key = "AQ." + secrets.token_urlsafe(16)
        node = {"id": "google-native-test", "name": "demo", "provider": "google",
                "base_url": "https://generativelanguage.googleapis.com/v1beta/openai/",
                "model": "gemini-3.5-flash-lite", "api_key": key,
                "capabilities": ["vision"], "thinking_mode": "off", "enabled": True, "priority": 1}
        client = pool.ApiPoolClient(config_data={"nodes": [node], "global_thinking_mode": "off"})
        seen = []
        def fake_post(url, api_key_arg, payload, timeout=35.0, **kw):
            import json as _json
            seen.append((url, api_key_arg, _json.loads(_json.dumps(payload)), kw))
            return {"candidates": [{"content": {"parts": [{"text": "hidden", "thought": True}, {"text": "OK"}, {"text": "!"}]}}]}
        with patch.object(client, "_http_post_json", side_effect=fake_post):
            reply = client._call_single_node(node, [
                {"role": "system", "content": "system rule"},
                {"role": "user", "content": [
                    {"type": "text", "text": "describe"},
                    {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,QUJD"}},
                ]},
            ], thinking_mode="off", temperature=0.1, max_tokens=12)
        self.assertEqual(reply, "OK!")
        self.assertEqual(len(seen), 1)
        url, got_key, body, kw = seen[0]
        self.assertEqual(url, "https://generativelanguage.googleapis.com/v1beta/models/gemini-3.5-flash-lite:generateContent")
        self.assertEqual(got_key, key)
        self.assertIs(kw.get("use_bearer"), False)
        self.assertEqual(kw.get("headers_extra"), {"x-goog-api-key": key})
        self.assertEqual(body["systemInstruction"]["parts"][0]["text"], "system rule")
        self.assertEqual(body["contents"][0]["role"], "user")
        self.assertIn({"text": "describe"}, body["contents"][0]["parts"])
        self.assertEqual(body["contents"][0]["parts"][-1], {"inlineData": {"mimeType": "image/jpeg", "data": "QUJD"}})
        self.assertEqual(body["generationConfig"]["maxOutputTokens"], 12)
        self.assertEqual(body["generationConfig"]["thinkingConfig"], {"thinkingLevel": "minimal", "includeThoughts": False})
        self.assertEqual(pool._google_thinking_config("gemini-2.5-pro", "off")["thinkingBudget"], 0)
        self.assertEqual(pool._google_thinking_config("gemini-helium", "off")["thinkingLevel"], "minimal")
        c4 = pool._google_thinking_config("gemini-4-carbon", "off")
        self.assertEqual(c4["thinkingLevel"], "low")
        self.assertNotIn("thinkingBudget", c4)
        self.assertNotEqual(c4.get("thinkingLevel"), "minimal")

    def test_google_native_400_fallbacks(self):
        from urllib.error import HTTPError
        import json as _json
        def err400():
            box = {"error": {"code": 400, "message": "thinkingConfig unsupported", "status": "INVALID_ARGUMENT",
                   "details": [{"reason": "INVALID_ARGUMENT"}]}}
            return HTTPError("https://example.invalid", 400, "Bad Request", {},
                             io.BytesIO(_json.dumps(box).encode("utf-8")))
        def make_node(nid, model):
            return {"id": nid, "name": "demo", "provider": "google",
                    "base_url": "https://generativelanguage.googleapis.com/v1beta", "model": model,
                    "api_key": "AQ." + secrets.token_urlsafe(12), "capabilities": ["text"],
                    "thinking_mode": "off", "enabled": True, "priority": 1}
        def run_fallback(node, want_thinking):
            calls = []
            def fake_post(url, keyarg, payload, timeout=35.0, **kw):
                calls.append(_json.loads(_json.dumps(payload)))
                if len(calls) == 1:
                    raise err400()
                return {"candidates": [{"content": {"parts": [{"text": "OK"}]}}]}
            client = pool.ApiPoolClient(config_data={"nodes": [node]})
            with patch.object(client, "_http_post_json", side_effect=fake_post):
                got = client._call_single_node(node, [{"role": "user", "content": "hi"}], thinking_mode="off")
            self.assertEqual(got, "OK")
            self.assertEqual(len(calls), 2)
            return client, calls
        client3, calls3 = run_fallback(make_node("g3-fallback", "gemini-3.5-flash-lite"), True)
        self.assertEqual([c["generationConfig"]["thinkingConfig"]["thinkingLevel"] for c in calls3], ["minimal", "low"])
        self.assertIn("g3-fallback", client3._google_minimal_unsupported)
        client4, calls4 = run_fallback(make_node("g4-fallback", "gemini-4-carbon"), False)
        self.assertEqual(calls4[0]["generationConfig"]["thinkingConfig"]["thinkingLevel"], "low")
        self.assertNotIn("thinkingBudget", calls4[0]["generationConfig"]["thinkingConfig"])
        self.assertNotIn("thinkingConfig", calls4[1]["generationConfig"])
        client25, calls25 = run_fallback(make_node("g25-fallback", "gemini-2.5-pro"), True)
        self.assertEqual(calls25[0]["generationConfig"]["thinkingConfig"]["thinkingBudget"], 0)
        self.assertNotIn("thinkingConfig", calls25[1]["generationConfig"])

    def test_google_error_redaction_and_test_node(self):
        from urllib.error import HTTPError
        key = "AQ." + secrets.token_urlsafe(16)
        mail = "person" + chr(64) + "example.invalid"
        bearer = "tok" + secrets.token_urlsafe(12)
        def make_error():
            box = {"error": {"code": 403, "message": f"API key {key} rejected for {mail}; Authorization: Bearer {bearer}",
                   "status": "PERMISSION_DENIED", "details": [{"reason": "API_KEY_INVALID"}]}}
            return HTTPError("https://example.invalid", 403, "Forbidden", {},
                             io.BytesIO(json.dumps(box).encode("utf-8")))
        sample_err = make_error()
        info = pool._read_http_error(sample_err, (key,))
        sample_err.close()
        self.assertEqual(info["http_status"], 403)
        self.assertEqual(info["status"], "PERMISSION_DENIED")
        self.assertIn("API_KEY_INVALID", info["reasons"])
        flat = json.dumps(info, ensure_ascii=False)
        for bad in (key, mail, bearer, chr(64)):
            self.assertNotIn(bad, flat)
        node = {"id": "bad-node", "name": "demo", "provider": "google",
                "base_url": "https://generativelanguage.googleapis.com/v1beta", "model": "gemini-3.5-flash-lite",
                "api_key": key, "capabilities": ["text"], "thinking_mode": "off", "enabled": True, "priority": 1}
        client = pool.ApiPoolClient(config_data={"nodes": [node]})
        def bad_post(*args, **kwargs):
            raise make_error()
        with patch.object(client, "_http_post_json", side_effect=bad_post):
            res = client.test_node(node)
        self.assertFalse(res["ok"])
        self.assertEqual(res["http_status"], 403)
        self.assertEqual(res["error_reason"], "API_KEY_INVALID")
        self.assertIn("PERMISSION_DENIED", res["message"])
        for bad in (key, mail, bearer):
            self.assertNotIn(bad, json.dumps(res, ensure_ascii=False))
        with patch.object(client, "_http_post_json", side_effect=bad_post):
            content, note = client.chat_completion([{"role": "user", "content": "hi"}], capability="text", thinking_override="off")
        self.assertIsNone(content)
        self.assertIn("PERMISSION_DENIED", note)
        for bad in (key, mail, bearer):
            self.assertNotIn(bad, note)

    def test_vlm_batch_budget_uniform_sampling(self):
        from types import SimpleNamespace
        node = {"id": "v", "name": "v", "provider": "remote", "api_key": self.access,
                "base_url": "https://example.invalid", "model": "m", "capabilities": ["vision"],
                "thinking_mode": "off", "enabled": True, "priority": 1}
        client = pool.ApiPoolClient(config_data={"nodes": [node], "global_thinking_mode": "off"})
        frames = [SimpleNamespace(index=i, timestamp_str=str(i), visual_desc="", ocr_text="") for i in range(1, 83)]
        chosen = []
        calls = []
        def sheet(batch, cols, tile_w):
            chosen[:] = [f.index for f in batch]
            return b""
        def send(*args, **kwargs):
            calls.append(list(chosen))
            return json.dumps({str(i): "ok" for i in chosen})
        now = [1000.0]
        def advance(sec):
            now[0] += sec
        with patch.object(pool.time, "time", lambda: now[0]), patch.object(pool.time, "sleep", advance), \
             patch.object(video, "build_contact_sheet", sheet), patch.object(client, "_call_single_node", send):
            self.assertFalse(video.describe_with_vlm(frames, batch_size=6, pool_client=client))
            self.assertEqual(len(calls), 16)
            flat = [i for batch in calls for i in batch]
            self.assertEqual(flat, [1 + int(round(i * 81 / 63)) for i in range(64)])
            self.assertEqual(flat[0], 1)
            self.assertEqual(flat[-1], 82)
            for frame in frames:
                frame.visual_desc = ""
            calls.clear()
            self.assertFalse(video.describe_with_vlm(frames, batch_size=6, pool_client=client, max_vlm_batches=1))
            self.assertEqual(len(calls), 4)
            flat_clamped = [i for batch in calls for i in batch]
            self.assertEqual(len(flat_clamped), 16)
            self.assertEqual((flat_clamped[0], flat_clamped[-1]), (1, 82))

    def test_vlm_skip_event_partial(self):
        from types import SimpleNamespace
        node = {"id": "v", "name": "v", "provider": "remote", "api_key": self.access,
                "base_url": "https://example.invalid", "model": "m", "capabilities": ["vision"],
                "thinking_mode": "off", "enabled": True, "priority": 1}
        client = pool.ApiPoolClient(config_data={"nodes": [node], "global_thinking_mode": "off"})
        frames = [SimpleNamespace(index=i, timestamp_str=str(i), visual_desc="", ocr_text="") for i in range(1, 9)]
        ev = threading.Event()
        chosen = []
        calls = []
        def sheet(batch, cols, tile_w):
            chosen[:] = [f.index for f in batch]
            return b""
        def send(*args, **kwargs):
            calls.append(list(chosen))
            ev.set()
            return json.dumps({str(i): "ok" for i in chosen})
        events = []
        with patch.object(video, "build_contact_sheet", sheet), patch.object(client, "_call_single_node", send):
            skipped = video.describe_with_vlm(frames, batch_size=2, pool_client=client, max_vlm_batches=4,
                                                vlm_skip_event=ev, progress_cb=events.append)
        self.assertTrue(skipped)
        self.assertEqual(len(calls), 1)
        self.assertEqual(sum(bool(f.visual_desc) for f in frames), 2)
        self.assertTrue(any(e.get("vlm_skipped") for e in events))
        ev2 = threading.Event()
        ev2.set()
        frames2 = [SimpleNamespace(index=i, timestamp_str=str(i), visual_desc="", ocr_text="") for i in range(1, 5)]
        calls2 = []
        with patch.object(video, "build_contact_sheet", sheet), patch.object(client, "_call_single_node", lambda *a, **k: calls2.append(1)), \
             patch.object(video, "build_contact_sheet", sheet):
            self.assertTrue(video.describe_with_vlm(frames2, pool_client=client, vlm_skip_event=ev2))
        self.assertEqual(calls2, [])

    def test_vlm_api_contract_and_skip_routes(self):
        handler = object.__new__(server.VideoIntelHandler)
        handler.remote = False
        self.assertEqual(handler._parse_common_params({"vlm_source": "off"})["max_vlm_batches"], 16)
        self.assertEqual(handler._parse_common_params({"max_vlm_batches": 99})["max_vlm_batches"], 40)
        self.assertEqual(handler._parse_common_params({"max_vlm_batches": 1})["max_vlm_batches"], 4)
        with patch.object(server, "_enqueue_job", return_value="a" * 12) as enqueue:
            code, _, _ = self.request("/api/extract", {"video_url": "BV1JE411F741", "vlm_source": "off", "max_vlm_batches": 99})
            self.assertEqual(code, 200)
            self.assertEqual(enqueue.call_args[0][0]["max_vlm_batches"], 40)
        for idx, (post_tail, get_tail) in enumerate((("jobs", "jobs"), ("tasks", "tasks"))):
            uid = ("abcabcabcab" + str(idx + 1))
            ev = threading.Event()
            job = {"job_id": uid, "status": "running", "stage": 3, "percent": 70, "remote": False,
                   "vlm_skip_event": ev, "vlm_cooling_down": True, "can_skip_vlm": True, "vlm_skipped": False,
                   "cancel_event": threading.Event(), "logs": []}
            with patch.dict(server._JOBS, {uid: job}, clear=False):
                _, _, raw = self.request(f"/api/{get_tail}/{uid}")
                snap = json.loads(raw)
                self.assertTrue(snap["vlm_cooling_down"])
                self.assertTrue(snap["can_skip_vlm"])
                self.assertFalse(snap["vlm_skipped"])
                self.assertNotIn("vlm_skip_event", snap)
                code, _, raw = self.request(f"/api/{post_tail}/{uid}/skip-vlm", {})
                self.assertEqual(code, 200)
                self.assertTrue(ev.is_set())
                self.assertTrue(json.loads(raw)["vlm_skipped"])
                _, _, raw = self.request(f"/api/{get_tail}/{uid}")
                snap = json.loads(raw)
                self.assertTrue(snap["vlm_skipped"])
                self.assertFalse(snap["vlm_cooling_down"])
                self.assertFalse(snap["can_skip_vlm"])
        self.assertEqual(self.request("/api/jobs/ffffffffffff/skip-vlm", {})[0], 404)

    def test_vlm_error_code_cooldown_priority_and_clear(self):
        nodes = [{"id": nid, "name": nid, "provider": "remote", "api_key": "k",
                  "base_url": "https://example.invalid/v1", "model": "m",
                  "capabilities": ["vision"], "enabled": True, "priority": 1}
                 for nid in ("nc", "n429", "n402", "n403", "n401")]
        client = pool.ApiPoolClient(config_data={"nodes": nodes})
        now = [1000.0]
        with patch.object(pool.time, "time", lambda: now[0]):
            client.mark_cooldown("nc", 60, "cooldown")
            self.assertEqual(client.active_cooldown_error_code(), "cooldown")
            for nid, code in (("n429", "429"), ("n402", "402"), ("n403", "403"), ("n401", "401")):
                client.mark_cooldown(nid, 60, code)
                self.assertEqual(client.active_cooldown_error_code(), code)
            self.assertEqual(client.active_cooldown_error_code(capability="text"), "")
            client._clear_cooldown("n401")
            self.assertEqual(client.active_cooldown_error_code(), "403")
            now[0] += 61
            self.assertEqual(client.active_cooldown_error_code(), "")
            self.assertEqual(client.get_cooldowns_snapshot(), {})
        with patch.object(pool.time, "time", lambda: now[0]):
            client.mark_cooldown("nc", 60, "429")
            now[0] += 61
            with patch.object(client, "_call_single_node", return_value="ok"):
                raw, _ = client.chat_completion([{"role": "user", "content": "x"}], capability="vision")
            self.assertEqual(raw, "ok")
            self.assertEqual(client.active_cooldown_error_code(), "")

    def test_vlm_error_code_describe_fake_objects_cooling_success_and_skip(self):
        class FakePool:
            def __init__(self, waits, code, raw):
                self.waits = list(waits)
                self.code = code
                self.raw = raw
            def available_nodes(self, *args, **kwargs):
                return [{"id": "v", "name": "v", "provider": "remote",
                         "base_url": "https://example.invalid/v1", "model": "m",
                         "capabilities": ["vision"], "enabled": True, "priority": 1}]
            def next_available_wait_sec(self, *args, **kwargs):
                return self.waits.pop(0) if self.waits else 0
            def chat_completion(self, **kwargs):
                return self.raw, ("" if self.raw else "HTTP 429")
            def active_cooldown_error_code(self, *args, **kwargs):
                return self.code
        frames = [video.KeyframeItem(1, 0.0, "0:00", "x.jpg", 1, 1)]
        with patch.object(video, "build_contact_sheet", return_value=b"jpg"), \
             patch.object(video.time, "sleep", lambda _s: None):
            events = []
            video.describe_with_vlm(frames, pool_client=FakePool([2], "429", json.dumps({"1": "ok"})),
                                    progress_cb=events.append, batch_size=1)
            self.assertTrue(any(e.get("vlm_cooling_down") and e.get("vlm_error_code") == "429" for e in events))
            self.assertEqual(events[-1].get("vlm_error_code"), "")
            frames[0].visual_desc = ""
            skip_ev = threading.Event()
            skip_ev.set()
            skip_events = []
            self.assertTrue(video.describe_with_vlm(frames, pool_client=FakePool([0], "429", ""),
                                                    vlm_skip_event=skip_ev, progress_cb=skip_events.append))
            self.assertEqual(skip_events[-1].get("vlm_error_code"), "")
            frames[0].visual_desc = ""
            bad_events = []
            video.describe_with_vlm(frames, pool_client=FakePool([1000], object(), None),
                                    progress_cb=bad_events.append, max_vlm_batches=4)
            json.dumps(bad_events)
            self.assertEqual(bad_events[-1].get("vlm_error_code"), "")
        with tempfile.TemporaryDirectory() as td, \
             patch.object(video, "extract_keyframes", return_value=[video.KeyframeItem(1, 0.0, "0:00", "x.jpg", 1, 1)]), \
             patch.object(video, "build_contact_sheet", return_value=b"jpg"), \
             patch.object(video, "OpenAI", side_effect=AssertionError("must not start local model")):
            pipe_events = []
            video.run_pipeline(Path("missing.mp4"), Path(td) / "out", ocr_enabled=False, vlm_source="pool",
                               pool_client=FakePool([1000], "429", None), min_blur=0.0, asr_enabled=False,
                               progress_cb=pipe_events.append)
        ends = [e for e in pipe_events if str(e.get("message", "")).startswith("[3/4] 识图")]
        self.assertTrue(ends)
        self.assertEqual(ends[-1].get("vlm_error_code"), "429")

    def test_vlm_error_code_progress_cb_pipeline_and_snapshot(self):
        def run_case(payloads):
            job_id = secrets.token_hex(6)
            job = self._alpha7_min_job(job_id, preserve_media=False)
            def fake_download(url, out_dir, **kw):
                out = Path(out_dir)
                dl = out / "dl"
                dl.mkdir(parents=True, exist_ok=True)
                video_path = dl / "source.mp4"
                video_path.write_bytes(b"x")
                return {"dl_dir": dl, "video_path": video_path, "sub_path": None, "aid": 1,
                        "stage0_sec": 0.0, "source_meta": {"title": "t"}}
            def fake_pipeline(**kw):
                for payload in payloads:
                    kw["progress_cb"]({"stage": 3, "percent": 90, "message": "vlm",
                                       "vlm_cooling_down": True, "can_skip_vlm": True, **payload})
                return {"version": video.APP_VERSION, "ocr_backend": "cpu", "keyframes": [],
                        "vision": {"status": "failed", "reason": "x", "vlm_skipped": False},
                        "subtitles_count": 0, "markdown": "", "out_dir": str(kw["out_dir"])}
            params = {"video_url": "https://www.bilibili.com/video/BV1JE411F741", "fetch_comments": False,
                      "quality": "720p", "browser_cookies": "none", "fps": 1.0, "diff": 0.12,
                      "blur": 35.0, "batch_size": 2, "ocr_device": "cpu", "use_cls": False,
                      "vlm_url": "", "vlm_key": "x", "vlm_model": "m", "vlm_source": "pool"}
            gate = {"allow_local_vlm": True, "local_vlm_block_reason": "", "game_coexist": False}
            with tempfile.TemporaryDirectory() as td, patch.object(server, "RUNS_DIR", Path(td)), \
                 patch.object(server, "local_vision_gate", return_value=gate), \
                 patch.object(server, "download_video_with_ytdlp", side_effect=fake_download), \
                 patch.object(server, "run_pipeline", side_effect=fake_pipeline), \
                 patch.object(server, "_cleanup_stale_preserved", return_value=0), \
                 patch.dict(server._JOBS, {job_id: job}, clear=True):
                server._run_job(job_id, params)
                code, _, raw = self.request(f"/api/tasks/{job_id}")
                self.assertEqual(code, 200)
                return json.loads(raw)
        kept = run_case([{"vlm_error_code": "429"}])
        self.assertEqual(kept["vlm_error_code"], "429")
        self.assertFalse(kept["vlm_cooling_down"])
        self.assertEqual(run_case([{"vlm_error_code": "429"}, {"vlm_error_code": ""}])["vlm_error_code"], "")
        self.assertEqual(run_case([{"vlm_error_code": "429"}, {"vlm_error_code": True}])["vlm_error_code"], "")

    def test_vlm_error_code_skip_and_cancel_clear(self):
        for action in ("skip-vlm", "cancel"):
            uid = secrets.token_hex(6)
            job = self._alpha7_min_job(uid, vlm_error_code="429", vlm_cooling_down=True,
                                       can_skip_vlm=True, stage=3, percent=70)
            with patch.dict(server._JOBS, {uid: job}, clear=False):
                code, _, _ = self.request(f"/api/jobs/{uid}/{action}", {})
                self.assertEqual(code, 200, action)
                self.assertEqual(job["vlm_error_code"], "", action)
                _, _, raw = self.request(f"/api/jobs/{uid}")
                self.assertEqual(json.loads(raw)["vlm_error_code"], "", action)

    def test_ocr_screen_noise_dedup(self):
        frames = []
        for i in range(80):
            variant = "界面常驻工具提示信息拦" if i % 7 == 0 else "界面常驻工具提示信息栏"
            text = f"文件 | 编辑 | 查看 | 帮助 | {variant} | 固定菜单项 | 正文第{i+1}节 指标 {i * 13 % 97}"
            frames.append(video.KeyframeItem(i + 1, i, str(i), "", .1, 100, screen_text=text))
        stats = {}
        removed = video.dedup_cross_frame_lines(frames, stats_out=stats)
        self.assertGreater(removed, 0)
        self.assertGreater(stats["ui_fuzzy_lines_removed"], 0)
        self.assertLess(stats["ocr_screen_chars_after"], stats["ocr_screen_chars_before"] * 0.5)
        for frame in frames:
            self.assertNotIn("文件", frame.screen_text)
            self.assertIn("正文", frame.screen_text)

    def test_compact_screen_compression(self):
        noise = [
            "菜单 设置 帮助 未读消息 登录 下载 更多 点赞 关注 收藏 分享 评论 发送 搜索 首页",
            "文件 编辑 查看 帮助 窗口 终端 调试 运行 工具 插件 配置 选项 列表 网格",
            "侧栏 聊天 消息 通知 公告 活动 推荐 浏览 发现 社区 话题 关注 私信 分享",
            "菜单 帮助 设置 首页 返回 搜索 更多 选项 列表 网格 排序 刷新 保存 退出",
        ]
        frames = []
        for i in range(4):
            line = f"核心指标 第{i + 1}期 新增用户 {1200 + i * 17} 环比 {37 + i}% 转化率 {i + 3}.5%"
            frames.append(video.KeyframeItem(i + 1, float(i + 1), f"{i + 1:02d}:00", "x.jpg", .1, 100,
                                             screen_text=" | ".join(noise + [line])))
        stats = {"ocr_screen_chars_before": 2000, "ocr_screen_chars_after": 300}
        with tempfile.TemporaryDirectory() as d:
            md_path, _, md_text = video.merge_timeline_markdown(
                Path(d) / "input.mp4", frames, [video.SubtitleItem(0.0, 1.0, "官方人工字幕")], Path(d),
                comments=[], hard_subtitles=[], subtitle_source_label="官方人工软字幕", soft_is_ai=False,
                export_mode="compact", screen_stats=stats)
            full = (Path(d) / "timeline_report_full.md").read_text(encoding="utf-8")
            self.assertTrue(stats["compact_screen_compressed"])
            self.assertLess(stats["compact_screen_ocr_chars_after"], stats["compact_screen_ocr_chars_before"])
            self.assertIn("环比", md_text)
            self.assertIn(noise[0], full)
            self.assertIn("环比", full)

    def test_google_key_header_really_sent(self):
        key = "k-" + secrets.token_hex(8)
        client = pool.ApiPoolClient(config_data={})
        seen = []

        class Resp(io.BytesIO):
            def __enter__(self): return self
            def __exit__(self, *a): return False

        def fake_urlopen(req, timeout=None):
            seen.append(req)
            return Resp(b"{}")

        with patch.object(pool, "urlopen", fake_urlopen):
            client._http_post_json("https://example.invalid/x", key, {"a": 1}, use_bearer=False,
                                   headers_extra={"x-goog-api-key": key, "X-Trace": "1"})
            client._http_post_json("https://example.invalid/x", key, {"a": 1})
        google, bearer = seen
        self.assertEqual(google.unredirected_hdrs.get("X-goog-api-key"), key)
        self.assertNotIn("X-goog-api-key", google.headers)
        self.assertNotIn("Authorization", google.unredirected_hdrs)
        self.assertEqual(google.headers.get("X-trace"), "1")
        self.assertEqual(bearer.unredirected_hdrs.get("Authorization"), "Bearer " + key)


    def _alpha7_min_job(self, job_id, **extra):
        job = {
            "job_id": job_id, "logs": [], "log_seq": 0, "status": "running", "stage": 0,
            "percent": 1, "cancel_event": threading.Event(), "vlm_skip_event": threading.Event(),
            "preserve_media": True, "reuse_job_id": "", "preserved": False, "can_reconfig": False,
            "has_stage0": True, "remote": False,
        }
        job.update(extra)
        return job

    def test_alpha7_preserve_reuse_discard_flow(self):
        with tempfile.TemporaryDirectory() as d, patch.object(server, "RUNS_DIR", Path(d)), \
                patch.dict(server._JOBS, {}, clear=True), patch.object(server, "_REUSE_REFS", {}):
            old_id = "b" * 12
            job = self._alpha7_min_job(old_id)
            server._JOBS[old_id] = job

            def fake_download(url, out_dir, **kw):
                dl = Path(out_dir) / "_dl_tmp"
                dl.mkdir(parents=True, exist_ok=True)
                vp = dl / "source.mp4"
                vp.write_bytes(b"fake-video")
                sp = dl / "source.zh.srt"
                sp.write_text("1\n00:00:00,000 --> 00:00:01,000\nhi\n", encoding="utf-8")
                return {"dl_dir": dl, "video_path": vp, "sub_path": sp, "aid": 1, "stage0_sec": 0.2,
                        "source_meta": {"title": "demo", "uploader": "up", "url": "https://example.invalid/v"}}

            def fake_comments(**kw):
                return ([video.CommentItem("1", "author", 3, "comment", 0)], 0.1, "ok")

            def fake_pipeline(**kw):
                kw["cancel_event"].set()
                raise video.JobCancelledError()

            with patch.object(server, "download_video_with_ytdlp", side_effect=fake_download), \
                    patch.object(server, "fetch_bilibili_hot_comments", side_effect=fake_comments), \
                    patch.object(server, "run_pipeline", side_effect=fake_pipeline):
                server._run_job(old_id, dict(video_url="https://www.bilibili.com/video/BV1JE411F741", quality="720p", browser_cookies="none",
                                             fps=1.0, diff=0.12, blur=35.0, batch_size=4, ocr_device="cpu",
                                             use_cls=False, vlm_url="", vlm_key="lm-studio", vlm_model="qwen",
                                             auto_cleanup_video=True))
            manifest_path = Path(d) / old_id / "preserved_manifest.json"
            self.assertTrue(manifest_path.is_file())
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            self.assertEqual(manifest["video_file"], "source.mp4")
            self.assertEqual(manifest["subtitle_file"], "source.zh.srt")
            self.assertEqual(manifest["comments"][0]["content"], "comment")
            self.assertEqual(manifest["source_meta"]["title"], "demo")
            self.assertIsInstance(manifest["created_at_ms"], int)
            self.assertTrue((Path(d) / old_id / "_dl_tmp" / "source.mp4").is_file())
            self.assertTrue(job["preserved"])
            self.assertTrue(job["can_reconfig"])
            self.assertEqual([row["seq"] for row in job["logs"]], list(range(1, len(job["logs"]) + 1)))
            self.assertTrue(all(isinstance(row["ts_ms"], int) for row in job["logs"]))

            seen = []
            done = threading.Event()

            def stub_run(new_id, params):
                seen.append((new_id, params))
                with server._JOBS_LOCK:
                    j = server._JOBS[new_id]
                    j["status"] = "done"
                    j["stage"] = 4
                    j["percent"] = 100
                    server._release_reuse_ref_locked(j)
                done.set()

            with patch.object(server, "_run_job", side_effect=stub_run):
                code, _, data = self.request("/api/extract", {"reuse_job_id": old_id, "vlm_source": "off"})
                self.assertEqual(code, 200, data)
                payload = json.loads(data)
                self.assertTrue(payload["reused"])
                new_id = payload["job_id"]
                self.assertRegex(new_id, r"^[a-f0-9]{12}$")
                self.assertNotEqual(new_id, old_id)
                self.assertTrue(done.wait(5))
                new_job = server._JOBS[new_id]
                self.assertEqual(new_job["logs"][0]["seq"], 1)
                self.assertEqual(new_job["reuse_job_id"], old_id)
                self.assertTrue(new_job["has_stage0"])
                self.assertEqual(new_job["logs"][0]["stage"], 1)
                self.assertEqual(seen[0][1]["reuse_job_id"], old_id)
                self.assertEqual(server._REUSE_REFS, {})
                for bad in ("../../evil", "ABCDEF123456", "abc", "a" * 12, 123):
                    code, _, _ = self.request("/api/extract", {"reuse_job_id": bad})
                    self.assertEqual(code, 400, bad)
                code, _, _ = self.request("/api/extract", {"reuse_job_id": old_id}, remote=True, auth=True)
                self.assertEqual(code, 403)
                code, _, data = self.request("/api/jobs/" + new_id)
                snapshot = json.loads(data)
                self.assertEqual(code, 200)
                self.assertIn("preserved", snapshot)
                self.assertIn("can_reconfig", snapshot)
                self.assertNotIn("_reuse_ref_held", snapshot)
            code, _, data = self.request("/api/jobs/" + old_id + "/discard-media", {})
            self.assertEqual(code, 200, data)
            self.assertTrue(json.loads(data)["discarded"])
            self.assertFalse(manifest_path.exists())
            self.assertFalse((Path(d) / old_id / "_dl_tmp").exists())
            self.assertFalse(job["preserved"])
            code, _, data = self.request("/api/jobs/" + old_id + "/discard-media", {})
            self.assertEqual(code, 200)
            self.assertFalse(json.loads(data)["discarded"])
            job["remote"] = True
            code, _, _ = self.request("/api/jobs/" + old_id + "/discard-media", {}, remote=True, auth=True)
            self.assertEqual(code, 403)
            job["remote"] = False

    def test_alpha7_stale_preserved_cleanup_protects_active_refs(self):
        import time as _time
        now_ms = int(_time.time() * 1000)
        old_ms = now_ms - 25 * 3600 * 1000
        with tempfile.TemporaryDirectory() as d, patch.object(server, "RUNS_DIR", Path(d)), \
                patch.object(server, "_JOBS", {}), patch.object(server, "_REUSE_REFS", {}):

            def make(jid, created_ms, media_job_id=""):
                jd = Path(d) / jid
                (jd / "_dl_tmp").mkdir(parents=True, exist_ok=True)
                (jd / "_dl_tmp" / "source.mp4").write_bytes(b"video")
                manifest = {"video_file": "source.mp4", "subtitle_file": "", "comments": [], "source_meta": {},
                            "created_at_ms": created_ms}
                if media_job_id:
                    manifest["media_job_id"] = media_job_id
                (jd / "preserved_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

            stale_free, stale_ref, stale_chain, stale_root = "1" * 12, "2" * 12, "3" * 12, "4" * 12
            fresh, stale_queued = "5" * 12, "6" * 12
            make(stale_free, old_ms)
            make(stale_ref, old_ms)
            make(stale_root, old_ms)
            make(stale_chain, old_ms, media_job_id=stale_root)
            make(fresh, now_ms)
            make(stale_queued, old_ms)
            server._REUSE_REFS[stale_ref] = 1
            server._JOBS["a" * 12] = {"status": "running", "reuse_job_id": stale_chain, "_reuse_ref_held": True}
            server._JOBS["b" * 12] = {"status": "queued", "reuse_job_id": stale_queued}
            removed = server._cleanup_stale_preserved()
            self.assertEqual(removed, 1)
            self.assertFalse((Path(d) / stale_free / "preserved_manifest.json").exists())
            self.assertFalse((Path(d) / stale_free / "_dl_tmp").exists())
            for jid in (stale_ref, stale_chain, stale_root, fresh, stale_queued):
                self.assertTrue((Path(d) / jid / "preserved_manifest.json").is_file(), jid)
                self.assertTrue((Path(d) / jid / "_dl_tmp" / "source.mp4").is_file(), jid)
            code, _, _ = self.request("/api/jobs/" + stale_chain + "/discard-media", {})
            self.assertEqual(code, 409)
            server._REUSE_REFS.clear()
            server._JOBS.clear()
            code, _, data = self.request("/api/jobs/" + stale_chain + "/discard-media", {})
            self.assertEqual(code, 200, data)
            self.assertTrue(json.loads(data)["discarded"])
            self.assertFalse((Path(d) / stale_chain / "preserved_manifest.json").exists())
            self.assertTrue((Path(d) / stale_root / "_dl_tmp" / "source.mp4").is_file())

    def test_alpha7_gpu_fallback_reports_sanitized_reason(self):
        item = video.KeyframeItem(1, 0, "0", "0", 1, 1)
        events = []
        calls = {"gpu": 0, "cpu": 0}
        bad = RuntimeError("device lost at " + str(Path(tempfile.gettempdir()) / "private-model.onnx")
                           + " token=" + self.access)

        def gpu_engine(*args, **kwargs):
            def engine(img, use_cls):
                calls["gpu"] += 1
                raise bad
            return engine

        def cpu_engine(*args, **kwargs):
            def engine(img, use_cls):
                calls["cpu"] += 1
                return [([[0, 0], [4, 0], [4, 4], [0, 4]], "ok", 1.0)]
            return engine

        with patch.object(video, "_gpu_provider", return_value=("DirectML", {"device_id": "0"})), \
                patch.object(video, "_gpu_engine", side_effect=gpu_engine), \
                patch.object(video, "_create_rapidocr_engine", side_effect=cpu_engine), \
                patch.object(video, "load_image_for_ocr", return_value=video.np.zeros((8, 8, 3), dtype="uint8")):
            out = video.run_local_ocr([item], ocr_device="gpu", corner_pixel_mask=False, progress_cb=events.append, isolate_gpu=False)
        messages = " || ".join(str(e.get("message", "")) for e in events)
        self.assertIn("DirectML GPU 推理异常（RuntimeError", messages)
        self.assertIn("已从第 1 帧平滑回退至 CPU", messages)
        self.assertNotIn(str(Path(tempfile.gettempdir())), messages)
        self.assertNotIn("private-model.onnx", messages)
        self.assertNotIn(self.access, messages)
        self.assertEqual(calls, {"gpu": 1, "cpu": 1})
        self.assertEqual(out[0].ocr_text, "ok")

    def test_alpha7_log_epoch_ms_seq_across_midnight(self):
        import time as _time
        t1 = _time.mktime((2027, 1, 1, 23, 59, 59, 0, 0, -1))
        t2 = _time.mktime((2027, 1, 2, 0, 0, 1, 0, 0, -1))
        job = {"logs": [], "log_seq": 0, "stage": 0, "percent": 0}
        with patch.object(server.time, "time", side_effect=[float(t1), float(t2)]):
            server._append_log_locked(job, 1, 10, "first")
            server._append_log_locked(job, 1, 20, "second")
        first, second = job["logs"]
        self.assertEqual(first["ts"], "23:59:59")
        self.assertEqual(second["ts"], "00:00:01")
        self.assertEqual((first["seq"], second["seq"]), (1, 2))
        self.assertGreater(second["ts_ms"], first["ts_ms"])
        self.assertEqual(first["ts_ms"], int(t1 * 1000))
        self.assertEqual(second["ts_ms"], int(t2 * 1000))


    def test_alpha7_reuse_job_skips_download_and_preserves_chain(self):
        import time as _time
        with tempfile.TemporaryDirectory() as d, patch.object(server, "RUNS_DIR", Path(d)), \
                patch.object(server, "_JOBS", {}), patch.object(server, "_REUSE_REFS", {}):
            src_id, new_id = "7" * 12, "8" * 12
            src_dir = Path(d) / src_id
            dl = src_dir / "_dl_tmp"
            dl.mkdir(parents=True)
            (dl / "source.mp4").write_bytes(b"video")
            (dl / "sub.srt").write_text("1\n00:00:00,000 --> 00:00:01,000\nhi\n", encoding="utf-8")
            manifest = {"video_file": "source.mp4", "subtitle_file": "sub.srt",
                        "comments": [{"rpid": "9", "author": "a", "likes": 1, "content": "c"}],
                        "source_meta": {"title": "t"}, "created_at_ms": int(_time.time() * 1000) - 1000}
            (src_dir / "preserved_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
            job = self._alpha7_min_job(new_id, status="running", stage=1, percent=20, preserve_media=True,
                                       reuse_job_id=src_id, has_stage0=True)
            server._JOBS[new_id] = job
            seen = {}

            def fake_pipeline(**kw):
                seen.update(kw)
                kw["cancel_event"].set()
                raise video.JobCancelledError()

            with patch.object(server, "download_video_with_ytdlp",
                              side_effect=AssertionError("reuse must skip download")), \
                    patch.object(server, "fetch_bilibili_hot_comments",
                                 side_effect=AssertionError("reuse must skip comments fetch")), \
                    patch.object(server, "run_pipeline", side_effect=fake_pipeline):
                server._run_job(new_id, dict(reuse_job_id=src_id, fps=1.0, diff=0.12, blur=35.0, batch_size=4,
                                             ocr_device="cpu", use_cls=False, vlm_url="", vlm_key="k",
                                             vlm_model="m", auto_cleanup_video=True))
            self.assertEqual(Path(seen["video_path"]), dl / "source.mp4")
            self.assertEqual(Path(seen["sub_path"]), dl / "sub.srt")
            self.assertEqual(seen["comments"][0].content, "c")
            self.assertEqual(seen["source_meta"]["title"], "t")
            self.assertEqual(seen["stage0_sec"], 0.0)
            new_manifest = json.loads((Path(d) / new_id / "preserved_manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(new_manifest["media_job_id"], src_id)
            self.assertEqual(new_manifest["video_file"], "source.mp4")
            src_manifest = json.loads((src_dir / "preserved_manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(src_manifest["created_at_ms"], new_manifest["created_at_ms"])
            self.assertGreater(new_manifest["created_at_ms"], manifest["created_at_ms"])
            self.assertTrue(job["preserved"])
            self.assertTrue(job["can_reconfig"])
            self.assertTrue((dl / "source.mp4").is_file())


    def test_alpha8_pipeline_dual_tracks_original_en_metadata(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            zh = root / "source.zh-Hans.srt"
            en = root / "source.en-zh.srt"
            zh.write_text("1\n00:00:00,000 --> 00:00:01,000\n这是中文字幕内容\n", encoding="utf-8")
            en.write_text("1\n00:00:00,000 --> 00:00:01,000\nThis is the English translation subtitle\n", encoding="utf-8")
            kfs = [video.KeyframeItem(1, 0.5, "0:00", "frame.jpg", 0.1, 100.0, screen_text="画面文字保留", subtitle_text="")]
            meta = {"main_origin": "auto_orig", "main_lang": "zh-Hans", "en_origin": "auto_trans", "en_lang": "en-zh",
                    "audio_is_en": True, "audio_lang": "en"}
            with patch.object(video, "extract_keyframes", return_value=kfs):
                res = video.run_pipeline(root / "input.mp4", root / "out", zh, ocr_enabled=False, vlm_source="off",
                                         asr_enabled=False, min_blur=0.0, sub_path_en=en, soft_meta=meta,
                                         subtitle_lang_pref="original_en")
            self.assertEqual([s["text"] for s in res["soft_subtitles"]], ["这是中文字幕内容"])
            self.assertEqual([s["text"] for s in res["soft_subtitles_en"]], ["This is the English translation subtitle"])
            self.assertTrue(all(s["origin"] == "auto_orig" and s["source"] == "soft_ai" for s in res["soft_subtitles"]))
            self.assertTrue(all(s["origin"] == "auto_trans" and s["source"] == "soft_ai" for s in res["soft_subtitles_en"]))
            self.assertEqual(res["soft_meta"]["main_origin"], "auto_orig")
            self.assertEqual(res["soft_meta"]["en_origin"], "auto_trans")
            self.assertTrue(res["soft_meta"]["audio_is_en"])
            self.assertEqual(res["soft_meta"]["subtitle_lang_pref"], "original_en")
            self.assertEqual(res["soft_meta"]["subtitle_notice"], "")
            self.assertEqual(res["raw_subtitles"][0]["text"], "This is the English translation subtitle")
            self.assertEqual(res["primary_subtitle_source"], "平台 AI 软字幕")
            self.assertEqual(res["primary_subtitle_source_code"], "platform_ai")
            tj = json.loads((root / "out" / "timeline.json").read_text(encoding="utf-8"))
            self.assertEqual(tj["soft_subtitles_en"][0]["origin"], "auto_trans")
            self.assertEqual(tj["soft_meta"]["en_origin"], "auto_trans")
            self.assertEqual(tj["primary_subtitle_source_code"], "platform_ai")
            self.assertEqual(tj["soft_subtitles"][0]["origin"], "auto_orig")

    def test_alpha8_pipeline_original_en_missing_english_notice(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            zh = root / "source.zh-Hans.srt"
            zh.write_text("1\n00:00:00,000 --> 00:00:01,000\n这是中文字幕内容\n", encoding="utf-8")
            kfs = [video.KeyframeItem(1, 0.5, "0:00", "frame.jpg", 0.1, 100.0, screen_text="画面文字保留", subtitle_text="")]
            meta = {"main_origin": "manual", "main_lang": "zh-Hans", "en_origin": "", "en_lang": "",
                    "audio_is_en": True, "audio_lang": "en"}
            comments = [video.CommentItem("1", "author", 3, "comment", 0)]
            with patch.object(video, "extract_keyframes", return_value=kfs):
                res = video.run_pipeline(root / "input.mp4", root / "out", zh, ocr_enabled=False, vlm_source="off",
                                         asr_enabled=False, min_blur=0.0, soft_meta=meta, comments=comments,
                                         subtitle_lang_pref="original_en")
            self.assertEqual(res["raw_subtitles"], [])
            self.assertEqual(res["subtitles_count"], 0)
            self.assertEqual(res["primary_subtitle_source"], "暂无字幕")
            self.assertEqual(res["primary_subtitle_source_code"], "none")
            self.assertEqual(res["soft_meta"]["subtitle_notice"], "这个视频没有英文字幕")
            self.assertEqual(res["soft_subtitles"][0]["origin"], "manual")
            self.assertTrue(res["keyframes"] and res["keyframes"][0]["screen_text"] == "画面文字保留")
            self.assertEqual(res["comments_count"], 1)
            tj = json.loads((root / "out" / "timeline.json").read_text(encoding="utf-8"))
            self.assertEqual(tj["subtitles"][0]["text"], "这是中文字幕内容")
            self.assertEqual(tj["soft_meta"]["subtitle_notice"], "这个视频没有英文字幕")
            self.assertEqual(tj["primary_subtitle_source_code"], "none")

    def test_alpha8_non_chinese_manual_does_not_skip_chinese_asr(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            en = root / "manual.en.srt"
            en.write_text("1\n00:00:00,000 --> 00:00:01,000\nEnglish manual subtitle\n", encoding="utf-8")
            kfs = [video.KeyframeItem(1, 0.5, "0:00", "frame.jpg", 0.1, 100.0, screen_text="画面", subtitle_text="")]
            class FakePool:
                def available_nodes(self, capability=None):
                    return [{}] if capability == "asr" else []
            asr_subs = [{"start_sec": 0.0, "end_sec": 1.0, "text": "中文在线听写结果", "source": "asr_pool"}]
            meta = {"main_origin": "manual", "main_lang": "en", "audio_is_en": True, "audio_lang": "en"}
            with patch.object(video, "extract_keyframes", return_value=kfs), \
                    patch("hatldw.asr_router.transcribe_with_pool", return_value={"ok": True, "subtitles": asr_subs,
                                                                                 "source": "在线免费 ASR 轮换池"}):
                res = video.run_pipeline(root / "input.mp4", root / "out", en, ocr_enabled=False, vlm_source="off",
                                         pool_client=FakePool(), asr_enabled=True, min_blur=0.0, soft_meta=meta)
            self.assertEqual(res["asr"]["status"], "done")
            self.assertEqual(res["raw_subtitles"], asr_subs)
            self.assertEqual(res["primary_subtitle_source"], "在线免费 ASR 轮换池")
            self.assertEqual(res["primary_subtitle_source_code"], "asr")
            self.assertEqual(res["soft_subtitles"][0]["origin"], "manual")

    def test_alpha8_manifest_dual_tracks_roundtrip_compat(self):
        with tempfile.TemporaryDirectory() as d, patch.object(server, "RUNS_DIR", Path(d)):
            jid = "a" * 12
            dl = Path(d) / jid / "_dl_tmp"
            dl.mkdir(parents=True)
            (dl / "source.mp4").write_bytes(b"v")
            (dl / "source.zh.srt").write_text("1\n00:00:00,000 --> 00:00:01,000\n中文\n", encoding="utf-8")
            (dl / "source.en.srt").write_text("1\n00:00:00,000 --> 00:00:01,000\nEnglish\n", encoding="utf-8")
            meta = {"main_origin": "auto_orig", "main_lang": "zh", "en_origin": "auto_trans", "en_lang": "en-zh",
                    "audio_is_en": True, "audio_lang": "en", "subtitle_lang_pref": "original_en", "subtitle_notice": ""}
            server._write_preserved_manifest(Path(d) / jid, "source.mp4", "source.zh.srt", [], {"title": "t"},
                                             subtitle_file_en="source.en.srt", soft_meta=meta)
            loaded = server._load_preserved_manifest(jid)
            self.assertEqual(loaded["subtitle_file"], "source.zh.srt")
            self.assertEqual(loaded["subtitle_file_en"], "source.en.srt")
            self.assertEqual(loaded["soft_meta"]["en_origin"], "auto_trans")
            self.assertEqual(loaded["soft_meta"]["subtitle_lang_pref"], "original_en")
            old = json.loads((Path(d) / jid / "preserved_manifest.json").read_text(encoding="utf-8"))
            old.pop("subtitle_file_en")
            old.pop("soft_meta")
            (Path(d) / jid / "preserved_manifest.json").write_text(json.dumps(old), encoding="utf-8")
            loaded_old = server._load_preserved_manifest(jid)
            self.assertEqual(loaded_old["subtitle_file"], "source.zh.srt")
            self.assertEqual(loaded_old["subtitle_file_en"], "")
            self.assertEqual(loaded_old["soft_meta"], {})

    def test_alpha8_reuse_job_carries_dual_tracks_and_origins(self):
        with tempfile.TemporaryDirectory() as d, patch.object(server, "RUNS_DIR", Path(d)), \
                patch.dict(server._JOBS, {}, clear=True), patch.object(server, "_REUSE_REFS", {}):
            src_id, new_id = "9" * 12, "c" * 12
            src_dir = Path(d) / src_id
            dl = src_dir / "_dl_tmp"
            dl.mkdir(parents=True)
            (dl / "source.mp4").write_bytes(b"video")
            (dl / "source.zh.srt").write_text("1\n00:00:00,000 --> 00:00:01,000\n中文\n", encoding="utf-8")
            (dl / "source.en.srt").write_text("1\n00:00:00,000 --> 00:00:01,000\nEnglish\n", encoding="utf-8")
            meta = {"main_origin": "auto_orig", "main_lang": "zh-Hans", "en_origin": "auto_trans", "en_lang": "en-zh",
                    "audio_is_en": True, "audio_lang": "en"}
            server._write_preserved_manifest(src_dir, "source.mp4", "source.zh.srt", [], {"title": "t"},
                                             subtitle_file_en="source.en.srt", soft_meta=meta)
            job = self._alpha7_min_job(new_id, status="running", stage=1, percent=20, preserve_media=True,
                                       reuse_job_id=src_id, has_stage0=True)
            server._JOBS[new_id] = job
            seen = {}
            def fake_pipeline(**kw):
                seen.update(kw)
                kw["cancel_event"].set()
                raise video.JobCancelledError()
            with patch.object(server, "download_video_with_ytdlp", side_effect=AssertionError("reuse must skip download")), \
                    patch.object(server, "run_pipeline", side_effect=fake_pipeline):
                server._run_job(new_id, dict(reuse_job_id=src_id, fps=1.0, diff=0.12, blur=35.0, batch_size=4,
                                             ocr_device="cpu", use_cls=False, vlm_url="", vlm_key="k",
                                             vlm_model="m", auto_cleanup_video=True, subtitle_lang_pref="original_en"))
            self.assertEqual(Path(seen["sub_path"]), dl / "source.zh.srt")
            self.assertEqual(Path(seen["sub_path_en"]), dl / "source.en.srt")
            self.assertEqual(seen["soft_meta"]["main_origin"], "auto_orig")
            self.assertEqual(seen["soft_meta"]["en_origin"], "auto_trans")
            self.assertEqual(seen["subtitle_lang_pref"], "original_en")
            self.assertFalse(seen["subtitle_local_upload"])
            new_manifest = json.loads((Path(d) / new_id / "preserved_manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(new_manifest["subtitle_file"], "source.zh.srt")
            self.assertEqual(new_manifest["subtitle_file_en"], "source.en.srt")
            self.assertEqual(new_manifest["soft_meta"]["en_origin"], "auto_trans")
            self.assertEqual(new_manifest["media_job_id"], src_id)

    def test_alpha8_download_manifest_carries_dual_tracks(self):
        with tempfile.TemporaryDirectory() as d, patch.object(server, "RUNS_DIR", Path(d)), \
                patch.dict(server._JOBS, {}, clear=True):
            jid = "d" * 12
            job = self._alpha7_min_job(jid, status="running", stage=0, percent=1, preserve_media=True)
            server._JOBS[jid] = job
            def fake_download(url, out_dir, **kw):
                dl = Path(out_dir) / "_dl_tmp"
                dl.mkdir(parents=True, exist_ok=True)
                vp = dl / "source.mp4"
                vp.write_bytes(b"fake-video")
                zh = dl / "source.zh-Hans.srt"
                zh.write_text("1\n00:00:00,000 --> 00:00:01,000\n中文\n", encoding="utf-8")
                en = dl / "source.en.srt"
                en.write_text("1\n00:00:00,000 --> 00:00:01,000\nEnglish\n", encoding="utf-8")
                return {"dl_dir": dl, "video_path": vp, "sub_path": zh, "sub_path_en": en, "aid": 1,
                        "stage0_sec": 0.2, "audio_is_en": None, "audio_lang": "",
                        "soft_meta": {"main_origin": "auto_orig", "main_lang": "zh-Hans",
                                       "en_origin": "auto_trans", "en_lang": "en-zh", "audio_is_en": None, "audio_lang": ""},
                        "source_meta": {"title": "demo", "uploader": "up", "url": "https://www.bilibili.com/video/BV1JE411F741"}}
            def fake_pipeline(**kw):
                kw["cancel_event"].set()
                raise video.JobCancelledError()
            with patch.object(server, "download_video_with_ytdlp", side_effect=fake_download), \
                    patch.object(server, "fetch_bilibili_hot_comments", return_value=([], 0.0, "")), \
                    patch.object(server, "run_pipeline", side_effect=fake_pipeline):
                server._run_job(jid, dict(video_url="https://www.bilibili.com/video/BV1JE411F741", quality="720p",
                                          browser_cookies="none", fps=1.0, diff=0.12, blur=35.0, batch_size=4,
                                          ocr_device="cpu", use_cls=False, vlm_url="", vlm_key="lm-studio",
                                          vlm_model="qwen", auto_cleanup_video=True))
            manifest = json.loads((Path(d) / jid / "preserved_manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["subtitle_file"], "source.zh-Hans.srt")
            self.assertEqual(manifest["subtitle_file_en"], "source.en.srt")
            self.assertEqual(manifest["soft_meta"]["main_origin"], "auto_orig")
            self.assertEqual(manifest["soft_meta"]["en_origin"], "auto_trans")

    def test_alpha8_reextract_modes_preserve_dual_tracks_and_origins(self):
        with tempfile.TemporaryDirectory() as d, patch.object(server, "RUNS_DIR", Path(d)), \
                patch.dict(server._JOBS, {}, clear=True):
            jid = "e" * 12
            out = Path(d) / jid
            out.mkdir(parents=True)
            zh = {"start_sec": 0.0, "end_sec": 1.0, "start_str": "0:00", "end_str": "0:01", "text": "中文字幕",
                  "source": "soft_ai", "origin": "auto_orig", "lang": "zh-Hans"}
            en = {"start_sec": 0.0, "end_sec": 1.0, "start_str": "0:00", "end_str": "0:01", "text": "English subtitle",
                  "source": "soft_ai", "origin": "auto_trans", "lang": "en-zh"}
            meta = {"main_origin": "auto_orig", "main_lang": "zh-Hans", "en_origin": "auto_trans", "en_lang": "en-zh",
                    "audio_is_en": True, "audio_lang": "en", "subtitle_lang_pref": "original_en", "subtitle_notice": ""}
            timeline = {"version": "0.1.3-alpha.7", "source_meta": {"url": "https://www.bilibili.com/video/BV1JE411F741", "title": "t"},
                        "video": "video.mp4", "sub_band": [0.82, 0.98], "primary_subtitle_source": "平台 AI 软字幕",
                        "keyframes": [], "subtitles": [], "soft_subtitles": [zh], "soft_subtitles_en": [en],
                        "soft_meta": meta, "hard_subtitles": [], "asr_subtitles": [], "raw_subtitles": [en],
                        "polished_subtitles": [], "comments": []}
            (out / "timeline.json").write_text(json.dumps(timeline, ensure_ascii=False), encoding="utf-8")
            code, _, data = self.request(f"/api/jobs/{jid}/reextract-subtitles", {"mode": "hard_resplit"})
            payload = json.loads(data)
            self.assertEqual(code, 200, payload)
            self.assertEqual(payload["soft_subtitles_en"][0]["origin"], "auto_trans")
            self.assertEqual(payload["soft_subtitles"][0]["origin"], "auto_orig")
            self.assertEqual(payload["raw_subtitles"][0]["text"], "English subtitle")
            self.assertEqual(payload["primary_subtitle_source_code"], "platform_ai")
            tj = json.loads((out / "timeline.json").read_text(encoding="utf-8"))
            self.assertEqual(tj["soft_subtitles_en"][0]["origin"], "auto_trans")
            self.assertEqual(tj["soft_meta"]["subtitle_lang_pref"], "original_en")
            self.assertEqual(tj["primary_subtitle_source_code"], "platform_ai")
            zh2 = [{"start_sec": 0.0, "end_sec": 1.0, "start_str": "0:00", "end_str": "0:01", "text": "重拉中文字幕",
                    "source": "soft_ai", "origin": "auto_orig", "lang": "zh-Hans"}]
            en2 = [{"start_sec": 0.0, "end_sec": 1.0, "start_str": "0:00", "end_str": "0:01", "text": "Refetched English subtitle",
                    "source": "soft_ai", "origin": "auto_trans", "lang": "en-zh"}]
            def fake_fetch(url, out_dir, browser_cookies="none", cookies_file="", result_out=None, **kw):
                new_meta = dict(meta, main_lang="zh-Hans", en_lang="en-zh")
                if isinstance(result_out, dict):
                    result_out.update({"soft_subtitles": zh2, "soft_subtitles_en": en2, "soft_meta": new_meta, "note": "ok"})
                return zh2, "ok"
            with patch.object(server, "fetch_soft_subtitles_only", side_effect=fake_fetch):
                code, _, data = self.request(f"/api/jobs/{jid}/reextract-subtitles", {"mode": "soft"})
            payload = json.loads(data)
            self.assertEqual(code, 200, payload)
            self.assertEqual(payload["soft_subtitles"][0]["origin"], "auto_orig")
            self.assertEqual(payload["soft_subtitles_en"][0]["text"], "Refetched English subtitle")
            self.assertEqual(payload["soft_subtitles_en"][0]["origin"], "auto_trans")
            tj = json.loads((out / "timeline.json").read_text(encoding="utf-8"))
            self.assertEqual(tj["soft_subtitles_en"][0]["origin"], "auto_trans")
            self.assertEqual(tj["soft_meta"]["subtitle_lang_pref"], "original_en")
            code, _, data = self.request(f"/api/jobs/{jid}/reextract-subtitles", {"mode": "polish", "source": "soft", "use_ai_polish": False})
            payload = json.loads(data)
            self.assertEqual(code, 200, payload)
            self.assertEqual(payload["soft_subtitles_en"][0]["origin"], "auto_trans")
            self.assertEqual(payload["soft_subtitles"][0]["origin"], "auto_orig")
            tj = json.loads((out / "timeline.json").read_text(encoding="utf-8"))
            self.assertEqual(tj["soft_subtitles_en"][0]["origin"], "auto_trans")
            self.assertEqual(tj["soft_meta"]["subtitle_lang_pref"], "original_en")


if __name__=="__main__":
    unittest.main()
