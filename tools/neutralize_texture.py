#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把 GLB 的 baseColor 贴图收敛成中性色（去掉绿幕残留与环境色偏）。

为什么需要：混元 3D 的 PBR 烘焙会把「单图里几乎没有颜色信息的深色主体」
抬成橄榄绿，深色甲虫最明显。几何、UV、骨骼、法线与金属粗糙度贴图都不动，
只重写 baseColor，所以绑定验证结果仍然有效。

    .venv/bin/python tools/neutralize_texture.py --model deliver/specimen_rigged.glb
    .venv/bin/python tools/neutralize_texture.py --model a.glb --out b.glb \
        --chroma 0.1 --gamma 1.25 --exposure 0.9

三个参数：
    --chroma    保留多少彩度（0 = 纯灰，1 = 原样），默认 0.10
    --gamma     高光压缩，>1 会把浅色斑块压暗，默认 1.25
    --exposure  整体亮度系数，默认 0.90
"""
import argparse
import io
import json
import struct
import sys
from pathlib import Path

import numpy as np
from PIL import Image

GLB_MAGIC = b"glTF"
JSON_CHUNK = 0x4E4F534A
BIN_CHUNK = 0x004E4942


def parse(path):
    data = Path(path).read_bytes()
    magic, version, total = struct.unpack("<4sII", data[:12])
    if magic != GLB_MAGIC or total != len(data):
        raise ValueError(f"{path} is not a complete GLB")
    clen = struct.unpack("<I", data[12:16])[0]
    doc = json.loads(data[20:20 + clen])
    offset = 20 + clen
    blen, btype = struct.unpack("<II", data[offset:offset + 8])
    if btype != BIN_CHUNK:
        raise ValueError("missing BIN chunk")
    return doc, bytearray(data[offset + 8:offset + 8 + blen])


def build(doc, binary):
    binary = bytes(binary) + b"\x00" * ((4 - len(binary) % 4) % 4)
    doc["buffers"][0]["byteLength"] = len(binary)
    jb = json.dumps(doc, separators=(",", ":")).encode()
    jb += b" " * ((4 - len(jb) % 4) % 4)
    total = 12 + 8 + len(jb) + 8 + len(binary)
    return (struct.pack("<4sII", GLB_MAGIC, 2, total)
            + struct.pack("<II", len(jb), JSON_CHUNK) + jb
            + struct.pack("<II", len(binary), BIN_CHUNK) + binary)


def geometry_signature(doc, binary):
    """顶点/权重等属性字节的指纹，用来证明只动了贴图。"""
    import hashlib
    prim = doc["meshes"][0]["primitives"][0]
    sizes = {5126: 4, 5125: 4, 5123: 2, 5121: 1}
    widths = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4}
    out = {}
    for name, index in prim["attributes"].items():
        acc = doc["accessors"][index]
        view = doc["bufferViews"][acc["bufferView"]]
        start = view.get("byteOffset", 0) + acc.get("byteOffset", 0)
        length = acc["count"] * sizes[acc["componentType"]] * widths[acc["type"]]
        out[name] = hashlib.sha256(binary[start:start + length]).hexdigest()[:12]
    return out


def neutralize(pixels, chroma, gamma, exposure):
    a = pixels.astype(np.float32)
    # 1) 去绿溢：绿色超过红蓝较大值时压回
    a[..., 1] = a[..., 1] - np.clip(a[..., 1] - np.maximum(a[..., 0], a[..., 2]), 0, None)
    # 2) 保留 chroma 比例的彩度，其余收成亮度
    lum = (0.299 * a[..., 0] + 0.587 * a[..., 1] + 0.114 * a[..., 2])[..., None]
    a = lum + chroma * (a - lum)
    # 3) 压高光、调曝光：深色主体不该有浅色斑块
    a = 255.0 * np.power(np.clip(a, 0, 255) / 255.0, gamma)
    return np.clip(a * exposure, 0, 255).astype(np.uint8)


def main():
    cli = argparse.ArgumentParser(description=__doc__,
                                  formatter_class=argparse.RawDescriptionHelpFormatter)
    cli.add_argument("--model", required=True, help="input GLB")
    cli.add_argument("--out", help="output GLB (overwrites in place by default)")
    cli.add_argument("--texture", default="texture_pbr_v128", help="baseColor texture name to process")
    cli.add_argument("--chroma", type=float, default=0.10)
    cli.add_argument("--gamma", type=float, default=1.25)
    cli.add_argument("--exposure", type=float, default=0.90)
    args = cli.parse_args()

    stats = run(args.model, args.out, args.texture, args.chroma, args.gamma, args.exposure)
    print(json.dumps(stats, ensure_ascii=False, indent=2))
    return 0


def run(model, out, texture="texture_pbr_v128", chroma=0.10, gamma=1.25, exposure=0.90):
    """原地（或另存）重写 GLB 的 baseColor，返回统计信息。供流水线自动调用。"""
    src, dst = Path(model), Path(out or model)
    doc, binary = parse(src)
    before = geometry_signature(doc, binary)

    image = next((i for i in doc["images"] if i.get("name") == texture), None)
    if image is None:
        image = next((i for i in doc["images"]
                      if "normal" not in (i.get("name") or "") and "metallic" not in (i.get("name") or "")), None)
    if image is None:
        raise SystemExit(f"texture {texture} not found; available: "
                         + "、".join(str(i.get("name")) for i in doc["images"]))
    index = image["bufferView"]
    view = doc["bufferViews"][index]
    start, length = view.get("byteOffset", 0), view["byteLength"]

    tex = Image.open(io.BytesIO(bytes(binary[start:start + length]))).convert("RGB")
    old_mean = np.asarray(tex).astype(np.float32).reshape(-1, 3).mean(0)
    graded = neutralize(np.asarray(tex), chroma, gamma, exposure)
    buf = io.BytesIO()
    Image.fromarray(graded, "RGB").save(buf, "PNG")
    blob = buf.getvalue()

    delta = len(blob) - length
    binary = bytearray(binary[:start]) + bytearray(blob) + bytearray(binary[start + length:])
    for i, other in enumerate(doc["bufferViews"]):
        offset = other.get("byteOffset", 0)
        if i != index and offset > start:
            other["byteOffset"] = offset + delta
    view["byteLength"] = len(blob)
    image["mimeType"] = "image/png"

    after = geometry_signature(doc, binary)
    if before != after:
        raise SystemExit("geometry bytes were modified; aborting write: " + str({k: (before[k], after.get(k))
                                                        for k in before if before[k] != after.get(k)}))
    dst.write_bytes(build(doc, binary))

    new_mean = np.asarray(Image.fromarray(graded)).astype(np.float32).reshape(-1, 3).mean(0)
    return {
        "model": str(dst),
        "texture": image.get("name"),
        "bytes": dst.stat().st_size,
        "geometry_unchanged": True,
        "before_rgb": [round(float(v), 1) for v in old_mean],
        "after_rgb": [round(float(v), 1) for v in new_mean],
        "green_excess_before": round(float(old_mean[1] - (old_mean[0] + old_mean[2]) / 2), 1),
        "green_excess_after": round(float(new_mean[1] - (new_mean[0] + new_mean[2]) / 2), 1),
    }


if __name__ == "__main__":
    sys.exit(main())
