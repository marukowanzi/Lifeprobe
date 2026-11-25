/**
 * 08 花园 · 标本层（Canvas2D）
 * ---------------------------------------------------------------
 * 标本不再用点云/GLB，而是走和 04 / 07 同一条链路的「抠图 → 2.5D 粒子」：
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
const clamp = (v, a, b) => (v < a ? a : v > b ? b : v);
const smooth = (a, b, v) => { const t = clamp01((v - a) / (b - a)); return t * t * (3 - 2 * t); };
const hash = (n) => { const v = Math.sin(n * 127.1 + 31.7) * 43758.5453; return v - Math.floor(v); };

const SPRITE = 512;                 // 颗粒贴图边长（最大放大 2.4 倍也够用）
const CRAWL_BAND = [0.60, 0.90];    // 爬行区：画面高度的这一带，越靠下越近
const MIN_ZOOM = 1;
const MAX_ZOOM = 2.4;

/** 同一张抠图只采一次：重进页面、重复发布都复用 */
const SPRITES = new Map();

const FRAME_SIZE = 416;
const WALK_FRAMES = 14;
const WING_FRAMES = 12;

async function buildSprite(url, kind, layout) {
  const d = await loadParticles(url, {
    kind, maxPoints: kind === 'ground' ? 34000 : 68000,
    maxSide: 740, layout, alignWings: kind === 'winged',
    requireTransparency: true, fillDensity: true, randomize: true,
    artistic: true, bindCrawl: kind === 'ground'
  });
  const winged = kind === 'winged';
  const walking = !winged && d.crawl.some(weight => Math.abs(weight) > 0.10);
  const count = winged ? WING_FRAMES : walking ? WALK_FRAMES : 1;
  const radius = FRAME_SIZE * 0.455;
  const center = FRAME_SIZE / 2;
  const styles = new Array(d.count);
  const diameters = new Float32Array(d.count);
  for (let i = 0; i < d.count; i++) {
    const k = i * 3;
    const seed = d.seeds[i];
    styles[i] = `rgba(${(d.colors[k] * 255) | 0},${(d.colors[k + 1] * 255) | 0},${(d.colors[k + 2] * 255) | 0},${(0.45 + seed * 0.50).toFixed(2)})`;
    diameters[i] = 1.0 + 0.60 * seed;
  }

  // 每一帧在同一张贴图上投影完整的粒子形体，身体与附肢没有独立图层接缝。
  const frames = [];
  for (let frame = 0; frame < count; frame++) {
    const canvas = document.createElement('canvas');
    canvas.width = canvas.height = FRAME_SIZE;
    const ctx = canvas.getContext('2d');
    const phase = frame * TAU / count;
    const step = Math.sin(phase);
    const fold = 0.23 + 0.18 * Math.cos(phase);
    for (let i = 0; i < d.count; i++) {
      const k = i * 3;
      let x = d.positions[k], y = d.positions[k + 1];
      const depth = d.positions[k + 2];
      if (winged) {
        const root = d.wingRoots[i];
        const fromRoot = x - root;
        // 绕身体长轴折叠：x 用 cos 投影（长度守恒），不再线性压扁；
        // 立起的高度按小系数映射到 y，模拟 3/4 俯视下的翅面后掠。
        // 这样宽翅（如猫头鹰蛾）只会后掠，不会被横向压扁 / 纵向拉扯。
        const fold2 = fold * d.wings[i] * Math.min(1, Math.abs(fromRoot) * 2.5);
        x = root + fromRoot * Math.cos(fold2 * 1.35);
        y += depth * 0.20 + Math.abs(fromRoot) * Math.sin(fold2 * 1.35) * 0.25;
      } else {
        const weight = d.crawl[i] || 0;
        y += depth * 0.17 + weight * step * 0.105;
        x += Math.sign(x) * Math.max(0, weight * Math.cos(phase)) * 0.045;
      }
      ctx.fillStyle = styles[i];
      ctx.fillRect(center + x * radius, center - y * radius, diameters[i], diameters[i]);
    }
    frames.push(canvas);
  }
  return { frames, walking };
}

