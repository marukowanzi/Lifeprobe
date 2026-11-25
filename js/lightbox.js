/**
 * 灯箱（enclosure）—— 从 assets/final/model-gauze-notes-v10.html 抽出的原始网格
 *
 * 参考稿里这块几何体是以 base64 内联在 48MB 的模块里的，这里换成外置的
 * assets/lightbox/enclosure.bin：62548 个三角面，非索引，交错
 * position3 / normal3 / uv2（每顶点 8 个 float32），坐标已经归一化到
 * 中心原点，包围盒约 3.258 × 6.5 × 1.166。
 *
 * 同时把参考稿里那套「按表面法线贴合、投影求最小间隙」的算法一并抽出来，
 * 让任何生成的模型都能吸附在灯箱表面而不穿模。
 */
import * as THREE from 'three';

export const ENCLOSURE_URL = './assets/lightbox/enclosure.bin';

/* ---------------------------------------------------------------- 几何体 */

/**
 * 读取并还原灯箱几何。
 * @param {string} url
 * @param {number} expectedTriangles 用于自检，默认取参考稿的 62548
 */
export async function loadEnclosureGeometry(url = ENCLOSURE_URL, expectedTriangles = 62548) {
  const res = await fetch(url);
  if (!res.ok) throw new Error(`灯箱几何加载失败：${res.status} ${url}`);
  const buffer = await res.arrayBuffer();

  // 非索引三角面：每顶点 8 个 float32（position 3 + normal 3 + uv 2）
  const stride = 8;
  const floats = buffer.byteLength / 4;
  if (floats % stride !== 0) throw new Error('灯箱几何长度不是 8 float 的整数倍');
  const vertices = floats / stride;
  if (vertices % 3 !== 0) throw new Error('灯箱几何不是非索引三角面');
  const triangles = vertices / 3;
  if (expectedTriangles && triangles !== expectedTriangles) {
    console.warn(`灯箱三角面数 ${triangles}，与参考稿 ${expectedTriangles} 不一致`);
  }

  const data = new THREE.InterleavedBuffer(new Float32Array(buffer), stride);
  const geometry = new THREE.BufferGeometry();
  geometry.setAttribute('position', new THREE.InterleavedBufferAttribute(data, 3, 0));
  geometry.setAttribute('normal', new THREE.InterleavedBufferAttribute(data, 3, 3));
  geometry.setAttribute('uv', new THREE.InterleavedBufferAttribute(data, 2, 6));
  geometry.computeBoundingSphere();
  geometry.computeBoundingBox();
  return { geometry, triangles, vertices };
}

/* ---------------------------------------------------------------- 材质 */

/**
 * 织纹贴图：在 256×256 里画一张经纬交织的布纹。
 * 细小的丝线粗细抖动，避免规则网格在手机尺寸下产生摩尔纹。
 */
function makeWovenTexture(anisotropy = 1) {
  const size = 256;
  const tile = document.createElement('canvas');
  tile.width = tile.height = size;
  const ctx = tile.getContext('2d');
  const pixels = ctx.createImageData(size, size);

  for (let y = 0; y < size; y++) {
    for (let x = 0; x < size; x++) {
      const warp = 0.55 * Math.sin(y * 0.098) + 0.25 * Math.sin(y * 0.31);
      const weft = 0.5 * Math.sin(x * 0.074) + 0.2 * Math.cos(x * 0.27);
      const sx = Math.abs(((x + warp + size) % 32) - 15.5) / 16;
      const sy = Math.abs(((y + weft + size) % 32) - 15.5) / 16;
      const tx = Math.exp(-sx * sx * 8.5);
      const ty = Math.exp(-sy * sy * 8.5);
      const weave = Math.max(tx, ty);
      const cross = tx * ty;
      const fiber = 2.8 * Math.sin(x * 2.3 + y * 1.7) + 1.6 * Math.cos(x * 0.7 - y * 2.1);
      const shade = Math.round(142 + 94 * weave + 14 * cross + fiber);
      const i = (y * size + x) * 4;
      pixels.data[i] = pixels.data[i + 1] = pixels.data[i + 2] = shade;
      // 纱线基本不透，只在纤维之间漏一点光
      pixels.data[i + 3] = Math.round(230 + 25 * weave);
    }
  }
  ctx.putImageData(pixels, 0, 0);

  const texture = new THREE.CanvasTexture(tile);
  texture.colorSpace = THREE.SRGBColorSpace;
  texture.wrapS = texture.wrapT = THREE.RepeatWrapping;
  texture.anisotropy = anisotropy;
  return texture;
}

