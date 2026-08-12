"""流水线在下游服务抖动时的兜底行为。

一次 LLM 读超时曾经让整个 job 变成 FAILED，连已经选好的主体和写好的
草稿都一起丢掉，控制台上只剩一句 "ReadTimeout"。这里锁住两条底线：
判分调不通时把稿子交给人工，节点抛异常时中间状态仍然落库。
"""

from __future__ import annotations

import httpx
import pytest

from core.agents.graph import run_job
from core.agents.nodes import node_judge
from core.agents.state import PipelineState
from core.models.db import get_session
from core.models.entities import ContentJobRow
from core.models.schemas import (
    AccountConfig,
    DraftContent,
    JobStatus,
    Platform,
    Vertical,
)

SUBJECT = "非洲草原象"


class ExplodingLLM:
    """所有调用都抛同一个错，模拟供应商挂掉。"""

    def __init__(self, error: Exception) -> None:
        self._error = error

    def complete(self, system: str, prompt: str) -> str:
        raise self._error

    def complete_json(self, system: str, prompt: str) -> dict:
        raise self._error


def _account(human_review: bool = False) -> AccountConfig:
    return AccountConfig(
        name="resilience-facts",
        platform=Platform.MOCK,
        vertical=Vertical.ANIMAL,
        keywords=["奇特动物"],
        cron="0 9 * * *",
        human_review=human_review,
    )


def _judging_state(human_review: bool = False) -> PipelineState:
    return {
        "job_id": "job-resilience",
        "account": _account(human_review),
        "topic": SUBJECT,
        "materials": [],
        "draft": DraftContent(
            title="大象鼻子有多离谱",
            body="正文",
            tags=["动物冷知识"],
            image_urls=[],
        ),
        "revise_count": 0,
    }


@pytest.mark.parametrize(
    "error",
    [
        httpx.ReadTimeout("the read operation timed out"),
        ValueError("LLM did not return valid JSON after retry"),
    ],
)
def test_judge_hands_a_draft_to_a_human_when_scoring_is_unavailable(
    monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    """稿子已经写好了，判分调不通不该连稿子一起丢。"""
    monkeypatch.setattr("core.agents.nodes.get_llm", lambda: ExplodingLLM(error))

    update = node_judge(_judging_state())

    assert JobStatus(update["status"]) is JobStatus.AWAITING_HUMAN
    assert "judge unavailable" in update["error"]
    assert "judge" not in update  # 没有分数，别伪造一个


def test_judge_never_auto_publishes_what_it_could_not_score(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """自动发布号也一样：没过机审就不能直接发出去。"""
    monkeypatch.setattr(
        "core.agents.nodes.get_llm",
        lambda: ExplodingLLM(httpx.ReadTimeout("timed out")),
    )

    update = node_judge(_judging_state(human_review=False))

    assert JobStatus(update["status"]) is not JobStatus.PUBLISHING


def test_a_failing_node_still_persists_what_the_run_produced(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """节点抛异常时也要留下主体，否则运营看不出跑到哪一步、也没法复盘。"""

    def boom(state: PipelineState) -> dict:
        raise httpx.ConnectError("no route to host")

    monkeypatch.setattr("core.agents.graph.node_collect_images", boom)

    state = run_job(_account(), job_id="job-recover-state")

    assert JobStatus(state["status"]) is JobStatus.FAILED
    assert state["topic"]  # discover/dedup 的成果没丢
    assert "ConnectError" in state["error"]

    with get_session() as session:
        row = session.get(ContentJobRow, "job-recover-state")
        assert row is not None
        assert JobStatus(row.status) is JobStatus.FAILED
        assert row.topic == state["topic"]
        assert "ConnectError" in row.error
