"""f-112: a connection failure's message carries the signed request URL; it must not reach a log, a snapshot or a notice."""
from __future__ import annotations

import builtins
import io
import json
import logging
import sys
import threading
from urllib.parse import quote, quote_plus

import pytest
import requests

from trade_alerts import error_text
from trade_alerts.core import AlertDispatcher
from trade_alerts.binance_reconcile_fetch import BinanceReconcileParams, fetch
from trade_alerts.error_text import SafeFormatter, describe_error, error_message, install_safe_errors, safe_traceback

_URL = "/fapi/v2/balance?timestamp=1&recvWindow=5000&signature=deadbeefcafe"


def _http_error(status):
    response = requests.Response()
    response.status_code = status
    return requests.HTTPError(f"{status} for url: https://x{_URL}", response=response)


@pytest.mark.parametrize(("exc", "expected"), [
    (requests.ConnectionError(f"Max retries exceeded with url: {_URL}"), "ConnectionError: request failed"),
    (requests.ReadTimeout(f"timed out: {_URL}"), "ReadTimeout: request failed"),
    (_http_error(503), "HTTPError: status=503"),
    (RuntimeError(f"wrapped: {_URL}"), "RuntimeError: wrapped: /fapi/v2/balance?timestamp=1&recvWindow=5000&signature<redacted>"),
    (ValueError("no trade t1"), "ValueError: no trade t1"),
    (RuntimeError('exchange error: {"signature": "deadbeefcafe"}'), 'RuntimeError: exchange error: {"signature<redacted>'),
    (RuntimeError("wrapped request: signature%3Ddeadbeefcafe&x=1"), "RuntimeError: wrapped request: signature<redacted>"),
    (RuntimeError("Signature for this request is not valid."), "RuntimeError: Signature for this request is not valid."),
    (RuntimeError("bad value " + "ab" * 32 + " in row"), "RuntimeError: bad value <redacted> in row"),
    (RuntimeError("path %2Fbot123%3Adeadbeef-_x/send"), "RuntimeError: path %2Fbot<redacted>/send"),
    (RuntimeError("POST https://api.telegram.org/bot123:deadbeef-_x/sendMessage"),
     "RuntimeError: POST https://api.telegram.org/bot<redacted>/sendMessage"),
])
def test_describe_error(exc, expected):
    assert describe_error(exc) == expected and "deadbeef" not in error_message(exc)


def _raise_from(inner, *, cause=True):
    """A wrapper that quotes the transport error in a shape no pattern would recognise."""
    try:
        try:
            raise inner
        except requests.RequestException as exc:
            if cause:
                raise RuntimeError(f"lookup failed: sig={_URL}") from exc
            raise RuntimeError(f"lookup failed: sig={_URL}")
    except RuntimeError as outer:
        return outer


@pytest.mark.parametrize("cause", [True, False])
def test_a_wrapped_transport_error_drops_the_wrappers_text_too(cause):
    assert describe_error(_raise_from(requests.ConnectionError(_URL), cause=cause)) == "RuntimeError: wraps ConnectionError: request failed"
    assert describe_error(_raise_from(_http_error(401), cause=cause)) == "RuntimeError: wraps HTTPError: status=401"


def test_a_suppressed_context_keeps_the_domain_message():
    try:
        try:
            raise requests.ConnectionError(_URL)
        except requests.ConnectionError:
            raise ValueError("no trade t1") from None
    except ValueError as exc:
        assert describe_error(exc) == "ValueError: no trade t1"


def test_a_failed_alert_logs_no_bot_token_and_no_traceback(caplog):
    class Channel:
        name = "telegram"

        def send(self, text, *, timeout=None):
            raise requests.ConnectionError("Max retries exceeded with url: /bot123:deadbeefcafe/sendMessage")

    with caplog.at_level(logging.WARNING):
        assert AlertDispatcher(channels=[Channel()])._send_text("x") is False
    assert "alert channel failed: telegram" in caplog.text and "deadbeef" not in caplog.text and "Traceback" not in caplog.text


_SHAPES = ["a=1&signature={}", '{{"signature": "{}"}}', "{{'signature': '{}'}}", '{{\\"signature\\": \\"{}\\"}}',
           "signature = {}", "signature: {}", "('signature', '{}')"]


@pytest.mark.parametrize("depth", [0, 1, 2, 3])
@pytest.mark.parametrize("encode", [lambda t: quote(t, safe=""), quote_plus], ids=["percent", "plus"])
@pytest.mark.parametrize("shape", _SHAPES)
@pytest.mark.parametrize("value", ["deadbeefcafe", "c0ffee" * 11])
def test_no_quoting_or_encoding_of_a_signature_survives(shape, encode, depth, value):
    text = shape.format(value)
    for _ in range(depth):
        text = encode(text)
    assert value not in error_message(RuntimeError(f"exchange error: {text}"))


class _Down:
    def __getattr__(self, name):
        def call(*_a, **_k):
            raise requests.ConnectionError(f"Max retries exceeded with url: {_URL}")
        return call


