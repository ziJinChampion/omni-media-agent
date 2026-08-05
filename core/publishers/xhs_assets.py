"""Safe, bounded download of XHS image assets."""

from __future__ import annotations

import ipaddress
from pathlib import Path
from urllib.parse import urljoin, urlparse

import httpx

from core.publishers.xhs_errors import (
    XhsAssetDownloadError,
    XhsDraftValidationError,
    XhsPublishError,
)


MAX_IMAGE_COUNT = 9
MAX_IMAGE_BYTES = 20 * 1024 * 1024
MAX_TOTAL_BYTES = 100 * 1024 * 1024
MAX_REDIRECTS = 5

_REDIRECT_STATUS_CODES = frozenset({301, 302, 303, 307, 308})

_CONTENT_TYPE_SUFFIXES = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
}


def download_images(
    urls: list[str],
    target: Path,
    client: httpx.Client | None = None,
    *,
    allow_http_loopback: bool = False,
) -> list[Path]:
    """Download 1–9 validated images without leaking remote URLs in errors."""
    _validate_urls(urls, allow_http_loopback=allow_http_loopback)

    if client is None:
        with httpx.Client(timeout=30, follow_redirects=False) as owned_client:
            return _download_images(
                urls, target, owned_client, allow_http_loopback=allow_http_loopback
            )
    return _download_images(
        urls, target, client, allow_http_loopback=allow_http_loopback
    )


def _download_images(
    urls: list[str],
    target: Path,
    client: httpx.Client,
    *,
    allow_http_loopback: bool,
) -> list[Path]:
    created: list[Path] = []
    partial: Path | None = None
    total_bytes = 0
    try:
        target.mkdir(parents=True, exist_ok=True)
        for index, source in enumerate(urls, start=1):
            output, image_bytes, partial = _download_one_image(
                source,
                index,
                target,
                client,
                total_bytes,
                allow_http_loopback=allow_http_loopback,
            )
            partial = None
            created.append(output)
            total_bytes += image_bytes
        return created
    except XhsPublishError:
        _cleanup(partial, created)
        raise
    except (httpx.HTTPError, OSError, ValueError):
        _cleanup(partial, created)
        raise XhsAssetDownloadError() from None


def _download_one_image(
    source: str,
    index: int,
    target: Path,
    client: httpx.Client,
    total_bytes: int,
    *,
    allow_http_loopback: bool,
) -> tuple[Path, int, Path | None]:
    current_url = source
    partial: Path | None = None
    try:
        for redirect_count in range(MAX_REDIRECTS + 1):
            if not _is_allowed_url(
                current_url, allow_http_loopback=allow_http_loopback
            ):
                raise XhsDraftValidationError()
            with client.stream("GET", current_url, follow_redirects=False) as response:
                if response.status_code in _REDIRECT_STATUS_CODES:
                    if redirect_count == MAX_REDIRECTS:
                        raise XhsAssetDownloadError()
                    location = response.headers.get("location")
                    if not location:
                        raise XhsAssetDownloadError()
                    current_url = urljoin(current_url, location)
                    continue

                response.raise_for_status()
                suffix = _suffix_for_content_type(response.headers.get("content-type"))
                partial = target / f".image-{index}.part"
                output = target / f"image-{index}{suffix}"
                image_bytes = 0
                signature = b""
                with partial.open("wb") as file:
                    for chunk in response.iter_bytes():
                        if not chunk:
                            continue
                        image_bytes += len(chunk)
                        if image_bytes > MAX_IMAGE_BYTES:
                            raise XhsAssetDownloadError()
                        if total_bytes + image_bytes > MAX_TOTAL_BYTES:
                            raise XhsAssetDownloadError()
                        file.write(chunk)
                        signature = (signature + chunk)[:12]

                if _suffix_for_magic_bytes(signature) != suffix:
                    raise XhsAssetDownloadError()
                partial.replace(output)
                return output, image_bytes, None
        raise XhsAssetDownloadError()
    except (XhsPublishError, httpx.HTTPError, OSError, ValueError):
        _cleanup(partial, [])
        raise


def _validate_urls(urls: list[str], *, allow_http_loopback: bool) -> None:
    if not 1 <= len(urls) <= MAX_IMAGE_COUNT:
        raise XhsDraftValidationError("XHS drafts require 1–9 images")
    if any(
        not _is_allowed_url(url, allow_http_loopback=allow_http_loopback)
        for url in urls
    ):
        raise XhsDraftValidationError()


def _is_allowed_url(url: str, *, allow_http_loopback: bool) -> bool:
    parsed = urlparse(url)
    if parsed.scheme == "https" and parsed.hostname is not None:
        return True
    return (
        allow_http_loopback
        and parsed.scheme == "http"
        and _is_loopback_host(parsed.hostname)
    )


def _is_loopback_host(hostname: str | None) -> bool:
    if hostname is None:
        return False
    if hostname.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(hostname).is_loopback
    except ValueError:
        return False


def _suffix_for_content_type(content_type: str | None) -> str:
    normalized = (content_type or "").split(";", maxsplit=1)[0].strip().lower()
    try:
        return _CONTENT_TYPE_SUFFIXES[normalized]
    except KeyError:
        raise XhsAssetDownloadError("unsupported image format") from None


def _suffix_for_magic_bytes(value: bytes) -> str | None:
    if value.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if value.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if value.startswith(b"RIFF") and value[8:12] == b"WEBP":
        return ".webp"
    return None


def _cleanup(partial: Path | None, created: list[Path]) -> None:
    paths = ([partial] if partial is not None else []) + created
    for path in paths:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
