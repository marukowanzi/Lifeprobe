/**
 * 02-ecology 的"颗粒标本飞行"系统 · 花园装饰层
 * ---------------------------------------------------------------
 * 移植自 assets/final/02-ecology.html 第二段脚本：照片采样出颗粒标本剪影
 * （左翅/右翅/身体三块 1024 点阵），沿 Hermite 路径放飞，
 * 透视 distance=1+alt*7.8、perspective=1/distance，远处缩小变暗化作光球，
 * 尘埃尾迹、按距离排序绘制。标本底图在 assets/media/eco-insects/。
 *
 * 08 花园里的标本本身已经改由 garden-2d.js 用「抠图 → 2.5D 粒子」绘制，
 * 这一层只负责几只样例蝴蝶的环境氛围（useSamples(3)），
 * 不读清单、不换点云；相机由 Garden2d 通过 setView() 同步过来。
 */

const TAU = Math.PI * 2;
// 飞行层的标本没有档案馆记录，铭牌上的日期取当天
const TODAY = new Date().toISOString().slice(0, 10);

const IMAGES = {
  'specimen': './assets/media/eco-insects/specimen.png',
  'sample-648': './assets/media/eco-insects/sample-648.jpg',
  'sample-649': './assets/media/eco-insects/sample-649.jpg',
  'sample-647': './assets/media/eco-insects/sample-647.jpg',
  'sample-646': './assets/media/eco-insects/sample-646.jpg',
  'sample-651': './assets/media/eco-insects/sample-651.png',
  'sample-650': './assets/media/eco-insects/sample-650.jpg',
  'sample-652': './assets/media/eco-insects/sample-652.jpg'
};

