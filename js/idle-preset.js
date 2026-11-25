/**
 * 程序化待机（GLB 里没有烘焙动画时）的统一参数。
 *
 * 05 模型屏、07 发布屏、详情页 gallery 都由 js/specimen.js 渲染，读这一份 ——
 * 改这里，以后新生成的模型也自动用同一套，不会各自跑偏。
 *
 * 取向是「轻微呼吸」：腿不做步态（整条不动），只剩触角、头、胸、腹的极小幅慢摆。
 * 幅度单位是弧度（1° ≈ 0.0175），频率单位是 Hz。
 * 之前的髋部 ±7.4° @1.15 Hz 三足步态在小屏上像在踏步/抽动，才压到这个量级。
 */
export const IDLE_PRESET = {
  // 腿：默认完全静止。想恢复三足步态就置 true，再用 IDLE_LEG.amp 调幅度。
  legs: { enabled: false },
  antenna: { swing: 0.035, lift: 0.018, hz: 0.8 },   // 前后 ±2°，侧向 ±1°
  head: { amp: 0.017, hz: 0.5 },                     // ±1°
  thorax: { amp: 0.014, hz: 0.35 },                  // ±0.8°
  abdomen: { amp: 0.021, hz: 0.32 }                  // ±1.2°，呼吸
};

/** 恢复步态时才用到的分段表：相位滞后 + 各段摆幅（弧度） */
export const IDLE_LEG = {
  segments: { coxa: 0.0, femur: 0.34, tibia: 0.68, tarsus: 1.0, tip: 1.25 },
  amp: { coxa: 0.130, femur: 0.060, tibia: 0.090, tarsus: 0.070, tip: 0.040 }
};
