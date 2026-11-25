/**
 * 程序化林地底纹（对齐 01-specimen 的原版森林）：
 * 点采样的分叉枝面 + 细丝线 + 远景树干 + 地形扫描线 + 树冠团 + 空中漂点 +
 * 中央留白 + 屏幕空间体积光。只画一次静态图，不参与逐帧渲染。
 *
 * 算法按 01-specimen 里的 createForest 移植，坐标统一在 393×852 的参考
 * 画布里生成，再等比缩放铺到实际画布上，保证任何屏幕上构图一致。
 */
export function drawForest(canvas, seed = 7126) {
  if (!canvas) return;
  const w = canvas.clientWidth || 1;
  const h = canvas.clientHeight || 1;
  const dpr = Math.min(window.devicePixelRatio || 1, 2);
  canvas.width = Math.max(1, Math.round(w * dpr));
  canvas.height = Math.max(1, Math.round(h * dpr));

  const ctx = canvas.getContext('2d');
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, w, h);

  /* ---------------- 参考坐标系：393×852，等比缩放居中 ---------------- */
  const RW = 393, RH = 852;
  const scale = Math.max(w / RW, h / RH);
  const ox = (w - RW * scale) / 2;
  const oy = (h - RH * scale) / 2;
  const toRef = () => ctx.setTransform(dpr * scale, 0, 0, dpr * scale, dpr * ox, dpr * oy);
  toRef();

  let s = seed >>> 0;
  const random = () => {
    s = (Math.imul(s, 1664525) + 1013904223) >>> 0;
    return s / 4294967296;
  };

  const palette = {
    bark: [124, 137, 91],
    leaf: [89, 133, 90],
    mist: [61, 129, 137],
    warm: [156, 115, 65]
  };
  // 参考稿的冷紫光；和本站暗绿底是同一套冷暖对比
  const lightColor = [171, 132, 236];

  // 单个采样点：越靠近光源越亮、越偏紫
  const dot = (x, y, color, a = 0.6, size = 0.5) => {
    const reach = Math.exp(-Math.hypot(x - 410, y + 20) / 540);
    const lit = 0.22 * reach;
    const r = Math.min(255, color[0] * (1 + reach * 0.38) + lightColor[0] * lit);
    const g = Math.min(255, color[1] * (1 + reach * 0.38) + lightColor[1] * lit);
    const b = Math.min(255, color[2] * (1 + reach * 0.38) + lightColor[2] * lit);
    ctx.fillStyle = `rgba(${r | 0},${g | 0},${b | 0},${a})`;
    ctx.fillRect(x, y, size, size);
  };

  // 枝条：横截面用密集小点采样成「面」，再补 3 条细丝，避免实心/粗线框
  const branch = (x, y, length, angle, width, level, color) => {
    const bend = (random() - 0.5) * length * 0.22;
    const dx = Math.cos(angle) * length;
    const dy = Math.sin(angle) * length;
    const point = (t) => [x + dx * t + Math.sin(t * Math.PI) * bend, y + dy * t];
    const samples = Math.floor(length * width * 2.4);
    for (let i = 0; i < samples; i++) {
      const t = random();
      const q = point(t);
      const theta = random() * Math.PI * 2;
      const r = width * (1 - t * 0.65) * Math.sin(theta);
      dot(
        q[0] - Math.sin(angle) * r,
        q[1] + Math.cos(angle) * r,
        color,
        (0.24 + random() * 0.61) * (0.55 + 0.45 * Math.cos(theta)),
        0.35 + random() * 0.5
      );
    }
    for (let strand = 0; strand < 3; strand++) {
      ctx.beginPath();
      for (let i = 0; i <= 16; i++) {
        const t = i / 16;
        const q = point(t);
        const offset = (strand - 1) * width * (1 - 0.65 * t);
        const px = q[0] - Math.sin(angle) * offset;
        const py = q[1] + Math.cos(angle) * offset;
        if (i) ctx.lineTo(px, py); else ctx.moveTo(px, py);
      }
      ctx.strokeStyle = `rgba(${color.join(',')},.2)`;
      ctx.lineWidth = 0.28;
      ctx.stroke();
    }
    if (level > 0) {
      const end = point(0.94);
      branch(...end, length * (0.58 + random() * 0.14), angle + (random() - 0.5) * 0.42, width * 0.58, level - 1, color);
      const fork = point(0.53 + random() * 0.28);
      branch(...fork, length * (0.37 + random() * 0.24), angle + (random() > 0.5 ? 1 : -1) * (0.38 + random() * 0.43), width * 0.4, level - 1, color);
    } else {
      const q = point(1);
      if (q[1] > 570) return;
      for (let i = 0; i < 250; i++) {
        const a = random() * Math.PI * 2;
        const r = Math.sqrt(random()) * (13 + length * 0.38);
        dot(q[0] + Math.cos(a) * r * 1.7, q[1] + Math.sin(a) * r * 0.42, palette.leaf, 0.14 + random() * 0.32, 0.45);
      }
    }
  };

  // 远景树干：青绿色，比取景树小
  for (let i = 0; i < 23; i++) {
    const x = 12 + random() * 370;
    branch(x, 565 + random() * 80, 115 + random() * 140, -Math.PI / 2 + (random() - 0.5) * 0.09, 1.5 + random() * 2, 3, palette.mist);
  }

  // 地形：35 行扫描线，向中央空地收拢
  for (let row = 0; row < 35; row++) {
    const y = 560 + row * 8;
    ctx.beginPath();
    for (let col = 0; col <= 65; col++) {
      const x = col * 6.1;
      const z = Math.sin(x * 0.031 + row * 0.13) * 7 + Math.sin(x * 0.067 - row * 0.24) * 3;
      const yy = y + z * (0.3 + row * 0.045);
      if (col) ctx.lineTo(x, yy); else ctx.moveTo(x, yy);
      for (let k = 0; k < 5; k++) {
        dot(x + random() * 5, yy + random() * 6, row % 5 === 0 ? palette.warm : palette.mist, 0.2 + random() * 0.34, 0.35 + random() * 0.4);
      }
    }
    ctx.lineWidth = 0.25;
    ctx.strokeStyle = row % 4 === 0 ? 'rgba(127,146,84,.28)' : 'rgba(58,133,136,.17)';
    ctx.stroke();
  }

  // 近景大树：围着标本形成取景框，根部带外翻的须根
  const nearTrees = [
    [26, 720, 373, -1.57, 10, palette.bark],
    [369, 745, 405, -1.63, 13, palette.warm],
    [85, 570, 310, -1.64, 5, palette.bark],
    [319, 590, 304, -1.51, 6, palette.leaf],
    [-13, 640, 380, -1.35, 12, palette.leaf]
  ];
  for (const [x, y, l, a, wd, c] of nearTrees) {
    branch(x, y, l, a, wd, 4, c);
    for (let k = 0; k < 4; k++) {
      branch(x, y, 42 + random() * 70, (k % 2 ? 0 : Math.PI) + (random() - 0.5) * 0.65, wd * 0.35, 1, c);
    }
  }

  // 树冠团：叠在一起的叶簇，不是裸枝线条
  const foliage = (cx, cy, rx, ry, count, tint) => {
    if (cy > 555) return;
    for (let i = 0; i < count; i++) {
      const a = random() * Math.PI * 2;
      const r = Math.sqrt(random());
      const x = cx + Math.cos(a) * r * rx;
      const y = cy + Math.sin(a) * r * ry;
      const lobes = 0.72 + 0.28 * Math.sin(a * 5 + cx);
      if (r > lobes) continue;
      dot(x, y, tint, 0.23 + random() * 0.53, 0.35 + random() * 0.55);
    }
    for (let k = 0; k < 3; k++) {
      ctx.beginPath();
      for (let i = 0; i < 21; i++) {
        const a = (i / 20) * Math.PI * 2;
        const r = 0.72 + 0.15 * Math.sin(a * 5 + cx);
        const x = cx + Math.cos(a) * rx * r;
        const y = cy + Math.sin(a) * ry * r;
        if (i) ctx.lineTo(x, y); else ctx.moveTo(x, y);
      }
      ctx.strokeStyle = `rgba(${tint.join(',')},.12)`;
      ctx.lineWidth = 0.23;
      ctx.stroke();
    }
  };

  // 高位树冠：不规则拱形，右上留出透光的缺口
  for (let i = 0; i < 130; i++) {
    const x = random() * 430 - 20;
    const y = 45 + random() * 205;
    if (x > 300 && y < 105) continue;
    foliage(x, y, 14 + random() * 34, 7 + random() * 17, 350, i % 4 === 0 ? palette.mist : palette.leaf);
  }
  // 中层灌木：中央空地两侧
  for (let i = 0; i < 105; i++) {
    const side = i % 2;
    const x = side ? 312 + random() * 95 : random() * 82 - 10;
    const y = 240 + random() * 470;
    foliage(x, y, 13 + random() * 25, 7 + random() * 15, 270, i % 5 === 0 ? palette.warm : palette.leaf);
  }

  // 空中扫描返回点：稀疏的悬浮颗粒
  for (let i = 0; i < 3500; i++) {
    dot(random() * RW, random() * RH, palette.mist, 0.05 + random() * 0.15, 0.4);
  }

  // 中央留白：给标本/点云让出视觉中心，边缘软过渡不做硬遮罩
  ctx.globalCompositeOperation = 'destination-out';
  const fade = ctx.createRadialGradient(197, 390, 28, 197, 390, 210);
  fade.addColorStop(0, 'rgba(0,0,0,.48)');
  fade.addColorStop(1, 'rgba(0,0,0,0)');
  ctx.fillStyle = fade;
  ctx.fillRect(0, 0, RW, RH);
  ctx.globalCompositeOperation = 'source-over';

  /* ---------------- 屏幕空间体积光 ---------------- */
  const light = document.createElement('canvas');
  light.width = RW;
  light.height = RH;
  const lc = light.getContext('2d');
  const im = lc.createImageData(RW, RH);
  const rgba = im.data;
  for (let y = 0; y < RH; y++) {
    for (let x = 0; x < RW; x++) {
      const dx = x - 420;
      const dy = y + 34;
      const d = Math.hypot(dx, dy);
      const angle = Math.atan2(dx, dy);
      const main = Math.exp(-Math.pow((angle + 0.44) / 0.43, 2));
      const rays = 0.7
        + 0.2 * Math.exp(-Math.pow((angle + 0.2) / 0.065, 2))
        + 0.19 * Math.exp(-Math.pow((angle + 0.63) / 0.085, 2));
      const occlusion = 1
        - 0.34 * Math.exp(-Math.pow((angle + 0.37) / 0.045, 2))
        - 0.22 * Math.exp(-Math.pow((angle + 0.77) / 0.045, 2));
      const falloff = Math.exp(-d / 470);
      const haze = Math.exp(-d / 400) * 0.035;
      const grain = 0.98 + random() * 0.04;
      const alpha = Math.min(1, (0.44 * main * rays * occlusion * falloff + haze) * grain);
      const k = (y * RW + x) * 4;
      rgba[k] = lightColor[0];
      rgba[k + 1] = lightColor[1];
      rgba[k + 2] = lightColor[2];
      rgba[k + 3] = Math.min(255, alpha * 255);
    }
  }
  lc.putImageData(im, 0, 0);

  // 回到设备坐标，把光层等比叠上去（压得很轻，只留一点透气感）
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.globalCompositeOperation = 'lighter';
  ctx.globalAlpha = 0.45;
  ctx.drawImage(light, ox, oy, RW * scale, RH * scale);
  ctx.globalAlpha = 1;
  ctx.globalCompositeOperation = 'source-over';
}
