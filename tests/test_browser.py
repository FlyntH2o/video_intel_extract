"""可选的离线浏览器验收。仅拦截合成数据，绝不访问运行中的工作台。"""
from io import BytesIO
from pathlib import Path
import json
import os
import re
import unittest

from PIL import Image, ImageDraw, ImageStat

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None


WEB = Path(__file__).resolve().parent.parent / "src" / "hatldw" / "web"
BASE = "http://127.0.0.1:17171/"
JOB = "a" * 12


def read_css_bundle():
    entry = (WEB / "app.css").read_text(encoding="utf-8")
    names = re.findall(r'@import\s+"([^"]+)"\s+layer\([^)]+\);', entry)
    files = [WEB / name.lstrip("/") for name in names]
    return "\n".join([entry, *(path.read_text(encoding="utf-8") for path in files)])


def read_js_bundle():
    paths = [WEB / "app.js", *sorted((WEB / "modules").glob("*.js"))]
    return "\n".join(path.read_text(encoding="utf-8") for path in paths)


def wait_settled(page, timeout_ms=4000):
    """Wait for finite animations only; infinite ambient loops must never block."""
    page.evaluate("""async (timeout) => {
      await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
      const anims = document.getAnimations().filter(a =>
        (a.effect?.getComputedTiming?.()?.iterations ?? a.effect?.getTiming?.()?.iterations) !== Infinity);
      await Promise.race([
        Promise.allSettled(anims.map(a => a.finished)),
        new Promise(resolve => setTimeout(resolve, timeout)),
      ]);
      await new Promise(resolve => requestAnimationFrame(resolve));
    }""", timeout_ms)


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


RGBA_RE = re.compile(r"rgba?\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*(?:,\s*([0-9.]+))?\s*\)")
SRGB_RE = re.compile(r"color\(srgb\s+([0-9.]+)\s+([0-9.]+)\s+([0-9.]+)(?:\s*/\s*[0-9.]+)?\)")
GLOW_RGB = {"blue": (66, 133, 244), "green": (52, 168, 83), "amber": (245, 158, 11), "red": (234, 67, 53)}


def css_rgba_entries(text):
    return [(int(m.group(1)), int(m.group(2)), int(m.group(3)),
             float(m.group(4)) if m.group(4) is not None else 1.0) for m in RGBA_RE.finditer(text)]


def parse_css_color(value):
    value = value.strip()
    match = RGBA_RE.fullmatch(value)
    if match:
        return tuple(int(match.group(i)) for i in (1, 2, 3))
    match = SRGB_RE.fullmatch(value)
    if match:
        return tuple(int(round(float(match.group(i)) * 255)) for i in (1, 2, 3))
    raise AssertionError("unparsed color: %r" % value)


def relative_luminance(rgb):
    def linear(channel):
        channel = channel / 255.0
        return channel / 12.92 if channel <= 0.04045 else ((channel + 0.055) / 1.055) ** 2.4
    return .2126 * linear(rgb[0]) + .7152 * linear(rgb[1]) + .0722 * linear(rgb[2])


def contrast_on_white(rgb):
    return 1.05 / (relative_luminance(rgb) + 0.05)


def box_shadow_layers(shadow):
    return re.findall(r"rgba?\([^)]*\)\s+[^,]+?(?=,\s*rgba?\(|$)", shadow)


SHADOW_COLOR_RE = re.compile(r"rgba?\([^)]*\)|color\(srgb[^)]*\)")
HEX_COLOR_RE = re.compile(r"#([0-9a-fA-F]{6})\b")


def split_css_layers(value):
    layers, depth, start = [], 0, 0
    for i, char in enumerate(value):
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
        elif char == "," and depth == 0:
            layers.append(value[start:i].strip())
            start = i + 1
    layers.append(value[start:].strip())
    return [layer for layer in layers if layer]


def parse_box_shadow(shadow):
    if not shadow or shadow == "none":
        return []
    parsed = []
    for part in split_css_layers(shadow):
        match = SHADOW_COLOR_RE.search(part)
        if not match:
            continue
        color = match.group(0)
        rgba_match = RGBA_RE.fullmatch(color)
        if rgba_match:
            rgba = (int(rgba_match.group(1)), int(rgba_match.group(2)), int(rgba_match.group(3)),
                    float(rgba_match.group(4)) if rgba_match.group(4) is not None else 1.0)
        else:
            srgb_match = SRGB_RE.fullmatch(color)
            if not srgb_match:
                continue
            rgba = tuple(int(round(float(srgb_match.group(i)) * 255)) for i in (1, 2, 3)) + (1.0,)
        nums = [float(n) for n in re.findall(r"-?\d+(?:\.\d+)?", part.replace(color, " "))]
        parsed.append({"inset": "inset" in part, "rgba": rgba, "nums": nums, "raw": part.strip()})
    return parsed


def contrast_ratio(first, second):
    a, b = relative_luminance(first), relative_luminance(second)
    return (max(a, b) + 0.05) / (min(a, b) + 0.05)


