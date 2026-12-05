#!/usr/bin/env bash
# 两个页面两套包：
#
#   生成机（要 Python 流水线 + 云端凭证）
#     bash deploy/pack.sh /tmp/life-probe.tar.gz
#
#   公网图谱（纯静态，不需要 Python / .venv / 凭证）
#     .venv/bin/python tools/publish.py --latest      # 先发布一只标本
#     bash deploy/pack.sh --gallery /tmp/gallery.tar.gz
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

MODE="studio"
if [ "${1:-}" = "--gallery" ]; then
  MODE="gallery"
  shift
fi
OUT="${1:-/tmp/life-probe.tar.gz}"

if [ "$MODE" = "gallery" ]; then
  if [ ! -f dist/gallery/catalog.json ]; then
    echo "还没有可发布的标本，先生成并发布一次："
    echo "  .venv/bin/python tools/publish.py --latest"
    exit 1
  fi

  FILES=(
    gallery.html
    css/app.css css/gallery.css css/place-cocoon.css
    js/gallery.js js/garden-2d.js js/cutout-particles.js
    js/specimen.js js/species.js js/viewport.js
    js/model-screen.js js/forest-bg.js js/lightbox.js js/idle-preset.js
    assets/model-forest.webp assets/lightbox/enclosure.bin
    js/ecology-bg.js js/catalog.js
    lib-external
  )
  if [ -d assets/media ]; then
    FILES+=(assets/media)
  fi

  # 模型都传到 COS 之后，catalog 里的路径是绝对 URL，就不需要再带 models/
  # （几 KB 的清单 + 页面，上传几乎瞬间完成）
  MODEL_ARGS=(-C "$PWD/dist/gallery" catalog.json)
  if grep -qE '"(glb|ply|cutout)": *"models/' dist/gallery/catalog.json; then
    MODEL_ARGS=(-C "$PWD/dist/gallery" catalog.json models)
    echo "    （catalog 里还有本地模型路径，一并打包）"
  else
    echo "    （模型全在 COS，只打包 catalog.json）"
  fi
  # 预烘焙帧同理：清单里还有 frames/ 相对路径，就说明帧没上 COS，得一起带走
  if grep -q '"frames/' dist/gallery/catalog.json && [ -d dist/gallery/frames ]; then
    MODEL_ARGS+=(-C "$PWD/dist/gallery" frames)
    echo "    （catalog 里还有本地帧路径，一并打包 frames/）"
  fi

  tar --exclude='__pycache__' \
      --exclude='*.gz' \
      --exclude='.DS_Store' \
      -czf "$OUT" \
      -C "$PWD" "${FILES[@]}" \
      "${MODEL_ARGS[@]}"

  SIZE=$(du -h "$OUT" | cut -f1)
  COUNT=$(ls dist/gallery/models | wc -l | tr -d ' ')
  echo "图谱包已生成：${OUT}（${SIZE}，models/ 里 ${COUNT} 个模型文件）"
  echo
  echo "部署（服务器只要 nginx，不需要 Python、不需要凭证）："
  echo "  scp ${OUT} deploy/static.sh root@<公网IP>:/tmp/"
  echo "  ssh root@<公网IP> 'bash /tmp/static.sh /tmp/$(basename "$OUT")'"
  echo
  echo "带域名的话：bash /tmp/static.sh /tmp/$(basename "$OUT") probe.example.com"
  exit 0
fi

# 生成机：运行时要的东西，排除 work/（中间产物）、.venv（目标机自建）、模型输出
tar --exclude='.venv' \
    --exclude='work' \
    --exclude='dist' \
    --exclude='__pycache__' \
    --exclude='*.pyc' \
    --exclude='.git' \
    --exclude='.DS_Store' \
    --exclude='*.gz' \
    -czf "$OUT" \
    index.html gallery.html css js lib-external assets tools insect-multiview-rig deploy \
    requirements.txt start.command README.md

SIZE=$(du -h "$OUT" | cut -f1)
echo "生成机包已生成：${OUT}（${SIZE}）"
echo "上传：scp ${OUT} root@<公网IP>:/opt/"
