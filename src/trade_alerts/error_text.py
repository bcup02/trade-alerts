"""Exception text that is safe to log, store and show (f-112, f-113).

A connection failure from ``requests`` carries the whole request URL, and a signed exchange request puts the timestamp and the
signature in it (a Telegram URL puts the bot token in it).  So:

* a transport exception -- raised itself, chained under another one (``raise ... from`` / raised while handling it) or inside
  an exception group -- is reduced to class names plus the HTTP status.  Neither its message nor the wrapper's is read;
* from the response *body* of a refused request only two things are repeated: a negative four-digit-or-shorter ``code``, and
  ``msg`` if it is exactly one of the exchange's fixed sentences listed here.  Text from outside is never judged by its shape;
* every other exception keeps its message, except that:

  - after the word ``signature``, unless an ordinary sentence follows ("Signature for this request is not valid."), the whole
    rest of the message is dropped -- whatever wraps the value (query, JSON, repr, escaped or URL-encoded any number of times);
  - any run of 64 or more hex digits (the length of an HMAC signature) and a Telegram bot token are masked;
  - an exception group is named by how many it holds;

* a traceback names file, line and function only -- never a source line or a local.

:class:`SafeFormatter` and :func:`install_safe_errors` apply this to ``exc_info`` / ``log.exception`` on the root handlers that
exist when it is called, and to uncaught exceptions of the main thread and of ``threading`` threads.  NOT covered: handlers
added later or on other loggers, an exception passed as a log message or argument (use :func:`describe_error`),
``stack_info``, ``print``, ``traceback.print_exc``, asyncio's handler and ``sys.unraisablehook``.

This does not make arbitrary text safe: another kind of secret, quoted by an exception with no transport error chained to it,
is not recognised.
"""
from __future__ import annotations

import copy
import logging
import re
import sys
import threading
import traceback

import requests

# cut, not matched: enumerating the ways a value can be quoted or encoded never ends
_SIGNATURE_TAIL = re.compile(r"(signature)(?!s?(?:\s+[A-Za-z]|\.|$)).+", re.IGNORECASE | re.DOTALL)
_LONG_HEX = re.compile(r"[0-9a-fA-F]{64,}")
_BOT_TOKEN = re.compile(r"(bot)\d+(?::|%(?:25)*3A)[\w-]+", re.IGNORECASE)
# compared whole and repeated from here, never matched by shape; anything else leaves only the code
_KNOWN_REASONS = frozenset({
    "Account has insufficient balance for requested action.",
    "API-key format invalid.",
    "Duplicate order sent.",
    "Invalid API-key, IP, or permissions for action.",
    "Invalid symbol.",
    "Margin is insufficient.",
    "Market is closed.",
    "Order does not exist.",
    "Order would immediately trigger.",
    "Precision is over the maximum defined for this asset.",
    "Quantity less than or equal to zero.",
    "ReduceOnly Order is rejected.",
    "Signature for this request is not valid.",
    "Stop price would trigger immediately.",
    "This symbol is not permitted for this account.",
    "Timestamp for this request is outside of the recvWindow.",
    "Unknown order sent.",
    *(f"Filter failure: {name}" for name in (
        "LOT_SIZE", "MARKET_LOT_SIZE", "MAX_NUM_ORDERS", "MAX_POSITION", "MIN_NOTIONAL", "NOTIONAL", "PERCENT_PRICE",
        "PERCENT_PRICE_BY_SIDE", "PRICE_FILTER")),
})
_CHAIN = 5
_MEMBERS = 5


# Every boundary below that renders or prints catches BaseException, not Exception: an exception's own ``__str__`` can raise
# KeyboardInterrupt or anything else, and whatever escaped here would be printed raw by Python or logging.  The price is that
# a real interrupt landing inside one rendering is swallowed; nothing outside these few lines is affected.


def _members(exc: BaseException) -> tuple:
    """What an exception group holds (the builtin of 3.11 or its backport); empty for anything else."""
    if not any(cls.__name__ == "BaseExceptionGroup" for cls in type(exc).__mro__):
        return ()
    held = getattr(exc, "exceptions", ())
    return held if isinstance(held, tuple) else ()


def _cause_of(exc: BaseException) -> BaseException | None:
    return exc.__cause__ or (None if exc.__suppress_context__ else exc.__context__)


def _transport_error(exc: BaseException) -> requests.RequestException | None:
    seen: set[int] = set()
    waiting: list[BaseException | None] = [exc]
    while waiting:
        current = waiting.pop(0)
        if current is None or id(current) in seen:
            continue
        if isinstance(current, requests.RequestException):
            return current
        seen.add(id(current))
        waiting.extend((_cause_of(current), *_members(current)))
    return None


def _redact(text: str) -> str:
    text = _SIGNATURE_TAIL.sub(r"\1<redacted>", text)
    return _BOT_TOKEN.sub(r"\1<redacted>", _LONG_HEX.sub("<redacted>", text))


