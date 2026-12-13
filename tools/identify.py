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
    VISION_MODEL       默认 deepseek-v4.1-flash-1017
                       （hy-vision-2.0-instruct 于 2026-12-30 下线，见公告 2602）
    IDENTIFY_CACHE_DIR 识别缓存目录，默认 work/_identify_cache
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

import identify_cache

BASE = "https://tokenhub.tencentmaas.com"
# hy-vision-2.0-instruct 将于 2026-12-30 下线（公告 2602，不自动切换），
# 实测 hy4 / hy4-flash 在物种定名上明显弱于视觉专用模型，故切到 deepseek 多模态。
DEFAULT_MODEL = "deepseek-v4.1-flash-1017"
# 改 PROMPT 正文、温度、请求体结构时手动 +1；它参与识别缓存键，不 bump 会复用旧结果。
PROMPT_VERSION = 5

PROMPT = """You are an assistant that records insect morphology and ecology. Output a single JSON object only - no markdown fences, no explanation.

Requirements:
1. taxon must give the single most likely species you judge: scientific uses binomial nomenclature "Genus species" (e.g. Geotrupes stercorarius);
   name_zh carries the matching English common name (the key name is kept unchanged for compatibility). Even when unsure, give the most likely
   species and express uncertainty through confidence (0-1); never substitute null for a judgement.
2. Also output candidates: the 3 best candidates in descending likelihood, each with name_zh / scientific / rank / confidence.
   The first entry must be identical to taxon. Only when nothing fits a known species should that entry be "<Genus> sp." or a family name,
   and reason must state where identification stalled (e.g. "dorsal view only; ventral and leg structures not visible").
3. Never invent scientific names. Binomial spellings must exist; prefer a broader taxonomic rank over a misspelled or fabricated species.
4. encounter / light / atmosphere are device-side records (ID, date, time, locality, coordinates, method, light-trap parameters, weather):
   they are not visible in the image. Copy them verbatim only when context is supplied in the message; otherwise set the whole block to null.
   Never invent or embellish them.
5. If an ecological statement is uncertain, write "to be verified" in that field.
6. classification uses English taxonomic ranks from kingdom down to family/genus; include only what you are confident about.
7. Missing fields must be null; do not omit keys.
8. morphology must include a real-world size estimate (centimetres, one decimal allowed, estimated from the photo):
   with exposed wing surfaces give wingspan_cm (wingspan [min,max]); with closed elytra or no visible wing surface give
   body_length_cm (body length [min,max]); both may be given. Size is the only human-readable number on the nameplate - never leave it null.
9. Every free-text value must be written in English.

JSON structure:
{
  "taxon": {
    "name_zh": null, "scientific": null,
    "rank": "species|genus|family|order|uncertain",
    "classification": ["Animalia", "Arthropoda", "Insecta", "Lepidoptera", "Saturniidae", "Actias"],
    "confidence": 0.0
  },
  "candidates": [
    {"name_zh": null, "scientific": null, "rank": "species", "confidence": 0.0},
    {"name_zh": null, "scientific": null, "rank": "species", "confidence": 0.0},
    {"name_zh": null, "scientific": null, "rank": "species", "confidence": 0.0}
  ],
  "reason": null,
  "identification": {"features": ["pale green wings", "transparent eyespots", "long slender hindwing tails"]},
  "morphology": {
    "wingspan_cm": [7.5, 10.5],
    "body_length_cm": [3.8, 4.6],
    "colors": ["pale green", "blue green"], "patterns": ["transparent eyespots", "pinkish brown marginal bands"],
    "structures": ["forewings", "hindwings", "head", "thorax", "abdomen", "feathery antennae", "three pairs of legs"],
    "sex_dimorphism": "male antennae are usually bushier than the female's"
  },
  "ecology": {
    "activity": "adults are mainly nocturnal",
    "diet": "adults do not feed; larvae feed on leaves",
    "lifecycle": ["egg", "larva", "pupa", "adult"],
    "reproduction": "sexual; females attract males with pheromones",
    "behaviors": ["attracted to light", "nocturnal"],
    "adult_lifespan": "usually about a week or less"
  },
  "habitat": {
    "types": ["deciduous broadleaf forest", "woodland", "rural areas with large trees"],
    "seasonality": "one generation per year in northern populations, two to three in parts of the south",
    "relationship": "larvae depend on host trees; pupae overwinter in leaf litter beneath the host; adults are attracted to light"
  },
  "notes": "no more than 80 words",
  "encounter": {"encounter_id": null, "date": null, "time": null, "place": null, "coords": null, "method": null},
  "light": {"light_source": null, "wavelength_nm": null, "illuminance_lx": null, "ambient_light": null},
  "atmosphere": {"temperature_c": null, "humidity_rh": null, "wind_ms": null, "rain_mm": null, "cloud": null, "moon_phase": null}
}

Example (few-shot). Input: a Luna moth photo + this context:
context = {"encounter_id":"ENCOUNTER-001","date":"2026.11.30","time":"20:12:08","place":"Chaoshan Scenic Area, Hangzhou","coords":"30.42°N, 120.20°E","method":"night survey, light trap","light_source":"UV LED","wavelength_nm":365,"illuminance_lx":120,"ambient_light":"street lamps, building lighting","temperature_c":13,"humidity_rh":78,"wind_ms":1.8,"rain_mm":0,"cloud":"cloudy","moon_phase":"waxing gibbous","vegetation":"evergreen trees, shrubs","habitat":"urban park forest edge"}

Output:
{
  "taxon": {
    "name_zh": "Luna Moth",
    "scientific": "Actias luna",
    "rank": "species",
    "classification": ["Animalia", "Arthropoda", "Insecta", "Lepidoptera", "Saturniidae", "Actias"],
    "confidence": 0.92
  },
  "identification": {"features": ["pale green wings", "transparent eyespots", "long slender hindwing tails"]},
  "morphology": {
    "wingspan_cm": [7.5, 10.5],
    "body_length_cm": [3.8, 4.6],
    "colors": ["pale green", "blue green"],
    "patterns": ["transparent eyespots on all four wings", "pinkish brown or yellow marginal bands"],
    "structures": ["forewings", "hindwings", "head", "thorax", "abdomen", "feathery antennae", "three pairs of legs"],
    "sex_dimorphism": "male antennae are usually bushier than the female's; hindwings carry long curved tails"
  },
  "ecology": {
    "activity": "adults are mainly nocturnal",
    "diet": "adults do not feed; larvae feed on leaves",
    "lifecycle": ["egg", "larva", "pupa", "adult"],
    "reproduction": "sexual; females attract males with pheromones",
    "behaviors": ["attracted to light", "strong fliers", "nocturnal"],
    "adult_lifespan": "usually about a week or less"
  },
  "habitat": {
    "types": ["deciduous broadleaf forest", "woodland", "rural areas with large trees"],
    "seasonality": "usually one generation per year in the north, two to three in parts of the south",
    "relationship": "larvae depend on host trees; pupae overwinter in leaf litter beneath the host; adults are attracted to light"
  },
  "notes": "Adult Luna moths cannot feed and rely on energy stored as larvae to mate and reproduce. Larvae feed on birch, walnut, persimmon and sweetgum leaves.",
  "encounter": {"encounter_id": "ENCOUNTER-001", "date": "2026.11.30", "time": "20:12:08", "place": "Chaoshan Scenic Area, Hangzhou", "coords": "30.42°N, 120.20°E", "method": "night survey, light trap"},
  "light": {"light_source": "UV LED", "wavelength_nm": 365, "illuminance_lx": 120, "ambient_light": "street lamps, building lighting"},
  "atmosphere": {"temperature_c": 13, "humidity_rh": 78, "wind_ms": 1.8, "rain_mm": 0, "cloud": "cloudy", "moon_phase": "waxing gibbous"}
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
        raise RuntimeError(f"Model returned no JSON: {text[:200]}")
    return json.loads(text[start:end + 1])


def _call_vision(image_path, model, context=None):
    # context 由设备/人工记录提供，模型只回填、不推断；没有就明确告诉它整块留 null
    prompt = PROMPT + """
