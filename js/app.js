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
  start: 'Start', place: 'Place', capture: 'Capture',
  scanning: 'Reconstruct', model: 'Specimen', naming: 'Record',
  release: 'Release'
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
  val.textContent = 'Waiting for organism';
  bar.style.width = '0%';
  btn.disabled = true;

  placeTimers.push(setTimeout(() => {
    val.textContent = 'Activity detected · calibrating';
    bar.style.width = '52%';
  }, 1500));

  placeTimers.push(setTimeout(() => {
    wrap.dataset.state = 'ready';
    val.textContent = 'Seated · 0.42 g';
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
    return 'Camera permission denied: click the camera icon in the address bar and allow once';
  }
  if (name === 'NotFoundError' || name === 'OverconstrainedError') {
    return 'No camera found. Check the connection and try again';
  }
  if (name === 'NotReadableError' || name === 'TrackStartError') {
    return 'The camera is in use by another app (meeting / camera app). Close it and retry';
  }
  return 'Camera failed to open. Try again';
}

/** 打开本机摄像头：优先后置（手机），台式机 / 笔记本自动退回默认摄像头 */
async function startCamera() {
  const v = $('#cam');
  if (!v) return;
  if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
    camHint('This browser cannot access the camera');
    return;
  }
  if (!window.isSecureContext) {
    camHint('This plain http:// LAN address cannot use the camera; open it via localhost / 127.0.0.1 or https');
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
      camHint('Camera is not ready yet — press again');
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
      // 想「按快门就直接开跑」把 AUTO_START 改成 true；默认留一次确认，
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
    camHint('Using the uploaded photo. Tap "Generate" to continue');
  };
  img.onerror = () => {
    URL.revokeObjectURL(url);
    camHint('Could not read this image. Try another one');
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
    if (hint) hint.textContent = 'Ready · post-processing';
    return;
  }
  finishScanUI();
}

/** done 到达后的完成态 UI（幂等，重复调用无害） */
function finishScanUI() {
  const state = $('#scan-state');
  const hint = $('#scan-hint');
  const btn = $('#btn-scan-next');
  $('#scan-title').textContent = 'Scan complete';
  if (state) state.textContent = 'Scan complete';
  if (hint) hint.textContent = 'Ready · drag to rotate, pinch to zoom';
  // 收尾：读数滚到最后一个阶段
  advanceScanStepTo(SCAN_STEPS.length - 1);
  if (btn) {
    btn.disabled = false;
    btn.innerHTML = 'View';
    btn.setAttribute('data-action', 'scan-next');
  }
}

/* agent 流水线的细阶段（SSE stage id）→ 屏上汇总展示的几个步骤 */
const SCAN_STEPS = [
  { ids: ['cutout', 'prepare'],           label: 'Cutout prep' },
  { ids: ['generate'],                    label: 'Generate 3D model' },
  { ids: ['inspect', 'rig', 'validate'],  label: 'Analyze & rig' },
  { ids: ['animate'],                     label: 'Idle animation' },
  { ids: ['identify'],                    label: 'Observation record' },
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
    if (hint) hint.textContent = 'No photo yet: allow camera access and press the shutter again';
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
  if (state) state.textContent = 'Agent working';
  resetScanSteps();
  if (title) title.textContent = 'Generating a Digital Form...';
  if (sub) sub.textContent = 'Transparent observation box';
  if (hint) hint.textContent = 'Scanning the insect and the surface of the observation box';
  if (next) {
    next.disabled = true;
    next.innerHTML = 'Generating...';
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
          .catch((e) => { revealed = false; console.warn('[scan] early reveal failed:', e); });
      }
    });
    if (state) state.textContent = 'Loading';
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
    if (sub) sub.textContent = `${rec.name_zh || info.species || 'Unidentified'} · transparent observation box`;
    const encEl = $('#scan-enc');
    if (encEl) encEl.textContent = rec.encounter?.encounter_id || 'ENCOUNTER-001';
  } catch (error) {
    scanScene?.reset();
    if (state) state.textContent = 'Failed to load';
    if (hint) hint.textContent = error.message;
    if (next) {
      next.disabled = false;
      next.innerHTML = 'Rescan';
      next.setAttribute('data-action', 'retry-scan');
    }
    console.warn('[scan] specimen not ready', error);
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
    btn.innerHTML = '<span class="spin" aria-hidden="true"></span>Generating';
  }
  try {
    if (result) {
      if (!viewer) viewer = new SpecimenViewer($('#cv-model'));
      await viewer.loadGLB(result.glb, { animation: result.info.animation, kind: specimenKind(result.info), headAxis: result.info.head_axis });
    }
  } catch (e) {
    console.warn('[scan-next] model preload failed, retry on entering the screen', e);
  }
  await wait(Math.max(0, 900 - (performance.now() - started)));
  if (btn) {
    btn.disabled = false;
    btn.classList.remove('is-loading');
    btn.innerHTML = 'View';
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
    console.error('[model] model failed to load', error);
  }
}

