/**
 * 公网图谱页 · 纯静态只读
 * ---------------------------------------------------------------
 * 这里没有生成、没有上传、没有凭证，只做三件事：
 *   1. 读 catalog.json；2. 把标本画成生态空间里的光点；3. 点开看档案与模型。
 *
 * 数据完全由生成端的 tools/publish.py 产出，部署只要把这个目录丢给
 * nginx / 对象存储 / CDN 即可，不需要 Python 也不需要 .venv。
 */
import { Garden } from './space.js';
import { SpecimenViewer } from './specimen.js';
import { loadCatalog, assetUrl } from './catalog.js';

const $ = (s) => document.querySelector(s);
const fmtDate = (s) => (s || '').slice(0, 10) || '—';

let garden = null;
let viewer = null;
let items = [];
let selected = null;
let base = './';   // catalog.json 所在目录，模型路径按它解析

/* ------------------------------------------------------------ 启动 */
async function boot() {
  let data;
  try {
    data = await loadCatalog();
  } catch (e) {
    console.warn('[gallery] 读不到 catalog.json：', e);
    showEmpty(`catalog.json 读取失败（${e.message}）`);
    return;
  }

  base = data.base;
  items = data.items;
  if (!items.length) {
    showEmpty('catalog.json 里还没有条目');
    return;
  }

  $('#g-all').textContent = items.length;
  $('#hud-count').textContent = `${items.length} 只`;
  $('#g-updated').textContent = fmtDate(data.updated);
  $('#btn-random').disabled = false;

  // 最新发布的那只占据正中，用它的点云；其余用程序化光球，省带宽
  const [featured, ...rest] = items;
  garden = new Garden($('#cv-garden'), $('#garden-labels'));
  garden.onSelect = openSheet;
  garden.start();
  tryGardenVideo();
  await garden.render(
    { mine: [{ ...featured, mine: true }], others: rest },
    featured.ply ? assetUrl(featured.ply, base) : ''
  );

  // 支持 #<id> 直接定位到某只标本，方便分享
  const want = decodeURIComponent(location.hash.slice(1));
  if (want) {
    const hit = items.find(it => it.id === want);
    if (hit) openSheet(hit);
  }
}

function showEmpty(detail) {
  $('#gallery-empty').hidden = false;
  if (detail) $('#empty-detail').textContent = detail;
  $('#g-all').textContent = '0';
  $('#hud-count').textContent = '空';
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
  $('#sheet-name').textContent = item.name || '未命名';
  $('#sheet-species').textContent = item.species || '—';
  $('#sheet-date').textContent = fmtDate(item.date);
  $('#sheet-owner').textContent = item.owner || '未署名';
  $('#sheet-span').textContent = item.span || '—';
  $('#sheet-len').textContent = item.len || '—';
  $('#sheet-points').textContent = item.points || '—';
  $('#btn-detail').disabled = !item.glb;
  $('#sheet').classList.add('on');
  history.replaceState(null, '', `#${item.id}`);
}

function closeSheet() {
  $('#sheet').classList.remove('on');
  if (selected) history.replaceState(null, '', location.pathname);
  selected = null;
}

/* ------------------------------------------------------------ 详情层 */
async function openDetail(item) {
  if (!item || !item.glb) return;
  $('#detail-name').textContent = item.name || '未命名';
  $('#detail-meta').textContent = [item.species, item.date, item.owner]
    .filter((v) => v && v !== '—')
    .join(' · ');
  $('#detail-layer').classList.add('on');
  $('#detail-loading').classList.add('on');

  if (!viewer) viewer = new SpecimenViewer($('#cv-detail'), { autoRotate: true });
  try {
    clearModel();
    await viewer.loadGLB(assetUrl(item.glb, base), { animation: item.animation });
    $('#detail-note').textContent = item.joints
      ? `FK ${item.joints} 关节 · 拖动可以转动标本`
      : '拖动可以转动标本';
  } catch (e) {
    console.error('[gallery] 模型加载失败：', e);
    $('#detail-note').textContent = '这个标本的模型加载失败了';
  } finally {
    $('#detail-loading').classList.remove('on');
  }
}

/** 复用同一个 viewer，但把上一只的网格摘掉，否则会叠在一起 */
function clearModel() {
  if (!viewer) return;
  if (viewer.mixer) {
    viewer.mixer.stopAllAction();
    viewer.mixer = null;
  }
  if (viewer.model) {
    viewer.group.remove(viewer.model);
    viewer.model = null;
  }
}

function closeDetail() {
  $('#detail-layer').classList.remove('on');
  history.replaceState(null, '', location.pathname + (selected ? `#${selected.id}` : ''));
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
  if (e.target.closest('#btn-random')) {
    if (!items.length) return;
    const pick = items[Math.floor(Math.random() * items.length)];
    openSheet(pick);
    return;
  }
  if (e.target.closest('#sheet') || e.target.closest('.label-node')) return;
  if (e.target.closest('#detail-layer')) return;
  closeSheet();
});

document.addEventListener('keydown', (e) => {
  if (e.key !== 'Escape') return;
  if ($('#detail-layer').classList.contains('on')) closeDetail();
  else closeSheet();
});

window.addEventListener('hashchange', () => {
  const want = decodeURIComponent(location.hash.slice(1));
  const hit = items.find(it => it.id === want);
  if (hit) openSheet(hit);
});

boot();
