#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""insect-multiview-rig 工作流编排器。

按技能文档顺序跑：三图筛选 → 生成式/本地去背 → 单图 3D → 骨骼定位 → FK 绑定验证 → 点云导出。
每个阶段都调用技能自带脚本，事件以 JSON 行写 stdout，桥接服务（tools/bridge.py）转发给前端。

    .venv/bin/python tools/skill_pipeline.py --work work/<job> --mock [--resume-job <id>]

生成走腾讯云 API 直连，凭证只从 TENCENTCLOUD_SECRET_ID / TENCENTCLOUD_SECRET_KEY 读取，
绝不写入 work 目录。
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SKILL = ROOT / "insect-multiview-rig"
SCRIPTS = SKILL / "scripts"
TOOLS = ROOT / "tools"
sys.path.insert(0, str(SCRIPTS))

import numpy as np  # noqa: E402
from PIL import Image, ImageOps  # noqa: E402

import autorig  # noqa: E402
import cloud_gen  # noqa: E402
import identify  # noqa: E402
import image_edit  # noqa: E402
import prepare_images as P  # noqa: E402

def _load_dotenv():
    """把项目根的 .env.local 读进进程环境（不覆盖已存在的值）。

    桥接服务是长驻进程，启动时抓到的环境变量不会跟着文件更新：
    之前在 .env.local 里改的 GEN_TIER=pro 对页面发起的任务完全不生效，
    生成还会退回到极速版。这里每次进程启动都重新读一遍。
    """
    env_file = ROOT / ".env.local"
    if not env_file.is_file():
        return
    for raw in env_file.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key, value = key.strip(), value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


_load_dotenv()

MOCK_IMAGE = ROOT / "assets" / "mock" / "beetle_capture.png"
AXES = ("X", "Y", "Z")
# 区间顺序与 main() 的 stages 一致（identify 已提前）；generate 是大头占一半以上
PROGRESS = {"cutout": (0, 12), "prepare": (12, 18), "identify": (18, 26),
            "generate": (26, 82), "inspect": (82, 90)}


# ---------------------------------------------------------------- 事件
def emit(**kw):
    print(json.dumps(kw, ensure_ascii=False), flush=True)


def log(msg, kind=""):
    emit(ev="log", msg=msg, kind=kind)


def progress(stage, ratio=1.0):
    lo, hi = PROGRESS[stage]
    emit(ev="progress", p=round(lo + (hi - lo) * max(0.0, min(1.0, ratio))))


def stage(name, label):
    emit(ev="stage", id=name, label=label, state="start")


def stage_done(name, detail=""):
    emit(ev="stage", id=name, state="done", detail=detail)
    progress(name)


def cutout_url(ctx):
    manifest = ctx.get("prepared_manifest")
    if not manifest:
        return ""
    primary = Path(json.loads(manifest.read_text(encoding="utf-8"))["primary"]["path"]).resolve()
    return primary.relative_to(ROOT).as_posix() if primary.is_relative_to(ROOT) else ""


def run(cmd, cwd=SCRIPTS):
    """同步跑技能脚本；成功返回解析后的 JSON（可能为空），失败抛错并带上 stderr 尾巴。"""
    proc = subprocess.run([sys.executable, *map(str, cmd)], cwd=str(cwd),
                          capture_output=True, text=True)
    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout or "").strip().splitlines()[-6:]
        raise RuntimeError(f"{Path(cmd[0]).name} exited with code {proc.returncode}: " + " / ".join(tail))
    text = (proc.stdout or "").strip()
    if not text:
        return {}
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return {"stdout": text[-500:]}


# ---------------------------------------------------------------- 1 三图筛选
def assess(path):
    """快速判断这张照片能不能用来抠图：可读、尺寸合规、有明确前景。"""
    try:
        with Image.open(path) as raw:
            raw.load()
            image = ImageOps.exif_transpose(raw).convert("RGBA")
    except Exception as exc:  # noqa: BLE001
        return {"valid": False, "note": f"Cannot read: {exc}"}
    width, height = image.size
    if not (128 < width < 5000 and 128 < height < 5000):
        return {"valid": False, "note": f"Size {width}×{height} outside 128–5000"}
    rgb = np.asarray(image.convert("RGB"), dtype=np.float32) / 255.0
    alpha = np.asarray(image.getchannel("A"), dtype=np.uint8)
    if alpha.min() == 0:
        subject = alpha > 8
        method = "source_alpha"
    else:
        subject = studio_mask(rgb) > 8
        method = "studio_threshold"
    fraction = float(subject.mean())
    if fraction < 0.01:
        return {"valid": False, "note": f"Foreground only {fraction * 100:.1f}%; subject missing"}
    spread = float(np.std(rgb[subject])) if subject.any() else 0.0
    if spread < 0.02:
        return {"valid": False, "note": "The subject area has almost no contrast; the chamber may be empty"}
    return {"valid": True, "note": f"{width}×{height} · foreground {fraction * 100:.1f}% · {method}",
            "fraction": fraction, "method": method}


def studio_mask(rgb, tolerance=0.09):
    """取四边中位色当背景色，从边缘做一遍漫水填充，得到拍摄舱内的主体 mask。"""
    height, width = rgb.shape[:2]
    border = np.concatenate([rgb[0], rgb[-1], rgb[:, 0], rgb[:, -1]])
    background = np.median(border, axis=0)
    distance = np.linalg.norm(rgb - background, axis=2)
    near = distance < tolerance
    mask = np.ones((height, width), dtype=bool)
    stack = [(y, x) for y in (0, height - 1) for x in range(width)] + \
            [(y, x) for x in (0, width - 1) for y in range(height)]
    seen = np.zeros((height, width), dtype=bool)
    while stack:
        y, x = stack.pop()
        if y < 0 or x < 0 or y >= height or x >= width or seen[y, x]:
            continue
        seen[y, x] = True
        if not near[y, x]:
            continue
        mask[y, x] = False
        stack.extend(((y + 1, x), (y - 1, x), (y, x + 1), (y, x - 1)))
    return (mask * 255).astype(np.uint8)


