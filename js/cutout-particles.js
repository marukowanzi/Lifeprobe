/**
 * 抠图 → 粒子（所有出口共用的一份采样）
 * ---------------------------------------------------------------
 * 上游给的是 work/<job>/incoming/X.png：一张带 alpha 的抠图。
 * 这里做三件事：
 *   1. 按 alpha 采样成粒子（位置 / 颜色 / 种子 / 部位 / 边缘权重）
 *   2. 艺术化上色：**保留它自己的色相**，只重做明度与饱和；
 *      几乎无彩的像素（黑甲虫）拉向它自己的主色相，再用伪法线打光造体积
 *   3. ground 用「密度场找躯干 + 椭圆穹面」造体积（对应 offline.html 的
 *      手工 shell/thorax 穹面，通用化到任意抠图）；winged 仍是横向拱起
 *
 * 出口：
 *   - 04 扫描：静止态（只吃 positions/colors）
 *   - 07 放生 / 详情：有翅扇翅（aWing），不飞部件抖动（aPart）
 *   - 08 花园：蝶类交给 02-ecology 的贴图逻辑，不飞走爬行逻辑
 *
 * 注意：这里不生成 3D 点云，也没有骨骼。深度是假的。
 */

const clamp01 = (v) => (v < 0 ? 0 : v > 1 ? 1 : v);
const TAU = Math.PI * 2;
const easing = (value) => {
  const t = clamp01(value);
  return t * t * (3 - 2 * t);
};

/** 腿的几何准备：吸附膝/足到虫体像素，拆成股节(hip→knee)/胫节(knee→foot)两段。 */
function legGeom(leg, span, inside) {
  const radius = span * 0.068;
  // 程序量出的坐标允许有一点误差：先吸附到最近的虫体像素（半宽权重半径内）再判可见
  const snap = ([x, y]) => {
    if (inside(Math.round(x), Math.round(y))) return [x, y];
    // 搜索半径要覆盖腿的弯折。腿很细，膝/足点常落在管状 alpha 之外；
    // 之前取 0.5 倍半径（约 13px）会把偏移稍大的整条腿判废。
    const reach = Math.max(4, Math.round(radius * 0.9));
    let best = null;
    let bestD = Infinity;
    for (let dy = -reach; dy <= reach; dy++) {
      for (let dx = -reach; dx <= reach; dx++) {
        const px = Math.round(x) + dx;
        const py = Math.round(y) + dy;
        const dist = dx * dx + dy * dy;
        if (dist < bestD && inside(px, py)) { bestD = dist; best = [px, py]; }
      }
    }
    return best;
  };
  // 吸不住就沿 hip→目标方向回退，把伸到空白处的膝/足裁到真实腿长。
  // 方向来自几何量测，即使末端偏出虫体，这条射线仍然穿过腿。
  const trace = (hip, target) => {
    const [hx, hy] = hip;
    const dx = target[0] - hx, dy = target[1] - hy;
    const len = Math.hypot(dx, dy) || 1;
    const ux = dx / len, uy = dy / len;
    for (let d = Math.round(len * 1.15); d >= 3; d -= 2) {
      const px = Math.round(hx + ux * d), py = Math.round(hy + uy * d);
      if (inside(px, py)) return [px, py];
    }
    return null;
  };
  const knee = snap(leg.knee) || trace(leg.hip, leg.knee);
  const foot = snap(leg.foot) || trace(leg.hip, leg.foot);
  if (!knee || !foot) return null;
  const segs = [[leg.hip, knee], [knee, foot]].map(([[x, y], [endX, endY]]) => {
    const dx = endX - x, dy = endY - y;
    return { x, y, dx, dy, len: Math.hypot(dx, dy) };
  });
  if (segs.some(s => s.len < 2)) return null;
  return {
    segs, radius, knee, foot, hip: leg.hip, side: leg.side, index: leg.index,
    total: segs[0].len + segs[1].len,
    sign: (leg.index + (leg.side === 'left' ? 0 : 1)) % 2 ? 1 : -1
  };
}

