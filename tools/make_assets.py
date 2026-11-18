#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
生成两种占位三维资产（等真实 agent skill 接入后可直接替换）：
  assets/models/insect.glb   带动画的蛾/甲虫模型（4 片翅膀扇动）
  assets/models/insect.ply   同形态的彩色点云（放飞用）

纯标准库，无三方依赖。glTF 2.0 手写装配。
"""
import json
import math
import os
import random
import struct

OUT_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "assets", "models")
random.seed(7)


# ---------------------------------------------------------------- 几何工具
def ellipsoid(rx, ry, rz, seg_u=28, seg_v=18, jitter=0.0):
    """返回 (positions, normals, indices)，法线解析计算。"""
    pos, nrm, idx = [], [], []
    for i in range(seg_v + 1):
        v = math.pi * i / seg_v
        sv, cv = math.sin(v), math.cos(v)
        for j in range(seg_u + 1):
            u = 2 * math.pi * j / seg_u
            su, cu = math.sin(u), math.cos(u)
            x = rx * sv * cu
            y = ry * cv
            z = rz * sv * su
            if jitter:
                k = 1.0 + jitter * (random.random() - 0.5)
                x, y, z = x * k, y * k, z * k
            pos.append((x, y, z))
            nx, ny, nz = x / (rx * rx), y / (ry * ry), z / (rz * rz)
            ln = math.sqrt(nx * nx + ny * ny + nz * nz) or 1.0
            nrm.append((nx / ln, ny / ln, nz / ln))
    for i in range(seg_v):
        for j in range(seg_u):
            a = i * (seg_u + 1) + j
            b = a + seg_u + 1
            idx += [a, b, a + 1, b, b + 1, a + 1]
    return pos, nrm, idx


def wing_mesh(span, chord, sweep, sign, sharpness=0.78, seg_u=26, seg_v=16):
    """
    翅形薄片。以翅根为原点，沿 z 展向展开；sign=+1 左翅，-1 右翅。
    返回 (positions, normals, indices)
    """
    grid = []
    for i in range(seg_u + 1):
        u = i / seg_u
        prof = math.sin(math.pi * (u ** 0.72)) ** sharpness
        row = []
        for j in range(seg_v + 1):
            v = j / seg_v
            x = chord * (v - 0.5) * prof + sweep * (u ** 1.4)
            y = -0.05 * (u ** 2)          # 翅尖略下垂
            z = span * u * sign
            row.append((x, y, z))
        grid.append(row)

    def P(i, j):
        return grid[min(i, seg_u)][min(j, seg_v)]

    pos, nrm, idx = [], [], []
    for i in range(seg_u + 1):
        for j in range(seg_v + 1):
            p = P(i, j)
            du = tuple(P(i + 1, j)[k] - p[k] for k in range(3)) if i < seg_u else (0, 0, 0)
            dv = tuple(P(i, j + 1)[k] - p[k] for k in range(3)) if j < seg_v else (0, 0, 0)
            if not any(du) and not any(dv):
                du, dv = (0, 0, 0.01), (0.01, 0, 0)
            nx = du[1] * dv[2] - du[2] * dv[1]
            ny = du[2] * dv[0] - du[0] * dv[2]
            nz = du[0] * dv[1] - du[1] * dv[0]
            ln = math.sqrt(nx * nx + ny * ny + nz * nz) or 1.0
            nrm.append((nx / ln, ny / ln, nz / ln))
            pos.append(p)
    for i in range(seg_u):
        for j in range(seg_v):
            a = i * (seg_v + 1) + j
            b = a + seg_v + 1
            if sign > 0:
                idx += [a, a + 1, b, b, a + 1, b + 1]
            else:
                idx += [a, b, a + 1, b, b + 1, a + 1]
    return pos, nrm, idx


def leg_mesh(root, tip, r=0.018, radius=6):
    """两点之间的细圆柱（腿/触角）。"""
    ax, ay, az = tip[0] - root[0], tip[1] - root[1], tip[2] - root[2]
    ln = math.sqrt(ax * ax + ay * ay + az * az) or 1.0
    d = (ax / ln, ay / ln, az / ln)
    up = (0, 1, 0) if abs(d[1]) < 0.9 else (1, 0, 0)
    u = (d[1] * up[2] - d[2] * up[1], d[2] * up[0] - d[0] * up[2], d[0] * up[1] - d[1] * up[0])
    lu = math.sqrt(sum(c * c for c in u)) or 1.0
    u = tuple(c / lu for c in u)
    w = (d[1] * u[2] - d[2] * u[1], d[2] * u[0] - d[0] * u[2], d[0] * u[1] - d[1] * u[0])
    pos, nrm, idx = [], [], []
    for t in (0.0, 1.0):
        base = root if t == 0 else tip
        rr = r * (1.0 if t == 0 else 0.55)
        for k in range(radius):
            a = 2 * math.pi * k / radius
            ca, sa = math.cos(a), math.sin(a)
            nx = u[0] * ca + w[0] * sa
            ny = u[1] * ca + w[1] * sa
            nz = u[2] * ca + w[2] * sa
            pos.append((base[0] + nx * rr, base[1] + ny * rr, base[2] + nz * rr))
            nrm.append((nx, ny, nz))
    for k in range(radius):
        a = k
        b = (k + 1) % radius
        idx += [a, b, a + radius, b, b + radius, a + radius]
    return pos, nrm, idx


def wing_veins(span, chord, sweep, sign, n=9, seg=14):
    """翅脉：沿展向辐射的细线，让翅膀不只是两块纸片。返回 (positions, indices)"""
    pos, idx = [], []
    edge = []
    for i in range(n):
        t = (i + 0.6) / (n + 0.2)
        start = len(pos)
        for k in range(seg):
            u = 0.05 + (0.94 - 0.05) * k / (seg - 1)
            prof = math.sin(math.pi * (u ** 0.72)) ** 1.05
            x = chord * (t - 0.5) * prof + sweep * (u ** 1.4)
            y = -0.05 * (u ** 2) + 0.004
            z = span * u * sign
            pos.append((x, y, z))
            if k:
                idx += [start + k - 1, start + k]
    # 外缘
    for v_edge in (0.02, 0.98):
        start = len(pos)
        for k in range(seg):
            u = 0.05 + (0.94 - 0.05) * k / (seg - 1)
            prof = math.sin(math.pi * (u ** 0.72)) ** 1.05
            x = chord * (v_edge - 0.5) * prof + sweep * (u ** 1.4)
            y = -0.05 * (u ** 2) + 0.004
            pos.append((x, y, span * u * sign))
            if k:
                idx += [start + k - 1, start + k]
    return pos, idx


def merge(parts):
    pos, nrm, idx = [], [], []
    for p, n, i in parts:
        off = len(pos)
        pos += p
        nrm += n
        idx += [x + off for x in i]
    return pos, nrm, idx


# ---------------------------------------------------------------- GLB 装配
class GLB:
    def __init__(self):
        self.bin = bytearray()
        self.views = []
        self.accessors = []
        self.materials = []
        self.meshes = []
        self.nodes = []

    def _view(self, data, target=None):
        while len(self.bin) % 4:
            self.bin.append(0)
        off = len(self.bin)
        self.bin += data
        v = {"buffer": 0, "byteOffset": off, "byteLength": len(data)}
        if target:
            v["target"] = target
        self.views.append(v)
        return len(self.views) - 1

    def add_positions(self, arr):
        data = b"".join(struct.pack("<3f", *p) for p in arr)
        v = self._view(data, 34962)
        self.accessors.append({
            "bufferView": v, "componentType": 5126, "count": len(arr),
            "type": "VEC3",
            "min": [min(p[k] for p in arr) for k in range(3)],
            "max": [max(p[k] for p in arr) for k in range(3)],
        })
        return len(self.accessors) - 1

    def add_vec3(self, arr):
        data = b"".join(struct.pack("<3f", *p) for p in arr)
        v = self._view(data, 34962)
        self.accessors.append({"bufferView": v, "componentType": 5126, "count": len(arr), "type": "VEC3"})
        return len(self.accessors) - 1

    def add_indices(self, arr):
        data = b"".join(struct.pack("<H", i) for i in arr)
        v = self._view(data, 34963)
        self.accessors.append({"bufferView": v, "componentType": 5123, "count": len(arr), "type": "SCALAR"})
        return len(self.accessors) - 1

    def add_floats(self, arr, comps):
        flat = []
        for a in arr:
            flat += list(a) if comps > 1 else [a]
        data = b"".join(struct.pack("<f", x) for x in flat)
        v = self._view(data)
        self.accessors.append({
            "bufferView": v, "componentType": 5126,
            "count": len(arr), "type": "SCALAR" if comps == 1 else "VEC%d" % comps,
            "min": [min(flat)] if comps == 1 else None,
            "max": [max(flat)] if comps == 1 else None,
        })
        if comps == 1:
            pass
        else:
            del self.accessors[-1]["min"], self.accessors[-1]["max"]
        return len(self.accessors) - 1

    def material(self, name, color, metallic, rough, alpha=1.0, emissive=None, double=False):
        m = {
            "name": name,
            "pbrMetallicRoughness": {
                "baseColorFactor": [color[0], color[1], color[2], alpha],
                "metallicFactor": metallic,
                "roughnessFactor": rough,
            },
        }
        if emissive:
            m["emissiveFactor"] = list(emissive)
        if alpha < 1.0:
            m["alphaMode"] = "BLEND"
        if double:
            m["doubleSided"] = True
        self.materials.append(m)
        return len(self.materials) - 1

    def mesh(self, name, parts):
        prims = []
        for part in parts:
            if len(part) == 3:
                (positions, normals, indices), mat, mode = part
            else:
                (positions, normals, indices), mat = part
                mode = 4
            attrs = {"POSITION": self.add_positions(positions)}
            if normals:
                attrs["NORMAL"] = self.add_vec3(normals)
            prim = {
                "attributes": attrs,
                "indices": self.add_indices(indices),
                "material": mat,
            }
            if mode != 4:
                prim["mode"] = mode
            prims.append(prim)
        self.meshes.append({"name": name, "primitives": prims})
        return len(self.meshes) - 1

    def node(self, name, mesh=None, t=(0, 0, 0), r=None, children=None):
        n = {"name": name}
        if mesh is not None:
            n["mesh"] = mesh
        if any(t):
            n["translation"] = list(t)
        if r:
            n["rotation"] = list(r)
        if children:
            n["children"] = children
        self.nodes.append(n)
        return len(self.nodes) - 1

    def write(self, path, scene_root, animations=None):
        gltf = {
            "asset": {"version": "2.0", "generator": "life-probe asset-forge"},
            "scene": 0,
            "scenes": [{"nodes": [scene_root]}],
            "nodes": self.nodes,
            "meshes": self.meshes,
            "materials": self.materials,
            "accessors": self.accessors,
            "bufferViews": self.views,
            "buffers": [{"byteLength": len(self.bin)}],
        }
        if animations:
            gltf["animations"] = animations
        js = json.dumps(gltf, separators=(",", ":")).encode()
        while len(js) % 4:
            js += b" "
        bindata = bytes(self.bin)
        while len(bindata) % 4:
            bindata += b"\x00"
        total = 12 + 8 + len(js) + 8 + len(bindata)
        with open(path, "wb") as f:
            f.write(struct.pack("<III", 0x46546C67, 2, total))
            f.write(struct.pack("<II", len(js), 0x4E4F534A))
            f.write(js)
            f.write(struct.pack("<II", len(bindata), 0x004E4942))
            f.write(bindata)
        return total


def quat_x(angle):
    return (math.sin(angle / 2), 0.0, 0.0, math.cos(angle / 2))


def build_glb(path):
    g = GLB()
    mat_body = g.material("chitin", [0.105, 0.075, 0.048], 0.22, 0.62, emissive=[0.03, 0.02, 0.008])
    mat_head = g.material("head", [0.075, 0.058, 0.038], 0.20, 0.58)
    mat_fore = g.material("wing_fore", [0.70, 0.34, 0.075], 0.0, 0.60, alpha=0.94, double=True,
                          emissive=[0.14, 0.066, 0.012])
    mat_hind = g.material("wing_hind", [0.50, 0.25, 0.060], 0.0, 0.68, alpha=0.96, double=True,
                          emissive=[0.085, 0.042, 0.008])
    mat_limb = g.material("limb", [0.075, 0.058, 0.040], 0.35, 0.55)
    mat_vein = g.material("vein", [0.16, 0.10, 0.035], 0.0, 0.7, emissive=[0.055, 0.030, 0.008])

    # 三段体：腹 / 胸 / 头，比一根胶囊更像虫
    abdomen = ellipsoid(0.46, 0.135, 0.165, 26, 18)
    thorax = ellipsoid(0.26, 0.155, 0.185, 22, 16)
    head = ellipsoid(0.155, 0.115, 0.135, 20, 14)

    legs = []
    for side in (1, -1):
        for i, (bx, ang, ln) in enumerate([(0.22, 0.55, 0.42), (0.06, 0.15, 0.48), (-0.06, -0.25, 0.44)]):
            root = (bx, -0.05, 0.13 * side)
            mid = (root[0] + math.cos(ang) * 0.12, root[1] - 0.14, root[2] + 0.16 * side)
            tip = (root[0] + math.cos(ang) * ln * 0.5, root[1] - 0.30, root[2] + 0.30 * side)
            legs.append(leg_mesh(root, mid, 0.015, 6))
            legs.append(leg_mesh(mid, tip, 0.011, 6))
        # 触角
        root = (0.60, 0.11, 0.045 * side)
        mid = (0.88, 0.28, 0.13 * side)
        tip = (1.05, 0.44, 0.25 * side)
        legs.append(leg_mesh(root, mid, 0.010, 5))
        legs.append(leg_mesh(mid, tip, 0.008, 5))
    limbs = merge(legs)

    m_abdomen = g.mesh("abdomen", [(abdomen, mat_body)])
    m_thorax = g.mesh("thorax", [(thorax, mat_body)])
    m_head = g.mesh("head", [(head, mat_head)])
    m_limbs = g.mesh("limbs", [(limbs, mat_limb)])

    mesh_ids = {}
    specs = {
        "fore_L": dict(span=1.86, chord=0.94, sweep=0.54, sign=1, mat=mat_fore, pivot=(0.20, 0.09, 0.075)),
        "fore_R": dict(span=1.86, chord=0.94, sweep=0.54, sign=-1, mat=mat_fore, pivot=(0.20, 0.09, -0.075)),
        "hind_L": dict(span=1.18, chord=0.88, sweep=-0.30, sign=1, mat=mat_hind, pivot=(-0.02, 0.03, 0.07)),
        "hind_R": dict(span=1.18, chord=0.88, sweep=-0.30, sign=-1, mat=mat_hind, pivot=(-0.02, 0.03, -0.07)),
    }
    for key, s in specs.items():
        w = wing_mesh(s["span"], s["chord"], s["sweep"], s["sign"], sharpness=1.05)
        vp, vi = wing_veins(s["span"], s["chord"], s["sweep"], s["sign"], n=6)
        mesh_ids[key] = g.mesh(key, [(w, s["mat"]), ((vp, None, vi), mat_vein, 1)])

    wing_node_ids = []
    for key, s in specs.items():
        nid = g.node(key, mesh=mesh_ids[key], t=s["pivot"])
        wing_node_ids.append((key, nid))

    n_abdomen = g.node("abdomen", mesh=m_abdomen, t=(-0.34, 0.0, 0))
    n_thorax = g.node("thorax", mesh=m_thorax, t=(0.06, 0.01, 0))
    n_head = g.node("head", mesh=m_head, t=(0.44, 0.035, 0))
    n_limbs = g.node("limbs", mesh=m_limbs)
    root = g.node("Specimen", children=[n_abdomen, n_thorax, n_head, n_limbs] + [n for _, n in wing_node_ids])

    # ---- 拍打动画
    DUR = 1.15
    N = 13
    times = [DUR * i / (N - 1) for i in range(N)]
    t_acc = g.add_floats(times, 1)
    channels, samplers = [], []
    for key, nid in wing_node_ids:
        sign = 1 if key.endswith("_L") else -1
        base = 0.10 if key.startswith("fore") else 0.06
        amp = 0.40 if key.startswith("fore") else 0.34
        phase = 0.0 if key.startswith("fore") else 0.09
        vals = []
        for i in range(N):
            a = base + amp * math.sin(2 * math.pi * times[i] / DUR + phase)
            vals.append(quat_x(a * sign))
        o_acc = g.add_floats(vals, 4)
        samplers.append({"input": t_acc, "output": o_acc, "interpolation": "LINEAR"})
        channels.append({"sampler": len(samplers) - 1, "target": {"node": nid, "path": "rotation"}})

    size = g.write(path, root, [{"name": "Wingbeat", "channels": channels, "samplers": samplers}])
    print("glb  ->", path, round(size / 1024, 1), "KB")


# ---------------------------------------------------------------- PLY 点云
def build_ply(path):
    pts = []  # (x,y,z,r,g,b)

    def wing_pts(span, chord, sweep, sign, n):
        for _ in range(n):
            u = random.random() ** 0.85
            v = random.random()
            prof = math.sin(math.pi * (u ** 0.72)) ** 1.05
            if random.random() > prof * 1.05:
                continue
            x = chord * (v - 0.5) * prof + sweep * (u ** 1.4)
            y = -0.05 * (u ** 2) + (random.random() - 0.5) * 0.012
            z = span * u * sign
            # 琥珀 -> 边缘发青绿光
            t = u ** 1.6
            r = 0.94 - 0.44 * t + random.uniform(-0.05, 0.05)
            gg = 0.48 + 0.24 * t + random.uniform(-0.05, 0.05)
            b = 0.11 + 0.40 * t + random.uniform(-0.04, 0.04)
            pts.append((x, y, z, r, gg, b))

    def shell_pts(rx, ry, rz, cx, n):
        for _ in range(n):
            while True:
                x, y, z = random.uniform(-1, 1), random.uniform(-1, 1), random.uniform(-1, 1)
                if x * x + y * y + z * z <= 1:
                    break
            k = 0.82 + 0.18 * random.random()
            pts.append((cx + x * rx * k, y * ry * k, z * rz * k,
                        0.42 + random.uniform(-0.05, 0.05),
                        0.34 + random.uniform(-0.05, 0.05),
                        0.22 + random.uniform(-0.04, 0.04)))

    shell_pts(0.46, 0.135, 0.165, -0.34, 9000)
    shell_pts(0.26, 0.155, 0.185, 0.06, 3400)
    shell_pts(0.155, 0.115, 0.135, 0.44, 2400)
    wing_pts(1.80, 0.78, 0.56, 1, 15000)
    wing_pts(1.80, 0.78, 0.56, -1, 15000)
    wing_pts(1.18, 0.88, -0.30, 1, 9000)
    wing_pts(1.18, 0.88, -0.30, -1, 9000)

    # 轻微上浮：给"飞起来"留余地
    body = bytearray()
    for x, y, z, r, gg, b in pts:
        body += struct.pack("<3f", x, y + 0.25, z)
        body += struct.pack("<3B", int(max(0, min(1, r)) * 255), int(max(0, min(1, gg)) * 255), int(max(0, min(1, b)) * 255))
    header = (
        "ply\nformat binary_little_endian 1.0\n"
        "comment life-probe specimen point cloud\n"
        "element vertex %d\n" % len(pts) +
        "property float x\nproperty float y\nproperty float z\n"
        "property uchar red\nproperty uchar green\nproperty uchar blue\n"
        "end_header\n"
    ).encode()
    with open(path, "wb") as f:
        f.write(header)
        f.write(body)
    print("ply  ->", path, len(pts), "pts,", round((len(header) + len(body)) / 1024, 1), "KB")


if __name__ == "__main__":
    os.makedirs(OUT_DIR, exist_ok=True)
    build_glb(os.path.join(OUT_DIR, "insect.glb"))
    build_ply(os.path.join(OUT_DIR, "insect.ply"))
