#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""按模型自身几何自动定位昆虫 FK 关节，产出 rig_config.json。

流程（全部基于本次生成模型的几何，不复用历史标本坐标）：
  1. 按三角形面积加权采样，得到稠密表面点云；
  2. 体素化后做形态学开运算：细长的足与触角被腐蚀掉，只剩躯干；
  3. 躯干以外按 26 邻域连通聚类，每簇求中心线并重采样成关节链；
  4. 按长度/粗细/着生位置分出 6 条足链与 2 条触角链；头端由成对最细附肢判定；
  5. 躯干沿主轴切头/胸/腹三段，投影成凸包多边形作为 body_regions。

关节数量、父子顺序、末端 terminal、链长度均满足 rig_model.py 的校验要求。
"""
import argparse
import heapq
import json
import sys
from pathlib import Path

import numpy as np

PROJECTIONS = {"XY": (0, 1, 2), "XZ": (0, 2, 1), "ZY": (2, 1, 0)}


# ---------------------------------------------------------------- 读取几何
def _glb_tools():
    scripts = Path(__file__).resolve().parent.parent / "insect-multiview-rig" / "scripts"
    if str(scripts) not in sys.path:
        sys.path.insert(0, str(scripts))
    import glb_tools  # noqa: PLC0415

    return glb_tools


def sample_points(pieces, doc, binary, target=400_000, seed=11):
    """面积加权均匀采样，同时插值出法线：细足面积小也按面积比例拿到足够点数。"""
    rng = np.random.default_rng(seed)
    blocks = []
    for piece in pieces:
        tri = piece["indices"].reshape(-1, 3)
        pos = piece["positions"]
        area = 0.5 * np.linalg.norm(
            np.cross(pos[tri[:, 1]] - pos[tri[:, 0]], pos[tri[:, 2]] - pos[tri[:, 0]]), axis=1)
        keep = np.isfinite(area) & (area > 1e-16)
        tri, area = tri[keep], area[keep]
        if not len(tri):
            continue
        attrs = piece["primitive"]["attributes"]
        if "NORMAL" in attrs:
            normals = _glb_tools().accessor(doc, binary, attrs["NORMAL"]) \
                @ np.linalg.inv(piece["matrix"][:3, :3])
        else:
            normals = np.cross(pos[tri[:, 1]] - pos[tri[:, 0]], pos[tri[:, 2]] - pos[tri[:, 0]])
        normals /= np.maximum(np.linalg.norm(normals, axis=1, keepdims=True), 1e-12)
        blocks.append((tri, area, pos, normals))
    total = sum(float(b[1].sum()) for b in blocks)
    if total <= 0:
        raise RuntimeError("网格没有有效三角形面积")
    points, arrows = [], []
    for tri, area, pos, normals in blocks:
        count = max(2000, int(target * float(area.sum()) / total))
        picked = rng.choice(len(tri), size=count, p=area / area.sum())
        r = rng.random((count, 2))
        root = np.sqrt(r[:, 0])
        bary = np.c_[1 - root, root * (1 - r[:, 1]), root * r[:, 1]]
        ids = tri[picked]
        points.append(np.einsum("ni,nij->nj", bary, pos[ids]))
        arrows.append(np.einsum("ni,nij->nj", bary, normals[ids]))
    points = np.vstack(points)
    arrows = np.vstack(arrows)
    arrows /= np.maximum(np.linalg.norm(arrows, axis=1, keepdims=True), 1e-12)
    return points, arrows


# ---------------------------------------------------------------- 剪影分割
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


def _fill_holes(shell, iterations=600):
    """从网格四边向内漫水，填不到的区域就是剪影内部。"""
    outside = np.zeros_like(shell)
    outside[0, :] = ~shell[0, :]
    outside[-1, :] = ~shell[-1, :]
    outside[:, 0] = ~shell[:, 0]
    outside[:, -1] = ~shell[:, -1]
    for _ in range(iterations):
        grown = outside.copy()
        for axis in (0, 1):
            for sign in (1, -1):
                grown |= _shift2(outside, axis, sign)
        grown &= ~shell
        if np.array_equal(grown, outside):
            break
        outside = grown
    return ~outside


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


def _label2(cells):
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
    roots = np.array([find(i) for i in range(len(cells))])
    _, compact = np.unique(roots, return_inverse=True)
    return compact


def segment_silhouette(points, span, resolution=400, body_ratio=0.02):
    """在最佳正交平面做剪影，靠 2D 内厚区分躯干与附肢。

    表面点都落在剪影边界上，所以先用内厚标出躯干实体，再把躯干外扩几格，
    把躯干轮廓那一圈吃掉，剩下的连通块就是各自的足/触角。
    """
    best = None
    for name, (a, b, _c) in PROJECTIONS.items():
        uv = points[:, [a, b]]
        extent = np.ptp(uv, axis=0)
        area = float(extent[0] * extent[1])
        if best is None or area > best[0]:
            best = (area, name, (a, b))
    name, (a, b) = best[1], best[2]

    uv = points[:, [a, b]]
    lo = uv.min(0)
    cell = float(np.max(np.ptp(uv, axis=0))) / resolution or 1.0
    idx = np.clip(np.floor((uv - lo) / cell).astype(int), 0, resolution - 1)
    occupied = np.zeros((resolution, resolution), dtype=bool)
    occupied[idx[:, 0], idx[:, 1]] = True

    filled = _fill_holes(_dilate2(occupied, 1))

    # 形态学开运算：细于 2r 的足与触角被整条削掉，躯干这种厚实结构保留下来。
    # 这样躯干轮廓上的点仍属于躯干，不会形成一圈把附肢连起来的“环”。
    radius = max(3, int(body_ratio * span / cell))
    core = _erode2(filled, radius)
    if not core.any():
        raise RuntimeError("剪影开运算后躯干消失，模型可能过细")
    body2d = _dilate2(core, radius + 1)
    body_mask = body2d[idx[:, 0], idx[:, 1]]

    app_cells = np.c_[idx[~body_mask][:, 0], idx[~body_mask][:, 1]]
    app_mask = ~body_mask
    labels = None
    if len(app_cells):
        uniq, inverse = np.unique(app_cells, axis=0, return_inverse=True)
        labels = _label2(uniq)
        cell_label = {tuple(int(v) for v in c): int(l) for c, l in zip(uniq, labels)}
        point_labels = np.array([cell_label[tuple(int(v) for v in c)] for c in app_cells])
    else:
        point_labels = np.zeros(0, dtype=int)
    return {"projection": name, "axes": (a, b), "body_mask": body_mask,
            "point_labels": point_labels, "app_points": points[app_mask], "cell": cell,
            "detail": f"{name} 剪影 · {resolution}² · 躯干 {body_mask.mean() * 100:.0f}%"}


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
    """把一簇点压成节点图，从最靠近躯干的一端走到最远端，返回 (路径, 长度, 平均半径)。"""
    keys = np.floor((points - points.min(0)) / cell).astype(np.int64)
    unique, inverse = np.unique(keys, axis=0, return_inverse=True)
    if len(unique) < 4:
        return None
    nodes = np.zeros((len(unique), 3))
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
    direction = path[-1] - path[-2]
    norm = np.linalg.norm(direction)
    if norm > 0:
        path = np.vstack([path, path[-1] + direction / norm * length * 0.04])
    radius = float(np.mean(np.min(np.linalg.norm(points[:, None, :] - path[None, :, :], axis=2), axis=1)))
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


# ---------------------------------------------------------------- 凸包
def convex_hull(points):
    pts = np.unique(np.round(points, 6), axis=0)
    if len(pts) < 3:
        return pts
    pts = pts[np.lexsort((pts[:, 1], pts[:, 0]))]

    def cross(o, a, b):
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])

    def half(seq):
        out = []
        for p in seq:
            while len(out) >= 2 and cross(out[-2], out[-1], p) <= 0:
                out.pop()
            out.append(p)
        return out[:-1]

    hull = half(pts) + half(pts[::-1])
    return np.array(hull)


def shrink(polygon, factor):
    centre = polygon.mean(0)
    return centre + (polygon - centre) * factor


# ---------------------------------------------------------------- 认虫子
def analyze(model, resolution=400, body_ratio=0.025, emit=None):
    """把"认虫子"的几何部分单独抽出来：采样 → 剪影分躯干/附肢 → 聚类成候选链。

    这一步只算不改：躯干在哪、每条附肢簇的中心线有多长多粗，都是硬几何。
    「哪几条簇拼成同一条足、哪一端是头」这类语义判断不在这里做——可以交给
    tools/rig_plan.py 里的视觉模型，也可以走 _select_heuristic 的老规则。
    """
    tools = _glb_tools()
    doc, binary = tools.load_glb(Path(model))
    pieces = tools.geometry(doc, binary)
    points, _normals = sample_points(pieces, doc, binary)

    span = float(np.max(np.ptp(points, axis=0))) or 1.0
    segments = segment_silhouette(points, span, resolution=resolution, body_ratio=body_ratio)
    body_mask = segments["body_mask"]
    point_labels = segments["point_labels"]
    app_points = segments["app_points"]
    body_points = points[body_mask]
    if len(body_points) < 500:
        raise RuntimeError(f"躯干点过少（{len(body_points)}），剪影分割失败")
    if len(body_points) > 0.9 * len(points):
        raise RuntimeError("躯干几乎覆盖全部表面，未能分离附肢（模型可能粘连）")
    if emit:
        emit(f"躯干 {len(body_points):,} 点 · 附肢 {int((~body_mask).sum()):,} 点 · {segments['detail']}")

    centre = body_points.mean(0)
    _, _, vt = np.linalg.svd(body_points - centre, full_matrices=False)
    axes = vt
    local = (body_points - centre) @ axes.T
    body_lo, body_hi = local.min(0), local.max(0)

    body_sub = body_points[:: max(1, len(body_points) // 4000)]
    clusters = []
    for label in np.unique(point_labels):
        pts = app_points[point_labels == label]
        if len(pts) < 200:
            continue
        result = centreline(pts, body_sub, span / 110)
        if result is None:
            continue
        path, length, radius = result
        clusters.append({"path": path, "length": length, "radius": radius})

    clusters = _merge_chains(clusters, span)
    kept = []
    for cluster in clusters:
        path = _orient(cluster["path"], body_sub)
        if np.linalg.norm(path[-1] - path[0]) < 0.1 * span:
            continue
        local_path = (path - centre) @ axes.T
        kept.append({**cluster, "path": path, "attach": local_path[0],
                     "side": float(np.sign(local_path[:, 1].mean()) or 1.0)})
    # id 按长度降序固定：模型看到的编号与这里一一对应，不接受它自己编号
    kept.sort(key=lambda c: -c["length"])
    for index, cluster in enumerate(kept):
        cluster["id"] = index

    return {"model": str(model), "span": span, "segments": segments, "detail": segments["detail"],
            "points": points, "body_points": body_points, "body_sub": body_sub,
            "body_mask": body_mask, "point_labels": point_labels,
            "centre": centre, "axes": axes, "body_lo": body_lo, "body_hi": body_hi,
            "clusters": kept}


def summarize(ctx):
    """给模型看的候选表：可 JSON 序列化，全部按 span 归一化，不含坐标路径。"""
    span = ctx["span"]
    rows = []
    for cluster in ctx["clusters"]:
        attach = np.asarray(cluster["attach"], float)
        rows.append({
            "id": int(cluster["id"]),
            "length": round(float(cluster["length"]) / span, 3),
            "radius": round(float(cluster["radius"]) / span, 3),
            "side": "L" if cluster["side"] > 0 else "R",
            "attach": [round(float(v), 3) for v in attach],
        })
    return {"span": round(span, 3), "body_points": int(len(ctx["body_points"])),
            "clusters": rows,
            "note": "length/radius/attach 已按 span 归一化；attach 是躯干局部坐标，x 沿体长轴"}


def _join_clusters(ctx, clusters):
    """把模型判为同一条足的几段簇接成一条链：按端点最近的顺序串起来。"""
    items = [(np.asarray(c["path"], float), float(c["length"]), float(c["radius"]),
              float(c.get("side", 1.0))) for c in clusters]
    path, length, radius, side = items.pop(0)
    while items:
        best = None
        for index, (other, olen, _orad, _oside) in enumerate(items):
            for a, b in ((0, 0), (0, -1), (-1, 0), (-1, -1)):
                gap = float(np.linalg.norm(path[b] - other[a]))
                if best is None or gap < best[0]:
                    best = (gap, index, a, b)
        _, index, a, b = best
        other, olen, orad, oside = items.pop(index)
        if b == 0:
            path = path[::-1]
        path = np.vstack([path, other if a == 0 else other[::-1]])
        weight = length + olen
        radius = (radius * length + orad * olen) / max(weight, 1e-9)
        length = weight
        if abs(oside) > 0:
            side = oside if abs(side) < 1e-9 else side
    local = (path - ctx["centre"]) @ ctx["axes"].T
    return {"path": path, "length": length, "radius": radius, "side": side,
            "attach": local[0], "ids": [int(c["id"]) for c in clusters]}


def _select_heuristic(ctx):
    """老规则：按粗细/长度筛，取最长的 6 条当足，最细的一对当触角。"""
    span = ctx["span"]
    clusters = ctx["clusters"]
    limbs = [c for c in clusters if c["radius"] < 0.06 * span and c["length"] > 0.1 * span]
    if len(limbs) < 8:
        detail = "; ".join(f"#{c['id']} {c['length'] / span:.2f}/{c['radius'] / span:.3f}"
                           for c in sorted(limbs, key=lambda c: -c["length"]))
        raise RuntimeError(f"只识别到 {len(limbs)} 条可用附肢（需 6 足 + 2 触角），"
                           f"共检出 {len(clusters)} 簇。候选（长/粗）：{detail}")

    length_axis = float(ctx["body_hi"][0] - ctx["body_lo"][0]) or 1.0
    head_end, antennae = _pick_antennae(limbs, ctx["body_lo"], ctx["body_hi"], length_axis, span)
    locked = {id(c) for c in antennae}
    legs = sorted([c for c in limbs if id(c) not in locked], key=lambda c: -c["length"])[:6]
    if len(legs) < 6:
        raise RuntimeError(f"只找到 {len(legs)} 条足链（需 6 条）；附肢簇共 {len(clusters)} 条")
    return {"head_end": int(np.sign(head_end) or 1), "legs": legs, "antennae": antennae,
            "wings": [], "source": "heuristic"}


def _select_plan(ctx, plan):
    """按模型给的方案选簇。任何一条不合规都抛错，由上游回喂给模型重试。

    与老规则最大的区别：允许只绑 4–5 条足（残肢/粘连舍弃），而不是凑不齐 6 条就判死。
    """
    by_id = {int(c["id"]): c for c in ctx["clusters"]}

    def build_group(item, kind):
        ids = []
        for raw in item.get("clusters") or []:
            try:
                ids.append(int(raw))
            except (TypeError, ValueError):
                raise RuntimeError(f"{kind} 方案里有非整数 cluster id：{raw!r}") from None
        if not ids:
            raise RuntimeError(f"{kind} 方案没有给 cluster id")
        missing = [i for i in ids if i not in by_id]
        if missing:
            raise RuntimeError(f"{kind} 方案引用了不存在的簇 {missing}（候选只有 "
                               f"{min(by_id)}–{max(by_id)}）")
        cluster = _join_clusters(ctx, [by_id[i] for i in ids])
        side = str(item.get("side") or "").strip().upper()[:1]
        if side in ("L", "R"):
            cluster["side"] = 1.0 if side == "L" else -1.0
        return cluster

    legs = [build_group(item, "leg") for item in (plan.get("legs") or [])]
    antennae = [build_group(item, "antenna") for item in (plan.get("antennae") or [])]
    wings = [build_group(item, "wing") for item in (plan.get("wings") or [])]
    if len(legs) < 4:
        raise RuntimeError(f"方案只给了 {len(legs)} 条足链（至少要 4 条）")
    if len(legs) > 8:
        raise RuntimeError(f"方案给了 {len(legs)} 条足链（最多 8 条）")
    if len(antennae) > 4:
        raise RuntimeError(f"方案给了 {len(antennae)} 条触角链（最多 4 条）")
    if len(wings) > 4:
        raise RuntimeError(f"方案给了 {len(wings)} 条翅链（最多 4 条）")

    head = str(plan.get("head_end") or "").strip().lower()
    if head.startswith("+"):
        head_end = 1
    elif head.startswith("-"):
        head_end = -1
    else:
        raise RuntimeError(f"方案的 head_end 不合法：{plan.get('head_end')!r}（只能 +x / -x）")
    return {"head_end": head_end, "legs": legs, "antennae": antennae, "wings": wings,
            "source": "plan"}


# ---------------------------------------------------------------- 主流程
def build_config(model, out_path, emit=print, resolution=400, body_ratio=0.025,
                 region_scale=0.97, plan=None, ctx=None):
    """plan 为空走几何启发式；给了 plan 就按模型选的簇组装（坐标仍取自几何）。"""
    ctx = ctx or analyze(model, resolution=resolution, body_ratio=body_ratio, emit=emit)
    selection = _select_plan(ctx, plan) if plan else _select_heuristic(ctx)
    if emit:
        emit(f"选链来源 {selection['source']} · {len(selection['legs'])} 足 · "
             f"{len(selection['antennae'])} 触角 · head {selection['head_end']:+d}")
    return _assemble(model, out_path, ctx, selection, region_scale=region_scale, emit=emit)


def _assemble(model, out_path, ctx, selection, region_scale=0.97, emit=print):
    tools = _glb_tools()
    span = ctx["span"]
    body_points, centre, axes = ctx["body_points"], ctx["centre"], ctx["axes"]
    body_lo, body_hi = ctx["body_lo"], ctx["body_hi"]
    head_end = selection["head_end"]
    legs, antennae = selection["legs"], selection["antennae"]
    wings = selection.get("wings", [])
    length_axis = float(body_hi[0] - body_lo[0]) or 1.0

    def head_progress(cluster):
        return _head_progress(cluster["attach"], body_lo, body_hi, head_end, length_axis)

    bands = _body_bands(body_points, centre, axes, body_lo, body_hi, head_end)
    root = bands["Root_Thorax"]["centre"]

    joints = [
        {"name": "Root_Thorax", "parent": None, "position": root.tolist(), "terminal": False},
        {"name": "Head", "parent": "Root_Thorax", "position": bands["Head"]["centre"].tolist(), "terminal": False},
        {"name": "Abdomen", "parent": "Root_Thorax", "position": bands["Abdomen"]["centre"].tolist(),
         "terminal": False},
    ]
    chains = []
    # 每条足按侧别 + 由头到腹的顺序编号；左右数量不必对称
    legs.sort(key=lambda c: (c["side"], head_progress(c)))
    counter = {}
    for cluster in legs:
        side = "L" if cluster["side"] > 0 else "R"
        counter[side] = counter.get(side, 0) + 1
        _add_chain(chains, joints, cluster, f"leg_{side}{counter[side]}", "Root_Thorax", "leg", side, 5)
    antenna_side = {}
    for cluster in antennae:
        side = "L" if cluster["side"] > 0 else "R"
        antenna_side[side] = antenna_side.get(side, 0) + 1
        _add_chain(chains, joints, cluster, f"antenna_{side}{antenna_side[side]}",
                   "Head", "antenna", side, 8)
    # 翅：沿翅面长轴一条 4 段链（base→01→02→03→tip），挂在胸上；扇动时整片绕 base 转
    wing_side = {}
    for cluster in wings:
        side = "L" if cluster["side"] > 0 else "R"
        wing_side[side] = wing_side.get(side, 0) + 1
        _add_chain(chains, joints, cluster, f"wing_{side}{wing_side[side]}",
                   "Root_Thorax", "wing", side, 4)

    regions = _body_regions(bands, region_scale, span)
    source = "模型方案（rig_plan）" if selection.get("source") == "plan" else "几何启发式"
    config = {
        "schema_version": 1,
        "source_sha256": tools.sha256(Path(model)),
        "reference_views": [],
        # 实际绑上的条数：允许残肢降级，所以不能写死 6/2（rig_model 会核这个数）
        "anatomy": {"leg_chains": len(legs), "antenna_chains": len(antennae),
                    "wing_chains": len(wings)},
        "origin": root.tolist(),
        "scale": 1.0,
        "joints": joints,
        "chains": chains,
        "body_regions": regions,
        "max_unassigned_distance_ratio": 0.16,
        "review_notes": [
            f"链选择来源：{source}。",
            "关节坐标由本次生成模型的体素形态学算出，未复用历史标本坐标。",
            f"头端 {head_end:+d} 沿体长轴；绑上 {len(legs)} 条足链、{len(antennae)} 条触角链、{len(wings)} 条翅链。",
            "单图未见结构为模型推测；绑定为静置姿态 FK，无 IK；动画关键帧由 animate 阶段烘焙。",
        ],
    }
    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    Path(out_path).write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"joint_count": len(joints), "legs": len(legs), "antennae": len(antennae),
            "wings": len(wings), "clusters": len(ctx["clusters"]),
            "source": selection.get("source"), "path": str(out_path)}


def _merge_chains(clusters, span, tolerance=0.05):
    """被躯干遮挡切断的同一根足会分成两簇：端点相接且方向一致时并成一条链。"""
    chains = [dict(c) for c in clusters if c["length"] > 0.03 * span]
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
                if np.linalg.norm(head[-1] - tail[0]) > 0.02 * span:
                    continue
                # 方向要连贯：两条触角在头端相接会形成 V 形，不能并成一条
                da, db = head[-1] - head[max(0, len(head) - 3)], tail[min(len(tail) - 1, 2)] - tail[0]
                norm = np.linalg.norm(da) * np.linalg.norm(db)
                if norm > 0 and float(da @ db) / norm < 0.3:
                    continue
                chains[i] = {"path": np.vstack([head, tail[1:]]),
                             "length": a["length"] + b["length"],
                             "radius": (a["radius"] * a["length"] + b["radius"] * b["length"]) /
                                       max(a["length"] + b["length"], 1e-9)}
                chains.pop(j)
                merged = True
                break
            if merged:
                break
    return chains


def _orient(path, body_points):
    """让路径从靠近躯干的一端开始。"""
    head_d = float(np.min(np.linalg.norm(body_points - path[0], axis=1)))
    tail_d = float(np.min(np.linalg.norm(body_points - path[-1], axis=1)))
    return path if head_d <= tail_d else path[::-1]


def _head_progress(attach, body_lo, body_hi, head_end, length_axis):
    """0=头端，1=尾端。"""
    t = (attach[0] - body_lo[0]) / length_axis
    return t if head_end > 0 else 1.0 - t


def _pick_antennae(limbs, body_lo, body_hi, length_axis, span):
    """触角＝同一端、左右成对、又长又细的两条。返回 (头端方向, [两条簇])。"""
    thin = [c for c in limbs if c["radius"] < 0.03 * span and c["length"] > 0.18 * span]
    if len(thin) < 2:
        thin = sorted(limbs, key=lambda c: c["radius"])[:4]
    best = None
    for end in (1.0, -1.0):
        pools = [c for c in thin
                 if _head_progress(c["attach"], body_lo, body_hi, end, length_axis) < 0.45]
        for i in range(len(pools)):
            for j in range(i + 1, len(pools)):
                a, b = pools[i], pools[j]
                if a["side"] == b["side"]:
                    continue
                score = 20.0 * (a["radius"] + b["radius"]) - (a["length"] + b["length"])
                if best is None or score < best[0]:
                    best = (score, end, [a, b])
    if best is None:
        raise RuntimeError("未找到成对的细长触角，无法确定头端")
    return best[1], best[2]


def _add_chain(chains, joints, cluster, label, parent, kind, side, segments):
    points = resample(cluster["path"], segments)
    suffixes = ["coxa", "femur", "tibia", "tarsus", "tip"] if segments == 5 else \
        [f"{i + 1:02d}" for i in range(segments - 1)] + ["tip"]
    link, names = parent, []
    for position, suffix in zip(points, suffixes):
        name = f"{label}_{suffix}"
        joints.append({"name": name, "parent": link,
                       "position": np.asarray(position, float).tolist(),
                       "terminal": suffix == "tip"})
        names.append(name)
        link = name
    chains.append({"name": label, "kind": kind, "side": side, "joints": names})


def _body_bands(body_points, centre, axes, body_lo, body_hi, head_end):
    length = float(body_hi[0] - body_lo[0]) or 1.0
    local = (body_points - centre) @ axes.T
    progress = np.clip((local[:, 0] - body_lo[0]) / length, 0, 1)
    if head_end < 0:
        progress = 1.0 - progress
    bands = {}
    for name, low, high in (("Head", 0.0, 0.25), ("Root_Thorax", 0.25, 0.55), ("Abdomen", 0.55, 1.0)):
        mask = (progress >= low) & (progress <= high)
        if mask.sum() < 20:
            raise RuntimeError(f"躯干{name}分段点过少")
        bands[name] = {"centre": body_points[mask].mean(0), "points": body_points[mask]}
    return bands


def _body_regions(bands, scale, span):
    """选躯干展得最开的正交平面做投影，再按头/胸/腹凸包切区。"""
    best = None
    for name, (a, b, _c) in PROJECTIONS.items():
        pts = np.concatenate([band["points"][:, [a, b]] for band in bands.values()])
        extent = np.ptp(pts, axis=0)
        score = float(extent[0] * extent[1])
        if best is None or score > best[0]:
            best = (score, name, (a, b))
    projection, (a, b) = best[1], best[2]

    regions = []
    for joint in ("Head", "Root_Thorax", "Abdomen"):
        hull = convex_hull(bands[joint]["points"][:, [a, b]])
        if len(hull) < 3:
            raise RuntimeError(f"{joint} 投影多边形顶点不足")
        hull = shrink(hull, scale)
        regions.append({"joint": joint, "projection": projection, "polygon": hull.tolist()})

    # 兜底壳区：躯干整体凸包（略微外扩）作为刚性躯干，排在最后按“先声明先命中”，
    # 保证躯干顶点不会被误判成远端附肢顶点。
    whole = np.concatenate([bands[j]["points"] for j in ("Head", "Root_Thorax", "Abdomen")])
    shell = convex_hull(whole[:, [a, b]])
    if len(shell) >= 3:
        regions.append({"joint": "Root_Thorax", "projection": projection,
                        "polygon": shrink(shell, 1.12).tolist()})
    return regions


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--model", required=True)
    cli.add_argument("--out", required=True)
    cli.add_argument("--region-scale", type=float, default=0.97)
    args = cli.parse_args()
    print(json.dumps(build_config(args.model, args.out, region_scale=args.region_scale),
                     ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
