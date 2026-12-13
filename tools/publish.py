#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把一次生成的产物发布进公网图谱（产出纯静态目录，服务器只需要 nginx）。

    .venv/bin/python tools/publish.py --latest
    .venv/bin/python tools/publish.py --work work/20261114-213500-ab12cd \
        --name 薄荷 --owner 阿岚 --species 琥珀天蚕蛾

做的事
----
  1. 从 work/<job>/deliver/ 取 GLB；
  2. GLB 按公网口径瘦身（贴图降分辨率 + 转 JPEG，骨骼与几何不动）；
  3. 写进 dist/gallery/models/<id>.glb；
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
from PIL import Image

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
            raise SystemExit(f"Job directory not found: {path}")
        return path

    candidates = []
    for child in WORK.iterdir() if WORK.is_dir() else []:
        if not child.is_dir():
            continue
        deliver = child / "deliver"
        if (deliver / "specimen_rigged.glb").is_file():
            candidates.append((child.stat().st_mtime, child))
    if not candidates:
        raise SystemExit("No delivered job in work/; pass --work, or run a generation first")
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
    # 瘦身版优先：--prune 之后 work/ 里只留这份（原始 45MB 已清掉），
    # 重新发布（改名、改参数）仍然能取值，不必重新生成。
    for name in ("specimen_rigged.glb", "specimen_rigged.slim.glb"):
        candidate = deliver / name
        if candidate.is_file():
            return candidate
    alt = job / "insect_rigged_candidate.glb"
    if alt.is_file():
        return alt
    raise SystemExit(f"No GLB artifact in {job}")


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
            raise SystemExit("--id accepts only letters, digits and . _ -")
        return cli_id
    name = job.name
    if not SAFE_ID.match(name):
        raise SystemExit(f"Job directory name cannot be used as an id: {name}; pass --id")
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
        print(f"[publish] slimming failed ({type(exc).__name__}: {exc}); using the original file", file=sys.stderr)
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


def cutout_source(job):
    """使用生成所用的透明主图。旧任务仅接受本身有透明背景的输入。"""
    prepared = job / "prepared"
    try:
        primary = Path(json.loads((prepared / "prepared_manifest.json").read_text("utf-8"))["primary"]["path"])
        candidates = [primary, prepared / primary.name]
    except (OSError, ValueError, KeyError, TypeError):
        candidates = []
    candidates += [*sorted(prepared.glob("*cutout.png")), prepared / "edited.png",
                   *sorted((job / "incoming").glob("*.png"))]
    for source in candidates:
        try:
            with Image.open(source) as image:
                lo, hi = image.convert("RGBA").getchannel("A").getextrema()
                if lo == 0 and hi >= 128:
                    return source
        except OSError:
            continue
    return None


def specimen_kind(job, species=""):
    """有翅 / 不飞：先看识别记录的分类，再退回物种名关键词"""
    text = species or ""
    try:
        obs = json.loads((Path(job) / "observation.json").read_text("utf-8"))
        text += " " + json.dumps(obs.get("taxon") or {}, ensure_ascii=False)
        text += " " + json.dumps(obs.get("identification") or {}, ensure_ascii=False)
    except (OSError, ValueError):
        pass
    if re.search(r"鳞翅目|Lepidoptera|蛾|蝶|moth|butterfl", text, re.I):
        return "winged"
    if re.search(r"鞘翅目|Coleoptera|甲虫|beetle|weevil|longhorn", text, re.I):
        return "ground"
    return "ground"


