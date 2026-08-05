"""Tests for the XHS Playwright boundary using fake browser objects only."""

from __future__ import annotations

from pathlib import Path

import pytest
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

from core.models.schemas import DraftContent
from core.publishers.xhs_errors import (
    XhsPageChangedError,
    XhsPublishRejectedError,
    XhsPublishUnknownError,
    XhsSessionExpiredError,
)
from core.publishers.xhs_page import PlaywrightXhsPageDriver


class FakeLocator:
    def __init__(self, visible: bool = False) -> None:
        self._visible = visible

    def is_visible(self, timeout: int) -> bool:
        assert timeout == 1_000
        return self._visible


class FakePage:
    def __init__(
        self,
        *,
        initial_url: str = "https://creator.xiaohongshu.com/publish/publish",
        result_url: str = "https://www.xiaohongshu.com/explore/note-123?from=creator",
        upload_error: Exception | None = None,
        post_click_error: Exception | None = None,
        rejection_visible: bool = False,
    ) -> None:
        self.url = initial_url
        self.result_url = result_url
        self.upload_error = upload_error
        self.post_click_error = post_click_error
        self.rejection_visible = rejection_visible
        self.uploaded: list[str] | None = None
        self.fills: list[tuple[str, str]] = []
        self.clicks: list[str] = []

    def goto(self, url: str, *, wait_until: str) -> None:
        assert url == "https://creator.xiaohongshu.com/publish/publish"
        assert wait_until == "domcontentloaded"

    def set_input_files(self, selector: str, paths: list[str]) -> None:
        if self.upload_error is not None:
            raise self.upload_error
        self.uploaded = paths

    def fill(self, selector: str, value: str) -> None:
        self.fills.append((selector, value))

    def click(self, selector: str) -> None:
        self.clicks.append(selector)

    def wait_for_url(self, predicate, *, timeout: int) -> None:
        assert timeout == 30_000
        if self.post_click_error is not None:
            raise self.post_click_error
        self.url = self.result_url

    def locator(self, selector: str) -> FakeLocator:
        return FakeLocator(self.rejection_visible)


class FakeContext:
    def __init__(self, page: FakePage) -> None:
        self.page = page
        self.closed = False
        self.events: list[str] = []
        self.close_error: Exception | None = None

    def new_page(self) -> FakePage:
        return self.page

    def close(self) -> None:
        self.closed = True
        self.events.append("context")
        if self.close_error is not None:
            raise self.close_error


class FakeBrowser:
    def __init__(self, context: FakeContext) -> None:
        self.context = context
        self.closed = False
        self.storage_state: dict | None = None
        self.close_error: Exception | None = None

    def new_context(self, *, storage_state: dict) -> FakeContext:
        self.storage_state = storage_state
        return self.context

    def close(self) -> None:
        self.closed = True
        self.context.events.append("browser")
        if self.close_error is not None:
            raise self.close_error


class FakePlaywright:
    def __init__(self, browser: FakeBrowser) -> None:
        self.chromium = self
        self.browser = browser

    def __enter__(self) -> "FakePlaywright":
        return self

    def __exit__(self, *_: object) -> None:
        self.browser.context.events.append("playwright")
        return None

    def launch(self, *, headless: bool) -> FakeBrowser:
        assert headless is True
        return self.browser


def _draft() -> DraftContent:
    return DraftContent(
        title="A cat", body="A very good cat", tags=["pets", "cute"], image_urls=[]
    )


def _driver_with(monkeypatch, page: FakePage) -> tuple[PlaywrightXhsPageDriver, FakeBrowser]:
    context = FakeContext(page)
    browser = FakeBrowser(context)
    playwright = FakePlaywright(browser)
    monkeypatch.setattr("core.publishers.xhs_page.sync_playwright", lambda: playwright)
    return PlaywrightXhsPageDriver(), browser


def test_publish_uploads_content_and_returns_canonical_note_url(monkeypatch, tmp_path) -> None:
    """A successful creator flow sends all draft fields and strips callback query text."""
    page = FakePage()
    driver, browser = _driver_with(monkeypatch, page)
    assets = [tmp_path / "one.jpg", tmp_path / "two.jpg"]

    result = driver.publish({"cookies": []}, _draft(), assets)

    assert result == "https://www.xiaohongshu.com/explore/note-123"
    assert browser.storage_state == {"cookies": []}
    assert page.uploaded == [str(path) for path in assets]
    assert [value for _, value in page.fills] == ["A cat", "A very good cat\n#pets #cute"]
    assert len(page.clicks) == 1
    assert browser.context.closed is True
    assert browser.closed is True


