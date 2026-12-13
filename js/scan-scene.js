/**
 * 04 扫描屏：移植 LUMEN scan-particle-arrival-v08 的场景结构
 * - 透明亚克力盒由 6 块玻璃面板拼成（不是单个 BoxGeometry）
 * - 盒体尺寸、机位、点云采样密度全部对齐 assets/final/scan-particle-arrival-v08.html：
 *   合盖扫描时 target (0,0.2,0)、距离 16.7；开盖时 target (0,1.5,-0.15)、距离 19
 * - 点云按「到中心的半径」逐圈显现，配合射线扫描
 * - 盒内标本由透明抠图采样成静止的 2.5D 粒子
 */
import * as THREE from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { loadParticles } from './cutout-particles.js';

const VERT = /* glsl */`
attribute vec3 aColor;
attribute float aSeed;
attribute float aKind;
attribute float aRadius;
attribute float aScatter;
uniform float uTime;
uniform float uProgress;
uniform float uActive;
uniform float uPixel;
uniform float uRadius;
uniform float uStandby;
uniform float uRevealEnabled;
uniform float uFade;
varying vec3 vColor;
varying float vAlpha;
varying float vHot;

void main() {
  float threshold = uProgress * uRadius;
  float reveal = (1.0 - smoothstep(threshold - 0.08, threshold + 0.02, aRadius)) * uRevealEnabled * step(0.000001, uProgress);
  float hot = exp(-pow((aRadius - threshold) * 14.0, 2.0)) * uActive;
  float shimmer = 0.64 + 0.36 * sin(uTime * (1.1 + aSeed * 2.7) + aSeed * 81.0);
  float spark = pow(max(0.0, sin(uTime * (2.3 + aSeed) + aSeed * 321.0)), 20.0);

  vec3 p = position;
  float drift = 0.003 + aScatter * 0.027 + hot * 0.009;
  p += vec3(sin(uTime * 0.83 + aSeed * 76.0), cos(uTime * 0.91 + aSeed * 43.0), sin(uTime * 0.71 + aSeed * 131.0)) * drift;

  vec4 mv = modelViewMatrix * vec4(p, 1.0);
  gl_Position = projectionMatrix * mv;

  float size = mix(1.37, 1.52, aKind) * (1.0 + aScatter * 0.13);
  gl_PointSize = clamp(size * uPixel * (16.0 / -mv.z) * (1.0 + hot * 0.38 + spark * 0.3), 0.8, 5.0);

  float presence = aKind * uStandby * 0.025;
  vAlpha = max(reveal, presence) * shimmer * mix(0.75, 0.68, aKind) * (1.0 - aScatter * 0.48) * uFade;
  vColor = mix(aColor * 1.05, vec3(0.81, 1.0, 0.88), hot * 0.65) + vec3(0.22, 0.3, 0.25) * spark;
  vHot = hot;
}
`;

const FRAG = /* glsl */`
varying vec3 vColor;
varying float vAlpha;
varying float vHot;
void main() {
  float r = length(gl_PointCoord - 0.5);
  if (r > 0.5 || vAlpha < 0.005) discard;
  float core = 1.0 - smoothstep(0.2, 0.5, r);
  gl_FragColor = vec4(vColor + vHot * 0.3, core * vAlpha);
  #include <tonemapping_fragment>
  #include <colorspace_fragment>
}
`;

const CYCLE = 6;         // 扫描循环一圈的时长（秒）
const FADE_IN = 0.18;    // 每圈开头淡入时长（秒）
const FADE_OUT = 0.5;    // 每圈结尾淡出时长（秒）
const REVEAL_RATE = 1 / CYCLE; // 标本显影推进速率：和扫描一圈一样走满 6 秒

const BOX_W = 3.22;
const BOX_D = 3.64;
const BOX_H = 0.48;
/* 机位完全照搬 assets/final/scan-particle-arrival-v08.html 的 setPose：
 * 开盖（openAmount=1）target (0,1.5,-0.15) 距离 19；
 * 合盖（openAmount=0）target (0,0.2,0)    距离 16.7；
 * 中间线性插值，方向和俯角永远不变 —— 盒子的大小、透视、摆位才对得上稿子。 */
