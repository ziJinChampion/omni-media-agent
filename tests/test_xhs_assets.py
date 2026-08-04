"""Boundary tests for XHS image downloads; no external network is used."""

from __future__ import annotations

from collections.abc import Iterator

import httpx
import pytest

from core.publishers.xhs_assets import (
    MAX_IMAGE_BYTES,
    MAX_TOTAL_BYTES,
    download_images,
)
from core.publishers.xhs_errors import XhsAssetDownloadError, XhsDraftValidationError


JPEG = b"\xff\xd8\xff\xe0jpeg-data"


class FakeResponse:
    def __init__(
        self,
        *,
        content_type: str = "image/jpeg",
        chunks: list[bytes] | None = None,
        error: Exception | None = None,
    ) -> None:
        self.headers = {"content-type": content_type}
        self._chunks = chunks or [JPEG]
        self._error = error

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

    def stream(self, method: str, url: str) -> FakeStream:
        assert method == "GET"
        assert url.startswith("https://") or url.startswith("http://127.0.0.1")
        return FakeStream(next(self._responses))


def test_download_images_rejects_invalid_count(tmp_path) -> None:
    """A draft with no images must not reach the browser publisher."""
    with pytest.raises(XhsDraftValidationError, match="1–9"):
        download_images([], tmp_path)


def test_download_images_rejects_non_https_remote_url(tmp_path) -> None:
    """Plain HTTP is allowed only for local deterministic test servers."""
    with pytest.raises(XhsDraftValidationError, match="HTTPS"):
        download_images(["http://example.com/a.jpg"], tmp_path)


def test_download_images_accepts_loopback_jpeg(tmp_path) -> None:
    """Loopback HTTP remains usable for tests and local development fixtures."""
    paths = download_images(
        ["http://127.0.0.1:8080/a.jpg"], tmp_path, FakeClient([FakeResponse()])
    )

    assert len(paths) == 1
    assert paths[0].name == "image-1.jpg"
    assert paths[0].read_bytes().startswith(b"\xff\xd8")


def test_download_images_rejects_unsupported_mime_type(tmp_path) -> None:
    """An image-looking URL cannot bypass the supported format boundary."""
    with pytest.raises(XhsAssetDownloadError, match="unsupported image format"):
        download_images(
            ["https://images.example/a.gif"],
            tmp_path,
            FakeClient([FakeResponse(content_type="image/gif")]),
        )


def test_download_images_rejects_a_file_over_twenty_mebibytes(tmp_path) -> None:
    """A single oversize response is stopped before it becomes a publish asset."""
    too_large = JPEG + b"x" * (MAX_IMAGE_BYTES - len(JPEG) + 1)

    with pytest.raises(XhsAssetDownloadError, match="20 MiB"):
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

    with pytest.raises(XhsAssetDownloadError, match="100 MiB"):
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
    """Default transport has bounded time and follows CDN redirects."""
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

    assert captured == {"timeout": 30, "follow_redirects": True}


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
