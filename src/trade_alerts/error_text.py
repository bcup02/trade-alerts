"""Exception text that is safe to log, store and show (f-112).

A connection failure from ``requests`` carries the whole request URL, and a signed exchange request puts the timestamp and the
signature in it (a Telegram URL puts the bot token in it).  So:

* a transport exception -- raised itself, or chained under another one (``raise ... from`` / raised while handling it) -- is
  reduced to class names plus the HTTP status.  Neither its message nor the wrapper's is read.  What an exchange said when
  it refused is kept from the response *body* (f-113): an integer ``code``, and ``msg`` only if every character of it is in
  a short list that cannot spell a query string;
* every other exception keeps its message, except that:

  - after the word ``signature``, unless an ordinary sentence follows ("Signature for this request is not valid."), the whole
    rest of the message is dropped -- whatever wraps the value (query, JSON, repr, escaped or URL-encoded any number of times);
  - any run of 64 or more hex digits (the length of an HMAC signature) and a Telegram bot token are masked.

:class:`SafeFormatter` and :func:`install_safe_errors` apply the same to tracebacks, which otherwise repeat every message in
the exception chain.

This does not make arbitrary text safe: another kind of secret, quoted by an exception with no transport error chained to it,
is not recognised.
"""
from __future__ import annotations

import logging
import re
import sys
import traceback

import requests

# cut, not matched: enumerating the ways a value can be quoted or encoded never ends
_SIGNATURE_TAIL = re.compile(r"(signature)(?!s?(?:\s+[A-Za-z]|\.|$)).+", re.IGNORECASE | re.DOTALL)
_LONG_HEX = re.compile(r"[0-9a-fA-F]{64,}")
_BOT_TOKEN = re.compile(r"(bot)\d+(?::|%(?:25)*3A)[\w-]+", re.IGNORECASE)
# no "=", "&", "?" or "%": a query string, plain or encoded, cannot be written with these
_PLAIN_REASON = re.compile(r"[A-Za-z0-9 .,:;'_*()\[\]/-]{1,200}")
_CHAIN = 5


def _transport_error(exc: BaseException) -> requests.RequestException | None:
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        if isinstance(current, requests.RequestException):
            return current
        seen.add(id(current))
        current = current.__cause__ or (None if current.__suppress_context__ else current.__context__)
    return None


def _redact(text: str) -> str:
    text = _SIGNATURE_TAIL.sub(r"\1<redacted>", text)
    return _BOT_TOKEN.sub(r"\1<redacted>", _LONG_HEX.sub("<redacted>", text))


def _exchange_reason(transport: requests.RequestException) -> str:
    """`` code=N msg=...`` from a JSON error body shaped like an exchange's, or nothing."""
    try:
        body = transport.response.json()
        code = body["code"]
        msg = body.get("msg")
    except Exception:  # noqa: BLE001 -- no response, not JSON, not that shape: there is nothing to add
        return ""
    if type(code) is not int or abs(code) >= 10**7:
        return ""
    said = f" code={code}"
    if isinstance(msg, str) and _PLAIN_REASON.fullmatch(msg):
        said += f" msg={_redact(msg)}"
    return said


def error_message(exc: BaseException) -> str:
    """What may be said about ``exc`` besides its class name."""
    transport = _transport_error(exc)
    if transport is None:
        return _redact(str(exc))
    status = getattr(getattr(transport, "response", None), "status_code", None)
    summary = f"status={status}{_exchange_reason(transport)}" if isinstance(status, int) else "request failed"
    return summary if transport is exc else f"wraps {type(transport).__name__}: {summary}"


def describe_error(exc: BaseException) -> str:
    """``ClassName: message`` with the message made safe."""
    return f"{type(exc).__name__}: {error_message(exc)}"


def _safe_line(exc: BaseException) -> str:
    try:
        return describe_error(exc)
    except Exception:  # noqa: BLE001 -- a message that cannot be rendered is not repeated at all
        return type(exc).__name__


def safe_traceback(exc: BaseException) -> str:
    """The chain of ``exc`` as Python would print it -- frames, oldest cause first -- with each message made safe."""
    chain: list[BaseException] = []
    current: BaseException | None = exc
    while current is not None and current not in chain and len(chain) < _CHAIN:
        chain.append(current)
        current = current.__cause__ or (None if current.__suppress_context__ else current.__context__)
    blocks = []
    for link in reversed(chain):
        frames = "".join(traceback.format_list(traceback.extract_tb(link.__traceback__)))
        head = "Traceback (most recent call last):\n" if frames else ""
        blocks.append(f"{head}{frames}{_safe_line(link)}")
    return "\n\nwhich led to:\n\n".join(blocks)


class SafeFormatter(logging.Formatter):
    """A ``logging.Formatter`` whose ``exc_info`` / ``log.exception`` output goes through :func:`safe_traceback`."""

    def format(self, record: logging.LogRecord) -> str:
        if record.exc_info:  # another formatter may have cached the raw text on the record
            record.exc_text = None
        text = super().format(record)
        record.exc_text = None  # and no later one is to reuse ours
        return text

    def formatException(self, ei) -> str:
        return safe_traceback(ei[1]) if ei[1] is not None else ""


def _excepthook(kind, value, trace) -> None:
    if value is None:
        print(kind.__name__, file=sys.stderr, flush=True)
    else:
        print(safe_traceback(value.with_traceback(trace)), file=sys.stderr, flush=True)


def install_safe_errors(fmt: str | None = None) -> None:
    """For a program's entry point, after ``logging.basicConfig``: every root handler and every uncaught exception print
    messages made safe.  ``fmt`` replaces the handlers' format; without it each keeps its own."""
    for handler in logging.getLogger().handlers:
        old = handler.formatter
        keep = fmt or (old._fmt if old is not None else None)
        handler.setFormatter(SafeFormatter(keep, old.datefmt if old is not None else None))
    sys.excepthook = _excepthook


__all__ = ["SafeFormatter", "describe_error", "error_message", "install_safe_errors", "safe_traceback"]
