/**
 * 08 花园 · 标本层（Canvas2D）
 * ---------------------------------------------------------------
 * 标本不再用点云/GLB，而是把抠图采样成粒子、用 Canvas2D 绘制成「扩散点云」：
 *   有翅（蛾/蝶）—— 沿 Hermite 路径放飞，1/distance 透视缩小变暗；
 *                    翅面按左右半幅开合扇动，身体不动。
 *   不飞（甲虫等）—— 贴地爬行：横向缓移（两端自然减速像停一下）、
 *                    步态起伏 + 接触阴影 + 朝向翻转。
 *
 * 缩放/拖拽/拾取都在这块 2D 画布的坐标系里：
 *   screen = world * view.s + view.{x,y}
 * 背景里的样例蝴蝶（eco-insects.js）通过 onView 同步同一套相机，
 * 两层不会各转各的。
 *
 * 选中环与头顶铭牌仍是 DOM（复用 .select-ring / .specimen-tag），
 * 文字永远清楚；位置每帧由这里的屏幕坐标写回去。
 */
import { loadParticles } from './cutout-particles.js';
import { stagePoint } from './viewport.js';

const TAU = Math.PI * 2;
const clamp01 = (v) => (v < 0 ? 0 : v > 1 ? 1 : v);
/** 「YYYY-MM-DDTHH:MM」/「YYYY-MM-DD」→「YYYY.MM.DD HH:MM」 */
const fmtWhen = (raw) => {
  const s = String(raw || '').trim();
  const m = s.match(/^(\d{4})[-./](\d{2})[-./](\d{2})(?:[T ](\d{2}):(\d{2}))?/);
  if (!m) return s || '—';
  return `${m[1]}.${m[2]}.${m[3]}${m[4] ? ` ${m[4]}:${m[5]}` : ''}`;
};
/** 尺寸统一成「3.5～4.5cm」这种紧凑写法 */
const fmtSize = (raw) => String(raw || '')
  .replace(/\s*cm\s*$/i, 'cm')
  .replace(/[-–—]/g, '～')
  .replace(/\s+/g, '');
const clamp = (v, a, b) => (v < a ? a : v > b ? b : v);
const smooth = (a, b, v) => { const t = clamp01((v - a) / (b - a)); return t * t * (3 - 2 * t); };
const hash = (n) => { const v = Math.sin(n * 127.1 + 31.7) * 43758.5453; return v - Math.floor(v); };
/** 点到线段 ab 的最近距离（归一化坐标用） */
const segDist = (px, py, ax, ay, bx, by) => {
  const dx = bx - ax, dy = by - ay;
  const len2 = dx * dx + dy * dy || 1;
  let t = ((px - ax) * dx + (py - ay) * dy) / len2;
  t = t < 0 ? 0 : t > 1 ? 1 : t;
  return Math.hypot(px - (ax + dx * t), py - (ay + dy * t));
};

const SPRITE = 512;                 // 颗粒贴图边长（最大放大 2.4 倍也够用）
const CRAWL_BAND = [0.60, 0.90];    // 爬行区：画面高度的这一带，越靠下越近
const MIN_ZOOM = 1;
const MAX_ZOOM = 2.4;

/* 树洞传送带（gallery 默认玩法）
   标本从画面下沿依次露头，沿树干往上爬到顶部树洞，越爬越远越小，钻进洞口后
   隐藏等待下一轮。同屏最多 maxOnScreen 只在途，其余在画面外排队——不画就省。 */
const HOLE = { x: 0.5, y: 0.135 };   // 树洞：画面归一化坐标，正对树干顶部
const SHUTTLE = {
  duration: 180,         // 三分钟一程；按路径长度匀速走，横向探索也不突然加速
  gap: 2,                // 钻进洞后隔多久下一只才露头
  maxOnScreen: 8         // 同时在途上限；出入场淡入淡出时不强求满屏
};

/** 预烘焙帧（tools/bake_frames.py 产出）：命中就不必再采粒子，进页面直接播 */
const BAKED = new Map();

const FRAME_SIZE = 1024;
const WALK_FRAMES = 14;
const WING_FRAMES = 12;

/**
 * 步行帧数按物种分配（可选）。当前无覆盖，全部走默认 WALK_FRAMES=14；
 * 需要时往数组里加 [正则(中文种名|拉丁科名), 帧数] 即可，未命中仍走默认。
 */
const WALK_FRAMES_BY_TAXON = [];
export function walkFramesFor(spec) {
  if (!spec) return undefined;
  const hay = `${spec.species || ''} ${spec.latin || ''}`;
  for (const [re, n] of WALK_FRAMES_BY_TAXON) if (re.test(hay)) return n;
  return undefined;
}

/** 烘焙标本的粒子帧序列（花园标本层与 tools 预览页共用）。
 *  @param frameCount 可选：ground 物种的步行帧数（由 walkFramesFor 按物种给出）。 */
