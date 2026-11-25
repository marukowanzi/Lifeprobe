#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""让视觉模型读「附肢候选表 + 六向投影」，给出绑定方案；坐标仍由几何算。

分工（这是关键，别让模型去写坐标）：
  * tools/autorig.analyze() 算硬几何：躯干分割、每条附肢簇的中心线/长度/粗细；
  * 本模块做语义判断：哪几条簇拼成同一条足、哪两条是触角、哪一端是头、
    少一条足时是放弃还是并到隔壁；
  * tools/autorig._assemble() 用模型的选择去取真实坐标并写 rig_config.json。

所以模型输出的是**选择**而不是算法，也不含任何数字坐标：

    {"head_end": "+x",
     "legs": [{"clusters": [0], "side": "L"}, ...],
     "antennae": [{"clusters": [7], "side": "R"}],
     "confidence": 0.62,
     "notes": "右侧后足与腹部粘连，已并入同一链"}

prompt 里的硬约束（这里会二次校验，不合规直接抛错让上游回喂重试）：
  1. 只能引用候选表里出现过的 cluster id；
  2. 足 4–8 条、触角 0–4 条；同一条足的多段簇放进同一个 clusters 数组；
  3. head_end 只能是 "+x" / "-x"；
  4. 必须给 confidence，低于 MIN_CONFIDENCE 上游会直接回退到几何规则。

环境变量：
    TOKENHUB_API_KEY   必填（缺了 available() 返回 False，上游走回退）
    RIG_MODEL          默认 hy-vision-2.0-instruct
    RIG_TIMEOUT        默认 180 秒
"""
import base64
import io
import json
import os
import re
import time
from pathlib import Path

import numpy as np

BASE = "https://tokenhub.tencentmaas.com"
DEFAULT_MODEL = "hy-vision-2.0-instruct"
# 只挡"完全没看懂"的方案：模型老实说"这只没有触角"属于正常结论，不该被当成不靠谱。
# 真正的把关在 validate_rig.py 的 15° 变形测试，而不是它自评的数字。
MIN_CONFIDENCE = 0.15
VIEWS = ("XY_plus", "XY_minus", "XZ_plus", "XZ_minus", "ZY_plus", "ZY_minus")

PROMPT = """你是昆虫解剖结构核对助手。输入是一只 3D 昆虫模型的两样东西：
1) 附肢候选表：分割算法切出来的每一簇附肢，含归一化长度 length、粗细 radius、着生点 attach、左右 side；
2) 六向正交投影图（XY / XZ / ZY 的正反面），用来核对真实解剖结构。

你的任务只有一个：判断候选表里的哪些簇组成 6 条足、哪些是触角，以及哪一端是头。
关节坐标由程序从几何里取，你不需要、也不允许输出任何坐标。

硬约束（违反会被程序直接判错并让你重来）：
- 只能引用候选表中出现过的 id，不许编造；同一条足若被躯干遮挡断成两截，把它们的 id 放进同一个 clusters 数组。
- legs 给 4–8 条，同一侧不超过 4 条；真认不出就少给，不要硬凑（少于 4 条会被判失败）。
- antennae 给 0–4 条。
- head_end 只能是 "+x" 或 "-x"：躯干局部坐标里哪一端是头（触角/口器所在的一端）。
- radius/length 已按 span 归一化，可直接和投影图上"细不细"对照。
- 模型可能天生缺触角/少一足：照实少给就是正确结论，不要为了凑数硬加；
  只有"完全看不出哪端是头/认不出附肢"时才把 confidence 调到 0.15 以下，程序会退回几何规则。
- 如果投影图里有可见的、明显展宽的翅膀，把它对应的簇（宽、扁平、不是细足）放进 wings；
  看不到翅膀就 wings: []，同时 motion.wing.present 填 false。
- motion 只描述"怎么动"：填频率（Hz）和角度（度），不许填坐标、不许填骨骼名；
  足步频一般 0.5–3 Hz，翅膀扇动 8–30 Hz，触角 0.5–3 Hz，腹部呼吸 0.2–1 Hz。
- 只输出一个 JSON 对象，不要 markdown 代码块，不要任何解释文字。

输出格式（字段一个都不能少）：
{"head_end": "+x",
 "legs": [{"clusters": [0], "side": "L"}, {"clusters": [1, 4], "side": "L"}],
 "antennae": [{"clusters": [9], "side": "R"}],
 "wings": [{"clusters": [6], "side": "L"}],
 "motion": {"style": "walk", "leg": {"hz": 1.3, "gait": "tripod", "amp_deg": 9},
            "antenna": {"hz": 1.5, "amp_deg": 8}, "abdomen": {"breath_hz": 0.32},
            "head": {"amp_deg": 4}, "wing": {"present": true, "hz": 18, "amp_deg": 25}},
 "confidence": 0.0,
 "notes": "一句话说明依据或遇到的粘连"}