def real_size(job, report):
    """清单里要写给人看的尺寸：厘米。

    模型单位（0.99 u）是渲染用的，没有实物意义。真实尺寸来自识别结果
    work/<job>/observation.json 的 morphology：有翅的用 wingspan_cm（翅展），
    甲虫等没有的用 body_length_cm（体长）；另一项按同一比例换算，不凭空编。
    """
    span_u = report.get("leg_span_model_units")
    body_u = report.get("body_length_model_units")
    morph = {}
    try:
        obs = json.loads((Path(job) / "observation.json").read_text("utf-8"))
        morph = obs.get("morphology") or {}
    except (OSError, ValueError):
        morph = {}

    def ratio(cm_value, unit):
        """识别给的厘米 ÷ 模型单位 = 1 模型单位 ≈ k 厘米；量不出返回 None"""
        if isinstance(cm_value, list) and len(cm_value) == 2 and isinstance(unit, (int, float)) and unit > 0:
            return (float(cm_value[0]) + float(cm_value[1])) / 2 / unit
        if isinstance(cm_value, (int, float)) and cm_value > 0 and isinstance(unit, (int, float)) and unit > 0:
            return float(cm_value) / unit
        return None

    def cm_text(value):
        if isinstance(value, list) and len(value) == 2:
            return f"{value[0]:g}–{value[1]:g} cm"
        if isinstance(value, (int, float)) and value > 0:
            return f"{value:g} cm"
        return ""

    wings = morph.get("wingspan_cm")
    body_cm = morph.get("body_length_cm")
    k_wings = ratio(wings, span_u)
    k_body = ratio(body_cm, body_u)

    if k_wings:
        span_text = cm_text(wings)
        len_text = f"{body_u * k_wings:.1f} cm" if isinstance(body_u, (int, float)) else "—"
        return span_text, len_text
    if k_body:
        # 只有体长（甲虫等）：尺寸直接写体长，足展换算误差大，不硬凑
        body_text = cm_text(body_cm)
        return body_text, body_text
    if cm_text(wings):
        # 有翼展厘米但模型单位缺失：直接写厘米，别丢
        return cm_text(wings), cm_text(body_cm) or "—"

    # 没有识别结果就只报模型单位，不硬凑厘米
    span_text = f"{span_u:.2f} u" if isinstance(span_u, (int, float)) else "—"
    len_text = f"{body_u:.2f} u" if isinstance(body_u, (int, float)) else "—"
    return span_text, len_text


# ---------------------------------------------------------------- 主流程
def write_cutout(src: Path, models: Path, job_id: str, fmt: str) -> Path:
    """把交付里的抠图写成公网版：默认 WebP（带 alpha），失败退回 PNG 拷贝。"""
    if fmt == "webp":
        try:
            with Image.open(src) as im:
                cut = im.convert("RGBA")
                # 图谱端粒子采样固定在 1024² 上跑，再大只是白花带宽
                if max(cut.size) > 1024:
                    cut.thumbnail((1024, 1024), Image.LANCZOS)
                dst = models / f"{job_id}.webp"
                cut.save(dst, "WEBP", quality=82, method=6)
            return dst
        except Exception as exc:  # noqa: BLE001
            print(f"[publish] cutout to WebP failed, falling back to PNG: {exc}", file=sys.stderr)
    dst = models / f"{job_id}.png"
    shutil.copyfile(src, dst)
    return dst


