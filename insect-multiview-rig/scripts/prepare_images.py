#!/usr/bin/env python3
"""校验首张可用图的确认与来源，抠图并生成单图透明底 PNG 输入。"""
import argparse
import hashlib
import io
import json
import math
from pathlib import Path
import sys
import tempfile
import unittest

VIEWS = {"front", "top", "left", "right", "back", "bottom", "left_front", "right_front"}
RAW_LIMIT, BASE64_LIMIT = 5_800_000, 7_800_000


def absolute_path(value, label):
    if not isinstance(value, str) or not Path(value).is_absolute():
        raise ValueError(f"{label} must be an absolute path")
    return Path(value).resolve()


def validate_manifest(data):
    if not isinstance(data, dict):
        raise ValueError("manifest must be an object")
    if data.get("views", []) != []:
        raise ValueError("This skill generates from a single image; extra views are not allowed")
    candidates = data.get("candidates")
    # 单图生成只需要一张主图：允许只上传实际拍到的机位（1–3 张），
    # 但同一张照片不得冒充当多个相机。
    if not isinstance(candidates, list) or not 1 <= len(candidates) <= 3:
        raise ValueError("candidates must contain 1–3 upstream photos (only the axes actually captured, X/Y/Z)")
    seen, paths, entries = set(), set(), {}
    for entry in candidates:
        if not isinstance(entry, dict):
            raise ValueError("each candidate image entry must be an object")
        axis = entry.get("axis")
        if not isinstance(axis, str) or axis not in {"X", "Y", "Z"} or axis in seen:
            raise ValueError(f"camera axis must be a unique X/Y/Z: {axis!r}")
        seen.add(axis)
        source = absolute_path(entry.get("path"), "path")
        identity = (source.stat().st_dev, source.stat().st_ino) if source.is_file() else None
        if source in paths or (identity is not None and identity in paths):
            raise ValueError("the same source image must not masquerade as multiple camera frames")
        paths.add(source)
        if identity is not None:
            paths.add(identity)
        entries[axis] = entry
    if all(isinstance(candidate.get("assessment"), dict) and
           candidate["assessment"].get("valid") is False for candidate in candidates):
        raise ValueError("all supplied photos are invalid; stop cutout and generation and ask upstream to recapture")
    selected = data.get("selected_axis")
    if not isinstance(selected, str) or selected not in entries:
        raise ValueError("selected_axis must name exactly one selected X/Y/Z camera")
    entry = entries[selected]
    assessment = entry.get("assessment")
    if not isinstance(assessment, dict) or type(assessment.get("valid")) is not bool:
        raise ValueError(f"{selected}: set assessment.valid=true once the selected frame is confirmed usable")
    if not assessment["valid"]:
        raise ValueError("invalid photos must not be selected for generation")
    view = entry.get("view", "unknown")
    if not isinstance(view, str) or view not in VIEWS | {"unknown"}:
        raise ValueError("view must be an actual anatomical view or unknown; X/Y/Z are not anatomical views")
    if "mask" in entry:
        absolute_path(entry["mask"], "mask")
    if "rotate_degrees" in entry and type(entry["rotate_degrees"]) is not int:
        raise ValueError("rotate_degrees must be an explicit integer")
    return [{**entry, "view": view}]


def alpha_stats(alpha):
    histogram = alpha.histogram()
    count = alpha.width * alpha.height
    bbox = alpha.getbbox()
    if bbox is None:
        raise ValueError("cutout mask is empty; refusing to build the generation input")
    if histogram[255] == count:
        raise ValueError("cutout mask is fully opaque; the original must not be used as the cutout")
    fraction = 1 - histogram[0] / count
    touches = bbox[0] == 0 or bbox[1] == 0 or bbox[2] == alpha.width or bbox[3] == alpha.height
    warnings = []
    if fraction < 0.005 or fraction > 0.95:
        warnings.append("foreground ratio abnormal; check by hand that the insect, antennae and legs are intact")
    if touches:
        warnings.append("foreground bounding box touches the image edge; the source may have clipped antennae or legs")
    return {"size": list(alpha.size), "bbox": list(bbox), "foreground_fraction": fraction,
            "opaque_fraction": histogram[255] / count,
            "soft_alpha_fraction": sum(histogram[1:255]) / count,
            "bbox_touches_edge": touches, "warnings": warnings, "requires_review": True}