/* 8 种标本：轮廓 Path2D、翅脉线、排除了身体的掩膜，全部照搬原版 */
const KINDS = [
  { name: 'Actias · long tails', image: 'specimen', color: [169, 226, 150], size: 325, rate: 1.8, wingspan: '7.5–10.5 cm', pivot: [469, 351], angle: -.5, luna: true },
  { name: 'Cream & vermilion', image: 'sample-648', color: [239, 171, 111], size: 290, rate: 2.5, wingspan: '8–12 cm', pivot: [613, 345], angle: 0, bodyWidth: 64,
    outline: 'M580 226 L648 226 L678 305 Q861 359 982 469 Q1020 517 998 549 Q953 590 819 599 Q799 638 734 652 L668 652 Q665 709 616 734 L585 722 L559 680 L558 650 Q479 661 434 623 Q329 624 267 559 Q247 526 271 474 Q328 406 527 317 Z',
    lines: [[582, 221, 406, 102], [644, 215, 775, 59], [538, 301, 458, 187], [535, 305, 393, 281], [665, 274, 735, 216]] },
  { name: 'Jade fan', image: 'sample-649', color: [155, 218, 189], size: 340, rate: 1.9, wingspan: '9–13 cm', pivot: [513, 709], angle: 0, bodyWidth: 22,
    outline: 'M491 672 L535 671 Q731 676 819 724 L841 753 L817 789 L787 815 L742 845 L706 868 L671 916 L632 956 L587 976 L397 972 L373 958 L345 917 L326 880 L286 861 L263 833 L229 807 L194 770 L178 742 L184 718 Q267 686 491 672 Z',
    lines: [[489, 675, 429, 642], [524, 673, 566, 651]] },
  { name: 'Rose patterned wings', image: 'sample-647', color: [228, 167, 150], size: 325, rate: 2.1, wingspan: '7–9 cm', pivot: [635, 478], angle: 0, bodyWidth: 36,
    outline: 'M596 446 Q520 359 459 312 Q369 241 292 236 Q257 230 251 273 Q244 339 295 399 Q341 442 511 474 Q375 454 293 487 Q264 504 277 540 Q304 613 368 654 Q448 693 531 620 L598 551 L609 665 L625 710 L645 699 L659 554 Q749 655 815 669 Q914 658 967 597 Q1005 549 1015 500 Q1014 466 944 459 L758 475 Q932 433 1007 363 Q1043 311 1034 274 Q1023 231 994 237 Q900 238 807 312 L676 443 Z',
    lines: [[610, 438, 609, 337], [672, 438, 728, 320], [659, 407, 674, 296]], exclude: 'M611 180 L641 180 L656 449 L637 449 Z' },
  { name: 'Pearl & coral bands', image: 'sample-646', color: [219, 210, 220], size: 335, rate: 2.3, wingspan: '8–11 cm', pivot: [495, 338], angle: 0, bodyWidth: 34,
    outline: 'M466 264 Q494 249 522 269 L544 309 Q725 210 826 199 Q886 193 901 218 Q914 267 858 320 L802 368 Q854 390 827 432 Q763 518 654 551 Q584 565 542 447 L530 518 L515 538 L489 537 L465 496 L451 417 Q419 540 354 551 Q249 545 187 460 Q156 411 173 376 L197 347 Q126 302 105 253 Q96 205 138 199 Q239 191 454 309 Z',
    lines: [[475, 268, 378, 75], [516, 264, 618, 78]], dark: true },
  { name: 'Angular earth wings', image: 'sample-651', color: [192, 163, 129], size: 330, rate: 2.0, wingspan: '9–12 cm', pivot: [483, 274], angle: .42, bodyWidth: 37,
    outline: 'M441 228 L469 215 L517 230 Q631 131 740 26 L775 9 L799 16 L779 57 L773 114 L750 207 L664 232 L566 252 Q694 257 745 302 L739 331 L769 371 Q719 416 627 455 L633 515 L617 522 L597 489 Q535 540 445 568 Q413 546 395 495 L395 426 L419 353 L323 433 L296 482 Q201 476 115 427 L112 412 L145 380 Q282 316 435 277 Z',
    lines: [[445, 247, 359, 210], [492, 222, 528, 128], [410, 273, 578, 158]] },
  { name: 'Windowed brown wings', image: 'sample-650', color: [207, 192, 162], size: 340, rate: 2.7, wingspan: '10–14 cm', pivot: [604, 405], angle: 0, bodyWidth: 43,
    outline: 'M583 303 L599 270 L616 301 L634 359 Q892 223 985 212 Q1056 203 1091 226 L1084 277 L1056 331 L999 400 Q1000 473 949 523 Q871 584 759 602 L649 522 L635 679 L611 755 L588 726 L570 655 L565 525 Q431 612 335 590 Q241 559 216 508 L190 415 Q137 368 115 279 L113 231 Q137 209 174 215 Q300 218 565 361 Z' },
  { name: 'Mottled dark wings', image: 'sample-652', color: [163, 168, 180], size: 300, rate: 3.2, wingspan: '12–16 cm', pivot: [653, 810], angle: -.22, bodyWidth: 83,
    outline: 'M632 628 Q677 600 722 618 Q763 632 785 678 L797 734 Q845 890 916 1042 Q984 1184 985 1360 L974 1400 Q842 1375 732 1287 L633 1180 Q607 1215 570 1206 L537 1171 L530 1068 Q354 1155 191 1145 Q105 1141 64 1117 Q49 1098 66 1047 Q110 937 249 830 Q403 727 627 656 Z',
    lines: [[647, 653, 584, 580], [726, 671, 768, 623]] }
];

const smooth = (a, b, v) => { const t = Math.max(0, Math.min(1, (v - a) / (b - a))); return t * t * (3 - 2 * t); };
const makeCanvas = (size = 320) => { const c = document.createElement('canvas'); c.width = size; c.height = size; return c; };
const hash = (n) => { const v = Math.sin(n * 127.1 + 31.7) * 43758.5453; return v - Math.floor(v); };

export class EcologyInsects {
  constructor(canvas) {
    this.canvas = canvas;
    this.ctx = canvas.getContext('2d');
    this.flights = [];
    this.now = 0;
    this._previous = 0;
    this.limit = 0;                      // 同时在场数量：装饰层默认 3 只样例
    this.sampleKinds = 3;                // 只采样/放飞前三种，省掉用不上的开销
    this.nextKind = 0;
    this.serial = 0;
    this.dustCount = 0;
    this.specimenParticles = 0;
    this.ready = false;
    this._raf = 0;
    this.unit = 1;                       // 视口相对原设计稿(887x1774)的缩放
    // 每种标本一个固定种子，采样结果和原版一致
    this._seed = 813;
    this._rand = () => { this._seed = (this._seed * 1664525 + 1013904223) >>> 0; return this._seed / 4294967296; };
    this._reduced = matchMedia('(prefers-reduced-motion: reduce)');
    this.paused = this._reduced.matches;
    this._onResize = () => this._resize();
    this._onVisibility = () => { this._previous = 0; };
    this._reduced.addEventListener('change', (e) => {
      this.paused = e.matches;
      this._previous = 0;
      if (this.paused) { this._clear(); this._draw(); }
    });
    this.canvas.style.opacity = '0';
    addEventListener('resize', this._onResize);
    document.addEventListener('visibilitychange', this._onVisibility);
    // 花园相机（Garden2d 注入）：装饰蝴蝶与标本层一起缩放/平移
    this.view = { x: 0, y: 0, s: 1 };
    this._readyPromise = new Promise((resolve) => { this._resolveReady = resolve; });
    this._loadImages().then(() => this._build()).catch((e) => {
      console.warn('[eco-insects] 标本采样失败，飞行层停用：', e);
      this._resolveReady();
    });
  }