def _exchange_reason(transport: requests.RequestException) -> str:
    """`` code=N msg=...`` from a JSON error body shaped like an exchange's, or nothing."""
    try:
        body = transport.response.json()
        code = body["code"]
        if type(code) is not int or not -10000 < code < 0:
            return ""
        msg = body.get("msg")
        known = isinstance(msg, str) and msg in _KNOWN_REASONS
        return f" code={code} msg={msg}" if known else f" code={code}"
    except BaseException:  # noqa: BLE001 -- no response, not JSON, not that shape: there is nothing to add
        return ""


def error_message(exc: BaseException) -> str:
    """What may be said about ``exc`` besides its class name.  Never raises."""
    try:
        transport = _transport_error(exc)
        if transport is None:
            held = len(_members(exc))
            return f"{held} sub-exceptions" if held else _redact(str(exc))
        status = getattr(getattr(transport, "response", None), "status_code", None)
        summary = f"status={status}{_exchange_reason(transport)}" if isinstance(status, int) else "request failed"
        return summary if transport is exc else f"wraps {type(transport).__name__}: {summary}"
    except BaseException:  # noqa: BLE001 -- a message that cannot be judged is not repeated at all
        return "<message unavailable>"


def describe_error(exc: BaseException) -> str:
    """``ClassName: message`` with the message made safe."""
    return f"{type(exc).__name__}: {error_message(exc)}"


def _block(exc: BaseException, seen: set[int]) -> str:
    """One chain, oldest cause first; a group's members follow it."""
    chain: list[BaseException] = []
    current: BaseException | None = exc
    while current is not None and id(current) not in seen and len(chain) < _CHAIN:
        seen.add(id(current))  # by identity: an exception may define its own ``==``
        chain.append(current)
        current = _cause_of(current)
    omitted = current is not None and id(current) not in seen
    blocks = ["(earlier causes omitted)"] if omitted else []
    for link in reversed(chain):
        # walked by hand: traceback.extract_tb would read and repeat the source lines
        frames = "".join(f'  File "{frame.f_code.co_filename}", line {line}, in {frame.f_code.co_name}\n'
                         for frame, line in traceback.walk_tb(link.__traceback__))
        head = "Traceback (most recent call last):\n" if frames else ""
        text = f"{head}{frames}{describe_error(link)}"
        held = _members(link)
        for number, member in enumerate(held[:_MEMBERS], 1):
            text += f"\n  sub-exception {number}:\n" + _block(member, seen)
        if len(held) > _MEMBERS:
            text += f"\n  ({len(held) - _MEMBERS} more sub-exceptions omitted)"
        blocks.append(text)
    return "\n\nwhich led to:\n\n".join(blocks)


def safe_traceback(exc: BaseException) -> str:
    """The chain of ``exc`` with the place of every frame and each message made safe.  Never raises."""
    try:
        return _block(exc, set())
    except BaseException:  # noqa: BLE001 -- raising here would make logging or the hook print the raw one
        return f"{type(exc).__name__} (details unavailable)"


class SafeFormatter(logging.Formatter):
    """A ``logging.Formatter`` whose ``exc_info`` output goes through :func:`safe_traceback`.  With ``inner`` the layout
    stays that formatter's (style, datefmt, its own ``format``); it is handed a copy of the record without the exception."""

    def __init__(self, fmt: str | None = None, datefmt: str | None = None, *, inner: logging.Formatter | None = None) -> None:
        super().__init__(fmt, datefmt)
        self._inner = inner or logging.Formatter(fmt, datefmt)

    def format(self, record: logging.LogRecord) -> str:
        try:
            if record.exc_info or record.exc_text:  # exc_text: another formatter may have cached the raw text
                error = record.exc_info[1] if record.exc_info else None
                record = copy.copy(record)
                record.exc_text = safe_traceback(error) if error is not None else None
                record.exc_info = None
            return self._inner.format(record)
        except BaseException:  # noqa: BLE001 -- logging's own handleError would print the raw record
            return f"{record.levelname} {record.name}: (log record could not be formatted)"


def _uncaught(kind, value, trace) -> None:
    try:
        text = kind.__name__ if value is None else safe_traceback(value.with_traceback(trace))
        print(text, file=sys.stderr, flush=True)
    except BaseException:  # noqa: BLE001 -- raising here would make Python print the raw one
        pass


def _uncaught_in_thread(args) -> None:
    if args.exc_type is not SystemExit:  # threading stays silent on it
        _uncaught(args.exc_type, args.exc_value, args.exc_traceback)


def install_safe_errors() -> None:
    """For a program's entry point, after its logging is set up (see the module docstring for what stays uncovered)."""
    for handler in logging.getLogger().handlers:
        if not isinstance(handler.formatter, SafeFormatter):
            handler.setFormatter(SafeFormatter(inner=handler.formatter))
    sys.excepthook = _uncaught
    threading.excepthook = _uncaught_in_thread


__all__ = ["SafeFormatter", "describe_error", "error_message", "install_safe_errors", "safe_traceback"]
