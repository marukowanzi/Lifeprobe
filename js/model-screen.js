import { drawForest } from './forest-bg.js';

const MARKUP = `      <canvas class="forest-bg" id="cv-forest" aria-hidden="true"></canvas>
      <canvas class="stage-canvas" id="cv-model"></canvas>

      <header class="model-head">
        <span class="eyebrow">ACTIAS / MODEL</span>
        <h2 class="model-title" id="m-name">—</h2>
      </header>

      <section class="mfield m-encounter">
        <h4>观察记录<i>/ Encounter</i></h4>
        <dl>
          <div><dt>观察编号</dt><dd id="m-enc-id">—</dd></div>
          <div><dt>观察日期</dt><dd id="m-enc-date">—</dd></div>
          <div><dt>发现时间</dt><dd id="m-enc-time">—</dd></div>
          <div><dt>观察地点</dt><dd id="m-enc-place">—</dd></div>
          <div><dt>地理坐标</dt><dd id="m-enc-coords">—</dd></div>
          <div><dt>观察方式</dt><dd id="m-enc-method">—</dd></div>
        </dl>
      </section>

      <section class="mfield m-light">
        <h4>灯诱条件<i>/ UV field</i></h4>
        <dl>
          <div><dt>灯诱光源</dt><dd id="m-light-source">—</dd></div>
          <div><dt>峰值波长</dt><dd id="m-light-nm">—</dd></div>
          <div><dt>光照强度</dt><dd id="m-light-lx">—</dd></div>
          <div><dt>周边人工照明</dt><dd id="m-light-ambient">—</dd></div>
        </dl>
      </section>

      <section class="mfield m-atmos">
        <h4>环境<i>/ Atmosphere</i></h4>
        <dl>
          <div><dt>气温</dt><dd id="m-at-temp">—</dd></div>
          <div><dt>相对湿度</dt><dd id="m-at-rh">—</dd></div>
          <div><dt>风速</dt><dd id="m-at-wind">—</dd></div>
          <div><dt>降雨</dt><dd id="m-at-rain">—</dd></div>
          <div><dt>云量</dt><dd id="m-at-cloud">—</dd></div>
          <div><dt>月相</dt><dd id="m-at-moon">—</dd></div>
          <div><dt>周边植被</dt><dd id="m-hab-veg">—</dd></div>
          <div><dt>周边生境</dt><dd id="m-hab-type">—</dd></div>
        </dl>
      </section>

      <section class="mfield m-identity">
        <h4>物种身份<i>/ Identity</i></h4>
        <dl>
          <div><dt>名称</dt><dd id="m-id-name">—</dd></div>
          <div><dt>学名</dt><dd id="m-id-scientific">—</dd></div>
          <div><dt>分类</dt><dd id="m-id-classification">—</dd></div>
          <div><dt>识别特征</dt><dd id="m-id-features">—</dd></div>
        </dl>
      </section>

      <section class="mfield m-ecology">
        <h4>生态知识<i>/ Ecology</i></h4>
        <dl>
          <div><dt>活动时间</dt><dd id="m-eco-activity">—</dd></div>
          <div><dt>食性</dt><dd id="m-eco-diet">—</dd></div>
          <div><dt>生命周期</dt><dd id="m-eco-lifecycle">—</dd></div>
          <div><dt>繁殖方式</dt><dd id="m-eco-reproduction">—</dd></div>
          <div><dt>行为特征</dt><dd id="m-eco-behaviors">—</dd></div>
          <div><dt>成虫寿命</dt><dd id="m-eco-lifespan">—</dd></div>
        </dl>
      </section>

      <section class="mfield m-morphology">
        <h4>形态特征<i>/ Morphology</i></h4>
        <dl>
          <div><dt>尺寸</dt><dd id="m-morph-size">—</dd></div>
          <div><dt>颜色</dt><dd id="m-morph-colors">—</dd></div>
          <div><dt>纹样</dt><dd id="m-morph-patterns">—</dd></div>
          <div><dt>结构</dt><dd id="m-morph-structures">—</dd></div>
          <div><dt>特殊特征</dt><dd id="m-morph-special">—</dd></div>
        </dl>
      </section>

      <section class="mfield m-habitat">
        <h4>生境与分布<i>/ Habitat</i></h4>
        <dl>
          <div><dt>生境类型</dt><dd id="m-hab-habitat_types">—</dd></div>
          <div><dt>季节分布</dt><dd id="m-hab-seasonality">—</dd></div>
          <div><dt>环境关系</dt><dd id="m-hab-relation">—</dd></div>
        </dl>
      </section>

      <section class="mfield m-notes">
        <h4>生态小知识<i>/ Notes</i></h4>
        <p id="m-notes">—</p>
      </section>`;

export function mountModelScreen(screen) {
  screen.insertAdjacentHTML('afterbegin', MARKUP);
}