You must also output display_layout, based on the parts actually visible in the transparent cutout. Do not infer hidden wings from species knowledge.
Coordinates are normalised to the whole input image (including transparent margins): top-left [0,0], bottom-right [1,1].
head and tail are the head end and the abdominal tip of the body (excluding antennae / wing tails).
wing_roots are the two visible wing roots from image left to right. thorax and abdomen are [centre x, centre y, half width, half height],
covering the body only - excluding legs, antennae and spread wings. Use null for anything you cannot see.
kind is winged only when a moveable exposed wing surface is visible; closed elytra or no exposed wing surface is ground.
For ground, list only recognisable walking legs in legs, avoiding antennae and overlapping legs. Each entry contains
side (left or right with the head pointing up), index (1-3 front to back on that side),
hip (where it meets the thorax), knee (main bend), foot (tip), confidence (0-1).
All three points must refer to the same visible leg. Adult insects normally have six legs (three per side: left 1-3, right 1-3);
for ground specimens confirmed as adults, prefer marking all six: when a leg is hidden by the body, wings or another leg, extend
from the visible hip and knee outward to estimate the tip and lower that leg's confidence to about 0.65; omit it only if even the hip is invisible.
For larvae, groups with reduced legs (scale insects, female bagworms, Strepsiptera) or non-insects (e.g. arachnids with eight legs),
mark the actual visible count - never invent legs to reach six. Never treat antennae, mouthparts, wing veins or cerci as legs.
JSON structure of display_layout:
{"kind":"winged|ground","confidence":0.0,"head":null,"tail":null,"wing_roots":null,"thorax":null,"abdomen":null,
 "legs":[{"side":"left","index":1,"hip":[0.48,0.41],"knee":[0.31,0.36],"foot":[0.22,0.27],"confidence":0.9}]}