/** 腿几何 → signed weight（crawl 用，保留原有整体摆动观感与 walking 判定）。 */
function legWeight(geom) {
  return (x, y) => {
    let nearest = geom.radius, weight = 0, offset = 0;
    for (const s of geom.segs) {
      const t = clamp01(((x - s.x) * s.dx + (y - s.y) * s.dy) / (s.len * s.len));
      const distance = Math.hypot(x - s.x - s.dx * t, y - s.y - s.dy * t);
      if (distance < nearest) {
        nearest = distance;
        weight = easing((offset + t * s.len) / geom.total) * (1 - easing(distance / geom.radius));
      }
      offset += s.len;
    }
    return weight * geom.sign;
  };
}

/** 找离 (x,y) 最近的腿段，返回 { legId, seg }（seg: 0=股节, 1=胫节），供分段刚性运动用。 */
function nearestLeg(geoms, x, y) {
  let best = null;
  let bestD = Infinity;
  for (let li = 0; li < geoms.length; li++) {
    const g = geoms[li];
    for (let si = 0; si < g.segs.length; si++) {
      const s = g.segs[si];
      const t = clamp01(((x - s.x) * s.dx + (y - s.y) * s.dy) / (s.len * s.len));
      const d = Math.hypot(x - s.x - s.dx * t, y - s.y - s.dy * t);
      if (d < g.radius && d < bestD) { bestD = d; best = { legId: li, seg: si }; }
    }
  }
  return best;
}

/* ------------------------------------------------------------ 颜色小工具 */
function rgb2hsl(r, g, b) {
  const max = Math.max(r, g, b), min = Math.min(r, g, b);
  const l = (max + min) / 2;
  const d = max - min;
  if (d < 1e-6) return [0, 0, l];
  const s = l > 0.5 ? d / (2 - max - min) : d / (max + min);
  let h;
  if (max === r) h = ((g - b) / d + (g < b ? 6 : 0)) / 6;
  else if (max === g) h = ((b - r) / d + 2) / 6;
  else h = ((r - g) / d + 4) / 6;
  return [h, s, l];
}

function hsl2rgb(h, s, l) {
  if (s <= 0) return [l, l, l];
  const q = l < 0.5 ? l * (1 + s) : l + s - l * s;
  const p = 2 * l - q;
  const hue = (t) => {
    let x = t;
    if (x < 0) x += 1;
    if (x > 1) x -= 1;
    if (x < 1 / 6) return p + (q - p) * 6 * x;
    if (x < 0.5) return q;
    if (x < 2 / 3) return p + (q - p) * (2 / 3 - x) * 6;
    return p;
  };
  return [hue(h + 1 / 3), hue(h), hue(h - 1 / 3)];
}

/**
 * 这只标本自己的主色相：把有彩像素的色相按 (饱和×明度) 加权求平均。
 * 返 0–1 的色相，和 0–1 的可信度（越大说明本来就是彩色的）。
 */
function hueAnchor(data, w, h, alphaMin) {
  let sx = 0, sy = 0, wt = 0;
  for (let i = 0; i < data.length; i += 4 * 2) {
    const a = data[i + 3] / 255;
    if (a < alphaMin) continue;
    const r = data[i] / 255, g = data[i + 1] / 255, b = data[i + 2] / 255;
    const [hue, s, l] = rgb2hsl(r, g, b);
    if (s < 0.12 || l < 0.04 || l > 0.96) continue;
    const weight = s * l * a;
    sx += Math.cos(hue * TAU) * weight;
    sy += Math.sin(hue * TAU) * weight;
    wt += weight;
  }
  if (wt < 1e-5) return { hue: 0, chroma: 0 };
  const mag = Math.hypot(sx, sy) / wt;
  let hue = Math.atan2(sy, sx) / TAU;
  if (hue < 0) hue += 1;
  return { hue, chroma: Math.min(1, mag) };
}

/** 抠图读进 ImageData；缩到 512 长边足够采样，1024 只是徒增耗时 */
export function readCutout(img, maxSide = 512) {
  const w0 = img.naturalWidth || img.width;
  const h0 = img.naturalHeight || img.height;
  if (!w0 || !h0) throw new Error('cutout: image has no dimensions');

  const k = Math.min(1, maxSide / Math.max(w0, h0));
  const w = Math.max(1, Math.round(w0 * k));
  const h = Math.max(1, Math.round(h0 * k));

  const cv = document.createElement('canvas');
  cv.width = w;
  cv.height = h;
  const ctx = cv.getContext('2d', { willReadFrequently: true });
  ctx.drawImage(img, 0, 0, w, h);
  return { w, h, data: ctx.getImageData(0, 0, w, h).data };
}