  async _loadImages() {
    // 只解码前 sampleKinds 种用得到的底图，其余留空
    const need = new Set(KINDS.slice(0, this.sampleKinds).map((k) => k.image));
    this.images = {};
    for (const [id, url] of Object.entries(IMAGES)) {
      if (!need.has(id)) continue;
      const img = new Image();
      img.decoding = 'async';
      img.src = url;
      await img.decode();
      this.images[id] = img;
    }
  }

  /** 照片采样出颗粒标本：左右翅/身体三块，外加柔光和彩色边缘粒子 */
  async _build() {
    for (const kind of KINDS.slice(0, this.sampleKinds)) {
      const image = this.images[kind.image];
      const sample = document.createElement('canvas');
      sample.width = image.naturalWidth;
      sample.height = image.naturalHeight;
      const m = sample.getContext('2d', { willReadFrequently: true });
      m.drawImage(image, 0, 0);
      const pixels = m.getImageData(0, 0, sample.width, sample.height).data, candidates = [];
      let maskPixels;
      if (!kind.luna) {
        const mask = document.createElement('canvas'); mask.width = sample.width; mask.height = sample.height;
        const mc = mask.getContext('2d');
        mc.fillStyle = '#fff'; mc.fill(new Path2D(kind.outline)); mc.strokeStyle = '#fff'; mc.lineWidth = 5;
        for (const [x, y, xx, yy] of kind.lines || []) { mc.beginPath(); mc.moveTo(x, y); mc.lineTo(xx, yy); mc.stroke(); }
        if (kind.exclude) { mc.globalCompositeOperation = 'destination-out'; mc.fill(new Path2D(kind.exclude)); }
        maskPixels = mc.getImageData(0, 0, sample.width, sample.height).data;
      }
      const co = Math.cos(kind.angle), si = Math.sin(kind.angle); let maxX = 0, minY = 0, maxY = 0;
      for (let y = 8; y < sample.height - 8; y += 2) for (let x = 8; x < sample.width - 8; x += 2) {
        const i = (y * sample.width + x) * 4, r = pixels[i], g = pixels[i + 1], b = pixels[i + 2];
        if (kind.luna ? !(g > 45 && r + g + b > 155 && g > r * .68 && g > b * .75) : maskPixels[i + 3] < 100) continue;
        if (kind.dark && r + g + b < 55) continue;
        const dx = x - kind.pivot[0], dy = y - kind.pivot[1], xx = co * dx - si * dy, yy = si * dx + co * dy;
        candidates.push([xx, yy, r / 255, g / 255, b / 255, x, y]); maxX = Math.max(maxX, Math.abs(xx)); minY = Math.min(minY, yy); maxY = Math.max(maxY, yy);
      }
      if (!candidates.length) throw Error('No samples: ' + kind.name);
      const fit = Math.min(466 / maxX, 294 / Math.max(1, -minY), 630 / Math.max(1, maxY));
      // 距离场：区分轮廓与内部，只把边缘带重新分布成颗粒
      const gw = Math.ceil(sample.width / 2), gh = Math.ceil(sample.height / 2);
      const field = new Float32Array(gw * gh);
      for (const q of candidates) field[(q[6] / 2) * gw + q[5] / 2] = 9999;
      for (let y = 1; y < gh - 1; y++) for (let x = 1; x < gw - 1; x++) {
        const i = y * gw + x; if (field[i]) field[i] = Math.min(field[i], field[i - 1] + 1, field[i - gw] + 1, field[i - gw - 1] + 1.414, field[i - gw + 1] + 1.414);
      }
      for (let y = gh - 2; y > 0; y--) for (let x = gw - 2; x > 0; x--) {
        const i = y * gw + x; if (field[i]) field[i] = Math.min(field[i], field[i + 1] + 1, field[i + gw] + 1, field[i + gw + 1] + 1.414, field[i + gw - 1] + 1.414);
      }
      for (const q of candidates) {
        const i = (q[6] / 2) * gw + q[5] / 2;
        let nx = field[i - 1] - field[i + 1], ny = field[i - gw] - field[i + gw];
        const len = Math.hypot(nx, ny) || 1; nx /= len; ny /= len;
        q.push(1 - smooth(2, 27, field[i] * 2 * fit), co * nx - si * ny, si * nx + co * ny);
      }
      const parts = { left: { core: makeCanvas(1024) }, right: { core: makeCanvas(1024) }, body: { core: makeCanvas(1024) } };
      const contexts = Object.fromEntries(Object.entries(parts).map(([k, v]) => [k, v.core.getContext('2d')]));
      const rasters = Object.fromEntries(Object.entries(contexts).map(([k, c]) => [k, c.createImageData(1024, 1024)]));
      const count = kind.luna ? 700000 : 520000;
      for (let i = 0; i < count; i++) {
        const q = candidates[Math.floor(this._rand() * candidates.length)];
        const body = Math.abs(q[0]) < (kind.bodyWidth || 28);
        const raster = rasters[body ? 'body' : q[0] < 0 ? 'left' : 'right'].data;
        let [r, g, b] = q.slice(2, 5); const lum = (r + g + b) / 3;
        if (kind.luna) {
          if (g > r * 1.04) { r = r * .72 + .10; g = g * .83 + .20; b = b * .75 + .10; }
          else if (r > g * .95 && r > b * 1.05) { r = r * .72 + .24; g = g * .60 + .16; b = b * .72 + .26; }
          else { r = r * .8 + .13; g = g * .8 + .14; b = b * .8 + .16; }
          if (lum < .23) { r *= .45; g *= .45; b *= .45; }
        } else {
          const lift = .025 * (1 - lum); r = r * .94 + lift; g = g * .94 + lift; b = b * .94 + lift;
        }
        const l = .2126 * r + .7152 * g + .0722 * b, saturation = kind.luna ? 1.22 : 1.12;
        r = l + (r - l) * saturation; g = l + (g - l) * saturation; b = l + (b - l) * saturation;
        const gleam = this._rand() < .04 ? 1.15 : 1;
        const rgb = [r, g, b].map(v => Math.round(Math.max(0, Math.min(1, v * gleam)) * 255));
        const edge = q[7];
        const scatter = Math.max(1.7, fit * 2.2) + edge * 48;
        const drift = edge * (this._rand() * 28 - 4), warpX = Math.sin(q[1] * .042) * 2.3, warpY = Math.sin(q[0] * .034) * 2.3;
        const opacity = (.78 + this._rand() * .22) * (1 - edge * .20);
        const px = 512 + q[0] * fit + warpX + (this._rand() - .5) * scatter + q[8] * drift;
        const py = 340 + q[1] * fit + warpY + (this._rand() - .5) * scatter + q[9] * drift;
        const radius = .58 + this._rand() * .34;
        for (let oy = -1; oy <= 1; oy++) for (let ox = -1; ox <= 1; ox++) {
          const ix = Math.round(px) + ox, iy = Math.round(py) + oy; if (ix < 0 || iy < 0 || ix >= 1024 || iy >= 1024) continue;
          const dist = (ix - px) * (ix - px) + (iy - py) * (iy - py), a = opacity * Math.exp(-dist / (radius * radius * .8)); if (a < .015) continue;
          const idx = (iy * 1024 + ix) * 4, oldA = raster[idx + 3] / 255, newA = a + oldA * (1 - a);
          for (let ch = 0; ch < 3; ch++) raster[idx + ch] = (rgb[ch] * a + raster[idx + ch] * oldA * (1 - a)) / newA;
          raster[idx + 3] = newA * 255;
        }
      }
      for (const [key, part] of Object.entries(parts)) {
        contexts[key].putImageData(rasters[key], 0, 0);
        part.halo = makeCanvas(1024); const c = part.halo.getContext('2d');
        c.filter = 'blur(12px)'; c.globalAlpha = .72; c.drawImage(part.core, 0, 0);
      }
      // 稀疏彩色边缘粒子：越过柔光带保住颗粒感，飞行时与主翼分开漂移
      const edges = candidates.filter(q => q[7] > .60);
      for (const part of Object.values(parts)) part.fringe = makeCanvas(1024);
      for (let n = 0; n < 4800 && edges.length; n++) {
        const q = edges[Math.floor(this._rand() * edges.length)], body = Math.abs(q[0]) < (kind.bodyWidth || 28);
        const part = parts[body ? 'body' : q[0] < 0 ? 'left' : 'right'], g = part.fringe.getContext('2d');
        const distance = 8 + Math.pow(this._rand(), 1.6) * 67, spread = (this._rand() - .5) * 49;
        const x = 512 + q[0] * fit + q[8] * distance - q[9] * spread, y = 340 + q[1] * fit + q[9] * distance + q[8] * spread;
        let [r, gr, b] = q.slice(2, 5);
        if (kind.luna && r > gr * .95 && r > b * 1.05) { r = r * .72 + .24; gr = gr * .60 + .16; b = b * .72 + .26; }
        else if (kind.luna) { r = r * .72 + .10; gr = gr * .83 + .20; b = b * .75 + .10; }
        g.fillStyle = `rgba(${Math.min(255, r * 280)},${Math.min(255, gr * 280)},${Math.min(255, b * 280)},${(.40 + this._rand() * .5) * (1 - distance / 108)})`;
        g.beginPath(); g.arc(x, y, .9 + this._rand() * 1.4, 0, TAU); g.fill();
      }
      Object.assign(kind, parts, { orb: this._orb(kind.color), sampleCount: count });
      this.specimenParticles += count;
      // 每做完一只让出主线程，避免起步卡死
      await new Promise(resolve => setTimeout(resolve, 0));
    }
    this.ready = true;
    this._resolveReady();
    // 数量在 ready 之前就可能被设过（清单先到、贴图后到），这里补齐
    this._syncCount();
    this._resize();
    this.canvas.style.opacity = '1';
    if (!this.paused) this._raf = requestAnimationFrame((t) => this._tick(t));
  }

