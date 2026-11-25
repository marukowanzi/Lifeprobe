/**
 * 桌面端「画面旋转、文字不转」的坐标约定
 * ------------------------------------------------------------
 * css/app.css 里桌面横屏会把画布/背景这些视觉层顺时针转 90° 铺满屏幕
 * （文字层不转）。画布被旋转后，pointer 事件拿到的是屏幕坐标，
 * 拾取、拖拽要换算回「旋转前的画布坐标」，两边媒体查询必须一致。
 */
const QUERY = '(orientation: landscape) and (min-width: 900px)';
const mq = typeof matchMedia === 'function' ? matchMedia(QUERY) : { matches: false };

export const isRotated = () => !!mq.matches;

/** 指针 → 旋转前的画布坐标（画布铺满屏幕、位于视口原点） */
export function stagePoint(e) {
  if (!isRotated()) return { x: e.clientX, y: e.clientY };
  return { x: e.clientY, y: window.innerWidth - e.clientX };
}

/** 元素在旋转前坐标系里的盒子 */
export function stageRect(el) {
  const r = el.getBoundingClientRect();
  if (!isRotated()) {
    return { left: r.left, top: r.top, width: r.width, height: r.height };
  }
  return {
    left: r.top,
    top: window.innerWidth - r.right,
    width: r.height,
    height: r.width,
  };
}