const LID_OPEN = -Math.PI * 0.6;
const TARGET_CLOSED = new THREE.Vector3(0, 0.2, 0);
const TARGET_OPEN = new THREE.Vector3(0, 1.5, -0.15);
const DIST_CLOSED = 16.7;
const DIST_OPEN_EXTRA = 2.3;
const FOV = 35;

export class ScanScene {
  constructor(canvas, { onUpdate } = {}) {
    this.canvas = canvas;
    this.screen = canvas.closest('.screen');
    this.onUpdate = onUpdate || (() => {});

    const renderer = new THREE.WebGLRenderer({ canvas, antialias: true, alpha: true });
    renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    renderer.outputColorSpace = THREE.SRGBColorSpace;
    renderer.toneMapping = THREE.ACESFilmicToneMapping;
    renderer.toneMappingExposure = 1;
    this.renderer = renderer;

    this.scene = new THREE.Scene();

    // 相机：方位角固定，target / 距离按合盖状态插值（同参考的 setPose）
    this.viewDir = new THREE.Vector3(4.3, 6.4, 8.6).normalize();
    this.closedTarget = TARGET_CLOSED.clone();
    this.openTarget = TARGET_OPEN.clone();
    this.openAmount = 0;
    this.camera = new THREE.PerspectiveCamera(FOV, 393 / 852, 0.05, 100);
    this.camera.position.copy(this.closedTarget)
      .addScaledVector(this.viewDir, DIST_CLOSED);

    const controls = new OrbitControls(this.camera, canvas);
    controls.target.copy(this.closedTarget);
    controls.enableDamping = true;
    controls.dampingFactor = 0.09;
    controls.enablePan = false;
    controls.minDistance = 8;
    controls.maxDistance = 23;
    controls.minPolarAngle = 0.24;
    controls.maxPolarAngle = 1.47;
    controls.rotateSpeed = 0.4;
    controls.update();
    this.controls = controls;
    this.camera.lookAt(this.closedTarget);

    this.scene.add(new THREE.HemisphereLight(0xdff5e8, 0x111d17, 2));
    const key = new THREE.DirectionalLight(0xf5fff4, 2);
    key.position.set(-3, 7, 6);
    this.scene.add(key);

    // 扫描状态
    this.mode = 'idle';
    this.progress = 0;
    this.targetProgress = 0;
    this.loopT = 0;             // 循环扫描累计时间（秒）
    this.realPct = 0;           // 后端真实进度（0-100，单调增长）
    this.workflowDone = false;  // 工作流 done 是否已到达（到达后完成态才显示 100%）
    this.pendingReveal = false; // 模型已完成，等当前圈播完再显影
    this._revealData = null;
    this._revealResolve = null;
    this._cycleEnd = 0;
    this.time = 0;
    this.previous = performance.now();

    this.points = null;
    this.insectPoints = null;
    this.specimen = null;
    this.specimenFit = 0;
    this._random = (() => {
      let seed = 8192;
      return () => {
        seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0;
        return seed / 4294967296;
      };
    })();

    this._buildBox();
    this._buildRays();
    this._buildPoints(new Float32Array(0), new Float32Array(0), null);
    this._resize();
    this._ro = new ResizeObserver(() => this._resize());
    this._ro.observe(canvas.parentElement || canvas);

    renderer.setAnimationLoop((now) => this._tick(now));
  }