"""


def available():
    return bool((os.environ.get("TOKENHUB_API_KEY") or "").strip())


def _session():
    import requests

    session = requests.Session()
    session.trust_env = False
    return session


def _data_url(path, max_side=768):
    from PIL import Image

    image = Image.open(path).convert("RGBA")
    if max(image.size) > max_side:
        image.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
    canvas = Image.new("RGB", image.size, (255, 255, 255))
    canvas.paste(image, mask=image.split()[-1])
    buf = io.BytesIO()
    canvas.save(buf, "JPEG", quality=88)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


def _parse_json(text):
    text = (text or "").strip()
    text = re.sub(r"^```(?:json)?|```$", "", text, flags=re.M).strip()
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < 0:
        raise RuntimeError(f"模型没有返回 JSON：{text[:200]}")
    return json.loads(text[start:end + 1])


def view_images(inspection_dir, limit=6):
    """取六向投影图；没有就返回空列表，模型只靠候选表判断。"""
    if not inspection_dir:
        return []
    root = Path(inspection_dir)
    paths = [root / f"{name}.png" for name in VIEWS]
    return [path for path in paths if path.is_file()][:limit]


def build_text(brief, feedback=None, previous=None, kind=""):
    blocks = ["附肢候选表（JSON）：", json.dumps(brief, ensure_ascii=False, indent=1)]
    if kind == "winged":
        blocks.append(
            "\n先验结论：上游识别已判定这是有翅物种（kind=winged）。"
            "请在候选簇和投影图里优先寻找宽而扁的翅膀簇，把它放进 wings；"
            "确实找不到完整翅膀簇时才把 wings 留空，并在 notes 里说明翅膀几何未分出。")
    elif kind == "ground":
        blocks.append(
            "\n先验结论：上游识别已判定这是无翅物种（kind=ground）。wings 应保持为空，不要硬找翅膀。")
    if feedback:
        blocks.append("\n上一轮方案的问题：" + feedback)
    if previous:
        blocks.append("上一轮方案：" + json.dumps(previous, ensure_ascii=False))
    if feedback:
        blocks.append("请针对上面的问题修正，重新输出完整 JSON。")
    return "\n".join(blocks)


def _call(text, images, model, timeout):
    body = {
        "model": model,
        "temperature": 0.2,
        "max_tokens": 900,
        "messages": [{
            "role": "user",
            "content": [{"type": "text", "text": PROMPT + "\n" + text}]
                        + [{"type": "image_url", "image_url": {"url": _data_url(path)}} for path in images],
        }],
    }
    started = time.time()
    response = _session().post(BASE + "/v1/chat/completions",
                               headers={"Authorization": f"Bearer {os.environ['TOKENHUB_API_KEY']}"},
                               json=body, timeout=timeout)
    if response.status_code == 402:
        raise RuntimeError("TokenHub 无可用额度，绑定方案无法生成")
    if response.status_code >= 400:
        raise RuntimeError(f"绑定方案接口 HTTP {response.status_code}：{response.text[:200]}")
    data = response.json()
    if data.get("error"):
        raise RuntimeError(f"绑定方案失败：{data['error']}")
    message = (data.get("choices") or [{}])[0].get("message") or {}
    parsed = _parse_json(message.get("content"))
    usage = (data.get("tokenhub_usage") or data.get("usage") or {}).get("total_tokens")
    return parsed, {"model": model, "seconds": round(time.time() - started, 1),
                    "tokens": usage, "images": len(images),
                    "request_id": data.get("request_id")}


def _num(value, low, high, default):
    try:
        value = float(value)
    except (TypeError, ValueError):
        return default
    if not np.isfinite(value):
        return default
    return float(np.clip(value, low, high))


def _normalize_motion(raw, has_wings, kind=""):
    """把模型的动画意图规整到安全区间；缺字段用默认值，绝不越界。

    wing.present 以识别结论 kind 为准：identify 判 winged/ground 时不再让
    绑骨模型独立重判「有没有翅」；只有 kind 为空（识别失败/跳过）才回落到
    模型的几何判断，避免「识别说有翅、绑骨却说无翅」的结论打架。
    """
    raw = raw if isinstance(raw, dict) else {}
    leg = raw.get("leg") if isinstance(raw.get("leg"), dict) else {}
    ant = raw.get("antenna") if isinstance(raw.get("antenna"), dict) else {}
    abd = raw.get("abdomen") if isinstance(raw.get("abdomen"), dict) else {}
    head = raw.get("head") if isinstance(raw.get("head"), dict) else {}
    wing = raw.get("wing") if isinstance(raw.get("wing"), dict) else {}
    style = str(raw.get("style") or "idle").strip().lower()
    gait = str(leg.get("gait") or "tripod").strip().lower()
    if kind == "winged":
        wing_present = True
    elif kind == "ground":
        wing_present = False
    else:
        wing_present = bool(wing.get("present") or has_wings)
    return {
        "style": style if style in ("idle", "walk", "crawl") else "idle",
        "leg": {"hz": _num(leg.get("hz"), 0.3, 3.0, 1.15),
                "gait": gait if gait in ("tripod", "ripple", "wave") else "tripod",
                "amp_deg": _num(leg.get("amp_deg"), 3.0, 14.0, 7.5)},
        "antenna": {"hz": _num(ant.get("hz"), 0.3, 3.0, 1.5),
                    "amp_deg": _num(ant.get("amp_deg"), 2.0, 20.0, 8.0)},
        "abdomen": {"breath_hz": _num(abd.get("breath_hz"), 0.15, 1.5, 0.32)},
        "head": {"amp_deg": _num(head.get("amp_deg"), 1.0, 10.0, 3.5)},
        "wing": {"present": wing_present,
                 "hz": _num(wing.get("hz"), 5.0, 40.0, 18.0),
                 "amp_deg": _num(wing.get("amp_deg"), 5.0, 60.0, 25.0)},
    }


def check(plan, brief, kind=""):
    """二次校验：schema 与 id 合法性。只留合法部分，非法就抛错。"""
    if not isinstance(plan, dict):
        raise RuntimeError("方案不是 JSON 对象")
    ids = {int(row["id"]) for row in brief.get("clusters") or []}

    def groups(key, low, high):
        raw = plan.get(key)
        if raw is None:
            raw = []
        if not isinstance(raw, list):
            raise RuntimeError(f"{key} 必须是数组")
        out = []
        for item in raw:
            if not isinstance(item, dict):
                raise RuntimeError(f"{key} 里有非对象元素：{item!r}")
            picked = []
            for value in item.get("clusters") or []:
                try:
                    index = int(value)
                except (TypeError, ValueError):
                    raise RuntimeError(f"{key} 里有非整数 id：{value!r}") from None
                if index not in ids:
                    raise RuntimeError(f"{key} 引用了不存在的簇 id {index}")
                if index not in picked:
                    picked.append(index)
            if not picked:
                raise RuntimeError(f"{key} 里有一项没给 cluster id")
            side = str(item.get("side") or "").strip().upper()[:1]
            out.append({"clusters": picked, "side": side if side in ("L", "R") else ""})
        if not (low <= len(out) <= high):
            raise RuntimeError(f"{key} 给了 {len(out)} 条（要求 {low}–{high} 条）")
        return out

    head = str(plan.get("head_end") or "").strip().lower()
    if head not in ("+x", "-x"):
        raise RuntimeError(f"head_end 不合法：{plan.get('head_end')!r}（只能 +x / -x）")
    try:
        confidence = float(plan.get("confidence"))
    except (TypeError, ValueError):
        confidence = 0.0
    wings = groups("wings", 0, 4)
    return {"head_end": head,
            "legs": groups("legs", 4, 8),
            "antennae": groups("antennae", 0, 4),
            "wings": wings,
            "motion": _normalize_motion(plan.get("motion"), bool(wings), kind),
            "confidence": confidence,
            "notes": str(plan.get("notes") or "")[:300]}


def propose(brief, inspection_dir=None, feedback=None, previous=None, model=None, kind=""):
    """要一份方案。返回 (plan, meta)；不合规时抛 RuntimeError（由上游回喂重试）。"""
    if not available():
        raise RuntimeError("缺少 TOKENHUB_API_KEY，绑定方案拿不到")
    model = model or (os.environ.get("RIG_MODEL") or DEFAULT_MODEL)
    timeout = int(os.environ.get("RIG_TIMEOUT") or 180)
    images = view_images(inspection_dir)
    text = build_text(brief, feedback=feedback, previous=previous, kind=kind)
    raw, meta = _call(text, images, model, timeout)
    plan = check(raw, brief, kind=kind)
    if plan["confidence"] < MIN_CONFIDENCE:
        raise RuntimeError(f"模型自评置信度 {plan['confidence']:.2f} 低于 {MIN_CONFIDENCE}，"
                           f"不采信（{plan['notes'][:80]}）")
    meta["confidence"] = plan["confidence"]
    meta["notes"] = plan["notes"]
    return plan, meta


def main():
    import argparse

    cli = argparse.ArgumentParser(description="用视觉模型给出绑定方案（只看选择，不算坐标）")
    cli.add_argument("--brief", required=True, help="autorig.summarize() 输出的 JSON 文件")
    cli.add_argument("--inspection", help="六向投影目录（inspection/）")
    cli.add_argument("--model")
    args = cli.parse_args()
    brief = json.loads(Path(args.brief).read_text(encoding="utf-8"))
    plan, meta = propose(brief, args.inspection, model=args.model)
    print(json.dumps({"plan": plan, "meta": meta}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
