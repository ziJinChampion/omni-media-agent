"""Safe, bounded download of XHS image assets."""

from __future__ import annotations

import ipaddress
import socket
import ssl
from collections.abc import Iterable
from pathlib import Path
from urllib.parse import urljoin, urlparse

import httpcore
import httpx

from core.publishers.xhs_errors import (
    XhsAssetDownloadError,
    XhsDraftValidationError,
    XhsPublishError,
)
from core.storage.objects import ObjectStore, ObjectStoreError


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


class _PinnedNetworkBackend:
    """Connect hostname requests only to addresses validated for this download."""

    def __init__(
        self,
        pins: dict[str, tuple[str, ...]],
        delegate: object | None = None,
    ) -> None:
        self._pins = pins
        self._delegate = delegate or httpcore.SyncBackend()
        self._next_address: dict[str, int] = {}

    def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[tuple[object, ...]] | None = None,
    ) -> object:
        hostname = _host_key(host)
        addresses = self._pins.get(hostname)
        if not addresses:
            raise httpcore.ConnectError("unvalidated image host")

        start = self._next_address.get(hostname, 0)
        last_error: Exception | None = None
        for offset in range(len(addresses)):
            address = addresses[(start + offset) % len(addresses)]
            try:
                stream = self._delegate.connect_tcp(
                    address,
                    port,
                    timeout=timeout,
                    local_address=local_address,
                    socket_options=socket_options,
                )
            except (httpcore.ConnectError, httpcore.ConnectTimeout) as exc:
                last_error = exc
                continue
            self._next_address[hostname] = (start + offset + 1) % len(addresses)
            return stream
        if last_error is not None:
            raise last_error
        raise httpcore.ConnectError("no validated image address")

    def connect_unix_socket(
        self,
        path: str,
        timeout: float | None = None,
        socket_options: Iterable[tuple[object, ...]] | None = None,
    ) -> object:
        return self._delegate.connect_unix_socket(
            path, timeout=timeout, socket_options=socket_options
        )

    def sleep(self, seconds: float) -> None:
        self._delegate.sleep(seconds)


class _PinnedHTTPTransport(httpx.HTTPTransport):
    """HTTPX transport that preserves TLS hostname validation while pinning TCP."""

    def __init__(self, pins: dict[str, tuple[str, ...]]) -> None:
        super().__init__(trust_env=False)
        self._pool.close()
        self._pool = httpcore.ConnectionPool(
            ssl_context=ssl.create_default_context(),
            network_backend=_PinnedNetworkBackend(pins),
        )


def collect_images(
    urls: list[str],
    target: Path,
    store: ObjectStore | None = None,
    client: httpx.Client | None = None,
) -> list[Path]:
    """把稿件配图落到本地目录，保持原有顺序。

    自有对象存储里的图片（生图产物）直接用存储客户端读取：它是可信来源，走
    ``download_images`` 会被 SSRF 校验拦掉（本地 MinIO 是 http + 回环地址）。
    其余外链仍然走带校验的下载路径，不能因为要支持本地存储就放宽它。
    """
    if not 1 <= len(urls) <= MAX_IMAGE_COUNT:
        raise XhsDraftValidationError("XHS drafts require 1–9 images")

    staged: dict[int, Path] = {}
    remote: list[tuple[int, str]] = []
    store_bytes = 0
    for index, url in enumerate(urls):
        key = store.key_for_url(url) if store is not None else None
        if key is None or store is None:
            remote.append((index, url))
            continue
        path, written = _write_store_image(store, key, target, index, store_bytes)
        staged[index] = path
        store_bytes += written

    if remote:
        paths = download_images(
            [url for _, url in remote], target=target, client=client
        )
        for (index, _), path in zip(remote, paths, strict=True):
            staged[index] = path
    return [staged[index] for index in range(len(urls))]


