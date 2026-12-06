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

PROMPT = """你在看一只昆虫 3D 模型的正射侧视图（平行投影，不是透视照片）。
画面横向是模型的 X 轴，纵向是模型的 Z 轴：**画面正上方 = +Z，正下方 = −Z**。
可能同时给两张（同一只虫的两个侧面），两个视角的上下方向一致，都按「上=+Z」看。

只回答一件事：这只虫的**足（步足/腿）**朝画面的哪一侧伸。
3D 模型常把足做得很细、也可能与身体重叠；只依据图上真实可见的细长伸出结构判断，
不要按「蛾/甲虫的足通常在腹面」这种常识补出来。看不清就答 unclear。

只输出一个 JSON 对象，不要 markdown，不要解释：
{"feet_side":"up|down|both|none|unclear","confidence":0.0,"why":"一句话，指出你看到的足在画面的哪个位置"}

字段说明：
- feet_side：足主要伸向画面上方填 up，伸向下方填 down，上下都有填 both，看不到足填 none，看不清填 unclear。
- confidence：0–1。
- why：必须提到画面里的具体位置（例如「身体右下方有四根细长结构」）。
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
        raise RuntimeError("TokenHub 无可用额度：去 https://console.cloud.tencent.com/tokenhub/inference 开通后付费")
    if response.status_code >= 400:
        raise RuntimeError(f"视觉接口 HTTP {response.status_code}：{response.text[:200]}")
    data = response.json()
    if data.get("error"):
        raise RuntimeError(f"判读失败：{data['error']}")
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
                   help="侧视投影 PNG，可重复；建议先给 XZ_front，再给 ZY_front")
    p.add_argument("--model")
    p.add_argument("--out", help="把结果 JSON 写到这里")
    args = p.parse_args()
    for view in args.view:
        if not Path(view).is_file():
            raise SystemExit(f"没有这张图：{view}")
    result = ask(args.view, args.model)
    text = json.dumps(result, ensure_ascii=False, indent=2)
    if args.out:
        Path(args.out).write_text(text + "\n", encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
