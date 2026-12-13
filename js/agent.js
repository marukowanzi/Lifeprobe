/**
 * Agent 接入层 · 把「拍照 → 标本生成」接到 insect-multiview-rig 技能流水线
 * ---------------------------------------------------------------
 * 前端只做两件事：把三轴照片 POST 给桥接服务，然后跟着 SSE 事件渲染日志与进度。
 *
 *   POST /api/forge
 *     { mock: true }                       → 用 assets/mock 的照片充当 X/Y/Z 三轴原图
 *     { frames: [{ axis:'X', dataUrl }] }  → 用真实拍到的三张图
 *   ← { job, mode }
 *
 *   GET /api/jobs/<job>/events  (SSE)
 *     { ev:'stage',  id, label, state, detail }
 *     { ev:'log',    msg, kind:'ok'|'hi'|'' }
 *     { ev:'progress', p }
 *     { ev:'done',   glb, ply, info } / { ev:'error', msg }
 *
 * 桥接服务跑的是真实技能链路：
 *   三图筛选 → 去背 → 单图生成 3D → 定位关节 → FK 蒙皮 → 验证 → 点云导出。
 * 没有云端凭证时桥接会回放上一次真实运行的事件与产物，界面照常走完流程；
 * 连桥接都没起（比如直接开了静态服务器）时，退回仓库自带的占位模型。
 */

export const API = '';                    // 同源；换域名时填 'https://host'
export const SKILL = 'insect-multiview-rig';

/**
 * 公网图谱站地址：发布成功后「打开图谱」跳这里。
 * 本机的 gallery.html 只是离线预览，别人看不到，别拿它当成果展示。
 * 换域名 / 换 IP 改这一行即可。
 */
export const GALLERY_URL = 'https://insect123.xyz/';

/* 公网部署时桥接会挂访问口令：地址栏 ?key=xxx 或者首次被拒时输入一次，存在本地 */
const KEY_STORE = 'lifeProbeKey';
function accessKey() {
  const fromUrl = new URLSearchParams(location.search).get('key');
  if (fromUrl) localStorage.setItem(KEY_STORE, fromUrl);
  return fromUrl || localStorage.getItem(KEY_STORE) || '';
}
function askKey() {
  const v = window.prompt('This site uses a passphrase. Enter it to remember it on this device:', '');
  if (v) localStorage.setItem(KEY_STORE, v.trim());
  return (v || '').trim();
}
const keyQuery = () => (accessKey() ? `?key=${encodeURIComponent(accessKey())}` : '');

/**
 * 探测桥接的当前模式。
 * replay 时后端会给出预制输入照片（input），前端拿它替代相机实拍；
 * 桥接没起 / 静态服务器时返回 null，调用方按 live 处理。
 */
export async function probeMode({ timeout = 1500 } = {}) {
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), timeout);
  try {
    const res = await fetch(`${API}/api/health`, { cache: 'no-store', signal: ctrl.signal });
    if (!res.ok) return null;
    return await res.json();
  } catch (e) {
    return null;
  } finally {
    clearTimeout(timer);
  }
}

const LOCAL = { glb: './assets/models/insect.glb', cutout: './assets/mock/moth_cutout.png' };

/**
 * 兜底标本档案：月蛾 Actias luna。
 * 与 tools/identify.py 的 few-shot 示例同构，保证「真实识别」和「兜底演示」出来的档案字段一致。
 */
const LUNA_RECORD = {
  name_zh: 'Luna Moth',
  scientific: 'Actias luna',
  classification: ['Animalia', 'Arthropoda', 'Insecta', 'Lepidoptera', 'Saturniidae', 'Actias'],
  confidence: 0.92,
  needs_review: false,
  features: ['Pale green wings', 'Transparent eyespots', 'Long slender hindwing tails'],
  colors: ['Pale green', 'Blue green'],
  patterns: ['Transparent eyespots on all four wings', 'Buff or yellow marginal bands'],
  structures: ['Forewings', 'Hindwings', 'Head', 'Thorax', 'Abdomen', 'Feathery antennae', 'Three pairs of legs'],
  wingspan_cm: [7.5, 10.5],
  activity: 'Adults are mainly nocturnal',
  diet: 'Adults do not feed; larvae feed on leaves',
  lifecycle: ['Egg', 'Larva', 'Pupa', 'Adult'],
  behaviors: ['Attracted to light', 'Strong flyers', 'Nocturnal'],
  notes: 'Adult Luna moths cannot feed and rely on energy stored during the larval stage for mating and reproduction. Larvae feed on birch, walnut, persimmon and sweetgum leaves.',
  encounter: {
    encounter_id: 'ENCOUNTER-001',
    date: '2026.11.30',
    time: '20:12:08',
    place: 'Chaoshan Scenic Area, Hangzhou',
    coords: '30.42°N, 120.20°E',
    method: 'Night survey · light trap',
    light_source: 'UV LED',
    wavelength_nm: 365,
    illuminance_lx: 120,
    ambient_light: 'Street lamps, building lighting',
    temperature_c: 13,
    humidity_rh: 78,
    wind_ms: 1.8,
    rain_mm: 0,
    cloud: 'Cloudy',
    moon_phase: 'Waxing gibbous',
    vegetation: 'Evergreen trees, shrubs',
    habitat: 'Urban park forest edge'
  }
};

