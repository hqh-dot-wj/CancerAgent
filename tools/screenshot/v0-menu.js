(() => {
  const menu = document.querySelector('[role=menu],[role=listbox],[data-radix-popper-content-wrapper]');
  if (!menu) return 'no menu';
  const root = menu.closest('[data-radix-popper-content-wrapper]') || menu;
  const keys = ['fontSize','fontWeight','lineHeight','color','backgroundColor','borderTop','borderBottom','borderRadius','padding','gap','boxShadow','opacity','height','margin'];
  const out = [];
  const walk = (n, d) => {
    if (n.nodeType !== 1 || d > 9) return;
    const r = n.getBoundingClientRect(); if (!r.width && !r.height) return;
    const cs = getComputedStyle(n);
    const st = {}; for (const k of keys) { const v = cs[k]; if (v && v !== 'none' && v !== 'normal' && v !== '0px' && v !== 'rgba(0, 0, 0, 0)' && v !== 'auto') st[k] = v.slice(0, 140); }
    const txt = [...n.childNodes].filter(c => c.nodeType === 3).map(c => c.textContent.trim()).join(' ');
    out.push({ d, tag: n.tagName.toLowerCase(), role: n.getAttribute('role'), dis: n.getAttribute('aria-disabled') || n.getAttribute('data-disabled'), ph: n.getAttribute('placeholder'), text: txt.slice(0, 50), rect: [Math.round(r.x), Math.round(r.y), Math.round(r.width), Math.round(r.height)], st });
    if (n.tagName.toLowerCase() !== 'svg') for (const c of n.children) walk(c, d + 1);
  };
  walk(root, 0);
  return out;
})()