/**
 * 网纱材质。UV 在参考稿里是按物体坐标重算的（*27），
 * 让经纬线在整块面上连续，不会在三角面边界断开。
 */
export function createGauzeMaterial({ anisotropy = 1, opacity = 0.96, depthWrite = true } = {}) {
  const material = new THREE.MeshStandardMaterial({
    color: 0xd2d3cc,
    roughness: 1,
    metalness: 0,
    side: THREE.DoubleSide,
    transparent: true,
    opacity,
    depthWrite,
    depthFunc: THREE.LessDepth,
    forceSinglePass: true,
  });

  material.map = makeWovenTexture(anisotropy);

  material.onBeforeCompile = (shader) => {
    shader.vertexShader = shader.vertexShader
      .replace('#include <common>', '#include <common>\nvarying vec3 vClothPos;')
      .replace('#include <begin_vertex>', '#include <begin_vertex>\nvClothPos=position;');
    shader.fragmentShader = shader.fragmentShader.replace(
      '#include <common>',
      '#include <common>\nvarying vec3 vClothPos;'
    );
    shader.fragmentShader = shader.fragmentShader.replace(
      '#include <map_fragment>',
      `#ifdef USE_MAP
       vec2 clothUV=vec2(vClothPos.x+vClothPos.z*.27,vClothPos.y)*27.0;
       diffuseColor*=texture2D(map,clothUV);
       #endif`
    );
  };

  return material;
}

/* ---------------------------------------------------------------- 网格 */

/**
 * 组装灯箱：一层只写深度的预通道（解决双面半透明的自穿插排序），
 * 一层真正的网纱表面。
 */
export function createLightbox(geometry, { renderer, opacity = 0.96, depthPrepass = true, depthWrite = true } = {}) {
  const group = new THREE.Group();
  group.name = 'lightbox';

  // 只写深度的预通道：面不透明时压掉双面自穿插；做成薄纱时反而会把背后的东西挡死
  let depth = null;
  if (depthPrepass) {
    depth = new THREE.Mesh(
      geometry,
      new THREE.MeshBasicMaterial({
        side: THREE.DoubleSide,
        colorWrite: false,
        depthWrite: true,
        polygonOffset: true,
        polygonOffsetFactor: 1,
        polygonOffsetUnits: 1,
      })
    );
    depth.renderOrder = -1;
    depth.name = 'lightbox-depth';
    group.add(depth);
  }

  const anisotropy = renderer?.capabilities?.getMaxAnisotropy?.() ?? 1;
  const surface = new THREE.Mesh(geometry, createGauzeMaterial({ anisotropy, opacity, depthWrite }));
  surface.receiveShadow = true;
  surface.name = 'lightbox-surface';
  group.add(surface);

  group.updateMatrixWorld(true);

  return {
    group,
    /** 只参与碰撞/贴合的实体面，用于 raycast 与法线投影 */
    surface,
    depth,
  };
}

/* ---------------------------------------------------------------- 贴合 */

/** 由表面外法线构造一个「Z 轴朝外」的正交基 */
export function normalBasis(normal) {
  const n = normal.clone().normalize();
  const up = new THREE.Vector3(0, 1, 0).addScaledVector(n, -n.y);
  if (up.lengthSq() < 1e-8) up.set(1, 0, 0);
  up.normalize();
  const right = new THREE.Vector3().crossVectors(up, n).normalize();
  return { normal: n, up, right, quaternion: new THREE.Quaternion().setFromRotationMatrix(new THREE.Matrix4().makeBasis(right, up, n)) };
}