export async function buildSprite(url, kind, layout, frameCount) {
  const d = await loadParticles(url, {
    kind, maxPoints: kind === 'ground' ? 260000 : 520000,
    maxSide: 1024, layout, alignWings: kind === 'winged',
    requireTransparency: true, fillDensity: true, randomize: true,
    artistic: true, bindCrawl: kind === 'ground'
  });
  const winged = kind === 'winged';
  const walking = !winged && d.crawl.some(weight => Math.abs(weight) > 0.10);
  const count = winged ? WING_FRAMES
    : (Number.isInteger(frameCount) && frameCount > 1) ? frameCount
    : walking ? WALK_FRAMES : 1;
  const SIZE = FRAME_SIZE;
  const radius = SIZE * 0.455;
  const center = SIZE / 2;

  // 每粒子的最终颜色 / 透明度 / 软点半径（对齐 02-ecology 的扩散点云质感）
  const cr = new Uint8ClampedArray(d.count);
  const cg = new Uint8ClampedArray(d.count);
  const cb = new Uint8ClampedArray(d.count);
  const opa = new Float32Array(d.count);
  const rad = new Float32Array(d.count);
  for (let i = 0; i < d.count; i++) {
    const k = i * 3;
    const seed = d.seeds[i];
    cr[i] = (d.colors[k] * 255) | 0;
    cg[i] = (d.colors[k + 1] * 255) | 0;
    cb[i] = (d.colors[k + 2] * 255) | 0;
    opa[i] = 0.78 + seed * 0.22;
    rad[i] = 0.58 + seed * 0.34;
  }

  // 每帧把粒子投影到同一张 ImageData，用高斯软点 + alpha 累加：
  // 密集重叠后是连续细腻的鳞粉质感，不再是稀疏的硬方块麻点。
  // 之后叠加 halo 光晕（模糊发光）与 fringe 边缘散粒，对齐 02-ecology 的成片质感。
  const frames = [];
  // 粒子密度网格（每帧重建）：fringe 散粒靠它区分「实心身体轮廓」和「细长附肢」。
  // 腿/触角/大颚两侧全是背景，径向撒粒会拉成放射状光刺；实心轮廓（翅缘/鞘翅缘）
  // 径向内是成片虫体。粒子密度在虫体内部是均匀的，窗口计数差只来自不透明面积。
  const CELL = 12;
  const gridCols = Math.ceil(SIZE / CELL);
  const density = new Uint16Array(gridCols * gridCols);
  let densityMax = 0;
  const solidInward = (ex, ey) => {
    const vx = center - ex, vy = center - ey;
    const len = Math.hypot(vx, vy) || 1;
    const ux = vx / len, uy = vy / len;
    let solid = 0;
    for (const t of [8, 16, 24, 32]) {
      const gx = (ex + ux * t) / CELL | 0;
      const gy = (ey + uy * t) / CELL | 0;
      let sum = 0;
      for (let row = Math.max(0, gy - 1); row <= Math.min(gridCols - 1, gy + 1); row++) {
        for (let col = Math.max(0, gx - 1); col <= Math.min(gridCols - 1, gx + 1); col++) {
          sum += density[row * gridCols + col];
        }
      }
      // 窗口满计数 ≈ 9×densityMax（身体内部 36×36 全实心）；细附肢窗口只有零头。
      // 注意量级：densityMax 是单 cell 计数，阈值必须按窗口尺度放大。
      if (sum >= densityMax * 4.5) solid++;
    }
    return solid >= 2;
  };
  // 细密度网格（cell=FINE）：几何真边界判定——窗口不透明面积低于 ~55% 即边界带。
  // ground 的 edges 是「轮廓附近 diffuse 随机带」（2.5D 渲染器故意用它做雾化，
  // 不能改语义），但拿来做散粒源会又密又白（轮廓光粒子混入），径向梳成平行线束；
  // 这里在渲染端自算真轮廓当源点，和 winged 的真轮廓线同质感。
  const FINE = 6;
  const fineCols = Math.ceil(SIZE / FINE);
  const fine = new Uint16Array(fineCols * fineCols);
  let finePeak = 0;
  const isBoundary = (px, py) => {
    const gx = px / FINE | 0, gy = py / FINE | 0;
    let sum = 0;
    for (let row = Math.max(0, gy - 1); row <= Math.min(fineCols - 1, gy + 1); row++) {
      for (let col = Math.max(0, gx - 1); col <= Math.min(fineCols - 1, gx + 1); col++) {
        sum += fine[row * fineCols + col];
      }
    }
    return sum < finePeak * 5.0;   // 满窗 ≈ 9×finePeak（全实心）
  };
  // 腿部补绑：cutout 采样只把「距腿段 < 半径」的像素绑到腿，腿边缘/羽化的散粒会漏掉。
  // 它们不跟随摆动就「粘」在原地、看起来像腿断裂/一截脱节。这里按最近腿段补绑
  // （阈值 0.10 归一化），真正远离腿的触角/重叠附肢（>0.10）仍保持静止——保守不动。
  const legId2 = d.legIds ? Int8Array.from(d.legIds) : null;
  const legSeg2 = d.legIds && d.legSegs ? Int8Array.from(d.legSegs) : null;
  if (legId2 && legSeg2 && d.legs && d.legs.length) {
    const R2 = 0.10 * 0.10;
    for (let i = 0; i < d.count; i++) {
      if (legId2[i] >= 0) continue;
      const px = d.positions[i * 3], py = d.positions[i * 3 + 1];
      let best = -1, bestD = R2, bestSeg = 0;
      for (let li = 0; li < d.legs.length; li++) {
        const leg = d.legs[li];
        for (let si = 0; si < 2; si++) {
          const a = si === 0 ? leg.hip : leg.knee;
          const b = si === 0 ? leg.knee : leg.foot;
          const dx = b[0] - a[0], dy = b[1] - a[1];
          const len2 = dx * dx + dy * dy || 1;
          let t = ((px - a[0]) * dx + (py - a[1]) * dy) / len2;
          t = t < 0 ? 0 : t > 1 ? 1 : t;
          const ex = px - (a[0] + dx * t), ey = py - (a[1] + dy * t);
          const dd = ex * ex + ey * ey;
          if (dd < bestD) { bestD = dd; best = li; bestSeg = si; }
        }
      }
      if (best >= 0) { legId2[i] = best; legSeg2[i] = bestSeg; }
    }
  }
  const framePts = new Float32Array(d.count * 2);
  for (let frame = 0; frame < count; frame++) {
    const core = document.createElement('canvas');
    core.width = core.height = SIZE;
    const ctx = core.getContext('2d');
    const img = ctx.createImageData(SIZE, SIZE);
    const data = img.data;
    const phase = frame * TAU / count;
    const step = Math.sin(phase);
    const fold = 0.23 + 0.18 * Math.cos(phase);
    // ground 呼吸：身体强度随相位轻微起伏，别像静态贴片
    const breath = 1 + 0.06 * Math.sin(phase);
    const edgePts = [];
    density.fill(0);
    densityMax = 0;
    fine.fill(0);
    finePeak = 0;
    for (let i = 0; i < d.count; i++) {
      const k = i * 3;
      let x = d.positions[k], y = d.positions[k + 1];
      const depth = d.positions[k + 2];
      if (winged) {
        const root = d.wingRoots[i];
        const fromRoot = x - root;
        // 铰点在身体边缘（数据驱动），单调随离铰距离增大而折叠，宽翅只后掠不卷；
        // 折叠量平滑插值到 1（smoothstep 式），避免翅根处突然拐折。
        const ramp = Math.min(1, Math.max(0, (Math.abs(fromRoot) - 0.02) / 0.38));
        const fold2 = fold * d.wings[i] * (ramp * ramp * (3 - 2 * ramp));
        x = root + fromRoot * Math.cos(fold2 * 1.1);
        y += depth * 0.12 + Math.abs(fromRoot) * Math.sin(fold2 * 1.1) * 0.22;
        // 身体待机呼吸，中间别像贴片
        const body = 1 - d.wings[i];
        y += Math.sin(phase) * 0.006 * body;
        x *= 1 + 0.012 * Math.sin(phase) * body;
      } else {
        // ground：分段刚性。腿粒子按所属腿段的关节角旋转（股节绕髋、胫节绕膝），
        // 身体粒子不动——整体平移交给 Garden2d._placeGround。
        const lid = legId2 ? legId2[i] : -1;
        const leg = lid >= 0 ? (d.legs && d.legs[lid]) : null;
        if (leg) {
          const seg = legSeg2 ? legSeg2[i] : 0;
          // 三角步态：前/中/后足按 index 交替，左右反相
          const ph = phase + (((leg.index + (leg.side === 'left' ? 0 : 1)) % 2) ? Math.PI : 0);
          // 非对称步态：摆动相（前摆抬腿）快、支撑相（后蹬）慢，二次谐波拉出顿挫
          const swing = Math.sin(ph) + 0.42 * Math.sin(ph * 2);
          const hx = leg.hip[0], hy = leg.hip[1];
          const kx0 = leg.knee[0], ky0 = leg.knee[1];
          const fx = leg.foot[0], fy = leg.foot[1];
          // 摆动只作用于「沿腿伸出、且贴着腿中心线」的粒子：腿根、以及被误绑成腿的
          // 身体边缘块都不跟转，否则会被扫出身体、拉出一道断裂。
          const fdx = fx - hx, fdy = fy - hy;
          const flen2 = fdx * fdx + fdy * fdy || 1;
          const along = clamp01(((x - hx) * fdx + (y - hy) * fdy) / flen2);
          const perp = Math.min(segDist(x, y, hx, hy, kx0, ky0), segDist(x, y, kx0, ky0, fx, fy));
          const gate = (along * along * (3 - 2 * along)) * (1 - clamp01((perp - 0.022) / 0.05));
          // 角度幅度按「缩到 180px 还看得见」定：原来的 0.075 在生态空间里太小
          const th1 = 0.10 * swing * gate;                  // 股节绕髋
          const th2 = 0.060 * Math.sin(ph + 0.55) * gate;   // 胫节绕膝
          if (seg === 0) {
            const vx = x - hx, vy = y - hy;
            const c = Math.cos(th1), s = Math.sin(th1);
            x = hx + vx * c - vy * s;
            y = hy + vx * s + vy * c;
          } else {
            // 膝关节先随股节转到新位置
            const kdx = kx0 - hx, kdy = ky0 - hy;
            const c1 = Math.cos(th1), s1 = Math.sin(th1);
            const nkx = hx + kdx * c1 - kdy * s1;
            const nky = hy + kdx * s1 + kdy * c1;
            // 胫节粒子绕新膝旋转；关节处平滑——膝盖附近的粒子只随股节转角（≈th1），
            // 越靠近足端才逐渐叠上 th2，避免股节/胫节在膝关节硬折拉出裂缝
            const vx = x - kx0, vy = y - ky0;
            const segLen = Math.hypot(fx - kx0, fy - ky0) || 1;
            const blend = clamp01(Math.hypot(vx, vy) / segLen);
            const a = th1 + th2 * (blend * blend * (3 - 2 * blend));
            const c2 = Math.cos(a), s2 = Math.sin(a);
            x = nkx + vx * c2 - vy * s2;
            y = nky + vx * s2 + vy * c2;
          }
        }
        y += depth * 0.17;
      }
      const px = center + x * radius;
      const py = center - y * radius;
      framePts[i * 2] = px;
      framePts[i * 2 + 1] = py;
      const cell = (py / CELL | 0) * gridCols + (px / CELL | 0);
      density[cell]++;
      if (density[cell] > densityMax) densityMax = density[cell];
      const fcell = (py / FINE | 0) * fineCols + (px / FINE | 0);
      fine[fcell]++;
      if (fine[fcell] > finePeak) finePeak = fine[fcell];
      // 腿粒子不参与 fringe 散粒；winged 无 legIds 不受影响
      if (winged && d.edges[i] > 0.6) {
        edgePts.push(px, py, cr[i], cg[i], cb[i]);
      }
    }

    // 第二遍：统一从 framePts 绘制 core；ground 用几何真边界（细密度窗口
    // 不透明面积 < ~55%）当散粒源，替代 ground 的 edges 雾化随机带。
    for (let i = 0; i < d.count; i++) {
      const px = framePts[i * 2], py = framePts[i * 2 + 1];
      if (!winged && !(legId2 && legId2[i] >= 0) && isBoundary(px, py)) {
        edgePts.push(px, py, cr[i], cg[i], cb[i]);
      }
      const sig = rad[i] * rad[i] * 0.8;
      const a0 = opa[i] * (winged ? 1 : breath);
      const ix0 = Math.round(px), iy0 = Math.round(py);
      for (let oy = -1; oy <= 1; oy++) {
        const yy = iy0 + oy;
        if (yy < 0 || yy >= SIZE) continue;
        for (let ox = -1; ox <= 1; ox++) {
          const xx = ix0 + ox;
          if (xx < 0 || xx >= SIZE) continue;
          const dx = xx - px, dy = yy - py;
          const a = a0 * Math.exp(-(dx * dx + dy * dy) / sig);
          if (a < 0.015) continue;
          const idx = (yy * SIZE + xx) * 4;
          const oldA = data[idx + 3] / 255;
          const newA = a + oldA * (1 - a);
          data[idx] = (cr[i] * a + data[idx] * oldA * (1 - a)) / newA;
          data[idx + 1] = (cg[i] * a + data[idx + 1] * oldA * (1 - a)) / newA;
          data[idx + 2] = (cb[i] * a + data[idx + 2] * oldA * (1 - a)) / newA;
          data[idx + 3] = newA * 255;
        }
      }
    }
    ctx.putImageData(img, 0, 0);

    // 合成帧：先叠 halo 光晕与 fringe 散粒（lighter 发光），再盖 core 主体。
    const canvas = document.createElement('canvas');
    canvas.width = canvas.height = SIZE;
    const fctx = canvas.getContext('2d');
    fctx.globalCompositeOperation = 'lighter';
    fctx.filter = 'blur(12px)';
    fctx.globalAlpha = 0.72;
    fctx.drawImage(core, 0, 0);
    fctx.filter = 'none';
    const edgeN = edgePts.length / 5;
    for (let n = 0; n < 4000 && edgeN; n++) {
      const j = ((Math.random() * edgeN) | 0) * 5;
      const ex = edgePts[j], ey = edgePts[j + 1];
      // 未绑定 ID 的细附肢（触角/大颚/粗腿残留）：径向内撞不到实心身体 → 不撒散粒
      if (!winged && !solidInward(ex, ey)) continue;
      // 径向撒粒加角度抖动：不严格沿径向平行线束，扇面更有机
      const ang = Math.atan2(ey - center, ex - center) + (Math.random() - 0.5) * 0.9;
      // 两段式：实心身体轮廓与 winged 同款大距离扩散（光雾 + 帧间闪烁）；
      // 细附肢（触角/腿）只允许贴边短绒毛，不产生横飞长刺
      const solid = winged || solidInward(ex, ey);
      const dist = (solid ? 8 : 2) + Math.pow(Math.random(), 1.6) * (solid ? 67 : 5);
      const fade = 1 - dist / 108;
      if (fade <= 0) continue;
      const er = Math.min(255, edgePts[j + 2] * 1.5) | 0;
      const eg = Math.min(255, edgePts[j + 3] * 1.5) | 0;
      const eb = Math.min(255, edgePts[j + 4] * 1.5) | 0;
      const fx = ex + Math.cos(ang) * dist;
      const fy = ey + Math.sin(ang) * dist;
      fctx.globalAlpha = (0.40 + Math.random() * 0.5) * fade;
      fctx.fillStyle = `rgb(${er},${eg},${eb})`;
      fctx.beginPath();
      fctx.arc(fx, fy, 0.9 + Math.random() * 1.4, 0, TAU);
      fctx.fill();
    }
    fctx.globalCompositeOperation = 'source-over';
    fctx.globalAlpha = 1;
    fctx.drawImage(core, 0, 0);

    frames.push(canvas);
  }
  return { frames, walking };
}

