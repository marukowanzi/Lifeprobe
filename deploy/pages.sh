#!/usr/bin/env bash
# 生成 Cloudflare Pages 直传包（拖到控制台就能上线，不用买域名、不用备案）。
#
#   bash deploy/pages.sh                  → /tmp/life-probe-pages.zip
#   bash deploy/pages.sh /tmp/out.zip
#
# 和服务器部署包的唯一区别：入口文件额外复制一份 index.html，
# 因为 Pages 默认拿根目录的 index.html 当首页，只留 gallery.html 会 404。
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

OUT="${1:-/tmp/life-probe-pages.zip}"
STAGE=$(mktemp -d)
TARBALL=$(mktemp -t gallery).tar.gz
trap 'rm -rf "$STAGE" "$TARBALL"' EXIT

if [ ! -f dist/gallery/catalog.json ]; then
  echo "本地还没有发布过标本：.venv/bin/python tools/publish.py --latest"
  exit 1
fi

echo "==> 打静态包"
bash deploy/pack.sh --gallery "$TARBALL" >/dev/null
tar -xzf "$TARBALL" -C "$STAGE"

# Pages 的首页约定
cp "$STAGE/gallery.html" "$STAGE/index.html"

# 不预压 .gz：Cloudflare 会自动 brotli/gzip，多带一份反而让包翻倍

rm -f "$OUT"
(cd "$STAGE" && zip -qrX "$OUT" .)

SIZE=$(du -h "$OUT" | cut -f1)
COUNT=$(./.venv/bin/python -c "import json;print(len(json.load(open('dist/gallery/catalog.json'))['items']))" 2>/dev/null || echo '?')
echo "已生成：${OUT}（${SIZE}，${COUNT} 只标本）"
echo
echo "下一步："
echo "  1. 打开 https://dash.cloudflare.com/  →  Workers & Pages  →  Create"
echo "  2. 选 Pages  →  Upload assets  →  把 ${OUT} 拖进去"
echo "  3. 部署完会给你一个 https://<项目名>.pages.dev，直接能访问"
echo
echo "注意：Pages 单文件上限 25 MB（当前最大的 GLB 约 14 MB，没问题）。"
echo "想绑自己的域名：Pages 项目 → Custom domains → 添加即可，托管在境外不需要备案。"
