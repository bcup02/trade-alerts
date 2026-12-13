"""f-112: a connection failure's message carries the signed request URL; it must not reach a log, a snapshot or a notice."""
from __future__ import annotations

import json
import logging
from urllib.parse import quote, quote_plus

import pytest
import requests

from trade_alerts.core import AlertDispatcher
from trade_alerts.binance_reconcile_fetch import BinanceReconcileParams, fetch
from trade_alerts.error_text import describe_error, error_message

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