  _orb(color) {
    const c = makeCanvas(), g = c.getContext('2d'), [r, b, k] = color;
    const gradient = g.createRadialGradient(160, 160, 0, 160, 160, 145);
    gradient.addColorStop(0, 'rgba(255,255,239,1)'); gradient.addColorStop(.13, `rgba(${r},${b},${k},.95)`);
    gradient.addColorStop(.3, `rgba(${r},${b},${k},.65)`); gradient.addColorStop(.6, `rgba(${r},${b},${k},.12)`);
    gradient.addColorStop(1, `rgba(${r},${b},${k},0)`);
    g.fillStyle = gradient; g.fillRect(0, 0, 320, 320);
    return c;
  }

  /** 一条放飞路径：低空近轨道起步，一路向上飞远（原版路径与节奏） */
  _route(i) {
    const r = (n) => hash(i * 137 + n * 17 + 123);
    const steps = 10, duration = 26 + r(2) * 10;
    const side = r(3) > .5 ? 1 : -1, center = .34 + r(4) * .32;
    const path = [
      [center, .91], [center + side * .13, .80], [center - side * .12, .72],
      [center + side * .16, .76], [center - side * .10, .64]
    ];
    for (let j = 5; j < steps; j++) {
      const q = (j - 4) / 5;
      path.push([.5 + Math.sin(q * TAU * (.65 + r(6) * .6) + r(7) * TAU) * (.20 - q * .11) + (r(20 + j) - .5) * .08,
        .64 - q * .41]);
    }
    for (const point of path) point[0] = Math.max(.22, Math.min(.78, point[0]));
    const times = [0]; let total = 0;
    for (let j = 1; j < steps; j++) { total += .85 + r(110 + j) * .65; times.push(total); }
    const knots = times.map(t => t / total);
    return { duration, path, knots, phase: r(133) * TAU };
  }

