#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""按「动画意图」生成关键帧，烘焙进绑好骨骼的 GLB 的 animations 数组。

分工（模型只判断、代码出关键帧）：
  * rig_plan 阶段模型给的是意图——步频/步态/幅度/翅频，不写坐标、不写骨骼名；
  * 本模块把意图映射到 rig_config.json 里真实绑上的链，算出逐帧旋转，写进 GLB。

关键帧策略：每个频率各出一条循环 clip（walk / antenna / breath / wings），
各在自己周期上无缝循环；前端 AnimationMixer 同时播放所有 clip 就得到叠加动画，
避免了「1.3 Hz 的足 + 18 Hz 的翅」在一条时间轴上凑不齐公共周期的问题。

输入：--model 绑好骨骼的 GLB；--config rig_config.json；--motion motion.json（可选）；
      --observation observation.json（可选，缺 motion 时从它的 animation 块取参数）
输出：--out 带 animations 的新 GLB
"""
import argparse
import json
import math
import sys
from pathlib import Path

import numpy as np

SCRIPTS = Path(__file__).resolve().parent.parent / "insect-multiview-rig" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
from glb_tools import load_glb, save_glb, add_array  # noqa: E402

FPS = 30
X = np.array([1, 0, 0], float)
Y = np.array([0, 1, 0], float)
Z = np.array([0, 0, 1], float)

# 与前端 SpecimenViewer._buildIdle 同源的幅度基准（弧度），motion.amp_deg 只做整体缩放
BASE = {"coxa": 0.130, "femur": 0.060, "tibia": 0.090, "tarsus": 0.070, "tip": 0.040}
LAG = {"coxa": 0.0, "femur": 0.34, "tibia": 0.68, "tarsus": 1.0, "tip": 1.25}
DEG = math.pi / 180


def quat(axis, angle):
    axis = np.asarray(axis, float)
    n = float(np.linalg.norm(axis))
    if n < 1e-9:
        return np.array([0, 0, 0, 1], float)
    axis = axis / n
    half = angle / 2.0
    s = math.sin(half)
    return np.array([axis[0] * s, axis[1] * s, axis[2] * s, math.cos(half)], float)


def qmul(a, b):
    ax, ay, az, aw = a
    bx, by, bz, bw = b
    return np.array([
        aw * bx + ax * bw + ay * bz - az * by,
        aw * by - ax * bz + ay * bw + az * bx,
        aw * bz + ax * by - ay * bx + az * bw,
        aw * bw - ax * bx - ay * by - az * bz], float)


def _motion_from_observation(obs_path):
    """没有 motion.json 时，从识别产物的 animation 块兜底。"""
    try:
        data = json.loads(Path(obs_path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        data = {}
    anim = (data or {}).get("animation") or {}
    leg = anim.get("leg") or {}
    ant = anim.get("antenna") or {}
    abd = anim.get("abdomen") or {}
    wing = anim.get("wing") or {}
    return {
        "style": "walk" if str(leg.get("gait") or "") else "idle",
        "leg": {"hz": float(leg.get("hz") or 1.15), "gait": "tripod", "amp_deg": 7.5},
        "antenna": {"hz": float(ant.get("hz") or 1.5), "amp_deg": 8.0},
        "abdomen": {"breath_hz": float(abd.get("breath_hz") or 0.32)},
        "head": {"amp_deg": 3.5},
        "wing": {"present": bool(wing.get("present")), "hz": float(wing.get("hz") or 18),
                 "amp_deg": float(wing.get("amp") or 25)},
    }


def _load_motion(motion_path, obs_path):
    if motion_path and Path(motion_path).is_file():
        try:
            return json.loads(Path(motion_path).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            pass
    if obs_path and Path(obs_path).is_file():
        return _motion_from_observation(obs_path)
    return _motion_from_observation(None)


def _leg_phase(name):
    """leg_L2 → (side, index, segment)"""
    import re

    match = re.match(r"^leg_([LR])(\d+)_(coxa|femur|tibia|tarsus|tip)$", name)
    if not match:
        return None
    side = match.group(1).upper()
    index = int(match.group(2))
    segment = match.group(3).lower()
    group = 0.0 if ((side == "L" and index % 2 == 1) or (side == "R" and index % 2 == 0)) else math.pi
    return side, index, segment, group


def _wing_rank(name):
    import re

    match = re.match(r"^wing_[LR]\d+_(0[1-9]|tip)$", name)
    if not match:
        return None
    return 1.0 if match.group(1) == "01" else (0.7 if match.group(1) != "tip" else 0.5)


def build_clips(config, motion, node_index):
    """返回 [(clip_name, duration, [(node_index, path, quats_array)])]。"""
    chains = config.get("chains", [])
    leg_hz = float((motion.get("leg") or {}).get("hz") or 1.15)
    ant_hz = float((motion.get("antenna") or {}).get("hz") or 1.5)
    breath = float((motion.get("abdomen") or {}).get("breath_hz") or 0.32)
    wing = motion.get("wing") or {}
    wing_hz = float(wing.get("hz") or 18.0)
    wing_amp = float(wing.get("amp_deg") or 25.0) * DEG
    leg_scale = float((motion.get("leg") or {}).get("amp_deg") or 7.5) / 7.5
    ant_scale = float((motion.get("antenna") or {}).get("amp_deg") or 8.0) / 8.0
    head_scale = float((motion.get("head") or {}).get("amp_deg") or 3.5) / 3.5

    clips = []

    def add_clip(name, freq, bone_fns):
        if not bone_fns:
            return
        period = 1.0 / max(freq, 0.01)
        n = max(8, int(round(FPS * period)))
        # 多采一帧，末帧 = 首帧，循环无跳变
        times = np.linspace(0.0, period, n + 1, dtype=np.float32)
        channels = []
        for node, fn in bone_fns:
            quats = np.empty((n + 1, 4), dtype=np.float32)
            for k in range(n + 1):
                theta = 2.0 * math.pi * k / n
                quats[k] = fn(theta).astype(np.float32)
            channels.append((node, "rotation", quats))
        clips.append((name, period, times, channels))

    # ---- walk：足（三足步态）+ 胸 + 头，全部按 leg_hz 同周期
    def walk_bones():
        out = []
        for chain in chains:
            if chain.get("kind") != "leg":
                continue
            for joint in chain["joints"]:
                idx = node_index.get(joint)
                if idx is None:
                    continue
                leg = _leg_phase(joint)
                if leg is None:
                    continue
                _side, _idx, segment, group = leg
                amp = BASE.get(segment, 0.06) * leg_scale
                lag = LAG.get(segment, 0.0)

                def fn(theta, group=group, amp=amp, lag=lag):
                    w = theta + group + lag
                    q = quat(Z, math.sin(w) * amp)
                    return qmul(q, quat(X, (0.5 - 0.5 * math.cos(w)) * amp * 0.55))
                out.append((idx, fn))
        for joint, axis, amp in (("Root_Thorax", Y, 0.030), ("Head", Y, 0.055 * head_scale)):
            idx = node_index.get(joint)
            if idx is not None:
                out.append((idx, lambda theta, a=axis, s=amp: quat(a, math.sin(theta) * s)))
        return out

    add_clip("walk", leg_hz, walk_bones())

    # ---- antenna
    def antenna_bones():
        out = []
        for chain in chains:
            if chain.get("kind") != "antenna":
                continue
            for joint in chain["joints"]:
                idx = node_index.get(joint)
                if idx is None:
                    continue
                amp = 0.10 * ant_scale
                out.append((idx, lambda theta, a=amp: qmul(quat(X, math.sin(theta) * a),
                                                           quat(Z, (0.5 - 0.5 * math.cos(theta)) * a * 0.5))))
        return out

    add_clip("antenna", ant_hz, antenna_bones())

    # ---- breath：腹部
    def breath_bones():
        idx = node_index.get("Abdomen")
        if idx is None:
            return []
        return [(idx, lambda theta: quat(X, math.sin(theta) * 0.045))]

    add_clip("breath", breath, breath_bones())

    # ---- wings：整片绕 base 转，末端略收（刚性扇动 + 一点弯度）
    if wing.get("present"):
        def wing_bones():
            out = []
            for chain in chains:
                if chain.get("kind") != "wing":
                    continue
                for joint in chain["joints"]:
                    idx = node_index.get(joint)
                    rank = _wing_rank(joint) if idx is not None else None
                    if idx is None or rank is None:
                        continue
                    amp = wing_amp * rank
                    out.append((idx, lambda theta, a=amp: quat(Z, math.sin(theta) * a)))
            return out

        add_clip("wings", wing_hz, wing_bones())

    return clips


def animate(model, config_path, out, motion_path=None, observation_path=None):
    doc, binary = load_glb(model)
    config = json.loads(Path(config_path).read_text(encoding="utf-8"))
    motion = _load_motion(motion_path, observation_path)
    node_index = {node.get("name"): i for i, node in enumerate(doc.get("nodes", []))}

    clips = build_clips(config, motion, node_index)
    if not clips:
        raise RuntimeError("没有可烘焙的骨骼动画（rig_config 里没有腿/触角/翅链）")

    animations = []
    total_channels = 0
    for name, _period, times, channels in clips:
        time_acc = add_array(doc, binary, times, 5126, "SCALAR")
        samplers, anim_channels = [], []
        for node, path, quats in channels:
            out_acc = add_array(doc, binary, quats, 5126, "VEC4", bounds=True)
            samplers.append({"input": time_acc, "output": out_acc, "interpolation": "LINEAR"})
            anim_channels.append({"sampler": len(samplers) - 1,
                                  "target": {"node": node, "path": path}})
            total_channels += 1
        animations.append({"name": name, "samplers": samplers, "channels": anim_channels})

    doc["animations"] = animations
    doc["asset"] = {**doc.get("asset", {}), "generator": "insect-multiview-rig + tools/animate.py",
                    "extras": {**(doc.get("asset", {}).get("extras") or {}),
                               "baked_clips": [c[0] for c in clips]}}
    out = Path(out)
    if out.exists():
        out.unlink()
    save_glb(out, doc, binary)
    return {"clips": len(animations), "channels": total_channels,
            "clip_names": [c[0] for c in clips], "motion": motion}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--model", required=True)
    p.add_argument("--config", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--motion")
    p.add_argument("--observation")
    args = p.parse_args()
    result = animate(args.model, args.config, args.out, args.motion, args.observation)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
