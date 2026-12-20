// 新旧两版复刻页逐帧像素对比（都用 ?t= 定格）
// node diff.mjs <old.html> <new.html> [step=0.25]   差异大的帧另存到 out/mintday/diff/
import fs from 'node:fs';
import path from 'node:path';
import os from 'node:os';
import http from 'node:http';
import { spawn } from 'node:child_process';
import { fileURLToPath } from 'node:url';

const here = path.dirname(fileURLToPath(import.meta.url));
const root = path.join(here, '..');
const outDir = path.join(root, 'out', 'mintday', 'diff');
fs.mkdirSync(outDir, { recursive: true });
const [oldFile, newFile] = [process.argv[2], process.argv[3]];
const step = +(process.argv[4] || 0.25);
const sleep = ms => new Promise(r => setTimeout(r, ms));
const CHROME = 'C:/Program Files/Google/Chrome/Application/chrome.exe';
const profile = path.join(os.tmpdir(), 'mintday-chrome-diff');
const S = 720;

const server = http.createServer((req, res) => {
  const url = new URL(req.url, 'http://x');
  const send = (body, type = 'text/html; charset=utf-8') => { res.writeHead(200, { 'content-type': type, 'cache-control': 'no-store' }); res.end(body); };
  if (url.pathname === '/old.html') return send(fs.readFileSync(oldFile));
  if (url.pathname === '/new.html') return send(fs.readFileSync(newFile));
  if (url.pathname === '/pair') {
    const t = url.searchParams.get('t');
    return send(`<!doctype html><style>body{margin:0;display:flex;background:#000}iframe{width:${S}px;height:${S}px;border:0;display:block}</style>
      <iframe src="/old.html?t=${t}"></iframe><iframe src="/new.html?t=${t}"></iframe><canvas id="c" style="display:none"></canvas>`);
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
const killTimer = setTimeout(() => { try { chrome.kill(); } catch {} process.exit(1); }, 5 * 60 * 1000);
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
    for (const w of [...waiters]) if (w.method === m.method) { waiters.splice(waiters.indexOf(w), 1); w.r(m.params); }
  });
  const send = (method, params = {}) => new Promise((r, j) => { const id = ++seq; pending.set(id, { r, j }); ws.send(JSON.stringify({ id, method, params })); });
  await send('Page.enable'); await send('Runtime.enable');
  await send('Emulation.setDeviceMetricsOverride', { width: S * 2, height: S, deviceScaleFactor: 1, mobile: false });
  const rows = [];
  for (let t = 0; t <= 14.0001; t += step) {
    const tt = +t.toFixed(2);
    const loaded = new Promise(r => waiters.push({ method: 'Page.loadEventFired', r }));
    await send('Page.navigate', { url: `http://127.0.0.1:${port}/pair?t=${tt}` });
    await loaded; await sleep(250);
    const shot = await send('Page.captureScreenshot', { format: 'png' });
    const r = (await send('Runtime.evaluate', {
      awaitPromise: true, returnByValue: true, expression: `(async()=>{
        const img=new Image(); img.src='data:image/png;base64,${shot.data}'; await img.decode();
        const c=document.getElementById('c'); c.width=${S * 2}; c.height=${S}; const g=c.getContext('2d'); g.drawImage(img,0,0);
        const a=g.getImageData(0,0,${S},${S}).data, b=g.getImageData(${S},0,${S},${S}).data;
        let sum=0,big=0; const out=g.createImageData(${S},${S});
        for(let i=0;i<a.length;i+=4){const d=(Math.abs(a[i]-b[i])+Math.abs(a[i+1]-b[i+1])+Math.abs(a[i+2]-b[i+2]))/3;sum+=d;if(d>40)big++;
          out.data[i]=a[i]*.35+(d>40?255:0)*.65;out.data[i+1]=a[i+1]*.35;out.data[i+2]=a[i+2]*.35;out.data[i+3]=255;}
        let png=null; if(big>400){const c2=document.createElement('canvas');c2.width=${S};c2.height=${S};c2.getContext('2d').putImageData(out,0,0);png=c2.toDataURL('image/jpeg',.8).split(',')[1];}
        return {mean:sum/(a.length/4),big,png};
      })()` })).result.value;
    rows.push([tt, r.mean, r.big]);
    if (r.png) {
      fs.writeFileSync(path.join(outDir, `d-${tt.toFixed(2)}.jpg`), Buffer.from(r.png, 'base64'));
      fs.writeFileSync(path.join(outDir, `p-${tt.toFixed(2)}.png`), Buffer.from(shot.data, 'base64'));
    }
  }
  for (const [t, m, b] of rows) console.log(t.toFixed(2).padStart(5), m.toFixed(3).padStart(7), String(b).padStart(7), b > 400 ? '  <<' : '');
  try { const ver = await (await fetch(`http://127.0.0.1:${devPort}/json/version`)).json(); const b = new WebSocket(ver.webSocketDebuggerUrl); await new Promise(r => b.addEventListener('open', r, { once: true })); b.send(JSON.stringify({ id: 1, method: 'Browser.close' })); await sleep(600); } catch {}
} catch (e) { console.error('ERROR', e.stack || e.message); process.exitCode = 1; }
finally { try { chrome.kill(); } catch {} server.close(); clearTimeout(killTimer); }
