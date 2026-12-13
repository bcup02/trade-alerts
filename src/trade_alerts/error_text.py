"""Exception text that is safe to log, store and show (f-112).

A connection failure from ``requests`` carries the whole request URL, and a signed exchange request puts the timestamp and the
signature in it (a Telegram URL puts the bot token in it).  So:

* a transport exception -- raised itself, or chained under another one (``raise ... from`` / raised while handling it) -- is
  reduced to class names plus the HTTP status.  Neither its message nor the wrapper's is read;
* every other exception keeps its message, except that:

  - after the word ``signature``, unless an ordinary sentence follows ("Signature for this request is not valid."), the whole
    rest of the message is dropped -- whatever wraps the value (query, JSON, repr, escaped or URL-encoded any number of times);
  - any run of 64 or more hex digits (the length of an HMAC signature) and a Telegram bot token are masked.

This does not make arbitrary text safe: another kind of secret, quoted by an exception with no transport error chained to it,
is not recognised.
"""
from __future__ import annotations

import re

import requests

# cut, not matched: enumerating the ways a value can be quoted or encoded never ends
_SIGNATURE_TAIL = re.compile(r"(signature)(?!s?(?:\s+[A-Za-z]|\.|$)).+", re.IGNORECASE | re.DOTALL)
_LONG_HEX = re.compile(r"[0-9a-fA-F]{64,}")
_BOT_TOKEN = re.compile(r"(bot)\d+(?::|%(?:25)*3A)[\w-]+", re.IGNORECASE)


def _transport_error(exc: BaseException) -> requests.RequestException | None:
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        if isinstance(current, requests.RequestException):
            return current
        seen.add(id(current))
        current = current.__cause__ or (None if current.__suppress_context__ else current.__context__)
    return None


def error_message(exc: BaseException) -> str:
    """What may be said about ``exc`` besides its class name."""
    transport = _transport_error(exc)
    if transport is None:
        text = _SIGNATURE_TAIL.sub(r"\1<redacted>", str(exc))
        return _BOT_TOKEN.sub(r"\1<redacted>", _LONG_HEX.sub("<redacted>", text))
    status = getattr(getattr(transport, "response", None), "status_code", None)
    summary = f"status={status}" if isinstance(status, int) else "request failed"
    return summary if transport is exc else f"wraps {type(transport).__name__}: {summary}"


def describe_error(exc: BaseException) -> str:
    """``ClassName: message`` with the message made safe."""
    return f"{type(exc).__name__}: {error_message(exc)}"


__all__ = ["describe_error", "error_message"]
