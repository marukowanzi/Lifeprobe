/**
 * 2.5D 标本渲染器（放生页 / 详情页共用）
 * ---------------------------------------------------------------
 * 粒子来自 js/cutout-particles.js：一张抠图采样出来的「位置 + 艺术化颜色 + 假厚度」。
 * 没有骨骼、没有 PLY，动画全在顶点着色器里：
 *
 *   winged（蛾 / 蝶）—— 透视机位 + 翅面绕身体轴扇动，身体不动；
 *                       拖动可整体旋转，看起来像立着的标本。
 *   ground（甲虫等）—— 正交机位，顶点程序逐行对齐 assets/final/offline.html：
 *                       慢速扭转 + 呼吸 + 腿/触角摆动 + 边缘散粒 + 流光 glint。
 *
 * 两种模式共用一套几何体与配色，只是顶点程序和机位不同。
 */
import * as THREE from 'three';
import { loadParticles } from './cutout-particles.js';

const VERT_WINGED = /* glsl */`
  attribute vec3 aColor;
  attribute float aSeed;
  attribute float aWing;
  attribute float aEdge;
  uniform float uTime, uPixel, uOpacity;
  varying vec3 vColor;
  varying float vAlpha;

  void main() {
    vec3 p = position;
    float t = uTime;
    float span = abs(p.x);
    float side = sign(p.x);
    // 翅面绕身体轴开合：越靠外扇得越多，身体（aWing=0）几乎不动
    float theta = (0.10 + sin(t * 0.9 + aSeed * 0.6) * 0.16 + sin(t * 0.31) * 0.07) * aWing;
    theta *= smoothstep(0.05, 0.55, span);
    float c = cos(theta), s = sin(theta);
    // 以身体为轴转：x 收缩、z 抬起
    p.x = side * (0.04 + (span - 0.04) * c);
    p.z += s * span * 0.85;

    // 外沿粒子轻微飘散，别像贴片
    p.x += aEdge * sin(t * 0.8 + aSeed * 20.0) * 0.006;
    p.y += aEdge * cos(t * 0.7 + aSeed * 17.0) * 0.008;

    vColor = aColor;
    vAlpha = (0.86 + aSeed * 0.14) * uOpacity;
    vec4 mv = modelViewMatrix * vec4(p, 1.0);
    gl_Position = projectionMatrix * mv;
    gl_PointSize = (1.1 + aSeed * 1.0) * uPixel * (6.0 / max(0.001, -mv.z));
  }
`;

/* 发布页的翅面沿用 01-specimen.html 的连续卷折、尾端摆动和稀疏拖尾。
   铰点 aWingRoot 由 cutout-particles.js 按身体半宽数据驱动（不再信任
   可能偏外的 wing_roots），猫头鹰蛾这类宽翅不会被切成两半、绕错轴卷折。 */