def _ingest(ctx):
    """接收照片并质检：可读、尺寸合规、有明确前景；写 input_manifest.json。

    采集端现在只出一张正面图，多轴循环保留只是为了兼容旧输入，不是筛选。"""
    work = ctx["work"]
    raw_dir = work / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)
    candidates, selected = [], None
    for axis in AXES:
        source = ctx["frames"].get(axis)
        if source is None or not Path(source).is_file():
            continue
        target = raw_dir / f"{axis}{source.suffix.lower()}"
        if target.resolve() != source.resolve():
            shutil.copyfile(source, target)
        result = assess(target)
        note = result["note"]
        log(f"Source frame · {note}", "ok" if result["valid"] else "")
        entry = {"axis": axis, "path": str(target)}
        if result["valid"] and selected is None:
            selected = axis
            entry["assessment"] = {"valid": True, "review_note": note}
            entry["view"] = "unknown"
        else:
            entry["assessment"] = {"valid": None}
        candidates.append(entry)
    if selected is None:
        raise RuntimeError("Photo unusable; capture again upstream")

    manifest = {"candidates": candidates, "selected_axis": selected,
                "selection_note": f"Single-image input ({selected})"}
    (work / "input_manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    ctx["selected_axis"] = selected


# ---------------------------------------------------------------- 2 去背
def review_cutout(prepared_manifest):
    """自动质检抠图结果；返回 (通过, 说明)。"""
    data = json.loads(Path(prepared_manifest).read_text(encoding="utf-8"))
    primary = data["primary"]
    stats = primary.get("quality", {})
    with Image.open(primary["path"]) as image:
        alpha = np.asarray(image.getchannel("A"))
    fraction = float((alpha > 8).mean())
    transparent_edge = alpha[0].min() == 0 or alpha[-1].min() == 0 or alpha[:, 0].min() == 0 or alpha[:, -1].min() == 0
    ok = 0.005 < fraction < 0.95 and transparent_edge
    note = (f"Transparent RGBA, foreground {fraction * 100:.1f}%, background alpha=0, size {primary['path'].split('/')[-1]}"
            if ok else "Cutout foreground ratio abnormal or transparent background missing")
    return ok, note, stats


def cutout_mode():
    """auto：有 TokenHub key 就走生成式编辑；edit：失败直接报错；local：只用本地抠图。"""
    mode = (os.environ.get("CUTOUT_MODE") or "auto").strip().lower()
    if mode not in ("auto", "edit", "local"):
        raise RuntimeError("CUTOUT_MODE must be auto / edit / local")
    if mode == "local":
        return "local"
    if not image_edit.enabled():
        if mode == "edit":
            raise RuntimeError("CUTOUT_MODE=edit but TOKENHUB_API_KEY is missing")
        return "local"
    return "edit"


def stage_cutout(ctx):
    stage("cutout", "Input check and background removal")
    _ingest(ctx)
    work = ctx["work"]
    prepared = work / "prepared"
    prepared.mkdir(parents=True, exist_ok=True)
    mode = cutout_mode()
    if mode == "edit":
        try:
            info = image_edit.run(work, prepared)
            log(f"Generative image edit complete · {info['model']} · {info['seconds']}s · "
                f"{info['tokens'] or '—'} tokens · foreground {info['fraction']:.1%}", "ok")
        except Exception as exc:  # noqa: BLE001
            if (os.environ.get("CUTOUT_MODE") or "").strip().lower() == "edit":
                raise RuntimeError(f"Generative image edit failed: {exc}") from exc
            log(f"Generative image edit failed: {exc}", "hi")
            log("Falling back to the skill's built-in local cutout (source_alpha / user mask / rembg)")
            mode = "local"
    if mode == "local":
        log("Using the skill's built-in local cutout (source_alpha / user mask / rembg)")
        try:
            what = P.prepare(work / "input_manifest.json", prepared, size=1024)
        except FileExistsError:
            what = json.loads((prepared / "prepared_manifest.json").read_text(encoding="utf-8"))
    else:
        what = json.loads((prepared / "prepared_manifest.json").read_text(encoding="utf-8"))
    primary = what["primary"]
    log(f"Cutout complete {Path(primary['path']).name} · {what['payload']['resolution']}² · "
        f"{what['payload']['raw_bytes'] // 1024} KB", "ok")
    progress("cutout", 0.8)
    emit(ev="artifact", kind="contact_sheet", path=str(prepared / "contact_sheet.jpg"))
    ok, note, stats = review_cutout(prepared / "prepared_manifest.json")
    for warning in (stats.get("warnings") or []):
        log(f"QC warning: {warning}")
    if not ok:
        raise RuntimeError(f"Cutout failed automatic QC: {note}")
    log(f"Cutout QC passed · {note}", "ok")
    ctx["prepared_manifest"] = prepared / "prepared_manifest.json"
    stage_done("cutout", "Transparent PNG ready")


# ---------------------------------------------------------------- 3 清单审批 + 干跑
def stage_prepare(ctx):
    stage("prepare", "Generation input validation")
    path = ctx["prepared_manifest"]
    data = json.loads(path.read_text(encoding="utf-8"))
    _, note, _ = review_cutout(path)
    data["views"] = []
    data["requires_review"] = False
    quality = data["primary"].setdefault("quality", {})
    quality.update({"approved": True})
    # 保留生成式编辑写的 method/review_note，别把 generative_image_edit 抹成本地抠图
    quality.setdefault("method", "local_cutout")
    quality.setdefault("review_note", f"Automatic QC: {note}")
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    log("prepared_manifest.json approved · views=[] · single-image input", "ok")
    try:
        summary = _dry_run(path)
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"Single-image input not accepted by the generation API: {exc}")
    log(f"Dry-run validation passed · {summary['images'][0]['width']}×{summary['images'][0]['height']} · "
        f"base64 {summary['base64_bytes'] // 1024} KB", "ok")
    stage_done("prepare", "Single-image input valid")
    cutout = cutout_url(ctx)
    if cutout:
        emit(ev="preview", cutout=cutout)


