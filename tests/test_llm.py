"""Tests for the OpenAI-compatible LLM client."""

from __future__ import annotations

import httpx
import pytest

from core.agents.llm import MockLLM, OpenAICompatibleLLM, get_llm


def _transport(captured: list[dict], response: httpx.Response) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        import json

        captured.append(json.loads(request.content))
        return response

    return httpx.MockTransport(handler)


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
