/**
 * 主控：屏幕状态机 + 各屏交互
 */
import { store } from './store.js';
import { forgeSpecimen, publishSpecimen, probeMode, GALLERY_URL } from './agent.js';
import { SpecimenViewer } from './specimen.js';
import { Specimen2p5d } from './specimen-2p5d.js';
import { isWinged } from './species.js';
import { ScanScene } from './scan-scene.js';
import { mountModelScreen, fillModelScreen, ensureForest, bindModelRotation } from './model-screen.js';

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
let relScene = null;    // 07 发布：2.5D 粒子（抠图采样）
let published = false;  // 本轮是否已发布成功
let autoPublish = false; // 05 直接点「发布」：进 07 后立刻走发布流程
let capturedAt = '';    // 拍照时刻：档案卡的观察日期/发现时间就用它
let draftName = '';     // 本次标本的展示名（品种 · 序号），05 与 07 共用

/** 本地时刻 → 「YYYY-MM-DDTHH:MM:SS」，给观察记录用 */
function stampNow() {
  const d = new Date();
  const p = (n) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}T${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
}

/** 「YYYY-MM-DDTHH:MM:SS」/「YYYY-MM-DD」→「YYYY.MM.DD HH:MM」，放归铭牌用 */
function formatWhen(raw) {
  const s = String(raw || '').trim();
  const m = s.match(/^(\d{4})[-./](\d{2})[-./](\d{2})(?:[T ](\d{2}):(\d{2}))?/);
  if (!m) return s || '—';
  return `${m[1]}.${m[2]}.${m[3]}${m[4] ? ` ${m[4]}:${m[5]}` : ''}`;
}

/* 桥接模式：采集屏始终是真实相机；replay 时只有生成/扫描盒/放飞走预制输入，
   实拍的照片不上传、不落盘 */
let devMode = 'live';
let replayInput = '';

async function ensureMode() {
  // 每次都重新探测：bridge 重启切换 live/replay 后，开着的页面必须跟上。
  // 之前结果被缓存在 modeTask 里永不更新，bridge 切成 live 后页面仍发
  // mock:true，导致 live 流水线用 mock 照片跑、出来的永远是 mock 标本。
  const h = await probeMode();
  if (h && h.mode === 'replay') {
    devMode = 'replay';
    replayInput = h.input || './assets/mock/beetle_capture.png';
  } else {
    devMode = 'live';
  }
  return devMode;
}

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
  if (name !== 'model') stopSpin();   // 离开模型屏就别再转（免得按住没松开）
  setHud(name);
  const prev = cur;
  cur = name;
  // 离开采集屏就释放摄像头，别让指示灯一直亮着
  if (prev === 'capture' && name !== 'capture') stopCamera();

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
  // 新版 place 屏是落盘动画（无 dome / 感应条）：直接启用按钮
  if (!wrap || !val || !bar || !btn) {
    const done = $('#place-done');
    if (done) done.disabled = false;
    return;
  }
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
const AUTO_START = false;    // true = 快门后直接开跑工作流，不用再点按钮

/* 摄像头：mac / Windows 都走 getUserMedia。
   注意 http://<局域网IP> 不是安全上下文，浏览器会直接拒绝，
   本机用 localhost / 127.0.0.1 或 https 才能开。 */
let camStream = null;
let camDeviceId = '';
let camDeviceCount = 1;   // 实际可用镜头数（只用于决定要不要支持点画面切换）
let camBound = false;

function camHint(text) {
  const hint = $('#upload-hint');
  if (hint) hint.textContent = text || '';
}

function stopCamera() {
  if (camStream) {
    camStream.getTracks().forEach((t) => t.stop());
    camStream = null;
  }
  const v = $('#cam');
  if (v) {
    v.srcObject = null;
    v.classList.remove('on');
  }
}

function cameraErrorText(e) {
  const name = (e && e.name) || '';
  if (name === 'NotAllowedError' || name === 'SecurityError') {
    return '摄像头权限被拒绝：点地址栏的相机图标允许一次';
  }
  if (name === 'NotFoundError' || name === 'OverconstrainedError') {
    return '没有检测到可用摄像头，请检查连接后重试';
  }
  if (name === 'NotReadableError' || name === 'TrackStartError') {
    return '摄像头被别的程序占用了（会议软件 / 相机 App），关掉再试';
  }
  return '摄像头打不开，请重试';
}

