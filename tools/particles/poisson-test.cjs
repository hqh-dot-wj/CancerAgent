// 验证自写的泊松圆盘采样：点数随密度变化，且不超过 256x256 状态纹理
function poissonDisk(w, h, minD, maxD, tries, rng = Math.random) {
  const cell = minD / Math.SQRT2;
  const gw = Math.ceil(w / cell), gh = Math.ceil(h / cell);
  const grid = new Int32Array(gw * gh);
  const pts = [];
  const queue = [];
  const r2 = minD * minD;
  const add = (x, y) => {
    pts.push(x, y);
    const n = pts.length / 2;
    grid[((y / cell) | 0) * gw + ((x / cell) | 0)] = n;
    queue.push(n - 1);
  };
  const free = (x, y) => {
    const cx = (x / cell) | 0, cy = (y / cell) | 0;
    for (let dy = -2; dy <= 2; dy++) {
      const yy = cy + dy;
      if (yy < 0 || yy >= gh) continue;
      for (let dx = -2; dx <= 2; dx++) {
        if ((dx === 2 || dx === -2) && (dy === 2 || dy === -2)) continue;
        const xx = cx + dx;
        if (xx < 0 || xx >= gw) continue;
        const k = grid[yy * gw + xx];
        if (k) {
          const ex = pts[(k - 1) * 2] - x, ey = pts[(k - 1) * 2 + 1] - y;
          if (ex * ex + ey * ey < r2) return false;
        }
      }
    }
    return true;
  };
  add(rng() * w, rng() * h);
  for (let head = 0; head < queue.length; head++) {
    const ox = pts[queue[head] * 2], oy = pts[queue[head] * 2 + 1];
    for (let fails = 0; fails < tries; ) {
      const a = rng() * Math.PI * 2, d = minD + (maxD - minD) * rng();
      const x = ox + Math.cos(a) * d, y = oy + Math.sin(a) * d;
      if (x >= 0 && x < w && y >= 0 && y < h && free(x, y)) { add(x, y); fails = 0; } else fails++;
    }
  }
  return pts;
}
const map = (v, a, b, c, d) => (v - a) * (d - c) / (b - a) + c;
for (const [density, tries] of [[110, 12], [220, 20], [230, 20], [300, 20]]) {
  const t0 = Date.now();
  const pts = poissonDisk(500, 500, map(density, 0, 300, 10, 2), map(density, 0, 300, 11, 3), tries);
  // 校验最小间距（抽样）
  let bad = 0;
  const minD = map(density, 0, 300, 10, 2);
  for (let i = 0; i < 2000; i++) {
    const a = (Math.random() * pts.length / 2) | 0;
    for (let b = 0; b < pts.length / 2; b++) {
      if (a === b) continue;
      const dx = pts[a * 2] - pts[b * 2], dy = pts[a * 2 + 1] - pts[b * 2 + 1];
      if (dx * dx + dy * dy < minD * minD - 1e-9) bad++;
    }
  }
  console.log(`density=${density} tries=${tries} points=${pts.length / 2} (<=65536: ${pts.length / 2 <= 65536}) minDistViolations=${bad} ${Date.now() - t0}ms`);
}