function loadImage(src) {
  return new Promise((resolve, reject) => {
    const img = new Image();
    const timer = setTimeout(() => finish(new Error(`Image timed out: ${src}`)), 8000);
    function finish(error) {
      clearTimeout(timer);
      img.onload = img.onerror = null;
      if (error) { img.src = ''; reject(error); }
      else resolve(img);
    }
    img.decoding = 'async';
    img.onload = () => finish();
    img.onerror = () => finish(new Error(`Image failed: ${src}`));
    img.src = src;
  });
}

/** 缺帧时只做轻量抠图预览，绝不在访客主线程现场烘焙几十万粒子。 */
async function previewFor(data) {
  const img = await loadImage(data.cutout);
  const { head, tail } = data.display_layout || {};
  const dx = head && tail ? (tail[0] - head[0]) * img.naturalWidth : 0;
  const dy = head && tail ? (tail[1] - head[1]) * img.naturalHeight : 0;
  const angle = Math.hypot(dx, dy) > Math.max(img.naturalWidth, img.naturalHeight) * 0.07
    ? Math.atan2(dx, dy) : 0;
  const canvas = document.createElement('canvas');
  canvas.width = canvas.height = SPRITE;
  const ctx = canvas.getContext('2d');
  const c = Math.abs(Math.cos(angle)), s = Math.abs(Math.sin(angle));
  const scale = SPRITE * 0.91 / Math.max(img.naturalWidth * c + img.naturalHeight * s,
    img.naturalWidth * s + img.naturalHeight * c);
  ctx.translate(SPRITE / 2, SPRITE / 2);
  ctx.rotate(angle);
  ctx.drawImage(img, -img.naturalWidth * scale / 2, -img.naturalHeight * scale / 2,
    img.naturalWidth * scale, img.naturalHeight * scale);
  return { frames: [canvas], walking: false };
}

