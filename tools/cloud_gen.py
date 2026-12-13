#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""单图生成 3D：把抠图后的透明底 RGBA PNG 交给混元 3D，下载并校验 GLB。

走腾讯云 API 直连（ai3d.tencentcloudapi.com，TC3-HMAC-SHA256 签名）：
  * 提交 SubmitHunyuanTo3DProJob → 轮询 QueryHunyuanTo3DProJob → 下载 GLB
  * 校验与下载复用 `insect-multiview-rig/scripts/generate_model.py`
      - prepare_manifest / result_status / glb_url / download_glb / atomic_json / redact

凭证只从环境变量 TENCENTCLOUD_SECRET_ID / TENCENTCLOUD_SECRET_KEY 读，不落盘、不进日志；
本机只配了 COS_SECRET_ID / COS_SECRET_KEY 时自动沿用同一套密钥（见 adopt_aliases）。
"""
import argparse
import hashlib
import hmac
import importlib.util
import json
import os
import re
import socket
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import getproxies

DEFAULT_SKILL = Path(__file__).resolve().parent.parent / "insect-multiview-rig"
# 网页展示够用：2 万面看不出差别，20 万面只会让 44 MB 的 GLB 更难加载
DEFAULT_FACE_COUNT = int(os.environ.get("FACE_COUNT") or 60000)

# COS 与 ai3d 是同一套腾讯云密钥体系（按 CAM 权限区分），所以本机只写了 COS_* 时
# 也当成生成凭证用，不然会「明明配了密钥却一直进回放」。
CREDENTIAL_ALIASES = (("COS_SECRET_ID", "TENCENTCLOUD_SECRET_ID"),
                      ("COS_SECRET_KEY", "TENCENTCLOUD_SECRET_KEY"))
MISSING_CREDENTIALS = ("Missing generation credentials: set TENCENTCLOUD_SECRET_ID / "
                       "TENCENTCLOUD_SECRET_KEY in .env.local (or TOKENHUB_API_KEY); "
                       "existing COS_SECRET_ID / COS_SECRET_KEY are reused automatically")


def adopt_aliases():
    """把 COS 凭证补成生成凭证；只填空缺，不覆盖已显式设置的值。"""
    for source, target in CREDENTIAL_ALIASES:
        if not (os.environ.get(target) or "").strip():
            value = (os.environ.get(source) or "").strip()
            if value:
                os.environ[target] = value


def credential_source():
    """当前可用的生成凭证来源：'tokenhub' / 'tencent' / ''（没有）。"""
    adopt_aliases()
    if (os.environ.get("TOKENHUB_API_KEY") or "").strip():
        return "tokenhub"
    if ((os.environ.get("TENCENTCLOUD_SECRET_ID") or "").strip()
            and (os.environ.get("TENCENTCLOUD_SECRET_KEY") or "").strip()):
        return "tencent"
    return ""


def has_credentials():
    return bool(credential_source())


# 这些域名的请求一律不走代理：都是境内接口，绕出去只会更慢更抖
DIRECT_HOSTS = ("tencentcloudapi.com", "tencentmaas.com", "myqcloud.com", "tencentcs.com")


def _loopback_proxy():
    """系统代理里指向本机的那几个（端口, 主机），如 Clash 的 127.0.0.1:10808。"""
    found = []
    for scheme in ("http", "https"):
        value = getproxies().get(scheme)
        if not value:
            continue
        parsed = urlsplit(value if "://" in value else "//" + value)
        if parsed.hostname in ("127.0.0.1", "localhost", "::1"):
            found.append((parsed.hostname, parsed.port or 80))
    return found


def _loopback_proxy_dead():
    """本机代理存在但一个都连不上 —— 这种情况直连，否则所有请求都 Connection refused。"""
    proxies = _loopback_proxy()
    if not proxies:
        return False
    for host, port in proxies:
        try:
            with socket.create_connection((host, port), timeout=0.3):
                return False          # 有活着的，照常用它
        except OSError:
            continue
    return True


def ensure_network():
    """调云端之前把网络口径定死，让「梯子开关」和「生成」彻底解耦。

    1. 本机代理存在但连不上（Clash 关了）：整个进程直连，否则全是 Connection refused；
    2. 代理活着：也不让腾讯云走它——调的是境内接口，绕境外一圈只会更慢更抖，
       44 MB 的 GLB 一旦跨境下载，卡住超过 120 秒读超时就会断在半路。
       用 NO_PROXY 把这些域名摘出去，代理仍然照常服务浏览器，互不干扰。
    """
    if _loopback_proxy_dead():
        os.environ["NO_PROXY"] = "*"
        os.environ["no_proxy"] = "*"
        return
    for key in ("NO_PROXY", "no_proxy"):
        current = [h.strip() for h in (os.environ.get(key) or "").split(",") if h.strip()]
        if "*" in current:            # 已经全直连了，别再往里塞
            continue
        for host in DIRECT_HOSTS:
            entry = f".{host}"
            if entry not in current and host not in current:
                current.append(entry)
        os.environ[key] = ",".join(current)


# 轮询时连续几次网络失败才转成 pending（交给 bridge 自动续查），而不是判任务失败
NETWORK_RETRIES = int(os.environ.get("GEN_NETWORK_RETRIES") or 6)


def _is_network_error(exc):
    """这个失败算不算「网络抖动」——算的话重查就好，云端任务没死。

    RuntimeError 是 _post 自己包的业务错误（HTTP 4xx/5xx、响应体带 error），
    重试没意义；其余 OSError 系（SSL EOF、连接重置、读写超时）都按抖动处理。
    """
    if isinstance(exc, RuntimeError):
        return False
    try:
        import requests

        if isinstance(exc, requests.exceptions.RequestException):
            return True
    except ImportError:
        pass
    return isinstance(exc, OSError)


def _session():
    """腾讯云接口用的 requests 会话；本机代理没开时直连。"""
    import requests

    session = requests.Session()
    if _loopback_proxy_dead():
        session.trust_env = False
    return session


def load_helpers(skill_dir=DEFAULT_SKILL):
    scripts = Path(skill_dir) / "scripts"
    if str(scripts) not in sys.path:
        sys.path.insert(0, str(scripts))
    import generate_model  # noqa: E402
    return generate_model


def pbr_enabled(default=True):
    """GEN_PBR=0 可关掉 PBR 材质；资源包里 EnablePBR 单项要 10 积分。"""
    value = (os.environ.get("GEN_PBR") or "").strip().lower()
    if not value:
        return default
    return value not in ("0", "false", "off", "no")


def _body(manifest_info, images, face_count, pbr=None):
    """按官方 SubmitHunyuanTo3DProJob 字段组装图生 3D 请求体。

    face_count <= 0 时不传 FaceCount（省 10 积分，但会用云端默认面数，模型会很大）；
    pbr=None 时看 GEN_PBR。
    """
    import base64

    payload = images[0][1]
    body = {
        "Model": "3.1",
        "ImageBase64": base64.b64encode(payload).decode("ascii"),
        "GenerateType": "Normal",
    }
    if int(face_count) > 0:
        body["FaceCount"] = int(face_count)
    if pbr_enabled() if pbr is None else pbr:
        body["EnablePBR"] = True
    return body


# ---------------------------------------------------------------- 生成后端
class TokenHubApi:
    """TokenHub（大模型服务平台）3D 接口：Bearer API Key，最省事的一条路。

    文档：https://cloud.tencent.com/document/product/1823/137181
    """

    STATUS = {"queued": "WAIT", "in_progress": "RUN", "completed": "DONE", "failed": "FAIL"}

    def __init__(self, api_key, base="https://tokenhub.tencentmaas.com", model="hy-3d-3.1"):
        self.api_key = api_key
        self.base = base.rstrip("/")
        self.model = model

    def _post(self, path, body):
        response = _session().post(
            self.base + path,
            headers={"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"},
            json=body, timeout=60,
        )
        try:
            data = response.json()
        except ValueError:
            raise RuntimeError(f"{path} returned non-JSON (HTTP {response.status_code})")
        if response.status_code >= 400:
            raise RuntimeError(f"{path} HTTP {response.status_code}：{json.dumps(data, ensure_ascii=False)[:200]}")
        if data.get("error"):
            raise RuntimeError(f"{path} failed: {data['error']}")
        return data

    def submit(self, body):
        body = dict(body)
        body.setdefault("model", self.model)
        data = self._post("/v1/api/3d/submit", body)
        if not data.get("id"):
            raise RuntimeError(f"Submit returned no job id: {json.dumps(data, ensure_ascii=False)[:200]}")
        return {"JobId": data["id"], "Status": "WAIT", "official": data}

    def query(self, job_id):
        data = self._post("/v1/api/3d/query", {"model": self.model, "id": job_id})
        status = self.STATUS.get(str(data.get("status", "")).lower(), "RUN")
        return {**data, "Status": status}


class TencentApi:
    """腾讯云 API 3.0 直连（TC3-HMAC-SHA256），与 IDE 网关同一套 action / 参数。

    服务器上没有 CodeBuddy IDE 会话，拿不到临时 token，所以公网部署走这条：
    SecretId / SecretKey 从环境变量读，只在本进程使用，不落盘、不进日志。
    """

    def __init__(self, secret_id, secret_key, region=None,
                 host="ai3d.tencentcloudapi.com", service="ai3d", version="2025-05-13"):
        self.secret_id = secret_id
        self.secret_key = secret_key
        self.region = region or os.environ.get("TENCENTCLOUD_REGION") or "ap-guangzhou"
        self.host = host
        self.service = service
        self.version = version

    def _signature(self, action, payload, timestamp):
        date = time.strftime("%Y-%m-%d", time.gmtime(timestamp))
        content_type = "application/json; charset=utf-8"
        signed_headers = "content-type;host"
        canonical_headers = f"content-type:{content_type}\nhost:{self.host}\n"
        hashed_payload = hashlib.sha256(payload.encode("utf-8")).hexdigest()
        canonical_request = f"POST\n/\n\n{canonical_headers}\n{signed_headers}\n{hashed_payload}"
        scope = f"{date}/{self.service}/tc3_request"
        string_to_sign = "\n".join([
            "TC3-HMAC-SHA256", str(timestamp), scope,
            hashlib.sha256(canonical_request.encode("utf-8")).hexdigest(),
        ])

        def digest(key, message):
            return hmac.new(key, message.encode("utf-8"), hashlib.sha256).digest()

        secret = digest(("TC3" + self.secret_key).encode("utf-8"), date)
        secret = digest(secret, self.service)
        secret = digest(secret, "tc3_request")
        signature = hmac.new(secret, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()
        credential = f"{self.secret_id}/{scope}"
        return (f"TC3-HMAC-SHA256 Credential={credential}, "
                f"SignedHeaders={signed_headers}, Signature={signature}")

    def call(self, action, body):
        payload = json.dumps(body, separators=(",", ":"), ensure_ascii=False)
        timestamp = int(time.time())
        headers = {
            "Authorization": self._signature(action, payload, timestamp),
            "Content-Type": "application/json; charset=utf-8",
            "Host": self.host,
            "X-TC-Action": action,
            "X-TC-Version": self.version,
            "X-TC-Timestamp": str(timestamp),
            "X-TC-Region": self.region,
        }
        response = _session().post(f"https://{self.host}", headers=headers,
                                   data=payload.encode("utf-8"), timeout=60)
        try:
            data = response.json()
        except ValueError:
            raise RuntimeError(f"{action} returned non-JSON (HTTP {response.status_code})")
        result = data.get("Response") or {}
        error = result.get("Error")
        if error:
            raise RuntimeError(f"{action} failed: {error.get('Code')} · {error.get('Message')}")
        return result

    def submit(self, body):
        return self.call("SubmitHunyuanTo3DProJob", body)

    def query(self, job_id):
        return self.call("QueryHunyuanTo3DProJob", {"JobId": job_id})


def provider_order():
    """生成通道偏好：auto = 先 TokenHub，再直连。"""
    want = (os.environ.get("GEN_PROVIDER") or "auto").strip().lower()
    if want not in ("auto", "tencent", "tokenhub"):
        raise RuntimeError("GEN_PROVIDER must be auto / tencent / tokenhub")
    return {"auto": ("tokenhub", "tencent"), "tencent": ("tencent",),
            "tokenhub": ("tokenhub",)}[want]


def gen_tier():
    """极速版（hy-3d-express，默认）还是专业版（hy-3d-3.1）。"""
    tier = (os.environ.get("GEN_TIER") or "express").strip().lower()
    if tier not in ("express", "pro"):
        raise RuntimeError("GEN_TIER must be express / pro")
    return tier


def describe_request():
    """一行描述当前提交参数，日志与界面都用它，避免两处写死。"""
    pbr = "PBR" if pbr_enabled() else "no PBR"
    if gen_tier() == "express":
        return f"Express · image-to-3D · {pbr} · face count set by the cloud"
    faces = DEFAULT_FACE_COUNT
    return f"3.1 · Normal · {pbr} · " + (f"{faces // 1000}k faces" if faces > 0 else "cloud default face count")


def effective_provider():
    """真正会被用到的通道：tokenhub / tencent / 空。"""
    adopt_aliases()
    for source in provider_order():
        if source == "tokenhub" and (os.environ.get("TOKENHUB_API_KEY") or "").strip():
            return "tokenhub"
        if source == "tencent" and (os.environ.get("TENCENTCLOUD_SECRET_ID") or "").strip() \
                and (os.environ.get("TENCENTCLOUD_SECRET_KEY") or "").strip():
            return "tencent"
    return ""


def pick_backend():
    """按 GEN_PROVIDER 选通道；auto 默认 TokenHub，没有再退回直连。"""
    adopt_aliases()
    tier = gen_tier()
    sources = {"tencent": bool((os.environ.get("TENCENTCLOUD_SECRET_ID") or "").strip()
                               and (os.environ.get("TENCENTCLOUD_SECRET_KEY") or "").strip()),
               "tokenhub": bool((os.environ.get("TOKENHUB_API_KEY") or "").strip())}
    wanted = provider_order()
    for source in wanted:
        if not sources[source]:
            continue
        if source == "tokenhub":
            return TokenHubApi(os.environ["TOKENHUB_API_KEY"].strip(),
                               model="hy-3d-express" if tier == "express" else "hy-3d-3.1")
        if tier == "express":
            raise RuntimeError("the direct connection has no express endpoint; use GEN_PROVIDER=tokenhub, or GEN_TIER=pro for the direct pro model")
        return TencentApi(os.environ["TENCENTCLOUD_SECRET_ID"].strip(),
                          os.environ["TENCENTCLOUD_SECRET_KEY"].strip())
    if wanted == ("tokenhub",):
        raise RuntimeError("GEN_PROVIDER=tokenhub but TOKENHUB_API_KEY is missing")
    if wanted == ("tencent",):
        raise RuntimeError("GEN_PROVIDER=tencent but TENCENTCLOUD_SECRET_ID / TENCENTCLOUD_SECRET_KEY is missing")
    raise RuntimeError(MISSING_CREDENTIALS)


def find_glb_url(result):
    """在嵌套结构里找 GLB 地址。

    TokenHub 的 data 数组里 obj 在前、glb 在后，只取第一个 http 地址会拿到 obj，
    下载后再校验 GLB magic 就会失败，所以先按 type / 后缀精确匹配。
    """
    items = result.get("data") if isinstance(result, dict) else None
    if isinstance(items, list):
        for item in items:
            if isinstance(item, dict) and str(item.get("type", "")).lower() == "glb" and item.get("url"):
                return item["url"]
        for item in items:
            url = item.get("url") if isinstance(item, dict) else None
            if isinstance(url, str) and url.split("?")[0].lower().endswith(".glb"):
                return url

    found = []

    def walk(node):
        if isinstance(node, dict):
            for key, value in node.items():
                if isinstance(value, str) and value.startswith("http"):
                    if key.lower() in ("url", "fileurl") and value.split("?")[0].lower().endswith(".glb"):
                        found.append(value)
                else:
                    walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(result)
    return found[0] if found else None


def body_tokenhub(images, face_count, pbr=None):
    """TokenHub 专业版用 snake_case 字段。"""
    import base64

    body = {
        "model": "hy-3d-3.1",
        "image_base64": base64.b64encode(images[0][1]).decode("ascii"),
        "generate_type": "Normal",
    }
    if int(face_count) > 0:
        body["face_count"] = int(face_count)
    if pbr_enabled() if pbr is None else pbr:
        body["enable_pbr"] = True
    return body


def body_express(images, pbr=None):
    """极速版：只接受 image_base64 / prompt 二选一，没有 generate_type 与面数。

    文档：https://cloud.tencent.com/document/product/1823/137175
    """
    import base64

    body = {
        "model": "hy-3d-express",
        "image_base64": base64.b64encode(images[0][1]).decode("ascii"),
        "result_format": "GLB",
    }
    if pbr_enabled() if pbr is None else pbr:
        body["enable_pbr"] = True
    return body


def generate(work, manifest_path, face_count=DEFAULT_FACE_COUNT, resume_job=None,
             poll_interval=5, max_poll=600, emit=None):
    """跑一次完整生成；返回 {status, job_id, glb?}。状态为 PENDING 表示需要再次查询。"""
    say = emit or (lambda **kw: print(json.dumps(kw, ensure_ascii=False), flush=True))
    ensure_network()
    gm = load_helpers()
    work = Path(work).resolve()
    work.mkdir(parents=True, exist_ok=True)
    state_path, result_path, target = work / "job_state.json", work / "result.json", work / "generated.glb"

    state = {}
    if state_path.exists():
        try:
            state = json.loads(state_path.read_text(encoding="utf-8")) or {}
        except json.JSONDecodeError:
            state = {}
    previous = state.get("job_id")
    resume = resume_job or (previous if state.get("status") not in (None, "DONE", "FAIL", "ERROR") else None)
    if resume and previous and resume != previous:
        raise ValueError(f"Directory already holds job {previous}; only that job can be queried")

    backend = pick_backend()
    transport = ("TokenHub · Bearer Key" if isinstance(backend, TokenHubApi)
                 else "Tencent Cloud API direct · TC3")

    if resume:
        say(ev="log", msg=f"Querying existing job {resume}", kind="hi")
        job_id = resume
        body_images = None
    else:
        images, summary = gm.prepare_manifest(Path(manifest_path))
        say(ev="log", msg=(f"Primary image validated {summary['images'][0]['width']}×{summary['images'][0]['height']} "
                           f"PNG·RGBA · {summary['raw_bytes'] // 1024} KB"), kind="ok")
        if gen_tier() == "express":
            body = body_express(images)
        elif isinstance(backend, TokenHubApi):
            body = body_tokenhub(images, face_count)
        else:
            body = _body(summary, images, face_count)
        say(ev="log", msg=f"Submitting to Hunyuan 3D · {describe_request()} · {transport}", kind="hi")
        submit = backend.submit(body)
        job_id = submit.get("JobId")
        if not job_id:
            raise RuntimeError(f"Submit returned no job ID: {json.dumps(submit, ensure_ascii=False)[:300]}")
        state = {"job_id": job_id, "status": "SUBMITTED", "submitted_at": time.strftime("%Y-%m-%dT%H:%M:%S")}
        gm.atomic_json(state_path, state)
        say(ev="log", msg=f"Job submitted {job_id}", kind="ok")

    say(ev="log", msg="Waiting for the cloud (usually 1–5 minutes)")
    deadline, started, last = time.time() + max_poll, time.time(), ""
    status = state.get("status", "SUBMITTED")
    network_fails = 0
    while True:
        try:
            result = backend.query(job_id)
            network_fails = 0
        except SystemExit:
            raise RuntimeError("Cloud query returned an error; the job is kept and can be re-checked later with the same job ID")
        except Exception as exc:  # noqa: BLE001
            # 轮询撞上网络抖动（SSL EOF / 连接被重置）不能judge任务失败：云端的任务还在跑。
            # 之前一次 SSLEOFError 就让整条流水线报错退出，用户看到的是「生成到 32% 然后加载失败」。
            if not _is_network_error(exc):
                raise
            network_fails += 1
            if network_fails >= NETWORK_RETRIES:
                state["status"] = "NETWORK"
                gm.atomic_json(state_path, state)
                say(ev="pending", job_id=job_id, status="NETWORK",
                    msg=f"{network_fails} consecutive query failures ({type(exc).__name__}); will re-check automatically")
                return {"status": "PENDING", "job_id": job_id}
            wait = min(30, 3 * network_fails)
            say(ev="log", msg=f"Query jitter ({type(exc).__name__}), re-checking in {wait}s "
                              f"（{network_fails}/{NETWORK_RETRIES}）")
            time.sleep(wait)
            continue
        status = str(result.get("Status") or result.get("JobStatusCode") or "UNKNOWN").upper()
        code = {"1": "QUEUED", "2": "PROCESSING", "4": "FAIL", "5": "DONE",
                "COMPLETED": "DONE", "FAILED": "FAIL", "QUEUED": "QUEUED",
                "IN_PROGRESS": "PROCESSING", "WAIT": "QUEUED", "RUN": "PROCESSING"}.get(status, status)
        if code != last:
            say(ev="log", msg=f"Cloud status {code} · waited {int(time.time() - (deadline - max_poll))}s")
            last = code
        if code == "DONE":
            break
        if code in ("FAIL", "FAILED"):
            raise RuntimeError(f"Cloud generation failed: {result.get('ErrorMessage') or result.get('JobErrorMsg') or 'FAIL'}")
        if time.time() > deadline:
            state["status"] = code if code not in ("UNKNOWN",) else "RUNNING"
            gm.atomic_json(state_path, state)
            say(ev="pending", job_id=job_id, status=state["status"], msg="Cloud job still running; will re-check automatically")
            return {"status": "PENDING", "job_id": job_id}
        # 每次轮询推一次进度（约 5 分钟爬到 95%），别让进度条停在起点像卡死
        say(ev="cloud_progress", ratio=round(min(0.95, (time.time() - started) / 300), 3))
        time.sleep(poll_interval)

    report = {"job_id": job_id, "status": "DONE", "official_result": gm.redact(result)}
    try:
        url = find_glb_url(result)
        if not url:
            try:
                url = gm.glb_url({"raw_result": result})
            except Exception:  # noqa: BLE001
                url = None
        if not url:
            raise RuntimeError("Response contains no downloadable GLB URL")
        gm.download_glb(url, target, overwrite=False)
    except Exception as exc:  # noqa: BLE001
        report["download_error"] = {"type": type(exc).__name__,
                                    "message": re.sub(r"https?://\S+", "[remote URL hidden]", str(exc))}
        gm.atomic_json(result_path, report)
        raise RuntimeError(f"GLB download failed: {report['download_error']['message']}")
    report["glb"] = str(target)
    state["status"] = "DONE"
    gm.atomic_json(state_path, state)
    gm.atomic_json(result_path, report)
    say(ev="log", msg=f"GLB downloaded and validated {target.stat().st_size // 1024} KB", kind="ok")
    return {"status": "DONE", "job_id": job_id, "glb": str(target)}


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--manifest", required=True)
    cli.add_argument("--work-dir", required=True)
    cli.add_argument("--face-count", type=int, default=DEFAULT_FACE_COUNT)
    cli.add_argument("--resume-job")
    cli.add_argument("--dry-run", action="store_true")
    args = cli.parse_args()
    if args.dry_run:
        gm = load_helpers()
        images, summary = gm.prepare_manifest(Path(args.manifest))
        summary = dict(summary, dry_run=True, transport="Tencent Cloud ai3d · ImageBase64")
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0
    if not has_credentials():
        raise SystemExit(MISSING_CREDENTIALS)
    out = generate(args.work_dir, args.manifest, args.face_count, args.resume_job)
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0 if out["status"] == "DONE" else 3


if __name__ == "__main__":
    sys.exit(main())