const wait = (ms) => new Promise(r => setTimeout(r, ms));

/* 兜底：桥接没起时，用占位模型把流程走完 */
const FALLBACK = [
  { t: 260, msg: 'Bridge not responding · falling back to placeholder model', p: 6, hi: true },
  { t: 420, msg: 'Loading local GLB / PLY', p: 30 },
  { t: 560, msg: 'Demo flow complete; real generation needs tools/bridge.py', p: 70, ok: true },
  { t: 320, msg: 'Specimen archived, awaiting a name', p: 100, ok: true }
];

/**
 * @param {{frames?:Array<{axis:string,dataUrl:string}>|null, mock?:boolean,
 *          onLog?:(line:{msg:string,kind?:string})=>void,
 *          onProgress?:(p:number)=>void,
 *          onStage?:(stage:{id:string,label?:string,state:string})=>void}} opts
 * @returns {Promise<{glb:string, ply:string, info:object}>}
 */
export async function forgeSpecimen(opts = {}) {
  const { frames = null, mock = false, capturedAt = '', onLog, onProgress, onStage, onPreview, onArtifact } = opts;
  const replaySample = new URLSearchParams(location.search).get('replay');
  // 只上传一两张也算真实输入：缺的机位由流水线跳过，不再自动退回 mock
  const useMock = mock || !frames || frames.length === 0;

  try {
    // 口令走 query 而不是请求头：HTTP 头只能是 ASCII，口令里有中文会让 fetch 直接抛错
    const post = (key) => fetch(
      `${API}/api/forge${key ? `?key=${encodeURIComponent(key)}` : ''}`,
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(useMock
          ? { mock: true, sample: replaySample, capturedAt }
          : { frames, capturedAt })
      }
    );
    let res = await post(accessKey());
    if (res.status === 401) res = await post(askKey());
    if (!res.ok) throw new Error('bridge ' + res.status);
    const { job, mode, input } = await res.json();
    onLog && onLog({
      msg: mode === 'live' ? `Mount skill / ${SKILL}` : `Mount skill / ${SKILL} · replaying the last real run (prepared input)`,
      kind: 'hi'
    });
    return await follow(job, { onLog, onProgress, onStage, onPreview, onArtifact, input });
  } catch (e) {
    // 流水线自己报的错（缺额度、云端失败、取图不合格）必须如实抛出；
    // 只有桥接根本没起时才退回占位模型，否则界面会拿占位模型假装生成成功。
    if (e.fromWorkflow) throw e;
    console.warn('[agent] bridge unavailable:', e);
    onLog && onLog({ msg: `Bridge unavailable: ${e.message}`, kind: 'hi' });
    return fallbackDemo({ onLog, onProgress, onStage });
  }
}