  /** 装饰层：只放 n 只样例蝴蝶，不跟图谱清单走 */
  useSamples(count = 3, { excludeLuna = false } = {}) {
    this.sampleKinds = Math.max(1, Math.min(KINDS.length, count | 0));
    this.samplePool = KINDS.slice(0, this.sampleKinds).filter(kind => !excludeLuna || !kind.luna);
    this.limit = Math.max(0, Math.min(this.samplePool.length, count | 0));
    this.flights.length = 0;
    this._syncCount();
  }

  /** 设定同时在场数量：池子满了不新增 */
  setCount(n) {
    this.limit = Math.max(0, n | 0);
    this._syncCount();
  }

  /** 把在场数量对齐到 limit：多了减、少了补，飞着的重新回收成循环 */
  _syncCount() {
    const target = this.limit;
    while (this.flights.length > target) this.flights.pop();
    while (this.ready && this.flights.length < target)
      this.launch(this.now - this.flights.length * 3.4);
    // 视口还没量过就先别画：_draw 依赖 _W/_H
    if (this.ready && this._W) this._draw();
  }

  /** 放飞一只：只在数量不足时补位，池子满了就不再新增 */
  launch(at = this.now) {
    if (!this.ready || this.flights.length >= this.limit) return;
    const pool = this.samplePool || KINDS.slice(0, this.sampleKinds);
    const kind = pool[this.nextKind++ % pool.length];
    const i = this.serial++;
    this.flights.push({ id: i, kind, start: at, ...this._route(i), dustPose: new Map() });
  }

