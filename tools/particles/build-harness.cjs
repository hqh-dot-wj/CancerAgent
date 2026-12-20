// 生成确定性对比用的 harness：原站模块（打补丁：固定随机种子、暴露实例）vs 复刻版（同样补丁）
// node build-harness.cjs   生成到 out/particles/harness/，再用 serve.cjs 起服务、cdp-compare.mjs 对比
const fs = require('fs');
const path = require('path');
const root = path.join(__dirname, '..', '..');
const fmt = path.join(root, 'reference', 'antigravity', 'fmt');
const out = path.join(root, 'out', 'particles', 'harness');
fs.mkdirSync(path.join(out, '_astro'), { recursive: true });

const patchOnce = (src, from, to, label) => {
  const n = src.split(from).length - 1;
  if (n !== 1) throw new Error(`patch "${label}" matched ${n} times`);
  return src.replace(from, to);
};

// 原站：组件模块 + 依赖（esbuild 格式化后的等价代码，保留原文件名供 import）
let orig = fs.readFileSync(path.join(fmt, 'MainParticlesComponent.js'), 'utf8');
orig = patchOnce(orig, 'createPoints() {', 'createPoints() {\n    window.__reseed && window.__reseed(1);', 'reseed points');
orig = patchOnce(orig, 'this.noise = new u()', '(window.__reseed && window.__reseed(2), this.noise = new u())', 'reseed noise');
orig = patchOnce(orig, 'l2 = new I({', 'l2 = window.__inst = new I({', 'expose');
fs.writeFileSync(path.join(out, '_astro', 'MainParticlesComponent.js'), orig);
fs.copyFileSync(path.join(fmt, 'particleInteractionYield.js'), path.join(out, '_astro', 'particleInteractionYield.BrOaJ3pM.js'));
fs.copyFileSync(path.join(fmt, 'rolldown-runtime.js'), path.join(out, '_astro', 'rolldown-runtime.XKyaHtl9.js'));

const page = (body, theme) => `<!DOCTYPE html><html><head><meta charset="utf-8"><style>
html,body{margin:0;background:${theme === 'dark' ? '#000' : '#fff'}}
.box{position:relative;width:100vw;height:100vh}
.sec{pointer-events:none;width:100%;height:100%;position:absolute;top:0;left:0;overflow:hidden}
.sec .c,.sec canvas,.particles canvas{pointer-events:none;width:100%;height:100%;position:absolute;top:0;left:0}
.particles{position:absolute;inset:0;overflow:hidden;pointer-events:none}
</style></head><body>${body}</body></html>`;

const presets = {
  light: 'data-theme="light" data-ring-width="0.006" data-ring-width2="0.107" data-ring-displacement="0.62" data-density="230" data-particles-scale="0.59"',
  dark: 'data-theme="dark" data-ring-width="0.15" data-ring-width2="0.05" data-ring-displacement="0.23" data-density="220" data-particles-scale="0.65"',
};

// 复刻版：从交付文件里取出脚本，打同样的补丁
const html = fs.readFileSync(path.join(root, 'antigravity-particles.html'), 'utf8');
let script = html.match(/<script>([\s\S]*?)<\/script>/)[1];
script = patchOnce(script, 'const pts = poissonDisk(', 'window.__reseed && window.__reseed(1);\n      const pts = poissonDisk(', 'reseed points');
script = patchOnce(script, 'this.noise = new ValueNoise1D();', 'window.__reseed && window.__reseed(2);\n      this.noise = new ValueNoise1D();', 'reseed noise');
script = patchOnce(script, 'ring.last = -1;', 'ring.last = performance.now() / 1000;', 'first dt');
script = patchOnce(script, 'ring = new ParticleRing(el, opts);', 'ring = window.__inst = new ParticleRing(el, opts);', 'expose');

for (const theme of ['light', 'dark']) {
  fs.writeFileSync(path.join(out, `orig-${theme}.html`), page(
    `<div class="box"><div class="sec" data-main-particles-component ${presets[theme]}><div class="c" data-container></div></div></div>
<script type="module" src="/_astro/MainParticlesComponent.js"></script>`, theme));
  fs.writeFileSync(path.join(out, `mine-${theme}.html`), page(
    `<div class="box"><div class="particles" data-particles ${presets[theme]}></div></div>
<script>${script}</script>`, theme));
}
fs.writeFileSync(path.join(out, 'blank.html'), page('', 'light'));
console.log('harness written to', out, fs.readdirSync(out));
