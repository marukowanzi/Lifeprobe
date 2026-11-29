#!/usr/bin/env bash
# 一条命令把本地 dist/gallery/ 推到公网图谱站：
#   bash deploy/push.sh
#   REMOTE=ubuntu@1.2.3.4 bash deploy/push.sh        # 换服务器
#
# 做的事就是打包 → scp → 远端跑 static.sh，等价于手动三步。
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

BUNDLE="${BUNDLE:-/tmp/gallery.tar.gz}"

if [ -z "${REMOTE:-}" ]; then
  echo "必须指定目标服务器，例如："
  echo "  REMOTE=ubuntu@<公网IP> bash deploy/push.sh"
  exit 1
fi

if [ ! -f dist/gallery/catalog.json ]; then
  echo "本地还没有发布过标本。先在生成端点「发布」，或："
  echo "  .venv/bin/python tools/publish.py --latest"
  exit 1
fi

COUNT=$(./.venv/bin/python -c "import json;print(len(json.load(open('dist/gallery/catalog.json'))['items']))" 2>/dev/null \
        || grep -c '"id"' dist/gallery/catalog.json)
echo "==> 本地已有 ${COUNT} 只标本"

echo "==> 打包"
bash deploy/pack.sh --gallery "$BUNDLE"

echo "==> 上传到 ${REMOTE}"
scp -q "$BUNDLE" deploy/static.sh "${REMOTE}:/tmp/"

echo "==> 远程部署（会要 sudo 密码）"
# 注意：第一个参数是 static.sh，第二个才是包。别把 tar.gz 当脚本跑。
ssh -t "$REMOTE" "sudo bash /tmp/static.sh /tmp/$(basename "$BUNDLE")"

echo
echo "完成：http://${REMOTE#*@}:8080/"
