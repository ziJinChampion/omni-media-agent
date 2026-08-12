"""对象存储测试：不连真实 MinIO，只校验读写契约与 URL 映射。"""

from __future__ import annotations

import json

import pytest

from core.storage.objects import (
    MinioObjectStore,
    ObjectStoreError,
    get_object_store,
    object_key,
)

JPEG = b"\xff\xd8\xff\xe0jpeg-data"


class FakeMinio:
    """记录调用的 MinIO 客户端替身。"""

    def __init__(self, *, existing_bucket: bool = False) -> None:
        self.objects: dict[str, tuple[bytes, str]] = {}
        self.made_buckets: list[str] = []
        self.policies: dict[str, str] = {}
        self._bucket_exists = existing_bucket
        self.released = 0

    def bucket_exists(self, bucket: str) -> bool:
        return self._bucket_exists

    def make_bucket(self, bucket: str) -> None:
        self.made_buckets.append(bucket)
        self._bucket_exists = True

    def set_bucket_policy(self, bucket: str, policy: str) -> None:
        self.policies[bucket] = policy

    def put_object(self, bucket, key, data, length, content_type):  # noqa: ANN001
        self.objects[key] = (data.read(length), content_type)

    def get_object(self, bucket: str, key: str) -> "FakeResponse":
        if key not in self.objects:
            raise KeyError(key)
        return FakeResponse(self.objects[key][0], self)


class FakeResponse:
    def __init__(self, data: bytes, owner: FakeMinio) -> None:
        self._data = data
        self._owner = owner

    def read(self) -> bytes:
        return self._data

    def close(self) -> None:
        return None

    def release_conn(self) -> None:
        self._owner.released += 1


def _store(client: FakeMinio) -> MinioObjectStore:
    return MinioObjectStore(
        client, bucket="omni-media", public_base_url="http://localhost:9000"
    )


def test_put_returns_a_stable_public_url() -> None:
    client = FakeMinio(existing_bucket=True)

    url = _store(client).put("generated/a.jpg", JPEG, "image/jpeg")

    assert url == "http://localhost:9000/omni-media/generated/a.jpg"
    assert client.objects["generated/a.jpg"] == (JPEG, "image/jpeg")


def test_first_write_creates_the_bucket_as_publicly_readable() -> None:
    """素材地址长期留在历史工单里，用会过期的预签名 URL 会让旧工单裂图。"""
    client = FakeMinio()
    store = _store(client)

    store.put("generated/a.jpg", JPEG, "image/jpeg")
    store.put("generated/b.jpg", JPEG, "image/jpeg")

    assert client.made_buckets == ["omni-media"]  # 第二次不再重复建桶
    policy = json.loads(client.policies["omni-media"])
    statement = policy["Statement"][0]
    assert statement["Action"] == ["s3:GetObject"]
    assert statement["Resource"] == ["arn:aws:s3:::omni-media/*"]


def test_get_releases_the_pooled_connection() -> None:
    """MinIO 的响应是流式的，不归还连接会把连接池耗光。"""
    client = FakeMinio(existing_bucket=True)
    store = _store(client)
    store.put("generated/a.jpg", JPEG, "image/jpeg")

    assert store.get("generated/a.jpg") == JPEG
    assert client.released == 1


def test_read_and_write_failures_surface_as_store_errors() -> None:
    client = FakeMinio(existing_bucket=True)

    with pytest.raises(ObjectStoreError):
        _store(client).get("generated/missing.jpg")


def test_key_for_url_only_claims_our_own_bucket() -> None:
    store = _store(FakeMinio(existing_bucket=True))

    assert store.key_for_url("http://localhost:9000/omni-media/generated/a.jpg") == (
        "generated/a.jpg"
    )
    assert store.key_for_url("https://images.example/cat.jpg") is None
    assert store.key_for_url("http://localhost:9000/other-bucket/a.jpg") is None


def test_key_for_url_round_trips_a_quoted_key() -> None:
    store = _store(FakeMinio(existing_bucket=True))

    url = store.put("generated/深海 1.jpg", JPEG, "image/jpeg")

    assert store.key_for_url(url) == "generated/深海 1.jpg"


def test_object_key_is_content_addressed() -> None:
    """同一张图重复生成不该在桶里堆副本。"""
    assert object_key("generated", JPEG, "image/jpeg") == object_key(
        "generated", JPEG, "image/jpeg"
    )
    assert object_key("generated", JPEG, "image/jpeg").endswith(".jpg")
    assert object_key("generated", JPEG, "image/png").endswith(".png")
    assert object_key("generated", b"other", "image/jpeg") != object_key(
        "generated", JPEG, "image/jpeg"
    )


def test_get_object_store_is_disabled_until_minio_is_configured(monkeypatch) -> None:
    monkeypatch.setenv("OMNI_MINIO_ENDPOINT", "")

    assert get_object_store() is None


def test_get_object_store_derives_the_public_base_url_from_the_endpoint(
    monkeypatch,
) -> None:
    monkeypatch.setenv("OMNI_MINIO_ENDPOINT", "localhost:9000")
    monkeypatch.setenv("OMNI_MINIO_ACCESS_KEY", "omni")
    monkeypatch.setenv("OMNI_MINIO_SECRET_KEY", "omni_local_secret")
    monkeypatch.setenv("OMNI_MINIO_BUCKET", "omni-media")
    monkeypatch.setenv("OMNI_MINIO_PUBLIC_BASE_URL", "")
    monkeypatch.setenv("OMNI_MINIO_SECURE", "false")

    store = get_object_store()

    assert isinstance(store, MinioObjectStore)
    assert store.key_for_url("http://localhost:9000/omni-media/a.jpg") == "a.jpg"
