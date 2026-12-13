/**
 * 图谱数据层 · 只读
 * ---------------------------------------------------------------
 * 公网页只认两样静态产物：
 *
 *   catalog.json        标本清单（由 tools/publish.py 维护）
 *   models/<id>.glb     标本模型
 *
 * 没有接口、没有数据库、没有凭证。发布是「往目录里拷文件 + 改一行 json」，
 * 所以 nginx / 对象存储 / CDN 都能直接托管。
 *
 * 清单位置按顺序探测，因此同一份 gallery.html 既能部署在站点根，
 * 也能在开发时直接从项目根打开（产物在 dist/gallery/ 下）。
 */
const CANDIDATES = ['./catalog.json', './dist/gallery/catalog.json'];
// 云上清单（publish --upload 会把 catalog.json 传到 COS 根）。
// 公网页（非本机）优先读云上清单：生成机发布时会把最新 catalog 传上去，
// 发布即生效，不用再手动更新服务器上的 catalog.json。
// 本地开发仍先读本机产物（秒开），两个本地候选都没有时回落到云上清单。
// 桶名与 tools/cos.py 的 COS_BUCKET 保持一致。
const REMOTE_CATALOG = 'https://life-probe-1333488886.cos.ap-beijing.myqcloud.com/catalog.json';
/**
 * 读清单并补齐渲染需要的 x/y/z。
 * @returns {Promise<{updated:string, base:string, items:Array}>}
 */
async function readCatalog(url) {
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), 4000);
  try {
    const response = await fetch(url, { cache: 'no-cache', signal: ctrl.signal });
    if (!response.ok) throw new Error(`${url} → ${response.status}`);
    const data = await response.json();
    if (!Array.isArray(data.items)) throw new Error(`${url}: invalid catalog`);
    return { updated: data.updated || '', base: new URL('.', new URL(url, location.href)).href,
      items: shape(data.items) };
  } finally { clearTimeout(timer); }
}

// 排序对象键后比较源数据：重新发布换了图、骨架布局或动画帧，就不使用旧包里的帧。
const stable = (value) => JSON.stringify(value, (_, v) =>
  v && typeof v === 'object' && !Array.isArray(v)
    ? Object.fromEntries(Object.keys(v).sort().map((key) => [key, v[key]])) : v);

export function mergeBundledFrames(remote, bundled) {
  if (!bundled) return remote;
  const local = new Map(bundled.items.map((item) => [item.id, item]));
  return { ...remote, items: remote.items.map((item) => {
    const cached = local.get(item.id);
    const source = cached?._frameSource;
    if (!source || !cached.frames?.length) return item;
    const current = { cutout: item.cutout, kind: item.kind || 'ground',
      display_layout: item.display_layout || {}, frames: item.frames || [] };
    if (stable(source) !== stable(current)) return item;
    return { ...item, display_layout: cached.display_layout || item.display_layout,
      frames: cached.frames.map((url) => assetUrl(url, bundled.base)) };
  }) };
}

export async function loadCatalog() {
  const h = location.hostname;
  const isLocal = !h || h === 'localhost' || h === '127.0.0.1' || h === '0.0.0.0';
  const bundled = (async () => {
    for (const url of CANDIDATES) {
      try { return await readCatalog(url); } catch (_) { /* 尝试下一个本地位置 */ }
    }
    return null;
  })();
  if (isLocal) {
    const local = await bundled;
    if (local) return local;
  }
  // 公网清单与包内清单同时取。清单以云端为准，匹配的动画帧走 EdgeOne 同源资源。
  try {
    const remote = await readCatalog(REMOTE_CATALOG);
    return mergeBundledFrames(remote, await bundled);
  } catch (error) {
    const local = await bundled;
    if (local) return local;
    throw error;
  }
}

function shape(raw) {
  return (Array.isArray(raw) ? raw : [])
    // 有抠图就够了（2.5D 粒子）；glb 只剩 05 模型屏和兜底用
    .filter((it) => it && (it.cutout || it.glb))
    .map((it, index) => {
      const pos = it.pos || {};
      return {
        ...it,
        index,
        x: num(pos.x),
        y: num(pos.y),
        z: num(pos.z)
      };
    });
}

/** 清单里的相对路径 → 可直接加载的 URL（base 由 loadCatalog 给出） */
export function assetUrl(relative, base = './') {
  if (!relative) return '';
  if (/^(https?:)?\/\//.test(relative)) return relative;
  return base + relative.replace(/^\.?\//, '');
}

function num(value) {
  const n = Number(value);
  return Number.isFinite(n) ? n : 0;
}
