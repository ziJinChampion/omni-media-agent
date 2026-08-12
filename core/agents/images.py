"""配图生成：OpenAI GPT Image（默认 ``gpt-image-2``）。

凭证零明文：Key 只从 ``OMNI_IMAGE_API_KEY`` 读取；未配置时 ``get_image_generator()``
返回 ``None``，流水线只用检索到的图片（离线可测试）。

GPT Image 系列固定返回 base64（不接受 ``response_format`` 参数），所以这里只吐字节流，
落库交给 ``core.storage.objects``。
"""

from __future__ import annotations

import base64
import binascii
import logging
import os
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

import httpx

logger = logging.getLogger(__name__)

DEFAULT_BASE_URL = "https://api.openai.com/v1"
DEFAULT_MODEL = "gpt-image-2"
DEFAULT_SIZE = "1024x1536"  # 3:4 竖版，贴合小红书图文
DEFAULT_OUTPUT_FORMAT = "jpeg"

OUTPUT_CONTENT_TYPES = {
    "jpeg": "image/jpeg",
    "png": "image/png",
    "webp": "image/webp",
}


@dataclass(frozen=True)
class GeneratedImage:
    """一张生成好的图片及其溯源信息。"""

    data: bytes
    content_type: str
    prompt: str
    model: str


@runtime_checkable
class ImageGenerator(Protocol):
    """配图生成协议。"""

    def generate(self, prompt: str, count: int = 1) -> list[GeneratedImage]:
        """按提示词生成 ``count`` 张图片。"""
        ...


class OpenAIImageGenerator:
    """OpenAI 图片接口实现（POST {base_url}/images/generations）。"""

    def __init__(
        self,
        api_key: str,
        base_url: str | None = None,
        model: str | None = None,
        size: str | None = None,
        quality: str | None = None,
        output_format: str | None = None,
        timeout: float = 120.0,  # 生图比文本慢得多
    ) -> None:
        self._api_key = api_key
        self._base_url = (base_url or DEFAULT_BASE_URL).rstrip("/")
        self._model = model or DEFAULT_MODEL
        self._size = size or DEFAULT_SIZE
        self._quality = quality
        self._output_format = (output_format or DEFAULT_OUTPUT_FORMAT).lower()
        self._timeout = timeout

    @property
    def model(self) -> str:
        return self._model

    def generate(self, prompt: str, count: int = 1) -> list[GeneratedImage]:
        if count < 1:
            return []
        payload: dict[str, Any] = {
            "model": self._model,
            "prompt": prompt,
            "n": count,
            "size": self._size,
            "output_format": self._output_format,
        }
        # 不下发 response_format：GPT Image 模型不支持该参数，带上会直接 400
        if self._quality:
            payload["quality"] = self._quality

        url = f"{self._base_url}/images/generations"
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }
        with httpx.Client(timeout=self._timeout) as client:
            resp = client.post(url, headers=headers, json=payload)
            try:
                resp.raise_for_status()
            except httpx.HTTPStatusError as exc:
                # 供应商把拒绝原因（模型名、尺寸、内容审核）放在响应体里，丢掉就无从排查
                raise httpx.HTTPStatusError(
                    f"{exc}\nresponse body: {resp.text[:500]}",
                    request=exc.request,
                    response=exc.response,
                ) from exc
            data = resp.json()

        content_type = OUTPUT_CONTENT_TYPES.get(self._output_format, "image/jpeg")
        images: list[GeneratedImage] = []
        for item in data.get("data", []):
            encoded = item.get("b64_json")
            if not encoded:
                continue
            try:
                raw = base64.b64decode(encoded, validate=True)
            except (binascii.Error, ValueError) as exc:
                logger.warning("image generation returned undecodable data: %s", exc)
                continue
            images.append(
                GeneratedImage(
                    data=raw,
                    content_type=content_type,
                    prompt=prompt,
                    model=self._model,
                )
            )
        return images


def get_image_generator() -> ImageGenerator | None:
    """有 OMNI_IMAGE_API_KEY 时返回 OpenAI 实现，否则返回 ``None``（不生图）。"""
    api_key = os.environ.get("OMNI_IMAGE_API_KEY", "").strip()
    if not api_key:
        logger.info("OMNI_IMAGE_API_KEY not set, image generation disabled")
        return None
    model = os.environ.get("OMNI_IMAGE_MODEL", "").strip() or None
    logger.info("Using OpenAIImageGenerator (model=%s)", model or DEFAULT_MODEL)
    return OpenAIImageGenerator(
        api_key=api_key,
        base_url=os.environ.get("OMNI_IMAGE_BASE_URL", "").strip() or None,
        model=model,
        size=os.environ.get("OMNI_IMAGE_SIZE", "").strip() or None,
        quality=os.environ.get("OMNI_IMAGE_QUALITY", "").strip() or None,
    )
