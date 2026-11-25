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
            "generate": (26, 82), "inspect": (82, 90), "rig": (90, 94),
            "validate": (94, 96), "animate": (96, 98)}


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
        raise RuntimeError(f"{Path(cmd[0]).name} 退出码 {proc.returncode}：" + " / ".join(tail))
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
        return {"valid": False, "note": f"无法读取：{exc}"}
    width, height = image.size
    if not (128 < width < 5000 and 128 < height < 5000):
        return {"valid": False, "note": f"尺寸 {width}×{height} 超出 128–5000"}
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
        return {"valid": False, "note": f"前景仅 {fraction * 100:.1f}%，主体缺失"}
    spread = float(np.std(rgb[subject])) if subject.any() else 0.0
    if spread < 0.02:
        return {"valid": False, "note": "主体区域几乎无对比度，可能是空舱"}
    return {"valid": True, "note": f"{width}×{height} · 前景 {fraction * 100:.1f}% · {method}",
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
        log(f"原图 · {note}", "ok" if result["valid"] else "")
        entry = {"axis": axis, "path": str(target)}
        if result["valid"] and selected is None:
            selected = axis
            entry["assessment"] = {"valid": True, "review_note": note}
            entry["view"] = "unknown"
        else:
            entry["assessment"] = {"valid": None}
        candidates.append(entry)
    if selected is None:
        raise RuntimeError("照片不可用，需要上游重拍")

    manifest = {"candidates": candidates, "selected_axis": selected,
                "selection_note": f"单图输入（{selected}）"}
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
    note = (f"透明底 RGBA，前景占比 {fraction * 100:.1f}%，背景 alpha=0，尺寸 {primary['path'].split('/')[-1]}"
            if ok else "抠图前景比例异常或缺少透明背景")
    return ok, note, stats


def cutout_mode():
    """auto：有 TokenHub key 就走生成式编辑；edit：失败直接报错；local：只用本地抠图。"""
    mode = (os.environ.get("CUTOUT_MODE") or "auto").strip().lower()
    if mode not in ("auto", "edit", "local"):
        raise RuntimeError("CUTOUT_MODE 只能是 auto / edit / local")
    if mode == "local":
        return "local"
    if not image_edit.enabled():
        if mode == "edit":
            raise RuntimeError("CUTOUT_MODE=edit 但缺少 TOKENHUB_API_KEY")
        return "local"
    return "edit"


def stage_cutout(ctx):
    stage("cutout", "输入检查与去背")
    _ingest(ctx)
    work = ctx["work"]
    prepared = work / "prepared"
    prepared.mkdir(parents=True, exist_ok=True)
    mode = cutout_mode()
    if mode == "edit":
        try:
            info = image_edit.run(work, prepared)
            log(f"生成式图像编辑完成 · {info['model']} · {info['seconds']}s · "
                f"{info['tokens'] or '—'} tokens · 前景 {info['fraction']:.1%}", "ok")
        except Exception as exc:  # noqa: BLE001
            if (os.environ.get("CUTOUT_MODE") or "").strip().lower() == "edit":
                raise RuntimeError(f"生成式图像编辑失败：{exc}") from exc
            log(f"生成式图像编辑失败：{exc}", "hi")
            log("回退技能内置本地抠图（source_alpha / 用户 mask / rembg）")
            mode = "local"
    if mode == "local":
        log("使用技能内置本地抠图（source_alpha / 用户 mask / rembg）")
        try:
            what = P.prepare(work / "input_manifest.json", prepared, size=1024)
        except FileExistsError:
            what = json.loads((prepared / "prepared_manifest.json").read_text(encoding="utf-8"))
    else:
        what = json.loads((prepared / "prepared_manifest.json").read_text(encoding="utf-8"))
    primary = what["primary"]
    log(f"抠图完成 {Path(primary['path']).name} · {what['payload']['resolution']}² · "
        f"{what['payload']['raw_bytes'] // 1024} KB", "ok")
    progress("cutout", 0.8)
    emit(ev="artifact", kind="contact_sheet", path=str(prepared / "contact_sheet.jpg"))
    ok, note, stats = review_cutout(prepared / "prepared_manifest.json")
    for warning in (stats.get("warnings") or []):
        log(f"质检提醒：{warning}")
    if not ok:
        raise RuntimeError(f"抠图未通过自动质检：{note}")
    log(f"抠图质检通过 · {note}", "ok")
    ctx["prepared_manifest"] = prepared / "prepared_manifest.json"
    stage_done("cutout", "透明底 PNG 就绪")


# ---------------------------------------------------------------- 3 清单审批 + 干跑
def stage_prepare(ctx):
    stage("prepare", "生成输入校验")
    path = ctx["prepared_manifest"]
    data = json.loads(path.read_text(encoding="utf-8"))
    _, note, _ = review_cutout(path)
    data["views"] = []
    data["requires_review"] = False
    quality = data["primary"].setdefault("quality", {})
    quality.update({"approved": True})
    # 保留生成式编辑写的 method/review_note，别把 generative_image_edit 抹成本地抠图
    quality.setdefault("method", "local_cutout")
    quality.setdefault("review_note", f"自动质检：{note}")
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    log("prepared_manifest.json 已批准 · views=[] · 单图输入", "ok")
    try:
        summary = _dry_run(path)
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"单图输入不符合生成接口：{exc}")
    log(f"干跑校验通过 · {summary['images'][0]['width']}×{summary['images'][0]['height']} · "
        f"base64 {summary['base64_bytes'] // 1024} KB", "ok")
    stage_done("prepare", "单图输入合规")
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
        log(f"去绿跳过 · {exc}", "warn")
        return
    log(f"生成贴图去绿 · 绿溢 {stats['green_excess_before']:.1f} → "
        f"{stats['green_excess_after']:.1f} · {stats['texture']}", "ok")


