// 确定性对比：固定随机种子 + 虚拟时钟 + 手动逐帧，分别跑原站模块与复刻版，导出画布并做像素差
// node cdp-compare.mjs <chrome.exe> <profileDir> <outDir> <baseUrl> <theme>
import { spawn } from 'node:child_process';
import { writeFileSync, mkdirSync } from 'node:fs';
import { join } from 'node:path';

const [chromePath, profileDir, outDir, baseUrl, theme = 'light'] = process.argv.slice(2);
mkdirSync(outDir, { recursive: true });
const port = 9334;
const W = 1440, H = 900;
const proc = spawn(chromePath, [
  '--headless=new', `--remote-debugging-port=${port}`, `--user-data-dir=${profileDir}`,
  '--no-first-run', '--no-default-browser-check', '--hide-scrollbars', '--mute-audio',
  `--window-size=${W},${H}`, '--enable-unsafe-swiftshader', '--ignore-gpu-blocklist', 'about:blank',
], { stdio: 'ignore' });

const sleep = ms => new Promise(r => setTimeout(r, ms));
const getJson = async p => (await fetch(`http://127.0.0.1:${port}${p}`)).json();
let targets;
for (let i = 0; i < 75 && !targets; i++) { try { targets = await getJson('/json/list'); } catch { await sleep(200); } }
if (!targets) { proc.kill(); throw new Error('chrome did not start'); }
const version = await getJson('/json/version');

function connect(url) {
  const ws = new WebSocket(url);
  let seq = 0;
  const pending = new Map(), listeners = [];
  ws.onmessage = ev => {
    const msg = JSON.parse(ev.data);
    if (msg.id && pending.has(msg.id)) {
      const { res, rej } = pending.get(msg.id);
      pending.delete(msg.id);
      msg.error ? rej(new Error(JSON.stringify(msg.error))) : res(msg.result);
    } else if (msg.method) listeners.forEach(l => l(msg));
  };
  const opened = new Promise((res, rej) => { ws.onopen = res; ws.onerror = rej; });
  const send = (method, params = {}) => new Promise((res, rej) => {
    const id = ++seq;
    pending.set(id, { res, rej });
    ws.send(JSON.stringify({ id, method, params }));
  });
  return { ws, opened, send, listeners };
}

const cdp = connect(targets.find(t => t.type === 'page').webSocketDebuggerUrl);
await cdp.opened;
cdp.listeners.push(m => {
  if (m.method === 'Runtime.consoleAPICalled' && ['error', 'warning', 'warn'].includes(m.params.type)) {
    console.log(`  [console.${m.params.type}]`, m.params.args.map(a => a.value ?? a.description).join(' ').slice(0, 400));
  }
  if (m.method === 'Runtime.exceptionThrown') {
    const d = m.params.exceptionDetails;
    console.log('  [exception]', (d.exception?.description || d.text || '').slice(0, 400));
  }
});
await cdp.send('Page.enable');
await cdp.send('Runtime.enable');
await cdp.send('Emulation.setDeviceMetricsOverride', { width: W, height: H, deviceScaleFactor: 1, mobile: false });

// 文档开始前注入：可重播的随机数、虚拟时钟、手动 rAF
await cdp.send('Page.addScriptToEvaluateOnNewDocument', { source: `(() => {
  const mulberry32 = a => () => { a |= 0; a = a + 0x6D2B79F5 | 0; let t = Math.imul(a ^ a >>> 15, 1 | a); t = t + Math.imul(t ^ t >>> 7, 61 | t) ^ t; return ((t ^ t >>> 14) >>> 0) / 4294967296; };
  let rng = mulberry32(4242);
  Math.random = () => rng();
  window.__reseed = s => { rng = mulberry32(s * 7919 + 13); };
  let vt = 1000;
  performance.now = () => vt;
  const queue = [];
  let idc = 0;
  window.requestAnimationFrame = cb => { const id = ++idc; queue.push({ id, cb }); return id; };
  window.cancelAnimationFrame = id => { const i = queue.findIndex(q => q.id === id); if (i >= 0) queue.splice(i, 1); };
  window.__step = n => { for (let k = 0; k < n; k++) { vt += 1000 / 60; const batch = queue.splice(0); for (const q of batch) q.cb(vt); } return vt; };
})();` });

const evaluate = async expr => {
  const r = await cdp.send('Runtime.evaluate', { expression: expr, returnByValue: true, awaitPromise: true });
  if (r.exceptionDetails) throw new Error(r.exceptionDetails.exception?.description || r.exceptionDetails.text);
  return r.result.value;
};

const navigate = async url => {
  const loaded = new Promise(res => { const l = m => { if (m.method === 'Page.loadEventFired') res(); }; cdp.listeners.push(l); });
  await cdp.send('Page.navigate', { url });
  await Promise.race([loaded, sleep(20000)]);
  await sleep(1500); // 等 IntersectionObserver 回调创建实例
};