/** 打开本机摄像头：优先后置（手机），台式机 / 笔记本自动退回默认摄像头 */
async function startCamera() {
  const v = $('#cam');
  if (!v) return;
  if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
    camHint('这个浏览器不支持调用摄像头');
    return;
  }
  if (!window.isSecureContext) {
    camHint('当前是 http:// 局域网地址，浏览器不允许开摄像头；用 localhost / 127.0.0.1 或 https 打开');
    return;
  }

  if (!camBound) {
    camBound = true;
    // 只在真的有多颗可用镜头时才允许点画面切换（枚举出的个数不可靠，这里按实际设备判定）
    v.addEventListener('click', () => {
      if (camStream && camDeviceCount > 1) switchCamera();
    });
  }

  stopCamera();
  const base = { width: { ideal: 1280 }, height: { ideal: 720 } };
  const attempts = [
    camDeviceId ? { video: { ...base, deviceId: { exact: camDeviceId } } } : null,
    { video: { ...base, facingMode: { ideal: 'environment' } } },
    { video: base },
    { video: true }
  ].filter(Boolean);

  let lastError = null;
  for (const constraints of attempts) {
    try {
      camStream = await navigator.mediaDevices.getUserMedia(constraints);
      break;
    } catch (e) { lastError = e; }
  }

  if (!camStream) {
    camHint(cameraErrorText(lastError));
    camDiag();
    return;
  }

  v.srcObject = camStream;
  v.classList.add('on');
  try { await v.play(); } catch (e) { /* 自动播放被拦时用户点一下即可 */ }

  // 记住当前用的是哪颗镜头，方便切换
  const track = camStream.getVideoTracks()[0];
  const settings = track && track.getSettings ? track.getSettings() : {};
  camDeviceId = settings.deviceId || camDeviceId;

  // 只统计「有设备名、且不是同一颗」的真实镜头：enumerateDevices 常把虚拟/虚拟分身
  // 也列成 videoinput，之前那句「共 2 个」就是这么冒出来的，实际只有一颗。
  try {
    const devices = (await navigator.mediaDevices.enumerateDevices())
      .filter((d) => d.kind === 'videoinput' && d.deviceId && d.label);
    const ids = new Set(devices.map((d) => d.deviceId));
    camDeviceCount = ids.size;
  } catch (e) { camDeviceCount = 1; }
  // 不再提示「共 N 个」——预览正常就是就绪，别拿设备数量打扰用户
  camHint('');
  camDiag();
}

async function switchCamera() {
  try {
    const devices = (await navigator.mediaDevices.enumerateDevices()).filter((d) => d.kind === 'videoinput');
    if (devices.length < 2) return;
    const idx = devices.findIndex((d) => d.deviceId === camDeviceId);
    camDeviceId = devices[(idx + 1) % devices.length].deviceId;
    await startCamera();
  } catch (e) { /* 切换失败就保持当前画面 */ }
}

/* 采集屏永远是真实相机：拍照是真的，只有后面的生成/扫描盒在 replay 时走预制 */
async function runCapture() {
  shotCount = 0;
  shooting = false;
  capturedFrames = null;
  showCapturedPhoto(null);
  $('#btn-shoot').classList.remove('hidden');
  $('#btn-scan').classList.add('hidden');
  $('#btn-retake').classList.add('hidden');
  $('#btn-upload').classList.remove('hidden');
  $('#viewfinder').classList.remove('flash');
  const hint = $('.vf-hint');
  if (hint) hint.style.opacity = '';

  await ensureMode();
  startCamera();
  startFrameTicker();
}

/* 摄像头诊断：流在不在、轨道活没活、video 有没有真的在推进。
   结果写到 #viewfinder 的 data-cam-diag 上（也可以控制台调 window.__camDiag()），
   专治「预览黑着、拍出来空白」却看不出原因的情况。 */
function camDiag() {
  const v = $('#cam');
  const vf = $('#viewfinder');
  const track = camStream && camStream.getVideoTracks ? camStream.getVideoTracks()[0] : null;
  const info = {
    stream: !!camStream,
    track: track ? track.readyState : 'none',
    muted: track ? track.muted : null,
    paused: v ? v.paused : null,
    readyState: v ? v.readyState : null,
    w: v ? v.videoWidth : 0,
    h: v ? v.videoHeight : 0,
    time: v ? Math.round(v.currentTime * 100) / 100 : null
  };
  const text = `stream=${info.stream ? 'yes' : 'no'} track=${info.track} muted=${info.muted} `
    + `paused=${info.paused} readyState=${info.readyState} size=${info.w}x${info.h} t=${info.time}`;
  if (vf) vf.dataset.camDiag = text;
  info.text = text;
  return info;
}
window.__camDiag = camDiag;

