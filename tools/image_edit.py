#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""生成式图像编辑去背（抠图第 2 步）：选中原图 → 编辑模型 → 本地提取 alpha。

为什么还要在本地提 alpha：TokenHub 现有的图像编辑模型（minimax-image-h3 /
hidream-image-o1-1.5-edit）都不返回透明通道，也没有 background 参数。所以让模型把
虫体放到纯绿幕上，再由本地按「离背景色的距离」做软边抠图、去绿溢色、裁切居中，
产出技能要求的透明底 RGBA PNG。

环境变量：
    TOKENHUB_API_KEY     必填
    EDIT_PROVIDER        默认 hy-image（hy-image-v3.5-preview，1K 约 0.15 元/张）
                         可选 minimax（minimax-image-h3）/ hidream（hidream-image-o1-1.5-edit）
    EDIT_MODEL           显式覆盖模型名，优先于 EDIT_PROVIDER
    EDIT_SIZE            默认 1024x1024（面积越大越贵）
    EDIT_TIMEOUT         默认 300 秒

计费按 token，响应里的 tokenhub_usage.total_tokens 会写进 prepared_manifest。
"""
import base64
import io
import json
import os
import sys
import time
from pathlib import Path

import numpy as np
from PIL import Image, ImageOps

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "insect-multiview-rig" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
import prepare_images as P  # noqa: E402

BASE = "https://tokenhub.tencentmaas.com"
# EDIT_PROVIDER → 默认模型
PROVIDER_MODELS = {
    "hy-image": "hy-image-v3.5-preview",
    "minimax": "minimax-image-h3",
    "hidream": "hidream-image-o1-1.5-edit",
}
DEFAULT_PROVIDER = "hy-image"
# 模型 → (接口路径, 协议)
MODELS = {
    "hy-image-v3.5-preview": ("/v1/wand/hunyuan-image/v35-generation", "messages"),
    "minimax-image-h3": ("/v1/wand/minimax-image/edits", "edits"),
    "minimax-image-h3-highspeed": ("/v1/wand/minimax-image/edits", "edits"),
    "hidream-image-o1-1.5-edit": ("/v1/wand/hidream-image/images/edits", "hidream"),
}

# 去背指令 + 绿幕要求（模型不返回 alpha，只能靠背景色反解）
PROMPT = (
    "Extract the insect from the image, removing the transparent box, hands and any other background; output an image containing only the insect."
    "Preserve the insect's own colours, lighting and texture exactly; do not add green reflections, filters or colour casts."
    "Keep every visible leg, antenna and wing; do not merge or omit leg tips."
    "Centre the subject with about 10% pure green-screen margin on all sides (#00FF00, even colour)."
    "No lines, shadows, ground, text, borders or checkerboard patterns."
)
BACKDROP_HINT = "pure green #00FF00 screen"


def enabled():
    """是否具备调用条件（只看凭证，不判断额度）。"""
    return bool((os.environ.get("TOKENHUB_API_KEY") or "").strip())


def _flatten(path):
    """把原图变成不透明 RGB：带 alpha 的先铺到中灰上，模型只吃普通照片。"""
    with Image.open(path) as original:
        image = ImageOps.exif_transpose(original)
    if image.mode == "RGBA" and image.getchannel("A").getextrema()[0] < 255:
        canvas = Image.new("RGB", image.size, (235, 235, 235))
        canvas.paste(image, mask=image.getchannel("A"))
        image = canvas
    else:
        image = image.convert("RGB")
    # 输入约束：单边 128–4096，长宽比 0.25–4
    scale = min(1.0, 4000 / max(image.size))
    if scale < 1.0:
        image = image.resize((max(128, round(image.width * scale)),
                              max(128, round(image.height * scale))), Image.Resampling.LANCZOS)
    return image


def resolve_model():
    """EDIT_MODEL 显式指定优先，否则按 EDIT_PROVIDER 取默认。"""
    explicit = (os.environ.get("EDIT_MODEL") or "").strip()
    if explicit:
        if explicit not in MODELS:
            raise RuntimeError(f"Unknown EDIT_MODEL={explicit}; available: {', '.join(MODELS)}")
        return explicit
    provider = (os.environ.get("EDIT_PROVIDER") or DEFAULT_PROVIDER).strip().lower()
    if provider not in PROVIDER_MODELS:
        raise RuntimeError(f"Unknown EDIT_PROVIDER={provider}; available: {', '.join(PROVIDER_MODELS)}")
    return PROVIDER_MODELS[provider]


def _download(session, url, timeout):
    """临时签名地址，部分需要 Bearer 才能下载，失败再退回匿名。"""
    for headers in ({"Authorization": f"Bearer {os.environ['TOKENHUB_API_KEY']}"}, {}):
        try:
            response = session.get(url, headers=headers, timeout=timeout)
            if response.ok and response.content:
                return response.content
        except Exception:  # noqa: BLE001
            continue
    raise RuntimeError("Failed to download the image-edit result (the signed URL may have expired)")


def _call(image, model):
    import requests

    endpoint, protocol = MODELS[model]
    buf = io.BytesIO()
    image.save(buf, "PNG")
    data_url = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
    size = os.environ.get("EDIT_SIZE") or "1024x1024"

    if protocol == "messages":     # Hy-Image-3.5：Chat/Messages 协议
        body = {
            "model": model,
            "messages": [{"role": "user", "content": [
                {"type": "text", "text": PROMPT},
                {"type": "image_url", "image_url": {"url": data_url}},
            ]}],
            "size": size,
        }
    elif protocol == "hidream":
        body = {"model": model, "prompt": PROMPT, "images": [data_url], "size": size}
    else:                          # MiniMax：edits 协议，可直接要 b64
        body = {"model": model, "prompt": PROMPT,
                "images": [{"image_url": data_url}],
                "size": size, "output_format": "png", "response_format": "b64_json"}

    session = requests.Session()
    session.trust_env = False          # 本机死代理会把请求卡在 127.0.0.1:10808
    timeout = int(os.environ.get("EDIT_TIMEOUT") or 300)
    started = time.time()
    response = session.post(BASE + endpoint,
                            headers={"Authorization": f"Bearer {os.environ['TOKENHUB_API_KEY']}"},
                            json=body, timeout=timeout)
    elapsed = time.time() - started
    if response.status_code == 402:
        raise RuntimeError("TokenHub pay-as-you-go is not enabled / no trial quota: go to "
                           "https://console.cloud.tencent.com/tokenhub/inference to enable it, then retry")
    if response.status_code >= 400:
        raise RuntimeError(f"Image edit HTTP {response.status_code}: {response.text[:200]}")
    data = response.json()
    if data.get("error"):
        raise RuntimeError(f"Image edit failed: {data['error']}")

    if protocol == "messages":
        image_url = ((data.get("choices") or [{}])[0].get("delta") or {}).get("image", {}).get("url")
        if not image_url:
            raise RuntimeError(f"Image edit returned no image: {json.dumps(data, ensure_ascii=False)[:200]}")
        raw = _download(session, image_url, timeout)
    else:
        item = (data.get("data") or [{}])[0]
        if item.get("b64_json"):
            raw = base64.b64decode(item["b64_json"])
        elif item.get("url"):
            raw = _download(session, item["url"], timeout)
        else:
            raise RuntimeError(f"Image edit returned no image: {json.dumps(data, ensure_ascii=False)[:200]}")

    usage = (data.get("tokenhub_usage") or {}).get("total_tokens")
    return raw, {"model": model, "seconds": round(elapsed, 1), "tokens": usage,
                 "request_id": data.get("request_id")}


def _background(arr):
    """取四条边上的中位色当背景色估计。"""
    k = max(1, min(arr.shape[0], arr.shape[1]) // 100)
    border = np.concatenate([arr[:k].reshape(-1, 3), arr[-k:].reshape(-1, 3),
                             arr[:, :k].reshape(-1, 3), arr[:, -k:].reshape(-1, 3)])
    return np.median(border, axis=0)


def extract_alpha(image):
    """绿幕反解软 alpha + 去绿溢色；返回 RGBA。"""
    rgb = np.asarray(image.convert("RGB"), dtype=np.float32)
    bg = _background(rgb)
    distance = np.linalg.norm(rgb - bg, axis=2)
    # 软边阈值：贴近背景色→全透明，明显偏离→不透明，中间做过渡
    alpha = np.clip((distance - 28.0) / (88.0 - 28.0), 0.0, 1.0)
    alpha[alpha < 0.10] = 0.0

    # 反解前景：C = a·F + (1-a)·B  →  F = (C - (1-a)B) / a，顺手去掉边缘绿边
    af = alpha[..., None]
    foreground = (rgb - (1.0 - af) * bg[None, None, :]) / np.maximum(af, 0.05)
    foreground = np.clip(foreground, 0, 255)
    foreground = np.where(af < 0.10, 0, foreground)

    # 模型会把绿幕的环境光“染”到虫体上（深色甲虫最明显）：绿色一旦明显高于
    # 红/蓝，就压回红蓝通道。DESPILL=0 可关闭（绿昆虫需要保色时用）。
    if (os.environ.get("DESPILL") or "1").strip().lower() not in ("0", "false", "off", "no"):
        g = foreground[..., 1]
        rb = np.maximum(foreground[..., 0], foreground[..., 2])
        dyed = (g > rb + 8) & (alpha > 0.05)
        foreground[..., 1] = np.where(dyed, rb, g)

    rgba = np.dstack([foreground, alpha * 255.0]).astype(np.uint8)
    return Image.fromarray(rgba, "RGBA"), bg.tolist()


def _review(alpha_image):
    stats = P.alpha_stats(alpha_image)
    fraction = stats["foreground_fraction"]
    if fraction <= 0.01:
        raise RuntimeError(f"Edit result is almost fully transparent (foreground {fraction:.1%}); the model lost the insect")
    if fraction >= 0.92:
        raise RuntimeError(f"Edit result is almost fully opaque (foreground {fraction:.1%}); green-screen extraction failed")
    return stats


def run(work, prepared, size=1024):
    """对 input_manifest 选中的原图跑一次编辑，产出 prepared/edited.png 与 manifest。"""
    work, prepared = Path(work), Path(prepared)
    prepared.mkdir(parents=True, exist_ok=True)
    manifest = json.loads((work / "input_manifest.json").read_text(encoding="utf-8"))
    axis = manifest["selected_axis"]
    entry = next(item for item in manifest["candidates"] if item["axis"] == axis)
    source = Path(entry["path"]).resolve()

    model = resolve_model()

    raw_result, meta = _call(_flatten(source), model)
    with Image.open(io.BytesIO(raw_result)) as edited:
        edited = edited.convert("RGB")
    rgba, bg = extract_alpha(edited)
    stats = _review(rgba.getchannel("A"))

    (prepared / "edited_raw.png").write_bytes(raw_result)
    squares, buffers, budget = P.fit_payload([rgba], size)
    square, blob = squares[0], buffers[0]
    transparent = prepared / "edited.png"
    transparent.write_bytes(blob)

    view = entry.get("view", "unknown")
    stat_path = prepared / f"{view}_edit_alpha_stats.json"
    stats.update({"output_alpha": P.alpha_stats(square.getchannel("A")),
                  "output_padding_fraction": 0.08, "backdrop": BACKDROP_HINT,
                  "background_rgb": [round(v) for v in bg]})
    stat_path.write_text(json.dumps(stats, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        P.contact_sheet(squares, [{**entry, "view": view}], prepared / "contact_sheet.jpg")
    except Exception:  # noqa: BLE001
        pass

    primary = {
        **entry,
        "axis": axis,
        "view": view,
        "source": str(source),
        "path": str(transparent),
        "cutout": str(transparent),
        "quality": {**stats, "method": "generative_image_edit", "approved": True,
                    "review_note": f"Generative image edit ({model}) + local green-screen alpha recovery",
                    "alpha_stats": str(stat_path),
                    "edit": {"provider": "tokenhub", "model": meta["model"],
                             "tokens": meta.get("tokens"), "seconds": meta.get("seconds"),
                             "request_id": meta.get("request_id"), "prompt": PROMPT,
                             "raw": str(prepared / "edited_raw.png")}},
    }
    result = {**manifest, "primary": primary, "views": [], "payload": budget,
              "contact_sheet": str(prepared / "contact_sheet.jpg"), "requires_review": False}
    (prepared / "prepared_manifest.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    (prepared / "alpha_stats.json").write_text(
        json.dumps({view: stats}, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"path": str(transparent), "model": meta["model"], "tokens": meta.get("tokens"),
            "seconds": meta.get("seconds"), "fraction": stats["foreground_fraction"],
            "manifest": result}
