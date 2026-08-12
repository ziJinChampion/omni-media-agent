"""单主体科普的选题与成稿约束测试。

discover 以前把搜索结果的网页标题当选题，标题宽泛、常是外文，正文也就
没有明确主体。现在 discover 必须选出一个具体主体（动物号 → 一个物种），
research 围绕它分几路取资料，draft/judge 都盯住这一个主体。
"""

from __future__ import annotations

import httpx
import pytest

from core.agents.nodes import (
    BASIC_FACTS,
    RESEARCH_ASPECTS,
    SUBJECT_CANDIDATE_COUNT,
    SUBJECT_KINDS,
    SUBJECT_NAME_MAX_LEN,
    TRIVIA_MIN,
    _clean_subjects,
    node_discover,
    node_draft,
    node_judge,
    node_research,
)
from core.agents.state import PipelineState
from core.models.schemas import (
    AccountConfig,
    DraftContent,
    JobStatus,
    Material,
    MaterialKind,
    Platform,
    Vertical,
)

SUBJECT = "非洲草原象"
SHARED_URL = "https://example.com/shared"
JUDGE_PASS = {
    "accuracy": 9,
    "style": 9,
    "compliance": 9,
    "feedback": "ok",
    "passed": True,
}


class RecordingLLM:
    """记录收到的 prompt，并按需返回结构化结果或抛错。"""

    def __init__(
        self,
        json_result: dict | None = None,
        json_error: Exception | None = None,
    ) -> None:
        self.calls: list[tuple[str, str]] = []
        self._json_result = json_result or {}
        self._json_error = json_error

    def complete(self, system: str, prompt: str) -> str:
        self.calls.append((system, prompt))
        return "正文"

    def complete_json(self, system: str, prompt: str) -> dict:
        self.calls.append((system, prompt))
        if self._json_error is not None:
            raise self._json_error
        return self._json_result


class RecordingSearch:
    """记录检索式的搜索源；每路都带一条共用来源，用来验证去重。"""

    def __init__(
        self,
        topics: list[str] | None = None,
        failing: tuple[str, ...] = (),
    ) -> None:
        self._topics = list(topics or [])
        self._failing = set(failing)
        self.text_queries: list[str] = []

    def search_topics(self, keywords: list[str], limit: int = 5) -> list[str]:
        return self._topics[:limit]

    def search_text(self, query: str, limit: int = 3) -> list[Material]:
        self.text_queries.append(query)
        if query in self._failing:
            raise httpx.ConnectError("no route")
        nth = len(self.text_queries)
        urls = [SHARED_URL] + [
            f"https://example.com/{nth}/{i}" for i in range(limit - 1)
        ]
        return [
            Material(kind=MaterialKind.TEXT, url=url, source="fake-search")
            for url in urls
        ]

    def search_images(self, query: str, limit: int = 4) -> list[Material]:
        return []


def _account(
    vertical: Vertical = Vertical.ANIMAL,
    keywords: list[str] | None = None,
) -> AccountConfig:
    return AccountConfig(
        name="animal-facts",
        platform=Platform.MOCK,
        vertical=vertical,
        keywords=keywords if keywords is not None else ["奇特动物", "深海生物"],
        cron="0 9 * * *",
    )


def _state(**extra) -> PipelineState:
    state: PipelineState = {
        "job_id": "job-subject",
        "account": _account(),
        "materials": [],
        "revise_count": 0,
    }
    state.update(extra)
    return state


def _use_llm(monkeypatch: pytest.MonkeyPatch, llm: RecordingLLM) -> RecordingLLM:
    monkeypatch.setattr("core.agents.nodes.get_llm", lambda: llm)
    return llm


def _use_search(
    monkeypatch: pytest.MonkeyPatch, search: RecordingSearch
) -> RecordingSearch:
    monkeypatch.setattr("core.agents.nodes.get_search_provider", lambda: search)
    return search


def _use_history(monkeypatch: pytest.MonkeyPatch, topics: list[str]) -> None:
    monkeypatch.setattr("core.agents.nodes._historical_topics", lambda name: topics)


# --------------------------------------------------------------------------
# discover：选出明确主体
# --------------------------------------------------------------------------