/**
 * 从外部朝灯箱打一条射线，拿接触点与外法线。
 * @param {THREE.Mesh} surface
 * @param {THREE.Vector3} origin 射线起点（必须在灯箱外）
 * @param {THREE.Vector3} direction 射线方向
 */
export function raycastSurface(surface, origin, direction) {
  const ray = new THREE.Raycaster(origin, direction.clone().normalize());
  const hits = ray.intersectObject(surface, false);
  if (!hits.length) return null;
  const hit = hits[0];
  const normal = hit.face.normal.clone().transformDirection(surface.matrixWorld).normalize();
  // 法线要朝向观察方向一侧，才是「外面」
  if (normal.dot(ray.ray.direction) > 0) normal.negate();
  return { point: hit.point.clone(), normal, distance: hit.distance };
}

/**
 * 在灯箱上撒一批互不重叠的贴合点，用来摆多只模型。
 * 按给定方向（默认正面、左上、右下）打网格射线，挑出间距足够的接触点。
 */
export function pickContactPoints(surface, { count = 3, minGap = 0.85, grid = 15, inset = 0.16, directions } = {}) {
  const box = new THREE.Box3().setFromObject(surface);
  const size = box.getSize(new THREE.Vector3());
  const center = box.getCenter(new THREE.Vector3());
  // 贴着箱体上/下边缘的点会挂到框外，先排掉一圈
  const yMin = box.min.y + size.y * inset;
  const yMax = box.max.y - size.y * inset;
  const dirs = directions ?? [
    new THREE.Vector3(0, 0, 1),
    new THREE.Vector3(-0.45, 0.35, 1),
    new THREE.Vector3(0.45, -0.35, 1),
  ];

  const candidates = [];
  for (const dir of dirs) {
    const d = dir.clone().normalize();
    const up = new THREE.Vector3(0, 1, 0).addScaledVector(d, -d.y).normalize();
    const right = new THREE.Vector3().crossVectors(up, d).normalize();
    const span = Math.max(size.x, size.y) * 0.36;

    // 先把整片网格的命中结果存下来，用来判断这个点周围是不是「实心」的
    const hits = new Array(grid * grid).fill(null);
    for (let iy = 0; iy < grid; iy++) {
      for (let ix = 0; ix < grid; ix++) {
        const u = (ix / (grid - 1) - 0.5) * 2 * span;
        const v = (iy / (grid - 1) - 0.5) * 2 * span;
        const target = center.clone().addScaledVector(right, u).addScaledVector(up, v);
        hits[iy * grid + ix] = raycastSurface(surface, target.clone().addScaledVector(d, size.length()), d.clone().negate());
      }
    }

    // 只取「3×3 邻域全是同一片表面」的格子：轮廓边缘的格子会缺边，
    // 贴上去的模型就会挂到箱体外侧，看起来像浮在空中。
    for (let iy = 1; iy < grid - 1; iy++) {
      for (let ix = 1; ix < grid - 1; ix++) {
        const hit = hits[iy * grid + ix];
        if (!hit) continue;
        // 只保留正面朝向观察者的面
        if (hit.normal.dot(d) < 0.55) continue;
        if (hit.point.y < yMin || hit.point.y > yMax) continue;
        let supported = true;
        for (let dy = -1; dy <= 1 && supported; dy++) {
          for (let dx = -1; dx <= 1; dx++) {
            const nb = hits[(iy + dy) * grid + (ix + dx)];
            if (!nb || nb.normal.dot(hit.normal) < 0.45) {
              supported = false;
              break;
            }
          }
        }
        if (supported) candidates.push(hit);
      }
    }
  }

  if (!candidates.length) return [];

  // 最远点采样：先取离箱体中心最近的接触点，之后每次取「离已选点最远」的那个，
  // 这样几件模型会均匀铺开，而不是挤在网格的同一个角上。
  const chosen = [candidates.reduce((best, c) =>
    c.point.distanceTo(center) < best.point.distanceTo(center) ? c : best, candidates[0])];

  while (chosen.length < count) {
    let best = null;
    let bestScore = -1;
    for (const c of candidates) {
      let nearest = Infinity;
      for (const p of chosen) nearest = Math.min(nearest, p.point.distanceTo(c.point));
      if (nearest >= minGap && nearest > bestScore) {
        bestScore = nearest;
        best = c;
      }
    }
    if (!best) break;
    chosen.push(best);
  }
  return chosen;
}