def test_a_failed_fetch_keeps_no_part_of_the_signed_url(caplog):
    params = BinanceReconcileParams(client=_Down(), account_scope="s", execution_mode="DEMO", environment="testnet",
                                    base_url="x", query_symbols=lambda _p: ["BTCUSDT"])
    with caplog.at_level(logging.WARNING):
        document = fetch(params)
    assert document["fetch_status"]["complete"] is False and document["fetch_status"]["errors"]
    blob = json.dumps(document) + caplog.text
    assert "deadbeef" not in blob and "signature" not in blob and "ConnectionError" in blob


def _refused(body: bytes, status: int = 400):
    """The shape ccxt produces: its own exception raised while handling requests' HTTPError."""
    response = requests.Response()
    response.status_code = status
    response._content = body
    try:
        try:
            raise requests.HTTPError(f"{status} for url: https://x{_URL}", response=response)
        except requests.HTTPError:
            raise RuntimeError(f"binance POST https://x{_URL}")
    except RuntimeError as outer:
        return outer


@pytest.mark.parametrize(("body", "added"), [
    (b'{"code":-2010,"msg":"Account has insufficient balance for requested action."}',
     " code=-2010 msg=Account has insufficient balance for requested action."),
    (b'{"code":-1013,"msg":"Filter failure: NOTIONAL"}', " code=-1013 msg=Filter failure: NOTIONAL"),
    (b'{"code":-1022,"msg":"Signature for this request is not valid."}', " code=-1022 msg=Signature for this request is not valid."),
    (b'{"code":-2015,"msg":"API key deadbeefKEY"}', " code=-2015"),
    (b'{"code":-2015,"msg":"123456:deadbeef-token"}', " code=-2015"),
    (b'{"code":-1022,"msg":"signature deadbeef"}', " code=-1022"),
    (b'{"code":-1,"msg":"Filter failure: deadbeef"}', " code=-1"),
    (b'{"code":-1,"msg":"Invalid symbol. deadbeef"}', " code=-1"),
    (b'{"code":-1,"msg":{"signature":"deadbeef"}}', " code=-1"),
    (b'{"code":"deadbeef","msg":"ok"}', ""),
    (b'{"code":true,"msg":"Invalid symbol."}', ""),
    (b'{"code":-123456789012,"msg":"ok"}', ""),
    (b'{"code":200,"msg":"ok"}', ""),
    (b'["deadbeef"]', ""),
    (b'<html>deadbeef</html>', ""),
    (b'', ""),
])
def test_the_exchanges_reason_is_kept_and_nothing_else(body, added):
    assert describe_error(_refused(body)) == f"RuntimeError: wraps HTTPError: status=400{added}"


def test_a_safe_traceback_keeps_the_frames_and_drops_the_url():
    text = safe_traceback(_refused(b'{"code":-2010,"msg":"Market is closed."}'))
    assert "deadbeef" not in text and "in _refused" in text
    assert text.endswith("RuntimeError: wraps HTTPError: status=400 code=-2010 msg=Market is closed.")


def test_no_source_line_is_repeated():
    try:
        raise requests.ConnectionError("signature=deadbeef")
    except requests.ConnectionError as exc:
        text = safe_traceback(exc)
    assert "deadbeef" not in text and "raise " not in text and "in test_no_source_line_is_repeated" in text


class _Group(Exception):
    """The shape of 3.11's group, so the same test runs on 3.10."""

    def __init__(self, message, members):
        super().__init__(message)
        self.exceptions = tuple(members)


_Group.__name__ = "BaseExceptionGroup"


def _groups():
    yield _Group
    if hasattr(builtins, "ExceptionGroup"):
        yield builtins.ExceptionGroup


@pytest.mark.parametrize("group", list(_groups()))
def test_an_exception_groups_message_is_never_repeated(group):
    with_transport = group("API key deadbeefKEY", [requests.ConnectionError(_URL)])
    without = group("API key deadbeefKEY", [ValueError("no trade t1")])
    wrapper = RuntimeError(f"gave up {_URL}")
    wrapper.__cause__ = with_transport
    for exc in (with_transport, without, wrapper):
        assert "deadbeef" not in safe_traceback(exc) and "deadbeef" not in describe_error(exc)
    assert describe_error(wrapper) == "RuntimeError: wraps ConnectionError: request failed"
    assert "ValueError: no trade t1" in safe_traceback(without) and "1 sub-exceptions" in safe_traceback(without)


def test_a_long_chain_is_cut_but_its_transport_error_still_counts():
    deepest: BaseException = requests.ConnectionError(_URL)
    for n in range(8):
        outer = RuntimeError(f"layer {n} {_URL}")
        outer.__cause__, deepest = deepest, outer
    text = safe_traceback(deepest)
    assert "(earlier causes omitted)" in text and "deadbeef" not in text and "layer" not in text


class _BrokenStr(Exception):
    def __str__(self):
        raise RuntimeError("deadbeef")


class _BrokenEq(Exception):
    def __eq__(self, other):
        raise RuntimeError("deadbeef")

    __hash__ = Exception.__hash__