const VERT_RELEASE_WINGED = /* glsl */`
  attribute vec3 aColor;
  attribute float aSeed, aWing, aEdge, aWingRoot;
  uniform float uTime, uPixel, uHalo;
  varying vec3 vColor;
  varying float vAlpha;

  void main() {
    vec3 p = position;
    float t = uTime;
    float side = sign(p.x - aWingRoot);
    float span = abs(p.x - aWingRoot);
    float strength = 0.32 + 0.68 * (0.5 + 0.5 * sin(t * 0.63));
    // 翅根起步推迟：0.16 以内完全贴住身体面，避免翅根微抬在身体两侧露出细缝
    float outer = smoothstep(0.16, 0.95, span) * aWing;
    float wave = sin(p.y * 4.2 + span * 3.4 - t * 1.2);
    float bend = (0.16 + sin(t * 0.74) * 0.18 + wave * strength * 0.74) * outer;
    bend += sin(p.y * 6.0 - t * 0.9) * strength * 0.24 * outer;
    p.x = aWingRoot + side * span * cos(bend);
    p.z += sin(bend) * span * 0.9 + wave * 0.10 * outer;
    p.y += sin(span * 5.0 - p.y * 2.0 - t) * strength * 0.16 * outer;

    float tail = smoothstep(0.16, 0.90, -position.y) * outer;
    p.x += sin(-position.y * 5.0 + t * 1.45 + side * 0.8) * tail * strength * 0.18;
    p.z += cos(-position.y * 4.0 - t * 1.1) * tail * strength * 0.28;

    float plume = smoothstep(0.78, 0.99, aSeed) * (0.4 + 0.6 * aEdge) * outer;
    float pulse = pow(0.5 + 0.5 * sin(t * 0.8 + position.y * 3.7 + span * 3.0), 2.0);
    float lift = (plume * 0.22 + uHalo * 0.12 * outer) * pulse;
    float curl = position.y * 7.0 + span * 5.0 - t * 1.3;
    p += vec3(side * sin(curl), 0.8 * cos(curl * 0.8), 1.4 + sin(curl)) * lift;

    float glint = smoothstep(0.5, 1.0, 0.5 + 0.5 * sin(position.y * 4.0 + span * 3.0 - t * 0.44));
    vColor = mix(aColor, vec3(0.93, 0.90, 0.79), glint * (0.035 + strength * 0.07) + plume * 0.14);
    vAlpha = (0.66 + aSeed * 0.28) * (1.0 - plume * pulse * 0.52) * (1.0 - uHalo * 0.72);
    vec4 mv = modelViewMatrix * vec4(p, 1.0);
    gl_Position = projectionMatrix * mv;
    gl_PointSize = (0.92 + aSeed * 0.9) * uPixel * (5.5 / max(0.001, -mv.z));
  }
`;

/* ground：逐行对齐 assets/final/offline.html 的甲虫顶点程序。
   几何按参考比例缩放（总高≈3.2），常数无需换算。 */
const VERT_GROUND = /* glsl */`
  attribute vec3 aColor;
  attribute float aSeed;
  attribute float aFlex;
  attribute float aCrawl;
  attribute float aEdge;
  uniform float uTime, uHalo, uOpacity, uPixel, uScale, uStep, uStride, uCrawl;
  varying vec3 vColor;
  varying float vAlpha;

  void main() {
    vec3 p = position;
    float t = uTime;
    // 慢速扭转：虫体绕 z 轴轻轻拧动
    float wave = sin(t * 0.63 + p.y * 1.8);
    float twist = wave * 0.065;
    float c = cos(twist), s = sin(twist);
    p.xz = mat2(c, -s, s, c) * p.xz;
    // 呼吸：中心鼓、两侧收（加大幅度，正交机位下也看得见）
    float breathe = sin(t * 0.83);
    p.z += 0.06 * breathe * (1.0 - min(abs(p.x), 1.0));
    p.x *= 1.0 + 0.03 * breathe;
    // 待机摆动：外侧粒子（腿/触角，aFlex 越大摆幅越大），身体核心基本不动。
    // 相位用几何量，不依赖识别坐标；幅度收敛到「看得见但不晃眼」。
    float stride = t * 1.4 + position.y * 2.2 + abs(position.x) * 1.5;
    p.x += aFlex * sin(stride) * 0.05;
    p.y += aFlex * cos(stride) * 0.035;
    p.z += aFlex * sin(stride + 1.7) * 0.015;
    // 步态权重：识别腿权重有效时用它（aCrawl），否则用几何外侧权重兜底（aFlex）——
    // 保证任何 ground 都有步态，不再因识别失败而退化成静止。
    float gait = mix(aFlex, aCrawl, uCrawl);
    p.y += sin(uStep) * gait * uStride * 0.24;
    float lift = max(0.0, cos(uStep) * gait) * uStride;
    p.x += sign(position.x) * lift * 0.065;
    p.z += lift * 0.105;
    // 边缘散粒：外沿粒子雾化漂移
    float flow = sin(t * 0.72 + aSeed * 36.0);
    p.x += aEdge * (0.026 * sin(aSeed * 86.0 + t * 0.7) + 0.02 * flow);
    p.y += aEdge * 0.022 * cos(aSeed * 73.0 + t * 0.61);
    p.z += aEdge * 0.05 * sin(t + aSeed * 29.0);
    // 流光：稀疏粒子高频闪烁，扫过壳面
    float light = 0.5 + 0.5 * sin(t * 1.6 + aSeed * 137.0);
    float glint = pow(light, 18.0) * step(0.93, aSeed);
    vColor = aColor * (0.88 + light * 0.23) + vec3(0.55, 0.62, 0.65) * glint;
    vAlpha = (0.83 + 0.16 * light) * (1.0 - aEdge * 0.58) * uOpacity;
    if (uHalo > 0.5) vAlpha = (0.025 + glint * 0.025) * uOpacity;
    vec4 mv = modelViewMatrix * vec4(p, 1.0);
    gl_Position = projectionMatrix * mv;
    gl_PointSize = (0.72 + aSeed * 0.56 + aEdge * 0.25) * uPixel * uScale * (uHalo > 0.5 ? 4.0 : 1.0);
  }
`;

