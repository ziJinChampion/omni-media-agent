"""Safe, bounded download of XHS image assets."""

from __future__ import annotations

import ipaddress
from pathlib import Path
from urllib.parse import urlparse

import httpx

from core.publishers.xhs_errors import XhsAssetDownloadError, XhsDraftValidationError


MAX_IMAGE_COUNT = 9
MAX_IMAGE_BYTES = 20 * 1024 * 1024
MAX_TOTAL_BYTES = 100 * 1024 * 1024

_CONTENT_TYPE_SUFFIXES = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
}


def download_images(
    urls: list[str], target: Path, client: httpx.Client | None = None
) -> list[Path]:
    """Download 1–9 validated images without leaking remote URLs in errors."""
    _validate_urls(urls)

    if client is None:
        with httpx.Client(timeout=30, follow_redirects=True) as owned_client:
            return _download_images(urls, target, owned_client)
    return _download_images(urls, target, client)


def _download_images(urls: list[str], target: Path, client: httpx.Client) -> list[Path]:
    created: list[Path] = []
    partial: Path | None = None
    total_bytes = 0
    try:
        target.mkdir(parents=True, exist_ok=True)
        for index, source in enumerate(urls, start=1):
            with client.stream("GET", source) as response:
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
                            raise XhsAssetDownloadError("XHS image exceeds 20 MiB")
                        if total_bytes + image_bytes > MAX_TOTAL_BYTES:
                            raise XhsAssetDownloadError(
                                "XHS images exceed 100 MiB in total"
                            )
                        file.write(chunk)
                        signature = (signature + chunk)[:12]

                if _suffix_for_magic_bytes(signature) != suffix:
                    raise XhsAssetDownloadError("unsupported image format")
                partial.replace(output)
                partial = None
                created.append(output)
                total_bytes += image_bytes
        return created
    except XhsAssetDownloadError:
        _cleanup(partial, created)
        raise
    except (httpx.HTTPError, OSError, ValueError):
        _cleanup(partial, created)
        raise XhsAssetDownloadError() from None


def _validate_urls(urls: list[str]) -> None:
    if not 1 <= len(urls) <= MAX_IMAGE_COUNT:
        raise XhsDraftValidationError("XHS drafts require 1–9 images")
    if any(not _is_allowed_url(url) for url in urls):
        raise XhsDraftValidationError(
            "image URLs must use HTTPS, except loopback development URLs"
        )


def _is_allowed_url(url: str) -> bool:
    parsed = urlparse(url)
    if parsed.scheme == "https" and parsed.hostname is not None:
        return True
    return parsed.scheme == "http" and _is_loopback_host(parsed.hostname)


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
