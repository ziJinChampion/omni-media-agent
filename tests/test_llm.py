"""Tests for the OpenAI-compatible LLM client."""

from __future__ import annotations

import httpx
import pytest

from core.agents.llm import (
    CHAT_ATTEMPTS,
    DEFAULT_TIMEOUT,
    MockLLM,
    OpenAICompatibleLLM,
    get_llm,
)


def _transport(captured: list[dict], response: httpx.Response) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        import json

        captured.append(json.loads(request.content))
        return response

    return httpx.MockTransport(handler)


def _scripted_transport(outcomes: list) -> tuple[httpx.MockTransport, list[int]]:
    """按脚本依次返回响应或抛错，并记录实际请求次数。"""
    attempts: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        attempts.append(len(attempts) + 1)
        outcome = outcomes[len(attempts) - 1]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    return httpx.MockTransport(handler), attempts


def _client_running(monkeypatch, outcomes: list) -> tuple[OpenAICompatibleLLM, list[int]]:
    transport, attempts = _scripted_transport(outcomes)
    original = httpx.Client

    def factory(*args, **kwargs):
        kwargs["transport"] = transport
        return original(*args, **kwargs)

    monkeypatch.setattr(httpx, "Client", factory)
    monkeypatch.setattr("core.agents.llm.time.sleep", lambda seconds: None)
    return OpenAICompatibleLLM(api_key="k"), attempts


@pytest.fixture()
def chat_ok() -> httpx.Response:
    return httpx.Response(
        200, json={"choices": [{"message": {"content": "hello"}}]}
    )


def _client_with(monkeypatch, captured: list[dict], response: httpx.Response) -> None:
    transport = _transport(captured, response)
    original = httpx.Client

    def factory(*args, **kwargs):
        kwargs["transport"] = transport
        return original(*args, **kwargs)

    monkeypatch.setattr(httpx, "Client", factory)


def test_chat_omits_temperature_unless_configured(monkeypatch, chat_ok) -> None:
    """Some models (kimi k3) reject any temperature but their own default."""
    captured: list[dict] = []
    _client_with(monkeypatch, captured, chat_ok)

    OpenAICompatibleLLM(api_key="k").complete("system", "prompt")

    assert "temperature" not in captured[0]


def test_chat_sends_a_configured_temperature(monkeypatch, chat_ok) -> None:
    captured: list[dict] = []
    _client_with(monkeypatch, captured, chat_ok)

    OpenAICompatibleLLM(api_key="k", temperature=0.7).complete("system", "prompt")

    assert captured[0]["temperature"] == 0.7


def test_http_error_keeps_the_provider_explanation(monkeypatch) -> None:
    """A bare status line is not enough to diagnose a rejected request."""
    body = {"error": {"message": "invalid temperature: only 1 is allowed for this model"}}
    _client_with(monkeypatch, [], httpx.Response(400, json=body))

    with pytest.raises(httpx.HTTPStatusError) as excinfo:
        OpenAICompatibleLLM(api_key="k").complete("system", "prompt")

    assert "only 1 is allowed for this model" in str(excinfo.value)


def test_a_read_timeout_is_retried(monkeypatch, chat_ok) -> None:
    """一次读超时不该让整条流水线重跑，重试的代价比重跑所有节点低得多。"""
    llm, attempts = _client_running(
        monkeypatch,
        [httpx.ReadTimeout("timed out"), chat_ok],
    )

    assert llm.complete("system", "prompt") == "hello"
    assert len(attempts) == 2


def test_a_throttled_or_broken_gateway_is_retried(monkeypatch, chat_ok) -> None:
    llm, attempts = _client_running(
        monkeypatch,
        [httpx.Response(429), httpx.Response(503), chat_ok],
    )

    assert llm.complete("system", "prompt") == "hello"
    assert len(attempts) == CHAT_ATTEMPTS


def test_the_original_error_survives_an_exhausted_retry(monkeypatch) -> None:
    """重试用尽后仍要抛原始异常，否则排查时看不出是超时还是拒绝。"""
    llm, attempts = _client_running(
        monkeypatch, [httpx.ReadTimeout("timed out")] * CHAT_ATTEMPTS
    )

    with pytest.raises(httpx.ReadTimeout):
        llm.complete("system", "prompt")
    assert len(attempts) == CHAT_ATTEMPTS


def test_a_rejected_request_is_not_retried(monkeypatch) -> None:
    """400 重试多少次都是同样的拒绝，只会拖慢失败。"""
    body = {"error": {"message": "invalid model"}}
    llm, attempts = _client_running(
        monkeypatch, [httpx.Response(400, json=body)] * CHAT_ATTEMPTS
    )

    with pytest.raises(httpx.HTTPStatusError):
        llm.complete("system", "prompt")
    assert len(attempts) == 1


def test_get_llm_reads_the_timeout_from_the_environment(monkeypatch) -> None:
    monkeypatch.setenv("OMNI_LLM_API_KEY", "k")
    monkeypatch.setenv("OMNI_LLM_TIMEOUT", "300")

    assert get_llm()._timeout == 300


@pytest.mark.parametrize("raw", ["", "soon", "0", "-5"])
def test_get_llm_falls_back_to_the_default_timeout(monkeypatch, raw: str) -> None:
    monkeypatch.setenv("OMNI_LLM_API_KEY", "k")
    monkeypatch.setenv("OMNI_LLM_TIMEOUT", raw)

    assert get_llm()._timeout == DEFAULT_TIMEOUT


def test_get_llm_reads_the_temperature_from_the_environment(monkeypatch) -> None:
    monkeypatch.setenv("OMNI_LLM_API_KEY", "k")
    monkeypatch.setenv("OMNI_LLM_TEMPERATURE", "0.3")

    client = get_llm()

    assert isinstance(client, OpenAICompatibleLLM)
    assert client._temperature == 0.3


def test_get_llm_ignores_an_unparsable_temperature(monkeypatch) -> None:
    monkeypatch.setenv("OMNI_LLM_API_KEY", "k")
    monkeypatch.setenv("OMNI_LLM_TEMPERATURE", "warm")

    client = get_llm()

    assert isinstance(client, OpenAICompatibleLLM)
    assert client._temperature is None


def test_get_llm_falls_back_to_mock_without_a_key(monkeypatch) -> None:
    monkeypatch.delenv("OMNI_LLM_API_KEY", raising=False)

    assert isinstance(get_llm(), MockLLM)
