#!/usr/bin/env bash
# 一条命令产出「可以直接拖进 EdgeOne Pages 的 zip」
#
#   bash deploy/ship.sh                # 输出到 ~/Desktop/lifeprobe-gallery.zip
#   bash deploy/ship.sh /tmp/x.zip     # 换输出位置
#
# 流程：pack.sh --gallery 打 tar → 解到临时目录 → 压成 zip
# （EdgeOne 控制台认 zip 或目录，不认 tar.gz）
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

BUNDLE="${BUNDLE:-/tmp/gallery.tar.gz}"
DIR="${DIR:-/tmp/gallery-pub}"
OUT="${1:-${HOME}/Desktop/lifeprobe-gallery.zip}"

echo "==> 打包（gallery.html / css / js / lib-external / catalog.json）"
bash deploy/pack.sh --gallery "${BUNDLE}" | sed 's/^/    /'

echo "==> 解开并压成 zip"
rm -rf "${DIR}"
mkdir -p "${DIR}"
tar -xzf "${BUNDLE}" -C "${DIR}"
rm -f "${OUT}"
( cd "${DIR}" && zip -rq "${OUT}" . -x '*.DS_Store' '*/.DS_Store' )

SIZE=$(du -h "${OUT}" | cut -f1 | tr -d ' ')
echo
echo "可上传的包: ${OUT} (${SIZE})"
echo "下一步: EdgeOne Pages 控制台 -> 本项目 -> 上传/新建部署 -> 选这个 zip"
