/**
 * 主控：屏幕状态机 + 各屏交互
 */
import { store } from './store.js';
import { forgeSpecimen, publishSpecimen, GALLERY_URL } from './agent.js';
import { SpecimenViewer } from './specimen.js';

const $ = (s) => document.querySelector(s);
const wait = (ms) => new Promise(r => setTimeout(r, ms));
const pad2 = (n) => String(n).padStart(2, '0');

const TITLES = {
  start: '开始', place: '入罩', capture: '采集',
  scanning: '重建', model: '标本', naming: '档案',
  release: '发布'
};
const ORDER = Object.keys(TITLES);

let cur = 'start';
let busy = false;
let result = null;      // { glb, ply, info, job }
let current = null;     // 已命名的标本
let viewer = null;      // 05 查看模型
let relViewer = null;   // 07 发布
let published = false;  // 本轮是否已发布成功

/* ------------------------------------------------------------ 屏切换 */
function setHud(name) {
  $('#hud-step').textContent = `${pad2(ORDER.indexOf(name) + 1)} / 08`;
  $('#hud-title').textContent = TITLES[name];
}

async function go(name, { instant = false } = {}) {
  if (busy && !instant) return;
  if (cur === name) return;
  busy = true;

  const veil = $('#veil');
  if (!instant) {
    veil.classList.add('on');
    await wait(280);
  }

  document.querySelectorAll('.screen').forEach(s => {
    s.classList.toggle('is-active', s.dataset.screen === name);
  });
  $('#app').dataset.screen = name;
  setHud(name);
  const prev = cur;
  cur = name;

  try { onEnter(name, prev); } catch (e) { console.error(e); }

  if (!instant) {
    await wait(240);
    veil.classList.remove('on');
  }
  busy = false;
}

function onEnter(name) {
  if (name === 'place') runPlacement();
  if (name === 'capture') runCapture();
  if (name === 'model') enterModel();
  if (name === 'naming') enterNaming();
  if (name === 'release') enterRelease();
}

/* ------------------------------------------------------------ 02 入罩 */
let placeTimers = [];
function runPlacement() {
  placeTimers.forEach(clearTimeout);
  placeTimers = [];
  const wrap = $('.dome-wrap');
  const val = $('#sensor-value');
  const bar = $('.sensor-track i');
  const btn = $('#btn-placed');
  wrap.dataset.state = 'idle';
  val.textContent = '等待生物体';
  bar.style.width = '0%';
  btn.disabled = true;

  placeTimers.push(setTimeout(() => {
    val.textContent = '感应到活动 · 校准中';
    bar.style.width = '52%';
  }, 1500));

  placeTimers.push(setTimeout(() => {
    wrap.dataset.state = 'ready';
    val.textContent = '已就位 0.42 g';
    bar.style.width = '100%';
    btn.disabled = false;
  }, 2900));
}

/* ------------------------------------------------------------ 03 采集 */
let frameTimer = 0;
let shotCount = 0;
let shooting = false;
let capturedFrames = null;   // [{ axis:'X', dataUrl }]，交给工作流
const AXES = ['X'];          // 单张正面就够，其余机位交给流水线跳过
const AUTO_START = false;    // true = 快门/上传后直接开跑工作流，不用再点按钮
const MAX_UPLOAD = 1;        // 只收一张

async function tryCamera() {
  const v = $('#cam');
  try {
    if (!navigator.mediaDevices || !navigator.permissions) return;
    const p = await navigator.permissions.query({ name: 'camera' });
    if (p.state !== 'granted') return;
    const stream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: 'environment' } });
    v.srcObject = stream;
    v.classList.add('on');
  } catch (e) { /* 没相机就用取景框兜底 */ }
}

const UPLOAD_TIP = '支持 JPG / PNG，自动缩到 1024 长边；拍一张正面照即可。';