const stopSpin = bindModelRotation(() => viewer, () => cur === 'model');

/* 调试用：控制台/自动化测试里看模型屏当前状态 */
window.__model = () => viewer;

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
    ? `${Math.round(Number(conf) * 100)}%${rec.needs_review ? ' · needs review' : ''}` : '—';
  $('#d-features').textContent = join(rec.features);
  $('#d-colors').textContent = join(rec.colors);
  $('#d-structures').textContent = join(rec.structures);
  $('#d-activity').textContent = first(rec.activity);
  $('#d-diet').textContent = rec.diet || '—';
  $('#d-notes').textContent = rec.notes || '—';
}

/** 品种名：模型认出来的物种名，认不出退学名，再退占位。
    只负责「怎么显示」，归堆不用它——中文名模型每次都可能换个说法（皮蠹 / 白腹皮蠹）。 */
function varietyOf(spec) {
  const species = String((spec && spec.species) || '').replace(/^疑似/, '').trim();
  const latin = String((spec && spec.latin) || '').replace(/\s+/g, ' ').trim();
  if (species && !['待鉴定', '未知', '未命名标本', 'Unidentified', 'Unknown', 'Untitled'].includes(species)) return species;
  if (latin && latin !== '—') return latin;
  return 'Untitled';
}

/* 学名里的 sp./cf. 之类只是「没定到种」的标记，不是种加词 */
const LATIN_STOP = new Set(['sp', 'spp', 'cf', 'aff', 'indet', 'nr', 'var', 'subsp']);

/** 把一条记录拆成可比较的身份：种级学名 → 属 → 中文属名 → 中文名。
    模型的中文名不稳定，学名（尤其属名）才是跨次识别能对上的锚点。 */
function taxonIdentity(spec) {
  const taxon = (spec && (spec.taxon || spec.record)) || {};
  const sci = String((spec && spec.latin) || taxon.scientific || '')
    .toLowerCase().replace(/[^a-z\s]/g, ' ').trim()
    .split(/\s+/).filter(Boolean);
  const genus = sci[0] || '';
  const epithet = sci[1] && !LATIN_STOP.has(sci[1]) ? sci[1] : '';
  const cls = (taxon.classification || []).filter((x) => typeof x === 'string');
  const zh = String((spec && spec.species) || taxon.name_zh || '')
    .replace(/^疑似/, '').replace(/[（(].*?[)）]/g, '').trim();
  return {
    species: epithet ? `${genus} ${epithet}` : '',
    genus,
    zhGenus: cls.find((x) => x.endsWith('属')) || '',
    zh: /待鉴定|未知|未命名/.test(zh) ? '' : zh
  };
}

/** 两条记录是不是同一品种：种级学名一致 → 合并；只到属级也能合并；
    学名全缺时才退回中文名（含「白腹皮蠹」⊃「皮蠹」这种下位名）。 */
function sameTaxon(a, b) {
  const x = taxonIdentity(a);
  const y = taxonIdentity(b);
  if (x.species && y.species) return x.species === y.species;
  if (x.genus && y.genus) return x.genus === y.genus;
  if (x.zhGenus && y.zhGenus) return x.zhGenus === y.zhGenus;
  if (x.zh && y.zh) {
    if (x.zh === y.zh) return true;
    const short = x.zh.length <= y.zh.length ? x.zh : y.zh;
    const long = short === x.zh ? y.zh : x.zh;
    return short.length >= 2 && long.endsWith(short);
  }
  return false;
}