/** 跟着 SSE 事件走完一次生成 */
function follow(job, { onLog, onProgress, onStage, onPreview, onArtifact, input = '' }) {
  return new Promise((resolve, reject) => {
    const es = new EventSource(`${API}/api/jobs/${job}/events${keyQuery()}`);
    let settled = false;
    let poll = null;
    let previewUrl;
    let previewKind;
    function showPreview(data) {
      // cutout 或形态（winged/ground）变了都转发：identify 提前后，识别完成会补发一次
      // 带 kind 的 preview，得让前端拿到，否则提前显影只能按 ground 占位
      if (data?.cutout && (data.cutout !== previewUrl || data.kind !== previewKind)) {
        previewUrl = data.cutout;
        previewKind = data.kind;
        onPreview?.(data);
      }
    }
    const finish = (fn, value) => {
      if (settled) return;
      settled = true;
      if (poll) clearInterval(poll);
      es.close();
      fn(value);
    };

    es.onmessage = (e) => {
      let data;
      try { data = JSON.parse(e.data); } catch (err) { return; }
      switch (data.ev) {
        case 'log':
          onLog && onLog({ msg: data.msg, kind: data.kind || '' });
          break;
        case 'stage':
          onStage && onStage(data);
          if (data.state === 'start') onLog && onLog({ msg: `› ${data.label}`, kind: 'hi' });
          break;
        case 'progress':
          onProgress && onProgress(data.p);
          break;
        case 'preview':
          showPreview(data);
          break;
        case 'artifact':
          // generate 完成：把未绑骨的实体 GLB 交给前端提前显影，后面绑骨/点云继续跑
          if (data.kind === 'glb' && data.path) onArtifact && onArtifact(data.path);
          break;
        case 'done':
          finish(resolve, {
            job,
            glb: data.glb,
            cutout: data.cutout || '',
            // 回放时是预制照片的相对路径；live 为空
            input: data.input || input,
            info: normalize(data.info, data.replay)
          });
          break;
        case 'error':
          finish(reject, workflowError(data.msg || 'Workflow failed'));
          break;
      }
    };

    // EventSource 抖动时浏览器会自动重连，不能直接当失败；另开轮询兜底，
    // 否则网络稍断一下就退回占位模型，而云端其实还在跑。
    const startPoll = () => {
      if (poll || settled) return;
      poll = setInterval(async () => {
        if (settled) return;
        try {
          const res = await fetch(`${API}/api/jobs/${job}${keyQuery()}`);
          if (res.status === 404) {
            finish(reject, workflowError('Task record lost (the bridge restarted). Please capture again.'));
            return;
          }
          if (!res.ok) return;
          const snap = await res.json();
          showPreview(snap.preview);
          if (typeof snap.progress === 'number') onProgress && onProgress(snap.progress);
          if (snap.state === 'done' && snap.result) {
            finish(resolve, {
              job,
              glb: snap.result.glb,
              cutout: snap.result.cutout || '',
              input: snap.result.input || input,
              info: normalize(snap.result.info, snap.result.replay)
            });
          } else if (snap.state === 'error') {
            finish(reject, workflowError(snap.error || 'Workflow failed'));
          }
        } catch (err) { /* 网络还没恢复，下一轮再看 */ }
      }, 4000);
    };

    es.onerror = () => {
      if (settled) return;
      onLog && onLog({ msg: 'Live channel unstable, falling back to polling (task unaffected)', kind: '' });
      startPoll();
    };
  });
}

/** 给流水线自己的错误打标记：外层据此决定「如实报错」而不是退回占位模型 */
function workflowError(message) {
  const err = new Error(message);
  err.fromWorkflow = true;
  return err;
}

function normalize(info = {}, replay = false) {
  return {
    name: '',
    species: info.species || 'Unidentified',
    latin: info.latin || '—',
    // 模型看图识别出的整块档案：分类/特征/生态/小知识，前端直接展示，不再让用户取名
    record: info.record || {},
    wingspan: info.wingspan || '—',
    bodyLength: info.bodyLength || '—',
    mass: info.mass || 'Not weighed',
    points: info.points || '—',
    joints: info.joints || 0,
    selectedAxis: info.selected_axis || '',
    // 形态（winged/ground）：回放包直接给，真实生成没有时由界面按分类词面推断
    kind: info.kind || '',
    layout: info.display_layout || null,
    animation: info.animation || null,
    capturedAt: info.captured_at || new Date().toISOString(),
    replay
  };
}

async function fallbackDemo({ onLog, onProgress, onStage }) {
  onStage && onStage({ id: 'fallback', label: 'Placeholder flow', state: 'start' });
  for (const step of FALLBACK) {
    await wait(step.t);
    onLog && onLog({ msg: step.msg, kind: step.ok ? 'ok' : step.hi ? 'hi' : '' });
    onProgress && onProgress(step.p);
  }
  onStage && onStage({ id: 'fallback', state: 'done' });
  return {
    ...LOCAL,
    job: '',
    info: normalize({
      species: LUNA_RECORD.name_zh,
      kind: 'winged',
      latin: LUNA_RECORD.scientific,
      points: '—',
      record: LUNA_RECORD
    }, true)
  };
}

/**
 * 把一次生成发布进公网图谱（瘦身 + 登记 catalog），由本机 bridge 执行。
 * upload=true 时模型与 catalog.json 都传 COS：公网图谱读的是云上那份清单，
 * 不上传的话新标本在远端页面里根本不会出现（本地 dist/ 只是兜底）。
 *
 * @param {{job?:string, name?:string, owner?:string, species?:string, latin?:string,
 *          upload?:boolean}} opts
 * @returns {Promise<{item:object, catalog:string, glb:string, total:number,
 *                    total_mb:number, images_mb:number, geo_mb:number}>}
 */
export async function publishSpecimen(opts = {}) {
  const payload = {
    job: opts.job || '',
    name: opts.name || '',
    owner: opts.owner || '',
    species: opts.species === 'Unidentified' ? '' : (opts.species || ''),
    latin: opts.latin || '',
    upload: !!opts.upload        // 少了这一行，bridge 就不会给 publish.py 加 --upload
  };
  const res = await fetch(`${API}/api/publish${keyQuery()}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload)
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || `publish ${res.status}`);
  return data;
}
