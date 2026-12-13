"""把生成回来的 GLB 摆正到灯箱那套朝向约定上。

灯箱几何（js/lightbox.js 的 normalBasis）默认模型本地 **+Z 朝外**（背腹面正对镜头）、
**+Y 竖直**（头朝上）。单图生成的 GLB 这三条轴没有保证：实测六只标本里四只歪了
20°~74°，其中一只（独角仙 20261204-223125）薄轴正好卡在 YZ 的对角线上，任何
「六视图里挑一个」都挑不到它。

这里的做法全部是测量，不含阈值判定：

  1. PCA 拿三条主轴——最薄的是背腹轴，最长的是体长轴；
  2. 薄轴转到 +Z、长轴转到 +Y；平面内还剩 0°/180°、薄轴正负共 4 种组合；
  3. 拿去背原图（俯视，看的是背部）比轮廓，取重合最好的一组；
  4. 背腹正负：法线齐整度、连通块数、贴图离散度、面数四条投票（见
     `dorsal_side`）。薄轴只有正负两个解，PCA 定不了，必须靠这一步；
  5. 转完之后复算屏幕角，作为验收数字写进结果。

第 3 步只在有原图时执行；没有原图就退回几何最优（薄轴正、头朝上），并标
`photo_used=False`，让上游知道这一只没有经过原图确认。

第 4 步是可独立复跑的：`python orientation.py --check 目录` 会把目录里已经
摆正（背面 +Z）的 GLB 全判一遍，有误翻就以退出码 1 结束。
"""
import io
import json
import struct
import sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parent))
from glb_tools import accessor, geometry, load_glb, node_matrix  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
ENCLOSURE = ROOT / "assets" / "lightbox" / "enclosure.bin"
Z = np.array([0.0, 0.0, 1.0])
Y = np.array([0.0, 1.0, 0.0])

# 灯箱机位（与 js/specimen.js 的 _placeCamera 一致）：抬 18°、偏左 28°
CAM = np.array([-0.443, 0.309, 0.829])
SPIN = 0.35   # 贴面时绕箱面竖直轴再侧转 20°，参考稿的随手偏斜


# ------------------------------------------------------------------ 基础几何
def _align(a, b):
    """把单位向量 a 转到 b 的最短弧旋转（Rodrigues）。"""
    a = a / np.linalg.norm(a)
    b = b / np.linalg.norm(b)
    v = np.cross(a, b)
    c = float(a @ b)
    if np.linalg.norm(v) < 1e-12:
        return np.eye(3) if c > 0 else -np.eye(3)
    vx = np.array([[0, -v[2], v[1]], [v[2], 0, -v[0]], [-v[1], v[0], 0]])
    return np.eye(3) + vx + vx @ vx * (1.0 / (1.0 + c))


def _rz(rad):
    c, s = np.cos(rad), np.sin(rad)
    return np.array([[c, -s, 0], [s, c, 0], [0, 0, 1]])


def _ry(rad):
    c, s = np.cos(rad), np.sin(rad)
    return np.array([[c, 0, s], [0, 1, 0], [-s, 0, c]])


def mesh(glb):
    """(顶点, 三角形) —— 顶点已乘过节点矩阵，三角形是全局编号。"""
    doc, binary = load_glb(glb)
    pieces = geometry(doc, binary)
    pts = np.concatenate([p["positions"] for p in pieces])
    offsets = np.cumsum([0] + [len(p["positions"]) for p in pieces[:-1]])
    tris = np.concatenate([p["indices"].reshape(-1, 3) + o for p, o in zip(pieces, offsets)])
    return pts, tris


def principal_axes(pts):
    """升序返回 (薄轴, 中间轴, 长轴, 标准差)。"""
    x = pts - pts.mean(0)
    w, v = np.linalg.eigh(x.T @ x / len(x))
    return v[:, 0], v[:, 1], v[:, 2], np.sqrt(np.maximum(w, 0))


