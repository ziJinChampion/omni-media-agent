"""Boundary tests for XHS image downloads; no external network is used."""

from __future__ import annotations

from collections.abc import Iterator
import socket

import httpx
import pytest

from core.publishers.xhs_assets import (
    MAX_IMAGE_BYTES,
    MAX_TOTAL_BYTES,
    collect_images,
    download_images,
)
from core.publishers.xhs_errors import XhsAssetDownloadError, XhsDraftValidationError
from core.storage.objects import ObjectStoreError


JPEG = b"\xff\xd8\xff\xe0jpeg-data"
STORE_BASE = "http://127.0.0.1:9000/omni-media"


class FakeStore:
    """自有对象存储：地址是回环 http，正是 download_images 会拒绝的形式。"""

    def __init__(self, objects: dict[str, bytes]) -> None:
        self._objects = objects
        self.reads: list[str] = []

    def put(self, key: str, data: bytes, content_type: str) -> str:
        raise NotImplementedError

    def get(self, key: str) -> bytes:
        self.reads.append(key)
        try:
            return self._objects[key]
        except KeyError:
            raise ObjectStoreError(key) from None

    def key_for_url(self, url: str) -> str | None:
        prefix = f"{STORE_BASE}/"
        return url[len(prefix) :] if url.startswith(prefix) else None


@pytest.fixture(autouse=True)
def public_dns(monkeypatch):
    """Keep asset tests deterministic while the downloader validates DNS."""

    def resolve(host: str, port: int, *_: object, **__: object):
        return [
            (
                socket.AF_INET,
                socket.SOCK_STREAM,
                socket.IPPROTO_TCP,
                "",
                ("93.184.216.34", port),
            )
        ]

    monkeypatch.setattr(socket, "getaddrinfo", resolve)


class FakeResponse:
    def __init__(
        self,
        *,
        content_type: str = "image/jpeg",
        chunks: list[bytes] | None = None,
        error: Exception | None = None,
        status_code: int = 200,
        location: str | None = None,
    ) -> None:
        self.headers = {"content-type": content_type}
        if location is not None:
            self.headers["location"] = location
        self._chunks = chunks or [JPEG]
        self._error = error
        self.status_code = status_code

    def raise_for_status(self) -> None:
        if self._error is not None:
            raise self._error

    def iter_bytes(self) -> Iterator[bytes]:
        yield from self._chunks


class FakeStream:
    def __init__(self, response: FakeResponse) -> None:
        self._response = response

    def __enter__(self) -> FakeResponse:
        return self._response

    def __exit__(self, *_: object) -> None:
        return None


class FakeClient:
    def __init__(self, responses: list[FakeResponse]) -> None:
        self._responses = iter(responses)
        self.urls: list[str] = []
        self.follow_redirects: list[bool] = []

    def stream(
        self, method: str, url: str, *, follow_redirects: bool = True
    ) -> FakeStream:
        assert method == "GET"
        self.urls.append(url)
        self.follow_redirects.append(follow_redirects)
        return FakeStream(next(self._responses))


def test_download_images_rejects_invalid_count(tmp_path) -> None:
    """A draft with no images must not reach the browser publisher."""
    with pytest.raises(XhsDraftValidationError, match="1–9"):
        download_images([], tmp_path)


def test_download_images_rejects_non_https_remote_url(tmp_path) -> None:
    """Plain HTTP is allowed only for local deterministic test servers."""
    with pytest.raises(XhsDraftValidationError, match="HTTPS"):
        download_images(["http://example.com/a.jpg"], tmp_path)


def test_download_images_rejects_loopback_http_without_explicit_opt_in(tmp_path) -> None:
    """Local HTTP is disabled in production calls as well as remote HTTP."""
    with pytest.raises(XhsDraftValidationError):
        download_images(
            ["http://127.0.0.1:8080/a.jpg"], tmp_path, FakeClient([FakeResponse()])
        )


