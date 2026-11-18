#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""看图识别昆虫 + 生成观察记录 + 推导动画参数。

设计边界（很重要）：
  * 物种识别只给「候选 + 置信度」，低置信一律降级成“疑似/待鉴定”，不硬编一个学名；
  * 地点、坐标、时间、天气这些**不在图里**，一律从 context 读，模型不许编；
  * 生态知识允许带“待核实”标记，不冒充权威；
  * 输出的 animation 块是给传统程序化动画用的参数（翅膀频率、步频、触角类型），
    不是让模型逐帧生成动作。

环境变量：
    TOKENHUB_API_KEY   必填
    VISION_MODEL       默认 hy-vision-2.0-instruct
    IDENTIFY_TIMEOUT   默认 120 秒
"""
import argparse
import base64
import json
import os
import re
import sys
import time
from pathlib import Path

BASE = "https://tokenhub.tencentmaas.com"
DEFAULT_MODEL = "hy-vision-2.0-instruct"

PROMPT = """你是昆虫形态与生态记录助手。只输出一个 JSON 对象，不要 markdown 代码块，不要任何解释。

要求：
1. 依据图片判断种类，给候选与置信度 confidence（0–1）。不确定就填 null 或降低置信度，禁止硬猜。
2. 不要输出观察地点、经纬度、天气、时间——这些不在图片里，由设备另记。
3. 生态知识若不确定，在对应字段里写“待核实”。
4. classification 用中文分类阶元，从界到科/属，能确定的才写。

