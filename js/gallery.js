/**
 * 公网图谱页 · 纯静态只读
 * ---------------------------------------------------------------
 * 这里没有生成、没有上传、没有凭证，只做三件事：
 *   1. 读 catalog.json；2. 把标本画成生态空间里的光点；3. 点开看档案与模型。
 *
 * 数据完全由生成端的 tools/publish.py 产出，部署只要把这个目录丢给
 * nginx / 对象存储 / CDN 即可，不需要 Python 也不需要 .venv。
 */
// ?v= 同 gallery.html：部署在同一域名下时，靠查询串换掉浏览器的旧缓存
import { Garden2d } from './garden-2d.js?v=20261213b';
// specimen.js 里拖着 three.js（1.2 MB）+ GLTFLoader：只在真打开模型时才 import，
// 别让首屏的白屏时间陪它一起下载
import { mountModelScreen, fillModelScreen, ensureForest, bindModelRotation } from './model-screen.js';
import { isWinged } from './species.js';
import { loadCatalog, assetUrl } from './catalog.js?v=20261213b';
import { EcologyBackground } from './ecology-bg.js';

const $ = (s) => document.querySelector(s);

/* 嵌在本地界面的整屏 iframe 里（?embed=1）时，图谱只是整个流程的最后一站：
   模型界面 / 档案卡开了就报给外层收按钮，最外层再「返回」就是退出图谱、回到开始屏 */
const EMBED = new URLSearchParams(location.search).get('embed') === '1'
  && !!window.parent && window.parent !== window;

function tellHost(payload) {
  if (!EMBED) return;
  try { window.parent.postMessage(payload, '*'); } catch (e) { /* 忽略 */ }
}

function tellUi() {
  const sheet = $('#sheet');
  const detail = $('#detail-layer');
  tellHost({
    type: 'lp:gallery-ui',
    sheet: !!(sheet && sheet.classList.contains('on')),
    detail: !!(detail && detail.classList.contains('on'))
  });
}

/** 外层「返回」：退出图谱，回到整个本地界面的最开始 */
function exitToStart() {
  if (!EMBED) return false;
  tellHost({ type: 'lp:exit-gallery' });
  return true;
}

let garden = null;
let viewer = null;
let loadingDetail = false;
let renameReset = () => {};   // 由 setupRename 装上：进详情前先把编辑态收掉
const detailScreen = $('#detail-layer [data-screen="model"]');
mountModelScreen(detailScreen);
renameReset = setupRename();
const stopSpin = bindModelRotation(() => viewer, () => $('#detail-layer').classList.contains('on'));
let items = [];
let selected = null;
let base = './';   // catalog.json 所在目录，模型路径按它解析

/* 点开档案卡的那一刻就开始预热：三维库（1.2 MB）与 GLB 同时下载。
   等用户再点「查看标本」时，通常已经在浏览器缓存里，只剩解析与装配。 */
let viewerLib = null;
const primedModels = new Set();
function primeModel(item) {
  if (!item || !item.glb) return;
  if (!viewerLib) viewerLib = import('./specimen.js');
  const url = assetUrl(item.glb, item.demo ? './' : base);
  if (primedModels.has(url)) return;
  primedModels.add(url);
  fetch(url, { cache: 'force-cache' }).catch(() => {});
}

/* ------------------------------------------------------------ 改名（只在本机）
 * 图谱是纯静态只读站：这里改的名字不进 catalog.json、不改服务器上的数据，
 * 只存在这台浏览器的 localStorage 里。清空输入并确认 = 恢复 catalog 里的原名。
 * 想让所有人都看到，得在生成端 publish.py --name 重发一次。 */
const NAME_KEY = (id) => `lp:name:${id}`;

function localName(id) {
  try { return (localStorage.getItem(NAME_KEY(id)) || '').trim(); } catch (e) { return ''; }
}

function setLocalName(id, value) {
  try {
    const v = (value || '').trim();
    if (v) localStorage.setItem(NAME_KEY(id), v);
    else localStorage.removeItem(NAME_KEY(id));
  } catch (e) { /* 隐私模式写不了，忽略 */ }
}

/** 展示名：本机改过就用改过的，否则用 catalog 里的 */
function shownName(item) {
  if (!item) return '';
  return localName(item.id) || item.name || item.species || 'Untitled';
}

/* ------------------------------------------------------------ 启动 */
// 背景动画跟清单无关：哪怕 catalog 挂了，叶幕也照样是活的
let ecoBg = null;
function startBackground() {
  const c = $('#garden-bg');
  if (!c || ecoBg) return;
  try { ecoBg = new EcologyBackground(c, './assets/media/ecology-bg.jpg'); }
  catch (e) { console.warn('[gallery] dynamic background failed to start:', e); }
}