def stage_generate(ctx):
    stage("generate", "单图生成 3D")
    work = ctx["work"] / "generation"
    work.mkdir(parents=True, exist_ok=True)
    existing = Path(ctx.get("generated") or work / "generated.glb")
    if existing.is_file():
        ctx["generated"] = existing
        log(f"复用已下载的 GLB · {existing.stat().st_size // 1024} KB", "ok")
        emit(ev="artifact", kind="glb", path=str(existing))
        stage_done("generate", "已有 GLB")
        return
    if not ctx.get("resume_job") and not cloud_gen.has_credentials():
        raise RuntimeError(cloud_gen.MISSING_CREDENTIALS)
    log(f"调用混元 3D · {cloud_gen.describe_request()}", "hi")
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
def stage_inspect(ctx):
    stage("inspect", "解剖结构与投影")
    out = ctx["work"] / "inspection"
    if not out.exists():
        run([SCRIPTS / "inspect_model.py", "--model", ctx["generated"], "--out", out])
    meta = json.loads((out / "projection.json").read_text(encoding="utf-8"))
    bounds = meta["bounds"]
    span = np.subtract(bounds[1], bounds[0])
    log(f"模型包围盒 {span[0]:.2f} × {span[1]:.2f} × {span[2]:.2f}")
    for view in ("XY", "XZ", "ZY"):
        for suffix in ("front", "back"):
            candidate = out / f"{view}_{suffix}.png"
            if candidate.is_file():
                emit(ev="artifact", kind="projection", path=str(candidate), label=f"{view}-{suffix}")
    ctx["inspection"] = out
    stage_done("inspect", "六向投影已生成")


