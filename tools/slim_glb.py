#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""给公网部署瘦身：把 GLB 里的 PBR 贴图降分辨率并转 JPEG，几何与骨骼原样保留。

    .venv/bin/python tools/slim_glb.py --model assets/models/beetle_rigged.glb \
        --out assets/models/beetle_rigged.glb --max-side 1024 --quality 85

只改 images 对应的 bufferView；POSITION / NORMAL / JOINTS_0 / WEIGHTS_0 /
逆绑定矩阵等一概不动，所以蒙皮结果与原来一致。带 alpha 的贴图保留 PNG。
"""
import argparse
import io
import json
import struct
import sys
from pathlib import Path

from PIL import Image

JSON_CHUNK = 0x4E4F534A
BIN_CHUNK = 0x004E4942
GLB_MAGIC = 0x46546C67


def parse(path):
    data = Path(path).read_bytes()
    magic, version, total = struct.unpack_from("<III", data, 0)
    if magic != GLB_MAGIC:
        raise SystemExit("not a GLB file")
    offset, chunks = 12, {}
    while offset < total:
        length, kind = struct.unpack_from("<II", data, offset)
        chunks[kind] = data[offset + 8: offset + 8 + length]
        offset += 8 + length
    doc = json.loads(chunks[JSON_CHUNK].decode("utf-8"))
    return doc, chunks.get(BIN_CHUNK, b"")


def build(doc, binary):
    payload = json.dumps(doc, separators=(",", ":")).encode("utf-8")
    payload += b" " * ((4 - len(payload) % 4) % 4)
    binary = binary + b"\x00" * ((4 - len(binary) % 4) % 4)
    total = 12 + 8 + len(payload) + 8 + len(binary)
    out = bytearray(struct.pack("<III", GLB_MAGIC, 2, total))
    out += struct.pack("<II", len(payload), JSON_CHUNK) + payload
    out += struct.pack("<II", len(binary), BIN_CHUNK) + binary
    return bytes(out)


def compress(doc, binary, max_side, quality):
    views = doc["bufferViews"]
    replaced = {}
    saved = 0
    for image in doc.get("images", []):
        index = image.get("bufferView")
        if index is None:
            continue
        view = views[index]
        start = view.get("byteOffset", 0)
        raw = binary[start: start + view["byteLength"]]
        saved += len(raw)
        try:
            img = Image.open(io.BytesIO(raw))
        except Exception:  # noqa: BLE001
            continue
        alpha = img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info)
        if alpha:
            img = img.convert("RGBA")
            opaque = img.getchannel("A").getextrema()[0] == 255
            alpha = not opaque
        img.thumbnail((max_side, max_side), Image.LANCZOS)
        buf = io.BytesIO()
        if alpha:
            img.convert("RGBA").save(buf, "PNG", optimize=True)
            image["mimeType"] = "image/png"
        else:
            img.convert("RGB").save(buf, "JPEG", quality=quality, optimize=True, progressive=True)
            image["mimeType"] = "image/jpeg"
        replaced[index] = buf.getvalue()
        saved -= len(replaced[index])

    rebuilt = bytearray()
    cursor = 0
    for index, view in enumerate(views):
        blob = replaced.get(index)
        if blob is None:
            start = view.get("byteOffset", 0)
            blob = binary[start: start + view["byteLength"]]
        pad = (4 - cursor % 4) % 4
        if pad:
            rebuilt += b"\x00" * pad
            cursor += pad
        view["byteOffset"] = cursor
        view["byteLength"] = len(blob)
        rebuilt += blob
        cursor += len(blob)
    doc["buffers"][0]["byteLength"] = len(rebuilt)
    return doc, bytes(rebuilt), saved


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--model", required=True)
    cli.add_argument("--out", required=True)
    cli.add_argument("--max-side", type=int, default=1024)
    cli.add_argument("--quality", type=int, default=85)
    args = cli.parse_args()

    doc, binary = parse(args.model)
    before = Path(args.model).stat().st_size
    doc, binary, saved = compress(doc, binary, args.max_side, args.quality)
    data = build(doc, binary)
    Path(args.out).write_bytes(data)
    after = len(data)
    print(json.dumps({
        "model": args.out,
        "before_mb": round(before / 1048576, 1),
        "after_mb": round(after / 1048576, 1),
        "saved_mb": round((before - after) / 1048576, 1),
        "images": len(doc.get("images", [])),
        "max_side": args.max_side,
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
