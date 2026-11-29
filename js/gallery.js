/**
 * 公网图谱页 · 纯静态只读
 * ---------------------------------------------------------------
 * 这里没有生成、没有上传、没有凭证，只做三件事：
 *   1. 读 catalog.json；2. 把标本画成生态空间里的光点；3. 点开看档案与模型。
 *
 * 数据完全由生成端的 tools/publish.py 产出，部署只要把这个目录丢给
 * nginx / 对象存储 / CDN 即可，不需要 Python 也不需要 .venv。
 */
import { Garden2d } from './garden-2d.js';
import { SpecimenViewer } from './specimen.js';
import { mountModelScreen, fillModelScreen, ensureForest, bindModelRotation } from './model-screen.js';
import { isWinged } from './species.js';
import { loadCatalog, assetUrl } from './catalog.js';
import { EcologyBackground } from './ecology-bg.js';

const $ = (s) => document.querySelector(s);

let garden = null;
let viewer = null;
let loadingDetail = false;
const detailScreen = $('#detail-layer [data-screen="model"]');
mountModelScreen(detailScreen);
const stopSpin = bindModelRotation(() => viewer, () => $('#detail-layer').classList.contains('on'));
let items = [];
let selected = null;
let base = './';   // catalog.json 所在目录，模型路径按它解析

/* ------------------------------------------------------------ 启动 */
// 背景动画跟清单无关：哪怕 catalog 挂了，叶幕也照样是活的
let ecoBg = null;
function startBackground() {
  const c = $('#garden-bg');
  if (!c || ecoBg) return;
  try { ecoBg = new EcologyBackground(c, './assets/media/ecology-bg.jpg'); }
  catch (e) { console.warn('[gallery] 动态背景没起来：', e); }
}

async function boot() {
  startBackground();
  let data;
  try {
    if (new URLSearchParams(location.search).get('replay') === '1') {
      const response = await fetch('./api/replay-catalog');
      if (!response.ok) throw new Error('回放图谱需要本地 replay 服务');
      data = { ...(await response.json()), base: './' };
      // 旧版桥接返回的是 captured_at / wingspan / bodyLength，且 name 只是物种名：
      // 这里统一成 dist 清单同款 name（品种+序号）/ date / span / len，铭牌三行才出得来
      const cmText = (v) => Array.isArray(v) && v.length === 2 ? `${v[0]}–${v[1]} cm`
        : (typeof v === 'number' && v > 0 ? `${v} cm` : '');
      const serial = new Map();
      data.items = (data.items || []).map((it) => {
        const rec = it.record || {};
        const species = it.species || it.name || '未命名';
        const n = (serial.get(species) || 0) + 1;
        serial.set(species, n);
        const name = /·\s*\d+$|\d+\s*号$/.test(it.name || '') ? it.name : `${species} · ${String(n).padStart(3, '0')}`;
        const today = new Date().toISOString().slice(0, 10);
        return {
          ...it,
          name,
          date: it.date || it.captured_at || today,
          span: it.span || cmText(rec.wingspan_cm) || it.wingspan || '',
          len: it.len || cmText(rec.body_length_cm) || it.bodyLength || ''
        };
      });
    } else {
      data = await loadCatalog();
    }
  } catch (e) {
    console.warn('[gallery] 读不到 catalog.json：', e);
    showEmpty(`catalog.json 读取失败（${e.message}）`);
    data = { base: './', items: [] };
  }

  base = data.base;
  items = data.items;
  if (!items.length && $('#gallery-empty').hidden) {
    showEmpty('catalog.json 里还没有条目');
  }

  // 花园标本由抠图粒子自己画：清单里几条就画几只，有翅的飞、不飞的爬。
  garden = new Garden2d($('#cv-garden'), $('#garden-labels'));
  garden.onSelect = openSheet;
  // 键盘切换、默认选中都只更新「当前是哪只」，卡片不跟着弹
  garden.onFocus = (data) => {
    selected = data;
    hideSheet();
  };
  garden.start();
  tryGardenVideo();
  // 抠图 → Canvas2D 扩散点云：有翅扇翅飞行，不飞贴地爬行。
  // 清单里的路径相对 catalog.json，先按 base 解析成能直接加载的 URL
  await garden.setSpecimens(items.map((it) => {
    const out = { ...it };
    if (it.cutout) out.cutout = assetUrl(it.cutout, base);
    // 预烘焙帧也是清单相对路径（frames/<id>/00.jpg），一并按 base 解析
    if (Array.isArray(it.frames) && it.frames.length) out.frames = it.frames.map((f) => assetUrl(f, base));
    return out;
  }));

  // 支持 #<id> 直接定位到某只标本：只点亮，别把卡片弹出来
  const want = decodeURIComponent(location.hash.slice(1));
  if (want) {
    const hit = items.find(it => it.id === want);
    if (hit) highlightItem(hit);
  }
}

/** 只点亮某只：环和铭牌跟上，不弹卡片 */
function highlightItem(data) {
  if (!garden) return false;
  return garden.highlight(data);
}

