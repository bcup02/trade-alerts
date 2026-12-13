"""Exception text that is safe to log, store and show (f-112).

A connection failure from ``requests`` carries the whole request URL, and a signed exchange request puts the timestamp and the
signature in it.  So a transport exception is reduced to its class name (plus the HTTP status, if any) -- its message is
never read.  Every other exception keeps its message; a ``signature=`` in it (a wrapper that quoted a transport error) is
masked as well.
"""
from __future__ import annotations

import re

import requests

_SIGNATURE = re.compile(r"(signature=)[^&\s'\")]+", re.IGNORECASE)


def error_message(exc: BaseException) -> str:
    """What may be said about ``exc`` besides its class name."""
    if isinstance(exc, requests.RequestException):
        status = getattr(getattr(exc, "response", None), "status_code", None)
        return f"status={status}" if isinstance(status, int) else "request failed"
    return _SIGNATURE.sub(r"\1<redacted>", str(exc))


def describe_error(exc: BaseException) -> str:
    """``ClassName: message`` with the message made safe."""
    return f"{type(exc).__name__}: {error_message(exc)}"


__all__ = ["describe_error", "error_message"]