  /* ------------------------------------------------------- 透明亚克力盒 */
  _buildBox() {
    this.glass = new THREE.MeshPhysicalMaterial({
      color: 0xbbd9d0, roughness: 0.16, metalness: 0,
      transparent: true, opacity: 0.075, side: THREE.DoubleSide, depthWrite: false
    });
    this.edgeMat = new THREE.LineBasicMaterial({
      color: 0x94c1af, transparent: true, opacity: 0.42, depthWrite: false
    });

    // 盖子挂在铰链组上：扫描是「已入盒」的下一步，盖子是合上的（openAmount = 0）
    this.lid = new THREE.Group();
    this.lid.position.set(0, BOX_H, -1.78);
    this.lid.rotation.x = LID_OPEN * this.openAmount;
    this.scene.add(this.lid);

    const panels = [];
    const panel = (parent, w, h, d, x, y, z) => {
      const geo = new THREE.BoxGeometry(w, h, d);
      const m = new THREE.Mesh(geo, this.glass);
      m.position.set(x, y, z);
      parent.add(m);
      panels.push(m);
      const e = new THREE.LineSegments(new THREE.EdgesGeometry(geo), this.edgeMat);
      e.position.copy(m.position);
      parent.add(e);
      panels.push(e);
    };

    panel(this.scene, BOX_W, 0.045, BOX_D, 0, 0, 0);         // 底
    panel(this.scene, BOX_W, BOX_H, 0.025, 0, 0.24, 1.8);    // 前
    panel(this.scene, BOX_W, BOX_H, 0.025, 0, 0.24, -1.8);   // 后
    panel(this.scene, 0.025, BOX_H, 3.6, -1.6, 0.24, 0);     // 左
    panel(this.scene, 0.025, BOX_H, 3.6, 1.6, 0.24, 0);      // 右
    panel(this.lid, BOX_W, 0.035, BOX_D, 0, 0, 1.82);        // 盖（绕后沿翻开）

    // 铰链
    for (const x of [-0.95, 0.95]) {
      const hinge = new THREE.Mesh(
        new THREE.CylinderGeometry(0.055, 0.055, 0.23, 10),
        new THREE.MeshBasicMaterial({ color: 0x719b89, transparent: true, opacity: 0.25 })
      );
      hinge.rotation.z = Math.PI / 2;
      hinge.position.set(x, BOX_H, -1.78);
      this.scene.add(hinge);
    }

    this._collectBoxPoints(panels.filter(p => p.isMesh), panels.filter(p => p.isLineSegments));
  }

  /** 盒面/盒边采样成点，扫描时盒体也会被「采集」（密度同参考实现） */
  _collectBoxPoints(meshes, edges) {
    const pos = [];
    const col = [];
    this.scene.updateMatrixWorld(true);

    const rand = this._random;
    for (const mesh of meshes) {
      const g = mesh.geometry;
      const p = g.attributes.position;
      const idx = g.index;
      const tri = idx.count / 3;
      for (let k = 0; k < 10000; k++) {
        const t = Math.floor(rand() * tri) * 3;
        const a = new THREE.Vector3().fromBufferAttribute(p, idx.getX(t));
        const b = new THREE.Vector3().fromBufferAttribute(p, idx.getX(t + 1));
        const c = new THREE.Vector3().fromBufferAttribute(p, idx.getX(t + 2));
        const r = Math.sqrt(rand());
        const u = 1 - r;
        const v = r * (1 - rand());
        // 重心坐标必须是 u + v + w = 1，写成 1-r-v 会把点放大到盒外（原来的撒点 bug）
        a.multiplyScalar(u).addScaledVector(b, v).addScaledVector(c, 1 - u - v)
          .applyMatrix4(mesh.matrixWorld);
        pos.push(a.x, a.y, a.z);
        col.push(0.43, 0.73, 0.64);
      }
    }

    // 边上点更密，并撒一层微散点，透明盖子才有「线框」的质感
    for (const e of edges) {
      const p = e.geometry.attributes.position;
      for (let i = 0; i < p.count; i += 2) {
        const a = new THREE.Vector3().fromBufferAttribute(p, i);
        const b = new THREE.Vector3().fromBufferAttribute(p, i + 1);
        for (let t = 0; t < 1; t += 0.004) {
          const pt = a.clone().lerp(b, t).applyMatrix4(e.matrixWorld);
          pt.add(new THREE.Vector3(rand() - 0.5, rand() - 0.5, rand() - 0.5).multiplyScalar(0.012));
          pos.push(pt.x, pt.y, pt.z);
          col.push(0.68, 0.88, 0.79);
          if (rand() < 0.45) {
            pt.add(new THREE.Vector3(rand() - 0.5, rand() - 0.5, rand() - 0.5).multiplyScalar(0.065));
            pos.push(pt.x, pt.y, pt.z);
            col.push(0.42, 0.68, 0.59);
          }
        }
      }
    }

    this.boxPositions = new Float32Array(pos);
    this.boxColors = new Float32Array(col);
  }

