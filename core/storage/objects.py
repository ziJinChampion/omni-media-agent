"""图片对象存储：本地 MinIO（或任意 S3 兼容服务）。

生图接口只返回 base64 字节流，没有可访问的地址，必须先落到这里才能进流水线；
检索到的外链图片保持原始 URL，不重新入库。

未配置 ``OMNI_MINIO_*`` 时 ``get_object_store()`` 返回 ``None``，调用方跳过生图，
保证离线可测试（SPEC §0 Mock 降级约定）。
"""

from __future__ import annotations

import hashlib
import io
import json
import logging
import os
from typing import Protocol, runtime_checkable
from urllib.parse import quote, unquote

logger = logging.getLogger(__name__)

DEFAULT_BUCKET = "omni-media"

CONTENT_TYPE_SUFFIXES = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
}


class ObjectStoreError(RuntimeError):
    """存储读写失败（调用方需降级，不应把底层异常直接抛给流水线）。"""


@runtime_checkable
class ObjectStore(Protocol):
    """图片对象存储协议。"""

    def put(self, key: str, data: bytes, content_type: str) -> str:
        """写入对象并返回可访问的 URL。"""
        ...

    def get(self, key: str) -> bytes:
        """读取对象内容。"""
        ...

    def key_for_url(self, url: str) -> str | None:
        """URL 属于本存储时返回对象 key，否则返回 ``None``。"""
        ...


def suffix_for_content_type(content_type: str) -> str:
    """按 content-type 取扩展名；未知类型统一按 .jpg 处理。"""
    normalized = content_type.split(";", maxsplit=1)[0].strip().lower()
    return CONTENT_TYPE_SUFFIXES.get(normalized, ".jpg")


def object_key(prefix: str, data: bytes, content_type: str) -> str:
    """内容寻址的 key：同一张图重复生成不会在桶里堆副本。"""
    digest = hashlib.sha256(data).hexdigest()[:32]
    return f"{prefix}/{digest}{suffix_for_content_type(content_type)}"


def _public_read_policy(bucket: str) -> str:
    """只放开对象读取。

    素材地址会长期留在历史工单里，用预签名 URL 会到期失效，所以桶设为匿名可读；
    因此不要把任何非公开内容写进这个桶。
    """
    return json.dumps(
        {
            "Version": "2012-10-17",
            "Statement": [
                {
                    "Effect": "Allow",
                    "Principal": {"AWS": ["*"]},
                    "Action": ["s3:GetObject"],
                    "Resource": [f"arn:aws:s3:::{bucket}/*"],
                }
            ],
        }
    )


class MinioObjectStore:
    """MinIO / S3 兼容实现。"""

    def __init__(self, client: object, bucket: str, public_base_url: str) -> None:
        self._client = client
        self._bucket = bucket
        self._public_base_url = public_base_url.rstrip("/")
        self._bucket_ready = False

    @property
    def bucket(self) -> str:
        return self._bucket

    def put(self, key: str, data: bytes, content_type: str) -> str:
        self._ensure_bucket()
        try:
            self._client.put_object(
                self._bucket,
                key,
                io.BytesIO(data),
                length=len(data),
                content_type=content_type,
            )
        except Exception as exc:
            raise ObjectStoreError(f"put {key} failed: {exc}") from exc
        return f"{self._public_base_url}/{self._bucket}/{quote(key)}"

    def get(self, key: str) -> bytes:
        response = None
        try:
            response = self._client.get_object(self._bucket, key)
            return response.read()
        except Exception as exc:
            raise ObjectStoreError(f"get {key} failed: {exc}") from exc
        finally:
            # MinIO 的响应是流式的，不归还连接会把连接池耗光
            if response is not None:
                response.close()
                response.release_conn()

    def key_for_url(self, url: str) -> str | None:
        prefix = f"{self._public_base_url}/{self._bucket}/"
        if not url.startswith(prefix):
            return None
        return unquote(url[len(prefix) :]) or None

    def _ensure_bucket(self) -> None:
        if self._bucket_ready:
            return
        try:
            if not self._client.bucket_exists(self._bucket):
                self._client.make_bucket(self._bucket)
                self._client.set_bucket_policy(
                    self._bucket, _public_read_policy(self._bucket)
                )
                logger.info("created object storage bucket %s", self._bucket)
        except Exception as exc:
            raise ObjectStoreError(f"bucket {self._bucket} unavailable: {exc}") from exc
        self._bucket_ready = True


def _secure_flag() -> bool:
    return os.environ.get("OMNI_MINIO_SECURE", "").strip().lower() in {
        "1",
        "true",
        "yes",
    }


def get_object_store() -> ObjectStore | None:
    """按环境变量构造存储；缺少任一必填项时返回 ``None`` 表示未启用。"""
    endpoint = os.environ.get("OMNI_MINIO_ENDPOINT", "").strip()
    access_key = os.environ.get("OMNI_MINIO_ACCESS_KEY", "").strip()
    secret_key = os.environ.get("OMNI_MINIO_SECRET_KEY", "").strip()
    if not (endpoint and access_key and secret_key):
        logger.info("OMNI_MINIO_* not configured, object storage disabled")
        return None

    from minio import Minio  # 延迟导入：未装依赖的环境仍能导入本模块

    secure = _secure_flag()
    bucket = os.environ.get("OMNI_MINIO_BUCKET", "").strip() or DEFAULT_BUCKET
    public_base_url = os.environ.get("OMNI_MINIO_PUBLIC_BASE_URL", "").strip()
    if not public_base_url:
        public_base_url = f"{'https' if secure else 'http'}://{endpoint}"
    logger.info("Using MinioObjectStore (bucket=%s, secure=%s)", bucket, secure)
    return MinioObjectStore(
        Minio(endpoint, access_key=access_key, secret_key=secret_key, secure=secure),
        bucket=bucket,
        public_base_url=public_base_url,
    )
