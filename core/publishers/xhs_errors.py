"""Typed, operator-safe failures for the XHS publishing boundary."""

from __future__ import annotations


class XhsPublishError(RuntimeError):
    """Base error whose message is safe to persist or show to an operator."""

    default_safe_message = "XHS publishing failed"

    def __init__(self, *_internal_details: object) -> None:
        """Keep caller-supplied diagnostics out of the operator-safe message."""
        self.safe_message = self.default_safe_message
        super().__init__(self.safe_message)


class XhsSessionExpiredError(XhsPublishError):
    """The stored creator session redirected to a login or untrusted page."""

    default_safe_message = "XHS session expired; sign in again"


class XhsDraftValidationError(XhsPublishError):
    """The draft cannot be submitted under XHS publishing constraints."""

    default_safe_message = "XHS draft validation failed: 1–9 HTTPS images required"


class XhsAssetDownloadError(XhsPublishError):
    """An image could not be safely downloaded and validated."""

    default_safe_message = "XHS image download failed"


class XhsPageChangedError(XhsPublishError):
    """The creator page no longer exposes the expected controls."""

    default_safe_message = "XHS creator page changed; publishing was not attempted"


class XhsPublishRejectedError(XhsPublishError):
    """The creator page explicitly rejected the post."""

    default_safe_message = "XHS rejected the post"


class XhsPublishUnknownError(XhsPublishError):
    """The submit action completed without a reliable success or rejection signal."""

    default_safe_message = "XHS publish result is unknown; check the creator console"
