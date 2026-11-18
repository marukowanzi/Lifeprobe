/**
 * 数字生态空间：把放飞的标本变成漂浮在暗绿色空间里的光点
 * 背景优先用 assets/media/space.mp4（丢进去就生效），没有就用程序化场景。
 */
import * as THREE from 'three';
import { PLYLoader } from 'three/addons/loaders/PLYLoader.js';

const CLOUD_VERT = /* glsl */`
  attribute float aSeed;
  uniform float uTime, uSize, uPR, uOpacity;
  varying vec3 vColor;
  varying float vGlow;
  void main() {
    vColor = color;
    vec3 p = position;
    p += vec3(
      sin(uTime * 0.5 + aSeed * 20.0) * 0.012,
      cos(uTime * 0.7 + aSeed * 16.0) * 0.018,
      sin(uTime * 0.4 + aSeed * 12.0) * 0.012
    );
    vec4 mv = modelViewMatrix * vec4(p, 1.0);
    gl_PointSize = uSize * uPR * (1.0 / max(0.001, -mv.z));
    gl_Position = projectionMatrix * mv;
    vGlow = 0.7 + 0.3 * sin(uTime * 1.6 + aSeed * 30.0);
  }
`;

const CLOUD_FRAG = /* glsl */`
  uniform float uOpacity;
  varying vec3 vColor;
  varying float vGlow;
  void main() {
    vec2 d = gl_PointCoord - 0.5;
    float r = length(d);
    if (r > 0.5) discard;
    float a = smoothstep(0.5, 0.03, r);
    gl_FragColor = vec4(vColor * vGlow, a * uOpacity);
  }
`;

export class Garden {
  constructor(canvas, labelLayer) {
    this.canvas = canvas;
    this.labels = labelLayer;
    this.items = [];
    this.clock = new THREE.Clock();
    this._raf = 0;
    this.running = false;

    const r = new THREE.WebGLRenderer({ canvas, antialias: true, alpha: true, powerPreference: 'high-performance' });
    r.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    r.outputColorSpace = THREE.SRGBColorSpace;
    this.renderer = r;

    this.scene = new THREE.Scene();
    this.camera = new THREE.PerspectiveCamera(55, 1, 0.1, 200);
    this.camera.position.set(0, 0.55, 6.4);
    this.camera.lookAt(0, 0, 0);

    this.world = new THREE.Group();
    this.scene.add(this.world);

    this._spores();
    this._resize();
    this._onResize = () => this._resize();
    window.addEventListener('resize', this._onResize);

    // 悬停拾取：重叠时把指针下的那只提起来，好点得到
    this.pointer = { x: -9999, y: -9999 };
    this.hover = null;
    this.hitRadius = 78;
    this.canvas.addEventListener('pointermove', (e) => {
      const r = this.canvas.getBoundingClientRect();
      this.pointer.x = e.clientX - r.left;
      this.pointer.y = e.clientY - r.top;
    });
    this.canvas.addEventListener('pointerleave', () => {
      this.pointer.x = -9999;
      this.pointer.y = -9999;
    });
    this.canvas.addEventListener('click', (e) => {
      if (!this.hover) return;
      // 别让冒泡到 document 的 closeSheet 把刚打开的档案又关掉
      e.stopPropagation();
      this.onSelect && this.onSelect(this.hover.data);
    });
  }

  _resize() {
    const w = this.canvas.clientWidth || window.innerWidth;
    const h = this.canvas.clientHeight || window.innerHeight;
    this.renderer.setSize(w, h, false);
    this.camera.aspect = w / h;
    this.camera.updateProjectionMatrix();
  }

  _spores() {
    const N = 420;
    const pos = new Float32Array(N * 3);
    const seed = new Float32Array(N);
    for (let i = 0; i < N; i++) {
      pos[i * 3] = (Math.random() - 0.5) * 14;
      pos[i * 3 + 1] = (Math.random() - 0.5) * 9;
      pos[i * 3 + 2] = (Math.random() - 0.5) * 8 - 1.5;
      seed[i] = Math.random();
    }
    const geo = new THREE.BufferGeometry();
    geo.setAttribute('position', new THREE.BufferAttribute(pos, 3));
    geo.setAttribute('aSeed', new THREE.BufferAttribute(seed, 1));

    // 圆形软点，避免默认的方块
    const cv = document.createElement('canvas');
    cv.width = cv.height = 32;
    const g2 = cv.getContext('2d');
    const grd = g2.createRadialGradient(16, 16, 0, 16, 16, 16);
    grd.addColorStop(0, 'rgba(255,255,255,1)');
    grd.addColorStop(0.45, 'rgba(255,255,255,0.55)');
    grd.addColorStop(1, 'rgba(255,255,255,0)');
    g2.fillStyle = grd;
    g2.fillRect(0, 0, 32, 32);
    const tex = new THREE.CanvasTexture(cv);

    const mat = new THREE.PointsMaterial({
      color: 0x7fd6a4, size: 0.075, map: tex, transparent: true, opacity: 0.62,
      blending: THREE.AdditiveBlending, depthWrite: false, sizeAttenuation: true
    });
    this.spores = new THREE.Points(geo, mat);
    this.scene.add(this.spores);
  }