def _dry_run(manifest):
    gm = cloud_gen.load_helpers()
    _, summary = gm.prepare_manifest(Path(manifest))
    return summary


# ---------------------------------------------------------------- 4 单图 3D
def _despill_generated(path):
    """生成完立刻压一次绿溢。

    混元把绿幕照片烘进 baseColor 的情况很常见（深色主体尤其明显），
    与其每次人工补救，不如下载后就地压一遍；DESPILL=0 可关闭。
    """
    if (os.environ.get("DESPILL") or "1").strip().lower() in ("0", "false", "off", "no"):
        return
    try:
        import neutralize_texture as NT
        stats = NT.run(path, None, "texture_pbr_v128", chroma=0.6, gamma=1.0, exposure=1.0)
    except Exception as exc:  # noqa: BLE001
        log(f"Green-removal skipped · {exc}", "warn")
        return
    log(f"Texture green removal · green excess {stats['green_excess_before']:.1f} → "
        f"{stats['green_excess_after']:.1f} · {stats['texture']}", "ok")


def stage_generate(ctx):
    stage("generate", "Image-to-3D")
    work = ctx["work"] / "generation"
    work.mkdir(parents=True, exist_ok=True)
    existing = Path(ctx.get("generated") or work / "generated.glb")
    if existing.is_file():
        ctx["generated"] = existing
        log(f"Reusing downloaded GLB · {existing.stat().st_size // 1024} KB", "ok")
        emit(ev="artifact", kind="glb", path=str(existing))
        stage_done("generate", "Existing GLB")
        return
    if not ctx.get("resume_job") and not cloud_gen.has_credentials():
        raise RuntimeError(cloud_gen.MISSING_CREDENTIALS)
    log(f"Calling Hunyuan 3D · {cloud_gen.describe_request()}", "hi")
    emitted = {"p": 0}

    def bridge_event(**kw):
        if kw.get("ev") == "log":
            log(kw.get("msg", ""), kw.get("kind", ""))
        elif kw.get("ev") == "pending":
            emit(**kw)
        elif kw.get("ev") == "cloud_progress":
            # 云端生成期间进度随轮询缓慢爬升，别停在区间起点让人以为卡死了
            lo, hi = PROGRESS["generate"]
            ratio = min(1.0, max(0.0, kw.get("ratio") or 0))
            emit(ev="progress", p=round(lo + (hi - lo) * ratio))

    out = cloud_gen.generate(work, ctx["prepared_manifest"], cloud_gen.DEFAULT_FACE_COUNT, ctx.get("resume_job"),
                             emit=bridge_event)
    if out["status"] != "DONE":
        ctx["pending"] = True
        return
    ctx["generated"] = Path(out["glb"])
    _despill_generated(ctx["generated"])
    # 实体模型已就绪：先推给前端进盒显影，绑骨/动画/点云还在后面继续跑
    emit(ev="artifact", kind="glb", path=str(ctx["generated"]))
    stage_done("generate", f"GLB {ctx['generated'].stat().st_size // 1024} KB")


# ---------------------------------------------------------------- 5 骨骼定位
def _ask_dorsal(inspection):
    """看侧视投影问视觉模型「足伸在哪一侧」，得出背面是 +Z 还是 −Z。

    为什么不复用 identify 那次调用：那次看的是原照片（俯视背部照），翅展开时
    足被翅面整个挡住，模型只能按常识猜。侧视投影里足是唯一腹面独占的结构。

    默认只问 `kind=winged`（外露翅面）的：鞘翅闭合的那类背面是厚壳，几何投票
    实测 9/9，没必要花这 1600 token。`DORSAL_VISION=always` 强行每只都问，
    `off` 全关。

    返回 None 表示「问不出来」（没 key、没图、足被遮挡、置信度低），
    调用方回退到几何投票——甲虫那一套本来就是对的，视觉只是补展翅类的洞。
    """
    mode = (os.environ.get("DORSAL_VISION") or "auto").strip().lower()
    if mode in ("0", "off", "false", "no"):
        return None
    if mode != "always":
        layout_file = inspection / "display_layout.json"
        kind = ""
        if layout_file.is_file():
            kind = str((json.loads(layout_file.read_text(encoding="utf-8")) or {}).get("kind") or "").lower()
        if kind == "ground":
            log("Dorsal/ventral check skipped · closed elytra (kind=ground); geometric voting suffices", "")
            return None
    if not os.environ.get("TOKENHUB_API_KEY"):
        log("Dorsal/ventral check skipped · TOKENHUB_API_KEY not configured", "")
        return None
    views = []
    # XZ: u=x, v=z, depth=y；ZY: u=z, v=y, depth=x。两种都是「图像上方 = 该轴正方向」，
    # plus/minus 只换观察侧（遮挡顺序），不改上下，所以优先 plus、没有再退 minus。
    for prefix in ("XZ", "ZY"):
        for pattern in (f"{prefix}_plus.png", f"{prefix}_*.png"):
            hit = sorted(inspection.glob(pattern))[:1]
            if hit:
                views.extend(hit)
                break
    if not views:
        log("Dorsal/ventral check skipped · no lateral projection", "")
        return None
    try:
        import dorsal_ask
        result = dorsal_ask.ask(views)
    except Exception as exc:  # noqa: BLE001
        log(f"Dorsal/ventral check skipped · {exc}", "")
        return None
    if result.get("dorsal") not in ("+Z", "-Z") or float(result.get("confidence") or 0) < 0.7:
        log(f"Dorsal/ventral check uncertain · feet={result.get('feet_side')} "
            f"conf={result.get('confidence')}, falling back to geometry", "")
        return None
    up = "upper" if result.get("feet_side") == "up" else "lower"
    log(f"Dorsal/ventral · feet on the {up} side → dorsal {result['dorsal']}", "ok")
    return result["dorsal"]


