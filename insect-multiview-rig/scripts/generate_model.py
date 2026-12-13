#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""通过运行时指定的官方脚本生成 GLB；退出码 3 表示原任务仍需查询。"""

import argparse
import base64
import contextlib
import io
import json
import os
from pathlib import Path
import re
import runpy
import struct
import sys
import tempfile
from urllib.parse import urlparse

from prepare_images import absolute_path, alpha_stats, validate_manifest

RAW_LIMIT = 5_800_000
BASE64_LIMIT = 7_800_000
PENDING_EXIT = 3


def redact(value, token=""):
    if isinstance(value, dict):
        return {redact(key, token): redact(item, token) for key, item in value.items()}
    if isinstance(value, list):
        return [redact(item, token) for item in value]
    if isinstance(value, str):
        if token:
            value = value.replace(token, "[REDACTED]")
        return re.sub(r"ck_t_[A-Za-z0-9_\-]+", "[REDACTED]", value)
    return value


def atomic_json(path, value, token=""):
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=str(path.parent),
                                         prefix="." + path.name + ".", delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(redact(value, token), stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(str(temporary), str(path))
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink()


def image_dimensions(data):
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        if len(data) < 33 or data[12:16] != b"IHDR" or data[8:12] != b"\x00\x00\x00\r":
            raise ValueError("Invalid PNG IHDR header")
        return "png", struct.unpack(">II", data[16:24])
    if data.startswith(b"\xff\xd8"):
        offset = 2
        sof = {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}
        while offset < len(data):
            if data[offset] != 0xFF:
                break
            while offset < len(data) and data[offset] == 0xFF:
                offset += 1
            if offset >= len(data):
                break
            marker = data[offset]
            offset += 1
            if marker in (0xD9, 0xDA):
                break
            if marker == 0x01 or 0xD0 <= marker <= 0xD8:
                continue
            if offset + 2 > len(data):
                break
            length = struct.unpack(">H", data[offset:offset + 2])[0]
            if length < 2 or offset + length > len(data):
                break
            if marker in sof:
                if length < 8:
                    break
                height, width = struct.unpack(">HH", data[offset + 3:offset + 7])
                return "jpg", (width, height)
            offset += length
        raise ValueError("No valid size header in the JPEG")
    raise ValueError("Only images with a PNG or JPEG header are supported")


def prepare_manifest(path):
    with path.open(encoding="utf-8") as stream:
        manifest = json.load(stream)
    if not isinstance(manifest, dict) or not isinstance(manifest.get("primary"), dict):
        raise ValueError("manifest must contain the cutout primary object")
    selected = validate_manifest(manifest)[0]
    entry = manifest["primary"]
    if entry.get("axis") != selected["axis"] or entry.get("view") != selected["view"]:
        raise ValueError("primary must match the camera axis and actual view of the single selected frame")
    if absolute_path(entry.get("source"), "source") != absolute_path(selected["path"], "path"):
        raise ValueError("primary.source does not match the single selected source frame")
    image_path = absolute_path(entry.get("path"), "primary.path").resolve(strict=True)
    if not image_path.is_file():
        raise ValueError("The primary image path is not a file")
    sources = {absolute_path(candidate["path"], "path") for candidate in manifest["candidates"]}
    if image_path in sources or any(source.is_file() and image_path.samefile(source) for source in sources):
        raise ValueError("Upstream originals must not be used directly as cutout generation input")
    with image_path.open("rb") as stream:
        data = stream.read(RAW_LIMIT + 1)
    image_type, (width, height) = image_dimensions(data)
    if not 128 < width < 5000 or not 128 < height < 5000:
        raise ValueError("Image width and height must be strictly greater than 128 and less than 5000")
    encoded_size = 4 * ((len(data) + 2) // 3)
    if len(data) > RAW_LIMIT or encoded_size > BASE64_LIMIT:
        raise ValueError("Single image raw must not exceed 5.8 MB; base64 must not exceed 7.8 MB (decimal)")
    if image_type != "png":
        raise ValueError("The primary image must be an RGBA PNG with a genuinely transparent background; JPEG or white-background images are rejected")
    from PIL import Image
    with Image.open(io.BytesIO(data)) as image:
        if image.format != "PNG" or image.mode != "RGBA":
            raise ValueError("The primary image must be an RGBA PNG with an alpha channel; RGB white-background images are rejected")
        image.load()
        alpha = image.getchannel("A")
        alpha_stats(alpha)
        if alpha.getextrema()[0] != 0:
            raise ValueError("The primary image must contain a transparent background with alpha=0, not merely reduced overall opacity")
    summary = {"role": "primary", "axis": selected["axis"], "view": selected["view"],
               "path": str(image_path), "format": image_type, "width": width, "height": height,
               "bytes": len(data), "base64_bytes": encoded_size}
    return [(selected["view"], data)], {"images": [summary], "raw_bytes": len(data),
                                        "base64_bytes": encoded_size}


class ProgressTee:
    encoding = "utf-8"

    def __init__(self, stream, state_path, state, token):
        self.stream = stream
        self.state_path = state_path
        self.state = state
        self.token = token
        self.buffer = ""

    def write(self, text):
        self.buffer += text
        while "\n" in self.buffer:
            line, self.buffer = self.buffer.split("\n", 1)
            self._line(line + "\n")
        return len(text)

    def _line(self, line):
        safe = redact(line, self.token)
        submitted = re.search(r"\[INFO\] Job submitted: ([A-Za-z0-9_\-]+)", safe)
        if submitted:
            job_id = submitted.group(1)
            if self.state.get("job_id") and self.state["job_id"] != job_id:
                raise ValueError("The official script returned a job ID that differs from the original job")
            self.state.update(job_id=job_id, status="SUBMITTED")
            atomic_json(self.state_path, self.state, self.token)
        progress = re.search(r"\[INFO\] Job (\S+): status=([^,\s]+)", safe)
        if progress and progress.group(1) == self.state.get("job_id"):
            self.state["status"] = progress.group(2)
            atomic_json(self.state_path, self.state, self.token)
        self.stream.write(safe)
        self.stream.flush()

    def flush(self):
        if self.buffer:
            line, self.buffer = self.buffer, ""
            self._line(line)
        self.stream.flush()

    def isatty(self):
        return False


def call_official(script, arguments, state_path, state, token):
    capture = io.StringIO()
    tee = ProgressTee(sys.stderr, state_path, state, token)
    previous_argv = sys.argv
    exit_code, failure = 0, None
    try:
        # 仅在同一进程中传递 base64，避免 exec 的 ARG_MAX 限制。
        sys.argv = [str(script)] + arguments
        with contextlib.redirect_stdout(capture), contextlib.redirect_stderr(tee):
            try:
                runpy.run_path(str(script), run_name="__main__")
            except SystemExit as exc:
                exit_code = exc.code if isinstance(exc.code, int) else (0 if exc.code is None else 1)
            except KeyboardInterrupt:
                exit_code, failure = 130, "The official script was interrupted; do not resubmit the job"
            except Exception as exc:
                exit_code, failure = 1, str(exc)
    finally:
        sys.argv = previous_argv
        tee.flush()
    text = capture.getvalue().strip()
    result = None
    decoder = json.JSONDecoder()
    for match in re.finditer(r"\{", text):
        try:
            candidate, end = decoder.raw_decode(text, match.start())
        except json.JSONDecodeError:
            continue
        if isinstance(candidate, dict) and not text[end:].strip():
            result = candidate
            break
    if result is None:
        result = {"error": "INVALID_OFFICIAL_OUTPUT",
                  "message": failure or "The official script produced no valid final JSON"}
        exit_code = exit_code or 1
    elif failure:
        result["wrapper_error"] = redact(failure, token)
    return redact(result, token), exit_code


def result_status(result):
    raw = result.get("raw_result", {})
    if not isinstance(raw, dict):
        raw = {}
    explicit = result.get("status") or result.get("Status") or raw.get("Status")
    if explicit:
        return str(explicit).upper()
    code = result.get("JobStatusCode", raw.get("JobStatusCode"))
    return {"1": "QUEUED", "2": "PROCESSING", "4": "FAIL", "5": "DONE"}.get(str(code), "UNKNOWN")


def glb_url(result):
    raw = result.get("raw_result", {})
    containers = [result] + ([raw] if isinstance(raw, dict) else [])
    for container in containers:
        files = container.get("result_files") or container.get("ResultFile3Ds") or []
        if not isinstance(files, list):
            continue
        for item in files:
            if not isinstance(item, dict):
                continue
            url = item.get("Url") or item.get("url") or item.get("FileUrl")
            kind = str(item.get("Type") or item.get("type") or item.get("Format") or "").lower()
            if isinstance(url, str) and (kind == "glb" or urlparse(url).path.lower().endswith(".glb")):
                if urlparse(url).scheme not in ("http", "https"):
                    raise ValueError("The GLB download URL must use HTTP or HTTPS")
                return url
    raise ValueError("The DONE result contains no GLB file; OBJ or preview images are not treated as success")


def validate_glb(path):
    size = path.stat().st_size
    with path.open("rb") as stream:
        header = stream.read(12)
        if len(header) != 12:
            raise ValueError("Incomplete GLB download: header shorter than 12 bytes")
        magic, version, declared = struct.unpack("<4sII", header)
        if magic != b"glTF" or version != 2 or declared != size or size < 20:
            raise ValueError("Invalid GLB magic, version or declared length")
        first = True
        while stream.tell() < size:
            chunk = stream.read(8)
            if len(chunk) != 8:
                raise ValueError("Incomplete GLB chunk header")
            length, kind = struct.unpack("<I4s", chunk)
            if length % 4 or stream.tell() + length > size or (first and kind != b"JSON"):
                raise ValueError("Invalid GLB chunk type or length")
            stream.seek(length, 1)
            first = False


def download_glb(url, target, overwrite):
    import requests

    if target.exists() and not overwrite:
        raise FileExistsError("GLB already exists; only an explicit --overwrite may replace it")
    partial = target.with_name(target.name + ".partial")
    owned_partial = False
    try:
        with requests.get(url, stream=True, timeout=(15, 120)) as response:
            response.raise_for_status()
            with partial.open("xb") as stream:
                owned_partial = True
                for chunk in response.iter_content(chunk_size=1024 * 1024):
                    if chunk:
                        stream.write(chunk)
                stream.flush()
                os.fsync(stream.fileno())
        validate_glb(partial)
        if target.exists() and not overwrite:
            raise FileExistsError("A GLB with the same name appeared during download; refusing to overwrite")
        os.replace(str(partial), str(target))
    finally:
        if owned_partial and partial.exists():
            partial.unlink()


def parser():
    cli = argparse.ArgumentParser(description="Call the official Model 3.1 single-image generator; uploads only the selected cutout and downloads the GLB")
    cli.add_argument("--manifest", type=Path, required=True, help="path to prepared_manifest.json")
    cli.add_argument("--work-dir", type=Path, required=True, help="run artifact directory; must be an absolute path")
    cli.add_argument("--generator-script", type=Path, required=True,
                     help="absolute path of the official script obtained after loading buddy-multimodal-generation")
    tokens = cli.add_mutually_exclusive_group()
    tokens.add_argument("--token", default="", help="ck_t_ credential valid for this run only; never written to disk")
    tokens.add_argument("--token-stdin", action="store_true", help="read one line of credential from non-interactive stdin")
    cli.add_argument("--face-count", type=int, default=200000, help="face count, 10000 to 1500000")
    cli.add_argument("--resume-job", help="query this existing job once; no submit, no wait loop")
    cli.add_argument("--dry-run", action="store_true", help="only validate and print a structural summary without base64 or credentials")
    cli.add_argument("--overwrite", action="store_true", help="explicitly allow overwriting an existing generated.glb")
    return cli


def main(argv=None):
    args = parser().parse_args(argv)
    token = ""
    state, result_path, state_path = {}, None, None
    active_run = False
    try:
        if not args.work_dir.is_absolute() or not args.generator_script.is_absolute():
            raise ValueError("--work-dir and --generator-script must use absolute paths")
        script = args.generator_script.resolve(strict=True)
        if not script.is_file() or script.suffix != ".py":
            raise ValueError("--generator-script must point to the real official Python script")
        if not 10000 <= args.face_count <= 1500000:
            raise ValueError("--face-count must be between 10000 and 1500000")
        if args.resume_job is not None and not re.fullmatch(r"[A-Za-z0-9_\-]+", args.resume_job):
            raise ValueError("--resume-job must be a valid, non-empty original job ID")
        images, summary = prepare_manifest(args.manifest)
        work_dir = args.work_dir.resolve()
        skill_dir = Path(__file__).resolve().parent.parent
        if work_dir == skill_dir or skill_dir in work_dir.parents:
            raise ValueError("the run work-dir must not sit inside the skill package, to avoid packaging signed-URL results")
        state_path, result_path = work_dir / "job_state.json", work_dir / "result.json"
        if state_path.exists():
            with state_path.open(encoding="utf-8") as stream:
                previous_state = json.load(stream)
            previous_id = previous_state.get("job_id") if isinstance(previous_state, dict) else None
            if previous_id and args.resume_job != previous_id:
                raise ValueError("This directory already holds a job; use --resume-job " + str(previous_id) + " to query it")
            if previous_id:
                state.update(job_id=previous_id, status=previous_state.get("status", "UNKNOWN"))
        if args.resume_job:
            state.setdefault("job_id", args.resume_job)
            state.setdefault("status", "QUERYING")
            arguments = ["status", args.resume_job, "--type", "3d"]
        else:
            arguments = ["3d", "--model", "3.1", "--enable-pbr", "--generate-type", "Normal",
                         "--face-count", str(args.face_count), "--image-base64", "<primary base64>"]
        target = work_dir / "generated.glb"
        if target.exists() and not args.overwrite:
            raise FileExistsError("generated.glb already exists; pass --overwrite explicitly or use a new run directory")
        if not args.resume_job and not args.dry_run:
            with args.manifest.open(encoding="utf-8") as stream:
                reviewed_manifest = json.load(stream)
            if reviewed_manifest.get("requires_review") is not False:
                raise ValueError("Review the cutout comparison sheet and approve the manifest first; requires_review must be false")
            quality = reviewed_manifest["primary"].get("quality", {})
            note = quality.get("review_note") if isinstance(quality, dict) else None
            if not isinstance(quality, dict) or quality.get("approved") is not True or not isinstance(note, str) or not note.strip():
                raise ValueError("The selected cutout must be actually inspected; set quality.approved=true and a concrete review_note")
        if args.dry_run:
            summary.update(dry_run=True, mode="status" if args.resume_job else "submit",
                           job_id=args.resume_job, work_dir=str(work_dir), generator_script=str(script),
                           official_args=arguments + ["--token", "[REDACTED]"],
                           poll={"interval_seconds": 5, "max_seconds": 600} if not args.resume_job else None)
            print(json.dumps(summary, ensure_ascii=False, indent=2))
            return 0
        token = args.token.strip()
        if args.token_stdin:
            if sys.stdin.isatty():
                raise ValueError("--token-stdin requires the credential on secure non-interactive stdin")
            token = sys.stdin.readline().strip()
        if not token.startswith("ck_t_") or len(token) <= 5 or any(char.isspace() for char in token):
            raise ValueError("A valid short-lived ck_t_ credential is required for this run")
        if not work_dir.exists():
            if not work_dir.parent.is_dir():
                raise ValueError("the parent of --work-dir must already exist")
            work_dir.mkdir()
        if not work_dir.is_dir():
            raise ValueError("--work-dir is not a directory")
        active_run = True
        if args.resume_job:
            atomic_json(state_path, state, token)
        else:
            arguments[arguments.index("<primary base64>")] = base64.b64encode(images[0][1]).decode("ascii")
        result, exit_code = call_official(script, arguments + ["--token", token], state_path, state, token)
        raw = result.get("raw_result", {})
        job_id = result.get("job_id") or result.get("JobId") or (raw.get("JobId") if isinstance(raw, dict) else None)
        if job_id:
            if state.get("job_id") and state["job_id"] != job_id:
                raise ValueError("The final result job ID differs from the original job")
            state["job_id"] = job_id
        status = result_status(result)
        has_error = bool(result.get("error") or result.get("Error") or result.get("wrapper_error") or
                         (isinstance(raw, dict) and raw.get("Error")))
        if result.get("error") == "POLL_TIMEOUT":
            status = "POLL_TIMEOUT"
        elif exit_code or has_error:
            status = "ERROR" if status not in ("FAIL", "FAILED") else status
        state["status"] = status
        if state.get("job_id"):
            atomic_json(state_path, state, token)
        report = {"job_id": state.get("job_id"), "status": status,
                  "official_exit_code": exit_code, "official_result": result}
        atomic_json(result_path, report, token)
        output = {"job_id": state.get("job_id"), "status": status, "result_json": str(result_path)}
        if status == "POLL_TIMEOUT" and state.get("job_id"):
            output["message"] = "Official polling timed out; only query the original job with --resume-job"
            code = PENDING_EXIT
        elif exit_code or has_error or status in ("FAIL", "FAILED", "ERROR"):
            output["error"] = result.get("error", "OFFICIAL_FAILED")
            output["message"] = result.get("message", "The official job failed; if a job ID exists, do not resubmit")
            code = 1
        elif status in ("RUN", "RUNNING", "WAIT", "WAITING", "INIT", "PENDING", "QUEUED", "PROCESSING", "SUBMITTED"):
            output["message"] = "The original job is not finished; call --resume-job again later; resubmission is forbidden"
            code = PENDING_EXIT
        elif status != "DONE":
            output.update(error="UNKNOWN_STATUS", message="The result has no explicit DONE status; it cannot be treated as success")
            code = 1
        else:
            try:
                download_glb(glb_url(result), target, args.overwrite)
            except Exception as exc:
                report["download_error"] = {"type": type(exc).__name__, "message": str(exc)}
                atomic_json(result_path, report, token)
                output.update(error="GLB_DOWNLOAD_FAILED", message=str(exc))
                code = 1
            else:
                output["glb"] = str(target)
                report["glb"] = str(target)
                atomic_json(result_path, report, token)
                code = 0
        output = redact(output, token)
        # 下载异常可能含签名地址，只在运行目录内保留原文。
        if "message" in output:
            output["message"] = re.sub(r"https?://\S+", "[remote URL hidden]", output["message"])
        print(json.dumps(output, ensure_ascii=False, indent=2))
        return code
    except Exception as exc:
        error = {"error": type(exc).__name__, "message": redact(str(exc), token),
                 "job_id": state.get("job_id"), "status": "ERROR"}
        if active_run and state.get("job_id") and state_path is not None:
            state["status"] = "ERROR"
            atomic_json(state_path, state, token)
        if active_run and result_path is not None:
            atomic_json(result_path, error, token)
            error["result_json"] = str(result_path)
        print(json.dumps(error, ensure_ascii=False, indent=2))
        return 1


if __name__ == "__main__":
    sys.exit(main())