const FRAG = /* glsl */`
  varying vec3 vColor;
  varying float vAlpha;
  void main() {
    float d = length(gl_PointCoord - 0.5);
    if (d > 0.5) discard;
    gl_FragColor = vec4(vColor, (1.0 - smoothstep(0.22, 0.5, d)) * vAlpha);
  }
`;

export class Specimen2p5d {
  constructor(canvas, { releasePreview = false } = {}) {
    this.canvas = canvas;
    this.screen = canvas.closest('.screen');
    this.releasePreview = releasePreview;
    this.kind = 'winged';
    this.group = null;
    this.points = null;
    this.uniforms = null;
    this.time = 0;
    this.clock = new THREE.Clock();
    this.rotX = 0.10;
    this.rotY = -0.22;
    this.drag = null;
    this.pinch = 0;
    this.halfX = 1.0;       // ground 几何半幅（load 后更新，用于取景留边）
    this.halfY = 0.9;

    const r = new THREE.WebGLRenderer({ canvas, antialias: true, alpha: true });
    r.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    r.setClearColor(0, 0);
    this.renderer = r;

    this.scene = new THREE.Scene();
    this.camera = new THREE.PerspectiveCamera(35, 1, 0.1, 80);
    this.camera.position.set(0, 0, 5.4);

    this.uniforms = {
      uTime: { value: 0 },
      uPixel: { value: r.getPixelRatio() },
      uOpacity: { value: 1 },
      uHalo: { value: 0 },
      uScale: { value: 1 },
      uStep: { value: 0 },
      uStride: { value: 0 },
      uCrawl: { value: 0 }
    };

    const host = canvas.parentElement || canvas;
    const pointers = new Map();
    const bind = (el) => {
      el.addEventListener('pointerdown', (e) => {
        pointers.set(e.pointerId, [e.clientX, e.clientY]);
        this.drag = { x: e.clientX, y: e.clientY, rx: this.rotX, ry: this.rotY };
        el.setPointerCapture && el.setPointerCapture(e.pointerId);
      });
      el.addEventListener('pointermove', (e) => {
        if (!pointers.has(e.pointerId)) return;
        pointers.set(e.pointerId, [e.clientX, e.clientY]);
        // 双指捏合缩放（ground 正交机位）
        if (pointers.size === 2) {
          const [a, b] = [...pointers.values()];
          const d = Math.hypot(a[0] - b[0], a[1] - b[1]);
          if (this.pinch) this.zoom(d / this.pinch);
          this.pinch = d;
          return;
        }
        if (!this.drag) return;
        if (this.kind === 'ground') {
          // 对齐参考的倾转范围
          this.rotY = Math.max(-1.05, Math.min(1.05, this.drag.ry + (e.clientX - this.drag.x) * 0.008));
          this.rotX = Math.max(-0.7, Math.min(0.7, this.drag.rx + (e.clientY - this.drag.y) * 0.008));
        } else {
          this.rotY = this.drag.ry + (e.clientX - this.drag.x) * 0.0055;
          this.rotX = Math.max(-0.55, Math.min(0.55, this.drag.rx + (e.clientY - this.drag.y) * 0.0045));
        }
      });
      const up = (e) => {
        pointers.delete(e.pointerId);
        this.pinch = 0;
        this.drag = null;
      };
      el.addEventListener('pointerup', up);
      el.addEventListener('pointercancel', up);
      el.addEventListener('pointerleave', up);
      el.addEventListener('wheel', (e) => {
        if (this.kind !== 'ground') return;
        e.preventDefault();
        this.zoom(Math.exp(-e.deltaY * 0.001));
      }, { passive: false });
    };
    bind(canvas);
    bind(host);

    this._resize();
    this._onResize = () => this._resize();
    window.addEventListener('resize', this._onResize);
    this._loop();
  }