def stage_inspect(ctx):
    stage("inspect", "Anatomy and projection")
    out = ctx["work"] / "inspection"
    # 判据看产物别看目录：identify 阶段的几何布局也会往 inspection/ 里写
    # （display_layout.json + layout/），目录先存在就跳过生成的话，下面必炸 FileNotFoundError。
    projection = out / "projection.json"
    if not projection.is_file():
        run([SCRIPTS / "inspect_model.py", "--model", ctx["generated"], "--out", out])
    meta = json.loads(projection.read_text(encoding="utf-8"))
    bounds = meta["bounds"]
    span = np.subtract(bounds[1], bounds[0])
    log(f"Model bounding box {span[0]:.2f} × {span[1]:.2f} × {span[2]:.2f}")
    for view in ("XY", "XZ", "ZY"):
        for suffix in ("front", "back"):
            candidate = out / f"{view}_{suffix}.png"
            if candidate.is_file():
                emit(ev="artifact", kind="projection", path=str(candidate), label=f"{view}-{suffix}")
    ctx["inspection"] = out
    ctx["dorsal_hint"] = _ask_dorsal(out)
    stage_done("inspect", "Six-view projections generated")


# ---------------------------------------------------------------- 2D 几何布局
# tools/autorig.py 按抠图像素量出躯干 / 足 / 触角，纯本地、不调模型。这里把它接进
# live 流水线：模型给的 display_layout 缺字段时用它补，整份缺失时直接顶上。
# 少了这一步，识别低置信（identify.py 会把 display_layout 判空）或没配 key 时，
# 前端显影和预烘焙帧都拿不到布局，腿只能按默认位置摆。
GROUND_HINTS = re.compile(r"鞘翅|甲虫|天牛|象甲|步甲|金龟|beetle|weevil|coleoptera", re.I)
WINGED_HINTS = re.compile(r"鳞翅|蛾|蝶|moth|butterfl|lepidopter|蜻蜓|dragonfl", re.I)
LAYOUT_FIELDS = ("head", "tail", "wing_roots", "thorax", "abdomen")


def _cutout_path(ctx):
    """本地抠图绝对路径。autorig 要读像素，不能用 cutout_url 那种站内 URL。"""
    manifest = ctx.get("prepared_manifest")
    if not manifest or not Path(manifest).is_file():
        return None
    try:
        path = Path(json.loads(Path(manifest).read_text(encoding="utf-8"))["primary"]["path"])
    except (json.JSONDecodeError, KeyError, TypeError):
        return None
    return path if path.is_file() else None


def _taxon_kind(obs):
    """模型没给 kind 时按分类文本兜底：鞘翅目看不到膜翅，鳞翅目看得见。

    autorig 自己也会猜（_guess_kind），但那是按躯干占比推的，甲虫常被推成有翅；
    有物种名就先信物种名，比形态启发稳。
    """
    taxon = (obs or {}).get("taxon") or {}
    text = " ".join(str(x) for x in [taxon.get("name_zh"), taxon.get("scientific"),
                                     *(taxon.get("classification") or [])] if x)
    if GROUND_HINTS.search(text):
        return "ground"
    if WINGED_HINTS.search(text):
        return "winged"
    return ""


def geometry_layout(ctx, kind=""):
    """跑一次本地几何定位，返回 display_layout；失败只告警，不中断流水线。"""
    if (os.environ.get("AUTORIG") or "1").strip().lower() in ("0", "false", "off", "no"):
        return {}
    image = _cutout_path(ctx)
    if image is None:
        return {}
    debug = Path(ctx["work"]) / "inspection" / "layout"
    try:
        return autorig.build_layout(
            str(image), kind=kind,
            emit=lambda *a: log("[geometry] " + " ".join(map(str, a))),
            debug_dir=str(debug))
    except Exception as exc:  # noqa: BLE001
        log(f"Geometric layout skipped · {exc}", "hi")
        return {}