# ------------------------------------------------------------------ 轮廓
def _raster(pts2d, tris, size):
    a = pts2d - pts2d.min(0)
    span = a.max(0)
    span[span <= 0] = 1
    scale = (size - 8) / max(span)
    px = a[:, 0] * scale + 4
    py = (span[1] - a[:, 1]) * scale + 4
    im = Image.new("L", (size, size), 0)
    draw = ImageDraw.Draw(im)
    for tri in np.stack([px, py], 1)[tris]:
        draw.polygon([tuple(p) for p in tri], fill=255)
    return np.asarray(im) > 0


def photo_mask(path, size):
    """去背原图 → 去掉空白、补成正方、缩放到 size。"""
    alpha = np.asarray(Image.open(path).convert("RGBA"))[:, :, 3] > 32
    ys, xs = np.nonzero(alpha)
    if not len(ys):
        raise ValueError(f"Source frame has no foreground: {path}")
    sub = alpha[ys.min():ys.max() + 1, xs.min():xs.max() + 1]
    im = Image.fromarray((sub * 255).astype(np.uint8))
    side = max(im.size)
    square = Image.new("L", (side, side), 0)
    square.paste(im, (0, 0))
    return np.asarray(square.resize((size, size), Image.BILINEAR)) > 127


def _iou(a, b):
    union = np.logical_or(a, b).sum()
    return float(np.logical_and(a, b).sum() / union) if union else 0.0


def _best_iou(photo, view, step=3):
    """视图绕画面旋转一周取最大重合——原图与模型的夹角本来就不确定。"""
    best = 0.0
    img = Image.fromarray((view * 255).astype(np.uint8))
    for ang in range(0, 360, step):
        score = _iou(photo, np.asarray(img.rotate(ang, fillcolor=0)) > 127)
        if score > best:
            best = score
    return best


# ------------------------------------------------------------------ 摆正用的旋转
def abdomen_end(pts, bands=8):
    """腹部在哪一头：沿 Y 分 8 段数顶点，虫体最重的那段是腹部。

    返回 (腹部所在段号, 段数)。段号小=下半段。腹部占的体量远大于头胸部，
    而触角/腿是细长条，对顶点数贡献很小，所以这个判据不吃附肢。
    """
    y = pts[:, 1]
    lo, hi = float(y.min()), float(y.max())
    if hi - lo < 1e-9:
        return bands // 2, bands
    counts, _ = np.histogram(y, bins=bands, range=(lo, hi))
    return int(np.argmax(counts)), bands


# ------------------------------------------------------------------ 分侧几何
def _blocks(tris):
    """三角形连通块数：共用一条边就算同一块。"""
    parent = list(range(len(tris)))

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    owner = {}
    for t, (i, j, k) in enumerate(tris):
        for e in ((i, j), (j, k), (k, i)):
            key = (min(e), max(e))
            if key in owner:
                a, b = find(owner[key]), find(t)
                if a != b:
                    parent[a] = b
            else:
                owner[key] = t
    return len({find(t) for t in range(len(tris))})


def _side_geometry(pts, tris):
    """按包围盒中心把面分成 +Z/-Z 两侧，量「法线有多齐、碎成几块」。

    背面是鞘翅/前胸背板这样一整片光滑凸壳：面法线高度一致，通常只连成少数
    几块；腹面挂着六条腿、触角、口器，法线四散，碎成上百块。所以**法线更齐、
    块更少**的一侧才是背面。

    这里的方向容易搞反：曲率大（法线散）的一侧是腹面，不是背面。早前按
    「曲率大的一侧是背面」判，六只标本全判成了 -Z。
    """
    tri = pts[tris]
    n = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    length = np.linalg.norm(n, axis=1)
    keep = length > 1e-12
    n = n[keep] / length[keep][:, None]
    area = 0.5 * length[keep]
    cen = tri[keep].mean(1) - (pts.min(0) + pts.max(0)) / 2
    tris = tris[keep]
    side = np.sign(cen[:, 2])
    out = {}
    for s in (1.0, -1.0):
        mask = side == s
        if not mask.any() or area[mask].sum() <= 0:
            out["%+d" % s] = {"align": 0.0, "blocks": 0, "faces": 0, "area": 0.0}
            continue
        w = area[mask] / area[mask].sum()
        # 面积加权单位法线的合成长度：1 = 全部同向，0 = 完全乱
        align = float(np.linalg.norm((n[mask] * w[:, None]).sum(0)))
        out["%+d" % s] = {
            "align": round(align, 3),
            "blocks": _blocks(tris[mask]),
            "faces": int(mask.sum()),
            "area": round(float(area[mask].sum()), 4),
        }
    return out