  /** 花园相机由 Garden2d 注入：装饰蝴蝶跟着标本层一起缩放/平移 */
  setView(view) {
    this.view = view ? { x: view.x, y: view.y, s: view.s } : { x: 0, y: 0, s: 1 };
    if (this.ready && this._W) this._draw();
  }

  /** 飞完的原地重开一轮：换条新路径接着飞，园子里的数量始终不变 */
  _recycle(f) {
    const i = this.serial++;
    Object.assign(f, { id: i, start: this.now, dustPose: new Map() }, this._route(i));
  }

  /** 透视定位：altitude 越高 distance 越大，size 按 1/distance 缩小 */
  position(f, time) {
    const p = Math.max(0, Math.min(1, (time - f.start) / f.duration));
    const knots = f.knots; let segment = 0;
    while (segment < knots.length - 2 && p > knots[segment + 1]) segment++;
    const u = (p - knots[segment]) / (knots[segment + 1] - knots[segment]), path = f.path;
    const a = path[Math.max(0, segment - 1)], b = path[segment], c = path[segment + 1], d = path[Math.min(path.length - 1, segment + 2)];
    // 时间感知 Hermite 切线，跨越路点时速度连续
    const span = knots[segment + 1] - knots[segment];
    const xyz = [0, 1].map(k => {
      const m0 = (c[k] - a[k]) / (knots[segment + 1] - knots[Math.max(0, segment - 1)]) * span;
      const m1 = (d[k] - b[k]) / (knots[Math.min(path.length - 1, segment + 2)] - knots[segment]) * span;
      return (2 * u * u * u - 3 * u * u + 1) * b[k] + (u * u * u - 2 * u * u + u) * m0 + (-2 * u * u * u + 3 * u * u) * c[k] + (u * u * u - u * u) * m1;
    });
    const envelope = Math.sin(p * Math.PI);
    const x = (xyz[0] + Math.sin(p * TAU * 3.7 + f.phase) * .014 * envelope) * this._W;
    const screenY = xyz[1];
    const y = screenY * this._H;
    const altitude = Math.max(0, Math.min(1, (.80 - screenY) / .57));
    const distance = 1.0 + altitude * 7.8;
    const perspective = 1 / distance, size = f.kind.size * 1.35 * this.unit * perspective;
    return { p, x, y, size, distance, perspective, morph: smooth(4.5, 8.5, distance), alpha: smooth(0, .03, p) * (1 - smooth(.94, 1, p)) };
  }

  pose(f, time) {
    const s = this.position(f, time), past = this.position(f, time - .09), future = this.position(f, time + .09);
    const vx = future.x - past.x, vy = future.y - past.y;
    let heading = Math.atan2(vx, -vy);
    if (Math.hypot(vx, vy) < .1) heading = 0;
    const earlier = this.position(f, time - .25), later = this.position(f, time + .25);
    const cross = (s.x - earlier.x) * (later.y - s.y) - (s.y - earlier.y) * (later.x - s.x);
    const bank = Math.max(-.55, Math.min(.55, cross * .004));
    return { ...s, heading, bank, vx, vy };
  }