class BackgroundRemover:
    def __init__(self, model):
        self.model, self.session = model, None

    def mask(self, rgb):
        try:
            from rembg import new_session, remove
            if self.session is None:
                print(f"Initialising the official rembg CPU model {self.model}; the ONNX file may download on first use, please wait.", file=sys.stderr)
                self.session = new_session(self.model, providers=["CPUExecutionProvider"])
            result = remove(rgb, session=self.session, only_mask=True,
                            post_process_mask=False, alpha_matting=False)
            if isinstance(result, bytes):
                from PIL import Image
                with Image.open(io.BytesIO(result)) as image:
                    result = image.copy()
            if result.mode != "L" or result.size != rgb.size:
                raise ValueError("the mask returned by rembg must be a same-size L grayscale image")
            return result
        except Exception as exc:
            raise RuntimeError(f"Real cutout failed, no result produced: {exc}. Check dependencies, network and model cache.") from exc


def cutout(entry, remover):
    from PIL import Image, ImageOps
    path = absolute_path(entry["path"], "path")
    raw = path.read_bytes()
    with Image.open(io.BytesIO(raw)) as original:
        image = ImageOps.exif_transpose(original).convert("RGBA")
    rgb, alpha = image.convert("RGB"), image.getchannel("A")
    method, mask_hash = "source_alpha", None
    if alpha.getextrema()[0] == 255:
        if "mask" in entry:
            mask_raw = absolute_path(entry["mask"], "mask").read_bytes()
            with Image.open(io.BytesIO(mask_raw)) as supplied:
                if supplied.mode != "L" or supplied.size != image.size:
                    raise ValueError(f"{entry['view']}: mask must be a same-size L grayscale image after EXIF correction, expected {image.size}")
                alpha = supplied.copy()
            method, mask_hash = "user_mask", hashlib.sha256(mask_raw).hexdigest()
        else:
            method, alpha = "rembg", None
    if alpha is not None:
        alpha_stats(alpha)  # 先拒绝无效原 mask，旋转新增的透明边不能伪装成真实抠图。
    degrees = entry.get("rotate_degrees", 0)
    if degrees % 360:
        rgb = rgb.rotate(degrees, expand=True, resample=Image.Resampling.BICUBIC)
        if alpha is not None:
            alpha = alpha.rotate(degrees, expand=True, resample=Image.Resampling.BICUBIC, fillcolor=0)
    if alpha is None:
        alpha = remover.mask(rgb)
    stats = alpha_stats(alpha)
    stats.update({"source_sha256": hashlib.sha256(raw).hexdigest(), "method": method,
                  "rotate_degrees": degrees, "mask_sha256": mask_hash})
    rgba = rgb.convert("RGBA")
    rgba.putalpha(alpha)
    for warning in stats["warnings"]:
        print(f"[{entry['view']}] note: {warning}", file=sys.stderr)
    print(f"[{entry['view']}] real alpha obtained ({method}); the comparison sheet still needs manual review.", file=sys.stderr)
    return rgba, stats