/** 取景框底部的帧数走字：拍照前一直滚，拍完定格在 0120 */
function startFrameTicker() {
  clearInterval(frameTimer);
  let f = 0;
  frameTimer = setInterval(() => {
    f = (f + 3) % 9999;
    $('#vf-frame').textContent = `FRAME ${String(f).padStart(4, '0')} / 0120`;
    camDiag();
  }, 120);
}

/** 重新拍摄：丢掉刚拍的那张，回到快门状态（相机不重启，避免黑一下） */
function retake() {
  shotCount = 0;
  shooting = false;
  capturedFrames = null;
  showCapturedPhoto(null);
  $('#btn-shoot').classList.remove('hidden');
  $('#btn-scan').classList.add('hidden');
  $('#btn-retake').classList.add('hidden');
  $('#btn-upload').classList.remove('hidden');
  $('#viewfinder').classList.remove('flash');
  const hint = $('.vf-hint');
  if (hint) hint.style.opacity = '';
  camHint('');
  startFrameTicker();
  if (!camStream) startCamera();
}

/* 送去做模型的图固定是这个像素（正方形）。取景框显示多大不影响它：
   视频流按 cover 居中裁成 1:1 —— 和取景框里看到的一致 —— 再缩放到 CAPTURE_SIZE。
   后端 tools/skill_pipeline.py 里 prepare(..., size=1024) 会把图统一到 1024，
   所以这里给 1024 刚好，不浪费带宽也不被二次缩放；要更大改这个数即可。 */
const CAPTURE_SIZE = 1024;

/** 一次快门取回一张正面图；没有真实相机时返回 null（不再用 mock 顶替） */
async function grabFrames() {
  const v = $('#cam');
  if (!v.classList.contains('on') || !v.videoWidth) return null;

  const c = document.createElement('canvas');
  c.width = CAPTURE_SIZE;
  c.height = CAPTURE_SIZE;
  const ctx = c.getContext('2d');
  ctx.imageSmoothingEnabled = true;
  ctx.imageSmoothingQuality = 'high';

  // 取景框是 1:1 + object-fit: cover，这里按同样方式取中间那块再缩放
  const sw = v.videoWidth;
  const sh = v.videoHeight;
  const scale = Math.max(CAPTURE_SIZE / sw, CAPTURE_SIZE / sh);
  const dw = sw * scale;
  const dh = sh * scale;
  ctx.drawImage(v, (CAPTURE_SIZE - dw) / 2, (CAPTURE_SIZE - dh) / 2, dw, dh);

  const dataUrl = c.toDataURL('image/png');
  const frames = [];
  for (let i = 0; i < AXES.length; i++) {
    frames.push({ axis: AXES[i], dataUrl });
  }
  return frames;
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
    // 没有可用相机：提示一句，并顺手再申请一次（权限刚允许时第一下常是空的）
    shotCount = 0;
    if (!camStream) {
      camHint('摄像头还没就绪，可以再按一次');
      startCamera();
    }
    return;
  }

  shotCount++;
  showCapturedPhoto(capturedFrames[0].dataUrl);
  // 白色「开始记录」立刻撤掉：它比照片卡宽（大屏 860px），晚 420ms 才隐藏的话，
  // 会在卡片两侧露出一条白边再消失 —— 就是那下「闪」。
  $('#btn-shoot').classList.add('hidden');
  $('#btn-upload').classList.add('hidden');
  if (shotCount === 1) {
    setTimeout(() => {
      enterShotState();
      // 想「按快门就直接开跑」把这里改成 true；默认留一次确认，
      // 免得误触、也免得真实生成时直接把云端额度花掉
      if (AUTO_START) runScan();
    }, 420);
  }
}

/** 拍到 / 传到一张图之后的公共状态：出「开始生成/重新拍摄」，停帧计数 */
function enterShotState() {
  $('#btn-shoot').classList.add('hidden');
  $('#btn-upload').classList.add('hidden');
  $('#btn-scan').classList.remove('hidden');
  $('#btn-retake').classList.remove('hidden');
  clearInterval(frameTimer);
  $('#vf-frame').textContent = 'FRAME 0120 / 0120';
  const hint = $('.vf-hint');
  if (hint) hint.style.opacity = '0';
  // 档案卡的「观察日期/发现时间」就取拍照这一刻
  capturedAt = stampNow();
}