def side_geometry(glb, rotation=None):
    """`_side_geometry` 的直接入口：读一只 GLB 量两侧几何。"""
    pts, tris = mesh(glb)
    if rotation is not None:
        pts = pts @ rotation.T
    return _side_geometry(pts, tris)


def _triangle_colors(doc, binary, prim, idx):
    """每个三角形一个 RGB：取 baseColor 贴图在三角形重心 UV 处的颜色。"""
    rgb = np.full((len(idx), 3), 150.0)
    material = doc.get("materials", [{}])[prim.get("material", 0)] if doc.get("materials") else {}
    pbr = material.get("pbrMetallicRoughness", {})
    if "baseColorTexture" in pbr and "TEXCOORD_0" in prim.get("attributes", {}):
        texture = doc["textures"][pbr["baseColorTexture"]["index"]]
        image = doc["images"][texture["source"]]
        view = doc["bufferViews"][image["bufferView"]]
        offset = view.get("byteOffset", 0)
        img = np.asarray(Image.open(io.BytesIO(bytes(binary[offset:offset + view["byteLength"]])))
                         .convert("RGB")).astype(float)
        uv = np.clip(accessor(doc, binary, prim["attributes"]["TEXCOORD_0"])[idx].mean(1), 0, 1)
        rgb = img[np.minimum((uv[:, 1] * img.shape[0]).astype(int), img.shape[0] - 1),
                  np.minimum((uv[:, 0] * img.shape[1]).astype(int), img.shape[1] - 1)]
    elif "baseColorFactor" in pbr:
        rgb = rgb * np.array(pbr["baseColorFactor"][:3]) * 255.0
    return rgb


def dorsal_side(glb, rotation=None):
    """判「哪一面是照片拍到的那面」（也就是背面），四条独立证据投票。

    `rotation` 会把几何先转到位再判，所以返回的 +Z/−Z 就是摆正之后的正面/背面。

    - `align`：这一面面法线的合成长度（面积加权）。光滑凸壳近乎同向，六条腿
      把它拉散，实测背面 0.88/腹面 0.75 这种差，见 `side_geometry`。
    - `blocks`：这一面碎成几块。背面是一整片，腹面腿/触角/口器一堆碎块。
    - `detail`：这一面贴图颜色的离散度（按面积加权）。贴图那一面直接摊的是照片，
      花纹、明暗都在；补出来的那一面是 inpaint 的，颜色平、离散度低。
    - `faces`：这一面的三角形数。生成器给「看得见的一面」建得粗、给「补出来的
      一面」加密填平，实测两边差 3~4 倍，所以面少的一侧才是照片那面。

    四条里头三条以上指向 −Z 才翻。单条不能信：实测天牛的贴图细节和面数各指
    一边；也别拿「顶点多」当证据，顶点多的那面恰恰是补出来的那面。
    """
    doc, binary = load_glb(glb)
    pieces = geometry(doc, binary)
    pts = np.concatenate([p["positions"] for p in pieces])
    if rotation is not None:
        pts = pts @ rotation.T
    center = (pts.min(0) + pts.max(0)) / 2
    buckets = {1.0: ([], [], []), -1.0: ([], [], [])}
    offsets = np.cumsum([0] + [len(p["positions"]) for p in pieces[:-1]])
    tris = np.concatenate([p["indices"].reshape(-1, 3) + o for p, o in zip(pieces, offsets)])
    for piece in pieces:
        prim = piece["primitive"]
        idx = piece["indices"].reshape(-1, 3)
        pos = piece["positions"] if rotation is None else piece["positions"] @ rotation.T
        tri = pos[idx] - center
        cen = tri.mean(1)
        area = 0.5 * np.linalg.norm(np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0]), axis=1)
        rgb = _triangle_colors(doc, binary, prim, idx)
        side = np.sign(cen[:, 2])
        for s in (1.0, -1.0):
            mask = side == s
            buckets[s][0].append(rgb[mask])
            buckets[s][1].append(area[mask])
    out = {}
    for s in (1.0, -1.0):
        rgb = np.concatenate(buckets[s][0]) if buckets[s][0] else np.zeros((0, 3))
        area = np.concatenate(buckets[s][1]) if buckets[s][1] else np.zeros(0)
        if len(rgb) and area.sum() > 0:
            w = area / area.sum()
            mu = (rgb * w[:, None]).sum(0)
            detail = float(np.sqrt(((rgb - mu) ** 2 * w[:, None]).sum(0).mean()))
        else:
            detail = 0.0
        out["%+d" % s] = {"detail": round(detail, 1), "faces": int(len(rgb))}
    geom = _side_geometry(pts, tris)
    for s in (1.0, -1.0):
        out["%+d" % s].update({k: geom["%+d" % s][k] for k in ("align", "blocks")})
    # 每条证据给 +Z 投 +1 / 给 -Z 投 -1；净票为负才翻
    votes = {
        "align": 1 if out["+1"]["align"] > out["-1"]["align"] else -1,
        "blocks": 1 if out["+1"]["blocks"] < out["-1"]["blocks"] else -1,
        "detail": 1 if out["+1"]["detail"] > out["-1"]["detail"] else -1,
        "faces": 1 if out["+1"]["faces"] < out["-1"]["faces"] else -1,
    }
    out["votes"] = votes
    out["flip"] = sum(votes.values()) < 0
    return out


