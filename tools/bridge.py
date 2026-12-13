#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""LIFE PROBE 工作流桥接服务。

一个进程同时做两件事：
  1. 托管静态页面（替代 python3 -m http.server）；
  2. 把前端「拍照 → 生成」接到 insect-multiview-rig 技能流水线上。

接口
----
POST /api/forge      { mock?: bool, frames?: [{axis, dataUrl}] }  → { job }
POST /api/publish    { job?, name?, owner?, species?, latin? }    → 发布进 dist/gallery/
GET  /api/jobs/<id>/events   SSE：stage / log / progress / artifact / done / error
GET  /api/jobs/<id>          当前状态快照（断线重连用）
GET  /api/health             { ready, mode, skill }

生成与发布只在跑着本服务的这台机器上；公网图谱页读的是 dist/gallery/ 的静态产物。

运行
----
    python3 tools/bridge.py --port 8848                     # auto：有凭证就真实生成
    python3 tools/bridge.py --mode live                     # 缺凭证直接退出，不回放
    LIFE_MODE=replay python3 tools/bridge.py                # 强制回放演示
    TENCENTCLOUD_SECRET_ID=… TENCENTCLOUD_SECRET_KEY=… python3 tools/bridge.py   # 真实生成

凭证只留在本进程内存和子进程环境里，不写任何文件。
"""
import argparse
import base64
import datetime
import gzip
import hmac
import json
import mimetypes
import os
import re
import subprocess
import sys
import threading
import time
import traceback
import uuid
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT / "tools") not in sys.path:
    sys.path.insert(0, str(ROOT / "tools"))
import cloud_gen  # noqa: E402

# 进程一起来就把腾讯云域名摘出系统代理（子进程继承环境变量），
# 这样「生成时关梯子、看图时开梯子」不用手动来回切
cloud_gen.ensure_network()

WORK = ROOT / "work"
# Windows 的 venv 解释器在 Scripts\ 下，macOS/Linux 在 bin/ 下
if os.name == "nt":
    VENV_PYTHON = ROOT / ".venv" / "Scripts" / "python.exe"
else:
    VENV_PYTHON = ROOT / ".venv" / "bin" / "python"
PIPELINE = ROOT / "tools" / "skill_pipeline.py"
PUBLISH = ROOT / "tools" / "publish.py"
SAFE_JOB = re.compile(r"^[0-9A-Za-z][0-9A-Za-z._-]*$")
REPLAY = ROOT / "assets" / "jobs" / "replay.json"
MOCK = ROOT / "assets" / "mock" / "beetle_capture.png"
AXES = ("X", "Y", "Z")
# 这些后缀走 gzip 静态压缩：44 MB 的模型压到 7 MB，2 Mbps 带宽下差别很大
GZIP_EXT = (".glb", ".js", ".css", ".json")


def gzip_static(path):
    """首次访问时生成 <file>.gz 缓存，源文件更新后自动重建。"""
    target = Path(str(path) + ".gz")
    try:
        if target.is_file() and target.stat().st_mtime >= path.stat().st_mtime:
            return target
        with gzip.open(target, "wb", compresslevel=6) as handle:
            handle.write(path.read_bytes())
        stamp = path.stat().st_mtime
        os.utime(target, (stamp, stamp))
    except OSError:
        return None
    return target

mimetypes.add_type("model/gltf-binary", ".glb")
mimetypes.add_type("text/javascript", ".js")


# ---------------------------------------------------------------- 作业
class Job:
    def __init__(self, job_id, work):
        self.id = job_id
        self.work = work
        self.events = []          # 历史事件（重连用）
        self.subscribers = []
        self.state = "running"
        self.result = None
        self.preview = None
        self.error = None
        self.progress = 0
        self.lock = threading.Lock()

    def push(self, payload):
        with self.lock:
            self.events.append(payload)
            for queue in list(self.subscribers):
                queue.put(payload)

    def subscribe(self):
        import queue

        q = queue.Queue()
        with self.lock:
            for payload in self.events:
                q.put(payload)
            self.subscribers.append(q)
        return q

    def unsubscribe(self, q):
        with self.lock:
            if q in self.subscribers:
                self.subscribers.remove(q)

    def snapshot(self):
        return {"job": self.id, "state": self.state, "progress": self.progress,
                "result": self.result, "preview": self.preview, "error": self.error}


JOBS = {}
ACCESS_KEY = ""
MODE = "auto"          # auto | live | replay，--mode 或 LIFE_MODE 指定


def live_mode():
    """auto 看凭证；live 强制真实生成；replay 强制回放。"""
    if MODE == "replay":
        return False
    if MODE == "live":
        return True
    return cloud_gen.has_credentials()


def replay_input():
    """回放专用的预制输入照片（相对 ROOT）。

    回放包可以在 assets/jobs/replay.json 里写 "input": "assets/..." 指定；
    没写就用 mock 那张，保证整轮演示不读相机、不落真实照片。
    """
    try:
        meta = json.loads(REPLAY.read_text(encoding="utf-8"))
        rel = str(meta.get("input") or "").strip()
        if rel and (ROOT / rel).is_file():
            return rel.replace(os.sep, "/")
    except (OSError, json.JSONDecodeError):
        pass
    return "assets/mock/beetle_capture.png" if MOCK.is_file() else ""


def _emit(job, data):
    if data.get("ev") == "progress":
        job.progress = int(data.get("p", job.progress))
    if data.get("ev") == "preview":
        job.preview = data
    if data.get("ev") == "done":
        work_url = f"work/{job.work.name}"
        glb = data["glb"]
        if not data.get("replay"):
            glb = glb if glb.startswith("work/") else f"{work_url}/{Path(glb).name}"
        job.result = {**data, "glb": glb}
        job.state = "done"
        data = job.result
    if data.get("ev") == "error":
        job.state = "error"
        job.error = data.get("msg")
    job.push(data)


def _decode_frames(job, frames):
    incoming = job.work / "incoming"
    incoming.mkdir(parents=True, exist_ok=True)
    out = []
    for item in frames:
        axis = str(item.get("axis", "")).upper()
        if axis not in AXES:
            continue
        url = item.get("dataUrl") or ""
        match = re.match(r"data:image/[a-zA-Z+]+;base64,(.*)$", url, re.S)
        if not match:
            continue
        blob = base64.b64decode(match.group(1))
        target = incoming / f"{axis}.png"
        target.write_bytes(blob)
        out.append({"axis": axis, "path": str(target)})
    return out


def run_pipeline(job, frames=None, resume_job=None, pending_retries=4):
    """把流水线跑到底；中途 pending（云端还没好）时自动续查同一任务。"""
    env = dict(os.environ)
    attempt = 0
    while True:
        cmd = [str(VENV_PYTHON), str(PIPELINE), "--work", str(job.work),
               "--captured-at", time.strftime("%Y-%m-%dT%H:%M:%SZ")]
        if frames and attempt == 0:
            cmd += ["--frames", json.dumps(frames, ensure_ascii=False)]
        else:
            cmd += ["--mock"]
        if resume_job:
            cmd += ["--from", "generate", "--resume-job", resume_job]
        proc = subprocess.Popen(cmd, cwd=str(ROOT), env=env, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, bufsize=1)

        pending = {}

        def pump(stream):
            for line in stream:
                line = line.strip()
                if not line:
                    continue
                # 流水线日志落盘到本任务目录，识别失败这类静默降级也能事后追溯
                try:
                    with (job.work / "run.log").open("a", encoding="utf-8") as fh:
                        fh.write(line + "\n")
                except OSError:
                    pass
                if line.startswith("{"):
                    try:
                        data = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if data.get("ev") == "pending":
                        pending.update(data)
                    _emit(job, data)
                else:
                    _emit(job, {"ev": "log", "msg": line, "kind": ""})

        threads = [threading.Thread(target=pump, args=(proc.stdout,), daemon=True),
                   threading.Thread(target=pump, args=(proc.stderr,), daemon=True)]
        for thread in threads:
            thread.start()
        code = proc.wait()
        for thread in threads:
            thread.join(timeout=2)

        if code == 0:
            if job.state != "done":
                _emit(job, {"ev": "error", "msg": "Pipeline finished without delivering an artifact"})
            return
        if code == 3 and pending.get("job_id") and attempt < pending_retries:
            attempt += 1
            resume_job = pending["job_id"]
            frames = None
            _emit(job, {"ev": "log", "msg": f"Re-checking job {resume_job} in {20 * attempt}s"})
            for _ in range(20 * attempt):
                time.sleep(1)
                if job.state != "running":
                    return
            continue
        if code == 3:
            _emit(job, {"ev": "error", "msg": "Cloud job still unfinished; re-check later with the same job ID"})
            return
        if job.state != "error":
            _emit(job, {"ev": "error", "msg": f"Pipeline exited with code {code}"})
        return


def replay_sample(data, sample):
    return data.get("samples", {}).get(sample) or data["done"]


def _replay_size(info):
    """回放铭牌的尺寸：识别给过厘米就直接用；只有模型单位时按体长/翼展比例换算。"""
    record = info.get("record") or {}
    wings = record.get("wingspan_cm")
    body_cm = record.get("body_length_cm")

    def unit(text):
        m = re.search(r"([\d.]+)\s*u", str(text or ""))
        return float(m.group(1)) if m else None

    span_u, body_u = unit(info.get("wingspan")), unit(info.get("bodyLength"))

    def cm_text(value):
        if isinstance(value, list) and len(value) == 2:
            return f"{value[0]:g}–{value[1]:g} cm"
        if isinstance(value, (int, float)) and value > 0:
            return f"{value:g} cm"
        return ""

    span_text = cm_text(wings)
    body_text = cm_text(body_cm)
    # 有翼展厘米就直接用，模型单位只是用来换算另一项，缺了也不丢厘米
    if span_text:
        k = ((wings[0] + wings[1]) / 2 / span_u) if (span_u and isinstance(wings, list)) else None
        length = f"{body_u * k:.1f} cm" if (k and body_u) else body_text
        return span_text, length or "—"
    if body_text:
        # 甲虫等按体长展示：足展换算误差大，体长更诚实也更直观
        return body_text, body_text
    # 旧数据没有厘米记录：只报模型单位，铭牌自己会滤掉
    return info.get("wingspan") or "", info.get("bodyLength") or ""


def replay_catalog():
    data = json.loads(REPLAY.read_text(encoding="utf-8"))
    # 回放记录的生成时间：文件创建时间，采集时间缺失的样本按它写「发现时间」
    stat = REPLAY.stat()
    born = getattr(stat, "st_birthtime", None) or stat.st_mtime
    generated_at = datetime.datetime.fromtimestamp(born).strftime("%Y-%m-%dT%H:%M:%SZ")
    items = []
    serial = {}     # 命名与 live 链路同规则：品种 · 三位序号（天牛 · 001）
    for sample in ("ground", "winged"):
        done = replay_sample(data, sample)
        # 回放整体换成同一只标本时（两个槽位同 glb），图谱只登记一条
        if any(i["glb"] == done.get("glb") for i in items):
            continue
        info = done["info"]
        species = info["species"]
        serial[species] = serial.get(species, 0) + 1
        span, length = _replay_size(info)
        items.append({**info, "id": f"replay-{sample}",
                      "name": f"{species} · {serial[species]:03d}",
                      # 铭牌/档案卡读的是 dist 清单同款字段：date/span/len，
                      # 回放数据里叫 captured_at / wingspan / bodyLength，这里对齐
                      "date": info.get("captured_at") or generated_at,
                      "span": span, "len": length,
                      "glb": done["glb"], "cutout": done["cutout"], "demo": True})
    return {"items": items}


def run_replay(job, sample="ground"):
    if not REPLAY.is_file():
        _emit(job, {"ev": "error", "msg": "No cloud credentials and no recorded run to replay"})
        return
    data = json.loads(REPLAY.read_text(encoding="utf-8"))
    done = replay_sample(data, sample)
    info = dict(done.get("info", {}))
    info.setdefault("kind", data.get("kind") or "ground")
    cutout = done.get("cutout") or replay_input()
    preview = {"ev": "preview", "cutout": cutout, "kind": info["kind"],
               "display_layout": info.get("display_layout")}
    reason = "LIFE_MODE=replay requested" if MODE == "replay" else "No cloud credentials detected"
    _emit(job, {"ev": "log", "msg": f"{reason}; replaying the last real run (prepared input + same artifacts)", "kind": "hi"})
    previous = 0
    events = data.get("events", [])
    if sample == "winged":
        events = [{"t": 850 * i, "data": {"ev": "stage", "id": key, "state": state}}
                  for i, (key, state) in enumerate(
                      (("cutout", "start"), ("prepare", "done"), ("generate", "start"), ("generate", "done")), 1)]
    preview_sent = False
    for item in events:
        payload = item.get("data", {})
        if payload.get("ev") in ("done", "error"):
            continue
        delay = min(1.5, max(0.0, (item.get("t", 0) - previous) / 1000.0 * 0.5))
        previous = item.get("t", previous)
        time.sleep(delay)
        _emit(job, payload)
        if payload.get("id") == "prepare" and payload.get("state") == "done":
            _emit(job, preview)
            preview_sent = True
        if payload.get("id") == "generate" and payload.get("state") == "done":
            # 实体模型已就绪：给前端一个「提前显影」信号（显影素材是上面 preview 的抠图）
            _emit(job, {"ev": "artifact", "kind": "glb", "path": done.get("glb")})
    if not preview_sent:
        _emit(job, preview)
    _emit(job, {"ev": "done",
                "glb": done.get("glb"),
                "info": info, "replay": True,
                "cutout": cutout, "input": cutout})


def run_publish(body):
    """把一次已完成的产物发布进 dist/gallery/（瘦身 + 登记 catalog）。同步执行。"""
    job_id = str(body.get("job") or "").strip()
    if job_id and not SAFE_JOB.match(job_id):
        raise ValueError("invalid job name")
    cmd = [str(VENV_PYTHON), str(PUBLISH)]
    cmd += ["--work", str(WORK / job_id)] if job_id else ["--latest"]
    if body.get("upload"):
        cmd.append("--upload")     # 模型传 COS，catalog 里写完整 URL
    # 预烘焙 canvas2D 帧（默认开）：图谱端直接 drawImage，不再现场采样。
    # 用的是本机 Chrome 跑同一份 buildSprite，失败只警告、不影响发布。
    # 没有 Chrome 的机器上设 PUBLISH_BAKE=0 关掉。
    if (os.environ.get("PUBLISH_BAKE") or "1").strip().lower() not in ("0", "false", "off", "no"):
        cmd.append("--bake")
    # 发布后清掉 work/ 里的原始大文件（默认开）：45MB 的原始 GLB 没必要留，
    # 瘦身版会拷回 deliver/，改名重发仍可用。PUBLISH_PRUNE=0 可关。
    if (os.environ.get("PUBLISH_PRUNE") or "1").strip().lower() not in ("0", "false", "off", "no"):
        cmd.append("--prune")
    for key, flag in (("name", "--name"), ("owner", "--owner"),
                      ("species", "--species"), ("latin", "--latin")):
        value = str(body.get(key) or "").strip()
        if value:
            cmd += [flag, value]
    proc = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True, timeout=600)
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()[-400:]
        raise RuntimeError(detail or "publish failed")
    try:
        return json.loads(proc.stdout)
    except json.JSONDecodeError:
        raise RuntimeError("publish script returned no parsable result") from None


# ---------------------------------------------------------------- HTTP
class Handler(SimpleHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(ROOT), **kwargs)

    def log_message(self, fmt, *args):  # 静音访问日志
        return

    def end_headers(self):
        """源码类文件一律不走缓存。

        SimpleHTTPRequestHandler 只发 Last-Modified，浏览器会按「距上次修改的
        10%」做启发式缓存：改完 js/css 刷新一下还是旧的，页面上看着像改动没生效。
        模型（.glb）保持长缓存，它们带 ?v= 版本号。
        """
        buf = b"".join(getattr(self, "_headers_buffer", None) or [])
        if b"Cache-Control" not in buf:
            path = urlparse(self.path).path.lower()
            if path in ("", "/") or path.endswith((".html", ".js", ".css", ".json", ".map")):
                self.send_header("Cache-Control", "no-store, must-revalidate")
        super().end_headers()

    def _json(self, code, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _authorized(self):
        """配了口令就校验；静态资源不拦，只拦 /api。"""
        if not ACCESS_KEY:
            return True
        given = self.headers.get("X-Access-Key") or ""
        if not given:
            given = (parse_qs(urlparse(self.path).query).get("key") or [""])[0]
        return hmac.compare_digest(given, ACCESS_KEY)

    def _send_gzip(self, path):
        """客户端支持 gzip 且是模型/脚本类文件时，直接回压缩版。"""
        if "gzip" not in (self.headers.get("Accept-Encoding") or ""):
            return False
        clean = path.split("?")[0]
        if not clean.endswith(GZIP_EXT):
            return False
        source = Path(self.translate_path(clean))
        if not source.is_file():
            return False
        packed = gzip_static(source)
        if not packed:
            return False
        data = packed.read_bytes()
        try:
            self.send_response(200)
            self.send_header("Content-Type", mimetypes.guess_type(str(source))[0] or "application/octet-stream")
            self.send_header("Content-Encoding", "gzip")
            self.send_header("Content-Length", str(len(data)))
            # 模型动辄十几 MB，2M 带宽下每次重下太贵；给长缓存，
            # 页面自身的 html/js 仍然 no-cache，改代码能立刻生效。
            if clean.endswith(".glb"):
                self.send_header("Cache-Control", "public, max-age=604800")
                try:
                    stamp = int(source.stat().st_mtime)
                    self.send_header("ETag", f'"{stamp}-{source.stat().st_size}"')
                except OSError:
                    pass
            else:
                self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass
        return True

    def do_GET(self):
        path = urlparse(self.path).path
        # 回放图谱只是本地演示数据：live 模式下也提供，别让开着回放标签页的人看到空图谱
        if path == "/api/replay-catalog" and REPLAY.is_file():
            return self._json(200, replay_catalog())
        if path.startswith("/api/") and path != "/api/health" and not self._authorized():
            return self._json(401, {"error": "passphrase required"})
        if path == "/api/health":
            live = live_mode()
            return self._json(200, {"ready": True, "mode": "live" if live else "replay",
                                    "requested": MODE, "credentials": cloud_gen.credential_source(),
                                    "provider": cloud_gen.effective_provider(),
                                    "tier": cloud_gen.gen_tier(),
                                    # 回放时前端直接用这张预制照片，不碰相机
                                    "input": "" if live else replay_input(),
                                    "skill": "insect-multiview-rig", "mock": MOCK.is_file()})
        match = re.fullmatch(r"/api/jobs/([0-9a-zA-Z\-]+)", path)
        if match:
            job = JOBS.get(match.group(1))
            if not job:
                return self._json(404, {"error": "unknown job"})
            return self._json(200, job.snapshot())
        match = re.fullmatch(r"/api/jobs/([0-9a-zA-Z\-]+)/events", path)
        if match:
            job = JOBS.get(match.group(1))
            if not job:
                return self._json(404, {"error": "unknown job"})
            return self._stream(job)
        if self._send_gzip(path):
            return
        return super().do_GET()

    def _stream(self, job):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache, no-transform")
        self.send_header("Connection", "keep-alive")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        queue = job.subscribe()
        try:
            while True:
                try:
                    payload = queue.get(timeout=15)
                except Exception:  # noqa: BLE001
                    self.wfile.write(b": keep-alive\n\n")
                    self.wfile.flush()
                    if job.state != "running":
                        break
                    continue
                self.wfile.write(("data: " + json.dumps(payload, ensure_ascii=False) + "\n\n").encode("utf-8"))
                self.wfile.flush()
                if payload.get("ev") in ("done", "error"):
                    break
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            job.unsubscribe(queue)
        try:
            self.close_connection = True
        except Exception:  # noqa: BLE001
            pass

    def do_POST(self):
        path = urlparse(self.path).path
        if not self._authorized():
            return self._json(401, {"error": "passphrase required"})
        if path not in ("/api/forge", "/api/publish"):
            return self._json(404, {"error": "not found"})
        length = int(self.headers.get("Content-Length") or 0)
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
        except json.JSONDecodeError:
            return self._json(400, {"error": "invalid json"})

        if path == "/api/publish":
            # 回放演示不落图谱：产物只留在本机，不登记 catalog。
            # 真正放飞（新 job、非 replay）才允许追加一条，图谱才会多一只。
            job_id = str(body.get("job") or "")
            job = JOBS.get(job_id)
            if job and (job.result or {}).get("replay"):
                return self._json(200, {"skipped": True, "replay": True,
                                        "message": "Replay demos are not published to the atlas"})
            try:
                return self._json(200, run_publish(body))
            except Exception as exc:  # noqa: BLE001
                return self._json(400, {"error": str(exc)})

        live = live_mode()
        job_id = time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]
        job = Job(job_id, WORK / job_id)
        # 回放不建 work/<job>/：不存照片、不复制模型，跑完什么都不留
        if live:
            job.work.mkdir(parents=True, exist_ok=True)
            _write_observation_context(job.work, body.get("capturedAt"))
        JOBS[job_id] = job

        # 只有真实生成才解码上传帧；回放一律走预制输入，用户的照片不经手
        frames = _decode_frames(job, body.get("frames") or []) if (live and body.get("frames")) else None
        use_mock = (not live) or bool(body.get("mock")) or not frames
        if live and use_mock and not MOCK.is_file():
            return self._json(400, {"error": "missing mock photo assets/mock/beetle_capture.png"})

        target = run_pipeline if live else run_replay
        sample = "winged" if body.get("sample") == "winged" else "ground"
        args = (job, frames) if live else (job, sample)
        threading.Thread(target=_guard, args=(target, args, job), daemon=True).start()
        return self._json(200, {"job": job_id, "mode": "live" if live else "replay",
                                "mock": use_mock, "frames": len(frames or []),
                                "input": "" if live else replay_input()})


def _write_observation_context(work, captured_at=None):
    """采集即落观察环境（observation_context.json），识别阶段只回填不编造。

    - 观察编号随任务数递增（ENCOUNTER-001、002…）
    - 观察日期/发现时间取拍照时刻（前端传来），没传就用建任务时刻
    - 地点/坐标/方式/灯诱/气象/生境按观察站预设值（用户示例）"""
    moment = datetime.datetime.now()
    if captured_at:
        try:
            moment = datetime.datetime.fromisoformat(str(captured_at))
        except ValueError:
            pass
    serial = len([p for p in WORK.iterdir() if p.is_dir()])
    context = {
        "encounter_id": f"ENCOUNTER-{serial:03d}",
        "date": moment.strftime("%Y.%m.%d"),
        "time": moment.strftime("%H:%M:%S"),
        "place": "Chaoshan Scenic Area, Hangzhou",
        "coords": "30.42°N, 120.20°E",
        "method": "night survey, light trap",
        "light_source": "UV LED",
        "wavelength_nm": 365,
        "illuminance_lx": 120,
        "ambient_light": "street lamps, building lighting",
        "temperature_c": 13,
        "humidity_rh": 78,
        "wind_ms": 1.8,
        "rain_mm": 0,
        "cloud": "cloudy",
        "moon_phase": "waxing gibbous",
        "vegetation": "evergreen trees, shrubs",
        "habitat": "montane forest edge",
    }
    (work / "observation_context.json").write_text(
        json.dumps(context, ensure_ascii=False, indent=2), encoding="utf-8")


def _guard(fn, args, job):
    try:
        fn(*args)
    except Exception as exc:  # noqa: BLE001
        _emit(job, {"ev": "error", "msg": f"Bridge error: {exc}"})
        traceback.print_exc()


def main():
    global ACCESS_KEY
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--port", type=int, default=8848)
    cli.add_argument("--host", default="127.0.0.1")
    cli.add_argument("--open", action="store_true", help="open the browser after starting")
    cli.add_argument("--access-key", default=os.environ.get("LIFE_ACCESS_KEY", ""),
                     help="passphrase guarding /api when deployed publicly; empty means none")
    cli.add_argument("--mode", choices=("auto", "live", "replay"),
                     default=os.environ.get("LIFE_MODE") or "auto",
                     help="auto: generate for real when credentials exist; live: exit without credentials; replay: force replay")
    args = cli.parse_args()

    global MODE
    MODE = args.mode
    ACCESS_KEY = (args.access_key or "").strip()
    if not VENV_PYTHON.is_file():
        print("missing .venv: run  python -m venv .venv  then  .venv\\Scripts\\pip install numpy pillow requests")
        print("(on Windows you can install uv and run  uv venv --python 3.12 .venv && uv pip install numpy pillow requests)")
        return 1
    if MODE == "live" and not cloud_gen.has_credentials():
        print(cloud_gen.MISSING_CREDENTIALS)
        print("(to try a replay demo first: set LIFE_MODE=replay and run start.bat)")
        return 2
    WORK.mkdir(exist_ok=True)

    server = ThreadingHTTPServer((args.host, args.port), Handler)
    url = f"http://{args.host}:{args.port}/"
    print("LIFE PROBE")
    print(url)
    source = cloud_gen.credential_source()
    print(f"Workflow mode: {'live generation (cloud connected · ' + source + ')' if live_mode() else 'replay of the last real run (no cloud credentials)'}")
    print(f"Skill: insect-multiview-rig · mock photo: {'present' if MOCK.is_file() else 'missing'}")
    print("close this window to stop the server")
    if args.open:
        import webbrowser

        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
