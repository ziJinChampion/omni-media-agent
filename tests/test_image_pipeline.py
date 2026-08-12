"""配图链路测试：检索图片 + 生图补齐 + 落对象存储。"""

from __future__ import annotations

import json

import httpx
import pytest

from core.agents.images import GeneratedImage
from core.agents.nodes import node_collect_images
from core.agents.search import TavilyProvider
from core.models.schemas import (
    AccountConfig,
    JobStatus,
    Material,
    MaterialKind,
    Platform,
    Vertical,
)

JPEG = b"\xff\xd8\xff\xe0jpeg-data"
STORE_BASE = "http://localhost:9000/omni-media"


class FakeSearch:
    def __init__(self, images: list) -> None:
        self._images = images
        self.requested: list[int] = []

    def search_topics(self, keywords: list[str], limit: int = 5) -> list[str]:
        return []

    def search_text(self, query: str, limit: int = 3) -> list:
        return []

    def search_images(self, query: str, limit: int = 4) -> list:
        self.requested.append(limit)
        return list(self._images)


class FakeGenerator:
    def __init__(self, count_available: int = 9) -> None:
        self._count_available = count_available
        self.prompts: list[str] = []
        self.counts: list[int] = []

    def generate(self, prompt: str, count: int = 1) -> list[GeneratedImage]:
        self.prompts.append(prompt)
        self.counts.append(count)
        return [
            GeneratedImage(
                data=JPEG + str(index).encode(),
                content_type="image/jpeg",
                prompt=prompt,
                model="gpt-image-2",
            )
            for index in range(min(count, self._count_available))
        ]


class FakeStore:
    def __init__(self, failing: bool = False) -> None:
        self.objects: dict[str, bytes] = {}
        self._failing = failing

    def put(self, key: str, data: bytes, content_type: str) -> str:
        if self._failing:
            from core.storage.objects import ObjectStoreError

            raise ObjectStoreError("bucket unavailable")
        self.objects[key] = data
        return f"{STORE_BASE}/{key}"

    def get(self, key: str) -> bytes:
        return self.objects[key]

    def key_for_url(self, url: str) -> str | None:
        prefix = f"{STORE_BASE}/"
        return url[len(prefix) :] if url.startswith(prefix) else None


def _account() -> AccountConfig:
    return AccountConfig(
        name="animal-facts",
        platform=Platform.MOCK,
        vertical=Vertical.ANIMAL,
        keywords=["深海生物"],
        cron="0 9 * * *",
        style_prompt="干净明亮",
    )


def _state() -> dict:
    return {
        "job_id": "job-img",
        "account": _account(),
        "topic": "深海发光生物",
        "materials": [],
    }


def _wire(monkeypatch, search, generator=None, store=None) -> None:
    monkeypatch.setattr("core.agents.nodes.get_search_provider", lambda: search)
    monkeypatch.setattr("core.agents.nodes.get_image_generator", lambda: generator)
    monkeypatch.setattr("core.agents.nodes.get_object_store", lambda: store)


def _image(url: str) -> Material:
    return Material(
        kind=MaterialKind.IMAGE, url=url, source="tavily", caption="检索到的配图"
    )


# --------------------------------------------------------------------------
# Tavily 图片检索
# --------------------------------------------------------------------------


def _tavily_with(monkeypatch, response: httpx.Response) -> list[dict]:
    captured: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(json.loads(request.content))
        return response

    transport = httpx.MockTransport(handler)
    original = httpx.Client

    def factory(*args, **kwargs):
        kwargs["transport"] = transport
        return original(*args, **kwargs)

    monkeypatch.setattr(httpx, "Client", factory)
    return captured


def test_image_search_asks_tavily_for_images_with_descriptions(monkeypatch) -> None:
    response = httpx.Response(
        200,
        json={
            "images": [
                {"url": "https://cdn.example/a.jpg", "description": "一只章鱼"},
                "https://cdn.example/b.jpg",
            ]
        },
    )
    captured = _tavily_with(monkeypatch, response)

    materials = TavilyProvider(api_key="k").search_images("深海", limit=4)

    assert captured[0]["include_images"] is True
    assert captured[0]["include_image_descriptions"] is True
    assert [m.url for m in materials] == [
        "https://cdn.example/a.jpg",
        "https://cdn.example/b.jpg",
    ]
    assert materials[0].kind is MaterialKind.IMAGE
    assert materials[0].caption == "一只章鱼"
    assert materials[1].caption == "深海"  # 没有描述时退回查询词