def merge_layout(model, geometry):
    """躯干字段模型优先、缺了用几何补；腿反过来——几何有就整份用几何的。

    kind 对不上时不混：腿是按 ground 剪影量出来的折线，贴到 winged 上只会错位。

    腿为什么不信模型：视觉模型给的是「摆拍示意」——左右严格镜像、hip 落在体侧，
    长度普遍短 20~25%（云斑天牛实测：模型 0.15~0.17，像素量的 0.18~0.23）。
    ground 的摆动是绕 hip 把腿粒子转到新关节角，腿被画短了，远端粒子就落在
    gate 的 perp 阈值外不跟转，画面上一截腿死活不肯走、像粘在图层上。
    几何那侧是沿剪影中心线量到足尖的，长度对，所以腿一律取几何。
    """
    if not model:
        return dict(geometry or {})
    if not geometry or model.get("kind") != geometry.get("kind"):
        return dict(model)

    merged = dict(model)
    filled = [key for key in LAYOUT_FIELDS if not merged.get(key) and geometry.get(key)]
    for key in filled:
        merged[key] = geometry[key]

    geo_legs = geometry.get("legs") or []
    if geo_legs:
        # 几何漏量的腿（重叠、被躯干挡住）才拿模型的补位，按 (side, index) 去重
        seen = {(leg.get("side"), leg.get("index")) for leg in geo_legs if isinstance(leg, dict)}
        fill = [leg for leg in (merged.get("legs") or [])
                if isinstance(leg, dict) and (leg.get("side"), leg.get("index")) not in seen]
        merged["legs"] = list(geo_legs) + fill
        filled.append("legs")

    if filled:
        merged["source"] = "model+geometry"
    return merged