async function boot() {
  startBackground();
  let data;
  try {
    if (new URLSearchParams(location.search).get('replay') === '1') {
      const response = await fetch('./api/replay-catalog');
      if (!response.ok) throw new Error('Replay atlas requires the local replay service');
      data = { ...(await response.json()), base: './' };
      // 旧版桥接返回的是 captured_at / wingspan / bodyLength，且 name 只是物种名：
      // 这里统一成 dist 清单同款 name（品种+序号）/ date / span / len，铭牌三行才出得来
      const cmText = (v) => Array.isArray(v) && v.length === 2 ? `${v[0]}–${v[1]} cm`
        : (typeof v === 'number' && v > 0 ? `${v} cm` : '');
      const serial = new Map();
      data.items = (data.items || []).map((it) => {
        const rec = it.record || {};
        const species = it.species || it.name || 'Untitled';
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
    console.warn('[gallery] cannot read catalog.json:', e);
    showEmpty(`Failed to read catalog.json (${e.message})`);
    data = { base: './', items: [] };
  }

  base = data.base;
  items = data.items;
  // 本机改过的名字在这里套上去：铭牌、档案卡、详情标题用的是同一个 name
  items.forEach((it) => {
    it._defaultName = it.name;          // catalog 原名，清空改名时回退用
    const n = localName(it.id);
    if (n) it.name = n;
  });
  if (!items.length && $('#gallery-empty').hidden) {
    showEmpty('catalog.json has no entries yet');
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

  // 虫子和背景都摆好了：告诉外层可以切过来了（外层据此硬切，不淡入）
  tellHost({ type: 'lp:gallery-ready' });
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
  // 用户点中这只虫子的瞬间就开始预热模型：真正点「查看标本」时不用干等
  primeModel(item);
  // 卡片里只留「查看标本」，信息交给标本头顶的铭牌
  $('#btn-detail').disabled = !item.glb;
  $('#sheet').classList.add('on');
  // 现场笔记让位，别压在档案卡上
  document.body.classList.add('sheet-open');
  history.replaceState(null, '', `#${item.id}`);
  setBackArmed(false);
  tellUi();
}

function hideSheet() {
  $('#sheet').classList.remove('on');
  document.body.classList.remove('sheet-open');
  tellUi();
}

function closeSheet() {
  hideSheet();
  // 高亮环一起收掉，免得画面上留一个孤零零的圈
  if (garden) garden.clear();
  if (selected) history.replaceState(null, '', location.pathname + location.search);
  selected = null;
}

/* ------------------------------------------------------------ 详情层改名 */
/**
 * 详情层标题旁那颗「改名」：改成只在本机显示的名字。
 * 改完同步三处：详情标题、花园里那只的铭牌、item.name（再开一次详情还是新名字）。
 */
function applyName(item, value) {
  if (!item) return;
  const v = (value || '').trim();
  setLocalName(item.id, v);
  item.name = v || item._defaultName || item.species || 'Untitled';

  const nameEl = $('#m-name');
  if (nameEl) nameEl.textContent = item.name;

  const node = garden && garden.items.find((t) => t.data && t.data.id === item.id);
  if (node) {
    node.data.name = item.name;
    const label = node.node && node.node.querySelector('b');
    // 和 _makeTag 同一套规则：名字里没有物种名就补个括号，铭牌重建前后看着一致
    const species = node.data.species || '';
    const tail = species && species !== item.name && !item.name.startsWith(species) ? `（${species}）` : '';
    if (label) label.textContent = item.name + tail;
  }
  tellUi();
}

function setupRename() {
  const head = detailScreen.querySelector('.model-head');
  const title = detailScreen.querySelector('#m-name');
  if (!head || !title) return () => {};

  // 标题和按钮竖排：h2 外面套一层列容器，别去动 model-screen.js 的模板。
  // 按钮必须单独占一行——横排时它正好落在「观察记录」那一块的文字上，
  // 竖屏下根本看不出来（改名前就是这样，用户以为没有入口）。
  const row = document.createElement('div');
  row.className = 'name-row';
  title.parentNode.insertBefore(row, title);
  row.appendChild(title);

  const btn = document.createElement('button');
  btn.type = 'button';
  btn.id = 'btn-rename';
  btn.title = 'Rename (this browser only; leave blank to restore the original)';
  btn.setAttribute('aria-label', 'Rename');
  // 铅笔：实心 path（笔尖三角 + 笔杆 + 笔尾），16px 下轮廓才不糊；旁边带「改名」二字
  btn.innerHTML = `<svg viewBox="0 0 24 24" aria-hidden="true" focusable="false">
    <path fill="currentColor" d="M3 17.25V21h3.75L17.81 9.94l-3.75-3.75L3 17.25zM20.71 7.04a1 1 0 0 0 0-1.41l-2.34-2.34a1 1 0 0 0-1.41 0l-1.83 1.83 3.75 3.75 1.83-1.83z"/>
  </svg><span>Rename</span>`;
  row.appendChild(btn);

  const input = document.createElement('input');
  input.type = 'text';
  input.id = 'name-edit';
  input.maxLength = 24;
  input.placeholder = 'Leave blank to restore the original name';
  input.autocomplete = 'off';
  input.hidden = true;
  row.appendChild(input);

  let editing = false;

  const collapse = (commit) => {
    if (!editing) return;
    editing = false;
    const value = input.value;
    input.hidden = true;
    title.hidden = false;
    btn.hidden = false;
    if (commit) applyName(selected, value);
  };

  btn.addEventListener('click', (e) => {
    e.stopPropagation();
    if (!selected) return;
    editing = true;
    input.value = localName(selected.id) || selected.name || '';
    title.hidden = true;
    btn.hidden = true;
    input.hidden = false;
    input.focus();
    input.select();
  });

  input.addEventListener('keydown', (e) => {
    // 别让 WASD / Esc / Enter 漏给图谱的键盘导航和「关详情」
    e.stopPropagation();
    if (e.key === 'Enter') { e.preventDefault(); collapse(true); }
    else if (e.key === 'Escape') { e.preventDefault(); collapse(false); }
  });
  input.addEventListener('blur', () => collapse(true));

  return () => collapse(false);
}

/* ------------------------------------------------------------ 详情层 */
async function openDetail(item) {
  if (!item?.glb || loadingDetail) return;
  const layer = $('#detail-layer');
  const loading = $('#detail-loading');
  renameReset();
  fillModelScreen(detailScreen, { species: item.species || item.name, record: item.record, capturedAt: item.date }, shownName(item));
  layer.hidden = false;
  layer.classList.add('on');
  loading.classList.add('on');
  loading.textContent = 'Loading';
  document.body.classList.add('detail-open');
  ensureForest($('#cv-forest'));
  setBackArmed(false);
  tellUi();
  loadingDetail = true;
  try {
    if (!viewer) {
      loading.textContent = 'Loading 3D view';
      // 先让浏览器把转圈画出来，再去干同步的新建渲染器（不然动画会顿在半路）
      await new Promise((r) => requestAnimationFrame(() => r()));
      const { SpecimenViewer } = await (viewerLib || (viewerLib = import('./specimen.js')));
      viewer = new SpecimenViewer($('#cv-model'));
    }
    loading.textContent = 'Assembling';
    await viewer.loadGLB(assetUrl(item.glb, item.demo ? './' : base), {
      animation: item.animation,
      kind: item.kind || (isWinged(item.species, item.latin) ? 'winged' : 'ground'),
      headAxis: item.head_axis
    });
    loading.classList.remove('on');
  } catch (e) {
    console.error('[gallery] specimen failed to load:', e);
    loading.textContent = 'Model failed to load';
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
  tellUi();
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

/* 图谱页上的「返回」也是 WASD 的一站：虫子走到头再往外按一下，
   焦点就落在返回上（由外层把按钮点亮），这时候 Enter 是回最开始。
   只有嵌在外层时才存在这一站——单独打开 gallery.html 没有这个按钮。 */
let backArmed = false;

function setBackArmed(on) {
  if (backArmed === on) return;
  backArmed = on;
  // 停在返回上就把虫子身上的环收掉，指哪打哪
  if (on && garden) garden.clear();
  tellHost({ type: 'lp:back-focus', on });
}

/** 往前/往后一步；已经在最边上就停在「返回」上 */
function stepOrBack(step) {
  if (!garden) return;
  if (backArmed) {
    setBackArmed(false);
    garden.cycle(step);        // 从返回上往回按：跳回另一头的第一只
    return;
  }
  const list = garden._focusList ? garden._focusList() : [];
  const at = garden._currentIndex ? garden._currentIndex(list) : -1;
  const atEdge = list.length > 0 && at >= 0
    && ((step > 0 && at === list.length - 1) || (step < 0 && at === 0));
  if (EMBED && atEdge) { setBackArmed(true); return; }
  garden.cycle(step);
}

document.addEventListener('keydown', (e) => {
  if (e.ctrlKey || e.metaKey || e.altKey || e.isComposing) return;
  const detailOn = $('#detail-layer').classList.contains('on');

  if (e.key === 'Escape') {
    if (detailOn) { closeDetail(); return; }
    // 卡片开着先收卡片，图谱最外层再按一次才退出
    if ($('#sheet').classList.contains('on')) { closeSheet(); return; }
    if (backArmed) { setBackArmed(false); return; }
    if (!exitToStart()) closeSheet();
    return;
  }
  // 详情层是模态：Enter 就是那颗「返回图谱」，只退回图谱页，不往外走
  if (detailOn) {
    if (e.key === 'Enter') { e.preventDefault(); closeDetail(); }
    return;
  }
  if (e.key === 'Enter') {
    e.preventDefault();
    if (backArmed) { setBackArmed(false); exitToStart(); return; }
    if (selected) openDetail(selected);
    return;
  }
  const key = e.code?.startsWith('Key') ? e.code.slice(3) : e.key;
  const step = STEP[(key || '').toLowerCase()];
  if (!step || !garden) return;
  e.preventDefault();          // 别让 page 滚动 / 浏览器快捷键抢走
  stepOrBack(step);
});

window.addEventListener('hashchange', () => {
  const want = decodeURIComponent(location.hash.slice(1));
  const hit = items.find(it => it.id === want);
  if (hit) highlightItem(hit);
});

boot();

/* 调试用：控制台/自动化测试里看当前选中的是哪只 */
window.__gallery = () => ({ garden, items, selected });
