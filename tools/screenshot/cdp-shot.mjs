// 用 Chrome DevTools 协议跑无头截图：node cdp-shot.mjs <chrome.exe> <profileDir> <outDir> <plan.json>
// plan.attach=true 时不启动 Chrome，连到 plan.port 上已打开的窗口（plan.match 选标签页），结束时不关浏览器
import { spawn } from 'node:child_process';
import { readFileSync, writeFileSync, mkdirSync } from 'node:fs';
import { join } from 'node:path';

const [chromePath, profileDir, outDir, planPath] = process.argv.slice(2);
const plan = JSON.parse(readFileSync(planPath, 'utf8'));
mkdirSync(outDir, { recursive: true });
const port = plan.port || 9333;
const proc = plan.attach ? null : spawn(chromePath, [
  '--headless=new', `--remote-debugging-port=${port}`, `--user-data-dir=${profileDir}`,
  '--no-first-run', '--no-default-browser-check', '--hide-scrollbars', '--mute-audio',
  `--window-size=${plan.width},${plan.height}`, '--enable-unsafe-swiftshader', '--ignore-gpu-blocklist',
  '--disable-background-timer-throttling', '--disable-renderer-backgrounding', '--disable-backgrounding-occluded-windows',
  ...(plan.extraFlags || []), 'about:blank',
], { stdio: 'ignore' });

const sleep = ms => new Promise(r => setTimeout(r, ms));
const getJson = async path => (await fetch(`http://127.0.0.1:${port}${path}`)).json();

let targets;
for (let i = 0; i < 75 && !targets; i++) {
  try { targets = await getJson('/json/list'); } catch { await sleep(200); }
}
if (!targets) { proc?.kill(); throw new Error('chrome did not start'); }
const version = await getJson('/json/version');
const page = targets.find(t => t.type === 'page' && (!plan.match || t.url.includes(plan.match))) || targets.find(t => t.type === 'page');

function connect(url) {
  const ws = new WebSocket(url);
  let seq = 0;
  const pending = new Map();
  const listeners = [];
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

const cdp = connect(page.webSocketDebuggerUrl);
await cdp.opened;
cdp.listeners.push(m => {
  if (m.method === 'Runtime.consoleAPICalled' && ['error', 'warning', 'warn'].includes(m.params.type)) {
    console.log(`[console.${m.params.type}]`, m.params.args.map(a => a.value ?? a.description).join(' ').slice(0, 600));
  }
  if (m.method === 'Runtime.exceptionThrown') {
    const d = m.params.exceptionDetails;
    console.log('[exception]', (d.exception?.description || d.text || '').slice(0, 600));
  }
});

await cdp.send('Page.enable');
await cdp.send('Runtime.enable');
await cdp.send('Emulation.setDeviceMetricsOverride', { width: plan.width, height: plan.height, deviceScaleFactor: plan.dpr || 1, mobile: !!plan.mobile });
if (plan.mobile) await cdp.send('Emulation.setTouchEmulationEnabled', { enabled: true, maxTouchPoints: 5 });
if (plan.url) {
  const loaded = new Promise(res => cdp.listeners.push(m => { if (m.method === 'Page.loadEventFired') res(); }));
  await cdp.send('Page.navigate', { url: plan.url });
  await Promise.race([loaded, sleep(30000)]);
  console.log('loaded', plan.url);
}

let mouse = [plan.width / 2, plan.height / 2];
for (const step of plan.steps) {
  if (step.wait) await sleep(step.wait);
  if (step.eval) {
    const r = await cdp.send('Runtime.evaluate', { expression: step.eval, returnByValue: true, awaitPromise: true });
    const val = r.result?.value ?? r.exceptionDetails?.text ?? r.result?.description;
    if (step.save) writeFileSync(join(outDir, step.save), typeof val === 'string' ? val : JSON.stringify(val, null, 1));
    console.log('eval:', JSON.stringify(val)?.slice(0, step.save ? 300 : 1200));
  }
  if (step.mouse) {
    const [x, y] = step.mouse;
    const n = step.steps || 12;
    for (let i = 1; i <= n; i++) {
      await cdp.send('Input.dispatchMouseEvent', { type: 'mouseMoved', x: mouse[0] + (x - mouse[0]) * i / n, y: mouse[1] + (y - mouse[1]) * i / n });
      await sleep(16);
    }
    mouse = [x, y];
  }
  if (step.clickSel || step.clickText || step.hoverSel) {
    const q = step.clickSel || step.hoverSel;
    const expr = step.clickText
      ? `(() => { const el = [...document.querySelectorAll('button,[role=menuitem],[role=option],a')].find(b => b.textContent.trim().includes(${JSON.stringify(step.clickText)})); if (!el) return null; const r = el.getBoundingClientRect(); return [r.x + r.width / 2, r.y + r.height / 2]; })()`
      : `(() => { const el = document.querySelector(${JSON.stringify(q)}); if (!el) return null; const r = el.getBoundingClientRect(); return [r.x + r.width / 2, r.y + r.height / 2]; })()`;
    const r = await cdp.send('Runtime.evaluate', { expression: expr, returnByValue: true });
    const at = r.result?.value;
    if (!at) console.log('not found:', q || step.clickText);
    else if (step.hoverSel) { await cdp.send('Input.dispatchMouseEvent', { type: 'mouseMoved', x: at[0], y: at[1] }); mouse = at; }
    else step.click = at;
  }
  if (step.click) {
    const [x, y] = step.click;
    await cdp.send('Input.dispatchMouseEvent', { type: 'mouseMoved', x, y });
    await cdp.send('Input.dispatchMouseEvent', { type: 'mousePressed', x, y, button: 'left', clickCount: 1 });
    await cdp.send('Input.dispatchMouseEvent', { type: 'mouseReleased', x, y, button: 'left', clickCount: 1 });
    mouse = [x, y];
  }
  if (step.type) {
    for (const ch of step.type) { await cdp.send('Input.insertText', { text: ch }); await sleep(30); }
  }
  if (step.key) {
    const keys = { Enter: { key: 'Enter', code: 'Enter', windowsVirtualKeyCode: 13, text: '\r' }, Escape: { key: 'Escape', code: 'Escape', windowsVirtualKeyCode: 27 }, Tab: { key: 'Tab', code: 'Tab', windowsVirtualKeyCode: 9 } };
    const k = keys[step.key];
    const modifiers = step.shift ? 8 : 0;
    await cdp.send('Input.dispatchKeyEvent', { type: 'keyDown', modifiers, ...k });
    await cdp.send('Input.dispatchKeyEvent', { type: 'keyUp', modifiers, ...k, text: undefined });
  }
  if (step.tap) {
    const [x, y] = step.tap;
    await cdp.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [{ x, y }] });
    await cdp.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });
  }
  if (step.shot) {
    const params = { format: 'png' };
    if (step.clip) params.clip = { ...step.clip, scale: 1 };
    const { data } = await cdp.send('Page.captureScreenshot', params);
    writeFileSync(join(outDir, `${step.shot}.png`), Buffer.from(data, 'base64'));
    console.log('shot', step.shot);
  }
}

if (plan.attach) {
  await cdp.send('Emulation.clearDeviceMetricsOverride');
  cdp.ws.close();
  process.exit(0);
}
cdp.ws.close();
try {
  const browser = connect(version.webSocketDebuggerUrl);
  await browser.opened;
  await Promise.race([browser.send('Browser.close'), sleep(3000)]);
} catch { /* 下面兜底 */ }
await sleep(500);
if (proc.exitCode === null) proc.kill();
