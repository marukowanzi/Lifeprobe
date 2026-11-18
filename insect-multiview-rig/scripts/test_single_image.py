#!/usr/bin/env python3
"""三图视觉审批、唯一选图与单图生成的离线回归；不联网、不调用真实分割。"""
import base64
import contextlib
import copy
import io
import json
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch
import zlib

import generate_model as generator
import prepare_images as preparation


def png_bytes(width=240, height=160, *, rgba=True, transparent=True, alpha=255):
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    header = struct.pack(">IIBBBBB", width, height, 8, 6 if rgba else 2, 0, 0, 0)
    if rgba:
        foreground = b"\x20\x60\x90" + bytes([alpha])
        background = b"\x00\x00\x00\x00"
        row = background + foreground * (width - 2) + background if transparent else foreground * width
        border = background * width if transparent else row
        pixels = b"\x00" + border + (b"\x00" + row) * (height - 2) + b"\x00" + border
    else:
        pixels = (b"\x00" + b"\xff\xff\xff" * width) * height
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(pixels)) + chunk(b"IEND", b"")


class SingleImageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="single-image-test-", dir=Path(__file__).resolve().parent.parent)
        self.root = Path(self.temp.name)
        self.addCleanup(self.temp.cleanup)
        self.data = {"candidates": [], "selected_axis": "Z", "selection_note": "Z 轮廓最完整、细节清晰"}
        for axis in "XYZ":
            path = self.root / f"{axis}.png"
            path.write_bytes(png_bytes())
            self.data["candidates"].append({"axis": axis, "path": str(path),
                                            "assessment": {"valid": axis == "Z", "review_note": f"{axis} 视觉复核"}})
        self.source = self.root / "Z.png"
        self.transparent = self.root / "cutout.png"
        self.transparent.write_bytes(png_bytes())
        self.prepared = {**copy.deepcopy(self.data), "views": [], "requires_review": False,
                         "primary": {"axis": "Z", "view": "unknown", "source": str(self.source),
                                     "path": str(self.transparent), "quality": {"approved": True, "review_note": "已逐一核对细肢"}}}
        self.manifest = self.root / "prepared.json"
        self.script = self.root / "official.py"
        self.script.write_text("", encoding="utf-8")
        self.work = self.root / "generation"
        self.module_path = patch.object(generator, "__file__", str(self.root / "installed-skill" / "scripts" / "generate_model.py"))
        self.module_path.start()
        self.addCleanup(self.module_path.stop)

    def write_manifest(self, data=None):
        self.manifest.write_text(json.dumps(self.prepared if data is None else data), encoding="utf-8")

    def invoke(self, extra=(), token=True):
        self.write_manifest()
        args = ["--manifest", str(self.manifest), "--work-dir", str(self.work),
                "--generator-script", str(self.script), *extra]
        if token:
            args += ["--token", "ck_t_test_only"]
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = generator.main(args)
        return code, json.loads(output.getvalue())

    def test_select_only_one_when_several_valid(self):
        for entry in self.data["candidates"]:
            entry["assessment"]["valid"] = True
        selected = preparation.validate_manifest(self.data)
        self.assertEqual(len(selected), 1)
        self.assertEqual(selected[0]["axis"], "Z")
        self.assertEqual(selected[0]["view"], "unknown")

    def test_missing_or_duplicate_axis_and_source_rejected(self):
        malformed = []
        data = copy.deepcopy(self.data)
        data["candidates"] = []          # 空清单才非法；1–3 张都允许
        malformed.append(data)
        data = copy.deepcopy(self.data)
        data["candidates"][1]["axis"] = "X"
        malformed.append(data)
        data = copy.deepcopy(self.data)
        data["candidates"][1]["path"] = data["candidates"][0]["path"]
        malformed.append(data)
        for data in malformed:
            with self.subTest(data=data), self.assertRaises(ValueError):
                preparation.validate_manifest(data)

    def test_incomplete_selected_review_rejected(self):
        for value in (None, "true"):
            data = copy.deepcopy(self.data)
            data["candidates"][2]["assessment"]["valid"] = value
            with self.subTest(value=value), self.assertRaises(ValueError):
                preparation.validate_manifest(data)

    def test_unreviewed_candidates_and_optional_notes_allowed(self):
        self.data.pop("selection_note")
        self.data["candidates"][0].pop("assessment")
        self.data["candidates"][1]["assessment"] = {"valid": None}
        self.data["candidates"][2]["assessment"] = {"valid": True}
        selected = preparation.validate_manifest(self.data)
        self.assertEqual(len(selected), 1)
        self.assertEqual(selected[0]["axis"], "Z")

    def test_submit_without_reviewing_other_candidates(self):
        self.prepared.pop("selection_note")
        for entry in self.prepared["candidates"]:
            entry["assessment"] = {"valid": True} if entry["axis"] == "Z" else None
        pending = ({"status": "PROCESSING", "job_id": "first_usable"}, 0)
        with patch.object(generator, "call_official", return_value=pending) as call:
            code, result = self.invoke()
        self.assertEqual(code, generator.PENDING_EXIT)
        self.assertEqual(result["job_id"], "first_usable")
        call.assert_called_once()

    def test_invalid_selected_or_all_invalid_rejected(self):
        self.data["selected_axis"] = "X"
        with self.assertRaisesRegex(ValueError, "不得选择无效"):
            preparation.validate_manifest(self.data)
        self.data["candidates"][2]["assessment"]["valid"] = False
        with self.assertRaisesRegex(ValueError, "提供的照片均无效"):
            preparation.validate_manifest(self.data)

    def test_axis_not_anatomical_view(self):
        self.data["candidates"][2]["view"] = "Z"
        with self.assertRaises(ValueError):
            preparation.validate_manifest(self.data)
        self.data["candidates"][2]["view"] = "left"
        self.assertEqual(preparation.validate_manifest(self.data)[0]["view"], "left")

    def test_prepare_cuts_only_selected_image(self):
        self.write_manifest(self.data)
        for axis in "XY":
            (self.root / f"{axis}.png").write_bytes(b"unusable image")

        class Square:
            def save(self, path, **kwargs):
                path.write_bytes(png_bytes())

            def getchannel(self, name):
                return None

        module = preparation
        stats = {"method": "mock", "source_sha256": "test"}
        with patch.object(module, "cutout", return_value=(object(), stats)) as cut, \
                patch.object(module, "fit_payload", return_value=([Square()], [png_bytes()], {"base64_bytes": 1000})), \
                patch.object(module, "alpha_stats", return_value={}), \
                patch.object(module, "contact_sheet"), contextlib.redirect_stdout(io.StringIO()):
            result = module.prepare(self.manifest, self.root / "prepared")
        cut.assert_called_once()
        self.assertEqual(cut.call_args.args[0]["axis"], "Z")
        self.assertEqual(result["primary"]["source"], str(self.source))
        self.assertEqual(result["views"], [])
        self.assertEqual(len(result["candidates"]), 3)
        self.assertFalse(result["primary"]["quality"]["approved"])
        self.assertEqual(len(list((self.root / "prepared").glob("*_cutout.png"))), 1)
        self.assertEqual(len(list((self.root / "prepared").glob("*_white.png"))), 0)
        self.assertEqual(Path(result["primary"]["path"]).read_bytes(), png_bytes())

    def test_invalid_transparency_rejected_before_submission(self):
        from PIL import Image
        jpeg = io.BytesIO()
        Image.new("RGB", (240, 160), "white").save(jpeg, format="JPEG")
        cases = {
            "RGB 白底": png_bytes(rgba=False),
            "全不透明 RGBA": png_bytes(transparent=False),
            "全透明空图": png_bytes(alpha=0),
            "整体半透明": png_bytes(transparent=False, alpha=128),
            "JPEG": jpeg.getvalue(),
            "损坏 PNG": png_bytes()[:33],
        }
        for label, data in cases.items():
            self.transparent.write_bytes(data)
            with self.subTest(label=label), patch.object(generator, "call_official") as call:
                code, _ = self.invoke()
                self.assertEqual(code, 1)
                code, _ = self.invoke(["--dry-run"], token=False)
                self.assertEqual(code, 1)
                call.assert_not_called()

    def test_generative_edit_result_as_single_input(self):
        edited = self.root / "ai_edited.png"
        edited.write_bytes(png_bytes(256, 256, alpha=128))
        self.prepared["primary"].update({"path": str(edited),
                                         "quality": {"method": "generative_image_edit", "approved": True,
                                                     "review_note": "虫体主要形态可用，背景干净"}})
        self.write_manifest()
        images, summary = generator.prepare_manifest(self.manifest)
        self.assertEqual(len(images), 1)
        self.assertEqual(images[0][1], edited.read_bytes())
        self.assertEqual(summary["images"][0]["width"], 256)
        with patch.object(generator, "call_official", return_value=({"status": "PROCESSING", "job_id": "edited_job"}, 0)) as call:
            code, _ = self.invoke()
        self.assertEqual(code, generator.PENDING_EXIT)
        arguments = call.call_args.args[1]
        self.assertEqual(base64.b64decode(arguments[arguments.index("--image-base64") + 1]), edited.read_bytes())
        call.assert_called_once()

    def test_single_payload_and_multiple_views_rejected(self):
        self.write_manifest()
        images, summary = generator.prepare_manifest(self.manifest)
        self.assertEqual(len(images), 1)
        self.assertEqual(summary["images"][0]["axis"], "Z")
        self.prepared["views"] = [{"view": "left", "path": str(self.transparent)}]
        self.write_manifest()
        with self.assertRaisesRegex(ValueError, "禁止提供额外 views"):
            generator.prepare_manifest(self.manifest)

    def test_wrong_source_or_raw_input_rejected(self):
        for change in ({"axis": "X"}, {"source": str(self.root / "X.png")}, {"path": str(self.source)}):
            data = copy.deepcopy(self.prepared)
            data["primary"].update(change)
            self.write_manifest(data)
            with self.subTest(change=change), self.assertRaises(ValueError):
                generator.prepare_manifest(self.manifest)

    def test_dry_run_has_no_multi_view(self):
        with patch.object(generator, "call_official") as call:
            code, result = self.invoke(["--dry-run"], token=False)
        self.assertEqual(code, 0)
        self.assertNotIn("--multi-view", result["official_args"])
        self.assertEqual(result["official_args"].count("--image-base64"), 1)
        self.assertEqual(len(result["images"]), 1)
        call.assert_not_called()

    def test_submit_one_image_and_resume_only_original_job(self):
        pending = ({"status": "PROCESSING", "job_id": "original_job"}, 0)
        with patch.object(generator, "call_official", return_value=pending) as call:
            code, result = self.invoke()
            arguments = call.call_args.args[1]
            self.assertEqual(code, generator.PENDING_EXIT)
            self.assertEqual(result["job_id"], "original_job")
            self.assertNotIn("--multi-view", arguments)
            self.assertEqual(arguments.count("--image-base64"), 1)
            self.assertEqual(base64.b64decode(arguments[arguments.index("--image-base64") + 1]), self.transparent.read_bytes())
            call.assert_called_once()
        with patch.object(generator, "call_official", return_value=pending) as call:
            code, _ = self.invoke(["--resume-job", "original_job"])
            self.assertEqual(code, generator.PENDING_EXIT)
            self.assertEqual(call.call_args.args[1], ["status", "original_job", "--type", "3d", "--token", "ck_t_test_only"])
            call.assert_called_once()
        self.assertNotIn("ck_t_test_only", (self.work / "job_state.json").read_text())
        self.assertNotIn("ck_t_test_only", (self.work / "result.json").read_text())

    def test_prevent_duplicate_submission(self):
        self.work.mkdir()
        (self.work / "job_state.json").write_text(json.dumps({"job_id": "original_job"}), encoding="utf-8")
        with patch.object(generator, "call_official") as call:
            code, _ = self.invoke()
        self.assertEqual(code, 1)
        call.assert_not_called()

    def test_cutout_review_and_token_required(self):
        for approved, review_note, requires_review, token in ((False, "已检查", False, True),
                                                            (True, "", False, True),
                                                            (True, "已检查", True, True),
                                                            (True, "已检查", False, False)):
            self.prepared["primary"]["quality"] = {"approved": approved, "review_note": review_note}
            self.prepared["requires_review"] = requires_review
            with self.subTest(approved=approved, review_note=review_note, requires_review=requires_review, token=token), \
                    patch.object(generator, "call_official") as call:
                code, _ = self.invoke(token=token)
                self.assertEqual(code, 1)
                call.assert_not_called()

    def test_done_download_and_glb_header_validation(self):
        result = {"status": "DONE", "job_id": "original_job",
                  "raw_result": {"ResultFile3Ds": [{"Type": "GLB", "Url": "https://example.test/model.glb"}]}}

        def download(url, target, overwrite):
            payload = b"{}  "
            target.write_bytes(struct.pack("<4sII", b"glTF", 2, 24) + struct.pack("<I4s", 4, b"JSON") + payload)
            generator.validate_glb(target)

        with patch.object(generator, "call_official", return_value=(result, 0)), \
                patch.object(generator, "download_glb", side_effect=download) as fetch:
            code, output = self.invoke()
        self.assertEqual(code, 0)
        self.assertTrue(Path(output["glb"]).is_file())
        fetch.assert_called_once()
        bad = self.root / "bad.glb"
        bad.write_bytes(b"<html>not a model</html>")
        with self.assertRaises(ValueError):
            generator.validate_glb(bad)


if __name__ == "__main__":
    unittest.main(verbosity=2)
