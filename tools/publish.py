#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把一次生成的产物发布进公网图谱（产出纯静态目录，服务器只需要 nginx）。

    .venv/bin/python tools/publish.py --latest
    .venv/bin/python tools/publish.py --work work/20261114-213500-ab12cd \
        --name 薄荷 --owner 阿岚 --species 琥珀天蚕蛾

做的事
----
  1. 从 work/<job>/deliver/ 取 GLB / PLY；
  2. GLB 按公网口径瘦身（贴图降分辨率 + 转 JPEG，骨骼与几何不动）；
  3. 写进 dist/gallery/models/<id>.glb|ply；
  4. 在 dist/gallery/catalog.json 里登记一条；同一 job 重复发布只覆盖，不重复追加。

产物是纯静态的：dist/gallery/ 整目录拷到任何静态托管上就能用，
不需要 Python、不需要 .venv、不需要云端凭证。

位置（pos）在首次发布时定死，之后不再重算，避免刷新一次全都跳一遍。
"""
import argparse
import hashlib
import json
import math
import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORK = ROOT / "work"
DEFAULT_OUT = ROOT / "dist" / "gallery"
CATALOG_VERSION = 1
SAFE_ID = re.compile(r"^[0-9A-Za-z][0-9A-Za-z._-]*$")

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cos  # noqa: E402
import slim_glb  # noqa: E402


# ---------------------------------------------------------------- 选任务
def pick_job(arg_work):
    """--work 指定就用它；否则挑 work/ 下最新的、真的交付过产物的目录。"""
    if arg_work:
        path = Path(arg_work)
        if not path.is_absolute():
            path = ROOT / path
        path = path.resolve()
        if not path.is_dir():
            raise SystemExit(f"找不到任务目录：{path}")
        return path

    candidates = []
    for child in WORK.iterdir() if WORK.is_dir() else []:
        if not child.is_dir():
            continue
        deliver = child / "deliver"
        if (deliver / "specimen_rigged.glb").is_file():
            candidates.append((child.stat().st_mtime, child))
    if not candidates:
        raise SystemExit("work/ 里没有已交付的任务；先用 --work 指定，或先跑一次生成")
    return max(candidates)[1]


def load_report(job):
    path = job / "report.json"
    if not path.is_file():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {}


def source_files(job):
    deliver = job / "deliver"
    glb = deliver / "specimen_rigged.glb"
    ply = deliver / "specimen_pointcloud.ply"
    if not glb.is_file():
        alt = job / "insect_rigged_candidate.glb"
        if alt.is_file():
            glb = alt
        else:
            raise SystemExit(f"{job} 里没有 GLB 产物")
    return glb, ply if ply.is_file() else None


# ---------------------------------------------------------------- 位置
def spread(index):
    """确定性散布：第一条在正中，其余按黄金角铺开，刷新不会乱跳。"""
    if index <= 0:
        return {"x": 0.0, "y": 0.06, "z": 0.0}
    angle = index * 2.399963  # 黄金角，天然不打堆
    radius = min(0.86, 0.34 + 0.11 * index)
    return {
        "x": round(math.cos(angle) * radius, 3),
        "y": round(math.sin(angle * 1.7) * 0.26, 3),
        "z": round(math.sin(angle) * radius * 0.78, 3),
    }


# ---------------------------------------------------------------- 目录
def load_catalog(out):
    path = out / "catalog.json"
    if not path.is_file():
        return {"version": CATALOG_VERSION, "updated": "", "items": []}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {"version": CATALOG_VERSION, "updated": "", "items": []}
    if not isinstance(data.get("items"), list):
        data["items"] = []
    data.setdefault("version", CATALOG_VERSION)
    return data


def save_catalog(out, catalog):
    out.mkdir(parents=True, exist_ok=True)
    path = out / "catalog.json"
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(catalog, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)
    return path


def slug_for(job, cli_id):
    if cli_id:
        if not SAFE_ID.match(cli_id):
            raise SystemExit("--id 只能用字母数字和 . _ -")
        return cli_id
    name = job.name
    if not SAFE_ID.match(name):
        raise SystemExit(f"任务目录名不能当 id：{name}；用 --id 指定一个")
    return name


# ---------------------------------------------------------------- 瘦身
def slim(src, dst, max_side, quality, enabled):
    before = src.stat().st_size
    if not enabled:
        shutil.copyfile(src, dst)
        return {"before_mb": round(before / 1048576, 1),
                "after_mb": round(dst.stat().st_size / 1048576, 1), "slimmed": False}
    try:
        doc, binary = slim_glb.parse(src)
        doc, binary, _ = slim_glb.compress(doc, binary, max_side, quality)
        dst.write_bytes(slim_glb.build(doc, binary))
    except Exception as exc:  # noqa: BLE001
        # 瘦身失败不该阻断发布，退回原文件
        print(f"[publish] 瘦身失败（{type(exc).__name__}: {exc}），改用原文件", file=sys.stderr)
        shutil.copyfile(src, dst)
        return {"before_mb": round(before / 1048576, 1),
                "after_mb": round(dst.stat().st_size / 1048576, 1), "slimmed": False}
    return {"before_mb": round(before / 1048576, 1),
            "after_mb": round(dst.stat().st_size / 1048576, 1), "slimmed": True}


def breakdown(path):
    """GLB 里贴图与几何各占多少——决定下一步该压哪边。"""
    try:
        doc, _ = slim_glb.parse(path)
    except Exception:  # noqa: BLE001
        return {}
    views = doc.get("bufferViews", [])
    images = sum(views[i["bufferView"]]["byteLength"] for i in doc.get("images", [])
                 if isinstance(i.get("bufferView"), int) and i["bufferView"] < len(views))
    total = path.stat().st_size
    return {"total_mb": round(total / 1048576, 1),
            "images_mb": round(images / 1048576, 1),
            "geo_mb": round((total - images) / 1048576, 1)}


# ---------------------------------------------------------------- 主流程
def main():
    cli = argparse.ArgumentParser(description=__doc__,
                                  formatter_class=argparse.RawDescriptionHelpFormatter)
    cli.add_argument("--work", help="任务目录，如 work/20261114-213500-ab12cd")
    cli.add_argument("--latest", action="store_true", help="用最近一次已交付的任务（默认行为）")
    cli.add_argument("--out", default=str(DEFAULT_OUT), help="gallery 输出目录")
    cli.add_argument("--id", help="产物 ID（默认取任务目录名）")
    cli.add_argument("--name", default="", help="标本名")
    cli.add_argument("--owner", default="", help="收藏者")
    cli.add_argument("--species", default="", help="物种（默认沿用 report 的判定结果）")
    cli.add_argument("--latin", default="", help="学名")
    cli.add_argument("--date", default="", help="日期 YYYY-MM-DD（默认今天）")
    cli.add_argument("--max-side", type=int, default=1024, help="贴图最长边，默认 1024")
    cli.add_argument("--quality", type=int, default=85, help="JPEG 质量，默认 85")
    cli.add_argument("--no-slim", action="store_true", help="跳过瘦身，直接拷原文件")
    cli.add_argument("--upload", action="store_true",
                     help="传到 COS，catalog 里写完整 URL（需要 COS_SECRET_ID/COS_SECRET_KEY/COS_BUCKET）")
    args = cli.parse_args()

    job = pick_job(args.work)
    report = load_report(job)
    glb_src, ply_src = source_files(job)
    job_id = slug_for(job, args.id)

    out = Path(args.out)
    if not out.is_absolute():
        out = ROOT / out
    models = out / "models"
    models.mkdir(parents=True, exist_ok=True)

    glb_dst = models / f"{job_id}.glb"
    info = slim(glb_src, glb_dst, args.max_side, args.quality, not args.no_slim)

    ply_dst = None
    ply_rel = ""
    if ply_src:
        ply_dst = models / f"{job_id}.ply"
        shutil.copyfile(ply_src, ply_dst)
        ply_rel = f"models/{ply_dst.name}"

    # 传 COS：模型天天空增加，放对象存储后前端直接按 URL 取，
    # 不再消耗那台轻量服务器 2 Mbps 的出网带宽
    glb_ref, ply_ref, uploaded = f"models/{glb_dst.name}", ply_rel, {}
    if args.upload:
        targets = [glb_dst] + ([ply_dst] if ply_dst else [])
        try:
            uploaded = cos.upload(targets)
        except cos.CosError as exc:
            raise SystemExit(f"上传 COS 失败：{exc}")
        glb_ref = uploaded.get(glb_dst.name, glb_ref)
        if ply_dst:
            ply_ref = uploaded.get(ply_dst.name, ply_ref)

    # 同一个 id 重复发布会换内容，但文件名不变：COS 与浏览器都会按 7 天长缓存拿旧模型。
    # URL 带上内容指纹后，内容变则 URL 变，缓存自然失效。
    def versioned(ref, path):
        if not ref or not path or not Path(path).is_file():
            return ref
        digest = hashlib.sha1(Path(path).read_bytes()).hexdigest()[:10]
        return f"{ref}{'&' if '?' in ref else '?'}v={digest}"

    glb_ref = versioned(glb_ref, glb_dst)
    ply_ref = versioned(ply_ref, ply_dst)

    if not args.upload:
        # 公网页面优先读 COS 上的 catalog.json，相对路径在远端站点是 404。
        # 不阻断，但要把话说清楚，免得发完在云上看不见还得回头查。
        print(f"[publish] 未带 --upload：{job_id} 只写进本地 {out}，"
              f"公网图谱不会出现这只（远端清单未更新）", file=sys.stderr)

    catalog = load_catalog(out)
    items = catalog["items"]
    previous = next((it for it in items if it.get("id") == job_id), None)
    pos = previous.get("pos") if previous else spread(len(items))

    body = report.get("body_length_model_units")
    span = report.get("leg_span_model_units")
    points = report.get("points")
    item = {
        "id": job_id,
        "name": args.name or (previous or {}).get("name") or "未命名",
        "owner": args.owner or (previous or {}).get("owner") or "未署名",
        "species": args.species or report.get("species") or (previous or {}).get("species") or "待鉴定",
        "latin": args.latin or report.get("latin") or (previous or {}).get("latin") or "—",
        "date": args.date or (previous or {}).get("date") or "",
        "glb": glb_ref,
        # 静态兜底的产物没有点云：不能再沿用上一次的 ply，否则会指向已删除的文件
        "ply": ply_ref or ("" if report.get("static_fallback") else (previous or {}).get("ply", "")),
        "span": f"{span:.2f} u" if isinstance(span, (int, float)) else "—",
        "len": f"{body:.2f} u" if isinstance(body, (int, float)) else "—",
        "mass": "未称量",
        "points": f"{points:,}" if isinstance(points, int) else "—",
        "joints": report.get("joints", 0),
        "animation": report.get("animation") or (previous or {}).get("animation"),
        "pos": pos,
    }
    if not item["date"]:
        import datetime
        item["date"] = datetime.date.today().isoformat()

    items = [it for it in items if it.get("id") != job_id]
    items.insert(0, item)
    catalog["items"] = items
    catalog["version"] = CATALOG_VERSION
    import datetime
    catalog["updated"] = datetime.datetime.now().replace(microsecond=0).isoformat()

    catalog_path = save_catalog(out, catalog)

    # 清单也传 COS：公网页优先读云上的 catalog.json，发布即生效，
    # 不用每次都 ssh 服务器推静态包。本地 dist 仍然同步写一份兜底。
    remote_catalog = ""
    if args.upload:
        try:
            remote_catalog = cos.upload([catalog_path], prefix="",
                                        cache_control="public, max-age=60").get(catalog_path.name, "")
        except cos.CosError as exc:
            raise SystemExit(f"上传 COS 失败：{exc}")

    result = {
        "item": item,
        "catalog": str(catalog_path.relative_to(ROOT)) if catalog_path.is_relative_to(ROOT) else str(catalog_path),
        "glb": glb_ref,
        "uploaded": bool(uploaded),
        "remote_catalog": remote_catalog,
        "total": len(items),
        **info,
        **breakdown(glb_dst),
    }
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