@pytest.mark.parametrize(
    "source",
    [
        "https://127.0.0.1/a.jpg",
        "https://10.0.0.8/a.jpg",
        "https://[::1]/a.jpg",
    ],
    ids=("loopback", "rfc1918", "ipv6_loopback"),
)
def test_download_images_rejects_private_https_literals(tmp_path, source) -> None:
    """HTTPS must not make loopback or private destinations safe to fetch."""
    with pytest.raises(XhsDraftValidationError):
        download_images([source], tmp_path, FakeClient([FakeResponse()]))


def test_download_images_rejects_hostname_resolving_to_private_address(
    monkeypatch, tmp_path
) -> None:
    """A public-looking hostname cannot hide an RFC1918 address behind DNS."""

    def private_dns(host: str, port: int, *_: object, **__: object):
        assert host == "images.example"
        return [
            (
                socket.AF_INET,
                socket.SOCK_STREAM,
                socket.IPPROTO_TCP,
                "",
                ("10.0.0.8", port),
            )
        ]

    monkeypatch.setattr(socket, "getaddrinfo", private_dns)

    with pytest.raises(XhsDraftValidationError):
        download_images(
            ["https://images.example/a.jpg"], tmp_path, FakeClient([FakeResponse()])
        )


def test_download_images_accepts_opted_in_loopback_jpeg(tmp_path) -> None:
    """Tests can explicitly opt into loopback HTTP without weakening production."""
    paths = download_images(
        ["http://127.0.0.1:8080/a.jpg"],
        tmp_path,
        FakeClient([FakeResponse()]),
        allow_http_loopback=True,
    )

    assert len(paths) == 1
    assert paths[0].name == "image-1.jpg"
    assert paths[0].read_bytes().startswith(b"\xff\xd8")


def test_collect_images_reads_our_own_bucket_without_an_http_download(tmp_path) -> None:
    """本地 MinIO 是回环 http，只能走存储客户端，不能靠放宽 SSRF 校验。"""
    store = FakeStore({"generated/abc.jpg": JPEG})
    client = FakeClient([])

    paths = collect_images(
        [f"{STORE_BASE}/generated/abc.jpg"], tmp_path, store=store, client=client
    )

    assert [path.read_bytes() for path in paths] == [JPEG]
    assert store.reads == ["generated/abc.jpg"]
    assert client.urls == []  # 自有对象没有发出任何 HTTP 请求


def test_collect_images_keeps_the_draft_image_order_when_mixing_sources(tmp_path) -> None:
    """配图顺序就是发布顺序，混用检索图与生成图不能打乱它。"""
    store = FakeStore({"generated/second.jpg": b"\xff\xd8\xff\xe0generated"})
    client = FakeClient([FakeResponse(), FakeResponse()])

    paths = collect_images(
        [
            "https://images.example/first.jpg",
            f"{STORE_BASE}/generated/second.jpg",
            "https://images.example/third.jpg",
        ],
        tmp_path,
        store=store,
        client=client,
    )

    assert [path.read_bytes() for path in paths] == [JPEG, b"\xff\xd8\xff\xe0generated", JPEG]
    assert client.urls == [
        "https://images.example/first.jpg",
        "https://images.example/third.jpg",
    ]


def test_collect_images_rejects_a_stored_object_that_is_not_an_image(tmp_path) -> None:
    """自有存储也要验真实格式：损坏的对象不能被当成配图交给浏览器。"""
    store = FakeStore({"generated/broken.jpg": b"not-an-image"})

    with pytest.raises(XhsAssetDownloadError):
        collect_images([f"{STORE_BASE}/generated/broken.jpg"], tmp_path, store=store)


def test_collect_images_maps_a_missing_stored_object_to_an_asset_error(tmp_path) -> None:
    store = FakeStore({})

    with pytest.raises(XhsAssetDownloadError):
        collect_images([f"{STORE_BASE}/generated/gone.jpg"], tmp_path, store=store)


