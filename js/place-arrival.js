/* ============================================================
   place（入罩）— 落盘动画，移植自 LUMEN scan-particle-arrival-v08
   只保留「粒子飞入 → 合盖 → 停留 → 开盖」循环，
   不进入扫描 / 不加载昆虫点云模型。
   ============================================================ */
import * as THREE from 'three';
import { createArrivalCloud } from './place-arrival-cloud.js';
import { createForest } from './place-forest.js';

const canvas = document.querySelector('#place-scene');
const forestCanvas = document.querySelector('#place-forest');
const phaseEl = document.querySelector('#place-phase');

if (canvas) init();

function init() {
  let forest = null;
  try { forest = createForest(forestCanvas); }
  catch (e) { console.warn('[place] forest init failed', e); }

  const renderer = new THREE.WebGLRenderer({ canvas, antialias: true, alpha: true });
  renderer.setPixelRatio(Math.min(devicePixelRatio, 2));
  renderer.outputColorSpace = THREE.SRGBColorSpace;
  renderer.toneMapping = THREE.ACESFilmicToneMapping;
  renderer.toneMappingExposure = 1;

  const scene = new THREE.Scene();
  const camera = new THREE.PerspectiveCamera(35, 393 / 852, .05, 100);
  const target = new THREE.Vector3(0, 1.5, -.15);
  const viewDir = new THREE.Vector3(4.3, 6.4, 8.6).normalize();
  camera.position.copy(target).addScaledVector(viewDir, 19);
  camera.lookAt(target);

  scene.add(new THREE.HemisphereLight(0xdff5e8, 0x111d17, 2));
  const key = new THREE.DirectionalLight(0xf5fff4, 2);
  key.position.set(-3, 7, 6);
  scene.add(key);

  const arrival = createArrivalCloud(scene, renderer.getPixelRatio());
  const reducedMotion = matchMedia('(prefers-reduced-motion: reduce)');

  /* ---------- 透明亚克力观察盒 ---------- */
  const OPEN = -Math.PI * .60;
  const lid = new THREE.Group();
  lid.position.set(0, .48, -1.78);
  lid.rotation.x = OPEN;
  scene.add(lid);

  const glass = new THREE.MeshPhysicalMaterial({
    color: 0xbbd9d0, roughness: .16, metalness: 0,
    transparent: true, opacity: .075, side: THREE.DoubleSide, depthWrite: false,
  });
  const edgeMat = new THREE.LineBasicMaterial({
    color: 0x94c1af, transparent: true, opacity: .42, depthWrite: false,
  });

  function panel(parent, w, h, d, x, y, z) {
    const geo = new THREE.BoxGeometry(w, h, d);
    const mesh = new THREE.Mesh(geo, glass);
    mesh.position.set(x, y, z);
    parent.add(mesh);
    const edge = new THREE.LineSegments(new THREE.EdgesGeometry(geo), edgeMat);
    edge.position.copy(mesh.position);
    parent.add(edge);
  }
  panel(scene, 3.22, .045, 3.64, 0, 0, 0);      // 底
  panel(scene, 3.22, .48, .025, 0, .24, 1.8);   // 前壁
  panel(scene, 3.22, .48, .025, 0, .24, -1.8);  // 后壁
  panel(scene, .025, .48, 3.6, -1.6, .24, 0);   // 左壁
  panel(scene, .025, .48, 3.6, 1.6, .24, 0);    // 右壁
  panel(lid, 3.22, .035, 3.64, 0, 0, 1.82);     // 盖

  for (const x of [-.95, .95]) {
    const hinge = new THREE.Mesh(
      new THREE.CylinderGeometry(.055, .055, .23, 10),
      new THREE.MeshBasicMaterial({ color: 0x719b89, transparent: true, opacity: .25 })
    );
    hinge.rotation.z = Math.PI / 2;
    hinge.position.set(x, .48, -1.78);
    scene.add(hinge);
  }

  const ease = t => t * t * (3 - 2 * t);
  const setPose = (open) => { lid.rotation.x = OPEN * open; };

  /* ---------- 状态机 ---------- */
  const state = {
    mode: 'arriving',
    phaseElapsed: 0,
    elapsed: 0,
    arrivalDuration: 3.6,
    closingDuration: 2.0,
    holdDuration: 1.6,
    reopenDuration: 1.4,
  };

  /* ---------- 尺寸自适应 ---------- */
  function resize() {
    const p = canvas.parentElement;
    const w = Math.max(1, p ? p.clientWidth : 393);
    const h = Math.max(1, p ? p.clientHeight : 852);
    renderer.setSize(w, h, false);
    camera.aspect = w / h;
    camera.updateProjectionMatrix();
  }
  if (canvas.parentElement) new ResizeObserver(resize).observe(canvas.parentElement);
  resize();

  /* ---------- 循环渲染 ---------- */
  const PHASE_TEXT = {
    arriving: 'Light particles entering',
    closing: 'Closing the lid',
    hold: 'Specimen enclosed',
    reopening: 'Preparing the next loop',
  };
  let prev = performance.now();
  let time = 0;

  renderer.setAnimationLoop((now) => {
    const dt = Math.min((now - prev) / 1000, .08);
    prev = now;

    if (!document.hidden) {
      time += dt;
      state.elapsed += dt;
      state.phaseElapsed += dt;

      if (state.mode === 'arriving') {
        setPose(1);
        if (state.phaseElapsed >= state.arrivalDuration) { state.mode = 'closing'; state.phaseElapsed = 0; }
      } else if (state.mode === 'closing') {
        setPose(1 - ease(Math.min(1, state.phaseElapsed / state.closingDuration)));
        if (state.phaseElapsed >= state.closingDuration) { state.mode = 'hold'; state.phaseElapsed = 0; }
      } else if (state.mode === 'hold') {
        setPose(0);
        if (state.phaseElapsed >= state.holdDuration) { state.mode = 'reopening'; state.phaseElapsed = 0; }
      } else if (state.mode === 'reopening') {
        setPose(ease(Math.min(1, state.phaseElapsed / state.reopenDuration)));
        if (state.phaseElapsed >= state.reopenDuration) {
          state.mode = 'arriving'; state.phaseElapsed = 0; state.elapsed = 0;
        }
      }
    }

    arrival.update(state, reducedMotion.matches ? 0 : time);
    if (forest) forest.draw(reducedMotion.matches ? 0 : time);
    if (phaseEl) phaseEl.textContent = PHASE_TEXT[state.mode] || '';

    renderer.render(scene, camera);
  });
}
