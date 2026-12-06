#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""识别缓存：同一张原始相机帧 + 同一模型 + 同一 PROMPT_VERSION 只调一次视觉模型。

为什么键用原始帧而不是抠图产物：抠图走生成式图像编辑（hy-image），同一张原图
每次产出的绿幕图都不同，拿抠图产物做键命中率恒为 0。原始帧在
work/<job>/input_manifest.json 的 candidates[].path 里。

为什么只缓存视觉部分：encounter 本来就由 context 重填、与模型无关；
taxon / candidates / morphology / display_layout 才是模型看图的产物。

为什么落点不能是 work/<job>：每个任务目录都是新建的，跨任务命中率≈0。
默认放 work/_identify_cache，可用 IDENTIFY_CACHE_DIR 覆盖。
"""
import hashlib
import json
import os
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCHEMA = 1
VISUAL_KEYS = ("taxon", "candidates", "reason", "identification", "morphology",
               "ecology", "habitat", "notes", "display_layout")


def base_dir():
    return Path(os.environ.get("IDENTIFY_CACHE_DIR") or (ROOT / "work" / "_identify_cache"))


def frame_key(frame, model, prompt_version):
    """原始帧字节 + 模型 + prompt 版本 → 缓存键；帧不存在返回 None（不缓存）。"""
    path = Path(frame) if frame else None
    if not path or not path.is_file():
        return None
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    seed = f"{digest}|{model}|{prompt_version}"
    return hashlib.sha256(seed.encode("utf-8")).hexdigest()[:32]


def get(key):
    """命中返回视觉部分 dict；未命中、文件损坏、版本不符一律返回 None。"""
    if not key:
        return None
    try:
        data = json.loads((base_dir() / f"{key}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    visual = data.get("visual")
    if data.get("schema") != SCHEMA or not isinstance(visual, dict):
        return None
    return visual


def put(key, raw, model, prompt_version):
    """只落视觉部分；没有 key 或模型没给出 taxon 就不写，避免把坏结果固化。"""
    if not key or not isinstance(raw, dict) or not raw.get("taxon"):
        return None
    record = {"schema": SCHEMA, "model": model, "prompt_version": prompt_version,
              "visual": {k: raw[k] for k in VISUAL_KEYS if k in raw}}
    directory = base_dir()
    try:
        directory.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=str(directory), suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(record, handle, ensure_ascii=False, indent=2)
        os.replace(tmp, directory / f"{key}.json")
    except OSError:
        return None
    return key