def test_collect_images_keeps_the_one_to_nine_image_boundary(tmp_path) -> None:
    with pytest.raises(XhsDraftValidationError, match="1–9"):
        collect_images([], tmp_path, store=FakeStore({}))


def test_download_images_rejects_unsupported_mime_type(tmp_path) -> None:
    """An image-looking URL cannot bypass the supported format boundary."""
    with pytest.raises(XhsAssetDownloadError):
        download_images(
            ["https://images.example/a.gif"],
            tmp_path,
            FakeClient([FakeResponse(content_type="image/gif")]),
        )


def test_download_images_rejects_a_file_over_twenty_mebibytes(tmp_path) -> None:
    """A single oversize response is stopped before it becomes a publish asset."""
    too_large = JPEG + b"x" * (MAX_IMAGE_BYTES - len(JPEG) + 1)

    with pytest.raises(XhsAssetDownloadError):
        download_images(
            ["https://images.example/a.jpg"],
            tmp_path,
            FakeClient([FakeResponse(chunks=[too_large])]),
        )

    assert list(tmp_path.iterdir()) == []


def test_download_images_rejects_total_over_one_hundred_mebibytes(tmp_path) -> None:
    """Several individually valid files cannot exceed the job-level cap."""
    one_image = JPEG + b"x" * (MAX_IMAGE_BYTES - len(JPEG) - 1)
    urls = [f"https://images.example/{index}.jpg" for index in range(6)]

    with pytest.raises(XhsAssetDownloadError):
        download_images(
            urls,
            tmp_path,
            FakeClient([FakeResponse(chunks=[one_image]) for _ in urls]),
        )

    assert list(tmp_path.iterdir()) == []
    assert 5 * len(one_image) < MAX_TOTAL_BYTES < 6 * len(one_image)


def test_download_images_configures_owned_client_with_thirty_second_timeout(
    monkeypatch, tmp_path
) -> None:
    """Default transport disables proxy DNS and pins each validated hostname."""
    captured: dict[str, object] = {}

    class OwnedClient(FakeClient):
        def __init__(self, **kwargs: object) -> None:
            captured.update(kwargs)
            super().__init__([FakeResponse()])

        def __enter__(self) -> "OwnedClient":
            return self

        def __exit__(self, *_: object) -> None:
            return None

    monkeypatch.setattr("core.publishers.xhs_assets.httpx.Client", OwnedClient)

    download_images(["https://images.example/a.jpg"], tmp_path)

    from core.publishers.xhs_assets import _PinnedHTTPTransport

    assert captured["timeout"] == 30
    assert captured["follow_redirects"] is False
    assert captured["trust_env"] is False
    assert isinstance(captured["transport"], _PinnedHTTPTransport)


def test_download_images_rejects_http_private_redirect_before_second_request(tmp_path) -> None:
    """A redirect cannot pivot a permitted HTTPS URL into a private HTTP target."""
    client = FakeClient(
        [FakeResponse(status_code=302, location="http://127.0.0.1:8080/secret.jpg")]
    )

    with pytest.raises(XhsDraftValidationError):
        download_images(["https://images.example/a.jpg"], tmp_path, client)

    assert client.urls == ["https://images.example/a.jpg"]
    assert list(tmp_path.iterdir()) == []


def test_download_images_validates_each_redirect_and_follows_https_hops(tmp_path) -> None:
    """A safe CDN redirect works only after its destination passes URL policy."""
    client = FakeClient(
        [
            FakeResponse(status_code=302, location="https://cdn.example/a.jpg"),
            FakeResponse(),
        ]
    )

    paths = download_images(["https://images.example/a.jpg"], tmp_path, client)

    assert client.urls == ["https://images.example/a.jpg", "https://cdn.example/a.jpg"]
    assert client.follow_redirects == [False, False]
    assert paths[0].read_bytes() == JPEG