/** 用左右前景轮廓的重合度找虫身方向，供发布页的翅面卷折使用。 */
function wingAxis({ w, h, data }) {
  const solid = (x, y) => x >= 0 && x < w && y >= 0 && y < h && data[(y * w + x) * 4 + 3] >= 128;
  const points = [];
  const step = Math.max(1, Math.floor(Math.max(w, h) / 150));
  let cx = 0, cy = 0;
  for (let y = step; y < h - step; y += step) {
    for (let x = step; x < w - step; x += step) {
      if (!solid(x, y) || !solid(x - step, y) || !solid(x + step, y)
          || !solid(x, y - step) || !solid(x, y + step)) continue;
      points.push([x, y]);
      cx += x;
      cy += y;
    }
  }
  if (points.length < 50) return 0;
  cx /= points.length;
  cy /= points.length;

  const overlap = (angle) => {
    const nx = Math.cos(angle), ny = -Math.sin(angle);
    let matches = 0;
    for (const [x, y] of points) {
      const distance = (x - cx) * nx + (y - cy) * ny;
      if (solid(Math.round(x - 2 * distance * nx), Math.round(y - 2 * distance * ny))) matches++;
    }
    return matches / points.length;
  };
  const straight = overlap(0);
  let best = straight, angle = 0;
  for (let deg = -87; deg <= 90; deg += 3) {
    const candidate = deg * Math.PI / 180;
    const score = overlap(candidate);
    if (score > best) { best = score; angle = candidate; }
  }
  return best >= 0.65 && best > straight + 0.06 ? angle : 0;
}

/**
 * 按 alpha 采样成粒子。
 * @param {{w:number,h:number,data:Uint8ClampedArray}} cut readCutout() 的返回值
 * @param {{kind?:'winged'|'ground', maxPoints?:number, seed?:number, alpha?:number, requireTransparency?:boolean, fillDensity?:boolean}} opts
 */