  /* ------------------------------------------------------------ 射线 */
  _buildRays() {
    this.rayOrigin = new THREE.Vector3(-1.1, 2.8, 0.1);
    this.rayCount = 18;
    this.rayPos = new Float32Array(this.rayCount * 6);
    this.rayColor = new Float32Array(this.rayCount * 6);
    const geo = new THREE.BufferGeometry();
    geo.setAttribute('position', new THREE.BufferAttribute(this.rayPos, 3));
    geo.setAttribute('color', new THREE.BufferAttribute(this.rayColor, 3));
    this.rays = new THREE.LineSegments(geo, new THREE.LineBasicMaterial({
      vertexColors: true, transparent: true, opacity: 0.56,
      blending: THREE.AdditiveBlending, depthWrite: false
    }));
    this.rays.visible = false;
    this.scene.add(this.rays);

    const c = document.createElement('canvas');
    c.width = c.height = 64;
    const ctx = c.getContext('2d');
    const g = ctx.createRadialGradient(32, 32, 0, 32, 32, 32);
    g.addColorStop(0, 'rgba(238,255,222,1)');
    g.addColorStop(0.1, 'rgba(214,255,209,0.95)');
    g.addColorStop(0.3, 'rgba(166,231,197,0.25)');
    g.addColorStop(1, 'rgba(135,218,179,0)');
    ctx.fillStyle = g;
    ctx.fillRect(0, 0, 64, 64);

    this.emitter = new THREE.Sprite(new THREE.SpriteMaterial({
      map: new THREE.CanvasTexture(c), transparent: true,
      depthWrite: false, blending: THREE.AdditiveBlending
    }));
    this.emitter.position.copy(this.rayOrigin);
    this.emitter.scale.setScalar(0.35);
    this.emitter.visible = false;
    this.scene.add(this.emitter);

    this.rayBuckets = null;
  }

  /* ------------------------------------------------------------ 点云 */
  _buildPoints(positions, colors, extra) {
    const count = positions.length / 3;
    const seeds = new Float32Array(count);
    const kinds = new Float32Array(count);
    const radii = new Float32Array(count);
    const scatter = new Float32Array(count);

    for (let i = 0; i < count; i++) {
      seeds[i] = Math.random();
      const x = positions[i * 3];
      const y = positions[i * 3 + 1];
      const z = positions[i * 3 + 2];
      radii[i] = Math.sqrt(x * x + (y * 0.6) ** 2 + (z + 0.25) ** 2);
    }
    if (extra && extra.kinds) kinds.set(extra.kinds);
    if (extra && extra.scatter) scatter.set(extra.scatter);

    let maxR = 0;
    for (let i = 0; i < count; i++) maxR = Math.max(maxR, radii[i]);
    maxR += 0.12;

    const geo = new THREE.BufferGeometry();
    geo.setAttribute('position', new THREE.BufferAttribute(positions, 3));
    geo.setAttribute('aColor', new THREE.BufferAttribute(colors, 3));
    geo.setAttribute('aSeed', new THREE.BufferAttribute(seeds, 1));
    geo.setAttribute('aKind', new THREE.BufferAttribute(kinds, 1));
    geo.setAttribute('aRadius', new THREE.BufferAttribute(radii, 1));
    geo.setAttribute('aScatter', new THREE.BufferAttribute(scatter, 1));
    geo.computeBoundingSphere();

    if (!this.points) {
      this.uniforms = {
        uTime: { value: 0 },
        uProgress: { value: 0 },
        uActive: { value: 0 },
        uPixel: { value: Math.min(window.devicePixelRatio || 1, 2) },
        uRadius: { value: maxR },
        uStandby: { value: 1 },
        uRevealEnabled: { value: 0 },
        uFade: { value: 1 }
      };
      this.mat = new THREE.ShaderMaterial({
        uniforms: this.uniforms,
        vertexShader: VERT,
        fragmentShader: FRAG,
        transparent: true,
        depthWrite: false,
        blending: THREE.NormalBlending
      });
      this.points = new THREE.Points(geo, this.mat);
      this.scene.add(this.points);
    } else {
      this.points.geometry.dispose();
      this.points.geometry = geo;
      this.uniforms.uRadius.value = maxR;
    }

    // 按半径分桶，射线从当前扫描半径附近挑点
    this.rayBuckets = Array.from({ length: 180 }, () => []);
    for (let i = 0; i < count; i++) {
      this.rayBuckets[Math.min(179, Math.floor(radii[i] / maxR * 179))].push(i);
    }
    this.radii = radii;
    this.maxR = maxR;
  }

