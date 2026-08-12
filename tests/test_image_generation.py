"""配图生成客户端测试（GPT Image，默认 gpt-image-2）。"""

from __future__ import annotations

import base64
import json

import httpx
import pytest

from core.agents.images import (
    DEFAULT_MODEL,
    OpenAIImageGenerator,
    get_image_generator,
)

JPEG = b"\xff\xd8\xff\xe0jpeg-data"


def _client_with(monkeypatch, captured: list, response: httpx.Response) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        captured.append((str(request.url), json.loads(request.content)))
        return response

    transport = httpx.MockTransport(handler)
    original = httpx.Client

    def factory(*args, **kwargs):
        kwargs["transport"] = transport
        return original(*args, **kwargs)

    monkeypatch.setattr(httpx, "Client", factory)


@pytest.fixture()
def generated_jpeg() -> httpx.Response:
    return httpx.Response(
        200, json={"data": [{"b64_json": base64.b64encode(JPEG).decode()}]}
    )


def test_generate_decodes_the_returned_base64_image(monkeypatch, generated_jpeg) -> None:
    captured: list = []
    _client_with(monkeypatch, captured, generated_jpeg)

    images = OpenAIImageGenerator(api_key="k").generate("a fox in the snow")

    assert [image.data for image in images] == [JPEG]
    assert images[0].content_type == "image/jpeg"
    assert images[0].model == DEFAULT_MODEL
    url, payload = captured[0]
    assert url.endswith("/images/generations")
    assert payload["prompt"] == "a fox in the snow"
    assert payload["n"] == 1


def test_generate_never_sends_response_format(monkeypatch, generated_jpeg) -> None:
    """GPT Image 系列不接受 response_format，带上会直接 400。"""
    captured: list = []
    _client_with(monkeypatch, captured, generated_jpeg)

    OpenAIImageGenerator(api_key="k").generate("prompt", count=2)

    _, payload = captured[0]
    assert "response_format" not in payload
    assert payload["n"] == 2


def test_generate_omits_quality_unless_configured(monkeypatch, generated_jpeg) -> None:
    captured: list = []
    _client_with(monkeypatch, captured, generated_jpeg)

    OpenAIImageGenerator(api_key="k", size="1024x1024", quality="high").generate("p")

    _, payload = captured[0]
    assert payload["size"] == "1024x1024"
    assert payload["quality"] == "high"


def test_generate_skips_an_entry_without_image_data(monkeypatch) -> None:
    """少一张图可以接受，抛异常会让整条流水线失败。"""
    response = httpx.Response(
        200,
        json={"data": [{"b64_json": base64.b64encode(JPEG).decode()}, {"revised": "x"}]},
    )
    _client_with(monkeypatch, [], response)

    images = OpenAIImageGenerator(api_key="k").generate("prompt", count=2)

    assert len(images) == 1


def test_generate_asks_for_nothing_when_the_count_is_not_positive(monkeypatch) -> None:
    captured: list = []
    _client_with(monkeypatch, captured, httpx.Response(200, json={"data": []}))

    assert OpenAIImageGenerator(api_key="k").generate("prompt", count=0) == []
    assert captured == []


def test_http_error_keeps_the_provider_explanation(monkeypatch) -> None:
    body = {"error": {"message": "size 999x1 is not supported"}}
    _client_with(monkeypatch, [], httpx.Response(400, json=body))

    with pytest.raises(httpx.HTTPStatusError) as excinfo:
        OpenAIImageGenerator(api_key="k").generate("prompt")

    assert "size 999x1 is not supported" in str(excinfo.value)


def test_get_image_generator_is_disabled_without_a_key(monkeypatch) -> None:
    monkeypatch.setenv("OMNI_IMAGE_API_KEY", "")

    assert get_image_generator() is None


def test_get_image_generator_reads_the_model_and_size_from_the_environment(
    monkeypatch,
) -> None:
    monkeypatch.setenv("OMNI_IMAGE_API_KEY", "k")
    monkeypatch.setenv("OMNI_IMAGE_MODEL", "gpt-image-2-2026-04-21")
    monkeypatch.setenv("OMNI_IMAGE_SIZE", "1536x1024")

    generator = get_image_generator()

    assert isinstance(generator, OpenAIImageGenerator)
    assert generator.model == "gpt-image-2-2026-04-21"
    assert generator._size == "1536x1024"
