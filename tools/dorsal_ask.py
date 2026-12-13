#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""让视觉模型看「生成之后的侧视投影」，判模型的哪一面是背面（+Z / −Z）。

为什么不在 identify 那一步顺便问：那一步看的是**原照片**（俯视背部照）。
翅展开时足被翅面挡住，照片里根本看不到足，模型只能猜；这也是几何判据
在展翅蛾上翻车的同一个坑（背面变成薄翅，法线全乱）。

真正一眼能看出背腹的是生成回来的 GLB 的侧视投影 `inspection/XZ_plus.png`
（`XZ_minus` 也行，plus/minus 只换观察侧，不改上下）：足是唯一腹面独占的结构，
伸在身体下方。

坐标约定与 `inspect_model.py` 的投影一致：
    u = x（横向），v = z（纵向），`py = (v_max - v) * scale`，图像**上方 = +Z**。
因此「足伸向画面下方」= 足在 −Z = **背面在 +Z**。

环境变量：
    TOKENHUB_API_KEY   必填
    VISION_MODEL       默认沿用 identify.DEFAULT_MODEL（deepseek-v4.1-flash-1017）
"""
import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import identify as I  # noqa: E402  复用 _session/_data_url/_parse_json

PROMPT = """You are looking at an orthographic side view of an insect 3D model (parallel projection, not a perspective photo).
The image's horizontal axis is the model's X axis, the vertical axis is the model's Z axis: **top of the image = +Z, bottom = −Z**.
Two images may be given at once (two sides of the same insect); both share the same up/down orientation, always read with "up = +Z".

Answer exactly one question: which side of the image do this insect's **legs** extend toward?
3D models often render legs very thin or overlapping the body; judge only from slender protruding structures actually visible in the image.
Do not fill in from general knowledge such as "moth/beetle legs usually sit on the ventral side". If unclear, answer unclear.

Output a single JSON object only, no markdown, no explanation:
{"feet_side":"up|down|both|none|unclear","confidence":0.0,"why":"one sentence naming where in the image you see the legs"}

Field notes:
- feet_side: legs mainly extend upward -> up; downward -> down; both -> both; no legs visible -> none; unclear -> unclear.
- confidence: 0–1.
- why: must mention a specific location in the image (e.g. "four slender structures at the lower right of the body").
"""

# 画面纵向是 z，上方 = +Z：足朝下 = 足在 −Z = 背在 +Z
FEET_TO_DORSAL = {"down": "+Z", "up": "-Z", "both": "unknown",
                  "none": "unknown", "unclear": "unknown"}


def ask(views, model=None):
    model = model or (os.environ.get("VISION_MODEL") or I.DEFAULT_MODEL)
    content = [{"type": "text", "text": PROMPT}]
    for view in views:
        content.append({"type": "image_url", "image_url": {"url": I._data_url(view)}})
    body = {
        "model": model,
        "temperature": 0,
        "max_tokens": 1200,
        "messages": [{"role": "user", "content": content}],
    }
    # 与 identify 同因：deepseek 默认开深度思考，推理 token 会把正文挤成空串
    if model.startswith("deepseek"):
        body["thinking"] = {"type": "disabled"}
    response = I._session().post(
        I.BASE + "/v1/chat/completions",
        headers={"Authorization": f"Bearer {os.environ['TOKENHUB_API_KEY']}"},
        json=body,
        timeout=int(os.environ.get("DORSAL_TIMEOUT") or 120),
    )
    if response.status_code == 402:
        raise RuntimeError("TokenHub has no available quota: enable pay-as-you-go at https://console.cloud.tencent.com/tokenhub/inference")
    if response.status_code >= 400:
        raise RuntimeError(f"Vision API HTTP {response.status_code}: {response.text[:200]}")
    data = response.json()
    if data.get("error"):
        raise RuntimeError(f"Reading failed: {data['error']}")
    message = (data.get("choices") or [{}])[0].get("message") or {}
    parsed = I._parse_json(message.get("content"))
    side = str(parsed.get("feet_side") or "unclear").strip().lower()
    usage = data.get("tokenhub_usage") or data.get("usage") or {}
    parsed["tokens"] = usage.get("total_tokens")
    parsed["model"] = model
    parsed["feet_side"] = side
    parsed["dorsal"] = FEET_TO_DORSAL.get(side, "unknown")
    parsed["views"] = [str(v) for v in views]
    return parsed


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--view", action="append", required=True,
                   help="lateral projection PNG, repeatable; suggested order: XZ_front, then ZY_front")
    p.add_argument("--model")
    p.add_argument("--out", help="write the resulting JSON here")
    args = p.parse_args()
    for view in args.view:
        if not Path(view).is_file():
            raise SystemExit(f"No such view: {view}")
    result = ask(args.view, args.model)
    text = json.dumps(result, ensure_ascii=False, indent=2)
    if args.out:
        Path(args.out).write_text(text + "\n", encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