def build_rotation(pts, head=None):
    """薄轴→+Z、长轴→+Y 的最小旋转，再把头补到朝上。

    「最小」是有意为之：只在必要处转，不额外翻正反面——我们修的是「歪」，
    不是替它重选背腹。头朝上/下则靠腹部位置判断（腹部在下 → 头在上）。

    返回 (旋转, 薄轴符号, 平面内翻转角)。
    """
    thin, mid, long_, _ = principal_axes(pts)
    sign = 1.0 if float(thin @ Z) >= 0 else -1.0      # 转到最近的 Z 一侧，转角 ≤90°
    base = _align(thin * sign, Z)
    u = base @ long_
    ang = np.arctan2(u[0], u[1])                       # 长轴绕 Z 偏离 +Y 的角度
    if ang > np.pi / 2:                                # 取最小转角，允许落到 -Y
        ang -= np.pi
    elif ang < -np.pi / 2:
        ang += np.pi
    rot = _rz(ang) @ base
    spin = 0.0
    if head is not None:
        down = float((rot @ np.asarray(head, float)) @ Y) < 0
    else:
        peak, bands = abdomen_end(pts @ rot.T)         # 腹部落在上半段 → 头朝下
        down = peak >= bands - bands // 2
    if down:
        rot = _rz(np.pi) @ rot
        spin = 180.0
    return rot, sign, spin


# ------------------------------------------------------------------ 灯箱校验
def _enclosure_contact(scale, origin_xyz=(0.2, -0.42, 4.9)):
    """从箱外沿 -Z 打一条射线，返回 (命中点, 外法线)。"""
    raw = np.fromfile(ENCLOSURE, dtype=np.float32).reshape(-1, 8)[:, :3].reshape(-1, 3, 3)
    origin = np.array(origin_xyz) * scale
    direction = np.array([0.0, 0.0, -1.0])
    v0 = raw[:, 0]
    e1, e2 = raw[:, 1] - v0, raw[:, 2] - v0
    h = np.cross(direction, e2)
    det = (e1 * h).sum(1)
    ok = np.abs(det) > 1e-9
    inv = 1.0 / np.where(ok, det, 1.0)
    s = origin - v0
    u = (s * h).sum(1) * inv
    q = np.cross(s, e1)
    v = (direction * q).sum(1) * inv
    t = (e2 * q).sum(1) * inv
    hit = ok & (u >= 0) & (u <= 1) & (v >= 0) & (v + u <= 1) & (t > 0)
    if not hit.any():
        raise ValueError("Ray did not hit the enclosure")
    idx = int(np.argmin(np.where(hit, t, np.inf)))
    point = origin + direction * t[idx]
    normal = np.cross(e1[idx], e2[idx])
    normal /= np.linalg.norm(normal)
    if normal @ direction > 0:
        normal = -normal
    return point, normal