JSON 结构（字段缺失用 null）：
{
  "taxon": {
    "name_zh": null, "scientific": null,
    "rank": "species|genus|family|order|uncertain",
    "classification": ["动物界", "节肢动物门", "昆虫纲"],
    "confidence": 0.0
  },
  "identification": {"features": ["浅绿色翅膀", "透明眼状斑"]},
  "morphology": {
    "wingspan_cm": [7.5, 10.5],
    "colors": ["浅绿"], "patterns": ["眼状斑"],
    "structures": ["前翅", "后翅", "三对足", "羽状触角"],
    "sex_dimorphism": null
  },
  "ecology": {
    "activity": "夜行", "diet": "成虫不取食；幼虫取食叶片",
    "lifecycle": ["卵", "幼虫", "蛹", "成虫"],
    "reproduction": null, "behaviors": ["趋光"], "adult_lifespan": null
  },
  "habitat": {"types": ["落叶阔叶林"], "seasonality": null, "relationship": null},
  "notes": "不超过 80 字"
}"""

CONTEXT_FIELDS = ("encounter_id", "date", "time", "place", "coords", "method",
                  "light_source", "wavelength_nm", "illuminance_lx",
                  "ambient_light", "temperature_c", "humidity_rh", "wind_ms",
                  "rain_mm", "cloud", "moon_phase", "vegetation", "habitat")


def _session():
    import requests

    session = requests.Session()
    session.trust_env = False
    return session


def _data_url(path, max_side=1024):
    from PIL import Image

    image = Image.open(path).convert("RGBA")
    if max(image.size) > max_side:
        image.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
    canvas = Image.new("RGB", image.size, (255, 255, 255))
    canvas.paste(image, mask=image.getchannel("A"))
    import io

    buf = io.BytesIO()
    canvas.save(buf, "JPEG", quality=90)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


def _parse_json(text):
    text = (text or "").strip()
    text = re.sub(r"^```(?:json)?|```$", "", text, flags=re.M).strip()
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < 0:
        raise RuntimeError(f"模型没有返回 JSON：{text[:200]}")
    return json.loads(text[start:end + 1])


def _call_vision(image_path, model):
    body = {
        "model": model,
        "temperature": 0.1,
        "max_tokens": 1400,
        "messages": [{
            "role": "user",
            "content": [
                {"type": "text", "text": PROMPT},
                {"type": "image_url", "image_url": {"url": _data_url(image_path)}},
            ],
        }],
    }
    started = time.time()
    response = _session().post(BASE + "/v1/chat/completions",
                               headers={"Authorization": f"Bearer {os.environ['TOKENHUB_API_KEY']}"},
                               json=body, timeout=int(os.environ.get("IDENTIFY_TIMEOUT") or 120))
    if response.status_code == 402:
        raise RuntimeError("TokenHub 无可用额度：去 https://console.cloud.tencent.com/tokenhub/inference 开通后付费")
    if response.status_code >= 400:
        raise RuntimeError(f"识别接口 HTTP {response.status_code}：{response.text[:200]}")
    data = response.json()
    if data.get("error"):
        raise RuntimeError(f"识别失败：{data['error']}")
    message = (data.get("choices") or [{}])[0].get("message") or {}
    parsed = _parse_json(message.get("content"))
    usage = (data.get("tokenhub_usage") or data.get("usage") or {}).get("total_tokens")
    return parsed, {"model": model, "seconds": round(time.time() - started, 1),
                    "tokens": usage, "request_id": data.get("request_id")}


def _motion(taxon, morphology, ecology):
    """把识别结果映射成程序化动画参数——规则表，不是模型生成动作。"""
    name = " ".join(filter(None, [taxon.get("name_zh"), taxon.get("scientific")]))
    classification = taxon.get("classification") or []
    order = next((c for c in classification if isinstance(c, str) and c.endswith("目")), "")
    structures = " ".join(morphology.get("structures") or [])

    has_wings = bool(structures and "翅" in structures) or order in (
        "鳞翅目", "双翅目", "膜翅目", "鞘翅目", "半翅目", "脉翅目", "蜚蠊目")
    wings = 0
    wing_hz = 0.0
    if has_wings:
        wings = 4 if order == "鳞翅目" or "后翅" in structures else 2
        wing_hz = 11.0 if order == "鳞翅目" else 18.0
        if "蛾" in name:
            wing_hz = 12.0

    body = " ".join(classification + [name])
    gait = 1.6
    if "蛾" in name or order == "鳞翅目":
        gait = 0.9          # 蛾类足很少用来走路
    elif "鞘翅目" in body or "甲虫" in body:
        gait = 1.3
    elif "蜘蛛" in body:
        gait = 2.0

    style = "feathery" if "羽状" in structures else ("clubbed" if "棒状" in structures else "filiform")
    nocturnal = "夜" in (ecology.get("activity") or "")
    return {
        "preset": "idle" if nocturnal else "idle",
        "wing": {"present": has_wings, "count": wings, "hz": wing_hz, "amp": 0.9 if has_wings else 0.0},
        "leg": {"hz": gait, "amp": 0.8, "gait": "tripod"},
        "antenna": {"style": style, "hz": 1.5, "amp": 1.0},
        "abdomen": {"breath_hz": 0.25},
        "notes": "参数由分类/形态/行为规则推导，可在发布前覆盖",
    }


def _clean(value):
    if isinstance(value, str):
        text = value.strip()
        return text or None
    return value


def build(work, context=None, model=None):
    work = Path(work)
    image = work / "prepared" / "edited.png"
    if not image.is_file():
        raise RuntimeError(f"缺少抠图产物：{image}")

    # 观察环境（地点/天气/时间）来自设备或人工填写，放在任务目录里自动读取；
    # 调用方传入的 context 优先级更高。
    context = dict(context or {})
    auto = work / "observation_context.json"
    if auto.is_file():
        context = {**json.loads(auto.read_text(encoding="utf-8")), **context}

    raw, meta = _call_vision(image, model or (os.environ.get("VISION_MODEL") or DEFAULT_MODEL))
    taxon = raw.get("taxon") or {}
    confidence = float(taxon.get("confidence") or 0)
    if confidence < 0.55:
        taxon["rank"] = "uncertain"
        if taxon.get("name_zh"):
            taxon["name_zh"] = f"疑似{taxon['name_zh']}"
    morphology = raw.get("morphology") or {}
    ecology = raw.get("ecology") or {}
    habitat = raw.get("habitat") or {}

    observation = {
        "schema_version": 1,
        "encounter": {k: (context or {}).get(k) for k in CONTEXT_FIELDS},
        "taxon": taxon,
        "identification": raw.get("identification") or {},
        "morphology": morphology,
        "ecology": ecology,
        "habitat": habitat,
        "notes": raw.get("notes"),
        "animation": _motion(taxon, morphology, ecology),
        # 只到科/属级也算「需人工复核」：标本记录要的是物种身份，不是科名
        "provenance": {**meta, "image": str(image),
                       "needs_review": confidence < 0.7 or taxon.get("rank") != "species"},
    }
    (work / "observation.json").write_text(
        json.dumps(observation, ensure_ascii=False, indent=2), encoding="utf-8")
    (work / "observation.md").write_text(render_markdown(observation), encoding="utf-8")
    return observation


SECTION_NAMES = {
    "encounter_id": "观察编号", "date": "观察日期", "time": "发现时间", "place": "观察地点",
    "coords": "地理坐标", "method": "观察方式", "light_source": "灯诱光源",
    "wavelength_nm": "峰值波长", "illuminance_lx": "光照强度", "ambient_light": "周边人工照明",
    "temperature_c": "气温", "humidity_rh": "相对湿度", "wind_ms": "风速", "rain_mm": "降雨",
    "cloud": "云量", "moon_phase": "月相", "vegetation": "周边植被", "habitat": "周边生境",
}


def render_markdown(obs):
    enc = obs.get("encounter") or {}
    taxon = obs.get("taxon") or {}
    ident = obs.get("identification") or {}
    morph = obs.get("morphology") or {}
    eco = obs.get("ecology") or {}
    hab = obs.get("habitat") or {}
    ann = obs.get("animation") or {}

    def val(key):
        value = enc.get(key)
        return "—" if value in (None, "") else value

    span = morph.get("wingspan_cm")
    span_text = f"{span[0]}–{span[1]} cm" if isinstance(span, list) and len(span) == 2 else "—"
    join = lambda v: "、".join(v) if isinstance(v, list) and v else (v or "—")  # noqa: E731

    lines = [
        f"观察编号：{val('encounter_id')}",
        f"观察日期：{val('date')}",
        f"发现时间：{val('time')}",
        f"观察地点：{val('place')}",
        f"地理坐标：{val('coords')}",
        f"观察方式：{val('method')}",
        "",
        f"灯诱光源：{val('light_source')}",
        f"峰值波长：{val('wavelength_nm')}",
        f"光照强度：{val('illuminance_lx')}",
        f"周边人工照明：{val('ambient_light')}",
        "",
        f"气温：{val('temperature_c')}",
        f"相对湿度：{val('humidity_rh')}",
        f"风速：{val('wind_ms')}",
        f"降雨：{val('rain_mm')}",
        f"云量：{val('cloud')}",
        f"月相：{val('moon_phase')}",
        f"周边植被：{val('vegetation')}",
        f"周边生境：{val('habitat')}",
        "",
        "物种身份",
        f"名称：{taxon.get('name_zh') or '待鉴定'}",
        f"学名：{taxon.get('scientific') or '—'}",
        f"分类：{' → '.join(taxon.get('classification') or []) or '—'}",
        f"识别特征：{join(ident.get('features'))}",
        f"识别置信度：{round(float(taxon.get('confidence') or 0), 2)}"
        f"{'（需人工复核）' if obs.get('provenance', {}).get('needs_review') else ''}",
        "",
        "生态知识",
        f"活动时间：{eco.get('activity') or '—'}",
        f"食性：{eco.get('diet') or '—'}",
        f"生命周期：{' → '.join(eco.get('lifecycle') or []) or '—'}",
        f"繁殖方式：{eco.get('reproduction') or '—'}",
        f"行为特征：{join(eco.get('behaviors'))}",
        f"成虫寿命：{eco.get('adult_lifespan') or '—'}",
        "",
        "形态特征",
        f"尺寸：翅展约 {span_text}",
        f"颜色：{join(morph.get('colors'))}",
        f"纹样：{join(morph.get('patterns'))}",
        f"结构：{join(morph.get('structures'))}",
        f"特殊特征：{morph.get('sex_dimorphism') or '—'}",
        "",
        "生境与分布",
        f"生境类型：{join(hab.get('types'))}",
        f"季节分布：{hab.get('seasonality') or '—'}",
        f"环境关系：{hab.get('relationship') or '—'}",
        "",
        f"生态小知识：{obs.get('notes') or '—'}",
        "",
        f"动画参数：{'有翅 ' + str(ann['wing']['count']) + ' 片 · ' + str(ann['wing']['hz']) + ' Hz' if ann.get('wing', {}).get('present') else '无翅'} · "
        f"步频 {ann.get('leg', {}).get('hz')} Hz · 触角 {ann.get('antenna', {}).get('style')}",
    ]
    return "\n".join(lines) + "\n"


def main():
    cli = argparse.ArgumentParser(description="看图识别昆虫并生成观察记录")
    cli.add_argument("--work", required=True, help="任务目录，需已有 prepared/edited.png")
    cli.add_argument("--context", help="观察环境 JSON（地点/天气/时间等）")
    cli.add_argument("--model", help="视觉模型，默认 hy-vision-2.0-instruct")
    args = cli.parse_args()

    if not (os.environ.get("TOKENHUB_API_KEY") or "").strip():
        raise SystemExit("缺少 TOKENHUB_API_KEY")
    context = {}
    if args.context:
        context = json.loads(Path(args.context).read_text(encoding="utf-8"))
    observation = build(args.work, context, args.model)
    print(json.dumps({"taxon": observation["taxon"], "animation": observation["animation"],
                      "provenance": observation["provenance"]}, ensure_ascii=False, indent=2))
    print(f"已写入 {Path(args.work) / 'observation.json'} / observation.md")
    return 0


if __name__ == "__main__":
    sys.exit(main())
