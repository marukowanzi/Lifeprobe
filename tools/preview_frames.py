#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把烘焙好的帧目录组装成一个可双击打开的单文件动画预览页。

帧来自 tools/bake_frames.py；这里只负责「看」：把 jpg/webp 内嵌成 dataURL，
按帧率循环画到 canvas 上。单文件、零依赖，发到哪儿都能开。

    .venv/bin/python tools/preview_frames.py --frames /tmp/_bake_tianniu \
        --out dist/preview/animation/tianniu.html --title 云斑天牛 --fps 18

批量（父目录下每个含帧的子目录出一页，外加一个索引页）：

    .venv/bin/python tools/preview_frames.py --batch dist/preview/layout2d/ground
"""
import argparse
import base64
import json
from pathlib import Path
from string import Template

MIME = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"}

PAGE = Template("""<!doctype html><html lang="en"><head><meta charset="utf-8">
<title>$title</title>
<style>
body{background:#0d1117;color:#c9d4dd;font:14px/1.6 "PingFang SC",system-ui,sans-serif;margin:0;
min-height:100vh;display:flex;align-items:center;justify-content:center;flex-direction:column;gap:14px}
canvas{border-radius:16px;background:radial-gradient(circle at 50% 62%,#1d262d,#0d1117 72%)}
.meta{color:#7d8b99;font-size:12px}
.bar{display:flex;align-items:center;gap:14px}
button{background:#1d262d;color:#c9d4dd;border:1px solid #2c3740;border-radius:8px;padding:6px 18px;
font-size:13px;cursor:pointer}
button:hover{border-color:#3d4b57}
input[type=range]{width:150px;accent-color:#5b9dd9}
.fps{color:#7d8b99;font-size:12px;width:56px}
</style></head>
<body>
<canvas id="c" width="$w" height="$h"></canvas>
<div class="meta">$meta</div>
<div class="bar">
  <button id="toggle">Pause</button>
  <input id="rate" type="range" min="1" max="40" step="1" value="$fps">
  <span class="fps" id="fps">$fps fps</span>
</div>
<script>
const FRAMES = $frames;
const canvas = document.getElementById('c');
const ctx = canvas.getContext('2d');
const toggle = document.getElementById('toggle');
const rate = document.getElementById('rate');
const fpsText = document.getElementById('fps');
const images = [];
let playing = true, index = 0, last = 0, acc = 0;

for (const src of FRAMES) {
  const img = new Image();
  img.src = src;
  images.push(img);
}

/* adjustable frame rate: the slider changes playback speed; slow down to inspect leg pick-up order, speed up for overall rhythm */
function loop(now) {
  if (!last) last = now;
  const step = 1000 / Number(rate.value);
  acc += now - last;
  last = now;
  if (playing && acc >= step) {
    acc %= step;
    index = (index + 1) % images.length;
  }
  const img = images[index];
  if (img && img.complete && img.naturalWidth) {
    ctx.clearRect(0, 0, canvas.width, canvas.height);
    ctx.drawImage(img, 0, 0, canvas.width, canvas.height);
  }
  requestAnimationFrame(loop);
}
requestAnimationFrame(loop);

toggle.onclick = () => {
  playing = !playing;
  toggle.textContent = playing ? 'Pause' : 'Play';
};
rate.oninput = () => { fpsText.textContent = rate.value + ' fps'; };
</script>
</body></html>
""")


def collect(folder):
    """目录里的帧，按文件名排序（bake_frames 写的是 00/01/…，字典序即帧序）。"""
    folder = Path(folder)
    if not folder.is_dir():
        raise SystemExit(f"Frame directory not found: {folder}")
    return sorted(p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in MIME)


def read_layout(folder, value=""):
    """meta 里的 kind/腿数：显式给的优先，否则找同目录的 *.layout.json。"""
    if value:
        path = Path(value)
        if path.is_file():
            return json.loads(path.read_text(encoding="utf-8"))
        return json.loads(value)
    for candidate in sorted(Path(folder).glob("*.layout.json")):
        try:
            return json.loads(candidate.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            continue
    return {}


def build_page(frames, title, layout, fps):
    from PIL import Image

    with Image.open(frames[0]) as probe:
        width, height = probe.size

    data = []
    total = 0
    for frame in frames:
        raw = frame.read_bytes()
        total += len(raw)
        packed = base64.b64encode(raw).decode("ascii")
        data.append(f"data:{MIME[frame.suffix.lower()]};base64,{packed}")

    bits = [title or frames[0].parent.name]
    if layout.get("kind"):
        bits.append(f"kind={layout['kind']}")
    bits.append(f"{len(frames)} frames")
    if layout.get("legs"):
        bits.append(f"{len(layout['legs'])} legs")
    if layout.get("source"):
        bits.append(f"source {layout['source']}")
    bits.append(f"{total // 1024} KB")

    return PAGE.substitute(
        title=title or frames[0].parent.name,
        meta=" · ".join(bits),
        w=width, h=height,
        # 关掉默认换行，数组保持一行，内嵌时省一个量级的体积
        frames="[" + ",".join(f'"{item}"' for item in data) + "]",
        fps=fps,
    ), len(frames)


def write_one(frames, out, title, layout_path, fps):
    if len(frames) < 2:
        return None
    html, count = build_page(frames, title, read_layout(frames[0].parent, layout_path), fps)
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(html, encoding="utf-8")
    print(json.dumps({"out": str(out), "frames": count, "mb": round(out.stat().st_size / 1048576, 2)},
                     ensure_ascii=False))
    return out


INDEX = Template("""<!doctype html><html lang="en"><head><meta charset="utf-8"><title>$title</title>
<style>body{background:#0d1117;color:#c9d4dd;font:14px/1.7 "PingFang SC",sans-serif;margin:0;padding:40px}
h1{font-size:18px;font-weight:600;margin:0 0 6px}p{color:#7d8b99;font-size:12px;margin:0 0 22px}
a{display:block;color:#8fc3ee;text-decoration:none;padding:8px 0;border-bottom:1px solid #1d262d}
a:hover{color:#c9d4dd}</style></head>
<body><h1>$title</h1><p>Click to play (links carry timestamps, so you always get the latest render)</p>
<div>$links</div>
<script>document.querySelectorAll('a').forEach(a => {
  a.href = a.getAttribute('href') + '?t=' + Date.now();
});</script>
</body></html>
""")


def batch(parent, out_dir, fps, layout_path=""):
    parent = Path(parent)
    if not parent.is_dir():
        raise SystemExit(f"Batch directory not found: {parent}")
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    links, made = [], 0
    for folder in sorted(p for p in parent.iterdir() if p.is_dir()):
        frames = collect(folder)
        if len(frames) < 2:
            continue
        target = out_dir / f"{folder.name}-animation-preview.html"
        if write_one(frames, target, folder.name, layout_path, fps):
            links.append(f'<a href="{target.name}">{folder.name}</a>')
            made += 1
    if not links:
        raise SystemExit(f"No usable frame directories under {parent}")
    index = out_dir / "index.html"
    index.write_text(INDEX.substitute(title=f"{parent.name} animation preview", links="\n".join(links)),
                     encoding="utf-8")
    print(json.dumps({"index": str(index), "pages": made}, ensure_ascii=False))


def main():
    cli = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    source = cli.add_mutually_exclusive_group(required=True)
    source.add_argument("--frames", help="frame directory")
    source.add_argument("--batch", help="parent directory: one page per frame subdirectory, plus an index page")
    cli.add_argument("--out", help="output html in single mode; output directory in batch mode (defaults to the frame directory)")
    cli.add_argument("--title", default="", help="title, defaults to the directory name")
    cli.add_argument("--layout", default="", help="display_layout JSON file or literal; auto-detects *.layout.json by default")
    cli.add_argument("--fps", type=int, default=18, help="initial frame rate, default 18 (adjustable in the page)")
    args = cli.parse_args()

    if args.batch:
        batch(args.batch, args.out or Path(args.batch) / "preview", args.fps, args.layout)
        return 0
    frames = collect(args.frames)
    if len(frames) < 2:
        raise SystemExit(f"{args.frames} has too few frames (at least 2)")
    out = args.out or Path(frames[0].parent) / f"{Path(args.frames).name}-animation-preview.html"
    write_one(frames, out, args.title or Path(args.frames).name, args.layout, args.fps)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
