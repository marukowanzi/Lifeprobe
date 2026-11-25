/**
 * 有翅 / 无翅的粗判
 * ------------------------------------------------------------
 * 点云的待机动画分两套（见 js/specimen.js 的 CLOUD_VERT）：
 *   有翅（蛾、蝶）→ 翅面折叠 + 翅尾摆动
 *   无翅（甲虫等）→ 整体轻摆 + 呼吸 + 附肢抖动
 * 这里只做词面匹配，拿分类/结构/名称任一段文字来试即可。
 */
const S = (v) => (Array.isArray(v) ? v.join(' ') : (v || ''));

export function isWinged(...parts) {
  const s = parts.map(S).join(' ');
  if (!s.trim()) return false;
  // 鞘翅是甲虫的硬壳，先排掉，免被「翅」字误判成有翅
  if (/鞘翅|Coleoptera|甲虫|天牛|瓢虫|步甲|锹甲|蜣螂|beetle|weevil|longhorn/i.test(s)) return false;
  if (/鳞翅目|Lepidoptera|蛾|蝶|前翅|后翅|翅面|翅脉|moth|butterfl|skipper/i.test(s)) return true;
  return false;
}
