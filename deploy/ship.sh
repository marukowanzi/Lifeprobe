#!/usr/bin/env bash
# EdgeOne Pages 完整静态包：
#   bash deploy/ship.sh dist/lifeprobe-gallery.zip
#   bash deploy/ship.sh dist/lifeprobe-gallery.zip dist/public-baseline
# 第二个参数是已有站点静态文件目录；指定时保留首页及其依赖，只替换图谱代码。
# 不指定时打图谱专用站点，根目录 index.html 与 gallery.html 相同。
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

OUT="${1:-${HOME}/Desktop/lifeprobe-gallery.zip}"
BASE="${2:-}"
STAGE=$(mktemp -d)
trap 'rm -rf "$STAGE"' EXIT
PYTHON="python3"
if [ -x .venv/bin/python ]; then PYTHON=".venv/bin/python"; fi

if [ -n "$BASE" ]; then
  if [ ! -f "$BASE/index.html" ]; then
    echo "已有站点目录缺少 index.html: $BASE" >&2
    exit 1
  fi
  cp -R "$BASE/." "$STAGE/"
  mkdir -p "$STAGE/js"
  cp gallery.html "$STAGE/gallery.html"
  cp js/gallery.js js/garden-2d.js js/catalog.js "$STAGE/js/"
  echo "保留已有首页，只更新图谱。"
else
  bash deploy/pack.sh --gallery "$STAGE/gallery.tar.gz"
  tar -xzf "$STAGE/gallery.tar.gz" -C "$STAGE"
  rm "$STAGE/gallery.tar.gz"
  cp "$STAGE/gallery.html" "$STAGE/index.html"
  echo "图谱专用站点：首页直接打开图谱。"
fi

# 准备可用的透明动画帧，同源托管；不会覆盖云端清单或修改 COS。
"$PYTHON" tools/prepare_gallery.py --stage "$STAGE"
cp deploy/edgeone.json "$STAGE/edgeone.json"

"$PYTHON" - "$STAGE" "$OUT" <<'PY'
from pathlib import Path
import sys
import zipfile
root, out = map(Path, sys.argv[1:])
files = sorted(p for p in root.rglob('*') if p.is_file() and p.name != '.DS_Store')
if len(files) > 20000:
    raise SystemExit('EdgeOne 上传文件数超过 20000')
for path in files:
    if path.stat().st_size > 25 * 1024 * 1024:
        raise SystemExit(f'EdgeOne 单文件超过 25 MB: {path.relative_to(root)}')
out.parent.mkdir(parents=True, exist_ok=True)
with zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED) as archive:
    for path in files:
        archive.write(path, path.relative_to(root))
print(f'可上传的包: {out.resolve()} ({out.stat().st_size / 1024 / 1024:.1f} MB, {len(files)} files)')
PY

echo "EdgeOne Pages → 对应项目 → 构建部署 → 新建部署 → 上传 ZIP。"