def square_cutout(rgba, size):
    from PIL import Image
    cropped = rgba.crop(rgba.getchannel("A").getbbox())
    available = math.floor(size * 0.84)  # 四边各预留约 8%，保留全部非零 alpha。
    scale = available / max(cropped.size)
    dimensions = tuple(max(1, round(d * scale)) for d in cropped.size)
    resized = cropped.resize(dimensions, Image.Resampling.LANCZOS)
    square = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    square.paste(resized, ((size - resized.width) // 2, (size - resized.height) // 2))
    return square


def transparent_png(rgba):
    output = io.BytesIO()
    rgba.save(output, format="PNG", optimize=True)
    return output.getvalue()


def fit_payload(images, initial_size):
    size = initial_size
    while True:
        squares = [square_cutout(image, size) for image in images]
        buffers = [transparent_png(image) for image in squares]
        raw = sum(map(len, buffers))
        encoded = sum(4 * ((len(blob) + 2) // 3) for blob in buffers)
        if raw < RAW_LIMIT and encoded < BASE64_LIMIT:
            return squares, buffers, {"resolution": size, "raw_bytes": raw, "base64_bytes": encoded,
                                       "raw_limit": RAW_LIMIT, "base64_limit": BASE64_LIMIT}
        if size == 512:
            raise ValueError("512 resolution still exceeds the image transfer budget; check for leftover background in the selected cutout")
        size = max(512, size - 128)
        print(f"Total image bytes over budget; downscaling to {size}×{size}; no massive base64 output.", file=sys.stderr)


def contact_sheet(images, entries, path):
    from PIL import Image, ImageDraw
    cell, label_height = 320, 28
    sheet = Image.new("RGB", (cell * 3, (cell + label_height) * len(images)), "white")
    for row, (rgba, entry) in enumerate(zip(images, entries)):
        preview = rgba.resize((cell, cell), Image.Resampling.LANCZOS)
        for column, name in enumerate(("white", "dark", "checker")):
            background = Image.new("RGBA", (cell, cell), "white" if column != 1 else "#151515")
            if column == 2:
                draw = ImageDraw.Draw(background)
                for y in range(0, cell, 20):
                    for x in range(0, cell, 20):
                        if (x // 20 + y // 20) % 2:
                            draw.rectangle((x, y, x + 19, y + 19), fill="black")
            x, y = column * cell, row * (cell + label_height)
            ImageDraw.Draw(sheet).text((x + 8, y + 6), f"{entry['view']} / {name}", fill="black")
            sheet.paste(Image.alpha_composite(background, preview).convert("RGB"), (x, y + label_height))
    sheet.save(path, quality=93)


def prepare(manifest, output, model="isnet-general-use", size=1024):
    manifest, output = absolute_path(str(manifest), "manifest"), absolute_path(str(output), "out")
    data = json.loads(manifest.read_text(encoding="utf-8"))
    entries = validate_manifest(data)
    if not output.parent.is_dir():
        raise ValueError("the parent of the output directory must already exist")
    names = {"prepared_manifest.json", "contact_sheet.jpg", "alpha_stats.json"}
    for entry in entries:
        names.update(f"{entry['view']}_{suffix}" for suffix in ("cutout.png", "alpha_stats.json"))
    protected = {manifest, *(absolute_path(e["path"], "path") for e in data["candidates"]),
                 *(absolute_path(e["mask"], "mask") for e in data["candidates"] if "mask" in e)}
    if any((output / name).resolve() in protected for name in names):
        raise ValueError("output files would overwrite the source image, mask or original manifest; refused")
    if any((output / name).exists() for name in names):
        raise FileExistsError("this directory already holds prepared artifacts; choose a new output directory, overwriting is forbidden")
    if size not in (1024, 1280):
        raise ValueError("initial normalised resolution must be 1024 or 1280")
    remover = BackgroundRemover(model)
    extracted = [cutout(entry, remover) for entry in entries]
    squares, buffers, budget = fit_payload([item[0] for item in extracted], size)
    output.mkdir(exist_ok=True)
    prepared, all_stats = [], {}
    for entry, (_, stats), rgba, blob in zip(entries, extracted, squares, buffers):
        transparent = output / f"{entry['view']}_cutout.png"
        transparent.write_bytes(blob)
        stats["output_alpha"] = alpha_stats(rgba.getchannel("A"))
        stats["output_padding_fraction"] = 0.08
        stat_path = output / f"{entry['view']}_alpha_stats.json"
        stat_path.write_text(json.dumps(stats, ensure_ascii=False, indent=2), encoding="utf-8")
        all_stats[entry["view"]] = stats
        prepared.append({**entry, "path": str(transparent), "cutout": str(transparent),
                         "source": str(absolute_path(entry["path"], "path")),
                         "quality": {**stats, "alpha_stats": str(stat_path), "approved": False}})
    sheet = output / "contact_sheet.jpg"
    contact_sheet(squares, entries, sheet)
    (output / "alpha_stats.json").write_text(json.dumps(all_stats, ensure_ascii=False, indent=2), encoding="utf-8")
    result = {**data, "primary": prepared[0], "views": [], "payload": budget,
              "contact_sheet": str(sheet), "requires_review": True}
    result_path = output / "prepared_manifest.json"
    result_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Prepared output: {result_path}; inspect {sheet} by hand before 3D generation.")
    return result


def self_test():
    from PIL import Image, ImageDraw

    class Tests(unittest.TestCase):
        def setUp(self):
            self.temp = tempfile.TemporaryDirectory(prefix="insect-preprocess-test-")
            self.root = Path(self.temp.name)
            self.addCleanup(self.temp.cleanup)
            self.rgb = Image.new("RGB", (240, 160), (29, 101, 203))
            self.rgb.save(self.root / "rgb.png")
            self.mask = Image.new("L", self.rgb.size)
            draw = ImageDraw.Draw(self.mask)
            draw.ellipse((60, 40, 180, 130), fill=255)
            draw.line((70, 50, 12, 12), fill=255, width=1)
            self.mask.save(self.root / "mask.png")
            self.entry = {"path": str(self.root / "rgb.png"), "view": "front", "mask": str(self.root / "mask.png")}

        def test_explicit_mask_and_payload(self):
            rgba, stats = cutout(self.entry, None)
            self.assertEqual(rgba.convert("RGB").tobytes(), self.rgb.tobytes())
            self.assertEqual(rgba.getchannel("A").getpixel((12, 12)), 255)
            self.assertEqual(stats["method"], "user_mask")
            manifest = self.root / "manifest.json"
            candidates = [{**self.entry, "axis": "X", "assessment": {"valid": True, "review_note": "clear subject"}},
                          {"axis": "Y", "path": str(self.root / "y.jpg"),
                           "assessment": {"valid": False, "review_note": "chamber wall occlusion"}},
                          {"axis": "Z", "path": str(self.root / "z.jpg"),
                           "assessment": {"valid": False, "review_note": "no usable subject found"}}]
            manifest.write_text(json.dumps({"candidates": candidates, "selected_axis": "X",
                                            "selection_note": "only X is usable for generation"}), encoding="utf-8")
            result = prepare(manifest, self.root / "out")
            self.assertLess(result["payload"]["base64_bytes"], BASE64_LIMIT)
            path = Path(result["primary"]["path"])
            with Image.open(path) as transparent:
                self.assertEqual(transparent.size, (1024, 1024))
                self.assertEqual(transparent.mode, "RGBA")
                self.assertEqual(transparent.getpixel((0, 0))[3], 0)
                self.assertEqual(transparent.getpixel((512, 512)), (29, 101, 203, 255))
                expected = square_cutout(rgba, 1024)
                self.assertEqual(transparent.tobytes(), expected.tobytes())
            self.assertEqual(result["payload"]["raw_bytes"], path.stat().st_size)
            self.assertEqual(result["payload"]["base64_bytes"], 4 * ((path.stat().st_size + 2) // 3))
            self.assertEqual(result["primary"]["path"], result["primary"]["cutout"])
            self.assertFalse(list(path.parent.glob("*_white.png")))
            self.assertTrue(Path(result["contact_sheet"]).is_file())

        def test_transparent_alpha_precedes_mask(self):
            rgba = self.rgb.convert("RGBA")
            rgba.putalpha(self.mask)
            rgba.save(self.root / "transparent.png")
            entry = {**self.entry, "path": str(self.root / "transparent.png"), "mask": str(self.root / "missing.png")}
            image, stats = cutout(entry, None)
            self.assertEqual(stats["method"], "source_alpha")
            self.assertEqual(image.tobytes(), rgba.tobytes())

        def test_invalid_inputs_and_rotation(self):
            for mask in (Image.new("L", (240, 160), 0), Image.new("L", (240, 160), 255)):
                with self.assertRaises(ValueError):
                    alpha_stats(mask)
            Image.new("L", (5, 5)).save(self.root / "wrong.png")
            with self.assertRaises(ValueError):
                cutout({**self.entry, "mask": str(self.root / "wrong.png")}, None)
            with self.assertRaises(ValueError):
                validate_manifest({"primary": self.entry, "views": [self.entry]})
            with self.assertRaises(ValueError):
                validate_manifest({"primary": {**self.entry, "view": "guess"}})
            image, _ = cutout({**self.entry, "rotate_degrees": 90}, None)
            self.assertEqual(image.size, (160, 240))
            Image.new("L", self.rgb.size, 255).save(self.root / "opaque.png")
            with self.assertRaises(ValueError):
                cutout({**self.entry, "mask": str(self.root / "opaque.png"), "rotate_degrees": 45}, None)

        def test_exif_and_payload_reduction(self):
            from unittest.mock import patch
            exif = Image.Exif()
            exif[274] = 6
            self.rgb.save(self.root / "oriented.jpg", exif=exif)
            self.mask.transpose(Image.Transpose.ROTATE_270).save(self.root / "oriented_mask.png")
            image, _ = cutout({**self.entry, "path": str(self.root / "oriented.jpg"),
                              "mask": str(self.root / "oriented_mask.png")}, None)
            self.assertEqual(image.size, (160, 240))
            def fake_png(rgba):
                return b"x" * rgba.width
            with patch.object(sys.modules[__name__], "transparent_png", fake_png), patch.object(sys.modules[__name__], "RAW_LIMIT", 900):
                _, _, budget = fit_payload([image], 1024)
            self.assertEqual(budget["resolution"], 896)

        def test_cpu_model_reuse_without_network(self):
            import types
            from unittest.mock import Mock, patch
            fake = types.ModuleType("rembg")
            fake.new_session = Mock(return_value=object())
            fake.remove = Mock(return_value=self.mask)
            remover = BackgroundRemover("isnet-general-use")
            with patch.dict(sys.modules, rembg=fake):
                remover.mask(self.rgb)
                remover.mask(self.rgb)
            fake.new_session.assert_called_once_with("isnet-general-use", providers=["CPUExecutionProvider"])
            self.assertEqual(fake.remove.call_count, 2)
            self.assertEqual(fake.remove.call_args.kwargs, {"session": remover.session,
                             "only_mask": True, "post_process_mask": False, "alpha_matting": False})

    print("self-test uses a tempfile directory; no network, no changes to user originals.")
    return unittest.TextTestRunner(verbosity=2).run(unittest.defaultTestLoader.loadTestsFromTestCase(Tests)).wasSuccessful()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest")
    parser.add_argument("--out")
    parser.add_argument("--model", default="isnet-general-use")
    parser.add_argument("--size", type=int, choices=(1024, 1280), default=1024)
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args()
    try:
        if not (3, 11) <= sys.version_info[:2] < (3, 14):
            raise RuntimeError("use Python 3.11–3.13; the system Python is never modified or auto-downloaded")
        if args.self_test:
            return 0 if self_test() else 1
        if not args.manifest or not args.out:
            parser.error("--manifest absolute.json and --out absoluteDir must both be given")
        prepare(args.manifest, args.out, args.model, args.size)
        return 0
    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