def test_discover_asks_for_one_concrete_subject_per_post(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """垂类决定主体粒度：动物号要一个物种，不是“哺乳动物”这种大类。"""
    llm = _use_llm(
        monkeypatch,
        RecordingLLM({"subjects": [SUBJECT, "《皇带鱼》", SUBJECT]}),
    )
    _use_search(monkeypatch, RecordingSearch(["Elephant - Wikipedia"]))
    _use_history(monkeypatch, ["蓝环章鱼"])

    update = node_discover(_state())

    assert update["topic_candidates"] == [SUBJECT, "皇带鱼"]
    assert JobStatus(update["status"]) is JobStatus.RESEARCHING

    system, prompt = llm.calls[0]
    assert SUBJECT_KINDS[Vertical.ANIMAL] in system
    assert str(SUBJECT_CANDIDATE_COUNT) in prompt
    assert "蓝环章鱼" in prompt  # 写过的主体必须避开
    assert "Elephant - Wikipedia" in prompt  # 搜索结果只当线索，不当选题


def test_discover_falls_back_to_keywords_when_the_model_gives_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """选不出主体时退回关键词，宁可粗一点也不要断掉流水线。"""
    _use_llm(monkeypatch, RecordingLLM(json_error=ValueError("not json")))
    _use_search(monkeypatch, RecordingSearch())
    _use_history(monkeypatch, [])

    update = node_discover(_state())

    assert update["topic_candidates"] == ["奇特动物", "深海生物"]


def test_discover_survives_a_failing_hint_search(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Boom(RecordingSearch):
        def search_topics(self, keywords: list[str], limit: int = 5) -> list[str]:
            raise httpx.ConnectError("no route")

    _use_llm(monkeypatch, RecordingLLM({"subjects": [SUBJECT]}))
    _use_search(monkeypatch, Boom())
    _use_history(monkeypatch, [])

    assert node_discover(_state())["topic_candidates"] == [SUBJECT]


@pytest.mark.parametrize(
    "raw",
    [
        ["象" * (SUBJECT_NAME_MAX_LEN + 1)],  # 整句标题
        ["", "   "],
        SUBJECT,  # 不是数组
        None,
    ],
)
def test_clean_subjects_keeps_only_bare_names(raw: object) -> None:
    """标题句一旦当成主体，正文又会退回泛泛而谈。"""
    assert _clean_subjects(raw) == []


# --------------------------------------------------------------------------
# research：围绕主体取资料
# --------------------------------------------------------------------------


def test_research_covers_basic_facts_and_trivia(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """只查主体名拿回来的都是词条式简介，写不出冷知识。"""
    search = _use_search(monkeypatch, RecordingSearch())

    update = node_research(_state(topic=SUBJECT))

    assert search.text_queries == [
        f"{SUBJECT}{aspect}" for aspect in RESEARCH_ASPECTS[Vertical.ANIMAL]
    ]
    assert any("冷知识" in query for query in search.text_queries)
    urls = [material.url for material in update["materials"]]
    assert urls.count(SHARED_URL) == 1  # 同一来源不重复占位


def test_research_keeps_what_the_other_queries_found(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """一路检索失败不该连坐其他几路。"""
    aspects = RESEARCH_ASPECTS[Vertical.ANIMAL]
    search = _use_search(
        monkeypatch, RecordingSearch(failing=(f"{SUBJECT}{aspects[0]}",))
    )

    update = node_research(_state(topic=SUBJECT))

    assert len(search.text_queries) == len(aspects)
    assert update["materials"]


# --------------------------------------------------------------------------
# draft / judge：盯住同一个主体
# --------------------------------------------------------------------------


def test_draft_pins_the_subject_and_the_article_shape(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """正文要求：只写这一个主体，先基本信息再冷知识，且不能写成论文。"""
    llm = _use_llm(
        monkeypatch,
        RecordingLLM({"title": "大象鼻子有多离谱", "tags": ["动物冷知识"]}),
    )

    node_draft(_state(topic=SUBJECT))

    system, prompt = llm.calls[0]
    assert "只讲一个主体" in system
    assert f"{SUBJECT}（全文只写它）" in prompt
    assert BASIC_FACTS[Vertical.ANIMAL] in prompt
    assert f"{TRIVIA_MIN}-" in prompt
    assert "不要写成论文或百科条目" in prompt


def test_headline_is_told_which_subject_to_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    llm = _use_llm(
        monkeypatch,
        RecordingLLM({"title": "大象鼻子有多离谱", "tags": ["动物冷知识"]}),
    )

    node_draft(_state(topic=SUBJECT))

    _, headline_prompt = llm.calls[1]
    assert SUBJECT in headline_prompt


def test_judge_rejects_a_draft_that_wanders_off_subject(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    llm = _use_llm(monkeypatch, RecordingLLM(JUDGE_PASS))
    draft = DraftContent(title="标题", body="正文", tags=["冷知识"], image_urls=[])

    node_judge(_state(topic=SUBJECT, draft=draft))

    system, prompt = llm.calls[0]
    assert SUBJECT in prompt
    assert "围绕指定主体" in system
    assert "学术腔" in system


@pytest.mark.parametrize("vertical", list(Vertical))
def test_every_vertical_ships_subject_copy(vertical: Vertical) -> None:
    """新增垂类时必须补齐文案，否则选题与成稿阶段会 KeyError。"""
    assert SUBJECT_KINDS[vertical]
    assert BASIC_FACTS[vertical]
    assert len(RESEARCH_ASPECTS[vertical]) >= 2