  /* ------------------------------------------------------ 机位（照搬参考 setPose） */
  /**
   * openAmount：1 = 完全开盖，0 = 合盖。
   * 铰链角度、target、距离一起插值 —— 盒子的长宽高不变，
   * 变的是机位，所以透视和摆位跟参考逐帧一致。
   */
  _setPose(openAmount) {
    this.openAmount = openAmount;
    this.lid.rotation.x = LID_OPEN * openAmount;

    const target = this.closedTarget.clone().lerp(this.openTarget, openAmount);
    this.controls.target.copy(target);
    this.camera.position.copy(target)
      .addScaledVector(this.viewDir, DIST_CLOSED + DIST_OPEN_EXTRA * openAmount);
    this.camera.lookAt(target);
    this.controls.update();
  }

  /* ------------------------------------------------------ 对外控制 */
  /** 进入屏：盒子 + 射线开始采集（还没有昆虫点云） */
  begin() {
    this.mode = 'scanning';
    this.progress = 0;
    this.loopT = 0;
    this.targetProgress = 0;
    this.pendingReveal = false;
    this.uniforms.uRevealEnabled.value = 1;
    this.uniforms.uActive.value = 1;
    this.uniforms.uStandby.value = 1;
    this.uniforms.uFade.value = 1;
    // 扫描全程合盖：机位就是参考里的 setPose(0)
    this._setPose(0);
    this.controls.enabled = false;
  }

  /** 抠图就绪后采样成 2.5D 粒子，等当前这圈完整播完再显影 */
  revealCutout(url, { kind, layout }) {
    if (!url) return Promise.reject(new Error('Scan produced no transparent cutout'));
    return this._prepareSpecimen(url, { kind, layout }).then((prepared) => {
      if (this.mode === 'scanning') {
        // 模型已完成但正在循环扫描：挂起，等当前圈走完（不掐断）再显影
        this._revealData = prepared;
        this.pendingReveal = true;
        this._cycleEnd = Math.ceil(this.loopT / CYCLE) * CYCLE;
        return new Promise((resolve) => { this._revealResolve = resolve; });
      }
      // 不在扫描中（例如已复位）：直接进入显影
      this._startReveal(prepared);
      return Promise.resolve();
    });
  }

  async _prepareSpecimen(url, { kind, layout }) {
    const data = await loadParticles(url, {
      kind, layout, alignWings: kind === 'winged',
      maxPoints: 62000, maxSide: 540, fillDensity: true, requireTransparency: true,
      artistic: true
    });
    const color = new THREE.Color();
    for (let i = 0; i < data.count; i++) {
      const offset = i * 3;
      const lift = 0.08 + 0.08 * data.edges[i];
      color.setRGB(
        lift + (1 - lift) * data.colors[offset],
        lift + (1 - lift) * data.colors[offset + 1],
        lift + (1 - lift) * data.colors[offset + 2],
        THREE.SRGBColorSpace
      );
      color.toArray(data.colors, offset);
    }
    const geometry = new THREE.BufferGeometry();
    geometry.setAttribute('position', new THREE.BufferAttribute(data.positions, 3));
    geometry.setAttribute('color', new THREE.BufferAttribute(data.colors, 3));
    const mat = new THREE.PointsMaterial({
      size: 0.021, vertexColors: true, toneMapped: false, transparent: true
    });
    mat.opacity = 0;
    const points = new THREE.Points(geometry, mat);
    points.rotation.x = -Math.PI / 2;

    const holder = new THREE.Group();
    holder.add(points);
    const bounds = new THREE.Box3().setFromObject(points, true);
    const size = bounds.getSize(new THREE.Vector3());
    const center = bounds.getCenter(new THREE.Vector3());
    points.position.set(-center.x, -bounds.min.y, -center.z);
    holder.position.y = 0.04;
    const specimenFit = Math.min(BOX_W * 0.64 / Math.max(size.x, 0.01),
      BOX_D * 0.65 / Math.max(size.z, 0.01), BOX_H * 0.83 / Math.max(size.y, 0.01));
    return { holder, specimenFit };
  }

