"""成稿语言约束测试。

检索不限语言（外文来源常常更全），但 draft/judge 必须把成稿统一到
``account.language``：正文、标题、标签都不能沿用外文来源的语言。
"""

from __future__ import annotations

import pytest

from core.agents.nodes import (
    FALLBACK_TAGS,
    FALLBACK_TITLES,
    LANGUAGE_NAMES,
    MAX_TAGS,
    MIN_TAGS,
    TITLE_MAX_LEN,
    _draft_tags,
    _truncate_title,
    node_draft,
    node_judge,
)
from core.agents.state import PipelineState
from core.models.schemas import (
    AccountConfig,
    DraftContent,
    Material,
    MaterialKind,
    Platform,
    PostLanguage,
    Vertical,
)

# 日文来源页标题：照抄进标题就会让成稿语言不统一
JAPANESE_TOPIC = "深海とは - 国際海洋環境情報センター"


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
        return "Sunlight never reaches the deep sea."

    def complete_json(self, system: str, prompt: str) -> dict:
        self.calls.append((system, prompt))
        if self._json_error is not None:
            raise self._json_error
        return self._json_result


def _state(
    language: PostLanguage,
    keywords: list[str] | None = None,
    draft: DraftContent | None = None,
) -> PipelineState:
    account = AccountConfig(
        name="animal-facts",
        platform=Platform.MOCK,
        vertical=Vertical.ANIMAL,
        keywords=keywords if keywords is not None else ["deep sea"],
        cron="0 9 * * *",
        language=language,
    )
    state: PipelineState = {
        "job_id": "job-lang",
        "account": account,
        "topic": JAPANESE_TOPIC,
        "materials": [
            Material(
                kind=MaterialKind.TEXT,
                url="https://example.jp/deep-sea",
                source="tavily",
                caption="深海の生物について",
            )
        ],
        "revise_count": 0,
    }
    if draft is not None:
        state["draft"] = draft
    return state


def _use(monkeypatch: pytest.MonkeyPatch, llm: RecordingLLM) -> RecordingLLM:
    monkeypatch.setattr("core.agents.nodes.get_llm", lambda: llm)
    return llm


def test_draft_asks_for_the_account_language_everywhere(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """正文与标题两次调用都必须带上成稿语言，否则模型会跟着素材语言走。"""
    llm = _use(
        monkeypatch,
        RecordingLLM({"title": "Deep sea wonders", "tags": ["deepsea", "ocean"]}),
    )

    node_draft(_state(PostLanguage.EN))

    assert len(llm.calls) == 2
    assert all(
        LANGUAGE_NAMES[PostLanguage.EN] in system for system, _ in llm.calls
    )


def test_draft_takes_title_and_tags_from_the_target_language(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """外文选题不得进入标题或标签。"""
    _use(
        monkeypatch,
        RecordingLLM({"title": "Deep sea wonders", "tags": ["#deepsea", "ocean"]}),
    )

    draft = node_draft(_state(PostLanguage.EN))["draft"]

    assert draft.title == "Deep sea wonders"
    assert draft.tags == ["deep sea", "deepsea", "ocean"]
    assert all(JAPANESE_TOPIC[:4] not in tag for tag in draft.tags)


def test_draft_falls_back_to_language_copy_when_the_headline_call_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """起标题失败时用该语言的兜底文案，既不失败也不退回外文选题。"""
    _use(monkeypatch, RecordingLLM(json_error=ValueError("not json")))

    draft = node_draft(_state(PostLanguage.EN))["draft"]

    assert draft.title == FALLBACK_TITLES[PostLanguage.EN]
    assert draft.tags == ["deep sea", *FALLBACK_TAGS[PostLanguage.EN]]


def test_judge_is_told_which_language_the_draft_must_use(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """审核环节要能把语言跑偏的稿子打回重写。"""
    llm = _use(
        monkeypatch,
        RecordingLLM(
            {
                "accuracy": 9,
                "style": 9,
                "compliance": 9,
                "feedback": "ok",
                "passed": True,
            }
        ),
    )
    draft = DraftContent(title="深海の話", body="本文", tags=["雑学"], image_urls=[])

    node_judge(_state(PostLanguage.JA, draft=draft))

    system, prompt = llm.calls[0]
    assert LANGUAGE_NAMES[PostLanguage.JA] in prompt
    assert "style" in system


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Why octopuses have three hearts", "Why octopuses have"),
        ("深海里有多少种发光生物你可能想不到", "深海里有多少种发光生物你可能想不到"),
        ("Deep sea wonders", "Deep sea wonders"),
    ],
)
def test_long_titles_are_cut_on_a_word_boundary(raw: str, expected: str) -> None:
    """20 字上限对有空格的语言同样生效，但不能把单词切成半截。"""
    assert _truncate_title(raw) == expected
    assert len(_truncate_title(raw)) <= TITLE_MAX_LEN


def test_tag_count_stays_inside_the_platform_range() -> None:
    tags = _draft_tags([], PostLanguage.ZH, [])
    assert MIN_TAGS <= len(tags) <= MAX_TAGS

    crowded = _draft_tags([f"kw{i}" for i in range(9)], PostLanguage.ZH, ["extra"])
    assert len(crowded) == MAX_TAGS


@pytest.mark.parametrize("language", list(PostLanguage))
def test_every_language_ships_prompt_and_fallback_copy(language: PostLanguage) -> None:
    """新增语言时必须补齐文案，否则成稿阶段会 KeyError。"""
    assert LANGUAGE_NAMES[language]
    assert FALLBACK_TITLES[language]
    assert len(FALLBACK_TAGS[language]) >= MIN_TAGS
