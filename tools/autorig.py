#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""按抠图像素定位昆虫的展示部位，产出 display_layout（2D 几何，纯本地，不调模型）。

全部基于透明抠图本身的像素：
  1. alpha ≥ 128 的像素当剪影，填洞、去掉离虫体很远的孤立噪点；
  2. 无翅（ground）：形态学开运算削掉细的足和触角，剩下躯干；其余每个连通块求一条
     中心线，得到 hip→foot 的折线，knee 取离 hip-foot 连线最远的弯折点；
     触角 = 同端两侧的细长成对附肢，头端由触角定；没有触角就取附肢更密集的一端；
  3. 有翅（winged）：按左右镜像重合度找对称轴，沿轴逐行量身体：头尾在轴的两端，
     胸/腹半宽取没被翅膀盖住的行，被翅膀盖住的行按两端插值；头默认取靠上的一端。

坐标一律换算成整张抠图的归一化坐标（左上 [0,0]，右下 [1,1]），和前端
js/cutout-particles.js 读 display_layout 的口径一致。

    .venv/bin/python tools/autorig.py --image work/<job>/prepared/edited.png \
        --out layout.json --debug-dir /tmp/layout
"""
import argparse
import heapq
import json
import math
import sys
from pathlib import Path

import numpy as np

DIRECTIONS = {"top": (0.0, -1.0), "bottom": (0.0, 1.0), "left": (-1.0, 0.0), "right": (1.0, 0.0)}
PALETTE = [(255, 96, 96), (96, 200, 255), (255, 214, 96), (150, 255, 140), (255, 150, 255),
           (150, 170, 255), (255, 170, 110), (120, 255, 235), (235, 235, 120), (255, 120, 190),
           (170, 255, 120), (120, 150, 255)]


# ---------------------------------------------------------------- 读图
def load_mask(path, max_side=512):
    """透明抠图 → 剪影。缩到 max_side 再量：细足有几像素宽就够，1024² 只是慢。"""
    from PIL import Image

    image = Image.open(path).convert("RGBA")
    native = image.size
    ratio = min(1.0, max_side / max(native))
    size = (max(1, round(native[0] * ratio)), max(1, round(native[1] * ratio)))
    if size != native:
        image = image.resize(size, Image.Resampling.BILINEAR)
    alpha = np.asarray(image.getchannel("A"), dtype=np.uint8)
    return alpha >= 128, size


# ---------------------------------------------------------------- 形态学（纯 numpy）
def _shift2(mask, axis, step):
    out = np.zeros_like(mask)
    src = [slice(None)] * 2
    dst = [slice(None)] * 2
    if step > 0:
        src[axis] = slice(0, mask.shape[axis] - step)
        dst[axis] = slice(step, mask.shape[axis])
    else:
        src[axis] = slice(-step, mask.shape[axis])
        dst[axis] = slice(0, mask.shape[axis] + step)
    out[tuple(dst)] = mask[tuple(src)]
    return out


def _dilate2(mask, iterations):
    for _ in range(iterations):
        grown = mask.copy()
        for axis in (0, 1):
            for sign in (1, -1):
                grown |= _shift2(mask, axis, sign)
        mask = grown
    return mask


def _erode2(mask, iterations):
    for _ in range(iterations):
        shrunk = mask.copy()
        for axis in (0, 1):
            for sign in (1, -1):
                shrunk &= _shift2(mask, axis, sign)
        if not shrunk.any():
            return shrunk
        mask = shrunk
    return mask


def _fill_holes(mask):
    """从四边向内漫水，漫不到的地方就是剪影内部的洞。"""
    outside = np.zeros_like(mask)
    outside[0, :] = ~mask[0, :]
    outside[-1, :] = ~mask[-1, :]
    outside[:, 0] = ~mask[:, 0]
    outside[:, -1] = ~mask[:, -1]
    for _ in range(max(mask.shape) * 2):
        grown = outside.copy()
        for axis in (0, 1):
            for sign in (1, -1):
                grown |= _shift2(outside, axis, sign)
        grown &= ~mask
        if np.array_equal(grown, outside):
            break
        outside = grown
    return ~outside


def _label2(cells):
    """8 邻域连通聚类（并查集）。cells 是 N×2 的像素坐标，返回每个像素的簇号。"""
    lookup = {tuple(int(v) for v in c): i for i, c in enumerate(cells)}
    parent = list(range(len(cells)))

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    steps = [(dx, dy) for dx in (-1, 0, 1) for dy in (-1, 0, 1) if (dx, dy) > (0, 0)]
    for index, cell in enumerate(cells):
        x, y = int(cell[0]), int(cell[1])
        for dx, dy in steps:
            hit = lookup.get((x + dx, y + dy))
            if hit is not None:
                ra, rb = find(index), find(hit)
                if ra != rb:
                    parent[max(ra, rb)] = min(ra, rb)
    roots = np.array([find(i) for i in range(len(cells))], dtype=int)
    _, compact = np.unique(roots, return_inverse=True)
    return compact


def label_mask(mask):
    """像素掩膜 → 簇号图（背景 = -1）和簇数。"""
    ys, xs = np.nonzero(mask)
    labels = np.full(mask.shape, -1, np.int32)
    if len(xs):
        labels[ys, xs] = _label2(np.c_[xs, ys])
    return labels, int(labels.max()) + 1


def _largest(mask):
    labels, count = label_mask(mask)
    if count <= 1:
        return mask
    sizes = np.bincount(labels[labels >= 0], minlength=count)
    return labels == int(np.argmax(sizes))


def _drop_specks(mask, gap):
    """只留主簇，以及离主簇 gap 像素以内的小块（细足断开的片段）；远处孤立噪点丢掉。"""
    labels, count = label_mask(mask)
    if count <= 1:
        return mask
    sizes = np.bincount(labels[labels >= 0], minlength=count)
    keep = np.zeros(count, bool)
    keep[int(np.argmax(sizes))] = True
    current = keep[labels]
    for _ in range(gap):
        touching = np.unique(labels[_dilate2(current, 1) & mask & ~current])
        touching = touching[touching >= 0]
        if not len(touching):
            break
        keep[touching] = True
        current = keep[labels]
    return current


def _inscribed(mask, cap=220):
    """剪影最大内切半径（菱形结构元）：躯干有多粗，开运算半径按它定。"""
    current, radius = mask, 0
    while radius < cap:
        shrunk = _erode2(current, 1)
        if not shrunk.any():
            break
        current, radius = shrunk, radius + 1
    return radius


def _opening(mask, radius):
    """开运算：细于 2×radius 的足和触角被整条削掉，只剩躯干这类厚实结构。"""
    core = _erode2(mask, radius)
    if not core.any():
        return core
    return _dilate2(_largest(core), radius) & mask


def _runs(flag):
    """布尔序列里连续 True 的区间 [(起点, 终点含), ...]。"""
    flag = np.asarray(flag, bool)
    if not flag.any():
        return []
    delta = np.diff(np.r_[0, flag.astype(np.int8), 0])
    return list(zip(np.flatnonzero(delta == 1), np.flatnonzero(delta == -1) - 1))


def _smooth(path):
    """中心线节点是逐格跳的，滑动平均抹顺。"""
    if len(path) < 5:
        return path
    half = max(1, len(path) // 10)
    window = np.ones(2 * half + 1) / (2 * half + 1)
    out = np.empty_like(path)
    for column in range(path.shape[1]):
        padded = np.pad(path[:, column], half, mode="edge")
        out[:, column] = np.convolve(padded, window, mode="valid")
    return out


# ---------------------------------------------------------------- 对称轴
def _symmetry(mask, span):
    """按左右镜像的重合度找虫体对称轴：返回 (轴向单位向量, 轴上一点, 重合度 0–1)。"""
    ys, xs = np.nonzero(mask)
    points = np.c_[xs, ys].astype(float)
    centre = points.mean(0)
    sample = points[:: max(1, len(points) // 8000)]
    height, width = mask.shape

    def score(theta, offset):
        normal = np.array([-math.sin(theta), math.cos(theta)])
        pivot = centre + normal * offset
        mirrored = sample - 2.0 * ((sample - pivot) @ normal)[:, None] * normal
        xi = np.rint(mirrored[:, 0]).astype(int)
        yi = np.rint(mirrored[:, 1]).astype(int)
        inside = (xi >= 0) & (xi < width) & (yi >= 0) & (yi < height)
        return float(mask[yi[inside], xi[inside]].sum()) / len(sample)

    theta, offset = math.radians(-90), 0.0
    best_value = score(theta, offset)
    for deg in range(-87, 90, 3):
        value = score(math.radians(deg), 0.0)
        if value > best_value:
            best_value, theta = value, math.radians(deg)
    for reach_deg, steps in ((4.0, 7), (1.0, 9), (0.25, 9)):
        reach = math.radians(reach_deg)
        for dtheta in np.linspace(-reach, reach, steps):
            for doffset in np.linspace(-0.06 * span, 0.06 * span, steps):
                value = score(theta + dtheta, offset + doffset)
                if value > best_value:
                    best_value, theta, offset = value, theta + dtheta, offset + doffset
    axis = np.array([math.cos(theta), math.sin(theta)])
    normal = np.array([-math.sin(theta), math.cos(theta)])
    return axis, centre + normal * offset, best_value


def _profile(mask, axis, origin):
    """沿对称轴逐行取样：返回 (行坐标, 采样网格, 覆盖, 半宽)。行 0 在 origin，沿 axis 为正。"""
    half = int(math.hypot(*mask.shape)) // 2 + 2
    rows = np.arange(-half, half + 1, dtype=float)
    normal = np.array([-axis[1], axis[0]])
    xs = origin[0] + rows[:, None] * axis[0] + rows[None, :] * normal[0]
    ys = origin[1] + rows[:, None] * axis[1] + rows[None, :] * normal[1]
    xi = np.rint(xs).astype(int)
    yi = np.rint(ys).astype(int)
    inside = (xi >= 0) & (xi < mask.shape[1]) & (yi >= 0) & (yi < mask.shape[0])
    values = np.zeros(xs.shape, bool)
    values[inside] = mask[yi[inside], xi[inside]]
    mid = half
    cover = values[:, mid]
    left = np.logical_and.accumulate(values[:, :mid + 1][:, ::-1], axis=1).sum(1)
    right = np.logical_and.accumulate(values[:, mid:], axis=1).sum(1)
    width = np.where(cover, (left + right - 1) / 2.0, 0.0)
    return rows, values, cover, width


# ---------------------------------------------------------------- 中心线
def _dijkstra(graph, start):
    dist = np.full(len(graph), np.inf)
    prev = np.full(len(graph), -1, dtype=int)
    dist[start] = 0.0
    heap = [(0.0, start)]
    while heap:
        d, node = heapq.heappop(heap)
        if d > dist[node] + 1e-12:
            continue
        for other, weight in graph[node]:
            nd = d + weight
            if nd < dist[other] - 1e-12:
                dist[other] = nd
                prev[other] = node
                heapq.heappush(heap, (nd, other))
    return dist, prev


def centreline(points, body_points, cell):
    """一簇像素 → 一条中心线：最靠近躯干的节点出发，走到最远的节点。

    返回 (路径, 长度, 平均半宽)。小分叉（绒毛、锯齿）走不到最远，自然被忽略。
    """
    if len(points) < 6 or cell <= 0:
        return None
    keys = np.floor((points - points.min(0)) / cell).astype(np.int64)
    unique, inverse = np.unique(keys, axis=0, return_inverse=True)
    if len(unique) < 4:
        return None
    nodes = np.zeros((len(unique), 2))
    np.add.at(nodes, inverse, points)
    nodes /= np.bincount(inverse, minlength=len(unique))[:, None]

    to_body = np.linalg.norm(nodes[:, None, :] - body_points[None, :, :], axis=2).min(1)
    start = int(np.argmin(to_body))
    matrix = np.linalg.norm(nodes[:, None, :] - nodes[None, :, :], axis=2)
    k = min(8, len(nodes) - 1)
    graph = [[] for _ in range(len(nodes))]
    for i in range(len(nodes)):
        for j in np.argsort(matrix[i])[1:k + 1]:
            weight = float(matrix[i, j])
            graph[i].append((int(j), weight))
            graph[int(j)].append((i, weight))
    dist, prev = _dijkstra(graph, start)
    finite = np.isfinite(dist)
    if not finite.any():
        return None
    tip = int(np.argmax(np.where(finite, dist, -1.0)))
    path, node = [], tip
    while node != -1:
        path.append(node)
        node = int(prev[node])
    path = nodes[path[::-1]]
    if len(path) < 2:
        return None
    length = float(np.sum(np.linalg.norm(np.diff(path, axis=0), axis=1)))
    if length <= 1e-9:
        return None
    probe = points[:: max(1, len(points) // 4000)]
    radius = float(np.mean(np.min(np.linalg.norm(probe[:, None, :] - path[None, :, :], axis=2), axis=1)))
    return path, length, radius


def resample(path, count):
    seg = np.linalg.norm(np.diff(path, axis=0), axis=1)
    cum = np.r_[0, np.cumsum(seg)]
    if cum[-1] <= 1e-12:
        return [path[0]] * count
    out = []
    for mark in np.linspace(0, cum[-1], count):
        i = int(np.clip(np.searchsorted(cum, mark) - 1, 0, len(seg) - 1))
        t = (mark - cum[i]) / (seg[i] or 1e-12)
        out.append(path[i] + (path[i + 1] - path[i]) * t)
    return out


def _at(path, fraction):
    """中心线上按弧长的某一点（0 = 靠躯干一端，1 = 末端）。"""
    seg = np.linalg.norm(np.diff(path, axis=0), axis=1)
    cum = np.r_[0, np.cumsum(seg)]
    mark = float(np.clip(fraction, 0, 1)) * cum[-1]
    i = int(np.clip(np.searchsorted(cum, mark) - 1, 0, len(seg) - 1))
    t = (mark - cum[i]) / (seg[i] or 1e-12)
    return path[i] + (path[i + 1] - path[i]) * t


def _orient(path, body_points):
    """让路径从靠近躯干的一端开始。"""
    head_d = float(np.min(np.linalg.norm(body_points - path[0], axis=1)))
    tail_d = float(np.min(np.linalg.norm(body_points - path[-1], axis=1)))
    return path if head_d <= tail_d else path[::-1]


def _merge_chains(clusters, span, tolerance=0.05):
    """被遮挡切断的同一根附肢会分成两段：端点相接且方向连贯时并成一条。"""
    chains = [dict(c) for c in clusters]
    merged = True
    while merged and len(chains) > 1:
        merged = False
        for i in range(len(chains)):
            for j in range(i + 1, len(chains)):
                a, b = chains[i], chains[j]
                best = None
                for pa, ia in ((a["path"][0], 0), (a["path"][-1], 1)):
                    for pb, ib in ((b["path"][0], 0), (b["path"][-1], 1)):
                        gap = float(np.linalg.norm(pa - pb))
                        if best is None or gap < best[0]:
                            best = (gap, ia, ib)
                gap, ia, ib = best
                if gap > tolerance * span:
                    continue
                head = a["path"] if ia == 1 else a["path"][::-1]
                tail = b["path"] if ib == 0 else b["path"][::-1]
                da = head[-1] - head[max(0, len(head) - 3)]
                db = tail[min(len(tail) - 1, 2)] - tail[0]
                norm = np.linalg.norm(da) * np.linalg.norm(db)
                if norm > 0 and float(da @ db) / norm < 0.35:
                    continue
                chains[i] = {"path": np.vstack([head, tail[1:]]),
                             "length": a["length"] + b["length"],
                             "radius": (a["radius"] * a["length"] + b["radius"] * b["length"]) /
                                       max(a["length"] + b["length"], 1e-9),
                             "area": a.get("area", 0) + b.get("area", 0)}
                chains.pop(j)
                merged = True
                break
            if merged:
                break
    return chains


# ---------------------------------------------------------------- 分析
def _analyse_ground(mask, emit=None):
    """无翅：开运算分出躯干，其余连通块各求中心线。"""
    ys, xs = np.nonzero(mask)
    span = float(max(xs.max() - xs.min(), ys.max() - ys.min())) / 2 or 1.0
    r_body = _inscribed(mask)
    body = None
    for ratio in (0.30, 0.22, 0.38, 0.16, 0.46):
        radius = int(round(float(np.clip(ratio * r_body, 3, 80))))
        opened = _opening(mask, radius)
        # 躯干占比上限放宽到 0.95：腿短粗或紧贴身体的甲虫（鞘翅类俯视常见）
        # 腿占剪影不足 25%，按旧上限（0.75）会被误判成「粘连成一片」而整图失败。
        # 放宽后躯干会带一点腿根，附肢提取仍能拿到外段。
        if 0.06 * mask.sum() <= opened.sum() <= 0.95 * mask.sum():
            body, r_open = opened, radius
            break
    if body is None:
        raise RuntimeError("Cannot separate the trunk after opening: the silhouette may be fused")
    cover = float(body.sum() / mask.sum())
    if emit:
        emit(f"Silhouette {mask.shape[1]}×{mask.shape[0]} · inscribed radius {r_body}px · opening radius {r_open}px · "
             f"trunk covers {cover:.0%}")

    bys, bxs = np.nonzero(body)
    pts = np.c_[bxs, bys].astype(float)
    centre = pts.mean(0)
    _, _, vt = np.linalg.svd(pts - centre, full_matrices=False)
    local = (pts - centre) @ vt.T
    lo, hi = float(local[:, 0].min()), float(local[:, 0].max())

    body_sub = pts[:: max(1, len(pts) // 3000)]
    labels, count = label_mask(mask & ~_dilate2(body, 1))
    clusters = []
    for index in range(count):
        selected = labels == index
        area = int(selected.sum())
        if area < 10:
            continue
        cys, cxs = np.nonzero(selected)
        points = np.c_[cxs, cys].astype(float)
        cell = float(np.clip(np.sqrt(area / 250.0), 2.0, 8.0))
        result = centreline(points, body_sub, cell)
        if result is None:
            continue
        path, length, radius = result
        clusters.append({"path": _smooth(path), "length": length, "radius": radius, "area": area})
    clusters = _merge_chains(clusters, span)
    kept = []
    for cluster in clusters:
        path = _orient(cluster["path"], body_sub)
        if cluster["length"] < 0.08 * span or np.linalg.norm(path[-1] - path[0]) < 0.05 * span:
            continue
        local_path = (path - centre) @ vt.T
        kept.append({**cluster, "path": path, "attach": local_path[0],
                     "side": float(np.sign(local_path[:, 1].mean()) or 1.0)})
    kept.sort(key=lambda c: -c["length"])
    for index, cluster in enumerate(kept):
        cluster["id"] = index
    if emit:
        emit(f"{len(kept)} appendages (length ≥ 8% of body size)")
    return {"kind": "ground", "mask": mask, "body": body, "centre": centre, "axes": vt, "lo": lo, "hi": hi,
            "span": span, "clusters": kept, "cover": cover, "r_open": r_open}


def _analyse_winged(mask, emit=None):
    """有翅：找对称轴，沿轴量出身体的两端和半宽。"""
    ys, xs = np.nonzero(mask)
    span = float(max(xs.max() - xs.min(), ys.max() - ys.min())) / 2 or 1.0
    axis, origin, score = _symmetry(mask, span)
    rows, values, cover, width = _profile(mask, axis, origin)
    if cover.sum() < 8:
        raise RuntimeError("No body found along the symmetry axis")

    # 身体主段 = 最长的一段连续覆盖（沿轴穿过身体的那段）
    cover_runs = _runs(cover)
    run_start, run_end = max(cover_runs, key=lambda run: run[1] - run[0])
    run = np.arange(run_start, run_end + 1)
    max_width = float(width[run].max())

    # 身体半宽：身体只会在头/尾「露出段」探出翅外（翅盖住身体时剖面里只剩几个窄行）。
    # 从覆盖段两端向内走，走到宽度超过 0.35×最大宽度（进入翅膀区）为止，这一小段
    # 的中位数就是该端露出的身体半宽；两端取较小者——翅缘行永远比身体宽。
    limit = 0.35 * max_width

    def end_median(from_start):
        order = run if from_start else run[::-1]
        seg = []
        for i in order:
            if width[i] > limit:
                break
            seg.append(width[i])
        return float(np.median(seg)) if seg else None

    candidates = [v for v in (end_median(True), end_median(False)) if v is not None]
    small = min(candidates) if candidates else float(np.median(width[run]))
    small = float(np.clip(small, 0.02 * span, 0.35 * span))

    s_a, s_b = run_start, run_end
    length = float(s_b - s_a)

    # 头默认取更靠上的一端；主轴方向可能是反的，据此把「从头到尾」换算成 frac。
    a_point = origin + axis * rows[s_a]
    b_point = origin + axis * rows[s_b]
    head_at_s_a = _direction(a_point - b_point) == "top"

    def band(lo_frac, hi_frac):
        if head_at_s_a:
            centre_frac = (lo_frac + hi_frac) / 2
        else:
            centre_frac = 1 - (lo_frac + hi_frac) / 2
        return {"rx": small, "centre_row": rows[s_a + int(round(centre_frac * length))]}

    thorax = band(0.06, 0.32)
    abdomen = band(0.32, 0.98)
    if emit:
        emit(f"Symmetry score {score:.2f} · body {length:.0f} rows · half width {small:.1f}px (widest wing {max_width:.1f}px)")

    normal = np.array([-axis[1], axis[0]])
    return {"kind": "winged", "mask": mask, "axis": axis, "origin": origin, "normal": normal,
            "s_a": s_a, "s_b": s_b, "small": small, "rows": rows, "score": score,
            "span": span, "thorax": thorax, "abdomen": abdomen, "clusters": []}


def _guess_kind(mask):
    """没有识别结果时，按「躯干占剪影比例」猜：有翅的翅会大片连成一体，占比高。"""
    try:
        probe = _analyse_ground(mask)
    except RuntimeError:
        return "winged"
    # 有翅的翅与身体大片相连，开运算后躯干占比很高；无翅（鞘翅等）足占比更大。
    # 这只是识别结果缺失时的兜底，正常流程 kind 来自识别（物种→目）。
    return "winged" if probe["cover"] > 0.72 else "ground"


# ---------------------------------------------------------------- 方向与选择
def _direction(vector):
    """图像坐标（y 向下）里的方位名。"""
    if vector[1] < -abs(vector[0]):
        return "top"
    if vector[1] > abs(vector[0]):
        return "bottom"
    return "left" if vector[0] < 0 else "right"


def _end_point(ctx, at_lo):
    return ctx["centre"] + ctx["axes"][0] * (ctx["lo"] if at_lo else ctx["hi"])


def _set_head(ctx, name):
    wanted = np.array(DIRECTIONS.get(name, (0.0, 0.0)), float)
    to_lo = _end_point(ctx, True) - ctx["centre"]
    to_hi = _end_point(ctx, False) - ctx["centre"]
    if _direction(to_lo) == name:
        ctx["head_at_lo"] = True
    elif _direction(to_hi) == name:
        ctx["head_at_lo"] = False
    else:
        ctx["head_at_lo"] = float(to_lo @ wanted) >= float(to_hi @ wanted)


def _end_progress(ctx, cluster):
    lo, hi = ctx["lo"], ctx["hi"]
    span = hi - lo or 1.0
    if ctx.get("head_at_lo", True):
        return float(np.clip((cluster["attach"][0] - lo) / span, 0, 1))
    return float(np.clip((hi - cluster["attach"][0]) / span, 0, 1))


def _head_default_winged(ctx):
    a_point = ctx["origin"] + ctx["axis"] * ctx["rows"][ctx["s_a"]]
    b_point = ctx["origin"] + ctx["axis"] * ctx["rows"][ctx["s_b"]]
    mid = (a_point + b_point) / 2
    if _direction(a_point - mid) == "top" or _direction(b_point - mid) == "top":
        return "top"
    return _direction(a_point - mid)


def _heuristic_ground(ctx):
    """几何规则：触角 = 着生在同端两侧的两条最长附肢（触角几乎总是最长）。

    找那两条最长的、分居身体两侧的附肢；若它们都着生在某一端的 18% 以内，
    且明显长于其余附肢，就认定是触角、那一端是头。否则头端取附肢更密集的一端。
    """
    clusters = ctx["clusters"]
    lo, hi = ctx["lo"], ctx["hi"]
    body_len = hi - lo or 1.0
    antennae = []
    head_name = None
    if len(clusters) >= 2:
        ordered = sorted(clusters, key=lambda c: -c["length"])
        a, b = ordered[0], ordered[1]
        third = ordered[2]["length"] if len(clusters) > 2 else 0.0
        if a["side"] != b["side"] and min(a["length"], b["length"]) >= 1.3 * third:
            for at_lo in (True, False):
                probe = {"lo": lo, "hi": hi, "head_at_lo": at_lo}
                if _end_progress(probe, a) < 0.18 and _end_progress(probe, b) < 0.18:
                    antennae = [[a["id"]], [b["id"]]]
                    head_name = _direction(_end_point(ctx, at_lo) - ctx["centre"])
                    break
    if head_name is None:
        count_lo = sum(1 for c in clusters if _end_progress({"lo": lo, "hi": hi, "head_at_lo": True}, c) < 0.35)
        count_hi = sum(1 for c in clusters if _end_progress({"lo": lo, "hi": hi, "head_at_lo": False}, c) < 0.35)
        at_lo = count_lo >= count_hi
        head_name = _direction(_end_point(ctx, at_lo) - ctx["centre"])
    antenna_ids = {idx for group in antennae for idx in group}
    # 触角/大颚宁可多排除（情愿不动，不要乱动）：着生在头端的附肢、以及明显长于
    # 腿的头端附肢（锹甲大颚、完整触角），一律不进 legs——宁可这条腿不动，
    # 也不要让触角/大颚跟着步态乱摆。
    if clusters:
        head_at_lo = _direction(_end_point(ctx, True) - ctx["centre"]) == head_name
        probe = {"lo": lo, "hi": hi, "head_at_lo": head_at_lo}
        lengths = sorted(c["length"] for c in clusters)
        median_leg = lengths[len(lengths) // 2]
        for c in clusters:
            progress = _end_progress(probe, c)
            if progress < 0.10 or (progress < 0.25 and c["length"] >= 1.2 * median_leg):
                antenna_ids.add(c["id"])
    legs = [[c["id"]] for c in clusters if c["id"] not in antenna_ids]
    return {"head_end": head_name, "antennae": antennae, "legs": legs, "source": "heuristic"}


# ---------------------------------------------------------------- 组装 layout
def _ellipse_band(local_pts, lo, hi, head_at_lo, frac_lo, frac_hi):
    """躯干带：按身体轴进度切成一段，返回 [cx, cy, rx, ry]（身体轴局部坐标）。"""
    span = hi - lo or 1.0
    progress = (local_pts[:, 0] - lo) / span if head_at_lo else (hi - local_pts[:, 0]) / span
    select = (progress >= frac_lo) & (progress <= frac_hi)
    if select.sum() < 20:
        return None
    band = local_pts[select]
    centre = band.mean(0)
    rx = float(np.max(np.abs(band[:, 1]))) or 2.0
    ry = float(span * (frac_hi - frac_lo)) / 2
    return [centre[0], centre[1], rx, ry]


def _knee(path):
    """knee = 离 hip-foot 连线最远的弯折点；几乎笔直就取中点。"""
    pts = np.array(resample(path, 64))
    start, end = pts[0], pts[-1]
    axis = end - start
    length = float(np.linalg.norm(axis))
    if length < 1e-6:
        return pts[len(pts) // 2]
    normal = np.array([-axis[1], axis[0]]) / length
    deviations = (pts - start) @ normal
    window = np.abs(deviations)
    window[:8] = 0
    window[-8:] = 0
    index = int(np.argmax(window))
    if abs(deviations[index]) < 0.05 * length:
        return pts[len(pts) // 2]
    return pts[index]


def _normalise(point, size):
    return [round(float(point[0]) / size[0], 4), round(float(point[1]) / size[1], 4)]


def _normalise_ellipse(band, size):
    if band is None:
        return None
    return [round(float(band[0]) / size[0], 4), round(float(band[1]) / size[1], 4),
            round(float(band[2]) / size[0], 4), round(float(band[3]) / size[1], 4)]


def _build_ground_layout(ctx, choice, size):
    _set_head(ctx, choice["head_end"])
    by_id = {c["id"]: c for c in ctx["clusters"]}

    body_pts = np.c_[np.nonzero(ctx["body"])[1], np.nonzero(ctx["body"])[0]].astype(float)
    local_pts = (body_pts - ctx["centre"]) @ ctx["axes"].T
    progress = (local_pts[:, 0] - ctx["lo"]) / (ctx["hi"] - ctx["lo"]) if ctx["head_at_lo"] \
        else (ctx["hi"] - local_pts[:, 0]) / (ctx["hi"] - ctx["lo"])
    head_sel = progress <= 0.04
    tail_sel = progress >= 0.96
    head_img = ctx["centre"] + (local_pts[head_sel].mean(0) @ ctx["axes"]) if head_sel.any() else \
        _end_point(ctx, ctx["head_at_lo"])
    tail_img = ctx["centre"] + (local_pts[tail_sel].mean(0) @ ctx["axes"]) if tail_sel.any() else \
        _end_point(ctx, not ctx["head_at_lo"])

    def ellipse_img(band):
        if band is None:
            return None
        centre_img = ctx["centre"] + (np.array([band[0], band[1]]) @ ctx["axes"])
        return [centre_img[0], centre_img[1], band[2], band[3]]

    thorax = _ellipse_band(local_pts, ctx["lo"], ctx["hi"], ctx["head_at_lo"], 0.06, 0.34)
    abdomen = _ellipse_band(local_pts, ctx["lo"], ctx["hi"], ctx["head_at_lo"], 0.34, 0.96)

    head_vec = _end_point(ctx, ctx["head_at_lo"]) - ctx["centre"]
    axis_to_head = head_vec / (float(np.linalg.norm(head_vec)) or 1.0)
    left_dir = np.array([axis_to_head[1], -axis_to_head[0]])

    raw_legs = []
    for group in choice["legs"]:
        if not group or group[0] not in by_id:
            continue
        path = by_id[group[0]]["path"]
        for extra_id in group[1:]:
            extra = by_id[extra_id]["path"]
            if np.linalg.norm(extra[0] - path[-1]) <= np.linalg.norm(extra[-1] - path[-1]):
                path = np.vstack([path, extra])
            else:
                path = np.vstack([path, extra[::-1]])
        lateral_left = float(np.mean((path - ctx["centre"]) @ left_dir))
        side = "left" if lateral_left > 0 else "right"
        raw_legs.append({"side": side, "progress": _end_progress(ctx, by_id[group[0]]),
                         "confidence": 0.9 if len(group) == 1 else 0.75,
                         "hip": _normalise(path[0], size),
                         "knee": _normalise(_knee(path), size),
                         "foot": _normalise(_at(path, 0.97), size)})
    raw_legs.sort(key=lambda lg: (0 if lg["side"] == "left" else 1, lg["progress"]))
    counter = {}
    legs = []
    for leg in raw_legs:
        counter[leg["side"]] = counter.get(leg["side"], 0) + 1
        if counter[leg["side"]] > 3:
            continue
        leg["index"] = counter[leg["side"]]
        leg.pop("progress", None)
        legs.append(leg)
    return {"kind": "ground", "confidence": 0.9, "head": _normalise(head_img, size),
            "tail": _normalise(tail_img, size), "wing_roots": None,
            "thorax": _normalise_ellipse(ellipse_img(thorax), size),
            "abdomen": _normalise_ellipse(ellipse_img(abdomen), size), "legs": legs}


def _build_winged_layout(ctx, choice, size):
    head_name = choice["head_end"]
    a_point = ctx["origin"] + ctx["axis"] * ctx["rows"][ctx["s_a"]]
    b_point = ctx["origin"] + ctx["axis"] * ctx["rows"][ctx["s_b"]]
    mid = (a_point + b_point) / 2
    a_name = _direction(a_point - mid)
    b_name = _direction(b_point - mid)
    head_is_a = head_name == a_name or (head_name not in (a_name, b_name) and head_name != b_name)
    head = a_point if head_is_a else b_point
    tail = b_point if head_is_a else a_point

    thorax_c = ctx["origin"] + ctx["axis"] * ctx["thorax"]["centre_row"]
    abdomen_c = ctx["origin"] + ctx["axis"] * ctx["abdomen"]["centre_row"]
    rx_t = max(3.0, float(ctx["thorax"]["rx"]))
    rx_a = max(3.0, float(ctx["abdomen"]["rx"]))
    span_rows = max(1.0, float(ctx["rows"][ctx["s_b"]] - ctx["rows"][ctx["s_a"]]))
    ry_t = max(2.0, span_rows * 0.13)
    ry_a = max(2.0, span_rows * 0.33)
    roots = [thorax_c - ctx["normal"] * rx_t, thorax_c + ctx["normal"] * rx_t]
    roots.sort(key=lambda p: p[0])
    return {"kind": "winged", "confidence": 0.9,
            "head": _normalise(head, size), "tail": _normalise(tail, size),
            "wing_roots": [_normalise(roots[0], size), _normalise(roots[1], size)],
            "thorax": _normalise_ellipse([thorax_c[0], thorax_c[1], rx_t, ry_t], size),
            "abdomen": _normalise_ellipse([abdomen_c[0], abdomen_c[1], rx_a, ry_a], size),
            "legs": []}


# ---------------------------------------------------------------- 预览图
def _draw_image(ctx, resolved=None, out_path=None):
    from PIL import Image, ImageDraw, ImageFont

    mask = ctx["mask"]
    height, width = mask.shape
    scale = max(1, round(1024 / max(width, height)))
    canvas = Image.new("RGB", (width * scale, height * scale), (22, 26, 30))
    body_layer = Image.fromarray((mask * 190).astype(np.uint8), "L").resize(
        (width * scale, height * scale), Image.NEAREST)
    rgb = Image.new("RGB", (width * scale, height * scale), (196, 224, 208))
    canvas.paste(rgb, (0, 0), body_layer)
    draw = ImageDraw.Draw(canvas)
    font = ImageFont.load_default(16)

    if ctx.get("body") is not None:
        edge = ctx["body"] & ~_erode2(ctx["body"], 1)
        for y, x in zip(*np.nonzero(edge)):
            draw.point((int(x * scale), int(y * scale)), fill=(120, 150, 130))
    if ctx["kind"] == "winged":
        axis, origin = ctx["axis"], ctx["origin"]
        half = int(0.6 * max(width, height))
        p0, p1 = origin - axis * half, origin + axis * half
        draw.line([p0[0] * scale, p0[1] * scale, p1[0] * scale, p1[1] * scale], fill=(255, 255, 255), width=1)
        for label, row in (("A", ctx["s_a"]), ("B", ctx["s_b"])):
            point = origin + axis * ctx["rows"][row]
            draw.text((point[0] * scale + 6, point[1] * scale - 8), label, fill=(255, 255, 255), font=font)
    for cluster in ctx.get("clusters", []):
        colour = PALETTE[cluster["id"] % len(PALETTE)]
        path = (cluster["path"] * scale).astype(int)
        draw.line([(int(x), int(y)) for x, y in path], fill=colour, width=2)
        mid = path[len(path) // 2]
        draw.ellipse([mid[0] - 9, mid[1] - 9, mid[0] + 9, mid[1] + 9], fill=colour, outline=(255, 255, 255))
        draw.text((mid[0] - 4, mid[1] - 7), str(cluster["id"]), fill=(0, 0, 0), font=font)
    if resolved:
        _draw_resolved(draw, resolved, (width, height), scale, font)
    if out_path:
        Path(out_path).parent.mkdir(parents=True, exist_ok=True)
        canvas.save(out_path)
    return canvas


def _draw_resolved(draw, layout, size, scale, font):
    cols = {"left": (120, 190, 255), "right": (255, 150, 120)}
    for leg in layout.get("legs", []):
        colour = cols.get(leg["side"], (255, 255, 255))
        pts = [leg["hip"], leg["knee"], leg["foot"]]
        px = [(p[0] * size[0] * scale, p[1] * size[1] * scale) for p in pts]
        draw.line(px, fill=colour, width=2)
        draw.text((px[0][0] + 3, px[0][1] - 10), f"{leg['side'][0].upper()}{leg['index']}", fill=colour, font=font)
        for p in px:
            draw.ellipse([p[0] - 3, p[1] - 3, p[0] + 3, p[1] + 3], fill=colour)
    head, tail = layout.get("head"), layout.get("tail")
    if head:
        draw.ellipse([head[0] * size[0] * scale - 4, head[1] * size[1] * scale - 4,
                      head[0] * size[0] * scale + 4, head[1] * size[1] * scale + 4], fill=(90, 255, 120))
    if tail:
        draw.ellipse([tail[0] * size[0] * scale - 4, tail[1] * size[1] * scale - 4,
                      tail[0] * size[0] * scale + 4, tail[1] * size[1] * scale + 4], fill=(255, 120, 255))


# ---------------------------------------------------------------- 主入口
def analyse(image, kind="", emit=None, max_side=512):
    emit = emit or (lambda *a: None)
    mask, size = load_mask(image, max_side)
    mask = _drop_specks(_fill_holes(mask), gap=max(4, round(0.015 * max(size))))
    if not mask.any():
        raise RuntimeError("The cutout is empty")
    if not kind:
        kind = _guess_kind(mask)
    if kind == "winged":
        ctx = _analyse_winged(mask, emit)
    else:
        ctx = _analyse_ground(mask, emit)
    ctx["size"] = size
    ctx["kind"] = kind
    return ctx


def heuristic(ctx):
    if ctx["kind"] == "winged":
        return {"head_end": _head_default_winged(ctx), "antennae": [], "legs": [], "source": "heuristic"}
    return _heuristic_ground(ctx)


def build_layout(image, kind="", emit=None, debug_dir=None, max_side=512):
    """几何 → 规则选链 → 组装 display_layout。纯本地，不调任何模型。"""
    emit = emit or (lambda *a: None)
    ctx = analyse(image, kind, emit, max_side)
    choice = heuristic(ctx)
    layout = _build_ground_layout(ctx, choice, ctx["size"]) if ctx["kind"] == "ground" \
        else _build_winged_layout(ctx, choice, ctx["size"])
    layout["source"] = "geometry"
    if debug_dir:
        Path(debug_dir).mkdir(parents=True, exist_ok=True)
        _draw_image(ctx, None, str(Path(debug_dir) / "clusters.png"))
        _draw_image(ctx, layout, str(Path(debug_dir) / "resolved.png"))
    return layout


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--image", required=True, help="transparent cutout PNG")
    cli.add_argument("--out", required=True, help="output layout JSON")
    cli.add_argument("--kind", choices=("winged", "ground"), default="")
    cli.add_argument("--debug-dir", help="write clusters.png / resolved.png")
    args = cli.parse_args()
    layout = build_layout(args.image, kind=args.kind, emit=print, debug_dir=args.debug_dir)
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(json.dumps(layout, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(layout, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