def main():
    cli = argparse.ArgumentParser(description=__doc__,
                                  formatter_class=argparse.RawDescriptionHelpFormatter)
    cli.add_argument("--work", help="job directory, e.g. work/20261114-213500-ab12cd")
    cli.add_argument("--latest", action="store_true", help="use the most recent delivered job (default)")
    cli.add_argument("--out", default=str(DEFAULT_OUT), help="gallery output directory")
    cli.add_argument("--id", help="artifact id (defaults to the job directory name)")
    cli.add_argument("--name", default="", help="specimen name")
    cli.add_argument("--owner", default="", help="collector")
    cli.add_argument("--species", default="", help="species (defaults to the report verdict)")
    cli.add_argument("--latin", default="", help="scientific name")
    cli.add_argument("--date", default="", help="date YYYY-MM-DD (defaults to today)")
    cli.add_argument("--max-side", type=int, default=1024, help="texture longest side, default 1024")
    cli.add_argument("--quality", type=int, default=85, help="JPEG quality, default 85")
    cli.add_argument("--no-slim", action="store_true", help="skip slimming and copy the original file")
    cli.add_argument("--cutout-format", default="webp", choices=["webp", "png"],
                     help="cutout format on disk: webp is about 1/5 the size of png (default); png for older clients")
    cli.add_argument("--bake", action="store_true",
                     help="pre-bake the cutout into canvas2D frames (one full render pass in local Chrome),"
                          "so the atlas does not have to sample particles on the fly")
    cli.add_argument("--prune", action="store_true",
                     help="after publishing, replace the large originals in work/ with the slimmed copies (saves disk; can still be renamed and republished)")
    cli.add_argument("--upload", action="store_true",
                     help="upload to COS and write full URLs into the catalog (needs COS_SECRET_ID/COS_SECRET_KEY/COS_BUCKET)")
    args = cli.parse_args()

    job = pick_job(args.work)
    report = load_report(job)
    glb_src = source_files(job)
    job_id = slug_for(job, args.id)

    out = Path(args.out)
    if not out.is_absolute():
        out = ROOT / out
    models = out / "models"
    models.mkdir(parents=True, exist_ok=True)

    glb_dst = models / f"{job_id}.glb"
    # 源已经是瘦身版时不再压一次：重复 JPEG 编码只会掉质量，不会更小
    already_slim = glb_src.name.endswith(".slim.glb")
    info = slim(glb_src, glb_dst, args.max_side, args.quality,
                not (args.no_slim or already_slim))

    # 抠图：2.5D 粒子的唯一来源（04 扫描 / 07 放生 / 08 花园都用它）
    # 它也是首屏最大的单个资源：1024² PNG 约 0.5 MB，同尺寸 WebP 只 80–100 KB，
    # 公网首屏直接省 4/5，解码还更快。
    cut_dst = None
    cut_rel = ""
    cut_src = cutout_source(job)
    if cut_src:
        cut_dst = write_cutout(cut_src, models, job_id, args.cutout_format)
        cut_rel = f"models/{cut_dst.name}"

    # 传 COS：模型天天空增加，放对象存储后前端直接按 URL 取，
    # 不再消耗那台轻量服务器 2 Mbps 的出网带宽。
    # 抠图也要一起传：08 花园 / 07 详情都直接按 URL 采样它
    glb_ref, cut_ref, uploaded = f"models/{glb_dst.name}", cut_rel, {}
    if args.upload:
        targets = [p for p in (glb_dst, cut_dst) if p]
        try:
            uploaded = cos.upload(targets)
        except cos.CosError as exc:
            raise SystemExit(f"COS upload failed: {exc}")
        glb_ref = uploaded.get(glb_dst.name, glb_ref)
        if cut_dst:
            cut_ref = uploaded.get(cut_dst.name, cut_ref)

    # 同一个 id 重复发布会换内容，但文件名不变：COS 与浏览器都会按 7 天长缓存拿旧模型。
    # URL 带上内容指纹后，内容变则 URL 变，缓存自然失效。
    def versioned(ref, path):
        if not ref or not path or not Path(path).is_file():
            return ref
        digest = hashlib.sha1(Path(path).read_bytes()).hexdigest()[:10]
        return f"{ref}{'&' if '?' in ref else '?'}v={digest}"

    glb_ref = versioned(glb_ref, glb_dst)
    cut_ref = versioned(cut_ref, cut_dst)

    if not args.upload:
        # 公网页面优先读 COS 上的 catalog.json，相对路径在远端站点是 404。
        # 不阻断，但要把话说清楚，免得发完在云上看不见还得回头查。
        print(f"[publish] without --upload: {job_id} is written only to the local {out}, "
              f"and will not appear on the public atlas (remote catalog not updated)", file=sys.stderr)

    catalog = load_catalog(out)
    items = catalog["items"]
    previous = next((it for it in items if it.get("id") == job_id), None)
    pos = previous.get("pos") if previous else spread(len(items))

    span_text, len_text = real_size(job, report)
    species = args.species or report.get("species") or (previous or {}).get("species") or "Unidentified"
    kind = report.get("kind") or (previous or {}).get("kind") or specimen_kind(job, species)
    layout = report.get("display_layout") or (previous or {}).get("display_layout") or {}

    # 预烘焙 canvas2D 帧：图谱端直接 drawImage，省掉浏览器里的粒子采样与像素累加。
    # 复用 js/garden-2d.js 的 buildSprite（无头 Chrome 跑一遍），与现场烘焙同一份结果。
    frames_ref = []
    if args.bake:
        if cut_dst and Path(cut_dst).is_file():
            import bake_frames
            frames_dir = out / "frames" / job_id
            # 本机 Chrome 偶尔被占着（调试、别的任务）会让烘焙一次失败。
            # 缺帧的标本进图谱要现场重烘，首屏会被拖——所以失败自动再试一次。
            for attempt in (1, 2):
                try:
                    produced = bake_frames.bake(cut_dst, kind, layout, 0, frames_dir)
                    frames_ref = [f"frames/{job_id}/{p.name}" for p in produced]
                    print(f"[publish] pre-baked {len(produced)} frames · {frames_dir}", file=sys.stderr)
                    break
                except SystemExit as exc:
                    if attempt == 2:
                        print(f"[publish] pre-bake kept failing; the atlas will bake on the fly: {exc}", file=sys.stderr)
                    else:
                        print(f"[publish] pre-bake failed, retrying once: {exc}", file=sys.stderr)
                except Exception as exc:  # noqa: BLE001
                    if attempt == 2:
                        print(f"[publish] pre-bake kept erroring; the atlas will bake on the fly: {exc}", file=sys.stderr)
                    else:
                        print(f"[publish] pre-bake errored, retrying once: {exc}", file=sys.stderr)
        else:
            print("[publish] no cutout, skipping pre-bake", file=sys.stderr)

    item = {
        "id": job_id,
        "name": args.name or (previous or {}).get("name") or "Untitled",
        "owner": args.owner or (previous or {}).get("owner") or "Anonymous",
        "species": species,
        "latin": args.latin or report.get("latin") or (previous or {}).get("latin") or "—",
        "date": args.date or (previous or {}).get("date") or "",
        "glb": glb_ref,
        "span": span_text,
        "len": len_text,
        "mass": "Not weighed",
        "joints": report.get("joints", 0),
        "animation": report.get("animation") or (previous or {}).get("animation"),
        "record": report.get("record") or (previous or {}).get("record") or {},
        "display_layout": report.get("display_layout") or (previous or {}).get("display_layout") or {},
        "pos": pos,
        # 2.5D 粒子的来源（抠图）与形态分类：有翅扇翅 / 不飞爬行
        "cutout": cut_ref,
        "kind": kind,
        # 预烘焙帧：清单相对路径，图谱端按 catalog base 解析；空数组则现场烘焙。
        # 没带 --bake 时沿用上次的帧（改名重发不该重烤；抠图换了再带 --bake）
        "frames": frames_ref or (previous or {}).get("frames") or [],
        # 头方向（模型本地坐标单位向量）：贴灯箱时把头转到朝上
        "head_axis": report.get("head_axis") or (previous or {}).get("head_axis"),
    }
    if not item["date"]:
        import datetime
        item["date"] = datetime.date.today().isoformat()

    items = [it for it in items if it.get("id") != job_id]
    items.insert(0, item)

    # 帧也传 COS：公网页只读清单 + 图片，模型和帧都走对象存储，不吃服务器带宽
    if args.upload and frames_ref:
        frame_paths = [out / rel for rel in frames_ref]
        try:
            uploaded_frames = cos.upload(frame_paths, prefix=f"frames/{job_id}/")
        except cos.CosError as exc:
            raise SystemExit(f"Frame upload failed: {exc}")
        frames_ref = [uploaded_frames.get(p.name, rel) for p, rel in zip(frame_paths, frames_ref)]
        # 重烤后文件名不变，不加内容指纹会被 COS / CDN 的缓存挡在旧图上
        frames_ref = [versioned(ref, p) for ref, p in zip(frames_ref, frame_paths)]
        item["frames"] = frames_ref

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
            raise SystemExit(f"COS upload failed: {exc}")

    # 本地不必留原始件：45MB 里 99% 是 2048 PNG 贴图，公网用的只有瘦身版。
    # 把瘦身版拷回 deliver/ 再删原始件，之后改名重发仍能取到源，硬盘省一个数量级。
    if args.prune:
        deliver = job / "deliver"
        slim_copy = deliver / "specimen_rigged.slim.glb"
        freed = 0.0
        try:
            if glb_dst.is_file():
                shutil.copyfile(glb_dst, slim_copy)
            for stale in (deliver / "specimen_rigged.glb",
                          deliver / "specimen_rigged.glb.gz",
                          job / "generation" / "generated.glb"):
                if stale.is_file() and stale.name != slim_copy.name:
                    freed += stale.stat().st_size
                    stale.unlink()
        except OSError as exc:
            print(f"[publish] cleanup failed: {exc}", file=sys.stderr)
        if freed:
            print(f"[publish] cleaned originals: freed {freed / 1048576:.1f} MB, kept {slim_copy.name}",
                  file=sys.stderr)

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