export function sampleCutout(cut, opts = {}) {
  const kind = opts.kind === 'ground' ? 'ground' : 'winged';
  const maxPoints = opts.maxPoints || 220000;
  const alphaMin = opts.alpha == null ? 0.35 : opts.alpha;
  const { w, h, data } = cut;

  // ---------- 1. alpha 扫描：包围盒 + 掩膜 ----------
  let minX = w, maxX = -1, minY = h, maxY = -1;
  const mask = new Uint8Array(w * h);
  for (let y = 0; y < h; y++) {
    for (let x = 0; x < w; x++) {
      const i = (y * w + x) * 4 + 3;
      if (data[i] / 255 >= alphaMin) {
        mask[y * w + x] = 1;
        if (x < minX) minX = x;
        if (x > maxX) maxX = x;
        if (y < minY) minY = y;
        if (y > maxY) maxY = y;
      }
    }
  }
  if (maxX < minX || maxY < minY) throw new Error('cutout: empty cutout (fully transparent alpha?)');

  const cx = (minX + maxX) / 2;
  const cy = (minY + maxY) / 2;
  const span = Math.max(1, maxX - minX, maxY - minY) / 2;
  const layout = opts.layout || {};
  const shellRegions = [layout.thorax, layout.abdomen].filter(Boolean);
  const inside = (x, y) => x >= 0 && y >= 0 && x < w && y < h && mask[y * w + x] === 1;
  const legGeoms = kind === 'ground' && opts.bindCrawl
    ? (layout.legs || []).map(leg => legGeom(leg, span, inside)).filter(Boolean) : [];
  const legBindings = legGeoms.map(legWeight);
  const strideWeights = legBindings.length ? new Float32Array(w * h) : null;
  // 分段刚性：每个像素记录最近腿段（legId / 股节或胫节），供帧投影按关节角旋转
  const legIdMap = legGeoms.length ? new Int8Array(w * h).fill(-1) : null;
  const legSegMap = legGeoms.length ? new Int8Array(w * h).fill(-1) : null;

  let candidates = 0;
  for (let i = 0; i < mask.length; i++) candidates += mask[i];
  if (!candidates) throw new Error('cutout: no pixels sampled');
  if (opts.requireTransparency && candidates === w * h) throw new Error('cutout: image has no transparent background');

  // 主色相：整只标本自己的颜色，后面给无彩像素当锚点
  const anchor = hueAnchor(data, w, h, alphaMin);
  const hasHue = anchor.chroma > 0.16;

  let seed = (opts.seed == null ? 813 : opts.seed) >>> 0;
  const rand = () => {
    seed = (seed * 1664525 + 1013904223) >>> 0;
    return seed / 4294967296;
  };

  // 采样点清单（ground 要按它随机补采，把密度堆到参考效果的量级）
  const samplesX = new Int32Array(candidates);
  const samplesY = new Int32Array(candidates);
  let sc = 0;
  for (let y = minY; y <= maxY; y++) {
    for (let x = minX; x <= maxX; x++) {
      if (!mask[y * w + x]) continue;
      samplesX[sc] = x; samplesY[sc] = y; sc++;
      if (strideWeights) {
        let signed = 0, absolute = 0;
        for (const bind of legBindings) {
          const weight = bind(x, y);
          signed += weight;
          absolute += Math.abs(weight);
        }
        strideWeights[y * w + x] = signed / Math.max(1, absolute);
        const hit = nearestLeg(legGeoms, x, y);
        if (hit) {
          legIdMap[y * w + x] = hit.legId;
          legSegMap[y * w + x] = hit.seg;
        }
      }
    }
  }

  const stride = Math.max(1, Math.sqrt(candidates / maxPoints));
  const pos = [];
  const col = [];
  const seeds = [];
  const wings = [];
  const wingRoots = [];
  const flexibility = [];
  const crawl = [];
  const legIds = [];
  const legSegs = [];
  const parts = [];
  const edges = [];
  const borders = [];

  // 伪法线的光：左上偏前打一盏，暗色标本靠它读出体积
  const LX = -0.38, LY = 0.62, LZ = 0.68;

  // ---------- 2. ground：密度场找「躯干」，穹面造体积 ----------
  // 参考效果（offline.html 的甲虫）是手工框出鞘翅/前胸各给一顶穹面；
  // 这里通用化：粗网格数密度 + 两轮盒式模糊，密度高的连续块就是躯干。
  // 躯干内用椭圆穹面抬 z（含鞘翅中缝），躯干外（足/触角）保持薄片并单独记部件。
  let bx = 0, by = 0, brx = 0.6, bry = 0.75;
  let bodyTest = null;
  if (kind === 'ground') {
    const GW = 56, GH = 56;
    const grid = new Float32Array(GW * GH);
    const gxi = (x) => Math.min(GW - 1, ((x - minX) * GW) / (maxX - minX + 1)) | 0;
    const gyi = (y) => Math.min(GH - 1, ((y - minY) * GH) / (maxY - minY + 1)) | 0;
    for (let y = minY; y <= maxY; y++) {
      const gy = gyi(y);
      for (let x = minX; x <= maxX; x++) {
        if (mask[y * w + x]) grid[gy * GW + gxi(x)]++;
      }
    }
    for (let pass = 0; pass < 2; pass++) {
      const out = new Float32Array(GW * GH);
      for (let gy = 0; gy < GH; gy++) {
        for (let gx = 0; gx < GW; gx++) {
          let s = 0, n = 0;
          for (let dy = -1; dy <= 1; dy++) {
            const uy = gy + dy;
            if (uy < 0 || uy >= GH) continue;
            for (let dx = -1; dx <= 1; dx++) {
              const ux = gx + dx;
              if (ux < 0 || ux >= GW) continue;
              s += grid[uy * GW + ux]; n++;
            }
          }
          out[gy * GW + gx] = s / n;
        }
      }
      grid.set(out);
    }
    let gmax = 0;
    for (let i = 0; i < grid.length; i++) if (grid[i] > gmax) gmax = grid[i];
    // 0.42 是对着参考甲虫抠图校出来的：躯干条带（头+胸+鞘翅）留得住，粗腿/触角滤得掉
    const th = gmax * 0.42;
    // 只留最大连通块：个别粗腿节也可能过阈值，别让它们撑大穹面
    let start = -1, sval = 0;
    for (let i = 0; i < grid.length; i++) {
      if (grid[i] >= th && grid[i] > sval) { sval = grid[i]; start = i; }
    }
    let n2 = 0;
    if (start >= 0) {
      const seen = new Uint8Array(GW * GH);
      const stack = [start];
      seen[start] = 1;
      let cxmin = 1e9, cxmax = -1e9, cymin = 1e9, cymax = -1e9;
      while (stack.length) {
        const idx = stack.pop();
        const gx = idx % GW, gy = (idx / GW) | 0;
        n2++;
        const px0 = minX + ((gx + 0.5) * (maxX - minX + 1)) / GW;
        const py0 = minY + ((gy + 0.5) * (maxY - minY + 1)) / GH;
        if (px0 < cxmin) cxmin = px0;
        if (px0 > cxmax) cxmax = px0;
        if (py0 < cymin) cymin = py0;
        if (py0 > cymax) cymax = py0;
        const push = (ux, uy) => {
          if (ux < 0 || uy < 0 || ux >= GW || uy >= GH) return;
          const j = uy * GW + ux;
          if (!seen[j] && grid[j] >= th) { seen[j] = 1; stack.push(j); }
        };
        push(gx + 1, gy); push(gx - 1, gy);
        push(gx, gy + 1); push(gx, gy - 1);
        push(gx + 1, gy + 1); push(gx - 1, gy - 1);
        push(gx + 1, gy - 1); push(gx - 1, gy + 1);
      }
      if (n2 > 4) {
        bx = (cxmin + cxmax) / 2;
        by = (cymin + cymax) / 2;
        brx = Math.max(0.22, (cxmax - cxmin) / 2 / span);
        bry = Math.max(0.28, (cymax - cymin) / 2 / span);
        bodyTest = (x, y) => seen[gyi(y) * GW + gxi(x)] === 1;
      }
    }
  }

  const PROBE = 3; // 边缘散粒的邻域半径
  const coreX = layout.head && layout.tail ? (layout.head[0] + layout.tail[0]) / 2 : cx;

  // 身体半宽（数据驱动）：优先用胸/腹椭圆（rig 已换算成像素），缺则兜底。
  // 翅膀铰点取身体边缘，不再信任可能偏外的 wing_roots（猫头鹰蛾的 0.25/0.75 就偏外）。
  const bodyHalfPx = Math.max(
    layout.thorax ? layout.thorax[2] : 0,
    layout.abdomen ? layout.abdomen[2] : 0
  );
  const bodyHalfN = Math.max(0.04, Math.min(0.45, bodyHalfPx / span)) || 0.08;
  const groundShells = shellRegions.length ? shellRegions
    : [[cx + bx * span, cy - by * span, brx * span, bry * span]];
  if (kind === 'ground' && opts.artistic && layout.head && layout.thorax) {
    const [headX, headY] = layout.head;
    const [,, rx, ry] = layout.thorax;
    groundShells.unshift([headX, headY + ry * 0.44, rx * 0.78, ry * 0.95]);
  }

  // 单个像素 → 粒子（winged / ground 共用，分支在内部）
  const emit = (xx, yy) => {
    const isEdge = !inside(xx - 1, yy) || !inside(xx + 1, yy)
      || !inside(xx, yy - 1) || !inside(xx, yy + 1);

    const i = (yy * w + xx) * 4;
    const r = data[i] / 255, g = data[i + 1] / 255, b = data[i + 2] / 255;

    // 归一化坐标（y 向上为正）
    const nx = (xx - cx) / span;
    const ny = (cy - yy) / span;

    // 身体轴 / 铰点：铰点在身体边缘（数据驱动），翅膜从边缘向外长，
    // 不再把整段翅膜按 wing_roots 切成两半、绕错误轴卷折。
    const torsoX = layout.head && layout.tail ? (layout.head[0] + layout.tail[0]) / 2 : cx;
    const bodyAxisX = (torsoX - cx) / span;
    const lateral = (xx - torsoX) / span;
    const side = lateral >= 0 ? 1 : -1;
    const root = bodyAxisX + side * bodyHalfN;
    // 身体区域沿 y 也要羽化：head/tail 若是硬边界，尾部翅膜会在边界处
    // 被整片标成翅膀卷起，与不动的身体之间裂开一道硬缝（宽翅蛾尾部尤其明显）。
    const headY = layout.head ? layout.head[1] : cy - 0.52 * span;
    const tailY = layout.tail ? layout.tail[1] : cy + 0.60 * span;
    // 羽化带按身体半宽封顶：极短腹（head/tail 太近）或极窄身时，
    // 两端羽化带不会互相吃掉身体区；无 thorax/abdomen 时退回相对尺度。
    const feather = Math.max(6, Math.min(0.10 * span, Math.max(8, 1.5 * bodyHalfPx)));
    const torsoY = easing((yy - (headY - feather)) / feather)
      * easing(((tailY + feather) - yy) / feather);
    const dist = Math.abs(lateral) / Math.max(bodyHalfN, 1e-3);
    const torsoBlend = torsoY * (1 - easing((dist - 0.9) / 0.7));

    // 假厚度 + 解析法线（比查表便宜，也不会在边界抖）
    let nz, dzx, dzy;
    let part = 0;
    let flex = 0;
    if (kind === 'winged') {
      dzx = Math.cos(Math.abs(nx) * 2.6) * 2.6 * 0.29 * Math.sign(nx)
        + Math.cos(ny * 8 + Math.abs(nx) * 4) * 4 * 0.018 * Math.sign(nx);
      dzy = Math.cos(ny * 8 + Math.abs(nx) * 4) * 8 * 0.018;
      nz = Math.sin(Math.abs(nx) * 2.6) * 0.29 + Math.sin(ny * 8 + Math.abs(nx) * 4) * 0.018;
      if (opts.artistic) {
        nz = nz * (1 - torsoBlend) + (0.12 + torsoBlend * 0.12) * torsoBlend;
        dzx *= 1 - torsoBlend;
        dzy *= 1 - torsoBlend;
      }
    } else if (opts.artistic) {
      // 椭圆标记只决定隆起。轮廓外连续收平，邻近的粒子不会在部位边界突然跳到另一层。
      const lateral = clamp01((Math.abs(xx - coreX) / span - 0.17) / 0.37);
      flex = lateral * lateral * (3 - 2 * lateral);
      nz = 0.045;
      dzx = dzy = 0;
      for (const [x, y, rx, ry] of groundShells) {
        const u = (xx - x) / rx;
        const v = (y - yy) / ry;
        const q = Math.max(0, 1 - u * u - v * v);
        const height = 0.045 + 0.19 * q * q;
        if (height <= nz) continue;
        nz = height;
        dzx = -0.76 * q * u * span / rx;
        dzy = -0.76 * q * v * span / ry;
      }
    } else {
      const region = shellRegions.find(([x, y, rx, ry]) => ((xx - x) / rx) ** 2 + ((yy - y) / ry) ** 2 <= 1);
      const inBody = region || (!shellRegions.length && bodyTest?.(xx, yy));
      if (inBody) {
        // 椭圆穹面（对应参考的 shell z = .18 + .28*sqrt(q)）
        const u = region ? (xx - region[0]) / region[2] : (nx - bx) / brx;
        const v = region ? (region[1] - yy) / region[3] : (ny - by) / bry;
        const q = Math.max(0, 1 - u * u - v * v);
        const h = Math.sqrt(q);
        nz = 0.18 + 0.28 * h;
        if (region === layout.abdomen ? Math.abs(u) < 0.055 : !region && Math.abs(nx - bx) < 0.018) nz -= 0.025;
        const hc = Math.max(h, 0.18);
        dzx = (0.28 * u) / (brx * hc);
        dzy = (0.28 * v) / (bry * hc);
        part = 0;
      } else {
        // 足 / 触角：薄片，按纵向位置分组（2..4 各自相位摆动）
        nz = 0.03 + rand() * 0.02;
        dzx = 0; dzy = 0;
        part = 2 + Math.min(2, Math.floor((ny + 1) / 0.67));
      }
    }
    const nl = Math.hypot(dzx, dzy, 1);
    const shade = clamp01((-dzx * LX - dzy * LY + LZ) / nl * 0.5 + 0.5);

    // ---------- 艺术化上色：色相不动，只改明度/饱和 ----------
    const [hue, sat, lum] = rgb2hsl(r, g, b);
    // 明度：抬暗部、护高光（黑色鞘翅也能看出结构）
    let L2 = Math.pow(lum, 0.82) * 0.94 + 0.10 * (1 - lum);
    // 暗部再按光照提一点，亮面压一点，造体积
    L2 = opts.artistic && kind === 'ground'
      ? clamp01(Math.pow(lum, 0.91) * (0.82 + 0.29 * shade))
      : clamp01(L2 * (0.78 + 0.44 * shade));

    let S2;
    let H2 = hue;
    if (sat < 0.10) {
      // 本身几乎无彩（黑甲虫/深褐）：拉向它自己的主色相；
      // 连主色相都没有（真·灰度）就保持中性，靠轮廓光交代形状
      H2 = hasHue ? anchor.hue : hue;
      S2 = hasHue ? 0.16 + 0.14 * (1 - lum) : 0.04;
    } else {
      S2 = Math.min(1, sat * 1.22 + 0.08);
    }

    let [rr, gg, bb] = hsl2rgb(H2, S2, L2);

    // 外沿：偏冷的轮廓光，暗背景里才看得出边缘
    if (isEdge) {
      const t = 0.20;
      rr = rr * (1 - t) + 0.45 * t;
      gg = gg * (1 - t) + 0.74 * t;
      bb = bb * (1 - t) + 0.78 * t;
    }

    // 稀疏高光：模拟鳞粉 / 鞘翅反光
    if (rand() < 0.004) {
      rr = clamp01(rr * 0.55 + 0.62);
      gg = clamp01(gg * 0.55 + 0.66);
      bb = clamp01(bb * 0.55 + 0.68);
    }

    // 背面粒子：z 翻到负半区、压暗，倾转时能看到腹面
    const back = kind === 'ground' && !opts.artistic && rand() < 0.12;
    if (back) {
      rr *= 0.65; gg *= 0.65; bb *= 0.65;
    }

    // 边缘散粒（参考的 diffuse）：近缘 64% 概率成散粒，内部 7.5% 稀疏散布
    let diffuse = 0;
    if (kind === 'ground') {
      const near = !inside(xx - PROBE, yy) || !inside(xx + PROBE, yy)
        || !inside(xx, yy - PROBE) || !inside(xx, yy + PROBE);
      diffuse = near && rand() < 0.64 ? rand() : (rand() < 0.075 ? rand() * 0.65 : 0);
      if (opts.artistic) diffuse *= 0.45 + 0.25 * flex;
    }

    if (opts.palette === 'luna' && kind === 'winged') {
      const pink = clamp01((r - g + 0.13) * 4) * (isEdge ? 0.85 : 0.58);
      rr = rr * (1 - pink) + pink * 0.98;
      gg = gg * (1 - pink) + pink * 0.29;
      bb = bb * (1 - pink) + pink * 0.78;
    }
    const jit = kind === 'ground' ? 0.006 + diffuse * 0.13 : 0.004;
    pos.push(
      nx + (rand() - 0.5) * jit,
      ny + (rand() - 0.5) * jit,
      (back ? -nz * 0.35 : nz) + (rand() - 0.5) * diffuse * 0.17
    );
    col.push(rr, gg, bb);
    seeds.push(rand());
    edges.push(kind === 'ground' ? diffuse : (isEdge ? 1 : 0));

    if (kind === 'winged') {
      wings.push(1 - torsoBlend);
      parts.push(torsoBlend > 0.5 ? 0 : 1);
    } else {
      wings.push(0);
      parts.push(part);
    }

    wingRoots.push(root);
    flexibility.push(flex);
    if (strideWeights) {
      crawl.push(strideWeights[yy * w + xx]);
      legIds.push(legIdMap[yy * w + xx]);
      legSegs.push(legSegMap[yy * w + xx]);
    }
    if (isEdge) borders.push(nx + (rand() - 0.5) * 0.003, ny + (rand() - 0.5) * 0.003, nz + 0.01);
  };

  // ---------- 3. 采样主循环：需要更密的粒子时随机补采 ----------
  if (opts.randomize && candidates > maxPoints) {
    for (let i = 0; i < maxPoints; i++) {
      const j = Math.floor(rand() * candidates);
      emit(samplesX[j], samplesY[j]);
    }
  } else if (candidates <= maxPoints) {
    for (let s = 0; s < candidates; s++) emit(samplesX[s], samplesY[s]);
    const extra = kind === 'ground' || opts.fillDensity ? maxPoints - candidates : 0;
    for (let s = 0; s < extra; s++) {
      const j = (rand() * candidates) | 0;
      emit(samplesX[j], samplesY[j]);
    }
  } else {
    for (let y = minY; y <= maxY; y += stride) {
      const yy = Math.round(y);
      for (let x = minX; x <= maxX; x += stride) {
        const xx = Math.round(x);
        if (inside(xx, yy)) emit(xx, yy);
      }
    }
  }

  return {
    kind,
    aspect: (maxX - minX + 1) / (maxY - minY + 1),
    count: pos.length / 3,
    hue: anchor.hue,
    hueChroma: anchor.chroma,
    positions: new Float32Array(pos),
    colors: new Float32Array(col),
    seeds: new Float32Array(seeds),
    wings: new Float32Array(wings),
    wingRoots: new Float32Array(wingRoots),
    flexibility: new Float32Array(flexibility),
    crawl: new Float32Array(crawl),
    legIds: legIds.length ? new Int8Array(legIds) : null,
    legSegs: legSegs.length ? new Int8Array(legSegs) : null,
    legs: legGeoms.map(g => ({
      side: g.side, index: g.index,
      hip: [(g.hip[0] - cx) / span, (cy - g.hip[1]) / span],
      knee: [(g.knee[0] - cx) / span, (cy - g.knee[1]) / span],
      foot: [(g.foot[0] - cx) / span, (cy - g.foot[1]) / span]
    })),
    parts: new Float32Array(parts),
    edges: new Float32Array(edges),
    borders: new Float32Array(borders)
  };
}

