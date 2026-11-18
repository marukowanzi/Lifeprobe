/**
 * 标本三维场景：GLB（带动画）→ 放飞时溶成 PLY 点云
 */
import * as THREE from 'three';
import { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js';
import { PLYLoader } from 'three/addons/loaders/PLYLoader.js';

const DEG = Math.PI / 180;

/* ---------------------------------------------------------------- 环境贴图
   自建一个“暗房 + 两盏色光”的环境，让 GLB 的金属壳有反光，又不至于被灯打平 */
function buildEnv(renderer) {
  const scene = new THREE.Scene();
  const geo = new THREE.PlaneGeometry(1, 1);
  const panel = (hex, power, pos, rot, scale) => {
    const mat = new THREE.MeshBasicMaterial({ side: THREE.DoubleSide });
    mat.color.setHex(hex).multiplyScalar(power);
    const mesh = new THREE.Mesh(geo, mat);
    mesh.position.set(...pos);
    mesh.rotation.set(...rot);
    mesh.scale.set(...scale);
    scene.add(mesh);
  };
  // 中性布光：顶光接近白、两侧一暖一冷做体积分离，底部用中性深灰。
  // 之前的 0x8ceab4 薄荷绿面板会把标本边缘染绿，深色甲虫尤其明显。
  panel(0xf7f3ec, 1.5, [0, 3.4, 0], [-Math.PI / 2, 0, 0], [7, 7, 1]);
  panel(0xd6cbbd, 1.15, [-3.2, 0.6, 2.0], [0, Math.PI / 3, 0], [4, 4, 1]);
  panel(0xc9d5e4, 0.85, [3.2, 0.2, -1.6], [0, -Math.PI / 3, 0], [4, 4, 1]);
  panel(0x24262a, 1.2, [0, -2.4, 0], [Math.PI / 2, 0, 0], [9, 9, 1]);
  const pmrem = new THREE.PMREMGenerator(renderer);
  const tex = pmrem.fromScene(scene, 0.03).texture;
  pmrem.dispose();
  geo.dispose();
  return tex;
}

/* ---------------------------------------------------------------- 点云材质 */
const CLOUD_VERT = /* glsl */`
  attribute float aSeed;
  uniform float uTime, uSize, uFly, uPR;
  varying vec3 vColor;
  varying float vAlpha;
  void main() {
    vColor = color;
    vec3 p = position;
    vec3 dir = normalize(p + vec3(0.0001, 0.0001, 0.0001));
    float f = uFly;
    // 放飞：沿法向散开 + 整体上浮
    p += dir * f * (0.55 + aSeed * 1.5);
    p.y += f * (1.1 + aSeed * 2.4);
    p.x += sin(uTime * 0.6 + aSeed * 8.0) * 0.02 * (1.0 + f * 2.0);
    // 平时：轻微呼吸
    p += vec3(0.0, sin(uTime * 0.9 + aSeed * 11.0) * 0.012, 0.0) * (1.0 - f);
    vec4 mv = modelViewMatrix * vec4(p, 1.0);
    gl_PointSize = uSize * uPR * (1.0 + f * 0.35) * (1.0 / max(0.001, -mv.z));
    gl_Position = projectionMatrix * mv;
    vAlpha = mix(1.0, 0.55, f);
  }
`;

const CLOUD_FRAG = /* glsl */`
  uniform float uOpacity;
  varying vec3 vColor;
  varying float vAlpha;
  void main() {
    vec2 d = gl_PointCoord - 0.5;
    float r = length(d);
    if (r > 0.5) discard;
    float a = smoothstep(0.5, 0.06, r);
    gl_FragColor = vec4(vColor, a * uOpacity * vAlpha);
  }
`;

export class SpecimenViewer {
  constructor(canvas, { autoRotate = true } = {}) {
    this.canvas = canvas;
    this.autoRotate = autoRotate;
    this.clock = new THREE.Clock();
    this.rot = { x: 0, y: 0.35, tx: 0, ty: 0.35 };
    this.dragging = false;
    this.vel = 0;
    this.ready = false;
    this.cloud = null;
    this.cloudUrl = '';
    this.model = null;
    this.srcUrl = '';       // 当前载入的是哪一份 GLB，换标本时用来自查
    this.mixer = null;
    this._raf = 0;

    const r = new THREE.WebGLRenderer({ canvas, antialias: true, alpha: true, powerPreference: 'high-performance' });
    r.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    r.outputColorSpace = THREE.SRGBColorSpace;
    r.toneMapping = THREE.ACESFilmicToneMapping;
    r.toneMappingExposure = 0.98;
    this.renderer = r;

    this.scene = new THREE.Scene();
    this.scene.environment = buildEnv(r);

    this.camera = new THREE.PerspectiveCamera(40, 1, 0.1, 100);

    this.group = new THREE.Group();
    this.scene.add(this.group);

    this.key = new THREE.DirectionalLight(0xfdf6ec, 1.5);
    this.key.position.set(3.2, 5, 3.6);
    this.scene.add(this.key);

    this.rim = new THREE.DirectionalLight(0xdbe4f0, 0.75);
    this.rim.position.set(-3, 1.6, -4);
    this.scene.add(this.rim);

    this.fill = new THREE.PointLight(0xe9dccb, 4, 12, 2);
    this.fill.position.set(-1.6, -1.2, 2.2);
    this.scene.add(this.fill);

    this._bindDrag();
    this._resize();
    this._onResize = () => this._resize();
    window.addEventListener('resize', this._onResize);
    this._loop();
  }

  /* ------------------------------------------------------------ 尺寸 */
  _resize() {
    const w = this.canvas.clientWidth || this.canvas.parentElement.clientWidth;
    const h = this.canvas.clientHeight || this.canvas.parentElement.clientHeight;
    if (!w || !h) return;
    this.renderer.setSize(w, h, false);
    this.camera.aspect = w / h;
    this.camera.updateProjectionMatrix();
    this._fit();
  }

  _fit() {
    const target = this.model || this.cloud;
    if (!target) return;
    const box = new THREE.Box3().setFromObject(target);
    const size = box.getSize(new THREE.Vector3());
    const R = Math.max(size.x, size.z, size.y * 1.6) * 0.5 || 1;
    const vFov = this.camera.fov * DEG;
    const hFov = 2 * Math.atan(Math.tan(vFov / 2) * this.camera.aspect);
    const dH = R / Math.tan(hFov / 2);
    const dV = R * 0.72 / Math.tan(vFov / 2);
    const d = Math.max(dH, dV) * 1.02 + 0.35;
    this.dist = d;
    this._placeCamera();
  }

  _placeCamera(extra = 0) {
    const d = (this.dist || 6) + extra;
    this.camera.position.set(0, d * 0.46, d * 0.9);
    this.camera.lookAt(0, 0, 0);
  }

  /* ------------------------------------------------------------ 拖拽 */
  _bindDrag() {
    const c = this.canvas;
    let lastX = 0, lastY = 0;
    const down = (e) => {
      this.dragging = true;
      this.autoRotate = false;
      lastX = e.clientX; lastY = e.clientY;
      c.setPointerCapture && c.setPointerCapture(e.pointerId);
    };
    const move = (e) => {
      if (!this.dragging) return;
      const dx = e.clientX - lastX;
      const dy = e.clientY - lastY;
      lastX = e.clientX; lastY = e.clientY;
      this.rot.ty += dx * 0.0075;
      this.rot.tx = Math.max(-0.55, Math.min(0.55, this.rot.tx + dy * 0.006));
      this.vel = dx * 0.0009;
    };
    const up = () => { this.dragging = false; };
    c.addEventListener('pointerdown', down);
    c.addEventListener('pointermove', move);
    c.addEventListener('pointerup', up);
    c.addEventListener('pointercancel', up);
  }

  /* ------------------------------------------------------------ 加载 */
  async loadGLB(url, opts = {}) {
    // animation 来自 catalog/report：{ scope: 'full'|'partial'|'static', disabled_chains: [] }
    // 绑定压力测试没过的附肢会在后端被标记，这里据此关掉对应关节的待机动画。
    // 同一份 GLB 已经载入过就直接复用，避免每次进屏都重新解析（旧标本则会先被清掉）
    if (this.model && this.srcUrl === url) return this.model;
    const anim = opts.animation || null;
    const gltf = await new GLTFLoader().loadAsync(url);
    const root = gltf.scene;
    root.traverse(o => {
      if (o.isMesh) {
        o.frustumCulled = false;
        const mats = Array.isArray(o.material) ? o.material : [o.material];
        mats.forEach(m => {
          const isWing = /wing/i.test(m.name || '');
          m.envMapIntensity = isWing ? 0.30 : 0.85;
          // 翅膜别互相遮挡，透过去看才有膜的感觉
          if (isWing) {
            m.side = THREE.DoubleSide;
            m.depthWrite = true;
          }
        });
      }
    });
    // 生成模型的中心不一定在原点：先归位，转起来才不偏心，放飞时点云也能重合
    root.updateMatrixWorld(true);
    const box = new THREE.Box3().setFromObject(root);
    if (!box.isEmpty()) {
      const center = box.getCenter(new THREE.Vector3());
      root.position.sub(center);
    }

    // 换下上一只再挂上新的：旧的网格/点云/骨骼动画一并释放，避免显存只涨不落
    this.clearModel();
    this.anim = anim;
    this.model = root;
    this.srcUrl = url;
    this.group.add(root);

    const scope = anim || {};
    const isStatic = scope.scope === 'static' || scope.preset === 'static';

    if (gltf.animations && gltf.animations.length && !isStatic) {
      this.mixer = new THREE.AnimationMixer(root);
      gltf.animations.forEach(clip => {
        const a = this.mixer.clipAction(clip);
        a.setLoop(THREE.LoopRepeat, Infinity);
        a.timeScale = 0.85;
        a.play();
      });
    } else if (!isStatic) {
      this._buildIdle(root);
    } else {
      this.idle = null;
    }
    this._fit();
    this.ready = true;
    return gltf;
  }

  /**
   * GLB 里没有动画时，用程序化 FK 做待机。
   *
   * 一开始幅度只有 1°–3.5°，在一只跨 1 u 的模型上根本看不出来（这也是"绑了骨骼却像没动"
   * 的原因）。现在按三足步态做：L1/R2/L3 与 R1/L2/R3 相位差 π，髋摆动 ±5°、
   * 胫/跗再叠一点抬腿，末端更大（藤鞭感）。总角度仍远低于 validate_rig.py 测过的 15°，
   * 不会把蒙皮拉变形。步频优先用识别结果里的 animation.leg.hz。
   */
  _buildIdle(root) {
    const anim = this.anim || {};
    // 整只静态（绑定没过）就别让它动，和 report/animation.scope 保持一致
    if (anim.scope === 'static') { this.idle = null; return; }

    const gaitHz = (anim.leg && Number(anim.leg.hz)) || 1.15;
    const antHz = (anim.antenna && Number(anim.antenna.hz)) || 1.5;
    // 髋部给足角度（整条腿一起摆，视觉上才明显），远端逐级收敛，避免末端甩成面条
    const SEGMENTS = { coxa: 0.0, femur: 0.34, tibia: 0.68, tarsus: 1.0, tip: 1.25 };
    const AMP = { coxa: 0.130, femur: 0.060, tibia: 0.090, tarsus: 0.070, tip: 0.040 };

    // 后端判定有问题的附肢链（如 leg_R3）整条保持静止，避免蒙皮被拉扯
    const off = (anim.disabled_chains || []).map(n => String(n).toLowerCase());
    const blocked = (name) => {
      const low = name.toLowerCase();
      return off.some(prefix => low === prefix || low.startsWith(prefix + '_'));
    };

    const X = new THREE.Vector3(1, 0, 0);
    const Y = new THREE.Vector3(0, 1, 0);
    const Z = new THREE.Vector3(0, 0, 1);
    const items = [];
    root.traverse(o => {
      if (!o.isBone || blocked(o.name)) return;
      const name = o.name;
      let h = 0;
      for (let i = 0; i < name.length; i++) h = (h * 31 + name.charCodeAt(i)) % 1000;
      const jitter = 1 + (h % 17) / 90;

      // leg_L2_tibia / leg_R1_coxa → 侧别 + 序号决定三足步态相位
      const leg = /^leg_([LR])(\d+)_(coxa|femur|tibia|tarsus|tip)$/i.exec(name);
      if (leg) {
        const side = leg[1].toUpperCase();
        const index = Number(leg[2]);
        const group = (side === 'L' ? index % 2 === 1 : index % 2 === 0) ? 0 : Math.PI;
        const lag = SEGMENTS[leg[3].toLowerCase()] || 0;
        const amp = AMP[leg[3].toLowerCase()] || 0.06;
        items.push({
          bone: o, base: o.quaternion.clone(),
          speed: gaitHz * Math.PI * 2 * jitter,
          phase: group + lag,
          swingAxis: Z, swingAmp: amp,
          liftAxis: X, liftAmp: amp * 0.55
        });
        return;
      }

      if (/^antenna_/i.test(name)) {
        items.push({
          bone: o, base: o.quaternion.clone(),
          speed: antHz * Math.PI * 2 * jitter,
          phase: (h % 628) / 100 + (/[LR](?=\d)/.exec(name)?.[0] === 'L' ? 0 : 1.1),
          swingAxis: X, swingAmp: 0.10,
          liftAxis: Z, liftAmp: 0.05
        });
        return;
      }

      const body = {
        Root_Thorax: { axis: Y, amp: 0.030, hz: gaitHz * 0.5 },
        Head: { axis: Y, amp: 0.055, hz: gaitHz * 0.6 },
        Abdomen: { axis: X, amp: 0.045, hz: (anim.abdomen && Number(anim.abdomen.breath_hz)) || 0.32 }
      }[name];
      if (!body) return;
      items.push({
        bone: o, base: o.quaternion.clone(),
        speed: body.hz * Math.PI * 2,
        phase: (h % 628) / 100,
        swingAxis: body.axis, swingAmp: body.amp,
        liftAxis: null, liftAmp: 0
      });
    });
    this.idle = items.length ? items : null;
    this._idleQ = new THREE.Quaternion();
    this._idleQ2 = new THREE.Quaternion();
  }

  _updateIdle(t) {
    for (const it of this.idle) {
      const w = t * it.speed + it.phase;
      this._idleQ.setFromAxisAngle(it.swingAxis, Math.sin(w) * it.swingAmp);
      it.bone.quaternion.copy(it.base).multiply(this._idleQ);
      if (it.liftAxis && it.liftAmp) {
        // 抬腿只在摆动相的一侧：0 → 峰值 → 0
        this._idleQ2.setFromAxisAngle(it.liftAxis, (0.5 - 0.5 * Math.cos(w)) * it.liftAmp);
        it.bone.quaternion.multiply(this._idleQ2);
      }
    }
  }

  /** 丢掉点云：几何体 + 着色器材质都要显式释放，否则 GPU 上一直留着 */
  _dropCloud() {
    if (!this.cloud) return;
    this.group.remove(this.cloud);
    if (this.cloud.geometry) this.cloud.geometry.dispose();
    if (this.cloud.material) this.cloud.material.dispose();
    this.cloud = null;
    this.cloudUrl = '';
    this.cloudGeoCenter = null;
  }

  /** 清空场景里的标本（换一只 / 销毁 viewer 时用） */
  clearModel() {
    if (this.mixer) {
      this.mixer.stopAllAction();
      this.mixer.uncacheRoot(this.model || this.group);
      this.mixer = null;
    }
    this.idle = null;
    if (this.model) {
      this.group.remove(this.model);
      this.model.traverse(o => {
        if (o.geometry) o.geometry.dispose();
        const ms = o.material ? (Array.isArray(o.material) ? o.material : [o.material]) : [];
        ms.forEach(m => m && m.dispose());
      });
      this.model = null;
    }
    this.srcUrl = '';
    this._dropCloud();
  }

  /** 预加载点云，放飞时不用等 */
  async prepareCloud(url) {
    if (!url) return null;
    if (this.cloud && this.cloudUrl === url) return this.cloud;
    const geo = await new PLYLoader().loadAsync(url);
    geo.computeBoundingBox();
    // 把点云挪到和模型重合的位置
    const center = geo.boundingBox.getCenter(new THREE.Vector3());
    geo.translate(-center.x, -center.y, -center.z);
    const count = geo.attributes.position.count;
    const seeds = new Float32Array(count);
    for (let i = 0; i < count; i++) seeds[i] = Math.random();
    geo.setAttribute('aSeed', new THREE.BufferAttribute(seeds, 1));

    const mat = new THREE.ShaderMaterial({
      uniforms: {
        uTime: { value: 0 },
        uSize: { value: 14 },
        uFly: { value: 0 },
        uOpacity: { value: 0 },
        uPR: { value: Math.min(window.devicePixelRatio || 1, 2) }
      },
      vertexShader: CLOUD_VERT,
      fragmentShader: CLOUD_FRAG,
      transparent: true,
      depthWrite: false,
      vertexColors: true,
      blending: THREE.AdditiveBlending
    });
    const pts = new THREE.Points(geo, mat);
    pts.frustumCulled = false;
    pts.visible = false;
    this._dropCloud();          // 上一只的点云先下掉，别让两套顶点数据同时挂着
    this.cloud = pts;
    this.cloudUrl = url;
    this.cloudGeoCenter = center;
    this.group.add(pts);
    return pts;
  }

  /* ------------------------------------------------------------ 放飞 */
  dissolve(duration = 2600) {
    return new Promise(resolve => {
      const pts = this.cloud;
      if (!pts) { resolve(); return; }
      pts.visible = true;
      this.autoRotate = true;
      // 上一次放飞（比如发布失败后重来）模型是隐藏的，先放回来让动画重新播一遍
      if (this.model) this.model.visible = true;
      const mats = [];
      if (this.model) {
        this.model.traverse(o => {
          if (o.isMesh) {
            const list = Array.isArray(o.material) ? o.material : [o.material];
            list.forEach(m => {
              if (m.userData._op === undefined) m.userData._op = m.opacity;
              m.transparent = true;
              m.depthWrite = false;
              mats.push(m);
            });
          }
        });
      }
      const t0 = performance.now();
      const step = () => {
        const k = Math.min(1, (performance.now() - t0) / duration);
        const e = k < 0.5 ? 2 * k * k : 1 - Math.pow(-2 * k + 2, 2) / 2;
        pts.material.uniforms.uOpacity.value =
          Math.min(1, k * 3.2) * (1 - Math.max(0, (k - 0.55) / 0.45));
        pts.material.uniforms.uFly.value = Math.pow(k, 1.5);
        mats.forEach(m => { m.opacity = Math.max(0, 1 - k * 2.6); });
        this._placeCamera(e * 1.6);
        if (k < 1) requestAnimationFrame(step);
        else { this.model && (this.model.visible = false); resolve(); }
      };
      step();
    });
  }

  /** 回到初始状态（再放一只时用） */
  reset() {
    this.autoRotate = true;
    this.vel = 0;
    if (this.model) {
      this.model.visible = true;
      this.model.traverse(o => {
        if (o.isMesh) {
          const ms = Array.isArray(o.material) ? o.material : [o.material];
          ms.forEach(m => {
            m.opacity = m.userData._op !== undefined ? m.userData._op : 1;
            m.transparent = m.userData._op !== undefined && m.userData._op < 1;
            m.depthWrite = true;
          });
        }
      });
    }
    if (this.cloud) {
      this.cloud.visible = false;
      this.cloud.material.uniforms.uFly.value = 0;
      this.cloud.material.uniforms.uOpacity.value = 0;
    }
    this._placeCamera(0);
  }

  /* ------------------------------------------------------------ 循环 */
  _loop = () => {
    this._raf = requestAnimationFrame(this._loop);
    if (!this.renderer || this._disposed) return;
    const dt = Math.min(0.05, this.clock.getDelta());
    const t = this.clock.elapsedTime;

    if (this.mixer) this.mixer.update(dt);
    else if (this.idle) this._updateIdle(t);

    if (this.autoRotate) this.rot.ty += dt * 0.32;
    this.vel *= 0.92;
    if (!this.dragging) this.rot.ty += this.vel;

    this.rot.x += (this.rot.tx - this.rot.x) * 0.1;
    this.rot.y += (this.rot.ty - this.rot.y) * 0.1;
    this.group.rotation.set(this.rot.x, this.rot.y, 0);
    this.group.position.y = Math.sin(t * 0.7) * 0.045;

    if (this.cloud) this.cloud.material.uniforms.uTime.value = t;

    this.renderer.render(this.scene, this.camera);
  };

  dispose() {
    if (this._disposed) return;
    this._disposed = true;
    cancelAnimationFrame(this._raf);
    window.removeEventListener('resize', this._onResize);
    this.clearModel();
    if (this.scene.environment) this.scene.environment.dispose();
    this.scene.environment = null;
    this.renderer.dispose();
  }
}
