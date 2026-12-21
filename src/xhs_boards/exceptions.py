"""Typed exception hierarchy for Xiaohongshu Web API errors."""

from __future__ import annotations

from typing import Any


class XhsApiError(Exception):
    """Base error raised for Xiaohongshu API failures."""

    def __init__(self, message: str, *, code: Any = None, response: Any = None):
        super().__init__(message)
        self.code = code
        self.response = response


class NeedVerifyError(XhsApiError):
    """Raised when Xiaohongshu triggers captcha / human verification (HTTP 461/471)."""

    def __init__(self, verify_type: str = "unknown", verify_uuid: str = "unknown"):
        super().__init__(
            f"Captcha verification required (type={verify_type}, uuid={verify_uuid}). "
            "Open xiaohongshu.com in your browser, complete verification, then retry/resume."
        )
        self.verify_type = verify_type
        self.verify_uuid = verify_uuid


class IpBlockedError(XhsApiError):
    """Raised when Xiaohongshu rate-limits or blocks the current IP (code 300012)."""

    def __init__(self) -> None:
        super().__init__("IP blocked or rate-limited by Xiaohongshu (code 300012). Switch network or wait.")


class SessionExpiredError(XhsApiError):
    """Raised when cookies are missing, expired, or resolve to a guest session."""

    def __init__(self, message: str = "Session expired or not logged in. Run: xhs-boards login") -> None:
        super().__init__(message)


class SignatureError(XhsApiError):
    """Raised when request signature verification fails (code 300015)."""

    def __init__(self) -> None:
        super().__init__("Request signature rejected by Xiaohongshu (code 300015).")