/** 上传图片入口：把用户选的图按快门同样规则（cover 居中裁 1:1 → 1024）送进链路 */
function acceptUploadedPhoto(file) {
  if (!file || !file.type.startsWith('image/')) return;
  const url = URL.createObjectURL(file);
  const img = new Image();
  img.onload = () => {
    const c = document.createElement('canvas');
    c.width = c.height = CAPTURE_SIZE;
    const ctx = c.getContext('2d');
    ctx.imageSmoothingEnabled = true;
    ctx.imageSmoothingQuality = 'high';
    const scale = Math.max(CAPTURE_SIZE / img.naturalWidth, CAPTURE_SIZE / img.naturalHeight);
    const dw = img.naturalWidth * scale;
    const dh = img.naturalHeight * scale;
    ctx.drawImage(img, (CAPTURE_SIZE - dw) / 2, (CAPTURE_SIZE - dh) / 2, dw, dh);
    URL.revokeObjectURL(url);
    const dataUrl = c.toDataURL('image/png');
    capturedFrames = [{ axis: 'X', dataUrl }];
    shotCount = 1;
    shooting = false;
    showCapturedPhoto(dataUrl);
    enterShotState();
    camHint('已用上传的照片，点「开始生成标本」继续');
  };
  img.onerror = () => {
    URL.revokeObjectURL(url);
    camHint('这张图读不出来，换一张试试');
  };
  img.src = url;
}

/* ------------------------------------------------------------ 04 扫描 */
let scanning = false;
let scanScene = null;

/** 扫描场景每帧回报：进度 / 完成态 */
function onScanUpdate({ phase, pct }) {
  const p = $('#scan-pct');
  if (p) {
    // 实体模型显影完成后、工作流 done 之前：继续显示后端真实进度（绑骨/动画/点云/档案）
    p.textContent = (phase === 'complete' && !result && scanScene) ? scanScene.realPct : pct;
  }

  if (phase !== 'complete') return;
  // 显影完成但 done 还没到（后期步骤仍在跑）：先不解锁「查看标本」
  if (!result) {
    const hint = $('#scan-hint');
    if (hint) hint.textContent = '标本已就绪 · 后期处理中';
    return;
  }
  finishScanUI();
}

/** done 到达后的完成态 UI（幂等，重复调用无害） */
function finishScanUI() {
  const state = $('#scan-state');
  const hint = $('#scan-hint');
  const btn = $('#btn-scan-next');
  $('#scan-title').textContent = '扫描完成';
  if (state) state.textContent = '扫描完成';
  if (hint) hint.textContent = '标本已就绪 · 拖动旋转，双指缩放';
  // 收尾：读数滚到最后一个阶段
  advanceScanStepTo(SCAN_STEPS.length - 1);
  if (btn) {
    btn.disabled = false;
    btn.innerHTML = '查看标本<em>↗</em>';
    btn.setAttribute('data-action', 'scan-next');
  }
}

/* agent 流水线的细阶段（SSE stage id）→ 屏上汇总展示的几个步骤 */
const SCAN_STEPS = [
  { ids: ['cutout', 'prepare'],           label: '抠图预处理' },
  { ids: ['generate'],                    label: '生成 3D 模型' },
  { ids: ['inspect', 'rig', 'validate'],  label: '识别与绑骨' },
  { ids: ['animate'],                     label: '待机动画' },
  { ids: ['identify'],                    label: '观察档案' },
];

/* 滚动式阶段读数：一行只显示当前阶段，完成一个阶段整行向上滚出、
   下一阶段的字滚进来。连续跳多个阶段时逐条滚，不跳变。 */
let scanStepIdx = 0;
let scanStepTarget = 0;
let scanDoneIds = new Set();
let scanRollBusy = false;

function resetScanSteps() {
  const roll = $('#scan-steps-roll');
  if (!roll) return;
  scanStepIdx = 0;
  scanStepTarget = 0;
  scanDoneIds = new Set();
  scanRollBusy = false;
  roll.style.transition = 'none';
  roll.style.transform = 'translateY(0)';
  roll.innerHTML = `<span class="cur"><i></i>${SCAN_STEPS[0].label}</span>`;
}

