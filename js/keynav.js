/**
 * 键盘导航：把页面上「现在看得见」的按钮统一纳入一套按键操作。
 *   W / S / A / D  上下左右选择
 *   Enter          确认（等同点击）
 *
 * 只认当前可见、未禁用、能点到的按钮：切屏（.screen.is-active 切换）、
 * 按钮显隐（.hidden）、扫描中 disabled 都会自动跟上，不用各个页面单独写。
 * 高亮跟着按钮主色：黄色按钮黄光，其余白光；只有一颗按钮时没有可选的，不画高亮。
 * 鼠标操作时不出现高亮；按过任意一粒键之后才挂上 .kbd-focus。
 */
(function () {
  'use strict';
  if (window.__keynav) return;

  var SEL = 'button, a[href], [role="button"]';
  var CLS = 'kbd-focus';    // 当前选中（绿字绿边）
  var DIM = 'kbd-dim';      // 同屏未选中（置灰）
  var NAV = 'kbd-nav';      // 键盘接管中：关掉浏览器自带焦点环
  var PRESS = 'kbd-press';  // 按下瞬间
  var BY_CODE = { KeyW: 'up', KeyS: 'down', KeyA: 'left', KeyD: 'right' };
  var BY_KEY = { w: 'up', s: 'down', a: 'left', d: 'right' };

  var active = null;   // 当前选中的按钮
  var armed = false;   // 是否已经用键盘操作过（决定要不要显示高亮）

  /* ------------------------------------------------ 候选集 */
  // .btn 带 transition: all，切屏时 visibility 也跟着一起过渡；
  // 正在过渡的按钮仍算可见（否则切屏后会有半秒选不中）
  function fadingIn(el) {
    if (!el.getAnimations) return false;
    return el.getAnimations().some(function (a) {
      return a.transitionProperty === 'visibility' && a.playState !== 'finished';
    });
  }

  function visible(el) {
    if (!el || !el.isConnected || el.disabled) return false;
    if (el.closest('[hidden], .hidden, [aria-hidden="true"], .sr-only')) return false;

    var cs = getComputedStyle(el);
    if (cs.display === 'none') return false;
    if (cs.visibility !== 'visible' && !fadingIn(el)) return false;
    if (cs.pointerEvents === 'none') return false;      // 例如按钮正在转圈
    if (Number(cs.opacity) < 0.06) return false;

    var r = el.getBoundingClientRect();
    if (r.width < 4 || r.height < 4) return false;
    // 必须落在视口里：图谱页的档案卡收起时是 translateY(110%)，还在文档里但看不见
    return r.bottom > 0 && r.top < window.innerHeight
        && r.right > 0 && r.left < window.innerWidth;
  }

  function candidates() {
    return Array.prototype.filter.call(document.querySelectorAll(SEL), visible);
  }

  /* ------------------------------------------------ 选中 / 置灰 */
  // 选中那颗变绿（按钮本来就有一圈边框，不再往外多画一圈），未选中的置灰；
  // 只有一颗按钮的屏没得选，只挂 kbd-nav 把浏览器自带的蓝色焦点环关掉。
  function paint(keep) {
    var list = candidates();
    var multi = list.length > 1;

    Array.prototype.forEach.call(document.querySelectorAll('.' + CLS + ', .' + DIM + ', .' + NAV), function (el) {
      el.classList.remove(CLS);
      el.classList.remove(DIM);
      el.classList.remove(NAV);
    });

    if (!keep || list.indexOf(keep) < 0) return;
    keep.classList.add(NAV);          // 键盘接管的按钮：别让浏览器再套一圈蓝框
    if (!multi) return;
    list.forEach(function (el) {
      el.classList.add(el === keep ? CLS : DIM);
    });
  }

  function setActive(el) {
    if (active !== el) {
      if (active) active.style.outline = '';          // 交给 CSS 还原
      active = el || null;
      if (active) {
        // 内联写死 outline：浏览器自己的蓝色焦点环是 UA 样式，
        // 单靠类名偶尔会被更高优先级的规则抢掉，这里直接压到底
        active.style.outline = 'none';
        try { active.focus({ preventScroll: true }); } catch (e) { /* 老浏览器忽略 */ }
        if (active.scrollIntoView) active.scrollIntoView({ block: 'nearest', inline: 'nearest' });
      }
    }
    paint(active);
  }

  // 一屏里的「主操作键」：默认选中优先落在它身上，次级文字按钮只是备选
  var MAIN = '.btn-primary, .btn-solid, .btn-release';

  function pick() {
    var list = candidates();
    for (var i = 0; i < list.length; i++) {
      if (list[i].matches(MAIN)) return list[i];
    }
    return list[0] || null;
  }

  // 主按钮只是暂时禁用（加载 / 转圈中）：这时不要顺手把次级按钮选成默认
  function mainPending() {
    return !!document.querySelector(MAIN + '[disabled]');
  }

  var mainWasPending = false;   // 上一轮主按钮是否处于「临时禁用」

  /** 按钮显隐 / 切屏之后：选中项失效就换一个，候选数量变了就重新分配置灰 */
  function ensure() {
    if (!armed || handedOver()) return active;
    var list = candidates();
    var next = pick();
    var isMain = !!(next && next.matches(MAIN));
    var pending = mainPending();
    // 主按钮刚从「转圈禁用」恢复：把默认位还给它。只做一次，
    // 之后用户用 WASD 挪到次级按钮上也别再抢回来。
    if (!pending && mainWasPending && isMain) {
      mainWasPending = false;
      setActive(next);
      return active;
    }
    mainWasPending = pending;
    if (!active || list.indexOf(active) < 0) {
      if (!isMain && pending) { setActive(null); retrySoon(); return active; }
      setActive(next);
      if (!active) retrySoon();     // 这一屏暂时没有按钮（扫描中 / 动画还没结束）
      return active;
    }
    paint(active);
    return active;
  }

  /* ------------------------------------------------ 空屏等一下再试 */
  var retryTimer = 0;
  var retries = 0;
  function retrySoon() {
    if (retryTimer || retries >= 10) return;
    retries += 1;
    retryTimer = setTimeout(function () {
      retryTimer = 0;
      if (!armed) { retries = 0; return; }
      if (active && visible(active)) { retries = 0; return; }
      var next = pick();
      // 主按钮还在转圈：继续等它，别把次级按钮顶上默认位
      if (next && !next.matches(MAIN) && mainPending()) { retrySoon(); return; }
      if (next) { retries = 0; setActive(next); }
      else retrySoon();
    }, 300);
  }

  /* ------------------------------------------------ 方向选择 */
  function centerOf(el) {
    var r = el.getBoundingClientRect();
    return { x: r.left + r.width / 2, y: r.top + r.height / 2 };
  }

  function move(dir) {
    var list = candidates();
    if (!list.length) { setActive(null); return; }

    // 只有一颗按钮：方向键没有意义，保持选中（顺带把高亮收掉）
    if (list.length === 1) { setActive(list[0]); return; }

    // 还没选中（或选中项已经不在屏幕上）：先落在第一个
    if (!active || list.indexOf(active) < 0) { setActive(list[0]); return; }

    var from = centerOf(active);
    var vertical = dir === 'up' || dir === 'down';
    var best = null;
    var bestScore = Infinity;

    list.forEach(function (el) {
      if (el === active) return;
      var c = centerOf(el);
      var dx = c.x - from.x;
      var dy = c.y - from.y;
      var ahead = vertical
        ? (dir === 'up' ? -dy : dy)
        : (dir === 'left' ? -dx : dx);
      if (ahead <= 2) return;                       // 只挑这个方向上的
      var side = vertical ? Math.abs(dx) : Math.abs(dy);
      var score = ahead + side * 2.4;               // 偏轴越远越不优先
      if (score < bestScore) { bestScore = score; best = el; }
    });

    if (best) setActive(best);
  }

  /* ------------------------------------------------ 确认 */
  // 按下的一瞬间闪一下白，告诉人「收到了」；只有一颗按钮的屏也照样有反馈
  function press(el) {
    if (!el) return;
    el.classList.add(PRESS);
    setTimeout(function () { el.classList.remove(PRESS); }, 240);
  }

  function confirm() {
    var list = candidates();
    if (!list.length) return;
    // 还没选中就直接确认：先把默认项选中，同时一并按下，不用按两下
    if (!active || list.indexOf(active) < 0) setActive(pick());
    if (active) {
      press(active);
      active.click();
    }
  }

  /* ------------------------------------------------ 键盘交给别人时让位 */
  // 页内图谱层（整屏 iframe）打开后，方向键 / Enter 归图谱页自己用，
  // 这里连候选都别兜、更别去 focus，否则会把焦点从图谱里抢回来
  function handedOver() {
    return !!(document.body && document.body.hasAttribute('data-keynav-off'));
  }

  /* ------------------------------------------------ 输入框里不抢键 */
  function typing(el) {
    if (!el) return false;
    if (el.isContentEditable) return true;
    var tag = (el.tagName || '').toLowerCase();
    return tag === 'input' || tag === 'textarea' || tag === 'select';
  }

  document.addEventListener('keydown', function (e) {
    if (e.defaultPrevented || e.ctrlKey || e.metaKey || e.altKey || e.isComposing) return;
    if (typing(e.target) || handedOver()) return;

    if (e.key === 'Enter') {
      e.preventDefault();               // 免得浏览器再原生激活一次，变成双击
      armed = true;
      if (!e.repeat) confirm();
      return;
    }

    var dir = BY_CODE[e.code] || BY_KEY[(e.key || '').toLowerCase()];
    if (!dir) return;
    e.preventDefault();
    armed = true;
    move(dir);
  });

  /* ------------------------------------------------ 鼠标 / 焦点同步 */
  document.addEventListener('focusin', function (e) {
    if (!armed) return;
    var el = e.target && e.target.closest ? e.target.closest(SEL) : null;
    if (el && visible(el)) setActive(el);
  });

  /* ------------------------------------------------ 屏幕 / 按钮变化时重选 */
  function boot() {
    if (!document.body) return;
    var timer = 0;
    var mo = new MutationObserver(function () {
      if (timer) return;
      // 用 setTimeout 而不是 rAF：后台标签页 / 省电模式下 rAF 会被节流甚至停掉，
      // 切屏后就再也选不中按钮了
      timer = setTimeout(function () {
        timer = 0;
        retries = 0;                       // 页面有变化，重试次数重新计
        if (armed) ensure();               // 候选数量变了也要跟着收起/亮起高亮
      }, 30);
    });
    mo.observe(document.body, {
      subtree: true,
      childList: true,
      attributes: true,
      attributeFilter: ['class', 'hidden', 'disabled', 'data-screen']
    });
  }

  if (document.body) boot();
  else document.addEventListener('DOMContentLoaded', boot);

  window.__keynav = {
    next: function () { armed = true; return ensure(); },
    move: function (dir) { armed = true; move(dir); },
    confirm: function () { armed = true; confirm(); },
    current: function () { return active; }
  };
})();