function showEmpty(detail) {
  $('#gallery-empty').hidden = false;
  if (detail) $('#empty-detail').textContent = detail;
}

/** 底片：有 assets/media/space.mp4 就用视频，没有就靠程序化场景 */
let videoTried = false;
async function tryGardenVideo() {
  if (videoTried) return;
  videoTried = true;
  const url = './assets/media/space.mp4';
  try {
    const r = await fetch(url, { method: 'HEAD' });
    if (!r.ok) return;
    const v = document.createElement('video');
    v.src = url;
    v.muted = true; v.loop = true; v.autoplay = true; v.playsInline = true;
    $('#garden-video-slot').appendChild(v);
    v.play().catch(() => {});
  } catch (e) { /* 没有视频就保持程序化背景 */ }
}

/* ------------------------------------------------------------ 档案卡 */
function openSheet(item) {
  selected = item;
  if (!item.glb) {
    hideSheet();
    return;
  }
  // 卡片里只留「查看标本」，信息交给标本头顶的铭牌
  $('#btn-detail').disabled = !item.glb;
  $('#sheet').classList.add('on');
  // 现场笔记让位，别压在档案卡上
  document.body.classList.add('sheet-open');
  history.replaceState(null, '', `#${item.id}`);
}

function hideSheet() {
  $('#sheet').classList.remove('on');
  document.body.classList.remove('sheet-open');
}

function closeSheet() {
  hideSheet();
  // 高亮环一起收掉，免得画面上留一个孤零零的圈
  if (garden) garden.clear();
  if (selected) history.replaceState(null, '', location.pathname + location.search);
  selected = null;
}

/* ------------------------------------------------------------ 详情层 */
async function openDetail(item) {
  if (!item?.glb || loadingDetail) return;
  const layer = $('#detail-layer');
  const loading = $('#detail-loading');
  fillModelScreen(detailScreen, { species: item.species || item.name, record: item.record, capturedAt: item.date }, item.name);
  layer.hidden = false;
  layer.classList.add('on');
  loading.classList.add('on');
  loading.textContent = '载入中';
  document.body.classList.add('detail-open');
  ensureForest($('#cv-forest'));
  loadingDetail = true;
  try {
    if (!viewer) viewer = new SpecimenViewer($('#cv-model'));
    await viewer.loadGLB(assetUrl(item.glb, item.demo ? './' : base), {
      animation: item.animation,
      kind: item.kind || (isWinged(item.species, item.latin) ? 'winged' : 'ground'),
      headAxis: item.head_axis
    });
    loading.classList.remove('on');
  } catch (e) {
    console.error('[gallery] 标本加载失败：', e);
    loading.textContent = '模型加载失败';
  } finally {
    loadingDetail = false;
  }
}

function closeDetail() {
  stopSpin();
  const layer = $('#detail-layer');
  layer.classList.remove('on');
  layer.hidden = true;
  document.body.classList.remove('detail-open');
  history.replaceState(null, '', location.pathname + location.search + (selected ? `#${selected.id}` : ''));
}

/* ------------------------------------------------------------ 事件 */
document.addEventListener('click', (e) => {
  if (e.target.closest('#btn-detail')) {
    openDetail(selected);
    return;
  }
  if (e.target.closest('#btn-close-detail')) {
    closeDetail();
    return;
  }
  if (e.target.closest('#sheet') || e.target.closest('.specimen-tag')) return;
  if (e.target.closest('#detail-layer')) return;
  // 图谱是只读的：点空白处只收起档案卡，不放飞任何东西
  closeSheet();
});

/* WASD / 方向键在标本之间切换，Enter 打开当前这只的详情 */
const STEP = {
  a: -1, arrowleft: -1, w: -1, arrowup: -1,
  d: 1, arrowright: 1, s: 1, arrowdown: 1,
};

document.addEventListener('keydown', (e) => {
  if (e.ctrlKey || e.metaKey || e.altKey || e.isComposing) return;
  const detailOn = $('#detail-layer').classList.contains('on');

  if (e.key === 'Escape') {
    if (detailOn) closeDetail();
    else closeSheet();
    return;
  }
  // 详情层是模态：Esc / Enter 都返回图谱，别在背后偷偷换标本
  if (detailOn) {
    if (e.key === 'Enter') { e.preventDefault(); closeDetail(); }
    return;
  }
  if (e.key === 'Enter') {
    if (selected) { e.preventDefault(); openDetail(selected); }
    return;
  }
  const key = e.code?.startsWith('Key') ? e.code.slice(3) : e.key;
  const step = STEP[(key || '').toLowerCase()];
  if (!step || !garden) return;
  e.preventDefault();          // 别让 page 滚动 / 浏览器快捷键抢走
  garden.cycle(step);
});

window.addEventListener('hashchange', () => {
  const want = decodeURIComponent(location.hash.slice(1));
  const hit = items.find(it => it.id === want);
  if (hit) highlightItem(hit);
});

boot();

/* 调试用：控制台/自动化测试里看当前选中的是哪只 */
window.__gallery = () => ({ garden, items, selected });
