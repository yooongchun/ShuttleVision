"""Sync local inference weights through an Alibaba Cloud OSS bucket.

Credentials are read only from environment variables or the ignored
``local.json`` file.  The bucket stores the actual runtime artifacts plus a
SHA-256 manifest; ``--setup`` downloads and verifies the manifest first and
falls back to the original upstream URLs when OSS is not configured or fails.
"""

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil

from .. import runtime_paths as paths

MANIFEST_SCHEMA = 1
DEFAULT_PREFIX = "shuttlevision/models"
MANIFEST_NAME = "model-manifest.json"
# Only runtime artifacts are synced. Raw checkpoints, zip archives and the
# 130 MB upstream TrackNet checkpoint are intentionally not published.
ARTIFACTS = (
    "tracknet3_cpu.onnx",
    "yolov8n-pose/model.onnx",
    "huji/singles/model.ncnn.param",
    "huji/singles/model.ncnn.bin",
    "huji/singles/metadata.yaml",
    "huji/doubles/model.ncnn.param",
    "huji/doubles/model.ncnn.bin",
    "huji/doubles/metadata.yaml",
    "inpaintnet_cpu.onnx",
    "inpaintnet.sha256",
)

_ENV_KEYS = {
    "endpoint": ("SHUTTLE_OSS_ENDPOINT", "ALIBABA_CLOUD_OSS_ENDPOINT"),
    "bucket": ("SHUTTLE_OSS_BUCKET", "ALIBABA_CLOUD_OSS_BUCKET"),
    "access_key_id": (
        "SHUTTLE_OSS_ACCESS_KEY_ID",
        "ALIBABA_CLOUD_ACCESS_KEY_ID",
    ),
    "access_key_secret": (
        "SHUTTLE_OSS_ACCESS_KEY_SECRET",
        "ALIBABA_CLOUD_ACCESS_KEY_SECRET",
    ),
    "security_token": ("SHUTTLE_OSS_SECURITY_TOKEN", "ALIBABA_CLOUD_SECURITY_TOKEN"),
    "prefix": ("SHUTTLE_OSS_PREFIX",),
}
_LOCAL_KEYS = ("endpoint", "bucket", "access_key_id", "access_key_secret", "security_token", "prefix")


def _sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _pick(name):
    for key in _ENV_KEYS[name]:
        value = os.getenv(key)
        if value:
            return value.strip()
    local = paths.LOCAL.get("oss", {}) if isinstance(paths.LOCAL, dict) else {}
    if isinstance(local, dict):
        value = local.get(name)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def load_config():
    """Return OSS settings or None. Raises for an incomplete explicit config."""
    values = {name: _pick(name) for name in _ENV_KEYS}
    required = ("endpoint", "bucket", "access_key_id", "access_key_secret")
    if not any(values[name] for name in required):
        return None
    missing = [name for name in required if not values[name]]
    if missing:
        raise ValueError("OSS 配置不完整，缺少：" + ", ".join(missing))
    values["prefix"] = (values.get("prefix") or DEFAULT_PREFIX).strip("/")
    return values


def configured():
    try:
        return load_config() is not None
    except ValueError:
        return False


def _key(prefix, relative):
    return f"{prefix.strip('/')}/{relative}" if prefix.strip("/") else relative


def manifest_key(config):
    return _key(config["prefix"], MANIFEST_NAME)


def _bucket(config):
    try:
        import oss2
    except ImportError as exc:
        raise RuntimeError("未安装 oss2，请先运行 --setup 或 pip install oss2") from exc
    endpoint = config["endpoint"]
    if not endpoint.startswith(("http://", "https://")):
        endpoint = "https://" + endpoint
    if config.get("security_token"):
        auth = oss2.StsAuth(
            config["access_key_id"],
            config["access_key_secret"],
            config["security_token"],
        )
    else:
        auth = oss2.Auth(config["access_key_id"], config["access_key_secret"])
    return oss2.Bucket(auth, endpoint, config["bucket"])


def local_manifest(report=lambda _: None):
    """Collect available runtime artifacts and their stable integrity metadata."""
    entries = []
    for relative in ARTIFACTS:
        path = Path(paths.MODELS) / relative
        if not path.is_file():
            report(f"跳过不存在的模型文件: {relative}")
            continue
        entries.append(
            dict(
                path=relative,
                size=path.stat().st_size,
                sha256=_sha256(path),
            )
        )
    return entries