  /** 真正把标本放进观察盒，开始一次性显影（播完即停在完成态） */
  _startReveal({ holder, specimenFit }) {
    this._disposeSpecimen();
    this.specimen = holder;
    holder.scale.setScalar(specimenFit);
    this.scene.add(holder);
    this.specimenFit = specimenFit;
    this.progress = 0;
    this.targetProgress = 1;
    this.mode = 'reveal';
    this.pendingReveal = false;
    this._revealData = null;
    this.uniforms.uFade.value = 1;
    if (this._revealResolve) {
      this._revealResolve();
      this._revealResolve = null;
    }
  }

  _disposeSpecimen() {
    if (!this.specimen) return;
    this.scene.remove(this.specimen);
    const [points] = this.specimen.children;
    points.geometry.dispose();
    points.material.dispose();
    this.specimen = null;
  }

  reset() {
    this.mode = 'idle';
    this.progress = 0;
    this.targetProgress = 0;
    this.loopT = 0;
    this.realPct = 0;
    this.workflowDone = false;
    this.pendingReveal = false;
    this._revealData = null;
    this._cycleEnd = 0;
    if (this._revealResolve) {
      this._revealResolve();
      this._revealResolve = null;
    }
    if (this.uniforms) {
      this.uniforms.uProgress.value = 0;
      this.uniforms.uRevealEnabled.value = 0;
      this.uniforms.uActive.value = 0;
      this.uniforms.uStandby.value = 1;
      this.uniforms.uFade.value = 1;
    }
    // 机位回到合盖那一套
    this._setPose(0);
    // 上一轮的标本一并清掉
    this._disposeSpecimen();
    if (this.boxPositions) {
      const n = this.boxPositions.length / 3;
      this._buildPoints(this.boxPositions, this.boxColors, {
        kinds: new Float32Array(n).fill(1),
        scatter: new Float32Array(n).fill(0.12)
      });
    }
    this.controls.enabled = false;
  }

  _resize() {
    const el = this.canvas.parentElement || this.canvas;
    const w = el.clientWidth || 1;
    const h = el.clientHeight || 1;
    this.renderer.setSize(w, h, false);
    this.camera.aspect = w / h;
    this.camera.updateProjectionMatrix();
  }