function autoName(info) {
  // 命名规则：品种 · 三位序号（同一品种在本地收藏里的第几只），如「天牛 · 001」
  const mine = store.mine();
  const hit = mine.find((s) => sameTaxon(s, info));
  // 认出来是同一品种就沿用已有记录的显示名：第二只识别成「白腹皮蠹」也接着叫「皮蠹 · 002」
  const variety = hit ? varietyOf(hit) : varietyOf(info);
  const same = hit ? mine.filter((s) => sameTaxon(s, hit)).length : 0;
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
    species: info.species || 'Unknown',
    latin: info.latin || '',
    // 学名 + 分类阶元：下次同种再拍时按它归堆，中文名漂移（皮蠹 / 白腹皮蠹）不影响序号
    taxon: {
      scientific: info.latin || '',
      classification: (info.record && info.record.classification) || []
    },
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
  $('#rel-card-when').textContent = when ? `Encountered: ${formatWhen(when)}` : 'Encountered: —';
  const sizeEl = $('#rel-card-size');
  sizeEl.textContent = size ? `Body length: ${size}` : '';
  sizeEl.hidden = !size;
  card.hidden = !current;
}

async function enterRelease() {
  ensureForest($('#cv-release-forest'));
  const btn = $('#btn-release');
  const open = $('#rel-open');
  const status = $('#rel-status');
  $('#rel-title').textContent = 'Let Life Return to Nature';
  fillReleaseCard();
  // 顺手把上一轮的转圈收掉（失败重试 / 返回这一屏时可能还挂着）
  setReleaseLoading(false, 'I Have Released the insect');
  // 这一屏只留一个主按钮：状态行、打开图谱、再看看、再放一只都不出现
  open.classList.add('hidden');
  // 「Release another」从进入这一屏就可见：确认放归这一步就能直接放下一只，不必等发布完成
  $('#rel-again').classList.remove('hidden');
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
    if (!cutout) throw new Error('No transparent cutout');
    if (!relScene) relScene = new Specimen2p5d(canvas, { releasePreview: true });
    canvas.closest('.screen').dataset.kind = current.kind;
    await relScene.load(cutout, {
      kind: current.kind, layout: result?.info.layout,
      palette: /月蛾|actias/i.test(`${current.species} ${current.latin}`) ? 'luna' : ''
    });
    canvas.style.visibility = '';
  } catch (e) {
    console.error('[release] 2.5D particle generation failed', e);
    autoPublish = false;
    status.textContent = 'Preview failed to load';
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

/** 「去看图谱」：replay / live 一律进公网图谱。
    replay 只是进去看，doRelease 里不会上传任何东西、也不写 catalog。
    注意 GALLERY_URL 是站点根：公网那份是整站部署（根是 index.html 应用首页），
    图谱页在同一个站点的 gallery.html——只给根地址会把「开始屏」装进 iframe。 */
function galleryHref() {
  try {
    const u = new URL(GALLERY_URL, location.href);
    if (u.pathname.endsWith('/')) u.pathname += 'gallery.html';
    return u.href;
  } catch (e) {
    return GALLERY_URL;
  }
}

/** 在 URL 的 ? 里加参数，但不要污染 #hash（回放定位靠 hash） */
function withParams(url, params) {
  const [head, hash] = String(url).split('#');
  const sep = head.includes('?') ? '&' : '?';
  return head + sep + params + (hash ? '#' + hash : '');
}

/** 发布按钮上的转圈：反馈只留在按钮上，不整屏闪 */
function setReleaseLoading(on, label) {
  const btn = $('#btn-release');
  if (!btn) return;
  const span = btn.querySelector('span');
  if (label && span) span.textContent = label;
  btn.classList.toggle('is-loading', on);
  btn.disabled = on;
  let spin = btn.querySelector('.spin');
  if (on && !spin) {
    spin = document.createElement('i');
    spin.className = 'spin';
    spin.setAttribute('aria-hidden', 'true');
    btn.insertBefore(spin, btn.firstChild);
  } else if (!on && spin) {
    spin.remove();
  }
}

/** 07 屏点「确认放归」后：整屏 iframe 就地铺图谱（不跳页面、不开新标签）。
    replay 只跳转不发布；live 是 doRelease 里发布成功之后才走到这里。
    流程：先把层按住（不淡入）→ 设 iframe 的 src(?embed=1) → 图谱把虫子和
    背景摆好后 postMessage(lp:gallery-ready) → revealGallery 硬切盖住 07 屏。
    图谱迟迟不报 ready 时由 scheduleReveal 兜底，绝不停在旧屏上发愣。 */
function gotoGallery(url) {
  const layer = $('#gallery-layer');
  const frame = $('#gallery-frame');
  // 没有层（旧版页面 / 意外结构）：退回整页跳，至少能到图谱
  if (!layer || !frame) {
    setReleaseLoading(true, 'Releasing');
    window.location.assign(url);
    return;
  }

  setReleaseLoading(true, 'Releasing');

  const target = withParams(url, 'embed=1');
  // 已经装过同一个地址（上次停在图谱 / 重复点）：不会再发 ready，直接切
  if (frame.getAttribute('src') === target) {
    revealGallery();
    return;
  }

  // 重置成「还没铺上来」：层先不亮，等图谱自己说摆好了
  layer.style.transition = 'none';
  layer.style.opacity = '';
  layer.classList.remove('on');
  layer.setAttribute('aria-hidden', 'true');
  const back = $('#gallery-back');
  if (back) back.style.display = 'none';

  // 上一轮接通后提示被收掉了，这次重新亮出来
  const tip = $('#gallery-loading');
  if (tip) {
    tip.style.display = '';
    tip.textContent = 'Connecting to the atlas…';
  }

  frame.setAttribute('src', target);
  // 兜底别太早：live 发布后清单里可能带着没预烘焙帧的标本，图谱要几秒才 ready。
  // 等太短会先揭示一块灰屏，看着像点了没反应；等待期间由 .gallery-loading 顶着
  scheduleReveal(3500);
}

let revealTimer = 0;
function scheduleReveal(ms) {
  clearTimeout(revealTimer);
  revealTimer = setTimeout(revealGallery, ms);
}

/** 图谱摆好了：硬切过去（不淡入），底下的放归屏一点都露面 */
function revealGallery() {
  clearTimeout(revealTimer);
  const layer = $('#gallery-layer');
  if (!layer || layer.classList.contains('on')) return;
  layer.style.transition = 'none';
  layer.classList.add('on');
  layer.setAttribute('aria-hidden', 'false');
  // 底下的放归屏还在 DOM 里：临时标成 aria-hidden，
  // 键盘导航就不会再选到被盖住的按钮（keynav 会跳过 aria-hidden 子树）
  const main = document.querySelector('#app > main');
  if (main) main.setAttribute('aria-hidden', 'true');
  const back = $('#gallery-back');
  if (back) back.style.display = '';
  highlightBack(false);
  setReleaseLoading(false, 'I Have Released the insect');
  requestAnimationFrame(() => { layer.style.transition = ''; });
  // 键盘整块交给图谱页：父页的 keynav 立刻让位，别再兜候选、也别抢焦点
  document.body.setAttribute('data-keynav-off', '');
  // 载入完把键盘交给图谱页：虫子身上按 Enter 才是「进模型展示界面」
  handKeysToGallery();
}

/** 把键盘交给图谱页：刚点完按钮时焦点还留在外层（残留的按钮 / body），
    必须真的落进 iframe，图谱的 WASD 才收得到。
    浏览器偶尔会吞掉紧跟 DOM 变化的那次 focus，所以下一帧 + 60ms 各补一次。 */
function handKeysToGallery() {
  focusGallery();
  requestAnimationFrame(focusGallery);
  setTimeout(focusGallery, 60);
}

/** 焦点进图谱页：图谱自己的 WASD / Enter 才接得住 */
function focusGallery() {
  const layer = $('#gallery-layer');
  const frame = $('#gallery-frame');
  if (!frame || !layer || !layer.classList.contains('on')) return;
  try { frame.focus({ preventScroll: true }); } catch (e) { /* 忽略 */ }
  try { if (frame.contentWindow) frame.contentWindow.focus(); } catch (e) { /* 跨域忽略 */ }
}

/** 退出图谱：回到整个界面的最开始（01 开始），不是停在放归屏。
    这里不先淡出图谱层再重载 —— 淡出的那 300ms 里，底下的 07 放归屏
    会跟着露出来，看起来就是「闪一下确认放归界面」。直接把层按住、当场换页。 */
function exitGalleryToStart() {
  const layer = $('#gallery-layer');
  if (!layer || !layer.classList.contains('on')) return;
  layer.style.transition = 'none';
  layer.style.opacity = '1';
  document.body.removeAttribute('data-keynav-off');
  window.location.reload();
}

/** 发布：模型瘦身 → 写进 dist/gallery/ → 图谱页就能看到 */
async function doRelease() {
  const status = $('#rel-status');

  if (published) {
    // 已发布就当作「去看图谱看看」，同样就地铺满
    gotoGallery(galleryHref());
    return;
  }
  if (!current) return;

  // 整个发布过程只在按钮上转圈，屏幕别的部分不动
  setReleaseLoading(true, 'Publishing');
  status.textContent = '';

  // 回放演示：只在本地演一遍，不写 catalog。图谱里只会多出「真的放飞」的那几只
  if (current.replay) {
    published = true;
    $('#rel-again').classList.remove('hidden');
    // 演示模式同样就地进图谱（本地离线预览）
    gotoGallery(galleryHref());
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
    $('#rel-again').classList.remove('hidden');
    // 体积/贴图这些工程数字只留在控制台
    console.info('[publish]', out);
    // 发布成功：就地铺满图谱，不切窗口、不开新标签
    gotoGallery(galleryHref());
  } catch (e) {
    console.error(e);
    setReleaseLoading(false, 'I Have Released the insect');
    // 只有在出错时才把提示露出来，正常流程屏幕上不多一行字
    status.classList.remove('hidden');
    status.textContent = 'Publish failed: ' + e.message;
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
  setReleaseLoading(false, 'I Have Released the insect');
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
    // 05 屏「收藏这次相遇」：只确认名字、切到 07 放归屏停住，等用户点「确认放归」
    case 'to-release':   confirmName(); break;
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

/* 图谱层：右下角「返回」= 退出图谱、回到整个界面的最开始。
   键盘平时交给图谱页（Enter 进模型 / WASD 换虫子），
   图谱页在卡片或模型界面里会把自己的「返回」露出来，外面的这块先收起来。 */
if ($('#gallery-back')) $('#gallery-back').addEventListener('click', exitGalleryToStart);

/* 图谱层开着时，按键却先落到外层（点过「返回」、或点过层里的空白）：
   事件能走到这里就说明焦点还在父文档，先把它送回 iframe，
   下一键就是图谱自己的 WASD。不拦事件，交给图谱判断。 */
document.addEventListener('keydown', () => {
  const layer = $('#gallery-layer');
  if (!layer || !layer.classList.contains('on')) return;
  handKeysToGallery();
}, true);

/* iframe 每次加载完成（图谱刷新 / 重新进入）都会重置焦点，补一次 */
if ($('#gallery-frame')) {
  $('#gallery-frame').addEventListener('load', () => {
    const layer = $('#gallery-layer');
    if (layer && layer.classList.contains('on')) handKeysToGallery();
  });
}

window.addEventListener('message', (e) => {
  const d = e && e.data;
  if (!d || typeof d !== 'object') return;
  if (d.type === 'lp:exit-gallery') { exitGalleryToStart(); return; }
  if (d.type === 'lp:gallery-ui') {
    // 模型界面 / 档案卡一开，图谱自己的返回就在屏幕上，外层的别叠上去。
    // 用内联 style 而不是 hidden：父页面的 DOM 一有属性变化，keynav 会重新
    // 兜一遍候选并抢焦点，正在按图谱键盘的时候会被它打断
    const back = $('#gallery-back');
    if (back) back.style.display = (d.detail || d.sheet) ? 'none' : '';
    return;
  }
  if (d.type === 'lp:back-focus') {
    // 图谱页里 WASD 走到头、停在「返回」上了：把这块按钮点亮
    highlightBack(!!d.on);
    return;
  }
  if (d.type === 'lp:gallery-ready') {
    // 图谱把虫子和背景都摆好了：收掉「接通图谱…」，再切过来
    const tip = $('#gallery-loading');
    if (tip) tip.style.display = 'none';
    revealGallery();
  }
});

/** 图谱页的 WASD 停在「返回」上时点亮它（内联样式：改 class 会被 keynav 抢焦点） */
function highlightBack(on) {
  const back = $('#gallery-back');
  if (!back) return;
  back.style.borderColor = on ? 'rgba(140, 234, 180, 0.85)' : '';
  back.style.color = on ? '#8ceab4' : '';
  back.style.background = on ? 'rgba(140, 234, 180, 0.14)' : '';
  back.style.boxShadow = on ? '0 0 18px rgba(140, 234, 180, 0.28)' : '';
  back.style.opacity = on ? '1' : '';
}

// 焦点在父页面时（例如刚打开、或用鼠标点过外面）：Esc 也是同一个意思
document.addEventListener('keydown', (e) => {
  if (e.key === 'Escape') exitGalleryToStart();
});

/* ------------------------------------------------------------ 启动 */
/* 发布后的「打开图谱」指向公网图谱页（站点根的 gallery.html）；
   本机 gallery.html 只是离线预览 */
$('#rel-open').href = galleryHref();

setHud('start');
$('#app').dataset.screen = 'start';
document.querySelector('.screen[data-screen="start"]').classList.add('is-active');

// 启动就先问一次桥接模式：replay 时进采集屏直接用预制照片，不弹相机权限
ensureMode();
