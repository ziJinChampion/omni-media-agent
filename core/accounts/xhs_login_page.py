"""Headed, human-assisted Playwright browser boundary for XHS re-login."""

from __future__ import annotations

from typing import Protocol

from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from playwright.sync_api import sync_playwright


class XhsLoginDriver(Protocol):
    """Browser boundary that returns a complete authenticated storage state."""

    def run(self, login_identifier: str | None, timeout_seconds: int) -> dict: ...


class PlaywrightXhsLoginDriver:
    """Open a real browser and let the operator complete every verification step."""

    _CREATOR_URL = "https://creator.xiaohongshu.com/"

    def run(self, login_identifier: str | None, timeout_seconds: int) -> dict:
        """Wait for a creator-area URL and return the resulting browser state.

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
                page.wait_for_url(
                    lambda url: url.startswith(self._CREATOR_URL),
                    timeout=timeout_seconds * 1000,
                )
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