def _validate_manifest(payload):
    if not isinstance(payload, dict) or payload.get("schema") != MANIFEST_SCHEMA:
        raise ValueError("OSS 模型清单版本无效")
    models = payload.get("models")
    if not isinstance(models, list) or not models:
        raise ValueError("OSS 模型清单为空")
    entries = []
    seen = set()
    for item in models:
        if not isinstance(item, dict):
            raise ValueError("OSS 模型清单条目无效")
        relative = item.get("path")
        if relative not in ARTIFACTS or relative in seen:
            raise ValueError(f"OSS 模型清单包含不允许或重复的路径：{relative}")
        digest = item.get("sha256")
        size = item.get("size")
        if (
            not isinstance(digest, str)
            or len(digest) != 64
            or any(ch not in "0123456789abcdefABCDEF" for ch in digest)
            or type(size) is not int
            or size <= 0
        ):
            raise ValueError(f"OSS 模型清单校验信息无效：{relative}")
        seen.add(relative)
        entries.append(dict(path=relative, size=size, sha256=digest.lower()))
    return entries


def _download_object(bucket, key, dest):
    response = bucket.get_object(key)
    try:
        with dest.open("wb") as stream:
            while True:
                block = response.read(1024 * 1024)
                if not block:
                    break
                stream.write(block)
    finally:
        close = getattr(response, "close", None)
        if callable(close):
            close()


def download_models(report=lambda _: None):
    """Download and verify the OSS manifest. Returns True when OSS was used.

    A missing configuration is not an error; callers continue with upstream
    URLs. Any OSS, manifest or checksum error is raised for the caller to report
    and fall back from.
    """
    config = load_config()
    if config is None:
        return False
    bucket = _bucket(config)
    response = bucket.get_object(manifest_key(config))
    try:
        raw = response.read(1024 * 1024 + 1)
    finally:
        close = getattr(response, "close", None)
        if callable(close):
            close()
    if not isinstance(raw, (bytes, bytearray)) or len(raw) > 1024 * 1024:
        raise ValueError("OSS 模型清单过大或无法读取")
    entries = _validate_manifest(json.loads(raw.decode("utf8")))
    ok = True
    for item in entries:
        relative = item["path"]
        dest = Path(paths.MODELS) / relative
        dest.parent.mkdir(parents=True, exist_ok=True)
        if (
            dest.is_file()
            and dest.stat().st_size == item["size"]
            and _sha256(dest) == item["sha256"]
        ):
            report(f"已存在: {relative}")
            continue
        tmp = dest.with_suffix(dest.suffix + ".part")
        report(f"从 OSS 下载 {relative} ...")
        try:
            _download_object(bucket, _key(config["prefix"], relative), tmp)
            if tmp.stat().st_size != item["size"] or _sha256(tmp) != item["sha256"]:
                raise ValueError("大小或 SHA-256 校验失败")
            tmp.replace(dest)
            report(f"  OSS 校验通过: {relative}")
        except Exception as exc:
            tmp.unlink(missing_ok=True)
            ok = False
            report(f"  下载失败: {exc}")
    if not ok:
        raise ValueError("部分 OSS 模型下载或校验失败，详见上方日志")
    report("OSS 模型仓库同步完成")
    return True


def upload_models(report=lambda _: None):
    """Upload local runtime models and write the checksum manifest to OSS."""
    config = load_config()
    if config is None:
        raise ValueError(
            "未配置 OSS。请设置 SHUTTLE_OSS_* 环境变量或 local.json 的 oss 配置"
        )
    bucket = _bucket(config)
    entries = local_manifest(report)
    if not entries:
        raise ValueError("本地没有可上传的模型文件")
    total = 0
    for item in entries:
        relative = item["path"]
        path = Path(paths.MODELS) / relative
        total += item["size"]
        report(f"上传 {relative} ({item['size'] / 1024**2:.1f} MB) ...")
        bucket.put_object_from_file(_key(config["prefix"], relative), str(path))
    payload = dict(
        schema=MANIFEST_SCHEMA,
        generated_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        prefix=config["prefix"],
        models=entries,
    )
    bucket.put_object(
        manifest_key(config),
        json.dumps(payload, ensure_ascii=False, indent=2).encode("utf8"),
        headers={"Content-Type": "application/json; charset=utf-8"},
    )
    report(
        f"已上传 {len(entries)} 个模型文件（{total / 1024**2:.1f} MB）"
        f"及清单到 OSS: {manifest_key(config)}"
    )
    return True