  /** @param {string} url 抠图地址（dataURL 也行） @param {{kind?:'winged'|'ground', maxPoints?:number}} opts */
  async load(url, opts = {}) {
    const kind = opts.kind === 'ground' ? 'ground' : 'winged';
    const winged = kind === 'winged';
    const data = await loadParticles(url, {
      kind,
      maxPoints: opts.maxPoints || (kind === 'ground' ? 320000 : 400000),
      maxSide: opts.maxSide || (kind === 'ground' ? 760 : 640),
      fillDensity: winged || this.releasePreview,
      requireTransparency: winged || this.releasePreview,
      alignWings: winged,
      layout: opts.layout, palette: opts.palette, artistic: winged || this.releasePreview,
      bindCrawl: this.releasePreview && kind === 'ground'
    });

    const geo = new THREE.BufferGeometry();
    geo.setAttribute('position', new THREE.BufferAttribute(data.positions, 3));
    geo.setAttribute('aColor', new THREE.BufferAttribute(data.colors, 3));
    geo.setAttribute('aSeed', new THREE.BufferAttribute(data.seeds, 1));
    geo.setAttribute('aWing', new THREE.BufferAttribute(data.wings, 1));
    geo.setAttribute('aFlex', new THREE.BufferAttribute(data.flexibility, 1));
    geo.setAttribute('aCrawl', new THREE.BufferAttribute(
      data.crawl.length ? data.crawl : new Float32Array(data.count), 1
    ));
    geo.setAttribute('aEdge', new THREE.BufferAttribute(data.edges, 1));

    // 统一缩放：winged ±1.9；ground 对齐参考比例（甲虫总高≈3.2），
    // 这样 VERT_GROUND 里的常数和 offline.html 完全一致，不用换算
    geo.computeBoundingBox();
    const size = geo.boundingBox.getSize(new THREE.Vector3());
    const k = (kind === 'ground' ? 3.2 : 1.9) / Math.max(size.x, size.y, 1e-6);
    const centerX = geo.boundingBox.getCenter(new THREE.Vector3()).x;
    geo.scale(k, k, k);
    geo.center();
    data.wingRoots.forEach((root, i) => { data.wingRoots[i] = (root - centerX) * k; });
    geo.setAttribute('aWingRoot', new THREE.BufferAttribute(data.wingRoots, 1));
    const half = geo.boundingBox.getSize(new THREE.Vector3()).multiplyScalar(0.5);
    this.halfX = half.x;
    this.halfY = half.y;

    this.kind = kind;
    // 识别腿权重是否有效：只决定步态权重来源（有效用 aCrawl 精确步态，否则 aFlex 几何兜底），
    // 不再作为「动不动」的开关——所有 ground 默认都有踱步 + 步态。
    this.walking = data.crawl.some(weight => Math.abs(weight) > 0.1);
    this.uniforms.uCrawl.value = this.walking ? 1 : 0;
    this.count = data.count;
    this._applyKind();
    const vertexShader = kind === 'ground' ? VERT_GROUND : VERT_RELEASE_WINGED;

    const makeMat = (halo) => new THREE.ShaderMaterial({
      uniforms: halo ? { ...this.uniforms, uHalo: { value: 1 } } : this.uniforms,
      vertexShader,
      fragmentShader: FRAG,
      transparent: true,
      depthWrite: false,
      blending: halo && kind === 'ground' ? THREE.AdditiveBlending : THREE.NormalBlending
    });

    if (this.points) {
      this.points.geometry.dispose();
      if (this.halo) this.halo.geometry.dispose();
      this.points.geometry = geo;
      this.points.material.vertexShader = vertexShader;
      this.points.material.needsUpdate = true;
    } else {
      this.points = new THREE.Points(geo, makeMat(false));
      this.group = new THREE.Group();
      this.group.add(this.points);
      this.scene.add(this.group);
    }

    // 光晕层：抽 6000 粒做加色微光
    if (kind === 'ground' || winged) {
      const haloGeo = geo.clone();
      haloGeo.setDrawRange(0, Math.min(kind === 'ground' ? 6000 : 80000, data.count));
      if (this.halo) {
        this.halo.geometry = haloGeo;
        this.halo.material.vertexShader = vertexShader;
        this.halo.material.blending = kind === 'ground' ? THREE.AdditiveBlending : THREE.NormalBlending;
        this.halo.material.needsUpdate = true;
        this.halo.visible = true;
      } else {
        this.halo = new THREE.Points(haloGeo, makeMat(true));
        this.group.add(this.halo);
      }
    } else if (this.halo) {
      this.halo.visible = false;
    }

    this.reset();
    return data;
  }

