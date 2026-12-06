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
PROMPT_VERSION = 4

PROMPT = """你是昆虫形态与生态记录助手。只输出一个 JSON 对象，不要 markdown 代码块，不要任何解释。

要求：
1. taxon 必须给出你判断的「最可能物种」：scientific 用双名法「属名 种加词」（如 Geotrupes stercorarius），
   name_zh 给对应的中文种名。把握不大也要给出最可能的那个种，用 confidence（0–1）表达不确定程度，
   不要用 null 代替判断。
2. 另外输出 candidates：按可能性从高到低给 3 个候选物种，每项含 name_zh / scientific / rank / confidence，
   第一项必须与 taxon 完全一致。只有确实无法归入任何已知种时，才把该项写成「属名 sp.」或科名，
   并在 reason 里写清卡在哪一步（例如「仅见背面，无法看清腹面与足部结构」）。
3. 禁止编造学名。双名法拼写必须真实存在；宁可给更宽的分类阶元，也绝不能拼错或臆造一个种名。
2. encounter / light / atmosphere 三块是「设备侧记录」（编号、日期、时间、地点、坐标、方式、灯诱参数、气象）：这些不在图片里，只有我在消息里给出 context 时才原样回填，没给就整块 null，禁止自行编造或美化。
3. 生态知识若不确定，在对应字段里写“待核实”。
4. classification 用中文分类阶元，从界到科/属，能确定的才写。
5. 字段缺失一律用 null，不要省略键。
6. morphology 里必须给出一个实物尺寸估计（单位厘米，允许一位小数，看照片估计即可）：
   有外露翅面的给 wingspan_cm（翅展 [最小,最大]），闭合鞘翅/无明显翅面的给 body_length_cm（体长 [最小,最大]）；
   两类都可以给。尺寸是铭牌上唯一给人看的数字，禁止留 null。

JSON 结构：
{
  "taxon": {
    "name_zh": null, "scientific": null,
    "rank": "species|genus|family|order|uncertain",
    "classification": ["动物界", "节肢动物门", "昆虫纲", "鳞翅目", "天蚕蛾科", "月蛾属"],
    "confidence": 0.0
  },
  "candidates": [
    {"name_zh": null, "scientific": null, "rank": "species", "confidence": 0.0},
    {"name_zh": null, "scientific": null, "rank": "species", "confidence": 0.0},
    {"name_zh": null, "scientific": null, "rank": "species", "confidence": 0.0}
  ],
  "reason": null,
  "identification": {"features": ["浅绿色翅膀", "透明眼状斑", "细长后翅尾突"]},
  "morphology": {
    "wingspan_cm": [7.5, 10.5],
    "body_length_cm": [3.8, 4.6],
    "colors": ["浅绿色", "蓝绿色"], "patterns": ["透明眼状斑", "粉褐色边缘色带"],
    "structures": ["前翅", "后翅", "头部", "胸部", "腹部", "羽状触角", "三对足"],
    "sex_dimorphism": "雄蛾触角通常比雌蛾更浓密"
  },
  "ecology": {
    "activity": "成虫主要在夜间活动",
    "diet": "成虫不取食；幼虫取食植物叶片",
    "lifecycle": ["卵", "幼虫", "蛹", "成虫"],
    "reproduction": "有性繁殖，雌蛾通过释放信息素吸引雄蛾",
    "behaviors": ["趋光行为", "夜间活动"],
    "adult_lifespan": "通常约一周或更短"
  },
  "habitat": {
    "types": ["落叶阔叶林", "林地", "具有大型树木的郊野环境"],
    "seasonality": "北方种群每年一代，南方部分地区每年两至三代",
    "relationship": "幼虫依赖寄主树木；蛹在寄主下方落叶层越冬；成虫趋光"
  },
  "notes": "不超过 80 字",
  "encounter": {"encounter_id": null, "date": null, "time": null, "place": null, "coords": null, "method": null},
  "light": {"light_source": null, "wavelength_nm": null, "illuminance_lx": null, "ambient_light": null},
  "atmosphere": {"temperature_c": null, "humidity_rh": null, "wind_ms": null, "rain_mm": null, "cloud": null, "moon_phase": null}
}

示例（few-shot）。输入：一张月蛾照片 + 以下 context：
context = {"encounter_id":"ENCOUNTER-001","date":"2026.11.30","time":"20:12:08","place":"杭州超山风景区","coords":"30.42°N, 120.20°E","method":"夜间灯诱观察","light_source":"UV LED","wavelength_nm":365,"illuminance_lx":120,"ambient_light":"道路灯、建筑照明","temperature_c":13,"humidity_rh":78,"wind_ms":1.8,"rain_mm":0,"cloud":"多云","moon_phase":"盈凸月","vegetation":"常绿乔木、灌木","habitat":"城市公园林缘"}

输出：
{
  "taxon": {
    "name_zh": "月蛾",
    "scientific": "Actias luna",
    "rank": "species",
    "classification": ["动物界", "节肢动物门", "昆虫纲", "鳞翅目", "天蚕蛾科", "月蛾属"],
    "confidence": 0.92
  },
  "identification": {"features": ["浅绿色翅膀", "透明眼状斑", "细长后翅尾突"]},
  "morphology": {
    "wingspan_cm": [7.5, 10.5],
    "body_length_cm": [3.8, 4.6],
    "colors": ["浅绿色", "蓝绿色"],
    "patterns": ["四片翅膀具透明眼状斑", "边缘带粉褐色或黄色色带"],
    "structures": ["前翅", "后翅", "头部", "胸部", "腹部", "羽状触角", "三对足"],
    "sex_dimorphism": "雄蛾触角通常比雌蛾更浓密；后翅具细长弯曲尾突"
  },
  "ecology": {
    "activity": "成虫主要在夜间活动",
    "diet": "成虫不取食；幼虫取食植物叶片",
    "lifecycle": ["卵", "幼虫", "蛹", "成虫"],
    "reproduction": "有性繁殖，雌蛾通过释放信息素吸引雄蛾",
    "behaviors": ["具有趋光行为", "成虫飞行能力较强", "夜间活动"],
    "adult_lifespan": "通常约一周或更短"
  },
  "habitat": {
    "types": ["落叶阔叶林", "林地", "具有大型树木的郊野环境"],
    "seasonality": "北方种群通常每年一代，南方部分地区每年两至三代",
    "relationship": "幼虫依赖寄主树木；蛹通常在寄主植物下方落叶层越冬；成虫具趋光行为"
  },
  "notes": "月蛾成虫没有功能性取食能力，主要依靠幼虫阶段积累的能量完成交配和繁殖。幼虫取食桦树、胡桃树、柿树和枫香树等叶片。",
  "encounter": {"encounter_id": "ENCOUNTER-001", "date": "2026.11.30", "time": "20:12:08", "place": "杭州超山风景区", "coords": "30.42°N, 120.20°E", "method": "夜间灯诱观察"},
  "light": {"light_source": "UV LED", "wavelength_nm": 365, "illuminance_lx": 120, "ambient_light": "道路灯、建筑照明"},
  "atmosphere": {"temperature_c": 13, "humidity_rh": 78, "wind_ms": 1.8, "rain_mm": 0, "cloud": "多云", "moon_phase": "盈凸月"}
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


def _call_vision(image_path, model, context=None):
    # context 由设备/人工记录提供，模型只回填、不推断；没有就明确告诉它整块留 null
    prompt = PROMPT + """
