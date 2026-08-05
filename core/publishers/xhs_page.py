"""Playwright boundary for publishing an already-approved XHS draft."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol
from urllib.parse import urlparse, urlunparse

from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from playwright.sync_api import sync_playwright

from core.models.schemas import DraftContent
from core.publishers.xhs_errors import (
    XhsPageChangedError,
    XhsPublishRejectedError,
    XhsPublishUnknownError,
    XhsSessionExpiredError,
)


class XhsPageDriver(Protocol):
    """Browser boundary used by the account-aware XHS adapter."""

    def publish(
        self, storage_state: dict, draft: DraftContent, image_paths: list[Path]
    ) -> str: ...


@dataclass(frozen=True)
class XhsSelectors:
    """Creator-page selectors kept together so UI changes are localized."""

    file_input: str = 'input[type="file"]'
    title_input: str = 'input[placeholder*="标题"]'
    body_input: str = '[contenteditable="true"]'
    submit_button: str = 'button:has-text("发布")'
    failure_banner: str = '[role="alert"], .error-message, .toast-error'


class PlaywrightXhsPageDriver:
    """Submit a draft through the creator page using supplied session state."""

    _CREATOR_PUBLISH_URL = "https://creator.xiaohongshu.com/publish/publish"
    _POST_CLICK_TIMEOUT_MS = 30_000
    _FAILURE_CHECK_TIMEOUT_MS = 1_000

    def __init__(self, selectors: XhsSelectors | None = None) -> None:
        self._selectors = selectors or XhsSelectors()

    def publish(
        self, storage_state: dict, draft: DraftContent, image_paths: list[Path]
    ) -> str:
        with sync_playwright() as playwright:
            browser = None
            context = None
            try:
                browser = playwright.chromium.launch(headless=True)
                context = browser.new_context(storage_state=storage_state)
                page = context.new_page()
                page.goto(self._CREATOR_PUBLISH_URL, wait_until="domcontentloaded")
                if not self._is_creator_publish_url(page.url):
                    raise XhsSessionExpiredError()

                try:
                    page.set_input_files(
                        self._selectors.file_input, [str(path) for path in image_paths]
                    )
                    page.fill(self._selectors.title_input, draft.title)
                    page.fill(self._selectors.body_input, self._combined_body(draft))
                    page.click(self._selectors.submit_button)
                except PlaywrightTimeoutError:
                    raise XhsPageChangedError() from None

                try:
                    page.wait_for_url(
                        self._is_published_note_url,
                        timeout=self._POST_CLICK_TIMEOUT_MS,
                    )
                except PlaywrightTimeoutError:
                    if self._has_failure_banner(page):
                        raise XhsPublishRejectedError() from None
                    raise XhsPublishUnknownError() from None

                if self._has_failure_banner(page):
                    raise XhsPublishRejectedError()
                if not self._is_published_note_url(page.url):
                    raise XhsPublishUnknownError()
                return self._canonical_note_url(page.url)
            finally:
                self._close_quietly(context)
                self._close_quietly(browser)

    @classmethod
    def _is_creator_publish_url(cls, url: str) -> bool:
        parsed = urlparse(url)
        return (
            parsed.scheme == "https"
            and parsed.hostname == "creator.xiaohongshu.com"
            and parsed.path.rstrip("/") == "/publish/publish"
        )

    @staticmethod
    def _is_published_note_url(url: str) -> bool:
        parsed = urlparse(url)
        note_id = parsed.path.removeprefix("/explore/")
        return (
            parsed.scheme == "https"
            and parsed.netloc == "www.xiaohongshu.com"
            and parsed.hostname == "www.xiaohongshu.com"
            and parsed.username is None
            and parsed.password is None
            and parsed.port is None
            and re.fullmatch(r"[A-Za-z0-9_-]+", note_id) is not None
        )

    def _has_failure_banner(self, page: object) -> bool:
        try:
            return bool(
                page.locator(self._selectors.failure_banner).is_visible(
                    timeout=self._FAILURE_CHECK_TIMEOUT_MS
                )
            )
        except PlaywrightTimeoutError:
            return False

    @staticmethod
    def _combined_body(draft: DraftContent) -> str:
        tags = " ".join(f"#{tag.lstrip('#')}" for tag in draft.tags)
        return f"{draft.body}\n{tags}" if tags else draft.body

    @staticmethod
    def _canonical_note_url(url: str) -> str:
        parsed = urlparse(url)
        return urlunparse((parsed.scheme, parsed.netloc, parsed.path, "", "", ""))

    @staticmethod
    def _close_quietly(resource: object | None) -> None:
        if resource is None:
            return
        try:
            resource.close()
        except Exception:
            pass