  _applyKind() {
    if (!this.uniforms) return;
    const ground = this.kind === 'ground';
    this.camera = ground
      ? new THREE.OrthographicCamera(-2.05, 2.05, 1.8, -1.8, 0.01, 30)
      : new THREE.PerspectiveCamera(35, 1, 0.1, 80);
    this.camera.position.set(0, 0, ground ? 6 : 5.4);
    this._resize();
  }

  _resize() {
    const w = this.canvas.clientWidth || 1;
    const h = this.canvas.clientHeight || 1;
    this._w = w;
    this._h = h;
    this.renderer.setSize(w, h, false);
    this.camera.aspect = w / h;
    if (this.camera.isPerspectiveCamera) {
      if (this.releasePreview || this.kind === 'winged') {
        const fit = Math.max(this.halfY, this.halfX / this.camera.aspect);
        this.camera.position.z = Math.max(4.7, fit * 1.25 / Math.tan(THREE.MathUtils.degToRad(this.camera.fov / 2)));
      }
      this.camera.updateProjectionMatrix();
    } else {
      // 发布屏按可见视口同比例取景，长触角也保留左右留白。
      const halfH = Math.max(
        this.halfY * this.camera.aspect / (this.releasePreview ? 0.53 : 0.89),
        this.halfX / (this.releasePreview ? 0.62 : 0.85)
      );
      const halfV = halfH / this.camera.aspect;
      if (this.releasePreview) this.camera.position.y = -halfV * 0.08;
      this.camera.left = -halfH;
      this.camera.right = halfH;
      this.camera.top = halfV;
      this.camera.bottom = -halfV;
      this.camera.updateProjectionMatrix();
      // 点径按「画布面积 / 粒子数」补偿密度（参考：330k 粒子铺 361×316）
      const refDensity = 330000 / (361 * 316);
      const d = this.count ? refDensity / (this.count / Math.max(1, w * h)) : 1;
      this.uniforms.uScale.value = Math.max(0.8, Math.min(this.releasePreview ? 1.6 : 3.5, Math.sqrt(d)));
    }
  }

