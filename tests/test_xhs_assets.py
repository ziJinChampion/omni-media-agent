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
    """Default transport has bounded time and leaves redirects to policy checks."""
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

    assert captured == {"timeout": 30, "follow_redirects": False}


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
