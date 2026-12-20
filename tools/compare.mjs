// 原视频帧 vs 复刻页 并排截图
// node compare.mjs <spec,...>   spec = t[:x:y:w:h[:s]]  （视频像素坐标，s 缩放，默认整幅 0.5）
// 输出到 out/mintday/cmp/cmp-<t>[-x-y].jpg；原视频帧取自 video/frames/full/
import fs from 'node:fs';
import path from 'node:path';
import os from 'node:os';
import http from 'node:http';
import { spawn } from 'node:child_process';
import { fileURLToPath } from 'node:url';

const here = path.dirname(fileURLToPath(import.meta.url));
const root = path.join(here, '..');
const outDir = path.join(root, 'out', 'mintday', 'cmp');
fs.mkdirSync(outDir, { recursive: true });
const specs = process.argv[2].split(',').map(s => {
  const [t, x = 0, y = 0, w = 1440, h = 1440, sc] = s.split(':').map(Number);
  return { t, x, y, w, h, s: sc || (w === 1440 ? 0.5 : 1) };
});
const demoFile = process.argv[3] || path.join(root, 'mintday', 'demo.html');
const sleep = ms => new Promise(r => setTimeout(r, ms));
const CHROME = 'C:/Program Files/Google/Chrome/Application/chrome.exe';
const profile = path.join(os.tmpdir(), 'mintday-chrome-compare');

const server = http.createServer((req, res) => {
  const url = new URL(req.url, 'http://x');
  if (url.pathname === '/demo.html') {
    res.writeHead(200, { 'content-type': 'text/html; charset=utf-8', 'cache-control': 'no-store' });
    res.end(fs.readFileSync(demoFile)); return;
  }
  if (url.pathname.startsWith('/frame/')) {
    const f = path.join(root, 'video', 'frames', 'full', path.basename(url.pathname));
    if (fs.existsSync(f)) { res.writeHead(200, { 'content-type': 'image/jpeg' }); res.end(fs.readFileSync(f)); return; }
  }
  if (url.pathname === '/cmp') {
    const q = url.searchParams, t = +q.get('t'), x = +q.get('x'), y = +q.get('y'), w = +q.get('w'), h = +q.get('h'), s = +q.get('s');
    const W = w * s, H = h * s;
    res.writeHead(200, { 'content-type': 'text/html; charset=utf-8' });
    res.end(`<!doctype html><style>body{margin:0;background:#888;display:flex;gap:8px}
      .p{position:relative;width:${W}px;height:${H}px;overflow:hidden;background:#fff}
      img{position:absolute;left:${-x * s}px;top:${-y * s}px;width:${1440 * s}px;height:${1440 * s}px}
      iframe{position:absolute;left:0;top:0;width:1440px;height:1440px;border:0;transform-origin:0 0;transform:scale(${s}) translate(${-x}px,${-y}px)}</style>
      <div class="p"><img src="/frame/full-${t.toFixed(2)}s.jpg"></div><div class="p"><iframe src="/demo.html?t=${t}"></iframe></div>`);
    return;
  }
  res.writeHead(404); res.end();
});
await new Promise(r => server.listen(0, '127.0.0.1', r));
const port = server.address().port;

fs.mkdirSync(profile, { recursive: true });
const portFile = path.join(profile, 'DevToolsActivePort');
try { fs.unlinkSync(portFile); } catch {}
const chrome = spawn(CHROME, ['--headless=new', '--remote-debugging-port=0', `--user-data-dir=${profile}`,
  '--no-first-run', '--no-default-browser-check', '--hide-scrollbars', 'about:blank'], { stdio: 'ignore' });
const killTimer = setTimeout(() => { try { chrome.kill(); } catch {} process.exit(1); }, 4 * 60 * 1000);
let devPort;
try {
  for (let i = 0; i < 150 && !devPort; i++) { await sleep(100); try { devPort = fs.readFileSync(portFile, 'utf8').split('\n')[0].trim() || undefined; } catch {} }
  const list = await (await fetch(`http://127.0.0.1:${devPort}/json/list`)).json();
  const ws = new WebSocket(list.find(t => t.type === 'page').webSocketDebuggerUrl);
  await new Promise(r => ws.addEventListener('open', r, { once: true }));
  let seq = 0; const pending = new Map(); const waiters = [];
  ws.addEventListener('message', ev => {
    const m = JSON.parse(ev.data);
    if (m.id) { const p = pending.get(m.id); if (p) { pending.delete(m.id); m.error ? p.j(new Error(m.error.message)) : p.r(m.result); } return; }
    if (m.method === 'Runtime.exceptionThrown') console.log('[exception]', m.params.exceptionDetails.exception?.description || m.params.exceptionDetails.text);
    if (m.method === 'Runtime.consoleAPICalled') console.log('[console]', m.params.args.map(a => a.value ?? a.description).join(' '));
    for (const w of [...waiters]) if (w.method === m.method) { waiters.splice(waiters.indexOf(w), 1); w.r(m.params); }
  });
  const send = (method, params = {}) => new Promise((r, j) => { const id = ++seq; pending.set(id, { r, j }); ws.send(JSON.stringify({ id, method, params })); });
  await send('Page.enable'); await send('Runtime.enable');
  for (const sp of specs) {
    const W = Math.round(sp.w * sp.s) * 2 + 8, H = Math.round(sp.h * sp.s);
    await send('Emulation.setDeviceMetricsOverride', { width: W, height: H, deviceScaleFactor: 1, mobile: false });
    const loaded = new Promise(r => waiters.push({ method: 'Page.loadEventFired', r }));
    await send('Page.navigate', { url: `http://127.0.0.1:${port}/cmp?t=${sp.t}&x=${sp.x}&y=${sp.y}&w=${sp.w}&h=${sp.h}&s=${sp.s}` });
    await loaded; await sleep(350);
    const shot = await send('Page.captureScreenshot', { format: 'jpeg', quality: 88 });
    const name = `cmp-${sp.t.toFixed(2)}${sp.w === 1440 ? '' : `-${sp.x}-${sp.y}`}.jpg`;
    fs.writeFileSync(path.join(outDir, name), Buffer.from(shot.data, 'base64'));
    console.log(name);
  }
  try { const ver = await (await fetch(`http://127.0.0.1:${devPort}/json/version`)).json(); const b = new WebSocket(ver.webSocketDebuggerUrl); await new Promise(r => b.addEventListener('open', r, { once: true })); b.send(JSON.stringify({ id: 1, method: 'Browser.close' })); await sleep(600); } catch {}
} catch (e) { console.error('ERROR', e.stack || e.message); process.exitCode = 1; }
finally { try { chrome.kill(); } catch {} server.close(); clearTimeout(killTimer); }