# ---------------------------------------------------------------- 6 FK 绑定
def _prune_empty_chains(config_path, error_text):
    """剔除「一个顶点都没分到」的附肢链，再降级重试。

    真实照片生成的模型常有细足与躯干粘连：投影凸包把足根整段吞进躯干区，
    那几条链的关节就永远拿不到顶点。与其整只放弃，不如把这几条链去掉，
    并把 anatomy 改成实际条数，让其余附肢正常蒙皮。
    """
    match = re.search(r"Nonterminal joints without influence:\s*\[([^\]]*)\]", error_text)
    if not match:
        return False
    names = set(re.findall(r"'([^']+)'", match.group(1)))
    path = Path(config_path)
    config = json.loads(path.read_text(encoding="utf-8"))
    dropped = [c["name"] for c in config["chains"] if names & set(c["joints"])]
    if not dropped:
        return False
    doomed = {j for c in config["chains"] if c["name"] in dropped for j in c["joints"]}
    config["chains"] = [c for c in config["chains"] if c["name"] not in dropped]
    config["joints"] = [j for j in config["joints"] if j["name"] not in doomed]
    config["anatomy"] = {"leg_chains": sum(1 for c in config["chains"] if c.get("kind") == "leg"),
                         "antenna_chains": sum(1 for c in config["chains"] if c.get("kind") == "antenna")}
    path.write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")
    log(f"降级：剔除 {len(dropped)} 条无法蒙皮的附肢链（{', '.join(dropped)}）", "hi")
    return True


def stage_rig(ctx):
    stage("rig", "定位关节与 FK 蒙皮")
    import autorig

    config = ctx["work"] / "rig_config.json"
    candidate = ctx["work"] / "insect_rigged_candidate.glb"
    report = ctx["work"] / "rig_report.json"

    # 识别已前置：绑骨前就拿到 winged/ground，据此决定是否给翅膀上链。
    # 识别失败/跳过时 kind 为空，autorig 退回纯几何启发式（现状）。
    obs = ctx.get("observation") or {}
    layout = obs.get("display_layout") or {}
    kind = layout.get("kind") or ""
    ctx["kind"] = kind
    if kind:
        log(f"识别判定：{'有翅 winged' if kind == 'winged' else '无翅 ground'}，绑骨按此分支", "")

    def skin():
        """按现有 config 蒙皮；失败抛 RuntimeError（带脚本 stderr 尾巴）。"""
        for stale in (candidate, report):
            if stale.exists():
                stale.unlink()
        return run([SCRIPTS / "rig_model.py", "--model", ctx["generated"], "--config", config,
                    "--out", candidate, "--report", report])

    summary, out, last, probe = None, None, None, None

    # ---- A. 模型做判断：读附肢候选表 + 六向投影，决定哪些簇拼成足/触角、哪端是头
    # 几何只负责"有哪些候选"，语义判断交给模型；不合规会被 rig_plan.check 打回，
    # 蒙皮失败则把报错回喂给它再试一轮。拿不到方案就整体回落到 B。
    try:
        import rig_plan
    except Exception:  # noqa: BLE001
        rig_plan = None
    if rig_plan is not None and rig_plan.available():
        try:
            probe = autorig.analyze(ctx["generated"], emit=log, kind=kind)
            brief = autorig.summarize(probe)
            log(f"候选附肢簇 {len(brief['clusters'])} 条（长度/粗细已按 span 归一化）· "
                f"交给模型判断结构与头端")
            plan, meta, error = None, {}, None
            for round_index in (1, 2):
                try:
                    plan, meta = rig_plan.propose(brief, ctx.get("inspection"),
                                                  feedback=error, previous=plan, kind=kind)
                except RuntimeError as exc:
                    error = str(exc)
                    log(f"第 {round_index} 轮方案不可用：{error}"[:200], "hi")
                    continue
                log(f"模型方案 · {len(plan['legs'])} 足 / {len(plan['antennae'])} 触角 · "
                    f"head {plan['head_end']} · 置信度 {meta.get('confidence', 0):.2f} · "
                    f"{meta.get('seconds')}s / {meta.get('tokens')} tok", "ok")
                try:
                    if config.exists():
                        config.unlink()
                    summary = autorig.build_config(ctx["generated"], config, emit=log,
                                                   plan=plan, ctx=probe)
                    out = skin()
                    # 模型的动画意图单独存一份，animate 阶段照着它烘焙关键帧
                    if plan.get("motion"):
                        (ctx["work"] / "motion.json").write_text(
                            json.dumps(plan["motion"], ensure_ascii=False, indent=2),
                            encoding="utf-8")
                    break
                except Exception as exc:  # noqa: BLE001 —— 方案这条路崩了也不该拖垮整只
                    error, last = str(exc), exc
                    log(f"模型方案没通过：{error}"[:200], "hi")
        except Exception as exc:              # noqa: BLE001 —— analyze 本身没过（躯干分不出等）
            last = exc
            log(f"几何分析没通过（{str(exc)[:120]}），改用分区参数重试", "hi")

    # ---- B. 几何启发式兜底：模型不可用、置信度过低、或两轮方案都过不了
    # 分辨率也进重试：200 万面级别的高模在 400² 剪影里细足会糊成一簇，
    # 提高分辨率反而能重新分出足与触角（pro 3.1 模型就是这么救回来的）。
    if out is None:
        attempts = [(0.025, 0.97, 400), (0.025, 0.97, 500), (0.02, 0.9, 600), (0.03, 1.0, 600)]
        for index, (body_ratio, region_scale, resolution) in enumerate(attempts, 1):
            try:
                # 第一组参数与 analyze 的默认值一致，直接复用已算好的几何，省一次采样
                reuse = probe if (index == 1 and probe is not None
                                  and abs(body_ratio - 0.025) < 1e-9 and resolution == 400) else None
                summary = autorig.build_config(ctx["generated"], config, emit=log,
                                               body_ratio=body_ratio, region_scale=region_scale,
                                               resolution=resolution, ctx=reuse, kind=kind)
                if index == 1:
                    log(f"自动定位 {summary['joint_count']} 个关节 · {summary['legs']} 条足链 · "
                        f"{summary['antennae']} 条触角链", "ok")
                out = skin()
                break
            except RuntimeError as exc:
                last = exc
                log(f"第 {index} 次分区参数未通过蒙皮校验，换参数重试：{exc}"[:180])
    # 参数试完仍失败，且原因是「关节没分到顶点」时，按链降级再试
    for _ in range(3):
        if out is not None or not config.exists() or not _prune_empty_chains(config, str(last)):
            break
        try:
            out = skin()
        except RuntimeError as exc:
            last = exc
            log(f"降级后仍未通过：{exc}"[:180])
    if out is None:
        raise RuntimeError(f"自动绑定失败：{last}")
    summary = summary or {}
    chains = json.loads(Path(config).read_text(encoding="utf-8")).get("chains", [])
    log(f"实际绑定：{len(chains)} 条附肢链（选链来源 {summary.get('source', 'heuristic')}）")
    log(f"蒙皮完成 · 顶点 {out.get('vertex_count', 0):,} · 三角面 {out.get('triangle_count', 0):,} · "
        f"最多 2 骨/顶点（髋/股/胫/跗按本次模型几何取段）", "ok")
    ctx["candidate"] = candidate
    stage_done("rig", f"{summary.get('joint_count', 0)} 关节")


