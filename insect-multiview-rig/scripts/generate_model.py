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
            raise ValueError("PNG 的 IHDR 头无效")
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
        raise ValueError("JPEG 中没有有效的尺寸头")
    raise ValueError("仅支持具有 PNG 或 JPEG 文件头的图片")


def prepare_manifest(path):
    with path.open(encoding="utf-8") as stream:
        manifest = json.load(stream)
    if not isinstance(manifest, dict) or not isinstance(manifest.get("primary"), dict):
        raise ValueError("manifest 必须包含抠图后的 primary 对象")
    selected = validate_manifest(manifest)[0]
    entry = manifest["primary"]
    if entry.get("axis") != selected["axis"] or entry.get("view") != selected["view"]:
        raise ValueError("primary 必须对应唯一选中图的相机轴和实际视角")
    if absolute_path(entry.get("source"), "source") != absolute_path(selected["path"], "path"):
        raise ValueError("primary.source 与唯一选中原图不一致")
    image_path = absolute_path(entry.get("path"), "primary.path").resolve(strict=True)
    if not image_path.is_file():
        raise ValueError("主图路径不是文件")
    sources = {absolute_path(candidate["path"], "path") for candidate in manifest["candidates"]}
    if image_path in sources or any(source.is_file() and image_path.samefile(source) for source in sources):
        raise ValueError("不得把上游原图直接作为抠图后的生成输入")
    with image_path.open("rb") as stream:
        data = stream.read(RAW_LIMIT + 1)
    image_type, (width, height) = image_dimensions(data)
    if not 128 < width < 5000 or not 128 < height < 5000:
        raise ValueError("图片宽高必须严格大于 128 且小于 5000")
    encoded_size = 4 * ((len(data) + 2) // 3)
    if len(data) > RAW_LIMIT or encoded_size > BASE64_LIMIT:
        raise ValueError("单图 raw 不得超过 5.8 MB，base64 不得超过 7.8 MB（十进制）")
    if image_type != "png":
        raise ValueError("主图必须是带真实透明背景的 RGBA PNG，不能使用 JPEG 或白底图")
    from PIL import Image
    with Image.open(io.BytesIO(data)) as image:
        if image.format != "PNG" or image.mode != "RGBA":
            raise ValueError("主图必须是带 alpha 通道的 RGBA PNG，不能使用 RGB 白底图")
        image.load()
        alpha = image.getchannel("A")
        alpha_stats(alpha)
        if alpha.getextrema()[0] != 0:
            raise ValueError("主图必须包含 alpha=0 的透明背景，不能仅整体降低不透明度")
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
                raise ValueError("官方脚本返回的任务 ID 与原任务不一致")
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
                exit_code, failure = 130, "官方脚本被中断；不要重新提交任务"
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
                  "message": failure or "官方脚本未输出有效的最终 JSON"}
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
                    raise ValueError("GLB 下载地址必须使用 HTTP 或 HTTPS")
                return url
    raise ValueError("DONE 结果未包含 GLB 文件；不会将 OBJ 或预览图当作成功结果")


def validate_glb(path):
    size = path.stat().st_size
    with path.open("rb") as stream:
        header = stream.read(12)
        if len(header) != 12:
            raise ValueError("GLB 下载不完整：文件头不足 12 字节")
        magic, version, declared = struct.unpack("<4sII", header)
        if magic != b"glTF" or version != 2 or declared != size or size < 20:
            raise ValueError("GLB magic、版本或声明长度无效")
        first = True
        while stream.tell() < size:
            chunk = stream.read(8)
            if len(chunk) != 8:
                raise ValueError("GLB chunk 头不完整")
            length, kind = struct.unpack("<I4s", chunk)
            if length % 4 or stream.tell() + length > size or (first and kind != b"JSON"):
                raise ValueError("GLB chunk 类型或长度无效")
            stream.seek(length, 1)
            first = False


def download_glb(url, target, overwrite):
    import requests

    if target.exists() and not overwrite:
        raise FileExistsError("GLB 已存在；仅显式 --overwrite 才能覆盖")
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
            raise FileExistsError("下载期间出现同名 GLB；拒绝覆盖")
        os.replace(str(partial), str(target))
    finally:
        if owned_partial and partial.exists():
            partial.unlink()