def test_publish_treats_login_redirect_as_expired_session_and_closes_resources(
    monkeypatch, tmp_path
) -> None:
    """A creator hostname alone is insufficient evidence of an authenticated page."""
    page = FakePage(initial_url="https://creator.xiaohongshu.com/login")
    driver, browser = _driver_with(monkeypatch, page)

    with pytest.raises(XhsSessionExpiredError):
        driver.publish({}, _draft(), [tmp_path / "one.jpg"])

    assert browser.context.closed is True
    assert browser.closed is True


def test_publish_rejects_creator_suffix_host_without_label_boundary(monkeypatch, tmp_path) -> None:
    """An attacker-controlled suffix host cannot be accepted as the creator host."""
    page = FakePage(initial_url="https://evilcreator.xiaohongshu.com/publish/publish")
    driver, _ = _driver_with(monkeypatch, page)

    with pytest.raises(XhsSessionExpiredError):
        driver.publish({}, _draft(), [tmp_path / "one.jpg"])


def test_publish_maps_missing_upload_selector_to_page_changed(monkeypatch, tmp_path) -> None:
    """UI selector regressions are distinguishable from session and publish failures."""
    page = FakePage(upload_error=PlaywrightTimeoutError("selector missing"))
    driver, browser = _driver_with(monkeypatch, page)

    with pytest.raises(XhsPageChangedError):
        driver.publish({}, _draft(), [tmp_path / "one.jpg"])

    assert browser.context.closed is True
    assert browser.closed is True


def test_publish_maps_visible_failure_banner_to_rejection(monkeypatch, tmp_path) -> None:
    """The publisher reports an explicit platform rejection, not an ambiguous timeout."""
    page = FakePage(
        post_click_error=PlaywrightTimeoutError("no redirect"), rejection_visible=True
    )
    driver, _ = _driver_with(monkeypatch, page)

    with pytest.raises(XhsPublishRejectedError):
        driver.publish({}, _draft(), [tmp_path / "one.jpg"])


def test_publish_maps_post_click_timeout_to_unknown(monkeypatch, tmp_path) -> None:
    """No redirect or rejection banner leaves post status unknown for reconciliation."""
    page = FakePage(post_click_error=PlaywrightTimeoutError("no redirect"))
    driver, _ = _driver_with(monkeypatch, page)

    with pytest.raises(XhsPublishUnknownError):
        driver.publish({}, _draft(), [tmp_path / "one.jpg"])


def test_publish_rejects_noncanonical_explore_subdomains(monkeypatch, tmp_path) -> None:
    """Only the public www canonical note URL can confirm a successful publish."""
    page = FakePage(result_url="https://creator.xiaohongshu.com/explore/note-123")
    driver, _ = _driver_with(monkeypatch, page)

    with pytest.raises(XhsPublishUnknownError):
        driver.publish({}, _draft(), [tmp_path / "one.jpg"])


@pytest.mark.parametrize(
    "result_url",
    [
        "https://www.xiaohongshu.com/explore/",
        "https://www.xiaohongshu.com/explore/note-123/other",
        "https://www.xiaohongshu.com/explore/note%20123",
        "https://www.xiaohongshu.com:444/explore/note-123",
        "https://user@www.xiaohongshu.com/explore/note-123",
    ],
)
def test_publish_rejects_malformed_canonical_note_paths(monkeypatch, tmp_path, result_url) -> None:
    """The note identifier must be one nonempty URL-safe path segment."""
    page = FakePage(result_url=result_url)
    driver, _ = _driver_with(monkeypatch, page)

    with pytest.raises(XhsPublishUnknownError):
        driver.publish({}, _draft(), [tmp_path / "one.jpg"])


def test_publish_closes_browser_resources_before_playwright_manager_exits(
    monkeypatch, tmp_path
) -> None:
    """Browser/context cleanup must happen while the Playwright manager is live."""
    page = FakePage(initial_url="https://creator.xiaohongshu.com/login")
    driver, browser = _driver_with(monkeypatch, page)

    with pytest.raises(XhsSessionExpiredError):
        driver.publish({}, _draft(), [tmp_path / "one.jpg"])

    assert browser.context.events == ["context", "browser", "playwright"]


def test_publish_preserves_primary_typed_error_when_cleanup_fails(monkeypatch, tmp_path) -> None:
    """Cleanup failures must not turn a safe session failure into a raw exception."""
    page = FakePage(initial_url="https://creator.xiaohongshu.com/login")
    driver, browser = _driver_with(monkeypatch, page)
    browser.context.close_error = RuntimeError("cleanup token")

    with pytest.raises(XhsSessionExpiredError):
        driver.publish({}, _draft(), [tmp_path / "one.jpg"])

    assert browser.context.closed is True
    assert browser.closed is True