function spriteFor(url, kind, layout) {
  const key = `${kind}|${url}|${JSON.stringify(layout || null)}`;
  let p = SPRITES.get(key);
  if (!p) {
    p = buildSprite(url, kind, layout).catch((e) => {
      SPRITES.delete(key);
      throw e;
    });
    SPRITES.set(key, p);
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
    for (let i = 0; i < usable.length; i++) {
      const data = usable[i];
      const kind = data.kind === 'winged' ? 'winged' : 'ground';
      let sprite = null;
      try {
        if (data.cutout) sprite = await spriteFor(data.cutout, kind, data.display_layout);
      } catch (e) {
        console.warn('[garden] 抠图贴图生成失败：', data.name, e);
      }
      if (!sprite && !data.glb) continue;
      this.items.push(this._makeItem(data, kind, sprite, i, usable.length));
    }

    // 进来先随机点亮一只：只挑此刻在画面里的
    if (this.items.length) {
      const pool = this.items.filter((it) => it.kind === 'ground' || it.p > 0.02);
      const pick = pool.length ? pool : this.items;
      this.current = pick[Math.floor(Math.random() * pick.length)];
      this._paintRing();
      this.onFocus && this.onFocus(this.current.data);
    }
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
        speed: 0.10 + hash(i + 13) * 0.08,
        phase: hash(i + 17) * TAU,
        base: 0.5 + hash(i + 21) * 0.3,
        t0: hash(i + 41) * 10
      });
    }
    return item;
  }

  _makeTag(data) {
    const d = data || {};
    const el = document.createElement('div');
    el.className = 'specimen-tag';
    const name = document.createElement('b');
    const species = d.species || '';
    // 命名就用清单里的名字（天牛1号这种「品种+序号」），别改回物种名
    const title = (d.name || '').trim() || species || '未命名';
    const sp = species && species !== title && !title.startsWith(species) ? `（${species}）` : '';
    name.textContent = `${title}${sp}`;
    el.append(name);
    // 日期字段正式清单叫 date，回放数据叫 captured_at，两个都认
    const day = d.date || d.captured_at || '';
    if (day) {
      const when = document.createElement('span');
      when.textContent = `发现时间 ${String(day).slice(0, 10).replace(/-/g, '.')}`;
      el.append(when);
    }
    // 尺寸字段同理：span/len 之外，回放数据叫 wingspan / bodyLength。
    // 多个值里优先取带 cm 的那个，别让排在前面的 "0.99 u" 把厘米挡住
    const sizes = [d.span, d.len, d.wingspan, d.bodyLength].map((v) => String(v || '').trim());
    const raw = sizes.find((v) => /\d\s*cm/.test(v)) || sizes.find(Boolean) || '';
    const cm = /\d\s*cm/.test(raw) ? raw : raw.endsWith('u') ? '' : raw;
    if (cm) {
      const size = document.createElement('span');
      size.textContent = `尺寸 ${cm}`;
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
      // 标本越大，铭牌越往上抬，别压在翅面上；背景蝴蝶仍按透视比例
      const lift = it.isExtra ? Math.round(34 * it.k + 12) : Math.round(Math.max(46, it.size * 0.62));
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

  cycle(step = 1) {
    const list = this._focusList();
    if (!list.length) return;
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
    const size = SPRITE * 0.46 * this.unit * near * (it.base / 0.65);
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
      phase: frozen ? 0 : (it.walkDistance || 0) / (size * 0.165),
      shadow: 0.16 + depth * 0.10,
      on: true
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
      const pos = it.kind === 'ground' ? this._placeGround(it) : this._placeWinged(it);
      it.px = pos.x * v.s + v.x;
      it.py = pos.y * v.s + v.y;
      it.size = pos.size * v.s;
      it.p = pos.p;
      it.visible = pos.on;
      it.k = clamp(0.55, 1.85, it.size / 66);
      if (pos.on) {
        if (it.kind === 'ground') this._paintGround(it, pos);
        else this._paintWinged(it, pos);
      }
    }

    this.hover = this._pick(this.pointer.x, this.pointer.y);
    if (!this._pointers.size) {
      this.canvas.style.cursor = this.hover ? 'pointer' : v.s > 1.001 ? 'grab' : '';
    }

    this._paintTags();
    this._paintRing();
  }

  _paintWinged(it, pos) {
    this._paintSpecimen(it, pos);
  }

  _paintGround(it, pos) {
    if (!it.sprite) { this._paintArchiveMarker(pos); return; }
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

  /** 铭牌：只有当前选中的那只挂 */
  _paintTags() {
    this.items.forEach((it) => {
      const cur = this.current === it;
      it.node.classList.toggle('on', cur && it.visible);
      it.node.classList.toggle('cur', cur);
      if (cur && it.visible) {
        it.node.style.setProperty('--tag-x', `${it.px}px`);
        it.node.style.setProperty('--tag-y', `${it.py}px`);
      }
    });
    this.extras.forEach((t) => {
      const cur = this.current === t;
      t.node.classList.toggle('on', cur && t.visible);
      t.node.classList.toggle('cur', cur);
      if (cur) {
        t.node.style.setProperty('--tag-x', `${t.px}px`);
        t.node.style.setProperty('--tag-y', `${t.py}px`);
      }
    });
  }
}
