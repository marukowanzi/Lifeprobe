#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""腾讯云 COS 最小上传实现：只用标准库，不引入 cos-python-sdk。

模型文件动辄十几 MB、天天空增加，放在轻量服务器上会被 2 Mbps 出网带宽卡死；
放 COS 后带宽独立，前端直接按 URL 加载，服务器只负责几 KB 的 catalog.json。

把模型上到 COS 之前，记得在存储桶里配好跨域（否则浏览器会拦）：
    安全管理 → 跨域访问 CORS → 来源 * / 方法 GET,HEAD / Allow-Headers * / Expose-Headers ETag

凭证只从环境变量读，不落盘、不打日志：
    COS_SECRET_ID / COS_SECRET_KEY / COS_BUCKET / COS_REGION
"""
import hashlib
import hmac
import os
import time
import urllib.error
import urllib.parse
import urllib.request

DEFAULT_REGION = "ap-beijing"
CACHE_CONTROL = "public, max-age=604800"   # 文件名带 job id，内容不变，可以长缓存


class CosError(RuntimeError):
    pass


def config():
    """从环境变量读配置；缺一个就明确报出来，别让人debug半天。"""
    secret_id = (os.environ.get("COS_SECRET_ID") or "").strip()
    secret_key = (os.environ.get("COS_SECRET_KEY") or "").strip()
    bucket = (os.environ.get("COS_BUCKET") or "").strip()
    region = (os.environ.get("COS_REGION") or DEFAULT_REGION).strip()
    missing = [name for name, value in
               (("COS_SECRET_ID", secret_id), ("COS_SECRET_KEY", secret_key), ("COS_BUCKET", bucket))
               if not value]
    if missing:
        raise CosError("missing environment variables: " + "、".join(missing))
    return {"secret_id": secret_id, "secret_key": secret_key, "bucket": bucket, "region": region}


def public_url(bucket, region, key):
    return f"https://{bucket}.cos.{region}.myqcloud.com/{key}"


# macOS 上 urllib 会自动读系统代理。Clash / Surge 这类代理一旦没在跑，
# 就会变成「连不上 COS：[Errno 61] Connection refused」。COS 走直连，
# 这里显式绕开系统代理，不受本机代理开关影响。
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _authorization(secret_id, secret_key, method, path, host, expire=900):
    """COS XML API 的 q-sign 签名（sha1），头只签 host。"""
    now = int(time.time())
    key_time = f"{now};{now + expire}"
    sign_key = hmac.new(secret_key.encode(), key_time.encode(), hashlib.sha1).hexdigest()
    http_string = f"{method.lower()}\n{path}\n\nhost={host}\n"
    string_to_sign = "sha1\n" + key_time + "\n" + hashlib.sha1(http_string.encode()).hexdigest() + "\n"
    signature = hmac.new(sign_key.encode(), string_to_sign.encode(), hashlib.sha1).hexdigest()
    return (f"q-sign-algorithm=sha1&q-ak={secret_id}&q-sign-time={key_time}"
            f"&q-key-time={key_time}&q-header-list=host&q-url-param-list=&q-signature={signature}")


def put_file(local_path, key, content_type="application/octet-stream", cache_control=CACHE_CONTROL):
    """上传一个文件，返回它的公网 URL。"""
    cfg = config()
    host = f"{cfg['bucket']}.cos.{cfg['region']}.myqcloud.com"
    path = "/" + urllib.parse.quote(key, safe="/-_.~")
    url = f"https://{host}{path}"

    with open(local_path, "rb") as handle:
        data = handle.read()

    request = urllib.request.Request(url, data=data, method="PUT")
    request.add_header("Authorization",
                       _authorization(cfg["secret_id"], cfg["secret_key"], "PUT", path, host))
    request.add_header("Content-Type", content_type)
    request.add_header("Cache-Control", cache_control)
    request.add_header("Content-Length", str(len(data)))

    try:
        with _OPENER.open(request, timeout=180) as response:
            if response.status not in (200, 201, 204):
                raise CosError(f"upload failed: HTTP {response.status}")
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")[:300]
        raise CosError(f"upload {key} failed: HTTP {exc.code} {body}") from None
    except urllib.error.URLError as exc:
        raise CosError(f"cannot reach COS: {exc.reason}") from None

    return public_url(cfg["bucket"], cfg["region"], key)


CONTENT_TYPES = {
    ".glb": "model/gltf-binary",
    ".json": "application/json",
    # 抠图要能被 <img> 解码后再画进 canvas 采样
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
}


def content_type_for(path):
    suffix = os.path.splitext(str(path))[1].lower()
    return CONTENT_TYPES.get(suffix, "application/octet-stream")


def upload(paths, prefix="models/", cache_control=CACHE_CONTROL):
    """批量上传，返回 {原文件名: 公网 URL}。"""
    out = {}
    for path in paths:
        if not path:
            continue
        key = f"{prefix}{os.path.basename(str(path))}"
        out[path.name] = put_file(path, key, content_type_for(path), cache_control)
    return out


def delete(key):
    """删除一个对象（DELETE Object）；404 视为已删除。"""
    cfg = config()
    host = f"{cfg['bucket']}.cos.{cfg['region']}.myqcloud.com"
    path = "/" + urllib.parse.quote(key, safe="/-_.~")
    url = f"https://{host}{path}"

    request = urllib.request.Request(url, method="DELETE")
    request.add_header("Authorization",
                       _authorization(cfg["secret_id"], cfg["secret_key"], "DELETE", path, host))

    try:
        with _OPENER.open(request, timeout=60) as response:
            if response.status not in (200, 204):
                raise CosError(f"delete failed: HTTP {response.status}")
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return
        body = exc.read().decode("utf-8", "replace")[:300]
        raise CosError(f"delete {key} failed: HTTP {exc.code} {body}") from None
    except urllib.error.URLError as exc:
        raise CosError(f"cannot reach COS: {exc.reason}") from None