def test_download_images_rejects_redirect_hostname_resolving_to_private_address(
    monkeypatch, tmp_path
) -> None:
    """Every redirect hop needs a fresh public-address DNS validation."""

    def dns_with_private_redirect(host: str, port: int, *_: object, **__: object):
        address = "93.184.216.34" if host == "images.example" else "192.168.1.5"
        return [
            (
                socket.AF_INET,
                socket.SOCK_STREAM,
                socket.IPPROTO_TCP,
                "",
                (address, port),
            )
        ]

    monkeypatch.setattr(socket, "getaddrinfo", dns_with_private_redirect)
    client = FakeClient(
        [
            FakeResponse(status_code=302, location="https://private.example/a.jpg"),
            FakeResponse(),
        ]
    )

    with pytest.raises(XhsDraftValidationError):
        download_images(["https://images.example/a.jpg"], tmp_path, client)

    assert client.urls == ["https://images.example/a.jpg"]


def test_pinned_backend_connects_to_the_validated_address_without_new_dns_lookup(
    monkeypatch,
) -> None:
    """A rebinding DNS answer cannot change the address used by the TCP connection."""
    from core.publishers.xhs_assets import _PinnedNetworkBackend

    sentinel = object()

    class RecordingBackend:
        def __init__(self) -> None:
            self.destinations: list[tuple[str, int]] = []

        def connect_tcp(self, host: str, port: int, **_: object):
            self.destinations.append((host, port))
            return sentinel

    def rebinding_dns(*_: object, **__: object):
        raise AssertionError("connection must use the already-pinned address")

    monkeypatch.setattr(socket, "getaddrinfo", rebinding_dns)
    delegate = RecordingBackend()
    backend = _PinnedNetworkBackend({"images.example": ("93.184.216.34",)}, delegate)

    assert backend.connect_tcp("images.example", 443) is sentinel
    assert delegate.destinations == [("93.184.216.34", 443)]


def test_download_images_rejects_loopback_redirect_without_explicit_opt_in(tmp_path) -> None:
    """The local-development exception is enforced for every redirect hop."""
    client = FakeClient(
        [FakeResponse(status_code=302, location="http://127.0.0.1:8080/a.jpg")]
    )

    with pytest.raises(XhsDraftValidationError):
        download_images(["https://images.example/a.jpg"], tmp_path, client)

    assert client.urls == ["https://images.example/a.jpg"]


def test_download_images_cleans_partial_files_when_a_stream_fails(tmp_path) -> None:
    """Failures leave neither a .part file nor a misleading completed image."""
    failing = FakeResponse(chunks=[JPEG, b"x" * MAX_IMAGE_BYTES])

    with pytest.raises(XhsAssetDownloadError):
        download_images(
            ["https://images.example/a.jpg"], tmp_path, FakeClient([failing])
        )

    assert list(tmp_path.iterdir()) == []


def test_download_errors_do_not_expose_source_query_tokens(tmp_path) -> None:
    """External URLs can contain credentials and are never copied into safe errors."""
    token = "xhs-secret-query-token"
    source = f"https://images.example/a.jpg?token={token}"
    request = httpx.Request("GET", source)
    error = httpx.HTTPStatusError("upstream failed", request=request, response=httpx.Response(500))

    with pytest.raises(XhsAssetDownloadError) as raised:
        download_images([source], tmp_path, FakeClient([FakeResponse(error=error)]))

    assert token not in raised.value.safe_message
    assert token not in str(raised.value)


def test_typed_safe_messages_ignore_constructor_text_and_tokens() -> None:
    """No caller-supplied text can enter the operator-facing safe message."""
    token = "xhs-secret-query-token"

    error = XhsAssetDownloadError(f"https://images.example/a.jpg?token={token}")

    assert error.safe_message == XhsAssetDownloadError.default_safe_message
    assert token not in error.safe_message
    assert token not in str(error)
