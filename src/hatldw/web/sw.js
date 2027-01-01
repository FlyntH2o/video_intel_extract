const cacheName = 'vie-shell-0.1.3-alpha5-v1';
self.addEventListener('install', event => event.waitUntil(self.skipWaiting()));

// 旧页面没有更新监听器。只迁移本机、无任务、无查询参数的旧工作台。
async function migrate(client) {
  const url = new URL(client.url);
  if (url.hostname !== '127.0.0.1' || !['/', '/index.html'].includes(url.pathname) || url.search) return;
  const channel = new MessageChannel();
  const aware = await new Promise(resolve => {
    const timer = setTimeout(() => resolve(false), 1800);
    channel.port1.onmessage = () => { clearTimeout(timer); resolve(true); };
    client.postMessage('vie-version-check', [channel.port2]);
  });
  channel.port1.close();
  if (!aware) {
    const response = await fetch('/api/health', {cache:'no-store',signal:AbortSignal.timeout(5000)});
    const data = await response.json();
    // 导航的 fetch 要等 activate 结束。这里只发起导航，不能在 waitUntil 中等它完成。
    if (data.ok && data.active_jobs === 0) client.navigate(client.url).catch(()=>{});
  }
}

self.addEventListener('activate', event => event.waitUntil((async () => {
  const old = (await caches.keys()).filter(k => k.startsWith('vie-shell-') && k !== cacheName);
  await Promise.all(old.map(k => caches.delete(k)));
  await self.clients.claim();
  if (old.length) await Promise.allSettled((await self.clients.matchAll({type:'window'})).map(migrate));
})()));

// 只在导航失败时给出无数据的重连页，绝不回放旧版 HTML、资源或接口响应。
const offline = `<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>HaTLDW · 等待服务恢复</title>
<style>body{color-scheme:light dark;font:16px system-ui;text-align:center;padding:15vh 1rem}</style>
<h1>服务离线</h1><p>正在等待服务恢复，连接后将自动打开新版工作台。</p>
<a href="">立即重试</a>
<script>
let delay=1000;
async function retry(){
  try{
    const r=await fetch('/api/health',{cache:'no-store',signal:AbortSignal.timeout(5000)});
    if(r.ok && (await r.json()).ok){location.reload();return;}
  }catch{}
  delay=Math.min(15000,delay*2);
  setTimeout(retry,delay);
}
setTimeout(retry,delay);
</script></html>`;

self.addEventListener('fetch', event => {
  const r = event.request, url = new URL(r.url);
  if (r.method !== 'GET' || url.origin !== self.location.origin || url.pathname.startsWith('/api/')) return;
  if (!['/','/index.html','/app.js','/app.css'].includes(url.pathname) &&
      !/^\/(?:styles\/[a-z0-9-]+\.css|modules\/[a-z0-9-]+\.js)$/.test(url.pathname)) return;
  event.respondWith(fetch(r,{cache:'no-store'}).catch(() => r.mode === 'navigate'
    ? new Response(offline,{status:503,headers:{'Content-Type':'text/html;charset=utf-8','Cache-Control':'no-store'}})
    : Response.error()));
});