/** 把读数滚到第 target 个阶段（逐条滚动） */
function advanceScanStepTo(target) {
  const roll = $('#scan-steps-roll');
  if (!roll) return;
  scanStepTarget = Math.min(target, SCAN_STEPS.length - 1);
  if (scanRollBusy) return;
  scanRollBusy = true;
  const stepOnce = () => {
    if (scanStepIdx >= scanStepTarget || scanStepIdx >= SCAN_STEPS.length - 1) {
      scanRollBusy = false;
      return;
    }
    scanStepIdx++;
    const next = document.createElement('span');
    next.className = 'next';
    next.innerHTML = `<i></i>${SCAN_STEPS[scanStepIdx].label}`;
    roll.appendChild(next);
    roll.style.transition = '';
    roll.style.transform = 'translateY(-50%)';
    setTimeout(() => {
      // 动画收尾：复位到单行，再滚下一条
      roll.style.transition = 'none';
      roll.style.transform = 'translateY(0)';
      roll.innerHTML = `<span class="cur"><i></i>${SCAN_STEPS[scanStepIdx].label}</span>`;
      requestAnimationFrame(() => requestAnimationFrame(stepOnce));
    }, 480);
  };
  stepOnce();
}

// stage 事件（{id, state}）驱动滚动：start 追到该阶段，done 齐了整组就滚下一阶段
function markScanStep(id, st) {
  const g = SCAN_STEPS.findIndex(s => s.ids.includes(id));
  if (g < 0) return;
  if (st === 'done') {
    scanDoneIds.add(id);
    const s = SCAN_STEPS[g];
    if (g === scanStepIdx && s.ids.every(x => scanDoneIds.has(x))) {
      advanceScanStepTo(scanStepIdx + 1);
    }
  } else if (st === 'start' && g > scanStepIdx) {
    advanceScanStepTo(g);
  }
}

async function runScan() {
  if (scanning) return;

  await ensureMode();

  if (!capturedFrames || !capturedFrames.length) {
    const hint = $('#upload-hint');
    if (hint) hint.textContent = '还没有照片：允许浏览器使用相机后再按一次快门';
    return;
  }

  scanning = true;
  result = null;
  draftName = '';
  go('scanning');

  const pct = $('#scan-pct');
  const state = $('#scan-state');
  const title = $('#scan-title');
  const sub = $('#scan-sub');
  const hint = $('#scan-hint');
  const next = $('#btn-scan-next');

  if (pct) pct.textContent = '0';
  if (state) state.textContent = 'agent 工作中';
  resetScanSteps();
  if (title) title.textContent = '正在生成数字身影 ......';
  if (sub) sub.textContent = '透明观察盒';
  if (hint) hint.textContent = '射线正在采集昆虫与观察盒的表面';
  if (next) {
    next.disabled = true;
    next.innerHTML = '生成中<em>↗</em>';
    next.setAttribute('data-action', '');
  }

  try {
    if (!scanScene) scanScene = new ScanScene($('#cv-scan'), { onUpdate: onScanUpdate });
    scanScene.reset();
    scanScene.begin();

    const replay = devMode === 'replay';
    let revealed = false;
    let previewCutout = '';
    let previewKind = '';
    let previewLayout = null;
    const generated = await forgeSpecimen({
      frames: replay ? null : capturedFrames,
      mock: replay,
      capturedAt,
      onStage: (s) => markScanStep(s.id, s.state),
      onProgress: (p) => scanScene && scanScene.setProgress(p),
      onPreview: (d) => {
        if (d && d.cutout) {
          previewCutout = d.cutout;
          previewKind = d.kind || previewKind;
          previewLayout = d.display_layout || previewLayout;
        }
      },
      onArtifact: () => {
        // 4 单图生成 3D 完成：抠图粒子即刻进盒显影，绑骨/动画/点云继续在后面跑
        if (revealed || !previewCutout) return;
        revealed = true;
        scanScene.revealCutout(previewCutout, { kind: previewKind || 'ground', layout: previewLayout })
          .catch((e) => { revealed = false; console.warn('[scan] 提前显影失败：', e); });
      }
    });
    if (state) state.textContent = '正在载入标本';
    const info = generated.info || {};
    if (!revealed) {
      await scanScene.revealCutout(
        generated.cutout || (info.replay ? generated.input || replayInput : ''),
        { kind: specimenKind(info), layout: info.layout }
      );
    }
    result = generated;
    if (result.input) replayInput = result.input;
    scanScene.setDone();
    // 提前显影时 complete 早已触发、onUpdate 不会再发：这里补完成态 UI
    if (scanScene.mode === 'complete') finishScanUI();
    const rec = info.record || {};
    if (sub) sub.textContent = `${rec.name_zh || info.species || '标本'} · 透明观察盒`;
    const encEl = $('#scan-enc');
    if (encEl) encEl.textContent = rec.encounter?.encounter_id || 'ENCOUNTER-001';
  } catch (error) {
    scanScene?.reset();
    if (state) state.textContent = '标本加载失败';
    if (hint) hint.textContent = error.message;
    if (next) {
      next.disabled = false;
      next.innerHTML = '重新扫描<em>↗</em>';
      next.setAttribute('data-action', 'retry-scan');
    }
    console.warn('[scan] 标本未就绪', error);
  } finally {
    scanning = false;
  }
}