def test_image_search_drops_urls_the_publisher_would_reject(monkeypatch) -> None:
    """发布前的素材下载只接受 https，留着 http 只会白占配图位。"""
    response = httpx.Response(
        200,
        json={"images": ["http://cdn.example/a.jpg", "https://cdn.example/b.jpg"]},
    )
    _tavily_with(monkeypatch, response)

    materials = TavilyProvider(api_key="k").search_images("深海")

    assert [m.url for m in materials] == ["https://cdn.example/b.jpg"]


def test_image_search_failure_returns_no_images_instead_of_raising(monkeypatch) -> None:
    """缺图可以由生图补齐，不该让整条流水线失败。"""

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("boom")

    transport = httpx.MockTransport(handler)
    original = httpx.Client
    monkeypatch.setattr(
        httpx, "Client", lambda *a, **k: original(*a, **{**k, "transport": transport})
    )

    assert TavilyProvider(api_key="k").search_images("深海") == []


# --------------------------------------------------------------------------
# collect_images 节点
# --------------------------------------------------------------------------


def test_collect_images_generates_only_the_missing_images(monkeypatch) -> None:
    search = FakeSearch([_image("https://cdn.example/a.jpg")])
    generator = FakeGenerator()
    store = FakeStore()
    _wire(monkeypatch, search, generator, store)

    update = node_collect_images(_state())

    assert search.requested == [4]
    assert generator.counts == [3]  # 检索到 1 张，只补 3 张
    materials = update["materials"]
    assert len(materials) == 4
    assert JobStatus(update["status"]) is JobStatus.DRAFTING


def test_generated_images_are_stored_and_marked_as_ai_generated(monkeypatch) -> None:
    """生图只有字节流，必须落存储才能被审核页展示、被发布时读取。"""
    search = FakeSearch([])
    generator = FakeGenerator()
    store = FakeStore()
    _wire(monkeypatch, search, generator, store)

    materials = node_collect_images(_state())["materials"]

    assert len(store.objects) == 4
    assert all(m.url.startswith(f"{STORE_BASE}/generated/") for m in materials)
    assert {m.license for m in materials} == {"ai-generated"}
    assert {m.source for m in materials} == {"gpt-image-2"}
    assert all(store.key_for_url(m.url) in store.objects for m in materials)


def test_image_prompt_forbids_text_in_the_picture(monkeypatch) -> None:
    """模型画文字容易出错，文案交给稿件本身。"""
    generator = FakeGenerator()
    _wire(monkeypatch, FakeSearch([]), generator, FakeStore())

    node_collect_images(_state())

    prompt = generator.prompts[0]
    assert "深海发光生物" in prompt
    assert "不要出现任何文字" in prompt


def test_collect_images_keeps_search_results_when_generation_is_unavailable(
    monkeypatch,
) -> None:
    """没配生图或没配存储时安静跳过，配图少不该让流水线失败。"""
    search = FakeSearch([_image("https://cdn.example/a.jpg")])
    _wire(monkeypatch, search, generator=None, store=None)

    materials = node_collect_images(_state())["materials"]

    assert len(materials) == 1


def test_collect_images_survives_a_failing_object_store(monkeypatch) -> None:
    search = FakeSearch([_image("https://cdn.example/a.jpg")])
    _wire(monkeypatch, search, FakeGenerator(), FakeStore(failing=True))

    materials = node_collect_images(_state())["materials"]

    assert [m.url for m in materials] == ["https://cdn.example/a.jpg"]


def test_collect_images_survives_a_failing_generator(monkeypatch) -> None:
    class Boom:
        def generate(self, prompt: str, count: int = 1):
            raise httpx.ConnectError("no route")

    _wire(monkeypatch, FakeSearch([]), Boom(), FakeStore())

    assert node_collect_images(_state())["materials"] == []


def test_collect_images_target_count_is_configurable(monkeypatch) -> None:
    monkeypatch.setenv("OMNI_IMAGE_TARGET_COUNT", "2")
    search = FakeSearch([])
    generator = FakeGenerator()
    _wire(monkeypatch, search, generator, FakeStore())

    node_collect_images(_state())

    assert search.requested == [2]
    assert generator.counts == [2]


@pytest.mark.parametrize("raw", ["0", "99", "many"])
def test_collect_images_clamps_an_unusable_target_count(monkeypatch, raw: str) -> None:
    """小红书图文最多 9 张，越界配置不能传到下游。"""
    monkeypatch.setenv("OMNI_IMAGE_TARGET_COUNT", raw)
    search = FakeSearch([])
    _wire(monkeypatch, search, generator=None, store=None)

    node_collect_images(_state())

    assert 1 <= search.requested[0] <= 9