/** 便捷入口：图片 URL → 可直接上传给几何体的那份数据 */
export async function loadParticles(url, opts = {}) {
  const img = new Image();
  // 抠图可能在 COS 上：带 CORS 取回才能 getImageData 采样（同源图片不受影响）
  img.crossOrigin = 'anonymous';
  img.decoding = 'async';
  img.src = url;
  if (!img.complete) {
    await new Promise((resolve, reject) => {
      img.onload = resolve;
      img.onerror = () => reject(new Error(`cutout failed to load: ${url}`));
    });
  }
  let cut = readCutout(img, opts.maxSide || 512);
  const layout = opts.layout || {};
  const { head, tail } = layout;
  const w = cut.w, h = cut.h;
  const dx = head && tail ? (tail[0] - head[0]) * w : 0;
  const dy = head && tail ? (tail[1] - head[1]) * h : 0;
  const angle = Math.hypot(dx, dy) > Math.max(w, h) * 0.07 ? Math.atan2(dx, dy)
    : opts.alignWings ? wingAxis(cut) : 0;
  const cos = Math.cos(angle), sin = Math.sin(angle);
  if (angle) {
    const cv = document.createElement('canvas');
    cv.width = Math.ceil(Math.abs(cut.w * Math.cos(angle)) + Math.abs(cut.h * Math.sin(angle)));
    cv.height = Math.ceil(Math.abs(cut.w * Math.sin(angle)) + Math.abs(cut.h * Math.cos(angle)));
    const ctx = cv.getContext('2d', { willReadFrequently: true });
    ctx.translate(cv.width / 2, cv.height / 2);
    ctx.rotate(angle);
    ctx.drawImage(img, -cut.w / 2, -cut.h / 2, cut.w, cut.h);
    cut = { w: cv.width, h: cv.height, data: ctx.getImageData(0, 0, cv.width, cv.height).data };
  }
  const point = (p) => p && [
    (p[0] - 0.5) * w * cos - (p[1] - 0.5) * h * sin + cut.w / 2,
    (p[0] - 0.5) * w * sin + (p[1] - 0.5) * h * cos + cut.h / 2
  ];
  const region = (p) => p && [...point(p), p[2] * w, p[3] * h];
  return sampleCutout(cut, { ...opts, layout: {
    head: point(head), tail: point(tail), wing_roots: layout.wing_roots?.map(point),
    thorax: region(layout.thorax), abdomen: region(layout.abdomen),
    legs: Array.isArray(layout.legs) ? layout.legs.filter(leg =>
      leg && ['left', 'right'].includes(leg.side) && [1, 2, 3].includes(leg.index)
      && [leg.hip, leg.knee, leg.foot].every(p => Array.isArray(p) && p.length === 2
        && p.every(v => Number.isFinite(v) && v >= 0 && v <= 1))
    ).map(leg => ({ ...leg, hip: point(leg.hip), knee: point(leg.knee), foot: point(leg.foot) })) : []
  } });
}