def apply_layout(ctx):
    """几何定位 → 并进 display_layout → 落盘。前端显影、预烘焙、catalog 都只认这一份。"""
    obs = ctx.get("observation") or {}
    model = obs.get("display_layout") or {}
    geometry = geometry_layout(ctx, model.get("kind") or _taxon_kind(obs))
    merged = merge_layout(model, geometry)
    if not merged:
        return {}
    ctx["geometry_layout"] = merged

    try:
        target = Path(ctx["work"]) / "inspection" / "display_layout.json"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(merged, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError as exc:
        log(f"Failed to save layout · {exc}", "hi")

    if obs and merged != model:
        obs["display_layout"] = merged
        ctx["observation"] = obs
        try:
            (Path(ctx["work"]) / "observation.json").write_text(
                json.dumps(obs, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError as exc:
            log(f"Failed to write back the observation record · {exc}", "hi")

    log(f"2D geometric layout · kind={merged.get('kind')} · {len(merged.get('legs') or [])} legs · "
        f"source {merged.get('source') or 'model'}", "ok")
    return merged


def _emit_identify_preview(ctx):
    """识别出形态后补发一次 preview，让前端提前显影时拿到正确的 winged/ground。"""
    obs = ctx.get("observation") or {}
    layout = obs.get("display_layout") or {}
    cutout = cutout_url(ctx)
    if cutout:
        emit(ev="preview", cutout=cutout, kind=layout.get("kind", ""),
             display_layout=layout)


def stage_identify(ctx):
    """视觉识别 + 观察记录 + 动画参数。失败不影响已生成的标本，只降级成「待鉴定」。"""
    work = ctx["work"]
    obs_path = work / "observation.json"
    flag = (os.environ.get("IDENTIFY") or "1").strip().lower()
    if flag in ("0", "false", "off", "no"):
        log("Identification and observation record skipped (IDENTIFY=0)")
        # 识别关掉不等于不要布局：几何定位纯本地，前端显影照样要它
        apply_layout(ctx)
        return
    if obs_path.is_file():
        ctx["observation"] = json.loads(obs_path.read_text(encoding="utf-8"))
        log("Identification record already exists; skipping duplicate billing")
        apply_layout(ctx)
        _emit_identify_preview(ctx)
        return
    if not (os.environ.get("TOKENHUB_API_KEY") or "").strip():
        log("Identification skipped: TOKENHUB_API_KEY missing", "hi")
        # 没 key 也要有腿：这正是本地几何存在的意义
        apply_layout(ctx)
        return

    stage("identify", "Identification and observation record")
    context = {}
    for name in ("observation_context.json", "context.json"):
        candidate = work / name
        if candidate.is_file():
            context = json.loads(candidate.read_text(encoding="utf-8"))
            break
    log("Vision model identifying (about 10 s, billed per token)…", "hi")
    obs = None
    last_error = None
    for attempt in (1, 2):
        try:
            obs = identify.build(work, context)
            break
        except Exception as exc:  # noqa: BLE001
            last_error = str(exc)
            log(f"Identification failed (attempt {attempt}): {exc}", "hi")
            if attempt == 1:
                time.sleep(2)
    if obs is None:
        # 失败也落盘：别让「特征没生成」既不可见又无处可查
        try:
            (work / "identify_error.json").write_text(
                json.dumps({"error": last_error,
                            "at": time.strftime("%Y-%m-%dT%H:%M:%SZ")},
                           ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError:
            pass
        log(f"Identification failed; record left empty: {last_error}", "hi")
        # 模型挂了但抠图还在：几何布局兜住显影，别让整只标本没有腿
        apply_layout(ctx)
        return
    ctx["observation"] = obs
    apply_layout(ctx)
    taxon = obs["taxon"]
    note = f"{taxon.get('name_zh') or 'Unidentified'} · confidence {round(float(taxon.get('confidence') or 0), 2)}"
    if obs["provenance"].get("needs_review"):
        note += " · needs review"
    log(f"Identification complete · {note}", "ok")
    anim = obs["animation"]
    log(f"Animation · wings {anim['wing']['hz']} Hz · step {anim['leg']['hz']} Hz · "
        f"antenna {anim['antenna']['style']}", "")
    stage_done("identify", note)
    _emit_identify_preview(ctx)


# ---------------------------------------------------------------- 交付
def deliver(ctx):
    work = ctx["work"]
    out = work / "deliver"
    out.mkdir(exist_ok=True)
    glb = out / "specimen_rigged.glb"
    static_mode = bool(ctx.get("static_fallback"))
    # 有烘焙动画就用动画版，否则用原始绑定产物
    shutil.copyfile(ctx.get("glb") or ctx["candidate"], glb)

    # 摆正：单图生成回来的 GLB 三条轴没有保证（实测六只里五只歪 20°~75°，
    # 有一只卡在 YZ 对角线上），灯箱那套几何却默认 +Z 朝外、+Y 竖直。
    # 这里按主轴把它转到该约定上，再按腹部体量补 180°，最后复核残差。
    orientation = None
    try:
        import orientation as O
        photo = work / "prepared" / "edited.png"
        # 背腹正负优先听视觉判读：几何四条证据在展翅类会整体反向（猫头鹰蛾三条全反），
        # 视觉答不出来时 dorsal_hint 为 None，analyze 自动退回几何投票。
        res = O.analyze(glb, photo=photo if photo.is_file() else None,
                        dorsal_hint=ctx.get("dorsal_hint"))
        if res.get("apply"):
            O.apply(glb, res["rotation"])
        res.pop("rotation", None)
        res["verified"] = O.verify(glb, photo=photo if photo.is_file() else None)
        orientation = res
        log(f"Orientation normalised · thin axis {res['thin_axis_label']} off by {res['tilt_deg']:.0f}° · "
            f"in-plane {res['spin_deg']:.0f}° · verified thin axis→Z {res['verified']['thin_to_z_deg']:.1f}°", "ok")
    except Exception as exc:  # noqa: BLE001
        log(f"Orientation normalisation skipped · {exc}", "")

    # baked_clips 以最终 GLB 里实际存在的 animations 为准（复跑/续跑都不会漏）
    baked = ctx.get("baked_clips", [])
    if not static_mode:
        try:
            from glb_tools import load_glb
            baked = [a.get("name") for a in load_glb(glb)[0].get("animations", [])]
        except Exception:  # noqa: BLE001
            baked = ctx.get("baked_clips", [])

    # 静态兜底：没有骨骼，仍然算一件可展示的标本（不再导出点云）
    if static_mode:
        joints, chains = 0, 0
        config = {}
    else:
        joints = json.loads((work / "rig_report.json").read_text(encoding="utf-8"))["bone_count"]
        config = json.loads((work / "rig_config.json").read_text(encoding="utf-8"))
        chains = len(config.get("chains", []))

    # 头方向：autorig 在 rig_config 里就定好了 Head/Abdomen，与蒙皮成败无关——
    # 静态兜底也保留，前端贴灯箱时据此把头转到朝上（模型本地坐标单位向量）
    head_axis = None
    try:
        rig_pos = {j["name"]: np.array(j["position"], float)
                   for j in json.loads((work / "rig_config.json").read_text(encoding="utf-8")).get("joints", [])}
        if {"Head", "Abdomen"} <= set(rig_pos):
            vec = rig_pos["Head"] - rig_pos["Abdomen"]
            norm = float(np.linalg.norm(vec))
            if norm > 1e-6:
                head_axis = [round(float(c), 4) for c in (vec / norm)]
    except Exception as exc:  # noqa: BLE001
        log(f"Head direction read skipped · {exc}", "")
    if orientation and orientation.get("apply"):
        # 已经摆正过：本地 +Y 就是头朝上，前端不用再做头向旋转
        head_axis = [0.0, 1.0, 0.0]
    if head_axis is None:
        # 跳过绑骨骼后没有 Head/Abdomen 可读：用几何启发摆正——虫体三轴里
        # 「第二长」的是头尾（最长常是腿展/翅展，最短是背腹厚），头端取横向
        # 散布更大的一端（触角/复眼比圆鼓的腹部更展开）。纯启发式，头尾正负
        # 偶尔会翻，要精确头向仍需恢复绑骨骼链路。
        try:
            from glb_tools import load_glb, geometry
            doc, binary = load_glb(glb)
            pts = np.concatenate([piece["positions"] for piece in geometry(doc, binary)])
            extents = np.ptp(pts, axis=0)
            axis = int(np.argsort(extents)[1])            # 第二长轴 = 头尾
            other = [i for i in range(3) if i != axis]
            coord = pts[:, axis]
            lo, hi = float(coord.min()), float(coord.max())
            head_sign = 1.0
            if hi - lo > 1e-6:
                band = (hi - lo) * 0.18                   # 两端各取一小段比横向散布
                near_lo = pts[np.abs(coord - lo) < band]
                near_hi = pts[np.abs(coord - hi) < band]
                if len(near_lo) > 4 and len(near_hi) > 4:
                    spread_lo = float(np.std(near_lo[:, other]))
                    spread_hi = float(np.std(near_hi[:, other]))
                    if abs(spread_hi - spread_lo) > 0.02 * max(spread_hi, spread_lo):
                        head_sign = 1.0 if spread_hi > spread_lo else -1.0
            head_axis = [0.0, 0.0, 0.0]
            head_axis[axis] = round(head_sign, 4)
            log(f"Head direction fallback: {'XYZ'[axis]} axis · head facing {'positive' if head_sign > 0 else 'negative'} (geometric heuristic)", "")
        except Exception as exc:  # noqa: BLE001
            log(f"Head direction fallback skipped · {exc}", "")

    pos = {j["name"]: np.array(j["position"], float) for j in config.get("joints", [])}
    body = float(np.linalg.norm(pos["Head"] - pos["Abdomen"])) if {"Head", "Abdomen"} <= set(pos) else 0.0
    tips = [p for name, p in pos.items() if name.endswith("_tip") and name.startswith("leg_")]
    spread = float(np.max([np.linalg.norm(a - b) for a in tips for b in tips])) if len(tips) > 1 else body

    if static_mode:
        # 没有骨骼就没有关节可量：退回到网格包围盒，至少让卡片上的尺寸不是 0
        try:
            from glb_tools import load_glb, geometry
            doc, binary = load_glb(glb)
            pts = np.concatenate([piece["positions"] for piece in geometry(doc, binary)])
            extents = np.ptp(pts, axis=0)
            spread = float(np.max(extents))
            body = float(np.median(extents))
        except Exception as exc:  # noqa: BLE001
            log(f"Static size estimate skipped · {exc}", "")
    obs = ctx.get("observation")
    if obs is None and (work / "observation.json").is_file():
        obs = json.loads((work / "observation.json").read_text(encoding="utf-8"))
    taxon = (obs or {}).get("taxon") or {}
    species = taxon.get("name_zh") or "Unidentified"
    latin = taxon.get("scientific") or "—"

    # 模型看图识别出的整块档案，前端 05/06 屏直接展示，不再让用户手填名字
    ident = (obs or {}).get("identification") or {}
    morph = (obs or {}).get("morphology") or {}
    eco = (obs or {}).get("ecology") or {}
    habitat = (obs or {}).get("habitat") or {}
    record = {
        "name_zh": taxon.get("name_zh"),
        "scientific": taxon.get("scientific"),
        "classification": taxon.get("classification") or [],
        "confidence": taxon.get("confidence"),
        "needs_review": ((obs or {}).get("provenance") or {}).get("needs_review"),
        "features": ident.get("features") or [],
        # 形态特征
        "wingspan_cm": morph.get("wingspan_cm") or [],
        "body_length_cm": morph.get("body_length_cm") or [],
        "colors": morph.get("colors") or [],
        "patterns": morph.get("patterns") or [],
        "structures": morph.get("structures") or [],
        # 「特殊特征」在识别 schema 里叫 sex_dimorphism（含尾突/触角等特殊结构）
        "special_features": morph.get("sex_dimorphism"),
        # 生态知识
        "activity": eco.get("activity"),
        "diet": eco.get("diet"),
        "lifecycle": eco.get("lifecycle") or [],
        "reproduction": eco.get("reproduction"),
        "behaviors": eco.get("behaviors") or [],
        "lifespan": eco.get("adult_lifespan"),
        # 生境与分布
        "habitat_types": habitat.get("types") or [],
        "seasonality": habitat.get("seasonality"),
        "habitat_relation": habitat.get("relationship"),
        "notes": (obs or {}).get("notes"),
        # 分散字段用的分组（观察记录 / 灯诱 / 环境 / 生境），来自 observation_context.json
        "encounter": (obs or {}).get("encounter") or {},
    }

    # 把验证阶段的降级结论并进动画参数，前端据此决定整只静态 / 只动一部分
    anim = dict((obs or {}).get("animation") or {})
    scope = ctx.get("animation_scope") or {"scope": "full", "disabled_chains": []}
    anim["scope"] = scope.get("scope", "full")
    if scope.get("disabled_chains"):
        anim["disabled_chains"] = scope["disabled_chains"]
    if anim["scope"] == "static":
        anim["preset"] = "static"
    # 识别缺失时（IDENTIFY=0 / 没 key / 模型失败）退到本地几何布局，report 与 catalog 才不留空
    layout = (obs or {}).get("display_layout") or ctx.get("geometry_layout") or {}
    taxon_text = " ".join([species, latin, *(taxon.get("classification") or [])])
    wing_chain = any(chain.get("kind") == "wing" for chain in config.get("chains", []))
    visible_wings = not re.search(r"鞘翅|coleoptera|甲虫|天牛|beetle|weevil", taxon_text, re.I) and (
        wing_chain or "wings" in baked or re.search(r"鳞翅|蛾|蝶|moth|butterfl", taxon_text, re.I))
    kind = layout.get("kind") or ("winged" if visible_wings else "ground")

    report = {
        "glb": str(glb), "joints": joints,
        "selected_axis": ctx["selected_axis"],
        "chains": chains,
        "body_length_model_units": round(body, 4),
        "leg_span_model_units": round(spread, 4),
        "species": species, "latin": latin,
        "observation": str(work / "observation.json") if obs else None,
        "animation": anim or None,
        "kind": kind, "display_layout": layout, "record": record,
        "static_fallback": static_mode,
        "head_axis": head_axis,
        # 朝向归一的依据：主轴、偏角、平面内翻转、复核残差（摆不正时这里能看出原因）
        "orientation": orientation,
        "stages": ["cutout", "prepare", "generate", "inspect"]
                  + (["identify"] if obs else []),
        "baked_clips": baked,
        "notes": ["GLB embeds PBR textures and an FK skeleton"
                  if not static_mode else "GLB embeds PBR textures; rigging failed, switching to static display",
                  "Dimensions are model units; no real-world scale calibration",
                  "Structures not visible in the single view are inferred; FK only, no IK; keyframes baked into GLB animations",
                  {"full": "Animation scope: all appendages",
                   "partial": "Animation scope: some appendages (" + "、".join(scope.get("disabled_chains", [])) + " switched to static)",
                   "static": "Animation scope: static display (rigging failed; idle animation disabled)"}[anim["scope"]]],
    }
    (work / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    emit(ev="progress", p=100)
    emit(ev="done", glb=f"work/{work.name}/deliver/{glb.name}",
         cutout=cutout_url(ctx),
         info={"joints": joints, "selected_axis": ctx["selected_axis"],
               "wingspan": f"{spread:.2f} u", "bodyLength": f"{body:.2f} u", "mass": "Not weighed",
               "species": species, "latin": latin, "chains": chains,
               "record": record,
               "kind": kind, "display_layout": layout,
               "animation": anim or None,
               "head_axis": head_axis,
               "static_fallback": static_mode,
               "captured_at": ctx.get("captured_at", "")})
    if static_mode:
        log(f"Output: {glb.name} · static display (no skeleton)", "hi")
    else:
        log(f"Output: {glb.name} · FK {joints} joints / {chains} appendage chains", "ok")


# ---------------------------------------------------------------- 入口
def resume_context(ctx):
    """从磁盘恢复已完成的产物，支持从中间阶段复跑。"""
    work = ctx["work"]
    prepared = work / "prepared" / "prepared_manifest.json"
    if prepared.is_file():
        ctx["prepared_manifest"] = prepared
    manifest = work / "input_manifest.json"
    if manifest.is_file():
        ctx["selected_axis"] = json.loads(manifest.read_text(encoding="utf-8")).get("selected_axis")
    animated = work / "insect_animated.glb"
    for key, path in (("generated", work / "generation" / "generated.glb"),
                      ("inspection", work / "inspection"),
                      ("candidate", work / "insect_rigged_candidate.glb"),
                      ("glb", animated),
                      ("validation", work / "validation.json")):
        if path.exists():
            ctx[key] = path
    report = work / "report.json"
    if report.is_file():
        try:
            ctx["baked_clips"] = json.loads(report.read_text(encoding="utf-8")).get("baked_clips", [])
        except json.JSONDecodeError:
            pass
    # 从 generate 之后续跑会跳过 identify：把上次的几何布局读回来，report 才不会丢 layout
    layout_file = work / "inspection" / "display_layout.json"
    if layout_file.is_file():
        try:
            ctx["geometry_layout"] = json.loads(layout_file.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            pass
    # 复跑时沿用上次的动画降级结论，免得从 animate 续跑就把「静态」忘了
    validation = work / "validation.json"
    if validation.is_file():
        try:
            data = json.loads(validation.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            data = {}
        failed = data.get("failed_chains") or []
        if failed:
            ctx["animation_scope"] = {"scope": "partial" if len(failed) <= 2 else "static",
                                      "disabled_chains": failed}
        else:
            ctx["animation_scope"] = {"scope": "full", "disabled_chains": []}


def mock_frames(work):
    if not MOCK_IMAGE.is_file():
        raise SystemExit(f"Missing mock photo: {MOCK_IMAGE}")
    src = work / "mock"
    src.mkdir(parents=True, exist_ok=True)
    frames = {}
    for axis in AXES:
        target = src / f"UNIT07_{axis}.png"
        shutil.copyfile(MOCK_IMAGE, target) if not target.exists() else None
        frames[axis] = target
    return frames


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--work", required=True, help="job directory (absolute path)")
    cli.add_argument("--frames", help="JSON: [{axis,path}]; defaults to the mock photo")
    cli.add_argument("--mock", action="store_true", help="use the photos in assets/mock as the three axis frames")
    cli.add_argument("--resume-job")
    cli.add_argument("--only", help="stop after the given stage (debugging)")
    cli.add_argument("--from", dest="start_at", help="start from the given stage (re-run)")
    cli.add_argument("--captured-at", default="")
    args = cli.parse_args()

    # 单独跑流水线时也把腾讯云域名摘出系统代理（bridge 拉起时会先做一遍，这里是直跑兜底）
    cloud_gen.ensure_network()

    work = Path(args.work).resolve()
    work.mkdir(parents=True, exist_ok=True)
    if args.frames:
        frames = {item["axis"].upper(): Path(item["path"]).resolve() for item in json.loads(args.frames)}
    else:
        frames = mock_frames(work)

    ctx = {"work": work, "frames": frames,
           "resume_job": args.resume_job, "captured_at": args.captured_at}

    stages = [("cutout", stage_cutout), ("prepare", stage_prepare),
              ("identify", stage_identify), ("generate", stage_generate), ("inspect", stage_inspect)]
    if args.start_at:
        names = [name for name, _ in stages]
        if args.start_at not in names:
            raise SystemExit(f"Unknown stage {args.start_at}; available: {', '.join(names)}")
        stages = stages[names.index(args.start_at):]
        resume_context(ctx)
    try:
        for name, fn in stages:
            # 已经退到静态兜底：没有骨骼，验证/动画都没有意义，直接跳过
            if ctx.get("static_fallback") and name in ("validate", "animate"):
                continue
            try:
                fn(ctx)
            except Exception as exc:  # noqa: BLE001
                detail = (str(exc).strip().splitlines() or [exc.__class__.__name__])[0][:160]
                if name in ("rig", "validate") and not ctx.get("static_fallback"):
                    log(f"{'Rigging' if name == 'rig' else 'Rig validation'} failed → falling back to static display without animation: {detail}", "hi")
                    ctx["static_fallback"] = True
                    ctx["candidate"] = ctx.get("generated")
                    ctx["animation_scope"] = {"scope": "static", "disabled_chains": []}
                    emit(ev="stage", id=name, state="done", detail="Degraded: static display")
                    continue
                raise
            if ctx.get("pending"):
                return 3
            if args.only == name:
                emit(ev="halted", stage=name)
                return 0
        # 已跳过绑骨骼：按静态标本交付，用生成的原生 GLB 作为交付件
        ctx["static_fallback"] = True
        ctx["candidate"] = ctx.get("generated")
        deliver(ctx)
        return 0
    except Exception as exc:  # noqa: BLE001
        emit(ev="error", msg=str(exc), trace=traceback.format_exc(limit=4))
        return 1


if __name__ == "__main__":
    sys.exit(main())