// 两边状态的读法不同，统一成一个对象
const probe = `(() => { const s = window.__inst; if (!s) return null;
  const p = s.particles;
  return p ? { kind: 'orig', time: s.time, ring: [p.ringPos.x, p.ringPos.y], count: p.count, canvas: [s.canvas.width, s.canvas.height] }
           : { kind: 'mine', time: s.time, ring: s.ring.slice(), count: s.count, canvas: [s.canvas.width, s.canvas.height] }; })()`;
const grab = `document.querySelector('canvas').toDataURL('image/png')`;

const checkpoints = [
  { frames: 60, name: 'f060' },
  { frames: 240, name: 'f300' },
  { frames: 300, name: 'f600' },
  { mouse: [1060, 300], frames: 240, name: 'm240' },
];

const shots = {};
for (const side of ['orig', 'mine']) {
  console.log(`== ${side}-${theme}`);
  await navigate(`${baseUrl}/${side}-${theme}.html`);
  console.log('  init', JSON.stringify(await evaluate(probe)));
  for (const cp of checkpoints) {
    if (cp.mouse) {
      for (let i = 1; i <= 8; i++) {
        await cdp.send('Input.dispatchMouseEvent', { type: 'mouseMoved', x: W / 2 + (cp.mouse[0] - W / 2) * i / 8, y: H / 2 + (cp.mouse[1] - H / 2) * i / 8 });
      }
      await sleep(100);
    }
    // 逐帧与导出放在同一个任务里，drawing buffer 还没被合成清掉
    const url = await evaluate(`(() => { window.__step(${cp.frames}); return ${grab}; })()`);
    const info = await evaluate(probe);
    console.log(`  ${cp.name}`, JSON.stringify(info));
    shots[`${side}-${cp.name}`] = url;
    writeFileSync(join(outDir, `cmp-${theme}-${side}-${cp.name}.png`), Buffer.from(url.split(',')[1], 'base64'));
  }
}

// 像素差：红 = 只有原站有，蓝 = 只有复刻版有，黑 = 两边都有
await navigate(`${baseUrl}/blank.html`);
for (const cp of checkpoints) {
  const res = await evaluate(`(async () => {
    const load = src => new Promise((r, j) => { const i = new Image(); i.onload = () => r(i); i.onerror = j; i.src = src; });
    const [a, b] = await Promise.all([load(${JSON.stringify(shots[`orig-${cp.name}`])}), load(${JSON.stringify(shots[`mine-${cp.name}`])})]);
    const w = a.width, h = a.height, c = new OffscreenCanvas(w, h), g = c.getContext('2d');
    g.drawImage(a, 0, 0); const da = g.getImageData(0, 0, w, h).data;
    g.clearRect(0, 0, w, h); g.drawImage(b, 0, 0); const db = g.getImageData(0, 0, w, h).data;
    const bg = ${theme === 'dark' ? 0 : 255};
    const out = g.createImageData(w, h); const o = out.data;
    let inkA = 0, inkB = 0, both = 0, diff = 0, sum = 0;
    for (let i = 0; i < da.length; i += 4) {
      const ia = Math.abs(da[i] - bg) + Math.abs(da[i + 1] - bg) + Math.abs(da[i + 2] - bg) > 24;
      const ib = Math.abs(db[i] - bg) + Math.abs(db[i + 1] - bg) + Math.abs(db[i + 2] - bg) > 24;
      const d = Math.abs(da[i] - db[i]) + Math.abs(da[i + 1] - db[i + 1]) + Math.abs(da[i + 2] - db[i + 2]);
      sum += d; if (d > 24) diff++;
      inkA += ia; inkB += ib; both += ia && ib;
      const col = ia && ib ? [0, 0, 0] : ia ? [230, 40, 40] : ib ? [40, 90, 230] : [255, 255, 255];
      o[i] = col[0]; o[i + 1] = col[1]; o[i + 2] = col[2]; o[i + 3] = 255;
    }
    g.putImageData(out, 0, 0);
    const blob = await c.convertToBlob({ type: 'image/png' });
    const buf = new Uint8Array(await blob.arrayBuffer());
    let s = ''; for (let i = 0; i < buf.length; i += 0x8000) s += String.fromCharCode.apply(null, buf.subarray(i, i + 0x8000));
    return { stats: { inkOrig: inkA, inkMine: inkB, overlap: both, overlapOfOrig: +(both / Math.max(1, inkA)).toFixed(4), pixelsDiff: diff, meanAbsDiff: +(sum / (w * h)).toFixed(4) }, png: btoa(s) };
  })()`);
  console.log(`diff ${cp.name}`, JSON.stringify(res.stats));
  writeFileSync(join(outDir, `cmp-${theme}-diff-${cp.name}.png`), Buffer.from(res.png, 'base64'));
}

cdp.ws.close();
try {
  const b = connect(version.webSocketDebuggerUrl);
  await b.opened;
  await Promise.race([b.send('Browser.close'), sleep(3000)]);
} catch { /* 兜底 */ }
await sleep(500);
if (proc.exitCode === null) proc.kill();
