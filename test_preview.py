"""离线回归。只用环回端口、随机测试值与临时文件。"""
import io
import tempfile
from pathlib import Path
import api_pool as pool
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
                self.assertIn(b"vie-shell-alpha19-v1", data)
            if path.endswith("health"):
                self.assertIn("ocr_device", json.loads(data))
                self.assertEqual(json.loads(data)["version"], "0.1.0-alpha.19")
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
            video.describe_with_vlm(frames,batch_size=6,pool_client=client)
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
            video.run_local_ocr([item], ocr_device="gpu",progress_cb=events.append)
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
        import library_tools as lib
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

if __name__=="__main__":
    unittest.main()