/**
 * 预烘焙帧：publish 时已由 tools/bake_frames.py 用同一套 buildSprite 烤好，
 * 这里只把位图取回来，零采样、零像素累加，进页面即可播。
 * 失败由调用方决定是否回退现场烘焙。
 */
function framesFor(urls) {
  // 预烘焙帧必须带透明通道（webp/png）。早期 bake 默认输出 jpeg，没有 alpha，
  // 整帧画到画布上就是一块实心黑方块 —— 这种直接拒绝，让调用方退回现场烘焙。
  if (urls.length && urls.every((u) => /\.jpe?g(\?|$)/i.test(u))) {
    return Promise.reject(new Error('baked frames are jpeg (no alpha)'));
  }
  const key = urls.join('|');
  let p = BAKED.get(key);
  if (!p) {
    p = Promise.all(urls.map(loadImage)).then((frames) => ({ frames, walking: frames.length > 1 }));
    p.catch(() => BAKED.delete(key));
    BAKED.set(key, p);
  }
  return p;
}

export class Garden2d {
  constructor(canvas, labelLayer) {
    this.canvas = canvas;
    this.ctx = canvas.getContext('2d', { alpha: true });
    this.labels = labelLayer;
    this.items = [];         // 图谱里的标本（抠图粒子）
    this.extras = [];        // 背景装饰蝴蝶，页面注入 syncExtras
    this.current = null;
    this.ring = null;
    this.time = 0;
    this.running = false;
    this.shuttle = true;     // 树洞传送带：一只只爬出来、变小钻进洞里循环
    this.reduced = matchMedia('(prefers-reduced-motion: reduce)');

    // 2D 相机：screen = world * s + (x, y)
    this.view = { x: 0, y: 0, s: 1 };
    this.pointer = { x: -9999, y: -9999 };
    this.hover = null;
    this._extraNodes = new Map();
    this._pointers = new Map();
    this._drag = null;
    this._pinch = null;
    this._movedUntil = 0;
    this._prev = 0;

    canvas.addEventListener('pointerdown', (e) => this._down(e));
    canvas.addEventListener('pointermove', (e) => this._move(e));
    canvas.addEventListener('pointerup', (e) => this._up(e));
    canvas.addEventListener('pointercancel', (e) => this._up(e));
    canvas.addEventListener('pointerleave', (e) => this._leave(e));
    canvas.addEventListener('click', (e) => this._click(e));
    canvas.addEventListener('wheel', (e) => this._wheel(e), { passive: false });
    canvas.addEventListener('dblclick', () => this._resetView());

    this._resize();
    this._onResize = () => this._resize();
    window.addEventListener('resize', this._onResize);
    document.addEventListener('visibilitychange', () => { this._prev = 0; });
    this.reduced.addEventListener('change', () => { this._prev = 0; });
  }

  /* ------------------------------------------------------------ 坐标 */
  _point(e) {
    return stagePoint(e);
  }

  _resize() {
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const w = this.canvas.clientWidth || window.innerWidth;
    const h = this.canvas.clientHeight || window.innerHeight;
    this.w = w;
    this.h = h;
    this.dpr = dpr;
    this.canvas.width = Math.round(w * dpr);
    this.canvas.height = Math.round(h * dpr);
    // 帧比实际显示大，降采样质量决定散粒是「细腻」还是「噪点」。
    // 赋值 canvas.width 会重置 2D 状态，所以每次 resize 都要重设。
    this.ctx.imageSmoothingEnabled = true;
    this.ctx.imageSmoothingQuality = 'high';
    // 和 eco-insects 用同一套视口缩放，两层里的标本大小才对得上
    this.unit = Math.max(0.55, Math.min(w, h) / 887 * (h / w > 1.4 ? 1 : 1.5));
    this._clampView();
    this._syncView();
    this._draw();
  }

  /* ------------------------------------------------------------ 相机 */
  _clampView() {
    const v = this.view;
    v.s = clamp(v.s, MIN_ZOOM, MAX_ZOOM);
    // 画面必须始终被铺满：s>=1 时 x ∈ [w(1-s), 0]
    v.x = clamp(v.x, this.w * (1 - v.s), 0);
    v.y = clamp(v.y, this.h * (1 - v.s), 0);
    if (Math.abs(v.x) < 0.01) v.x = 0;
    if (Math.abs(v.y) < 0.01) v.y = 0;
  }

  _syncView() {
    this.onView && this.onView(this.view);
  }

  _resetView() {
    this.view.x = 0;
    this.view.y = 0;
    this.view.s = 1;
    this._syncView();
  }

  _zoomAt(factor, px, py) {
    const v = this.view;
    const s2 = clamp(v.s * factor, MIN_ZOOM, MAX_ZOOM);
    const k = s2 / v.s;
    v.s = s2;
    v.x = px - (px - v.x) * k;
    v.y = py - (py - v.y) * k;
    this._clampView();
    this._syncView();
  }

  _pinchInfo() {
    const [a, b] = [...this._pointers.values()];
    return {
      d: Math.max(1, Math.hypot(a.x - b.x, a.y - b.y)),
      cx: (a.x + b.x) / 2,
      cy: (a.y + b.y) / 2,
      s: this.view.s,
      ox: this.view.x,
      oy: this.view.y
    };
  }

  _down(e) {
    if (e.pointerType === 'mouse' && e.button !== 0) return;
    const p = this._point(e);
    // 触屏点按时不一定有 pointermove：这里先把指针位置落下来
    this.pointer.x = p.x;
    this.pointer.y = p.y;
    this._pointers.set(e.pointerId, p);
    try { this.canvas.setPointerCapture(e.pointerId); } catch (err) { /* 老浏览器 */ }

    if (this._pointers.size === 1) {
      this._drag = { x: p.x, y: p.y, ox: this.view.x, oy: this.view.y };
    } else if (this._pointers.size === 2) {
      this._drag = null;
      this._pinch = this._pinchInfo();
    }
  }

  _move(e) {
    const p = this._point(e);
    this.pointer.x = p.x;
    this.pointer.y = p.y;
    if (!this._pointers.has(e.pointerId)) return;
    this._pointers.set(e.pointerId, p);

    // 双指：以两指中点为锚缩放，同时跟着中点横移
    if (this._pointers.size >= 2 && this._pinch) {
      const now = this._pinchInfo();
      const ratio = clamp(now.d / this._pinch.d, 0.4, 4);
      const s2 = clamp(this._pinch.s * ratio, MIN_ZOOM, MAX_ZOOM);
      const k = s2 / this._pinch.s;
      this.view.s = s2;
      this.view.x = now.cx - (this._pinch.cx - this._pinch.ox) * k;
      this.view.y = now.cy - (this._pinch.cy - this._pinch.oy) * k;
      this._clampView();
      this._syncView();
      this._movedUntil = performance.now() + 200;
      return;
    }

    if (!this._drag || this.view.s <= 1.001) return;
    const dx = p.x - this._drag.x;
    const dy = p.y - this._drag.y;
    if (Math.hypot(dx, dy) > 4) {
      this._movedUntil = performance.now() + 200;
      this.canvas.style.cursor = 'grabbing';
    }
    this.view.x = this._drag.ox + dx;
    this.view.y = this._drag.oy + dy;
    this._clampView();
    this._syncView();
  }

  _up(e) {
    this._pointers.delete(e.pointerId);
    try {
      if (this.canvas.hasPointerCapture(e.pointerId)) this.canvas.releasePointerCapture(e.pointerId);
    } catch (err) { /* noop */ }

    if (this._pointers.size === 0) {
      this._drag = null;
      this._pinch = null;
      this.canvas.style.cursor = this.hover ? 'pointer' : '';
    } else if (this._pointers.size === 1) {
      const p = [...this._pointers.values()][0];
      this._pinch = null;
      this._drag = { x: p.x, y: p.y, ox: this.view.x, oy: this.view.y };
    }
  }