def test_an_unusual_exception_never_makes_rendering_raise():
    assert describe_error(_BrokenStr()) == "_BrokenStr: <message unavailable>"
    outer = _BrokenEq("outer")
    outer.__cause__ = _BrokenEq("inner")
    assert "_BrokenEq: inner" in safe_traceback(outer)


def test_a_failure_inside_rendering_falls_back_to_names(monkeypatch, capsys):
    def broken(*args):
        raise RuntimeError("deadbeef")

    monkeypatch.setattr(error_text, "_block", broken)
    exc = _refused(b"")
    assert safe_traceback(exc) == "RuntimeError (details unavailable)"
    error_text._uncaught(type(exc), exc, exc.__traceback__)
    assert capsys.readouterr().err == "RuntimeError (details unavailable)\n"
    record = logging.LogRecord("x", logging.ERROR, __file__, 1, "%d", ("deadbeef",), None)
    assert SafeFormatter().format(record) == "ERROR x: (log record could not be formatted)"


def _record(exc):
    return logging.LogRecord("x", logging.ERROR, __file__, 1, "leg_failed", (), (type(exc), exc, exc.__traceback__))


def test_the_formatter_ignores_raw_text_another_one_cached_and_leaves_the_record_alone():
    record = _record(_refused(b""))
    assert "deadbeef" in logging.Formatter().format(record)
    cached = record.exc_text
    text = SafeFormatter("%(message)s").format(record)
    assert text.startswith("leg_failed") and "deadbeef" not in text
    assert record.exc_text == cached and record.exc_info is not None


def test_installing_keeps_each_handlers_layout(monkeypatch):
    class Own(logging.Formatter):
        def format(self, record):
            return "own|" + super().format(record)

    streams = [io.StringIO(), io.StringIO()]
    handlers = [logging.StreamHandler(stream) for stream in streams]
    handlers[0].setFormatter(logging.Formatter("{levelname} {message}", style="{"))
    handlers[1].setFormatter(Own("%(message)s"))
    root = logging.getLogger()
    monkeypatch.setattr(root, "handlers", handlers)
    monkeypatch.setattr(sys, "excepthook", sys.excepthook)
    monkeypatch.setattr(threading, "excepthook", threading.excepthook)
    install_safe_errors()
    install_safe_errors()
    try:
        raise _refused(b"")
    except RuntimeError:
        root.exception("boom")
    first, second = (stream.getvalue() for stream in streams)
    assert first.startswith("ERROR boom\n") and second.startswith("own|boom\n") and second.count("own|") == 1
    assert all("status=400" in out and "deadbeef" not in out for out in (first, second))


def test_uncaught_errors_of_the_main_thread_and_of_threads(capsys, monkeypatch):
    monkeypatch.setattr(logging.getLogger(), "handlers", [])
    monkeypatch.setattr(sys, "excepthook", sys.excepthook)
    monkeypatch.setattr(threading, "excepthook", threading.excepthook)
    install_safe_errors()
    exc = _refused(b"")
    sys.excepthook(type(exc), exc, exc.__traceback__)
    main = capsys.readouterr().err
    assert "status=400" in main and "deadbeef" not in main

    def fail():
        raise _refused(b"")

    worker = threading.Thread(target=fail)
    worker.start()
    worker.join()
    threaded = capsys.readouterr().err
    assert "status=400" in threaded and "deadbeef" not in threaded


class _Bare(BaseException):
    pass


@pytest.mark.parametrize("raised", [KeyboardInterrupt, SystemExit, GeneratorExit, _Bare])
def test_a_base_exception_while_rendering_does_not_escape(raised, monkeypatch, capsys):
    class Broken(Exception):
        def __str__(self):
            raise raised("deadbeef")

    exc = Broken()
    assert describe_error(exc) == "Broken: <message unavailable>"
    assert safe_traceback(exc) == "Broken: <message unavailable>"
    error_text._uncaught(Broken, exc, None)
    assert capsys.readouterr().err == "Broken: <message unavailable>\n"
    assert SafeFormatter("%(message)s").format(_record(exc)) == "leg_failed\nBroken: <message unavailable>"

    class Layout(logging.Formatter):
        def format(self, record):
            raise raised("deadbeef")

    assert SafeFormatter(inner=Layout()).format(_record(exc)) == "ERROR x: (log record could not be formatted)"

    def broken(*args):
        raise raised("deadbeef")

    monkeypatch.setattr(error_text, "_block", broken)
    assert safe_traceback(exc) == "Broken (details unavailable)"
    error_text._uncaught(Broken, exc, None)
    assert capsys.readouterr().err == "Broken (details unavailable)\n"
    monkeypatch.setattr(error_text, "safe_traceback", broken)
    error_text._uncaught(Broken, exc, None)  # nothing safe is left to say: it says nothing, and does not raise
    assert capsys.readouterr().err == ""


@pytest.mark.parametrize("raised", [KeyboardInterrupt, _Bare])
def test_a_response_body_that_raises_a_base_exception_adds_nothing(raised):
    class Response:
        status_code = 400

        def json(self):
            raise raised("deadbeef")

    assert describe_error(requests.HTTPError(_URL, response=Response())) == "HTTPError: status=400"