# ---------------------------------------------------------------- 7 验证
def stage_validate(ctx):
    """绑定验证。结构性问题（权重未归一/逆绑定矩阵错）才中断；
    个别附肢的压力测试超标时降级动画，而不是把整个标本判死。"""
    stage("validate", "绑定验证")
    report = ctx["work"] / "validation.json"
    if report.exists():
        report.unlink()
    config = json.loads((ctx["work"] / "rig_config.json").read_text(encoding="utf-8"))
    chain_defs = config.get("chains", [])
    chains = [chain["name"] for chain in chain_defs]
    # 翅膀不做动画：其变形测试失败是预期的，单独标记静态（进 disabled_chains），
    # 但不计入决定「整只是否 static」的失败数，避免拖累足/触角的待机动画。
    wing_names = {chain["name"] for chain in chain_defs if chain.get("kind") == "wing"}
    out = run([SCRIPTS / "validate_rig.py", "--model", ctx["candidate"],
               "--config", ctx["work"] / "rig_config.json", "--report", report,
               "--allow-degrade"])

    failed = out.get("failed_chains") or []
    non_wing_failed = [f for f in failed if f not in wing_names]
    if not failed:
        scope = {"scope": "full", "disabled_chains": []}
        log(f"验证通过 · skin/JOINTS_0/WEIGHTS_0/逆绑定矩阵 · 15° 变形测试 {len(out.get('tests', []))} 项", "ok")
        stage_done("validate", "passed")
    else:
        # 翅膀失败不计入 static 判定；足/触角：少量抖动 → 只关这几条，大面积 → 整只静态
        if not non_wing_failed:
            scope_name = "partial"          # 只有翅膀失败：翅膀静态，其余照常
        else:
            scope_name = "partial" if len(non_wing_failed) <= max(2, len(chains) // 4) else "static"
        scope = {"scope": scope_name, "disabled_chains": failed}
        detail = "、".join(failed)
        if scope_name == "partial":
            log(f"验证降级 · {len(non_wing_failed) or len(failed)}/{len(chains)} 条附肢未过压力测试"
                f"（{detail}）→ 这些链静态，其余保留待机动画", "hi")
            stage_done("validate", f"降级：{len(failed)} 链静态")
        else:
            log(f"验证降级 · {len(non_wing_failed)}/{len(chains)} 条附肢未过压力测试（{detail}）→ "
                f"整只改为静态展示，不做动画", "hi")
            stage_done("validate", "降级：静态")

    ctx["animation_scope"] = scope
    ctx["validation"] = report


# ---------------------------------------------------------------- 7.5 动画
def stage_animate(ctx):
    """把模型在 rig_plan 里给的动画意图烘焙成关键帧，写进 GLB 的 animations。

    只在有绑定产物时跑；静态兜底没有骨骼，直接跳过。没有 motion.json 时
    回退到 observation.json 的 animation 参数块，再没有就用默认待机。
    """
    stage("animate", "烘焙动画")
    candidate = ctx.get("candidate")
    if not candidate or not Path(candidate).is_file():
        log("无绑定产物，跳过动画烘焙")
        return
    work = ctx["work"]
    out = work / "insect_animated.glb"
    cmd = [TOOLS / "animate.py", "--model", candidate,
           "--config", work / "rig_config.json", "--out", out]
    if (work / "motion.json").is_file():
        cmd += ["--motion", work / "motion.json"]
    if (work / "observation.json").is_file():
        cmd += ["--observation", work / "observation.json"]
    result = run(cmd)
    # 动画版单独记一个 ctx["glb"] 交付用；candidate 保持未动画版
    ctx["glb"] = out
    ctx["baked_clips"] = result.get("clip_names", [])
    log(f"烘焙 {result.get('clips')} 条动画 · {result.get('channels')} 条通道 · "
        f"{'、'.join(result.get('clip_names', []))}", "ok")
    stage_done("animate", f"{result.get('clips')} clips")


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
        log("识别与观察记录已跳过（IDENTIFY=0）")
        return
    if obs_path.is_file():
        ctx["observation"] = json.loads(obs_path.read_text(encoding="utf-8"))
        log("识别记录已存在，跳过重复计费")
        _emit_identify_preview(ctx)
        return
    if not (os.environ.get("TOKENHUB_API_KEY") or "").strip():
        log("识别跳过：缺少 TOKENHUB_API_KEY", "hi")
        return

    stage("identify", "识别与观察记录")
    context = {}
    for name in ("observation_context.json", "context.json"):
        candidate = work / name
        if candidate.is_file():
            context = json.loads(candidate.read_text(encoding="utf-8"))
            break
    log("视觉模型识别中（约 10 秒，按 token 计费）…", "hi")
    obs = None
    last_error = None
    for attempt in (1, 2):
        try:
            obs = identify.build(work, context)
            break
        except Exception as exc:  # noqa: BLE001
            last_error = str(exc)
            log(f"识别失败（第 {attempt} 次）：{exc}", "hi")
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
        log(f"识别失败，记录留空：{last_error}", "hi")
        return
    ctx["observation"] = obs
    taxon = obs["taxon"]
    note = f"{taxon.get('name_zh') or '待鉴定'} · 置信度 {round(float(taxon.get('confidence') or 0), 2)}"
    if obs["provenance"].get("needs_review"):
        note += " · 需人工复核"
    log(f"识别完成 · {note}", "ok")
    anim = obs["animation"]
    log(f"动画参数 · 翅 {anim['wing']['hz']} Hz · 步频 {anim['leg']['hz']} Hz · "
        f"触角 {anim['antenna']['style']}", "")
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
        log(f"头方向读取跳过 · {exc}", "")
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
            log(f"头方向兜底：{'XYZ'[axis]} 轴 · 头朝{'正' if head_sign > 0 else '负'}方向（几何启发）", "")
        except Exception as exc:  # noqa: BLE001
            log(f"头方向兜底跳过 · {exc}", "")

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
            log(f"静态尺寸估算跳过 · {exc}", "")
    obs = ctx.get("observation")
    if obs is None and (work / "observation.json").is_file():
        obs = json.loads((work / "observation.json").read_text(encoding="utf-8"))
    taxon = (obs or {}).get("taxon") or {}
    species = taxon.get("name_zh") or "待鉴定"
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
    layout = (obs or {}).get("display_layout") or {}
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
        "stages": ["cutout", "prepare", "generate", "inspect"]
                  + (["identify"] if obs else [])
                  + ([] if static_mode else ["rig", "validate", "animate"]),
        "baked_clips": baked,
        "notes": ["GLB 内嵌 PBR 纹理与 FK 骨骼"
                  if not static_mode else "GLB 内嵌 PBR 纹理；骨骼绑定未通过，改为静态展示",
                  "尺寸为模型单位，未做真实比例标定",
                  "单图未见结构为模型推测；FK 可编辑，无 IK；关键帧已烘焙进 GLB animations",
                  {"full": "动画范围：全部附肢",
                   "partial": "动画范围：部分附肢（" + "、".join(scope.get("disabled_chains", [])) + " 改为静态）",
                   "static": "动画范围：静态展示（绑定未通过，已关闭待机动画）"}[anim["scope"]]],
    }
    (work / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    emit(ev="progress", p=100)
    emit(ev="done", glb=f"work/{work.name}/deliver/{glb.name}",
         cutout=cutout_url(ctx),
         info={"joints": joints, "selected_axis": ctx["selected_axis"],
               "wingspan": f"{spread:.2f} u", "bodyLength": f"{body:.2f} u", "mass": "未称量",
               "species": species, "latin": latin, "chains": chains,
               "record": record,
               "kind": kind, "display_layout": layout,
               "animation": anim or None,
               "head_axis": head_axis,
               "static_fallback": static_mode,
               "captured_at": ctx.get("captured_at", "")})
    if static_mode:
        log(f"成品：{glb.name} · 静态展示（无骨骼）", "hi")
    else:
        log(f"成品：{glb.name} · FK {joints} 关节 / {chains} 条附肢链", "ok")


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
        raise SystemExit(f"缺少 mock 照片：{MOCK_IMAGE}")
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
    cli.add_argument("--work", required=True, help="本次运行目录（绝对路径）")
    cli.add_argument("--frames", help="JSON：[{axis,path}]，缺省用 mock 图")
    cli.add_argument("--mock", action="store_true", help="用 assets/mock 的照片充当三轴原图")
    cli.add_argument("--resume-job")
    cli.add_argument("--only", help="只跑到指定阶段（调试用）")
    cli.add_argument("--from", dest="start_at", help="从指定阶段开始（复跑用）")
    cli.add_argument("--captured-at", default="")
    args = cli.parse_args()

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
    # 绑骨骼及其后续（rig/validate/animate）暂时跳过：目前只需 3D 模型 + 2.5D 展示，
    # 骨骼动画用不上。以后要恢复时，把下面三行加回 stages 列表末尾即可。
    #           ("rig", stage_rig), ("validate", stage_validate), ("animate", stage_animate)]
    if args.start_at:
        names = [name for name, _ in stages]
        if args.start_at not in names:
            raise SystemExit(f"未知阶段 {args.start_at}；可选：{', '.join(names)}")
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
                    log(f"{'骨骼绑定' if name == 'rig' else '绑定验证'}失败 → 转为静态展示，不做动画：{detail}", "hi")
                    ctx["static_fallback"] = True
                    ctx["candidate"] = ctx.get("generated")
                    ctx["animation_scope"] = {"scope": "static", "disabled_chains": []}
                    emit(ev="stage", id=name, state="done", detail="降级：静态展示")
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
