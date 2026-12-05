#!/usr/bin/env bash
# 生成 Cloudflare Pages 直传包（拖到控制台就能上线，不用买域名、不用备案）。
#
#   bash deploy/pages.sh                                  → /tmp/life-probe-pages.zip
#   bash deploy/pages.sh /tmp/out.zip
#   bash deploy/pages.sh /tmp/out.zip probe.example.com   # 顺手打印绑域名那几步
#
# 和服务器部署包的唯一区别：入口文件额外复制一份 index.html，
# 因为 Pages 默认拿根目录的 index.html 当首页，只留 gallery.html 会 404。
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

OUT="${1:-/tmp/life-probe-pages.zip}"
DOMAIN="${2:-}"
if [ -n "$DOMAIN" ]; then
  DOMAIN="${DOMAIN#http://}"
  DOMAIN="${DOMAIN#https://}"
  DOMAIN="${DOMAIN%/}"
fi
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

# Pages 的缓存规则走 _headers：静态页面 + 长缓存资源，等价于 nginx 那套 location
cat > "$STAGE/_headers" <<'HEADERS'
/*.html
  Cache-Control: public, max-age=0, must-revalidate

/js/*
  Cache-Control: public, max-age=300, must-revalidate

/css/*
  Cache-Control: public, max-age=300, must-revalidate

/*.json
  Cache-Control: public, max-age=60

/lib-external/*
  Cache-Control: public, max-age=604800

/assets/*
  Cache-Control: public, max-age=604800
HEADERS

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
echo "  3. 部署完会给你一个 https://<项目名>.pages.dev，直接能访问，自带证书"
echo
echo "注意：Pages 单文件上限 25 MB（当前最大的 GLB 约 14 MB，没问题）。"
echo "      打包已带 _headers：html/js/css 短缓存，assets 与 lib-external 长缓存。"
echo
if [ -n "$DOMAIN" ]; then
  echo "绑域名：${DOMAIN}"
  echo "  1. 注册商后台把 NS 改成 Cloudflare 给的两条（dash.cloudflare.com → Add site）"
  echo "  2. Pages 项目 → Custom domains → Set up a domain → 填 ${DOMAIN}"
  echo "     CF 会自动加 CNAME（指向 <项目名>.pages.dev）并签证书，等 1–5 分钟变 Active"
  echo "  3. 生成端入口改这一行："
  echo "     sed -i '' \"s|export const GALLERY_URL = .*|export const GALLERY_URL = 'https://${DOMAIN}/';|\" js/agent.js"
  echo "  4. 验一下：curl -sI https://${DOMAIN}/ | head -3    # 期望 HTTP/2 200"
else
  echo "绑自己的域名：Pages → Custom domains → 添加域名（NS 托管到 Cloudflare，境外节点不需要备案）。"
  echo "  想直接生成带域名的提示：bash deploy/pages.sh /tmp/out.zip 你的域名"
fi
echo
echo "以后换标本：重新跑本脚本 → 控制台 Projects → 该项目 → Create deployment → 再拖一次 zip。"
echo "模型仍在 COS 北京默认域名：页面走 CF（访客有梯子即快），模型直连境内（没梯子也不慢）。"