def parser():
    cli = argparse.ArgumentParser(description="调用官方 Model 3.1 单图生成，仅上传选中抠图并下载 GLB")
    cli.add_argument("--manifest", type=Path, required=True, help="prepared_manifest.json 路径")
    cli.add_argument("--work-dir", type=Path, required=True, help="运行产物目录，必须为绝对路径")
    cli.add_argument("--generator-script", type=Path, required=True,
                     help="运行时加载 buddy-multimodal-generation 后获得的官方脚本绝对路径")
    tokens = cli.add_mutually_exclusive_group()
    tokens.add_argument("--token", default="", help="仅本次运行有效的 ck_t_ 凭证；不会写入文件")
    tokens.add_argument("--token-stdin", action="store_true", help="从非交互标准输入读取一行凭证")
    cli.add_argument("--face-count", type=int, default=200000, help="面数，10000 至 1500000")
    cli.add_argument("--resume-job", help="仅查询此原任务一次，不提交、不等待循环")
    cli.add_argument("--dry-run", action="store_true", help="仅验证并输出不含 base64 或凭证的结构摘要")
    cli.add_argument("--overwrite", action="store_true", help="明确允许覆盖已有 generated.glb")
    return cli


def main(argv=None):
    args = parser().parse_args(argv)
    token = ""
    state, result_path, state_path = {}, None, None
    active_run = False
    try:
        if not args.work_dir.is_absolute() or not args.generator_script.is_absolute():
            raise ValueError("--work-dir 和 --generator-script 必须使用绝对路径")
        script = args.generator_script.resolve(strict=True)
        if not script.is_file() or script.suffix != ".py":
            raise ValueError("--generator-script 必须指向实际官方 Python 脚本")
        if not 10000 <= args.face_count <= 1500000:
            raise ValueError("--face-count 必须介于 10000 和 1500000")
        if args.resume_job is not None and not re.fullmatch(r"[A-Za-z0-9_\-]+", args.resume_job):
            raise ValueError("--resume-job 必须是有效且非空的原任务 ID")
        images, summary = prepare_manifest(args.manifest)
        work_dir = args.work_dir.resolve()
        skill_dir = Path(__file__).resolve().parent.parent
        if work_dir == skill_dir or skill_dir in work_dir.parents:
            raise ValueError("运行 work-dir 不得位于 Skill 包内，避免打包带签名地址的结果")
        state_path, result_path = work_dir / "job_state.json", work_dir / "result.json"
        if state_path.exists():
            with state_path.open(encoding="utf-8") as stream:
                previous_state = json.load(stream)
            previous_id = previous_state.get("job_id") if isinstance(previous_state, dict) else None
            if previous_id and args.resume_job != previous_id:
                raise ValueError("此目录已有原任务；只能使用 --resume-job " + str(previous_id) + " 查询")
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
            raise FileExistsError("generated.glb 已存在；必须显式 --overwrite，或改用新的运行目录")
        if not args.resume_job and not args.dry_run:
            with args.manifest.open(encoding="utf-8") as stream:
                reviewed_manifest = json.load(stream)
            if reviewed_manifest.get("requires_review") is not False:
                raise ValueError("先查看抠图对照图并批准清单；requires_review 必须为 false")
            quality = reviewed_manifest["primary"].get("quality", {})
            note = quality.get("review_note") if isinstance(quality, dict) else None
            if not isinstance(quality, dict) or quality.get("approved") is not True or not isinstance(note, str) or not note.strip():
                raise ValueError("选中抠图必须经 Agent 实际查看，设置 quality.approved=true 和具体 review_note")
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
                raise ValueError("--token-stdin 必须通过安全的非交互标准输入提供凭证")
            token = sys.stdin.readline().strip()
        if not token.startswith("ck_t_") or len(token) <= 5 or any(char.isspace() for char in token):
            raise ValueError("本次运行必须提供有效的 ck_t_ 短期凭证")
        if not work_dir.exists():
            if not work_dir.parent.is_dir():
                raise ValueError("--work-dir 的父目录必须已经存在")
            work_dir.mkdir()
        if not work_dir.is_dir():
            raise ValueError("--work-dir 不是目录")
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
                raise ValueError("最终结果的任务 ID 与原任务不一致")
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
            output["message"] = "官方轮询超时；仅使用 --resume-job 查询原任务"
            code = PENDING_EXIT
        elif exit_code or has_error or status in ("FAIL", "FAILED", "ERROR"):
            output["error"] = result.get("error", "OFFICIAL_FAILED")
            output["message"] = result.get("message", "官方任务失败；如已取得任务 ID，不得重新提交")
            code = 1
        elif status in ("RUN", "RUNNING", "WAIT", "WAITING", "INIT", "PENDING", "QUEUED", "PROCESSING", "SUBMITTED"):
            output["message"] = "原任务尚未完成；稍后再次调用 --resume-job，禁止重新提交"
            code = PENDING_EXIT
        elif status != "DONE":
            output.update(error="UNKNOWN_STATUS", message="结果没有明确 DONE 状态；不能视为生成成功")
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
            output["message"] = re.sub(r"https?://\S+", "[远程地址已隐藏]", output["message"])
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