def screen_angles(rotation=np.eye(3), scale=1.0):
    """按前端那套链路（箱面基 × 20° 侧转 × 相机）算屏幕上的角。

    返回的 `body_deg` 应接近 ±90（体轴竖直），`dorsal_deg` 应接近 0（背腹面朝镜头），
    `depth` 为背腹轴朝镜头的分量（正数=背部朝镜头）。
    """
    _, n = _enclosure_contact(scale)
    up = Y - n * n[1]
    if np.linalg.norm(up) < 1e-8:
        up = np.array([1.0, 0.0, 0.0])
    up /= np.linalg.norm(up)
    right = np.cross(up, n)
    right /= np.linalg.norm(right)
    basis = np.column_stack([right, up, n]) @ _ry(SPIN)          # 箱面基再绕竖直轴侧转
    a = basis @ rotation
    body, dorsal = a @ Y, a @ Z
    f = -CAM / np.linalg.norm(CAM)                                # 相机视线
    r = np.cross(f, Y)
    r /= np.linalg.norm(r)
    u = np.cross(r, f)
    return {
        "body_deg": float(np.degrees(np.arctan2(body @ u, body @ r))),
        "dorsal_deg": float(np.degrees(np.arctan2(dorsal @ u, dorsal @ r))),
        "depth": float(dorsal @ f),
        "normal": n.tolist(),
    }


# ------------------------------------------------------------------ 对外接口
def _hint_sign(value):
    """把视觉模型给的提示折成 +1/-1（背面在本地 +Z / −Z），认不出返回 None。"""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return 1 if float(value) >= 0 else -1
    text = str(value).strip().lower()
    if text in ("+z", "z", "+1", "1", "true", "dorsal", "back"):
        return 1
    if text in ("-z", "-1", "false", "ventral"):
        return -1
    return None