/**
 * 参考稿原算法：把模型所有顶点、边中点、面心投影到灯箱表面，
 * 在「法线朝外」的局部坐标里求出最小间隙，再整体沿 +Z 推出去。
 * 这样保证采样到的任意位置都不穿模。
 *
 * @param {THREE.Mesh} surface 灯箱面
 * @param {THREE.Group} anchor 已按法线摆好位置/朝向的容器（局部 +Z = 外法线）
 * @param {THREE.Object3D} pose  模型本体（anchor 的子节点）
 * @param {THREE.Object3D} model 用于采样几何的根节点
 * @param {number} clearance 期望的最小间隙（世界单位）
 * @param {number} sampleLimit 采样点上限；超出后按等距抽稀，保证大模型也能秒级贴合
 */
export function seatOnSurface(surface, anchor, pose, model, clearance = 0.008, sampleLimit = 90000) {
  anchor.updateMatrixWorld(true);
  const inv = anchor.matrixWorld.clone().invert();

  const points = [];
  const v = new THREE.Vector3();
  model.traverse((mesh) => {
    if (!mesh.isMesh) return;
    const local = new THREE.Matrix4().multiplyMatrices(inv, mesh.matrixWorld);
    const pos = mesh.geometry.attributes.position;
    const vertices = [];
    for (let i = 0; i < pos.count; i++) {
      mesh.getVertexPosition(i, v).applyMatrix4(local);
      vertices.push(v.clone());
      points.push(v.clone());
    }
    const idx = mesh.geometry.index;
    const count = idx ? idx.count : pos.count;
    for (let i = 0; i < count; i += 3) {
      const a = vertices[idx ? idx.getX(i) : i];
      const b = vertices[idx ? idx.getX(i + 1) : i + 1];
      const c = vertices[idx ? idx.getX(i + 2) : i + 2];
      points.push(a.clone().add(b).add(c).multiplyScalar(1 / 3));
      points.push(
        a.clone().add(b).multiplyScalar(0.5),
        b.clone().add(c).multiplyScalar(0.5),
        c.clone().add(a).multiplyScalar(0.5)
      );
    }
  });

  const box = new THREE.Box3().setFromPoints(points);
  const dim = box.getSize(new THREE.Vector3());
  if (dim.x <= 0 || dim.y <= 0) throw new Error('模型采样点退化，无法贴合');

  // 大模型点数动辄几十万：等距抽稀到 sampleLimit，保证贴合在秒级完成
  let samples = points;
  if (points.length > sampleLimit) {
    const step = Math.ceil(points.length / sampleLimit);
    samples = [];
    for (let i = 0; i < points.length; i += step) samples.push(points[i]);
  }

  // 96×96 空间网格，避免对 6 万个灯箱三角面做全量 raycast
  const n = 96;
  const buckets = Array.from({ length: n * n }, () => []);
  const tris = [];
  const cx = (x) => Math.max(0, Math.min(n - 1, Math.floor(((x - box.min.x) / dim.x) * n)));
  const cy = (y) => Math.max(0, Math.min(n - 1, Math.floor(((y - box.min.y) / dim.y) * n)));

  const transform = new THREE.Matrix4().multiplyMatrices(inv, surface.matrixWorld);
  const pos = surface.geometry.attributes.position;
  for (let i = 0; i < pos.count; i += 3) {
    const a = new THREE.Vector3().fromBufferAttribute(pos, i).applyMatrix4(transform);
    const b = new THREE.Vector3().fromBufferAttribute(pos, i + 1).applyMatrix4(transform);
    const c = new THREE.Vector3().fromBufferAttribute(pos, i + 2).applyMatrix4(transform);
    const minX = Math.min(a.x, b.x, c.x);
    const maxX = Math.max(a.x, b.x, c.x);
    const minY = Math.min(a.y, b.y, c.y);
    const maxY = Math.max(a.y, b.y, c.y);
    if (maxX < box.min.x || minX > box.max.x || maxY < box.min.y || minY > box.max.y) continue;
    const d = (b.y - c.y) * (a.x - c.x) + (c.x - b.x) * (a.y - c.y);
    if (Math.abs(d) < 1e-12) continue;
    const id = tris.length;
    tris.push({ a, b, c, d });
    for (let y = cy(minY); y <= cy(maxY); y++) {
      for (let x = cx(minX); x <= cx(maxX); x++) buckets[y * n + x].push(id);
    }
  }

  let minGap = Infinity;
  let covered = 0;
  let initialPenetrations = 0;
  for (const p of samples) {
    let z = -Infinity;
    for (const id of buckets[cy(p.y) * n + cx(p.x)]) {
      const { a, b, c, d } = tris[id];
      const u = ((b.y - c.y) * (p.x - c.x) + (c.x - b.x) * (p.y - c.y)) / d;
      const w = ((c.y - a.y) * (p.x - c.x) + (a.x - c.x) * (p.y - c.y)) / d;
      if (u >= -1e-7 && w >= -1e-7 && u + w <= 1.0000001) {
        z = Math.max(z, u * a.z + w * b.z + (1 - u - w) * c.z);
      }
    }
    if (Number.isFinite(z)) {
      const gap = p.z - z;
      minGap = Math.min(minGap, gap);
      covered++;
      if (gap < 0) initialPenetrations++;
    }
  }

  if (!covered) throw new Error('灯箱表面在该位置没有可投影的三角面');

  const offset = clearance - minGap;
  pose.position.z += offset;
  anchor.updateMatrixWorld(true);

  return {
    method: 'surface-normal triangle projection',
    samples: samples.length,
    totalSamples: points.length,
    coveredSamples: covered,
    initialPenetrations,
    normalOffset: offset,
    minSampledClearance: minGap + offset,
  };
}