def parse_any_color(value):
    value = value.strip()
    match = HEX_COLOR_RE.fullmatch(value)
    if match:
        raw = match.group(1)
        return tuple(int(raw[i:i + 2], 16) for i in (0, 2, 4))
    return parse_css_color(value)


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
        if path in ("", "index.html"):
            route.fulfill(path=WEB / "index.html", content_type="text/html; charset=utf-8")
        elif path == "app.css":
            route.fulfill(path=WEB / "app.css", content_type="text/css; charset=utf-8")
        elif path == "app.js":
            route.fulfill(path=WEB / "app.js", content_type="text/javascript; charset=utf-8")
        elif re.fullmatch(r"styles/[a-z0-9-]+\.css", path):
            route.fulfill(path=WEB / path, content_type="text/css; charset=utf-8")
        elif re.fullmatch(r"modules/[a-z0-9-]+\.js", path):
            route.fulfill(path=WEB / path, content_type="text/javascript; charset=utf-8")
        elif path == "api/health":
            route.fulfill(json={"ok": True, "version": "0.1.3-alpha.6", "ytdlp_available": True, "ocr_backend": "rapidocr", "ocr_device": "DirectML GPU"})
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
        self.assertEqual(style, ["none","none"] if disabled else ["none", "0.97"], (selector, style))


    def test_worker_and_tabs(self):
        """真实环回源，允许 SW，三页共用浏览器上下文和合成任务。"""
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        from threading import Thread
        import mimetypes
        old, down, count = True, False, 1
        version = '0.1.3-alpha.6'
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
                elif path in ('/','/index.html','/app.js','/app.css','/sw.js','/manifest.webmanifest','/icon-192.png','/icon-512.png') or re.fullmatch(r'/(?:styles/[a-z0-9-]+\.css|modules/[a-z0-9-]+\.js)', path):
                    if down and path == '/':
                        self.close_connection = True
                        return
                    name = path[1:] or 'index.html'
                    if name.startswith('styles/'):
                        mime = 'text/css'
                    elif name.endswith('.js'):
                        mime = 'text/javascript'
                    else:
                        mime = mimetypes.guess_type(name)[0] or 'application/octet-stream'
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
                self.assertIn("vie-shell-0.1.3-alpha6-v1", a.request.get(base + "sw.js").text())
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
                        self.assertEqual(p.evaluate("""()=>['poolStatusDot','pillPoolDot'].map(id=>getComputedStyle(document.getElementById(id)).backgroundColor)"""),["rgb(74, 222, 128)" if scheme=="dark" else "rgb(22, 163, 74)"]*2)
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
        self.assertEqual(pressed, ["none", "0.97"])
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
                    p.wait_for_timeout(240)
                    self.assertEqual(p.locator("#settingsModal").evaluate(
                        "el=>getComputedStyle(el).backgroundColor"), "rgba(0, 0, 0, 0)")
                    shadow = d.evaluate("el=>getComputedStyle(el).boxShadow")
                    self.assertIn("0px 24px 60px", shadow)
                    self.assertIn("inset", shadow)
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
                sbox = strip.bounding_box()
                p.mouse.move(sbox["x"] + 24, sbox["y"] + 8)
                p.wait_for_timeout(170)
                self.assertFalse(strip.evaluate("e=>e.classList.contains('is-pull-hover')"))
                p.wait_for_function("document.querySelector('.vie-progress-strip').classList.contains('is-pull-hover')")
                p.mouse.move(0, 0)
                p.wait_for_timeout(100)
                self.assertTrue(strip.evaluate("e=>e.classList.contains('is-pull-hover')"))
                p.wait_for_function("!document.querySelector('.vie-progress-strip').classList.contains('is-pull-hover')")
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
        self.assertEqual(p.locator(".vie-stepper").count(), 14)
        self.assertEqual(p.locator(".vie-stepper > .vie-step-wheel").count(), 14)
        p.click("[data-settings-tab=vision]")
        p.click("[data-vlm-source=pool]")
        wrap = p.locator('[data-param="vlmBatches"]')
        wrap.scroll_into_view_if_needed()
        before = settings.evaluate("el=>el.scrollTop")
        rest = wrap.evaluate("el=>getComputedStyle(el.querySelector('.vie-step-wheel')).color")
        def arm_listener():
            p.evaluate("""() => {
              window.__wheelEnter = 0;
              document.querySelector('[data-param="vlmBatches"]').addEventListener('mouseenter',
                () => { window.__wheelEnter = performance.now(); }, {once:true});
            }""")
        def wheel(step=-300):
            return wrap.evaluate("""(el,dy)=>{
              const t = performance.now() - window.__wheelEnter;
              const ok = el.dispatchEvent(new WheelEvent('wheel',{deltaY:dy,bubbles:true,cancelable:true}));
              return {t, prevented:!ok, value:el.querySelector('.vie-step-val').textContent,
                active:el.classList.contains('is-wheel-active')};
            }""", step)
        arm_listener()
        wrap.hover()
        p.wait_for_timeout(40)
        hover = wrap.evaluate("el=>({ready:el.classList.contains('is-wheel-ready'),hover:el.classList.contains('is-wheel-hover'),color:getComputedStyle(el.querySelector('.vie-step-wheel')).color})")
        self.assertFalse(hover["ready"], hover)
        self.assertFalse(hover["hover"], hover)
        self.assertEqual(hover["color"], rest, hover)
        p.wait_for_timeout(80)
        early = wheel()
        self.assertLess(early["t"], 200, early)
        self.assertFalse(early["prevented"], early)
        self.assertEqual(early["value"], "16")
        self.assertFalse(early["active"])
        p.mouse.move(0, 0)
        p.wait_for_timeout(40)
        arm_listener()
        wrap.hover()
        p.wait_for_timeout(238)
        mid = wheel()
        self.assertGreaterEqual(mid["t"], 220, mid)
        self.assertLess(mid["t"], 300, mid)
        self.assertFalse(mid["prevented"], mid)
        self.assertEqual(mid["value"], "16")
        p.wait_for_timeout(100)
        accepted = wheel()
        self.assertGreaterEqual(accepted["t"], 320, accepted)
        self.assertTrue(accepted["prevented"], accepted)
        self.assertEqual(accepted["value"], "17")
        self.assertTrue(accepted["active"], accepted)
        during = wheel()
        self.assertTrue(during["prevented"], during)
        self.assertEqual(during["value"], "17")
        p.wait_for_timeout(230)
        second = wheel()
        self.assertTrue(second["prevented"], second)
        self.assertEqual(second["value"], "18")
        p.wait_for_timeout(250)
        self.assertTrue(wrap.evaluate("el=>el.classList.contains('is-wheel-active')"))
        p.wait_for_function("!document.querySelector('[data-param=vlmBatches]').classList.contains('is-wheel-active')")
        self.assertEqual(settings.evaluate("el=>el.scrollTop"), before)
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
        self.assertAlmostEqual(btn.evaluate("e=>{const r=e.getBoundingClientRect();return r.x+r.width/2}"),
            card.evaluate("e=>{const r=e.getBoundingClientRect();return r.x+r.width/2}"),delta=2)
        btn.click()
        self.assertEqual(btn.text_content(),"点击收起")
        p.wait_for_function("document.getElementById('frameNoteContent').clientHeight>113")
        btn.click()
        p.wait_for_function("document.getElementById('frameNoteContent').clientHeight<=113")
        self.assertEqual(btn.text_content(),"点击展开全部")
        self.assertTrue(p.evaluate("""() => {
          const style=s=>getComputedStyle(document.querySelector(s));
          const well=style('#inputPaneUrl');
          return ['backgroundColor','borderTopColor','boxShadow'].every(k=>style('.vie-hero-mode')[k]===well[k]);
        }"""))
        p.click("#openSettingsBtn")
        self.assertTrue(p.evaluate("""() => {
          const style=s=>getComputedStyle(document.querySelector(s));
          const well=style('#inputPaneUrl'), input=style('#cookiesFileInput');
          return input.boxShadow===well.boxShadow && input.boxShadow.includes('inset') &&
             input.backgroundImage==='none';
        }"""))
        self.assertFalse(self.errors,self.errors)

    def test_alpha4_appearance_first_paint_and_reset(self):
        p = self.start(1440,900)
        panel=p.locator('[data-settings-pane=appearance]')
        p.click("#openSettingsBtn")
        p.click('[data-settings-tab=appearance]')
        self.assertEqual(panel.locator(".vie-stepper").count(),5)
        panel.locator('[data-scheme=light]').click()
        panel.locator('[data-texture=native]').click()
        panel.locator('[data-glow=amber]').click()
        panel.locator('[data-press-choice=glow]').click()
        p.uncheck("#progressShineToggle")
        panel.locator('[data-status-choice=instant]').click()
        panel.locator('[data-pull-choice=always]').click()
        for key, direction, times in (("glassBlur", 1, 1), ("glowStrengthLight", 1, 1),
                                      ("glowStrengthDark", 1, 1), ("surfaceShadowDepth", -1, 2),
                                      ("shadowDepth", 1, 1)):
            for _ in range(times):
                panel.locator(f'[data-param={key}] [data-dir="{direction}"]').click()
        for attr,value in (("scheme","light"),("texture","native"),("glow","amber")):
            self.assertEqual(p.locator(f"#themeControls [data-{attr}={value}]").get_attribute("aria-pressed"),"true")
        p.add_init_script("""(() => {
          const observer=new MutationObserver(()=>{
            if (!document.getElementById('startupCover')) return;
            const r=document.documentElement;
            window.firstAppearance=[r.dataset.pageScheme,r.dataset.capsuleTheme,r.dataset.glowColor,
              r.dataset.pressStyle,r.dataset.progressShine,r.dataset.statusMotion,r.dataset.pullMode,
              r.style.getPropertyValue('--vie-glass-blur'),r.style.getPropertyValue('--vie-glow-strength'),
              r.style.getPropertyValue('--vie-glow-strength-light'),r.style.getPropertyValue('--vie-glow-strength-dark'),
              r.style.getPropertyValue('--vie-surface-shadow-depth'),r.style.getPropertyValue('--vie-shadow-depth')];
            observer.disconnect();
          });
          observer.observe(document,{subtree:true,childList:true});
        })()""")
        p.reload()
        p.wait_for_selector("#startupCover",state="detached")
        self.assertEqual(p.evaluate("window.firstAppearance"),
            ["light","native","amber","glow","off","instant","always","22px","","0.95","0.6","0.8","0.7"])
        p.mouse.move(0,0)
        self.assertEqual(p.locator("#toggleLogsBtn").evaluate("el=>getComputedStyle(el).opacity"),"1")
        p.click("#openSettingsBtn")
        p.click('[data-settings-tab=appearance]')
        self.assertFalse(p.is_checked("#progressShineToggle"))
        self.assertEqual(panel.locator(".vie-step-val").all_text_contents(),["22","95","60","80","70"])
        p.click("#resetParamsBtn")
        self.assertEqual(panel.locator(".vie-step-val").all_text_contents(),["20","85","50","100","60"])
        reset_inline = p.evaluate("""() => { const s=document.documentElement.style;
          return [s.getPropertyValue('--vie-glow-strength'),s.getPropertyValue('--vie-glow-strength-light'),
            s.getPropertyValue('--vie-glow-strength-dark'),s.getPropertyValue('--vie-surface-shadow-depth')]; }""")
        self.assertEqual(reset_inline, ["", "0.85", "0.5", "1"])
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
        p.wait_for_function("document.querySelector('.vie-progress-strip .vie-disclosure-pull').getBoundingClientRect().height < 0.5")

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

    def _alpha5_button_metrics(self, p):
        return p.locator("#runBtn").evaluate("""el => {
          const cv = document.createElement('canvas'); cv.width = cv.height = 1;
          const cx = cv.getContext('2d', {willReadFrequently: true});
          const rgb = s => { cx.clearRect(0,0,1,1); cx.fillStyle = '#000'; cx.fillStyle = s; cx.fillRect(0,0,1,1); return Array.from(cx.getImageData(0,0,1,1).data).slice(0,3); };
          const lin = v => { v /= 255; return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4); };
          const lum = c => 0.2126 * lin(c[0]) + 0.7152 * lin(c[1]) + 0.0722 * lin(c[2]);
          const s = getComputedStyle(el), bg = rgb(s.backgroundColor), fg = rgb(s.color);
          const icon = el.querySelector('svg');
          return {ratio:(Math.max(lum(bg),lum(fg))+.05)/(Math.min(lum(bg),lum(fg))+.05),
            bg, fg, filter:s.filter, backgroundImage:s.backgroundImage, color:s.color,
            iconColor:icon ? getComputedStyle(icon).color : ''};
        }""")

    def test_alpha5_primary_button_saturated_white(self):
        p = self.start(1440, 900)
        palette = {
            "blue": ((26, 115, 232), (24, 103, 210), (21, 88, 176)),
            "green": ((24, 128, 56), (21, 115, 50), (18, 99, 43)),
            "amber": ((180, 83, 9), (154, 69, 8), (130, 57, 6)),
            "red": ((217, 48, 37), (197, 34, 31), (179, 29, 26)),
        }
        for scheme in ("light", "dark"):
            for texture in ("native", "proglow"):
                for glow, (normal, hover_bg, active) in palette.items():
                    p.locator(f"#themeControls [data-scheme={scheme}]").click()
                    p.locator(f"#themeControls [data-texture={texture}]").click()
                    p.locator(f"#themeControls [data-glow={glow}]").click()
                    p.wait_for_timeout(240)
                    wait_settled(p)
                    info = self._alpha5_button_metrics(p)
                    self.assertEqual(info["bg"], list(normal), (scheme, texture, glow, info))
                    self.assertEqual(info["fg"], [255, 255, 255], (scheme, texture, glow, info))
                    self.assertEqual(info["color"], "rgb(255, 255, 255)")
                    self.assertEqual(info["iconColor"], "rgb(255, 255, 255)")
                    self.assertGreaterEqual(info["ratio"], 4.5, (scheme, texture, glow, info))
                    self.assertEqual(info["backgroundImage"], "none")
                    self.assertEqual(info["filter"], "none")
                    p.locator("#runBtn").hover()
                    p.wait_for_timeout(180)
                    hover = self._alpha5_button_metrics(p)
                    self.assertEqual(hover["bg"], list(hover_bg), (scheme, texture, glow, hover))
                    self.assertEqual(hover["fg"], [255, 255, 255])
                    self.assertGreaterEqual(hover["ratio"], 4.5, (scheme, texture, glow, hover))
                    self.assertEqual(hover["filter"], "none")
                    pressed = p.locator("#runBtn").evaluate("""async el => {
                      const before = getComputedStyle(el).color;
                      el.classList.add('is-pressed');
                      await new Promise(r => setTimeout(r, 130));
                      const s = getComputedStyle(el);
                      const out = {before, color:s.color, filter:s.filter, boxShadow:s.boxShadow,
                        translate:s.translate, scale:s.scale, backgroundImage:s.backgroundImage,
                        backgroundColor:s.backgroundColor, outlineStyle:s.outlineStyle};
                      el.classList.remove('is-pressed');
                      return out;
                    }""")
                    self.assertEqual(pressed["filter"], "none", (scheme, texture, glow))
                    self.assertEqual(pressed["color"], "rgb(255, 255, 255)", (scheme, texture, glow))
                    self.assertEqual(pressed["before"], pressed["color"])
                    self.assertIn("inset", pressed["boxShadow"], (scheme, texture, glow))
                    self.assertEqual(pressed["translate"], "0px 1px", (scheme, texture, glow, pressed))
                    self.assertEqual(pressed["scale"], "0.97", (scheme, texture, glow, pressed))
                    self.assertEqual(pressed["backgroundImage"], "none", (scheme, texture, glow))
                    self.assertEqual(pressed["backgroundColor"], "rgb(%d, %d, %d)" % hover_bg, (scheme, texture, glow))
                    self.assertEqual(pressed["outlineStyle"], "none")
                    p.mouse.move(0, 0)
                    p.wait_for_timeout(120)
        self.assertFalse(p.evaluate("""() => {
          const rules = [];
          const walk = list => {
            if (!list) return;
            for (const r of list) {
              if (r.selectorText) rules.push(r);
              if (r.styleSheet) { try { walk(r.styleSheet.cssRules); } catch (_) {} }
              if (r.cssRules) walk(r.cssRules);
            }
          };
          for (const sheet of document.styleSheets) { try { walk(sheet.cssRules); } catch (_) {} }
          return rules.some(r => r.selectorText.includes('.vie-primary-btn') && /brightness/i.test(r.style?.filter || ''));
        }"""))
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
            p.wait_for_timeout(300)
            self.assertEqual(root.get_attribute("data-bg-style"), style)
            self.assertEqual(panel.locator(f"[data-bg-choice={style}]").get_attribute("aria-pressed"), "true")
            sig[style] = p.evaluate("""() => {
              const a=document.querySelector('.vie-ambient'), s=getComputedStyle(a), b=getComputedStyle(a,'::before');
              return {image:s.backgroundImage,color:s.backgroundColor,opacity:s.opacity,before:b.display};
            }""")
            self.assertEqual(sig[style]["opacity"], "1")
        self.assertNotEqual(sig["mesh"]["image"], sig["mist"]["image"])
        self.assertNotEqual(sig["mist"]["image"], sig["grid"]["image"])
        self.assertTrue(1 <= sig["mesh"]["image"].count("radial-gradient") <= 3, sig["mesh"]["image"][:500])
        self.assertNotIn("repeating-linear-gradient", sig["mesh"]["image"])
        self.assertIn("repeating-linear-gradient", sig["grid"]["image"])
        self.assertEqual(sig["plain"]["image"], "none")
        self.assertEqual(sig["plain"]["color"], p.evaluate("getComputedStyle(document.body).backgroundColor"))
        self.assertEqual(sig["plain"]["before"], "none")
        self.assertEqual(sig["mesh"]["color"], "rgb(242, 245, 251)")
        # 暗色默认网格底色
        panel.locator("[data-scheme=dark]").click()
        panel.locator("[data-bg-choice=mesh]").click()
        p.wait_for_timeout(300)
        self.assertEqual(p.evaluate("getComputedStyle(document.querySelector('.vie-ambient')).backgroundColor"), "rgb(22, 24, 29)")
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
              const s=getComputedStyle(document.querySelector('#inputPaneUrl'));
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

    def test_alpha5_appearance_icons_dots_and_previews(self):
        p = self.start(1440, 900)
        top = p.locator("#themeControls")
        self.assertEqual(top.locator("[data-scheme=dark] svg[data-icon=moon]").count(), 1)
        self.assertEqual(top.locator("[data-scheme=light] svg[data-icon=sun]").count(), 1)
        self.assertEqual(top.locator("[data-texture=native] .vie-theme-tile.is-native").count(), 1)
        self.assertEqual(top.locator("[data-texture=proglow] .vie-theme-tile.is-proglow").count(), 1)
        p.click("#openSettingsBtn")
        p.click("[data-settings-tab=appearance]")
        panel = p.locator("[data-settings-pane=appearance]")
        for scheme, icon in (("dark", "moon"), ("light", "sun")):
            self.assertEqual(panel.locator(f"[data-scheme={scheme}] svg[data-icon={icon}]").count(), 1)
        for texture, cls in (("native", "is-native"), ("proglow", "is-proglow")):
            self.assertEqual(panel.locator(f"[data-texture={texture}] .vie-theme-tile.{cls}").count(), 1)
        for key in ("glow-inset", "inset", "glow"):
            self.assertEqual(panel.locator(f"[data-press-choice={key}] svg.vie-ico").count(), 1)
        for key in ("typing", "instant"):
            self.assertEqual(panel.locator(f"[data-status-choice={key}] svg.vie-ico").count(), 1)
        for key in ("hover", "always"):
            self.assertEqual(panel.locator(f"[data-pull-choice={key}] svg.vie-ico").count(), 1)
        self.assertEqual(panel.locator(".vie-choice .vie-seg-ctrl svg.vie-ico").count(), 9)
        nav_icon = p.locator("[data-settings-tab=appearance] svg")
        top_settings_icon = p.locator("#openSettingsBtn svg")
        self.assertEqual(nav_icon.get_attribute("data-icon"), "palette")
        self.assertNotEqual(nav_icon.get_attribute("data-icon"), top_settings_icon.get_attribute("data-icon"))
        shape_js = "e=>[...e.querySelectorAll('path,rect,circle')].map(n=>n.getAttribute('d')||n.tagName+(n.getAttribute('cx')||'')).join('|')"
        self.assertNotEqual(nav_icon.evaluate(shape_js), top_settings_icon.evaluate(shape_js))
        self.assertNotEqual(nav_icon.evaluate(shape_js), p.locator("#settingsModalTitle svg").evaluate(shape_js))
        dots = panel.evaluate("""() => [...document.querySelectorAll('[data-settings-pane=appearance] [data-glow]')].map(b=>{
          const d=b.querySelector('.vie-glow-dot'); const r=d.getBoundingClientRect(), br=b.getBoundingClientRect(), s=getComputedStyle(d);
          return {key:b.dataset.glow, bg:s.backgroundColor, w:r.width, h:r.height, radius:s.borderRadius,
            dy:Math.abs((r.top+r.height/2)-(br.top+br.height/2)), text:d.nextElementSibling?.textContent};
        })""")
        expected = {"blue":"rgb(66, 133, 244)","green":"rgb(52, 168, 83)","amber":"rgb(251, 188, 4)","red":"rgb(234, 67, 53)"}
        self.assertEqual({d["key"]: d["bg"] for d in dots}, expected)
        for d in dots:
            self.assertTrue(8 <= d["w"] <= 9 and 8 <= d["h"] <= 9, d)
            self.assertEqual(d["radius"], "50%", d)
            self.assertLessEqual(d["dy"], 2, d)
        self.assertEqual({d["key"]: d["text"] for d in dots}, {"blue":"蓝","green":"绿","amber":"黄","red":"红"})
        thumbs = panel.evaluate("""() => [...document.querySelectorAll('[data-settings-pane=appearance] [data-bg-choice]')].map(b=>{
          const t=b.querySelector('.vie-bg-thumb'); const r=t.getBoundingClientRect(), s=getComputedStyle(t);
          return {key:b.dataset.bgChoice, w:r.width, h:r.height, image:s.backgroundImage, color:s.backgroundColor};
        })""")
        self.assertEqual(len(thumbs), 4)
        for t in thumbs:
            self.assertTrue(12 <= t["w"] <= 14 and 12 <= t["h"] <= 14, t)
        images = {t["image"] for t in thumbs}
        self.assertEqual(len(images), 4, thumbs)
        self.assertIn("none", images)
        tiles = panel.evaluate("""() => {
          const q=s=>getComputedStyle(document.querySelector(s));
          return {pro:q('[data-settings-pane=appearance] [data-texture=proglow] .vie-theme-tile').backgroundImage,
            nat:q('[data-settings-pane=appearance] [data-texture=native] .vie-theme-tile').backgroundColor,
            topPro:q('#themeControls [data-texture=proglow] .vie-theme-tile').backgroundImage,
            topNat:q('#themeControls [data-texture=native] .vie-theme-tile').backgroundColor};
        }""")
        self.assertIn("66, 133, 244", tiles["pro"])
        self.assertEqual(tiles["pro"], tiles["topPro"])
        self.assertEqual(tiles["nat"], tiles["topNat"])
        panel.locator("[data-glow=green]").click()
        p.wait_for_timeout(80)
        green = panel.evaluate("getComputedStyle(document.querySelector('[data-settings-pane=appearance] [data-texture=proglow] .vie-theme-tile')).backgroundImage")
        self.assertIn("52, 168, 83", green)
        self.assertNotEqual(green, tiles["pro"])
        panel.locator("[data-scheme=light]").click()
        p.wait_for_timeout(220)
        light = panel.evaluate("""() => { const q=s=>getComputedStyle(document.querySelector(s));
          return {pro:q('[data-settings-pane=appearance] [data-texture=proglow] .vie-theme-tile').backgroundImage,
            nat:q('[data-settings-pane=appearance] [data-texture=native] .vie-theme-tile').backgroundColor};}""")
        self.assertEqual(light["nat"], "rgb(255, 255, 255)")
        self.assertNotEqual(light["pro"], green)
        self.assertIn("52, 168, 83", light["pro"])
        fit = panel.evaluate("""() => [...document.querySelectorAll('[data-settings-pane=appearance] .vie-choice')].map(r=>{
          const seg=r.querySelector('.vie-seg-ctrl'); const sr=seg.getBoundingClientRect();
          const btns=[...seg.querySelectorAll('button')];
          return {segW:sr.width, segScroll:seg.scrollWidth, segClient:seg.clientWidth,
            buttons:btns.map(b=>({cw:b.clientWidth, sw:b.scrollWidth, h:b.getBoundingClientRect().height, white:getComputedStyle(b).whiteSpace})),
            sameHeight:new Set(btns.map(b=>Math.round(b.getBoundingClientRect().height))).size===1};
        })""")
        self.assertEqual(len(fit), 7)
        for row in fit:
            self.assertLessEqual(row["segW"], 336.5, row)
            self.assertLessEqual(row["segScroll"], row["segClient"] + 1, row)
            self.assertTrue(row["sameHeight"], row)
            for b in row["buttons"]:
                self.assertLessEqual(b["sw"], b["cw"] + 1, (row, b))
                self.assertEqual(b["white"], "nowrap", row)
                self.assertLessEqual(b["h"], 40, row)
        self.assertFalse(self.errors, self.errors)

    def test_alpha5_icons_uniform_and_duotone_semantics(self):
        p = self.start(1440, 900)
        result = p.evaluate("""() => {
          const svgs=[...document.querySelectorAll('svg')];
          const buckets=[[14,[2.1,2.2]],[16,[2.0,2.1]],[18,[1.9,2.0]],[99,[1.8,2.0]]];
          const bad=[];
          for (const s of svgs) {
            const r=s.getBoundingClientRect();
            const w=r.width>0.2?r.width:parseFloat(s.getAttribute('width')||'24');
            const sw=parseFloat(getComputedStyle(s).strokeWidth);
          const rule=s.closest('#framePlaceholder')?[99,[1.5,1.75]]:buckets.find(([max])=>w<=max+0.01);
            const viewOk=s.getAttribute('viewBox')==='0 0 24 24';
            const cls=s.classList.contains('vie-ico');
            const cap=s.getAttribute('stroke-linecap')==='round' && s.getAttribute('stroke-linejoin')==='round';
            if(!viewOk||!cls||!cap||!rule||sw<rule[1][0]-0.01||sw>rule[1][1]+0.01||s.hasAttribute('vector-effect')) bad.push({w,sw,cls,view:s.getAttribute('viewBox'),cap,icon:s.getAttribute('data-icon')||s.parentElement?.className});
          }
          return {count:svgs.length,bad, nonIco:svgs.filter(s=>!s.classList.contains('vie-ico')).length};
        }""")
        self.assertGreater(result["count"], 90)
        self.assertEqual(result["nonIco"], 0)
        self.assertEqual(result["bad"], [])
        light_sem = {"video": "rgb(37, 99, 235)", "speed": "rgb(217, 119, 6)", "ocr": "rgb(124, 58, 237)", "comment": "rgb(234, 88, 12)", "auth": "rgb(22, 163, 74)", "vlm": "rgb(8, 145, 178)"}
        dark_sem = {"video": "rgb(96, 165, 250)", "speed": "rgb(251, 191, 36)", "ocr": "rgb(167, 139, 250)", "comment": "rgb(251, 146, 60)", "auth": "rgb(74, 222, 128)", "vlm": "rgb(34, 211, 238)"}
        def small_icons():
            return p.evaluate("""() => {
              const sels=['#pillQuality svg.vie-ico:not(.vie-wheel-hint)','#pillPreset svg.vie-ico:not(.vie-wheel-hint)','#pillOcr svg.vie-ico:not(.vie-wheel-hint)','#pillComments svg.vie-ico:not(.vie-wheel-hint)','#pillAuth svg.vie-ico:not(.vie-wheel-hint)','#pillVlm svg.vie-ico:not(.vie-wheel-hint)','.vie-metric svg.vie-ico:not(.vie-wheel-hint)'];
              return sels.flatMap(sel=>[...document.querySelectorAll(sel)].map(s=>{const a=s.querySelector('.vie-ico-accent'); const bb=a?a.getBBox():null; const r=s.getBoundingClientRect();
                const shapes=[...s.querySelectorAll('[fill-opacity]')].map(n=>{const b=n.getBBox(); return {area:b.width*b.height, op:parseFloat(getComputedStyle(n).fillOpacity)};});
                return {sel, sem:s.getAttribute('data-sem'), w:r.width, duo:s.querySelectorAll('.vie-ico-duo').length,
                  accent:!!a, accentFill:a?getComputedStyle(a).fill:'', accentOpacity:a?parseFloat(getComputedStyle(a).fillOpacity):0,
                  accentArea:bb?bb.width*bb.height:0, shapes};
              }));
            }""")
        for scheme, palette in (("dark", dark_sem), ("light", light_sem)):
            if scheme == "light":
                p.locator("#themeControls [data-scheme=light]").click()
                p.wait_for_timeout(120)
            icons = small_icons()
            self.assertEqual(len(icons), 9)
            for icon in icons:
                self.assertIn(icon["sem"], palette, icon)
                self.assertEqual(icon["duo"], 0, icon)
                self.assertTrue(icon["accent"], icon)
                self.assertEqual(icon["accentFill"], palette[icon["sem"]], icon)
                self.assertTrue(0.18 <= icon["accentOpacity"] <= 0.30, icon)
                self.assertLessEqual(icon["accentArea"], 576 * 0.12, icon)
                self.assertTrue(12 <= icon["w"] <= 14, icon)
                for sh in icon["shapes"]:
                    self.assertLessEqual(sh["area"], 576 * 0.20, icon)
                    self.assertTrue(0.18 <= sh["op"] <= 0.30, icon)
            nav = p.evaluate("""() => [...document.querySelectorAll('.vie-settings-nav-btn svg.vie-ico')].map(s=>{
              const d=s.querySelector('.vie-ico-duo'); return {icon:s.getAttribute('data-icon'), n:s.querySelectorAll('.vie-ico-duo').length, op:d?parseFloat(getComputedStyle(d).fillOpacity):0, w:parseFloat(getComputedStyle(s).width)||parseFloat(s.getAttribute('width')||'0'), filled:s.querySelectorAll('[fill-opacity]').length};
            })""")
            self.assertEqual(len(nav), 6)
            for item in nav:
                self.assertGreaterEqual(item["w"], 16, item)
                if item["icon"] == "comments":
                    self.assertEqual(item["n"], 0, item)
                    self.assertEqual(item["filled"], 0, item)
                else:
                    self.assertEqual(item["n"], 1, item)
                    if scheme == "dark":
                        self.assertTrue(0.24 <= item["op"] <= 0.28, item)
                    else:
                        self.assertTrue(0.18 <= item["op"] <= 0.22, item)
        self.assertFalse(self.errors, self.errors)

    def test_alpha5_wheel_outer_pills_and_persist(self):
        p = self.start(1440, 900)
        expect_wheel = ["pillQuality", "pillPreset", "pillOcr", "pillComments", "pillVlm", "cueGroup"]
        self.assertEqual(p.evaluate("[...document.querySelectorAll('[data-wheel]')].map(e=>e.id)"), expect_wheel)
        self.assertEqual(p.locator("#pillAuth[data-wheel], #pillPool[data-wheel], #pillAuth .vie-wheel-hint, #pillPool .vie-wheel-hint").count(), 0)
        states = {
            "#pillQuality": ("#pillQualityText", "720p"),
            "#pillPreset": ("#pillPresetText", "均衡"),
            "#pillOcr": ("#pillOcrText", "OCR 开 · 4 线程"),
            "#pillComments": ("#pillCommentsText", "热评 开 · 主评 25 条"),
            "#pillVlm": ("#pillVlmText", "视觉池 开 (1)"),
            "#cueGroup": ("#cueGroup .vie-dd-text", "分组 1"),
        }
        def arm(sel):
            p.evaluate("""s=>{window.__wh=0; const el=document.querySelector(s); el.addEventListener('mouseenter',()=>{window.__wh=performance.now();},{once:true});}""", sel)
        for sel, (text_sel, before_text) in states.items():
            p.mouse.move(0, 0)
            p.wait_for_timeout(25)
            self.assertEqual(p.locator(text_sel).inner_text().strip(), before_text, sel)
            hint = p.locator(sel + " .vie-wheel-hint")
            self.assertEqual(hint.count(), 1, sel)
            rest = hint.evaluate("e=>getComputedStyle(e).color")
            arm(sel)
            p.locator(sel).hover()
            p.wait_for_timeout(30)
            seen = p.locator(sel).evaluate("""e=>({hover:e.classList.contains('is-wheel-hover'), ready:e.classList.contains('is-wheel-ready'), color:getComputedStyle(e.querySelector('.vie-wheel-hint')).color})""")
            self.assertFalse(seen["hover"], (sel, seen))
            self.assertFalse(seen["ready"], (sel, seen))
            self.assertEqual(seen["color"], rest, (sel, seen, rest))
            p.wait_for_timeout(70)
            early = p.locator(sel).evaluate("""el=>{const t=performance.now()-window.__wh; const ok=el.dispatchEvent(new WheelEvent('wheel',{deltaY:120,bubbles:true,cancelable:true})); return {t, prevented:!ok, active:el.classList.contains('is-wheel-active')};}""")
            self.assertLess(early["t"], 200, (sel, early))
            self.assertFalse(early["prevented"], (sel, early))
            self.assertFalse(early["active"], (sel, early))
            self.assertEqual(p.locator(text_sel).inner_text().strip(), before_text, sel)
            p.mouse.move(0, 0)
            p.wait_for_timeout(25)
            arm(sel)
            p.locator(sel).hover()
            p.wait_for_timeout(330)
            ok = p.locator(sel).evaluate("""el=>{const t=performance.now()-window.__wh; const ok=el.dispatchEvent(new WheelEvent('wheel',{deltaY:120,bubbles:true,cancelable:true})); return {t, prevented:!ok, active:el.classList.contains('is-wheel-active')};}""")
            self.assertGreaterEqual(ok["t"], 320, (sel, ok))
            self.assertTrue(ok["prevented"] and ok["active"], (sel, ok))
            self.assertTrue(p.locator(sel).evaluate("e=>e.classList.contains('is-wheel-ready')"), sel)
            after = p.locator(text_sel).inner_text().strip()
            self.assertNotEqual(after, before_text, sel)
            during = p.locator(sel).evaluate("""el=>{const ok=el.dispatchEvent(new WheelEvent('wheel',{deltaY:120,bubbles:true,cancelable:true})); return {prevented:!ok};}""")
            self.assertTrue(during["prevented"], sel)
            self.assertEqual(p.locator(text_sel).inner_text().strip(), after, sel)
            p.wait_for_timeout(380)
            self.assertTrue(p.locator(sel).evaluate("e=>e.classList.contains('is-wheel-active')"), sel)
            p.wait_for_function("s=>!document.querySelector(s).classList.contains('is-wheel-active')", arg=sel)
        self.assertEqual(p.inner_text("#pillQualityText"), "480p")
        for sel in ("#pillAuth", "#pillPool"):
            before = p.locator(sel).inner_text()
            p.mouse.move(0, 0)
            p.wait_for_timeout(25)
            arm(sel)
            p.locator(sel).hover()
            p.wait_for_timeout(330)
            res = p.locator(sel).evaluate("""el=>{const ok=el.dispatchEvent(new WheelEvent('wheel',{deltaY:120,bubbles:true,cancelable:true})); return {prevented:!ok, active:el.classList.contains('is-wheel-active'), hover:el.classList.contains('is-wheel-hover')};}""")
            self.assertFalse(res["prevented"], (sel, res))
            self.assertFalse(res["active"], (sel, res))
            self.assertEqual(p.locator(sel).inner_text(), before, sel)
        prefs = p.evaluate("JSON.parse(localStorage.getItem('vie_prefs_v1')||'{}')")
        self.assertEqual(prefs.get("quality"), "480p")
        self.assertEqual(prefs.get("preset"), "fast")
        self.assertEqual(prefs.get("ocrEnabled"), False)
        self.assertEqual(prefs.get("fetchComments"), False)
        self.assertEqual(prefs.get("vlmSource"), "off")
        self.assertEqual(prefs.get("cueGroup"), "10")
        p.reload()
        p.wait_for_selector("#startupCover", state="detached")
        self.assertEqual(p.inner_text("#pillQualityText"), "480p")
        self.assertEqual(p.inner_text("#pillPresetText"), "极速")
        self.assertIn("OCR 关", p.inner_text("#pillOcrText"))
        self.assertIn("热评 关", p.inner_text("#pillCommentsText"))
        self.assertEqual(p.inner_text("#pillVlmText").strip(), "视觉描述 关")
        self.assertIn("分组 10", p.locator("#cueGroup .vie-dd-text").inner_text())
        self.assertFalse(self.errors, self.errors)

    def test_alpha5_disclosure_hover_delay_and_debounce(self):
        p = self.start(1440, 900)
        self.data["keyframes"][0]["visual_desc"] = "足够长度的多行画面笔记。" * 55
        self.run_job(p)
        self.assertTrue(p.locator(".vie-disclosure-pull").first.evaluate("e=>getComputedStyle(e).transitionTimingFunction").startswith("cubic-bezier(0.2, 0.8, 0.2, 1)"))
        for sel in (".vie-progress-strip", "#frameNoteCard"):
            p.locator(sel).scroll_into_view_if_needed()
            p.mouse.move(0, 0)
            p.wait_for_timeout(40)
            p.wait_for_function("s=>!document.querySelector(s).classList.contains('is-pull-hover')", arg=sel)
            p.evaluate("""s=>{
              window.__obs?.disconnect();
              const el=document.querySelector(s);
              window.__d={enter:0, open:null, leave:0, close:null};
              el.addEventListener('mouseenter',()=>{window.__d.enter=performance.now();},{once:true});
              el.addEventListener('mouseleave',()=>{window.__d.leave=performance.now();});
              window.__obs=new MutationObserver(()=>{
                if(el.classList.contains('is-pull-hover') && window.__d.open===null) window.__d.open=performance.now()-window.__d.enter;
                if(!el.classList.contains('is-pull-hover') && window.__d.leave && window.__d.close===null) window.__d.close=performance.now()-window.__d.leave;
              });
              window.__obs.observe(el,{attributes:true,attributeFilter:['class']});
            }""", sel)
            box = p.locator(sel).bounding_box()
            p.mouse.move(box["x"] + box["width"] / 2, box["y"] + 10)
            p.wait_for_timeout(150)
            d = p.evaluate("window.__d")
            self.assertIsNone(d["open"], (sel, d))
            self.assertFalse(p.locator(sel).evaluate("e=>e.classList.contains('is-pull-hover')"), sel)
            p.wait_for_function("s=>document.querySelector(s).classList.contains('is-pull-hover')", arg=sel)
            d = p.evaluate("window.__d")
            self.assertGreaterEqual(d["open"], 285, (sel, d))
            self.assertLess(d["open"], 520, (sel, d))
            p.wait_for_function("s=>document.querySelector(s+' .vie-disclosure-pull').getBoundingClientRect().height>0", arg=sel)
            p.mouse.move(0, 0)
            p.wait_for_timeout(90)
            self.assertTrue(p.locator(sel).evaluate("e=>e.classList.contains('is-pull-hover')"), sel)
            self.assertGreater(p.locator(sel + " .vie-disclosure-pull").evaluate("e=>e.getBoundingClientRect().height"), 0)
            p.mouse.move(box["x"] + box["width"] / 2, box["y"] + 10)
            p.wait_for_timeout(80)
            self.assertTrue(p.locator(sel).evaluate("e=>e.classList.contains('is-pull-hover')"), sel)
            p.mouse.move(0, 0)
            p.wait_for_timeout(120)
            self.assertTrue(p.locator(sel).evaluate("e=>e.classList.contains('is-pull-hover')"), sel)
            p.wait_for_function("s=>!document.querySelector(s).classList.contains('is-pull-hover')", arg=sel)
            d = p.evaluate("window.__d")
            self.assertGreaterEqual(d["close"], 185, (sel, d))
            self.assertLess(d["close"], 420, (sel, d))
            p.wait_for_function("s=>document.querySelector(s+' .vie-disclosure-pull').getBoundingClientRect().height<0.5", arg=sel)
        self.assertFalse(self.errors, self.errors)

    def test_alpha5_key_cue_nested_capsules(self):
        p = self.start(1440, 900)
        self.run_job(p)
        p.locator("#themeControls [data-scheme=light]").click()
        p.wait_for_timeout(120)
        p.locator('[data-star-cue="0"]').click()
        p.locator('[data-cue="0"]').click()
        p.wait_for_timeout(180)
        js = r"""() => {
          const row=document.querySelector('.vie-sub-line.is-key[aria-current]');
          const ts=row.querySelector('.vie-sub-ts'); const badge=row.querySelector('.vie-key-badge');
          const star=row.parentElement.querySelector('.vie-cue-star');
          const cs=getComputedStyle(row), ct=getComputedStyle(ts), cb=getComputedStyle(badge), cstar=getComputedStyle(star);
          const alpha=c=>{const m=c.match(/\/\s*([0-9.]+)\)/); if(m) return parseFloat(m[1]); const m2=c.match(/^rgba\([^,]+,[^,]+,[^,]+,\s*([0-9.]+)\)$/); return m2?parseFloat(m2[1]):null;};
          return {cls:row.className,current:row.getAttribute('aria-current'),
            row:{radius:parseFloat(cs.borderTopLeftRadius),backdrop:cs.backdropFilter,shadow:cs.boxShadow,halo:cs.getPropertyValue('--vie-key-halo').trim(),bg:cs.backgroundColor,border:cs.borderTopColor},
            ts:{radius:parseFloat(ct.borderTopLeftRadius),backdrop:ct.backdropFilter,bg:ct.backgroundColor,alpha:alpha(ct.backgroundColor),border:ct.borderTopColor,borderStyle:ct.borderTopStyle,color:ct.color},
            badge:{radius:parseFloat(cb.borderTopLeftRadius),backdrop:cb.backdropFilter,bg:cb.backgroundColor,alpha:alpha(cb.backgroundColor),shadow:cb.boxShadow},
            star:{pressed:star.getAttribute('aria-pressed'),fill:getComputedStyle(star.querySelector('path')).fill,shadow:cstar.boxShadow,filter:cstar.filter},
            childrenBackdrop:[...row.querySelectorAll('*')].map(n=>getComputedStyle(n).backdropFilter).filter(v=>v!=='none')};
        }"""
        info = p.evaluate(js)
        self.assertIn("is-key", info["cls"])
        self.assertEqual(info["current"], "true")
        self.assertEqual(info["row"]["radius"], 15)
        self.assertEqual(info["ts"]["radius"], 10)
        self.assertEqual(info["badge"]["radius"], 10)
        self.assertLessEqual(info["ts"]["radius"], info["row"]["radius"])
        self.assertLessEqual(info["badge"]["radius"], info["row"]["radius"])
        self.assertEqual(info["row"]["backdrop"], "none")
        self.assertEqual(info["ts"]["backdrop"], "none")
        self.assertEqual(info["badge"]["backdrop"], "none")
        self.assertEqual(info["childrenBackdrop"], [])
        self.assertIn("inset", info["row"]["shadow"])
        self.assertEqual(info["row"]["halo"], "7%")
        self.assertEqual(info["ts"]["borderStyle"], "solid")
        self.assertTrue(0.10 <= info["ts"]["alpha"] <= 0.14, info["ts"])
        self.assertTrue(0.13 <= info["badge"]["alpha"] <= 0.20, info["badge"])
        self.assertIn("inset", info["badge"]["shadow"])
        self.assertEqual(info["ts"]["color"], info["star"]["fill"])
        self.assertEqual(info["star"]["pressed"], "true")
        self.assertNotEqual(info["star"]["fill"], "none")
        self.assertNotEqual(info["star"]["shadow"], "none")
        self.assertEqual(info["star"]["filter"], "none")
        # key-only row keeps halo; selected non-key row keeps its own border
        p.locator('[data-cue="2"]').click()
        p.wait_for_timeout(180)
        only = p.evaluate(r"""() => {
          const key=document.querySelector('.vie-sub-line.is-key:not([aria-current])');
          const cur=document.querySelector('.vie-sub-line[aria-current]:not(.is-key)');
          const kc=getComputedStyle(key), cc=getComputedStyle(cur);
          const a=c=>{const m=c.match(/\/\s*([0-9.]+)\)/); return m?parseFloat(m[1]):null;};
          return {halo:kc.getPropertyValue('--vie-key-halo').trim(), bgAlpha:a(kc.backgroundColor), keyBorder:kc.borderTopColor, curBorder:cc.borderTopColor, backdrop:kc.backdropFilter};
        }""")
        self.assertEqual(only["halo"], "7%")
        self.assertTrue(0.05 <= only["bgAlpha"] <= 0.08, only)
        self.assertNotEqual(only["keyBorder"], only["curBorder"])
        self.assertEqual(only["backdrop"], "none")
        # dark scheme keeps a 6-10% halo and the selected+key combination
        p.locator('[data-cue="0"]').click()
        p.locator("#themeControls [data-scheme=dark]").click()
        p.wait_for_timeout(180)
        dark = p.evaluate(js)
        self.assertEqual(dark["row"]["halo"], "8%")
        self.assertEqual(dark["current"], "true")
        self.assertTrue(0.10 <= dark["ts"]["alpha"] <= 0.14, dark["ts"])
        self.assertEqual(dark["childrenBackdrop"], [])
        p.locator('[data-cue="2"]').click()
        p.wait_for_timeout(180)
        dark_only = p.evaluate(r"""() => { const key=document.querySelector('.vie-sub-line.is-key:not([aria-current])'); const s=getComputedStyle(key);
          const m=s.backgroundColor.match(/\/\s*([0-9.]+)\)/); return {halo:s.getPropertyValue('--vie-key-halo').trim(), alpha:m?parseFloat(m[1]):null}; }""")
        self.assertEqual(dark_only["halo"], "8%")
        self.assertTrue(0.06 <= dark_only["alpha"] <= 0.10, dark_only)
        # paragraph mode: concentric radius stays inner <= outer
        p.locator('[data-cue="0"]').click()
        p.locator("[data-sub-view=paragraph]").click()
        p.wait_for_timeout(180)
        para = p.evaluate("""() => { const row=document.querySelector('.is-paragraph .vie-sub-line.is-key'); const badge=row?.querySelector('.vie-key-badge');
          if(!row||!badge) return null; const cs=getComputedStyle(row), cb=getComputedStyle(badge);
          return {row:parseFloat(cs.borderTopLeftRadius), badge:parseFloat(cb.borderTopLeftRadius), backdrop:cs.backdropFilter, childBackdrop:cb.backdropFilter}; }""")
        self.assertIsNotNone(para)
        self.assertEqual(para["row"], 8)
        self.assertLessEqual(para["badge"], para["row"])
        self.assertEqual(para["backdrop"], "none")
        self.assertEqual(para["childBackdrop"], "none")
        self.assertFalse(self.errors, self.errors)

    def test_alpha5_frame_rail_track_thumb_and_anchors(self):
        p = self.start(1440, 900)
        self.run_job(p)
        rail = p.locator("#frameRail")
        rail.scroll_into_view_if_needed()
        p.mouse.move(0, 0)
        p.wait_for_timeout(100)
        rest = p.evaluate("""() => {
          const seg=document.querySelector('#frameSegments'); const s=getComputedStyle(seg), a=getComputedStyle(seg,'::after'), b=getComputedStyle(seg,'::before');
          const marks=[...document.querySelectorAll('.vie-frame-mark')].map(m=>{const c=getComputedStyle(m), r=m.getBoundingClientRect(); return {key:m.classList.contains('is-key'), anchor:m.dataset.anchor, w:parseFloat(c.width), h:parseFloat(c.height), radius:c.borderTopLeftRadius, rotate:c.rotate, shadow:c.boxShadow, rect:[r.width,r.height]};});
          return {h:parseFloat(s.height), radius:s.borderTopLeftRadius, shadow:s.boxShadow, fill:b.backgroundImage, thumbW:parseFloat(a.width), thumbH:parseFloat(a.height), thumbBorder:a.borderTopWidth, marks};
        }""")
        self.assertEqual(rest["h"], 6)
        self.assertEqual(rest["radius"], "999px")
        self.assertIn("inset", rest["shadow"])
        self.assertIn("linear-gradient", rest["fill"])
        self.assertEqual((rest["thumbW"], rest["thumbH"]), (12, 12))
        self.assertEqual(rest["thumbBorder"], "2px")
        self.assertGreater(len(rest["marks"]), 0)
        for m in rest["marks"]:
            self.assertFalse(m["key"])
            self.assertEqual((m["w"], m["h"]), (4, 4), m)
            self.assertEqual(m["radius"], "50%")
            self.assertLessEqual(m["rect"][0], 5)
        rail.hover()
        p.wait_for_function("() => { const s=getComputedStyle(document.querySelector('#frameSegments')); return parseFloat(s.height)===8 && parseFloat(getComputedStyle(document.querySelector('#frameSegments'),'::after').width)===14; }")
        p.locator('[data-star-cue="0"]').click()
        p.wait_for_timeout(220)
        key_marks = p.evaluate("""() => [...document.querySelectorAll('.vie-frame-mark.is-key')].map(m=>{const c=getComputedStyle(m); return {w:parseFloat(c.width),h:parseFloat(c.height),radius:c.borderTopLeftRadius,rotate:c.rotate,shadow:c.boxShadow,anchor:m.dataset.anchor};})""")
        self.assertEqual(len(key_marks), 1, key_marks)
        km = key_marks[0]
        self.assertEqual((km["w"], km["h"]), (6, 6), km)
        self.assertEqual(km["rotate"], "45deg", km)
        self.assertEqual(km["radius"], "1px", km)
        self.assertNotEqual(km["shadow"], "none")
        self.assertEqual(km["anchor"], "diamond")
        self.assertFalse(p.evaluate("[...document.querySelectorAll('.vie-frame-mark')].some(m=>{const c=getComputedStyle(m); return parseFloat(c.width)<=3 && parseFloat(c.height)>=8;})"))
        box = rail.bounding_box()
        p.mouse.move(box["x"] + box["width"] * 0.15, box["y"] + box["height"] / 2)
        p.mouse.down()
        p.wait_for_timeout(240)
        drag = p.evaluate("""() => { const r=document.querySelector('#frameRail'), seg=document.querySelector('#frameSegments'); const a=getComputedStyle(seg,'::after'); return {cls:r.classList.contains('is-dragging'), h:parseFloat(getComputedStyle(seg).height), w:parseFloat(a.width), shadow:a.boxShadow}; }""")
        self.assertTrue(drag["cls"], drag)
        self.assertEqual((drag["h"], drag["w"]), (8, 14), drag)
        self.assertIn("4px", drag["shadow"])
        p.mouse.up()
        self.assertFalse(rail.evaluate("e=>e.classList.contains('is-dragging')"))
        box = rail.bounding_box()
        p.mouse.move(box["x"] + box["width"] * 0.5, box["y"] + box["height"] / 2)
        p.wait_for_selector("#frameHint:not([hidden])")
        self.assertRegex(p.inner_text("#frameHintTime"), r"^#\d+ · \d{2}:\d{2}$")
        self.assertFalse(self.errors, self.errors)

    def test_alpha5_four_themes_responsive_no_overflow(self):
        for w, h in ((1280, 800), (1440, 900), (390, 844)):
            p = self.start(w, h)
            self.run_job(p)
            p.evaluate("window.scrollTo(0,0)")
            def choose(scheme, texture, glow):
                if w < 500:
                    p.locator("#themeToggle").tap()
                p.locator(f"#themeControls [data-scheme={scheme}]").click()
                p.locator(f"#themeControls [data-texture={texture}]").click()
                p.locator(f"#themeControls [data-glow={glow}]").click()
                if w < 500:
                    expanded = p.evaluate("""() => { const tb=document.querySelector('.vie-topbar').getBoundingClientRect(); const kids=[...document.querySelectorAll('#themeControls > *')].filter(n=>n.getClientRects().length); return {x:Math.max(0,document.documentElement.scrollWidth-document.documentElement.clientWidth), out:kids.filter(n=>{const r=n.getBoundingClientRect(); return r.left<tb.left-1||r.right>tb.right+1||r.right>innerWidth+1;}).length, tb:document.querySelector('.vie-topbar').scrollWidth-document.querySelector('.vie-topbar').clientWidth}; }""")
                    self.assertEqual(expanded["x"], 0, (w, scheme, glow, expanded))
                    self.assertLessEqual(expanded["out"], 0, (w, scheme, glow, expanded))
                    self.assertLessEqual(expanded["tb"], 1, (w, scheme, glow, expanded))
                    p.locator("#themeToggle").tap()
            def main_overflow():
                return p.evaluate("""() => {
                  const bad=[...document.querySelectorAll('.vie-app, .vie-topbar, .vie-hero-bar, .vie-status-bar, .vie-progress-strip, .vie-results-panel, .vie-results-head, .vie-review, .vie-sub-toolbar-single')]
                    .filter(n=>n.getClientRects().length && n.scrollWidth>n.clientWidth+1).map(n=>n.id||n.className);
                  return {x:Math.max(0,document.documentElement.scrollWidth-document.documentElement.clientWidth), bad};
                }""")
            def appearance_overflow():
                return p.evaluate("""() => {
                  const dialog=document.querySelector('.vie-settings-dialog');
                  const pane=document.querySelector('[data-settings-pane=appearance]');
                  const nodes=[dialog, ...dialog.querySelectorAll('.vie-settings-layout,.vie-settings-head,.vie-settings-body,.vie-settings-pane,.vie-group,.vie-choice,.vie-seg-ctrl,button')].filter(n=>n.getClientRects().length);
                  const bad=nodes.filter(n=>n.scrollWidth>n.clientWidth+1).map(n=>n.id||String(n.className));
                  const badRows=[...pane.querySelectorAll('.vie-choice')].filter(r=>{
                    const seg=r.querySelector('.vie-seg-ctrl'); if(!seg) return false;
                    const btns=[...seg.querySelectorAll('button')]; const hs=btns.map(b=>b.getBoundingClientRect().height);
                    return Math.max(...hs)-Math.min(...hs)>0.6 || btns.some(b=>getComputedStyle(b).whiteSpace!=='nowrap' || b.getBoundingClientRect().height>46) || seg.getBoundingClientRect().right>r.getBoundingClientRect().right+1;
                  }).map(r=>r.querySelector('.vie-field-label')?.textContent);
                  const segs=[...pane.querySelectorAll('.vie-seg-ctrl')].map(s=>s.getBoundingClientRect().width);
                  return {bad, badRows, segs, dialogRight: dialog.getBoundingClientRect().right, innerWidth, x:Math.max(0,document.documentElement.scrollWidth-document.documentElement.clientWidth)};
                }""")
            for scheme in ("light", "dark"):
                for glow in ("blue", "green", "amber", "red"):
                    choose(scheme, "proglow", glow)
                    p.wait_for_timeout(40)
                    m = main_overflow()
                    self.assertEqual(m["x"], 0, (w, scheme, glow, m))
                    self.assertFalse(m["bad"], (w, scheme, glow, m))
                    p.locator("#openSettingsBtn").click()
                    p.locator("[data-settings-tab=appearance]").click()
                    p.wait_for_timeout(60)
                    a = appearance_overflow()
                    self.assertFalse(a["bad"], (w, scheme, glow, a))
                    self.assertFalse(a["badRows"], (w, scheme, glow, a))
                    self.assertLessEqual(a["dialogRight"], a["innerWidth"] + 1, (w, scheme, glow, a))
                    if w > 760:
                        self.assertTrue(all(seg <= 336.5 for seg in a["segs"]), (w, a))
                    p.keyboard.press("Escape")
                    p.wait_for_timeout(30)
            self.assertFalse(self.errors, self.errors)
            p.context.close()


    def _alpha6_glow_metrics(self, p, selector):
        data = p.evaluate("""s => {
          const e = document.querySelector(s);
          if (!e) return null;
          const c = getComputedStyle(e);
          return {shadow: c.boxShadow, image: c.backgroundImage,
            theme: getComputedStyle(document.documentElement).getPropertyValue('--vie-glow-rgb').trim()};
        }""", selector)
        self.assertIsNotNone(data, selector)
        theme = tuple(int(x.strip()) for x in data["theme"].split(","))
        hits = [a for (r, g, b, a) in css_rgba_entries(data["shadow"] + " | " + data["image"])
                if (r, g, b) == theme]
        return {"has": bool(hits), "max": max(hits) if hits else 0.0,
                "shadow": data["shadow"], "image": data["image"], "theme": theme}

    def _alpha6_inject_pressed(self, p, selectors):
        return p.evaluate("""sels => Object.fromEntries(sels.map(s => {
          const e = document.querySelector(s);
          if (!e) return [s, null];
          e.classList.add('is-pressed');
          const c = getComputedStyle(e);
          const out = {shadow: c.boxShadow, filter: c.filter, scale: c.scale, translate: c.translate,
            backgroundImage: c.backgroundImage, color: c.color, backgroundColor: c.backgroundColor,
            theme: getComputedStyle(document.documentElement).getPropertyValue('--vie-glow-rgb').trim()};
          e.classList.remove('is-pressed');
          return [s, out];
        }))""", selectors)

    def test_alpha6_glow_wells_mist_ink_icons_copy(self):
        p = self.start(1440, 900)
        self.assertEqual(p.inner_text("#versionBadge"), "0.1.3-alpha.6")
        self.assertIn("0.1.3-alpha.6", p.title())
        self.assertIn("vie-shell-0.1.3-alpha6-v1", (WEB / "sw.js").read_text(encoding="utf-8"))

        # 1) 14 枚步进器（28 个加减按钮）全部为 24x24 居中路径
        steppers = p.evaluate("""() => [...document.querySelectorAll('.vie-stepper')].map(w => ({
          param: w.dataset.param,
          buttons: [...w.querySelectorAll('.vie-step-btn')].map(b => {
            const svg = b.querySelector('svg'), path = svg.querySelector('path');
            return {dir: b.dataset.dir, d: path.getAttribute('d'), viewBox: svg.getAttribute('viewBox'),
              cap: svg.getAttribute('stroke-linecap'), join: svg.getAttribute('stroke-linejoin')};
          })
        }))""")
        self.assertEqual(len(steppers), 14)
        self.assertTrue({"vlmBatches", "glassBlur", "glowStrengthLight", "glowStrengthDark", "surfaceShadowDepth", "shadowDepth"} <=
                        {s["param"] for s in steppers})
        for stepper in steppers:
            self.assertEqual(len(stepper["buttons"]), 2, stepper)
            minus = [b for b in stepper["buttons"] if b["dir"] == "-1"][0]
            plus = [b for b in stepper["buttons"] if b["dir"] == "1"][0]
            self.assertEqual(minus["d"], "M5 12h14", stepper["param"])
            self.assertEqual(plus["d"], "M5 12h14M12 5v14", stepper["param"])
            for b in stepper["buttons"]:
                self.assertEqual(b["viewBox"], "0 0 24 24", stepper["param"])
                self.assertEqual(b["cap"], "round", stepper["param"])
                self.assertEqual(b["join"], "round", stepper["param"])

        # 2) 统一深凹槽：6 类内容承托槽均含 inset 且无模糊/无主题辉光；空字幕槽与左侧底对齐
        wells = p.evaluate("""() => Object.fromEntries(
          ['.vie-screen', '.vie-empty-state', '.vie-subtitles-box', '.vie-log-box', '.vie-markdown-pre', '.vie-frame-note']
          .map(s => { const e = document.querySelector(s), c = getComputedStyle(e);
            return [s, {shadow: c.boxShadow, image: c.backgroundImage, backdrop: c.backdropFilter, bg: c.backgroundColor}]; }))""")
        for sel, info in wells.items():
            self.assertIn("inset", info["shadow"], (sel, info))
            self.assertNotEqual(info["shadow"], "none", sel)
            self.assertEqual(info["backdrop"], "none", sel)
            theme_hits = [a for a in css_rgba_entries(info["shadow"] + " | " + info["image"])
                          if a[:3] == GLOW_RGB["blue"]]
            if sel in (".vie-screen", ".vie-empty-state"):
                self.assertTrue(theme_hits, (sel, info))
                self.assertIn("radial-gradient", info["image"], (sel, info))
            else:
                self.assertFalse(theme_hits, (sel, info))
        align = p.evaluate("""() => {
          const empty = document.querySelector('.vie-transcript > .vie-empty-state');
          const c = getComputedStyle(empty), e = empty.getBoundingClientRect(), s = document.querySelector('.vie-screen').getBoundingClientRect();
          return {display: c.display, grow: c.flexGrow, minHeight: parseFloat(c.minHeight), height: e.height,
            bottomDiff: Math.abs(e.bottom - s.bottom)};
        }""")
        self.assertEqual(align["display"], "grid", align)
        self.assertEqual(align["grow"], "1", align)
        self.assertEqual(align["minHeight"], 210, align)
        self.assertGreaterEqual(align["height"], 209, align)
        self.assertLessEqual(align["bottomDiff"], 1.1, align)

        # 3) Pro 辉光真实可测：四色 × 深浅 × 10%/60%，小按钮/激活胶囊/展开把手/深色弹窗
        p.locator("#openSettingsBtn").click()
        p.locator("[data-settings-tab=appearance]").click()
        p.wait_for_timeout(80)
        panel = p.locator("[data-settings-pane=appearance]")
        indicator_sel = '[data-settings-pane="appearance"] .vie-seg-ctrl .vie-seg-indicator'
        light_carriers = ["#openSettingsBtn", indicator_sel, "#toggleLogsBtn", ".vie-settings-dialog"]
        dark_carriers = [".vie-topbar.vie-surface", indicator_sel, ".vie-results-panel.vie-surface", ".vie-settings-dialog"]
        for scheme in ("dark", "light"):
            carriers = dark_carriers if scheme == "dark" else light_carriers
            panel.locator(f'[data-scheme="{scheme}"]').click()
            panel.locator('[data-texture="proglow"]').click()
            glow_key = "glowStrengthDark" if scheme == "dark" else "glowStrengthLight"
            glow_val = "#valGlowStrengthDark" if scheme == "dark" else "#valGlowStrengthLight"
            glow_default = "50" if scheme == "dark" else "85"
            glow_low = "10" if scheme == "dark" else "35"
            glow_steps = 4 if scheme == "dark" else 5
            for glow in ("blue", "green", "amber", "red"):
                panel.locator(f'[data-glow="{glow}"]').click()
                p.wait_for_timeout(30)
                self.assertEqual(self._alpha6_glow_metrics(p, carriers[0])["theme"], GLOW_RGB[glow])
                high = {sel: self._alpha6_glow_metrics(p, sel) for sel in carriers}
                for _ in range(glow_steps):
                    panel.locator(f'[data-param="{glow_key}"] [data-dir="-1"]').click()
                self.assertEqual(panel.locator(glow_val).inner_text(), glow_low)
                p.wait_for_timeout(30)
                low = {sel: self._alpha6_glow_metrics(p, sel) for sel in carriers}
                for _ in range(glow_steps):
                    panel.locator(f'[data-param="{glow_key}"] [data-dir="1"]').click()
                self.assertEqual(panel.locator(glow_val).inner_text(), glow_default)
                for sel in carriers:
                    self.assertTrue(high[sel]["has"], (scheme, glow, sel, high[sel]))
                    self.assertTrue(low[sel]["has"], (scheme, glow, sel, low[sel]))
                    self.assertGreater(low[sel]["max"], 0.0, (scheme, glow, sel, low[sel]))
                    self.assertGreater(high[sel]["max"], 0.18, (scheme, glow, sel, high[sel]))
                    self.assertGreater(high[sel]["max"] - low[sel]["max"], 0.08, (scheme, glow, sel, low[sel], high[sel]))
                p.wait_for_timeout(20)
        for scheme in ("dark", "light"):
            carriers = dark_carriers if scheme == "dark" else light_carriers
            panel.locator(f'[data-scheme="{scheme}"]').click()
            panel.locator('[data-texture="native"]').click()
            p.wait_for_timeout(40)
            for sel in carriers:
                info = self._alpha6_glow_metrics(p, sel)
                self.assertFalse(info["has"], (scheme, sel, info))
        panel.locator('[data-scheme="light"]').click()
        panel.locator('[data-texture="proglow"]').click()
        panel.locator('[data-glow="blue"]').click()
        p.wait_for_timeout(40)

        # 4) 冰川浅雾：conic 硬停顿折面 + 与 mesh 不同 + 无 will-change；缩略图同步
        ambient_js = """() => { const a = document.querySelector('.vie-ambient'), c = getComputedStyle(a);
          return {image: c.backgroundImage, color: c.backgroundColor, willChange: c.willChange}; }"""
        panel.locator('[data-bg-choice="mesh"]').click()
        p.wait_for_timeout(40)
        mesh = p.evaluate(ambient_js)
        panel.locator('[data-bg-choice="mist"]').click()
        p.wait_for_timeout(40)
        mist_light = p.evaluate(ambient_js)
        self.assertNotEqual(mesh["image"], mist_light["image"])
        self.assertIn("conic-gradient", mist_light["image"])
        self.assertNotIn("conic-gradient", mesh["image"])
        self.assertTrue(1 <= mesh["image"].count("radial-gradient") <= 3, mesh["image"][:500])
        self.assertEqual(mist_light["willChange"], "auto")
        thumb_light = p.evaluate("getComputedStyle(document.querySelector('.vie-bg-thumb.is-mist')).backgroundImage")
        self.assertIn("conic-gradient", thumb_light)
        panel.locator('[data-scheme="dark"]').click()
        p.wait_for_timeout(40)
        mist_dark = p.evaluate(ambient_js)
        self.assertIn("conic-gradient", mist_dark["image"])
        self.assertNotEqual(mist_dark["image"], mist_light["image"])
        self.assertEqual(mist_dark["willChange"], "auto")
        self.assertIn("conic-gradient", p.evaluate("getComputedStyle(document.querySelector('.vie-bg-thumb.is-mist')).backgroundImage"))

        # 5) 浅色高亮字色：四色对比度 >= 4.5 且比旧 53% 混深灰更亮
        panel.locator('[data-scheme="light"]').click()
        panel.locator('[data-texture="proglow"]').click()
        for glow, theme in GLOW_RGB.items():
            panel.locator(f'[data-glow="{glow}"]').click()
            p.wait_for_timeout(30)
            color = p.evaluate("""() => getComputedStyle(document.querySelector('[data-settings-pane="appearance"] .vie-seg-ctrl button.is-active')).color""")
            rgb = parse_css_color(color)
            old = tuple(round(theme[i] * .53 + (30, 41, 59)[i] * .47) for i in range(3))
            self.assertGreaterEqual(contrast_on_white(rgb), 4.5, (glow, color, rgb))
            self.assertGreater(relative_luminance(rgb), relative_luminance(old) + 0.008, (glow, color, rgb, old))
        panel.locator('[data-glow="blue"]').click()
        p.keyboard.press("Escape")
        p.wait_for_timeout(80)

        # 6) 新图标与对称文案
        icons = p.evaluate("""() => {
          const desc = svg => ({viewBox: svg.getAttribute('viewBox'), w: svg.getAttribute('width'),
            icon: svg.getAttribute('data-icon'), cap: svg.getAttribute('stroke-linecap'), join: svg.getAttribute('stroke-linejoin'),
            stroke: parseFloat(svg.getAttribute('stroke-width')), duos: svg.querySelectorAll('.vie-ico-duo').length,
            paths: [...svg.querySelectorAll('path')].map(n => n.getAttribute('d')),
            rects: [...svg.querySelectorAll('rect')].map(n => [n.getAttribute('x'), n.getAttribute('y'), n.getAttribute('width'), n.getAttribute('height'), n.getAttribute('rx')]),
            circles: svg.querySelectorAll('circle').length});
          return {placeholder: desc(document.querySelector('#framePlaceholder svg')),
            framesTab: desc(document.querySelector('[data-tab="frames"] svg')),
            subs: desc(document.querySelector('#metricSubs').closest('.vie-metric').querySelector('svg')),
            comments: desc(document.querySelector('#metricComments').closest('.vie-metric').querySelector('svg'))};
        }""")
        placeholder = icons["placeholder"]
        self.assertEqual(placeholder["viewBox"], "0 0 24 24")
        self.assertEqual(placeholder["icon"], "video-play")
        self.assertEqual(placeholder["w"], "38")
        self.assertTrue(1.5 <= placeholder["stroke"] <= 1.75, placeholder)
        self.assertIn(["3", "5", "18", "14", "3"], placeholder["rects"], placeholder)
        self.assertTrue(any("l4.8 2.7-4.8 2.7" in d for d in placeholder["paths"]), placeholder)
        self.assertFalse(any("5.5-5.5" in d or "21 15l-5-5" in d for d in placeholder["paths"]), placeholder)
        tab = icons["framesTab"]
        self.assertEqual(tab["viewBox"], "0 0 24 24")
        self.assertEqual(tab["icon"], "video-play")
        self.assertEqual(tab["stroke"], 2.1)
        self.assertIn(["3", "5", "18", "14", "3"], tab["rects"], tab)
        self.assertFalse(any("5.5-5.5" in d or "21 15l-5-5" in d for d in tab["paths"]), tab)
        subs = icons["subs"]
        self.assertEqual(subs["viewBox"], "0 0 24 24")
        self.assertEqual(subs["icon"], "subtitles-count")
        self.assertIn(["3", "5", "18", "14", "3"], subs["rects"], subs)
        self.assertNotIn("M4 7h16M4 12h12M4 17h8", subs["paths"])
        self.assertGreaterEqual(subs["circles"], 1, subs)
        comments = icons["comments"]
        self.assertEqual(comments["viewBox"], "0 0 24 24")
        self.assertEqual(comments["icon"], "comments-count")
        self.assertEqual(len(comments["paths"]), 2, comments)
        self.assertEqual(comments["paths"][1], "M6.5 8.4h11M6.5 11.9h6.6", comments)
        self.assertEqual(comments["duos"], 0, comments)
        for item in icons.values():
            self.assertEqual(item["cap"], "round", item)
            self.assertEqual(item["join"], "round", item)
        body = p.evaluate("document.body.textContent")
        self.assertNotIn("暗色", body)
        self.assertNotIn("琥珀", body)
        self.assertIn("深色", p.inner_text("#themeControls [data-scheme=dark]"))
        self.assertEqual(p.get_attribute("#themeControls [data-glow=amber]", "title"), "黄")
        self.assertEqual(p.get_attribute("#themeControls [data-glow=amber]", "aria-label"), "黄色辉光")
        glow_texts = p.evaluate("""() => Object.fromEntries([...document.querySelectorAll('[data-settings-pane="appearance"] [data-glow]')]
          .map(b => [b.dataset.glow, b.textContent.trim()]))""")
        self.assertEqual(glow_texts, {"blue": "蓝", "green": "绿", "amber": "黄", "red": "红"})

        # 7) 深色图标提亮、评论采集去泥黄填充、导航选中随主题强调色
        p.locator("#themeControls [data-scheme=dark]").click()
        p.locator("#themeControls [data-glow=green]").click()
        p.wait_for_timeout(50)
        dark_icons = p.evaluate("""() => {
          const col = s => getComputedStyle(document.querySelector(s)).color;
          const comments = document.querySelector('[data-settings-tab="comments"] svg.vie-ico');
          return {topbar: col('#openSettingsBtn > svg.vie-ico'), pill: col('#pillQuality > svg.vie-ico:not(.vie-wheel-hint)'),
            nav: col('[data-settings-tab="video"] > svg.vie-ico'),
            help: col('.vie-group .vie-help-btn > svg.vie-ico'),
            commentDuo: comments.querySelectorAll('.vie-ico-duo').length,
            commentFilled: comments.querySelectorAll('[fill-opacity]').length,
            commentFill: getComputedStyle(comments.querySelector('path')).fill};
        }""")
        for key in ("topbar", "pill", "nav", "help"):
            lum = relative_luminance(parse_css_color(dark_icons[key]))
            self.assertGreater(lum, 0.55, (key, dark_icons[key]))
        self.assertEqual(dark_icons["commentDuo"], 0, dark_icons)
        self.assertEqual(dark_icons["commentFilled"], 0, dark_icons)
        self.assertEqual(dark_icons["commentFill"], "none", dark_icons)
        p.locator("#openSettingsBtn").click()
        p.locator("[data-settings-tab=video]").click()
        p.wait_for_timeout(40)
        active_nav = p.evaluate("""() => {
          const b = document.querySelector('[data-settings-tab="video"]'), d = b.querySelector('.vie-ico-duo');
          const s = b.querySelector('svg.vie-ico');
          return {fill: getComputedStyle(d).fill, stroke: getComputedStyle(s).stroke, color: getComputedStyle(b).color,
            theme: getComputedStyle(document.documentElement).getPropertyValue('--vie-glow-rgb').trim()};
        }""")
        self.assertEqual(active_nav["theme"], "52, 168, 83")
        self.assertEqual(active_nav["fill"], "rgb(52, 168, 83)", active_nav)
        self.assertEqual(active_nav["stroke"], active_nav["color"], active_nav)
        self.assertFalse(self.errors, self.errors)

    def test_alpha6_press_tiers_and_preview(self):
        p = self.start(1440, 900)
        p.locator("#openSettingsBtn").click()
        p.locator("[data-settings-tab=appearance]").click()
        panel = p.locator("[data-settings-pane=appearance]")
        p.wait_for_timeout(60)
        carriers = ["#runBtn", "#openSettingsBtn"]
        for scheme in ("dark", "light"):
            panel.locator(f'[data-scheme="{scheme}"]').click()
            p.wait_for_timeout(40)
            shadows = {s: [] for s in carriers}
            for tier in ("glow-inset", "inset", "glow"):
                panel.locator(f'[data-press-choice="{tier}"]').click()
                p.wait_for_timeout(50)
                state = p.evaluate("""tier => {
                  const btn = document.querySelector('[data-press-choice="' + tier + '"]');
                  const c = getComputedStyle(btn);
                  const ind = btn.closest('.vie-seg-ctrl').querySelector(':scope > .vie-seg-indicator');
                  return {style: document.documentElement.dataset.pressStyle, pressed: btn.classList.contains('is-pressed'),
                    shadow: c.boxShadow, filter: c.filter, transition: c.transitionDuration,
                    indicator: parseFloat(getComputedStyle(ind).opacity)};
                }""", tier)
                self.assertEqual(state["style"], tier)
                self.assertTrue(state["pressed"], (tier, state))
                self.assertEqual(state["transition"], "0s", (tier, state))
                self.assertLess(state["indicator"], 0.01, (scheme, tier, state))
                pressed = self._alpha6_inject_pressed(p, carriers)
                self.assertEqual(state["shadow"], pressed["#runBtn"]["shadow"], (tier, state, pressed["#runBtn"]))
                self.assertEqual(state["shadow"], pressed["#openSettingsBtn"]["shadow"], (tier, state, pressed["#openSettingsBtn"]))
                for sel in carriers:
                    info = pressed[sel]
                    self.assertIsNotNone(info, (tier, sel))
                    self.assertEqual(info["filter"], "none", (tier, sel, info))
                    self.assertEqual(info["theme"], "66, 133, 244", (tier, sel))
                    shadow = info["shadow"]
                    entries = css_rgba_entries(shadow)
                    theme_entries = [a for a in entries if a[:3] == GLOW_RGB["blue"]]
                    shadows[sel].append(shadow)
                    layers = parse_box_shadow(shadow)
                    inset_layers = [x for x in layers if x["inset"]]
                    outer_layers = [x for x in layers if not x["inset"]]
                    self.assertFalse([x for x in outer_layers if x["nums"][2] == 0], (scheme, tier, sel, shadow))
                    if tier == "glow-inset":
                        self.assertGreaterEqual(len(inset_layers), 4, (scheme, sel, shadow))
                        self.assertTrue(any(x["nums"][0] != 0 for x in inset_layers), (scheme, sel, shadow))
                        self.assertTrue(any(x["nums"][1] != 0 for x in inset_layers), (scheme, sel, shadow))
                        self.assertTrue(outer_layers, (scheme, sel, shadow))
                        self.assertTrue(all(x["rgba"][:3] == GLOW_RGB["blue"] for x in outer_layers), (scheme, sel, shadow))
                        self.assertTrue(any(x["nums"][2] >= 10 and x["rgba"][3] > 0.02 for x in outer_layers), (scheme, sel, shadow))
                        if scheme == "light":
                            self.assertTrue(all(0.06 <= x["rgba"][3] <= 0.14 for x in inset_layers), (sel, shadow))
                            self.assertTrue(all(x["rgba"][2] >= x["rgba"][0] and x["rgba"][0] > 20 for x in inset_layers), (sel, shadow))
                        self.assertEqual(info["translate"], "0px 1px", (sel, info))
                        self.assertEqual(info["scale"], "0.97", (sel, info))
                    elif tier == "inset":
                        self.assertTrue(all(x["inset"] for x in layers), (scheme, sel, shadow))
                        self.assertGreaterEqual(len(layers), 4, (scheme, sel, shadow))
                        self.assertTrue(any(x["nums"][0] != 0 for x in layers), (scheme, sel, shadow))
                        self.assertTrue(any(x["nums"][1] != 0 for x in layers), (scheme, sel, shadow))
                        self.assertFalse(theme_entries, (sel, shadow))
                        if scheme == "light":
                            self.assertTrue(all(0.06 <= x["rgba"][3] <= 0.14 for x in layers), (sel, shadow))
                            self.assertTrue(all(x["rgba"][2] >= x["rgba"][0] and x["rgba"][0] > 20 for x in layers), (sel, shadow))
                        self.assertEqual(info["backgroundImage"], "none", (sel, info))
                        self.assertEqual(info["translate"], "0px 1px", (sel, info))
                        self.assertEqual(info["scale"], "0.97", (sel, info))
                    else:
                        self.assertFalse([x for x in inset_layers if max(x["rgba"][:3]) < 100], (scheme, sel, shadow))
                        self.assertLessEqual(len(inset_layers), 1, (scheme, sel, shadow))
                        if inset_layers:
                            top = inset_layers[0]
                            self.assertTrue(all(channel >= 200 for channel in top["rgba"][:3]), (sel, top))
                            self.assertLessEqual(top["rgba"][3], 0.30, (sel, top))
                            self.assertEqual(top["nums"][:3], [0, 1, 0], (sel, top))
                        self.assertGreaterEqual(len(outer_layers), 2, (scheme, sel, shadow))
                        self.assertTrue(all(x["rgba"][:3] == GLOW_RGB["blue"] for x in outer_layers), (scheme, sel, shadow))
                        self.assertTrue(all(x["nums"][2] >= 8 and x["rgba"][3] <= 0.55 for x in outer_layers), (scheme, sel, shadow))
                        self.assertGreaterEqual(max(x["nums"][2] for x in outer_layers), 20, (scheme, sel, shadow))
                        self.assertEqual(info["scale"], "0.98", (sel, info))
                        self.assertEqual(info["translate"], "none", (sel, info))
                    if sel == "#runBtn":
                        self.assertEqual(info["color"], "rgb(255, 255, 255)", (tier, sel))
                        self.assertEqual(info["backgroundImage"], "none", (tier, sel))
                p.wait_for_timeout(420)
                restored = p.evaluate("""tier => {
                  const btn = document.querySelector('[data-press-choice="' + tier + '"]');
                  return {pressed: btn.classList.contains('is-pressed'), shadow: getComputedStyle(btn).boxShadow};
                }""", tier)
                self.assertFalse(restored["pressed"], (tier, restored))
                self.assertNotEqual(restored["shadow"], state["shadow"], tier)
            for sel in carriers:
                self.assertEqual(len(set(shadows[sel])), 3, (sel, shadows[sel]))
        self.assertFalse(self.errors, self.errors)

    def test_alpha6_wheel_isolation_ready(self):
        p = self.start(1440, 900)
        self.assertEqual(p.locator(".vie-results-panel.vie-surface").evaluate("el=>getComputedStyle(el,'::before').animationName"), "none")
        p.locator("#openSettingsBtn").click()
        p.locator("[data-settings-tab=appearance]").click()
        body = p.locator(".vie-settings-body")
        wrap = p.locator('[data-param="glowStrengthDark"]')
        wrap.scroll_into_view_if_needed()
        p.wait_for_timeout(320)
        sizes = body.evaluate("el=>({scroll:el.scrollHeight, client:el.clientHeight})")
        self.assertGreater(sizes["scroll"], sizes["client"] + 80, sizes)
        self.assertEqual(p.inner_text("#valGlowStrengthDark"), "50")
        rest = wrap.evaluate("el=>getComputedStyle(el.querySelector('.vie-step-wheel')).color")
        box = wrap.bounding_box()
        p.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
        p.wait_for_timeout(100)
        early = wrap.evaluate("""el => ({
          ready: el.classList.contains('is-wheel-ready'), hover: el.classList.contains('is-wheel-hover'),
          color: getComputedStyle(el.querySelector('.vie-step-wheel')).color,
          scroll: document.querySelector('.vie-settings-body').scrollTop
        })""")
        self.assertFalse(early["ready"], early)
        self.assertFalse(early["hover"], early)
        self.assertEqual(early["color"], rest, early)
        p.mouse.wheel(0, 140)
        p.wait_for_timeout(90)
        scrolled = body.evaluate("el=>el.scrollTop")
        self.assertGreater(scrolled, early["scroll"] + 10, (early, scrolled))
        self.assertEqual(wrap.evaluate("el=>el.querySelector('.vie-step-val').textContent"), "50")
        p.mouse.move(0, 0)
        p.wait_for_timeout(60)
        self.assertFalse(wrap.evaluate("el=>el.classList.contains('is-wheel-ready')"))
        wrap.scroll_into_view_if_needed()
        p.wait_for_timeout(320)
        box = wrap.bounding_box()
        p.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
        p.wait_for_timeout(380)
        ready = wrap.evaluate("""el => ({
          ready: el.classList.contains('is-wheel-ready'),
          color: getComputedStyle(el.querySelector('.vie-step-wheel')).color
        })""")
        self.assertTrue(ready["ready"], ready)
        self.assertNotEqual(ready["color"], rest, ready)

        def synth(dy=120, dx=0):
            return wrap.evaluate("""(el, p) => {
              const ok = el.dispatchEvent(new WheelEvent('wheel', {deltaY: p.dy, deltaX: p.dx, bubbles: true, cancelable: true}));
              return {prevented: !ok, value: el.querySelector('.vie-step-val').textContent, active: el.classList.contains('is-wheel-active')};
            }""", {"dy": dy, "dx": dx})

        before = body.evaluate("el=>el.scrollTop")
        first = synth()
        self.assertTrue(first["prevented"], first)
        self.assertEqual(first["value"], "40", first)
        during = synth()
        self.assertTrue(during["prevented"], during)
        self.assertEqual(during["value"], "40", during)
        p.mouse.wheel(0, 140)
        p.mouse.wheel(0, 140)
        p.wait_for_timeout(80)
        self.assertEqual(body.evaluate("el=>el.scrollTop"), before)
        self.assertEqual(p.inner_text("#valGlowStrengthDark"), "40")
        p.wait_for_timeout(240)
        wrap.evaluate("""el => { const b = el.querySelector('[data-dir="-1"]'); for (let i = 0; i < 8; i++) b.click(); }""")
        p.wait_for_timeout(60)
        self.assertEqual(p.inner_text("#valGlowStrengthDark"), "0")
        before_limit = body.evaluate("el=>el.scrollTop")
        at_limit = synth()
        self.assertTrue(at_limit["prevented"], at_limit)
        self.assertEqual(at_limit["value"], "0", at_limit)
        p.mouse.wheel(0, 140)
        p.mouse.wheel(0, 140)
        p.wait_for_timeout(80)
        self.assertEqual(body.evaluate("el=>el.scrollTop"), before_limit)
        self.assertEqual(p.inner_text("#valGlowStrengthDark"), "0")
        p.mouse.move(0, 0)
        p.wait_for_timeout(40)
        self.assertFalse(wrap.evaluate("el=>el.classList.contains('is-wheel-ready')"))
        p.mouse.move(700, 500)
        p.mouse.wheel(0, 160)
        p.wait_for_timeout(100)
        moved = body.evaluate("el=>el.scrollTop")
        self.assertNotEqual(moved, before_limit)
        self.assertFalse(wrap.evaluate("el=>el.classList.contains('is-wheel-active')"))
        p.wait_for_timeout(320)
        wrap.scroll_into_view_if_needed()
        p.wait_for_timeout(320)
        box = wrap.bounding_box()
        p.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
        p.wait_for_timeout(380)
        horizontal = synth(dy=0, dx=24)
        self.assertFalse(horizontal["prevented"], horizontal)
        ctrl = wrap.evaluate("""el => {
          const e = new WheelEvent('wheel', {deltaY: 120, ctrlKey: true, bubbles: true, cancelable: true});
          return {prevented: !el.dispatchEvent(e)};
        }""")
        self.assertFalse(ctrl["prevented"], ctrl)
        self.assertFalse(self.errors, self.errors)

    def _alpha7_prism_metrics(self, p, selectors):
        return p.evaluate("""sels => Object.fromEntries(sels.map(s => {
          const e = document.querySelector(s);
          if (!e) return [s, null];
          const c = getComputedStyle(e, '::before');
          return [s, {content: c.content, image: c.backgroundImage, mask: c.maskComposite,
            webkit: c.webkitMaskComposite, opacity: c.opacity, padding: c.paddingTop}];
        }))""", selectors)

    def _alpha7_seg_align(self, p):
        return p.evaluate("""() => [...document.querySelectorAll('.vie-seg-ctrl')]
          .filter(s => s.getClientRects().length).map(s => {
            const i = s.querySelector(':scope > .vie-seg-indicator');
            const b = s.querySelector(':scope > button.is-active');
            if (!i || !b) return null;
            const r = i.getBoundingClientRect(), br = b.getBoundingClientRect();
            return {label: s.getAttribute('aria-label') || '', dx: r.left - br.left, dy: r.top - br.top,
              dw: r.width - br.width, dh: r.height - br.height, opacity: parseFloat(getComputedStyle(i).opacity)};
          }).filter(Boolean)""")

    def test_alpha7_backgrounds_prism_wells(self):
        p = self.start(1440, 900)
        css = read_css_bundle()
        css_norm = re.sub(r"\s+", "", css)
        self.assertNotIn("54deg54deg", css_norm)
        for token in ("#38e8ff", "#5aa7ff", "#b48cff", "#ff7ec8", "#ffd875", "feTurbulence", "baseFrequency", "data:image/svg+xml"):
            self.assertIn(token, css)
        self.assertIn("-webkit-mask-composite:xor", css_norm)
        self.assertIn("mask-composite:exclude", css_norm)
        self.assertIn("@supports(corner-shape:superellipse(2))", css_norm)
        self.assertIsNone(re.search(r"(?<![-\w])(?:-webkit-)?mask\s*:", css), "mask shorthand resets mask-composite")
        for token in ("mask-image:", "mask-clip:content-box,border-box", "-webkit-mask-image:",
                      "-webkit-mask-clip:content-box,border-box", "-webkit-mask-composite:xor"):
            self.assertIn(token, css_norm)
        supports_idx = css_norm.find("@supports(corner-shape:superellipse(2))")
        base_css = css_norm[:supports_idx]
        self.assertRegex(base_css, r"\.vie-results-panel\{[^}]*border-radius:24px")
        self.assertRegex(base_css, r":is\(\.vie-screen,[^{]*\)\{[^}]*border-radius:18px")
        self.assertIn("vie-results-panel.vie-surface", css_norm)
        self.assertRegex(css, r"\.vie-bg-thumb\.is-mist[^\n]*conic-gradient[^\n]*#38e8ff")

        def set_theme(scheme, bg, texture="proglow", glow="blue"):
            p.locator("#openSettingsBtn").click()
            p.locator("[data-settings-tab=appearance]").click()
            panel = p.locator("[data-settings-pane=appearance]")
            panel.locator(f'[data-scheme="{scheme}"]').click()
            panel.locator(f'[data-texture="{texture}"]').click()
            panel.locator(f'[data-bg-choice="{bg}"]').click()
            panel.locator(f'[data-glow="{glow}"]').click()
            p.wait_for_timeout(340)
            p.keyboard.press("Escape")
            p.wait_for_timeout(320)

        def ambient():
            return p.evaluate("""() => {
              const a = document.querySelector('.vie-ambient');
              const c = getComputedStyle(a), b = getComputedStyle(a, '::before'), d = getComputedStyle(a, '::after');
              return {color: c.backgroundColor, image: c.backgroundImage, beforeOpacity: parseFloat(b.opacity),
                beforeDisplay: b.display, afterContent: d.content, afterOpacity: parseFloat(d.opacity),
                afterImage: d.backgroundImage,
                thumb: getComputedStyle(document.querySelector('.vie-bg-thumb.is-mist')).backgroundImage};
            }""")

        def bg_mean():
            p.evaluate("document.querySelector('.vie-app').style.visibility='hidden'")
            p.wait_for_timeout(30)
            img = Image.open(BytesIO(p.screenshot())).convert("RGB")
            mean = ImageStat.Stat(img).mean
            p.evaluate("document.querySelector('.vie-app').style.visibility=''")
            return sum(mean) / 3.0, mean

        # 深色「五彩斑斓的黑」：低亮底 + 锐利暗虹晶棱；纯背景均亮量化 <= 30/255
        set_theme("dark", "mist")
        dark_mist = ambient()
        self.assertEqual(dark_mist["color"], "rgb(5, 7, 11)")
        self.assertLessEqual(dark_mist["beforeOpacity"], 0.08, dark_mist)
        self.assertIn("conic-gradient", dark_mist["image"])
        dark_norm = dark_mist["image"].replace(" ", "")
        for rgb in ("56,232,255", "90,167,255", "180,140,255", "255,126,200"):
            self.assertIn(rgb, dark_norm, dark_mist["image"][:500])
        self.assertNotIn("repeating-linear-gradient", dark_mist["image"])
        mean_mist, channels = bg_mean()
        self.assertLessEqual(mean_mist, 30.0, (mean_mist, channels))
        self.assertIn("conic-gradient", dark_mist["thumb"])
        self.assertIn("56,232,255", dark_mist["thumb"].replace(" ", ""))

        # 深色建筑极简只微压基底，网格完整保留
        set_theme("dark", "grid")
        dark_grid = ambient()
        self.assertEqual(dark_grid["color"], "rgb(24, 27, 34)")
        self.assertGreaterEqual(dark_grid["image"].count("repeating-linear-gradient"), 2)
        self.assertTrue(1 <= dark_grid["image"].count("radial-gradient") <= 3, dark_grid["image"][:500])
        self.assertEqual(dark_grid["afterContent"], "none")
        mean_grid, channels = bg_mean()
        self.assertLessEqual(mean_grid, 42.0, (mean_grid, channels))

        # 深色极光柔网：超大舞台柔光，微颗粒噪点只降色带、不混入网格或点阵
        set_theme("dark", "mesh")
        dark_mesh = ambient()
        self.assertEqual(dark_mesh["color"], "rgb(22, 24, 29)")
        self.assertLessEqual(dark_mesh["beforeOpacity"], 0.14)
        self.assertNotIn("repeating-linear-gradient", dark_mesh["image"])
        self.assertIn("radial-gradient", dark_mesh["image"])
        self.assertNotEqual(dark_mesh["afterContent"], "none")
        self.assertLessEqual(dark_mesh["afterOpacity"], 0.08)
        self.assertIn("data:image/svg+xml", dark_mesh["afterImage"])
        mean_mesh, channels = bg_mean()
        self.assertLessEqual(mean_mesh, 42.0, (mean_mesh, channels))

        # 浅色冰川浅雾：保留 #eaf2fc 亮白冰面，棱线和高角度折光带拉出五色棱镜彩虹
        set_theme("light", "mist")
        light_mist = ambient()
        self.assertEqual(light_mist["color"], "rgb(234, 242, 252)")
        self.assertIn("conic-gradient", light_mist["image"])
        self.assertGreaterEqual(light_mist["image"].count("conic-gradient"), 4)
        light_norm = light_mist["image"].replace(" ", "")
        for rgb in ("56,232,255", "90,167,255", "180,140,255", "255,126,200", "255,216,117"):
            self.assertIn(rgb, light_norm, light_mist["image"][:600])
        self.assertIn("conic-gradient", light_mist["thumb"])
        mean_light, channels = bg_mean()
        self.assertGreater(mean_light, 210.0, (mean_light, channels))

        # 空态内容槽：外托 24px + 内槽 18px 同心，1px 利落内口 + 多层递增模糊白圈 + 四边均匀内凹
        well_selectors = [".vie-screen", ".vie-transcript > .vie-empty-state", ".vie-subtitles-box",
                          ".vie-log-box", ".vie-markdown-pre", ".vie-frame-note"]
        def wells():
            return p.evaluate("""sels => sels.map(s => {
              const e = document.querySelector(s), c = getComputedStyle(e);
              return {sel: s, border: c.borderTopWidth, borderColor: c.borderTopColor, radius: c.borderTopLeftRadius,
                corner: c.cornerShape, shadow: c.boxShadow, bg: c.backgroundImage, backdrop: c.backdropFilter,
                clip: c.clipPath, filter: c.filter, before: getComputedStyle(e, '::before').content,
                position: c.position, overflowY: c.overflowY, display: c.display};
            })""", well_selectors)
        supports_curves = p.evaluate("CSS.supports('corner-shape: superellipse(2)')")
        inner = wells()
        for w in inner:
            self.assertEqual(w["border"], "1px", w)
            self.assertNotIn(w["borderColor"], ("rgba(0, 0, 0, 0)", "transparent"), w)
            self.assertEqual(w["radius"], "18px", w)
            self.assertEqual(w["backdrop"], "none", w)
            self.assertEqual(w["clip"], "none", w)
            self.assertEqual(w["filter"], "none", w)
            layers = parse_box_shadow(w["shadow"])
            insets = [layer for layer in layers if layer["inset"]]
            outers = [layer for layer in layers if not layer["inset"]]
            self.assertGreaterEqual(len(insets), 4, (w["sel"], w["shadow"]))
            self.assertGreaterEqual(len(outers), 3, (w["sel"], w["shadow"]))
            self.assertTrue(any(layer["nums"][0] != 0 for layer in insets), (w["sel"], insets))
            self.assertTrue(any(layer["nums"][1] != 0 for layer in insets), (w["sel"], insets))
            blurs = sorted(layer["nums"][2] for layer in outers)
            self.assertTrue(all(blur > 0 for blur in blurs), (w["sel"], blurs))
            self.assertGreaterEqual(len(set(blurs)), 3, (w["sel"], blurs))
            self.assertGreater(blurs[-1], blurs[0] * 2, (w["sel"], blurs))
            for layer in layers:
                self.assertNotEqual(layer["rgba"][:3], GLOW_RGB["blue"], (w["sel"], layer))
            if supports_curves:
                self.assertEqual(w["corner"], "superellipse(2)", w)
        by_sel = {w["sel"]: w for w in inner}
        for sel in (".vie-screen", ".vie-transcript > .vie-empty-state"):
            self.assertIn("radial-gradient", by_sel[sel]["bg"], (sel, by_sel[sel]))
        for sel in (".vie-subtitles-box", ".vie-log-box", ".vie-markdown-pre", ".vie-frame-note"):
            self.assertNotIn("radial-gradient", by_sel[sel]["bg"], (sel, by_sel[sel]))
        self.assertEqual(by_sel[".vie-subtitles-box"]["before"], "none")
        self.assertEqual(by_sel[".vie-subtitles-box"]["overflowY"], "auto")
        panel_shell = p.evaluate("""() => { const e = document.querySelector('.vie-results-panel'), c = getComputedStyle(e);
          return {radius: c.borderTopLeftRadius, corner: c.cornerShape, bg: c.backdropFilter, position: c.position}; }""")
        self.assertEqual(panel_shell["radius"], "24px")
        self.assertEqual(panel_shell["position"], "relative")
        if supports_curves:
            self.assertEqual(panel_shell["corner"], "superellipse(2)")

        # Pro 1px 玻璃彩虹折射边：设置弹窗、队列弹窗、顶栏/输入/进度/主结果壳全覆盖，强度随当前模式光效联动且弱于主辉光
        p.locator("#openSettingsBtn").click()
        p.locator("[data-settings-tab=appearance]").click()
        p.wait_for_timeout(280)
        prism_sels = [".vie-settings-dialog", "#library", ".vie-topbar.vie-surface", ".vie-hero-bar.vie-surface", ".vie-progress-strip.vie-surface", ".vie-results-panel.vie-surface"]
        pro = self._alpha7_prism_metrics(p, prism_sels)
        for sel, info in pro.items():
            self.assertIsNotNone(info, sel)
            self.assertEqual(info["content"], '""', (sel, info))
            self.assertIn("conic-gradient", info["image"], (sel, info))
            for key, value in (("mask", info["mask"]), ("webkit", info["webkit"])):
                self.assertTrue("exclude" in value or "xor" in value, (sel, key, info))
                self.assertNotIn("add", value, (sel, key, info))
            self.assertEqual(info["padding"], "1px", (sel, info))
            self.assertGreater(float(info["opacity"]), 0.0, (sel, info))
        hi = float(pro[".vie-topbar.vie-surface"]["opacity"])
        self.assertLessEqual(hi, 0.85 * 0.32 + 0.002, pro[".vie-topbar.vie-surface"])
        panel = p.locator("[data-settings-pane=appearance]")
        for _ in range(6):
            panel.locator('[data-param="glowStrengthLight"] [data-dir="-1"]').click()
        p.wait_for_timeout(40)
        self.assertEqual(panel.locator("#valGlowStrengthLight").inner_text(), "25")
        low = float(self._alpha7_prism_metrics(p, [".vie-topbar.vie-surface"])[".vie-topbar.vie-surface"]["opacity"])
        self.assertGreater(low, 0.0)
        self.assertLess(low, hi * 0.4, (low, hi))
        for _ in range(6):
            panel.locator('[data-param="glowStrengthLight"] [data-dir="1"]').click()
        panel.locator('[data-glow="blue"]').click()
        p.wait_for_timeout(40)

        # native 原生模式 1px 彩虹边严格归零
        panel.locator('[data-texture="native"]').click()
        p.wait_for_timeout(60)
        native = self._alpha7_prism_metrics(p, prism_sels)
        for sel, info in native.items():
            self.assertIsNotNone(info, sel)
            self.assertTrue(info["content"] == "none" or info["image"] == "none" or float(info["opacity"]) == 0.0, (sel, info))
        panel.locator('[data-texture="proglow"]').click()
        p.wait_for_timeout(60)
        p.keyboard.press("Escape")
        p.wait_for_timeout(80)

        # 队列弹窗实际打开时同样带 1px 彩虹折射边
        p.locator("#openLibrary").click()
        p.wait_for_timeout(260)
        lib = self._alpha7_prism_metrics(p, ["#library"])["#library"]
        self.assertEqual(lib["content"], '""')
        self.assertIn("conic-gradient", lib["image"])
        self.assertTrue("exclude" in lib["mask"] or "xor" in lib["mask"])
        self.assertNotIn("add", lib["mask"])
        p.locator("#libClose").click()
        p.wait_for_timeout(100)

        # 有内容后的滚动字幕槽：柔光关闭/极轻、凸唇与四边下沉阴影不随滚动丢失、零模糊零彩虹；连续翻帧不阻塞
        self.run_job(p)
        p.wait_for_timeout(320)
        subs = p.evaluate("""() => {
          const e = document.querySelector('.vie-subtitles-box');
          const read = () => { const c = getComputedStyle(e); return {border: c.borderTopWidth, shadow: c.boxShadow,
            bg: c.backgroundImage, backdrop: c.backdropFilter, before: getComputedStyle(e, '::before').content}; };
          const before = read();
          e.scrollTop = 180;
          const after = read();
          return {hidden: e.hidden, scrollTop: e.scrollTop, scrollHeight: e.scrollHeight, clientHeight: e.clientHeight,
            before, after, screenRadial: getComputedStyle(document.querySelector('.vie-screen')).backgroundImage.includes('radial-gradient'),
            tubePseudo: getComputedStyle(e, '::before').position};
        }""")
        self.assertFalse(subs["hidden"])
        self.assertGreater(subs["scrollTop"], 0, subs)
        self.assertGreater(subs["scrollHeight"], subs["clientHeight"], subs)
        self.assertNotIn("radial-gradient", subs["before"]["bg"])
        self.assertEqual(subs["before"]["before"], "none")
        self.assertEqual(subs["before"]["backdrop"], "none")
        self.assertEqual(subs["before"]["border"], "1px")
        self.assertEqual(subs["after"]["border"], subs["before"]["border"])
        self.assertEqual(subs["after"]["shadow"], subs["before"]["shadow"])
        self.assertEqual(subs["after"]["bg"], subs["before"]["bg"])
        self.assertFalse(subs["screenRadial"], subs)
        pos0 = p.inner_text("#framePosition")
        for _ in range(4):
            p.locator("#nextFrame").click()
        self.assertNotEqual(p.inner_text("#framePosition"), pos0)
        self.assertFalse(self.errors, self.errors)

    def test_alpha7_motion_indicators_reduced_motion(self):
        p = self.start(1440, 900)
        css = read_css_bundle()
        css_norm = re.sub(r"\s+", "", css)
        for token in ("@property--vie-prism-angle", "@starting-style", "@keyframesvie-prism-sweep",
                      "@keyframesvie-prism-breathe", "@keyframesvie-primary-sheen", "@keyframesvie-copy-pop",
                      "@keyframesvie-step-pop", "@keyframesvie-pane-fade", "@keyframesvie-status-breathe",
                      "@media(prefers-reduced-motion:reduce)"):
            self.assertIn(token, css_norm)
        self.assertIsNone(re.search(r"transition(?:-property)?\s*:[^;{}]*backdrop-filter", css))
        js = read_js_bundle()
        self.assertIn("vie-prism-sweep", js)
        self.assertIn("vie-seg-indicator", js)

        def check_rows(rows, tag):
            self.assertTrue(rows, tag)
            for row in rows:
                self.assertLessEqual(abs(row["dx"]), 1.02, (tag, row))
                self.assertLessEqual(abs(row["dy"]), 1.02, (tag, row))
                self.assertLessEqual(abs(row["dw"]), 1.02, (tag, row))
                self.assertLessEqual(abs(row["dh"]), 1.02, (tag, row))
                self.assertEqual(row["opacity"], 1.0, (tag, row))

        def assert_aligned(tag):
            check_rows(self._alpha7_seg_align(p), tag)

        self.assertEqual(p.evaluate("getComputedStyle(document.documentElement).getPropertyValue('--vie-prism-angle').trim()"), "118deg")
        p.wait_for_timeout(120)
        assert_aligned("initial")

        # 自由静止：非悬停/非切换时 Pro 棱镜边零常驻动画；悬停与主按钮触发单次扫光
        self.assertEqual(p.locator(".vie-topbar").evaluate("el=>getComputedStyle(el,'::before').animationName"), "none")
        self.assertEqual(p.locator(".vie-results-panel.vie-surface").evaluate("el=>getComputedStyle(el,'::before').animationName"), "none")
        self.assertEqual(p.locator("#runBtn").evaluate("el=>getComputedStyle(el,'::before').animationName"), "none")
        p.locator(".vie-topbar").hover(position={"x": 6, "y": 6})
        self.assertEqual(p.locator(".vie-topbar").evaluate("el=>getComputedStyle(el,'::before').animationName"), "vie-prism-sweep")
        p.mouse.move(0, 0)
        p.wait_for_timeout(330)
        self.assertEqual(p.locator(".vie-topbar").evaluate("el=>getComputedStyle(el,'::before').animationName"), "none")
        p.locator("#runBtn").hover()
        self.assertEqual(p.locator("#runBtn").evaluate("el=>getComputedStyle(el,'::before').animationName"), "vie-primary-sheen")
        p.mouse.move(0, 0)

        # (a) @starting-style 设置中心微弹入场（scale .96 + opacity 0 -> 1）
        entry = p.evaluate("""() => { document.getElementById('openSettingsBtn').click();
          const m = document.getElementById('settingsModal'), d = document.querySelector('.vie-settings-dialog');
          return {m: m.getAnimations().map(a => a.transitionProperty), d: d.getAnimations().map(a => a.transitionProperty),
            scale: getComputedStyle(d).scale}; }""")
        self.assertIn("opacity", entry["m"], entry)
        self.assertIn("opacity", entry["d"], entry)
        self.assertIn("scale", entry["d"], entry)
        self.assertLess(float(entry["scale"]), 1.0, entry)
        p.wait_for_timeout(340)
        self.assertEqual(p.locator(".vie-settings-dialog").evaluate("el=>getComputedStyle(el).scale"), "1")
        p.locator("[data-settings-tab=appearance]").click()
        pane = p.locator('[data-settings-pane="appearance"]')
        self.assertEqual(pane.evaluate("el=>getComputedStyle(el).animationName"), "vie-pane-fade")
        self.assertEqual(pane.evaluate("el=>getComputedStyle(el).animationDuration"), "0.14s")
        panel = p.locator("[data-settings-pane=appearance]")

        # (b) 主题色切换触发单次 @property 棱镜柔扫 + 背景 ghost 交叉淡出；360ms 后归零清理
        sweep = p.evaluate("""() => { document.querySelector('[data-settings-pane=appearance] [data-glow=green]').click();
          return {root: document.documentElement.classList.contains('vie-prism-sweep'),
            top: getComputedStyle(document.querySelector('.vie-topbar'), '::before').animationName,
            dialog: getComputedStyle(document.querySelector('.vie-settings-dialog'), '::before').animationName,
            ghost: !!document.querySelector('.vie-ambient-ghost')}; }""")
        self.assertTrue(sweep["root"], sweep)
        self.assertEqual(sweep["top"], "vie-prism-sweep")
        self.assertEqual(sweep["dialog"], "vie-prism-sweep")
        self.assertTrue(sweep["ghost"], sweep)
        p.wait_for_timeout(380)
        idle = p.evaluate("""() => ({root: document.documentElement.classList.contains('vie-prism-sweep'),
          top: getComputedStyle(document.querySelector('.vie-topbar'), '::before').animationName,
          ghost: !!document.querySelector('.vie-ambient-ghost')})""")
        self.assertFalse(idle["root"], idle)
        self.assertEqual(idle["top"], "none")
        self.assertFalse(idle["ghost"], idle)

        # 棱镜边不抢主辉光，且随光效强度实时联动
        hi = float(self._alpha7_prism_metrics(p, [".vie-topbar.vie-surface"])[".vie-topbar.vie-surface"]["opacity"])
        for _ in range(4):
            panel.locator('[data-param="glowStrengthDark"] [data-dir="-1"]').click()
        p.wait_for_timeout(40)
        self.assertEqual(p.locator("#valGlowStrengthDark").inner_text(), "10")
        self.assertTrue(p.locator("#valGlowStrengthDark").evaluate("el=>el.classList.contains('is-stepped')"))
        self.assertEqual(p.locator("#valGlowStrengthDark").evaluate("el=>getComputedStyle(el).animationName"), "vie-step-pop")
        lo = float(self._alpha7_prism_metrics(p, [".vie-topbar.vie-surface"])[".vie-topbar.vie-surface"]["opacity"])
        self.assertGreater(lo, 0.0)
        self.assertLess(lo, hi * 0.4, (lo, hi))
        for _ in range(4):
            panel.locator('[data-param="glowStrengthDark"] [data-dir="1"]').click()
        panel.locator('[data-glow="blue"]').click()
        p.wait_for_timeout(320)
        self.assertIn("@media (prefers-reduced-motion:reduce)", css)

        # (c) 分段指示器：宽屏、设置弹窗与连续快速点击均对齐；颜色/标签切换不打断
        assert_aligned("settings after changes")
        rapid = p.evaluate("""() => { const pane = document.querySelector('[data-settings-pane=appearance]');
          for (const name of ['mist', 'grid', 'mesh', 'mist', 'plain', 'grid']) pane.querySelector('[data-bg-choice="' + name + '"]').click();
          return {active: pane.querySelector('[data-bg-choice="grid"]').classList.contains('is-active'),
            attr: document.documentElement.dataset.bgStyle, pressed: pane.querySelector('[data-bg-choice="grid"]').getAttribute('aria-pressed')}; }""")
        self.assertEqual(rapid, {"active": True, "attr": "grid", "pressed": "true"})
        p.wait_for_timeout(340)
        assert_aligned("rapid background switches")
        panel.locator('[data-bg-choice="mist"]').click()
        p.wait_for_timeout(340)
        assert_aligned("mist indicator")

        # 设置弹窗、队列、快捷浮层、下拉与问号气泡均具备 @starting-style 微弹入场
        p.keyboard.press("Escape")
        p.wait_for_timeout(140)
        pop_anim = p.evaluate("""() => { document.getElementById('pillQuality').click();
          return document.getElementById('quickPopover').getAnimations().map(a => a.transitionProperty); }""")
        self.assertIn("opacity", pop_anim, pop_anim)
        self.assertIn("scale", pop_anim, pop_anim)
        p.wait_for_timeout(260)
        p.keyboard.press("Escape")
        p.wait_for_timeout(80)
        lib_anim = p.evaluate("""() => { document.getElementById('openLibrary').click(); const l = document.getElementById('library');
          return {anims: l.getAnimations().map(a => a.transitionProperty), mask: getComputedStyle(l, '::before').maskComposite,
            bg: getComputedStyle(l, '::before').backgroundImage}; }""")
        self.assertIn("opacity", lib_anim["anims"], lib_anim)
        self.assertIn("scale", lib_anim["anims"], lib_anim)
        self.assertIn("exclude", lib_anim["mask"])
        self.assertIn("conic-gradient", lib_anim["bg"])
        p.wait_for_timeout(280)
        p.locator("#libClose").click()
        p.wait_for_timeout(90)
        dd_anim = p.evaluate("""() => { document.querySelector('.vie-dd-btn').click();
          return document.querySelector('.vie-dd-menu').getAnimations().map(a => a.transitionProperty); }""")
        self.assertIn("opacity", dd_anim, dd_anim)
        self.assertIn("scale", dd_anim, dd_anim)
        p.wait_for_timeout(250)
        p.keyboard.press("Escape")
        p.wait_for_timeout(70)
        tip_anim = p.evaluate("""() => { document.querySelector('.vie-help-btn').dispatchEvent(new Event('focus'));
          return document.getElementById('vieTooltip').getAnimations().map(a => a.transitionProperty); }""")
        self.assertIn("opacity", tip_anim, tip_anim)
        self.assertIn("scale", tip_anim, tip_anim)
        p.wait_for_timeout(240)
        p.keyboard.press("Escape")
        p.wait_for_timeout(70)

        # 运行态：进度壳棱镜缓呼吸 + 顶部绿点呼吸；任务结束即停
        p.locator("#runBtn").click()
        p.wait_for_function("document.querySelector('#progressPct').textContent==='43%'")
        running = p.evaluate("""() => ({prism: getComputedStyle(document.querySelector('.vie-progress-strip'), '::before').animationName,
          dot: getComputedStyle(document.querySelector('#healthPill .vie-status-dot')).animationName})""")
        self.assertEqual(running["prism"], "vie-prism-breathe", running)
        self.assertEqual(running["dot"], "vie-status-breathe", running)
        p.wait_for_function("document.querySelector('#progressPct').textContent==='100%'")
        p.wait_for_timeout(90)
        stopped = p.evaluate("""() => ({prism: getComputedStyle(document.querySelector('.vie-progress-strip'), '::before').animationName,
          dot: getComputedStyle(document.querySelector('#healthPill .vie-status-dot')).animationName,
          hidden: document.getElementById('stopBtn').hidden})""")
        self.assertEqual(stopped, {"prism": "none", "dot": "none", "hidden": True})

        # (d) 复制成功轻回弹 + 结果分栏微淡入；连续翻页不阻塞
        p.locator("#copySubBtn").click()
        p.wait_for_timeout(30)
        copied = p.locator("#copySubBtn").evaluate("el => ({cls: el.classList.contains('is-copied'), anim: getComputedStyle(el, '::before').animationName})")
        self.assertTrue(copied["cls"], copied)
        self.assertEqual(copied["anim"], "vie-copy-pop")
        p.locator('[data-tab="comments"]').click()
        tab_anim = p.locator("#tabComments").evaluate("el => ({name: getComputedStyle(el).animationName, dur: getComputedStyle(el).animationDuration, vis: !!el.getClientRects().length})")
        self.assertEqual(tab_anim, {"name": "vie-pane-fade", "dur": "0.14s", "vis": True})
        quick_tabs = p.evaluate("""() => { const btns = [...document.querySelectorAll('.vie-results-head [data-tab]')];
          for (const k of ['comments', 'markdown', 'comments', 'frames']) btns.find(b => b.dataset.tab === k).click();
          return {active: document.querySelector('.vie-results-head [data-tab].is-active').dataset.tab, hidden: document.querySelector('#tabFrames').hidden}; }""")
        self.assertEqual(quick_tabs, {"active": "frames", "hidden": False})
        p.wait_for_timeout(320)
        assert_aligned("rapid result tabs")

        # 全量 prefers-reduced-motion: reduce 降级
        p.emulate_media(reduced_motion="reduce")
        p.wait_for_timeout(50)
        rm = p.evaluate("""() => { const c = s => getComputedStyle(document.querySelector(s));
          return {ambient: c('.vie-ambient').transitionDuration, indicator: c('.vie-seg-indicator').transitionDuration,
            dialog: c('.vie-settings-dialog').transitionDuration, pane: c('#tabFrames').animationName}; }""")
        for key in ("ambient", "indicator", "dialog"):
            self.assertTrue(all(part.strip() == "0s" for part in rm[key].split(",")), (key, rm))
        p.locator("#openSettingsBtn").click()
        p.wait_for_timeout(20)
        self.assertTrue(all(part.strip() == "0s" for part in p.locator(".vie-settings-dialog").evaluate("el => getComputedStyle(el).transitionDuration").split(",")))
        p.locator("[data-settings-tab=appearance]").click()
        self.assertEqual(p.locator('[data-settings-pane="appearance"]').evaluate("el => getComputedStyle(el).animationName"), "none")
        no_sweep = p.evaluate("""() => { document.querySelector('[data-settings-pane=appearance] [data-glow=red]').click();
          return {top: getComputedStyle(document.querySelector('.vie-topbar'), '::before').animationName,
            ghost: !!document.querySelector('.vie-ambient-ghost'), cls: document.documentElement.classList.contains('vie-prism-sweep')}; }""")
        self.assertEqual(no_sweep, {"top": "none", "ghost": False, "cls": False})
        p.keyboard.press("Escape")
        p.wait_for_timeout(60)
        p.locator("#runBtn").hover()
        self.assertEqual(p.locator("#runBtn").evaluate("el=>getComputedStyle(el,'::before').animationName"), "none")
        p.mouse.move(0, 0)
        p.locator("#runBtn").click()
        p.wait_for_function("document.querySelector('#progressPct').textContent==='43%'")
        rm_run = p.evaluate("""() => ({prism: getComputedStyle(document.querySelector('.vie-progress-strip'), '::before').animationName,
          dot: getComputedStyle(document.querySelector('#healthPill .vie-status-dot')).animationName})""")
        self.assertEqual(rm_run, {"prism": "none", "dot": "none"})
        p.wait_for_function("document.querySelector('#progressPct').textContent==='100%'")
        p.wait_for_timeout(80)
        self.assertFalse(self.errors, self.errors)

        # 390px 窄屏：主界面、外观弹窗与切换后指示器同样对齐且零横向溢出
        pm = self.start(390, 844)
        pm.wait_for_timeout(160)
        check_rows(self._alpha7_seg_align(pm), "mobile main")
        pm.locator("#themeToggle").tap()
        pm.locator("#themeControls [data-scheme=light]").tap()
        pm.locator("#themeToggle").tap()
        pm.locator("#openSettingsBtn").click()
        pm.locator("[data-settings-tab=appearance]").click()
        pm.wait_for_timeout(300)
        check_rows(self._alpha7_seg_align(pm), "mobile settings")
        pm.locator("[data-settings-pane=appearance] [data-bg-choice=mist]").tap()
        pm.wait_for_timeout(330)
        check_rows(self._alpha7_seg_align(pm), "mobile mist switch")
        self.assertEqual(pm.evaluate("Math.max(0, document.documentElement.scrollWidth - document.documentElement.clientWidth)"), 0)
        self.assertFalse(self.errors, self.errors)

    def test_alpha8_split_glow_surface_theme_lights(self):
        p = self.start(1440, 900)
        # 旧偏好只有一个 glowStrength 时，浅/深两档都以它为初始回退；新字段各自独立持久化。
        p.evaluate("""() => localStorage.setItem('vie_prefs_v1', JSON.stringify({
          scheme:'light', texture:'proglow', bgStyle:'mesh', glow:'blue', params:{glowStrength:40}}))""")
        p.reload()
        p.wait_for_selector("#startupCover", state="detached")
        p.locator("#openSettingsBtn").click()
        p.locator("[data-settings-tab=appearance]").click()
        panel = p.locator('[data-settings-pane=appearance]')
        p.wait_for_timeout(80)
        self.assertEqual(panel.locator("#valGlowStrengthLight").inner_text(), "40")
        self.assertEqual(panel.locator("#valGlowStrengthDark").inner_text(), "40")
        inline = p.evaluate("""() => { const s=document.documentElement.style;
          return {old:s.getPropertyValue('--vie-glow-strength'), light:s.getPropertyValue('--vie-glow-strength-light'),
            dark:s.getPropertyValue('--vie-glow-strength-dark')}; }""")
        self.assertEqual(inline, {"old": "", "light": "0.4", "dark": "0.4"})
        self.assertEqual(p.evaluate("getComputedStyle(document.documentElement).getPropertyValue('--vie-glow-strength').trim()"), "0.4")
        for _ in range(3):
            panel.locator('[data-param="glowStrengthLight"] [data-dir="1"]').click()
        for _ in range(2):
            panel.locator('[data-param="glowStrengthDark"] [data-dir="-1"]').click()
        self.assertEqual(panel.locator("#valGlowStrengthLight").inner_text(), "70")
        self.assertEqual(panel.locator("#valGlowStrengthDark").inner_text(), "20")
        self.assertEqual(p.evaluate("getComputedStyle(document.documentElement).getPropertyValue('--vie-glow-strength').trim()"), "0.7")
        panel.locator('[data-scheme="dark"]').click()
        p.wait_for_timeout(40)
        self.assertEqual(p.evaluate("getComputedStyle(document.documentElement).getPropertyValue('--vie-glow-strength').trim()"), "0.2")
        self.assertEqual(panel.locator("#valGlowStrengthLight").inner_text(), "70")
        panel.locator('[data-scheme="light"]').click()
        p.wait_for_timeout(40)
        self.assertEqual(p.evaluate("getComputedStyle(document.documentElement).getPropertyValue('--vie-glow-strength').trim()"), "0.7")
        stored = p.evaluate("JSON.parse(localStorage.getItem('vie_prefs_v1'))")
        self.assertEqual(stored["params"]["glowStrengthLight"], 70)
        self.assertEqual(stored["params"]["glowStrengthDark"], 20)
        self.assertNotIn("glowStrength", stored["params"])
        p.reload()
        p.wait_for_selector("#startupCover", state="detached")
        p.locator("#openSettingsBtn").click()
        p.locator("[data-settings-tab=appearance]").click()
        p.wait_for_timeout(60)
        self.assertEqual(panel.locator("#valGlowStrengthLight").inner_text(), "70")
        self.assertEqual(panel.locator("#valGlowStrengthDark").inner_text(), "20")
        self.assertEqual(p.evaluate("document.documentElement.style.getPropertyValue('--vie-glow-strength')"), "")
        self.assertEqual(p.evaluate("getComputedStyle(document.documentElement).getPropertyValue('--vie-glow-strength').trim()"), "0.7")
        panel.locator('[data-scheme="dark"]').click()
        p.wait_for_timeout(40)
        self.assertEqual(p.evaluate("getComputedStyle(document.documentElement).getPropertyValue('--vie-glow-strength').trim()"), "0.2")
        panel.locator('[data-scheme="light"]').click()
        p.wait_for_timeout(40)

        # 界面阴影强度独立于浮窗投影：三个主面板与免责声明在浅/深都随它真实变化。
        p.click('#resetParamsBtn')
        p.wait_for_timeout(40)
        self.assertEqual(panel.locator("#valGlowStrengthLight").inner_text(), "85")
        self.assertEqual(panel.locator("#valGlowStrengthDark").inner_text(), "50")
        self.assertEqual(panel.locator("#valSurfaceShadowDepth").inner_text(), "100")
        self.assertEqual(panel.locator("#valShadowDepth").inner_text(), "60")
        surface_sels = [".vie-topbar", ".vie-hero-bar", ".vie-results-panel", ".vie-disclaimer"]
        def surface_shadows():
            return p.evaluate("""sels => sels.map(s => getComputedStyle(document.querySelector(s)).boxShadow)""", surface_sels)
        for scheme in ("light", "dark"):
            panel.locator(f'[data-scheme="{scheme}"]').click()
            p.wait_for_timeout(40)
            hi = surface_shadows()
            for sel, shadow in zip(surface_sels, hi):
                self.assertGreaterEqual(len(parse_box_shadow(shadow)), 3, (scheme, sel, shadow))
            for _ in range(3):
                panel.locator('[data-param="surfaceShadowDepth"] [data-dir="-1"]').click()
            self.assertEqual(panel.locator("#valSurfaceShadowDepth").inner_text(), "70")
            self.assertEqual(panel.locator("#valShadowDepth").inner_text(), "60")
            p.wait_for_timeout(260)
            lo = surface_shadows()
            for sel, old, new in zip(surface_sels, hi, lo):
                self.assertNotEqual(old, new, (scheme, sel, old, new))
            for _ in range(2):
                panel.locator('[data-param="shadowDepth"] [data-dir="-1"]').click()
            self.assertEqual(panel.locator("#valShadowDepth").inner_text(), "40")
            self.assertEqual(surface_shadows(), lo, scheme)
            for _ in range(2):
                panel.locator('[data-param="shadowDepth"] [data-dir="1"]').click()
            for _ in range(3):
                panel.locator('[data-param="surfaceShadowDepth"] [data-dir="1"]').click()
            self.assertEqual(surface_shadows(), hi, scheme)

        # 四主题色：全局舞台柔光、主结果面板底部光效与折射边均随主题通道变化；浅/深对比度均 >= 4.5。
        p.click('#resetParamsBtn')
        p.wait_for_timeout(40)
        ambient_sigs, panel_shadow_sigs = {}, {}
        for scheme in ("light", "dark"):
            panel.locator(f'[data-scheme="{scheme}"]').click()
            panel.locator('[data-texture="proglow"]').click()
            panel.locator('[data-bg-choice="mesh"]').click()
            for glow, theme in GLOW_RGB.items():
                panel.locator(f'[data-glow="{glow}"]').click()
                p.wait_for_timeout(40)
                data = p.evaluate("""() => {
                  const a=document.querySelector('.vie-ambient'), panel=document.querySelector('.vie-results-panel');
                  const root=getComputedStyle(document.documentElement), btn=getComputedStyle(document.querySelector('#runBtn')), body=getComputedStyle(document.body);
                  return {ambient:getComputedStyle(a).backgroundImage, sec:root.getPropertyValue('--vie-glow-sec-rgb').trim(),
                    panelImage:getComputedStyle(panel).backgroundImage, panelShadow:getComputedStyle(panel).boxShadow,
                    primaryBg:btn.backgroundColor, primaryFg:btn.color, bodyBg:body.backgroundColor, bodyFg:body.color};
                }""")
                sec = tuple(int(x.strip()) for x in data["sec"].split(","))
                self.assertEqual(len(sec), 3)
                self.assertNotEqual(sec, theme)
                amb_colors = [entry[:3] for entry in css_rgba_entries(data["ambient"])]
                self.assertIn(theme, amb_colors, (scheme, glow, data["ambient"][:600]))
                self.assertNotIn(sec, amb_colors, (scheme, glow, data["ambient"][:600]))
                panel_colors = [entry[:3] for entry in css_rgba_entries(data["panelImage"] + " | " + data["panelShadow"])]
                self.assertIn(theme, panel_colors, (scheme, glow, data["panelImage"][:600], data["panelShadow"]))
                self.assertIn("radial-gradient", data["panelImage"], (scheme, glow))
                self.assertGreaterEqual(contrast_ratio(parse_css_color(data["primaryFg"]), parse_css_color(data["primaryBg"])), 4.5,
                                        (scheme, glow, data["primaryFg"], data["primaryBg"]))
                self.assertGreaterEqual(contrast_ratio(parse_css_color(data["bodyFg"]), parse_css_color(data["bodyBg"])), 4.5,
                                        (scheme, glow, data["bodyFg"], data["bodyBg"]))
                ambient_sigs[(scheme, glow)] = data["ambient"]
                panel_shadow_sigs[(scheme, glow)] = data["panelShadow"]
        for scheme in ("light", "dark"):
            self.assertEqual(len({ambient_sigs[(scheme, glow)] for glow in GLOW_RGB}), 4, scheme)
            self.assertEqual(len({panel_shadow_sigs[(scheme, glow)] for glow in GLOW_RGB}), 4, scheme)

        # 隐藏 .vie-app 后的纯背景均亮：深色 mist <= 30/255，默认深色光效 50% 的 mesh/grid <= 42/255。
        panel.locator('[data-scheme="dark"]').click()
        panel.locator('[data-texture="proglow"]').click()
        def bg_mean():
            p.evaluate("""() => { document.querySelector('.vie-app').style.visibility='hidden';
              const modal=document.getElementById('settingsModal'); if(modal) modal.style.visibility='hidden'; }""")
            p.wait_for_timeout(30)
            image = Image.open(BytesIO(p.screenshot())).convert("RGB")
            mean = ImageStat.Stat(image).mean
            p.evaluate("""() => { document.querySelector('.vie-app').style.visibility='';
              const modal=document.getElementById('settingsModal'); if(modal) modal.style.visibility=''; }""")
            return sum(mean) / 3.0, mean
        for bg, limit in (("mist", 30.0), ("mesh", 42.0), ("grid", 42.0)):
            panel.locator(f'[data-bg-choice="{bg}"]').click()
            p.wait_for_timeout(360)
            mean, channels = bg_mean()
            self.assertLessEqual(mean, limit, (bg, mean, channels))
        self.assertFalse(self.errors, self.errors)

    def test_alpha9_surgical_frontend_finish(self):
        p = self.start(1440, 900)
        self.assertEqual(p.inner_text("#versionBadge"), "0.1.3-alpha.6")
        self.assertIn("0.1.3-alpha.6", p.title())
        self.assertIn("vie-shell-0.1.3-alpha6-v1", (WEB / "sw.js").read_text(encoding="utf-8"))

        def bare_checkboxes():
            return p.evaluate("""() => [...document.querySelectorAll('input[type=checkbox]')]
              .filter(el => {
                const s = getComputedStyle(el);
                const hiddenSwitch = el.closest('.vie-switch') && s.opacity === '0';
                const custom = (s.appearance === 'none' || s.webkitAppearance === 'none') &&
                  (el.closest('.vie-chip-check') || el.classList.contains('vie-pick-check'));
                return !hiddenSwitch && !custom;
              }).map(el => el.id || el.value || el.className)""")

        def check_switches():
            tracks = p.evaluate("""() => [...document.querySelectorAll('.vie-switch-track')].map(track => {
              const s = getComputedStyle(track), dot = getComputedStyle(track, '::after');
              const tf = dot.transform === 'none' ? 'matrix(1,0,0,1,0,0)' : dot.transform;
              const m = new DOMMatrixReadOnly(tf);
              const y = parseFloat(dot.top) + m.m42 + parseFloat(dot.height) / 2;
              return {shadow: s.boxShadow, overflow: s.overflow, visible: !!track.getClientRects().length && track.offsetHeight > 0,
                dy: Math.abs(y - track.offsetHeight / 2)};
            })""")
            self.assertTrue(tracks)
            for track in tracks:
                self.assertEqual(track["overflow"], "hidden", track)
                white = [a for a in css_rgba_entries(track["shadow"]) if a[0] >= 235 and a[1] >= 235 and a[2] >= 235 and a[3] > .05]
                self.assertFalse(white, track)
                if track["visible"]:
                    self.assertLessEqual(track["dy"], .5, track)

        self.assertEqual(bare_checkboxes(), [])
        check_switches()

        def search_mock(route):
            q = (route.request.post_data_json or {}).get("q", "")
            rows = [dict(id=JOB, title="测试视频", kind="soft", sec=14, text="片段 8")] if q == "片段" else []
            route.fulfill(json=dict(ok=True, rows=rows))
        p.route("**/api/library/search", search_mock)
        p.route("**/api/queue", lambda route: route.fulfill(json=dict(ok=True, rows=[])))

        self.submitted = None
        p.click("#openLibrary")
        p.wait_for_selector("#library[open]")
        for panel in ("queue", "history", "export", "ask"):
            p.click(f'[data-panel="{panel}"]')
            p.wait_for_timeout(70)
            self.assertEqual(bare_checkboxes(), [], panel)
            if panel in ("queue", "history"):
                check_switches()
        p.click('[data-panel="export"]')
        self.assertEqual(p.locator("#fields .vie-chip-check").count(), 5)
        p.locator("#fields .vie-chip-check", has_text="热评树").locator("input").check()
        self.assertTrue(p.locator("#fields .vie-chip-check", has_text="热评树").locator("input").is_checked())
        chip = p.locator("#fields .vie-chip-check input").first.evaluate(
            "el=>{const s=getComputedStyle(el);return [s.appearance,s.webkitAppearance,s.borderTopLeftRadius]}")
        self.assertEqual(chip, ["none", "none", "5px"])
        p.click('[data-panel="history"]')
        p.check("#deep")
        self.assertTrue(p.is_checked("#deep"))
        check_switches()
        p.fill("#query", "片段")
        p.wait_for_selector("#hits .vie-pick-check")
        pick_style = p.locator("#hits .vie-pick-check").first.evaluate(
            "el=>{const s=getComputedStyle(el);return [s.appearance,s.webkitAppearance,s.borderTopLeftRadius]}")
        self.assertEqual(pick_style, ["none", "none", "6px"])
        self.assertEqual(bare_checkboxes(), [])
        p.locator("#hits .vie-pick-hit").first.click()
        self.assertTrue(p.locator("#hits .vie-pick-check").first.is_checked())
        self.assertFalse(p.locator("#combine").is_disabled())
        p.fill("#query", "标题【】 https://b23.tv/abc123。")
        p.wait_for_selector("#newLink", state="visible")
        p.click("#newLink")
        p.wait_for_function("document.querySelector('#videoUrlInput').value==='https://b23.tv/abc123'")
        p.wait_for_timeout(120)
        self.assertIsNotNone(self.submitted)
        self.assertEqual(self.submitted.get("video_url"), "https://b23.tv/abc123")
        self.assertNotIn("video_urls", self.submitted)
        p.wait_for_function("document.querySelector('#progressPct').textContent==='100%'")
        p.wait_for_timeout(120)
        after_job = p.evaluate("""() => {
          const e=document.querySelector('.vie-screen'), c=getComputedStyle(e);
          const s=document.querySelector('.vie-subtitles-box'), sc=getComputedStyle(s);
          return {image:c.backgroundImage,bg:c.backgroundColor,backdrop:c.backdropFilter,shadow:c.boxShadow,
            subImage:sc.backgroundImage,subBg:sc.backgroundColor,subShadow:sc.boxShadow};
        }""")
        self.assertEqual(after_job["bg"], "rgb(18, 20, 24)")
        self.assertEqual(after_job["image"], "none")
        self.assertEqual(after_job["backdrop"], "none")
        self.assertEqual(after_job["subBg"], "rgb(18, 20, 24)")
        self.assertEqual(after_job["subImage"], "none")
        for key in ("shadow", "subShadow"):
            hits = [a for a in css_rgba_entries(after_job[key] + " | " + after_job["subImage"]) if a[:3] == GLOW_RGB["blue"]]
            self.assertFalse(hits, (key, after_job))

        messy = ('标题【合集】😀 https://www.bilibili.com/video/BV1JE411F741?p=1，另见 BV1xx411c7mD！\n'
                 '粘连https://b23.tv/abc123https://youtu.be/dQw4w9WgXcQ 以及\n'
                 'bilibili.com/video/BV1JE411F741?p=2）】"\' 重复 https://b23.tv/abc123。\n'
                 '其他 https://example.org/a?x=1&y=2。')
        expected = [
            "https://www.bilibili.com/video/BV1JE411F741?p=1",
            "BV1xx411c7mD",
            "https://b23.tv/abc123",
            "https://youtu.be/dQw4w9WgXcQ",
            "https://bilibili.com/video/BV1JE411F741?p=2",
            "https://example.org/a?x=1&y=2",
        ]
        p.fill("#videoUrlInput", messy)
        p.wait_for_timeout(80)
        self.assertEqual(p.inner_text("#urlCount"), "6 条链接")
        self.assertGreater(p.locator("#videoUrlInput").evaluate("el=>el.getBoundingClientRect().height"), 42)
        tools = p.evaluate("""() => {
          const input=document.querySelector('#videoUrlInput'), tools=document.querySelector('.vie-url-tools');
          const ir=input.getBoundingClientRect(), tr=tools.getBoundingClientRect();
          const kids=[...tools.children].filter(n=>n.getClientRects().length).map(n=>{const r=n.getBoundingClientRect();return {l:r.left,r:r.right,t:r.top,b:r.bottom}});
          return {count:kids.length,covers:tr.left<ir.right-1,
            overlap:kids.some((a,i)=>kids.slice(i+1).some(b=>Math.min(a.r,b.r)-Math.max(a.l,b.l)>1 && Math.min(a.b,b.b)-Math.max(a.t,b.t)>1))};
        }""")
        self.assertGreaterEqual(tools["count"], 4)
        self.assertFalse(tools["covers"], tools)
        self.assertFalse(tools["overlap"], tools)
        self.assertTrue(p.locator("#copyVideo").is_visible())
        self.assertTrue(p.locator("#clearVideo").is_visible())
        self.submitted = None
        p.click("#runBtn")
        p.wait_for_function("document.querySelector('#progressPct').textContent==='100%'")
        self.assertEqual(self.submitted.get("video_urls"), expected)
        self.assertEqual(self.submitted.get("video_url"), expected[0])

        p.click("#clearVideo")
        p.wait_for_timeout(50)
        self.assertEqual(p.input_value("#videoUrlInput"), "")
        self.assertLess(p.locator("#videoUrlInput").evaluate("el=>el.getBoundingClientRect().height"), 42)
        self.assertTrue(p.locator("#urlCount").is_hidden())
        self.assertTrue(p.locator("#copyVideo").is_hidden())
        self.assertTrue(p.locator("#clearVideo").is_hidden())
        self.assertTrue(p.locator("#pasteVideo").is_visible())
        p.evaluate("navigator.clipboard.writeText('附加 https://example.net/v/9 😀')")
        p.fill("#videoUrlInput", "https://b23.tv/abc123")
        p.click("#pasteVideo")
        p.wait_for_timeout(80)
        self.assertEqual(p.input_value("#videoUrlInput"), "https://b23.tv/abc123\nhttps://example.net/v/9")
        p.click("#copyVideo")
        self.assertEqual(p.evaluate("navigator.clipboard.readText()").replace("\r\n", "\n"), p.input_value("#videoUrlInput"))
        p.evaluate("navigator.clipboard.writeText('附加 https://example.net/v/9 😀')")
        p.locator("#videoUrlInput").focus()
        p.keyboard.press("Control+A")
        p.click("#pasteVideo")
        p.wait_for_timeout(80)
        self.assertEqual(p.input_value("#videoUrlInput"), "https://example.net/v/9")
        p.click("#clearVideo")
        p.evaluate("navigator.clipboard.writeText('标题【】 https://b23.tv/silent01，')")
        p.locator("#videoUrlInput").click(position={"x": 20, "y": 12})
        p.wait_for_function("document.querySelector('#videoUrlInput').value==='https://b23.tv/silent01'")
        p.click("#clearVideo")
        p.evaluate("navigator.clipboard.writeText('没有链接的文字')")
        p.locator("#videoUrlInput").click(position={"x": 20, "y": 12})
        p.wait_for_timeout(120)
        self.assertEqual(p.input_value("#videoUrlInput"), "")

        def toolbar_info():
            return p.evaluate("""() => {
              const tb=document.querySelector('.vie-sub-toolbar-single');
              const cs=s=>getComputedStyle(document.querySelector(s));
              const sep=document.querySelector('.vie-sub-toolbar-sep');
              const controls=[...tb.querySelectorAll('button,.vie-key-filter,.vie-sub-toolbar-sep')]
                .filter(n=>n.getClientRects().length && getComputedStyle(n).display!=='none')
                .map(n=>{const r=n.getBoundingClientRect();return {l:r.left,r:r.right,t:r.top,b:r.bottom}});
              const box=tb.getBoundingClientRect();
              return {leftShadow:cs('.vie-sub-toolbar-left').boxShadow,rightShadow:cs('.vie-sub-toolbar-right').boxShadow,
                leftBorder:cs('.vie-sub-toolbar-left').borderTopWidth,rightBorder:cs('.vie-sub-toolbar-right').borderTopWidth,
                sepW:sep.getBoundingClientRect().width,sepH:sep.getBoundingClientRect().height,sepDisplay:getComputedStyle(sep).display,
                fit:controls.every(c=>c.l>=box.left-1 && c.r<=box.right+1),
                overlap:controls.some((a,i)=>controls.slice(i+1).some(b=>Math.min(a.r,b.r)-Math.max(a.l,b.l)>2 && Math.min(a.b,b.b)-Math.max(a.t,b.t)>2)),
                x:Math.max(0,document.documentElement.scrollWidth-document.documentElement.clientWidth)};
            }""")
        for width in (1440, 1280, 390):
            p.set_viewport_size({"width": width, "height": 900 if width > 400 else 844})
            p.wait_for_timeout(140)
            info = toolbar_info()
            self.assertEqual(info["leftShadow"], "none", (width, info))
            self.assertEqual(info["rightShadow"], "none", (width, info))
            self.assertEqual(info["leftBorder"], "0px", (width, info))
            self.assertEqual(info["rightBorder"], "0px", (width, info))
            self.assertTrue(info["fit"], (width, info))
            self.assertFalse(info["overlap"], (width, info))
            self.assertEqual(info["x"], 0, (width, info))
            if width > 400:
                self.assertEqual(info["sepW"], 1, (width, info))
                self.assertGreater(info["sepH"], 10, (width, info))
                self.assertNotEqual(info["sepDisplay"], "none", (width, info))
        p.set_viewport_size({"width": 1440, "height": 900})
        p.wait_for_timeout(140)

        p.click("#openPoolBtn")
        p.wait_for_selector("#poolPresetBar .vie-accent-btn")
        p.click("#poolPresetBar .vie-accent-btn")
        p.wait_for_selector("#poolNodeList .vie-switch input[type=checkbox]")
        self.assertIsNotNone(p.locator("#poolNodeList .vie-switch input[type=checkbox]").first.evaluate("el=>el.closest('.vie-switch')"))
        self.assertEqual(bare_checkboxes(), [])
        check_switches()
        p.keyboard.press("Escape")
        p.wait_for_timeout(180)

        p.click("#openSettingsBtn")
        p.click("[data-settings-tab=appearance]")
        panel = p.locator('[data-settings-pane="appearance"]')
        p.wait_for_timeout(80)
        panel.locator('[data-scheme="dark"]').click()
        panel.locator('[data-texture="proglow"]').click()
        panel.locator('[data-bg-choice="mesh"]').click()
        panel.locator('[data-glow="blue"]').click()
        p.wait_for_timeout(340)
        wait_settled(p)
        check_switches()
        dark_mesh = p.evaluate("""() => { const a=document.querySelector('.vie-ambient'), c=getComputedStyle(a);
          return {color:c.backgroundColor,image:c.backgroundImage}; }""")
        self.assertEqual(dark_mesh["color"], "rgb(22, 24, 29)")
        self.assertIn("66, 133, 244", dark_mesh["image"])
        self.assertNotIn("36, 78, 196", dark_mesh["image"])
        self.assertNotIn("88, 198, 232", dark_mesh["image"])
        self.assertNotIn("repeating-linear-gradient", dark_mesh["image"])
        p.keyboard.press("Escape")
        p.wait_for_timeout(300)
        p.evaluate("""() => { document.querySelector('.vie-app').style.visibility='hidden';
          const toast=document.querySelector('#completedToast'); if(toast) toast.style.display='none'; }""")
        p.wait_for_timeout(60)
        shot = Image.open(BytesIO(p.screenshot())).convert("RGB")
        w, h = shot.size
        def patch_mean(x, y, r=20):
            return sum(ImageStat.Stat(shot.crop((x, y, x + r, y + r))).mean) / 3.0
        xs = [int(w * f) for f in (.06, .22, .38, .5, .62, .78, .94)]
        top = [patch_mean(x - 10, 2, 20) for x in xs]
        bottom = [patch_mean(x - 10, h - 22, 20) for x in xs]
        overall = sum(ImageStat.Stat(shot).mean) / 3.0
        p.evaluate("""() => { document.querySelector('.vie-app').style.visibility='';
          const toast=document.querySelector('#completedToast'); if(toast) toast.style.display=''; }""")
        self.assertLessEqual(overall, 42.0, overall)
        self.assertGreater(sum(top) / len(top), sum(bottom) / len(bottom) + 0.8, (top, bottom))
        self.assertLess(max(top) - min(top), 18.0, top)
        for i in range(1, len(top) - 1):
            neighbors = (top[i - 1] + top[i + 1]) / 2
            self.assertLess(top[i], neighbors * 1.35 + 2.0, (i, top))

        # 深色明暗极性按实际父容器不反转。
        dark_pairs = [
            ("#openSettingsBtn", ".vie-topbar"),
            ("#copySubBtn", ".vie-results-panel"),
            ("#subMoreBtn", ".vie-results-panel"),
            ("#pasteVideo", "#inputPaneUrl"),
            ("#themeControls .vie-seg-ctrl .vie-seg-indicator", "#themeControls .vie-seg-ctrl"),
            (".vie-topbar.vie-surface", ".vie-screen"),
        ]
        levels = p.evaluate("""pairs => pairs.map(([child, parent]) => {
          const c = document.querySelector(child);
          const p = c ? (c.closest(parent) || document.querySelector(parent)) : null;
          return {child, parent, childColor:c ? getComputedStyle(c).backgroundColor : null,
            parentColor:p ? getComputedStyle(p).backgroundColor : null};
        })""", dark_pairs)
        for row in levels:
            self.assertTrue(row["childColor"] and row["parentColor"], row)
            child_rgb, parent_rgb = parse_css_color(row["childColor"]), parse_css_color(row["parentColor"])
            self.assertGreater(relative_luminance(child_rgb), relative_luminance(parent_rgb), row)

        p.click("#openSettingsBtn")
        p.click("[data-settings-tab=appearance]")
        p.wait_for_timeout(80)
        wait_settled(p)
        indicator_sel = '[data-settings-pane="appearance"] .vie-seg-ctrl .vie-seg-indicator'
        glow_carriers = [indicator_sel, ".vie-settings-dialog"]
        flat_carriers = ["#openSettingsBtn", "#subMoreBtn"]
        sec = (88, 198, 232)
        for sel in flat_carriers:
            style = p.evaluate("""s => { const c=getComputedStyle(document.querySelector(s));
              return {bg:c.backgroundColor,shadow:c.boxShadow,image:c.backgroundImage}; }""", sel)
            self.assertEqual(parse_css_color(style["bg"]), (42, 47, 58), (sel, style))
            self.assertEqual(style["image"], "none", (sel, style))
            fog = [e for e in css_rgba_entries(style["shadow"] + " | " + style["image"])
                   if e[:3] in (GLOW_RGB["blue"], sec)]
            self.assertFalse(fog, (sel, style))
        high = {}
        for sel in glow_carriers:
            high[sel] = self._alpha6_glow_metrics(p, sel)
            self.assertTrue(high[sel]["has"], (sel, high[sel]))
            self.assertGreater(high[sel]["max"], 0.0, (sel, high[sel]))
        for _ in range(4):
            panel.locator('[data-param="glowStrengthDark"] [data-dir="-1"]').click()
        self.assertEqual(panel.locator("#valGlowStrengthDark").inner_text(), "10")
        p.wait_for_timeout(40)
        for sel in glow_carriers:
            low = self._alpha6_glow_metrics(p, sel)
            self.assertTrue(low["has"], (sel, low))
            self.assertGreater(low["max"], 0.0, (sel, low))
            self.assertGreater(high[sel]["max"], low["max"], (sel, high[sel], low))
        for _ in range(4):
            panel.locator('[data-param="glowStrengthDark"] [data-dir="1"]').click()
        panel.locator('[data-texture="native"]').click()
        p.wait_for_timeout(60)
        for sel in flat_carriers + glow_carriers:
            self.assertFalse(self._alpha6_glow_metrics(p, sel)["has"], sel)
        panel.locator('[data-texture="proglow"]').click()
        panel.locator('[data-scheme="light"]').click()
        panel.locator('[data-glow="blue"]').click()
        p.wait_for_timeout(80)
        wait_settled(p)
        check_switches()
        light_style = p.evaluate("""() => { const c=getComputedStyle(document.querySelector('#openSettingsBtn'));
          return {bg:c.backgroundColor,shadow:c.boxShadow,image:c.backgroundImage}; }""")
        self.assertEqual(parse_css_color(light_style["bg"]), (255, 255, 255))
        self.assertIn("0.88", light_style["bg"])
        self.assertTrue(self._alpha6_glow_metrics(p, "#openSettingsBtn")["has"])
        self.assertFalse([e for e in css_rgba_entries(light_style["shadow"] + " | " + light_style["image"]) if e[:3] == sec])
        panel.locator('[data-bg-choice="mesh"]').click()
        p.wait_for_timeout(340)
        wait_settled(p)
        light_mesh = p.evaluate("""() => { const c=getComputedStyle(document.querySelector('.vie-ambient'));
          return {color:c.backgroundColor,image:c.backgroundImage}; }""")
        self.assertEqual(light_mesh["color"], "rgb(242, 245, 251)")
        alphas = [a[3] for a in css_rgba_entries(light_mesh["image"])]
        self.assertTrue(alphas and max(alphas) <= .18 + 1e-6, (alphas, light_mesh))
        self.assertFalse(self.errors, self.errors)

    def test_beta1_dark_polarity_segment_snap_and_wide_toolbar(self):
        p = self.start(1440, 900)
        self.run_job(p)
        p.wait_for_function("!document.querySelector('#copySubBtn').disabled && !document.querySelector('#subMoreBtn').disabled")
        p.wait_for_timeout(400)

        # 1) 深色明暗极性：按实际父容器逐对校验相对亮度，凸起控制必须亮于其容器。
        pairs = [
            ("#openSettingsBtn", ".vie-topbar"),
            ("#copySubBtn", ".vie-results-panel"),
            ("#subMoreBtn", ".vie-results-panel"),
            ("#pasteVideo", "#inputPaneUrl"),
            ("#themeControls .vie-seg-ctrl .vie-seg-indicator", "#themeControls .vie-seg-ctrl"),
            (".vie-topbar.vie-surface", ".vie-screen"),
        ]
        levels = p.evaluate("""pairs => pairs.map(([child, parent]) => {
          const c = document.querySelector(child);
          const p = c ? (c.closest(parent) || document.querySelector(parent)) : null;
          return {child, parent, childColor:c ? getComputedStyle(c).backgroundColor : null,
            parentColor:p ? getComputedStyle(p).backgroundColor : null};
        })""", pairs)
        for row in levels:
            self.assertTrue(row["childColor"] and row["parentColor"], row)
            child_rgb, parent_rgb = parse_css_color(row["childColor"]), parse_css_color(row["parentColor"])
            self.assertGreater(relative_luminance(child_rgb), relative_luminance(parent_rgb), row)

        # 2) 切到隐藏外观页的瞬间，滑块必须先瞬移贴合；可见态切选项仍保留 240ms 平滑滑动。
        p.click("#openSettingsBtn")
        p.locator("[data-settings-tab=appearance]").click()
        snap_js = """() => {
          const pane = document.querySelector('[data-settings-pane="appearance"]');
          const seg = pane.querySelector('.vie-seg-ctrl');
          const ind = seg.querySelector(':scope > .vie-seg-indicator');
          const active = seg.querySelector(':scope > button.is-active');
          const a = active.getBoundingClientRect(), i = ind.getBoundingClientRect();
          return {dx:Math.abs(i.left - a.left), dy:Math.abs(i.top - a.top),
            dw:Math.abs(i.width - a.width), dh:Math.abs(i.height - a.height),
            opacity:parseFloat(getComputedStyle(ind).opacity)};
        }"""
        snap = p.evaluate(snap_js)
        self.assertLessEqual(snap["dx"], 1.1, snap)
        self.assertLessEqual(snap["dy"], 1.1, snap)
        self.assertLessEqual(snap["dw"], 1.1, snap)
        self.assertLessEqual(snap["dh"], 1.1, snap)
        self.assertGreaterEqual(snap["opacity"], .99, snap)
        p.wait_for_timeout(30)
        seg = p.locator('[data-settings-pane="appearance"] .vie-seg-ctrl').first
        seg.locator('[data-scheme="light"]').click()
        smooth = p.evaluate("""() => {
          const seg = document.querySelector('[data-settings-pane="appearance"] .vie-seg-ctrl');
          const ind = seg.querySelector(':scope > .vie-seg-indicator');
          return {transition:getComputedStyle(ind).transitionDuration};
        }""")
        self.assertIn("0.24s", smooth["transition"], smooth)
        p.wait_for_timeout(340)
        moved = p.evaluate(snap_js)
        self.assertLessEqual(moved["dx"], 1.1, moved)
        self.assertLessEqual(moved["dw"], 1.1, moved)
        seg.locator('[data-scheme="dark"]').click()
        p.wait_for_timeout(300)
        p.keyboard.press("Escape")
        p.wait_for_timeout(160)

        # 3) 宽屏 1280x800 与 1440x900 跑完任务（含 原始/整理）后，字幕工具栏单排零折行。
        for w, h in ((1280, 800), (1440, 900)):
            p.set_viewport_size({"width": w, "height": h})
            p.wait_for_timeout(160)
            self.run_job(p)
            p.wait_for_timeout(160)
            info = p.evaluate("""() => {
              const tb = document.querySelector('.vie-sub-toolbar-single');
              const version = document.querySelector('#subVersionCtrl');
              const box = tb.getBoundingClientRect();
              const controls = [...tb.querySelectorAll('button,.vie-key-filter,.vie-sub-toolbar-sep')]
                .filter(n => n.getClientRects().length && getComputedStyle(n).display !== 'none' && getComputedStyle(n).visibility !== 'hidden')
                .map(n => n.getBoundingClientRect());
              const centers = controls.map(r => (r.top + r.bottom) / 2);
              return {versionVisible:!version.hidden && version.getClientRects().length > 0,
                wrap:getComputedStyle(tb).flexWrap, dev:Math.max(...centers) - Math.min(...centers),
                fit:controls.every(r => r.left >= box.left - 1 && r.right <= box.right + 1),
                x:Math.max(0, document.documentElement.scrollWidth - document.documentElement.clientWidth)};
            }""")
            self.assertTrue(info["versionVisible"], (w, h, info))
            self.assertEqual(info["wrap"], "nowrap", (w, h, info))
            self.assertLessEqual(info["dev"], 4.0, (w, h, info))
            self.assertTrue(info["fit"], (w, h, info))
            self.assertEqual(info["x"], 0, (w, h, info))
        self.assertFalse(self.errors, self.errors)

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


    def test_alpha6_quality_lock_unlocked_hides_icons(self):
        p = self.start(1280, 800)
        p.locator("#openSettingsBtn").click()

        def lock_state():
            return p.evaluate("""() => [...document.querySelectorAll('.vie-qual-btn[data-needs-auth="true"]')].map(b => {
              const ico = b.querySelector('.vie-lock-ico');
              return {q: b.dataset.quality, locked: b.classList.contains('is-locked'),
                display: getComputedStyle(ico).display, visible: !!ico.getClientRects().length};
            })""")

        guest = lock_state()
        self.assertEqual([row["q"] for row in guest], ["1080p", "best"])
        for row in guest:
            self.assertTrue(row["locked"], row)
            self.assertEqual(row["display"], "block", row)
            self.assertTrue(row["visible"], row)

        def accept(route):
            route.fulfill(json={"ok": True, "filename": "sample-cookies.txt",
                                "has_sessdata": True, "sessdata_valid": True})

        p.route("**/api/cookies/import", accept)
        p.locator("#cookiesFileInput").evaluate("""n => {
          const cb = new DataTransfer();
          cb.setData('text/plain', JSON.stringify([{domain: '.bilibili.com', name: 'demo', value: 'demo'}]));
          n.dispatchEvent(new ClipboardEvent('paste', {clipboardData: cb, cancelable: true}));
        }""")
        p.wait_for_function("document.querySelector('.vie-qual-btn[data-quality=\"1080p\"]').classList.contains('is-locked') === false")
        unlocked = lock_state()
        for row in unlocked:
            self.assertFalse(row["locked"], row)
            self.assertEqual(row["display"], "none", row)
            self.assertFalse(row["visible"], row)
        self.assertIn("全部画质可用", p.inner_text("#qualityLockHint"))
        self.assertFalse(self.errors, self.errors)

    def test_alpha6_log_order_mixed_sources(self):
        p = self.start(1280, 800)
        result = p.evaluate("""async () => {
          const m = await import('/modules/state.js');
          m.resetLogs();
          m.appendLocalLog('local-one');
          m.appendLocalLog('local-two');
          const locals = m.localLogs.map(r => ({seq: r.seq, local_seq: r.local_seq, ts_ms: r.ts_ms, ts: r.ts}));
          const base = 2000;
          const rows = [
            {ts: '00:00:01', ts_ms: base, seq: 2, message: 'srv2'},
            {ts: '00:00:01', ts_ms: base, seq: null, local_seq: 2, message: 'local2'},
            {ts: '00:00:01', ts_ms: base, seq: 1, message: 'srv1'},
            {ts: '00:00:01', ts_ms: base, seq: null, local_seq: 1, message: 'local1'},
            {ts: '23:59:59', ts_ms: base - 1000, seq: 3, message: 'srv0'},
          ];
          const ordered = rows.sort(m.compareLogRows).map(r => r.message);
          return {locals, ordered};
        }""")
        self.assertEqual(result["ordered"], ["srv0", "srv1", "srv2", "local1", "local2"])
        self.assertEqual([row["seq"] for row in result["locals"]], [None, None])
        self.assertEqual([row["local_seq"] for row in result["locals"]], [1, 2])
        self.assertTrue(all(isinstance(row["ts_ms"], int) and len(row["ts"]) == 8 for row in result["locals"]))
        self.assertFalse(self.errors, self.errors)

    def test_alpha6_preserve_stop_reconfig_reuse_flow(self):
        p = self.start(1280, 800)
        old_id, new_id = "b" * 12, "c" * 12
        state = {"old": "running", "new_polls": 0}
        extract_calls, cancel_calls = [], []

        def extract(route):
            extract_calls.append(route.request.post_data_json)
            route.fulfill(json={"ok": True, "job_id": old_id if len(extract_calls) == 1 else new_id})

        def cancel(route):
            cancel_calls.append(route.request.post_data_json)
            state["old"] = "kept"
            route.fulfill(json={"ok": True, "job_id": old_id, "status": "cancelling", "preserve_requested": True})

        def old_job(route):
            if state["old"] == "running":
                route.fulfill(json={"ok": True, "status": "running", "stage": 1, "percent": 35,
                                    "has_stage0": True, "slow_warning": True, "eta_sec": 900,
                                    "ocr_device": "CPU 4×3",
                                    "logs": [{"ts": "23:59:59", "ts_ms": 1000, "seq": 1, "stage": 1,
                                              "message": "OLD-LOG-MARKER 扫描主画面"}]})
            else:
                route.fulfill(json={"ok": True, "status": "cancelled", "stage": 1, "percent": 35,
                                    "has_stage0": True, "preserved": True, "can_reconfig": True,
                                    "logs": [{"ts": "23:59:59", "ts_ms": 1000, "seq": 1, "stage": 1,
                                              "message": "OLD-LOG-MARKER 扫描主画面"},
                                             {"ts": "00:00:01", "ts_ms": 2000, "seq": 2, "stage": 1,
                                              "message": "已保留本次下载视频与热评，修改参数后点击开始提取将直接跳过下载从抽帧重跑。"}]})

        def new_job(route):
            state["new_polls"] += 1
            if state["new_polls"] == 1:
                route.fulfill(json={"ok": True, "status": "running", "stage": 1, "percent": 40,
                                    "has_stage0": True, "slow_warning": False,
                                    "logs": [{"ts": "00:00:02", "ts_ms": 3000, "seq": 1, "stage": 1,
                                              "message": "已复用保留素材与热评，跳过下载，直接按新参数从抽帧阶段重跑。"}]})
            else:
                route.fulfill(json={"ok": True, "status": "done", "stage": 4, "percent": 100,
                                    "has_stage0": True, "result": self.data,
                                    "logs": [{"ts": "00:00:02", "ts_ms": 3000, "seq": 1, "stage": 1,
                                              "message": "已复用保留素材与热评，跳过下载，直接按新参数从抽帧阶段重跑。"}]})

        p.route(re.compile(r".*/api/extract$"), extract)
        p.route(re.compile(r".*/api/jobs/" + old_id + r"/cancel$"), cancel)
        p.route(re.compile(r".*/api/jobs/" + old_id + r"$"), old_job)
        p.route(re.compile(r".*/api/jobs/" + new_id + r"$"), new_job)
        p.locator(".vie-progress-hit").click()
        p.wait_for_selector("#logBox", state="visible")
        p.locator("#runBtn").click()
        p.wait_for_function("document.querySelector('#progressPct').textContent === '35%'")
        p.wait_for_function("document.getElementById('logBox').textContent.includes('OLD-LOG-MARKER')")
        self.assertFalse(p.locator("#reconfigBtn").is_hidden())
        self.assertFalse(p.locator("#slowWarnBanner").is_hidden())
        self.assertIn("预计耗时偏长", p.inner_text("#slowWarnBanner"))
        self.assertIn("停止并改参", p.inner_text("#slowWarnBanner"))
        p.locator("#reconfigBtn").click()
        p.wait_for_function("document.getElementById('preserveBanner').hidden === false")
        self.assertEqual(cancel_calls[-1], {"preserve_media": True})
        self.assertIn("已保留本次下载视频与热评", p.inner_text("#preserveBannerText"))
        self.assertFalse(p.locator("#discardMediaBtn").is_hidden())
        self.assertTrue(p.locator("#reconfigBtn").is_hidden())
        self.assertTrue(p.locator("#stopBtn").is_hidden())
        p.locator("#openSettingsBtn").click()
        p.locator("[data-preset=fast]").click()
        p.keyboard.press("Escape")
        p.locator("#runBtn").click()
        p.wait_for_function("document.querySelector('#progressPct').textContent === '100%'")
        p.wait_for_function("document.getElementById('runBtnLabel').textContent === '开始提取'")
        self.assertEqual(len(extract_calls), 2)
        self.assertEqual(extract_calls[1]["reuse_job_id"], old_id)
        self.assertEqual(extract_calls[1]["preset"], "fast")
        self.assertTrue(p.locator("#preserveBanner").is_hidden())
        self.assertNotIn("OLD-LOG-MARKER", p.inner_text("#logBox"))
        self.assertIn("已复用保留素材", p.inner_text("#logBox"))
        self.assertFalse(self.errors, self.errors)


if __name__ == "__main__":
    unittest.main()