def analyze(glb, photo=None, size=140, head=None, dorsal_hint=None):
    """测一只 GLB 的朝向，返回要施加的旋转与全部依据。

    只改「哪条轴朝外」这一件事：薄轴→+Z、长轴→±Y，取最小转角，
    不额外翻转正反面、也不猜头朝上还是朝下——那两件事需要语义
    （rig 的 Head/Abdomen 或人工），几何测不出来，硬猜只会把对的转错。

    `dorsal_hint` 是视觉模型看图后给的「背面在本地 +Z / −Z」（见
    tools/dorsal_ask.py）。给了就以它为准：足在身体哪一侧，只有看得见的人
    判得准；几何投票退为对照，两边不一致会写进 `dorsal["hint_conflict"]`。

    原图只用来交叉核对：摆正前后各算一次「最像」的轮廓重合，写进报告可查。
    """
    pts, tris = mesh(glb)
    thin, mid, long_, sd = principal_axes(pts)
    extent = float(np.max(np.ptp(pts, 0)))
    tilt = float(np.degrees(np.arccos(min(1.0, abs(float(thin @ Z))))))  # 薄轴偏离 Z 多少

    rotation, thin_sign, spin = build_rotation(pts, head)
    # 背腹朝向：照片拍到的那面必须是朝外的 +Z。
    # 有视觉提示就以提示为准；没有才看四条几何/贴图证据的净票（实测天牛的
    # 贴图细节和面数就各指一边，展翅蛾更是三条全反，单靠几何不可靠）。
    dorsal = dorsal_side(glb, rotation)
    hint = _hint_sign(dorsal_hint)
    if hint is None:
        dorsal["source"] = "geometry"
    else:
        dorsal["hint"] = "+Z" if hint > 0 else "-Z"
        dorsal["source"] = "vision"
        dorsal["flip"] = bool(float((rotation @ (Z * hint))[2]) < 0)
        dorsal["hint_conflict"] = bool(dorsal["flip"] != (sum(dorsal["votes"].values()) < 0))
    if dorsal["flip"]:
        rotation = _ry(np.pi) @ rotation
        spin = (spin + 180.0) % 360.0
        keep = {k: dorsal[k] for k in ("hint", "source", "hint_conflict") if k in dorsal}
        dorsal = dorsal_side(glb, rotation)
        dorsal.update(keep)
        dorsal["flipped"] = True
    peak, bands = abdomen_end(pts @ rotation.T)
    result = {
        "source": str(glb),
        "vertices": int(len(pts)),
        "sigma": [round(float(v), 4) for v in sd],
        "principal_axes": {
            "thin": [round(float(v), 4) for v in thin],
            "mid": [round(float(v), 4) for v in mid],
            "long": [round(float(v), 4) for v in long_],
        },
        "thin_axis_label": "XYZ"[int(np.argmax(np.abs(thin)))],
        "tilt_deg": round(tilt, 1),
        "thin_sign": thin_sign,
        "spin_deg": spin,
        "abdomen_band": f"{peak}/{bands}",
        "head_up": peak < bands / 2,
        "head_vector": None if head is None else [round(float(v), 4) for v in head],
        "dorsal": dorsal,
        "rotation": rotation,
        "apply": tilt > 1.0 or spin != 0.0 or dorsal.get("flipped", False),
    }
    if photo and Path(photo).is_file():
        pmask = photo_mask(photo, size)
        result["photo"] = {
            "path": str(photo),
            "iou_before": round(_best_iou(pmask, _raster(pts[:, :2], tris, size)), 4),
            "iou_after": round(_best_iou(pmask, _raster((pts @ rotation.T)[:, :2], tris, size)), 4),
        }
    result["screen"] = screen_angles(rotation, scale=0.77 * extent)
    return result


def verify(glb, photo=None, size=200):
    """对已经摆正的 GLB 复核：薄轴贴 Z 了吗、长轴贴 Y 了吗、贴上去是什么样。"""
    pts, tris = mesh(glb)
    thin, mid, long_, sd = principal_axes(pts)
    extent = float(np.max(np.ptp(pts, 0)))
    scale = 0.77 * extent
    ext = np.ptp(pts, 0)
    peak, bands = abdomen_end(pts)
    out = {
        "thin_to_z_deg": round(float(np.degrees(np.arccos(min(1.0, abs(float(thin @ Z)))))), 1),
        "long_to_y_deg": round(float(np.degrees(np.arccos(min(1.0, abs(float(long_ @ Y)))))), 1),
        "thin_sign": round(float(np.sign(thin @ Z)), 3),
        "abdomen_band": f"{peak}/{bands}",
        "head_up": peak < bands / 2,
        "dorsal": dorsal_side(glb),
        "sigma": [round(float(v), 4) for v in sd],
        "extent": [round(float(v), 3) for v in ext],
        # 贴到箱面后：正面能看到多大、纵深多厚（超出灯箱厚度就是穿箱）
        "depth_over_box": round(float(ext[2] / (1.166 * scale)), 3),
        "front_over_box": round(float(max(ext[0], ext[1]) / (3.258 * scale)), 3),
    }
    out.update(screen_angles(np.eye(3), scale=scale))
    out["body_deg"] = round(out["body_deg"], 1)
    out["dorsal_deg"] = round(out["dorsal_deg"], 1)
    if photo and Path(photo).is_file():
        out["iou"] = round(_iou(photo_mask(photo, size), _raster(pts[:, :2], tris, size)), 4)
    return out


