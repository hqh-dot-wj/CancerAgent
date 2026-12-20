// 可交互版自测：seek 扫一遍 + 真鼠标点击各条路径 + 闲置回到自动演示
// node interact.mjs [demoFile]   截图输出到 out/mintday/int/
import fs from 'node:fs';
import path from 'node:path';
import os from 'node:os';
import http from 'node:http';
import { spawn } from 'node:child_process';
import { fileURLToPath } from 'node:url';

const here = path.dirname(fileURLToPath(import.meta.url));
const root = path.join(here, '..');
const outDir = path.join(root, 'out', 'mintday', 'int');
fs.mkdirSync(outDir, { recursive: true });
const demoFile = process.argv[2] || path.join(root, 'mintday', 'demo.html');
const sleep = ms => new Promise(r => setTimeout(r, ms));
const CHROME = 'C:/Program Files/Google/Chrome/Application/chrome.exe';
const profile = path.join(os.tmpdir(), 'mintday-chrome-int');
const VW = 1000, VH = 1000, K = Math.min(VW, VH) / 1440;
const toVp = (sx, sy) => [VW / 2 + K * (sx - 720), VH / 2 + K * (sy - 720)];
const L = (x, y) => toVp(50 + x, 62 + y), R = (x, y) => toVp(760 + x, 62 + y);

const server = http.createServer((req, res) => {
  res.writeHead(200, { 'content-type': 'text/html; charset=utf-8', 'cache-control': 'no-store' });
  res.end(fs.readFileSync(demoFile));
});
await new Promise(r => server.listen(0, '127.0.0.1', r));
const port = server.address().port;

fs.mkdirSync(profile, { recursive: true });
const portFile = path.join(profile, 'DevToolsActivePort');
try { fs.unlinkSync(portFile); } catch {}
const chrome = spawn(CHROME, ['--headless=new', '--remote-debugging-port=0', `--user-data-dir=${profile}`,
  '--no-first-run', '--no-default-browser-check', '--hide-scrollbars', 'about:blank'], { stdio: 'ignore' });