  _leave() {
    if (this._pointers.size) return;
    this.pointer.x = -9999;
    this.pointer.y = -9999;
  }

  _click(e) {
    // 拖 / 双指之后的那次 click 不是点选：也别让它冒泡去收档案卡
    if (performance.now() < this._movedUntil) {
      e.stopPropagation();
      return;
    }
    // 按点击位置重新拾取：触屏 tap 可能没有 pointermove，hover 会过期
    const p = this._point(e);
    const hit = this._pick(p.x, p.y);
    if (!hit) return;
    e.stopPropagation();                                 // 别让空白点击把档案卡收掉
    if (hit.isExtra) {
      this.focusExtra(hit.id);
      if (hit.data && hit.data.glb) this.onSelect && this.onSelect(hit.data);
    } else {
      this.select(hit);
    }
  }

  _wheel(e) {
    e.preventDefault();
    const p = this._point(e);
    const dy = e.deltaMode === 1 ? e.deltaY * 16 : e.deltaMode === 2 ? e.deltaY * this.h : e.deltaY;
    this._zoomAt(Math.exp(-clamp(dy, -240, 240) * 0.0022), p.x, p.y);
  }

  /* ------------------------------------------------------------ 装载 */
  /**
   * @param {Array<{id:string,name:string,species?:string,date?:string,span?:string,cutout?:string,kind?:string}>} list
   */
  async setSpecimens(list) {
    this.items.forEach((it) => { it.node && it.node.remove(); });
    this.items = [];
    this._extraNodes.forEach((node) => node.remove());
    this._extraNodes.clear();
    this.labels.innerHTML = '';
    this.ring = null;
    this.current = null;

    const usable = (list || []).filter((it) => it && (it.cutout || it.glb));
    const generation = this._loadGeneration = (this._loadGeneration || 0) + 1;
    this.items = usable.map((data, i) => this._makeItem(data,
      data.kind === 'winged' ? 'winged' : 'ground', null, i, usable.length));

    // 先处理此刻在途的标本，其他的随后在后台补齐；一只的第一帧就能让页面 ready。
    const queue = this.items.slice().sort((a, b) =>
      Number(this._onStage(b)) - Number(this._onStage(a)) || this._stageScore(a) - this._stageScore(b));
    let ready;
    const firstVisible = new Promise((resolve) => { ready = resolve; });
    const reveal = (it, sprite) => {
      if (generation !== this._loadGeneration) return;
      it.sprite = sprite;
      if (this._onStage(it)) {
        if (!this.current) {
          this.current = it;
          this._paintRing();
          this.onFocus?.(it.data);
        }
        ready();
      }
    };
    const worker = async () => {
      while (queue.length && generation === this._loadGeneration) {
        const it = queue.shift();
        const data = it.data;
        const baked = Array.isArray(data.frames) && data.frames.length
          && !data.frames.some((url) => /\.jpe?g(\?|$)/i.test(url)) ? data.frames : null;
        if (baked) {
          try {
            const first = await loadImage(baked[0]);
            reveal(it, { frames: [first], walking: false });
            // 第一帧先显示；后续任何帧失败仍保留它，不把整只虫子清空。
            reveal(it, await framesFor(baked));
          } catch (error) {
            console.warn('[garden] baked frames unavailable:', data.name, error);
          }
        }
        if (!it.sprite && data.cutout) {
          try { reveal(it, await previewFor(data)); }
          catch (error) { console.warn('[garden] preview unavailable:', data.name, error); }
        }
      }
    };
    this.loading = Promise.all(Array.from({ length: Math.min(3, queue.length) }, worker));
    // 失败或空清单也能结束 ready；不会让外层 iframe 永远卡在等待画面。
    this.loading.then(ready, ready);
    await firstVisible;
  }

  _makeItem(data, kind, sprite, i, total) {
    const item = {
      data, kind, sprite,
      node: this._makeTag(data),
      px: 0, py: 0, p: 0, visible: false, k: 1, size: 0,
      face: 1, squashX: 1, squashY: 1
    };

    if (kind === 'winged') {
      // 低空起步、一路升高飞远；多只错相，永不断档
      const seedN = hash(i + 11);
      const steps = 10;
      const duration = 26 + seedN * 10;
      const r = (n) => hash(i * 137 + n * 17 + 123);
      const side = r(3) > 0.5 ? 1 : -1;
      const center = 0.34 + r(4) * 0.32;
      const path = [
        [center, 0.91], [center + side * 0.13, 0.80], [center - side * 0.12, 0.72],
        [center + side * 0.16, 0.76], [center - side * 0.10, 0.64]
      ];
      for (let j = 5; j < steps; j++) {
        const q = (j - 4) / 5;
        path.push([
          0.5 + Math.sin(q * TAU * (0.65 + r(6) * 0.6) + r(7) * TAU) * (0.20 - q * 0.11) + (r(20 + j) - 0.5) * 0.08,
          0.64 - q * 0.41
        ]);
      }
      for (const pt of path) pt[0] = clamp(pt[0], 0.22, 0.78);

      const times = [0];
      let sum = 0;
      for (let j = 1; j < steps; j++) { sum += 0.85 + r(110 + j) * 0.65; times.push(sum); }

      Object.assign(item, {
        path,
        knots: times.map((t) => t / sum),
        start: -seedN * duration,          // 错相：进来时已经在半路
        duration,
        phase: r(133) * TAU,
        base: 0.55 + r(7) * 0.25,
        flapRate: 6.4 + r(9) * 3.4,
        freeze: 0.24 + hash(i + 31) * 0.34  // 降低动效时停在这一刻
      });
    } else {
      // 横向来回，两端自然减速（看着像爬两下停一停）
      const band = CRAWL_BAND[0] + hash(i + 5) * (CRAWL_BAND[1] - CRAWL_BAND[0]);
      Object.assign(item, {
        cy: band,
        cx: 0.32 + hash(i + 3) * 0.36,
        range: 0.10 + hash(i + 9) * 0.12,
        speed: 0.15 + hash(i + 13) * 0.09,
        phase: hash(i + 17) * TAU,
        base: 0.5 + hash(i + 21) * 0.3,
        t0: hash(i + 41) * 10
      });
    }

    // 树洞传送带：每只错开出发，period 保证同屏不超过 maxOnScreen 只。
    // 负的 delay 让首屏第一只已经露头，不会一进来空等。
    const count = Math.max(1, total);
    const onScreen = Math.min(SHUTTLE.maxOnScreen, count);
    const cycle = SHUTTLE.duration + SHUTTLE.gap;
    Object.assign(item, {
      shuttle: {
        delay: i * cycle / onScreen - 1.5,
        period: cycle * count / onScreen,
        duration: SHUTTLE.duration,
        route: null,       // 每轮生成独立路线，窗口缩放不重新随机
        lap: null,
        phase: hash(i + 97) * TAU,
        at: SHUTTLE.duration * (0.22 + hash(i + 101) * 0.5),
        rate: 0.9 + hash(i + 113) * 0.5
      }
    });
    return item;
  }