  _loop = () => {
    this._raf = requestAnimationFrame(this._loop);
    const dt = Math.min(0.05, this.clock.getDelta());
    if (this.screen && !this.screen.classList.contains('is-active')) return;
    this.time += dt;

    // 屏是隐藏状态创建的，显示之后尺寸才有值，这里补一次
    const w = this.canvas.clientWidth, h = this.canvas.clientHeight;
    if (w && h && (w !== this._w || h !== this._h)) this._resize();

    this.uniforms.uTime.value = this.time;
    if (this.group) {
      if (this.kind === 'ground') {
        if (this.releasePreview) {
          // 发布页对齐 LUMEN 参考（offline.html）：居中标本 + 极缓三轴微摆，不踱步不转身
          this.group.position.set(0, 0, 0);
          this.uniforms.uStep.value = this.uniforms.uStride.value = 0;
          this.group.rotation.set(
            this.rotX + Math.sin(this.time * 0.35) * 0.035,
            this.rotY + Math.sin(this.time * 0.29) * 0.10,
            Math.sin(this.time * 0.26) * 0.025
          );
        } else {
          // 详情屏：泛化，所有 ground 都踱步 + 步态；识别腿权重只决定步态权重来源（uCrawl），
          // 不再作为「动不动」的开关，避免识别失败就退化成静止。
          this._walk(dt);
        }
      } else {
        // 翅类统一 3/4 侧视 + 轻微歪头，随时间轻摆（对齐 01-specimen 的机位）
        this.group.rotation.set(
          this.rotX + Math.sin(this.time * 0.29) * 0.10,
          this.rotY + Math.sin(this.time * 0.32) * 0.33,
          -0.18 + Math.sin(this.time * 0.24) * 0.09
        );
      }
    }
    this.renderer.render(this.scene, this.camera);
  };

  _walk(dt) {
    this.walkTime += dt;
    const segment = this.walkTime / 4.5;
    const active = Math.min(1, (segment % 1) * (4.5 / 3.4));
    const ease = active * active * (3 - 2 * active);
    const angle = -0.38 + (Math.floor(segment) + ease) * Math.PI / 2;
    const x = Math.cos(angle) * 0.24;
    const y = Math.sin(angle) * 0.31;
    const advance = Math.hypot(x - this.group.position.x, y - this.group.position.y);
    if (this.walkTime > dt) this.walkDistance += advance;
    this.uniforms.uStep.value = this.walkDistance / 0.18 * Math.PI * 2;
    this.uniforms.uStride.value = Math.sin(active * Math.PI);
    this.group.position.set(x, y, 0);
    this.group.rotation.set(this.rotX, this.rotY, Math.atan2(0.24 * Math.sin(angle), 0.31 * Math.cos(angle)));
  }

  /** 滚轮 / 双指缩放（正交机位专用） */
  zoom(f) {
    if (!this.camera.isOrthographicCamera) return;
    this.camera.zoom = Math.max(0.65, Math.min(3.2, this.camera.zoom * f));
    this.camera.updateProjectionMatrix();
  }

  /** 回到待机姿态（load 后 / 重新进入本屏时调用） */
  reset() {
    this.walkTime = this.walkDistance = 0;
    this.group.position.set(0, 0, 0);
    this.uniforms.uStep.value = this.uniforms.uStride.value = 0;
    this.rotX = this.kind === 'ground' ? 0 : 0.10;
    this.rotY = this.kind === 'ground' ? 0 : -0.22;
    if (this.camera && this.camera.isOrthographicCamera) {
      this.camera.zoom = 1;
      this.camera.updateProjectionMatrix();
    }
  }

  dispose() {
    cancelAnimationFrame(this._raf);
    window.removeEventListener('resize', this._onResize);
    this.renderer.dispose();
  }
}