const killTimer = setTimeout(() => { try { chrome.kill(); } catch {} process.exit(1); }, 4 * 60 * 1000);
let devPort, errors = 0;
try {
  for (let i = 0; i < 150 && !devPort; i++) { await sleep(100); try { devPort = fs.readFileSync(portFile, 'utf8').split('\n')[0].trim() || undefined; } catch {} }
  const list = await (await fetch(`http://127.0.0.1:${devPort}/json/list`)).json();
  const ws = new WebSocket(list.find(t => t.type === 'page').webSocketDebuggerUrl);
  await new Promise(r => ws.addEventListener('open', r, { once: true }));
  let seq = 0; const pending = new Map(); const waiters = [];
  ws.addEventListener('message', ev => {
    const m = JSON.parse(ev.data);
    if (m.id) { const p = pending.get(m.id); if (p) { pending.delete(m.id); m.error ? p.j(new Error(m.error.message)) : p.r(m.result); } return; }
    if (m.method === 'Runtime.exceptionThrown') { errors++; console.log('[exception]', m.params.exceptionDetails.exception?.description || m.params.exceptionDetails.text); }
    if (m.method === 'Runtime.consoleAPICalled') console.log('[console]', m.params.args.map(a => a.value ?? a.description).join(' '));
    for (const w of [...waiters]) if (w.method === m.method) { waiters.splice(waiters.indexOf(w), 1); w.r(m.params); }
  });
  const send = (method, params = {}) => new Promise((r, j) => { const id = ++seq; pending.set(id, { r, j }); ws.send(JSON.stringify({ id, method, params })); });
  const ev = async expr => (await send('Runtime.evaluate', { expression: expr, returnByValue: true })).result.value;
  const shot = async name => {
    const s = await send('Page.captureScreenshot', { format: 'jpeg', quality: 85 });
    fs.writeFileSync(path.join(outDir, name + '.jpg'), Buffer.from(s.data, 'base64'));
    console.log('shot', name);
  };
  const click = async ([x, y]) => {
    await send('Input.dispatchMouseEvent', { type: 'mouseMoved', x, y });
    await send('Input.dispatchMouseEvent', { type: 'mousePressed', x, y, button: 'left', buttons: 1, clickCount: 1 });
    await sleep(60);
    await send('Input.dispatchMouseEvent', { type: 'mouseReleased', x, y, button: 'left', buttons: 0, clickCount: 1 });
  };
  const op = id => ev(`(()=>{const e=document.getElementById(${JSON.stringify(id)});return e?getComputedStyle(e).opacity+'/'+getComputedStyle(e).visibility:'missing'})()`);
  const tx = id => ev(`document.getElementById(${JSON.stringify(id)}).textContent`);

  await send('Page.enable'); await send('Runtime.enable');
  await send('Emulation.setDeviceMetricsOverride', { width: VW, height: VH, deviceScaleFactor: 1, mobile: false });
  const loaded = new Promise(r => waiters.push({ method: 'Page.loadEventFired', r }));
  await send('Page.navigate', { url: `http://127.0.0.1:${port}/demo.html` });
  await loaded;

  // 1) 定格扫一遍
  const sw = await ev(`(()=>{const t0=performance.now();let n=0;for(let t=0;t<=14.0001;t+=0.01){__mintday.seek(+t.toFixed(2));n++}return {n,ms:(performance.now()-t0)/n}})()`);
  console.log('sweep', JSON.stringify(sw), 'errors so far', errors);
  // 回到实时（从头）
  await ev(`__mintday.seek(0);__mintday.play();1`);
  await sleep(1400);
  await shot('01-auto-1.4s');
  console.log('auto @~1.4s RdL13', await op('RdL13'), 'RdAmt', await tx('RdAmt'));

  // 2) 点 Uber 那一行
  await click(L(300, 1040));
  await sleep(700); await shot('02-uber-0.7s');
  await sleep(800); await shot('03-uber-1.5s');
  console.log('detail', await op('Ldet'), await tx('LxTitle'), await tx('LxAmt'), 'hi', await op('RhiRow'), 'auto finger', await op('LTch'));
  // 3) Done
  await click(L(315, 1071));
  await sleep(900); await shot('04-done');
  console.log('detail after done', await op('Ldet'));
  // 4) 右边点 12 号
  await click(R(43 + 126, 556));
  await sleep(700); await shot('05-day12');
  console.log('day12', await tx('RdAmt'), await op('RdL12'), await op('RL12'));
  // 5) 右边滚轮往下
  const [wx, wy] = R(315, 900);
  await send('Input.dispatchMouseEvent', { type: 'mouseWheel', x: wx, y: wy, deltaX: 0, deltaY: 400 });
  await sleep(600); await shot('06-wheel');
  console.log('Rsp transform', await ev(`document.getElementById('Rsp').style.transform`));
  // 6) 存钱：卡片 → ₹3,000 → 确认
  await click(L(456, 654));
  await sleep(800);
  await click(L(314, 959));
  await sleep(600); await shot('07-chip');
  console.log('xfer', await tx('LsXfer'));
  await click(L(315, 1091));
  await sleep(700); await shot('08-confirm-0.7s');
  await sleep(1600); await shot('09-confirm-2.3s');
  console.log('saved', await tx('RpAmt'), await tx('LsAmt'), 'btnB', await op('LsBtnB'), 'plan', await op('Rplan'));
  // 7) Transfer complete → 两边退回
  await click(L(315, 1091));
  await sleep(900); await shot('10-back');
  console.log('after back Lsav', await op('Lsav'), 'Rplan', await op('Rplan'), 'LsvAmt', await tx('LsvAmt'));
  // 8) 没人点：等它自己回去演示
  await sleep(9000); await shot('11-idle-9s');
  console.log('idle 9s LsvAmt', await tx('LsvAmt'), 'RdAmt', await tx('RdAmt'), 'LTch', await op('LTch'));
  await sleep(2600); await shot('12-idle-11.6s');
  console.log('idle 11.6s RdL13', await op('RdL13'), 'RdAmt', await tx('RdAmt'));
  console.log('errors total', errors);
  try { const ver = await (await fetch(`http://127.0.0.1:${devPort}/json/version`)).json(); const b = new WebSocket(ver.webSocketDebuggerUrl); await new Promise(r => b.addEventListener('open', r, { once: true })); b.send(JSON.stringify({ id: 1, method: 'Browser.close' })); await sleep(600); } catch {}
} catch (e) { console.error('ERROR', e.stack || e.message); process.exitCode = 1; }
finally { try { chrome.kill(); } catch {} server.close(); clearTimeout(killTimer); }
