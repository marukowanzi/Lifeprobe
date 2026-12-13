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
export async function loadCatalog() {
  const h = location.hostname;
  const isLocal = !h || h === 'localhost' || h === '127.0.0.1' || h === '0.0.0.0';
  // 云上清单本身是 max-age=60 + ETag：没改就是 304 空响应，别再加 ?t= 让每次刷新都整份重下
  const remote = REMOTE_CATALOG;
  // 公网页：云上优先（发布即生效）；本机开发：本机产物优先（秒开），云上兜底
  const candidates = isLocal ? [...CANDIDATES, remote] : [remote, ...CANDIDATES];
  let lastError = null;
  for (const url of candidates) {
    // 单个来源最多等 4 秒：云上清单连不上（或本机代理没开）时，
    // 不该把本地预览卡住，直接掉到下一个候选
    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), 4000);
    // no-cache 已经保证每次回源校验（未变更就是 304），不用再拼时间戳
    const target = url;
    try {
      const res = await fetch(target, { cache: 'no-cache', signal: ctrl.signal });
      clearTimeout(timer);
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
      clearTimeout(timer);
      lastError = e;
    }
  }
  throw lastError || new Error('catalog.json not found');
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