  _makeTag(data) {
    const d = data || {};
    const el = document.createElement('div');
    el.className = 'specimen-tag';
    const name = document.createElement('b');
    const species = d.species || '';
    // 命名就用清单里的名字（天牛 · 001 这种「品种 · 序号」），别改回物种名
    const title = (d.name || '').trim() || species || 'Untitled';
    const sp = species && species !== title && !title.startsWith(species) ? `（${species}）` : '';
    name.textContent = `${title}${sp}`;
    el.append(name);
    // 日期字段正式清单叫 date，回放数据叫 captured_at，两个都认；有钟点就一并带上
    const day = d.date || d.captured_at || '';
    if (day) {
      const when = document.createElement('span');
      when.textContent = `Encountered: ${fmtWhen(day)}`;
      el.append(when);
    }
    // 尺寸字段同理：span/len 之外，回放数据叫 wingspan / bodyLength。
    // 多个值里优先取带 cm 的那个，别让排在前面的 "0.99 u" 把厘米挡住
    const sizes = [d.span, d.len, d.wingspan, d.bodyLength].map((v) => String(v || '').trim());
    const raw = sizes.find((v) => /\d\s*cm/.test(v)) || sizes.find(Boolean) || '';
    const cm = /\d\s*cm/.test(raw) ? raw : raw.endsWith('u') ? '' : raw;
    if (cm) {
      const size = document.createElement('span');
      size.textContent = `Body length: ${fmtSize(cm)}`;
      el.append(size);
    }
    this.labels.appendChild(el);
    return el;
  }

  /* ------------------------------------------------------------ 选中 */
  _ensureRing() {
    if (this.ring && this.ring.isConnected) return this.ring;
    const ring = document.createElement('div');
    ring.className = 'select-ring';
    this.labels.appendChild(ring);
    this.ring = ring;
    return ring;
  }

  _paintRing() {
    const ring = this._ensureRing();
    const it = this.current;
    const on = !!(it && it.visible);
    ring.classList.toggle('on', on);
    if (!on) return;
    // 位置走 CSS 变量进 transform，别碰 left/top：每帧改 left/top 会反复触发布局
    ring.style.setProperty('--ring-x', `${it.px}px`);
    ring.style.setProperty('--ring-y', `${it.py}px`);
    ring.style.setProperty('--ring-scale', String(it.k));
    if (it.node) {
      // 抬升量 = 环半径（环直径 66px，跟着 k 缩放）+ 箭头那点余量。
      // 这样铭牌底边的箭头尖正好压在环的上沿，指着环里的动物。
      const lift = Math.round(33 * (it.k || 1) + 6);
      it.node.style.setProperty('--tag-lift', `${lift}px`);
    }
  }

  select(item) {
    this.current = item || null;
    this._paintRing();
    if (this.current) this.onSelect && this.onSelect(this.current.data);
  }

  highlight(data) {
    if (!data) return false;
    const node = this.items.find((it) => it.data && it.data.id === data.id)
      || this.extras.find((it) => it.id === data.id || (it.data && it.data.id === data.id));
    if (!node) return false;
    // 还在画面外排队的那只：用户点了就让它插队，立刻从底部露头
    if (this.shuttle && node.shuttle && !this._onStage(node)) {
      node.shuttle.delay = this.time - 1.2;
    }
    this.current = node;
    this._paintRing();
    this.onFocus && this.onFocus(node.data);
    return true;
  }

  _focusList() { return this.items.concat(this.extras); }

  _currentIndex(list) {
    let at = this.current ? list.indexOf(this.current) : -1;
    if (at < 0 && this.current && this.current.id) {
      at = list.findIndex((t) => t.id === this.current.id);
    }
    return at;
  }

  /** 这只此刻是否在画面上（传送带模式下大部分时间在画面外排队） */
  _onStage(it) {
    if (!this.shuttle || !it || !it.shuttle) return true;
    return this._localOf(it) < it.shuttle.duration;
  }

  /** 这一轮已经走了多久（秒）；不在本轮时也返回一个大于 duration 的值 */
  _localOf(it) {
    let local = (this.time - it.shuttle.delay) % it.shuttle.period;
    if (local < 0) local += it.shuttle.period;
    return local;
  }

  /** 离「路程一半」有多远：越小越显眼，默认点亮时用它挑 */
  _stageScore(it) {
    if (!this.shuttle || !it || !it.shuttle) return 0.5;
    const v = this._localOf(it) / it.shuttle.duration;
    return v > 1 ? 1 : Math.abs(v - 0.5);
  }

  cycle(step = 1) {
    const all = this._focusList();
    if (!all.length) return;
    // 传送带下只在场的之间切：否则环和铭牌会停到画面外的一只身上
    const here = this.shuttle ? all.filter((it) => it.visible) : [];
    const list = here.length ? here : all;
    const n = list.length;
    const at = this._currentIndex(list);
    this.current = list[at < 0 ? (step < 0 ? n - 1 : 0) : (at + step + n) % n];
    this._paintRing();
    this.onFocus && this.onFocus(this.current.data);
  }

  focusExtra(id) {
    const t = this.extras.find((e) => e.id === id);
    if (!t) return false;
    this.current = t;
    this._paintRing();
    this.onFocus && this.onFocus(t.data);
    return true;
  }

  clear() {
    this.current = null;
    if (this.ring) this.ring.classList.remove('on');
  }

  /* ------------------------------------------------------------ 循环 */
  start() {
    if (this.running) return;
    this.running = true;
    this._prev = 0;
    this._loop();
  }

  stop() {
    this.running = false;
    cancelAnimationFrame(this._raf);
  }

  _loop = () => {
    if (!this.running) return;
    this._raf = requestAnimationFrame(this._loop);
    const now = performance.now();
    const dt = this._prev ? Math.min(0.05, (now - this._prev) / 1000) : 0;
    this._prev = now;
    // 降低动效 / 页面隐藏时时间不走，标本停在原地，但拾取与铭牌照常
    if (!document.hidden && !this.reduced.matches) this.time += dt;
    this._draw();
  };

  _syncExtras() {
    const list = this.syncExtras ? (this.syncExtras() || []) : [];
    const visible = new Map();
    for (const t of list) {
      visible.set(t.id, t);
      let node = this._extraNodes.get(t.id);
      if (!node) {
        node = this._makeTag(t.data);
        this._extraNodes.set(t.id, node);
      }
      t.node = node;
      t.isExtra = true;
    }
    for (const [id, node] of [...this._extraNodes]) {
      if (!visible.has(id)) { node.remove(); this._extraNodes.delete(id); }
    }
    this.extras = Array.from(this._extraNodes.keys(), id => visible.get(id));
    // 选中的那只飞走了就换成新一帧的同 id 对象，环别停在空气上
    if (this.current && this.current.isExtra) {
      const next = list.find((t) => t.id === this.current.id);
      this.current = next || this.items[0] || list[0] || null;
      if (!next) this.onFocus?.(this.current?.data || null);
    }
  }

