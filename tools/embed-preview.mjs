// 把 mintday/demo.html 的 <body> 内容同步进主文件的 <template id="tpl-preview">（预览面板用的就是它）
// node tools/embed-preview.mjs
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const root = path.join(path.dirname(fileURLToPath(import.meta.url)), '..');
const mainFile = path.join(root, 'antigravity-particles.html');
const demo = fs.readFileSync(path.join(root, 'mintday', 'demo.html'), 'utf8');
const b0 = demo.indexOf('<body>\n'), b1 = demo.lastIndexOf('</body>');
if (b0 < 0 || b1 < b0) throw new Error('demo.html 里找不到 <body>…</body>');
const body = demo.slice(b0 + '<body>\n'.length, b1);
if (body.includes('</template>')) throw new Error('demo.html 里不能出现 </template>');

const open = '<template id="tpl-preview">\n';
const html = fs.readFileSync(mainFile, 'utf8');
const a = html.indexOf(open), z = html.indexOf('</template>', a);
if (a < 0 || z < 0 || html.indexOf(open, a + 1) >= 0) throw new Error('主文件里的 #tpl-preview 不是唯一的一个');
const next = html.slice(0, a + open.length) + body + html.slice(z);
if (next === html) { console.log('已是最新，没有改动'); process.exit(0); }
fs.writeFileSync(mainFile, next);
console.log('已同步', path.relative(root, mainFile), `${html.length} → ${next.length} 字节`);