def apply(glb, rotation, out=None):
    """把旋转作用到场景根节点上（骨骼、动画都是局部量，一起带着转，不会被破坏）。"""
    doc, binary = load_glb(glb)
    r4 = np.eye(4)
    r4[:3, :3] = rotation
    scene = doc.get("scenes", [{}])[doc.get("scene", 0)]
    roots = scene.get("nodes") or []
    if not roots:
        raise ValueError("GLB has no scene root node; cannot orient")
    for i in roots:
        node = doc["nodes"][i]
        matrix = r4 @ node_matrix(node)
        for key in ("translation", "rotation", "scale", "matrix"):
            node.pop(key, None)
        node["matrix"] = matrix.T.reshape(-1).tolist()
    target = Path(out or glb)
    _write_glb(target, doc, binary)
    return target


def _write_glb(path, doc, binary):
    binary = bytearray(binary)
    while len(binary) % 4:
        binary.append(0)
    doc["buffers"] = [{"byteLength": len(binary)}]
    text = json.dumps(doc, ensure_ascii=False, separators=(",", ":")).encode()
    text += b" " * (-len(text) % 4)
    data = (struct.pack("<III", 0x46546C67, 2, 28 + len(text) + len(binary)) +
            struct.pack("<II", len(text), 0x4E4F534A) + text +
            struct.pack("<II", len(binary), 0x004E4942) + binary)
    Path(path).write_bytes(data)


def check_dir(directory):
    """回归用：目录里的 GLB 约定「背面 = 相对包围盒中心的 +Z」，逐只查摆完之后
    真实背面有没有真的朝上。

    注意不能只看 `dorsal["flip"]`：`build_rotation` 里薄轴的正负本来就是任意的，
    它可能已经把背面转到 -Z 了；那时 flip=False 只说明「不再翻」，不说明「翻对了」。
    猫头鹰蛾正是这么被漏过去的（flip=False，最终背朝下 z=-0.99）。

    同目录下有 `<名字>.dorsal`（内容 `+Z` / `-Z`）时当作视觉提示传入，等同于
    `tools/dorsal_ask.py` 的判读结果落盘。提示和几何投票冲突的会单独标出来。
    """
    files = sorted(Path(directory).glob("*.glb"))
    if not files:
        raise SystemExit(f"No .glb in {directory}")
    bad = geom_bad = 0
    for f in files:
        hint_file = f.with_suffix(".dorsal")
        hint = hint_file.read_text().strip() if hint_file.is_file() else None
        info = analyze(f, dorsal_hint=hint)
        d = info["dorsal"]
        final = info["rotation"] @ Z
        ok = float(final[2]) > 0.9
        bad += 0 if ok else 1
        if hint is None and not ok:
            geom_bad += 1
        mark = "" if hint is None else f" hint={hint}" + ("(geometry disagrees)" if d.get("hint_conflict") else "")
        print(f"{'OK ' if ok else 'BAD'} {f.stem:12s} dorsal-up={final[2]:+.2f} "
              f"src={d['source']}{mark} "
              f"align={d['+1']['align']:.2f}/{d['-1']['align']:.2f} "
              f"blocks={d['+1']['blocks']}/{d['-1']['blocks']} votes={d['votes']}")
    print(f"— {len(files) - bad}/{len(files)} dorsal side up"
          + (f"({geom_bad} misjudged by geometry alone)" if geom_bad else ""))
    return 1 if bad else 0


def main():
    import argparse
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--glb")
    p.add_argument("--photo")
    p.add_argument("--out")
    p.add_argument("--size", type=int, default=200)
    p.add_argument("--check", metavar="DIR",
                   help="regression: for each already-oriented GLB in the directory, check whether the dorsal side was flipped; exit code 1 on any flip")
    args = p.parse_args()

    if args.check:
        raise SystemExit(check_dir(args.check))
    if not args.glb:
        p.error("requires --glb or --check")
    info = analyze(args.glb, args.photo, args.size)
    if args.out:
        target = args.out
        apply(args.glb, info["rotation"], target)
        info["wrote"] = str(target)
        info["after"] = verify(target, args.photo, args.size)
    info.pop("rotation", None)
    print(json.dumps(info, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