  _tick(now) {
    const dt = Math.min((now - this.previous) / 1000, 0.08);
    this.previous = now;
    if (this.screen && !this.screen.classList.contains('is-active')) return;
    this.time += dt;

    if (this.mode === 'scanning') {
      // 循环扫描：每 CYCLE 秒一圈，圈末淡出、新圈淡入重扫，直到模型完成
      this.loopT += dt;
      this.progress = (this.loopT % CYCLE) / CYCLE;
      const ph = this.progress;
      let fade = 1;
      const inEnd = FADE_IN / CYCLE;
      const outStart = 1 - FADE_OUT / CYCLE;
      if (ph < inEnd) fade = ph / inEnd;
      else if (ph > outStart) fade = Math.max(0, 1 - (ph - outStart) / (FADE_OUT / CYCLE));
      this.uniforms.uFade.value = fade;
      // 模型已就绪且当前这圈完整播完 → 进入一次性显影
      if (this.pendingReveal && this.loopT >= this._cycleEnd) {
        this._startReveal(this._revealData);
      }
    } else if (this.mode === 'reveal') {
      this.progress = Math.min(1, this.progress + dt * REVEAL_RATE);
      if (this.progress >= 1) {
        this.mode = 'complete';
        // 机位全程不动：扫完还是同一个大小、同一个角度，只是开放拖动
        this.controls.enabled = true;
      }
    }

    const scanning = this.mode === 'scanning' || this.mode === 'reveal';
    const standby = this.mode === 'idle';
    // 标本固定最终大小，靠透明度逐渐显现（不是从 0 放大）
    if (this.specimen) {
      const t = this.mode === 'complete' ? 1 : Math.max(0, Math.min(1, this.progress));
      const e = 1 - Math.pow(1 - t, 3);
      const [pts] = this.specimen.children;
      if (pts && pts.material) pts.material.opacity = e;
    }
    this.uniforms.uTime.value = this.time;
    this.uniforms.uProgress.value = this.progress;
    this.uniforms.uActive.value = scanning ? 1 : 0;
    this.uniforms.uRevealEnabled.value = (scanning || this.mode === 'complete') ? 1 : 0;
    this.uniforms.uStandby.value = standby ? 1 : 0;
    if (this.mode !== 'scanning') this.uniforms.uFade.value = 1;
    // 扫描中实心玻璃让位给点云（同参考：standby .075/.42 → 扫描 .026/.025）
    this.glass.opacity = standby ? 0.075 : 0.026;
    this.edgeMat.opacity = standby ? 0.42 : 0.025;

    this._updateRays();
    this.controls.update();
    this.renderer.render(this.scene, this.camera);

    // 百分比只跟后端真实进度走（单调增长）；done 到达后完成态才补到 100
    const pct = (this.mode === 'complete' && this.workflowDone) ? 100 : this.realPct;
    if (this._lastPhase !== this.mode || this._lastPct !== pct) {
      this._lastPhase = this.mode;
      this._lastPct = pct;
      this.onUpdate({ phase: this.mode, progress: this.progress, pct });
    }
  }

  /** 后端真实进度（0-100），只允许单调增长 */
  setProgress(p) {
    const v = Math.max(0, Math.min(100, Math.round(p)));
    if (v >= this.realPct) this.realPct = v;
  }

  /** 工作流 done 已到达：此后完成态才补到 100% */
  setDone() {
    this.workflowDone = true;
  }

  _updateRays() {
    if (!this.rayBuckets) return;
    const scanning = this.mode === 'scanning' || this.mode === 'reveal';
    const bucket = Math.min(179, Math.floor(this.progress * 179));
    let candidates = [];
    for (let d = -2; d <= 2; d++) {
      const b = this.rayBuckets[bucket + d];
      if (b) candidates = candidates.concat(b);
    }

    this.rays.visible = scanning && candidates.length > 0;
    this.emitter.visible = scanning;
    if (!this.rays.visible) return;

    const posAttr = this.points.geometry.attributes.position;
    for (let i = 0; i < this.rayCount; i++) {
      const id = candidates[Math.floor(this._random() * candidates.length)];
      const j = i * 6;
      this.rayOrigin.toArray(this.rayPos, j);
      this.rayPos[j + 3] = posAttr.getX(id);
      this.rayPos[j + 4] = posAttr.getY(id);
      this.rayPos[j + 5] = posAttr.getZ(id);
      this.rayColor.set([0.13, 0.18, 0.13, 0.58 + (i % 3) * 0.07, 0.75, 0.57 + (i % 2) * 0.12], j);
    }
    this.rays.geometry.attributes.position.needsUpdate = true;
    this.rays.geometry.attributes.color.needsUpdate = true;
    this.rays.geometry.computeBoundingSphere();
  }

  dispose() {
    this.renderer.setAnimationLoop(null);
    if (this._ro) this._ro.disconnect();
    this.scene.traverse((o) => {
      if (o.geometry) o.geometry.dispose();
      if (o.material) {
        if (o.material.map) o.material.map.dispose();
        o.material.dispose();
      }
    });
    this.renderer.dispose();
  }
}
