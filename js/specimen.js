/**
 * 标本三维场景：GLB（带动画）在灯箱上展示
 */
import * as THREE from 'three';
import { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js';
import { stagePoint } from './viewport.js';
import { IDLE_PRESET, IDLE_LEG } from './idle-preset.js';
import {
  loadEnclosureGeometry,
  createLightbox,
  raycastSurface,
  normalBasis,
  seatOnSurface,
  seatOnSurfaceApprox,
  pickLandingPoint,
} from './lightbox.js';

const DEG = Math.PI / 180;

/* 灯箱几何在 05 / 07 两个 viewer 之间共用一份，别重复下载 5.7MB */
let enclosurePromise = null;
function loadEnclosureOnce() {
  if (!enclosurePromise) {
    enclosurePromise = loadEnclosureGeometry()
      .then((r) => r.geometry)
      .catch((e) => {
        console.warn('[specimen] failed to load enclosure geometry, showing specimen in place', e);
        enclosurePromise = null;
        return null;
      });
  }
  return enclosurePromise;
}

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

export class SpecimenViewer {
  constructor(canvas, { autoRotate = false, lightbox = true } = {}) {
    this.canvas = canvas;
    this.screen = canvas.closest('.screen');
    this.dialog = canvas.closest('.modal');
    this.autoRotate = autoRotate;
    this.clock = new THREE.Clock();
    // 参考稿里场景本身不转，方位感全靠相机（normalize(-0.4,1.8,1)）给出；
    // 灯箱场景因此不再额外偏航。纯标本 viewer 保留 0.35 的初始偏转更好看。
    const yaw0 = lightbox ? 0 : 0.35;
    this.rot = { x: 0, y: yaw0, tx: 0, ty: yaw0 };
    this.dragging = false;
    this.allowDrag = true;    // 发布屏这类「只展示」的屏把它关掉：拖不动
    this.vel = 0;
    this.ready = false;
    this.model = null;
    this.srcUrl = '';       // 当前载入的是哪一份 GLB，换标本时用来自查
    this._animKey = '';     // 缓存用的动画配置指纹，变了就重新装配动画
    this.mixer = null;
    this._raf = 0;
    this.lightboxOn = lightbox;   // 标本是否要依附在灯箱上
    this.lightbox = null;         // { group, surface, depth }
    this.seatAnchor = null;       // 按表面法线摆好的锚点
    this.seatPose = null;         // 锚点里的模型容器（+Z 朝外）
    this.contact = null;          // 贴合结果，调试用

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

    // 灯箱里不点灯：原先这盏 fill 点光和箱内三盏补光会把纱面照得发白，
    // 现在只留两盏方向光给标本塑形，纱面保持原有材质不受影响。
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
    const vFov = this.camera.fov * DEG;
    const hFov = 2 * Math.atan(Math.tan(vFov / 2) * this.camera.aspect);

    // 有灯箱时直接用参考稿的机位距离：视线中心在箱面左侧的留白处，
    // 距离很近，标本因此在画面里占得很大，灯箱沉向右侧
    if (this.lightbox && this._lbScale) {
      this.dist = 4.5 * this._lbScale;
      this._placeCamera();
      return;
    }

    const target = this.model;
    if (!target) return;
    const box = new THREE.Box3().setFromObject(target);
    const size = box.getSize(new THREE.Vector3());
    const R = Math.max(size.x, size.z, size.y * 1.6) * 0.5 || 1;
    const dH = R / Math.tan(hFov / 2);
    const dV = R * 0.72 / Math.tan(vFov / 2);
    const d = Math.max(dH, dV) * 1.02 + 0.35;
    this.dist = d;
    this._placeCamera();
  }

  _placeCamera(extra = 0) {
    const d = (this.dist || 6) + extra;
    // 灯箱机位：轻微俯视（约 18°）+ 相机偏左约 28°，
    // 箱体直立、略带侧转地沉向画面右侧，不至于太正对
    const tilt = this.lightbox ? 0.309 : 0.46;
    const depth = this.lightbox ? 0.829 : 0.9;
    const side = this.lightbox ? -0.443 : 0;
    this.camera.position.set(d * side, d * tilt, d * depth);
    this.camera.lookAt(0, 0, 0);
  }

  /* ------------------------------------------------------------ 拖拽 */
  _bindDrag() {
    const c = this.canvas;
    let last = { x: 0, y: 0 };
    const down = (e) => {
      if (this.allowDrag === false) return;
      this.dragging = true;
      this.autoRotate = false;
      last = stagePoint(e);
      c.setPointerCapture && c.setPointerCapture(e.pointerId);
    };
    const move = (e) => {
      if (!this.dragging) return;
      // 桌面横屏画布转了 90°，位移按画布坐标系算才跟手
      const p = stagePoint(e);
      const dx = p.x - last.x;
      const dy = p.y - last.y;
      last = p;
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

  /** 外部驱动旋转（键盘 WASD 用）：dx 水平、dy 俯仰，效果和拖一下鼠标一样 */
  rotateBy(dx, dy) {
    if (!dx && !dy) return;
    this.autoRotate = false;
    this.dragging = false;
    this.vel = 0;
    this.rot.ty += dx;
    this.rot.tx = Math.max(-0.55, Math.min(0.55, this.rot.tx + dy));
  }

  /* ------------------------------------------------------------ 加载 */
  async loadGLB(url, opts = {}) {
    // animation 来自 catalog/report：{ scope: 'full'|'partial'|'static', disabled_chains: [] }
    // 绑定压力测试没过的附肢会在后端被标记，这里据此关掉对应关节的待机动画。
    // 同一份 GLB + 同一套动画配置已载入过就直接复用，避免每次进屏都重新解析；
    // 动画配置（scope / disabled_chains / kind）变了则视为不同，重新走一遍装配。
    const animKey = JSON.stringify(opts.animation || null) + '|' + (opts.kind || '');
    if (this.model && this.srcUrl === url && this._animKey === animKey) return this.model;
    const anim = opts.animation || null;
    const gltf = await new GLTFLoader().loadAsync(url);
    const root = gltf.scene;
    const demoMoth = opts.kind === 'winged' && gltf.asset?.generator === 'life-probe asset-forge';
    if (demoMoth) {
      // 内置回放模型的头朝 +X、翅面朝 +Y。转到灯箱使用的坐标系。
      root.quaternion.setFromRotationMatrix(new THREE.Matrix4().makeBasis(
        new THREE.Vector3(0, 1, 0), new THREE.Vector3(0, 0, 1), new THREE.Vector3(1, 0, 0)
      ));
    }
    root.traverse(o => {
      if (o.isMesh) {
        o.frustumCulled = false;
        const mats = Array.isArray(o.material) ? o.material : [o.material];
        mats.forEach(m => {
          const isWing = /wing/i.test(m.name || '');
          m.envMapIntensity = isWing ? 0.30 : 0.85;
          // Blender 的 glTF 导出把 metalness 默认成 1：全金属表面不吃灯光、
          // 只反射环境贴图，整只标本会被亮环境烤成一片白（点云取色跟着全白）。
          // 昆虫是介质材质，压回低金属度让 baseColor 贴图本色出来
          if (m.metalness !== undefined && m.metalness > 0.5) m.metalness = 0.1;
          // 翅膜别互相遮挡，透过去看才有膜的感觉
          if (isWing) {
            m.side = THREE.DoubleSide;
            m.depthWrite = true;
            if (demoMoth) {
              m.color.set(m.name === 'wing_fore' ? 0x9ec779 : 0x709957);
              m.emissive.set(0x192510);
            }
          }
        });
      }
    });
    // 生成模型的中心不一定在原点：先归位，转起来才不偏心
    root.updateMatrixWorld(true);
    const box = new THREE.Box3().setFromObject(root);
    if (!box.isEmpty()) {
      const center = box.getCenter(new THREE.Vector3());
      root.position.sub(center);
    }

    // 换下上一只再挂上新的：旧的网格/骨骼动画一并释放，避免显存只涨不落
    this.clearModel();
    this.anim = anim;
    this.model = root;
    this.srcUrl = url;
    this._animKey = animKey;
    // 头方向（模型本地坐标里 Head→Abdomen 的单位向量），贴灯箱时用来摆正头尾
    this.headAxis = Array.isArray(opts.headAxis) && opts.headAxis.length === 3 ? opts.headAxis : null;
    // 灯箱几何就位要几百毫秒：期间模型还没取景，先别让它入画，
    // 否则会闪几帧未取景的褐色大特写
    root.visible = !this.lightboxOn;
    this.group.add(root);

    // 每次生成 / 换一只，都把它按表面法线贴到灯箱上
    if (this.lightboxOn) {
      try { await this._seatOnLightbox(); }
      catch (e) { console.warn('[specimen] seating failed, showing specimen in place', e); }
      if (this.model) this.model.visible = true;   // 贴好、取好景再露面
    }

    const scope = anim || {};
    const isStatic = scope.scope === 'static';

    // 翅膀链被禁用（不做扇动）时按无翅处理：走呼吸/足/触角待机，翅膀保持静止
    const wingDisabled = (scope.disabled_chains || []).some(n => /^wing/i.test(String(n)));
    const winged = opts.kind === 'winged' && !wingDisabled;
    const clips = gltf.animations || [];
    // 有翅优先找扇动剪辑；模型里没烘焙翅膀时退回呼吸待机，别整只僵住
    let pattern = winged ? /^wings$|wingbeat/i : /breath/i;
    let sourceClip = clips.find(a => pattern.test(a.name || ''));
    if (!sourceClip && winged) {
      pattern = /breath/i;
      sourceClip = clips.find(a => pattern.test(a.name || ''));
    }
    const disabled = (scope.disabled_chains || []).map(name => name.toLowerCase());
    const tracks = sourceClip?.tracks.filter(track => {
      const joint = track.name.split('.')[0].toLowerCase();
      return !disabled.some(name => joint === name || joint.startsWith(name + '_'));
    });
    // 被禁的链在轨道层保持静止，过滤后剩下的关节是安全的：
    // 即便 scope=static（部分链验证没过）也照播剩余待机，而不是整只静止
    const wingClip = winged && /^wings$|wingbeat/i.test(sourceClip?.name || '');
    if (tracks?.length) {
      this.mixer = new THREE.AnimationMixer(root);
      const clip = new THREE.AnimationClip(sourceClip.name, sourceClip.duration, tracks);
      const action = this.mixer.clipAction(clip);
      action.setLoop(THREE.LoopRepeat, Infinity);
      if (wingClip) action.setDuration(2.8).setEffectiveWeight(0.28);
      else action.setEffectiveTimeScale(0.8);
      action.play();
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
   * 把当前标本放到灯箱表面上：
   * 从正前方打一条射线拿到接触点 + 外法线，用「Z 轴朝外」的正交基摆好，
   * 再按底面投影把模型抬出表面一点点，保证不穿面。
   */
  async _seatOnLightbox() {
    if (!this.model) return null;
    const geometry = await loadEnclosureOnce();
    if (!geometry) return null;

    if (!this.lightbox) {
      // 薄纱半透：标本转到背面时也能透过去看见，不会被整片挡死。
      // 透明度压到 0.7：纱面更实、织纹看得清，但背面仍然透得出标本。
      const box = createLightbox(geometry, {
        renderer: this.renderer,
        opacity: 0.7,
        depthPrepass: false,
        depthWrite: false,
      });
      const mat = box.surface.material;
      if (mat) mat.userData.baseOpacity = mat.opacity;   // 记下初始透明度，换标本时按它复原
      this.lightbox = box;
      this.group.add(box.group);
    }
    // 换标本时箱体可能被收起过，先请回来
    this.lightbox.group.visible = true;
    const gauze = this.lightbox.surface.material;
    if (gauze && gauze.userData.baseOpacity !== undefined) gauze.opacity = gauze.userData.baseOpacity;

    // 照着参考稿的比例：标本约占箱面宽 40%（箱宽 ≈ 2.5 倍标本翼展）
    const size = new THREE.Box3().setFromObject(this.model, true).getSize(new THREE.Vector3());
    const span = Math.max(size.x, size.y, size.z) || 1;
    const s = span * 0.77;
    this._lbScale = s;
    const lb = this.lightbox.group;
    lb.scale.setScalar(s);
    // 参考稿的视线中心 (-0.2, 2.42, 0.1)·s 落回 group 原点：
    // 旋转就绕着标本转，构图上灯箱沉向画面右侧、字段留在四角
    lb.position.set(0.2 * s, -2.42 * s, -0.1 * s);
    lb.updateMatrixWorld(true);

    // group 可能已带旋转（自动旋转 / 拖拽），命中点要在世界 ↔ group 局部之间换算，
    // 保证无论转到哪儿都贴在同一块箱面上。
    this.group.updateMatrixWorld(true);
    const gM = this.group.matrixWorld;
    const gInv = new THREE.Matrix4().copy(gM).invert();

    // 取景相机：与 _placeCamera 完全一致（抬 18°、偏左 28°、距离 4.5s），
    // 拿它来判「落点在屏幕上好不好」—— 落点必须按屏幕选，否则屏幕一窄
    // 标本就被顶到布面边缘、半个身子出画，看着像浮在布前面。
    const frameCam = this.camera.clone();
    const frameDist = 4.5 * s;
    frameCam.position.set(frameDist * -0.443, frameDist * 0.309, frameDist * 0.829);
    frameCam.lookAt(0, 0, 0);
    frameCam.updateMatrixWorld(true);

    // 足迹：标本在屏幕上占多大，落点周围就得有多大一片实心布面
    const halfNdcY = (0.5 * Math.max(size.x, size.y)) / (frameDist * Math.tan(THREE.MathUtils.degToRad(frameCam.fov / 2)));
    const halfNdcX = halfNdcY / Math.max(0.2, frameCam.aspect);

    // 目标构图点：略偏右、略偏下（NDC，0/0 是画面正中）
    const target = { x: 0.14, y: -0.12 };
    const landing = pickLandingPoint(this.lightbox.surface, {
      camera: frameCam,
      target,
      footprint: Math.min(0.14, 0.3 * halfNdcX),
      grid: 15,
      safe: 0.44,
    });
    // 选不出就退回参考稿的固定取位（旧行为，至少不会贴到箱外）
    const hit = landing || (() => {
      const origin = new THREE.Vector3(0.2 * s, -0.42 * s, 4.9 * s).applyMatrix4(gM);
      const dir = new THREE.Vector3(0, 0, -1).transformDirection(gM);
      return raycastSurface(this.lightbox.surface, origin, dir);
    })();
    if (!hit) return null;
    this.landing = landing ? { ndc: landing.ndc, supported: landing.supported, ring: landing.ring } : null;
    hit.point.applyMatrix4(gInv);
    hit.normal.transformDirection(gInv);

    if (this.seatAnchor) { this.seatAnchor.removeFromParent(); this.seatAnchor = null; }

    const frame = normalBasis(hit.normal);
    const anchor = new THREE.Group();
    anchor.position.copy(hit.point);
    // 取景点的箱面恰好平坦正对，甲虫会显得太「正」：
    // 绕箱面竖直轴再带一点侧转（约 20°），像参考稿里随褶皱自然偏斜的样子
    const sideSpin = new THREE.Quaternion().setFromAxisAngle(new THREE.Vector3(0, 1, 0), 0.35);
    anchor.quaternion.copy(frame.quaternion).multiply(sideSpin);
    this.group.add(anchor);

    const pose = new THREE.Group();
    pose.add(this.model);            // add 会自动把它从 group 上摘下来
    // 头方向对齐：把模型本地坐标里 Head→Abdomen 的向量转到贴面上方，
    // 任意朝向生成的 GLB 趴上去头都朝同一个方向；没有该字段就不强转
    if (this.headAxis) {
      const head = new THREE.Vector3(this.headAxis[0], this.headAxis[1], this.headAxis[2])
        .normalize().applyQuaternion(this.model.quaternion);
      if (head.lengthSq() > 0.5) {
        pose.quaternion.copy(new THREE.Quaternion().setFromUnitVectors(head, new THREE.Vector3(0, 1, 0)));
      }
    }
    anchor.add(pose);
    anchor.updateMatrixWorld(true);

    // 把模型的实际中心搬到锚点上。
    // loadGLB 里是用 setFromObject(root)（非精确）居中过一次，骨骼网格按绑定姿态
    // 估出来的包围盒跟实际画出来的那坨差得不少——展翅蛾实测中心偏出 0.3 NDC，
    // 等于把整只甩到纱面边缘外，看着就是「悬空」。这里按精确包围盒重算并搬回来。
    {
      const inv = anchor.matrixWorld.clone().invert();
      const box = new THREE.Box3().setFromObject(pose, true).applyMatrix4(inv);
      if (!box.isEmpty()) {
        pose.position.x -= (box.min.x + box.max.x) / 2;
        pose.position.y -= (box.min.y + box.max.y) / 2;
        anchor.updateMatrixWorld(true);
      }
    }

    this.seatAnchor = anchor;
    this.seatPose = pose;
    // 贴面改走精确版：按「每个顶点正下方的布面」算最小间隙。
    // 之前用的近似版是从模型顶部往布上打 16 条射线，把足迹上方鼓起的褶皱也当成
    // 落脚面，抬升量偏大——甲虫实测悬空 0.11，比 clearance 大五倍。
    // 精确版采样上限压到 6000 点（几十毫秒，只在换标本时跑）；
    // 万一足迹落在布外、一个采样点都投影不到，再退回近似版保底。
    const seat = () => {
      try {
        return seatOnSurface(this.lightbox.surface, anchor, pose, this.model, span * 0.02, 6000);
      } catch (e) {
        return seatOnSurfaceApprox(this.lightbox.surface, anchor, pose, { clearance: span * 0.02, grid: 10 });
      }
    };
    this.contact = seat();

    // 投影校正：锚点贴在布面上，但模型有厚度（大蚕蛾重心离布面 0.41，
    // 而它总共才 0.64 厚），相机又近又偏，这截厚度在屏幕上会被放大成
    // 0.29 NDC 的横向位移，身子就整只甩到布面轮廓外面——看着像悬空。
    // 这里按「实际投影中心 vs 目标点」的误差，把锚点沿布面滑回去，两趟收敛。
    this._correctSeating(anchor, pose, frameCam, target, gInv, sideSpin, seat);

    return this.contact;
  }

  /**
   * 把「模型投到屏幕上的位置」拉到目标点。
   *
   * 只认屏幕误差，不认模型是什么：甲虫偏 0.02、大蚕蛾偏 0.29，同一套代码都收得回来。
   * 每趟：算投影误差 → 往误差方向重打一条射线落在布面上 → 重新居中 → 重新贴面。
   */
  _correctSeating(anchor, pose, camera, target, gInv, sideSpin, seat) {
    const ndc = new THREE.Vector2();
    const ray = new THREE.Raycaster();
    for (let pass = 0; pass < 2; pass++) {
      const box = new THREE.Box3().setFromObject(pose, true);
      if (box.isEmpty()) return;
      const center = box.getCenter(new THREE.Vector3()).project(camera);
      const dx = target.x - center.x;
      const dy = target.y - center.y;
      if (Math.hypot(dx, dy) < 0.02) return;         // 收够就停，别来回抖

      const here = anchor.getWorldPosition(new THREE.Vector3()).project(camera);
      // 一步挪到位；布不够大时按 1 → 1/2 → 1/4 退让，能挪多少挪多少，
      // 总比整只挂在轮廓外强
      let next = null;
      for (const scale of [1, 0.5, 0.25]) {
        ray.setFromCamera(ndc.set(here.x + dx * scale, here.y + dy * scale), camera);
        next = ray.intersectObject(this.lightbox.surface, false)[0];
        if (next) break;
      }
      if (!next) return;                              // 那一片都没有布面，保持原样

      const normal = next.face.normal.clone().transformDirection(this.lightbox.surface.matrixWorld).normalize();
      if (normal.dot(ray.ray.direction) > 0) normal.negate();
      anchor.position.copy(next.point.clone().applyMatrix4(gInv));
      anchor.quaternion.copy(normalBasis(normal.transformDirection(gInv)).quaternion).multiply(sideSpin);
      anchor.updateMatrixWorld(true);

      // 落点变了、朝向也变了，模型要按新锚点重新对中 + 重新贴面
      const inv = anchor.matrixWorld.clone().invert();
      const local = new THREE.Box3().setFromObject(pose, true).applyMatrix4(inv);
      if (!local.isEmpty()) {
        pose.position.x -= (local.min.x + local.max.x) / 2;
        pose.position.y -= (local.min.y + local.max.y) / 2;
        anchor.updateMatrixWorld(true);
      }
      this.contact = seat();
      anchor.updateMatrixWorld(true);
    }
  }

  /**
   * GLB 里没有动画时，用程序化 FK 做待机。
   *
   * 现在是「轻微呼吸」：腿整条不动（三足步态在小屏上像在踏步），
   * 只有触角、头、胸、腹极小幅慢摆 —— 具体幅度/频率全在 js/idle-preset.js，
   * 改一处全站生效。
   */
  _buildIdle(root) {
    const anim = this.anim || {};
    // 整只静态（绑定没过）就别让它动，和 report/animation.scope 保持一致
    if (anim.scope === 'static') { this.idle = null; return; }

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

      // 腿：Tripo 命名 tripo::0_Left_Limb_1 → 侧别 + 序号决定三足步态相位
      const legTripo = /^tripo::(\d+)_(Left|Right)_Limb_(\d+)$/i.exec(name);
      if (legTripo) {
        if (!IDLE_PRESET.legs.enabled) return;   // 默认不做步态：腿保持绑定时的姿态
        const side = legTripo[2].toLowerCase() === 'left' ? 'L' : 'R';
        const index = Number(legTripo[1]);
        const segName = ['coxa', 'femur', 'tibia', 'tarsus', 'tip'][Number(legTripo[3])] || 'femur';
        const group = (side === 'L' ? index % 2 === 1 : index % 2 === 0) ? 0 : Math.PI;
        const lag = IDLE_LEG.segments[segName] || 0;
        const amp = IDLE_LEG.amp[segName] || 0.06;
        items.push({
          bone: o, base: o.quaternion.clone(),
          speed: 1.15 * Math.PI * 2 * jitter,
          phase: group + lag,
          swingAxis: Z, swingAmp: amp,
          liftAxis: X, liftAmp: amp * 0.55
        });
        return;
      }

      // Tripo hexapod 命名：胸（Spine_0）/ 头（Head_0）/ 腹（Tail_0）
      const body = {
        'tripo::Spine_0': { axis: Y, ...IDLE_PRESET.thorax },
        'tripo::Head_0': { axis: Y, ...IDLE_PRESET.head },
        'tripo::Tail_0': { axis: X, ...IDLE_PRESET.abdomen }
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
    // 锚点连同里面的 pose 一起丢掉，灯箱本身留着给下一只继续用
    if (this.seatAnchor) {
      this.seatAnchor.removeFromParent();
      this.seatAnchor = null;
      this.seatPose = null;
      this.contact = null;
    }
    this.srcUrl = '';
  }

  /* ------------------------------------------------------------ 循环 */
  _loop = () => {
    this._raf = requestAnimationFrame(this._loop);
    if (!this.renderer || this._disposed) return;
    const dt = Math.min(0.05, this.clock.getDelta());
    if ((this.screen && !this.screen.classList.contains('is-active'))
        || (this.dialog && !this.dialog.classList.contains('on'))) return;
    const t = this.clock.elapsedTime;

    if (this.mixer) this.mixer.update(dt);
    else if (this.idle) this._updateIdle(t);
    if (this.autoRotate) this.rot.ty += dt * 0.32;
    this.vel *= 0.92;
    if (!this.dragging) this.rot.ty += this.vel;

    this.rot.x += (this.rot.tx - this.rot.x) * 0.1;
    this.rot.y += (this.rot.ty - this.rot.y) * 0.1;
    this.group.rotation.set(this.rot.x, this.rot.y, 0);
    // 整组不做上下浮动：灯箱与标本原地待机，只有拖拽/自动旋转在动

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