// 扫描屏点「查看标本」：按钮先转圈，后台把 GLB 预载进模型屏的 viewer，
// 装好（且至少转约 0.9s）再切屏，模型一进屏就是就绪状态，不再干等
async function preloadModelThenGo() {
  const btn = $('#btn-scan-next');
  const started = performance.now();
  if (btn) {
    btn.disabled = true;
    btn.classList.add('is-loading');
    btn.innerHTML = '<span class="spin" aria-hidden="true"></span>标本生成中';
  }
  try {
    if (result) {
      if (!viewer) viewer = new SpecimenViewer($('#cv-model'));
      await viewer.loadGLB(result.glb, { animation: result.info.animation, kind: specimenKind(result.info), headAxis: result.info.head_axis });
    }
  } catch (e) {
    console.warn('[scan-next] 模型预载失败，进屏后再试', e);
  }
  await wait(Math.max(0, 900 - (performance.now() - started)));
  if (btn) {
    btn.disabled = false;
    btn.classList.remove('is-loading');
    btn.innerHTML = '查看标本<em>↗</em>';
  }
  go('model');
}

/* ------------------------------------------------------------ 05 查看 */
const modelScreen = $('[data-screen="model"]');
mountModelScreen(modelScreen);

async function enterModel() {
  ensureForest($('#cv-forest'));
  // 展示名（品种 · 序号）：05 标题与 07 铭牌共用；回放先把上一轮演示记录清掉，序号才从 001 起
  let name = current?.name || '';
  if (!name && result) {
    if (result.info?.replay) store.dropDemoSpecimens();
    draftName = draftName || autoName(result.info);
    name = draftName;
  }
  fillModelScreen(modelScreen, result?.info, name);
  if (!result) return;
  try {
    if (!viewer) viewer = new SpecimenViewer($('#cv-model'));
    viewer._resize();
    await viewer.loadGLB(result.glb, { animation: result.info.animation, kind: specimenKind(result.info), headAxis: result.info.head_axis });
  } catch (error) {
    console.error('[model] 模型加载失败', error);
  }
}

const stopSpin = bindModelRotation(() => viewer, () => cur === 'model');