  /* ------------------------------------------------------------ 位置 */
  /** 会飞：Hermite 取样 + 透视；降低动效时停在各自的 freeze 处 */
  _placeWinged(it) {
    const frozen = this.reduced.matches;
    const t = frozen ? it.start + it.duration * it.freeze : this.time;
    const p = ((t - it.start) / it.duration) % 1;
    const pp = p < 0 ? p + 1 : p;

    const knots = it.knots;
    let seg = 0;
    while (seg < knots.length - 2 && pp > knots[seg + 1]) seg++;
    const u = clamp01((pp - knots[seg]) / Math.max(1e-6, knots[seg + 1] - knots[seg]));

    const path = it.path;
    const a = path[Math.max(0, seg - 1)];
    const b = path[seg];
    const c = path[seg + 1];
    const d = path[Math.min(path.length - 1, seg + 2)];
    const span = knots[seg + 1] - knots[seg];
    const at = [0, 1].map((k) => {
      const m0 = (c[k] - a[k]) / (knots[seg + 1] - knots[Math.max(0, seg - 1)]) * span;
      const m1 = (d[k] - b[k]) / (knots[Math.min(path.length - 1, seg + 2)] - knots[seg]) * span;
      return (2 * u * u * u - 3 * u * u + 1) * b[k] + (u * u * u - 2 * u * u + u) * m0
        + (-2 * u * u * u + 3 * u * u) * c[k] + (u * u * u - u * u) * m1;
    });

    const env = Math.sin(pp * Math.PI);
    const nx = at[0] + (frozen ? 0 : Math.sin(pp * TAU * 3.7 + it.phase) * 0.014 * env);
    const x = nx * this.w;
    const y = at[1] * this.h + (frozen ? 0 : Math.sin(this.time * 1.5 + it.phase) * 3 * this.unit);

    const altitude = clamp01((0.80 - at[1]) / 0.57);
    const perspective = 1 / (1 + altitude * 7.8);
    // 与 eco-insects 的照片标本同量级：近处铺得开，飞远收成一点光
    const size = SPRITE * 0.78 * this.unit * perspective * (it.base / 0.6);
    const alpha = frozen ? 1 : smooth(0, 0.03, pp) * (1 - smooth(0.92, 1, pp));

    return {
      x, y, size, alpha,
      p: frozen ? 1 : pp,
      roll: frozen ? 0 : Math.sin(this.time * 1.05 + it.phase) * 0.07,
      phase: frozen ? 0 : (this.time * it.flapRate + it.phase) / TAU,
      on: alpha > 0.05 && x > -size && x < this.w + size
    };
  }

  /** 低处沿短椭圆爬行，虫体朝向轨迹切线，步频随移动距离走。 */
  _placeGround(it) {
    const frozen = this.reduced.matches;
    const t = frozen ? it.t0 : this.time;
    const angle = t * it.speed + it.phase;
    const range = it.range * this.w;
    const depth = smooth(CRAWL_BAND[0], CRAWL_BAND[1], it.cy);
    const near = 0.55 + depth * 0.9;
    const size = SPRITE * 0.56 * this.unit * near * (it.base / 0.65);
    const arc = Math.min(size * 0.23, this.h * 0.049);
    const x = it.cx * this.w + Math.sin(angle) * range;
    const y = it.cy * this.h + Math.cos(angle) * arc;
    const roll = Math.atan2(Math.cos(angle) * range, Math.sin(angle) * arc);
    if (!frozen && it.walkPoint) {
      it.walkDistance = (it.walkDistance || 0) + Math.hypot(x - it.walkPoint[0], y - it.walkPoint[1]);
    }
    it.walkPoint = [x, y];
    return {
      x, y, size, alpha: 1, p: 1, roll,
      // 步频：距离驱动会随移动速度掉到 2~3 帧/秒（看着像静止），
      // 分母收紧后最慢也在 5 帧/秒，接近预览页 120ms 一帧的观感
      phase: frozen ? 0 : (it.walkDistance || 0) / (size * 0.105),
      shadow: 0.16 + depth * 0.10,
      on: true
    };
  }

  /** 一袋八个底边区间打乱使用：随机出场，又不会连续都挤在中间。 */
  _nextEntryX() {
    if (!this._entrySlots?.length) {
      this._entrySlots = Array.from({ length: 8 }, (_, i) => i);
      for (let i = 7; i > 0; i--) {
        const j = Math.floor(Math.random() * (i + 1));
        [this._entrySlots[i], this._entrySlots[j]] = [this._entrySlots[j], this._entrySlots[i]];
      }
    }
    return 0.08 + (this._entrySlots.pop() + 0.15 + Math.random() * 0.70) / 8 * 0.84;
  }

  _newShuttleRoute() {
    let x = this._nextEntryX(), y = 0.82 + Math.random() * 0.12;
    const route = [{ x, y: 1.04 }];
    x = clamp(x + (Math.random() - 0.5) * 0.10, 0.10, 0.90);
    route.push({ x, y });
    const bands = 3 + Math.floor(Math.random() * 2);
    const endY = 0.25 + Math.random() * 0.09;
    const drops = Array.from({ length: bands }, () => 0.65 + Math.random() * 0.70);
    const dropScale = (y - endY) / drops.reduce((sum, value) => sum + value, 0);
    let side = x < 0.3 ? 1 : x > 0.7 ? -1 : Math.random() < 0.5 ? -1 : 1;
    for (let i = 0; i < bands; i++) {
      // 横向一段时只略微向上，接着再向上走；直到最后才收向树洞。
      if (x < 0.25) side = 1;
      if (x > 0.75) side = -1;
      x = clamp(x + side * (0.20 + Math.random() * 0.15), 0.10, 0.90);
      route.push({ x, y: y - 0.015 - Math.random() * 0.03 });
      x = clamp(x + (Math.random() - 0.5) * 0.14, 0.10, 0.90);
      y -= drops[i] * dropScale;
      route.push({ x, y });
      side *= -1;
    }
    route.push({ x: HOLE.x + (Math.random() - 0.5) * 0.16, y: 0.17 + Math.random() * 0.05 }, { ...HOLE });
    return route;
  }

  /** Catmull–Rom 让横走、上行之间圆滑拐弯，头沿曲线切线走。 */
  _routePoint(route, progress) {
    const at = clamp01(progress) * (route.length - 1);
    const segment = Math.min(route.length - 2, Math.floor(at));
    const t = at - segment, t2 = t * t, t3 = t2 * t;
    const a = route[Math.max(0, segment - 1)], b = route[segment];
    const c = route[segment + 1], d = route[Math.min(route.length - 1, segment + 2)];
    const result = {};
    for (const axis of ['x', 'y']) {
      const m1 = (c[axis] - a[axis]) * 0.5, m2 = (d[axis] - b[axis]) * 0.5;
      result[axis] = (2 * t3 - 3 * t2 + 1) * b[axis] + (t3 - 2 * t2 + t) * m1
        + (-2 * t3 + 3 * t2) * c[axis] + (t3 - t2) * m2;
      result['d' + axis] = (6 * t2 - 6 * t) * b[axis] + (3 * t2 - 4 * t + 1) * m1
        + (-6 * t2 + 6 * t) * c[axis] + (3 * t2 - 2 * t) * m2;
    }
    return result;
  }

  _measureRoute(s) {
    const samples = (s.route.length - 1) * 40;
    s.arc = [{ u: 0, length: 0 }];
    let previous = this._routePoint(s.route, 0), length = 0;
    for (let i = 1; i <= samples; i++) {
      const point = this._routePoint(s.route, i / samples);
      length += Math.hypot((point.x - previous.x) * this.w, (point.y - previous.y) * this.h);
      s.arc.push({ u: i / samples, length });
      previous = point;
    }
    s.arcSize = `${this.w}:${this.h}`;
  }

  _routeAtDistance(s, progress) {
    if (!s.arc || s.arcSize !== `${this.w}:${this.h}`) this._measureRoute(s);
    const target = progress * s.arc[s.arc.length - 1].length;
    let lo = 0, hi = s.arc.length - 1;
    while (hi - lo > 1) {
      const mid = (lo + hi) >> 1;
      if (s.arc[mid].length < target) lo = mid;
      else hi = mid;
    }
    const a = s.arc[lo], b = s.arc[hi];
    const t = (target - a.length) / (b.length - a.length || 1);
    return this._routePoint(s.route, a.u + (b.u - a.u) * t);
  }