  _layer(part, size, alpha, tailPhase = 0, tail = false) {
    const ctx = this.ctx;
    const top = -size * 340 / 1024;
    ctx.globalCompositeOperation = 'lighter';
    ctx.globalAlpha = Math.min(1, alpha * .85);
    // 柔光层是一整张模糊大图，最费填充率：飞远变小后就别画了，肉眼看不出差别
    if (size > 140) ctx.drawImage(part.halo, -size / 2, top, size, size);
    ctx.globalAlpha = alpha * (.76 + .13 * Math.sin(tailPhase * 1.3));
    const driftX = Math.sin(tailPhase * .8) * size * .009, driftY = Math.cos(tailPhase * .63) * size * .007;
    ctx.drawImage(part.fringe, -size / 2 + driftX, top + driftY, size, size);
    ctx.globalCompositeOperation = 'source-over';
    ctx.globalAlpha = alpha;
    if (!tail) { ctx.drawImage(part.core, -size / 2, top, size, size); ctx.globalCompositeOperation = 'lighter'; return; }
    // 尾带分段弯曲：不替换原尾部轮廓，只给上翅加柔性
    ctx.drawImage(part.core, 0, 0, 1024, 620, -size / 2, top, size, size * 620 / 1024);
    for (let y = 620; y < 1024; y += 16) {
      const h = Math.min(17, 1024 - y), weight = (y - 620) / 404;
      const offset = Math.sin(tailPhase - weight * 3.2) * weight * weight * size * .018;
      ctx.drawImage(part.core, 0, y, 1024, h, -size / 2 + offset, top + y * size / 1024, size, h * size / 1024);
    }
    ctx.globalCompositeOperation = 'lighter';
  }

  _drawFlight(f, time) {
    if (time < f.start) return;
    const s = this.pose(f, time); if (s.alpha <= 0) return;
    const k = f.kind, ctx = this.ctx;
    if (!k.left || !k.right || !k.body) return;   // 采样没做出来的种类直接跳过
    const age = time - f.start, beat = age * TAU * (k.rate + (f.id % 4) * .17) + .32 * Math.sin(age * 1.7 + f.phase) + f.phase;
    const glide = .18 * Math.pow(Math.max(0, Math.sin(age * .9 + f.phase)), 8);
    ctx.save(); ctx.translate(s.x, s.y); ctx.rotate(s.heading); ctx.scale(1 - .18 * Math.abs(s.bank), .91 + .09 * Math.cos(age * .95));
    ctx.globalCompositeOperation = 'lighter';
    const alpha = s.alpha * (1 - s.morph) * .98;
    for (const side of [-1, 1]) {
      const phase = beat + side * s.bank * .48, flap = .28 + .72 * Math.abs(Math.sin(phase));
      ctx.save(); ctx.rotate(side * (.035 * Math.sin(phase) + s.bank * .07));
      ctx.transform(Math.min(1, flap + glide), side * .075 * Math.cos(phase), 0, 1, 0, 0);
      this._layer(side < 0 ? k.left : k.right, s.size, alpha * (1 - side * s.bank * .12), age * 3.8 + side, !!k.luna);
      ctx.restore();
    }
    this._layer(k.body, s.size, alpha, age * 2.7);
    ctx.globalAlpha = s.alpha * (.006 + s.morph * .68);
    const round = s.size * (.85 + s.morph * 1.4);
    ctx.drawImage(k.orb, -round / 2, -round / 2, round, round);
    ctx.restore();
  }

  _drawDust(f, time) {
    const age = time - f.start; if (age < .08) return;
    const ctx = this.ctx, u = this.unit;
    const interval = .065, first = Math.max(1, Math.ceil((age - 2.8) / interval)), last = Math.floor(Math.min(age, f.duration - .15) / interval);
    for (let n = first; n <= last; n++) {
      const key = f.id * 9041 + n * 17, dt = age - n * interval, life = 1.5 + hash(key + 1) * 1.3; if (dt > life) continue;
      // 每粒尘埃对应的是固定路径时刻，pose 结果恒定：算一次就缓存，避免每帧重复解 Hermite
      let s = f.dustPose.get(n);
      if (!s) { s = this.pose(f, f.start + n * interval); f.dustPose.set(n, s); }
      if (s.alpha < .08) continue;
      const offset = (hash(key + 2) - .5) * s.size * .62;
      const x = s.x + Math.cos(s.heading) * offset + (hash(key + 3) - .5) * 35 * u * dt - s.vx * dt * .45 + Math.sin(dt * 2.4 + key) * 6 * u * dt;
      const y = s.y + Math.sin(s.heading) * offset + 9 * u * dt + 23 * u * dt * dt - s.vy * dt * .20;
      const fade = (1 - dt / life) * (1 - dt / life) * s.alpha;
      const radius = (.65 + hash(key + 4) * 1.7) * Math.min(1.4, s.perspective + .4) * u;
      ctx.globalCompositeOperation = 'lighter'; ctx.globalAlpha = fade * .48;
      const glow = radius * 11; ctx.drawImage(f.kind.orb, x - glow / 2, y - glow / 2, glow, glow);
      ctx.globalAlpha = fade * .9; ctx.fillStyle = `rgb(${f.kind.color.join(',')})`; ctx.beginPath(); ctx.arc(x, y, radius, 0, TAU); ctx.fill();
      this.dustCount++;
    }
  }