"""
    if context:
        prompt += "\n\nTask context (copy verbatim into encounter / light / atmosphere, do not rewrite):\n" + \
                  json.dumps(context, ensure_ascii=False)
    body = {
        "model": model,
        "temperature": 0,
        "max_tokens": 4000,
        "messages": [{
            "role": "user",
            "content": [
                {"type": "text", "text": prompt},
                {"type": "image_url", "image_url": {"url": _data_url(image_path),
                                                    "detail": "high"}},
            ],
        }],
    }
    # deepseek 多模态默认开深度思考，推理 token 会吃满 max_tokens 让正文变成空串；
    # 提取结构化 JSON 不需要它思考。hy-vision 系不接受该参数，不能无脑传。
    if model.startswith("deepseek"):
        body["thinking"] = {"type": "disabled"}
    started = time.time()
    response = _session().post(BASE + "/v1/chat/completions",
                               headers={"Authorization": f"Bearer {os.environ['TOKENHUB_API_KEY']}"},
                               json=body, timeout=int(os.environ.get("IDENTIFY_TIMEOUT") or 120))
    if response.status_code == 402:
        raise RuntimeError("TokenHub has no available quota: enable pay-as-you-go at https://console.cloud.tencent.com/tokenhub/inference")
    if response.status_code >= 400:
        raise RuntimeError(f"Vision API HTTP {response.status_code}: {response.text[:200]}")
    data = response.json()
    if data.get("error"):
        raise RuntimeError(f"Identification failed: {data['error']}")
    message = (data.get("choices") or [{}])[0].get("message") or {}
    parsed = _parse_json(message.get("content"))
    usage = (data.get("tokenhub_usage") or data.get("usage") or {}).get("total_tokens")
    return parsed, {"model": model, "seconds": round(time.time() - started, 1),
                    "tokens": usage, "request_id": data.get("request_id")}


def _has(text, *keys):
    t = str(text or "").lower()
    return any(k.lower() in t for k in keys)


_ORDER_EN = ("lepidoptera", "diptera", "hymenoptera", "coleoptera", "hemiptera",
             "neuroptera", "blattodea", "orthoptera", "mantodea")
_WINGED = ("鳞翅目", "双翅目", "膜翅目", "鞘翅目", "半翅目", "脉翅目", "蜚蠊目",
           "lepidoptera", "diptera", "hymenoptera", "coleoptera", "hemiptera", "neuroptera", "blattodea")
_MOTH = ("鳞翅目", "lepidoptera")


def _motion(taxon, morphology, ecology):
    """Map identification results into procedural animation parameters - a rule table, not model-generated motion."""
    name = " ".join(filter(None, [taxon.get("name_zh"), taxon.get("scientific")]))
    classification = taxon.get("classification") or []
    order = next((c for c in classification
                  if isinstance(c, str) and (c.endswith("目") or c.lower() in _ORDER_EN)), "")
    order_l = order.lower()
    structures = " ".join(morphology.get("structures") or [])
    is_moth = order_l in _MOTH

    has_wings = bool(_has(structures, "翅", "wing")) or order_l in _WINGED
    wings = 0
    wing_hz = 0.0
    if has_wings:
        wings = 4 if is_moth or _has(structures, "后翅", "hindwing") else 2
        wing_hz = 11.0 if is_moth else 18.0
        if _has(name, "蛾", "moth"):
            wing_hz = 12.0

    body = " ".join(classification + [name])
    gait = 1.6
    if _has(name, "蛾", "moth") or is_moth:
        gait = 0.9          # moth legs are rarely used for walking
    elif _has(body, "鞘翅目", "甲虫", "coleoptera", "beetle"):
        gait = 1.3
    elif _has(body, "蜘蛛", "spider"):
        gait = 2.0

    style = ("feathery" if _has(structures, "羽状", "feathery")
             else ("clubbed" if _has(structures, "棒状", "clubbed") else "filiform"))
    nocturnal = _has(ecology.get("activity"), "夜", "nocturn", "night")
    return {
        "preset": "idle" if nocturnal else "idle",
        "wing": {"present": has_wings, "count": wings, "hz": wing_hz, "amp": 0.9 if has_wings else 0.0},
        "leg": {"hz": gait, "amp": 0.8, "gait": "tripod"},
        "antenna": {"style": style, "hz": 1.5, "amp": 1.0},
        "abdomen": {"breath_hz": 0.25},
        "notes": "Parameters derived from taxonomy / morphology / behaviour rules; overridable before publishing",
    }


def _clean(value):
    if isinstance(value, str):
        text = value.strip()
        return text or None
    return value


def display_layout(raw):
    if not isinstance(raw, dict):
        return {}
    kind = raw.get("kind")
    confidence = raw.get("confidence")
    if kind not in ("winged", "ground") or type(confidence) not in (int, float) or not 0 <= confidence <= 1:
        return {}
    if confidence < 0.60:
        return {}

    def coordinates(value, size):
        if isinstance(value, list) and len(value) == size and all(
            type(x) in (int, float) and 0 <= x <= 1 for x in value
        ) and (size != 4 or all(0.005 <= r <= 0.5 for r in value[2:])):
            return value
        return None

    roots = raw.get("wing_roots")
    roots = [coordinates(v, 2) for v in roots] if isinstance(roots, list) and len(roots) == 2 else []
    legs = {}
    if kind == "ground" and isinstance(raw.get("legs"), list):
        for leg in raw["legs"][:12]:
            if not isinstance(leg, dict):
                continue
            side, index, score = leg.get("side"), leg.get("index"), leg.get("confidence")
            if (side not in ("left", "right") or type(index) is not int or index not in (1, 2, 3)
                    or type(score) not in (int, float) or not 0.60 <= score <= 1):
                continue
            points = {key: coordinates(leg.get(key), 2) for key in ("hip", "knee", "foot")}
            if not all(points.values()) or len({tuple(p) for p in points.values()}) != 3:
                continue
            if score > legs.get((side, index), {}).get("confidence", 0):
                legs[side, index] = {"side": side, "index": index, "confidence": score, **points}
    return {"kind": kind, "confidence": confidence,
            "head": coordinates(raw.get("head"), 2), "tail": coordinates(raw.get("tail"), 2),
            "wing_roots": roots if roots and all(roots) and roots[0] != roots[1] else None,
            "thorax": coordinates(raw.get("thorax"), 4), "abdomen": coordinates(raw.get("abdomen"), 4),
            "legs": list(legs.values())}


def _source_frame(work):
    """原始相机帧路径：input_manifest.json 里选中那条。没有就返回 None（不缓存）。"""
    manifest = work / "input_manifest.json"
    if not manifest.is_file():
        return None
    try:
        data = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    axis = data.get("selected_axis")
    entries = [c for c in (data.get("candidates") or []) if isinstance(c, dict)]
    for entry in entries:
        if entry.get("axis") == axis and entry.get("path"):
            path = Path(entry["path"])
            if path.is_file():
                return path
    return None


def build(work, context=None, model=None):
    work = Path(work)
    manifest = work / "prepared" / "prepared_manifest.json"
    image = Path(json.loads(manifest.read_text(encoding="utf-8"))["primary"]["path"]) if manifest.is_file() else work / "prepared" / "edited.png"
    if not image.is_file():
        raise RuntimeError(f"Missing cutout artifact: {image}")

    # 观察环境（地点/天气/时间）来自设备或人工填写，放在任务目录里自动读取；
    # 调用方传入的 context 优先级更高。
    context = dict(context or {})
    auto = work / "observation_context.json"
    if auto.is_file():
        context = {**json.loads(auto.read_text(encoding="utf-8")), **context}

    chosen = model or (os.environ.get("VISION_MODEL") or DEFAULT_MODEL)
    key = identify_cache.frame_key(_source_frame(work), chosen, PROMPT_VERSION)
    visual = identify_cache.get(key)
    if visual is not None:
        raw = visual
        meta = {"model": chosen, "seconds": 0, "tokens": 0, "request_id": None,
                "cache_hit": True}
    else:
        raw, meta = _call_vision(image, chosen, context)
        meta["cache_hit"] = False
        identify_cache.put(key, raw, chosen, PROMPT_VERSION)
    # 拷贝一份：下面会原地加「疑似」前缀，不能改到 raw（缓存要多处复用同一份原始输出）
    taxon = dict(raw.get("taxon") or {})
    confidence = float(taxon.get("confidence") or 0)
    if confidence < 0.55:
        taxon["rank"] = "uncertain"
        if taxon.get("name_zh"):
            taxon["name_zh"] = f"Suspected {taxon['name_zh']}"
    morphology = raw.get("morphology") or {}
    ecology = raw.get("ecology") or {}
    habitat = raw.get("habitat") or {}
    # Top-3 候选只做留痕：下游只读 taxon 主字段，候选留给复核与审计
    candidates = [c for c in (raw.get("candidates") or [])
                  if isinstance(c, dict) and (c.get("scientific") or c.get("name_zh"))][:3]

    observation = {
        "schema_version": 1,
        "encounter": {k: (context or {}).get(k) for k in CONTEXT_FIELDS},
        "taxon": taxon,
        "candidates": candidates,
        "reason": raw.get("reason"),
        "identification": raw.get("identification") or {},
        "morphology": morphology,
        "display_layout": display_layout(raw.get("display_layout")),
        "ecology": ecology,
        "habitat": habitat,
        "notes": raw.get("notes"),
        "animation": _motion(taxon, morphology, ecology),
        # 只到科/属级也算「需人工复核」：标本记录要的是物种身份，不是科名
        "provenance": {**meta, "image": str(image), "prompt_version": PROMPT_VERSION,
                       "needs_review": confidence < 0.7 or taxon.get("rank") != "species"},
    }
    (work / "observation.json").write_text(
        json.dumps(observation, ensure_ascii=False, indent=2), encoding="utf-8")
    (work / "observation.md").write_text(render_markdown(observation), encoding="utf-8")
    return observation


SECTION_NAMES = {
    "encounter_id": "Encounter ID", "date": "Date", "time": "Time", "place": "Locality",
    "coords": "Coordinates", "method": "Method", "light_source": "Light source",
    "wavelength_nm": "Peak wavelength", "illuminance_lx": "Illuminance", "ambient_light": "Ambient light",
    "temperature_c": "Temperature", "humidity_rh": "Humidity", "wind_ms": "Wind", "rain_mm": "Rainfall",
    "cloud": "Cloud cover", "moon_phase": "Moon phase", "vegetation": "Surrounding vegetation",
    "habitat": "Surrounding habitat",
}


def _cm_range(value):
    """[min, max] / 单值 → 「a–b cm」或「a cm」，给不出就空串。"""
    if isinstance(value, list) and len(value) == 2:
        return f"{value[0]:g}–{value[1]:g} cm"
    if isinstance(value, (int, float)) and value > 0:
        return f"{value:g} cm"
    return ""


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

    span = _cm_range(morph.get("wingspan_cm"))
    body_cm = _cm_range(morph.get("body_length_cm"))
    span = _cm_range(morph.get("wingspan_cm"))
    body_cm = _cm_range(morph.get("body_length_cm"))
    size_text = " · ".join(filter(None, [
        f"Wingspan {span}" if span else "",
        f"Body length {body_cm}" if body_cm else "",
    ])) or "—"
    join = lambda v: ", ".join(v) if isinstance(v, list) and v else (v or "—")  # noqa: E731

    lines = [
        f"Encounter ID: {val('encounter_id')}",
        f"Date: {val('date')}",
        f"Time: {val('time')}",
        f"Locality: {val('place')}",
        f"Coordinates: {val('coords')}",
        f"Method: {val('method')}",
        "",
        f"Light source: {val('light_source')}",
        f"Peak wavelength: {val('wavelength_nm')}",
        f"Illuminance: {val('illuminance_lx')}",
        f"Ambient light: {val('ambient_light')}",
        "",
        f"Temperature: {val('temperature_c')}",
        f"Humidity: {val('humidity_rh')}",
        f"Wind: {val('wind_ms')}",
        f"Rainfall: {val('rain_mm')}",
        f"Cloud cover: {val('cloud')}",
        f"Moon phase: {val('moon_phase')}",
        f"Surrounding vegetation: {val('vegetation')}",
        f"Surrounding habitat: {val('habitat')}",
        "",
        "Species identity",
        f"Name: {taxon.get('name_zh') or 'Unidentified'}",
        f"Scientific name: {taxon.get('scientific') or '—'}",
        f"Taxonomy: {' → '.join(taxon.get('classification') or []) or '—'}",
        f"Key features: {join(ident.get('features'))}",
        f"Confidence: {round(float(taxon.get('confidence') or 0), 2)}"
        f"{' (needs review)' if obs.get('provenance', {}).get('needs_review') else ''}",
        "",
        "Ecology",
        f"Activity: {eco.get('activity') or '—'}",
        f"Diet: {eco.get('diet') or '—'}",
        f"Life cycle: {' → '.join(eco.get('lifecycle') or []) or '—'}",
        f"Reproduction: {eco.get('reproduction') or '—'}",
        f"Behavior: {join(eco.get('behaviors'))}",
        f"Adult lifespan: {eco.get('adult_lifespan') or '—'}",
        "",
        "Morphology",
        f"Size: {size_text}",
        f"Colors: {join(morph.get('colors'))}",
        f"Patterns: {join(morph.get('patterns'))}",
        f"Structures: {join(morph.get('structures'))}",
        f"Special features: {morph.get('sex_dimorphism') or '—'}",
        "",
        "Habitat and distribution",
        f"Habitat types: {join(hab.get('types'))}",
        f"Seasonality: {hab.get('seasonality') or '—'}",
        f"Relationship: {hab.get('relationship') or '—'}",
        "",
        f"Field note: {obs.get('notes') or '—'}",
        "",
        f"Animation: {'winged, ' + str(ann['wing']['count']) + ' wings · ' + str(ann['wing']['hz']) + ' Hz' if ann.get('wing', {}).get('present') else 'wingless'} · "
        f"step {ann.get('leg', {}).get('hz')} Hz · antenna {ann.get('antenna', {}).get('style')}",
    ]
    return "\n".join(lines) + "\n"


def main():
    cli = argparse.ArgumentParser(description="Identify the insect from the image and write an observation record")
    cli.add_argument("--work", required=True, help="job directory; must already contain prepared/edited.png")
    cli.add_argument("--context", help="observation context JSON (locality/weather/time etc.)")
    cli.add_argument("--model", help=f"vision model, default {DEFAULT_MODEL}")
    args = cli.parse_args()

    if not (os.environ.get("TOKENHUB_API_KEY") or "").strip():
        raise SystemExit("Missing TOKENHUB_API_KEY")
    context = {}
    if args.context:
        context = json.loads(Path(args.context).read_text(encoding="utf-8"))
    observation = build(args.work, context, args.model)
    print(json.dumps({"taxon": observation["taxon"], "animation": observation["animation"],
                      "provenance": observation["provenance"]}, ensure_ascii=False, indent=2))
    print(f"Wrote {Path(args.work) / 'observation.json'} / observation.md")
    return 0


if __name__ == "__main__":
    sys.exit(main())