/**
 * 轻量贴合：只在模型底面投一小片网格，取最高的那块表面，
 * 把模型整体沿法线抬到表面之上。够用即可，不做逐顶点精确审计。
 */
export function seatOnSurfaceApprox(surface, anchor, pose, { clearance = 0.01, grid = 4 } = {}) {
  anchor.updateMatrixWorld(true);

  // 先临时把锚点归零，量出「锚点局部坐标」里的包围盒
  const savedP = anchor.position.clone();
  const savedQ = anchor.quaternion.clone();
  anchor.position.set(0, 0, 0);
  anchor.quaternion.identity();
  anchor.updateMatrixWorld(true);
  const box = new THREE.Box3().setFromObject(pose, true);
  anchor.position.copy(savedP);
  anchor.quaternion.copy(savedQ);
  anchor.updateMatrixWorld(true);
  if (box.isEmpty()) return null;

  const q = anchor.getWorldQuaternion(new THREE.Quaternion());
  const normal = new THREE.Vector3(0, 0, 1).applyQuaternion(q).normalize();
  const back = normal.clone().negate();

  let surfaceZ = -Infinity;
  let hits = 0;
  const p = new THREE.Vector3();
  const n = Math.max(1, grid);
  for (let i = 0; i < n; i++) {
    for (let j = 0; j < n; j++) {
      const x = box.min.x + (box.max.x - box.min.x) * (n === 1 ? 0.5 : i / (n - 1));
      const y = box.min.y + (box.max.y - box.min.y) * (n === 1 ? 0.5 : j / (n - 1));
      anchor.localToWorld(p.set(x, y, box.max.z));
      const hit = new THREE.Raycaster(p.clone(), back.clone()).intersectObject(surface, false)[0];
      if (!hit) continue;
      const z = anchor.worldToLocal(hit.point.clone()).z;
      if (z > surfaceZ) surfaceZ = z;
      hits++;
    }
  }

  const base = hits ? surfaceZ : 0;
  const offset = base - box.min.z + clearance;
  pose.position.z += offset;
  anchor.updateMatrixWorld(true);
  return { samples: n * n, hits, offset, surfaceZ: base, clearance };
}