  /**
   * 供图谱页把这些装饰蝴蝶也当成「可点亮对象」：当前位置、透视缩放、点击热区。
   * 屏幕坐标 = 画布坐标 * view.s + view 偏移，和 Garden2d 的相机同一套。
   */
  focusables() {
    const out = [];
    const v = this.view || { x: 0, y: 0, s: 1 };
    for (const f of this.flights) {
      const s = this.position(f, this.now || 0);
      if (s.p >= 0.999 || s.alpha < 0.2) continue;
      out.push({
        id: `eco-${f.id}`,
        data: {
          name: f.kind.name,
          species: f.kind.name,
          date: TODAY,
          span: f.kind.wingspan || ''
        },
        px: s.x * v.s + v.x,
        py: s.y * v.s + v.y,
        k: Math.max(0.55, Math.min(1.6, 0.5 + s.perspective * 1.2)) * v.s,
        visible: true,
        r: Math.max(20, s.size * 0.45) * v.s
      });
    }
    return out;
  }

  /** 指针落在哪只身上（画布 CSS 坐标） */
  hitTest(x, y) {
    let best = null, bestD = Infinity;
    for (const t of this.focusables()) {
      const d = Math.hypot(t.px - x, t.py - y);
      if (d < Math.max(30, t.r) && d < bestD) { bestD = d; best = t; }
    }
    return best;
  }

  _draw() {
    const ctx = this.ctx;
    const scale = this.canvas.width / this._W;
    ctx.setTransform(1, 0, 0, 1, 0, 0);
    ctx.clearRect(0, 0, this.canvas.width, this.canvas.height);
    ctx.setTransform(scale, 0, 0, scale, 0, 0);
    const v = this.view;
    if (v && (v.s !== 1 || v.x || v.y)) ctx.transform(v.s, 0, 0, v.s, v.x, v.y);
    this.dustCount = 0;
    this.flights.forEach(f => this._drawDust(f, this.now));
    // 按距离排序：远的先画，近的压在上面
    [...this.flights].sort((a, b) => this.position(b, this.now).distance - this.position(a, this.now).distance)
      .forEach(f => this._drawFlight(f, this.now));
  }

  _update(time) {
    this.now = time;
    // 固定几只无限循环：飞完的原地重开，池子里既不增也不减
    for (const f of this.flights)
      if (this.now - f.start > f.duration + 2.8) this._recycle(f);
    this._draw();
  }

  _clear() {
    const ctx = this.ctx;
    ctx.setTransform(1, 0, 0, 1, 0, 0);
    ctx.clearRect(0, 0, this.canvas.width, this.canvas.height);
  }

  _resize() {
    if (!this.ready) return;
    const dpr = Math.min(devicePixelRatio || 1, 1.5);
    const cw = Math.max(1, Math.round(this.canvas.clientWidth * dpr));
    const ch = Math.max(1, Math.round(this.canvas.clientHeight * dpr));
    if (this.canvas.width !== cw || this.canvas.height !== ch) {
      this.canvas.width = cw;
      this.canvas.height = ch;
    }
    // 标本大小相对视口的缩放：以原设计稿 887 宽为基准，窄高屏完全一致，
    // 宽屏（桌面）适度放大，避免虫子显得过小
    const cssW = cw / dpr, cssH = ch / dpr;
    this._W = cssW;
    this._H = cssH;
    this.unit = Math.max(0.55, Math.min(cssW, cssH) / 887 * (cssH / cssW > 1.4 ? 1 : 1.5));
    this._draw();
  }

  _tick(timestamp) {
    this._raf = requestAnimationFrame((t) => this._tick(t));
    const dt = this._previous ? Math.min(.06, (timestamp - this._previous) / 1000) : 0;
    this._previous = timestamp;
    if (!this.ready || this.paused || document.hidden) return;
    this._update(this.now + dt);
  }

  dispose() {
    cancelAnimationFrame(this._raf);
    removeEventListener('resize', this._onResize);
    document.removeEventListener('visibilitychange', this._onVisibility);
    this.ready = false;
    this.flights.length = 0;
    this._clear();
  }
}
