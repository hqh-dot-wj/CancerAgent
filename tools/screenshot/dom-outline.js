// 在页面里执行：按层级列出可见元素的位置、文字和关键样式。用法：把 __ROOT__ / __DEPTH__ / __MIN__ 替换后 eval
(() => {
  const root = document.querySelector('__ROOT__') || document.body;
  const MAX_DEPTH = __DEPTH__;
  const MIN = __MIN__;
  const keys = ['display', 'position', 'fontSize', 'fontWeight', 'lineHeight', 'color', 'backgroundColor', 'borderTop', 'borderRight', 'borderBottom', 'borderLeft', 'borderRadius', 'padding', 'gap', 'boxShadow', 'opacity', 'margin', 'letterSpacing', 'overflowY'];
  const skip = v => !v || v === 'none' || v === 'normal' || v === '0px' || v === 'rgba(0, 0, 0, 0)' || v === 'auto' || v === 'static' || v === 'block' || v === 'visible' || /^0px (none|solid)/.test(v) || v === '1';
  const lines = [];
  const walk = (n, d) => {
    if (n.nodeType !== 1 || d > MAX_DEPTH) return;
    const r = n.getBoundingClientRect();
    const cs = getComputedStyle(n);
    if (cs.display === 'none' || cs.visibility === 'hidden') return;
    const big = r.width >= MIN && r.height >= 8;
    const tag = n.tagName.toLowerCase();
    if (big || tag === 'button' || tag === 'a' || tag === 'input' || tag === 'textarea') {
      const st = [];
      for (const k of keys) { const v = cs[k]; if (!skip(v)) st.push(k + ':' + v.replace(/rgba\(0, 0, 0, 0\) 0px 0px 0px 0px(, )?/g, '').slice(0, 120)); }
      const own = [...n.childNodes].filter(c => c.nodeType === 3).map(c => c.textContent.trim()).filter(Boolean).join(' ');
      const attrs = ['role', 'aria-label', 'placeholder', 'data-state', 'href', 'title'].map(a => n.getAttribute(a) ? `${a}=${n.getAttribute(a).slice(0, 60)}` : '').filter(Boolean).join(' ');
      lines.push(`${'  '.repeat(d)}${tag}${attrs ? '[' + attrs + ']' : ''}${own ? ' "' + own.slice(0, 60) + '"' : ''} [${Math.round(r.x)},${Math.round(r.y)} ${Math.round(r.width)}x${Math.round(r.height)}] ${st.join('; ')}`);
    }
    if (tag !== 'svg' && tag !== 'iframe') for (const c of n.children) walk(c, d + 1);
  };
  walk(root, 0);
  return lines.join('\n');
})()
