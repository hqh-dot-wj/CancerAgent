(() => {
  const ph = [...document.querySelectorAll('textarea,[contenteditable],[data-placeholder],input')].map(e => ({ tag: e.tagName, ph: e.getAttribute('placeholder') || e.getAttribute('data-placeholder') || e.getAttribute('aria-label'), ce: e.getAttribute('contenteditable') }));
  const el = document.querySelector('textarea[placeholder*="Ask"], [data-placeholder*="Ask"], [contenteditable=true]') || document.querySelector('textarea');
  if (!el) return { ph, none: true };
  // 向上找到圆角框（有边框或背景的容器）
  let box = el, chain = [];
  for (let n = el; n && n !== document.body; n = n.parentElement) {
    const cs = getComputedStyle(n), r = n.getBoundingClientRect();
    chain.push({ tag: n.tagName, cls: (n.className && n.className.baseVal === undefined ? n.className : '').slice(0, 160), w: Math.round(r.width), h: Math.round(r.height), x: Math.round(r.x), y: Math.round(r.y), radius: cs.borderRadius, border: cs.border, bg: cs.backgroundColor, shadow: cs.boxShadow.slice(0, 200) });
    if (chain.length > 9) break;
  }
  return { ph, chain };
})()
