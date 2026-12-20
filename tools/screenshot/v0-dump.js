(() => {
  const ed = document.querySelector('[contenteditable=true]');
  const form = ed.closest('form');
  const wrap = form.parentElement;
  const keys = ['display','fontFamily','fontSize','fontWeight','lineHeight','color','backgroundColor','borderTop','borderRadius','padding','gap','boxShadow','opacity','cursor','transition'];
  const out = [];
  const walk = (n, depth) => {
    if (n.nodeType !== 1) return;
    const r = n.getBoundingClientRect();
    const cs = getComputedStyle(n);
    if (r.width === 0 && r.height === 0 && n.tagName !== 'INPUT') return;
    const isSvg = n.tagName.toLowerCase() === 'svg';
    const o = { d: depth, tag: n.tagName.toLowerCase(), cls: (typeof n.className === 'string' ? n.className : '').slice(0, 220), rect: [Math.round(r.x), Math.round(r.y), Math.round(r.width), Math.round(r.height)] };
    for (const a of ['aria-label','type','title','disabled','data-state','role','name','accept','placeholder','data-placeholder']) if (n.hasAttribute(a)) o[a] = n.getAttribute(a);
    const txt = [...n.childNodes].filter(c => c.nodeType === 3).map(c => c.textContent.trim()).join(' ');
    if (txt) o.text = txt.slice(0, 80);
    const st = {}; for (const k of keys) { const v = cs[k]; if (v && v !== 'none' && v !== 'normal' && v !== '0px' && v !== 'rgba(0, 0, 0, 0)' && v !== 'auto') st[k] = v.slice(0, 160); }
    o.st = st;
    out.push(o);
    if (!isSvg) for (const c of n.children) walk(c, depth + 1);
  };
  walk(wrap, 0);
  return { bodyBg: getComputedStyle(document.body).backgroundColor, h1: (() => { const h = document.querySelector('h1'); if (!h) return null; const cs = getComputedStyle(h); return { text: h.textContent, fontSize: cs.fontSize, fontWeight: cs.fontWeight, family: cs.fontFamily, color: cs.color, letterSpacing: cs.letterSpacing, rect: h.getBoundingClientRect().toJSON() }; })(), nodes: out };
})()