function runCapture() {
  shotCount = 0;
  shooting = false;
  capturedFrames = null;
  showCapturedPhoto(null);
  $('#btn-shoot').classList.remove('hidden');
  $('#btn-scan').classList.add('hidden');
  $('#btn-clear-upload').classList.add('hidden');
  $('#viewfinder').classList.remove('flash');
  const tip = $('#upload-hint');
  if (tip) tip.textContent = UPLOAD_TIP;
  tryCamera();

  clearInterval(frameTimer);
  let f = 0;
  frameTimer = setInterval(() => {
    f = (f + 3) % 9999;
    $('#vf-frame').textContent = `FRAME ${String(f).padStart(4, '0')} / 0120`;
  }, 120);
}

/** 一次快门取回一张正面图；没有真实相机时返回 null（不再用 mock 顶替） */
async function grabFrames() {
  const v = $('#cam');
  if (v.classList.contains('on') && v.videoWidth) {
    const c = document.createElement('canvas');
    c.width = Math.min(1024, v.videoWidth);
    c.height = Math.round(c.width * v.videoHeight / v.videoWidth);
    const ctx = c.getContext('2d');
    const frames = [];
    for (let i = 0; i < AXES.length; i++) {
      ctx.drawImage(v, 0, 0, c.width, c.height);
      frames.push({ axis: AXES[i], dataUrl: c.toDataURL('image/png') });
    }
    return frames;
  }
  return null;
}

/** 本地图片读成 dataURL，长边压到 1024（云端与桥接都不喜欢超大图） */
function readImageFile(file) {
  return new Promise((resolve, reject) => {
    const url = URL.createObjectURL(file);
    const img = new Image();
    img.onload = () => {
      const scale = Math.min(1, 1024 / Math.max(img.width, img.height));
      const c = document.createElement('canvas');
      c.width = Math.max(1, Math.round(img.width * scale));
      c.height = Math.max(1, Math.round(img.height * scale));
      c.getContext('2d').drawImage(img, 0, 0, c.width, c.height);
      URL.revokeObjectURL(url);
      resolve(c.toDataURL('image/png'));
    };
    img.onerror = () => { URL.revokeObjectURL(url); reject(new Error('图片读取失败：' + file.name)); };
    img.src = url;
  });
}

/** 有照片就把取景框里的相机预览/占位虫换成这张图，一眼看到拍的是什么 */
function showCapturedPhoto(dataUrl) {
  const img = $('#vf-photo');
  const vf = $('#viewfinder');
  if (!img || !vf) return;
  if (dataUrl) {
    img.src = dataUrl;
    img.hidden = false;
    img.classList.add('on');
    vf.classList.add('has-photo');
  } else {
    img.classList.remove('on');
    img.hidden = true;
    img.removeAttribute('src');
    vf.classList.remove('has-photo');
  }
}