/* ---------------------------------------------------------------- 一键贴附 */

/**
 * 把一个模型贴着灯箱表面摆好。
 *
 * 1. 用射线找到表面点与外法线；
 * 2. 以法线为 +Z 建正交基，让模型正面朝外；
 * 3. 归一化尺寸、把底面压到局部 z=0；
 * 4. 跑 seatOnSurface 做投影修正，保证任意采样点都不穿模。
 *
 * @returns {{group: THREE.Group, anchor: THREE.Group, pose: THREE.Group, contact: object, frame: object}}
 */
export function attachToSurface(surface, model, {
  from = new THREE.Vector3(0, 0, 6),
  target,
  size = 0.9,
  clearance = 0.008,
  spin = 0,
} = {}) {
  const dir = target
    ? target.clone().sub(from)
    : new THREE.Vector3(0, 0, -1);
  const contact = raycastSurface(surface, from, dir);
  if (!contact) throw new Error('射线没有命中灯箱表面');

  const frame = normalBasis(contact.normal);

  const anchor = new THREE.Group();
  anchor.name = 'contact-anchor';
  anchor.quaternion.copy(frame.quaternion);
  anchor.position.copy(contact.point);
  surface.parent.add(anchor);

  const pose = new THREE.Group();
  pose.rotation.set(0, 0, 0);
  if (spin) pose.rotateZ(spin);
  pose.add(model);
  anchor.add(pose);

  // 先把模型缩放到目标尺寸，再把它对齐到锚点局部坐标的中心
  anchor.quaternion.identity();
  anchor.position.set(0, 0, 0);
  anchor.updateMatrixWorld(true);

  let box = new THREE.Box3().setFromObject(pose, true);
  const sz = box.getSize(new THREE.Vector3());
  const longest = Math.max(sz.x, sz.y, sz.z);
  if (!Number.isFinite(longest) || longest <= 0) throw new Error('模型尺寸异常，无法贴合');
  pose.scale.setScalar(size / longest);
  anchor.updateMatrixWorld(true);

  box = new THREE.Box3().setFromObject(pose, true);
  const center = box.getCenter(new THREE.Vector3());
  // x/y 居中，底面贴到 z=0（局部 +Z 就是表面外法线）
  pose.position.set(-center.x, -center.y, -box.min.z);

  // 恢复到真实接触位姿
  anchor.quaternion.copy(frame.quaternion);
  anchor.position.copy(contact.point);
  anchor.updateMatrixWorld(true);

  const stats = seatOnSurface(surface, anchor, pose, model, clearance);

  return {
    group: anchor,
    anchor,
    pose,
    contact: { ...contact, ...stats },
    frame,
  };
}

/** 释放网格与材质（depth 与 surface 共用同一份几何，去重后只释放一次） */
export function disposeLightbox(lightbox) {
  const seen = new Set();
  lightbox.group.traverse((o) => {
    if (!o.isMesh) return;
    if (o.geometry && !seen.has(o.geometry)) {
      seen.add(o.geometry);
      o.geometry.dispose?.();
    }
    const mats = Array.isArray(o.material) ? o.material : [o.material];
    for (const m of mats) {
      if (!m || seen.has(m)) continue;
      seen.add(m);
      m.map?.dispose?.();
      m.dispose?.();
    }
  });
}
