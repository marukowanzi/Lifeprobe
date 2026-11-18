/**
 * 图谱数据层 · 只读
 * ---------------------------------------------------------------
 * 公网页只认两样静态产物：
 *
 *   catalog.json        标本清单（由 tools/publish.py 维护）
 *   models/<id>.glb     标本模型，models/<id>.ply 为点云（可选）
 *
 * 没有接口、没有数据库、没有凭证。发布是「往目录里拷文件 + 改一行 json」，
 * 所以 nginx / 对象存储 / CDN 都能直接托管。
 *
 * 清单位置按顺序探测，因此同一份 gallery.html 既能部署在站点根，
 * 也能在开发时直接从项目根打开（产物在 dist/gallery/ 下）。
 */
const CANDIDATES = ['./catalog.json', './dist/gallery/catalog.json'];
// 云上清单（publish --upload 会把 catalog.json 传到 COS 根）：优先读它，
// 发布即生效，不用每次 ssh 服务器推静态包；连不上时退回站点本地清单。
// 桶名与 tools/cos.py 的 COS_BUCKET 保持一致。
const REMOTE_CATALOG = 'https://life-probe-1333488886.cos.ap-beijing.myqcloud.com/catalog.json';
/**
 * 读清单并补齐渲染需要的 x/y/z。
 * @returns {Promise<{updated:string, base:string, items:Array}>}
 */
export async function loadCatalog() {
  const candidates = [`${REMOTE_CATALOG}?t=${Date.now()}`, ...CANDIDATES];
  let lastError = null;
  for (const url of candidates) {
    try {
      const res = await fetch(url, { cache: 'no-cache' });
      if (!res.ok) {
        lastError = new Error(`${url} → ${res.status}`);
        continue;
      }
      const data = await res.json();
      return {
        updated: data.updated || '',
        base: url.replace(/\?.*$/, '').replace(/catalog\.json$/, ''),
        items: shape(data.items)
      };
    } catch (e) {
      lastError = e;
    }
  }
  throw lastError || new Error('没找到 catalog.json');
}

function shape(raw) {
  return (Array.isArray(raw) ? raw : [])
    .filter((it) => it && it.glb)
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