  /** 生成一团“别人的标本”用的光球 */
  _orbGeometry(colorA, colorB, n = 1400) {
    const pos = new Float32Array(n * 3);
    const col = new Float32Array(n * 3);
    const seed = new Float32Array(n);
    const a = new THREE.Color(colorA), b = new THREE.Color(colorB);
    for (let i = 0; i < n; i++) {
      // 薄片状分布，像一只收拢的标本
      const th = Math.random() * Math.PI * 2;
      const rr = Math.pow(Math.random(), 0.6);
      const x = Math.cos(th) * rr * 1.0;
      const z = Math.sin(th) * rr * 0.75;
      const y = (Math.random() - 0.5) * 0.28 * (1 - rr * 0.6);
      pos[i * 3] = x; pos[i * 3 + 1] = y; pos[i * 3 + 2] = z;
      const c = a.clone().lerp(b, Math.random());
      col[i * 3] = c.r; col[i * 3 + 1] = c.g; col[i * 3 + 2] = c.b;
      seed[i] = Math.random();
    }
    const geo = new THREE.BufferGeometry();
    geo.setAttribute('position', new THREE.BufferAttribute(pos, 3));
    geo.setAttribute('color', new THREE.BufferAttribute(col, 3));
    geo.setAttribute('aSeed', new THREE.BufferAttribute(seed, 1));
    return geo;
  }

  _cloudMaterial(opacity, size) {
    return new THREE.ShaderMaterial({
      uniforms: {
        uTime: { value: 0 },
        uSize: { value: size },
        uOpacity: { value: opacity },
        uPR: { value: Math.min(window.devicePixelRatio || 1, 2) }
      },
      vertexShader: CLOUD_VERT,
      fragmentShader: CLOUD_FRAG,
      transparent: true,
      depthWrite: false,
      vertexColors: true,
      blending: THREE.AdditiveBlending
    });
  }

  /**
   * @param {{mine:Array, others:Array}} data
   * @param {string} plyUrl 我的标本点云
   */
  async render(data, plyUrl) {
    // 清空旧节点
    this.items.forEach(it => {
      it.node && it.node.remove();
      it.obj && this.world.remove(it.obj);
    });
    this.items = [];
    this.labels.innerHTML = '';
    this.hover = null;

    let mineGeo = null;
    try {
      // 只读图谱里可能没有点云，直接退化成程序化光球
      if (!plyUrl) throw new Error('no point cloud');
      mineGeo = await new PLYLoader().loadAsync(plyUrl);
      mineGeo.computeBoundingBox();
      const c = mineGeo.boundingBox.getCenter(new THREE.Vector3());
      mineGeo.translate(-c.x, -c.y, -c.z);
      const n = mineGeo.attributes.position.count;
      const seed = new Float32Array(n);
      for (let i = 0; i < n; i++) seed[i] = Math.random();
      mineGeo.setAttribute('aSeed', new THREE.BufferAttribute(seed, 1));
    } catch (e) {
      mineGeo = this._orbGeometry(0xe8ab54, 0xf6cf92, 3000);
    }

    // 我的
    data.mine.forEach((s, i) => {
      const geo = i === 0 ? mineGeo : mineGeo.clone();
      const pts = new THREE.Points(geo, this._cloudMaterial(i === 0 ? 0.88 : 0.5, i === 0 ? 12 : 8));
      const scale = i === 0 ? 0.68 : 0.42;
      pts.scale.setScalar(scale);
      // 点云原本是“平躺”的，立起来才看得到翅膀
      pts.rotation.x = -Math.PI / 2 + 0.22;
      pts.position.set(s.x * 2.1, s.y * 1.5 + (i === 0 ? 0.30 : 0.1), s.z * 1.2);
      this.world.add(pts);
      this._addItem(s, pts, i === 0 ? 1 : 0.8);
    });

    // 别人的
    data.others.forEach((s, i) => {
      const palette = [[0x86e6b0, 0x4fb98a], [0x9ad9f0, 0x5c9ec4], [0xe8c98a, 0xc49a54], [0xb6a4e8, 0x7d68c4]];
      const p = palette[i % palette.length];
      const geo = this._orbGeometry(p[0], p[1], 1600);
      const pts = new THREE.Points(geo, this._cloudMaterial(0.5, 12));
      pts.scale.setScalar(0.52);
      pts.rotation.x = -Math.PI / 2 + 0.3;
      pts.position.set(s.x * 2.8, s.y * 2.1, s.z * 1.6 - 0.4);
      this.world.add(pts);
      this._addItem(s, pts, 0.5);
    });
  }

