"""可选的离线浏览器验收。仅拦截合成数据，绝不访问运行中的工作台。"""
from io import BytesIO
from pathlib import Path
import json
import os
import unittest

from PIL import Image, ImageDraw

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None


WEB = Path(__file__).resolve().parent / "web"
BASE = "http://127.0.0.1:17171/"
JOB = "a" * 12


def sample_image(i):
    image = Image.new("RGB", (640, 360), (16, 29 + i % 45, 54))
    draw = ImageDraw.Draw(image)
    for x in range(0, 640, 24):
        y = 110 + (x // 24 * 13 + i * 19) % 165
        draw.rounded_rectangle((x + 4, y, x + 20, 310), radius=3, fill=(67, 144, 178 + i % 60))
    draw.text((25, 30), f"Chapter {i+1:02}   /   Signal analysis", fill="white", font_size=27)
    buf = BytesIO()
    image.save(buf, format="PNG")
    return buf.getvalue()


def sample_result(frames=16, count=60):
    lines = [dict(start_sec=i * 2, end_sec=i * 2 + 1.8, text=f"片段 {i+1}   观察不同时间段的信号变化。") for i in range(count)]
    return {
        "keyframes": [dict(index=i+1, timestamp_sec=i * 6 + .5,
                           frame_url=f"/api/jobs/{JOB}/frames/{i}.png",
                           screen_text=f"Chapter {i+1:02}    Signal analysis", visual_desc="蓝色柱状图",
                           diff_score=.32, blur_score=81.6, ocr_boxes=2) for i in range(frames)],
        "primary_subtitle_source":"官方人工软字幕",
        "soft_subtitles": lines, "subtitles_count": len(lines),
        "hard_subtitles": [dict(start_sec=0, end_sec=20, text="画面字幕")],
        "polished_subtitles": [dict(start_sec=1, end_sec=6, text="整理后的字幕")],
        "markdown": "合成报告", "comments": [], "timings": {"total_sec": 12.5},
        "json_url": f"/api/jobs/{JOB}/download/timeline.json",
    }


@unittest.skipUnless(sync_playwright, "浏览器验收需已有 Playwright 与 Chrome")

def dd_value(p,sel):
    return p.evaluate("s=>document.querySelector(s).value",sel)

def pick_dd(p,sel,value):
    label=p.evaluate("([s,v])=>document.querySelector(s).options.find(o=>o.value===v).label",[sel,str(value)])
    p.locator(sel+" .vie-dd-btn").click()
    p.locator(sel+" .vie-dd-opt",has_text=label).first.click()


class BrowserReview(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch(channel="chrome", headless=True,
                                              ignore_default_args=["--hide-scrollbars"],
                                              args=["--disable-background-networking"])
        cls.report = []

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()
        print(json.dumps(cls.report))

    def mock(self, route):
        url = route.request.url
        if not url.startswith(BASE):
            route.abort()
            return
        path = url[len(BASE):].split("?")[0]
        if path in ("", "app.js", "app.css"):
            route.fulfill(path=WEB / (path or "index.html"))
        elif path == "api/health":
            route.fulfill(json={"ok": True, "version": "0.1.2-alpha.4", "ytdlp_available": True, "ocr_backend": "rapidocr", "ocr_device": "DirectML GPU"})
        elif path == "api/pool":
            route.fulfill(json={"ok": True, "nodes": [], "available_count": 1, "vision_available_count": 1})
        elif path == "api/extract":
            self.polls = 0
            self.submitted = route.request.post_data_json
            route.fulfill(json={"ok": True, "job_id": JOB})
        elif path == f"api/jobs/{JOB}":
            self.polls += 1
            running = self.polls == 1
            route.fulfill(json=dict(ok=True, status="running" if running else "done",
                                    ocr_device="CPU 4×3", percent=43 if running else 100, result=self.data,
                                    logs=[dict(ts="01:23:45", message="OCR 识别第 7/16 张")]))
        elif path.startswith(f"api/jobs/{JOB}/frames/"):
            route.fulfill(body=sample_image(int(Path(path).stem)), content_type="image/png")
        else:
            route.fulfill(status=404)

    def start(self, w, h):
        ctx = self.browser.new_context(viewport=dict(width=w, height=h), has_touch=w < 500,
                                       is_mobile=w < 500, service_workers="block")
        ctx.grant_permissions(["clipboard-read", "clipboard-write"],origin=BASE.rstrip("/"))
        self.addCleanup(ctx.close)
        page = ctx.new_page()
        page.set_default_timeout(4000)
        self.errors = []
        page.on("pageerror", lambda e: self.errors.append(str(e)))
        page.route("**/*", self.mock)
        page.goto(BASE + "?text=BV1JE411F741")
        page.wait_for_load_state("networkidle")
        page.wait_for_selector("#healthPill.is-ok")
        page.wait_for_selector("#startupCover", state="detached")
        self.data = sample_result()
        return page

    def run_job(self, p):
        p.locator("#runBtn").click()
        p.wait_for_function("document.querySelector('#progressPct').textContent==='43%'")
        p.wait_for_function("document.getElementById('logStatus').textContent.includes('7/16')")
        self.assertEqual(p.locator("#progressFill").evaluate(
            "el=>getComputedStyle(el,'::after').animationName"), "vie-progress-shine")
        p.wait_for_function("document.querySelector('#progressPct').textContent==='100%'")
        self.assertFalse(self.errors, self.errors)

    def capture(self, p, name):
        if folder := os.getenv("VIE_TEST_SHOTS"):
            p.screenshot(path=Path(folder) / (name + ".png"))

    def check_layout(self, p, width, key):
        p.evaluate("window.scrollTo(0,0)")
        p.wait_for_timeout(175)
        info = p.evaluate("""() => {
          const box = s => document.querySelector(s).getBoundingClientRect();
          const log = box('.vie-progress-strip'), screen=box('.vie-screen'), subs=box('.vie-transcript');
          const overflow = [...document.querySelectorAll('.vie-app, .vie-review, .vie-review *, .vie-results-head, .vie-progress-strip')]
            .filter(n => n.clientWidth && n.scrollWidth > n.clientWidth + 2 && n.id!=='frameRail' && getComputedStyle(n).textOverflow!=='ellipsis')
            .map(n=>n.id||String(n.className));
          const short = [...document.querySelectorAll('.vie-results-panel button, .vie-results-panel a, .vie-progress-strip button')]
            .filter(n=> n.getClientRects().length && Math.min(boxSize(n).width,boxSize(n).height)<35.99)
            .map(n=>n.id||String(n.className));
          function boxSize(n){return n.getBoundingClientRect()}
          const toolbar = box('.vie-sub-toolbar-single');
          const controls = [...document.querySelectorAll('.vie-sub-toolbar-single button,.vie-key-filter')]
            .filter(n=>n.getClientRects().length).map(boxSize);
          const controlsFit = controls.every(r=>r.left>=toolbar.left-1 && r.right<=toolbar.right+1);
          const overlap = controls.some((r,i)=>controls.slice(i+1).some(q=>
            Math.min(r.right,q.right)-Math.max(r.left,q.left)>2 && Math.min(r.bottom,q.bottom)-Math.max(r.top,q.top)>2));
          return {controlsFit,overlap,x:Math.max(0,document.documentElement.scrollWidth-document.documentElement.clientWidth),overflow,short,log:log.height,
            side:screen.right<=subs.left,below:box('#frameRail').bottom<=subs.top, flags:box('#frameRail').width};
        }""")
        self.capture(p, key)
        self.assertEqual(info["x"], 0, info)
        self.assertFalse(info["overflow"], info)
        self.assertTrue(info["controlsFit"], info)
        self.assertFalse(info["overlap"], info)
        self.assertTrue(info["below" if width < 500 else "side"], info)
        self.assertLessEqual(info["log"], 78)
        if width < 500:
            self.assertFalse(info["short"], info)
        self.report.append([key, info["log"], info["x"], info["flags"]])

    def press(self, p, selector, disabled=False):
        target = p.locator(selector).first
        target.scroll_into_view_if_needed()
        box = target.bounding_box()
        x, y = box["x"]+box["width"]/2, box["y"]+box["height"]/2
        p.mouse.move(x, y)
        p.mouse.down()
        p.wait_for_timeout(125)
        style = target.evaluate("el=>[getComputedStyle(el).filter,getComputedStyle(el).scale]")
        p.mouse.move(1,1)
        p.mouse.up()
        self.assertEqual(style, ["none","none"] if disabled else ["none", "0.975"], (selector, style))


    def test_worker_and_tabs(self):
        """真实环回源，允许 SW，三页共用浏览器上下文和合成任务。"""
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        from threading import Thread
        import mimetypes
        old, down, count = True, False, 1
        version = '0.1.2-alpha.4'
        old_worker = b"""self.oninstall=e=>e.waitUntil(caches.open('vie-shell-alpha10-v1')
          .then(c=>c.put('/',new Response('stale alpha.10'))));
          self.onactivate=e=>e.waitUntil(self.clients.claim());"""
        class Handler(BaseHTTPRequestHandler):
            def log_message(self,*args):
                pass

            def do_GET(self):
                path = self.path.split('?')[0]
                mime = 'application/json'
                if path == '/api/health':
                    if down:
                        self.send_error(503)
                        return
                    body = json.dumps(dict(ok=True, version=version, active_jobs=0, ocr_device='CPU')).encode()
                elif path == '/api/pool':
                    body = json.dumps(dict(ok=True, nodes=[], available_count=count)).encode()
                elif path == '/api/queue':
                    body = json.dumps(dict(ok=True,rows=[dict(job_id=JOB,label='合成视频',status='running',percent=42)])).encode()
                elif path == '/api/jobs/'+JOB:
                    body = b'{"ok":true,"percent":42,"status":"running"}'
                elif path == '/sw.js' and old:
                    mime,body = 'text/javascript',old_worker
                elif path == '/' and old:
                    mime,body = 'text/html',b'<title>alpha.10</title>'
                elif path in ('/','/index.html','/app.js','/app.css','/sw.js','/manifest.webmanifest','/icon-192.png','/icon-512.png'):
                    if down and path == '/':
                        self.close_connection = True
                        return
                    name = path[1:] or 'index.html'
                    mime = 'text/javascript' if name.endswith('.js') else mimetypes.guess_type(name)[0] or 'application/octet-stream'
                    body = (WEB/name).read_bytes()
                else:
                    self.send_error(404)
                    return
                self.send_response(200)
                self.send_header('Content-Type',mime+'; charset=utf-8' if mime.startswith('text/') else mime)
                self.send_header('Content-Length',str(len(body)))
                self.send_header('Cache-Control','no-store')
                self.end_headers()
                self.wfile.write(body)

        with ThreadingHTTPServer(('127.0.0.1',0),Handler) as http:
            Thread(target=http.serve_forever,daemon=True).start()
            base='http://127.0.0.1:'+str(http.server_port)+'/'
            ctx=self.browser.new_context()
            ctx.set_default_timeout(10000)
            try:
                pages=[ctx.new_page() for _ in range(3)]
                a,b,c=pages
                for page in pages:
                    page.goto(base)
                a.evaluate("async()=>{await navigator.serviceWorker.register('/sw.js');await navigator.serviceWorker.ready}")
                for page in pages:
                    page.wait_for_function('!!navigator.serviceWorker.controller')
                self.assertIn('vie-shell-alpha10-v1',a.evaluate('caches.keys()'))
                old=False
                a.evaluate("async()=>{const r=await navigator.serviceWorker.ready;await r.update()}")
                for page in pages:
                    page.wait_for_selector('#healthPill.is-ok')
                    self.assertEqual(page.inner_text('#versionBadge'),version)
                    page.wait_for_function("document.querySelector('#queueCount').textContent.trim()==='1'")
                    page.evaluate("""() => {window.checks=Promise.all(['health','pool','jobs/"""+JOB+"""']
                        .map(p=>fetch('/api/'+p).then(r=>r.json())))}""")
                for page in pages:
                    self.assertEqual(page.evaluate('window.checks')[2]['percent'],42)
                self.assertFalse([k for k in a.evaluate('caches.keys()') if k.startswith('vie-shell-')])
                self.assertIn("vie-shell-0.1.2-alpha4-v1", a.request.get(base + "sw.js").text())
                a.fill('#videoUrlInput','保留输入')
                b.reload()
                b.click('#openLibrary')
                b.wait_for_selector('#queueRows :text("42%")')
                self.assertEqual(a.input_value('#videoUrlInput'),'保留输入')
                down=True
                a.click('#healthPill')
                a.wait_for_selector('#healthPill.is-err:not(.is-ok)')
                c.goto(base)
                c.wait_for_selector('h1:text("服务离线")')
                count,down=3,False
                a.wait_for_selector('#healthPill.is-ok:not(.is-err)')
                a.wait_for_function("document.querySelector('#poolCountBadge').textContent==='3'")
                c.wait_for_selector('#healthPill.is-ok')
                self.assertEqual(a.input_value('#videoUrlInput'),'保留输入')
                version='0.1.0-alpha.20'
                a.evaluate("window.dispatchEvent(new Event('online'))")
                a.wait_for_selector('#updateShell')
                self.assertIn(version,a.inner_text('#updateShell'))
                self.assertNotEqual(a.inner_text('#versionBadge'),version)
            finally:
                ctx.close()
                http.shutdown()

    def test_library(self):
        for w,h in [(1440,900),(1280,800),(390,844)]:
            p=self.start(w,h)
            calls=[]
            def mock(route):
                path=route.request.url.split('/')[-1]
                if path=='search':
                    route.fulfill(json=dict(ok=True,rows=[dict(id=JOB,title='测试视频',kind='soft',sec=14,text='片段 8')]))
                elif path=='open':
                    route.fulfill(json=dict(ok=True,result=self.data))
                elif path=='export':
                    route.fulfill(json=dict(ok=True,text='视频字幕'))
                elif path=='assistant':
                    calls.append(route.request.post_data_json['mode'])
                    route.fulfill(json=dict(ok=True,rows=[dict(question='问题',answer='参见 [00:14]')]))
                else:
                    route.fulfill(json=dict(ok=True,rows=[]))
            p.route('**/api/library/*',mock)
            p.route('**/api/queue',mock)
            p.fill('#videoUrlInput','BV1JE411F741')
            p.press('#videoUrlInput','End')
            p.press('#videoUrlInput','Shift+Enter')
            self.assertIn('\n',p.input_value('#videoUrlInput'))
            p.keyboard.press('Control+k')
            p.fill('#query','片段')
            p.check('#deep')
            p.locator('#hits mark').first.click()
            p.wait_for_selector('#subtitlesBox mark')
            for size in (1,3,5,10):
                pick_dd(p,'#cueGroup',str(size))
                self.assertEqual(p.locator('[data-cue]').count(),60//size)
                self.assertIn('片段 60',p.inner_text('#subtitlesBox'))
            p.locator('[data-cue="1"]').click()
            self.assertIn('3.png',p.get_attribute('#frameImage','src'))
            p.click('#openLibrary')
            p.click('[data-panel="export"]')
            p.wait_for_selector('#preview:not(:empty)')
            p.click('[data-panel="ask"]')
            p.wait_for_selector('#answers .lib-link')
            self.assertEqual(calls,['history'])
            p.click('#answers .lib-link')
            self.assertFalse(self.errors,self.errors)
            p.context.close()

    def test_matrix(self):
        for w,h in [(1280,800),(1440,900),(390,844)]:
            p = self.start(w,h)
            self.run_job(p)
            self.assertEqual(p.inner_text("#healthText"), "CPU 4×3")
            self.assertGreater(p.locator("#frameSegments > .vie-frame-mark").count(), 0)
            self.assertLessEqual(p.locator("#frameSegments > .vie-frame-mark").count(), 16)
            self.assertEqual(p.locator("#frameSegments img").count(), 0)
            self.assertEqual(p.locator("[data-tab]").count(),3)
            for scheme in ("dark","light"):
                for theme in ("native","proglow"):
                    key=f"{w}-{scheme}-{theme}"
                    with self.subTest(key=key):
                        if w==390:
                            p.locator("#themeToggle").tap()
                        p.locator(f"#themeControls [data-scheme={scheme}]").click()
                        p.locator(f"#themeControls [data-texture={theme}]").click()
                        if w==390:
                            p.locator("#themeToggle").tap()
                        self.assertEqual(p.get_attribute("html","data-page-scheme"),scheme)
                        self.assertEqual(p.get_attribute("html","data-capsule-theme"),theme)
                        self.check_layout(p,w,key)
                        p.click('#openLibrary')
                        self.assertEqual(p.locator('#library').evaluate(
                            "d=>getComputedStyle(d,'::backdrop').backgroundColor"), "rgba(0, 0, 0, 0)")
                        self.assertTrue(p.locator('#library').evaluate("""d=>{
                          const y=[...document.querySelectorAll('.vie-topbar-actions > button')]
                            .filter(b=>b.getClientRects().length).map(b=>b.getBoundingClientRect().top+b.offsetHeight/2);
                          return d.scrollWidth<=d.clientWidth+1 && Math.max(...y)-Math.min(...y)<=3
                        }"""),key)
                        p.click('#libClose')
                        def geometry():
                            return p.evaluate("""() => ['.vie-results-head','#copyMdBtn','#downloadJsonBtn','#tabFrames'].map(s=>{
                              const r=document.querySelector(s).getBoundingClientRect();return [r.height,r.width,r.left,r.top+scrollY]})""")
                        copy=p.locator("#copyMdBtn")
                        copy.scroll_into_view_if_needed()
                        before=geometry()
                        copy.click()
                        p.wait_for_selector("#copyMdBtn.is-copied")
                        p.wait_for_timeout(175)
                        self.assertEqual(geometry(),before)
                        self.assertEqual(p.evaluate("navigator.clipboard.readText()"),"合成报告")
                        self.assertEqual(p.evaluate("""()=>['poolStatusDot','pillPoolDot'].map(id=>getComputedStyle(document.getElementById(id)).backgroundColor)"""),["rgb(52, 168, 83)"]*2)
                        self.assertIn("主评 25 条",p.inner_text("#pillCommentsText"))
                        self.assertNotIn("/",p.inner_text("#pillCommentsText"))
                        if w==390:
                            p.locator("#frameRail").evaluate("el=>el.closest('.vie-player').scrollIntoView()")
                            p.wait_for_timeout(120)
                            self.capture(p,key+"-review")
                            self.touch(p)
                        else:
                            for btn in ["#runBtn","#pillOcr","[data-tab=comments]","#nextFrame","#subMoreBtn","#copyMdBtn"]:
                                self.press(p,btn)
                            self.press(p,"#prevFrame",True)
                            p.locator("#openSettingsBtn").click()
                            self.press(p,"#closeSettingsBtn")
                            p.keyboard.press("Escape")
                        self.assertFalse(self.errors, self.errors)
            p.context.close()

    def touch(self, p):
        target=p.locator("#nextFrame")
        target.scroll_into_view_if_needed()
        r=target.bounding_box()
        session=p.context.new_cdp_session(p)
        session.send("Input.dispatchTouchEvent",dict(type="touchStart",touchPoints=[dict(x=r["x"]+18,y=r["y"]+18)]))
        p.wait_for_timeout(120)
        pressed=target.evaluate("el=>[getComputedStyle(el).filter,getComputedStyle(el).scale]")
        session.send("Input.dispatchTouchEvent",dict(type="touchEnd",touchPoints=[]))
        session.detach()
        self.assertEqual(pressed, ["none", "0.975"])
        p.wait_for_timeout(180)
        self.assertEqual(p.get_attribute("#frameRail","aria-valuenow"),"2")
        p.locator("#prevFrame").tap()

    def test_settings(self):
        sections=["video","subtitles","comments","vision","appearance","auth"]
        for w,h in [(1280,800),(1440,900),(390,844)]:
            p=self.start(w,h)
            for scheme in ("dark","light"):
                for texture in ("native","proglow"):
                    key=f"{w}-{scheme}-{texture}"
                    if w==390:
                        p.locator("#themeToggle").tap()
                    p.locator(f"#themeControls [data-scheme={scheme}]").click()
                    p.locator(f"#themeControls [data-texture={texture}]").click()
                    if w==390:
                        p.locator("#themeToggle").tap()
                    self.assertEqual(p.inner_text("#healthText"), "DirectML GPU")
                    self.assertTrue(p.evaluate("""() => {
                      const pill = document.querySelector('#healthPill'), r = pill.getBoundingClientRect();
                      const controls = document.querySelector('.vie-topbar-actions').getBoundingClientRect();
                      const title = document.querySelector('.vie-brand h1').getBoundingClientRect();
                      return r.width > 60 && r.right <= controls.left && r.right <= innerWidth &&
                        (r.left >= title.right || r.top >= title.bottom) && pill.scrollWidth <= pill.clientWidth + 1;
                    }"""),key)
                    p.locator("#openSettingsBtn").click()
                    d=p.locator(".vie-settings-dialog")
                    self.assertEqual(p.locator("#settingsModal").evaluate(
                        "el=>getComputedStyle(el).backgroundColor"), "rgba(0, 0, 0, 0)")
                    self.assertRegex(d.evaluate("el=>getComputedStyle(el).boxShadow"), r"0px (22|26)px (60|72)px")
                    self.assertTrue(p.locator(".vie-app").evaluate("el=>el.inert"))
                    p.mouse.move(1,1)
                    self.assertEqual(p.locator("[data-settings-tab]:visible").count(),6)
                    self.assertEqual(d.bounding_box()["width"],820 if w>760 else 374)
                    nav=p.locator(".vie-settings-nav")
                    if w>760:
                        self.assertEqual(nav.bounding_box()["width"],172)
                    for section in sections:
                        tab=p.locator(f"[data-settings-tab={section}]")
                        tab.click()
                        self.assertEqual(tab.get_attribute("aria-selected"),"true")
                        self.assertEqual(p.inner_text("#settingsSection"),tab.text_content().strip())
                        if section=="video":
                            self.assertTrue(p.locator("#ocrDevice").is_visible())
                            self.assertTrue(p.locator("#ocrClsHint").is_visible())
                        if section=="vision":
                            p.locator("[data-vlm-source=pool]").click()
                            if not p.locator(".vie-pool-card").count():
                                p.locator("#poolPresetBar button").last.click()
                            p.locator(".vie-settings-body").evaluate("n=>n.scrollTop=0")
                        p.mouse.move(1,1)
                        p.wait_for_timeout(145)
                        info=d.evaluate("""dialog=>{
                          const b=n=>n.getBoundingClientRect(), shown=s=>[...dialog.querySelectorAll(s)].filter(n=>n.getClientRects().length);
                          const pane=dialog.querySelector('[role=tabpanel]:not([hidden])');
                          const nav=dialog.querySelector('.vie-settings-nav');
                          const selectors='.vie-settings-body,.vie-settings-nav,.vie-settings-pane,.vie-group,.vie-stepper,.vie-pool-card,.vie-seg-ctrl,button,.vie-drawer-row,select';
                          const overflow=shown(selectors).filter(n=>n.scrollWidth>n.clientWidth+1).map(n=>n.id||String(n.className));
                          const rows=shown('.vie-drawer-row,.vie-stepper-tile');
                          const overlap=rows.filter(n=>b(n.firstElementChild).right>b(n.lastElementChild).left+1 && b(n.firstElementChild).bottom>b(n.lastElementChild).top+1);
                          const tabs=shown('[data-settings-tab]');
                          const out=tabs.filter(t=>b(t).left<b(nav).left||b(t).right>b(nav).right||b(t).bottom>b(nav).bottom);
                          const signature=n=>{const s=getComputedStyle(n);return [s.height,s.backgroundColor,s.borderRadius,s.boxShadow]};
                          const unique=sel=>new Set(shown(sel).map(n=>JSON.stringify(signature(n)))).size;
                          return {overflow,overlap:overlap.length,out:out.length,dialog:b(dialog).bottom<=innerHeight&&b(dialog).top>=0,
                            active:unique('.vie-seg-ctrl button.is-active'),tracks:unique('.vie-seg-ctrl'),steps:unique('.vie-stepper'),
                            h:shown('.vie-seg-ctrl,.vie-stepper').map(n=>b(n).height),x:Math.max(0,document.documentElement.scrollWidth-document.documentElement.clientWidth),
                            stray:/vie-(choice|thread)/.test(pane.textContent)};
                        }""")
                        if os.getenv("VIE_TEST_SHOTS") and ((section=="video" and w in [390,1280])
                           or (texture=="proglow" and scheme=="light" and w in [390,1280])):
                            d.screenshot(path=Path(os.environ["VIE_TEST_SHOTS"])/(key+"-"+section+".png"))
                        with self.subTest(key=key,section=section):
                            self.assertTrue(info["dialog"] and not any(info[k] for k in ("overflow","overlap","out","stray","x")),info)
                            self.assertTrue(max(info[k] for k in ("active","tracks","steps"))<=1, info)
                            self.assertTrue(all(v==(44 if w==390 else 36) for v in info["h"]),info)
                    p.keyboard.press("Home")
                    self.assertEqual(p.inner_text("#settingsSection"),"视频提取")
                    p.keyboard.press("ArrowDown")
                    self.assertEqual(p.inner_text("#settingsSection"),"字幕与导出")
                    p.keyboard.press("Escape")
                    self.assertEqual(p.evaluate("document.activeElement.id"),"openSettingsBtn")
                    self.assertFalse(self.errors,self.errors)
            p.context.close()

    def test_setting_state(self):
        p=self.start(390,844)
        p.locator("#openSettingsBtn").click()
        p.locator("[data-bili-cdn=native]").click()
        self.assertTrue(p.locator("#biliThreadsWrap").is_hidden())
        p.locator("[data-bili-cdn=cn]").click()
        self.assertTrue(p.locator("#biliThreadsWrap").is_visible())
        p.locator("[data-param=fps] button").last.tap()
        self.assertEqual(p.inner_text("#valFps"),"1.5")
        self.assertEqual(dd_value(p,'#ocrDevice'),"auto")
        self.assertFalse(p.is_checked("#ocrCls"))
        pick_dd(p,'#ocrDevice',"cpu")
        p.locator("label.vie-switch[for=ocrCls]").tap()
        p.locator('label.vie-switch[for=ocrToggle]').tap()
        self.assertTrue(p.locator("#ocrFields").is_hidden())
        p.locator("[data-settings-tab=comments]").tap()
        p.locator("[data-comment-sort=likes]").tap()
        p.reload()
        p.locator("#openSettingsBtn").click()
        self.assertEqual(p.get_attribute("[data-bili-cdn=cn]","aria-pressed"),"true")
        self.assertEqual(p.get_attribute("[data-comment-sort=likes]","aria-pressed"),"true")
        self.assertEqual(p.inner_text("#valFps"),"1.5")
        self.assertTrue(p.locator("#ocrFields").is_hidden())
        self.assertTrue(p.is_checked("#ocrCls"))
        self.assertEqual(dd_value(p,'#ocrDevice'),"cpu")
        p.locator("#resetParamsBtn").tap()
        self.assertFalse(p.is_checked("#ocrCls"))
        self.assertEqual(dd_value(p,'#ocrDevice'),"auto")
        self.assertEqual(p.inner_text("#valFps"),"1.0")
        self.assertTrue(p.locator("#ocrFields").is_visible())
        pick_dd(p,'#ocrDevice',"gpu")
        p.locator("label.vie-switch[for=ocrCls]").tap()
        p.keyboard.press("Escape")
        p.fill("#videoUrlInput", "BV1JE411F741")
        self.run_job(p)
        self.assertEqual(self.submitted["ocr_device"],"gpu")
        self.assertTrue(self.submitted["use_cls"])
        self.assertEqual(p.get_attribute("[data-comment-sort=hot]","aria-pressed"),"true")
        self.assertFalse(self.errors,self.errors)

    def test_priority_and_frame_text(self):
        p=self.start(1280,800)
        self.data["primary_subtitle_source"]="画面硬字幕优先（AI 软字幕补漏）"
        self.data["polished_subtitles"]=[]
        for row in self.data["soft_subtitles"]:
            row["source"]="soft_ai"
        for f in self.data["keyframes"]:
            f.update(screen_text="t | 图例 | 1",subtitle_text="有效字幕")
        self.run_job(p)
        self.assertEqual(p.get_attribute("[data-sub-source=hard]","aria-pressed"),"true")
        self.assertTrue(p.locator("#subVersionCtrl").is_hidden())
        summary_text=p.inner_text("#frameNoteCard")
        self.assertEqual(summary_text.count("画面文字"),1)
        self.assertNotIn("有效字幕",summary_text)
        self.assertIn("图例",p.inner_text("#frameScreenList"))
        p.locator("[data-frame-note-tab=meta]").click()
        meta_text=p.inner_text("#frameMetadata")
        self.assertIn("变化度",meta_text)
        self.assertIn("有效字幕",meta_text)

    def test_cookie_json_paste(self):
        p=self.start(1280,800)
        counts=[]
        def accept(route):
            rows=route.request.post_data_json.get("cookies",[])
            counts.append(len(rows))
            route.fulfill(json={"ok":True,"filename":"sample","sessdata_valid":False})
        p.route("**/api/cookies/import", accept)
        p.locator("#cookiesFileInput").evaluate("""n=>{
          const cb=new DataTransfer();
          cb.setData('text/plain',JSON.stringify([{domain:'.bilibili.com',name:'demo',value:'demo'}]));
          n.dispatchEvent(new ClipboardEvent('paste',{clipboardData:cb,cancelable:true}));
        }""")
        p.wait_for_timeout(300)
        self.assertEqual(counts,[1])
        self.assertNotIn("demo",dd_value(p,'#cookiesFileInput'))
        self.assertFalse(self.errors,self.errors)

    def test_startup_deadline(self):
        for slow_health in (False, True):
            with self.subTest(slow_health=slow_health):
                p = self.browser.new_page(service_workers="block")
                try:
                    p.add_init_script("""(() => {
                      localStorage.setItem('vie_prefs_v1', JSON.stringify({scheme:'light',texture:'native'}));
                      const fetchNow = window.fetch;
                      if (SLOW) window.fetch = (...args) => args[0] === '/api/health'
                        ? new Promise(resolve=>setTimeout(()=>resolve(fetchNow(...args)),1200)) : fetchNow(...args);
                      window.bootTimes = {};
                      new MutationObserver(() => {
                        const cover = document.querySelector('#startupCover');
                        if (cover) bootTimes.cover ??= {
                          light:document.documentElement.dataset.pageScheme === 'light',
                          color:getComputedStyle(cover).backgroundColor
                        };
                        if (cover?.classList.contains('is-leaving')) bootTimes.reveal ??= performance.now();
                        if (!cover && bootTimes.reveal) bootTimes.removed ??= performance.now();
                      }).observe(document,{childList:true,subtree:true,attributes:true});
                    })()""".replace("SLOW", json.dumps(slow_health)))
                    p.route("**/*", self.mock)
                    p.goto(BASE, wait_until="domcontentloaded")
                    p.wait_for_function("window.bootTimes?.removed", timeout=2500)
                    times = p.evaluate("window.bootTimes")
                    self.assertTrue(times["cover"]["light"])
                    self.assertGreaterEqual(times["reveal"], 440)
                    self.assertLess(times["removed"], 1000 if slow_health else 950)
                    self.assertFalse(p.locator(".vie-app").evaluate("el=>el.inert"))
                finally:
                    p.close()

    def test_rework_controls(self):
        p = self.start(1440, 900)
        self.data = sample_result(frames=416)
        self.run_job(p)
        self.assertEqual(p.inner_text("#metricFrames"), "416")
        prev = p.locator("#prevFrame")
        self.assertTrue(prev.is_disabled())
        self.assertTrue(prev.evaluate("""el=>{
          const s=getComputedStyle(el);
          return s.borderTopStyle==='solid' && s.borderTopColor!=='rgba(0, 0, 0, 0)' &&
            s.backgroundColor!=='rgba(0, 0, 0, 0)' && s.boxShadow==='none';
        }"""))
        shadow=p.locator(".vie-sub-line[aria-current]").evaluate("el=>getComputedStyle(el).boxShadow")
        self.assertNotEqual(shadow, "none")
        self.assertNotRegex(shadow, r"3px 0px.*inset")
        self.assertIn("分组", p.locator("#cueGroup .vie-dd-btn").inner_text())
        self.assertLessEqual(p.locator(".vie-frame-mark").count(), 16)
        rail = p.locator("#frameRail")
        rail.scroll_into_view_if_needed()
        for edge in (1, -1):
            box = rail.bounding_box()
            p.mouse.move(box["x"] + (1 if edge == 1 else box["width"] - 1), box["y"] + 14)
            p.wait_for_selector("#frameHintImage")
            hint = p.locator("#frameHint").bounding_box()
            self.assertGreaterEqual(hint["x"], box["x"] - 1)
            self.assertLessEqual(hint["x"] + hint["width"], box["x"] + box["width"] + 1)
        p.mouse.move(0, 0)
        self.assertTrue(p.locator("#frameHint").is_hidden())

        for trigger in ("#expandFrame", "#frameImage", None):
            if trigger:
                p.locator(trigger).click()
            else:
                p.keyboard.press("f")
            p.wait_for_selector("#lightbox[open]")
            p.keyboard.press("Escape")
            self.assertFalse(p.locator("#lightbox").is_visible())

        first_star = p.locator('[data-star-cue="0"]')
        first_star.click()
        self.assertEqual(first_star.get_attribute("aria-pressed"), "true")
        p.check("#onlyKeyCues")
        self.assertEqual(p.locator("[data-cue]:visible").count(), 1)
        self.assertEqual(p.locator(".vie-key-badge:visible").inner_text(), "要点")
        p.click("#copySubBtn")
        p.wait_for_selector("#copySubBtn.is-copied")
        self.assertEqual(p.evaluate("navigator.clipboard.readText()"), self.data["soft_subtitles"][0]["text"].strip())
        self.assertEqual(p.locator(".vie-frame-mark.is-key").count(), 1)
        pick_dd(p, "#cueGroup", 3)
        self.assertEqual(p.locator("[data-cue]:visible").count(), 1)
        p.locator("[data-sub-view=paragraph]").click()
        self.assertEqual(first_star.get_attribute("aria-pressed"), "true")
        first_star.click()
        self.assertTrue(p.locator("#subtitlesEmpty").is_visible())
        self.assertTrue(p.locator("#copySubBtn").is_disabled())
        p.uncheck("#onlyKeyCues")
        self.assertEqual(p.locator("[data-cue]:visible").count(), 20)
        self.assertFalse(self.errors, self.errors)

        p.click("#openSettingsBtn")
        p.locator(".vie-settings-body").scroll_into_view_if_needed()
        scrollbar = p.locator(".vie-settings-body").evaluate("""el=>({
          width:getComputedStyle(el).scrollbarWidth,
          color:getComputedStyle(el).scrollbarColor,
          custom:getComputedStyle(el,'::-webkit-scrollbar').width,
          button:getComputedStyle(el,'::-webkit-scrollbar-button').display,
          gutter:getComputedStyle(document.documentElement).scrollbarGutter
        })""")
        self.assertEqual(scrollbar, dict(width="auto", color="auto", custom="6px", button="none", gutter="stable"))
        active = p.locator("[data-settings-tab=video]")
        active.click()
        self.assertFalse(active.evaluate("el=>el.matches(':focus-visible')"))
        p.keyboard.press("ArrowDown")
        self.assertTrue(p.locator("[data-settings-tab=subtitles]").evaluate("el=>el.matches(':focus-visible')"))

    def test_seek(self):
        for w,h in [(1280,800),(390,844)]:
            p=self.start(w,h)
            self.run_job(p)
            rail=p.locator("#frameRail")
            rail.evaluate("n=>n.closest('.vie-player').scrollIntoView()")
            pos=rail.bounding_box()
            def xy(i):
                return (pos["x"]+(i+.5)*pos["width"]/16,pos["y"]+14)
            p.mouse.move(*xy(6))
            self.assertIn("#7",p.inner_text("#frameHint"))
            p.mouse.click(*xy(4))
            self.assertEqual(rail.get_attribute("aria-valuenow"),"5")
            p.mouse.move(*xy(1))
            p.mouse.down()
            p.mouse.move(*xy(14),steps=6)
            p.mouse.up()
            self.assertEqual(rail.get_attribute("aria-valuenow"),"15")
            self.assertEqual(p.get_attribute("[aria-current=true]","data-cue"),"42")
            p.wait_for_function("""()=>{const r=document.querySelector('[aria-current=true]').getBoundingClientRect();
              const b=document.querySelector('#subtitlesBox').getBoundingClientRect();
              return r.top >= b.top && r.bottom <= b.bottom && r.bottom <= innerHeight}""")
            self.capture(p,str(w)+"-seek")
            p.locator('[data-cue="43"]').click()
            self.assertEqual(rail.get_attribute("aria-valuenow"),"15")
            self.assertEqual(p.get_attribute("[aria-current=true]","data-cue"),"43")
            # floorFrameIndex: cue 3 is at 6.0s; frames are at 0.5s (#1) and 6.5s (#2) -> floors to #1
            p.locator('[data-cue="3"]').click()
            self.assertEqual(rail.get_attribute("aria-valuenow"),"1")
            self.assertTrue(p.get_attribute("#frameImage","src").endswith("/0.png"))
            # cue 4 is at 8.0s -> floors to #2 (6.5s)
            p.locator('[data-cue="4"]').click()
            self.assertEqual(rail.get_attribute("aria-valuenow"),"2")
            self.assertTrue(p.get_attribute("#frameImage","src").endswith("/1.png"))
            p.keyboard.press("ArrowRight")
            self.assertEqual(rail.get_attribute("aria-valuenow"),"3")
            p.keyboard.press("ArrowLeft")
            self.assertEqual(rail.get_attribute("aria-valuenow"),"2")
            self.assertIn("蓝色柱状图",p.inner_text("#frameDescription"))
            p.locator("[data-frame-note-tab=meta]").click()
            self.assertTrue(p.locator("#frameNoteMeta").is_visible())
            p.locator("[data-frame-note-tab=summary]").click()
            p.locator("[data-sub-view=paragraph]").click()
            p.locator('[data-cue="15"]').click()
            # cue 15 is at 30.0s; frames at 24.5s (#5) and 30.5s (#6) -> floors to #5
            self.assertEqual(rail.get_attribute("aria-valuenow"),"5")
            p.locator("[data-sub-source=hard]").click()
            self.assertIn("画面字幕",p.inner_text("#subtitlesBox"))
            self.assertTrue(p.locator("#subVersionCtrl").is_visible())
            p.locator("[data-sub-version=polished]").click()
            self.assertIn("整理后的字幕",p.inner_text("#subtitlesBox"))
            p.locator("#subMoreBtn").click()
            self.assertTrue(p.locator("#subMoreMenu").is_visible())
            self.assertTrue(p.locator("#downloadSubSrtBtn").get_attribute("href").endswith(".srt"))
            p.locator("#reextractSubBtn").click()
            self.assertTrue(p.locator("#reextractSubPanel").is_visible())
            self.assertTrue(p.locator("#subMoreMenu").is_hidden())
            p.locator("#subMoreBtn").click()
            p.locator("#polishSubBtn").click()
            self.assertTrue(p.locator("#polishSubPanel").is_visible())
            p.locator("#videoUrlInput").focus()
            p.keyboard.press("ArrowRight")
            self.assertEqual(rail.get_attribute("aria-valuenow"),"5")
            self.assertFalse(self.errors, self.errors)
            p.context.close()

    def test_log(self):
        for w,h in [(1440,900),(390,844)]:
            p = self.start(w,h)
            self.run_job(p)
            p.evaluate("window.scrollTo(0,0)")
            btn = p.locator("#toggleLogsBtn")
            box = p.locator("#logBox")
            strip = p.locator(".vie-progress-strip")
            hit = p.locator(".vie-progress-hit")
            self.assertEqual(btn.get_attribute("aria-controls"), "logBox")
            self.assertEqual(btn.text_content(), "点击展开详细日志")
            self.assertTrue(box.is_hidden())
            self.assertTrue(box.evaluate("e=>e.inert"))
            if w > 500:
                elapsed = strip.evaluate("""el=>new Promise(resolve=>{
                  const start=performance.now();
                  const observe=new MutationObserver(()=>{
                    if (!el.classList.contains('is-pull-hover')) return;
                    observe.disconnect();
                    resolve(performance.now()-start);
                  });
                  observe.observe(el,{attributes:true,attributeFilter:['class']});
                  el.dispatchEvent(new PointerEvent('pointerenter',{pointerType:'mouse'}));
                })""")
                self.assertGreaterEqual(elapsed, 159)
                self.assertLess(elapsed, 300)
                strip.dispatch_event("pointerleave", {"pointerType": "mouse"})
                self.assertFalse(strip.evaluate("e=>e.classList.contains('is-pull-hover')"))
                hit.hover()
                p.wait_for_function("document.querySelector('.vie-progress-strip .vie-disclosure-pull').getBoundingClientRect().height>0")
                btn.click()
            else:
                self.assertEqual(btn.evaluate("e=>getComputedStyle(e).opacity"), "1")
                btn.tap()
            p.wait_for_selector("#logBox")
            self.assertEqual(btn.get_attribute("aria-expanded"), "true")
            self.assertEqual(btn.text_content(), "点击收起详细日志")
            self.assertIn("7/16", box.inner_text())
            self.assertTrue(box.evaluate("e=>e.closest('.vie-progress-strip')!==null"))
            self.assertEqual(p.locator("#logDialog,.vie-log-hint").count(), 0)
            self.assertEqual(p.evaluate("window.scrollY"), 0)
            hit.click()
            p.wait_for_selector("#logBox", state="hidden")
            self.assertEqual(btn.get_attribute("aria-expanded"), "false")
            btn.focus()
            p.keyboard.press("Enter")
            p.wait_for_selector("#logBox")
            btn.focus()
            p.keyboard.press("Escape")
            p.wait_for_selector("#logBox",state="hidden")
            self.assertFalse(self.errors, self.errors)
            p.context.close()

    def test_audit_wheel_and_quick_preferences(self):
        p = self.start(1440,900)
        p.click("#pillQuality")
        p.locator("#quickPopover button", has_text="480p").click()
        p.click("#pillPreset")
        p.locator("#quickPopover button", has_text="精细").click()
        p.click("#openSettingsBtn")
        settings = p.locator(".vie-settings-body")
        self.assertEqual(p.locator(".vie-stepper").count(), 12)
        self.assertEqual(p.locator(".vie-stepper > .vie-step-wheel").count(), 12)
        p.click("[data-settings-tab=vision]")
        p.click("[data-vlm-source=pool]")
        wrap = p.locator('[data-param="vlmBatches"]')
        wrap.scroll_into_view_if_needed()
        before = settings.evaluate("el=>el.scrollTop")
        burst = wrap.evaluate("""el=>{
          const wheel = dy=>el.dispatchEvent(new WheelEvent('wheel',{deltaY:dy,bubbles:true,cancelable:true}));
          return {prevented:[wheel(-1),wheel(-300),wheel(-3000)].every(v=>!v),
            value:el.querySelector('.vie-step-val').textContent, active:el.classList.contains('is-wheel-active'),
            color:getComputedStyle(el.querySelector('.vie-step-wheel')).color};
        }""")
        self.assertTrue(burst["prevented"] and burst["active"], burst)
        self.assertEqual(burst["value"], "17")
        self.assertNotEqual(burst["color"], settings.evaluate("""el=>{
          const sample=el.querySelector('[data-param="fps"] .vie-step-wheel');
          return getComputedStyle(sample).color;
        }"""))
        p.wait_for_timeout(110)
        wrap.dispatch_event("wheel", {"deltaY": -120, "bubbles": True, "cancelable": True})
        self.assertEqual(p.inner_text("#valVlmBatches"), "18")
        self.assertEqual(settings.evaluate("el=>el.scrollTop"), before)
        p.wait_for_function("!document.querySelector('[data-param=vlmBatches]').classList.contains('is-wheel-active')")
        p.reload()
        p.wait_for_selector("#startupCover", state="detached")
        self.assertEqual(p.inner_text("#pillQualityText"), "480p")
        self.assertEqual(p.inner_text("#pillPresetText"), "精细")
        p.click("#openSettingsBtn")
        p.click("[data-settings-tab=vision]")
        self.assertEqual(p.inner_text("#valVlmBatches"), "18")
        p.mouse.click(3,3)
        self.assertTrue(p.locator("#settingsModal").is_hidden())
        self.assertFalse(p.locator(".vie-app").evaluate("el=>el.inert"))
        p.click("#openLibrary")
        p.mouse.click(3,3)
        self.assertTrue(p.locator("#library").is_hidden())
        p.fill("#videoUrlInput", "BV1JE411F741")
        self.run_job(p)
        self.assertEqual(self.submitted["max_vlm_batches"], 18)
        p.click("#openSettingsBtn")
        p.click("#resetParamsBtn")
        p.click("[data-settings-tab=vision]")
        self.assertEqual(p.locator("#valVlmBatches").text_content(), "16")
        self.assertFalse(self.errors, self.errors)

    def test_alpha4_materials_and_interaction(self):
        p = self.start(1440,900)
        self.data["keyframes"][0]["visual_desc"] = "足够长度的多行画面笔记。" * 55
        p.evaluate("""() => {
          window.statusFrames=[];
          const line=document.getElementById('logStatus');
          new MutationObserver(()=>statusFrames.push(line.textContent)).observe(line,{childList:true});
        }""")
        self.run_job(p)
        root = p.locator("html")
        self.assertIsNone(root.get_attribute("data-kbd-nav"))
        self.assertEqual(p.locator("#runBtn").evaluate("el=>getComputedStyle(el).outlineStyle"), "none")
        frames = p.evaluate("window.statusFrames")
        status = "OCR 识别第 7/16 张"
        self.assertIn(status, frames)
        self.assertTrue(any(s and s != status and status.startswith(s) for s in frames), frames)
        self.assertEqual(p.locator("#logStatus").evaluate("el=>getComputedStyle(el).transform"), "none")

        p.locator('[data-star-cue="0"]').click()
        p.click("label[for=onlyKeyCues]")
        self.assertIsNone(root.get_attribute("data-kbd-nav"))
        self.assertEqual(p.locator(".vie-key-filter .vie-switch-track").evaluate(
            "el=>getComputedStyle(el).outlineStyle"), "none")
        p.keyboard.press("Tab")
        self.assertEqual(root.get_attribute("data-kbd-nav"), "1")
        self.assertTrue(p.evaluate("""() => {
          const el=document.activeElement, s=getComputedStyle(el);
          return el.matches(':focus-visible') && s.outlineStyle==='none' && s.boxShadow.includes('0px 0px 0px 2px');
        }"""))
        p.locator('[data-star-cue="0"]').click()
        self.assertIsNone(root.get_attribute("data-kbd-nav"))
        self.assertFalse(p.locator("#onlyKeyCues").evaluate("el=>document.activeElement===el"))

        geometry=p.evaluate("""() => {
          const track=document.querySelector('.vie-key-filter .vie-switch-track');
          const dot=getComputedStyle(track,'::after');
          const y=new DOMMatrixReadOnly(dot.transform).m42;
          const mid=s=>{const r=document.querySelector(s).getBoundingClientRect();return r.top+r.height/2;};
          return {dot:Math.abs(parseFloat(dot.top)+y+parseFloat(dot.height)/2-track.offsetHeight/2),
            label:Math.abs(mid('#runBtn svg')-mid('#runBtnLabel')),
            bg:getComputedStyle(document.documentElement).backgroundColor===getComputedStyle(document.body).backgroundColor};
        }""")
        self.assertTrue(geometry["bg"])
        self.assertLessEqual(geometry["dot"],.5)
        self.assertLessEqual(geometry["label"],1)
        p.uncheck("#onlyKeyCues")
        press=p.locator("#runBtn").evaluate("""el=>{
          const before=getComputedStyle(el).color;
          el.classList.add('is-pressed');
          const s=getComputedStyle(el);
          const out=[s.filter,s.color,s.boxShadow,s.outlineStyle,before];
          el.classList.remove('is-pressed');
          return out;
        }""")
        self.assertEqual(press[0],"none")
        self.assertEqual(press[1],press[4])
        self.assertIn("inset",press[2])
        self.assertEqual(press[3],"none")

        card=p.locator("#frameNoteCard")
        card.hover()
        p.wait_for_function("document.querySelector('#frameNoteCard .vie-disclosure-pull').getBoundingClientRect().height>0")
        btn=p.locator("#frameNoteExpandBtn")
        self.assertAlmostEqual(btn.evaluate("e=>e.getBoundingClientRect().x+e.offsetWidth/2"),
            card.evaluate("e=>e.getBoundingClientRect().x+e.clientWidth/2"),delta=2)
        btn.click()
        self.assertEqual(btn.text_content(),"点击收起")
        p.wait_for_function("document.getElementById('frameNoteContent').clientHeight>113")
        btn.click()
        p.wait_for_function("document.getElementById('frameNoteContent').clientHeight<=113")
        self.assertEqual(btn.text_content(),"点击展开全部")
        self.assertTrue(p.evaluate("""() => {
          const style=s=>getComputedStyle(document.querySelector(s));
          const well=style('#videoUrlInput');
          return ['.vie-hero-mode','.vie-sub-toolbar-left','.vie-sub-toolbar-right'].every(
            s=>['backgroundColor','borderTopColor','boxShadow'].every(k=>style(s)[k]===well[k]));
        }"""))
        p.click("#openSettingsBtn")
        self.assertTrue(p.evaluate("""() => {
          const style=s=>getComputedStyle(document.querySelector(s));
          const well=style('#videoUrlInput'), input=style('#cookiesFileInput');
          return input.boxShadow===well.boxShadow && input.boxShadow.includes('inset') &&
             input.backgroundImage==='none';
        }"""))
        self.assertFalse(self.errors,self.errors)

    def test_alpha4_appearance_first_paint_and_reset(self):
        p = self.start(1440,900)
        panel=p.locator('[data-settings-pane=appearance]')
        p.click("#openSettingsBtn")
        p.click('[data-settings-tab=appearance]')
        self.assertEqual(panel.locator(".vie-stepper").count(),3)
        panel.locator('[data-scheme=light]').click()
        panel.locator('[data-texture=native]').click()
        panel.locator('[data-glow=amber]').click()
        panel.locator('[data-press-choice=glow]').click()
        p.uncheck("#progressShineToggle")
        panel.locator('[data-status-choice=instant]').click()
        panel.locator('[data-pull-choice=always]').click()
        for key in ("glassBlur","glowStrength","shadowDepth"):
            panel.locator(f'[data-param={key}] [data-dir="1"]').click()
        for attr,value in (("scheme","light"),("texture","native"),("glow","amber")):
            self.assertEqual(p.locator(f"#themeControls [data-{attr}={value}]").get_attribute("aria-pressed"),"true")
        p.add_init_script("""(() => {
          const observer=new MutationObserver(()=>{
            if (!document.getElementById('startupCover')) return;
            const r=document.documentElement;
            window.firstAppearance=[r.dataset.pageScheme,r.dataset.capsuleTheme,r.dataset.glowColor,
              r.dataset.pressStyle,r.dataset.progressShine,r.dataset.statusMotion,r.dataset.pullMode,
              r.style.getPropertyValue('--vie-glass-blur'),r.style.getPropertyValue('--vie-glow-strength'),
              r.style.getPropertyValue('--vie-shadow-depth')];
            observer.disconnect();
          });
          observer.observe(document,{subtree:true,childList:true});
        })()""")
        p.reload()
        p.wait_for_selector("#startupCover",state="detached")
        self.assertEqual(p.evaluate("window.firstAppearance"),
            ["light","native","amber","glow","off","instant","always","22px","0.7","0.7"])
        p.mouse.move(0,0)
        self.assertEqual(p.locator("#toggleLogsBtn").evaluate("el=>getComputedStyle(el).opacity"),"1")
        p.click("#openSettingsBtn")
        p.click('[data-settings-tab=appearance]')
        self.assertFalse(p.is_checked("#progressShineToggle"))
        self.assertEqual(panel.locator(".vie-step-val").all_text_contents(),["22","70","70"])
        p.click("#resetParamsBtn")
        self.assertEqual(panel.locator(".vie-step-val").all_text_contents(),["20","60","60"])
        self.assertTrue(p.is_checked("#progressShineToggle"))
        self.assertEqual(p.locator("html").get_attribute("data-pull-mode"),"hover")
        self.assertEqual(p.locator("html").get_attribute("data-page-scheme"),"dark")
        self.assertFalse(self.errors,self.errors)


    def test_alpha4_disclosure_extension_and_whole_card_click(self):
        p = self.start(1440, 900)
        self.data["keyframes"][0]["visual_desc"] = "足够长度的多行画面笔记。" * 55
        self.run_job(p)
        p.mouse.move(0, 0)
        p.wait_for_timeout(260)
        p.wait_for_function("document.getElementById('frameNoteCard').classList.contains('is-expandable')")
        self.assertEqual(p.locator("#toggleLogsBtn").evaluate("el=>[el.tagName,el.type,el.getAttribute('aria-controls')]"), ["BUTTON","button","logBox"])
        self.assertEqual(p.locator("#frameNoteExpandBtn").evaluate("el=>[el.tagName,el.type,el.getAttribute('aria-controls')]"), ["BUTTON","button","frameNoteContent"])

        def pulls():
            return p.evaluate("""() => [...document.querySelectorAll('.vie-disclosure-pull')].map(el => ({
              h: el.getBoundingClientRect().height, opacity: parseFloat(getComputedStyle(el).opacity)
            }))""")
        initial = pulls()
        self.assertEqual(len(initial), 2)
        for item in initial:
            self.assertLess(item["h"], 0.5)
        self.assertEqual(initial[0]["opacity"], 0)

        p.evaluate("""() => {
          window.__pullDelay = null;
          const strip = document.querySelector('.vie-progress-strip');
          let entered = 0;
          strip.addEventListener('pointerenter', () => { if (!entered) entered = performance.now(); }, {capture:true, once:true});
          const mo = new MutationObserver(() => {
            if (!strip.classList.contains('is-pull-hover')) return;
            window.__pullDelay = performance.now() - entered;
            mo.disconnect();
          });
          mo.observe(strip, {attributes:true, attributeFilter:['class']});
        }""")
        box = p.locator(".vie-progress-strip").bounding_box()
        p.mouse.move(box["x"] + 40, box["y"] + 12)
        p.wait_for_function("window.__pullDelay !== null")
        delay = p.evaluate("window.__pullDelay")
        self.assertGreaterEqual(delay, 159)
        self.assertLess(delay, 450)
        p.wait_for_timeout(240)
        hovered = pulls()[0]
        self.assertGreater(hovered["h"], 0)
        self.assertEqual(hovered["opacity"], 1)

        # 延伸区的空白处也属于整卡点击热区。
        pull_box = p.locator(".vie-progress-strip .vie-disclosure-pull").bounding_box()
        p.mouse.click(pull_box["x"] + 8, pull_box["y"] + pull_box["height"] / 2)
        p.wait_for_selector("#logBox", state="visible")
        self.assertIn("is-log-open", p.locator(".vie-progress-strip").get_attribute("class"))
        # 点日志文本区域不折叠，方便选中复制。
        p.locator("#logBox").click()
        self.assertIn("is-log-open", p.locator(".vie-progress-strip").get_attribute("class"))
        p.locator(".vie-progress-track").click()
        p.wait_for_function("!document.querySelector('.vie-progress-strip').classList.contains('is-log-open')")
        # 点在卡片主体也能展开
        p.locator(".vie-progress-hit").click()
        p.wait_for_function("document.querySelector('.vie-progress-strip').classList.contains('is-log-open')")
        self.assertEqual(p.locator("#toggleLogsBtn").get_attribute("aria-expanded"), "true")

        # 键盘 Enter / Space 保留
        p.locator("#toggleLogsBtn").focus()
        p.keyboard.press("Enter")
        p.wait_for_function("!document.querySelector('.vie-progress-strip').classList.contains('is-log-open')")
        p.keyboard.press("Space")
        p.wait_for_function("document.querySelector('.vie-progress-strip').classList.contains('is-log-open')")
        p.locator("#toggleLogsBtn").focus()
        p.keyboard.press("Escape")
        p.wait_for_function("!document.querySelector('.vie-progress-strip').classList.contains('is-log-open')")
        p.evaluate("document.activeElement && document.activeElement.blur()")
        p.mouse.move(0, 0)
        p.wait_for_timeout(260)
        self.assertLess(pulls()[0]["h"], 0.5)

        p.evaluate("window.getSelection()?.removeAllRanges()")
        # 直接点击当前帧笔记正文：展开，再收起。
        p.locator("#frameNoteContent").click(position={"x": 20, "y": 40})
        p.wait_for_function("document.getElementById('frameNoteContent').classList.contains('is-expanded')")
        p.wait_for_function("document.getElementById('frameNoteContent').clientHeight > 113")
        self.assertIn("is-expanded", p.locator("#frameNoteCard").get_attribute("class"))
        self.assertEqual(p.locator("#frameNoteExpandBtn").get_attribute("aria-expanded"), "true")
        p.locator("#frameNoteContent").click(position={"x": 20, "y": 40})
        p.wait_for_function("!document.getElementById('frameNoteContent').classList.contains('is-expanded')")
        p.wait_for_function("document.getElementById('frameNoteContent').clientHeight <= 113")

        # 选中文本时，click 事件不能误折叠。
        p.locator("#frameNoteContent").click(position={"x": 20, "y": 40})
        p.wait_for_function("document.getElementById('frameNoteContent').clientHeight > 113")
        p.evaluate("""() => {
          const el = document.getElementById('frameDescription');
          const range = document.createRange(); range.selectNodeContents(el);
          const sel = window.getSelection(); sel.removeAllRanges(); sel.addRange(range);
        }""")
        self.assertTrue(p.evaluate("window.getSelection().toString().length > 0"))
        p.evaluate("document.getElementById('frameNoteContent').dispatchEvent(new MouseEvent('click',{bubbles:true}))")
        self.assertTrue(p.locator("#frameNoteContent").evaluate("el=>el.classList.contains('is-expanded')"))
        p.evaluate("window.getSelection().removeAllRanges()")
        p.locator("#frameNoteContent").click(position={"x": 20, "y": 40})
        p.wait_for_function("!document.getElementById('frameNoteContent').classList.contains('is-expanded')")

        # 点分段切换钮只切 tab，不切换展开状态。
        p.locator("[data-frame-note-tab=summary]").click()
        self.assertFalse(p.locator("#frameNoteContent").evaluate("el=>el.classList.contains('is-expanded')"))
        p.locator("[data-frame-note-tab=meta]").click()
        self.assertTrue(p.locator("#frameNoteMeta").is_visible())
        p.locator("[data-frame-note-tab=summary]").click()
        self.assertTrue(p.locator("#frameNoteSummary").is_visible())
        self.assertFalse(p.locator("#frameNoteContent").evaluate("el=>el.classList.contains('is-expanded')"))

        # 保留按钮键盘 Enter / Space。
        p.locator("#frameNoteExpandBtn").focus()
        p.keyboard.press("Enter")
        p.wait_for_function("document.getElementById('frameNoteContent').classList.contains('is-expanded')")
        p.keyboard.press("Space")
        p.wait_for_function("!document.getElementById('frameNoteContent').classList.contains('is-expanded')")
        self.assertEqual(p.locator("#frameNoteExpandBtn").get_attribute("aria-expanded"), "false")
        self.assertFalse(self.errors, self.errors)

    def _alpha4_button_metrics(self, p):
        return p.locator("#runBtn").evaluate("""el => {
          const cv = document.createElement('canvas'); cv.width = cv.height = 1;
          const cx = cv.getContext('2d', {willReadFrequently: true});
          const rgb = s => { cx.clearRect(0,0,1,1); cx.fillStyle = '#000'; cx.fillStyle = s; cx.fillRect(0,0,1,1); return Array.from(cx.getImageData(0,0,1,1).data).slice(0,3); };
          const lin = v => { v /= 255; return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4); };
          const lum = c => 0.2126 * lin(c[0]) + 0.7152 * lin(c[1]) + 0.0722 * lin(c[2]);
          const s = getComputedStyle(el), bg = rgb(s.backgroundColor), fg = rgb(s.color);
          return {ratio:(Math.max(lum(bg),lum(fg))+.05)/(Math.min(lum(bg),lum(fg))+.05),
            bg, fg, chroma:Math.max.apply(null,bg)-Math.min.apply(null,bg),
            filter:s.filter, backgroundImage:s.backgroundImage, color:s.color};
        }""")

    def test_alpha4_primary_button_tonal_contrast(self):
        p = self.start(1440, 900)
        seen_light = set()
        for scheme in ("light", "dark"):
            for texture in ("native", "proglow"):
                for glow in ("blue", "green", "amber", "red"):
                    p.locator(f"#themeControls [data-scheme={scheme}]").click()
                    p.locator(f"#themeControls [data-texture={texture}]").click()
                    p.locator(f"#themeControls [data-glow={glow}]").click()
                    p.wait_for_timeout(190)
                    info = self._alpha4_button_metrics(p)
                    self.assertEqual(info["backgroundImage"], "none", (scheme, texture, glow))
                    threshold = 6.0 if scheme == "light" else 5.5
                    self.assertGreaterEqual(info["ratio"], threshold, (scheme, texture, glow, info))
                    if scheme == "light":
                        self.assertLessEqual(info["chroma"], 44, (scheme, glow, info))
                        self.assertGreaterEqual(min(info["bg"]), 200, (glow, info))
                        self.assertLessEqual(info["ratio"], 20)
                        seen_light.add(tuple(info["bg"]))
                    else:
                        self.assertGreaterEqual(info["ratio"], 5.5)
                    p.locator("#runBtn").hover()
                    p.wait_for_timeout(190)
                    hover = self._alpha4_button_metrics(p)
                    self.assertGreaterEqual(hover["ratio"], threshold, ("hover", scheme, texture, glow, hover))
                    self.assertEqual(hover["backgroundImage"], "none")
                    pressed = p.locator("#runBtn").evaluate("""async el => {
                      const before = getComputedStyle(el).color;
                      el.classList.add('is-pressed');
                      await new Promise(r => setTimeout(r, 170));
                      const s = getComputedStyle(el);
                      const out = {before, color:s.color, filter:s.filter, boxShadow:s.boxShadow};
                      el.classList.remove('is-pressed');
                      return out;
                    }""")
                    self.assertEqual(pressed["filter"], "none", (scheme, texture, glow))
                    self.assertEqual(pressed["color"], pressed["before"], (scheme, texture, glow))
                    self.assertNotEqual(pressed["color"], "rgb(255, 255, 255)", (scheme, texture, glow))
                    self.assertIn("inset", pressed["boxShadow"], (scheme, texture, glow))
                    p.mouse.move(0, 0)
                    p.wait_for_timeout(140)
        self.assertEqual(len(seen_light), 4)
        self.assertFalse(self.errors, self.errors)

    def test_alpha4_background_styles_and_first_paint(self):
        p = self.start(1440, 900)
        root = p.locator("html")
        self.assertEqual(root.get_attribute("data-bg-style"), "mesh")
        p.locator("#openSettingsBtn").click()
        p.locator("[data-settings-tab=appearance]").click()
        panel = p.locator("[data-settings-pane=appearance]")
        self.assertEqual(panel.locator("[data-bg-choice]").count(), 4)
        panel.locator("[data-scheme=light]").click()
        panel.locator("[data-texture=proglow]").click()
        sig = {}
        for style in ("mesh", "mist", "grid", "plain"):
            panel.locator(f"[data-bg-choice={style}]").click()
            p.wait_for_timeout(60)
            self.assertEqual(root.get_attribute("data-bg-style"), style)
            self.assertEqual(panel.locator(f"[data-bg-choice={style}]").get_attribute("aria-pressed"), "true")
            sig[style] = p.evaluate("""() => {
              const a=document.querySelector('.vie-ambient'), s=getComputedStyle(a), b=getComputedStyle(a,'::before');
              return {image:s.backgroundImage,color:s.backgroundColor,opacity:s.opacity,before:b.display};
            }""")
            self.assertEqual(sig[style]["opacity"], "1")
        self.assertNotEqual(sig["mesh"]["image"], sig["mist"]["image"])
        self.assertNotEqual(sig["mist"]["image"], sig["grid"]["image"])
        self.assertGreaterEqual(sig["mesh"]["image"].count("radial-gradient"), 5)
        self.assertIn("repeating-linear-gradient", sig["grid"]["image"])
        self.assertEqual(sig["plain"]["image"], "none")
        self.assertEqual(sig["plain"]["color"], p.evaluate("getComputedStyle(document.body).backgroundColor"))
        self.assertEqual(sig["plain"]["before"], "none")
        self.assertEqual(sig["mesh"]["color"], "rgb(238, 243, 250)")
        # 暗色默认网格底色
        panel.locator("[data-scheme=dark]").click()
        panel.locator("[data-bg-choice=mesh]").click()
        p.wait_for_timeout(60)
        self.assertEqual(p.evaluate("getComputedStyle(document.querySelector('.vie-ambient')).backgroundColor"), "rgb(13, 16, 22)")
        # 原生扁平模式必须回归干净素底
        panel.locator("[data-texture=native]").click()
        p.wait_for_timeout(280)
        self.assertEqual(p.evaluate("getComputedStyle(document.querySelector('.vie-ambient')).opacity"), "0")
        panel.locator("[data-texture=proglow]").click()
        p.wait_for_timeout(240)
        # 首帧预读 + 刷新持久化
        panel.locator("[data-scheme=light]").click()
        panel.locator("[data-bg-choice=grid]").click()
        p.add_init_script("""(() => {
          const observer=new MutationObserver(()=>{
            if (!document.getElementById('startupCover')) return;
            window.firstBg=[document.documentElement.dataset.bgStyle,
              document.documentElement.dataset.pageScheme,document.documentElement.dataset.capsuleTheme];
            observer.disconnect();
          });
          observer.observe(document,{subtree:true,childList:true});
        })()""")
        p.reload()
        p.wait_for_selector("#startupCover", state="detached")
        self.assertEqual(p.evaluate("window.firstBg"), ["grid", "light", "proglow"])
        self.assertEqual(root.get_attribute("data-bg-style"), "grid")
        self.assertIn("repeating-linear-gradient", p.evaluate("getComputedStyle(document.querySelector('.vie-ambient')).backgroundImage"))
        p.locator("#openSettingsBtn").click()
        p.locator("[data-settings-tab=appearance]").click()
        p.locator("#resetParamsBtn").click()
        self.assertEqual(root.get_attribute("data-bg-style"), "mesh")
        self.assertEqual(panel.locator("[data-bg-choice=mesh]").get_attribute("aria-pressed"), "true")
        self.assertFalse(self.errors, self.errors)

    def test_alpha4_local_upload_strip_alignment(self):
        for w, h in ((1440, 900), (390, 844)):
            p = self.start(w, h)
            well = p.evaluate("""() => {
              const s=getComputedStyle(document.querySelector('#videoUrlInput'));
              return {backgroundColor:s.backgroundColor,borderTopColor:s.borderTopColor,boxShadow:s.boxShadow};
            }""")
            if w < 500:
                p.locator("[data-input-mode=local]").tap()
            else:
                p.locator("[data-input-mode=local]").click()
            p.wait_for_selector("#inputPaneLocal", state="visible")
            info = p.evaluate("""() => {
              const wrap=document.querySelector('.vie-hero-local-wrap');
              const nodes=['#videoDropzone','#videoPathInput','#subDropzone'].map(s=>document.querySelector(s));
              const rs=nodes.map(n=>n.getBoundingClientRect()), cs=nodes.map(n=>getComputedStyle(n));
              return {heights:rs.map(r=>Math.round(r.height*100)/100), tops:rs.map(r=>Math.round(r.top*100)/100),
                radii:cs.map(s=>s.borderRadius), borders:cs.map(s=>s.borderTopStyle),
                bg:cs.map(s=>s.backgroundColor), shadow:cs.map(s=>s.boxShadow), border:cs.map(s=>s.borderTopColor),
                control:parseFloat(getComputedStyle(document.querySelector('.vie-hero-main')).getPropertyValue('--vie-control')),
                overflow:Math.max(0,document.documentElement.scrollWidth-document.documentElement.clientWidth,wrap.scrollWidth-wrap.clientWidth)};
            }""")
            self.assertEqual(info["heights"], [info["control"]] * 3, (w, info))
            self.assertEqual(len(set(info["radii"])), 1)
            self.assertEqual(info["radii"][0], "999px")
            self.assertEqual(info["borders"], ["solid"] * 3)
            self.assertEqual(info["bg"], [well["backgroundColor"]] * 3)
            self.assertEqual(info["shadow"], [well["boxShadow"]] * 3)
            self.assertEqual(info["border"], [well["borderTopColor"]] * 3)
            self.assertEqual(info["overflow"], 0)
            if w > 500:
                self.assertLessEqual(max(info["tops"]) - min(info["tops"]), 1, (w, info["tops"]))
                p.locator("#videoDropzone").hover()
                p.wait_for_timeout(180)
                normal = p.locator("#videoDropzone").evaluate("el=>{const s=getComputedStyle(el);return [s.borderTopStyle,s.borderTopColor];}")
                self.assertEqual(normal, ["solid", well["borderTopColor"]])
                p.locator("#videoDropzone").evaluate("el=>el.classList.add('is-dragover')")
                p.wait_for_timeout(200)
                drag = p.locator("#videoDropzone").evaluate("el=>{const s=getComputedStyle(el);return [s.borderTopStyle,s.borderTopColor];}")
                self.assertEqual(drag[0], "dashed")
                self.assertNotEqual(drag[1], normal[1])
                p.locator("#videoDropzone").evaluate("el=>el.classList.remove('is-dragover')")
            self.assertFalse(self.errors, self.errors)
            p.context.close()

    def test_vision(self):
        p=self.start(1280,800)
        for status, label in [("failed","识图失败"),("skipped","识图跳过"),("partial","识图 1/16 帧")]:
            self.data["vision"]=dict(status=status,reason="未返回描述")
            for f in self.data["keyframes"]:
                f["visual_desc"]=""
            if status=="partial":
                self.data["keyframes"][0]["visual_desc"]="实测可见的画面描述"
            self.run_job(p)
            p.wait_for_function("label=>document.getElementById('logStatus').textContent.includes(label)", arg=label)
            self.assertEqual(p.locator("#frameDescription").is_visible(),status=="partial")
        p.locator("#nextFrame").click()
        self.assertFalse(p.locator("#frameDescription").is_visible())

    def test_edges(self):
        p=self.start(390,844)
        self.data=sample_result(1,0)
        self.data.update(hard_subtitles=[],polished_subtitles=[])
        self.run_job(p)
        self.assertTrue(p.locator("#prevFrame").is_disabled() and p.locator("#nextFrame").is_disabled())
        self.assertTrue(p.locator("#subtitlesEmpty").is_visible())
        self.data=sample_result(0,20)
        self.run_job(p)
        self.assertTrue(p.locator("#frameRail").is_hidden())
        p.locator('[data-cue="5"]').click()
        self.assertEqual(p.get_attribute("[aria-current=true]","data-cue"),"5")
        self.data=sample_result(500,500)
        self.run_job(p)
        p.locator("#frameRail").press("End")
        self.assertLessEqual(p.locator("#frameSegments > .vie-frame-mark").count(), 16)
        self.assertEqual(p.locator("#frameSegments img").count(), 0)
        self.assertEqual(p.get_attribute("#frameRail","aria-valuenow"),"500")
        self.assertTrue(p.evaluate("document.documentElement.scrollWidth<=document.documentElement.clientWidth"))
        rail=p.locator("#frameRail")
        rail.scroll_into_view_if_needed()
        self.assertTrue(rail.evaluate("n=>n.scrollWidth===n.clientWidth"))
        r=rail.bounding_box()
        p.mouse.move(r["x"]+.5,r["y"]+16)
        p.mouse.down()
        self.assertEqual(rail.get_attribute("aria-valuenow"),"1")
        p.mouse.move(r["x"]+r["width"]-.5,r["y"]+16,steps=6)
        p.mouse.up()
        self.assertEqual(rail.get_attribute("aria-valuenow"),"500")
        self.capture(p,"dense")
        self.assertFalse(self.errors, self.errors)


if __name__ == "__main__":
    unittest.main()