export function fillModelScreen(screen, info, displayName) {
  const rec = (info && info.record) || {};
  const enc = rec.encounter || {};

  const nameEl = screen.querySelector('#m-name');
  if (nameEl) nameEl.textContent = displayName || (rec.name_zh || (info && info.species)) || '待鉴定';

  const num = (v) => (v === null || v === undefined ? null : String(v).trim());
  const plain = (v) => (num(v) === null || num(v) === '' ? '—' : num(v));
  const withUnit = (v, unit) => {
    const s = num(v);
    if (!s) return '—';
    if (/[a-zA-Z\u4e00-\u9fa5%°]/.test(s.replace(/[\d.\-–]/g, ''))) return s;
    return /^[°%]/.test(unit) ? `${s}${unit}` : `${s} ${unit}`;
  };
  // 数组字段的展示：分类/生命周期用「→」，其余并列项用「、」
  const joined = (v, sep = '、') => (Array.isArray(v) && v.length ? v.join(sep) : plain(v));
  const when = info && info.capturedAt ? new Date(info.capturedAt) : null;
  const hasClock = !!(info && info.capturedAt && /T| \d{2}:\d{2}/.test(String(info.capturedAt)));
  const set = (id, v) => { const el = screen.querySelector('#' + id); if (el) el.textContent = v; };

  // 尺寸：形态特征里给（翅展 / 体长），没有单独的「长度」步骤
  const cmText = (v) => (Array.isArray(v) && v.length === 2 ? `${v[0]}–${v[1]} cm`
    : (typeof v === 'number' && v > 0 ? `${v} cm` : ''));
  const span = cmText(rec.wingspan_cm);
  const body = cmText(rec.body_length_cm);
  const sizeText = [span ? `翅展约 ${span}` : '', body ? `体长约 ${body}` : ''].filter(Boolean).join(' · ') || '—';

  // 观察记录
  set('m-enc-id', plain(enc.encounter_id));
  set('m-enc-date', plain(enc.date) !== '—'
    ? plain(enc.date)
    : (when ? when.toLocaleDateString('zh-CN').replace(/\//g, '.') : '—'));
  set('m-enc-time', plain(enc.time) !== '—'
    ? plain(enc.time)
    : (hasClock && when ? when.toLocaleTimeString('zh-CN', { hour12: false }) : '—'));
  set('m-enc-place', plain(enc.place));
  set('m-enc-coords', plain(enc.coords));
  set('m-enc-method', plain(enc.method));

  // 灯诱条件
  set('m-light-source', plain(enc.light_source));
  set('m-light-nm', withUnit(enc.wavelength_nm, 'nm'));
  set('m-light-lx', withUnit(enc.illuminance_lx, 'lx'));
  set('m-light-ambient', plain(enc.ambient_light));

  // 环境（含周边植被/生境）
  set('m-at-temp', withUnit(enc.temperature_c, '°C'));
  set('m-at-rh', withUnit(enc.humidity_rh, '% RH'));
  set('m-at-wind', withUnit(enc.wind_ms, 'm/s'));
  set('m-at-rain', withUnit(enc.rain_mm, 'mm'));
  set('m-at-cloud', plain(enc.cloud));
  set('m-at-moon', plain(enc.moon_phase));
  set('m-hab-veg', plain(enc.vegetation));
  set('m-hab-type', plain(enc.habitat));

  // 物种身份
  set('m-id-name', plain(rec.name_zh));
  set('m-id-scientific', plain(rec.scientific));
  set('m-id-classification', joined(rec.classification, ' → '));
  set('m-id-features', joined(rec.features));

  // 生态知识
  set('m-eco-activity', plain(rec.activity));
  set('m-eco-diet', plain(rec.diet));
  set('m-eco-lifecycle', joined(rec.lifecycle, ' → '));
  set('m-eco-reproduction', plain(rec.reproduction));
  set('m-eco-behaviors', joined(rec.behaviors));
  set('m-eco-lifespan', plain(rec.lifespan));

  // 形态特征
  set('m-morph-size', sizeText);
  set('m-morph-colors', joined(rec.colors));
  set('m-morph-patterns', joined(rec.patterns));
  set('m-morph-structures', joined(rec.structures));
  set('m-morph-special', joined(rec.special_features));

  // 生境与分布
  set('m-hab-habitat_types', joined(rec.habitat_types));
  set('m-hab-seasonality', plain(rec.seasonality));
  set('m-hab-relation', plain(rec.habitat_relation));

  // 生态小知识
  set('m-notes', plain(rec.notes));
}

const forests = new WeakSet();
export function ensureForest(canvas) {
  if (!canvas) return;
  drawForest(canvas);
  if (forests.has(canvas)) return;
  forests.add(canvas);
  let raf = 0;
  new ResizeObserver(() => {
    cancelAnimationFrame(raf);
    raf = requestAnimationFrame(() => drawForest(canvas));
  }).observe(canvas.parentElement);
}

/** Hold WASD to rotate the model while its screen is active. */
export function bindModelRotation(getViewer, isActive) {
  const keys = new Set();
  const directions = { KeyW: [0, -1], KeyA: [-1, 0], KeyS: [0, 1], KeyD: [1, 0] };
  let frame = 0;

  function update() {
    frame = 0;
    const viewer = getViewer();
    if (!isActive() || !viewer || !keys.size) return;
    let x = 0, y = 0;
    for (const code of keys) {
      x += directions[code][0];
      y += directions[code][1];
    }
    viewer.rotateBy(x * 0.05, y * 0.05);
    frame = requestAnimationFrame(update);
  }

  function stop() {
    keys.clear();
    cancelAnimationFrame(frame);
    frame = 0;
  }

  document.addEventListener('keydown', (event) => {
    if (!isActive() || !directions[event.code] || event.ctrlKey || event.metaKey || event.altKey) return;
    event.preventDefault();
    event.stopPropagation();
    keys.add(event.code);
    if (!frame) frame = requestAnimationFrame(update);
  }, true);
  document.addEventListener('keyup', event => keys.delete(event.code), true);
  window.addEventListener('blur', stop);
  return stop;
}
