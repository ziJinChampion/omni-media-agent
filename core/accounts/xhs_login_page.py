"""Headed, human-assisted Playwright browser boundary for XHS re-login."""

from __future__ import annotations

from typing import Protocol
from urllib.parse import urlparse

from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from playwright.sync_api import sync_playwright


class XhsLoginDriver(Protocol):
    """Browser boundary that returns a complete authenticated storage state."""

    def run(self, login_identifier: str | None, timeout_seconds: int) -> dict: ...


class PlaywrightXhsLoginDriver:
    """Open a real browser and let the operator complete every verification step."""

    _CREATOR_URL = "https://creator.xiaohongshu.com/"
    _AUTHENTICATED_CREATOR_MARKER = 'a[href*="/publish/"]'
    _AUTHENTICATED_SESSION_COOKIES = frozenset({"web_session"})
    _AUTHENTICATED_CREATOR_PATHS = frozenset({"/publish/publish"})

    def run(self, login_identifier: str | None, timeout_seconds: int) -> dict:
        """Wait for creator-only authentication evidence and return state.

        ``login_identifier`` is deliberately not submitted automatically. The
        operator controls QR, SMS, captcha, risk-control, and any other login
        interaction in the headed browser.
        """
        del login_identifier
        browser = None
        context = None
        try:
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(headless=False)
                context = browser.new_context()
                page = context.new_page()
                page.goto(self._CREATOR_URL, wait_until="domcontentloaded")
                page.wait_for_selector(
                    self._AUTHENTICATED_CREATOR_MARKER,
                    state="visible",
                    timeout=timeout_seconds * 1000,
                )
                if not self._is_authenticated_creator_url(
                    page.url
                ) or not self._has_authenticated_session_cookie(context.cookies()):
                    raise TimeoutError("interactive login timed out")
                return context.storage_state()
        except PlaywrightTimeoutError as exc:
            raise TimeoutError("interactive login timed out") from exc
        finally:
            try:
                if context is not None:
                    context.close()
            finally:
                if browser is not None:
                    browser.close()

    @classmethod
    def _is_authenticated_creator_url(cls, url: str) -> bool:
        parsed = urlparse(url)
        return (
            parsed.scheme == "https"
            and parsed.netloc == "creator.xiaohongshu.com"
            and parsed.path in cls._AUTHENTICATED_CREATOR_PATHS
        )

    @classmethod
    def _has_authenticated_session_cookie(cls, cookies: list[dict]) -> bool:
        return any(
            cookie.get("name") in cls._AUTHENTICATED_SESSION_COOKIES
            and bool(cookie.get("value"))
            and cls._is_xiaohongshu_cookie_domain(cookie.get("domain", ""))
            for cookie in cookies
        )

    @staticmethod
    def _is_xiaohongshu_cookie_domain(domain: object) -> bool:
        normalized = str(domain).lstrip(".").lower()
        return normalized == "xiaohongshu.com" or normalized.endswith(
            ".xiaohongshu.com"
        )
