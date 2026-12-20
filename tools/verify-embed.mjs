// 打开主文件，伪造一个已登录、带预览的对话：预览定格扫 0–14 秒查报错，截图，再在预览里真点两下（Done、右边 14 号）
// node verify-embed.mjs [html] [out.png] [width] [height] [previewTime]   默认主文件 → out/mintday/embed.png，5.2 秒
import fs from 'node:fs';
import path from 'node:path';
import os from 'node:os';
import http from 'node:http';
import { spawn } from 'node:child_process';
import { fileURLToPath } from 'node:url';

const here = path.dirname(fileURLToPath(import.meta.url));
const root = path.join(here, '..');
const [file = path.join(root, 'antigravity-particles.html'), out = path.join(root, 'out', 'mintday', 'embed.png'), W = '1600', H = '900', pt = '5.2'] = process.argv.slice(2);
const sleep = ms => new Promise(r => setTimeout(r, ms));
const CHROME = 'C:/Program Files/Google/Chrome/Application/chrome.exe';
const profile = path.join(os.tmpdir(), 'mintday-chrome-embed');

const server = http.createServer((req, res) => {
  res.writeHead(200, { 'content-type': 'text/html; charset=utf-8', 'cache-control': 'no-store' });
  res.end(fs.readFileSync(file));
});
await new Promise(r => server.listen(0, '127.0.0.1', r));
const port = server.address().port;
fs.rmSync(profile, { recursive: true, force: true });
fs.mkdirSync(profile, { recursive: true });
const portFile = path.join(profile, 'DevToolsActivePort');
const chrome = spawn(CHROME, ['--headless=new', '--remote-debugging-port=0', `--user-data-dir=${profile}`,
  '--no-first-run', '--no-default-browser-check', '--hide-scrollbars', 'about:blank'], { stdio: 'ignore' });
const killTimer = setTimeout(() => { try { chrome.kill(); } catch {} process.exit(1); }, 90 * 1000);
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
    if (m.method === 'Runtime.consoleAPICalled' && m.params.type === 'error') console.log('[console.error]', m.params.args.map(a => a.value ?? a.description).join(' '));
    for (const w of [...waiters]) if (w.method === m.method) { waiters.splice(waiters.indexOf(w), 1); w.r(m.params); }
  });
  const send = (method, params = {}) => new Promise((r, j) => { const id = ++seq; pending.set(id, { r, j }); ws.send(JSON.stringify({ id, method, params })); });
  const evalPage = async expr => { const r = await send('Runtime.evaluate', { expression: expr, awaitPromise: true, returnByValue: true }); if (r.exceptionDetails) throw new Error(r.exceptionDetails.exception?.description || r.exceptionDetails.text); return r.result.value; };
  await send('Page.enable'); await send('Runtime.enable');
  await send('Emulation.setDeviceMetricsOverride', { width: +W, height: +H, deviceScaleFactor: 1, mobile: false });
  const nav = async url => { const l = new Promise(r => waiters.push({ method: 'Page.loadEventFired', r })); await send('Page.navigate', { url }); await l; };
  await nav(`http://127.0.0.1:${port}/`);
  await evalPage(`(() => {
    const now = Date.now(), email = 'demo@example.com';
    localStorage.setItem('demo-user', JSON.stringify({ email, name: 'demo' }));
    localStorage.setItem('demo-notify-off', 'true');
    localStorage.setItem('demo-chats:' + email, JSON.stringify([{ id: 'c1', title: '记账 App 动效', fav: false, createdAt: now, updatedAt: now,
      messages: [], preview: { at: now, title: '记账 App 动效' }, previewOpen: true, published: null }]));
  })()`);
  await evalPage(`history.replaceState(null, '', '#/chat/c1')`);
  { const l = new Promise(r => waiters.push({ method: 'Page.loadEventFired', r })); await send('Page.reload', { ignoreCache: true }); await l; }
  await sleep(1500);
  const info = await evalPage(`(() => {
    const f = document.querySelector('[data-pv-frame]');
    const d = f && f.contentDocument;
    if (d && d.defaultView.__mintday) d.defaultView.__mintday.seek(${+pt});
    const r = f && f.getBoundingClientRect();
    return { frameHidden: f && f.hidden, rect: r && [r.x, r.y, r.width, r.height].map(Math.round), hasDemo: !!(d && d.getElementById('md-stage')), title: d && d.title };
  })()`);
  console.log(JSON.stringify(info));
  console.log('sweep', JSON.stringify(await evalPage(`(() => {
    const w = document.querySelector('[data-pv-frame]').contentWindow, errs = [];
    const t0 = performance.now();
    for (let i = 0; i <= 1400; i++) { try { w.__mintday.seek(i / 100); } catch (e) { errs.push(i / 100 + ': ' + e.message); } }
    w.__mintday.seek(${+pt});
    return { errors: errs.slice(0, 5), count: errs.length, msPerFrame: +((performance.now() - t0) / 1401).toFixed(3) };
  })()`)));
  await sleep(300);
  const shot = await send('Page.captureScreenshot', { format: 'png' });
  fs.writeFileSync(out, Buffer.from(shot.data, 'base64'));

  // 在嵌入的 iframe 里真点：先点 Done（详情页收起），再点右边 14 号
  const clk = async (x, y) => { for (const type of ['mouseMoved', 'mousePressed', 'mouseReleased']) { await send('Input.dispatchMouseEvent', { type, x, y, button: 'left', buttons: type === 'mousePressed' ? 1 : 0, clickCount: 1 }); if (type === 'mousePressed') await sleep(50); } };
  const [fx, fy, fw, fh] = info.rect, k = Math.min(fw, fh) / 1440;
  const at = (px, py) => [fx + fw / 2 + k * (px - 720), fy + fh / 2 + k * (py - 720)];
  await clk(...at(50 + 315, 62 + 1071)); await sleep(900);
  await clk(...at(760 + 43 + 272, 62 + 556)); await sleep(800);
  console.log('after clicks', JSON.stringify(await evalPage(`(() => { const d = document.querySelector('[data-pv-frame]').contentDocument, g = id => getComputedStyle(d.getElementById(id));
    return { detail: g('Ldet').visibility, day14: g('RdL14').opacity, amt: d.getElementById('RdAmt').textContent, finger: g('LTch').opacity }; })()`)));
  fs.writeFileSync(out.replace(/\.png$/, '-click.png'), Buffer.from((await send('Page.captureScreenshot', { format: 'png' })).data, 'base64'));
  try { const ver = await (await fetch(`http://127.0.0.1:${devPort}/json/version`)).json(); const b = new WebSocket(ver.webSocketDebuggerUrl); await new Promise(r => b.addEventListener('open', r, { once: true })); b.send(JSON.stringify({ id: 1, method: 'Browser.close' })); await sleep(600); } catch {}
} catch (e) { console.error('ERROR', e.stack || e.message); process.exitCode = 1; }
finally { try { chrome.kill(); } catch {} server.close(); clearTimeout(killTimer); }