def _write_store_image(
    store: ObjectStore,
    key: str,
    target: Path,
    index: int,
    total_bytes: int,
) -> tuple[Path, int]:
    """从自有存储取一张图落盘；仍然校验体积与真实格式。"""
    try:
        data = store.get(key)
    except ObjectStoreError:
        raise XhsAssetDownloadError() from None
    if len(data) > MAX_IMAGE_BYTES or total_bytes + len(data) > MAX_TOTAL_BYTES:
        raise XhsAssetDownloadError()

    suffix = _suffix_for_magic_bytes(data[:12])
    if suffix is None:
        raise XhsAssetDownloadError("unsupported image format")
    try:
        target.mkdir(parents=True, exist_ok=True)
        output = target / f"store-{index + 1}{suffix}"
        output.write_bytes(data)
    except OSError:
        raise XhsAssetDownloadError() from None
    return output, len(data)


def download_images(
    urls: list[str],
    target: Path,
    client: httpx.Client | None = None,
    *,
    allow_http_loopback: bool = False,
) -> list[Path]:
    """Download 1–9 validated images without leaking remote URLs in errors."""
    _validate_urls(urls, allow_http_loopback=allow_http_loopback)
    pins: dict[str, tuple[str, ...]] = {}

    if client is None:
        with httpx.Client(
            timeout=30,
            follow_redirects=False,
            transport=_PinnedHTTPTransport(pins),
            trust_env=False,
        ) as owned_client:
            return _download_images(
                urls,
                target,
                owned_client,
                pins,
                allow_http_loopback=allow_http_loopback,
            )
    return _download_images(
        urls,
        target,
        client,
        pins,
        allow_http_loopback=allow_http_loopback,
    )


def _download_images(
    urls: list[str],
    target: Path,
    client: httpx.Client,
    pins: dict[str, tuple[str, ...]],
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
                pins,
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
    pins: dict[str, tuple[str, ...]],
    *,
    allow_http_loopback: bool,
) -> tuple[Path, int, Path | None]:
    current_url = source
    partial: Path | None = None
    try:
        for redirect_count in range(MAX_REDIRECTS + 1):
            _resolve_and_pin_url(
                current_url, pins, allow_http_loopback=allow_http_loopback
            )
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
    try:
        port = parsed.port
    except ValueError:
        return False
    hostname = parsed.hostname
    if not hostname or parsed.username is not None or parsed.password is not None:
        return False
    if parsed.scheme == "https":
        return port is None or port > 0
    return allow_http_loopback and parsed.scheme == "http" and _is_loopback_literal(
        hostname
    )


def _resolve_and_pin_url(
    url: str,
    pins: dict[str, tuple[str, ...]],
    *,
    allow_http_loopback: bool,
) -> None:
    if not _is_allowed_url(url, allow_http_loopback=allow_http_loopback):
        raise XhsDraftValidationError()

    parsed = urlparse(url)
    hostname = parsed.hostname
    if hostname is None:
        raise XhsDraftValidationError()
    key = _host_key(hostname)
    if key in pins:
        return

    literal = _literal_address(hostname)
    if literal is not None:
        if parsed.scheme == "http" and allow_http_loopback and literal.is_loopback:
            pins[key] = (str(literal),)
            return
        if not _is_public_address(literal):
            raise XhsDraftValidationError()
        pins[key] = (str(literal),)
        return

    if parsed.scheme != "https":
        raise XhsDraftValidationError()
    addresses = _resolve_host(hostname, parsed.port or 443)
    if not addresses or any(not _is_public_address(address) for address in addresses):
        raise XhsDraftValidationError()
    pins[key] = tuple(str(address) for address in addresses)


def _resolve_host(hostname: str, port: int) -> tuple[ipaddress.IPv4Address | ipaddress.IPv6Address, ...]:
    try:
        records = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    except OSError:
        raise XhsDraftValidationError() from None

    addresses: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = []
    for _, _, _, _, sockaddr in records:
        address = _literal_address(sockaddr[0])
        if address is None:
            raise XhsDraftValidationError()
        if address not in addresses:
            addresses.append(address)
    return tuple(addresses)


def _host_key(hostname: str) -> str:
    return hostname.rstrip(".").lower()


def _literal_address(hostname: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        return ipaddress.ip_address(hostname)
    except ValueError:
        return None


def _is_public_address(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return address.is_global and not address.is_private


def _is_loopback_literal(hostname: str | None) -> bool:
    address = _literal_address(hostname) if hostname is not None else None
    return address is not None and address.is_loopback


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