  /** 树洞传送带：从下沿爬到顶部树洞，越往上越小越淡；钻进洞口后隐藏等下一轮。 */
  _placeShuttle(it) {
    const s = it.shuttle;
    const frozen = this.reduced.matches;
    const t = frozen ? s.at : this.time;
    let local = (t - s.delay) % s.period;
    if (local < 0) local += s.period;
    // 不在这一轮里：整只都不画（省掉一次 drawImage）
    if (local >= s.duration) {
      return { x: 0, y: 0, size: 0, alpha: 0, p: 0, roll: 0, phase: 0, on: false };
    }

    const v = clamp01(local / s.duration);
    const lap = Math.floor((t - s.delay) / s.period);
    if (!s.route || s.lap !== lap) {
      s.lap = lap;
      s.route = this._newShuttleRoute();
      s.arc = null;
    }
    const point = this._routeAtDistance(s, v);
    const x = point.x * this.w, y = point.y * this.h;
    const dx = point.dx * this.w, dy = point.dy * this.h;
    const rise = clamp01((1.04 - point.y) / (1.04 - HOLE.y));

    // 近大远小：底边最大，到洞口只剩一点光
    const near = 1 - 0.80 * smooth(0, 1, rise);
    const size = SPRITE * 0.59 * this.unit * near * (it.base / 0.7);
    // 露头淡入、钻进洞口前淡出，不要在洞口硬切
    const alpha = (frozen ? 1 : smooth(0, 0.07, v)) * (1 - smooth(0.84, 1, v));

    return {
      x, y, size, alpha, p: v,
      roll: Math.atan2(dx, -dy),
      // 爬行步频随进程稳定推进；会飞的继续按扇翅频率走
      phase: frozen ? 0
        : it.kind === 'ground' ? local * 0.24 * s.rate : (t * it.flapRate + it.phase) / TAU,
      on: alpha > 0.04
    };
  }

  /** 指针落在哪一只上：标本与背景蝴蝶共用一套屏幕坐标 */
  _pick(x, y) {
    let best = null;
    let bestD = Infinity;
    const consider = (obj) => {
      if (!obj.visible) return;
      const d = Math.hypot(obj.px - x, obj.py - y);
      const r = obj.isExtra ? Math.max(26, obj.r || 0) : Math.max(26, obj.size * 0.52);
      if (d < r && d < bestD) { bestD = d; best = obj; }
    };
    this.items.forEach(consider);
    this.extras.forEach(consider);
    return best;
  }

  /* ------------------------------------------------------------ 绘制 */
  _draw() {
    const ctx = this.ctx;
    const { dpr } = this;
    ctx.setTransform(1, 0, 0, 1, 0, 0);
    ctx.clearRect(0, 0, this.canvas.width, this.canvas.height);
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

    const v = this.view;
    ctx.translate(v.x, v.y);
    ctx.scale(v.s, v.s);

    this._syncExtras();

    // 爬行的先画（在下面/更远），会飞的压在上面
    const order = this.items.slice().sort((a, b) => (a.kind === 'ground' ? -1 : 1) - (b.kind === 'ground' ? -1 : 1));
    for (const it of order) {
      const pos = this.shuttle ? this._placeShuttle(it)
        : it.kind === 'ground' ? this._placeGround(it) : this._placeWinged(it);
      it.px = pos.x * v.s + v.x;
      it.py = pos.y * v.s + v.y;
      it.size = pos.size * v.s;
      it.p = pos.p;
      // 尚未加载的抠图不抢焦点；只有无抠图的历史档案继续使用小光点占位。
      it.visible = pos.on && (!!it.sprite || !it.data.cutout);
      it.k = clamp(0.55, 1.85, it.size / 66);
      if (it.visible) {
        if (it.kind === 'ground') this._paintGround(it, pos);
        else this._paintWinged(it, pos);
      }
    }

    this.hover = this._pick(this.pointer.x, this.pointer.y);
    if (!this._pointers.size) {
      this.canvas.style.cursor = this.hover ? 'pointer' : v.s > 1.001 ? 'grab' : '';
    }

    this._retarget();
    this._paintTags();
    this._paintRing();
  }

  _paintWinged(it, pos) {
    this._paintSpecimen(it, pos);
  }

  _paintGround(it, pos) {
    if (!it.sprite) { this._paintArchiveMarker(pos); return; }
    // 传送带上是往树皮上爬，没有地面可投影：直接画本体，免得黑圈一路跟着上升
    if (this.shuttle) { this._paintSpecimen(it, pos); return; }
    const ctx = this.ctx;
    const w = Math.max(6, pos.size);
    ctx.save();
    ctx.translate(pos.x, pos.y + w * 0.08);
    ctx.rotate(pos.roll);
    ctx.globalAlpha = pos.shadow;
    ctx.fillStyle = '#020806';
    ctx.beginPath();
    ctx.ellipse(0, 0, w * 0.20, w * 0.27, 0, 0, TAU);
    ctx.fill();
    ctx.restore();
    this._paintSpecimen(it, pos);
  }

  _paintSpecimen(it, pos) {
    if (!it.sprite) { this._paintArchiveMarker(pos); return; }
    const { frames } = it.sprite;
    const frame = Math.floor((pos.phase % 1) * frames.length);
    const ctx = this.ctx;
    const w = Math.max(6, pos.size);
    ctx.save();
    ctx.translate(pos.x, pos.y);
    ctx.rotate(pos.roll);
    ctx.globalAlpha = pos.alpha;
    ctx.drawImage(frames[frame], -w / 2, -w / 2, w, w);
    ctx.restore();
  }

  _paintArchiveMarker(pos) {
    const ctx = this.ctx;
    ctx.save();
    ctx.globalAlpha = pos.alpha;
    ctx.fillStyle = '#a9bbb0';
    ctx.beginPath();
    ctx.arc(pos.x, pos.y, 4, 0, TAU);
    ctx.fill();
    ctx.restore();
  }

  /** 焦点只跟在场的那只走：爬远消失时自动交给画面里另一只，都空了就先收起来。
      不进 onFocus(null)，免得用户正开着的档案卡被莫名其妙关掉。 */
  _retarget() {
    if (!this.shuttle) return;
    if (this.current && this.current.visible) return;
    const next = this.items.filter((it) => it.visible)
      .reduce((best, it) => (best === null || this._stageScore(it) < this._stageScore(best) ? it : best), null);
    if (next) {
      this.current = next;
      this._paintRing();
      this.onFocus && this.onFocus(next.data);
    } else if (this.current) {
      this.current = null;
      this.ring && this.ring.classList.remove('on');
    }
  }

  /** 铭牌：只有当前选中的那只挂 */
  _positionTag(it) {
    let x = it.px, y = it.py;
    if (this.w < 900 || this.h >= this.w) {
      const key = `${this.w}:${this.h}:${it.node.textContent}`;
      if (it._tagMetrics?.key !== key) {
        it._tagMetrics = { key, w: it.node.offsetWidth, h: it.node.offsetHeight };
      }
      const { w, h } = it._tagMetrics;
      x = clamp(x, w / 2 + 12, this.w - w / 2 - 12);
      y = Math.max(y, h + Math.round(33 * (it.k || 1) + 6) + 12);
    }
    it.node.style.setProperty('--tag-x', `${x}px`);
    it.node.style.setProperty('--tag-y', `${y}px`);
    it.node.style.setProperty('--tag-arrow-offset', `${it.px - x}px`);
  }

  _paintTags() {
    this.items.forEach((it) => {
      const cur = this.current === it;
      it.node.classList.toggle('on', cur && it.visible);
      it.node.classList.toggle('cur', cur);
      if (cur && it.visible) {
        this._positionTag(it);
      }
    });
    this.extras.forEach((t) => {
      const cur = this.current === t;
      t.node.classList.toggle('on', cur && t.visible);
      t.node.classList.toggle('cur', cur);
      if (cur) {
        this._positionTag(t);
      }
    });
  }
}