/* ------------------------------------------------------------ 06 档案 */
function enterNaming() {
  const info = result ? result.info : null;
  const rec = (info && info.record) || {};
  const join = (v) => (Array.isArray(v) && v.length ? v.join('、') : '—');
  const first = (v) => (Array.isArray(v) && v.length ? v[0] : (v || '—'));

  $('#d-species').textContent = info ? info.species : '—';
  $('#d-latin').textContent = info ? info.latin : '—';
  $('#d-time').textContent = info ? new Date(info.capturedAt).toLocaleString('zh-CN', { hour12: false }).replace(/\//g, '-') : '—';
  const dPoints = $('#d-points');
  if (dPoints) dPoints.textContent = info ? info.points : '—';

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

/** 品种名：模型认出来的物种名，认不出退学名，再退占位。
    编号按这个「品种」归堆，所以单独的提取出来复用 */
function varietyOf(spec) {
  const species = (spec && spec.species) || '';
  const latin = (spec && spec.latin) || '';
  if (species && species !== '待鉴定' && species !== '未知') return species;
  if (latin && latin !== '—') return latin;
  return '未命名标本';
}

function autoName(info) {
  // 命名规则：品种 · 三位序号（同一品种在本地收藏里的第几只），如「天牛 · 001」
  const variety = varietyOf(info);
  const same = store.mine().filter((s) => varietyOf(s) === variety).length;
  return `${variety} · ${String(same + 1).padStart(3, '0')}`;
}

/** 形态（winged/ground）：档案给了 kind 就直接用，没有才按分类词面推断 */
function specimenKind(info = {}) {
  if (info.kind === 'winged' || info.kind === 'ground') return info.kind;
  const rec = info.record || {};
  return isWinged(rec.classification, rec.structures, rec.name_zh, rec.scientific) ? 'winged' : 'ground';
}

function confirmName() {
  const info = result ? result.info : {};
  const replay = !!info.replay;
  // 回放 / 占位流程是演示：库里只留这一条，新的一轮覆盖上一轮，
  // 所以每次演示进来都是「品种1号」；真实生成的记录不受影响
  if (replay) store.dropDemoSpecimens();
  const name = draftName || autoName(info);
  draftName = '';
  current = store.add({
    name,
    replay,
    species: info.species || '未知',
    latin: info.latin || '',
    span: info.wingspan || '—',
    len: info.bodyLength || '—',
    mass: info.mass || '—',
    glb: result ? result.glb : '',
    job: result ? result.job || '' : '',
    kind: specimenKind(info),
    // 动画范围（full/partial/static）与步频：发布页的待机动画要用它
    animation: info.animation || null
  });
  published = false;
  go('release');
}

/* ------------------------------------------------------------ 07 发布 */
/** 07 放归页的三行铭牌：名字大一号，相遇时间 / 体长小一号 */
function fillReleaseCard() {
  const card = $('#rel-card');
  if (!card) return;
  const rec = (result?.info?.record) || {};
  const cmText = (v) => (Array.isArray(v) && v.length === 2 ? `${v[0]}～${v[1]}cm`
    : (typeof v === 'number' && v > 0 ? `${v}cm` : ''));
  const size = cmText(rec.body_length_cm) || cmText(rec.wingspan_cm) || '';
  const when = capturedAt || current?.date || rec.encounter?.date || '';
  $('#rel-card-name').textContent = current?.name || '—';
  $('#rel-card-when').textContent = when ? `相遇于：${formatWhen(when)}` : '相遇于：—';
  const sizeEl = $('#rel-card-size');
  sizeEl.textContent = size ? `体长：${size}` : '';
  sizeEl.hidden = !size;
  card.hidden = !current;
}

async function enterRelease() {
  ensureForest($('#cv-release-forest'));
  const btn = $('#btn-release');
  const open = $('#rel-open');
  const status = $('#rel-status');
  $('#rel-title').textContent = '让生命回归自然';
  fillReleaseCard();
  btn.querySelector('span').textContent = '确认放归';
  // 这一屏只留一个主按钮：状态行、打开图谱、再看看、再放一只都不出现
  open.classList.add('hidden');
  // 发布成功后保留「再放一只」：展台要能重新开始，不能只靠刷新
  $('#rel-again').classList.toggle('hidden', !published);
  status.textContent = '';
  status.classList.add('hidden');

  if (published) {
    btn.disabled = false;
    return;
  }

  btn.disabled = true;
  const canvas = $('#cv-release');
  canvas.style.visibility = 'hidden';
  const cutout = result?.cutout || (devMode === 'replay' ? result?.input || replayInput : '');
  try {
    if (!cutout) throw new Error('没有透明抠图');
    if (!relScene) relScene = new Specimen2p5d(canvas, { releasePreview: true });
    canvas.closest('.screen').dataset.kind = current.kind;
    await relScene.load(cutout, {
      kind: current.kind, layout: result?.info.layout,
      palette: /月蛾|actias/i.test(`${current.species} ${current.latin}`) ? 'luna' : ''
    });
    canvas.style.visibility = '';
  } catch (e) {
    console.error('[release] 2.5D 粒子生成失败', e);
    autoPublish = false;
    status.textContent = '标本预览加载失败';
    status.classList.remove('hidden');
  }
  btn.disabled = false;

  // 05 直接点「发布」：这一屏不用停留，直接发
  if (autoPublish) {
    autoPublish = false;
    await doRelease();
    return;
  }
}

/** 「去看图谱」：发布后一律进公网图谱；replay 演示才看本地离线预览 */
function galleryHref() {
  if (current?.replay) return './gallery.html?replay=1#replay-' + current.kind;
  return GALLERY_URL;
}

/** 发布：模型瘦身 → 写进 dist/gallery/ → 图谱页就能看到 */
async function doRelease() {
  const btn = $('#btn-release');
  const status = $('#rel-status');

  if (published) {
    // 已发布就当作「去看图谱看看」
    window.open(galleryHref(), '_blank', 'noopener');
    return;
  }
  if (!current) return;

  btn.disabled = true;
  btn.querySelector('span').textContent = '正在发布';
  status.textContent = '';

  // 回放演示：只在本地演一遍，不写 catalog。图谱里只会多出「真的放飞」的那几只
  if (current.replay) {
    published = true;
    btn.querySelector('span').textContent = '确认放归';
    btn.disabled = false;
    $('#rel-again').classList.remove('hidden');
    return;
  }

  try {
    const out = await publishSpecimen({
      job: current.job,
      name: current.name,
      owner: (store.me || {}).name || '',
      species: current.species,
      // 发布即传 COS，公网图谱立刻能看到（需要 COS_SECRET_ID / COS_SECRET_KEY / COS_BUCKET）
      upload: true
    });
    published = true;
    btn.querySelector('span').textContent = '去看图谱';
    $('#rel-again').classList.remove('hidden');
    btn.disabled = false;
    // 体积/贴图这些工程数字只留在控制台
    console.info('[publish]', out);
  } catch (e) {
    console.error(e);
    btn.querySelector('span').textContent = '确认放归';
    btn.disabled = false;
    // 只有在出错时才把提示露出来，正常流程屏幕上不多一行字
    status.classList.remove('hidden');
    status.textContent = '发布失败：' + e.message;
  }
}

/* ------------------------------------------------------------ 重置 */
function restart() {
  current = null;
  result = null;
  published = false;
  autoPublish = false;
  draftName = '';
  shotCount = 0;
  shooting = false;
  capturedFrames = null;
  showCapturedPhoto(null);
  $('#btn-scan').classList.add('hidden');
  $('#btn-retake').classList.add('hidden');
  $('#btn-shoot').classList.remove('hidden');
  $('#btn-upload').classList.remove('hidden');
  $('#rel-status').textContent = '';
  $('#rel-status').classList.add('hidden');
  $('#rel-open').classList.add('hidden');
  $('#rel-again').classList.add('hidden');
  $('#btn-release').querySelector('span').textContent = '确认放归';
  // 再放一只 = 把观察罩打开、放下一只，所以要回到 02 入罩，
  // 不是回到 01 的开场动画（那等于把整站重来一遍）。
  go('place');
}

/* ------------------------------------------------------------ 事件 */
document.addEventListener('click', (e) => {
  const el = e.target.closest('[data-action]');
  if (!el) return;
  const act = el.dataset.action;
  switch (act) {
    // 遮罩 280ms 就压上来，:active 只存在手指按着的那几十毫秒，看不清。
    // 先把按下态钉住 130ms 再切屏，按下去的反馈才真的能被看见。
    case 'begin':
      el.classList.add('is-pressed');
      // 演完按下态再移除，免得下次回到开始屏时按钮还是压着的
      setTimeout(() => { el.classList.remove('is-pressed'); go('place'); }, 130);
      break;
    // 放罩屏同理：先演完按下态再切
    case 'placed':
      el.classList.add('is-pressed');
      setTimeout(() => { el.classList.remove('is-pressed'); go('capture'); }, 130);
      break;
    case 'shoot':        shoot(); break;
    case 'upload-photo': $('#photo-input').click(); break;
    case 'retake':       retake(); break;
    // 生成标本同理：先演完按下态再进扫描屏
    case 'scan':
      el.classList.add('is-pressed');
      setTimeout(() => { el.classList.remove('is-pressed'); runScan(); }, 130);
      break;
    case 'retry-scan':   runScan(); break;
    case 'to-naming':    go('naming'); break;
    case 'to-release':   autoPublish = true; confirmName(); break;
    case 'scan-next':    preloadModelThenGo(); break;
    case 'confirm-name': confirmName(); break;
    case 'release':      doRelease(); break;
    case 'back-model':   go('model'); break;
    case 'again':        restart(); break;
  }
});

/* 硬件拍照键桥接：设备端调这个函数即可 */
window.onHardwareCapture = () => {
  if (cur === 'capture') shoot();
};

/* 上传照片：选中文件就走和快门同一条链路 */
$('#photo-input').addEventListener('change', (e) => {
  const file = e.target.files && e.target.files[0];
  e.target.value = '';    // 允许连续选同一张
  if (cur === 'capture') acceptUploadedPhoto(file);
});

/* ------------------------------------------------------------ 启动 */
/* 发布后的「打开图谱」指向公网图谱站；本机 gallery.html 只是离线预览 */
$('#rel-open').href = GALLERY_URL;

setHud('start');
$('#app').dataset.screen = 'start';
document.querySelector('.screen[data-screen="start"]').classList.add('is-active');

// 启动就先问一次桥接模式：replay 时进采集屏直接用预制照片，不弹相机权限
ensureMode();