/** 上传一张正面照，直接进流水线 */
async function useFiles(files) {
  const picked = Array.from(files || []).filter(f => /^image\//.test(f.type)).slice(0, MAX_UPLOAD);
  if (!picked.length) return;
  const hint = $('#upload-hint');
  try {
    capturedFrames = [];
    for (let i = 0; i < picked.length; i++) {
      capturedFrames.push({ axis: AXES[i], dataUrl: await readImageFile(picked[i]) });
    }
  } catch (e) {
    capturedFrames = null;
    if (hint) hint.textContent = e.message;
    return;
  }
  showCapturedPhoto(capturedFrames[0].dataUrl);
  clearInterval(frameTimer);
  $('#vf-frame').textContent = 'FRAME 0120 / 0120';
  $('#btn-clear-upload').classList.remove('hidden');
  $('#btn-scan').classList.remove('hidden');
  $('#btn-shoot').classList.add('hidden');
  if (hint) hint.textContent = `已载入 ${capturedFrames.length} 张 · 机位 ${capturedFrames.map(f => f.axis).join(' / ')}`;
  if (AUTO_START) runScan();
}

function clearUpload() {
  capturedFrames = null;
  shotCount = 0;
  $('#file-input').value = '';
  showCapturedPhoto(null);
  $('#btn-clear-upload').classList.add('hidden');
  $('#btn-scan').classList.add('hidden');
  $('#btn-shoot').classList.remove('hidden');
  const hint = $('#upload-hint');
  if (hint) hint.textContent = '支持 JPG / PNG，自动缩到 1024 长边；拍一张正面照即可。';
  runCapture();
}

async function shoot() {
  if (shotCount >= AXES.length || shooting) return;
  shooting = true;

  const vf = $('#viewfinder');
  vf.classList.remove('flash');
  void vf.offsetWidth;
  vf.classList.add('flash');

  capturedFrames = await grabFrames();
  shooting = false;

  if (!capturedFrames) {
    // 没有可用相机也不再退回 mock：直接引导上传照片
    const hint = $('#upload-hint');
    if (hint) hint.textContent = '浏览器没有可用的相机权限：请点上面的「上传照片」选一张图';
    shotCount = 0;
    return;
  }

  shotCount++;
  showCapturedPhoto(capturedFrames[0].dataUrl);
  if (shotCount === 1) {
    setTimeout(() => {
      $('#btn-shoot').classList.add('hidden');
      $('#btn-scan').classList.remove('hidden');
      clearInterval(frameTimer);
      $('#vf-frame').textContent = 'FRAME 0120 / 0120';
      const hint = $('.vf-hint');
      if (hint) hint.style.opacity = '0';
      // 想「按快门就直接开跑」把这里改成 true；默认留一次确认，
      // 免得误触、也免得真实生成时直接把云端额度花掉
      if (AUTO_START) runScan();
    }, 420);
  }
}

/* ------------------------------------------------------------ 04 扫描 */
let scanning = false;

async function runScan() {
  if (scanning) return;

  if (!capturedFrames || !capturedFrames.length) {
    const hint = $('#upload-hint');
    if (hint) hint.textContent = '还没有照片：先上传一张，或允许浏览器使用相机再按快门';
    return;
  }

  scanning = true;
  go('scanning');

  const log = $('#log');
  const pct = $('#scan-pct');
  const retry = $('#btn-retry-scan');
  log.innerHTML = '';
  pct.textContent = '0';
  retry.classList.add('hidden');
  const t0 = Date.now();

  const pushLine = ({ msg, kind }) => {
    const el = document.createElement('div');
    el.className = 'line' + (kind ? ' ' + kind : '');
    const s = Math.floor((Date.now() - t0) / 1000);
    el.innerHTML = `<span class="t">${pad2(s)}s</span><span class="m">${msg}</span>`;
    log.appendChild(el);
    if (log.children.length > 7) log.firstElementChild.remove();
  };

  let shown = 0;
  const setPct = (p) => {
    const tick = () => {
      shown += Math.max(1, Math.ceil((p - shown) / 6));
      if (shown >= p) shown = p;
      pct.textContent = shown;
      if (shown < p) requestAnimationFrame(tick);
    };
    tick();
  };

  const frames = capturedFrames;
  try {
    result = await forgeSpecimen({
      frames,
      mock: false,
      onLog: pushLine,
      onProgress: setPct
    });
  } catch (e) {
    pushLine({ msg: '重建失败：' + e.message, kind: 'hi' });
    retry.classList.remove('hidden');
    scanning = false;
    return;
  }

  await wait(600);
  scanning = false;
  go('model');
}

/* ------------------------------------------------------------ 05 查看 */
async function enterModel() {
  const info = result ? result.info : null;
  $('#m-name').textContent = (info && info.species) || '待鉴定';
  $('#m-latin').textContent = info ? info.latin : '—';
  $('#m-span').textContent = info ? info.wingspan : '—';
  $('#m-len').textContent = info ? info.bodyLength : '—';
  $('#m-mass').textContent = info ? info.mass : '—';

  if (!viewer) {
    viewer = new SpecimenViewer($('#cv-model'));
  }
  // 按 url 复用：同一只不重复解析，换了一只则由 viewer 自己清掉旧的再挂新的
  if (result) {
    try {
      await viewer.loadGLB(result.glb, { animation: info && info.animation });
      viewer.prepareCloud(result.ply).catch(() => {});   // 后台预热点云
      $('#glb-meta').textContent = info && info.joints
        ? `FK ${info.joints} 关节 · ${info.selectedAxis || 'X'} 轴单图生成`
        : '带动画 · 已就绪';
    } catch (e) {
      $('#glb-meta').textContent = '模型加载失败';
      console.error(e);
    }
  }
}

/* ------------------------------------------------------------ 06 档案 */
function enterNaming() {
  const info = result ? result.info : null;
  const rec = (info && info.record) || {};
  const join = (v) => (Array.isArray(v) && v.length ? v.join('、') : '—');
  const first = (v) => (Array.isArray(v) && v.length ? v[0] : (v || '—'));

  $('#d-species').textContent = info ? info.species : '—';
  $('#d-latin').textContent = info ? info.latin : '—';
  $('#d-time').textContent = info ? new Date(info.capturedAt).toLocaleString('zh-CN', { hour12: false }).replace(/\//g, '-') : '—';
  $('#d-points').textContent = info ? info.points : '—';

  // 模型看图识别出的整块档案，直接展示，不再让用户手填名字
  const conf = rec.confidence;
  $('#d-class').textContent = join(rec.classification);
  $('#d-conf').textContent = conf != null
    ? `${Math.round(Number(conf) * 100)}%${rec.needs_review ? ' · 待复核' : ''}` : '—';
  $('#d-features').textContent = join(rec.features);
  $('#d-colors').textContent = join(rec.colors);
  $('#d-structures').textContent = join(rec.structures);
  $('#d-activity').textContent = first(rec.activity);
  $('#d-diet').textContent = rec.diet || '—';
  $('#d-notes').textContent = rec.notes || '—';
}

function autoName(info) {
  // 名字直接用模型认出来的物种名；认不出再退学名，再退占位
  const species = (info && info.species) || '';
  const latin = (info && info.latin) || '';
  if (species && species !== '待鉴定') return species;
  if (latin && latin !== '—') return latin;
  return '未命名标本';
}

function confirmName() {
  const info = result ? result.info : {};
  const name = autoName(info);
  current = store.add({
    name,
    species: info.species || '未知',
    latin: info.latin || '',
    span: info.wingspan || '—',
    len: info.bodyLength || '—',
    mass: info.mass || '—',
    points: info.points || '—',
    glb: result ? result.glb : '',
    ply: result ? result.ply : '',
    job: result ? result.job || '' : '',
    // 动画范围（full/partial/static）与步频：发布页的待机动画要用它
    animation: info.animation || null
  });
  published = false;
  go('release');
}

/* ------------------------------------------------------------ 07 发布 */
async function enterRelease() {
  const btn = $('#btn-release');
  const open = $('#rel-open');
  const status = $('#rel-status');
  $('#rel-title').textContent = current ? `${current.name} 已经准备好了` : '它已经准备好了';
  btn.querySelector('span').textContent = published ? '去看图谱' : '发 布';
  open.classList.toggle('hidden', !published);
  $('#rel-again').classList.toggle('hidden', !published);
  if (!published) status.textContent = '';

  if (published) {
    btn.disabled = false;
    return;
  }

  btn.disabled = true;
  if (!relViewer) relViewer = new SpecimenViewer($('#cv-release'), { autoRotate: true });
  else relViewer.reset();
  if (current && current.glb) {
    try {
      await relViewer.loadGLB(current.glb, { animation: current.animation || null });
      await relViewer.prepareCloud(current.ply);
      btn.disabled = false;
    } catch (e) {
      console.error(e);
      btn.disabled = false;
    }
  } else if (relViewer.model) {
    btn.disabled = false;
  }
}

/** 发布：模型瘦身 → 写进 dist/gallery/ → 公网图谱就能看到 */
async function doRelease() {
  const btn = $('#btn-release');
  const status = $('#rel-status');
  const open = $('#rel-open');

  if (published) {
    // 已发布就当作「去公网图谱看看」，不再指向本地那份预览
    window.open(GALLERY_URL, '_blank', 'noopener');
    return;
  }
  if (!current) return;

  btn.disabled = true;
  btn.querySelector('span').textContent = '正在发布';
  status.textContent = '正在瘦身模型并写入 dist/gallery/…';
  await wait(240);
  try { await relViewer.dissolve(1600); } catch (e) { console.error(e); }

  try {
    const out = await publishSpecimen({
      job: current.job,
      name: current.name,
      owner: (store.me || {}).name || '',
      species: current.species,
      upload: true            // 模型 + 清单都传 COS：公网图谱即时可见
    });
    published = true;
    btn.querySelector('span').textContent = '去看图谱';
    open.classList.remove('hidden');
    $('#rel-again').classList.remove('hidden');
    btn.disabled = false;
    // 只有真的传上 COS，公网图谱（读云端 catalog.json）才会看到这只
    const cloud = out.uploaded ? '· 已同步到云端图谱' : '· 仅写本地，公网图谱不会出现（COS 未上传）';
    status.textContent = `已发布 · ${out.total_mb} MB（贴图 ${out.images_mb} / 几何 ${out.geo_mb}）· 本地共 ${out.total} 只 ${cloud}`;
  } catch (e) {
    console.error(e);
    btn.querySelector('span').textContent = '发 布';
    btn.disabled = false;
    status.textContent = '发布失败：' + e.message;
  }
}

/* ------------------------------------------------------------ 重置 */
function restart() {
  current = null;
  result = null;
  published = false;
  shotCount = 0;
  shooting = false;
  capturedFrames = null;
  showCapturedPhoto(null);
  $('#file-input').value = '';
  $('#btn-clear-upload').classList.add('hidden');
  $('#btn-scan').classList.add('hidden');
  $('#btn-shoot').classList.remove('hidden');
  $('#rel-status').textContent = '';
  $('#rel-open').classList.add('hidden');
  $('#rel-again').classList.add('hidden');
  go('start');
}

/* ------------------------------------------------------------ 事件 */
document.addEventListener('click', (e) => {
  const el = e.target.closest('[data-action]');
  if (!el) return;
  const act = el.dataset.action;
  switch (act) {
    case 'begin':        go('place'); break;
    case 'placed':       go('capture'); break;
    case 'shoot':        shoot(); break;
    case 'upload':       $('#file-input').click(); break;
    case 'clear-upload': clearUpload(); break;
    case 'scan':         runScan(); break;
    case 'retry-scan':   runScan(); break;
    case 'to-naming':    go('naming'); break;
    case 'confirm-name': confirmName(); break;
    case 'release':      doRelease(); break;
    case 'back-model':   go('model'); break;
    case 'again':        restart(); break;
  }
});

$('#file-input').addEventListener('change', async (e) => {
  await useFiles(e.target.files);
});

/* 硬件拍照键桥接：设备端调这个函数即可 */
window.onHardwareCapture = () => {
  if (cur === 'capture') shoot();
};

/* ------------------------------------------------------------ 启动 */
/* 发布后的「打开图谱」指向公网图谱站；本机 gallery.html 只是离线预览 */
$('#rel-open').href = GALLERY_URL;

setHud('start');
$('#app').dataset.screen = 'start';
document.querySelector('.screen[data-screen="start"]').classList.add('is-active');