另外必须输出 display_layout。依据透明抠图中实际看见的部位填写，不从物种常识补出遮住的翅。
坐标为整张输入图（包括透明边距）的归一化坐标，左上 [0,0]，右下 [1,1]。
head 和 tail 分别是虫身的头端和腹部末端（不含触角/翅尾）。
wing_roots 是从画面左到右的两个可见翅根。thorax、abdomen 为 [中心x,中心y,半宽,半高]，
只包住身体本身，排除腿、触角和展开的翅。看不清的字段填 null。
kind 只有看到可活动的外露翅面才填 winged；闭合鞘翅、无外露翅面填 ground。
ground 时在 legs 里仅标注可辨认的步足，避开触角和重叠不清的足。每条包含
side（将头朝上时画面左或右，left/right）、index（同侧前到后 1–3）、
hip（接到胸部的位置）、knee（腿的主要弯折点）、foot（足尖）、confidence（0–1）。
三个点都要对应图中可见的同一条腿。昆虫成虫正常为六足（胸部三对：左 1–3、右 1–3），
ground 类若确为成虫，请优先标全这六条：某条被身体、翅或别的腿挡住时，按可见的髋部与膝关节
朝外延长估计足尖，把该条 confidence 降到 0.65 左右，只有连髋部都看不到才省略。
若标本为幼虫、足部退化类群（介壳虫、蓑蛾雌虫、捻翅虫等），或并非昆虫（如蛛形纲八足），
按实际可见数量填写，禁止为凑足六条而虚构。禁止把触角、口器、翅脉、尾须当作足。
display_layout 的 JSON 结构：
{"kind":"winged|ground","confidence":0.0,"head":null,"tail":null,"wing_roots":null,"thorax":null,"abdomen":null,
 "legs":[{"side":"left","index":1,"hip":[0.48,0.41],"knee":[0.31,0.36],"foot":[0.22,0.27],"confidence":0.9}]}
"""
    if context:
        prompt += "\n\n本次任务 context（原样回填到 encounter / light / atmosphere，勿改写）：\n" + \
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
        raise RuntimeError(f"缺少抠图产物：{image}")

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
            taxon["name_zh"] = f"疑似{taxon['name_zh']}"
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
    "encounter_id": "观察编号", "date": "观察日期", "time": "发现时间", "place": "观察地点",
    "coords": "地理坐标", "method": "观察方式", "light_source": "灯诱光源",
    "wavelength_nm": "峰值波长", "illuminance_lx": "光照强度", "ambient_light": "周边人工照明",
    "temperature_c": "气温", "humidity_rh": "相对湿度", "wind_ms": "风速", "rain_mm": "降雨",
    "cloud": "云量", "moon_phase": "月相", "vegetation": "周边植被", "habitat": "周边生境",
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
    size_text = " · ".join(filter(None, [
        f"翅展约 {span}" if span else "",
        f"体长约 {body_cm}" if body_cm else "",
    ])) or "—"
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
        f"尺寸：{size_text}",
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
    cli.add_argument("--model", help=f"视觉模型，默认 {DEFAULT_MODEL}")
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