  _addItem(data, obj, sizeK) {
    const node = document.createElement('div');
    node.className = 'label-node' + (data.mine ? ' mine' : '');
    node.innerHTML = `<span class="label-dot"></span><span class="label-text">${
      (data.name || '未命名') + ' · ' + (data.owner || '未署名')
    }</span>`;
    node.dataset.id = data.id;
    this.labels.appendChild(node);
    const item = {
      data, obj, node, baseY: obj.position.y, baseZ: obj.position.z,
      scale: obj.scale.x, phase: Math.random() * 6.28, sizeK,
      lift: 0, px: 0, py: 0, visible: true
    };
    node.addEventListener('click', (e) => { e.stopPropagation(); this.onSelect && this.onSelect(data); });
    this.items.push(item);
  }

  _setHover(item) {
    if (this.hover === item) return;
    this.hover = item;
    this.items.forEach(o => {
      o.node.classList.toggle('hover', o === item);
      o.node.style.zIndex = o === item ? 30 : 1;
    });
    this.canvas.style.cursor = item ? 'pointer' : '';
  }

  _project(v) {
    const p = v.clone().project(this.camera);
    const w = this.canvas.clientWidth;
    const h = this.canvas.clientHeight;
    return { x: (p.x * 0.5 + 0.5) * w, y: (-p.y * 0.5 + 0.5) * h, visible: p.z < 1 };
  }

  start() {
    if (this.running) return;
    this.running = true;
    this.clock.getDelta();
    this._loop();
  }

  stop() {
    this.running = false;
    cancelAnimationFrame(this._raf);
  }

  _loop = () => {
    if (!this.running) return;
    this._raf = requestAnimationFrame(this._loop);
    const dt = Math.min(0.05, this.clock.getDelta());
    const t = this.clock.elapsedTime;

    this.spores.rotation.y = t * 0.012;

    let hover = null;
    let best = this.hitRadius * this.hitRadius;
    this.items.forEach((it) => {
      it.obj.rotation.z = Math.sin(t * 0.34 + it.phase) * 0.11;
      it.obj.position.y = it.baseY + Math.sin(t * 0.6 + it.phase) * 0.07;
      // 悬停时提起来：放大 + 往镜头方向挪，重叠的那只也能点得到
      it.lift += ((this.hover === it ? 1 : 0) - it.lift) * 0.16;
      it.obj.position.z = it.baseZ + it.lift * 0.8;
      it.obj.scale.setScalar(it.scale * (1 + it.lift * 0.28));
      it.obj.material.uniforms.uTime.value = t;
      const p = this._project(it.obj.position);
      const w = this.canvas.clientWidth, h = this.canvas.clientHeight;
      it.px = p.x; it.py = p.y; it.visible = p.visible;
      it.node.style.left = Math.min(w - 54, Math.max(54, p.x)) + 'px';
      it.node.style.top = Math.min(h - 150, Math.max(118, p.y)) + 'px';
      it.node.style.opacity = p.visible ? 1 : 0;
      const dx = p.x - this.pointer.x, dy = p.y - this.pointer.y;
      const d2 = dx * dx + dy * dy;
      if (p.visible && d2 < best) { best = d2; hover = it; }
    });
    this._setHover(hover);

    // 极轻微的视差，鼠标/陀螺仪都不接，纯呼吸
    this.camera.position.y = 0.55 + Math.sin(t * 0.35) * 0.14;
    this.camera.lookAt(0, 0, 0);

    this.renderer.render(this.scene, this.camera);
  };

  dispose() {
    this.stop();
    window.removeEventListener('resize', this._onResize);
    this.renderer.dispose();
  }
}
