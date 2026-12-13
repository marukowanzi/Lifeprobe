#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把抠图预烘焙成 canvas2D 帧序列，让图谱端直接 drawImage，不再现场采样。

    .venv/bin/python tools/bake_frames.py \
        --cutout dist/gallery/models/20261129-164743-d7ef50.png \
        --kind ground \
        --layout work/20261129-164743-d7ef50/inspection/display_layout.json \
        --out dist/gallery/frames/20261129-164743-d7ef50

做了什么
----
  1. 起一个只绑 127.0.0.1 的临时 HTTP 服务（配置 / 收帧 / 收错误）；
  2. 用无头 Chrome 打开 tools/bake.html；
  3. 页面 import 图谱端同一份 js/garden-2d.js，跑 buildSprite；
  4. 每帧 toDataURL 回传，落盘成 00.jpg … NN.jpg。

为什么不在这里用 Pillow 重写一遍：buildSprite 里有腿段投影、密度网格、fringe 散粒、
blur(12px) 合成，重写必然和浏览器里有视觉偏差。复用同一份 JS 才能保证预烘焙帧
就是现场烘焙会得到的那一张。

依赖只有 Python 标准库 + 本机 Chrome（不需要 node / puppeteer）。
Chrome 路径可用 CHROME 环境变量覆盖。
"""
import argparse
import base64
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

CHROME_CANDIDATES = (
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
    "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
    "/usr/bin/google-chrome",
    "/usr/bin/google-chrome-stable",
    "/usr/bin/chromium",
    "/usr/bin/chromium-browser",
)


def find_chrome():
    env = (os.environ.get("CHROME") or "").strip()
    if env and Path(env).is_file():
        return env
    for candidate in CHROME_CANDIDATES:
        if Path(candidate).is_file():
            return candidate
    return ""


class BakeHandler(SimpleHTTPRequestHandler):
    """静态文件交给 SimpleHTTPRequestHandler，额外提供 4 个烘焙端点。"""

    config = {}
    out_dir = None
    done = None
    error = None
    written = []

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(ROOT), **kwargs)

    def log_message(self, fmt, *args):  # 静音访问日志
        return

    def _json(self, code, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path.split("?")[0] == "/config":
            return self._json(200, type(self).config)
        return super().do_GET()

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length)
        path = self.path.split("?")[0]

        if path == "/frame":
            match = re.search(r"[?&]i=(\d+)", self.path)
            index = int(match.group(1)) if match else len(type(self).written)
            text = body.decode("utf-8", "replace")
            packed = re.match(r"data:image/(jpeg|webp);base64,(.*)$", text, re.S)
            if not packed:
                type(self).error = f"frame {index}: returned data is not a jpeg/webp dataURL"
                type(self).done.set()
                return self._json(400, {"error": "bad dataurl"})
            ext = "webp" if packed.group(1) == "webp" else "jpg"
            target = type(self).out_dir / f"{index:02d}.{ext}"
            try:
                target.write_bytes(base64.b64decode(packed.group(2)))
            except (ValueError, OSError) as exc:
                type(self).error = f"frame {index}: write failed {exc}"
                type(self).done.set()
                return self._json(500, {"error": str(exc)})
            type(self).written.append(target)
            # 一律走 stderr：本模块会被 tools/publish.py 当库调用，
            # stdout 必须只留它最后那一个 JSON，否则 run_publish 解析失败。
            print(f"[bake] frame {index:02d} → {target.name} {target.stat().st_size // 1024} KB",
                  file=sys.stderr, flush=True)
            return self._json(200, {"ok": True})

        if path == "/log":
            print(f"[bake] {body.decode('utf-8', 'replace')}", file=sys.stderr, flush=True)
            return self._json(200, {"ok": True})

        if path == "/error":
            detail = body.decode("utf-8", "replace")
            type(self).error = detail[:1200]
            print(f"[bake] page error: {detail[:600]}", file=sys.stderr, flush=True)
            type(self).done.set()
            return self._json(200, {"ok": True})

        if path == "/done":
            type(self).done.set()
            return self._json(200, {"ok": True})

        return self._json(404, {"error": "not found"})


def normalize_cutout(value):
    """页面里按 URL 取图：本机路径转成服务根下的绝对路径，远端 URL 原样用。"""
    text = str(value or "").strip()
    if not text:
        raise SystemExit("missing --cutout")
    if text.startswith(("http://", "https://", "data:")):
        return text
    path = Path(text)
    if not path.is_absolute():
        path = (ROOT / path).resolve()
    if not path.is_file():
        raise SystemExit(f"cutout does not exist: {path}")
    try:
        return "/" + path.relative_to(ROOT).as_posix()
    except ValueError:
        raise SystemExit(f"the cutout must be inside the project directory (a headless page can only load same-origin files): {path}")


def load_layout(value):
    if not value:
        return {}
    path = Path(value)
    if path.is_file():
        return json.loads(path.read_text(encoding="utf-8"))
    return json.loads(value)


def bake(cutout, kind, layout, frame_count, out_dir, quality=0.9, timeout=900,
         frame_size=512, mime="image/webp", verbose=False):
    chrome = find_chrome()
    if not chrome:
        raise SystemExit("no headless browser found; set CHROME=/path/to/chrome")

    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    for stale in list(out_dir.iterdir()):
        if stale.suffix.lower() in (".jpg", ".jpeg", ".webp", ".png"):
            stale.unlink()

    BakeHandler.config = {
        "cutout": normalize_cutout(cutout),
        "kind": "ground" if kind == "ground" else "winged",
        "layout": layout or {},
        "frameCount": int(frame_count or 0),
        "quality": quality,
        # 图谱里一只标本实际只有 120~220px，帧按 1024 烤再降采样会糊成一团
        "frameSize": int(frame_size or 0),
        "mime": mime,
    }
    BakeHandler.out_dir = out_dir
    BakeHandler.done = threading.Event()
    BakeHandler.error = None
    BakeHandler.written = []

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), BakeHandler)
    httpd.daemon_threads = True
    port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()

    profile = tempfile.mkdtemp(prefix="bake-chrome-")
    args = [
        chrome,
        "--headless=new",
        "--disable-gpu",
        "--hide-scrollbars",
        "--mute-audio",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-extensions",
        "--disable-background-networking",
        "--window-size=1200,1200",
        f"--user-data-dir={profile}",
        f"http://127.0.0.1:{port}/tools/bake.html",
    ]
    if verbose:
        print(f"[bake] {BakeHandler.config['kind']} · {out_dir}", file=sys.stderr, flush=True)
    proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    try:
        if not BakeHandler.done.wait(timeout):
            raise SystemExit(f"bake timed out ({timeout}s)")
        if BakeHandler.error:
            raise SystemExit(BakeHandler.error)
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)
        httpd.shutdown()
        httpd.server_close()
        shutil.rmtree(profile, ignore_errors=True)

    frames = sorted(BakeHandler.written)
    if not frames:
        raise SystemExit("no frames received")
    return frames


def main():
    cli = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    cli.add_argument("--cutout", required=True, help="cutout path (project-relative path or http URL)")
    cli.add_argument("--kind", default="winged", choices=["winged", "ground"])
    cli.add_argument("--layout", default="", help="display_layout JSON file or literal; empty layout by default")
    cli.add_argument("--frame-count", type=int, default=0, help="ground walk frame count; 0 = auto (14/1)")
    cli.add_argument("--out", required=True, help="frame output directory")
    cli.add_argument("--quality", type=float, default=0.9, help="encoding quality, default 0.9")
    cli.add_argument("--frame-size", type=int, default=512,
                     help="frame longest side, default 512 (the atlas draws 120–220px, so baking 1024 only blurs it)")
    cli.add_argument("--format", default="webp", choices=["jpeg", "webp"],
                     help="frame format, default webp (jpeg has no alpha and renders as black blocks)")
    cli.add_argument("--timeout", type=int, default=900, help="total timeout in seconds")
    args = cli.parse_args()

    frames = bake(args.cutout, args.kind, load_layout(args.layout), args.frame_count,
                  args.out, quality=args.quality, timeout=args.timeout,
                  frame_size=args.frame_size,
                  mime="image/webp" if args.format == "webp" else "image/jpeg",
                  verbose=True)
    total = sum(item.stat().st_size for item in frames) / 1024 / 1024
    print(json.dumps({"frames": len(frames), "dir": str(args.out), "mb": round(total, 2)},
                     ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
