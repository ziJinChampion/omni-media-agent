"""LLM 客户端抽象：OpenAI 兼容实现与确定性 Mock 实现（SPEC §3.5）。

凭证零明文：API Key 只从环境变量 ``OMNI_LLM_API_KEY`` 读取；
无 Key 时 ``get_llm()`` 降级为确定性 ``MockLLM``，保证离线可测试。
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
from typing import Any, Protocol, runtime_checkable

import httpx

logger = logging.getLogger(__name__)

DEFAULT_BASE_URL = "https://api.openai.com/v1"
DEFAULT_MODEL = "gpt-4o-mini"
# 推理型模型带着整篇正文打分要跑很久，60s 会在 judge 环节稳定超时。
DEFAULT_TIMEOUT = 120.0
CHAT_ATTEMPTS = 3
RETRY_BACKOFF_SECONDS = 2.0
# 限流与网关抖动重试有意义；4xx（除限流外）重试多少次都是同样的拒绝。
RETRYABLE_STATUS = frozenset({408, 409, 425, 429, 500, 502, 503, 504})


@runtime_checkable
class LLMClient(Protocol):
    """LLM 客户端协议。"""

    def complete(self, system: str, prompt: str) -> str:
        """自由文本补全。"""
        ...

    def complete_json(self, system: str, prompt: str) -> dict:
        """要求模型输出 JSON 并解析为 dict；解析失败重试 1 次。"""
        ...


def _extract_json(text: str) -> dict:
    """从模型输出中提取 JSON 对象（容忍 markdown 代码块包裹）。"""
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    # 找到第一个 {...} 区块，容忍前后多余文字
    match = re.search(r"\{.*\}", cleaned, flags=re.DOTALL)
    if match:
        cleaned = match.group(0)
    return json.loads(cleaned)


class OpenAICompatibleLLM:
    """OpenAI 兼容协议的 LLM 客户端（httpx POST {base_url}/chat/completions）。"""

    def __init__(
        self,
        api_key: str,
        base_url: str | None = None,
        model: str | None = None,
        timeout: float | None = None,
        temperature: float | None = None,
    ) -> None:
        self._api_key = api_key
        self._base_url = (base_url or DEFAULT_BASE_URL).rstrip("/")
        self._model = model or DEFAULT_MODEL
        self._timeout = timeout or DEFAULT_TIMEOUT
        self._temperature = temperature

    def _post_chat(self, system: str, prompt: str) -> str:
        url = f"{self._base_url}/chat/completions"
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }
        payload: dict[str, Any] = {
            "model": self._model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": prompt},
            ],
        }
        # 只在显式配置时下发：部分模型（如 kimi k3）只接受自己的默认温度
        if self._temperature is not None:
            payload["temperature"] = self._temperature
        with httpx.Client(timeout=self._timeout) as client:
            resp = client.post(url, headers=headers, json=payload)
            try:
                resp.raise_for_status()
            except httpx.HTTPStatusError as exc:
                # 供应商把拒绝原因（模型名、参数不合法等）放在响应体里，丢掉就无从排查
                raise httpx.HTTPStatusError(
                    f"{exc}\nresponse body: {resp.text[:500]}",
                    request=exc.request,
                    response=exc.response,
                ) from exc
            data = resp.json()
        return data["choices"][0]["message"]["content"]

    def _chat(self, system: str, prompt: str) -> str:
        """一次问答，网络抖动与限流按指数退避重试。

        整条流水线跑一趟要好几分钟，为一次读超时把 discover/research/draft
        全部重来太贵，所以在这一层就把可恢复的失败吃掉。
        """
        last_error: Exception
        for attempt in range(1, CHAT_ATTEMPTS + 1):
            try:
                return self._post_chat(system, prompt)
            except httpx.TransportError as exc:  # 超时、连接中断等
                last_error = exc
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code not in RETRYABLE_STATUS:
                    raise
                last_error = exc
            if attempt < CHAT_ATTEMPTS:
                delay = RETRY_BACKOFF_SECONDS * 2 ** (attempt - 1)
                logger.warning(
                    "chat attempt %d/%d failed (%s), retrying in %.0fs",
                    attempt, CHAT_ATTEMPTS, last_error, delay,
                )
                time.sleep(delay)
        logger.error("chat failed after %d attempts: %s", CHAT_ATTEMPTS, last_error)
        raise last_error

    def complete(self, system: str, prompt: str) -> str:
        return self._chat(system, prompt)

    def complete_json(self, system: str, prompt: str) -> dict:
        """要求 JSON 输出。这里只重试"格式不对"，传输层失败由 ``_chat`` 自己重试。"""
        json_system = system + "\n请仅输出合法的 JSON 对象，不要输出任何其他文字。"
        last_error: Exception | None = None
        for attempt in range(2):  # 首次 + 重试 1 次
            try:
                return _extract_json(self._chat(json_system, prompt))
            except (json.JSONDecodeError, ValueError, KeyError) as exc:
                last_error = exc
                logger.warning("complete_json parse failed (attempt %d): %s", attempt + 1, exc)
        raise ValueError(f"LLM did not return valid JSON after retry: {last_error}")


class MockLLM:
    """确定性 Mock LLM：无 API Key 时的离线降级实现。"""

    def complete(self, system: str, prompt: str) -> str:
        keywords = self._extract_keywords(prompt)
        kw_text = "、".join(keywords) if keywords else "本期主题"
        return (
            f"大家好，今天聊聊{kw_text}！\n\n"
            f"围绕{kw_text}，我们整理了最值得关注的几个要点：\n"
            "1. 基础背景快速了解；\n"
            "2. 三个冷知识，颠覆认知；\n"
            "3. 实用小贴士，马上能用。\n\n"
            "你还知道哪些有趣的点？评论区告诉我～"
        )

    def complete_json(self, system: str, prompt: str) -> dict:
        if "judge" in system.lower():
            return {
                "accuracy": 9,
                "style": 9,
                "compliance": 9,
                "feedback": "mock pass",
                "passed": True,
            }
        # 其他 JSON 请求的合理默认
        keywords = self._extract_keywords(prompt)
        return {
            "title": "今日冷知识分享",
            "keywords": keywords,
            "summary": "mock structured output",
        }

    @staticmethod
    def _extract_keywords(text: str) -> list[str]:
        """从 prompt 里提取候选关键词（中文/英文词），用于模板填充。"""
        words = re.findall(r"[一-鿿]{2,}|[A-Za-z][A-Za-z0-9_-]+", text)
        seen: list[str] = []
        for w in words:
            if w not in seen and w.lower() not in {"system", "prompt", "json"}:
                seen.append(w)
            if len(seen) >= 5:
                break
        return seen


def _configured_temperature() -> float | None:
    """OMNI_LLM_TEMPERATURE 未设置时返回 None，交由供应商用自己的默认值。"""
    raw = os.environ.get("OMNI_LLM_TEMPERATURE", "").strip()
    if not raw:
        return None
    try:
        return float(raw)
    except ValueError:
        logger.warning("ignoring invalid OMNI_LLM_TEMPERATURE=%r", raw)
        return None


def _configured_timeout() -> float:
    """单次请求的读超时秒数，模型越慢越需要调大。"""
    raw = os.environ.get("OMNI_LLM_TIMEOUT", "").strip()
    if not raw:
        return DEFAULT_TIMEOUT
    try:
        timeout = float(raw)
    except ValueError:
        logger.warning("ignoring invalid OMNI_LLM_TIMEOUT=%r", raw)
        return DEFAULT_TIMEOUT
    return timeout if timeout > 0 else DEFAULT_TIMEOUT


def get_llm() -> LLMClient:
    """按环境变量选择 LLM 实现：有 OMNI_LLM_API_KEY → OpenAI 兼容；否则 Mock。"""
    api_key = os.environ.get("OMNI_LLM_API_KEY", "").strip()
    if api_key:
        base_url = os.environ.get("OMNI_LLM_BASE_URL", "").strip() or None
        model = os.environ.get("OMNI_LLM_MODEL", "").strip() or None
        logger.info("Using OpenAICompatibleLLM (model=%s)", model or DEFAULT_MODEL)
        return OpenAICompatibleLLM(
            api_key=api_key,
            base_url=base_url,
            model=model,
            timeout=_configured_timeout(),
            temperature=_configured_temperature(),
        )
    logger.info("OMNI_LLM_API_KEY not set, falling back to MockLLM")
    return MockLLM()
