// 等用户在可见窗口里登录 v0：对话页加载出来（不是 OAuth 页）就退出；停在 v0 其他页时帮它跳回对话页
const [port, chatUrl] = process.argv.slice(2);
const sleep = ms => new Promise(r => setTimeout(r, ms));
const chatPath = new URL(chatUrl).pathname;
let homeHits = 0;
for (let i = 0; i < 600; i++) {
  await sleep(3000);
  let list;
  try { list = await (await fetch(`http://127.0.0.1:${port}/json/list`)).json(); } catch { continue; }
  const pages = list.filter(t => t.type === 'page');
  if (pages.some(p => p.url.startsWith('https://v0.app') && p.url.includes(chatPath))) {
    await sleep(6000);
    const again = await (await fetch(`http://127.0.0.1:${port}/json/list`)).json();
    if (again.some(p => p.type === 'page' && p.url.includes(chatPath))) { console.log('chat page open'); process.exit(0); }
  }
  const onV0 = pages.find(p => p.url.startsWith('https://v0.app') && !p.url.includes('/api/'));
  homeHits = onV0 ? homeHits + 1 : 0;
  if (homeHits >= 3) {
    homeHits = 0;
    const ws = new WebSocket(onV0.webSocketDebuggerUrl);
    await new Promise(r => { ws.onopen = r; ws.onerror = r; });
    ws.send(JSON.stringify({ id: 1, method: 'Page.navigate', params: { url: chatUrl } }));
    await sleep(500);
    ws.close();
  }
}
console.log('timeout');
process.exit(1);
